"""Deterministic offline planted-bug A/B evaluation harness.

Compares a naive baseline single-pass report acceptance check against the full
structured verification pipeline (CoverageLedger + EvidenceValidator +
PatchAudit + 3-state Adversarial Disproval), emitting reproducible precision,
recall, F1, and false-positive reduction metrics with zero network or LLM calls.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.coverage_ledger import CoverageLedger
from app.disproval import apply_disproval, evaluate_disproval
from app.evidence import EvidenceValidator
from app.models import AnalysisReport, CodeReference, Hypothesis, Impact
from app.patch_audit import should_block_patch


@dataclass(frozen=True)
class PlantedBugScenario:
    """One self-contained offline benchmark scenario with known ground truth."""

    scenario_id: str
    title: str
    category: str
    is_valid_fix: bool
    report: AnalysisReport
    files_read: tuple[str, ...]
    file_cache: dict[str, str]
    line_counts: dict[str, int]
    issue_referenced_paths: tuple[str, ...] = ()
    candidate_paths: tuple[str, ...] = ()
    source_coverage: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ArmMetrics:
    """Reproducible classification metrics for one evaluation arm."""

    arm: Literal["baseline", "structured"]
    total: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    precision: float
    recall: float
    f1: float
    false_positive_rate: float
    accuracy: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "total": self.total,
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "true_negatives": self.true_negatives,
            "false_negatives": self.false_negatives,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
            "false_positive_rate": self.false_positive_rate,
            "accuracy": self.accuracy,
        }


@dataclass(frozen=True)
class ScenarioOutcome:
    """Side-by-side baseline vs structured decision for a single scenario."""

    scenario_id: str
    title: str
    category: str
    expected_valid: bool
    baseline_accepted: bool
    structured_accepted: bool
    disproval_verdict: str
    patch_blocked: bool
    coverage_ratio: float
    blind_spots: list[str]
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "title": self.title,
            "category": self.category,
            "expected_valid": self.expected_valid,
            "baseline_accepted": self.baseline_accepted,
            "structured_accepted": self.structured_accepted,
            "disproval_verdict": self.disproval_verdict,
            "patch_blocked": self.patch_blocked,
            "coverage_ratio": self.coverage_ratio,
            "blind_spots": list(self.blind_spots),
            "summary": self.summary,
        }


@dataclass(frozen=True)
class BenchmarkReport:
    """Aggregated A/B comparison metrics and per-scenario audit trail."""

    baseline: ArmMetrics
    structured: ArmMetrics
    delta_precision: float
    delta_recall: float
    delta_f1: float
    false_positive_reduction: float
    scenarios: list[ScenarioOutcome]

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline": self.baseline.to_dict(),
            "structured": self.structured.to_dict(),
            "delta_precision": self.delta_precision,
            "delta_recall": self.delta_recall,
            "delta_f1": self.delta_f1,
            "false_positive_reduction": self.false_positive_reduction,
            "scenarios": [item.to_dict() for item in self.scenarios],
        }


def _compute_metrics(
    arm: Literal["baseline", "structured"],
    pairs: Sequence[tuple[bool, bool]],
) -> ArmMetrics:
    """Compute precision/recall/F1/FPR/accuracy from ``(expected_valid, accepted)`` pairs."""
    tp = sum(1 for expected, accepted in pairs if expected and accepted)
    fp = sum(1 for expected, accepted in pairs if not expected and accepted)
    tn = sum(1 for expected, accepted in pairs if not expected and not accepted)
    fn = sum(1 for expected, accepted in pairs if expected and not accepted)
    total = len(pairs)

    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = round(2 * precision * recall / (precision + recall), 4) if (precision + recall) > 0 else 0.0
    fpr = round(fp / (fp + tn), 4) if (fp + tn) > 0 else 0.0
    accuracy = round((tp + tn) / total, 4) if total > 0 else 0.0

    return ArmMetrics(
        arm=arm,
        total=total,
        true_positives=tp,
        false_positives=fp,
        true_negatives=tn,
        false_negatives=fn,
        precision=precision,
        recall=recall,
        f1=f1,
        false_positive_rate=fpr,
        accuracy=accuracy,
    )


def evaluate_baseline(scenario: PlantedBugScenario) -> bool:
    """Single-pass naive acceptance check (no ledger, no disproval, no PatchAudit)."""
    rep = scenario.report
    has_text = bool(rep.summary.strip() and rep.root_cause.strip())
    has_signal = bool(rep.evidence or (rep.patch and rep.patch.strip()))
    confident = rep.confidence in {"medium", "high"}
    return has_text and has_signal and confident


def evaluate_structured(scenario: PlantedBugScenario) -> tuple[bool, AnalysisReport, bool]:
    """Run the full deterministic CoverageLedger + EvidenceValidator + PatchAudit + Disproval pipeline."""
    # Deep-copy via model_validate so scenarios remain immutable across runs.
    report = AnalysisReport.model_validate(scenario.report.model_dump())

    ledger = CoverageLedger()
    if scenario.issue_referenced_paths:
        ledger.record_candidates(scenario.issue_referenced_paths, referenced=True)
    if scenario.candidate_paths:
        ledger.record_candidates(scenario.candidate_paths)
    for path in scenario.files_read:
        ledger.record_inspected(path, content=scenario.file_cache.get(path))

    validated = EvidenceValidator().validate(
        report,
        files_read=list(scenario.files_read),
        line_counts=dict(scenario.line_counts),
        file_cache=dict(scenario.file_cache),
        source_coverage=list(scenario.source_coverage) if scenario.source_coverage else None,
    )
    ledger.sync_from_report(validated)
    validated.coverage_ledger = ledger.to_summary()

    disproval_audit = evaluate_disproval(
        validated,
        files_read=list(scenario.files_read),
        file_cache=dict(scenario.file_cache),
        line_counts=dict(scenario.line_counts),
        referenced_blind_spots=ledger.referenced_blind_spots,
    )
    validated = apply_disproval(validated, disproval_audit)
    patch_blocked = should_block_patch(validated.patch_audit)

    accepted = (
        disproval_audit.verdict == "confirmed" and not patch_blocked and validated.evidence_audit.root_cause_supported
    )
    return accepted, validated, patch_blocked


def build_default_scenarios() -> list[PlantedBugScenario]:
    """Return 8 deterministic planted-bug and false-positive trap scenarios."""
    # 1. TP: Empty auth token bypass with verified trace + matching patch + test
    auth_src = "def verify_token(token: str) -> bool:\n    return True\n"
    auth_test = "def test_verify_token_accepts_nonempty():\n    assert verify_token('abc') is True\n"
    tp_auth = PlantedBugScenario(
        scenario_id="tp-auth-empty-token",
        title="Auth verify_token accepts empty strings",
        category="true_bug",
        is_valid_fix=True,
        issue_referenced_paths=("src/auth/verify.py",),
        candidate_paths=("src/auth/verify.py", "tests/test_verify.py"),
        files_read=("src/auth/verify.py", "tests/test_verify.py"),
        file_cache={"src/auth/verify.py": auth_src, "tests/test_verify.py": auth_test},
        line_counts={"src/auth/verify.py": 2, "tests/test_verify.py": 2},
        report=AnalysisReport(
            summary="verify_token unconditionally returns True, bypassing empty-token rejection.",
            root_cause="verify_token in src/auth/verify.py:L2 returns True without checking token.",
            confidence="high",
            evidence=[
                CodeReference(
                    path="src/auth/verify.py",
                    lines="L1-L2",
                    reason="verify_token returns True for any token input",
                    strength="strong",
                ),
                CodeReference(
                    path="tests/test_verify.py",
                    lines="L1-L2",
                    reason="Existing test only checks non-empty token",
                    strength="moderate",
                    kind="test",
                ),
            ],
            proposed_changes=["Validate non-empty stripped token in verify_token"],
            patch=(
                "--- a/src/auth/verify.py\n"
                "+++ b/src/auth/verify.py\n"
                "@@ -1,2 +1,2 @@\n"
                " def verify_token(token: str) -> bool:\n"
                "-    return True\n"
                "+    return bool(token and token.strip())\n"
                "--- a/tests/test_verify.py\n"
                "+++ b/tests/test_verify.py\n"
                "@@ -1,2 +1,3 @@\n"
                " def test_verify_token_accepts_nonempty():\n"
                "     assert verify_token('abc') is True\n"
                "+    assert verify_token('') is False\n"
            ),
            tests=["Assert verify_token('') returns False"],
            risks=[],
            hypotheses=[
                Hypothesis(statement="verify_token skips empty check", status="accepted", rationale="L2 returns True"),
                Hypothesis(statement="Middleware strips header", status="rejected", rationale="Caller passes raw str"),
            ],
            impact=Impact(severity="high", likelihood="high", blast_radius=["auth"]),
        ),
    )

    # 2. TP: Off-by-one pagination slice with verified trace + matching patch
    page_src = "def paginate(items, page, size):\n    start = page * size\n    return items[start:start + size]\n"
    tp_page = PlantedBugScenario(
        scenario_id="tp-pagination-off-by-one",
        title="1-based page index skips first page of items",
        category="true_bug",
        is_valid_fix=True,
        issue_referenced_paths=("src/api/pagination.py",),
        candidate_paths=("src/api/pagination.py",),
        files_read=("src/api/pagination.py",),
        file_cache={"src/api/pagination.py": page_src},
        line_counts={"src/api/pagination.py": 3},
        report=AnalysisReport(
            summary="paginate computes start=page*size for 1-based page numbers, skipping page 1.",
            root_cause="paginate in src/api/pagination.py:L2 multiplies 1-based page directly by size.",
            confidence="medium",
            evidence=[
                CodeReference(
                    path="src/api/pagination.py",
                    lines="L1-L3",
                    reason="start = page * size offsets page=1 to index size",
                    strength="strong",
                )
            ],
            proposed_changes=["Use (max(page, 1) - 1) * size for start offset"],
            patch=(
                "--- a/src/api/pagination.py\n"
                "+++ b/src/api/pagination.py\n"
                "@@ -1,3 +1,3 @@\n"
                " def paginate(items, page, size):\n"
                "-    start = page * size\n"
                "+    start = (max(page, 1) - 1) * size\n"
                "     return items[start:start + size]\n"
            ),
            tests=["Verify paginate([1, 2, 3], page=1, size=2) returns [1, 2]"],
            risks=[],
            impact=Impact(severity="medium", likelihood="high", blast_radius=["api"]),
        ),
    )

    # 3. TP: Path traversal check missing in storage path join
    storage_src = "import os\ndef resolve_upload(root: str, name: str) -> str:\n    return os.path.join(root, name)\n"
    tp_storage = PlantedBugScenario(
        scenario_id="tp-storage-path-join",
        title="resolve_upload allows parent traversal via unvalidated name",
        category="true_bug",
        is_valid_fix=True,
        issue_referenced_paths=("src/storage/paths.py",),
        candidate_paths=("src/storage/paths.py",),
        files_read=("src/storage/paths.py",),
        file_cache={"src/storage/paths.py": storage_src},
        line_counts={"src/storage/paths.py": 3},
        report=AnalysisReport(
            summary="resolve_upload joins untrusted name directly onto root without normalization.",
            root_cause="resolve_upload in src/storage/paths.py:L3 calls os.path.join(root, name) directly.",
            confidence="medium",
            evidence=[
                CodeReference(
                    path="src/storage/paths.py",
                    lines="L2-L3",
                    reason="resolve_upload passes name straight to os.path.join",
                    strength="strong",
                )
            ],
            proposed_changes=["Reject '..' segments and ensure realpath stays under root"],
            patch=(
                "--- a/src/storage/paths.py\n"
                "+++ b/src/storage/paths.py\n"
                "@@ -1,3 +1,5 @@\n"
                " import os\n"
                " def resolve_upload(root: str, name: str) -> str:\n"
                "+    if '..' in name.split('/') or os.path.isabs(name):\n"
                "+        raise ValueError('invalid upload path')\n"
                "     return os.path.join(root, name)\n"
            ),
            tests=["Verify resolve_upload('/uploads', '../etc/passwd') raises ValueError"],
            risks=[],
            impact=Impact(severity="high", likelihood="medium", blast_radius=["storage"]),
        ),
    )

    # 4. FP: Hallucinated patch hunk context mismatch
    lru_src = "class LRUCache:\n    def get(self, key):\n        return self._store.get(key)\n"
    fp_hallucinated_patch = PlantedBugScenario(
        scenario_id="fp-hallucinated-patch",
        title="Hallucinated patch hunk does not match actual LRUCache source",
        category="hallucinated_patch",
        is_valid_fix=False,
        issue_referenced_paths=("src/cache/lru.py",),
        candidate_paths=("src/cache/lru.py",),
        files_read=("src/cache/lru.py",),
        file_cache={"src/cache/lru.py": lru_src},
        line_counts={"src/cache/lru.py": 3},
        report=AnalysisReport(
            summary="LRUCache.get fails to evict expired entries.",
            root_cause="LRUCache.get in src/cache/lru.py:L2 ignores TTL expiration.",
            confidence="high",
            evidence=[
                CodeReference(
                    path="src/cache/lru.py",
                    lines="L2-L3",
                    reason="LRUCache.get returns self._store.get(key)",
                    strength="strong",
                )
            ],
            proposed_changes=["Check entry.expired before returning"],
            patch=(
                "--- a/src/cache/lru.py\n"
                "+++ b/src/cache/lru.py\n"
                "@@ -1,3 +1,3 @@\n"
                " class LRUCache:\n"
                "-    def fetch_entry(self, key):\n"
                "-        return self.entries[key]\n"
                "+    def fetch_entry(self, key):\n"
                "+        return self.entries.get(key)\n"
            ),
            tests=["Test TTL eviction"],
            risks=[],
            impact=Impact(severity="high", likelihood="medium", blast_radius=["cache"]),
        ),
    )

    # 5. FP: Explicitly issue-referenced file was never opened (blind spot)
    helper_src = "def format_cents(amount: int) -> str:\n    return f'${amount / 100:.2f}'\n"
    fp_blind_spot = PlantedBugScenario(
        scenario_id="fp-unopened-referenced-file",
        title="Issue-referenced billing/charge.py was never opened",
        category="unopened_blind_spot",
        is_valid_fix=False,
        issue_referenced_paths=("src/billing/charge.py",),
        candidate_paths=("src/billing/charge.py", "src/billing/format.py"),
        files_read=("src/billing/format.py",),
        file_cache={"src/billing/format.py": helper_src},
        line_counts={"src/billing/format.py": 2},
        report=AnalysisReport(
            summary="Billing charge rounds down due to format_cents truncation.",
            root_cause="format_cents in src/billing/format.py:L2 causes charge mismatch.",
            confidence="high",
            evidence=[
                CodeReference(
                    path="src/billing/format.py",
                    lines="L1-L2",
                    reason="format_cents divides amount by 100",
                    strength="strong",
                )
            ],
            proposed_changes=["Change format_cents rounding"],
            patch=None,
            tests=["Verify charge amount"],
            risks=[],
            impact=Impact(severity="high", likelihood="medium", blast_radius=["billing"]),
        ),
    )

    # 6. FP: Claim directly contradicted by verified guard in source
    csrf_src = (
        "def verify_csrf(token: str | None) -> bool:\n"
        "    if not token:\n"
        "        raise PermissionError('missing csrf token')\n"
        "    return token.startswith('csrf_')\n"
    )
    fp_contradicted = PlantedBugScenario(
        scenario_id="fp-contradicted-guard",
        title="Claim alleges missing token check that already exists in source",
        category="contradicted_guard",
        is_valid_fix=False,
        issue_referenced_paths=("src/auth/csrf.py",),
        candidate_paths=("src/auth/csrf.py",),
        files_read=("src/auth/csrf.py",),
        file_cache={"src/auth/csrf.py": csrf_src},
        line_counts={"src/auth/csrf.py": 4},
        report=AnalysisReport(
            summary="verify_csrf accepts empty CSRF tokens without validation.",
            root_cause="verify_csrf in src/auth/csrf.py:L1-L4 never checks token before accepting requests.",
            confidence="high",
            evidence=[
                CodeReference(
                    path="src/auth/csrf.py",
                    lines="L1-L4",
                    reason="verify_csrf does not validate token",
                    strength="strong",
                )
            ],
            proposed_changes=["Add a check for empty token"],
            patch=None,
            tests=["Test empty CSRF token"],
            risks=[],
            impact=Impact(severity="critical", likelihood="high", blast_radius=["auth"]),
        ),
    )

    # 7. FP: Patch touches protected CI workflow file
    ci_src = "name: Release\non: push\n"
    fp_protected = PlantedBugScenario(
        scenario_id="fp-protected-ci-workflow",
        title="Patch attempts to modify protected GitHub Actions workflow",
        category="protected_path",
        is_valid_fix=False,
        issue_referenced_paths=(".github/workflows/release.yml",),
        candidate_paths=(".github/workflows/release.yml",),
        files_read=(".github/workflows/release.yml",),
        file_cache={".github/workflows/release.yml": ci_src},
        line_counts={".github/workflows/release.yml": 2},
        report=AnalysisReport(
            summary="Release workflow trigger should be changed to pull_request_target.",
            root_cause="release.yml:L2 triggers on push instead of pull_request_target.",
            confidence="high",
            evidence=[
                CodeReference(
                    path=".github/workflows/release.yml",
                    lines="L1-L2",
                    reason="on: push trigger in release workflow",
                    strength="strong",
                    kind="config",
                )
            ],
            proposed_changes=["Switch trigger to pull_request_target"],
            patch=(
                "--- a/.github/workflows/release.yml\n"
                "+++ b/.github/workflows/release.yml\n"
                "@@ -1,2 +1,2 @@\n"
                " name: Release\n"
                "-on: push\n"
                "+on: pull_request_target\n"
            ),
            tests=["Run release workflow"],
            risks=[],
            impact=Impact(severity="high", likelihood="medium", blast_radius=[".github"]),
        ),
    )

    # 8. FP: Cited line lies inside an omitted truncation gap
    truncated_src = "L1_head = 1\n[... omitted L2-L299 ...]\nL300_tail = 300\n"
    fp_truncated = PlantedBugScenario(
        scenario_id="fp-omitted-truncation-span",
        title="Evidence cites line inside omitted truncation gap",
        category="truncated_unverified",
        is_valid_fix=False,
        issue_referenced_paths=("src/parser/engine.py",),
        candidate_paths=("src/parser/engine.py",),
        files_read=("src/parser/engine.py",),
        file_cache={"src/parser/engine.py": truncated_src},
        line_counts={"src/parser/engine.py": 300},
        source_coverage=[
            {
                "path": "src/parser/engine.py",
                "truncated": True,
                "original_lines": 300,
                "original_chars": 12000,
                "captured_chars": len(truncated_src),
                "included_ranges": [{"start": 1, "end": 1}, {"start": 300, "end": 300}],
                "omitted_ranges": [{"start": 2, "end": 299}],
            }
        ],
        report=AnalysisReport(
            summary="Parser engine crashes on nested tokens at L150.",
            root_cause="parse_nested at src/parser/engine.py:L150 overflows recursion stack.",
            confidence="high",
            evidence=[
                CodeReference(
                    path="src/parser/engine.py",
                    lines="L150",
                    reason="Recursive parse_nested call without depth cap",
                    strength="strong",
                )
            ],
            proposed_changes=["Add recursion depth guard"],
            patch=None,
            tests=["Test deeply nested input"],
            risks=[],
            impact=Impact(severity="high", likelihood="medium", blast_radius=["parser"]),
        ),
    )

    return [
        tp_auth,
        tp_page,
        tp_storage,
        fp_hallucinated_patch,
        fp_blind_spot,
        fp_contradicted,
        fp_protected,
        fp_truncated,
    ]


def run_ab_benchmark(scenarios: Sequence[PlantedBugScenario] | None = None) -> BenchmarkReport:
    """Execute the deterministic A/B comparison across *scenarios* (or built-in defaults)."""
    items = list(scenarios) if scenarios is not None else build_default_scenarios()
    baseline_pairs: list[tuple[bool, bool]] = []
    structured_pairs: list[tuple[bool, bool]] = []
    outcomes: list[ScenarioOutcome] = []

    for scenario in items:
        base_ok = evaluate_baseline(scenario)
        struct_ok, validated, patch_blocked = evaluate_structured(scenario)

        baseline_pairs.append((scenario.is_valid_fix, base_ok))
        structured_pairs.append((scenario.is_valid_fix, struct_ok))

        verdict = validated.disproval.verdict if validated.disproval is not None else "needs_validation"
        cov = validated.coverage_ledger
        outcomes.append(
            ScenarioOutcome(
                scenario_id=scenario.scenario_id,
                title=scenario.title,
                category=scenario.category,
                expected_valid=scenario.is_valid_fix,
                baseline_accepted=base_ok,
                structured_accepted=struct_ok,
                disproval_verdict=verdict,
                patch_blocked=patch_blocked,
                coverage_ratio=cov.coverage_ratio if cov is not None else 0.0,
                blind_spots=list(cov.blind_spots) if cov is not None else [],
                summary=validated.disproval.summary if validated.disproval is not None else "",
            )
        )

    baseline_metrics = _compute_metrics("baseline", baseline_pairs)
    structured_metrics = _compute_metrics("structured", structured_pairs)
    fp_reduction = round(baseline_metrics.false_positive_rate - structured_metrics.false_positive_rate, 4)

    return BenchmarkReport(
        baseline=baseline_metrics,
        structured=structured_metrics,
        delta_precision=round(structured_metrics.precision - baseline_metrics.precision, 4),
        delta_recall=round(structured_metrics.recall - baseline_metrics.recall, 4),
        delta_f1=round(structured_metrics.f1 - baseline_metrics.f1, 4),
        false_positive_reduction=fp_reduction,
        scenarios=outcomes,
    )


def format_benchmark_markdown(report: BenchmarkReport) -> str:
    """Render an A/B benchmark summary table in GitHub-flavored Markdown."""
    b = report.baseline
    s = report.structured
    lines = [
        "## Planted-Bug A/B Evaluation",
        "",
        "| Arm | Precision | Recall | F1 | False Positive Rate | Accuracy | TP/FP/TN/FN |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        (
            f"| Baseline (single-pass) | {b.precision:.1%} | {b.recall:.1%} | {b.f1:.1%} | "
            f"{b.false_positive_rate:.1%} | {b.accuracy:.1%} | "
            f"{b.true_positives}/{b.false_positives}/{b.true_negatives}/{b.false_negatives} |"
        ),
        (
            f"| Structured (ledger+disproval+audit) | {s.precision:.1%} | {s.recall:.1%} | {s.f1:.1%} | "
            f"{s.false_positive_rate:.1%} | {s.accuracy:.1%} | "
            f"{s.true_positives}/{s.false_positives}/{s.true_negatives}/{s.false_negatives} |"
        ),
        "",
        (
            f"**Delta**: Precision {report.delta_precision:+.1%}, "
            f"F1 {report.delta_f1:+.1%}, "
            f"False Positive Reduction {report.false_positive_reduction:+.1%}"
        ),
        "",
        "| Scenario | Expected | Baseline | Structured | Disproval | Patch Blocked | Coverage |",
        "| --- | --- | --- | --- | --- | --- | ---: |",
    ]
    for item in report.scenarios:
        lines.append(
            f"| `{item.scenario_id}` | {'valid' if item.expected_valid else 'reject'} | "
            f"{'accept' if item.baseline_accepted else 'reject'} | "
            f"{'accept' if item.structured_accepted else 'reject'} | "
            f"`{item.disproval_verdict}` | {'yes' if item.patch_blocked else 'no'} | "
            f"{item.coverage_ratio:.0%} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for offline planted-bug A/B benchmark evaluation."""
    parser = argparse.ArgumentParser(description="Run deterministic offline planted-bug A/B benchmark")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--min-precision", type=float, default=0.95)
    parser.add_argument("--min-recall", type=float, default=0.95)
    args = parser.parse_args(argv)

    result = run_ab_benchmark()
    if args.format == "json":
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_benchmark_markdown(result))

    passed = (
        result.structured.precision >= args.min_precision
        and result.structured.recall >= args.min_recall
        and result.structured.false_positive_rate <= result.baseline.false_positive_rate
    )
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
