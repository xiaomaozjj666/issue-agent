"""Unit and integration tests for the zero-dependency offline HTML report self-check."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.html_self_check import (
    HTML_SELF_CHECK_RULE_COUNT,
    HTML_SELF_CHECK_RULE_GROUPS,
    HtmlSelfCheckFinding,
    check_offline_report_html,
    should_block_html_export,
)
from app.i18n import get_frontend_strings
from app.models import AnalysisReport, CodeReference
from app.patch_audit import audit_patch

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CORE_JS = _REPO_ROOT / "app" / "static" / "js" / "core.js"
_EXPORT_JS = _REPO_ROOT / "app" / "static" / "js" / "export.js"

_VALID_MINIMAL_HTML = """<!DOCTYPE html>
<html lang="zh" data-theme="dark">
<head>
<meta charset="UTF-8">
<title>https://github.com/acme/widget/issues/1 — Issue Agent Report</title>
<style>body{color:#e6edf3;background:#0d1117}</style>
</head>
<body>
<main>
<h1>https://github.com/acme/widget/issues/1</h1>
<p>分析结论与修复指引。</p>
</main>
<script id="report-data" type="application/json">{"summary":"ok","url":"https://github.com/acme/widget/issues/1"}</script>
<script>console.log("ok");</script>
</body>
</html>
"""


def _render_real_export_html(report: AnalysisReport, session_data: dict, *, lang: str = "zh") -> str:
    """Invoke the real ``core.js`` + ``export.js`` in Node to produce an actual exported HTML report."""
    node = shutil.which("node")
    assert node is not None, "node is required to execute real export.js HTML generation"

    driver = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const i18nEl = { textContent: JSON.stringify(input.strings) };
const sandbox = {
  console,
  Date,
  Math,
  JSON,
  Object,
  Array,
  String,
  Number,
  Boolean,
  RegExp,
  Set,
  Map,
  Promise,
  Intl,
  URL,
  Blob: class {},
  CustomEvent: class {},
  setTimeout,
  clearTimeout,
  navigator: { language: input.lang },
  document: {
    documentElement: { lang: input.lang },
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => (id === "i18n-payload" ? i18nEl : null),
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(input.corePath, "utf8"), sandbox, { filename: "core.js" });
vm.runInContext(fs.readFileSync(input.exportPath, "utf8"), sandbox, { filename: "export.js" });
const html = sandbox.window.IssueAgent.Export.selfContainedHtml(input.report, input.session);
process.stdout.write(html);
"""
    payload = {
        "corePath": str(_CORE_JS),
        "exportPath": str(_EXPORT_JS),
        "lang": lang,
        "strings": get_frontend_strings(lang),
        "report": report.model_dump(),
        "session": session_data,
    }
    proc = subprocess.run(
        [node, "-e", driver],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
        timeout=20,
    )
    return proc.stdout


def test_rule_inventory_is_unique_and_complete() -> None:
    all_rules = [rule for rules in HTML_SELF_CHECK_RULE_GROUPS.values() for rule in rules]
    assert len(all_rules) == len(set(all_rules))
    assert HTML_SELF_CHECK_RULE_COUNT == len(all_rules) == 9


def test_valid_minimal_offline_html_passes_with_zero_findings() -> None:
    findings = check_offline_report_html(_VALID_MINIMAL_HTML)
    assert findings == []
    assert should_block_html_export(findings, strict_all=True) is False


def test_empty_and_truncated_documents_are_flagged_as_incomplete() -> None:
    empty = check_offline_report_html("   ")
    assert [f.rule_id for f in empty] == ["html-incomplete-document"]
    assert should_block_html_export(empty) is True
    assert empty[0].to_dict()["rule_id"] == "html-incomplete-document"

    truncated = (
        "<html><head><title>Report</title>"
        "<style>body{background:url(https://cdn.example.com/leak.png)}</head>"
        "<body><main><h1>T</h1><script>x"
    )
    findings = check_offline_report_html(truncated)
    rules = {f.rule_id for f in findings}
    assert "html-incomplete-document" in rules
    assert "html-external-asset-url" in rules
    assert "html-missing-charset" in rules
    assert "html-missing-lang" in rules
    assert "html-missing-main" in rules
    assert should_block_html_export(findings) is True


def test_mojibake_and_invalid_embedded_json_are_detected() -> None:
    broken = _VALID_MINIMAL_HTML.replace(
        "分析结论与修复指引。",
        "分析结论\ufffd — broken â€” text\ufeff",
    ).replace(
        '{"summary":"ok","url":"https://github.com/acme/widget/issues/1"}',
        '{"summary": invalid_json}',
    )
    findings = check_offline_report_html(broken)
    by_rule = {f.rule_id: f for f in findings}
    assert "html-mojibake" in by_rule
    assert "html-invalid-embedded-json" in by_rule
    assert all(f.fix.strip() for f in findings)
    assert should_block_html_export(findings) is True

    inner_bom_only = _VALID_MINIMAL_HTML.replace("</main>", "\ufeff</main>")
    assert any(f.rule_id == "html-mojibake" for f in check_offline_report_html(inner_bom_only))


@pytest.mark.parametrize(
    ("snippet", "expected_url"),
    [
        ('<script src="https://cdn.example.com/echarts.min.js"></script>', "https://cdn.example.com/echarts.min.js"),
        ('<link rel="stylesheet" href="//cdn.example.com/theme.css">', "//cdn.example.com/theme.css"),
        ('<img src="http://cdn.example.com/logo.png" alt="logo">', "http://cdn.example.com/logo.png"),
        (
            '<img srcset="https://cdn.example.com/a.png 1x, https://cdn.example.com/b.png 2x" alt="x">',
            "https://cdn.example.com/a.png",
        ),
        (
            '<style>@import url("https://fonts.googleapis.com/css2?family=Inter");</style>',
            "https://fonts.googleapis.com/css2?family=Inter",
        ),
        ('<div style="background:url(https://cdn.example.com/bg.svg)"></div>', "https://cdn.example.com/bg.svg"),
    ],
)
def test_external_asset_urls_are_rejected_while_text_links_remain_allowed(snippet: str, expected_url: str) -> None:
    injected = _VALID_MINIMAL_HTML.replace("</main>", f"{snippet}</main>")
    findings = check_offline_report_html(injected)
    ext = [f for f in findings if f.rule_id == "html-external-asset-url"]
    assert len(ext) == 1
    assert expected_url in ext[0].message
    assert expected_url in ext[0].fix
    assert should_block_html_export(findings) is True

    # Regular <a href="https://..."> hyperlinks and data: URIs are safe offline
    safe_link = _VALID_MINIMAL_HTML.replace(
        "</main>",
        '<a href="https://github.com/acme/widget/issues/1">Issue</a>'
        '<img src="data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=" alt="ok"></main>',
    )
    assert check_offline_report_html(safe_link) == []


def test_accessibility_rules_and_role_main_fallback() -> None:
    missing_a11y = """<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><title>   </title></head>
<body><div class="content"><p>No title, no lang, no main, no h1.</p></div></body>
</html>"""
    findings = check_offline_report_html(missing_a11y)
    rules = {f.rule_id for f in findings}
    assert {"html-missing-lang", "html-missing-title", "html-missing-main", "html-missing-h1"} <= rules

    role_main_html = _VALID_MINIMAL_HTML.replace("<main>", '<div role="main">').replace("</main>", "</div>")
    assert check_offline_report_html(role_main_html) == []


def test_should_block_html_export_policy_matrix() -> None:
    warn = HtmlSelfCheckFinding(
        rule_id="html-missing-h1",
        group="accessibility",
        severity="warning",
        message="Missing h1",
        fix="Add h1",
    )
    err = HtmlSelfCheckFinding(
        rule_id="html-missing-title",
        group="accessibility",
        severity="error",
        message="Missing title",
        fix="Add title",
    )
    assert should_block_html_export([]) is False
    assert should_block_html_export([warn]) is False
    assert should_block_html_export([warn], strict_all=True) is True
    assert should_block_html_export([err]) is True
    assert should_block_html_export([err], strict_errors=False) is False
    assert should_block_html_export([err], strict_errors=False, strict_all=True) is True


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_real_exported_report_html_passes_self_check_and_renders_patch_audit_fix_directives(lang: str) -> None:
    source = "def verify_token(token):\n    return True\n"
    patch = (
        "--- a/src/auth/verify.py\n"
        "+++ b/src/auth/verify.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def verify_token(token):\n"
        "-    return True\n"
        "+    return bool(token)\n"
    )
    report = AnalysisReport(
        summary="Token validation bypass in verify_token",
        root_cause="verify_token unconditionally returns True for empty tokens.",
        confidence="high",
        evidence=[
            CodeReference(
                path="src/auth/verify.py",
                lines="L1-L2",
                reason="Always returns True",
                strength="strong",
                kind="code",
            )
        ],
        proposed_changes=["Validate non-empty token in src/auth/verify.py."],
        patch=patch,
        tests=["Add regression test rejecting empty token."],
        risks=["Security-sensitive authentication path."],
        files_examined=["src/auth/verify.py"],
        patch_audit=audit_patch(
            patch,
            files_read=["src/auth/verify.py"],
            file_cache={"src/auth/verify.py": source},
        ),
    )
    session_data = {
        "session_id": "s-export-1",
        "issue_url": "https://github.com/acme/widget/issues/42",
        "files_read": ["src/auth/verify.py"],
        "metrics": {"total_tokens": 1234, "estimated_cost_usd": 0.0025},
    }

    html = _render_real_export_html(report, session_data, lang=lang)
    findings = check_offline_report_html(html)

    assert findings == [], f"Real exported HTML ({lang}) failed self-check: {findings}"
    assert should_block_html_export(findings, strict_all=True) is False
    # Verify PatchAudit scorecard + Fix directives are rendered in the exported HTML
    assert "patch-audit-card" in html
    assert "patch-security-sensitive" in html
    assert "patch-missing-tests" in html
    assert "pa-finding-fix" in html
    assert "Add a causal regression test hunk" in html
