"""Unit tests for deterministic unified-diff PatchAudit scoring and verification."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from app.config import Settings
from app.models import AnalysisReport, CodeReference, PatchAudit, PatchAuditFinding
from app.patch_audit import (
    PATCH_AUDIT_RULE_COUNT,
    PATCH_AUDIT_RULE_GROUPS,
    audit_patch,
    critical_patch_warnings,
    format_patch_audit_feedback,
    should_block_patch,
)
from app.report_generator import ReportGenerator
from app.reviewer import _build_review_context
from app.tools import ToolExecutor


def test_audit_patch_returns_none_for_missing_or_blank() -> None:
    assert audit_patch(None, files_read=[]) is None
    assert audit_patch("   \n  ", files_read=[]) is None
    assert critical_patch_warnings(None) == []


def test_matching_small_hunk_is_verified_small_effort_1() -> None:
    source = "def add(a, b):\n    return a - b\n"
    patch = (
        "--- a/src/math_utils.py\n"
        "+++ b/src/math_utils.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def add(a, b):\n"
        "-    return a - b\n"
        "+    return a + b\n"
    )

    audit = audit_patch(patch, files_read=["src/math_utils.py"], file_cache={"src/math_utils.py": source})

    assert audit is not None
    assert audit.applicability == "verified"
    assert audit.files_touched == ["src/math_utils.py"]
    assert audit.hunk_count == 1
    assert audit.added_lines == 1
    assert audit.removed_lines == 1
    assert audit.unread_files == []
    assert audit.protected_paths == []
    assert audit.security_sensitive is False
    assert audit.has_test_changes is False
    assert audit.blast_radius_tier == "small"
    assert audit.review_effort == 1
    assert critical_patch_warnings(audit) == []


def test_shifted_line_number_matching_real_source_still_verifies() -> None:
    source = "# header\n# comment\ndef parse(v):\n    return v\n"
    patch = (
        "--- a/src/parser.py\n"
        "+++ b/src/parser.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def parse(v):\n"
        "-    return v\n"
        "+    return v.strip()\n"
    )
    audit = audit_patch(patch, files_read=["src/parser.py"], file_cache={"src/parser.py": source})
    assert audit is not None
    assert audit.applicability == "verified"


def test_hallucinated_context_is_flagged_as_mismatch() -> None:
    source = "def real_impl():\n    return 42\n"
    patch = (
        "--- a/src/core.py\n"
        "+++ b/src/core.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def nonexistent_func():\n"
        "-    return 0\n"
        "+    return 1\n"
    )

    audit = audit_patch(patch, files_read=["src/core.py"], file_cache={"src/core.py": source})

    assert audit is not None
    assert audit.applicability == "mismatch"
    assert any("do not match" in w for w in audit.warnings)
    assert any("do not match" in w for w in critical_patch_warnings(audit))


def test_broken_and_empty_diffs_are_invalid_diff() -> None:
    for broken in (
        "This is not a diff at all.",
        "--- a/src/a.py\n+++ b/src/a.py\n",
        "@@ -1 +1 @@\n-old\n+new\n",
        "--- a/src/a.py\n+++ b/src/a.py\n@@ -1,2 +1,2 @@\n-old\n+new\ngarbage line without prefix\n",
    ):
        audit = audit_patch(broken, files_read=["src/a.py"], file_cache={"src/a.py": "old\n"})
        assert audit is not None
        assert audit.applicability == "invalid_diff"
        assert critical_patch_warnings(audit)


def test_protected_workflow_path_flagged_and_high_blast() -> None:
    workflow = "name: CI\non: push\n"
    patch = (
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "@@ -1,2 +1,2 @@\n"
        " name: CI\n"
        "-on: push\n"
        "+on: pull_request_target\n"
    )

    audit = audit_patch(
        patch,
        files_read=[".github/workflows/ci.yml"],
        file_cache={".github/workflows/ci.yml": workflow},
    )

    assert audit is not None
    assert audit.protected_paths == [".github/workflows/ci.yml"]
    assert audit.security_sensitive is True
    assert audit.blast_radius_tier == "large"
    assert any("protected path" in w for w in audit.warnings)
    assert any("protected path" in w for w in critical_patch_warnings(audit))


def test_unread_file_flagged_but_new_file_allowed() -> None:
    patch = (
        "diff --git a/src/uninspected.py b/src/uninspected.py\n"
        "--- a/src/uninspected.py\n"
        "+++ b/src/uninspected.py\n"
        "@@ -1 +1 @@\n"
        "-a = 1\n"
        "+a = 2\n"
        "diff --git a/tests/test_new.py b/tests/test_new.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/tests/test_new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_ok():\n"
        "+    assert True\n"
    )

    audit = audit_patch(patch, files_read=[], file_cache={})

    assert audit is not None
    assert audit.unread_files == ["src/uninspected.py"]
    assert "tests/test_new.py" not in audit.unread_files
    assert audit.has_test_changes is True
    assert audit.applicability == "unverified"
    assert any("not read during investigation" in w for w in critical_patch_warnings(audit))


def test_multi_module_auth_change_without_tests_scores_large_effort_5() -> None:
    patch = (
        "diff --git a/src/auth/login.py b/src/auth/login.py\n"
        "--- a/src/auth/login.py\n"
        "+++ b/src/auth/login.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def verify_token(token):\n"
        "-    return True\n"
        "+    return bool(token)\n"
        "diff --git a/src/billing/charge.py b/src/billing/charge.py\n"
        "--- a/src/billing/charge.py\n"
        "+++ b/src/billing/charge.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def charge(amount):\n"
        "-    return amount\n"
        "+    return max(amount, 0)\n"
        "diff --git a/src/orders/submit.py b/src/orders/submit.py\n"
        "--- a/src/orders/submit.py\n"
        "+++ b/src/orders/submit.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def submit(order):\n"
        "-    return order\n"
        "+    return order or {}\n"
    )
    cache = {
        "src/auth/login.py": "def verify_token(token):\n    return True\n",
        "src/billing/charge.py": "def charge(amount):\n    return amount\n",
        "src/orders/submit.py": "def submit(order):\n    return order\n",
    }

    audit = audit_patch(patch, files_read=list(cache), file_cache=cache)

    assert audit is not None
    assert audit.applicability == "verified"
    assert audit.security_sensitive is True
    assert audit.has_test_changes is False
    assert audit.blast_radius_tier == "large"
    assert audit.review_effort == 5
    assert any("without accompanying test changes" in w for w in audit.warnings)


def test_omitted_span_in_sampled_source_is_unverified_not_mismatch() -> None:
    sampled = "line1\n[... omitted L2-L99 ...]\nline100\n"
    patch = "--- a/src/big.py\n+++ b/src/big.py\n@@ -50,2 +50,2 @@\n middle_ctx\n-middle_old\n+middle_new\n"
    audit = audit_patch(patch, files_read=["src/big.py"], file_cache={"src/big.py": sampled})
    assert audit is not None
    assert audit.applicability == "unverified"


def test_deleted_file_and_pure_insertion_and_medium_tier() -> None:
    patch = (
        "diff --git a/src/old.py b/src/old.py\n"
        "deleted file mode 100644\n"
        "--- a/src/old.py\n"
        "+++ /dev/null\n"
        "@@ -1,1 +0,0 @@\n"
        "-legacy = 1\n"
        "\\ No newline at end of file\n"
        "diff --git a/src/util.py b/src/util.py\n"
        "--- a/src/util.py\n"
        "+++ b/src/util.py\n"
        "@@ -1,0 +2,2 @@\n"
        "+# added\n"
        "+x = 1\n"
    )
    cache = {"src/old.py": "legacy = 1\n", "src/util.py": "a = 0\n"}
    audit = audit_patch(patch, files_read=list(cache), file_cache=cache)
    assert audit is not None
    assert audit.applicability == "verified"
    assert audit.blast_radius_tier == "medium"
    assert audit.files_touched == ["src/old.py", "src/util.py"]


def test_pure_insertion_out_of_range_and_new_file_only_verified() -> None:
    new_only = "--- /dev/null\n+++ b/tests/test_added.py\n@@ -0,0 +1,2 @@\n+def test_x():\n+    assert 1\n"
    audit_new = audit_patch(new_only, files_read=[], file_cache={})
    assert audit_new is not None
    assert audit_new.applicability == "verified"
    assert audit_new.has_test_changes is True

    bad_insert = "--- a/src/a.py\n+++ b/src/a.py\n@@ -99,0 +100,1 @@\n+x = 1\n"
    audit_bad = audit_patch(bad_insert, files_read=["src/a.py"], file_cache={"src/a.py": "line1\n"})
    assert audit_bad is not None
    assert audit_bad.applicability == "mismatch"

    # Blank line with stripped leading space inside a hunk parses cleanly
    blank_ctx = (
        '--- "a/src/a.py"\t2026-01-01\n+++ "b/src/a.py"\t2026-01-01\n@@ -1,3 +1,3 @@\n a = 1\n\n-b = 2\n+b = 3\n'
    )
    audit_blank = audit_patch(blank_ctx, files_read=["src/a.py"], file_cache={"src/a.py": "a = 1\n\nb = 2\n"})
    assert audit_blank is not None
    assert audit_blank.applicability == "verified"


def test_rule_inventory_and_every_finding_has_actionable_fix() -> None:
    all_rules = [rule for rules in PATCH_AUDIT_RULE_GROUPS.values() for rule in rules]
    assert len(all_rules) == len(set(all_rules))
    assert PATCH_AUDIT_RULE_COUNT == len(all_rules) == 7

    # Exercise every rule across representative audits
    audits = [
        audit_patch("not a diff", files_read=["src/a.py"], file_cache={"src/a.py": "x = 1\n"}),
        audit_patch(
            "--- a/src/core.py\n+++ b/src/core.py\n@@ -1 +1 @@\n-missing\n+fixed\n",
            files_read=["src/core.py"],
            file_cache={"src/core.py": "actual = 1\n"},
        ),
        audit_patch(
            "--- a/src/big.py\n+++ b/src/big.py\n@@ -50 +50 @@\n-old\n+new\n",
            files_read=["src/big.py"],
            file_cache={"src/big.py": "line1\n[... omitted L2-L99 ...]\nline100\n"},
        ),
        audit_patch(
            "--- a/.github/workflows/ci.yml\n"
            "+++ b/.github/workflows/ci.yml\n"
            "@@ -1 +1 @@\n-on: push\n+on: pull_request_target\n",
            files_read=[],
            file_cache={},
        ),
        audit_patch(
            "--- a/src/util.py\n+++ b/src/util.py\n@@ -1 +1 @@\n-eval(x)\n+safe(x)\n",
            files_read=["src/util.py"],
            file_cache={"src/util.py": "eval(x)\n"},
        ),
    ]

    seen_rules: set[str] = set()
    for audit in audits:
        assert audit is not None
        for finding in audit.findings:
            assert finding.group in PATCH_AUDIT_RULE_GROUPS
            assert finding.rule_id in PATCH_AUDIT_RULE_GROUPS[finding.group]
            assert finding.message.strip()
            assert finding.fix.strip()
            seen_rules.add(finding.rule_id)

    assert seen_rules == set(all_rules)


def test_should_block_patch_decision_gate_policy_matrix() -> None:
    err = PatchAuditFinding(
        rule_id="patch-context-mismatch",
        group="applicability",
        severity="error",
        message="Context mismatch",
        fix="Copy exact lines",
        paths=["src/a.py"],
    )
    warn = PatchAuditFinding(
        rule_id="patch-missing-tests",
        group="coverage",
        severity="warning",
        message="Missing tests",
        fix="Add regression test",
        paths=["src/a.py"],
    )

    assert should_block_patch(None) is False
    assert should_block_patch([]) is False
    assert should_block_patch([], strict_all=True) is False

    # Warning-only: advisory by default, blocked under strict_all
    assert should_block_patch([warn]) is False
    assert should_block_patch([warn], strict_errors=True, strict_all=False) is False
    assert should_block_patch([warn], strict_errors=False, strict_all=True) is True
    assert should_block_patch([warn], strict_all=True) is True

    # Error findings: blocked by default, bypassed only when both strict flags are False
    assert should_block_patch([err]) is True
    assert should_block_patch([err, warn]) is True
    assert should_block_patch([err], strict_errors=False, strict_all=False) is False
    assert should_block_patch([err], strict_errors=False, strict_all=True) is True

    # Also accepts PatchAudit directly
    clean_audit = PatchAudit(applicability="verified")
    assert should_block_patch(clean_audit) is False
    blocked_audit = PatchAudit(applicability="mismatch", findings=[err])
    assert should_block_patch(blocked_audit) is True
    assert should_block_patch(blocked_audit, strict_errors=False) is False


def test_legacy_patch_audit_json_without_findings_remains_compatible() -> None:
    legacy = {
        "applicability": "invalid_diff",
        "files_touched": ["src/a.py"],
        "hunk_count": 0,
        "added_lines": 0,
        "removed_lines": 0,
        "unread_files": [],
        "protected_paths": [],
        "security_sensitive": False,
        "has_test_changes": False,
        "blast_radius_tier": "small",
        "review_effort": 2,
        "warnings": ["Patch is not a valid unified diff and may not apply cleanly."],
    }
    restored = PatchAudit.model_validate(legacy)
    assert restored.findings == []
    assert critical_patch_warnings(restored) == ["Patch is not a valid unified diff and may not apply cleanly."]
    assert format_patch_audit_feedback(restored) == ""


def test_format_patch_audit_feedback_filters_by_severity() -> None:
    assert format_patch_audit_feedback(None) == ""
    source = "def add(a, b):\n    return a - b\n"
    patch = (
        "--- a/src/math_utils.py\n"
        "+++ b/src/math_utils.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def add(a, b):\n"
        "-    return a - b\n"
        "+    return a + b\n"
    )
    audit = audit_patch(patch, files_read=["src/math_utils.py"], file_cache={"src/math_utils.py": source})
    assert audit is not None
    # Only warning (patch-missing-tests): default error-only feedback is empty
    assert format_patch_audit_feedback(audit) == ""
    with_warnings = format_patch_audit_feedback(audit, include_warnings=True)
    assert "[warning] patch-missing-tests" in with_warnings
    assert "Fix:" in with_warnings


async def test_report_generator_retries_blocked_patch_with_fix_directives(
    fake_client, fake_response, make_issue
) -> None:
    bad_payload = json.dumps(
        {
            "summary": "Parser bug",
            "root_cause": "parse fails at src/parser.py:L2",
            "confidence": "medium",
            "evidence": [{"path": "src/parser.py", "lines": "L2", "reason": "returns raw value"}],
            "proposed_changes": ["Strip parsed value"],
            "patch": (
                "--- a/src/parser.py\n+++ b/src/parser.py\n@@ -1,2 +1,2 @@\n"
                " def wrong_fn():\n-    return 0\n+    return 1\n"
            ),
            "tests": ["Add regression test"],
            "risks": [],
        }
    )
    fixed_payload = json.dumps(
        {
            "summary": "Parser bug",
            "root_cause": "parse fails at src/parser.py:L2",
            "confidence": "medium",
            "evidence": [{"path": "src/parser.py", "lines": "L2", "reason": "returns raw value"}],
            "proposed_changes": ["Strip parsed value"],
            "patch": (
                "--- a/src/parser.py\n+++ b/src/parser.py\n@@ -1,2 +1,2 @@\n"
                " def parse(item):\n-    return item\n+    return item.strip()\n"
            ),
            "tests": ["Add regression test"],
            "risks": [],
        }
    )
    settings = Settings(openai_api_key="test-key", max_report_retries=2, language="en")
    client = fake_client([fake_response(content=bad_payload), fake_response(content=fixed_payload)])
    executor = ToolExecutor(MagicMock(), settings, make_issue(), ["src/parser.py"])
    executor._file_cache["src/parser.py"] = "def parse(item):\n    return item\n"
    executor.files_read.append("src/parser.py")

    metrics: dict = {}
    report = await ReportGenerator(settings, client).generate(
        [{"role": "user", "content": "investigate"}], executor, metrics
    )

    assert len(client.chat.completions.calls) == 2
    assert metrics["model_retries"] == 1
    retry_prompt = str(client.chat.completions.calls[1]["messages"][-1]["content"])
    assert "patch-context-mismatch" in retry_prompt
    assert "Fix:" in retry_prompt
    assert "src/parser.py" in retry_prompt
    assert report.patch_audit is not None
    assert report.patch_audit.applicability == "verified"
    assert should_block_patch(report.patch_audit) is False


async def test_report_generator_degrades_gracefully_when_patch_remains_blocked_on_last_attempt(
    fake_client, fake_response, make_issue
) -> None:
    bad_payload = json.dumps(
        {
            "summary": "Parser bug",
            "root_cause": "parse fails",
            "confidence": "medium",
            "evidence": [{"path": "src/parser.py", "lines": "L1", "reason": "returns raw value"}],
            "proposed_changes": ["Fix parser"],
            "patch": "this is not a unified diff",
            "tests": ["Add test"],
            "risks": [],
        }
    )
    settings = Settings(openai_api_key="test-key", max_report_retries=2, language="en")
    client = fake_client([fake_response(content=bad_payload), fake_response(content=bad_payload)])
    executor = ToolExecutor(MagicMock(), settings, make_issue(), ["src/parser.py"])
    executor._file_cache["src/parser.py"] = "def parse(item):\n    return item\n"
    executor.files_read.append("src/parser.py")

    report = await ReportGenerator(settings, client).generate([], executor)
    assert len(client.chat.completions.calls) == 2
    assert report.patch_audit is not None
    assert report.patch_audit.applicability == "invalid_diff"
    assert should_block_patch(report.patch_audit) is True
    assert any(f.rule_id == "patch-invalid-diff" and f.fix for f in report.patch_audit.findings)


def test_review_context_includes_patch_audit_fix_directives(make_issue) -> None:
    source = "def parse(item):\n    return item\n"
    report = AnalysisReport(
        summary="Parser bug",
        root_cause="Missing strip",
        confidence="medium",
        evidence=[CodeReference(path="src/parser.py", lines="L2", reason="Returns raw item")],
        proposed_changes=["Strip item"],
        patch="--- a/src/parser.py\n+++ b/src/parser.py\n@@ -1,2 +1,2 @@\n def nope():\n-    return 0\n+    return 1\n",
        tests=["Add regression test"],
        risks=[],
    )
    report.patch_audit = audit_patch(report.patch, files_read=["src/parser.py"], file_cache={"src/parser.py": source})

    context = _build_review_context(make_issue(), report, {"src/parser.py": source}, ["src/parser.py"], 16_000)
    assert "PATCH AUDIT REMEDIATION DIRECTIVES" in context
    assert "patch-context-mismatch" in context
    assert "Fix:" in context
