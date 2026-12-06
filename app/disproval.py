"""Adversarial disproval verifier producing strict 3-state verdicts.

Deterministically cross-examines an ``AnalysisReport`` (and optional independent
reviewer findings) against verified source excerpts to classify conclusions as:

- ``confirmed``: backed by concrete, verified ``file:line`` trace(s) with no
  contradictions and no blocking unresolved facts.
- ``needs_validation``: no direct contradiction, but one or more explicit
  ``unresolved_fact`` entries exist; caps report confidence and impact severity.
- ``rejected``: contradicted by verified source code, invalid/mismatching patch
  context, or explicit reviewer refutation; caps confidence and severity to low.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal

from app.evidence import EvidenceValidator, extract_cited_text, extract_identifiers, parse_line_range
from app.models import AnalysisReport, ConfidenceLevel, DisprovalAudit, DisprovalCheck, DisprovalVerdict
from app.source_context import iter_source_lines

SeverityLevel = Literal["low", "medium", "high", "critical"]

_CONFIDENCE_RANK: dict[ConfidenceLevel, int] = {"low": 0, "medium": 1, "high": 2}
_SEVERITY_RANK: dict[SeverityLevel, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# High-precision contradiction patterns (linear-time, no catastrophic backtracking)
_NEGATED_GUARD_RE = re.compile(
    r"\b(?:never|does not|doesn't|missing|no|without|lacks?)\s+"
    r"(?:checks?|validat(?:es?|ing|ion)|guards?|verif(?:y|ies|ying)|sanitiz(?:es?|ing))\s+"
    r"(?:for\s+|the\s+|an?\s+)?`?([A-Za-z_][A-Za-z0-9_]{2,})`?",
    re.IGNORECASE,
)
_UNCONDITIONAL_RETURN_RE = re.compile(
    r"\b(?:unconditionally|always)\s+returns?\s+`?(True|False|None|null|0|\"\")`?\b",
    re.IGNORECASE,
)
_EXPLICIT_BACKTICK_ACTION_RE = re.compile(
    r"\b(?:calls?|raises?|invokes?|throws?)\s+`([A-Za-z_][A-Za-z0-9_]{2,})`",
    re.IGNORECASE,
)
_GUARD_STMT_RE = re.compile(r"\b(?:if|elif|assert|raise|return\s+False|return\s+None|validate_|check_|verify_)\b")
_REVIEWER_REFUTE_RE = re.compile(
    r"(?:\b(?:contradict(?:s|ed|ion)?|refut(?:es?|ed)|disprov(?:es?|ed)|already fixed|"
    r"does not exist|doesn't exist|false positive|not present in source)\b|"
    r"反驳|矛盾|已修复|不存在|证伪|与源码不符)",
    re.IGNORECASE,
)


def _window_around_lines(content: str, lines: str | None, *, radius: int = 8) -> str:
    """Return lines around a cited range (using original line numbers when sampled)."""
    parsed = parse_line_range(lines)
    if parsed is None:
        return content[:4_000]
    start, end = parsed
    lo = max(1, start - radius)
    hi = end + radius
    selected = [text for line_no, text in iter_source_lines(content) if line_no is not None and lo <= line_no <= hi]
    return "\n".join(selected)


def _detect_source_contradiction(
    claim_text: str,
    cited_text: str,
    window_text: str,
    full_text: str,
    *,
    is_truncated: bool = False,
) -> str | None:
    """Detect high-precision contradictions between a claim and verified source text."""
    # 1. Claim says code "never checks / missing validation for <sym>", yet source explicitly guards <sym>.
    for match in _NEGATED_GUARD_RE.finditer(claim_text):
        symbol = match.group(1)
        sym_lower = symbol.lower()
        for src_line in window_text.splitlines():
            line_lower = src_line.lower()
            if sym_lower in line_lower and _GUARD_STMT_RE.search(src_line):
                return (
                    f"Claim asserts missing/absent check for '{symbol}', but verified source contains "
                    f"an explicit guard: '{src_line.strip()[:120]}'."
                )

    # 2. Claim says code "unconditionally returns X", yet verified window contains conditional guards/raises.
    if uncond := _UNCONDITIONAL_RETURN_RE.search(claim_text):
        claimed_val = uncond.group(1)
        has_branch = any(re.search(r"^\s*(?:if|elif|raise|assert)\b", line) for line in window_text.splitlines())
        has_alt_return = any(
            re.search(r"\breturn\b", line) and claimed_val not in line for line in window_text.splitlines()
        )
        if has_branch and (has_alt_return or "raise " in window_text):
            return (
                f"Claim asserts code unconditionally returns {claimed_val}, "
                "but verified source contains conditional branches/error paths."
            )

    # 3. Claim explicitly backtick-cites calls/raises `<Symbol>` that never appears in a complete file.
    if not is_truncated and full_text:
        for match in _EXPLICIT_BACKTICK_ACTION_RE.finditer(claim_text):
            symbol = match.group(1)
            if not re.search(rf"\b{re.escape(symbol)}\b", full_text):
                return (
                    f"Claim asserts code calls/raises `{symbol}`, "
                    "which does not appear anywhere in the verified source file."
                )

    return None


def _is_path_truncated(path: str, report: AnalysisReport) -> bool:
    return any(cov.path == path and cov.truncated for cov in report.source_coverage)


def evaluate_disproval(
    report: AnalysisReport,
    *,
    files_read: Sequence[str],
    file_cache: Mapping[str, str] | None = None,
    line_counts: Mapping[str, int] | None = None,
    referenced_blind_spots: Sequence[str] | None = None,
    reviewer_findings: Sequence[str] | None = None,
) -> DisprovalAudit:
    """Adversarially verify *report* against inspected source and emit a 3-state verdict."""
    read_set = set(files_read)
    cache = file_cache or {}
    counts = line_counts or {}

    verified_traces: list[str] = []
    unresolved_facts: list[str] = []
    contradictions: list[str] = []
    checks: list[DisprovalCheck] = []

    def _add_unique(bucket: list[str], item: str) -> None:
        if item and item not in bucket:
            bucket.append(item)

    # 1. Cross-examine every evidence item for concrete file:line trace vs contradiction.
    if not report.evidence:
        fact = "No verified source evidence citations were provided to substantiate the root cause."
        _add_unique(unresolved_facts, fact)
        checks.append(
            DisprovalCheck(
                claim=report.root_cause[:160] or report.summary[:160] or "root_cause",
                status="needs_validation",
                reason="Missing code evidence.",
                unresolved_fact=fact,
            )
        )

    for item in report.evidence:
        claim_label = item.claim or item.reason or report.root_cause[:140]
        trace_label = f"{item.path}:{item.lines}" if item.lines else item.path

        if item.path not in read_set:
            msg = f"Evidence cites '{item.path}', which was never inspected."
            _add_unique(contradictions, msg)
            checks.append(DisprovalCheck(claim=claim_label, status="rejected", trace=trace_label, reason=msg))
            continue

        if item.lines and item.path in counts and not EvidenceValidator.has_valid_lines(item.lines, counts[item.path]):
            msg = f"Evidence line range '{trace_label}' exceeds file line count ({counts[item.path]})."
            _add_unique(contradictions, msg)
            checks.append(DisprovalCheck(claim=claim_label, status="rejected", trace=trace_label, reason=msg))
            continue

        if not item.lines:
            fact = f"Evidence for '{item.path}' omits line numbers; exact file:line trace is unresolved."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim=claim_label,
                    status="needs_validation",
                    trace=item.path,
                    reason="File-level citation without concrete line span.",
                    unresolved_fact=fact,
                )
            )
            continue

        source_text = cache.get(item.path)
        if source_text is None:
            fact = f"Source content for '{trace_label}' is unavailable in cache for line-level verification."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim=claim_label,
                    status="needs_validation",
                    trace=trace_label,
                    reason="Cached source excerpt unavailable.",
                    unresolved_fact=fact,
                )
            )
            continue

        cited_text = extract_cited_text(source_text, item.lines)
        if not cited_text.strip():
            fact = f"Cited range '{trace_label}' fell inside an omitted/empty span and could not be verified."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim=claim_label,
                    status="needs_validation",
                    trace=trace_label,
                    reason="Cited lines were omitted from inspected excerpt.",
                    unresolved_fact=fact,
                )
            )
            continue

        claim_combined = f"{item.reason or ''} {report.root_cause}"
        window_text = _window_around_lines(source_text, item.lines)
        contradiction = _detect_source_contradiction(
            claim_combined,
            cited_text,
            window_text,
            source_text,
            is_truncated=_is_path_truncated(item.path, report),
        )
        if contradiction:
            _add_unique(contradictions, contradiction)
            checks.append(DisprovalCheck(claim=claim_label, status="rejected", trace=trace_label, reason=contradiction))
            continue

        # Check identifier alignment against cited source lines
        tokens = extract_identifiers(claim_combined)
        cited_lower = cited_text.lower()
        aligned = (not tokens) or any(tok in cited_lower if tok.islower() else tok in cited_text for tok in tokens)
        if aligned and item.strength != "weak":
            _add_unique(verified_traces, trace_label)
            checks.append(
                DisprovalCheck(
                    claim=claim_label,
                    status="confirmed",
                    trace=trace_label,
                    reason="Cited file:line excerpt aligns with causal claim.",
                )
            )
        else:
            fact = f"Cited lines at '{trace_label}' have weak alignment with claim identifiers; verify manually."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim=claim_label,
                    status="needs_validation",
                    trace=trace_label,
                    reason="Weak identifier overlap between claim and cited lines.",
                    unresolved_fact=fact,
                )
            )

    # 2. Cross-examine PatchAudit applicability & coverage
    if report.patch_audit is not None:
        pa = report.patch_audit
        if pa.applicability in {"mismatch", "invalid_diff"}:
            msg = f"Proposed patch failed source verification (applicability={pa.applicability})."
            _add_unique(contradictions, msg)
            checks.append(DisprovalCheck(claim="proposed_patch", status="rejected", reason=msg))
        elif pa.applicability == "unverified":
            fact = "Proposed patch hunks could not be verified against inspected source excerpts."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim="proposed_patch",
                    status="needs_validation",
                    reason=fact,
                    unresolved_fact=fact,
                )
            )
        if pa.unread_files:
            fact = f"Proposed patch touches uninspected file(s): {', '.join(pa.unread_files)}."
            _add_unique(unresolved_facts, fact)
            checks.append(
                DisprovalCheck(
                    claim="proposed_patch_unread_files",
                    status="needs_validation",
                    reason=fact,
                    unresolved_fact=fact,
                )
            )

    # 3. Cross-examine explicitly issue-referenced blind spots
    unopened_refs = [p for p in (referenced_blind_spots or ()) if p and p not in read_set]
    if unopened_refs:
        fact = f"Issue-referenced file(s) were never opened: {', '.join(unopened_refs)}."
        _add_unique(unresolved_facts, fact)
        checks.append(
            DisprovalCheck(
                claim="issue_referenced_files",
                status="needs_validation",
                reason=fact,
                unresolved_fact=fact,
            )
        )

    # 4. Cross-examine hypotheses
    if report.hypotheses:
        statuses = [h.status for h in report.hypotheses]
        if all(status == "rejected" for status in statuses):
            msg = "All recorded hypotheses were rejected with no accepted explanation."
            _add_unique(contradictions, msg)
            checks.append(DisprovalCheck(claim="hypotheses", status="rejected", reason=msg))
        for hyp in report.hypotheses:
            if hyp.status == "open":
                fact = f"Open hypothesis remains unverified: {hyp.statement[:140]}"
                _add_unique(unresolved_facts, fact)
                checks.append(
                    DisprovalCheck(
                        claim=hyp.statement[:140],
                        status="needs_validation",
                        reason="Hypothesis marked open.",
                        unresolved_fact=fact,
                    )
                )

    # 5. Incorporate reviewer findings (reviewer-compatible disproval bridge)
    for finding in reviewer_findings or ():
        if finding and _REVIEWER_REFUTE_RE.search(finding):
            msg = f"Independent reviewer refuted claim: {finding[:200]}"
            _add_unique(contradictions, msg)
            checks.append(DisprovalCheck(claim="reviewer_challenge", status="rejected", reason=msg))

    # 6. Strict 3-state verdict resolution & confidence/severity caps
    verdict: DisprovalVerdict
    capped_confidence: ConfidenceLevel | None = None
    capped_severity: SeverityLevel | None = None

    if contradictions:
        verdict = "rejected"
        capped_confidence = "low"
        capped_severity = "low"
        summary = f"Rejected ({len(contradictions)} contradiction(s)): {contradictions[0]}"
    elif verified_traces and not unresolved_facts:
        verdict = "confirmed"
        summary = f"Confirmed with {len(verified_traces)} verified file:line trace(s)."
    else:
        verdict = "needs_validation"
        capped_confidence = "medium" if verified_traces else "low"
        capped_severity = "medium"
        lead_fact = unresolved_facts[0] if unresolved_facts else "Insufficient concrete file:line trace."
        if not unresolved_facts:
            unresolved_facts.append(lead_fact)
        summary = f"Needs validation ({len(unresolved_facts)} unresolved fact(s)): {lead_fact}"

    return DisprovalAudit(
        verdict=verdict,
        verified_traces=verified_traces,
        unresolved_facts=unresolved_facts,
        contradictions=contradictions,
        checks=checks,
        capped_confidence=capped_confidence,
        capped_severity=capped_severity,
        summary=summary,
    )


def apply_disproval(
    report: AnalysisReport,
    audit: DisprovalAudit,
    *,
    enforce_caps: bool = True,
) -> AnalysisReport:
    """Attach *audit* to *report* and enforce confidence/severity caps for non-confirmed verdicts."""
    report.disproval = audit
    if enforce_caps and audit.verdict != "confirmed":
        if audit.capped_confidence is not None and (
            _CONFIDENCE_RANK[report.confidence] > _CONFIDENCE_RANK[audit.capped_confidence]
        ):
            report.confidence = audit.capped_confidence
        if (
            audit.capped_severity is not None
            and report.impact is not None
            and _SEVERITY_RANK[report.impact.severity] > _SEVERITY_RANK[audit.capped_severity]
        ):
            report.impact.severity = audit.capped_severity
    return report


def format_disproval_summary(audit: DisprovalAudit | None) -> str:
    """Format a compact disproval brief for reviewer context prompts."""
    if audit is None:
        return ""
    lines = [f"Deterministic Disproval Pre-Check: verdict={audit.verdict} — {audit.summary}"]
    if audit.verified_traces:
        lines.append(f"  Verified traces: {', '.join(audit.verified_traces[:6])}")
    if audit.unresolved_facts:
        for fact in audit.unresolved_facts[:4]:
            lines.append(f"  Unresolved fact: {fact}")
    if audit.contradictions:
        for contra in audit.contradictions[:4]:
            lines.append(f"  Contradiction: {contra}")
    return "\n".join(lines)
