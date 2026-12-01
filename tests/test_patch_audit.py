"""Unit tests for deterministic unified-diff PatchAudit scoring and verification."""

from __future__ import annotations

from app.patch_audit import audit_patch, critical_patch_warnings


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
