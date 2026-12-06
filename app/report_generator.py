"""报告生成器：从 IssueAgent 抽离的报告生成业务逻辑。

包含：
- _build_report_messages: 构造最终报告生成的消息上下文（系统提示 + issue + 调查账本 + 已读源码 + 输出指令）
- _generate_report_stream: 流式生成报告，实时 yield reasoning_event
- _generate_report: 非流式兼容包装器（供 CLI 和测试使用）
- _append_report_retry_feedback: 重试时附加错误反馈

参考主流 reasoning 模型的业界实践：
- 流式输出 reasoning_content，避免长时间黑盒等待
- 多级重试：第 1 次 thinking enabled + reasoning_effort high，
  中间次 thinking enabled + 错误反馈，最后一次 thinking disabled 保底
- 业务层自控重试，SDK max_retries=0 避免叠加
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from time import monotonic

from openai import AsyncOpenAI
from pydantic import ValidationError

from app.circuit_breaker import CircuitBreaker
from app.config import Settings
from app.errors import ModelResponseError
from app.events import AgentEvent, reasoning_event
from app.evidence import EvidenceValidator
from app.i18n import get_final_output_prompt, get_report_phase_instruction, get_report_retry_prompt
from app.json_utils import extract_json
from app.models import AnalysisReport
from app.patch_audit import format_patch_audit_feedback, should_block_patch
from app.provider import iter_deltas, iter_stream_with_breaker, record_model_request, record_model_usage
from app.retry import build_attempt_plan
from app.source_context import bound_text_head_tail, render_numbered_source
from app.tools import ToolExecutor

logger = logging.getLogger(__name__)


def _source_coverage(executor: ToolExecutor) -> list[dict]:
    """Read deterministic metadata while tolerating legacy executor test doubles."""
    coverage = getattr(executor, "source_coverage", [])
    return coverage if isinstance(coverage, list) else []


class ReportGenerator:
    """封装报告生成的所有逻辑，从 IssueAgent 解耦。

    IssueAgent 持有一个 ReportGenerator 实例，委托报告生成调用；
    旧的 _generate_report / _build_report_messages 等方法保留为 IssueAgent 上的薄包装，
    供现有测试和调用方继续使用，无需改动。
    """

    def __init__(
        self, settings: Settings, client: AsyncOpenAI, *, circuit_breaker: CircuitBreaker | None = None
    ) -> None:
        self._settings = settings
        self._client = client
        self._circuit_breaker = circuit_breaker

    async def generate_stream(
        self,
        messages: list[dict],
        executor: ToolExecutor,
        metrics: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> AsyncGenerator[AgentEvent | AnalysisReport, None]:
        """Stream report generation, yielding reasoning events for real-time display.

        If *deadline* is set (monotonic timestamp), a ``TimeoutError`` is raised
        before any retry attempt whose start would exceed it, preventing the
        report phase from running unbounded after the exploration timeout.
        """
        base_messages = self._build_report_messages(messages, executor)

        last_raw_content = ""
        last_failure_reason = ""
        total_attempts = max(self._settings.max_report_retries, 1)
        for attempt in range(total_attempts):
            if deadline is not None and monotonic() > deadline:
                raise TimeoutError(
                    f"Report generation exceeded process deadline at {deadline - monotonic():.1f}s remaining"
                )
            record_model_request(metrics, "report", retry=attempt > 0)
            plan = build_attempt_plan(
                self._settings,
                base_messages=base_messages,
                last_raw_content=last_raw_content,
                last_failure_reason=last_failure_reason,
                attempt=attempt,
                total_attempts=total_attempts,
                retry_feedback_builder=_build_retry_feedback,
            )

            # 流式调用：实时接收 reasoning_content 和 content 增量
            if self._circuit_breaker is not None:
                stream = await self._circuit_breaker.call(
                    self._client.chat.completions.create,
                    **plan.options,
                    messages=plan.messages,
                    response_format={"type": "json_object"},
                    max_tokens=self._settings.max_output_tokens,
                    stream=True,
                )
                # 熔断器在拿到响应对象时就记了成功；真实结果（中途断流/超时）
                # 必须等流消费完再补报，否则最主要的失败模式对熔断器完全不可见。
                stream = iter_stream_with_breaker(stream, self._circuit_breaker)
            else:
                stream = await self._client.chat.completions.create(  # type: ignore[call-overload]
                    **plan.options,
                    messages=plan.messages,
                    response_format={"type": "json_object"},
                    max_tokens=self._settings.max_output_tokens,
                    stream=True,
                )

            content_parts: list[str] = []
            has_choices = False
            usage_response = None

            def capture_usage(chunk) -> None:
                nonlocal usage_response
                if getattr(chunk, "usage", None) is not None:
                    usage_response = chunk

            async for delta in iter_deltas(stream, on_chunk=capture_usage):
                has_choices = True

                # 实时推送 reasoning_content 到前端（DeepSeek thinking 模式）
                reasoning = getattr(delta, "reasoning_content", None) or getattr(
                    getattr(delta, "reasoning", None), "content", None
                )
                if reasoning:
                    yield reasoning_event(reasoning)

                if delta.content:
                    content_parts.append(delta.content)
            if usage_response is not None:
                record_model_usage(metrics, usage_response, "report")

            if not has_choices:
                last_raw_content = ""
                last_failure_reason = "The model returned no choices"
                logger.warning("Report generation returned no choices on attempt %d", attempt + 1)
                if not plan.is_last:
                    continue
                raise ModelResponseError("The model returned no choices")

            content = "".join(content_parts)
            if not content:
                last_raw_content = ""
                last_failure_reason = "The model returned an empty response"
                logger.warning("Report generation returned empty content on attempt %d", attempt + 1)
                if not plan.is_last:
                    continue
                raise ModelResponseError("The model returned an empty response")

            json_text = extract_json(content)
            try:
                report = AnalysisReport.model_validate_json(json_text)
            except ValidationError as error:
                last_raw_content = content
                last_failure_reason = str(error)
                logger.warning("Report validation failed on attempt %d: %s", attempt + 1, error)
                if not plan.is_last:
                    continue
                raise ModelResponseError("The model returned an invalid analysis report") from error

            report = EvidenceValidator().validate(
                report,
                files_read=executor.files_read,
                line_counts=executor.line_counts,
                file_cache=executor.file_cache,
                source_coverage=_source_coverage(executor),
            )
            if should_block_patch(report.patch_audit) and not plan.is_last:
                last_raw_content = content
                last_failure_reason = format_patch_audit_feedback(report.patch_audit)
                logger.warning(
                    "PatchAudit blocked report on attempt %d (%d finding(s)); retrying with Fix directives",
                    attempt + 1,
                    len(report.patch_audit.findings) if report.patch_audit else 0,
                )
                continue
            logger.info(
                "Analysis complete: confidence=%s, evidence=%d, files=%d",
                report.confidence,
                report.evidence_audit.valid_references,
                len(report.files_examined),
            )
            yield report
            return

        raise ModelResponseError("The model returned an invalid analysis report")

    async def generate(
        self,
        messages: list[dict],
        executor: ToolExecutor,
        metrics: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> AnalysisReport:
        """非流式包装器：消费所有 reasoning 事件并返回最终报告。

        供 CLI 和不需要实时 reasoning 的调用方使用。
        """
        report: AnalysisReport | None = None
        async for item in self.generate_stream(messages, executor, metrics, deadline=deadline):
            if isinstance(item, AnalysisReport):
                report = item
        if report is None:
            raise ModelResponseError("Report generation did not produce a result")
        return report

    def build_report_messages(self, messages: list[dict], executor: ToolExecutor) -> list[dict]:
        """对外暴露的消息构造方法，供 IssueAgent._build_report_messages 委托调用。"""
        return self._build_report_messages(messages, executor)

    def _build_report_messages(self, messages: list[dict], executor: ToolExecutor) -> list[dict]:
        # 用有界调查事实和已读源码替代重复的原始工具 transcript，控制上下文同时保留关键结论。
        system_prompt = ""
        issue_context = ""
        for message in messages:
            role = message.get("role")
            if role == "system" and not system_prompt:
                system_prompt = str(message.get("content", ""))
            elif role == "user" and not issue_context:
                issue_context = str(message.get("content", ""))
            if system_prompt and issue_context:
                break

        final_output_prompt = get_final_output_prompt()
        # 预留输出预算和分隔符开销，剩余空间用于附加已读文件内容
        budget = max(
            self._settings.max_total_context_chars
            - len(system_prompt)
            - len(issue_context)
            - len(final_output_prompt)
            - 256,
            0,
        )

        user_parts: list[str] = []
        if issue_context:
            user_parts.append(issue_context)

        coverage = _source_coverage(executor)
        if coverage and budget > 0:
            metadata = json.dumps(coverage, ensure_ascii=False, separators=(",", ":"))
            limited_metadata = bound_text_head_tail(metadata, min(4_000, budget))
            user_parts.append("")
            user_parts.append("Source truncation metadata (omitted ranges were not inspected):")
            user_parts.append(limited_metadata)
            budget -= len(limited_metadata)

        ledger_text = "\n".join(executor.investigation_ledger)
        if ledger_text and budget > 0:
            ledger_budget = min(self._settings.max_investigation_ledger_chars, budget // 3)
            if ledger_budget > 0:
                limited_ledger = ledger_text[:ledger_budget]
                user_parts.append("")
                user_parts.append("Investigation ledger (bounded tool findings):")
                user_parts.append(limited_ledger)
                budget -= len(limited_ledger)

        source_paths = [path for path in executor.files_read if executor.file_cache.get(path)]
        if source_paths:
            user_parts.append("")
            user_parts.append("Source files examined (with line numbers):")
            for index, path in enumerate(source_paths):
                if budget <= 0:
                    break
                content = executor.file_cache[path]
                numbered = render_numbered_source(content)
                block = f"\n--- {path} ---\n{numbered}\n"
                # Fair-share the remaining budget across files and retain both ends
                # when line-number prefixes make a block larger than its raw source.
                allowance = budget if index == len(source_paths) - 1 else budget // (len(source_paths) - index)
                block = bound_text_head_tail(block, allowance)
                user_parts.append(block)
                budget -= len(block)

        user_parts.append("")
        user_parts.append(final_output_prompt)
        # 在最终输出指令之后追加"报告生成阶段"强约束，避免模型在 thinking 模式下
        # 把已读源码中的 L1/L500 行号前缀误当作工具调用参数输出
        user_parts.append("")
        user_parts.append(get_report_phase_instruction())

        final_messages: list[dict] = []
        if system_prompt:
            final_messages.append({"role": "system", "content": system_prompt})
        final_messages.append({"role": "user", "content": "\n".join(user_parts)})
        return final_messages


def _build_retry_feedback(last_raw_content: str, last_failure_reason: str) -> str:
    """构造报告生成重试时的 user 消息内容。"""
    return get_report_retry_prompt(
        previous_output=last_raw_content[:1500],
        validation_error=last_failure_reason[:1600],
    )
