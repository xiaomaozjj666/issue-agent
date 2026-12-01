"""Unit tests for OpenHands-inspired multi-pattern StuckDetector."""

from __future__ import annotations

import pytest

from app.stuck_detector import StuckDetector, classify_tool_result, normalize_round_signature


def test_classify_tool_result_categories() -> None:
    assert classify_tool_result("L1: def foo(): pass") == "ok"
    assert classify_tool_result("Duplicate tool call skipped; already present.") == "duplicate"
    assert classify_tool_result("File limit reached (12); use files already read.") == "budget"
    assert classify_tool_result("Source context limit reached; use files already read.") == "budget"
    assert classify_tool_result("Error: 403 rate limited") == "error"
    assert classify_tool_result("File skipped: binary file") == "error"
    assert classify_tool_result("Refusing to run this pattern: nested quantifiers") == "error"
    assert classify_tool_result("Unknown tool: foo") == "error"
    assert classify_tool_result("Search timed out; disabled") == "error"
    assert classify_tool_result("Search unavailable: previous timeout") == "error"


def test_normalize_round_signature_is_key_order_independent_and_safe() -> None:
    sig_a = normalize_round_signature([("read_file", {"path": "a.py", "start_line": 1})])
    sig_b = normalize_round_signature([("read_file", {"start_line": 1, "path": "a.py"})])
    assert sig_a == sig_b

    fallback = normalize_round_signature([("read_file", {"obj": object()})])
    assert fallback[0].startswith("read_file:")


def test_exact_repeat_triggers_and_resets_on_progress() -> None:
    detector = StuckDetector(max_exact_repeat_rounds=2)
    call = [("read_file", {"path": "src/a.py"})]

    assert detector.record_round(call, ["L1: ok"], duplicate_count=0) is None
    assert detector.record_round(call, ["Duplicate tool call skipped"], duplicate_count=1) is None
    # Productive round resets the exact_repeat streak
    assert detector.record_round([("search_files", {"query": "b"})], ["src/b.py"], duplicate_count=0) is None
    assert detector.record_round(call, ["Duplicate tool call skipped"], duplicate_count=1) is None
    detection = detector.record_round(call, ["Duplicate tool call skipped"], duplicate_count=1)
    assert detection is not None
    assert detection.reason == "exact_repeat"
    assert detection.rounds == 2
    assert detector.last_detection == detection


def test_repeated_errors_triggers_after_consecutive_error_rounds() -> None:
    detector = StuckDetector(max_error_rounds=3)

    assert detector.record_round([("search_code", {"query": "a"})], ["Error: 403 rate limit"]) is None
    assert detector.record_round([("search_code", {"query": "b"})], ["File skipped: too large"]) is None
    # Partial success resets streak
    assert (
        detector.record_round(
            [("search_code", {"query": "c"}), ("list_directory", {"path": ""})],
            ["Error: 403", "src/"],
        )
        is None
    )
    assert detector.record_round([("search_code", {"query": "d"})], ["Error: 403"]) is None
    assert detector.record_round([("grep_content", {"pattern": "(a+)+"})], ["Refusing to run this pattern"]) is None
    detection = detector.record_round([("search_code", {"query": "e"})], ["Error: timeout"])
    assert detection is not None
    assert detection.reason == "repeated_errors"
    assert detection.rounds == 3


def test_budget_exhausted_loop_triggers_across_distinct_unread_paths() -> None:
    detector = StuckDetector(max_budget_rounds=2)

    assert (
        detector.record_round(
            [("read_file", {"path": "src/b.py"})],
            ["File limit reached (1); use files already read."],
        )
        is None
    )
    detection = detector.record_round(
        [("read_file", {"path": "src/c.py"})],
        ["Source context limit reached; use files already read."],
    )
    assert detection is not None
    assert detection.reason == "budget_exhausted_loop"
    assert detection.rounds == 2


def test_alternating_cycle_detects_ab_ping_pong() -> None:
    detector = StuckDetector(max_exact_repeat_rounds=2, cycle_window=4)
    call_a = [("search_files", {"query": "alpha"})]
    call_b = [("search_files", {"query": "beta"})]

    assert detector.record_round(call_a, ["src/alpha.py"], duplicate_count=0) is None
    assert detector.record_round(call_b, ["src/beta.py"], duplicate_count=0) is None
    assert detector.record_round(call_a, ["Duplicate tool call skipped"], duplicate_count=1) is None
    detection = detector.record_round(call_b, ["Duplicate tool call skipped"], duplicate_count=1)
    assert detection is not None
    assert detection.reason == "alternating_cycle"
    assert detection.rounds == 4


def test_normal_mixed_exploration_never_false_triggers() -> None:
    detector = StuckDetector()
    rounds: list[tuple[list[tuple[str, dict[str, object]]], list[str], int]] = [
        ([("search_code", {"query": "parse"})], ["src/parser.py"], 0),
        ([("get_file_outline", {"path": "src/parser.py"})], ["Outline for src/parser.py"], 0),
        ([("read_file", {"path": "src/parser.py", "start_line": 1, "end_line": 40})], ["L1: def parse():"], 0),
        ([("grep_content", {"pattern": "token"})], ["Error: transient"], 0),
        ([("read_file", {"path": "src/token.py"})], ["L1: TOKEN = 1"], 0),
        ([("get_file_history", {"path": "src/parser.py"})], ["History for src/parser.py"], 0),
    ]
    for calls, results, dup in rounds:
        assert detector.record_round(calls, results, duplicate_count=dup) is None
    assert detector.last_detection is None
    assert detector.record_round([], []) is None


def test_invalid_thresholds_raise_value_error() -> None:
    with pytest.raises(ValueError, match="max_exact_repeat_rounds"):
        StuckDetector(max_exact_repeat_rounds=0)
    with pytest.raises(ValueError, match="max_error_rounds"):
        StuckDetector(max_error_rounds=0)
    with pytest.raises(ValueError, match="max_budget_rounds"):
        StuckDetector(max_budget_rounds=0)
    with pytest.raises(ValueError, match="cycle_window"):
        StuckDetector(cycle_window=3)
    with pytest.raises(ValueError, match="cycle_window"):
        StuckDetector(cycle_window=5)
