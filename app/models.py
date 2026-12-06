import re
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator

ConfidenceLevel = Literal["low", "medium", "high"]
SessionStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
ReviewStatus = Literal["not_run", "approved", "revised", "unavailable"]

_LINES_PATTERN = re.compile(r"L\d+(?:-L?\d+)?")
# 允许 provider 的常见命名（deepseek-chat / gpt-4o / us.anthropic.claude-3 等），
# 拒绝空白/控制字符等明显畸形的取值（它们会被原样透传给 provider）。
_MODEL_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}"


class AnalyzeRequest(BaseModel):
    issue_url: HttpUrl


class StreamRequest(BaseModel):
    issue_url: HttpUrl | None = None
    session_id: str | None = None
    # 应用内设置覆盖：仅当显式提供时才覆盖服务端环境变量默认值
    language: Literal["zh", "en"] | None = None
    model: str | None = Field(default=None, pattern=_MODEL_PATTERN)
    thinking: Literal["enabled", "disabled"] | None = None
    reasoning_effort: Literal["high", "max"] | None = None
    review: bool | None = None

    @model_validator(mode="after")
    def _require_issue_or_session(self) -> "StreamRequest":
        if self.issue_url is None and self.session_id is None:
            raise ValueError("issue_url or session_id is required")
        return self


class CodeReference(BaseModel):
    path: str
    lines: str | None = Field(default=None, description="Line or range in L12 or L12-L18 format")
    reason: str | None = Field(default=None, description="Why this evidence supports the root cause")
    # 证据强度与类型：用于前端「证据强度图」按可信度可视化，并支持点击下钻到对应条目
    strength: Literal["weak", "moderate", "strong"] = "moderate"
    kind: Literal["code", "log", "test", "config", "docs"] = "code"
    # 该证据支撑的是哪一条结论（根因/影响/修复），缺省时视为支持整体根因
    claim: str | None = Field(default=None, description="Which conclusion this evidence supports")

    @field_validator("lines")
    @classmethod
    def _validate_lines_format(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not _LINES_PATTERN.fullmatch(value):
            raise ValueError("lines must use 'L12' or 'L12-L18' format")
        return value


class EvidenceAudit(BaseModel):
    valid_references: int = 0
    root_cause_supported: bool = False


class ReviewAudit(BaseModel):
    status: ReviewStatus = "not_run"
    summary: str = ""
    findings: list[str] = Field(default_factory=list)
    reviewer_model: str | None = None


class Hypothesis(BaseModel):
    """调查过程中提出过的备选解释。呈现实则拒绝的假设，是「论证严谨」的可视信号。"""

    statement: str
    status: Literal["accepted", "rejected", "open"] = "open"
    rationale: str = ""


class Impact(BaseModel):
    """问题影响面：严重度、发生可能性、波及的模块/文件（用于「波及范围图」）。"""

    severity: Literal["low", "medium", "high", "critical"] = "medium"
    likelihood: Literal["low", "medium", "high"] = "medium"
    blast_radius: list[str] = Field(default_factory=list)


class Reproduction(BaseModel):
    """复现路径：让结论可被第三方独立验证，是报告可信度的关键支撑。"""

    steps: list[str] = Field(default_factory=list)
    observed: str = ""
    expected: str = ""


class CommandExecution(BaseModel):
    """One actually attempted (or explicitly skipped) local validation command."""

    command: str
    phase: Literal["before_patch", "after_patch", "regression"]
    status: Literal["passed", "failed", "timeout", "not_run"] = "not_run"
    exit_code: int | None = None
    duration_ms: int = 0
    timeout_seconds: float
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class PatchValidationEvidence(BaseModel):
    """Auditable red-green evidence; ``passed`` requires execution of every phase."""

    status: Literal["passed", "failed", "not_reproduced", "timeout", "error"]
    summary: str
    repository_path: str
    base_sha: str
    patch_sha256: str
    before_patch: CommandExecution
    after_patch: CommandExecution
    regressions: list[CommandExecution] = Field(default_factory=list)
    workspace_cleaned: bool = False
    error: str | None = None


class PatchValidationRequest(BaseModel):
    """Maintainer-supplied commands for local patch validation, never LLM tool input."""

    repository_path: str = Field(min_length=1, max_length=4096)
    patch: str = Field(min_length=1, max_length=1_000_000)
    test_command: str = Field(max_length=8192)
    regression_commands: list[str] = Field(default_factory=list, max_length=10)
    base_sha: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{7,40}$")
    timeout_seconds: float = Field(default=120.0, gt=0, le=3600)
    max_output_bytes: int = Field(default=12_000, ge=100, le=100_000)
    confirm: bool = False

    @field_validator("repository_path", "patch")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value cannot be blank")
        return value

    @field_validator("test_command")
    @classmethod
    def _validate_test_command(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("test_command cannot be blank")
        return value.strip()

    @field_validator("regression_commands")
    @classmethod
    def _validate_regression_commands(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("regression_commands cannot contain blank commands")
        return [value.strip() for value in values]


class SourceLineRange(BaseModel):
    """1-based inclusive source line range."""

    start: int = Field(ge=1)
    end: int = Field(ge=1)


class SourceCoverage(BaseModel):
    """Deterministic disclosure of source omitted by context truncation."""

    path: str
    truncated: bool
    original_lines: int = Field(ge=1)
    original_chars: int = Field(ge=0)
    captured_chars: int = Field(ge=0)
    included_ranges: list[SourceLineRange] = Field(default_factory=list)
    omitted_ranges: list[SourceLineRange] = Field(default_factory=list)


PatchAuditSeverity = Literal["error", "warning"]
PatchAuditRuleGroup = Literal["applicability", "safety", "coverage"]
DisprovalVerdict = Literal["confirmed", "needs_validation", "rejected"]


class CoverageLedgerSummary(BaseModel):
    """Structured investigation coverage & blind-spot accounting."""

    files_listed: list[str] = Field(default_factory=list)
    files_inspected: list[str] = Field(default_factory=list)
    symbols_queried: list[str] = Field(default_factory=list)
    hypotheses_tested: list[str] = Field(default_factory=list)
    blind_spots: list[str] = Field(default_factory=list)
    coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    reused_files: list[str] = Field(default_factory=list)
    file_hashes: dict[str, str] = Field(default_factory=dict)


class DisprovalCheck(BaseModel):
    """One deterministic or reviewer-augmented adversarial disproval check."""

    claim: str
    status: DisprovalVerdict
    trace: str | None = None
    reason: str = ""
    unresolved_fact: str | None = None


class DisprovalAudit(BaseModel):
    """Strict 3-state adversarial disproval verdict for an AnalysisReport."""

    verdict: DisprovalVerdict = "needs_validation"
    verified_traces: list[str] = Field(default_factory=list)
    unresolved_facts: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    checks: list[DisprovalCheck] = Field(default_factory=list)
    capped_confidence: ConfidenceLevel | None = None
    capped_severity: Literal["low", "medium", "high", "critical"] | None = None
    summary: str = ""


class PatchAuditFinding(BaseModel):
    """Structured patch-audit finding with a deterministic, machine-actionable ``fix`` directive."""

    rule_id: str
    group: PatchAuditRuleGroup
    severity: PatchAuditSeverity
    message: str
    fix: str
    paths: list[str] = Field(default_factory=list)


class PatchAudit(BaseModel):
    """Deterministic hygiene, applicability, blast-radius, and effort audit for ``report.patch``."""

    applicability: Literal["verified", "mismatch", "unverified", "invalid_diff"]
    files_touched: list[str] = Field(default_factory=list)
    hunk_count: int = Field(default=0, ge=0)
    added_lines: int = Field(default=0, ge=0)
    removed_lines: int = Field(default=0, ge=0)
    unread_files: list[str] = Field(default_factory=list)
    protected_paths: list[str] = Field(default_factory=list)
    security_sensitive: bool = False
    has_test_changes: bool = False
    blast_radius_tier: Literal["small", "medium", "large"] = "small"
    review_effort: int = Field(default=1, ge=1, le=5)
    warnings: list[str] = Field(default_factory=list)
    findings: list[PatchAuditFinding] = Field(default_factory=list)


class AnalysisReport(BaseModel):
    summary: str
    root_cause: str
    confidence: ConfidenceLevel
    evidence: list[CodeReference]
    proposed_changes: list[str]
    patch: str | None = Field(default=None, description="Unified diff patch for the fix")
    tests: list[str]
    risks: list[str]
    files_examined: list[str] = Field(default_factory=list)
    source_coverage: list[SourceCoverage] = Field(
        default_factory=list,
        description="Line ranges retained or omitted when large source files were truncated",
    )
    evidence_audit: EvidenceAudit = Field(default_factory=EvidenceAudit)
    review_audit: ReviewAudit = Field(default_factory=ReviewAudit)
    # ── 增强字段：让报告更具说服力、图表更具信息量（全部可选，向后兼容旧报告）──
    confidence_rationale: str = Field(default="", description="Explanation of confidence level")
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    impact: Impact | None = Field(default=None, description="Severity, likelihood, blast radius")
    reproduction: Reproduction | None = Field(default=None, description="Reproduction steps")
    fix_rationale: str = Field(default="", description="Reason for choosing this fix")
    patch_audit: PatchAudit | None = Field(
        default=None,
        description="Deterministic applicability, hygiene, blast radius, and review effort audit for report.patch",
    )
    patch_validation: PatchValidationEvidence | None = Field(
        default=None,
        description="Locally executed red-green and regression evidence; absent means not executed",
    )
    coverage_ledger: CoverageLedgerSummary | None = Field(
        default=None,
        description="Investigation coverage ledger tracking inspected files, queried symbols, and blind spots",
    )
    disproval: DisprovalAudit | None = Field(
        default=None,
        description="Strict 3-state adversarial disproval audit (confirmed / needs_validation / rejected)",
    )


class ReviewOutcome(BaseModel):
    verdict: Literal["approved", "revised"]
    summary: str
    findings: list[str] = Field(default_factory=list)
    report: AnalysisReport


class IssueData(BaseModel):
    owner: str
    repo: str
    number: int
    title: str
    body: str
    labels: list[str]
    comments: list[str]
    default_branch: str
    head_sha: str = ""


class SourceFile(BaseModel):
    path: str
    content: str


class ChatRequest(BaseModel):
    session_id: str | None = None
    issue_url: HttpUrl | None = None
    message: str = Field(min_length=1, max_length=32_000)
    # 应用内设置覆盖
    language: Literal["zh", "en"] | None = None
    model: str | None = Field(default=None, pattern=_MODEL_PATTERN)
    thinking: Literal["enabled", "disabled"] | None = None
    reasoning_effort: Literal["high", "max"] | None = None
    review: bool | None = None
    # 重新生成：忽略上一条 assistant 回复，基于最近一条 user 消息重新请求
    regenerate: bool = False


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    tools_used: list[str] = Field(default_factory=list)
    report: AnalysisReport | None = None


class CreatePRResponse(BaseModel):
    pr_url: str
    branch: str


class ApplyFixRequest(BaseModel):
    confirm: bool = Field(default=False)


class SessionSummary(BaseModel):
    session_id: str
    issue_url: str
    owner: str = ""
    repo: str = ""
    issue_number: int | None = None
    title: str
    status: SessionStatus
    phase: str = "queued"
    error_message: str | None = None
    archived: bool = False
    version: int = 0
    metrics: dict[str, bool | int | float | str] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    head_sha: str = ""


class SessionEventRecord(BaseModel):
    sequence: int
    type: str
    data: dict[str, Any] | None = None
    message: str = ""
    created_at: str


class SessionDetail(SessionSummary):
    messages: list[dict[str, Any]] = Field(default_factory=list)
    report: AnalysisReport | None = None
    events: list[SessionEventRecord] = Field(default_factory=list)


class SessionUpdateRequest(BaseModel):
    display_title: str | None = Field(default=None, max_length=160)
    archived: bool | None = None

    @field_validator("display_title")
    @classmethod
    def _normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("display_title cannot be empty")
        return normalized
