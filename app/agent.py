"""Issue 调查 agent，调用 LLM 工具链，生成排查报告。

Architecture:
- ``IssueAgent`` owns the OpenAI client lifecycle and delegates report
  generation to ``ReportGenerator`` and evidence review to ``ReviewerAgent``.
- The streaming interface (``investigate_stream``) yields ``AgentEvent`` objects
  consumed by the SSE endpoint; the non-streaming ``investigate`` is a thin
  wrapper for CLI and backward compatibility.
- File pre-loading of issue-referenced paths runs concurrently via
  ``asyncio.gather`` to reduce wall-clock latency.
"""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from time import monotonic

import httpx
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessage

from app.circuit_breaker import CircuitBreaker
from app.config import Settings
from app.errors import ModelResponseError
from app.events import (
    AgentEvent,
    done_event,
    phase_event,
    report_event,
    review_event,
    start_event,
    thinking_event,
    tool_call_event,
    tool_result_event,
)
from app.evidence import EvidenceValidator
from app.github import GitHubClient, extract_referenced_paths, parse_issue_url, select_candidate_paths
from app.i18n import (
    get_chat_system_prompt,
    get_phase_label,
    get_review_unavailable_message,
    get_system_prompt,
    t,
)
from app.models import AnalysisReport, ChatResponse, IssueData, ReviewAudit
from app.provider import (
    apply_cost_estimate,
    chat_request_options,
    create_openai_client,
    iter_deltas,
    iter_stream_with_breaker,
    record_model_request,
    record_model_usage,
)
from app.report_generator import ReportGenerator
from app.reviewer import ReviewerAgent
from app.sessions import Session
from app.stuck_detector import StuckDetector
from app.symbol_graph import RelationKind, SymbolGraph, SymbolQueryResult
from app.tools import ToolExecutor, get_tool_definitions, parse_tool_call

logger = logging.getLogger(__name__)

__all__ = ["IssueAgent", "ModelResponseError"]


class IssueAgent:
    """GitHub issue investigation agent.

    Manages the OpenAI client lifecycle and coordinates the multi-phase
    investigation: fetch → preload → explore → verify → report → review.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: AsyncOpenAI | None = None,
        github_client: GitHubClient | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = client
        self._owns_client = client is None
        self._github_client = github_client
        self._circuit_breaker = circuit_breaker
        # 报告生成委托给独立的 ReportGenerator，避免 IssueAgent 单类过大。
        # client 延迟创建（_get_client），所以这里先用 None，首次生成报告时再绑定。
        self._report_generator: ReportGenerator | None = None

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.close()
        self._client = None
        self._report_generator = None

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = create_openai_client(self.settings)
            self._owns_client = True
        return self._client

    def _get_report_generator(self) -> ReportGenerator:
        """延迟创建 ReportGenerator，确保 client 已就绪。"""
        if self._report_generator is None:
            self._report_generator = ReportGenerator(
                self.settings, self._get_client(), circuit_breaker=self._circuit_breaker
            )
        return self._report_generator

    # ── streaming investigation ─────────────────────────────────────

    async def investigate_stream(
        self, issue_url: str, *, session: Session | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        """Run the complete investigation under one cancellable wall-clock deadline."""
        investigation_start = monotonic()
        deadline = investigation_start + self.settings.investigation_timeout
        message = f"Investigation exceeded {self.settings.investigation_timeout:.0f}s total timeout"
        try:
            # Unlike iteration-boundary checks, this cancels an in-flight GitHub/model
            # call, tool batch, report stream, or review at the absolute deadline.
            async with asyncio.timeout(self.settings.investigation_timeout):
                async for event in self._investigate_stream(
                    issue_url,
                    session=session,
                    investigation_start=investigation_start,
                    deadline=deadline,
                ):
                    yield event
        except TimeoutError as error:
            # Provider-specific timeouts before the process deadline retain their
            # original meaning; only the global cap is marked as investigation timeout.
            if monotonic() < deadline and "total timeout" not in str(error) and "process deadline" not in str(error):
                raise
            if session is not None:
                session.status = "failed"
                session.phase = "timeout"
                session.error_message = message
                session.metrics["timed_out"] = True
                session.metrics["timeout_seconds"] = self.settings.investigation_timeout
            raise TimeoutError(message) from None

    async def _investigate_stream(
        self,
        issue_url: str,
        *,
        session: Session | None,
        investigation_start: float,
        deadline: float,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Internal phases: fetching → preloading → exploring → report → review."""
        owner, repo, number = parse_issue_url(issue_url)
        logger.info("Investigating issue %s/%s#%d", owner, repo, number)
        if session is not None:
            session.metrics = {
                "model_calls": 0,
                "model_retries": 0,
                "tool_calls": 0,
                "duplicate_tool_calls": 0,
                "review_calls": 0,
                "files_read": 0,
            }
        yield phase_event("fetching", get_phase_label("fetching", self.settings.language))

        github_context = self._github_client or GitHubClient(
            self.settings.github_token,
            max_file_bytes=self.settings.github_max_file_bytes,
            timeout=self.settings.github_timeout,
            max_retries=self.settings.github_max_retries,
            cache_ttl=self.settings.github_cache_ttl_seconds,
            cache_max_entries=self.settings.github_cache_max_entries,
            cache_max_bytes=self.settings.github_cache_max_bytes,
            max_tree_entries=self.settings.github_max_tree_entries,
        )
        async with github_context as github:
            github_hits_before = int(getattr(github, "cache_hits", 0))
            github_misses_before = int(getattr(github, "cache_misses", 0))
            fetch_started = monotonic()
            issue = await github.get_issue(owner, repo, number)
            tree = await github.get_tree(issue)
            if session is not None:
                session.issue = issue
                session.tree = tree
                session.metrics["fetch_ms"] = round((monotonic() - fetch_started) * 1000)
            yield start_event(issue.title, len(tree))
            logger.info("Fetched issue: %r (%d comments, %d files)", issue.title, len(issue.comments), len(tree))

            executor = self._build_executor(github, issue, tree)
            referenced_paths = extract_referenced_paths(" ".join([issue.title, issue.body, *issue.comments]), tree)
            candidate_paths = select_candidate_paths(tree, issue, self.settings.max_candidate_files)
            executor.coverage_ledger.record_candidates(referenced_paths, referenced=True)
            executor.coverage_ledger.record_candidates(candidate_paths)
            if (
                session is not None
                and session.report is not None
                and session.report.coverage_ledger is not None
                and session.file_cache
            ):
                from app.coverage_ledger import content_hash

                current_hashes = {p: content_hash(c) for p, c in session.file_cache.items()}
                executor.coverage_ledger.merge_prior_ledger(
                    session.report.coverage_ledger,
                    current_file_hashes=current_hashes,
                )
            messages = self._build_initial_messages(issue, tree, referenced_paths)

            # 预读 issue 文本中明确引用的文件路径，确保关键源码进入 file_cache。
            # 并行读取减少网络等待；受 max_files 限制避免过度消耗上下文预算。
            if referenced_paths:
                yield phase_event(
                    "preloading",
                    get_phase_label("preloading", self.settings.language, count=len(referenced_paths)),
                )
                preload_paths = referenced_paths[: self.settings.max_candidate_files]

                async def _preload_one(path: str) -> tuple[str, str | None]:
                    try:
                        result = await executor.execute("read_file", {"path": path})
                        return path, result
                    except Exception as error:
                        logger.warning("Pre-read of issue-referenced path %s failed: %s", path, error)
                        return path, None

                preload_results = await asyncio.gather(*[_preload_one(p) for p in preload_paths])
                for path, result in preload_results:
                    if result is not None:
                        yield tool_call_event("read_file", {"path": path, "auto": "issue-referenced"}, 0)
                        yield tool_result_event("read_file", result)
                        if session is not None:
                            session.metrics["tool_calls"] = int(session.metrics.get("tool_calls", 0)) + 1

            yield phase_event("exploring", get_phase_label("exploring", self.settings.language))

            tools = get_tool_definitions(self.settings)
            client = self._get_client()
            stuck_detector = StuckDetector(max_exact_repeat_rounds=self.settings.max_duplicate_tool_rounds)
            exploration_started = monotonic()
            for iteration in range(self.settings.max_agent_iterations):
                # L3：调查总时长上限检测，在每轮迭代前检查，超时即抛出
                # 避免模型反复调用工具陷入死循环，耗尽 API 额度
                if monotonic() > deadline:
                    raise TimeoutError(
                        f"Investigation exceeded {self.settings.investigation_timeout:.0f}s total timeout"
                    )
                self._enforce_cost_budget(session)
                record_model_request(session.metrics if session is not None else None, "exploration")
                if self._circuit_breaker is not None:
                    response = await self._circuit_breaker.call(
                        client.chat.completions.create,
                        **chat_request_options(self.settings),
                        messages=messages,  # type: ignore[arg-type]
                        tools=tools,  # type: ignore[arg-type]
                        max_tokens=self.settings.max_exploration_tokens,
                    )
                else:
                    response = await client.chat.completions.create(
                        **chat_request_options(self.settings),
                        messages=messages,  # type: ignore[arg-type]
                        tools=tools,  # type: ignore[arg-type]
                        max_tokens=self.settings.max_exploration_tokens,
                    )
                record_model_usage(session.metrics if session is not None else None, response, "exploration")

                if not response.choices:
                    raise ModelResponseError("The model returned no choices")

                msg = response.choices[0].message
                content = msg.content or ""
                messages.append(_serialize_message(msg))

                if content and not msg.tool_calls:
                    yield thinking_event(content)

                if not msg.tool_calls:
                    logger.info("Agent finished exploration after %d iterations", iteration + 1)
                    break

                parsed_calls = [(tc, *parse_tool_call(tc)) for tc in msg.tool_calls]
                for _tc, name, args in parsed_calls:
                    logger.info("Tool call %d: %s(%s)", iteration + 1, name, args)
                    yield tool_call_event(name, args, iteration + 1)
                    if session is not None:
                        session.metrics["tool_calls"] = int(session.metrics.get("tool_calls", 0)) + 1

                tool_started = monotonic()
                results, duplicate_count = await executor.execute_many(
                    [(name, args) for _tc, name, args in parsed_calls],
                    timeout=self.settings.tool_timeout,
                )
                if session is not None:
                    session.metrics["tool_ms"] = int(session.metrics.get("tool_ms", 0)) + round(
                        (monotonic() - tool_started) * 1000
                    )
                if session is not None and duplicate_count:
                    session.metrics["duplicate_tool_calls"] = (
                        int(session.metrics.get("duplicate_tool_calls", 0)) + duplicate_count
                    )

                for (tc, name, _args), result in zip(parsed_calls, results, strict=True):
                    if session is not None:
                        # 同步 files_read 快照，让前端实时显示已读文件数（而非等到报告阶段）
                        session.metrics["files_read"] = len(executor.files_read)
                        if executor.pr_proposal is not None:
                            session.pending_pr = executor.pr_proposal
                    yield tool_result_event(name, result)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

                stuck = stuck_detector.record_round(
                    [(name, args) for _tc, name, args in parsed_calls],
                    results,
                    duplicate_count=duplicate_count,
                )
                if stuck is not None:
                    if session is not None:
                        session.metrics["stuck_reason"] = stuck.reason
                    logger.info(
                        "Stopping exploration (%s after %d rounds): %s",
                        stuck.reason,
                        stuck.rounds,
                        stuck.detail,
                    )
                    break
            else:
                logger.warning("Agent reached max iterations (%d)", self.settings.max_agent_iterations)

            if session is not None:
                session.metrics["exploration_ms"] = round((monotonic() - exploration_started) * 1000)
            yield phase_event("verifying", get_phase_label("verifying", self.settings.language))
            # 流式生成报告：实时推送 reasoning 思考过程到前端，避免长时间黑盒等待
            report: AnalysisReport | None = None
            report_started = monotonic()
            async for item in self._get_report_generator().generate_stream(
                messages,
                executor,
                session.metrics if session is not None else None,
                deadline=deadline,
            ):
                if isinstance(item, AgentEvent):
                    yield item
                else:
                    report = item
            if report is None:
                raise ModelResponseError("Report generation did not produce a result")
            if session is not None:
                session.metrics["report_ms"] = round((monotonic() - report_started) * 1000)
            if self.settings.independent_review:
                yield phase_event("reviewing", get_phase_label("reviewing", self.settings.language))
                if session is not None:
                    session.metrics["review_calls"] = int(session.metrics.get("review_calls", 0)) + 1
                review_started = monotonic()
                try:
                    outcome = await ReviewerAgent(self.settings, client, circuit_breaker=self._circuit_breaker).review(
                        issue=issue,
                        report=report,
                        file_cache=executor.file_cache,
                        files_read=executor.files_read,
                        line_counts=executor.line_counts,
                        metrics=session.metrics if session is not None else None,
                        deadline=deadline,
                        source_coverage=executor.source_coverage,
                    )
                    report = outcome.report
                except Exception as error:
                    # provider 自身的评审超时仍可降级；只有全调查 deadline 必须终止，
                    # 避免超时后被包装成“评审不可用”并继续输出成功报告。
                    if isinstance(error, TimeoutError) and (
                        monotonic() >= deadline or "process deadline" in str(error)
                    ):
                        raise
                    logger.exception("Independent review failed; preserving deterministically validated report")
                    message = get_review_unavailable_message(self.settings.language)
                    report.review_audit = ReviewAudit(status="unavailable", summary=message)
                    if message not in report.risks:
                        report.risks.append(message)
                if session is not None:
                    session.metrics["review_ms"] = round((monotonic() - review_started) * 1000)
                yield review_event(
                    report.review_audit.status,
                    report.review_audit.summary,
                    report.review_audit.findings,
                )
            if session is not None:
                session.file_cache = executor.file_cache
                session.files_read = executor.files_read
                session.report = report
                session.metrics["files_read"] = len(executor.files_read)
                if report.coverage_ledger is not None:
                    session.metrics["coverage_ratio"] = report.coverage_ledger.coverage_ratio
                    session.metrics["blind_spots"] = len(report.coverage_ledger.blind_spots)
                if report.disproval is not None:
                    session.metrics["disproval_verdict"] = report.disproval.verdict
                session.metrics["github_cache_hits"] = int(getattr(github, "cache_hits", 0)) - github_hits_before
                session.metrics["github_cache_misses"] = int(getattr(github, "cache_misses", 0)) - github_misses_before
                apply_cost_estimate(session.metrics, self.settings)

            yield report_event(report.model_dump())

            # 结构化完成日志：便于运维监控和性能分析
            elapsed_ms = round((monotonic() - investigation_start) * 1000)
            logger.info(
                "Investigation complete: issue=%s/%s#%d elapsed_ms=%d "
                "model_calls=%s tool_calls=%s files_read=%s tokens=%s cost_usd=%s confidence=%s",
                owner,
                repo,
                number,
                elapsed_ms,
                session.metrics.get("model_calls", 0) if session else "n/a",
                session.metrics.get("tool_calls", 0) if session else "n/a",
                session.metrics.get("files_read", 0) if session else "n/a",
                session.metrics.get("total_tokens", 0) if session else "n/a",
                session.metrics.get("estimated_cost_usd", "n/a") if session else "n/a",
                report.confidence,
            )

            yield done_event()

    # ── non‑streaming wrappers (backward‑compatible) ─────────────────

    async def investigate(self, issue_url: str, *, session: Session | None = None) -> AnalysisReport:
        # 不全程持锁：与 /stream 端点一致，investigate_stream 内部修改 session 状态
        # 时不持有 session.lock。全程持锁会阻塞 PATCH/DELETE 等操作长达数分钟。
        return await self._investigate_from_stream(issue_url, session=session)

    async def _investigate_from_stream(self, issue_url: str, *, session: Session | None = None) -> AnalysisReport:
        report: AnalysisReport | None = None
        async for event in self.investigate_stream(issue_url, session=session):
            if event.type == "report" and event.data:
                report = AnalysisReport(**event.data)
        if report is None:
            raise ModelResponseError("Investigation did not produce a report")
        return report

    # ── chat ─────────────────────────────────────────────────────────

    async def chat(self, session: Session, message: str) -> ChatResponse:
        # 有意全程持锁：同一会话的并发 chat 串行化（有测试锁定该行为），
        # 并保证消息追加/裁剪的原子性。与 /stream 的"不全程持锁"策略不同——
        # chat 是短交互（单次 LLM 往返），持锁阻塞面有限。
        async with session.lock:
            return await self._chat(session, message)

    async def chat_stream(self, session: Session, message: str) -> AsyncGenerator[dict, None]:
        """Stream chat reply token-by-token via SSE-friendly events.

        Yields dicts with shapes:
            {"type": "delta", "content": str}        # incremental content chunk
            {"type": "tool_call", "name": str}       # tool invocation notification
            {"type": "done", "reply": str, "tools_used": list[str]}
            {"type": "error", "message": str}

        Lock is NOT held across the LLM stream — only across state mutations
        (message append / metrics update) inside ``_chat_stream``. This prevents
        a slow SSE consumer from blocking concurrent operations on the same
        session (e.g. cancellation requests). Errors are surfaced as ``error``
        events so the SSE consumer can render them inline without aborting.
        """
        try:
            async for event in self._chat_stream(session, message):
                yield event
        except Exception as exc:  # noqa: BLE001 — surfaced to client via SSE
            logger.exception("chat_stream failed for session %s", session.session_id)
            yield {"type": "error", "message": _friendly_chat_error(exc)}

    async def _chat_prepare(self, session: Session, message: str) -> tuple[GitHubClient, ToolExecutor, list[dict]]:
        """Chat 共享初始化：校验 session、构建 executor 与 messages。

        返回 (github, executor, messages)。调用方负责 ``async with github`` 管理
        client 生命周期，消除 _chat / _chat_stream 的重复初始化逻辑。
        """
        if session.issue is None:
            raise ValueError("Session not initialized")

        github = self._github_client or GitHubClient(
            self.settings.github_token,
            max_file_bytes=self.settings.github_max_file_bytes,
            timeout=self.settings.github_timeout,
            max_retries=self.settings.github_max_retries,
            cache_ttl=self.settings.github_cache_ttl_seconds,
            cache_max_entries=self.settings.github_cache_max_entries,
            cache_max_bytes=self.settings.github_cache_max_bytes,
            max_tree_entries=self.settings.github_max_tree_entries,
        )
        try:
            executor = self._build_executor(
                github,
                session.issue,
                session.tree,
                file_cache=session.file_cache,
                files_read=session.files_read,
            )
            investigation_context = _build_investigation_context(session)
            session.messages.append({"role": "user", "content": message})
            messages = [
                {"role": "system", "content": get_chat_system_prompt()},
                {"role": "system", "content": investigation_context},
                *session.messages,
            ]
        except Exception:
            # _chat_prepare 抛异常时，新建的 GitHubClient 未进入 async with，
            # 必须手动关闭避免 httpx 连接池泄漏
            if self._github_client is None:
                await github.aclose()
            raise
        return github, executor, messages

    def _chat_finalize(self, executor: ToolExecutor, session: Session) -> None:
        """Chat 共享收尾：回写 file_cache/files_read、更新费用估算并裁剪历史消息。"""
        session.file_cache = executor.file_cache
        session.files_read = executor.files_read
        apply_cost_estimate(session.metrics, self.settings)
        history_budget = self.settings.max_total_context_chars - sum(
            len(content) for content in session.file_cache.values()
        )
        _trim_session_messages(session.messages, max(history_budget, 0))

    async def _chat_execute_tools(
        self,
        executor: ToolExecutor,
        session: Session,
        tool_specs: list[tuple[str, str, dict]],  # (call_id, name, args)
        messages: list[dict],
    ) -> tuple[list[str], int]:
        """Execute parsed tool calls, update session metrics, append results.

        Shared between ``_chat`` and ``_chat_stream`` to eliminate the duplicated
        execute → metrics → append loop.  Returns (results, duplicate_count).
        """
        results, duplicate_count = await executor.execute_many(
            [(name, args) for _id, name, args in tool_specs],
            timeout=self.settings.tool_timeout,
        )
        if duplicate_count:
            session.metrics["duplicate_tool_calls"] = (
                int(session.metrics.get("duplicate_tool_calls", 0)) + duplicate_count
            )
        for (tc_id, _name, _args), result in zip(tool_specs, results, strict=True):
            session.metrics["tool_calls"] = int(session.metrics.get("tool_calls", 0)) + 1
            session.metrics["files_read"] = len(executor.files_read)
            if executor.pr_proposal is not None:
                session.pending_pr = executor.pr_proposal
            tool_msg = {"role": "tool", "tool_call_id": tc_id, "content": result}
            messages.append(tool_msg)
            session.messages.append(tool_msg)
        return results, duplicate_count

    async def _chat_stream(self, session: Session, message: str) -> AsyncGenerator[dict, None]:
        tools = get_tool_definitions(self.settings)
        # 本次 chat 尝试的起始消息位置：失败/取消时回滚到该位置，
        # 避免 dangling user 消息或半截工具回合污染下次对话的上下文。
        turn_start = len(session.messages)
        try:
            github, executor, messages = await self._chat_prepare(session, message)
        except BaseException:
            del session.messages[turn_start:]
            raise
        async with github:
            try:
                stuck_detector = StuckDetector(max_exact_repeat_rounds=self.settings.max_duplicate_tool_rounds)
                for _ in range(self.settings.max_agent_iterations):
                    self._enforce_cost_budget(session)
                    record_model_request(session.metrics, "chat")
                    collected_content_parts: list[str] = []
                    # 工具调用 chunk 按 index 累积：{index: {"id": ..., "name": ..., "arguments": "..."}}
                    tool_call_buffers: dict[int, dict[str, str]] = {}

                    stream = await self._call_llm_stream(
                        messages,
                        tools=tools,
                        max_tokens=self.settings.max_chat_tokens,
                    )
                    usage_response = None

                    def capture_usage(chunk) -> None:
                        nonlocal usage_response
                        if getattr(chunk, "usage", None) is not None:
                            usage_response = chunk

                    async for delta in iter_deltas(stream, on_chunk=capture_usage):
                        # 只透传最终回复内容，不展示 reasoning_content（思考过程）
                        if delta.content:
                            collected_content_parts.append(delta.content)
                            yield {"type": "delta", "content": delta.content}
                        if delta.tool_calls:
                            for tc in delta.tool_calls:
                                idx = tc.index if tc.index is not None else 0
                                entry = tool_call_buffers.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                                if tc.id:
                                    entry["id"] = tc.id
                                fn = getattr(tc, "function", None)
                                if fn is not None and fn.name:
                                    entry["name"] = fn.name
                                if fn is not None and fn.arguments:
                                    entry["arguments"] += fn.arguments
                    if usage_response is not None:
                        record_model_usage(session.metrics, usage_response, "chat")

                    collected_content = "".join(collected_content_parts)
                    # LLM 返回空 stream（零 chunk 或全部空 content）且无 tool 调用：
                    # 回滚已追加的 user 消息（避免 dangling user 无 assistant 回复污染下次上下文），
                    # 保留 file_cache 等已读取数据，直接报错让用户重试
                    if not collected_content and not tool_call_buffers:
                        if session.messages and session.messages[-1].get("role") == "user":
                            session.messages.pop()
                        yield {
                            "type": "error",
                            "message": "Model returned an empty response. Please try rephrasing your question.",
                        }
                        self._chat_finalize(executor, session)
                        return
                    serialized: dict = {"role": "assistant", "content": collected_content}
                    ordered_tool_calls = [tool_call_buffers[i] for i in sorted(tool_call_buffers)]
                    if ordered_tool_calls:
                        # 某些代理/网关返回空 tool_call id，生成合成 id 以保留工具调用意图
                        for idx, entry in enumerate(ordered_tool_calls):
                            if not entry["id"]:
                                entry["id"] = f"call_{idx}"
                        serialized["tool_calls"] = [
                            {
                                "id": entry["id"],
                                "type": "function",
                                "function": {"name": entry["name"], "arguments": entry["arguments"]},
                            }
                            for entry in ordered_tool_calls
                        ]
                    messages.append(serialized)
                    session.messages.append(serialized)

                    valid_tool_calls = serialized.get("tool_calls", [])
                    if not valid_tool_calls:
                        # 没有工具调用：回复完成
                        self._chat_finalize(executor, session)
                        yield {
                            "type": "done",
                            "reply": collected_content,
                            "tools_used": executor.tools_used,
                        }
                        return

                    # 有工具调用：先发出调用事件，再批量执行独立只读工具。
                    tool_specs: list[tuple[str, str, dict]] = []  # (call_id, name, args)
                    for entry in ordered_tool_calls:
                        name = entry["name"]
                        try:
                            args = json.loads(entry["arguments"]) if entry["arguments"] else {}
                        except json.JSONDecodeError:
                            args = {}
                        yield {"type": "tool_call", "name": name, "args": args}
                        tool_specs.append((entry["id"], name, args))

                    results, duplicate_count = await self._chat_execute_tools(executor, session, tool_specs, messages)
                    for (_tc_id, name, _args), result in zip(tool_specs, results, strict=True):
                        yield {"type": "tool_result", "name": name, "preview": result[:1200]}

                    stuck = stuck_detector.record_round(
                        [(name, args) for _tc_id, name, args in tool_specs],
                        results,
                        duplicate_count=duplicate_count,
                    )
                    if stuck is not None:
                        session.metrics["stuck_reason"] = stuck.reason
                        logger.info(
                            "Stopping chat stream loop (%s after %d rounds): %s",
                            stuck.reason,
                            stuck.rounds,
                            stuck.detail,
                        )
                        break

                # 达到迭代上限：追加一条 assistant 消息收尾，
                # 避免上下文以未完成的 tool_call 结尾导致下次 API 报错
                depth_reply = t("depth_limit")
                session.messages.append({"role": "assistant", "content": depth_reply})
                self._chat_finalize(executor, session)
                yield {
                    "type": "done",
                    "reply": depth_reply,
                    "tools_used": executor.tools_used,
                }
            except BaseException:
                # 异常/取消路径：先回滚本次尝试追加的全部消息（user + assistant + tool 回合），
                # 再 finalize。顺序不能反：_chat_finalize 内部会 trim 掉超预算的旧消息，
                # 使 turn_start 索引偏移，导致回滚不完整（残留 user 消息）。
                del session.messages[turn_start:]
                # finalize：回写 file_cache/files_read，保留 chat 期间已读文件
                self._chat_finalize(executor, session)
                raise

    async def _chat(self, session: Session, message: str) -> ChatResponse:
        tools = get_tool_definitions(self.settings)
        turn_start = len(session.messages)
        try:
            github, executor, messages = await self._chat_prepare(session, message)
        except BaseException:
            del session.messages[turn_start:]
            raise
        async with github:
            try:
                stuck_detector = StuckDetector(max_exact_repeat_rounds=self.settings.max_duplicate_tool_rounds)
                for _ in range(self.settings.max_agent_iterations):
                    self._enforce_cost_budget(session)
                    record_model_request(session.metrics, "chat")
                    response = await self._call_llm(messages, tools=tools, max_tokens=self.settings.max_chat_tokens)
                    record_model_usage(session.metrics, response, "chat")
                    if not response.choices:
                        raise ModelResponseError("The model returned no choices")
                    msg = response.choices[0].message
                    serialized = _serialize_message(msg)
                    messages.append(serialized)
                    session.messages.append(serialized)

                    if not msg.tool_calls:
                        self._chat_finalize(executor, session)
                        return ChatResponse(
                            session_id=session.session_id,
                            reply=msg.content or "",
                            tools_used=executor.tools_used,
                        )

                    tool_specs = [(tc.id, *parse_tool_call(tc)) for tc in msg.tool_calls]
                    results, duplicate_count = await self._chat_execute_tools(executor, session, tool_specs, messages)
                    stuck = stuck_detector.record_round(
                        [(name, args) for _tc_id, name, args in tool_specs],
                        results,
                        duplicate_count=duplicate_count,
                    )
                    if stuck is not None:
                        session.metrics["stuck_reason"] = stuck.reason
                        logger.info(
                            "Stopping chat loop (%s after %d rounds): %s",
                            stuck.reason,
                            stuck.rounds,
                            stuck.detail,
                        )
                        break
            except BaseException:
                # 先回滚再 finalize：finalize 的 trim 会使 turn_start 索引偏移（见 _chat_stream）
                del session.messages[turn_start:]
                self._chat_finalize(executor, session)
                raise

        depth_reply = t("depth_limit")
        session.messages.append({"role": "assistant", "content": depth_reply})
        self._chat_finalize(executor, session)
        return ChatResponse(
            session_id=session.session_id,
            reply=depth_reply,
            tools_used=executor.tools_used,
        )

    # ── report generation (thin wrappers for backward compatibility) ──
    # 实际逻辑已抽到 app.report_generator.ReportGenerator；
    # 这里保留方法名以兼容现有测试和调用方（CLI、tests/test_agent.py）。

    async def _generate_report(
        self, messages: list[dict], executor: ToolExecutor, metrics: dict | None = None
    ) -> AnalysisReport:
        return await self._get_report_generator().generate(messages, executor, metrics)

    def _build_report_messages(self, messages: list[dict], executor: ToolExecutor) -> list[dict]:
        return self._get_report_generator().build_report_messages(messages, executor)

    # ── helpers ──────────────────────────────────────────────────────

    def _build_initial_messages(
        self,
        issue: IssueData,
        tree: list[str],
        referenced_paths: list[str] | None = None,
    ) -> list[dict]:
        candidate_paths = select_candidate_paths(tree, issue, self.settings.max_planning_paths)
        # issue 文本中明确引用的路径优先列入候选列表前部，便于 LLM 第一时间定位
        if referenced_paths:
            seen = set(referenced_paths)
            remaining = [p for p in candidate_paths if p not in seen]
            candidate_paths = list(referenced_paths) + remaining
            candidate_paths = candidate_paths[: self.settings.max_planning_paths]
        tree_preview = candidate_paths if candidate_paths else tree[: self.settings.max_planning_paths]
        comments = [
            comment[: self.settings.max_issue_comment_chars]
            for comment in issue.comments[: self.settings.max_issue_comments]
        ]
        issue_context = json.dumps(
            {"title": issue.title, "body": issue.body[:5000], "labels": issue.labels, "comments": comments},
            ensure_ascii=False,
            indent=2,
        )
        referenced_hint = ""
        if referenced_paths:
            referenced_hint = (
                "\n\n=== Issue 显式引用的文件路径（必须 read_file 验证后再下结论）===\n"
                + "\n".join(referenced_paths)
                + "\n这些路径已被 issue 文本直接提及。任何关于它们的根因断言必须基于实际读取的代码内容，"
                "禁止基于文件名或路径推测。若路径不存在或读取失败，应在报告中明确标注。"
            )
        return [
            {"role": "system", "content": get_system_prompt()},
            {
                "role": "user",
                "content": (
                    f"Investigate this GitHub issue:\n{issue_context}\n\n"
                    f"Repository file tree ({len(tree)} files total, showing {len(tree_preview)} most relevant):\n"
                    + "\n".join(tree_preview)
                    + referenced_hint
                ),
            },
        ]

    @staticmethod
    def _has_valid_lines(lines: str | None, line_count: int) -> bool:
        return EvidenceValidator.has_valid_lines(lines, line_count)

    def _enforce_cost_budget(self, session: Session | None) -> None:
        """中止超出单次调查成本预算的运行（0 = 不限制）。

        成本只有「事后可见」是不够的：模型一旦陷入反复工具调用，唯二的上界是轮次与
        总时长，金额本身没有闸门。这里在每轮迭代前估算累计花费，超限即抛出，
        由 SSE 转成一条可读的 error 事件。
        """
        limit = self.settings.max_session_estimated_cost_usd
        if limit <= 0 or session is None:
            return
        metrics = session.metrics if isinstance(session.metrics, dict) else {}
        apply_cost_estimate(metrics, self.settings)
        spent = metrics.get("estimated_cost_usd")
        if isinstance(spent, (int, float)) and spent > limit:
            raise ModelResponseError(
                f"Investigation stopped: estimated cost ${float(spent):.4f} exceeded the configured "
                f"budget ${limit:.4f} (MAX_SESSION_ESTIMATED_COST_USD)"
            )

    async def _call_llm(self, messages: list[dict], *, tools: list | None = None, max_tokens: int | None = None):
        client = self._get_client()
        kwargs: dict = {
            **chat_request_options(self.settings),
            "messages": messages,
            "max_tokens": max_tokens or self.settings.max_output_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self._circuit_breaker is not None:
            return await self._circuit_breaker.call(client.chat.completions.create, **kwargs)
        return await client.chat.completions.create(**kwargs)

    async def _call_llm_stream(
        self,
        messages: list[dict],
        *,
        tools: list | None = None,
        max_tokens: int | None = None,
    ):
        """Stream chat completion chunks from the model.

        Returns an async iterable of ``ChatCompletionChunk``. Caller
        accumulates ``delta.content`` and ``delta.tool_calls``
        fragments; reasoning_content is ignored (not shown to user).
        """
        client = self._get_client()
        kwargs: dict = {
            **chat_request_options(self.settings),
            "messages": messages,
            "max_tokens": max_tokens or self.settings.max_output_tokens,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self._circuit_breaker is not None:
            stream = await self._circuit_breaker.call(client.chat.completions.create, **kwargs)
            # call() 在拿到响应对象时就记成功（此时一个 token 都还没到）：把真实结果
            # 推迟到流消费完再补报，否则中途断流/超时永远不进熔断统计（还会清零失败数）。
            return iter_stream_with_breaker(stream, self._circuit_breaker)
        return await client.chat.completions.create(**kwargs)

    def _build_executor(self, github: GitHubClient, issue: IssueData, tree: list[str], **kwargs) -> ToolExecutor:
        return ToolExecutor(
            github,
            self.settings,
            issue,
            tree,
            max_files=self.settings.max_candidate_files,
            max_file_chars=self.settings.max_file_chars,
            max_total_context_chars=self.settings.max_total_context_chars,
            **kwargs,
        )

    @staticmethod
    def query_symbol_graph(
        files: dict[str, str],
        symbol: str,
        *,
        relation: RelationKind = "all",
        known_paths: list[str] | None = None,
        path: str | None = None,
    ) -> SymbolQueryResult:
        """Read-only helper querying 1-hop definitions/imports/callers/callees over source files."""
        graph = SymbolGraph.from_files(files, known_paths=known_paths)
        return graph.query(symbol, relation=relation, path=path)


# ── module‑level helpers ────────────────────────────────────────────


def _serialize_message(message: ChatCompletionMessage) -> dict:
    """Serialize an OpenAI ChatCompletionMessage into a plain dict for context storage."""
    msg: dict = {"role": "assistant", "content": message.content or ""}
    reasoning_content = getattr(message, "reasoning_content", None)
    if reasoning_content:
        msg["reasoning_content"] = reasoning_content
    if message.tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.function.name, "arguments": tc.function.arguments},  # type: ignore[union-attr]
            }
            for tc in message.tool_calls
        ]
    return msg


def friendly_chat_error(exc: Exception) -> str:
    """Map SDK/network exceptions to user-friendly messages for SSE error events.

    Public alias so /stream and /chat/stream endpoints share the same mapping.
    """
    return _friendly_chat_error(exc)


def _friendly_chat_error(exc: Exception) -> str:
    """Map SDK/network exceptions to user-friendly messages for SSE error events."""
    status = getattr(exc, "status_code", None)
    if status == 401:
        return "API key is invalid. Please check the configuration."
    if status == 429:
        return "Model rate limit reached. Please wait a moment and retry."
    if status is not None and 500 <= status < 600:
        return f"Model service error (HTTP {status}). Please retry shortly."
    # 优先用异常类型匹配，避免依赖类名字符串（SDK 版本升级后类名可能变化）
    if isinstance(exc, asyncio.TimeoutError):
        if str(exc).startswith("Investigation exceeded"):
            return str(exc)
        return "Model response timed out. Please try again."
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        return "Unable to connect to the model service. Check your network."
    # openai SDK 的 APIConnectionError 是 httpx 网络异常的子类，上面已覆盖；
    # 但若 openai 抛出非 httpx 的连接异常，用类名兜底匹配
    name = type(exc).__name__
    if "Timeout" in name:
        return "Model response timed out. Please try again."
    if "Connection" in name or "APIConnection" in name:
        return "Unable to connect to the model service. Check your network."
    # 应用级异常（ValueError/KeyError 等内置异常）消息可读且无敏感信息，透传
    # 其他未知异常只返回类型名，避免泄漏 SDK 内部文本（URL/key 片段）
    if isinstance(exc, (ValueError, KeyError, TypeError, AttributeError, RuntimeError)):
        return str(exc)[:500]
    return f"Internal error: {type(exc).__name__}"


def _trim_session_messages(messages: list[dict], max_chars: int, max_messages: int = 50) -> None:
    def message_size(message: dict) -> int:
        size = len(str(message.get("content", "")))
        for tool_call in message.get("tool_calls", []):
            function = tool_call.get("function", {})
            size += len(str(function.get("arguments", "")))
        return size

    turns: list[list[dict]] = []
    for message in messages:
        if message.get("role") == "user" or not turns:
            turns.append([])
        turns[-1].append(message)

    retained: list[list[dict]] = []
    used = 0
    message_count = 0
    for turn in reversed(turns):
        turn_size = sum(message_size(message) for message in turn)
        if used + turn_size > max_chars or message_count + len(turn) > max_messages:
            if retained:
                break
            # 首个保留的 turn 超预算：剔除 tool_calls/tool 结果，只保留对话内容
            filtered = [
                message
                for message in turn
                if message.get("role") == "user"
                or (message.get("role") == "assistant" and not message.get("tool_calls"))
            ][-max_messages:]
            if not filtered:
                # 过滤后为空（整个 turn 全是 tool 调用）：跳过此 turn，继续看更早的 turn，
                # 避免因最近一轮全是工具调用就丢失全部历史上下文
                continue
            turn = filtered
            turn_size = sum(message_size(message) for message in turn)
        retained.append(turn)
        used += turn_size
        message_count += len(turn)
        if used >= max_chars:
            break

    selected = [message for turn in reversed(retained) for message in turn]
    total = sum(message_size(message) for message in selected)
    for message in selected:
        overflow = total - max_chars
        if overflow <= 0:
            break
        content = str(message.get("content", ""))
        removed = min(len(content), overflow)
        message["content"] = content[removed:]
        total -= removed
    messages[:] = selected


def _build_investigation_context(session: Session) -> str:
    if session.report is None:
        return t("no_investigation")
    report = session.report
    parts = [t("investigation_context_header"), ""]
    parts.append(f"Summary: {report.summary}")
    parts.append(f"Root Cause: {report.root_cause}")
    parts.append(f"Confidence: {report.confidence}")
    if report.evidence:
        parts.append("Evidence:")
        for ev in report.evidence:
            parts.append(f"  - {ev.path} {ev.lines or ''}: {ev.reason or ''}")
    if report.proposed_changes:
        parts.append("Proposed Changes:")
        for i, change in enumerate(report.proposed_changes, 1):
            parts.append(f"  {i}. {change}")
    if report.files_examined:
        parts.append(f"Files Examined: {', '.join(report.files_examined)}")
    parts.append("")
    parts.append(t("investigation_context_footer"))
    return "\n".join(parts)
