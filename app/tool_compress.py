"""Zero-dependency, structure-aware deterministic compressor for verbose tool output.

Folds repetitive grep matches, diff context runs, repetitive log lines, and large
repetitive JSON arrays while preserving error, failure, assertion, and traceback
lines byte-for-byte.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

OutputKind = Literal["json", "diff", "grep", "traceback", "log", "text"]

# Lines matching any of these markers MUST survive compression byte-for-byte.
_PROTECTED_LINE_RE = re.compile(
    r"(?:"
    r"\b(?:ERROR|FAIL|FAILED|CRITICAL|FATAL|AssertionError|Traceback)\b"
    r"|Traceback \(most recent call last\):"
    r"|\b[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception):"
    r"|^\s+File \"[^\"]+\", line \d+"
    r"|^\s+at\s+\S+:\d+:\d+"
    r"|^E\s{2,}\S"
    r"|^Caused by:"
    r"|panic:"
    r")"
)

_GREP_LINE_RE = re.compile(r"^([^:\s][^:]*):L?(\d+):(.*)$")
_LOG_LINE_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}|\[\d{2}:\d{2}:\d{2}\]|(?:DEBUG|INFO|WARN|WARNING|ERROR|TRACE)\b)"
)
_DIFF_HEADER_RE = re.compile(r"^(?:diff --git |--- [ab/]|(?:\+\+\+ )[ab/]|@@ -\d+)")

# Normalization patterns for log/line template folding (linear-time, no backtracking).
_HEX_TOKEN_RE = re.compile(r"\b(?:0x[0-9a-fA-F]+|[0-9a-fA-F]{8,})\b")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_ISO_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")


@dataclass(frozen=True)
class CompressionResult:
    """Deterministic compression output and accounting."""

    text: str
    original_chars: int
    compressed_chars: int
    kind: OutputKind
    compressed: bool
    saved_chars: int
    preserved_error_lines: int


def is_protected_line(line: str) -> bool:
    """Return True when *line* carries diagnostic error/failure/traceback signal."""
    return bool(_PROTECTED_LINE_RE.search(line))


def _line_template(line: str) -> str:
    """Collapse timestamps, UUIDs, hex IDs, and numbers into a structural signature."""
    s = _ISO_TS_RE.sub("<TS>", line)
    s = _UUID_RE.sub("<UUID>", s)
    s = _HEX_TOKEN_RE.sub("<HEX>", s)
    s = _NUM_RE.sub("<N>", s)
    return " ".join(s.split())


def detect_output_kind(text: str, hint: str | None = None) -> OutputKind:
    """Infer the structural kind of a tool result (or honor an explicit hint)."""
    if hint in {"json", "diff", "grep", "traceback", "log", "text"}:
        return hint  # type: ignore[return-value]

    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            json.loads(stripped)
            return "json"
        except (ValueError, TypeError):
            pass

    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return "text"

    sample = lines[:60]
    if any("Traceback (most recent call last):" in line or "AssertionError" in line for line in sample):
        return "traceback"

    diff_hits = sum(1 for line in sample if _DIFF_HEADER_RE.match(line))
    if diff_hits >= 2:
        return "diff"

    grep_hits = sum(1 for line in sample if _GREP_LINE_RE.match(line))
    if grep_hits >= 3 and grep_hits * 2 >= len(sample):
        return "grep"

    log_hits = sum(1 for line in sample if _LOG_LINE_RE.match(line))
    if log_hits >= 3 and log_hits * 2 >= len(sample):
        return "log"

    return "text"


def _contains_protected_value(value: Any) -> bool:
    """Check whether a JSON value serializes with any protected error/failure token."""
    if isinstance(value, str):
        return is_protected_line(value)
    if isinstance(value, list):
        return any(_contains_protected_value(item) for item in value)
    if isinstance(value, dict):
        return any(is_protected_line(str(k)) or _contains_protected_value(v) for k, v in value.items())
    return False


def _compact_json_value(value: Any, *, max_array_items: int, max_string_chars: int) -> Any:
    """Recursively compact repetitive JSON arrays while preserving error-bearing items."""
    if isinstance(value, list):
        if len(value) <= max_array_items:
            return [
                _compact_json_value(item, max_array_items=max_array_items, max_string_chars=max_string_chars)
                for item in value
            ]
        head_count = max(2, max_array_items - 2)
        kept: list[Any] = []
        omitted = 0
        last_idx = len(value) - 1
        for idx, item in enumerate(value):
            must_keep = idx < head_count or idx == last_idx or _contains_protected_value(item)
            if must_keep:
                if omitted > 0:
                    kept.append(f"... (+{omitted} similar items omitted)")
                    omitted = 0
                kept.append(
                    _compact_json_value(item, max_array_items=max_array_items, max_string_chars=max_string_chars)
                )
            else:
                omitted += 1
        if omitted > 0:  # pragma: no cover - tail item is always kept
            kept.append(f"... (+{omitted} similar items omitted)")
        return kept

    if isinstance(value, dict):
        return {
            key: _compact_json_value(val, max_array_items=max_array_items, max_string_chars=max_string_chars)
            for key, val in value.items()
        }

    if isinstance(value, str) and len(value) > max_string_chars and not is_protected_line(value):
        head = max_string_chars // 2
        tail = max(max_string_chars - head - 24, 16)
        omitted_chars = len(value) - head - tail
        return f"{value[:head]}... (+{omitted_chars} chars) ...{value[-tail:]}"

    return value


def _compress_json(text: str, *, max_chars: int, max_array_items: int = 5) -> str:
    """Compact JSON arrays and whitespace while preserving error/failure entries."""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return _compress_lines(text, max_chars=max_chars)

    compacted = _compact_json_value(parsed, max_array_items=max_array_items, max_string_chars=400)
    rendered = json.dumps(compacted, ensure_ascii=False, indent=2)
    if len(rendered) <= max_chars:
        return rendered

    # Retry with tighter array window and compact JSON separators
    tighter = _compact_json_value(parsed, max_array_items=min(3, max_array_items), max_string_chars=160)
    rendered_compact = json.dumps(tighter, ensure_ascii=False, separators=(",", ":"))
    if len(rendered_compact) <= max_chars:
        return rendered_compact

    return _fit_lines_preserving_protected(rendered.splitlines(), max_chars=max_chars)


def _compress_grep(text: str, *, max_chars: int, max_per_file: int = 8) -> str:
    """Fold repetitive grep matches per file while preserving every protected line verbatim."""
    lines = text.splitlines()
    out: list[str] = []
    per_file_normal: dict[str, int] = {}
    folded_by_file: dict[str, int] = {}

    def _flush_folded(file_path: str) -> None:
        count = folded_by_file.pop(file_path, 0)
        if count > 0:
            out.append(f"[... +{count} more matches in {file_path} folded ...]")

    current_file: str | None = None
    for line in lines:
        match = _GREP_LINE_RE.match(line)
        if not match:
            if current_file is not None:
                _flush_folded(current_file)
                current_file = None
            out.append(line)
            continue

        file_path = match.group(1)
        if current_file is not None and file_path != current_file:
            _flush_folded(current_file)
        current_file = file_path

        if is_protected_line(line):
            _flush_folded(file_path)
            out.append(line)
            continue

        seen = per_file_normal.get(file_path, 0)
        if seen < max_per_file:
            per_file_normal[file_path] = seen + 1
            out.append(line)
        else:
            folded_by_file[file_path] = folded_by_file.get(file_path, 0) + 1

    if current_file is not None:
        _flush_folded(current_file)

    folded = _fold_consecutive_templates(out)
    return _fit_lines_preserving_protected(folded, max_chars=max_chars)


def _compress_diff(text: str, *, max_chars: int, context_lines: int = 2) -> str:
    """Fold long runs of unchanged diff context lines while keeping headers, changes, and errors."""
    lines = text.splitlines()
    out: list[str] = []
    context_buf: list[str] = []

    def _flush_context() -> None:
        nonlocal context_buf
        if not context_buf:
            return
        if len(context_buf) <= context_lines * 2 + 1:
            out.extend(context_buf)
        else:
            out.extend(context_buf[:context_lines])
            omitted = len(context_buf) - context_lines * 2
            out.append(f"[... +{omitted} unchanged context lines folded ...]")
            out.extend(context_buf[-context_lines:])
        context_buf = []

    for line in lines:
        if line.startswith(" ") and not is_protected_line(line):
            context_buf.append(line)
        else:
            _flush_context()
            out.append(line)
    _flush_context()

    return _fit_lines_preserving_protected(out, max_chars=max_chars)


def _fold_consecutive_templates(lines: list[str]) -> list[str]:
    """Collapse consecutive runs (>=3) of identical or structurally identical non-protected lines."""
    if not lines:
        return []
    out: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        if is_protected_line(line) or not line.strip():
            out.append(line)
            idx += 1
            continue
        tmpl = _line_template(line)
        run_end = idx + 1
        while (
            run_end < total
            and lines[run_end].strip()
            and not is_protected_line(lines[run_end])
            and _line_template(lines[run_end]) == tmpl
        ):
            run_end += 1
        run_len = run_end - idx
        if run_len >= 3:
            out.append(line)
            out.append(f"[... +{run_len - 1} similar lines folded ...]")
        else:
            out.extend(lines[idx:run_end])
        idx = run_end
    return out


def _fold_global_repeated_templates(lines: list[str], *, max_occurrences: int = 2) -> list[str]:
    """Fold non-adjacent repeated non-protected log templates when output is still over budget."""
    counts: dict[str, int] = {}
    out: list[str] = []
    omitted_total = 0
    for line in lines:
        if is_protected_line(line) or not line.strip() or line.startswith("[... "):
            out.append(line)
            continue
        tmpl = _line_template(line)
        seen = counts.get(tmpl, 0)
        if seen < max_occurrences:
            counts[tmpl] = seen + 1
            out.append(line)
        else:
            omitted_total += 1
    if omitted_total > 0:
        out.append(f"[... +{omitted_total} repeated non-error lines folded ...]")
    return out


def _fit_lines_preserving_protected(lines: list[str], *, max_chars: int) -> str:
    """Ensure the rendered lines fit within *max_chars* while preserving protected lines byte-for-byte."""
    rendered = "\n".join(lines)
    if len(rendered) <= max_chars:
        return rendered

    # Stage 1: fold non-adjacent repeated non-error templates
    lines = _fold_global_repeated_templates(lines)
    rendered = "\n".join(lines)
    if len(rendered) <= max_chars:
        return rendered

    if max_chars <= 0:
        return ""

    # Stage 2: allocate budget to ALL protected lines first, then fill head + tail non-protected lines.
    protected_indices = [i for i, line in enumerate(lines) if is_protected_line(line)]
    selected: set[int] = set()
    used = 0

    # Reserve room for omission markers when we drop lines
    marker_budget = 64 if max_chars >= 128 else 0
    effective_limit = max_chars - marker_budget

    # Always keep protected lines byte-for-byte first
    for i in protected_indices:
        cost = len(lines[i]) + (1 if selected else 0)
        if used + cost <= max_chars:
            selected.add(i)
            used += cost

    # Fill head and tail non-protected lines alternately within remaining budget
    non_protected = [i for i in range(len(lines)) if i not in selected]
    left = 0
    right = len(non_protected) - 1
    while left <= right and used < effective_limit:
        head_idx = non_protected[left]
        head_cost = len(lines[head_idx]) + (1 if selected else 0)
        added_any = False
        if used + head_cost <= effective_limit:
            selected.add(head_idx)
            used += head_cost
            added_any = True
        left += 1

        if left <= right:
            tail_idx = non_protected[right]
            tail_cost = len(lines[tail_idx]) + (1 if selected else 0)
            if used + tail_cost <= effective_limit:
                selected.add(tail_idx)
                used += tail_cost
                added_any = True
            right -= 1
        if not added_any:
            break

    if not selected:
        # Degenerate tiny budget smaller than a single line
        return rendered[:max_chars]

    # Reconstruct in original line order with omission markers between gaps
    parts: list[str] = []
    ordered = sorted(selected)
    prev = -1
    for idx in ordered:
        gap = idx - prev - 1
        if gap > 0:
            parts.append(f"[... +{gap} lines omitted ...]")
        parts.append(lines[idx])
        prev = idx
    trailing_gap = len(lines) - 1 - prev
    if trailing_gap > 0:
        parts.append(f"[... +{trailing_gap} lines omitted ...]")

    result = "\n".join(parts)
    if len(result) <= max_chars:
        return result

    # If markers pushed slightly over max_chars, drop non-protected markers/lines cleanly while keeping protected lines
    plain_selected = "\n".join(lines[idx] for idx in ordered)
    if len(plain_selected) <= max_chars:
        return plain_selected
    return plain_selected[:max_chars]


def _compress_lines(text: str, *, max_chars: int) -> str:
    """Compress logs, tracebacks, or generic multiline text."""
    folded = _fold_consecutive_templates(text.splitlines())
    return _fit_lines_preserving_protected(folded, max_chars=max_chars)


def compress_tool_output(
    text: str,
    *,
    max_chars: int = 8_000,
    kind: OutputKind | None = None,
    force: bool = False,
) -> CompressionResult:
    """Structure-aware deterministic compression for verbose tool outputs.

    When *text* already fits inside *max_chars* and *force* is False, returns
    *text* unchanged (zero overhead for concise outputs). Otherwise applies a
    structure-aware compressor matched to the detected kind (JSON, diff, grep,
    traceback, log, or text) while preserving ``ERROR``/``FAIL``/``AssertionError``/
    traceback lines byte-for-byte.
    """
    original_len = len(text)
    detected = detect_output_kind(text, hint=kind)
    error_lines = [line for line in text.splitlines() if is_protected_line(line)]

    if not text or (original_len <= max_chars and not force):
        return CompressionResult(
            text=text,
            original_chars=original_len,
            compressed_chars=original_len,
            kind=detected,
            compressed=False,
            saved_chars=0,
            preserved_error_lines=len(error_lines),
        )

    if detected == "json":
        compressed_text = _compress_json(text, max_chars=max_chars)
    elif detected == "grep":
        compressed_text = _compress_grep(text, max_chars=max_chars)
    elif detected == "diff":
        compressed_text = _compress_diff(text, max_chars=max_chars)
    else:
        compressed_text = _compress_lines(text, max_chars=max_chars)

    # Only adopt compressed version if it actually shrinks or enforces max_chars
    if len(compressed_text) >= original_len and original_len <= max_chars:
        compressed_text = text

    preserved_count = sum(1 for line in error_lines if line in compressed_text)
    compressed_len = len(compressed_text)
    return CompressionResult(
        text=compressed_text,
        original_chars=original_len,
        compressed_chars=compressed_len,
        kind=detected,
        compressed=compressed_text != text,
        saved_chars=max(original_len - compressed_len, 0),
        preserved_error_lines=preserved_count,
    )


def compress_text(text: str, max_chars: int, *, kind: OutputKind | None = None, force: bool = False) -> str:
    """Convenience helper returning only the compressed text string."""
    return compress_tool_output(text, max_chars=max_chars, kind=kind, force=force).text
