"""Application configuration via environment variables.

All runtime-tunable knobs are exposed as pydantic-settings fields so they can
be overridden through ``.env`` or process environment variables without code
changes.  The ``Settings`` instance is frozen after creation to prevent
accidental mutation at runtime.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for the Issue Agent application.

    Fields are grouped by subsystem: LLM provider, GitHub integration,
    agent behaviour, review, and runtime behaviour.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    # ── LLM provider ─────────────────────────────────────────────────
    openai_api_key: str = Field(min_length=1)
    openai_base_url: str = "https://api.deepseek.com"
    openai_model: str = Field(default="deepseek-flash", min_length=1)
    openai_thinking: Literal["enabled", "disabled"] = "enabled"
    openai_reasoning_effort: Literal["high", "max"] = "high"
    openai_timeout: float = Field(default=180.0, gt=0, le=300, description="DeepSeek thinking mode often needs 60-120s")
    # SDK 层不重试：报告生成/审查已有应用层重试（max_report_retries），避免双重重试放大延迟。
    openai_max_retries: int = Field(default=0, ge=0, le=5)
    # 估算费用用的单价（美元 / 百万 token）。默认贴近 DeepSeek 官方价；
    # 换供应商或调价时用环境变量覆盖，不影响实际计费，只影响报告里的估算值。
    input_token_price_per_million: float = Field(default=0.27, ge=0, le=100)
    output_token_price_per_million: float = Field(default=1.10, ge=0, le=1000)

    # ── GitHub integration ───────────────────────────────────────────
    github_token: str | None = None
    github_timeout: float = Field(default=30.0, gt=0, le=120, description="HTTP timeout for GitHub API calls")
    github_max_retries: int = Field(default=3, ge=0, le=5, description="App-level retries for transient GitHub errors")
    github_max_file_bytes: int = Field(default=512_000, ge=4_096, le=2_000_000)
    github_cache_ttl_seconds: float = Field(default=300.0, ge=0, le=3_600)
    github_cache_max_entries: int = Field(default=512, ge=16, le=10_000)
    github_cache_max_bytes: int = Field(default=67_108_864, ge=1_048_576, le=1_073_741_824)
    github_max_tree_entries: int = Field(default=200_000, ge=1_000, le=1_000_000)

    # ── Tool execution ───────────────────────────────────────────────
    # 单个工具调用（如 search_code/grep_content 调用 GitHub API）的超时上限。
    # 防止网络抖动或 GitHub 慢响应导致整个 stream 卡住，前端 SSE 无事件输出。
    tool_timeout: float = Field(default=60.0, gt=0, le=180, description="Per-tool execution timeout")
    # 单次调查的总时长硬上限：asyncio.timeout 会取消截止时仍在执行的子操作。
    # 超时状态由 stream 端点标记为 timeout 并转为明确的 error 事件。
    investigation_timeout: float = Field(
        default=600.0, gt=0, le=1800, description="Max wall-clock seconds for a single investigation"
    )

    # ── Agent behaviour ──────────────────────────────────────────────
    max_candidate_files: int = Field(default=12, ge=1, le=30)
    max_planning_paths: int = Field(default=80, ge=10, le=200)
    max_file_chars: int = Field(default=16_000, ge=1_000, le=50_000)
    max_total_context_chars: int = Field(default=80_000, ge=5_000, le=200_000)
    max_exploration_tokens: int = Field(
        default=2_000, ge=500, le=8_000, description="Output budget for each tool-planning model turn"
    )
    max_output_tokens: int = Field(default=8_000, ge=500, le=16_000)
    max_agent_iterations: int = Field(default=15, ge=3, le=40)
    max_parallel_tool_calls: int = Field(default=4, ge=1, le=12)
    max_duplicate_tool_rounds: int = Field(
        default=2, ge=1, le=5, description="Stop exploration after this many exact-repeat tool rounds"
    )
    max_investigation_ledger_chars: int = Field(default=12_000, ge=1_000, le=50_000)
    max_chat_tokens: int = Field(default=2_000, ge=500, le=16_000)
    max_issue_comments: int = Field(default=10, ge=0, le=100)
    max_issue_comment_chars: int = Field(default=2_000, ge=1, le=20_000)

    # ── Independent review ───────────────────────────────────────────
    independent_review: bool = True
    review_model: str | None = None
    review_max_tokens: int = Field(default=8_000, ge=500, le=16_000)
    # 报告生成/审查的重试次数（含首次）：第 1 次用原配置，中间几次带错误反馈保留 thinking，
    # 最后一次降级 thinking disabled 保底。默认 3 次：原配置 → 带反馈重试 → 降级保底。
    max_report_retries: int = Field(default=3, ge=1, le=5)
    max_review_context_chars: int = Field(default=32_000, ge=4_000, le=100_000)

    # ── Runtime behaviour ────────────────────────────────────────────
    language: str = Field(default="zh", pattern=r"^(zh|en)$")
    api_key: str | None = None
    write_mode: bool = False
    patch_validation_enabled: bool = False
    session_db_path: str = "data/sessions.db"
    session_stale_after_seconds: int = Field(default=300, ge=60, le=86_400)
    session_retention_days: int = Field(
        default=30, ge=1, le=365, description="Auto-purge completed sessions older than this"
    )
    max_pr_files: int = Field(default=20, ge=1, le=50)
    max_pr_total_bytes: int = Field(default=1_000_000, ge=4_096, le=10_000_000)
    max_session_import_bytes: int = Field(default=5_242_880, ge=65_536, le=52_428_800)
    # ── Circuit breaker ────────────────────────────────────────────────
    # LLM provider 熔断器：连续失败 N 次后快速拒绝，避免所有请求等到超时。
    circuit_breaker_threshold: int = Field(default=5, ge=2, le=20)
    circuit_breaker_recovery: float = Field(default=30.0, gt=1, le=300)
    # ── Batch processing ───────────────────────────────────────────────
    # 批量分析并发数和队列容量：无外部 broker，纯 asyncio 实现。
    batch_max_concurrent: int = Field(default=2, ge=1, le=8)
    batch_max_queue_size: int = Field(default=100, ge=1, le=500)
    batch_max_history: int = Field(default=100, ge=10, le=10_000)
    # ── Concurrency & cost budget ────────────────────────────────────
    # 同时进行的调查上限（/stream 与新会话 /chat）。限流按“请求数/窗口”计，
    # 而一次 /stream 只算 1 次请求却可能跑 10 分钟，因此还需要并发闸门兜住成本与资源。
    max_concurrent_investigations: int = Field(default=3, ge=1, le=32)
    # 单次调查的估算成本上限（美元）。0 = 不限制；超限时在迭代间隙中止并返回 error 事件。
    max_session_estimated_cost_usd: float = Field(default=0.0, ge=0, le=1000)

    # ── Rate limiting ────────────────────────────────────────────────
    # 按 API key 的滑动窗口限流（main.py 的 RateLimitMiddleware 使用）
    rate_limit_requests: int = Field(default=30, ge=1, le=1000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    # 受信反向代理 IP（逗号分隔，如 "10.0.0.1,172.18.0.1"）。仅当直连对端是受信
    # 代理时才采纳 X-Forwarded-For 首跳作为限流客户端 IP；默认空 = 永不信任转发头，
    # 防止客户端伪造 XFF 绕过限流。容器反代场景必须配置，否则全员共享代理 IP 配额。
    forwarded_allow_ips: str = ""
    # 服务实际绑定地址（仅用于安全姿态提示，不影响监听）。Docker/公网部署时设为
    # 实际 --host 值：未配置 API_KEY 且绑定非 loopback 时 /health 与首页持续告警。
    app_host: str = "127.0.0.1"


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings singleton."""
    return Settings()  # type: ignore[call-arg]
