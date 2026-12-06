"""Investigation coverage ledger with blind-spot tracking and incremental diff reuse.

Tracks what the investigation actually inspected versus what was only listed or
referenced, producing deterministic coverage ratios and blind-spot disclosures
so report generation and adversarial disproval never overclaim about unopened code.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from app.models import AnalysisReport, CoverageLedgerSummary


def content_hash(content: str) -> str:
    """Compute a compact deterministic SHA-256 fingerprint for file content."""
    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:16]


def _append_unique(target: list[str], seen: set[str], value: str) -> None:
    cleaned = value.strip()
    if cleaned and cleaned not in seen:
        seen.add(cleaned)
        target.append(cleaned)


class CoverageLedger:
    """Mutable investigation coverage ledger updated incrementally during exploration."""

    def __init__(self) -> None:
        self._files_listed: list[str] = []
        self._files_listed_set: set[str] = set()
        self._candidate_files: list[str] = []
        self._candidate_files_set: set[str] = set()
        self._referenced_files: list[str] = []
        self._referenced_files_set: set[str] = set()
        self._files_inspected: list[str] = []
        self._files_inspected_set: set[str] = set()
        self._symbols_queried: list[str] = []
        self._symbols_queried_set: set[str] = set()
        self._hypotheses_tested: list[str] = []
        self._hypotheses_tested_set: set[str] = set()
        self._reused_files: list[str] = []
        self._reused_files_set: set[str] = set()
        self._file_hashes: dict[str, str] = {}

    # ── recording helpers ────────────────────────────────────────────

    def record_listed(self, paths: Iterable[str]) -> None:
        """Record files surfaced by tree listings, search_files, or search_code."""
        for path in paths:
            if isinstance(path, str) and path.strip() and not path.strip().endswith("/"):
                _append_unique(self._files_listed, self._files_listed_set, path)

    def record_candidates(self, paths: Iterable[str], *, referenced: bool = False) -> None:
        """Record candidate or issue-referenced files expected to be examined."""
        for path in paths:
            if not isinstance(path, str) or not path.strip():
                continue
            _append_unique(self._files_listed, self._files_listed_set, path)
            _append_unique(self._candidate_files, self._candidate_files_set, path)
            if referenced:
                _append_unique(self._referenced_files, self._referenced_files_set, path)

    def record_inspected(self, path: str, content: str | None = None) -> None:
        """Mark a repository file as actually opened/inspected and optionally hash it."""
        if not isinstance(path, str) or not path.strip():
            return
        cleaned = path.strip()
        _append_unique(self._files_listed, self._files_listed_set, cleaned)
        _append_unique(self._files_inspected, self._files_inspected_set, cleaned)
        if content is not None:
            self._file_hashes[cleaned] = content_hash(content)

    def record_symbol_query(self, query: str) -> None:
        """Record a symbol, pattern, or graph lookup performed during exploration."""
        if isinstance(query, str) and query.strip():
            _append_unique(self._symbols_queried, self._symbols_queried_set, query)

    def record_hypothesis(self, statement: str) -> None:
        """Record a causal hypothesis that was explicitly evaluated."""
        if isinstance(statement, str) and statement.strip():
            _append_unique(self._hypotheses_tested, self._hypotheses_tested_set, statement)

    def record_tool_call(
        self,
        name: str,
        arguments: Mapping[str, Any],
        result: str,
        *,
        file_cache: Mapping[str, str] | None = None,
    ) -> None:
        """Observe a completed tool call and update ledger coverage state."""
        if result.startswith(("Error:", "File skipped:", "Unknown tool:")):
            return

        if name == "read_file":
            path = str(arguments.get("path", "")).strip()
            if path and not result.startswith(("File limit reached", "Source context limit reached")):
                cached = (file_cache or {}).get(path)
                self.record_inspected(path, content=cached)
        elif name == "get_file_outline":
            path = str(arguments.get("path", "")).strip()
            if path:
                self.record_listed([path])
                self.record_symbol_query(f"outline:{path}")
        elif name == "query_symbol_graph":
            symbol = str(arguments.get("symbol", "")).strip()
            relation = str(arguments.get("relation", "all")).strip() or "all"
            if symbol:
                self.record_symbol_query(f"{relation}:{symbol}")
            path = str(arguments.get("path", "") or "").strip()
            if path:
                self.record_listed([path])
        elif name == "search_code":
            query = str(arguments.get("query", "")).strip()
            if query:
                self.record_symbol_query(query)
            if not result.startswith("No repository code matches"):
                paths = [
                    line.strip()
                    for line in result.splitlines()
                    if line.strip() and not line.startswith(" ") and not line.startswith("[")
                ]
                self.record_listed(paths)
        elif name == "grep_content":
            pattern = str(arguments.get("pattern", "")).strip()
            if pattern and not result.startswith(("Refusing to run", "Search unavailable", "Search timed out")):
                self.record_symbol_query(f"grep:{pattern}")
        elif name == "search_files":
            if not result.startswith("No files matching"):
                self.record_listed(line.strip() for line in result.splitlines() if line.strip())
        elif name == "list_directory" and not result.startswith("Directory "):
            prefix = str(arguments.get("path", "")).strip().strip("/")
            entries = []
            for line in result.splitlines():
                item = line.strip()
                if not item or item.endswith("/"):
                    continue
                entries.append(f"{prefix}/{item}" if prefix else item)
            self.record_listed(entries)

    def sync_from_report(self, report: AnalysisReport) -> None:
        """Incorporate report hypotheses and examined files into the ledger."""
        for path in report.files_examined:
            self.record_inspected(path)
        for hypothesis in report.hypotheses:
            if hypothesis.statement.strip():
                self.record_hypothesis(hypothesis.statement)

    # ── incremental diff reuse ───────────────────────────────────────

    def merge_prior_ledger(
        self,
        prior: CoverageLedger | CoverageLedgerSummary | None,
        *,
        current_file_hashes: Mapping[str, str] | None = None,
        changed_files: Iterable[str] | None = None,
    ) -> list[str]:
        """Carry forward verified inspection evidence for unchanged files from *prior*.

        A previously inspected file is reused when:
        1. It is NOT listed in *changed_files*, AND
        2. If *current_file_hashes* contains an entry for that path and the prior
           ledger recorded a hash, both hashes match.

        Files present in *changed_files* or with mismatched content hashes are
        invalidated (not carried forward) and added to the candidate list so they
        surface as blind spots until re-inspected.
        """
        if prior is None:
            return []

        prior_summary = prior.to_summary() if isinstance(prior, CoverageLedger) else prior
        changed_set = {p.strip() for p in (changed_files or ()) if isinstance(p, str) and p.strip()}
        current_hashes = dict(current_file_hashes or {})

        reused: list[str] = []
        invalidated: list[str] = []

        for path in prior_summary.files_inspected:
            prior_hash = prior_summary.file_hashes.get(path)
            cur_hash = current_hashes.get(path)
            is_changed = path in changed_set or (
                prior_hash is not None and cur_hash is not None and prior_hash != cur_hash
            )
            if is_changed:
                invalidated.append(path)
                continue
            _append_unique(self._files_listed, self._files_listed_set, path)
            _append_unique(self._files_inspected, self._files_inspected_set, path)
            _append_unique(self._reused_files, self._reused_files_set, path)
            if cur_hash is not None:
                self._file_hashes[path] = cur_hash
            elif prior_hash is not None:
                self._file_hashes[path] = prior_hash
            reused.append(path)

        # Invalidate changed files by marking them as candidates needing re-inspection
        if invalidated:
            self.record_candidates(invalidated)

        # Carry forward prior symbol queries & hypotheses only when at least one file was reused
        if reused:
            for query in prior_summary.symbols_queried:
                self.record_symbol_query(query)
            for hyp in prior_summary.hypotheses_tested:
                self.record_hypothesis(hyp)

        return reused

    # ── derived metrics & views ──────────────────────────────────────

    @property
    def files_listed(self) -> list[str]:
        return list(self._files_listed)

    @property
    def files_inspected(self) -> list[str]:
        return list(self._files_inspected)

    @property
    def symbols_queried(self) -> list[str]:
        return list(self._symbols_queried)

    @property
    def hypotheses_tested(self) -> list[str]:
        return list(self._hypotheses_tested)

    @property
    def reused_files(self) -> list[str]:
        return list(self._reused_files)

    @property
    def file_hashes(self) -> dict[str, str]:
        return dict(self._file_hashes)

    @property
    def referenced_blind_spots(self) -> list[str]:
        """Issue-referenced files that were never opened during investigation."""
        return [path for path in self._referenced_files if path not in self._files_inspected_set]

    @property
    def blind_spots(self) -> list[str]:
        """Referenced/candidate files (or listed files) not yet opened."""
        pool = self._candidate_files if self._candidate_files else self._files_listed
        return [path for path in pool if path not in self._files_inspected_set]

    @property
    def coverage_ratio(self) -> float:
        """Fraction of candidate/listed files that were actually inspected (0.0..1.0)."""
        pool = self._candidate_files if self._candidate_files else self._files_listed
        if not pool:
            return 1.0 if self._files_inspected else 0.0
        inspected_in_pool = sum(1 for path in pool if path in self._files_inspected_set)
        return round(inspected_in_pool / len(pool), 4)

    def to_summary(self) -> CoverageLedgerSummary:
        """Snapshot the ledger into its Pydantic serialization model."""
        return CoverageLedgerSummary(
            files_listed=self.files_listed,
            files_inspected=self.files_inspected,
            symbols_queried=self.symbols_queried,
            hypotheses_tested=self.hypotheses_tested,
            blind_spots=self.blind_spots,
            coverage_ratio=self.coverage_ratio,
            reused_files=self.reused_files,
            file_hashes=self.file_hashes,
        )

    def format_prompt_summary(self, *, max_chars: int = 1_200) -> str:
        """Render a compact disclosure for report-generation prompts."""
        if max_chars <= 0:
            return ""
        summary = self.to_summary()
        pct = round(summary.coverage_ratio * 100)
        lines = [
            f"Coverage Ledger: {len(summary.files_inspected)} inspected / "
            f"{len(summary.files_listed)} listed (coverage={pct}%, "
            f"symbols_queried={len(summary.symbols_queried)}, "
            f"blind_spots={len(summary.blind_spots)})"
        ]
        if summary.reused_files:
            lines.append(f"  Reused unchanged files: {', '.join(summary.reused_files[:8])}")
        if summary.blind_spots:
            shown = summary.blind_spots[:10]
            extra = len(summary.blind_spots) - len(shown)
            suffix = f" (+{extra} more)" if extra > 0 else ""
            lines.append(f"  Unopened blind spots (do NOT claim unverified behavior): {', '.join(shown)}{suffix}")
        return "\n".join(lines)[:max_chars]


def merge_prior_ledger(
    current: CoverageLedger,
    prior: CoverageLedger | CoverageLedgerSummary | None,
    *,
    current_file_hashes: Mapping[str, str] | None = None,
    changed_files: Iterable[str] | None = None,
) -> list[str]:
    """Functional wrapper around :meth:`CoverageLedger.merge_prior_ledger`."""
    return current.merge_prior_ledger(
        prior,
        current_file_hashes=current_file_hashes,
        changed_files=changed_files,
    )
