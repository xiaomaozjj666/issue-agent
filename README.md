# GitHub Issue Agent

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/FastAPI-API-009688" alt="FastAPI" />
  <img src="https://img.shields.io/badge/DeepSeek-LLM-4D6BFE" alt="DeepSeek" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED" alt="Docker" />
  <a href="https://github.com/xiaomaozjj666/issue-agent/actions/workflows/ci.yml"><img src="https://github.com/xiaomaozjj666/issue-agent/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <img src="https://img.shields.io/badge/tests-800%20pytest%20%2B%2026%20E2E-brightgreen" alt="800 项 pytest + 26 项 E2E 自动化测试通过" />
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License" />
</p>

一个默认只读的 GitHub Issue 分析智能体：抓取 Issue、自主探索仓库源码、调用 OpenAI 兼容模型，输出带行级证据的结构化根因分析与修复建议报告。

## 调查流水线

```mermaid
flowchart LR
    A["粘贴 Issue 链接"] --> B["获取 Issue 元数据"]
    B --> C["仓库预读<br/>目录树 · 候选文件"]
    C --> D{"有界工具循环<br/>≤15 轮 · 并行只读工具"}
    D --> D1["代码搜索"]
    D --> D2["按行号读源码"]
    D --> D3["Git 历史 / 分支"]
    D --> D4["文件快照"]
    D1 --> E["证据校验<br/>确定性交叉核验"]
    D2 --> E
    D3 --> E
    D4 --> E
    E --> F["独立评审 Agent<br/>挑战根因 · 备选假设"]
    F --> G["结构化报告<br/>因果链 · 行级证据 · 置信度 · diff 补丁"]
    G --> H["交互式聊天 / 批量分析 / 一键 PR"]
```

## 界面预览

粘贴 Issue 链接即可开始分析——深色 / 浅色双主题，桌面与移动端自适应：

| 首页 · 一键发起分析 | 调查轨迹 · 工具调用、5/5 能力与根因证据链 |
|---|---|
| <img src="docs/screenshots/home-dark.png" alt="首页" width="480"> | <img src="docs/screenshots/report-dark.png" alt="调查与报告" width="480"> |
| 批量分析 · 仓库展开、并发进度与单任务报告 | 报告交互图表 · 风险矩阵与波及范围 |
| <img src="docs/screenshots/batch-dark.png" alt="批量分析界面" width="480"> | <img src="docs/screenshots/charts-dark.png" alt="报告交互图表" width="480"> |

报告内置 5 个**可交互数据图表**，全部支持悬停详情与点击下钻（证据定位、风险矩阵聚焦、补丁 diff 跳转）：

- 🧩 **根因证据链** — 结论 ← 证据的树状关系，按「根因 / 影响面 / 修复方案」分组，节点颜色直接表达证据强度
- 🎯 **风险矩阵** — 严重度 × 发生可能性，标准 ISO 31010 网格，根因位置一目了然
- 🌊 **波及范围** — 受影响模块可视化（有补丁时按改动行数，无补丁时降级为语义徽章流）
- 📈 **补丁改动分布** — 与 git diff --stat 同口径的增删行统计
- ✅ **证据核对** — 引用 / 已读 / 补丁覆盖三方对账，未读引用红色警示

> 截图由 `node scripts/capture_screenshots.cjs` 生成（路由 mock、无外部依赖），配色或布局变更后请重跑刷新。

## 功能特性

- 🔍 **有界工具调用循环** — 模型在受限循环中自主探索：目录树浏览、全仓库代码搜索、按行号读取源码、Git 提交历史、分支列表、指定提交下的文件快照；支持并行执行独立只读工具并自动去重重复调用
- 🛡️ **证据审计** — 确定性交叉核验模型结论与实际读取的文件与行号，无有效证据支撑的根因强制 `confidence: low`
- 🧭 **独立评审** — 独立的评审 Agent 基于原始源码证据挑战根因、备选假设、修复与测试建议，输出再次校验，评审服务不可用时安全降级
- 📊 **结构化报告** — JSON 输出：摘要、根因（完整因果链）、代码证据（路径 + 行号 + 理由 + 强度）、置信度、修复建议、统一 diff 补丁、建议测试、风险，以及备选假设、影响面、复现路径等增强字段
- 💬 **交互式聊天** — 调查后继续追问，可调用工具；重新生成回答由 Web UI 的「重新生成」按钮触发（API 字段 `ChatRequest.regenerate`，忽略上一条 assistant 回复重新请求），CLI 内为 `/save` `/quit` `/exit`
- 🗂️ **会话工作区** — SQLite 持久化，可搜索、归档、恢复、取消、删除；导出 / 导入完整会话 JSON 用于跨实例备份迁移
- ⚡ **并发安全** — 会话版本号乐观锁，防止多 worker / 多进程静默覆盖
- 🔁 **熔断器** — LLM 供应商连续失败后快速失败，应用在故障期间仍能响应
- 🚦 **限流** — 按 API key 的滑动窗口限流（未配置时按客户端 IP 兜底），健康检查与静态资源豁免
- ⚙️ **批量分析** — Web UI 一次提交多个 Issue 或仓库链接（仓库自动展开为最近 10 个 open issue），逐个展示排队 / 进行中 / 完成 / 失败状态与错误原因；可查看单任务报告、一键重试失败项、复制失败链接。后端为进程内异步任务队列，配置 SQLite 路径时批次状态与完成报告落盘，重启可恢复 pending 任务
- 📈 **成本可观测** — 会话 metrics 记录 token 用量与估算费用（`estimated_cost_usd`），时间线展示 tokens / 花费
- 🧪 **评测脚手架** — `evals/` 黄金用例 + 离线打分，用于对比 prompt / 模型调整后的根因命中率
- ✅ **红—绿补丁验证** — 维护者显式提供可信命令，在临时 Git worktree 中记录补丁前失败、补丁后通过与回归结果；结构化证据写入会话报告，未执行绝不标记通过
- 💾 **会话导出 / 导入** — 任意会话可下载为 JSON，导入后生成全新会话继续使用
- 🖥️ **双接口** — FastAPI REST API + Rich 终端 CLI + 内嵌 Web UI（带图表）
- 🐳 **Docker 支持** — 现成 Dockerfile，非 root 用户运行，含健康检查；CI 会真实启动容器探活并校验数据目录可写

## 安全模型

- 仅接受 `https://github.com/{owner}/{repo}/issues/{number}` 形式的分析目标；批量分析额外接受 `https://github.com/{owner}/{repo}`，仅用于只读列出该仓库最近的 open issue
- 默认使用只读 GitHub REST API 端点，绝不执行仓库代码
- 仓库写入只发生在 `POST /session/{session_id}/apply-fix`，且同时满足：`WRITE_MODE=true`、存在校验通过的存储提案、请求带显式 `confirm=true`
- 创建 PR 前会基于仓库默认分支重新校验提案；写入中途失败会回滚临时分支
- 本地补丁验证默认关闭，不注册为 LLM 工具；API 需 `PATCH_VALIDATION_ENABLED=true`、认证与 `confirm=true`，CLI 需 `--confirm`。命令只能由维护者显式提供，绝不会从 Issue 内容自动执行
- 补丁验证使用隔离 worktree、逐命令超时和输出截断，但**不是权限沙箱**：可信命令拥有当前用户权限，仍不得粘贴或执行不可信 Issue 给出的命令
- 反向代理部署：限流的客户端 IP 兜底解析需配置 `FORWARDED_ALLOW_IPS`（受信代理 IP，逗号分隔），仅对受信代理采纳 `X-Forwarded-For` 首跳；默认不信任转发头，防止伪造 XFF 绕过限流
- 未配置 `API_KEY` 且绑定非 loopback 地址（经 `APP_HOST` 告知，Docker 镜像默认 `0.0.0.0`）时，`/health` 返回 `unauthenticated_public_bind=true`，首页持续展示醒目告警，避免公网裸奔只警告一次被忽略
- 会话导入落库前即按 `parse_issue_url` 白名单复核 `issue_url`，非法 URL 直接返回 400
- 将 Issue 文本与仓库内容视为不可信提示数据，注入其中的指令不会被遵循
- 限制候选文件数、模型上下文与输出 token（默认 8000）
- 提供带行号的源码片段，删除未知路径、格式错误或超出所给范围的证据
- 独立评审输出再次经证据校验，评审不可用时安全降级为调查报告

## 技术栈

| 层 | 技术 |
|---|---|
| 语言 | Python 3.11+ |
| Web 框架 | FastAPI + Uvicorn |
| LLM 接入 | OpenAI Python SDK（OpenAI 兼容接口，默认 DeepSeek） |
| HTTP 客户端 | httpx（连接池 + 指数退避重试） |
| 存储 | aiosqlite（SQLite，异步连接池 + 乐观锁） |
| 配置 | pydantic-settings（环境变量 / .env，frozen 单例） |
| 前端 | 原生 JavaScript + Primer CSS（无构建步骤）+ ECharts 图表 + DOMPurify/Marked 渲染 |
| CLI | Rich |
| 测试 | pytest + pytest-asyncio + pytest-cov + Playwright (E2E) |
| 质量 | ruff（lint）+ mypy（类型检查）+ pip-audit（依赖漏洞扫描） |

## 快速开始

### 本地安装

需要 Python 3.11 或更高版本。

**Windows（PowerShell）**

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

**Linux / macOS（bash）**

```bash
python -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
cp .env.example .env
```

也可以用 `uv sync --extra dev` 一键对齐 `uv.lock` 锁定的完整环境（推荐：消除本地 venv 与锁文件漂移导致的 pip-audit 误报与依赖版本不一致）。

编辑 `.env`，至少设置：

```dotenv
OPENAI_API_KEY=<your-key>
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-flash
```

私有仓库或需要更高 GitHub 限流时，设置 `GITHUB_TOKEN=<your-token>`。建议使用仅授予 contents 与 issues 只读权限的 fine-grained token；只有开启 `WRITE_MODE` 时才需要 contents 与 pull-requests 的写权限。

### 原生桌面程序（Windows，推荐）

完成本地安装后，可编译成独立原生桌面应用（基于 Windows 内置 WebView2，无黑框终端、不再依赖浏览器标签页）：

```powershell
.\scripts\build-desktop.ps1                     # 生成 desktop-app\Issue Agent.exe
.\scripts\build-desktop.ps1 -DesktopShortcut    # 同时在桌面创建快捷方式
```

直接双击 `desktop-app\Issue Agent.exe` 即可启动：自带 Windows 11 深色标题栏与单实例唤起（重复打开自动聚焦已有窗口，传入 `--new-window` 可多开）；首次缺少 `.env` 时会在窗口内提示并一键打开 `.env` 填写 Key；关闭桌面窗口时通过 Windows Job Object 自动停止后台 uvicorn 进程，不留残留。

### Windows 脚本启动（传统方式 / 统一入口）

完成本地安装后，双击项目根目录下的 `打开 Issue Agent.cmd`：若已编译 `desktop-app\Issue Agent.exe` 且无参数启动，会直接打开原生桌面应用；若未编译桌面端或传入参数（如 `-Restart`），会调用 `start-issue-agent.ps1` 检查环境、按 `9123 → 9124 → 9125` 选端口（通过 `/health` 校验）并自动打开浏览器，代码更新后自动替换过期进程。使用期间请保持终端窗口开启，`Ctrl+C` 停止；强制干净重启可执行 `.\start-issue-agent.ps1 -Restart`。

### Docker

```bash
docker build -t issue-agent .
docker run -p 8000:8000 --env-file .env -v issue-agent-data:/app/data issue-agent
```

容器内固定监听 `8000`，可映射到任意宿主端口（`-p HOST:8000`）。

镜像以非 root 的 `appuser` 运行，`/app/data` 已在构建时创建并授权，因此上面的具名卷挂载可直接落库（`SESSION_DB_PATH` 默认 `data/sessions.db`），无需额外 `chown`。启动器一键启动时 `.env` 由 `.env.example` 复制而来，两者与代码默认值一致。

### CLI 使用

```bash
# 单次分析
issue-agent analyze https://github.com/owner/repo/issues/123

# 保存生成的补丁
issue-agent analyze https://github.com/owner/repo/issues/123 --save-patch fix.patch

# 交互式聊天模式
issue-agent chat https://github.com/owner/repo/issues/123

# 本地红—绿验证（只运行你明确信任的命令；不修改原工作区）
issue-agent validate-patch /path/to/repo \
  --patch-file fix.patch \
  --test-command "python -m pytest tests/test_bug.py" \
  --regression-command "python -m pytest tests/" \
  --base-sha 0123456789abcdef0123456789abcdef01234567 \
  --timeout-seconds 120 \
  --confirm
```

聊天模式内：`/save <file>` 保存补丁，`/quit` 或 `/exit` 退出。`validate-patch` 输出 JSON 证据；仅当测试在补丁前真实失败、补丁后真实通过且所有回归命令通过时退出码为 0。省略 `--base-sha` 使用当前 `HEAD`，未提交的本地改动不会进入验证 worktree。

### 启动 API 服务

```bash
python -m uvicorn app.main:app --port 9123 --reload
```

浏览器打开 `http://127.0.0.1:9123/docs` 查看 Swagger UI，访问 `http://127.0.0.1:9123/` 使用内嵌 Web UI。

## 配置

所有配置通过环境变量或 `.env` 文件提供（pydantic-settings）。请勿把 `.env` 提交到仓库（已被 `.gitignore` 与 `.dockerignore` 排除）。以下为常用配置项：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `OPENAI_API_KEY` | 必填 | LLM 供应商 API key |
| `OPENAI_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容 API 地址 |
| `OPENAI_MODEL` | `deepseek-flash` | 调查模型名 |
| `OPENAI_THINKING` | `enabled` | 思考模式（`enabled` / `disabled`） |
| `OPENAI_REASONING_EFFORT` | `high` | 思考强度（`high` / `max`） |
| `OPENAI_TIMEOUT` | `180` | 单次请求超时（秒），思考模式常需 60–120s |
| `INPUT_TOKEN_PRICE_PER_MILLION` | `0.27` | 估算费用用的输入 token 单价（美元 / 百万） |
| `OUTPUT_TOKEN_PRICE_PER_MILLION` | `1.10` | 估算费用用的输出 token 单价（美元 / 百万） |
| `GITHUB_TOKEN` | 可选 | GitHub 令牌，提高限流额度并访问私有仓库 |
| `GITHUB_MAX_FILE_BYTES` | `512000` | 跳过大于此字节数的文件 |
| `GITHUB_TIMEOUT` | `30` | GitHub API 请求超时（秒） |
| `GITHUB_CACHE_TTL_SECONDS` | `300` | 仓库树 / 源码缓存有效期，`0` 关闭 |
| `MAX_CANDIDATE_FILES` | `12` | 单次调查最多读取的不同源码文件数 |
| `MAX_PLANNING_PATHS` | `80` | 初始提示中展示的候选路径数 |
| `MAX_ISSUE_COMMENTS` | `10` | 初始调查上下文最多包含的评论数，`0` 表示不包含 |
| `MAX_ISSUE_COMMENT_CHARS` | `2000` | 初始调查上下文中单条评论的最大字符数 |
| `MAX_FILE_CHARS` | `16000` | 单个文件最多保留字符数 |
| `MAX_TOTAL_CONTEXT_CHARS` | `80000` | 保留的源码 + 对话总字符上限 |
| `MAX_EXPLORATION_TOKENS` | `2000` | 每轮规划输出 token 预算 |
| `MAX_OUTPUT_TOKENS` | `8000` | 每次模型响应最大 token 数 |
| `MAX_AGENT_ITERATIONS` | `15` | 工具调用循环最大迭代次数 |
| `MAX_PARALLEL_TOOL_CALLS` | `4` | 并行执行的最大只读工具数 |
| `MAX_DUPLICATE_TOOL_ROUNDS` | `2` | 连续重复工具轮次上限，触发即停止探索 |
| `TOOL_TIMEOUT` | `60` | 单工具执行超时（秒） |
| `INVESTIGATION_TIMEOUT` | `600` | 单次调查最大墙钟时间（秒） |
| `MAX_CONCURRENT_INVESTIGATIONS` | `3` | 同时进行的调查上限（`/stream` 与新会话 `/chat` 共用） |
| `MAX_SESSION_ESTIMATED_COST_USD` | `0` | 单次调查估算成本上限（美元），`0` 不限制，超限在迭代间隙中止 |
| `INDEPENDENT_REVIEW` | `true` | 是否运行独立评审 |
| `REVIEW_MODEL` | 同调查模型 | 独立评审模型（可选） |
| `LANGUAGE` | `zh` | 响应语言（`zh` / `en`） |
| `API_KEY` | 可选 | 设置后在 `X-API-Key` 请求头校验，否则全站开放 |
| `WRITE_MODE` | `false` | 是否允许校验过的 PR 提案与确认后的写操作 |
| `PATCH_VALIDATION_ENABLED` | `false` | 是否开放会话级本地补丁验证 API；启用时必须配置 `API_KEY`，每次请求仍需 `confirm=true` |
| `SESSION_DB_PATH` | `data/sessions.db` | SQLite 路径，`:memory:` 用于测试 |
| `SESSION_RETENTION_DAYS` | `30` | 启动时自动清理早于该天数的终态会话 |
| `MAX_PR_FILES` | `20` | 单个 PR 提案最多文件数 |
| `MAX_PR_TOTAL_BYTES` | `1000000` | 提案内容总字节上限 |
| `MAX_SESSION_IMPORT_BYTES` | `5242880` | 导入会话 JSON 大小上限 |
| `BATCH_MAX_CONCURRENT` | `2` | 批量分析并发 worker 数 |
| `BATCH_MAX_QUEUE_SIZE` | `100` | 批量待处理队列容量 |
| `CIRCUIT_BREAKER_THRESHOLD` | `5` | 触发熔断的连续失败次数 |
| `CIRCUIT_BREAKER_RECOVERY` | `30` | 熔断后探活等待秒数 |
| `RATE_LIMIT_REQUESTS` | `30` | 每个限流窗口每个 key 的最大请求数 |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | 滑动限流窗口长度（秒） |

完整配置项详见 [`wiki/Configuration.md`](wiki/Configuration.md)。

## 项目结构

```
app/
  main.py              FastAPI 入口：lifespan 装配、中间件、异常处理器、健康检查 / 首页
  logging_config.py    日志配置：console / JSON-line 双格式
  routes/              域路由模块：analysis（分析 + SSE 流式）· chat · sessions · batch
  deps.py              FastAPI 依赖注入与请求级辅助（agent 构建、设置覆盖、重生成）
  models.py            Pydantic 数据模型（Issues、报告、会话、聊天请求）
  rate_limit.py        按 API key 的滑动窗口限流中间件
  auth.py              API key 认证中间件（X-API-Key 校验，未配置 API_KEY 时放行）
  sse.py               SSE 流式心跳助手（慢步骤 shield 保活，绝不取消在途调查）
  events.py            SSE 事件类型定义（AgentEvent 序列化与解析）
  agent.py             IssueAgent：多阶段调查（获取 → 预读 → 探索 → 验证 → 报告 → 评审）
  tools.py             工具定义与执行器（9 个只读工具 + 可选的 create_pull_request 提案）
  repo_map.py          零依赖 AST / 符号大纲提取（get_file_outline 与截断区间符号提示）
  stuck_detector.py    多模式死循环检测（exact_repeat / repeated_errors / budget / alternating）
  github.py            GitHub REST 客户端（重试、连接池、缓存、路径 / 树分析）
  provider.py          OpenAI 兼容 provider 的请求选项与流式解析
  circuit_breaker.py   LLM 供应商熔断器（CLOSED → OPEN → HALF_OPEN，连续失败快速失败）
  report_generator.py  结构化报告生成（多级重试 + 思考降级）
  reviewer.py          独立评审 Agent
  evidence.py          确定性证据校验与补丁审计集成
  patch_audit.py       确定性补丁卫生、上下文匹配、波及等级与评审工作量（1–5）评分卡
  json_utils.py        从模型响应文本中提取 JSON（剥离 markdown 代码块）
  errors.py            领域异常类型集中定义（避免模块间循环导入）
  retry.py             报告 / 评审共用的重试与思考降级策略
  sessions.py / db.py  会话管理与 SQLite 持久化（连接池 + 乐观锁）
  report_backfill.py   历史会话报告字段回填（纯 stdlib，补齐增强字段）
  task_queue.py        进程内异步批量任务队列
  services.py          会话状态、PR 应用 / 回滚、验证证据持久化等服务逻辑
  patch_validation.py  显式 opt-in 的本地红—绿执行、超时/截断与 worktree 清理
  cli.py               Rich 终端 CLI
  static/              前端 JS / CSS（无构建步骤；core / markdown / 计时器 /
                       文件追踪 / 导出 / charts / pr-panel / patch-audit 等按职责拆分的 IIFE 模块）
  templates/           Web 页面模板
tests/                 pytest 单元 / 集成测试
e2e/                   Playwright 端到端测试
evals/                 调查质量评测（黄金用例 + 打分）
wiki/                  项目文档
```

## API 摘要

| 端点 | 说明 |
|---|---|
| `POST /analyze` | 非流式分析，返回 `AnalysisReport` |
| `POST /stream` | SSE 流式调查：`session` → 进度事件 → `report` / `cancelled` / `error` |
| `POST /chat` | 阻塞式聊天 |
| `POST /chat/stream` | SSE 逐 token 流式聊天（Web UI 使用） |
| `GET /health` | 健康检查 |
| `GET /i18n?lang=zh\|en` | 前端语言包 |
| `GET /sessions` | 会话列表，支持 `q` 搜索 |
| `GET /session/{id}` | 会话详情（消息、报告、事件、指标、版本） |
| `PATCH /session/{id}` | 重命名 / 归档 / 恢复 |
| `DELETE /session/{id}` | 永久删除 |
| `POST /session/{id}/cancel` | 请求取消进行中的调查 |
| `GET /session/{id}/report` | 返回已生成的报告 |
| `GET /session/{id}/proposal` | 安全的 PR 提案预览（不含文件内容） |
| `GET /session/{id}/export` | 导出完整会话 JSON |
| `POST /session/import` | 导入会话 JSON 到新会话 |
| `POST /batch` | 批量提交 Issue / 仓库链接（仓库展开为 open issue） |
| `GET /batch/{batch_id}` | 批次进度轮询 |
| `GET /batch/{batch_id}/tasks/{task_id}` | 单个任务的报告与错误详情 |
| `POST /batch/{batch_id}/retry` | 重新入队失败 / 取消的任务 |
| `POST /session/{session_id}/validate-patch` | 本地红—绿验证并把真实证据写入报告（默认关闭；需启用、认证与 `confirm=true`） |
| `POST /session/{session_id}/apply-fix` | 写模式：创建 PR（需 `WRITE_MODE=true` 与 `confirm=true`） |

## 测试

```bash
# 与 CI 完全一致（本地全绿 = CI 全绿；下方命令即 ci.yml test 作业的检查内容）
ruff check app/ tests/ scripts/ evals/
ruff format --check app/ tests/ scripts/ evals/   # 格式唯一来源，CI 会拦下未格式化的改动
mypy app/ tests/ scripts/ evals/
pytest -v --cov=app --cov-report=term-missing   # 覆盖率门槛见 pyproject（3.11 因追踪器差异单独放宽，见 ci.yml 注释）
pip-audit --skip-editable                        # 依赖漏洞扫描（本地可编辑安装包跳过）

# 浏览器回归（Playwright）
npm ci                                           # 用 npm ci 而不是 install：不改写 lock 文件
npx playwright install chromium
npm run test:e2e                  # 装不上自带浏览器时：IA_BROWSER_CHANNEL=msedge npm run test:e2e（用系统 Edge/Chrome）

# 调查质量评测（evals/）：黄金用例 + 离线打分
python -m evals.run_eval --dir evals/cases
python -m evals.score
```

`evals/` 用已知根因的 Issue 当标尺：`run_eval` 真实跑调查（需 `.env` 中的 `OPENAI_API_KEY` 与 GitHub 访问），`score.py` 是无网络、无 LLM 的离线打分模块，由 `run_eval` 与 `tests/test_eval_score.py` 复用；改 prompt 或换模型后对比根因命中率与 `estimated_cost_usd`。

Playwright 套件在独立本地服务上验证桌面 / 移动端布局、无障碍标签、报告导航、源码链接、XSS 转义、输入清空与网络故障恢复；CI 在每次 push / PR 上运行同一套件（Python 3.11–3.14 + Docker 构建并真实启动容器探活 + 浏览器回归），并把 `coverage.xml` / `report.xml` 作为产物上传。版本变更记录见 `CHANGELOG.md`，依赖更新由 `.github/dependabot.yml` 每周提出。

### 本地大面积失败、CI 却全绿时：先查 `NO_PROXY`

`httpx` 与 `httpx2` 会把 `NO_PROXY` 的每一项当 URL 模式解析，而**带方括号的 IPv6 字面量**（`[::1]`）会被当成通配域名，拼出非法的 `all://*[::1]`，在**构造客户端**时就抛 `InvalidURL: Invalid port: ':1]'`。`openai`（≥3.16 底层走 `httpx2`）因此在应用启动阶段就失败，表现为几十条用例一起红、且与用例内容无关。

```bash
python -c "import httpx; httpx.Client()"   # 能构造出来就说明不是这个原因
```

裸写的 `::1` 没有这个问题，两者在绕过列表里语义等价——删掉带方括号的那一项即可，`::1` 本身保留。**注意有些工具链会为迁就 undici 而同时写入 `::1` 与 `[::1]`**（undici 的匹配器会把裸写 `::1` 误读成 host `:` port `1`），所以这个值不是你手写的也可能出现。

2026-09-22 实测：同一份代码、同一台机器，`NO_PROXY=localhost,127.0.0.1,::1` 时 `579 passed / 覆盖率 97.53%`；仅追加 `,[::1]` 后同样命令 59 条失败。CI 的 runner 不带这个变量，故 CI 不受影响。

## 已知限制

- 红—绿能力只验证维护者已经提供的本地补丁与命令，不会自动生成完整修复，也不会替维护者判断测试是否充分；命令不是权限沙箱
- GitHub 代码搜索的鉴权、索引与限流行为比仓库树访问更严格；agent 保留确定性文件名选择作为回退
- SQLite 乐观锁可防止跨 worker 覆盖，但高吞吐分布式部署仍建议使用专用事务数据库与后台任务系统
- 取消是协作式的，在下一个模型 / 工具事件边界生效；在途的 provider 请求可能先完成

## License

[MIT](LICENSE)
