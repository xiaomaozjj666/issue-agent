"""Strict WCAG 2.x design-token contrast contract for all CSS stylesheets & HTML exports.

Inspired by ``cathrynlavery/diagram-design/scripts/verify-contrast.py``:
- Parses EVERY color custom property declared across ``app/static/css/*.css``
  (Dark ``:root``, Light ``[data-theme="light"]``, and ``@media print``) plus
  the inline theme tokens inside ``app/static/js/export.js``.
- Alpha-composites translucent ``rgba(...)`` / 8-digit hex values via Porter-Duff
  ``source-over`` onto their actual surface backgrounds (``--bg``, ``--card``,
  ``--canvas-subtle``) before computing relative luminance.
- Enforces exhaustive classification: ANY new color custom property added to any
  stylesheet without a declared role fails immediately.
- Verifies WCAG 2.x AA text contrast (>= 4.5:1) and WCAG 2.1 SC 1.4.11 non-text
  indicator contrast (>= 3.0:1).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CSS_DIR = _REPO_ROOT / "app" / "static" / "css"
_PRIMER_CSS = _CSS_DIR / "primer.css"
_EXPORT_JS = _REPO_ROOT / "app" / "static" / "js" / "export.js"

RGBA = tuple[float, float, float, float]
TokenRole = Literal[
    "surface",
    "semantic_surface",
    "decorative_border",
    "non_text_indicator",
    "text",
    "semantic_text",
]

# Exhaustive classification of EVERY standalone color custom property in issue-agent CSS.
# Adding a new color custom property anywhere in app/static/css/*.css without registering
# its role here will fail ``test_every_css_color_custom_property_is_classified``.
TOKEN_ROLES: dict[str, TokenRole] = {
    # Surfaces / backgrounds
    "--bg": "surface",
    "--card": "surface",
    "--canvas-subtle": "surface",
    "--canvas-inset": "surface",
    "--control-bg": "surface",
    "--control-hover": "surface",
    "--control-active": "surface",
    "--tooltip-bg": "surface",
    # Translucent / tinted badge & alert fills (alpha-composited over --bg / --card)
    "--accent-subtle": "semantic_surface",
    "--green-subtle": "semantic_surface",
    "--yellow-subtle": "semantic_surface",
    "--red-subtle": "semantic_surface",
    "--neutral-subtle": "semantic_surface",
    # Structural hairlines & tinted badge borders (never used as text)
    "--border": "decorative_border",
    "--border-muted": "decorative_border",
    "--accent-muted": "decorative_border",
    "--green-muted": "decorative_border",
    "--yellow-muted": "decorative_border",
    "--red-muted": "decorative_border",
    "--control-border": "decorative_border",
    # Interactive non-text indicators (WCAG 2.1 SC 1.4.11 >= 3.0:1)
    "--ring": "non_text_indicator",
    "--control-hover-border": "non_text_indicator",
    # Text foregrounds (WCAG 2.x AA >= 4.5:1)
    "--fg": "text",
    "--fg-strong": "text",
    "--muted": "text",
    "--faint": "text",
    "--tooltip-fg": "text",
    # Semantic text & interactive accent foregrounds (WCAG 2.x AA >= 4.5:1)
    "--accent": "semantic_text",
    "--accent-emphasis": "semantic_text",
    "--green": "semantic_text",
    "--green-emphasis": "semantic_text",
    "--green-hover": "semantic_text",
    "--yellow": "semantic_text",
    "--yellow-emphasis": "semantic_text",
    "--red": "semantic_text",
    "--red-emphasis": "semantic_text",
    "--neutral-emphasis": "semantic_text",
}

_SEMANTIC_TEXT_ON_SUBTLE: tuple[tuple[str, str], ...] = (
    ("--accent", "--accent-subtle"),
    ("--accent-emphasis", "--accent-subtle"),
    ("--green-emphasis", "--green-subtle"),
    ("--yellow-emphasis", "--yellow-subtle"),
    ("--red-emphasis", "--red-subtle"),
    ("--fg", "--neutral-subtle"),
    ("--muted", "--neutral-subtle"),
    ("--neutral-emphasis", "--neutral-subtle"),
)

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_PROP_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;{}]+)")
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGBA_RE = re.compile(
    r"^rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*(?:,\s*([0-9.]+)\s*)?\)$",
    re.IGNORECASE,
)


def _strip_comments(css: str) -> str:
    return _CSS_COMMENT_RE.sub("", css)


def _parse_color(raw: str) -> RGBA | None:
    """Parse standalone CSS color literal (#hex, rgb(), rgba()) into (r, g, b, a)."""
    value = raw.replace("!important", "").strip()
    hex_match = _HEX_RE.fullmatch(value)
    if hex_match:
        h = hex_match.group(1)
        if len(h) == 3:
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 1.0)
        if len(h) == 4:
            return (
                int(h[0] * 2, 16),
                int(h[1] * 2, 16),
                int(h[2] * 2, 16),
                int(h[3] * 2, 16) / 255.0,
            )
        if len(h) == 6:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
        return (
            int(h[0:2], 16),
            int(h[2:4], 16),
            int(h[4:6], 16),
            int(h[6:8], 16) / 255.0,
        )

    rgba_match = _RGBA_RE.fullmatch(value)
    if rgba_match:
        r, g, b = (float(rgba_match.group(i)) for i in (1, 2, 3))
        a = float(rgba_match.group(4)) if rgba_match.group(4) is not None else 1.0
        return (r, g, b, a)
    return None


def _composite_over(fg: RGBA, bg: RGBA) -> RGBA:
    """Porter-Duff source-over alpha compositing of translucent ``fg`` over opaque ``bg``."""
    alpha = max(0.0, min(1.0, fg[3]))
    return (
        fg[0] * alpha + bg[0] * (1.0 - alpha),
        fg[1] * alpha + bg[1] * (1.0 - alpha),
        fg[2] * alpha + bg[2] * (1.0 - alpha),
        1.0,
    )


def _relative_luminance(color: RGBA) -> float:
    def _linear(channel_255: float) -> float:
        c = max(0.0, min(255.0, channel_255)) / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _linear(color[0]) + 0.7152 * _linear(color[1]) + 0.0722 * _linear(color[2])


def _contrast_ratio(fg: RGBA, bg: RGBA) -> float:
    """Compute WCAG 2.x contrast ratio, compositing translucent foregrounds onto ``bg``."""
    resolved_fg = _composite_over(fg, bg) if fg[3] < 1.0 else fg
    l1, l2 = sorted((_relative_luminance(resolved_fg), _relative_luminance(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _extract_color_tokens(block: str) -> dict[str, tuple[str, RGBA]]:
    cleaned = _strip_comments(block)
    tokens: dict[str, tuple[str, RGBA]] = {}
    for match in _PROP_RE.finditer(cleaned):
        name, raw_val = match.group(1), match.group(2).strip()
        parsed = _parse_color(raw_val)
        if parsed is not None:
            tokens[name] = (raw_val, parsed)
    return tokens


def _load_theme_palettes() -> dict[str, dict[str, tuple[str, RGBA]]]:
    primer = _PRIMER_CSS.read_text(encoding="utf-8")
    dark_match = re.search(r":root\s*\{([^}]+)\}", primer)
    light_match = re.search(r'\[data-theme="light"\]\s*\{([^}]+)\}', primer)
    print_match = re.search(r"@media print\s*\{\s*:root\s*\{([^}]+)\}", primer)
    assert dark_match and light_match and print_match, "Expected :root, [data-theme=light], and @media print blocks"

    export_src = _EXPORT_JS.read_text(encoding="utf-8")
    export_dark = re.search(r":root\{([^}]+)\}", export_src)
    export_light = re.search(r'\[data-theme="light"\]\{([^}]+)\}', export_src)
    assert export_dark and export_light, "Expected inline :root and [data-theme=light] tokens in export.js"

    return {
        "dark": _extract_color_tokens(dark_match.group(1)),
        "light": _extract_color_tokens(light_match.group(1)),
        "print": _extract_color_tokens(print_match.group(1)),
        "export-dark": _extract_color_tokens(export_dark.group(1)),
        "export-light": _extract_color_tokens(export_light.group(1)),
    }


def test_color_math_and_alpha_compositing_accuracy() -> None:
    white = _parse_color("#ffffff")
    black = _parse_color("#000000")
    assert white is not None and black is not None
    assert _contrast_ratio(white, black) == pytest.approx(21.0, abs=0.01)
    assert _contrast_ratio(white, white) == pytest.approx(1.0, abs=0.001)

    half_white = _parse_color("rgba(255, 255, 255, 0.5)")
    assert half_white is not None
    blended = _composite_over(half_white, black)
    assert blended[:3] == pytest.approx((127.5, 127.5, 127.5), abs=0.01)

    short_hex = _parse_color("#fff")
    assert short_hex == (255, 255, 255, 1.0)
    assert _parse_color("0 1px 2px rgba(15, 23, 42, 0.4)") is None


def test_every_css_color_custom_property_is_classified() -> None:
    """Reject any unclassified color custom property across ALL CSS stylesheets and export.js."""
    discovered: dict[str, set[str]] = {}
    for css_file in sorted(_CSS_DIR.glob("*.css")):
        tokens = _extract_color_tokens(css_file.read_text(encoding="utf-8"))
        for name in tokens:
            discovered.setdefault(name, set()).add(css_file.name)

    for theme_name in ("export-dark", "export-light"):
        for name in _load_theme_palettes()[theme_name]:
            discovered.setdefault(name, set()).add(f"export.js:{theme_name}")

    unclassified = sorted(name for name in discovered if name not in TOKEN_ROLES)
    assert not unclassified, (
        f"Unclassified CSS color custom properties discovered: {unclassified}. "
        "Classify every color token in TOKEN_ROLES so WCAG contrast checks cover it."
    )
    stale = sorted(name for name in TOKEN_ROLES if name not in discovered)
    assert not stale, f"Stale entries in TOKEN_ROLES no longer defined in stylesheets: {stale}"


def test_dark_and_light_themes_define_identical_color_token_sets() -> None:
    palettes = _load_theme_palettes()
    dark_keys = set(palettes["dark"])
    light_keys = set(palettes["light"])
    assert dark_keys == light_keys, (
        f"Theme color token drift: only_dark={sorted(dark_keys - light_keys)}, "
        f"only_light={sorted(light_keys - dark_keys)}"
    )
    assert set(palettes["export-dark"]) == set(palettes["export-light"])


@pytest.mark.parametrize("theme", ["dark", "light", "print", "export-dark", "export-light"])
def test_text_and_semantic_text_tokens_meet_wcag_aa(theme: str) -> None:
    """Every text & semantic text token must achieve >= 4.5:1 on its actual surfaces."""
    palette = _load_theme_palettes()[theme]
    surfaces = [(name, palette[name][1]) for name in ("--bg", "--card", "--canvas-subtle") if name in palette]

    failures: list[str] = []
    for token, (raw, rgba) in palette.items():
        role = TOKEN_ROLES[token]
        if token == "--tooltip-fg":
            if "--tooltip-bg" in palette:
                tip_bg = _composite_over(palette["--tooltip-bg"][1], palette["--bg"][1])
                ratio = _contrast_ratio(rgba, tip_bg)
                if ratio < 4.5:
                    failures.append(f"{theme}: {token} ({raw}) on --tooltip-bg = {ratio:.2f}:1 (< 4.5:1)")
            continue
        if role not in {"text", "semantic_text"}:
            continue
        for surf_name, surf_rgba in surfaces:
            ratio = _contrast_ratio(rgba, surf_rgba)
            if ratio < 4.5:
                failures.append(f"{theme}: {token} ({raw}) on {surf_name} = {ratio:.2f}:1 (< 4.5:1)")

    # Verify primary text on all interactive control surfaces
    if "--fg" in palette:
        fg_rgba = palette["--fg"][1]
        for ctrl in ("--control-bg", "--control-hover", "--control-active"):
            if ctrl in palette:
                ctrl_surface = _composite_over(palette[ctrl][1], palette["--card"][1])
                ratio = _contrast_ratio(fg_rgba, ctrl_surface)
                if ratio < 4.5:
                    failures.append(f"{theme}: --fg on {ctrl} = {ratio:.2f}:1 (< 4.5:1)")

    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("theme", ["dark", "light", "print", "export-dark", "export-light"])
def test_semantic_badge_pairings_meet_wcag_aa_after_alpha_compositing(theme: str) -> None:
    """Alpha-composite every translucent *-subtle fill over --bg and --card, then check >= 4.5:1."""
    palette = _load_theme_palettes()[theme]
    base_surfaces = [(name, palette[name][1]) for name in ("--bg", "--card") if name in palette]

    failures: list[str] = []
    for fg_name, subtle_name in _SEMANTIC_TEXT_ON_SUBTLE:
        if fg_name not in palette or subtle_name not in palette:
            continue
        fg_raw, fg_rgba = palette[fg_name]
        subtle_raw, subtle_rgba = palette[subtle_name]
        for base_name, base_rgba in base_surfaces:
            composited_bg = _composite_over(subtle_rgba, base_rgba)
            ratio = _contrast_ratio(fg_rgba, composited_bg)
            if ratio < 4.5:
                failures.append(
                    f"{theme}: {fg_name} ({fg_raw}) on {subtle_name} ({subtle_raw}) over {base_name} "
                    f"= {ratio:.2f}:1 (< 4.5:1)"
                )

    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_non_text_ui_indicators_meet_wcag_3_0_1_after_alpha_compositing(theme: str) -> None:
    """Focus rings and active control borders must achieve >= 3.0:1 after alpha-compositing."""
    palette = _load_theme_palettes()[theme]
    base_surfaces = (("--bg", palette["--bg"][1]), ("--card", palette["--card"][1]))

    failures: list[str] = []
    for token, (raw, rgba) in palette.items():
        if TOKEN_ROLES[token] != "non_text_indicator":
            continue
        for surf_name, surf_rgba in base_surfaces:
            ratio = _contrast_ratio(rgba, surf_rgba)
            if ratio < 3.0:
                failures.append(f"{theme}: {token} ({raw}) composited over {surf_name} = {ratio:.2f}:1 (< 3.0:1)")

    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_decorative_borders_remain_visibly_distinct_from_surfaces(theme: str) -> None:
    """Structural hairlines and subtle outlines must remain distinguishable (> 1.1:1) on their canvas."""
    palette = _load_theme_palettes()[theme]
    base_surfaces = (("--bg", palette["--bg"][1]), ("--card", palette["--card"][1]))

    failures: list[str] = []
    for token, (raw, rgba) in palette.items():
        if TOKEN_ROLES[token] != "decorative_border":
            continue
        for surf_name, surf_rgba in base_surfaces:
            ratio = _contrast_ratio(rgba, surf_rgba)
            if ratio <= 1.1:
                failures.append(
                    f"{theme}: decorative border {token} ({raw}) over {surf_name} = {ratio:.2f}:1 (<= 1.1:1)"
                )

    assert not failures, "\n".join(failures)
