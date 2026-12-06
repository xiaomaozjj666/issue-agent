"""Tests for planted-bug A/B eval harness and proof-carrying PR body builder."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import httpx

from app.config import Settings
from app.eval_benchmark import (
    build_default_scenarios,
    format_benchmark_markdown,
    run_ab_benchmark,
)
from app.eval_benchmark import main as benchmark_main
from app.github import GitHubClient
from app.github import build_proof_carrying_pr_body as github_build_pr_body
from app.models import (
    AnalysisReport,
    ApplyFixRequest,
    CodeReference,
    CommandExecution,
    CoverageLedgerSummary,
    DisprovalAudit,
    IssueData,
    PatchAudit,
    PatchAuditFinding,
    PatchValidationEvidence,
)
from app.report_generator import (
    VERIFICATION_PROOF_MARKER,
    build_proof_carrying_pr_body,
    build_verification_proof,
)
from app.sessions import SessionManager


def test_ab_benchmark_is_deterministic_and_structured_beats_baseline() -> None:
    first = run_ab_benchmark()
    second = run_ab_benchmark()

    assert first.to_dict() == second.to_dict()
    assert len(first.scenarios) == len(build_default_scenarios()) == 8

    # Structured pipeline eliminates all false positives while preserving full recall
    assert first.structured.precision == 1.0
    assert first.structured.recall == 1.0
    assert first.structured.f1 == 1.0
    assert first.structured.false_positive_rate == 0.0
    assert first.structured.false_positives == 0

    # Baseline naive acceptance lets false positives slip through
    assert first.baseline.false_positives >= 4
    assert first.baseline.false_positive_rate > first.structured.false_positive_rate
    assert first.delta_precision > 0
    assert first.delta_f1 > 0
    assert first.false_positive_reduction > 0

    md = format_benchmark_markdown(first)
    assert "## Planted-Bug A/B Evaluation" in md
    assert "tp-auth-empty-token" in md
    assert "fp-hallucinated-patch" in md


def test_ab_benchmark_cli_modes_and_threshold_gate(capsys) -> None:
    rc_md = benchmark_main(["--format", "markdown"])
    assert rc_md == 0
    assert "Planted-Bug A/B Evaluation" in capsys.readouterr().out

    rc_json = benchmark_main(["--format", "json", "--min-precision", "0.95", "--min-recall", "0.95"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["structured"]["precision"] == 1.0

    # Impossible threshold fails cleanly with exit code 1
    rc_fail = benchmark_main(["--format", "json", "--min-precision", "1.1"])
    assert rc_fail == 1


def _rich_report(*, blocked: bool = False, with_validation: bool = True) -> AnalysisReport:
    findings = (
        [
            PatchAuditFinding(
                rule_id="patch-protected-path",
                group="safety",
                severity="error",
                message="Protected path",
                fix="Remove hunk",
                paths=[".github/workflows/ci.yml"],
            )
        ]
        if blocked
        else []
    )
    validation = (
        PatchValidationEvidence(
            status="passed",
            summary="Before failed, after passed.",
            repository_path="/tmp/repo",
            base_sha="abc1234",
            patch_sha256="0" * 64,
            before_patch=CommandExecution(
                command="pytest -q",
                phase="before_patch",
                status="failed",
                exit_code=1,
                duration_ms=120,
                timeout_seconds=60,
                stderr="AssertionError: expected False for empty token",
            ),
            after_patch=CommandExecution(
                command="pytest -q",
                phase="after_patch",
                status="passed",
                exit_code=0,
                duration_ms=95,
                timeout_seconds=60,
                stdout="1 passed in 0.09s",
            ),
            workspace_cleaned=True,
        )
        if with_validation
        else None
    )
    return AnalysisReport(
        summary="Fix empty token auth bypass.",
        root_cause="verify_token returns True without checking token.",
        confidence="high",
        evidence=[CodeReference(path="src/auth.py", lines="L1-L2", reason="returns True")],
        proposed_changes=["Validate token"],
        patch=(
            "--- a/src/auth.py\n"
            "+++ b/src/auth.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def verify_token(token):\n"
            "-    return True\n"
            "+    return bool(token)\n"
        ),
        tests=["Assert verify_token('') is False", "Assert verify_token('ok') is True"],
        risks=[],
        files_examined=["src/auth.py"],
        patch_audit=PatchAudit(
            applicability="verified",
            files_touched=["src/auth.py"],
            hunk_count=1,
            added_lines=1,
            removed_lines=1,
            has_test_changes=True,
            blast_radius_tier="small",
            review_effort=1,
            findings=findings,
        ),
        patch_validation=validation,
        coverage_ledger=CoverageLedgerSummary(
            files_listed=["src/auth.py", "src/extra.py"],
            files_inspected=["src/auth.py"],
            symbols_queried=["verify_token"],
            blind_spots=["src/extra.py"],
            coverage_ratio=0.5,
            reused_files=["src/auth.py"],
        ),
        disproval=DisprovalAudit(
            verdict="confirmed",
            verified_traces=["src/auth.py:L1-L2"],
            summary="Confirmed with 1 verified trace.",
        ),
    )


def test_proof_carrying_pr_body_includes_all_proof_sections_and_is_idempotent() -> None:
    issue = IssueData(
        owner="acme",
        repo="widget",
        number=42,
        title="Empty token accepted",
        body="",
        labels=["bug"],
        comments=[],
        default_branch="main",
    )
    report = _rich_report(blocked=False, with_validation=True)

    proof = build_verification_proof(report, issue=issue)
    assert VERIFICATION_PROOF_MARKER in proof
    assert "acme/widget#42" in proof
    assert "`PASS`" in proof
    assert "effort=`1/5`" in proof
    assert "Disproval Verdict**: `confirmed`" in proof
    assert "`src/auth.py:L1-L2`" in proof
    assert "Coverage Ledger**: 1/2 inspected (50%)" in proof
    assert "reused=1" in proof
    assert "blind_spots=1 (src/extra.py)" in proof
    assert "Test Validation**: `passed`" in proof
    assert "AssertionError: expected False for empty token" in proof

    body_once = github_build_pr_body("Fixes #42 by rejecting blank tokens.", report, issue=issue)
    assert body_once.startswith("Fixes #42")
    assert body_once.count(VERIFICATION_PROOF_MARKER) == 1

    # Idempotent: applying twice does not duplicate proof
    body_twice = build_proof_carrying_pr_body(body_once, report, issue=issue)
    assert body_twice == body_once

    # None report returns cleaned base body; empty base body returns proof directly
    assert build_proof_carrying_pr_body("Base only", None) == "Base only"
    assert build_proof_carrying_pr_body("", report).startswith(VERIFICATION_PROOF_MARKER)


def test_proof_carrying_pr_body_handles_blocked_unverified_and_minimal_reports() -> None:
    blocked_report = _rich_report(blocked=True, with_validation=False)
    blocked_report.disproval = DisprovalAudit(
        verdict="rejected",
        contradictions=["Protected workflow modified"],
        summary="Rejected",
    )
    proof_blocked = build_verification_proof(blocked_report, max_test_excerpt_chars=30)
    assert "`BLOCKED`" in proof_blocked
    assert "patch-protected-path" in proof_blocked
    assert "contradiction: Protected workflow modified" in proof_blocked
    assert "Test Plan" in proof_blocked

    # Minimal report without optional audits or tests
    minimal = AnalysisReport(
        summary="Minimal",
        root_cause="Unknown",
        confidence="low",
        evidence=[],
        proposed_changes=[],
        tests=[],
        risks=[],
        disproval=DisprovalAudit(verdict="needs_validation", unresolved_facts=["Missing source trace"]),
    )
    proof_min = build_verification_proof(minimal)
    assert "PatchAudit**: `not_run`" in proof_min
    assert "unresolved: Missing source trace" in proof_min
    assert "Test Plan**: none specified" in proof_min

    # No disproval at all
    minimal.disproval = None
    assert "Disproval Verdict**: `not_run`" in build_verification_proof(minimal)


async def test_github_client_create_pull_request_supports_verification_proof() -> None:
    captured_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(payload["body"])
        return httpx.Response(201, json={"html_url": "https://github.com/acme/widget/pull/77", "number": 77})

    async with GitHubClient("tok", write_enabled=True) as gh:
        gh._client = httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
        res = await gh.create_pull_request(
            "acme",
            "widget",
            "fix/token",
            "main",
            "Fix token validation",
            "Fixes #42",
            verification_proof="### Verification Proof\n- PatchAudit: PASS",
        )
    assert res["number"] == 77
    assert "Fixes #42" in captured_bodies[0]
    assert "### Verification Proof" in captured_bodies[0]


async def test_apply_fix_auto_attaches_verification_proof_to_pr_body(monkeypatch) -> None:
    import app.services as services_module

    recorded_bodies: list[str] = []

    class _CaptureGH:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        get_branch_sha = AsyncMock(return_value="a" * 40)
        create_branch = AsyncMock(return_value={})
        create_or_update_file = AsyncMock(return_value={})

        async def create_pull_request(self, owner, repo, branch, base, title, body):
            recorded_bodies.append(body)
            return {"pr_url": f"https://github.com/{owner}/{repo}/pull/12", "number": 12}

    manager = SessionManager()
    session = await manager.create("https://github.com/acme/widget/issues/42")
    session.issue = IssueData(
        owner="acme",
        repo="widget",
        number=42,
        title="Empty token accepted",
        body="",
        labels=["bug"],
        comments=[],
        default_branch="main",
    )
    session.status = "completed"
    session.report = _rich_report()
    await manager.save(session)
    await manager.save_pr_proposal(
        session.session_id,
        {
            "branch": "fix/issue-42",
            "title": "Fix empty token bypass",
            "body": "Rejects blank auth tokens.",
            "changes": [
                {"path": "src/auth.py", "message": "fix auth", "content": "def verify_token(t): return bool(t)\n"}
            ],
        },
    )

    monkeypatch.setattr(services_module, "GitHubClient", lambda *a, **k: _CaptureGH())
    settings = Settings(openai_api_key="k", write_mode=True, github_token="gh-tok")
    resp = await services_module.apply_fix(
        session.session_id,
        ApplyFixRequest(confirm=True),
        settings=settings,
        session_mgr=manager,
    )

    assert resp.pr_url.endswith("/pull/12")
    assert len(recorded_bodies) == 1
    assert "Rejects blank auth tokens." in recorded_bodies[0]
    assert VERIFICATION_PROOF_MARKER in recorded_bodies[0]
    assert "Disproval Verdict**: `confirmed`" in recorded_bodies[0]
