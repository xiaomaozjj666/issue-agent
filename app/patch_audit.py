"""Deterministic patch hygiene, applicability, blast-radius, and effort audit.

Parses unified diffs proposed in ``AnalysisReport.patch`` and cross-checks
each hunk against the source excerpts actually inspected during investigation,
flagging hallucinated context, broken diffs, unread-file edits, protected-path
modifications, missing tests, and security sensitivity.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Literal

from app.models import PatchAudit
from app.report_backfill import _SENSITIVE_MODULES, _SENSITIVE_PATCH_RE, _module_of, infer_kind
from app.source_context import iter_source_lines
from app.tools import _is_protected_write_path

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DIFF_GIT_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")


@dataclass
class _ParsedHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    expected_old: list[str] = field(default_factory=list)
    old_seen: int = 0
    new_seen: int = 0
    added: int = 0
    removed: int = 0


@dataclass
class _ParsedFileDiff:
    path: str
    is_new_file: bool = False
    is_deleted_file: bool = False
    hunks: list[_ParsedHunk] = field(default_factory=list)


def _clean_diff_path(raw: str) -> str:
    text = raw.split("\t", 1)[0].strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    if text == "/dev/null":
        return "/dev/null"
    if text.startswith(("a/", "b/")):
        text = text[2:]
    text = text.replace("\\", "/")
    normalized = posixpath.normpath(text)
    return "" if normalized in {"", "."} else normalized


def _parse_unified_diff(patch: str) -> tuple[list[_ParsedFileDiff], bool]:
    """Parse a unified diff into file blocks and hunks.

    Returns ``(files, is_valid)``. ``is_valid`` is False when non-empty text
    lacks parseable unified diff structure, has malformed hunk body lines,
    or contains zero actual additions/removals.
    """
    lines = patch.splitlines()
    files: list[_ParsedFileDiff] = []
    current_file: _ParsedFileDiff | None = None
    current_hunk: _ParsedHunk | None = None
    pending_old_path: str | None = None
    has_invalid_structure = False

    def _ensure_file(path: str, *, is_new: bool = False, is_deleted: bool = False) -> _ParsedFileDiff:
        nonlocal current_file
        if current_file is None or (current_file.path != path and current_file.hunks):
            current_file = _ParsedFileDiff(path=path, is_new_file=is_new, is_deleted_file=is_deleted)
            files.append(current_file)
        else:
            if path and path != "/dev/null":
                current_file.path = path
            if is_new:
                current_file.is_new_file = True
            if is_deleted:
                current_file.is_deleted_file = True
        return current_file

    for line in lines:
        if match := _DIFF_GIT_RE.match(line):
            current_hunk = None
            pending_old_path = None
            path = _clean_diff_path(match.group(2))
            if path:
                current_file = _ParsedFileDiff(path=path)
                files.append(current_file)
            else:
                current_file = None
            continue

        if line.startswith(
            (
                "index ",
                "new file mode ",
                "deleted file mode ",
                "old mode ",
                "new mode ",
                "similarity index ",
                "rename from ",
                "rename to ",
            )
        ):
            if line.startswith("new file mode ") and current_file is not None:
                current_file.is_new_file = True
            elif line.startswith("deleted file mode ") and current_file is not None:
                current_file.is_deleted_file = True
            continue

        if line.startswith("--- ") and (
            current_hunk is None
            or line.startswith(("--- a/", "--- /dev/null"))
            or (current_hunk.old_seen >= current_hunk.old_count and current_hunk.new_seen >= current_hunk.new_count)
        ):
            current_hunk = None
            pending_old_path = _clean_diff_path(line[4:])
            if pending_old_path == "/dev/null" and current_file is not None:
                current_file.is_new_file = True
            continue

        if line.startswith("+++ ") and current_hunk is None:
            new_path = _clean_diff_path(line[4:])
            if new_path == "/dev/null":
                if pending_old_path and pending_old_path != "/dev/null":
                    _ensure_file(pending_old_path, is_deleted=True)
            elif new_path:
                _ensure_file(new_path, is_new=(pending_old_path == "/dev/null"))
            pending_old_path = None
            continue

        if match := _HUNK_HEADER_RE.match(line):
            if current_file is None:
                has_invalid_structure = True
                current_hunk = None
                continue
            old_start = int(match.group(1))
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            current_hunk = _ParsedHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
            )
            current_file.hunks.append(current_hunk)
            continue

        if current_hunk is not None:
            if line.startswith(" "):
                current_hunk.expected_old.append(line[1:])
                current_hunk.old_seen += 1
                current_hunk.new_seen += 1
            elif line.startswith("-"):
                current_hunk.expected_old.append(line[1:])
                current_hunk.old_seen += 1
                current_hunk.removed += 1
            elif line.startswith("+"):
                current_hunk.new_seen += 1
                current_hunk.added += 1
            elif line.startswith("\\"):
                continue
            elif line == "":
                # Trailing-whitespace-stripped blank context line inside a hunk
                if current_hunk.old_seen < current_hunk.old_count:
                    current_hunk.expected_old.append("")
                    current_hunk.old_seen += 1
                    current_hunk.new_seen += 1
                continue
            else:
                has_invalid_structure = True
        elif line.strip():
            # Non-header prose outside hunks means malformed diff
            has_invalid_structure = True

    total_hunks = sum(len(file_diff.hunks) for file_diff in files)
    total_changes = sum(hunk.added + hunk.removed for file_diff in files for hunk in file_diff.hunks)
    is_valid = (not has_invalid_structure) and bool(files) and total_hunks > 0 and total_changes > 0
    return files, is_valid


def _build_line_map(content: str) -> dict[int, str]:
    return {line_no: text for line_no, text in iter_source_lines(content) if line_no is not None}


def _contiguous_runs(line_map: dict[int, str]) -> list[list[str]]:
    if not line_map:
        return []
    runs: list[list[str]] = []
    prev_no: int | None = None
    current: list[str] = []
    for line_no in sorted(line_map):
        if prev_no is not None and line_no != prev_no + 1:
            runs.append(current)
            current = []
        current.append(line_map[line_no])
        prev_no = line_no
    if current:
        runs.append(current)
    return runs


def _sequence_in_runs(expected: list[str], runs: list[list[str]]) -> bool:
    needle_len = len(expected)
    if needle_len == 0:
        return True
    first = expected[0]
    for run in runs:
        limit = len(run) - needle_len + 1
        for idx in range(max(limit, 0)):
            if run[idx] == first and run[idx : idx + needle_len] == expected:
                return True
    return False


def _check_hunk_applicability(
    hunk: _ParsedHunk,
    line_map: dict[int, str],
    runs: list[list[str]],
) -> Literal["verified", "mismatch", "unverified"]:
    if not hunk.expected_old:
        if not line_map:
            return "unverified"
        max_line = max(line_map)
        return "verified" if 0 <= hunk.old_start <= max_line + 1 else "mismatch"

    present_at_target = [
        (hunk.old_start + offset, expected_line)
        for offset, expected_line in enumerate(hunk.expected_old)
        if (hunk.old_start + offset) in line_map
    ]
    if present_at_target and all(line_map[line_no] == expected for line_no, expected in present_at_target):
        return "verified"

    if _sequence_in_runs(hunk.expected_old, runs):
        return "verified"

    if not present_at_target:
        # Target lines fell inside an omitted truncation span of the cached excerpt.
        return "unverified"

    return "mismatch"


def _is_security_sensitive(files_touched: list[str], protected_paths: list[str], patch: str) -> bool:
    if protected_paths:
        return True
    for path in files_touched:
        tokens = {match.group(0).lower() for match in _PATH_TOKEN_RE.finditer(path)}
        if tokens & _SENSITIVE_MODULES:
            return True
    return bool(_SENSITIVE_PATCH_RE.search(patch))


def audit_patch(
    patch: str | None,
    *,
    files_read: list[str],
    file_cache: dict[str, str] | None = None,
) -> PatchAudit | None:
    """Deterministically audit ``report.patch`` against inspected source files.

    Returns ``None`` when ``patch`` is absent or blank.
    """
    if patch is None or not patch.strip():
        return None

    parsed_files, is_valid = _parse_unified_diff(patch)
    files_touched: list[str] = list(dict.fromkeys(file_diff.path for file_diff in parsed_files if file_diff.path))
    hunk_count = sum(len(file_diff.hunks) for file_diff in parsed_files)
    added_lines = sum(hunk.added for file_diff in parsed_files for hunk in file_diff.hunks)
    removed_lines = sum(hunk.removed for file_diff in parsed_files for hunk in file_diff.hunks)

    read_set = set(files_read)
    unread_files = list(
        dict.fromkeys(
            file_diff.path
            for file_diff in parsed_files
            if file_diff.path and not file_diff.is_new_file and file_diff.path not in read_set
        )
    )
    protected_paths = [path for path in files_touched if _is_protected_write_path(path)]
    has_test_changes = any(infer_kind(path) == "test" for path in files_touched)
    security_sensitive = _is_security_sensitive(files_touched, protected_paths, patch)

    applicability: Literal["verified", "mismatch", "unverified", "invalid_diff"]
    if not is_valid:
        applicability = "invalid_diff"
    else:
        cache = file_cache or {}
        has_mismatch = False
        has_unverified = False
        verified_count = 0
        for file_diff in parsed_files:
            if file_diff.is_new_file:
                verified_count += len(file_diff.hunks)
                continue
            cached_content = cache.get(file_diff.path)
            if cached_content is None:
                has_unverified = True
                continue
            line_map = _build_line_map(cached_content)
            runs = _contiguous_runs(line_map)
            for hunk in file_diff.hunks:
                status = _check_hunk_applicability(hunk, line_map, runs)
                if status == "mismatch":
                    has_mismatch = True
                elif status == "unverified":
                    has_unverified = True
                else:
                    verified_count += 1
        if has_mismatch:
            applicability = "mismatch"
        elif has_unverified or verified_count == 0:
            applicability = "unverified"
        else:
            applicability = "verified"

    modules = {_module_of(path) for path in files_touched if path}
    total_churn = added_lines + removed_lines
    blast_radius_tier: Literal["small", "medium", "large"]
    if len(files_touched) >= 5 or len(modules) >= 3 or total_churn >= 120 or bool(protected_paths):
        blast_radius_tier = "large"
    elif len(files_touched) >= 2 or len(modules) >= 2 or total_churn >= 30 or security_sensitive:
        blast_radius_tier = "medium"
    else:
        blast_radius_tier = "small"

    effort = 1
    if blast_radius_tier == "medium":
        effort += 1
    elif blast_radius_tier == "large":
        effort += 2
    if security_sensitive:
        effort += 1
    touches_prod_code = any(infer_kind(path) == "code" for path in files_touched)
    if (
        not has_test_changes
        and touches_prod_code
        and (blast_radius_tier != "small" or security_sensitive or total_churn >= 20)
    ):
        effort += 1
    if applicability in {"mismatch", "invalid_diff"} or protected_paths or unread_files:
        effort += 1
    review_effort = max(1, min(5, effort))

    warnings: list[str] = []
    if applicability == "invalid_diff":
        warnings.append("Patch is not a valid unified diff and may not apply cleanly.")
    elif applicability == "mismatch":
        warnings.append("One or more patch hunks do not match the inspected source context.")
    if protected_paths:
        warnings.append(f"Patch modifies protected path(s): {', '.join(protected_paths)}")
    if unread_files:
        warnings.append(f"Patch modifies file(s) not read during investigation: {', '.join(unread_files)}")
    if security_sensitive:
        warnings.append("Patch touches security-sensitive code or modules; careful manual review required.")
    if touches_prod_code and not has_test_changes:
        warnings.append("Patch modifies production code without accompanying test changes.")

    return PatchAudit(
        applicability=applicability,
        files_touched=files_touched,
        hunk_count=hunk_count,
        added_lines=added_lines,
        removed_lines=removed_lines,
        unread_files=unread_files,
        protected_paths=protected_paths,
        security_sensitive=security_sensitive,
        has_test_changes=has_test_changes,
        blast_radius_tier=blast_radius_tier,
        review_effort=review_effort,
        warnings=warnings,
    )


def critical_patch_warnings(audit: PatchAudit | None) -> list[str]:
    """Return high-severity patch audit warnings that belong in ``report.risks``."""
    if audit is None:
        return []
    critical: list[str] = []
    if audit.applicability == "invalid_diff":
        critical.append("Patch is not a valid unified diff and may not apply cleanly.")
    elif audit.applicability == "mismatch":
        critical.append("One or more patch hunks do not match the inspected source context.")
    if audit.protected_paths:
        critical.append(f"Patch modifies protected path(s): {', '.join(audit.protected_paths)}")
    if audit.unread_files:
        critical.append(f"Patch modifies file(s) not read during investigation: {', '.join(audit.unread_files)}")
    return critical
