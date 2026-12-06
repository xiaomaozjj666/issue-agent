"""Lightweight zero-dependency self-check for offline exported HTML reports.

Validates single-file HTML exports produced by ``app/static/js/export.js``
(and any compatible HTML report generator) for:
- document completeness (doctype, balanced root/head/body/style/script tags, valid embedded JSON),
- UTF-8 / zero-mojibake integrity,
- strict offline single-file safety (no leaked external asset URLs in tags or CSS),
- core accessibility landmarks (``lang``, ``<title>``, ``<main>``, ``<h1>``).

Every finding carries a deterministic, machine-actionable ``fix`` directive.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Literal

HtmlSelfCheckSeverity = Literal["error", "warning"]
HtmlSelfCheckRuleGroup = Literal["completeness", "encoding", "offline", "accessibility"]

HTML_SELF_CHECK_RULE_GROUPS: dict[HtmlSelfCheckRuleGroup, tuple[str, ...]] = {
    "completeness": (
        "html-incomplete-document",
        "html-missing-charset",
        "html-invalid-embedded-json",
    ),
    "encoding": ("html-mojibake",),
    "offline": ("html-external-asset-url",),
    "accessibility": (
        "html-missing-lang",
        "html-missing-title",
        "html-missing-main",
        "html-missing-h1",
    ),
}
HTML_SELF_CHECK_RULE_COUNT: int = sum(len(rules) for rules in HTML_SELF_CHECK_RULE_GROUPS.values())

_DOCTYPE_RE = re.compile(r"<!doctype\s+html\b", re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"^(?:https?:)?//", re.IGNORECASE)
_CSS_IMPORT_EXTERNAL_RE = re.compile(
    r"""@import\s+(?:url\(\s*)?['"]?((?:https?:)?//[^'"\s);]+)""",
    re.IGNORECASE,
)
_CSS_URL_EXTERNAL_RE = re.compile(
    r"""url\(\s*['"]?((?:https?:)?//[^'"\s)]+)""",
    re.IGNORECASE,
)
_MOJIBAKE_RE = re.compile(
    r"\ufffd|\x00|Ã©|Ã¨|Ã¼|Ã¶|Ã¤|â€”|â€“|â€œ|â€\x9d|â€˜|â€™|Â·|ï»¿",
)
_ASSET_ATTRS: dict[str, tuple[str, ...]] = {
    "script": ("src",),
    "img": ("src", "srcset"),
    "iframe": ("src",),
    "source": ("src", "srcset"),
    "video": ("src", "poster"),
    "audio": ("src",),
    "embed": ("src",),
    "track": ("src",),
    "object": ("data",),
}
_LINK_ASSET_RELS = {
    "stylesheet",
    "preload",
    "modulepreload",
    "icon",
    "shortcut",
    "prefetch",
    "dns-prefetch",
    "preconnect",
    "manifest",
}


@dataclass(frozen=True)
class HtmlSelfCheckFinding:
    """Structured finding emitted by :func:`check_offline_report_html`."""

    rule_id: str
    group: HtmlSelfCheckRuleGroup
    severity: HtmlSelfCheckSeverity
    message: str
    fix: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _extract_external_urls_from_css(css_text: str) -> list[str]:
    found: list[str] = []
    for pattern in (_CSS_IMPORT_EXTERNAL_RE, _CSS_URL_EXTERNAL_RE):
        for match in pattern.finditer(css_text):
            url = match.group(1).strip()
            if url and url not in found:
                found.append(url)
    return found


def _extract_srcset_external_urls(srcset: str) -> list[str]:
    found: list[str] = []
    for candidate in srcset.split(","):
        parts = candidate.strip().split()
        if parts and _EXTERNAL_URL_RE.match(parts[0]):
            found.append(parts[0])
    return found


class _OfflineHtmlScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.start_counts: dict[str, int] = {}
        self.end_counts: dict[str, int] = {}
        self.html_lang: str = ""
        self.has_utf8_charset: bool = False
        self.has_main_landmark: bool = False
        self.has_main_tag_closed: bool = False
        self.has_main_role: bool = False
        self.title_chunks: list[str] = []
        self.h1_chunks: list[str] = []
        self.external_urls: list[str] = []
        self.json_scripts: list[tuple[str, str]] = []
        self._in_head: bool = False
        self._in_title: bool = False
        self._in_h1: bool = False
        self._in_style: bool = False
        self._style_chunks: list[str] = []
        self._in_json_script: bool = False
        self._json_script_id: str = ""
        self._json_chunks: list[str] = []

    def _record_external(self, url: str) -> None:
        cleaned = url.strip()
        if cleaned and cleaned not in self.external_urls:
            self.external_urls.append(cleaned)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        self.start_counts[lower] = self.start_counts.get(lower, 0) + 1
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if lower == "html":
            lang = attr_map.get("lang", "").strip()
            if lang:
                self.html_lang = lang
        elif lower == "head":
            self._in_head = True
        elif lower == "meta" and self._in_head:
            if attr_map.get("charset", "").strip().lower() == "utf-8":
                self.has_utf8_charset = True
        elif lower == "title" and self._in_head:
            self._in_title = True
        elif lower == "main":
            self.has_main_landmark = True
        elif lower == "h1":
            self._in_h1 = True
        elif lower == "style":
            self._in_style = True
            self._style_chunks = []
        elif lower == "script":
            script_type = attr_map.get("type", "").strip().lower()
            if script_type == "application/json":
                self._in_json_script = True
                self._json_script_id = attr_map.get("id", "") or "(unnamed)"
                self._json_chunks = []

        if attr_map.get("role", "").strip().lower() == "main":
            self.has_main_landmark = True
            self.has_main_role = True

        # Check inline style attribute for external CSS URLs
        inline_style = attr_map.get("style", "")
        if inline_style:
            for url in _extract_external_urls_from_css(inline_style):
                self._record_external(url)

        # Check external resource-loading attributes
        if lower == "link":
            href = attr_map.get("href", "").strip()
            rels = {token.lower() for token in attr_map.get("rel", "").split()}
            if href and _EXTERNAL_URL_RE.match(href) and (not rels or bool(rels & _LINK_ASSET_RELS)):
                self._record_external(href)
        elif lower in _ASSET_ATTRS:
            for attr_name in _ASSET_ATTRS[lower]:
                raw = attr_map.get(attr_name, "").strip()
                if not raw:
                    continue
                if attr_name == "srcset":
                    for url in _extract_srcset_external_urls(raw):
                        self._record_external(url)
                elif _EXTERNAL_URL_RE.match(raw):
                    self._record_external(raw)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        self.end_counts[lower] = self.end_counts.get(lower, 0) + 1
        if lower == "head":
            self._in_head = False
        elif lower == "title":
            self._in_title = False
        elif lower == "main":
            self.has_main_tag_closed = True
        elif lower == "h1":
            self._in_h1 = False
        elif lower == "style":
            self._in_style = False
            for url in _extract_external_urls_from_css("".join(self._style_chunks)):
                self._record_external(url)
            self._style_chunks = []
        elif lower == "script" and self._in_json_script:
            self._in_json_script = False
            self.json_scripts.append((self._json_script_id, "".join(self._json_chunks)))
            self._json_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_chunks.append(data)
        if self._in_h1:
            self.h1_chunks.append(data)
        if self._in_style:
            self._style_chunks.append(data)
        if self._in_json_script:
            self._json_chunks.append(data)

    def close(self) -> None:
        super().close()
        if self._in_style:
            # Python <=3.12 keeps unclosed <style> contents in rawdata until close();
            # flush accumulated chunks so leaked external CSS URLs are still caught.
            for url in _extract_external_urls_from_css("".join(self._style_chunks)):
                self._record_external(url)
            self._style_chunks = []
            self._in_style = False


def check_offline_report_html(html: str) -> list[HtmlSelfCheckFinding]:
    """Run deterministic completeness, encoding, offline-safety, and accessibility checks."""
    findings: list[HtmlSelfCheckFinding] = []
    if not isinstance(html, str) or not html.strip():
        return [
            HtmlSelfCheckFinding(
                rule_id="html-incomplete-document",
                group="completeness",
                severity="error",
                message="Exported HTML document is empty.",
                fix="Generate a complete UTF-8 HTML document starting with '<!DOCTYPE html>'.",
            )
        ]

    scanner = _OfflineHtmlScanner()
    scanner.feed(html)
    scanner.close()

    # 1. Document completeness
    missing_parts: list[str] = []
    if not _DOCTYPE_RE.search(html):
        missing_parts.append("<!DOCTYPE html>")
    for structural in ("html", "head", "body"):
        if scanner.start_counts.get(structural, 0) == 0:
            missing_parts.append(f"<{structural}>")
        if scanner.end_counts.get(structural, 0) == 0:
            missing_parts.append(f"</{structural}>")
    for balanced in ("style", "script"):
        starts = scanner.start_counts.get(balanced, 0)
        ends = scanner.end_counts.get(balanced, 0)
        if starts != ends:
            missing_parts.append(f"balanced <{balanced}> ({starts} open vs {ends} close)")
    if missing_parts:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-incomplete-document",
                group="completeness",
                severity="error",
                message=f"Exported HTML document is incomplete: missing {', '.join(missing_parts)}.",
                fix=(
                    "Ensure the exported HTML starts with '<!DOCTYPE html>' and contains balanced "
                    "<html>, <head>, <body>, <style>, and <script> tags."
                ),
            )
        )

    if not scanner.has_utf8_charset:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-missing-charset",
                group="completeness",
                severity="warning",
                message='Exported HTML is missing <meta charset="UTF-8"> inside <head>.',
                fix="Add '<meta charset=\"UTF-8\">' inside <head> so offline browsers decode UTF-8 cleanly.",
            )
        )

    invalid_json_ids: list[str] = []
    for script_id, payload in scanner.json_scripts:
        try:
            json.loads(payload)
        except json.JSONDecodeError:
            invalid_json_ids.append(script_id)
    if invalid_json_ids:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-invalid-embedded-json",
                group="completeness",
                severity="error",
                message=f"Embedded JSON script(s) failed to parse: {', '.join(invalid_json_ids)}.",
                fix=(
                    "Serialize embedded JSON payloads with valid JSON and escape '<' as '\\u003c' "
                    "so closing </script> tags cannot truncate the payload."
                ),
            )
        )

    # 2. Encoding / zero mojibake
    mojibake_matches = _MOJIBAKE_RE.findall(html)
    has_inner_bom = "\ufeff" in html[1:]
    if mojibake_matches or has_inner_bom:
        sample = ", ".join(dict.fromkeys(repr(m) for m in mojibake_matches[:5]))
        if has_inner_bom:
            sample = f"{sample}, '\\ufeff'" if sample else "'\\ufeff'"
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-mojibake",
                group="encoding",
                severity="error",
                message=f"Exported HTML contains mojibake or invalid encoding marker(s): {sample}.",
                fix=(
                    "Encode and read the exported HTML strictly as UTF-8 and eliminate replacement "
                    "characters (U+FFFD), NUL bytes, or double-decoded sequences."
                ),
            )
        )

    # 3. Offline asset safety
    if scanner.external_urls:
        preview = ", ".join(scanner.external_urls[:5])
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-external-asset-url",
                group="offline",
                severity="error",
                message=f"Exported offline HTML references external asset URL(s): {preview}.",
                fix=(
                    f"Inline all styles, scripts, and images or use data: URIs; remove external asset "
                    f"URL(s) ({preview}) so the report works 100% offline."
                ),
            )
        )

    # 4. Accessibility landmarks
    if not scanner.html_lang:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-missing-lang",
                group="accessibility",
                severity="error",
                message="Root <html> element is missing a non-empty lang attribute.",
                fix="Set a valid BCP-47 language attribute on the root element, e.g. '<html lang=\"zh\">'.",
            )
        )

    title_text = "".join(scanner.title_chunks).strip()
    if not title_text:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-missing-title",
                group="accessibility",
                severity="error",
                message="Exported HTML is missing a non-empty <title> element inside <head>.",
                fix="Include a descriptive '<title>...</title>' element inside <head>.",
            )
        )

    has_valid_main = (scanner.has_main_landmark and scanner.has_main_tag_closed) or scanner.has_main_role
    if not has_valid_main:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-missing-main",
                group="accessibility",
                severity="error",
                message='Exported HTML is missing a closed <main> landmark (or role="main").',
                fix="Wrap the primary report content in a '<main>...</main>' landmark.",
            )
        )

    h1_text = "".join(scanner.h1_chunks).strip()
    if not h1_text:
        findings.append(
            HtmlSelfCheckFinding(
                rule_id="html-missing-h1",
                group="accessibility",
                severity="warning",
                message="Exported HTML is missing a non-empty <h1> heading.",
                fix="Add a top-level '<h1>' heading inside <main> naming the analyzed issue.",
            )
        )

    return findings


def should_block_html_export(
    findings: Sequence[HtmlSelfCheckFinding],
    *,
    strict_errors: bool = True,
    strict_all: bool = False,
) -> bool:
    """Pure decision gate for offline HTML export quality checks."""
    if not findings:
        return False
    if strict_all:
        return True
    if strict_errors:
        return any(item.severity == "error" for item in findings)
    return False
