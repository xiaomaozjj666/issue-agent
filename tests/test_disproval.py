"""Comprehensive tests for 3-state adversarial Disproval verifier and ReviewerAgent wiring."""

from __future__ import annotations

import json

from app.config import Settings
from app.disproval import apply_disproval, evaluate_disproval, format_disproval_summary
from app.models import (
    AnalysisReport,
    CodeReference,
    CoverageLedgerSummary,
    Hypothesis,
    Impact,
    PatchAudit,
    SourceCoverage,
)
from app.reviewer import ReviewerAgent, _build_review_context


def _base_report(**overrides) -> AnalysisReport:
    data = {
        "summary": "verify_token bypasses empty check.",
        "root_cause": "verify_token at src/auth.py:L2 returns True without checking token.",
        "confidence": "high",
        "evidence": [
            CodeReference(
                path="src/auth.py",
                lines="L1-L2",
                reason="verify_token returns True directly",
                strength="strong",
            )
        ],
        "proposed_changes": ["Reject empty tokens"],
        "patch": None,
        "tests": ["Assert verify_token('') is False"],
        "risks": [],
        "impact": Impact(severity="critical", likelihood="high", blast_radius=["auth"]),
    }
    data.update(overrides)
    return AnalysisReport(**data)


def test_disproval_confirmed_with_concrete_verified_trace() -> None:
    report = _base_report()
    cache = {"src/auth.py": "def verify_token(token):\n    return True\n"}
    audit = evaluate_disproval(
        report,
        files_read=["src/auth.py"],
        file_cache=cache,
        line_counts={"src/auth.py": 2},
    )

    assert audit.verdict == "confirmed"
    assert audit.verified_traces == ["src/auth.py:L1-L2"]
    assert audit.unresolved_facts == []
    assert audit.contradictions == []
    assert audit.capped_confidence is None
    assert audit.capped_severity is None

    applied = apply_disproval(report, audit)
    assert applied.confidence == "high"
    assert applied.impact is not None and applied.impact.severity == "critical"
    assert "verdict=confirmed" in format_disproval_summary(audit)
    assert format_disproval_summary(None) == ""
    from app.disproval import _window_around_lines

    assert _window_around_lines("a\nb\n", None) == "a\nb\n"


def test_disproval_needs_validation_caps_confidence_and_severity_for_missing_lines_or_omitted_span() -> None:
    # Case 1: Missing evidence entirely
    empty_report = _base_report(evidence=[])
    audit_empty = evaluate_disproval(empty_report, files_read=["src/auth.py"], file_cache={"src/auth.py": "x=1\n"})
    assert audit_empty.verdict == "needs_validation"
    assert audit_empty.unresolved_facts
    assert audit_empty.capped_confidence == "low"
    assert audit_empty.capped_severity == "medium"
    apply_disproval(empty_report, audit_empty)
    assert empty_report.confidence == "low"
    assert empty_report.impact is not None and empty_report.impact.severity == "medium"

    # Case 2: Evidence omits line numbers
    no_lines = _base_report(evidence=[CodeReference(path="src/auth.py", lines=None, reason="file check")])
    audit_no_lines = evaluate_disproval(no_lines, files_read=["src/auth.py"], file_cache={"src/auth.py": "x=1\n"})
    assert audit_no_lines.verdict == "needs_validation"
    assert any("omits line numbers" in f for f in audit_no_lines.unresolved_facts)

    # Case 3: Cache missing for file
    missing_cache = _base_report()
    audit_no_cache = evaluate_disproval(missing_cache, files_read=["src/auth.py"], file_cache={})
    assert audit_no_cache.verdict == "needs_validation"
    assert any("unavailable in cache" in f for f in audit_no_cache.unresolved_facts)

    # Case 4: Cited line lies inside omitted truncation span
    omitted_report = _base_report(
        evidence=[CodeReference(path="src/big.py", lines="L150", reason="verify_token bug")],
        source_coverage=[
            SourceCoverage(
                path="src/big.py",
                truncated=True,
                original_lines=300,
                original_chars=5000,
                captured_chars=100,
            )
        ],
    )
    omitted_audit = evaluate_disproval(
        omitted_report,
        files_read=["src/big.py"],
        file_cache={"src/big.py": "head = 1\n[... omitted L2-L299 ...]\ntail = 300\n"},
        line_counts={"src/big.py": 300},
    )
    assert omitted_audit.verdict == "needs_validation"
    assert any("omitted/empty span" in f for f in omitted_audit.unresolved_facts)
    assert "Unresolved fact:" in format_disproval_summary(omitted_audit)


def test_disproval_needs_validation_for_weak_alignment_blind_spots_open_hypothesis_and_unverified_patch() -> None:
    report = _base_report(
        evidence=[
            CodeReference(
                path="src/auth.py",
                lines="L1-L2",
                reason="verify_token returns True",
                strength="strong",
            ),
            CodeReference(
                path="src/other.py",
                lines="L1",
                reason="unrelated_symbol mismatch",
                strength="weak",
            ),
        ],
        hypotheses=[Hypothesis(statement="Race condition in worker pool", status="open", rationale="not yet tested")],
        patch_audit=PatchAudit(applicability="unverified", unread_files=["src/unread.py"]),
    )
    audit = evaluate_disproval(
        report,
        files_read=["src/auth.py", "src/other.py"],
        file_cache={"src/auth.py": "def verify_token(token):\n    return True\n", "src/other.py": "x = 1\n"},
        line_counts={"src/auth.py": 2, "src/other.py": 1},
        referenced_blind_spots=["src/unopened_ref.py"],
    )

    assert audit.verdict == "needs_validation"
    assert audit.verified_traces == ["src/auth.py:L1-L2"]
    assert audit.capped_confidence == "medium"
    assert audit.capped_severity == "medium"
    joined = "\n".join(audit.unresolved_facts)
    assert "weak alignment" in joined
    assert "could not be verified" in joined
    assert "uninspected file(s): src/unread.py" in joined
    assert "never opened: src/unopened_ref.py" in joined
    assert "Open hypothesis" in joined

    # When enforce_caps=False, confidence/severity stay untouched
    apply_disproval(report, audit, enforce_caps=False)
    assert report.confidence == "high"
    # When enforce_caps=True, confidence & severity are capped
    apply_disproval(report, audit, enforce_caps=True)
    assert report.confidence == "medium"
    assert report.impact is not None and report.impact.severity == "medium"


def test_disproval_rejected_on_source_contradictions_and_patch_mismatch() -> None:
    # 1. Negated guard contradiction ("never checks token" when source explicitly guards token)
    guard_src = (
        "def verify_csrf(token: str | None) -> bool:\n"
        "    if not token:\n"
        "        raise PermissionError('missing token')\n"
        "    return token.startswith('ok_')\n"
    )
    neg_report = _base_report(
        root_cause="verify_csrf never checks token before accepting.",
        evidence=[CodeReference(path="src/csrf.py", lines="L1-L4", reason="missing validation for token")],
    )
    neg_audit = evaluate_disproval(
        neg_report,
        files_read=["src/csrf.py"],
        file_cache={"src/csrf.py": guard_src},
        line_counts={"src/csrf.py": 4},
    )
    assert neg_audit.verdict == "rejected"
    assert any("explicit guard" in c for c in neg_audit.contradictions)
    assert neg_audit.capped_confidence == "low"
    assert neg_audit.capped_severity == "low"
    apply_disproval(neg_report, neg_audit)
    assert neg_report.confidence == "low"
    assert neg_report.impact is not None and neg_report.impact.severity == "low"
    assert "Contradiction:" in format_disproval_summary(neg_audit)

    # 2. Unconditional return contradiction
    uncond_report = _base_report(
        root_cause="verify_csrf unconditionally returns True on all inputs.",
        evidence=[CodeReference(path="src/csrf.py", lines="L1-L4", reason="always returns True")],
    )
    uncond_audit = evaluate_disproval(
        uncond_report,
        files_read=["src/csrf.py"],
        file_cache={"src/csrf.py": guard_src},
        line_counts={"src/csrf.py": 4},
    )
    assert uncond_audit.verdict == "rejected"
    assert any("unconditionally returns" in c for c in uncond_audit.contradictions)

    # 3. Backticked nonexistent call/raise contradiction
    call_report = _base_report(
        root_cause="verify_csrf calls `nonexistent_validator` and raises `GhostError`.",
        evidence=[CodeReference(path="src/csrf.py", lines="L1-L4", reason="calls `nonexistent_validator`")],
    )
    call_audit = evaluate_disproval(
        call_report,
        files_read=["src/csrf.py"],
        file_cache={"src/csrf.py": guard_src},
        line_counts={"src/csrf.py": 4},
    )
    assert call_audit.verdict == "rejected"
    assert any("nonexistent_validator" in c for c in call_audit.contradictions)

    # 4. Unread cited file, out-of-bounds line, patch mismatch, all hypotheses rejected
    bad_meta = _base_report(
        evidence=[
            CodeReference(path="src/never_read.py", lines="L1", reason="fabricated"),
            CodeReference(path="src/csrf.py", lines="L99", reason="out of bounds"),
        ],
        patch_audit=PatchAudit(applicability="mismatch"),
        hypotheses=[Hypothesis(statement="H1", status="rejected", rationale="false")],
    )
    meta_audit = evaluate_disproval(
        bad_meta,
        files_read=["src/csrf.py"],
        file_cache={"src/csrf.py": guard_src},
        line_counts={"src/csrf.py": 4},
    )
    assert meta_audit.verdict == "rejected"
    assert len(meta_audit.contradictions) >= 4


async def test_reviewer_integrates_disproval_and_preserves_coverage_ledger(
    fake_client, fake_response, make_issue
) -> None:
    ledger = CoverageLedgerSummary(
        files_listed=["src/parser.py"],
        files_inspected=["src/parser.py"],
        coverage_ratio=1.0,
    )
    base = AnalysisReport(
        summary="Parser bug",
        root_cause="parse in src/parser.py:L2 dereferences tokens[0].",
        confidence="high",
        evidence=[CodeReference(path="src/parser.py", lines="L2", reason="tokens[0] indexing")],
        proposed_changes=["Check empty tokens"],
        patch=None,
        tests=["Test parse([])"],
        risks=[],
        coverage_ledger=ledger,
    )
    pre_audit = evaluate_disproval(
        base,
        files_read=["src/parser.py"],
        file_cache={"src/parser.py": "def parse(tokens):\n    return tokens[0]\n"},
        line_counts={"src/parser.py": 2},
    )
    base.disproval = pre_audit

    # Review context exposes DISPROVAL PRE-CHECK
    ctx = _build_review_context(
        make_issue(),
        base,
        {"src/parser.py": "def parse(tokens):\n    return tokens[0]\n"},
        ["src/parser.py"],
        8_000,
    )
    assert "DISPROVAL PRE-CHECK" in ctx

    # Reviewer finding refuting the claim triggers rejected 3-state verdict and caps confidence to low
    payload = json.dumps(
        {
            "verdict": "revised",
            "summary": "Claim refuted: issue is already fixed in source.",
            "findings": ["The reported bug is already fixed and contradicted by verified source."],
            "report": base.model_dump(exclude={"coverage_ledger", "disproval", "review_audit"}),
        }
    )
    reviewer = ReviewerAgent(Settings(openai_api_key="k", language="en"), fake_client([fake_response(content=payload)]))
    outcome = await reviewer.review(
        issue=make_issue(),
        report=base,
        file_cache={"src/parser.py": "def parse(tokens):\n    return tokens[0]\n"},
        files_read=["src/parser.py"],
        line_counts={"src/parser.py": 2},
    )

    assert outcome.report.coverage_ledger == ledger
    assert outcome.report.disproval is not None
    assert outcome.report.disproval.verdict == "rejected"
    assert outcome.report.confidence == "low"
