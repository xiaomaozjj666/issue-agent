"""Comprehensive tests for structure-aware tool output compression and byte-for-byte error preservation."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

from app.config import Settings
from app.models import IssueData, SourceFile
from app.source_context import bound_text_head_tail, bound_tool_output
from app.tool_compress import compress_text, compress_tool_output, detect_output_kind, is_protected_line
from app.tools import ToolExecutor


def test_detect_output_kind_and_protected_lines() -> None:
    assert detect_output_kind('{"items": [1, 2, 3]}') == "json"
    assert detect_output_kind("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n") == "diff"
    assert detect_output_kind("a.py:L1: foo\na.py:L2: bar\na.py:L3: baz\n") == "grep"
    tb_sample = 'Traceback (most recent call last):\n  File "a.py", line 1\nAssertionError: x'
    assert detect_output_kind(tb_sample) == "traceback"
    assert detect_output_kind("INFO boot\nINFO ready\nINFO ok\n") == "log"
    assert detect_output_kind("plain prose line") == "text"
    assert detect_output_kind("", hint="json") == "json"
    assert detect_output_kind("   \n\n") == "text"

    assert is_protected_line("ERROR: database connection refused")
    assert is_protected_line("FAILED tests/test_auth.py::test_empty")
    assert is_protected_line("AssertionError: expected False, got True")
    assert is_protected_line('  File "app/auth.py", line 42, in verify')
    assert is_protected_line("E       assert 1 == 2")
    assert not is_protected_line("INFO request completed in 12ms")


def test_short_output_passes_through_unchanged() -> None:
    raw = "src/a.py:L1: hello\n"
    res = compress_tool_output(raw, max_chars=500)
    assert res.compressed is False
    assert res.text == raw
    assert res.saved_chars == 0


def test_json_array_compaction_preserves_error_entries_byte_for_byte() -> None:
    items = [{"id": i, "status": "ok", "msg": "healthy check passed"} for i in range(40)]
    items[19] = {"id": 19, "status": "ERROR", "msg": "AssertionError: token mismatch at line 88"}
    payload = json.dumps({"results": items, "notes": "x" * 900}, indent=2)

    res = compress_tool_output(payload, max_chars=900, kind="json")
    assert res.compressed is True
    assert res.kind == "json"
    assert len(res.text) <= 900
    assert "similar items omitted" in res.text
    assert "AssertionError: token mismatch at line 88" in res.text
    assert "ERROR" in res.text

    # Tight budget triggers compact separator / line fallback while retaining error line
    tight = compress_tool_output(payload, max_chars=320, kind="json")
    assert len(tight.text) <= 320
    assert "AssertionError: token mismatch at line 88" in tight.text

    # Invalid JSON hint degrades safely to line compressor
    bad_json = compress_tool_output("{not-valid\n" + ("INFO ok\n" * 20) + "ERROR: boom\n", max_chars=200, kind="json")
    assert "ERROR: boom" in bad_json.text


def test_grep_compression_folds_repetitive_matches_and_keeps_errors_verbatim() -> None:
    lines = [f"src/big.py:L{i}: normal_match_{i} = value_{i}" for i in range(1, 25)]
    err_line = "src/big.py:L15: raise AssertionError('FAIL: critical token error')"
    lines[14] = err_line
    lines.append("src/other.py:L1: another hit")
    lines.append("summary trailer line")
    raw = "\n".join(lines)

    res = compress_tool_output(raw, max_chars=700, kind="grep")
    assert res.compressed is True
    assert len(res.text) <= 700
    assert err_line in res.text
    assert "more matches in src/big.py folded" in res.text
    assert "src/other.py:L1: another hit" in res.text


def test_diff_compression_folds_long_context_runs_while_keeping_changes_and_errors() -> None:
    diff_lines = [
        "diff --git a/src/app.py b/src/app.py",
        "--- a/src/app.py",
        "+++ b/src/app.py",
        "@@ -1,24 +1,24 @@",
    ]
    diff_lines.extend(f" unchanged_context_line_{i}" for i in range(1, 16))
    diff_lines.append("-    return False")
    diff_lines.append("+    return True")
    diff_lines.append(" # ERROR: do not lose this protected comment")
    diff_lines.extend(f" trailing_context_{i}" for i in range(1, 12))
    raw = "\n".join(diff_lines)

    res = compress_tool_output(raw, max_chars=600, kind="diff")
    assert res.compressed is True
    assert len(res.text) <= 600
    assert "unchanged context lines folded" in res.text
    assert "-    return False" in res.text
    assert "+    return True" in res.text
    assert " # ERROR: do not lose this protected comment" in res.text


def test_log_and_traceback_compression_preserves_every_error_and_traceback_line() -> None:
    log_lines = [
        f"2026-12-06T10:00:{i:02d}Z INFO request_id=deadbeef{i:02d} status=200 latency={i}ms" for i in range(30)
    ]
    tb_lines = [
        "Traceback (most recent call last):",
        '  File "app/worker.py", line 91, in process_job',
        "    assert job.valid",
        "AssertionError: job payload missing signature",
        "FAILED tests/test_worker.py::test_process_job - ERROR in worker",
    ]
    # Interleave non-adjacent repeated noise too
    tail_noise = [
        f"2026-12-06T10:01:{i:02d}Z DEBUG heartbeat uuid=12345678-1234-1234-1234-1234567890ab" for i in range(20)
    ]
    raw = "\n".join([*log_lines, *tb_lines, *tail_noise])

    res = compress_tool_output(raw, max_chars=800)
    assert res.compressed is True
    assert len(res.text) <= 800
    for protected in tb_lines:
        assert protected in res.text
    assert "similar lines folded" in res.text

    # Force global folding + head/tail budget fitting on non-consecutive unique noise
    unique_noise = [f"step_{i}_alpha_{chr(65 + (i % 26))}_{'z' * 40}" for i in range(40)]
    unique_noise.insert(20, "ERROR: preserved_exact_byte_for_byte_sentinel")
    tight = compress_text("\n".join(unique_noise), max_chars=360)
    assert len(tight) <= 360
    assert "ERROR: preserved_exact_byte_for_byte_sentinel" in tight
    assert compress_text("\n".join(unique_noise), max_chars=0) == ""
    assert len(compress_text("a" * 100, max_chars=20)) == 20


def test_source_context_bound_tool_output_and_legacy_bound_text_head_tail() -> None:
    # Existing bound_text_head_tail contract stays completely intact
    assert bound_text_head_tail("x" * 200, 50) == "x" * 50
    bounded_legacy = bound_text_head_tail("HEAD" + ("m" * 300) + "TAIL", 150)
    assert "context truncated" in bounded_legacy
    assert bounded_legacy.startswith("HEAD")
    assert bounded_legacy.endswith("TAIL")

    # bound_tool_output preserves ERROR lines instead of discarding middle
    raw = "\n".join(
        [f"INFO line {i}" for i in range(60)] + ["ERROR: middle_boom"] + [f"INFO tail {i}" for i in range(60)]
    )
    out = bound_tool_output(raw, 400)
    assert len(out) <= 400
    assert "ERROR: middle_boom" in out
    assert bound_tool_output("short", 100) == "short"


async def test_tools_executor_compresses_verbose_grep_and_observations() -> None:
    lines = [f"match_target_line_{i} = {'padding_' * 20}{i}" for i in range(45)]
    lines[20] = "raise AssertionError('match_target_line_ERROR_SENTINEL')"
    content = "\n".join(lines)

    github = MagicMock()
    github.get_file = AsyncMock(return_value=SourceFile(path="src/verbose.py", content=content))
    settings = Settings(openai_api_key="test-key", max_investigation_ledger_chars=4_000)
    issue = IssueData(
        owner="acme", repo="widget", number=1, title="Bug", body="", labels=[], comments=[], default_branch="main"
    )
    executor = ToolExecutor(
        github,
        settings,
        issue,
        ["src/verbose.py"],
        max_file_chars=20_000,
        max_total_context_chars=25_000,
    )

    await executor.execute("read_file", {"path": "src/verbose.py"})
    grep_out = await executor.execute("grep_content", {"pattern": "match_target_line"})

    assert len(grep_out) <= 4_000
    assert "AssertionError('match_target_line_ERROR_SENTINEL')" in grep_out
    assert "more matches in src/verbose.py folded" in grep_out


def test_tool_compress_additional_edge_cases() -> None:
    # Malformed JSON prefix falls through detect_output_kind cleanly
    assert detect_output_kind("{broken json") == "text"

    # Short JSON arrays (< max_array_items) and non-string scalar entries preserve structure
    small_json = json.dumps({"flags": [1, True, None], "nested": {"k": "v"}})
    res_small = compress_tool_output(small_json, max_chars=500, kind="json", force=True)
    assert res_small.kind == "json"
    assert '"flags"' in res_small.text

    # Short diff context (<= context_lines*2+1) stays unfolded
    short_diff = "--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,3 @@\n ctx1\n-old\n+new\n ctx2\n"
    res_diff = compress_tool_output(short_diff, max_chars=400, kind="diff", force=True)
    assert "folded" not in res_diff.text

    # Non-adjacent repeated non-error log lines collapse via Stage 1 global folding
    interleaved = "\n".join(
        f"INFO {'alpha_worker' if i % 2 == 0 else 'beta_worker'} tick={i} msg=still_alive_padding_text"
        for i in range(40)
    )
    res_global = compress_tool_output(interleaved, max_chars=400, kind="log")
    assert len(res_global.text) <= 400
    assert "repeated non-error lines folded" in res_global.text

    # Non-grep header before grep matches
    mixed_grep = "Header note\n" + "\n".join(f"f.py:L{i}: item {i}" for i in range(1, 15))
    res_mg = compress_tool_output(mixed_grep, max_chars=300, kind="grep")
    assert "Header note" in res_mg.text
    assert len(res_mg.text) <= 300
