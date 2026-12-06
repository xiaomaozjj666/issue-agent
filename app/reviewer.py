"""Independent reviewer agent for evidence-grounded investigation reports.

重试策略通过 retry.build_attempt_plan 构造 options（thinking 降级逻辑集中管理），
messages 由 reviewer 自行构造（需额外附加 assistant 消息承认上次输出 + user 反馈）。
"""

import json
import logging
from time import monotonic

from openai import AsyncOpenAI
from pydantic import ValidationError

from app.circuit_breaker import CircuitBreaker
from app.config import Settings
from app.disproval import apply_disproval, evaluate_disproval, format_disproval_summary
from app.errors import ReviewResponseError
from app.evidence import EvidenceValidator
from app.i18n import (
    get_review_output_prompt,
    get_review_retry_prompt,
    get_review_system_prompt,
)
from app.json_utils import extract_json
from app.models import AnalysisReport, IssueData, ReviewAudit, ReviewOutcome
from app.patch_audit import format_patch_audit_feedback
from app.provider import record_model_request, record_model_usage
from app.retry import build_attempt_plan
from app.source_context import bound_text_head_tail, render_numbered_source

logger = logging.getLogger(__name__)


class ReviewerAgent:
    """Review an investigator report using only independently supplied source evidence."""

    def __init__(
        self, settings: Settings, client: AsyncOpenAI, *, circuit_breaker: CircuitBreaker | None = None
    ) -> None:
        self.settings = settings
        self._client = client
        self._circuit_breaker = circuit_breaker

    async def review(
        self,
        *,
        issue: IssueData,
        report: AnalysisReport,
        file_cache: dict[str, str],
        files_read: list[str],
        line_counts: dict[str, int],
        metrics: dict | None = None,
        deadline: float | None = None,
        source_coverage: list[dict] | None = None,
    ) -> ReviewOutcome:
        original_payload = report.model_dump(
            exclude={"review_audit", "files_examined", "evidence_audit", "patch_audit", "coverage_ledger", "disproval"}
        )
        prior_coverage_ledger = report.coverage_ledger
        context = _build_review_context(
            issue,
            report,
            file_cache,
            files_read,
            self.settings.max_review_context_chars,
            source_coverage,
        )
        base_messages = [
            {"role": "system", "content": get_review_system_prompt(self.settings.language)},
            {"role": "user", "content": f"{context}\n\n{get_review_output_prompt()}"},
        ]

        # temperature 全程统一为 0，避免保底重试反而更不确定。
        review_model = self.settings.review_model or self.settings.openai_model
        outcome: ReviewOutcome | None = None
        last_raw_content = ""
        last_failure_reason = ""
        total_attempts = max(self.settings.max_report_retries, 1)

        def _review_feedback_builder(raw: str, reason: str) -> str:
            """构造 reviewer 特有的重试反馈：assistant 承认 + user 指正。

            build_attempt_plan 只追加单条 user 消息，reviewer 需要先放 assistant
            承认上次输出。这里把两条消息合并为一条 user 消息（带上下文标记），
            避免 build_attempt_plan 的 messages 构造逻辑被污染。
            """
            return get_review_retry_prompt(raw, reason)

        for attempt in range(total_attempts):
            if deadline is not None and monotonic() > deadline:
                raise TimeoutError(f"Review exceeded process deadline at {deadline - monotonic():.1f}s remaining")
            record_model_request(metrics, "review", retry=attempt > 0)
            is_last = attempt == total_attempts - 1
            # 用 build_attempt_plan 统一构造 options（thinking 降级逻辑集中管理）
            plan = build_attempt_plan(
                self.settings,
                base_messages=base_messages,
                last_raw_content=last_raw_content,
                last_failure_reason=last_failure_reason,
                attempt=attempt,
                total_attempts=total_attempts,
                temperature=0,
                model=review_model,
                retry_feedback_builder=_review_feedback_builder if attempt > 0 else None,
            )

            # reviewer 特有：重试时在 base_messages + user 反馈之间插入 assistant 消息
            if attempt == 0:
                attempt_messages = plan.messages
            else:
                attempt_messages = [
                    *base_messages,
                    {"role": "assistant", "content": last_raw_content or "(empty response)"},
                    {"role": "user", "content": get_review_retry_prompt(last_raw_content, last_failure_reason)},
                ]

            if self._circuit_breaker is not None:
                response = await self._circuit_breaker.call(
                    self._client.chat.completions.create,
                    **plan.options,
                    messages=attempt_messages,
                    response_format={"type": "json_object"},
                    max_tokens=self.settings.review_max_tokens,
                )
            else:
                response = await self._client.chat.completions.create(  # type: ignore[call-overload]
                    **plan.options,
                    messages=attempt_messages,
                    response_format={"type": "json_object"},
                    max_tokens=self.settings.review_max_tokens,
                )
            record_model_usage(metrics, response, "review")
            if not response.choices:
                last_raw_content = ""
                last_failure_reason = "The reviewer returned no choices"
                logger.warning("Reviewer returned no choices on attempt %d", attempt + 1)
                if not is_last:
                    continue
                raise ReviewResponseError("The reviewer returned no choices")

            content = response.choices[0].message.content
            if not content:
                last_raw_content = ""
                last_failure_reason = "The reviewer returned an empty response"
                logger.warning("Reviewer returned empty content on attempt %d", attempt + 1)
                if not is_last:
                    continue
                raise ReviewResponseError("The reviewer returned an empty response")

            try:
                outcome = ReviewOutcome.model_validate_json(extract_json(content))
            except ValidationError as error:
                last_raw_content = content
                last_failure_reason = str(error)
                logger.warning("Reviewer validation failed on attempt %d: %s", attempt + 1, error)
                if not is_last:
                    continue
                raise ReviewResponseError("The reviewer returned an invalid decision") from error
            break

        if outcome is None:
            raise ReviewResponseError(f"The reviewer failed after {total_attempts} attempts: {last_failure_reason}")

        outcome.report = EvidenceValidator().validate(
            outcome.report,
            files_read=files_read,
            line_counts=line_counts,
            file_cache=file_cache,
            source_coverage=source_coverage,
        )
        if outcome.report.coverage_ledger is None and prior_coverage_ledger is not None:
            outcome.report.coverage_ledger = prior_coverage_ledger
        disproval_audit = evaluate_disproval(
            outcome.report,
            files_read=files_read,
            file_cache=file_cache,
            line_counts=line_counts,
            reviewer_findings=outcome.findings,
        )
        outcome.report = apply_disproval(outcome.report, disproval_audit)
        reviewed_payload = outcome.report.model_dump(
            exclude={"review_audit", "files_examined", "evidence_audit", "patch_audit", "coverage_ledger", "disproval"}
        )
        if outcome.verdict == "approved" and reviewed_payload != original_payload:
            outcome.verdict = "revised"
            finding = (
                "审查结果修改了初版报告，因此状态已自动调整为 revised。"
                if self.settings.language == "zh"
                else "The reviewer changed the investigator report, so the verdict was normalized to revised."
            )
            if finding not in outcome.findings:
                outcome.findings.append(finding)
        outcome.report.review_audit = ReviewAudit(
            status=outcome.verdict,
            summary=outcome.summary,
            findings=outcome.findings[:10],
            reviewer_model=review_model,
        )
        logger.info("Independent review complete: verdict=%s findings=%d", outcome.verdict, len(outcome.findings))
        return outcome


def _build_review_context(
    issue: IssueData,
    report: AnalysisReport,
    file_cache: dict[str, str],
    files_read: list[str],
    max_chars: int,
    source_coverage: list[dict] | None = None,
) -> str:
    issue_data = {
        "repository": f"{issue.owner}/{issue.repo}",
        "number": issue.number,
        "title": issue.title,
        "body": issue.body[:4_000],
        "labels": issue.labels,
        "comments": [comment[:1_000] for comment in issue.comments[:5]],
    }
    report_data = report.model_dump(exclude={"review_audit"})
    if report_data.get("patch"):
        report_data["patch"] = str(report_data["patch"])[:4_000]
    coverage_context = ""
    if source_coverage:
        coverage_context = "\n\nSOURCE TRUNCATION METADATA\n" + json.dumps(
            source_coverage, ensure_ascii=False, separators=(",", ":")
        )
    patch_feedback = format_patch_audit_feedback(report.patch_audit, include_warnings=True)
    patch_audit_context = f"\n\nPATCH AUDIT REMEDIATION DIRECTIVES\n{patch_feedback}" if patch_feedback else ""
    disproval_brief = format_disproval_summary(report.disproval)
    disproval_context = f"\n\nDISPROVAL PRE-CHECK\n{disproval_brief}" if disproval_brief else ""
    prefix = (
        "ISSUE\n"
        + json.dumps(issue_data, ensure_ascii=False, indent=2)
        + "\n\nINVESTIGATOR REPORT\n"
        + json.dumps(report_data, ensure_ascii=False, indent=2)
        + patch_audit_context
        + disproval_context
        + coverage_context
        + "\n\nSOURCE EXCERPTS\n"
    )
    remaining = max(max_chars - len(prefix), 0)
    excerpts: list[str] = []
    evidence_paths = [item.path for item in report.evidence]
    ordered_paths = list(dict.fromkeys([*evidence_paths, *files_read]))
    source_paths = [path for path in ordered_paths if file_cache.get(path)]
    for index, path in enumerate(source_paths):
        if remaining <= 0:
            break
        content = file_cache[path]
        numbered = render_numbered_source(content)
        block = f"\n--- {path} ---\n{numbered}\n"
        allowance = remaining if index == len(source_paths) - 1 else remaining // (len(source_paths) - index)
        limited = bound_text_head_tail(block, allowance)
        excerpts.append(limited)
        remaining -= len(limited)
    return (prefix + "".join(excerpts))[:max_chars]
