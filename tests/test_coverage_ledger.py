"""Comprehensive tests for CoverageLedger, incremental diff reuse, and agent/report wiring."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

from app.coverage_ledger import CoverageLedger, content_hash, merge_prior_ledger
from app.models import AnalysisReport, CodeReference, Hypothesis, IssueData, SourceFile
from app.sessions import Session


def test_ledger_tracks_listed_inspected_symbols_hypotheses_and_blind_spots() -> None:
    ledger = CoverageLedger()
    ledger.record_candidates(["src/auth.py", "src/session.py", "   "], referenced=True)
    ledger.record_candidates(["src/utils.py"])
    ledger.record_listed(["src/ignored_dir/", "src/extra.py", "   "])
    ledger.record_inspected("src/auth.py", content="def login():\n    return True\n")
    ledger.record_inspected("")  # ignored
    ledger.record_symbol_query("verify_token")
    ledger.record_symbol_query("verify_token")  # deduplicated
    ledger.record_hypothesis("Empty token bypasses auth check")

    summary = ledger.to_summary()
    assert summary.files_inspected == ["src/auth.py"]
    assert "src/session.py" in summary.files_listed
    assert "src/extra.py" in summary.files_listed
    assert "src/ignored_dir/" not in summary.files_listed
    assert summary.blind_spots == ["src/session.py", "src/utils.py"]
    assert ledger.referenced_blind_spots == ["src/session.py"]
    assert summary.coverage_ratio == round(1 / 3, 4)
    assert summary.symbols_queried == ["verify_token"]
    assert summary.hypotheses_tested == ["Empty token bypasses auth check"]
    assert summary.file_hashes["src/auth.py"] == content_hash("def login():\n    return True\n")


def test_ledger_coverage_ratio_edge_cases() -> None:
    empty = CoverageLedger()
    assert empty.coverage_ratio == 0.0
    assert empty.blind_spots == []
    assert empty.format_prompt_summary(max_chars=0) == ""

    inspected_only = CoverageLedger()
    inspected_only.record_inspected("src/a.py", content="x = 1")
    assert inspected_only.coverage_ratio == 1.0
    assert inspected_only.blind_spots == []


def test_ledger_record_tool_call_covers_all_read_tools_and_ignores_errors() -> None:
    ledger = CoverageLedger()
    cache = {"src/a.py": "def alpha():\n    pass\n"}

    # Errors and skipped results are ignored
    ledger.record_tool_call("read_file", {"path": "src/missing.py"}, "Error: not found")
    ledger.record_tool_call("read_file", {"path": "src/bin.dat"}, "File skipped: binary")
    ledger.record_tool_call("unknown", {}, "Unknown tool: unknown")
    ledger.record_tool_call("read_file", {"path": "src/cap.py"}, "File limit reached (12); use files already read.")
    assert ledger.files_inspected == []

    # Valid tool observations
    ledger.record_tool_call("read_file", {"path": "src/a.py"}, "L1: def alpha():", file_cache=cache)
    ledger.record_tool_call("get_file_outline", {"path": "src/b.py"}, "Outline for src/b.py")
    ledger.record_tool_call(
        "query_symbol_graph",
        {"symbol": "alpha", "relation": "callers", "path": "src/c.py"},
        "Symbol graph for 'alpha'",
    )
    ledger.record_tool_call(
        "search_code",
        {"query": "AuthError"},
        "src/d.py\n  raise AuthError('bad')\n[Budget: 90%]",
    )
    ledger.record_tool_call("grep_content", {"pattern": "token"}, "src/a.py:L1: token")
    ledger.record_tool_call("grep_content", {"pattern": "(a+)+"}, "Refusing to run this pattern: nested quantifiers")
    ledger.record_tool_call("search_files", {"query": "auth"}, "src/e.py\nsrc/f.py")
    ledger.record_tool_call("list_directory", {"path": "src"}, "g.py\nsubdir/\n")
    ledger.record_tool_call("list_directory", {"path": ""}, "README.md\nsrc/\n")

    assert ledger.files_inspected == ["src/a.py"]
    expected_files = ("src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py", "src/f.py", "src/g.py", "README.md")
    for expected_listed in expected_files:
        assert expected_listed in ledger.files_listed
    assert "outline:src/b.py" in ledger.symbols_queried
    assert "callers:alpha" in ledger.symbols_queried
    assert "AuthError" in ledger.symbols_queried
    assert "grep:token" in ledger.symbols_queried
    assert "grep:(a+)+" not in ledger.symbols_queried


def test_merge_prior_ledger_reuses_unchanged_and_invalidates_changed_files() -> None:
    prior = CoverageLedger()
    prior.record_inspected("src/stable.py", content="stable v1")
    prior.record_inspected("src/modified_hash.py", content="old version")
    prior.record_inspected("src/changed_list.py", content="same text")
    prior.record_symbol_query("parse_token")
    prior.record_hypothesis("Prior hypothesis")

    current = CoverageLedger()
    # None prior is a no-op
    assert merge_prior_ledger(current, None) == []

    reused = merge_prior_ledger(
        current,
        prior.to_summary(),
        current_file_hashes={
            "src/stable.py": content_hash("stable v1"),
            "src/modified_hash.py": content_hash("new version"),
            "src/changed_list.py": content_hash("same text"),
        },
        changed_files=["src/changed_list.py"],
    )

    assert reused == ["src/stable.py"]
    assert current.reused_files == ["src/stable.py"]
    assert current.files_inspected == ["src/stable.py"]
    assert current.file_hashes["src/stable.py"] == content_hash("stable v1")
    # Invalidated files become blind spots requiring re-inspection
    assert "src/modified_hash.py" in current.blind_spots
    assert "src/changed_list.py" in current.blind_spots
    # Symbols and hypotheses carried forward because at least one file was reused
    assert "parse_token" in current.symbols_queried
    assert "Prior hypothesis" in current.hypotheses_tested

    # Merging directly from a CoverageLedger instance without current_file_hashes retains prior hash
    second = CoverageLedger()
    reused2 = second.merge_prior_ledger(prior, changed_files=["src/modified_hash.py", "src/changed_list.py"])
    assert reused2 == ["src/stable.py"]
    assert second.file_hashes["src/stable.py"] == content_hash("stable v1")


def test_sync_from_report_and_prompt_summary_formatting() -> None:
    ledger = CoverageLedger()
    ledger.record_candidates([f"src/file_{i}.py" for i in range(12)])
    ledger.record_inspected("src/file_0.py", content="x = 1")
    prior = CoverageLedger()
    prior.record_inspected("src/reused.py", content="y = 2")
    ledger.merge_prior_ledger(prior)

    report = AnalysisReport(
        summary="Bug",
        root_cause="Cause",
        confidence="medium",
        evidence=[CodeReference(path="src/file_0.py", lines="L1", reason="shows x")],
        proposed_changes=["fix"],
        tests=["test"],
        risks=[],
        files_examined=["src/file_0.py"],
        hypotheses=[
            Hypothesis(statement="H1 accepted", status="accepted", rationale="verified"),
            Hypothesis(statement="H2 rejected", status="rejected", rationale="ruled out"),
        ],
    )
    ledger.sync_from_report(report)
    assert "H1 accepted" in ledger.hypotheses_tested
    assert "H2 rejected" in ledger.hypotheses_tested

    prompt_text = ledger.format_prompt_summary(max_chars=1_200)
    assert "Coverage Ledger:" in prompt_text
    assert "Reused unchanged files: src/reused.py" in prompt_text
    assert "Unopened blind spots" in prompt_text
    assert "(+1 more)" in prompt_text


async def test_agent_investigate_stream_populates_coverage_ledger_and_merges_prior_session(
    make_agent, fake_client, fake_response, fake_tool_call, monkeypatch
) -> None:
    class _FakeGH:
        cache_hits = 0
        cache_misses = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        get_issue = AsyncMock(
            return_value=IssueData(
                owner="acme",
                repo="widget",
                number=7,
                title="Failure in src/parser.py",
                body="Please inspect src/parser.py",
                labels=["bug"],
                comments=[],
                default_branch="main",
            )
        )
        get_tree = AsyncMock(return_value=["src/parser.py", "src/helper.py", "README.md"])

        async def get_file(self, issue, path):
            contents = {
                "src/parser.py": "def parse(tokens):\n    return tokens[0]\n",
                "src/helper.py": "def assist():\n    return 1\n",
            }
            return SourceFile(path=path, content=contents[path])

    monkeypatch.setattr("app.agent.GitHubClient", lambda *a, **k: _FakeGH())

    report_payload = json.dumps(
        {
            "summary": "Parser crashes on empty tokens.",
            "root_cause": "parse in src/parser.py:L2 indexes tokens[0] without bounds check.",
            "confidence": "medium",
            "evidence": [{"path": "src/parser.py", "lines": "L2", "reason": "Direct tokens[0] indexing"}],
            "proposed_changes": ["Guard empty tokens"],
            "patch": None,
            "tests": ["Call parse([])"],
            "risks": [],
            "hypotheses": [{"statement": "Empty input triggers IndexError", "status": "accepted", "rationale": "L2"}],
        }
    )

    session = Session(session_id="cov-1", issue_url="https://github.com/acme/widget/issues/7")
    # Seed prior session state to exercise incremental merge path in IssueAgent
    prior_ledger = CoverageLedger()
    prior_ledger.record_inspected("src/helper.py", content="def assist():\n    return 1\n")
    session.file_cache = {"src/helper.py": "def assist():\n    return 1\n"}
    session.report = AnalysisReport(
        summary="old",
        root_cause="old",
        confidence="low",
        evidence=[],
        proposed_changes=[],
        tests=[],
        risks=[],
        coverage_ledger=prior_ledger.to_summary(),
    )

    agent = make_agent(
        client=fake_client(
            [
                fake_response(content="Done exploring"),
                fake_response(content=report_payload),
            ]
        )
    )
    report = await agent.investigate("https://github.com/acme/widget/issues/7", session=session)

    assert report.coverage_ledger is not None
    assert "src/parser.py" in report.coverage_ledger.files_inspected
    assert "src/helper.py" in report.coverage_ledger.reused_files
    assert report.coverage_ledger.coverage_ratio == 1.0
    assert report.disproval is not None
    assert report.disproval.verdict == "confirmed"
    assert session.metrics["coverage_ratio"] == 1.0
    assert session.metrics["disproval_verdict"] == "confirmed"
