(function () {
  "use strict";

  const BUILD_ID = (document.querySelector('meta[name="issue-agent-build"]') || {}).content || "";
  const VENDOR_ASSETS = {
    echarts: { path: "/static/vendor/echarts.min.js", global: "echarts", failure: "__echartsFailed" },
    highlight: { path: "/static/vendor/highlight.min.js", global: "hljs", failure: "__hljsFailed" },
  };
  const vendorLoads = Object.create(null);

  // 大型可选依赖只在首次使用时加载。Promise 按名称复用，避免多个图表/代码块重复发起请求。
  function ensureVendor(name) {
    const asset = VENDOR_ASSETS[name];
    if (!asset) return Promise.resolve(false);
    if (window[asset.global]) return Promise.resolve(true);
    if (vendorLoads[name]) return vendorLoads[name];

    vendorLoads[name] = new Promise(function (resolve) {
      const script = document.createElement("script");
      script.async = true;
      script.src = asset.path + (BUILD_ID ? "?v=" + encodeURIComponent(BUILD_ID) : "");
      script.dataset.vendor = name;
      script.onload = function () {
        const loaded = Boolean(window[asset.global]);
        window[asset.failure] = !loaded;
        resolve(loaded);
      };
      script.onerror = function () {
        window[asset.failure] = true;
        resolve(false);
      };
      document.head.appendChild(script);
    });
    return vendorLoads[name];
  }

  const I18N_DEFAULTS = {
    doc_title: "GitHub Issue Agent",
    brand_title: "Issue Agent",
    brand_subtitle: "Issue triage and patching",
    issue_label: "GitHub Issue URL",
    issue_placeholder: "https://github.com/owner/repo/issues/123",
    new_analysis: "New analysis",
    history_title_sessions: "Issue history",
    history_title_archive: "Archive",
    archive_toggle_show: "Archived",
    archive_toggle_active: "Active",
    archive_session: "Archive session",
    restore_session: "Restore session",
    action_export_session: "Export session",
    action_import_session: "Import session",
    import_session_success: "Session imported successfully",
    import_session_failed: "Session import failed: {reason}",
    import_session_invalid: "Invalid session file format",
    history_toggle: "Session history",
    theme_toggle: "Toggle theme",
    report_theme_toggle: "Toggle report theme",
    history_search_placeholder: "Search issues and repositories",
    history_search_label: "Search sessions",
    session_list_label: "Session list",
    history_empty_active: "No sessions yet.<br>Paste an Issue URL to begin.",
    history_empty_archive: "No archived sessions.",
    history_empty_search: "No matching sessions. Try a different keyword.",
    history_empty_search_clear: "Clear search",
    history_group_running: "Running",
    history_group_today: "Today",
    history_group_week: "Previous 7 days",
    history_group_older: "Older",
    conversation_label: "Investigation thread",
    back_button_title: "Back",
    back_button_label: "Back to previous view",
    cancel_button: "Cancel",
    cancelling: "Cancelling…",
    report_toggle: "View report",
    report_close: "Close",
    report_title: "Analysis report",
    input_placeholder: "Ask follow-up questions...",
    send_button: "Send",
    messages_label: "Conversation messages",
    speaker_you: "You",
    speaker_agent: "Issue Agent",
    dialog_input_label: "Session title",
    dialog_rename_title: "Rename session",
    dialog_rename_message: "Choose a concise title that will be easy to find later.",
    dialog_delete_title: "Delete session permanently?",
    dialog_delete_message: "\u201c{title}\u201d and its conversation history will be removed. This cannot be undone.",
    dialog_save: "Save",
    dialog_cancel: "Cancel",
    dialog_delete_forever: "Delete forever",
    welcome: "Choose a previous session or start a new Issue analysis.",
    analyzing_prefix: "Analyzing: ",
    fetching: "Fetching issue...",
    exploring_files: "Exploring {count} files...",
    thinking: "Thinking...",
    review_progress: "Independent review: {status}",
    done: "Done.",
    cancelled_message: "Investigation cancelled.",
    archived_readonly: "Archived sessions are read-only. Restore this session from the sidebar to continue.",
    failed_default: "This investigation failed before producing a report.",
    cancelled_default: "This investigation was cancelled. Start a new analysis when you are ready.",
    running_default: "This investigation is still running. Its durable event history is shown above.",
    no_report_default: "This investigation has not produced a report yet.",
    tools_used_label: "Tools: ",
    connection_error: "Connection error: ",
    connection_slow: "Connection seems slow, waiting for response…",
    connection_stalled: "Connection may have stalled. Consider stopping and retrying",
    error_prefix: "Error: ",
    invalid_issue_url: "Please enter a valid GitHub issue URL (https://github.com/owner/repo/issues/123).",
    analysis_complete_label: "Analysis complete",
    open_full_report: "Open full report",
    report_confidence: "Confidence",
    confidence_high: "High",
    confidence_medium: "Medium",
    confidence_low: "Low",
    report_root_cause: "Root cause",
    report_evidence: "Code evidence",
    report_proposed_changes: "Proposed changes",
    report_patch: "View generated patch",
    report_patch_export: "Patch",
    report_tests: "Suggested tests",
    report_risks: "Risks",
    report_independent_review: "Independent review \u00b7 {status}",
    review_status_approved: "Approved",
    review_status_revised: "Revised",
    review_status_rejected: "Rejected",
    review_status_unavailable: "Unavailable",
    investigation_trail: "Investigation trail",
    copy_button: "Copy",
    copied: "Copied",
    copy_failed: "Copy failed",
    copy_code: "Copy code",
    copy_text: "Copy text",
    chat_stopped: "Generation stopped",
    send_button_hint: "Enter to send, Shift+Enter for newline",
    stop_button: "Stop generating",
    history_empty_cta_text: "No sessions yet. Paste an Issue URL to start your first analysis.",
    history_empty_cta_btn: "Start new analysis",
    download_report: "Download report",
    download_json: "Download JSON",
    download_markdown: "Download Markdown",
    retry_send: "Retry",
    loading_session: "Loading session...",
    tool_call_label: "Tool",
    no_investigation: "Investigation not yet complete. No conclusions available.",
    cancellation_requested: "Cancellation requested. The current provider operation may finish first.",
    timeline_model_calls: "{count} model call(s)",
    timeline_tool_calls: "{count} tool call(s)",
    timeline_reviews: "{count} review(s)",
    timeline_files_read: "{count} file(s) read",
    timeline_tokens: "{count} tokens",
    timeline_cost_usd: "est. ${cost}",
    timeline_expand: "Show all",
    timeline_collapse: "Collapse",
    historical_summary_title: "Historical report summary",
    historical_summary_note: "This session did not store step-by-step investigation events. The summary below is derived from the final report without inventing missing activity.",
    historical_summary_report_saved: "Final report saved",
    historical_summary_evidence: "Report contains {count} evidence item(s)",
    historical_summary_review_missing: "No independent review result was saved",
    historical_summary_patch_available: "Interactive patch available",
    historical_summary_patch_missing: "No patch was generated for this report",
    report_capabilities: "Report capabilities",
    report_capabilities_count: "{available}/{total} available",
    report_reanalyze: "Reanalyze with current agent",
    capability_timeline: "Investigation trail",
    capability_evidence: "Evidence chain",
    capability_reproduction: "Reproduction",
    capability_patch: "Fix patch",
    capability_review: "Independent review",
    capability_available: "Available",
    capability_unavailable: "Not saved",
    capability_timeline_missing: "This historical session has no replayable investigation events.",
    capability_evidence_missing: "The report has no citation-checked code evidence.",
    capability_reproduction_missing: "No runtime reproduction path included; verify conclusions against your environment.",
    capability_patch_missing: "This investigation produced a diagnosis without a code patch.",
    capability_review_missing: "The report has no usable independent review result.",
    view_source: "View source",
    toc_title: "Contents",
    report_panel_label: "Analysis report",
    diffstat_chart_title: "Patch diffstat",
    diffstat_chart_caption: "Lines added and removed per file",
    diffstat_added: "Added",
    diffstat_removed: "Removed",
    diffstat_stat: "{files} files · +{added} −{removed}",
    diffstat_others: "+{n} more files",
    diffstat_no_evidence_hint: "No evidence entry points at this file — confirm manually",
    diffstat_empty: "No patch in this report",
    chart_table_path: "File path",
    chart_table_lines: "Lines",
    chart_table_reason: "Reason",
    chart_table_module: "Module or file",
    verify_chart_title: "Evidence cross-check",
    verify_chart_caption: "Citations per evidence file, read status, and patch coverage",
    verify_citations: "Citations",
    verify_read: "Read",
    verify_not_read: "Not read",
    verify_patch_label: "Patch",
    verify_patched: "patched",
    verify_not_patched: "not patched",
    verify_not_read_hint: "Cited in the report but never read during the investigation — verify manually",
    verify_stat_read: "{read}/{total} evidence files read",
    verify_stat_patched: "{patched}/{total} touched by the patch",
    chart_save_image: "Save as image",
    chart_restore: "Restore",
    chart_actions: "Chart actions",
    chart_data_unavailable: "Chart data is not ready yet. Try again shortly.",
    report_fullscreen: "Fullscreen",
    report_exit_fullscreen: "Exit fullscreen",
    report_default_fullscreen: "Default fullscreen (auto-fullscreen on report done)",
    report_default_fullscreen_on: "Enabled: auto-fullscreen on report done",
    report_print: "Print / Export PDF",
    cdn_offline_notice: "Some resources failed to load; charts or code highlighting may be unavailable",
    batch_select_all: "Select all",
    batch_select_none: "Clear selection",
    batch_selected_count: "{count} selected",
    session_select_aria: "Select session: {title}",
    batch_archive_selected: "Archive selected",
    batch_restore_selected: "Restore selected",
    batch_delete_selected: "Delete selected",
    batch_confirm_delete: "Permanently delete {count} selected session(s)? This cannot be undone.",
    batch_archive_done: "Archived {count} session(s)",
    batch_restore_done: "Restored {count} session(s)",
    batch_delete_done: "Deleted {count} session(s)",
    batch_partial_error: "{failed} session(s) failed",
    back_to_top: "Back to top",
    patch_view_unified: "Unified",
    patch_view_split: "Split view",
    patch_download: "Download .patch",
    tests_copy_pytest: "Copy as pytest",
    risk_severity_high: "High",
    risk_severity_medium: "Medium",
    risk_severity_low: "Low",
    risk_locate: "Locate in risk matrix",
    risk_copy: "Copy risk",
    chart_zoom: "Zoom",
    chart_zoom_title: "Chart zoom view",
    evidence_show_more: "Show {count} more",
    evidence_show_less: "Collapse",
    files_tracker_title: "Files explored",
    files_tracker_summary: "{files} files · {dirs} dirs explored",
    files_tracker_empty: "No files explored yet",
    files_tracker_expand: "Expand dirs",
    files_tracker_collapse: "Collapse dirs",
    chart_data_view: "View data",
    chart_data_view_refresh: "Refresh",
    report_evidence_chart_empty: "No code evidence yet",
    // ── 高价值决策图表 i18n 兜底 ─────────────────────────────
    chart_risk_matrix: "Risk matrix",
    chart_evidence_map: "Root-cause evidence map",
    chart_blast_radius: "Blast radius",
    chart_risk_matrix_empty: "Missing severity or likelihood assessment",
    chart_evidence_map_empty: "No supporting evidence yet",
    chart_blast_radius_empty: "No clear blast radius",
    chart_risk_matrix_caption: "Severity \u00d7 likelihood \u2014 how urgent is this issue",
    chart_evidence_map_caption: "Root cause and supporting evidence nodes, colored by strength",
    risk_matrix_root_cause: "Root cause",
    chart_changed_lines: "{count} lines",
    evidence_kind_legend: "Type",
    evidence_strength_legend: "Evidence strength (weak / medium / strong)",
    // #5 修复方案优先级 + 影响范围
    change_scope: "Affected",
    change_locate: "Locate supporting evidence",
    change_copy: "Copy proposed change",
    change_priority_p0_desc: "P0 — must fix (security/crash/data loss)",
    change_priority_p1_desc: "P1 — should fix (recommended)",
    change_priority_p2_desc: "P2 — optional (nice to have)",
    // #9 HTML 导出
    download_html: "Download HTML",
    // #10 独立审查增强
    review_reviewer_model: "Reviewer model",
    review_reviewer_calls: "{count} review call(s)",
    review_valid_evidence: "Valid evidence",
    review_root_cause_supported: "Root cause supported",
    review_supported_yes: "Yes",
    review_supported_no: "No",
    // #14 分屏模式
    report_split: "Split view",
    report_exit_split: "Exit split view",
    // ── Hero 欢迎页（charts.js / app.js 共用） ─────────────────
    hero_title: "Issue tracing, auto-generated fix patches",
    hero_subtitle: "Pinpoints the root cause in code, delivers a runnable diff with regression tests.",
    hero_eyebrow_text: "GitHub Issue Agent",
    hero_step1_label: "01",
    hero_step1_title: "Paste an issue link",
    hero_step1_desc: "Just a public repo URL, no extra setup",
    hero_step2_label: "02",
    hero_step2_title: "Automated triage",
    hero_step2_desc: "Parses the call path, pins down the failing line",
    hero_step3_label: "03",
    hero_step3_title: "Read the report",
    hero_step3_desc: "Root cause, fix diff, runnable test script",
    hero_examples_title: "Real cases",
    hero_examples_desc: "Pick a case to start an analysis",
    hero_example_1_repo: "psf/requests",
    hero_example_1_desc: "Connection pool leak on keep-alive reuse",
    hero_example_2_repo: "python/cpython",
    hero_example_2_desc: "asyncio task cancellation swallowing exceptions",
    hero_example_3_repo: "pallets/flask",
    hero_example_3_desc: "URL builder double-encoding special chars",
    hero_start_button: "Start analysis",
    chart_load_failed: "Chart library failed to load. Check your network or refresh.",
    cancel_failed_retry: "Cancel polling failed repeatedly. Check your network or refresh to see real status.",
    settings_api_key: "API key",
    settings_api_key_placeholder: "Required only when the server sets API_KEY",
    settings_api_key_note: "Stored in this browser only; sent with every API request as X-API-Key.",
    analyzing_btn: "Analyzing…",
    api_key_required: "API key required: this server is authenticated. Add your key in Settings (gear icon, top-left).",
    evidence_claim_group_hint: "Evidence in this group supports the conclusion above",
    chart_blast_radius_note: "No patch diff line counts found, so change sizes across modules cannot be compared.",
    chart_blast_module_count: "Affected modules: {count}",
    "theme_light": "Light",
    "sidebar_label": "Sessions and input",
    "theme_dark": "Dark",
    "pr_section_title": "Create pull request",
    "pr_button_create": "Create PR",
    "pr_button_checking": "Checking proposal…",
    "pr_no_proposal": "This session has no pending PR proposal.",
    "pr_write_disabled": "Write mode is off on the server (WRITE_MODE=false). Download the .patch and apply it manually.",
    "pr_confirm_title": "Create branch and pull request?",
    "pr_confirm_body": "A branch {branch} with {count} file(s) will be pushed to {repo}, then a PR will be opened. This writes to the remote repository.",
    "pr_confirm_changes": "Files to be written",
    "pr_confirm_action": "Create",
    "pr_creating": "Creating…",
    "pr_created": "Pull request #{number} created",
    "pr_open": "Open PR",
    "pr_failed": "Could not create the PR: {message}",
    "hint_phase_fetching": "Fetching the issue and repository — usually 10–30 seconds.",
    "hint_phase_exploring": "Investigating the code — usually 2–5 minutes depending on repo size. You can cancel anytime.",
    "hint_phase_report": "Generating the report — usually 1–2 minutes.",
    "hint_tool_running": "Running {tool}. Searches on large repos can take 1–3 minutes — no action needed.",
    "analysis_failed_retry": "The analysis did not finish. The server may still be working — click \"Resume analysis\" to continue.",
    "archive_toast": "Archived. Restore it anytime from \"Archived\" in the sidebar.",
    "delete_toast": "Session deleted.",
    "empty_input_hint": "Paste a GitHub issue URL first, then press Enter or click \"New analysis\".",
    "copy_report_json": "Copy report JSON",
    "downloaded_file": "Downloaded {filename}",
    "report_ready_hint": "Report ready — tap \"View report\".",
    "tool_read_file": "Read file",
    "tool_get_file_outline": "File outline",
    "tool_search_code": "Search code",
    "tool_grep_content": "Content search",
    "tool_list_directory": "List directory",
    "tool_search_files": "Find files",
    "tool_get_file_history": "File history",
    "tool_list_branches": "List branches",
    "tool_get_file_at_commit": "Read file at commit",
    "tool_create_pull_request": "Prepare PR proposal",
    "patch_audit_title": "Patch audit scorecard",
    "patch_applicability_verified": "Verified",
    "patch_applicability_mismatch": "Context mismatch",
    "patch_applicability_unverified": "Unverified",
    "patch_applicability_invalid_diff": "Invalid diff",
    "patch_audit_blast_radius": "Blast radius",
    "blast_tier_small": "Small",
    "blast_tier_medium": "Medium",
    "blast_tier_large": "Large",
    "patch_audit_effort": "Review effort",
    "patch_audit_effort_score": "{score}/5",
    "patch_audit_files_churn": "{files} file(s) · +{added} −{removed}",
    "patch_audit_tests_included": "Tests included",
    "patch_audit_tests_missing": "No test changes",
    "patch_audit_security": "Security sensitive",
    "patch_audit_fix_label": "Fix",
    "patch_audit_severity_error": "Blocking",
    "patch_audit_severity_warning": "Warning",
    "patch_val_title": "Red-green patch validation",
    "patch_val_status_passed": "Passed",
    "patch_val_status_failed": "Failed",
    "patch_val_status_not_reproduced": "Not reproduced",
    "patch_val_status_timeout": "Timed out",
    "patch_val_status_error": "Error",
    "patch_val_phase_before_patch": "Before patch",
    "patch_val_phase_after_patch": "After patch",
    "patch_val_phase_regression": "Regression",
    "patch_val_cmd_passed": "Passed",
    "patch_val_cmd_failed": "Failed",
    "patch_val_cmd_timeout": "Timeout",
    "patch_val_cmd_not_run": "Not run",
    "patch_val_exit_code": "exit {code}",
    "patch_val_base_sha": "Base SHA",
    "patch_val_cleaned": "Workspace cleaned",
    "patch_val_output": "Command output",
    "patch_val_stdout": "stdout",
    "patch_val_stderr": "stderr",
    "source_cov_label": "Source truncation disclosure",
    "source_cov_pill": "{count} source file(s) truncated (omitted lines)",
    "source_cov_captured": "{captured}/{total} chars captured ({lines} lines)",
    "source_cov_omitted": "Omitted",
    "tool_query_symbol_graph": "Symbol graph",
    "verification_proof_title": "Disproval & coverage ledger",
    "disproval_verdict_confirmed": "Confirmed",
    "disproval_verdict_needs_validation": "Needs validation",
    "disproval_verdict_rejected": "Rejected",
    "coverage_ledger_ratio": "Coverage {inspected}/{listed} ({pct}%)",
    "coverage_ledger_blind_spots": "{count} blind spot(s)",
    "coverage_ledger_symbols": "{count} symbol query(s)",
    "pr_proof_title": "Attached verification proof",
  };

  function loadI18n() {
    const payload = document.getElementById("i18n-payload");
    if (!payload) return Object.assign({}, I18N_DEFAULTS);
    try {
      return Object.assign({}, I18N_DEFAULTS, JSON.parse(payload.textContent || "{}"));
    } catch (error) {
      console.warn("Failed to parse i18n payload", error);
      return Object.assign({}, I18N_DEFAULTS);
    }
  }

  let i18nTable = loadI18n();

  // 运行时热更新前端字符串表（应用内语言切换用）。保留 I18N_DEFAULTS 兜底。
  function updateI18n(strings) {
    if (strings && typeof strings === "object") {
      i18nTable = Object.assign({}, I18N_DEFAULTS, strings);
    }
  }

  function translate(key, params) {
    const template = i18nTable[key] !== undefined ? i18nTable[key] : I18N_DEFAULTS[key];
    if (template === undefined) return key;
    if (!params) return String(template);
    return String(template).replace(/\{(\w+)\}/g, function (_match, name) {
      return params[name] !== undefined ? String(params[name]) : `{${name}}`;
    });
  }

  function applyI18n(root) {
    const scope = root || document;
    scope.querySelectorAll("[data-i18n]").forEach(function (node) {
      const key = node.getAttribute("data-i18n");
      const value = translate(key);
      const fragments = String(value).split(/<br\s*\/?\s*>/i);
      node.replaceChildren();
      fragments.forEach(function (fragment, index) {
        if (index) node.appendChild(document.createElement("br"));
        node.appendChild(document.createTextNode(fragment));
      });
    });
    scope.querySelectorAll("[data-i18n-placeholder]").forEach(function (node) {
      const key = node.getAttribute("data-i18n-placeholder");
      node.setAttribute("placeholder", translate(key));
    });
    scope.querySelectorAll("[data-i18n-title]").forEach(function (node) {
      node.setAttribute("title", translate(node.getAttribute("data-i18n-title")));
    });
    scope.querySelectorAll("[data-i18n-aria-label]").forEach(function (node) {
      node.setAttribute("aria-label", translate(node.getAttribute("data-i18n-aria-label")));
    });
    const titleKey = i18nTable.doc_title;
    if (titleKey) document.title = titleKey;
  }

  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function escapeAttr(value) {
    return escapeHtml(value).replace(/`/g, "&#096;");
  }

  function safeClass(value) {
    return String(value || "").replace(/[^a-zA-Z0-9_-]/g, "");
  }

  // 枚举值本地化：构造 `${prefix}_${value}` 的 i18n key，
  // 翻译失败时回退为原始 value 字符串
  function enumLabel(prefix, value) {
    const key = prefix + "_" + safeClass(value);
    const translated = translate(key);
    return translated === key ? String(value || "") : translated;
  }

  // 工具名本地化：构造 `tool_<name>` 的 i18n key，取不到时回落原始工具名
  // （与 enumLabel 同一模式）。中文界面不应出现 read_file 这类内部标识符。
  function toolLabel(name) {
    const key = "tool_" + safeClass(name);
    const translated = translate(key);
    return translated === key ? String(name || "") : translated;
  }

  // 工具参数摘要：输出结构化短语（如 `src/app.py`、`"parse_path"`、`pattern=foo`），
  // 而不是整段 JSON——中文界面里裸露 {"path":"..."} 既难读又占宽度。
  // 仅用于展示，调用方必须对结果做 escapeHtml 转义。
  function toolArgsSummary(name, args) {
    const a = args || {};
    const val = function (key) {
      const v = a[key];
      return v === undefined || v === null ? "" : String(v);
    };
    // 依次尝试多个别名键（后端工具签名可能用 path/file/query/pattern）
    const first = function (keys) {
      for (let i = 0; i < keys.length; i++) if (val(keys[i])) return val(keys[i]);
      return "";
    };
    switch (safeClass(name)) {
      case "read_file":
      case "get_file_outline":
      case "get_file_history":
        return first(["path", "file", "file_path"]);
      case "search_code":
      case "search_files": {
        const q = first(["query", "q", "pattern", "keyword"]);
        return q ? '"' + q + '"' : "";
      }
      case "get_file_at_commit": {
        const p = first(["path", "file"]);
        const sha = first(["sha", "commit"]);
        if (p && sha) return p + " @ " + sha.slice(0, 8);
        return p || sha;
      }
      case "grep_content": {
        const p = "pattern=" + (first(["pattern", "query", "q"]) || "…");
        const where = first(["path", "file", "glob"]);
        return where ? p + " " + where : p;
      }
      case "list_directory":
        return first(["path", "dir", "directory"]);
      case "list_branches":
        return first(["repo", "owner"]);
      case "create_pull_request":
        return first(["title", "head"]);
      default: {
        try {
          return JSON.stringify(a).substring(0, 80);
        } catch (e) {
          return "";
        }
      }
    }
  }

  // API_KEY 认证支持：服务端配置 API_KEY 后，所有 API 请求必须携带 X-API-Key。
  // 密钥仅保存在本浏览器 localStorage（iaApiKey），经设置面板维护。
  function apiKey() {
    try {
      return localStorage.getItem("iaApiKey") || "";
    } catch (e) {
      return "";
    }
  }

  function authHeaders(extra) {
    const key = apiKey();
    const headers = Object.assign({}, extra || {});
    if (key) headers["X-API-Key"] = key;
    return headers;
  }

  // 认证类失败的统一派发：401 = 未携带密钥，403 = 密钥被服务端判为无效
  // （后端返回 {"detail":"Invalid API key"}）。两者都应引导用户去设置面板，
  // 否则用户只看到一句 "HTTP 403: Invalid API key" 而不知道去哪改。
  // 注意：必须在 document 上派发（app.js 在 document 上监听）；
  // CustomEvent 默认不冒泡，window.dispatchEvent 不会传到 document 监听器。
  // 进度区的「显示」与「播报」必须分开：进度文本每秒刷新已用时间，如果整个区域挂着
  // aria-live，屏幕阅读器会每秒播报一次（实测确认），辅助技术用户完全无法使用。
  // 因此可见区域不再声明 live，只把「阶段变化」写进视觉隐藏的 live region。
  let lastAnnouncedProgress = "";

  function announceProgress(text) {
    const value = String(text === undefined || text === null ? "" : text);
    if (value === lastAnnouncedProgress) return;  // 同一内容不重复播报（每秒的计时即被此挡住）
    lastAnnouncedProgress = value;
    const live = document.getElementById("progress-live");
    if (live) live.textContent = value;
  }

  // 流式回复：用 aria-busy 让辅助技术等回答完成后一次性播报，
  // 而不是每 ~80ms（12fps 渲染节流）播报一次增量。
  function setTranscriptBusy(busy) {
    const transcript = document.getElementById("messages");
    if (!transcript) return;
    if (busy) transcript.setAttribute("aria-busy", "true");
    else transcript.removeAttribute("aria-busy");
  }

  function notifyUnauthorized(status) {
    if (typeof document.dispatchEvent !== "function") return;
    try {
      document.dispatchEvent(new CustomEvent("ia-unauthorized", { detail: { status: status || 401 } }));
    } catch (e) {
      /* ignore */
    }
  }

  async function apiJson(url, options) {
    options = options || {};
    options.headers = authHeaders(options.headers);
    const response = await fetch(url, options);
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) notifyUnauthorized(response.status);
      let detail = "";
      try {
        detail = (await response.json()).detail || "";
      } catch (error) {
        console.warn("Unable to decode API error response", error);
      }
      // 始终包含 HTTP 状态码，让用户能判断问题（502/504 网关错误、404 不存在等）
      const prefix = "HTTP " + response.status;
      throw new Error(detail ? prefix + ": " + detail : prefix);
    }
    return response.status === 204 ? null : response.json();
  }

  // SSE 流解析：从 buffer 中提取完整的 SSE 事件，返回剩余未完成的 buffer
  // analyze() 和 chat() 共用此解析器，避免两套不一致的 data: 行解析逻辑
  function parseSseEvents(buffer) {
    const events = [];
    let remaining = buffer;
    // SSE 事件分隔符可能是 \n\n（标准）、\r\n\r\n（Windows/代理）、\r\r（旧 Mac）。
    // 部分反向代理或 CDN 会把 \n 转为 \r\n，必须统一处理否则事件无法解析。
    while (true) {
      // 查找最早出现的分隔符
      let sepIdx = -1;
      let sepLen = 0;
      const candidates = [["\n\n", 2], ["\r\n\r\n", 4], ["\r\r", 2]];
      for (let i = 0; i < candidates.length; i++) {
        const idx = remaining.indexOf(candidates[i][0]);
        if (idx !== -1 && (sepIdx === -1 || idx < sepIdx)) {
          sepIdx = idx;
          sepLen = candidates[i][1];
        }
      }
      if (sepIdx === -1) break;
      const rawEvent = remaining.slice(0, sepIdx);
      remaining = remaining.slice(sepIdx + sepLen);
      // SSE 规范：data: 字段可能跨多行，需拼接；行尾统一处理 \r\n 和 \n
      const dataLines = rawEvent
        .split(/\r\n|\r|\n/)
        .filter(function (line) { return line.startsWith("data:"); })
        .map(function (line) { return line.slice(5).replace(/^ /, ""); });
      if (!dataLines.length) continue;
      const dataStr = dataLines.join("\n");
      try {
        events.push(JSON.parse(dataStr));
      } catch (e) {
        // 非 JSON 的 data 行（如 [DONE]）跳过
      }
    }
    return { events: events, remaining: remaining };
  }

  function formatDuration(milliseconds) {
    if (milliseconds < 1000) return `${milliseconds} ms`;
    const seconds = Math.round(milliseconds / 1000);
    return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  }

  function formatRelativeTime(value) {
    // #9 修复：null/undefined/空字符串都会让 new Date() 返回 epoch（1970-01-01），
    // 与 Invalid Date 不同（getTime 返回 0 而非 NaN）。后端字段未落库时显示
    // "1970年1月1日" 极其荒谬，这里提前拦截。
    if (value === null || value === undefined || value === "") return "";
    const date = new Date(value);
    const time = date.getTime();
    if (Number.isNaN(time)) return "";
    if (time === 0) return "";
    const locale = document.documentElement.lang || navigator.language || "en";
    const seconds = Math.max(0, Math.floor((Date.now() - time) / 1000));
    const formatter = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
    if (seconds < 60) return formatter.format(0, "second");
    if (seconds < 3600) return formatter.format(-Math.floor(seconds / 60), "minute");
    if (seconds < 86400) return formatter.format(-Math.floor(seconds / 3600), "hour");
    if (seconds < 604800) return formatter.format(-Math.floor(seconds / 86400), "day");
    return new Intl.DateTimeFormat(locale).format(date);
  }

  const ICONS = {
    plus: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M7.25 1.75a.75.75 0 0 1 1.5 0v5.5h5.5a.75.75 0 0 1 0 1.5h-5.5v5.5a.75.75 0 0 1-1.5 0v-5.5h-5.5a.75.75 0 0 1 0-1.5h5.5v-5.5Z"/></svg>',
    send: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M1.29 1.17a1 1 0 0 1 1.05-.1l12 6a1 1 0 0 1 0 1.79l-12 6A1 1 0 0 1 .9 13.8l1.24-4.56 6.48-1.24-6.48-1.24L.9 2.2a1 1 0 0 1 .39-1.03Z"/></svg>',
    back: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M7.78 12.53a.75.75 0 0 1-1.06 0l-4-4a.75.75 0 0 1 0-1.06l4-4a.75.75 0 0 1 1.06 1.06L5.06 7.25h7.19a.75.75 0 0 1 0 1.5H5.06l2.72 2.72a.75.75 0 0 1 0 1.06Z"/></svg>',
    report: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M3.75 1.5h5.5c.2 0 .39.08.53.22l3.5 3.5c.14.14.22.33.22.53v8.5a.75.75 0 0 1-.75.75h-9.5a.75.75 0 0 1-.75-.75v-12.5a.75.75 0 0 1 .75-.75Zm.25 1v11h8V6.06L8.94 3H4Zm1.75 5.25A.75.75 0 0 1 6.5 7h3a.75.75 0 0 1 0 1.5h-3a.75.75 0 0 1-.75-.75Zm0 3A.75.75 0 0 1 6.5 10h3a.75.75 0 0 1 0 1.5h-3a.75.75 0 0 1-.75-.75Z"/></svg>',
    close: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M3.72 3.72a.75.75 0 0 1 1.06 0L8 6.94l3.22-3.22a.75.75 0 1 1 1.06 1.06L9.06 8l3.22 3.22a.75.75 0 1 1-1.06 1.06L8 9.06l-3.22 3.22a.75.75 0 0 1-1.06-1.06L6.94 8 3.72 4.78a.75.75 0 0 1 0-1.06Z"/></svg>',
    copy: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M0 6.75C0 5.78.78 5 1.75 5h1.5a.75.75 0 0 1 0 1.5h-1.5a.25.25 0 0 0-.25.25v7.5c0 .14.11.25.25.25h7.5a.25.25 0 0 0 .25-.25v-1.5a.75.75 0 0 1 1.5 0v1.5C11 15.22 10.22 16 9.25 16h-7.5C.78 16 0 15.22 0 14.25v-7.5Z"/><path fill="currentColor" d="M5 1.75C5 .78 5.78 0 6.75 0h7.5C15.22 0 16 .78 16 1.75v7.5C16 10.22 15.22 11 14.25 11h-7.5C5.78 11 5 10.22 5 9.25v-7.5Zm1.75-.25a.25.25 0 0 0-.25.25v7.5c0 .14.11.25.25.25h7.5a.25.25 0 0 0 .25-.25v-7.5a.25.25 0 0 0-.25-.25h-7.5Z"/></svg>',
    check: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M13.78 4.22a.75.75 0 0 1 0 1.06l-7.25 7.25a.75.75 0 0 1-1.06 0L2.22 9.28a.75.75 0 0 1 1.06-1.06L6 10.94l6.72-6.72a.75.75 0 0 1 1.06 0Z"/></svg>',
    download: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M7.25 1.75a.75.75 0 0 1 1.5 0v7.69l2.72-2.72a.75.75 0 1 1 1.06 1.06l-4 4a.75.75 0 0 1-1.06 0l-4-4a.75.75 0 0 1 1.06-1.06l2.72 2.72V1.75ZM2.5 13.75a.75.75 0 0 1 .75-.75h9.5a.75.75 0 0 1 0 1.5h-9.5a.75.75 0 0 1-.75-.75Z"/></svg>',
    external: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M3.75 2h3.5a.75.75 0 0 1 0 1.5H4.5v7h7v-2.75a.75.75 0 0 1 1.5 0v3.5a.75.75 0 0 1-.75.75h-8.5a.75.75 0 0 1-.75-.75v-8.5A.75.75 0 0 1 3.75 2Zm9.69 0H9.5a.75.75 0 0 1 0-1.5h4.75a.75.75 0 0 1 .75.75V6a.75.75 0 0 1-1.5 0V2.56L8.28 7.78a.75.75 0 1 1-1.06-1.06L12.44 1.5Z"/></svg>',
    retry: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M1.22 8.27a.75.75 0 0 1 1.06 0l1.27 1.27a5.5 5.5 0 0 1 10.4-2.04.75.75 0 1 1-1.38.59 4 4 0 0 0-7.61 1.18l1.5-1.18a.75.75 0 0 1 1.06 1.06l-2.83 2.83a.75.75 0 0 1-1.06 0L1.22 9.33a.75.75 0 0 1 0-1.06Zm12.5-2.04a.75.75 0 0 1-1.06 0l-1.27-1.27a5.5 5.5 0 0 0-10.4 2.04.75.75 0 0 0 1.38.59 4 4 0 0 1 7.61-1.18l-1.5 1.18a.75.75 0 1 0 1.06 1.06l2.83-2.83a.75.75 0 0 0 0-1.06l-1.66-1.66Z"/></svg>',
    rename: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M11.013 1.427a1.75 1.75 0 0 1 2.474 0l1.086 1.086a1.75 1.75 0 0 1 0 2.474l-8.61 8.61c-.21.21-.47.364-.756.445l-3.251.93a.75.75 0 0 1-.927-.928l.929-3.25c.081-.286.235-.547.445-.758l8.61-8.61Z"/></svg>',
    archive: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M1.75 2.5a.75.75 0 0 0 0 1.5h12.5a.75.75 0 0 0 0-1.5H1.75ZM2 6.25A.75.75 0 0 1 2.75 5.5h10.5a.75.75 0 0 1 .75.75v7.5a.75.75 0 0 1-.75.75H2.75a.75.75 0 0 1-.75-.75v-7.5ZM7 7.5a.75.75 0 0 0 0 1.5h2a.75.75 0 0 0 0-1.5H7Z"/></svg>',
    restore: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M1.22 8.27a.75.75 0 0 1 1.06 0l1.27 1.27a5.5 5.5 0 0 1 10.4-2.04.75.75 0 1 1-1.38.59 4 4 0 0 0-7.61 1.18l1.5-1.18a.75.75 0 0 1 1.06 1.06l-2.83 2.83a.75.75 0 0 1-1.06 0L1.22 9.33a.75.75 0 0 1 0-1.06Z"/></svg>',
    delete: '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path fill="currentColor" d="M11 1.75V3h2.25a.75.75 0 0 1 0 1.5H2.75a.75.75 0 0 1 0-1.5H5V1.75C5 .78 5.78 0 6.75 0h2.5C10.22 0 11 .78 11 1.75ZM4.496 6.675l.66 6.6a.25.25 0 0 0 .249.225h5.19a.25.25 0 0 0 .249-.225l.66-6.6a.75.75 0 0 1 1.492.149l-.66 6.6A1.75 1.75 0 0 1 10.595 15h-5.19a1.75 1.75 0 0 1-1.741-1.575l-.66-6.6a.75.75 0 0 1 1.492-.15Z"/></svg>',
    menu: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M2.75 2.5a.75.75 0 0 0 0 1.5h10.5a.75.75 0 0 0 0-1.5H2.75Zm0 4.75a.75.75 0 0 0 0 1.5h10.5a.75.75 0 0 0 0-1.5H2.75Zm0 4.75a.75.75 0 0 0 0 1.5h10.5a.75.75 0 0 0 0-1.5H2.75Z"/></svg>',
    sun: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M8 10.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM8 0a.75.75 0 0 1 .75.75V2a.75.75 0 0 1-1.5 0V.75A.75.75 0 0 1 8 0Zm0 13.25a.75.75 0 0 1 .75.75v1.25a.75.75 0 0 1-1.5 0V14a.75.75 0 0 1 .75-.75ZM16 8a.75.75 0 0 1-.75.75H14a.75.75 0 0 1 0-1.5h1.25A.75.75 0 0 1 16 8ZM2.75 8a.75.75 0 0 1-.75.75H.75a.75.75 0 0 1 0-1.5H2A.75.75 0 0 1 2.75 8Z"/></svg>',
    alert: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M6.457 1.047c.659-1.234 2.427-1.234 3.086 0l6.082 11.378A1.75 1.75 0 0 1 14.082 15H1.918a1.75 1.75 0 0 1-1.543-2.575L6.457 1.047ZM8 5a.75.75 0 0 0-.75.75v2.5a.75.75 0 0 0 1.5 0v-2.5A.75.75 0 0 0 8 5Zm0 6a1 1 0 1 0 0 2 1 1 0 0 0 0-2Z"/></svg>',
    search: '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M10.68 11.74a6 6 0 0 1-7.922-8.982 6 6 0 0 1 8.982 7.922l3.04 3.04a.749.749 0 0 1-.326 1.275.749.749 0 0 1-.734-.215ZM11.5 7a4.499 4.499 0 1 0-8.997 0A4.499 4.499 0 0 0 11.5 7Z"/></svg>',
    upload: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M7.25 1.75a.75.75 0 0 1 1.5 0v6.94l2.22-2.22a.75.75 0 1 1 1.06 1.06l-3.5 3.5a.75.75 0 0 1-1.06 0l-3.5-3.5a.75.75 0 1 1 1.06-1.06l2.22 2.22V1.75ZM3.5 12.5a.75.75 0 0 1 .75.75v.5h7.5v-.5a.75.75 0 0 1 1.5 0v1.25a.75.75 0 0 1-.75.75H3.75a.75.75 0 0 1-.75-.75v-1.25a.75.75 0 0 1 .75-.75Z"/></svg>',
  };

  function svgIcon(name) {
    return ICONS[name] || "";
  }

  async function copyToClipboard(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (error) {
      console.warn("Clipboard API failed, falling back", error);
    }
    try {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "absolute";
      textarea.style.left = "-9999px";
      document.body.appendChild(textarea);
      textarea.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(textarea);
      return ok;
    } catch (error) {
      console.warn("execCommand copy failed", error);
      return false;
    }
  }

  function downloadFile(filename, content, mime) {
    const blob = new Blob([content], { type: mime || "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 0);
  }

  function highlightDiff(patch) {
    if (!patch) return "";
    const escaped = escapeHtml(patch);
    // CSS 中 .diff-* 设置 display: block 已强制换行，这里不再 join "\n"，否则会出现双倍行距
    return escaped
      .split("\n")
      .map(function (line) {
        if (line.startsWith("+++")) return `<span class="diff-add-file">${line}</span>`;
        if (line.startsWith("---")) return `<span class="diff-del-file">${line}</span>`;
        if (line.startsWith("+")) return `<span class="diff-add">${line}</span>`;
        if (line.startsWith("-")) return `<span class="diff-del">${line}</span>`;
        if (line.startsWith("@@")) return `<span class="diff-hunk">${line}</span>`;
        return `<span class="diff-ctx">${line}</span>`;
      })
      .join("");
  }

  // #6 双栏 diff 对比：左栏显示删除/上下文，右栏显示新增/上下文
  // 按 hunk 分组对齐，删除行与新增行一一对照
  function renderSideBySideDiff(patch) {
    if (!patch) return "";
    const lines = String(patch).split("\n");
    const leftLines = [];
    const rightLines = [];
    lines.forEach(function (rawLine) {
      // 数据收集阶段统一转义，防止 patch 内容中的 HTML 被注入
      const safe = escapeHtml(rawLine);
      if (rawLine.startsWith("+++") || rawLine.startsWith("---")) {
        // 文件头：只显示在左侧
        leftLines.push({ cls: rawLine.startsWith("+++") ? "diff-add-file" : "diff-del-file", text: safe });
        rightLines.push({ cls: "diff-empty", text: "" });
        return;
      }
      if (rawLine.startsWith("@@")) {
        leftLines.push({ cls: "diff-hunk", text: safe });
        rightLines.push({ cls: "diff-hunk", text: safe });
        return;
      }
      if (rawLine.startsWith("+")) {
        // 新增：只进右栏
        rightLines.push({ cls: "diff-add", text: safe });
        return;
      }
      if (rawLine.startsWith("-")) {
        // 删除：只进左栏
        leftLines.push({ cls: "diff-del", text: safe });
        return;
      }
      // 上下文行：两边都显示
      leftLines.push({ cls: "diff-ctx", text: safe });
      rightLines.push({ cls: "diff-ctx", text: safe });
    });
    // 补齐：让左右两栏行数相同，便于对齐
    while (leftLines.length < rightLines.length) {
      leftLines.push({ cls: "diff-empty", text: "" });
    }
    while (rightLines.length < leftLines.length) {
      rightLines.push({ cls: "diff-empty", text: "" });
    }
    const renderCol = function (items, side) {
      return `<div class="diff-split-col diff-split-${side}">` +
        items.map(function (item) {
          return `<span class="${item.cls}">${item.text || "&nbsp;"}</span>`;
        }).join("") +
        `</div>`;
    };
    return `<div class="diff-split-wrap">` +
      `<div class="diff-split-header"><span>— before</span><span>++ after</span></div>` +
      `<div class="diff-split-body">` +
        renderCol(leftLines, "left") +
        renderCol(rightLines, "right") +
      `</div></div>`;
  }

  function buildGitHubUrl(session, path, lines) {
    if (!session || !session.owner || !session.repo) return null;
    const owner = encodeURIComponent(String(session.owner));
    const repo = encodeURIComponent(String(session.repo));
    const base = `https://github.com/${owner}/${repo}`;
    if (!path) return base;
    // 优先使用分析时刻的 commit SHA，确保链接指向当时的代码快照；
    // 无 SHA 时降级为 HEAD（最新分支头）
    const ref = session.head_sha || "HEAD";
    const encodedPath = String(path)
      .split("/")
      .filter(Boolean)
      .map(function (segment) {
        return encodeURIComponent(segment);
      })
      .join("/");
    const numbers = lines ? String(lines).match(/\d+/g) : null;
    if (!numbers || !numbers.length) return `${base}/blob/${ref}/${encodedPath}`;
    const linePart = numbers.length > 1 ? `#L${numbers[0]}-L${numbers[1]}` : `#L${numbers[0]}`;
    return `${base}/blob/${ref}/${encodedPath}${linePart}`;
  }

  // 跳转到指定索引的证据条目并临时高亮 1.6s
  // 给图表点击下钻用：用户在矩阵/覆盖图点击数据元素后，自动滚到对应证据
  function jumpToEvidence(idx) {
    if (typeof idx !== "number" || idx < 0) return;
    const item = document.querySelector('.evidence-item[data-evidence-idx="' + idx + '"]');
    if (!item) return;
    item.scrollIntoView({ behavior: "smooth", block: "center" });
    item.classList.add("evidence-highlight");
    setTimeout(function () { item.classList.remove("evidence-highlight"); }, 1600);
  }

  // 跳转到指定 id 的报告章节并临时高亮
  function jumpToSection(id) {
    if (!id) return;
    const target = document.getElementById(id);
    if (!target) return;
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    target.classList.add("section-highlight");
    setTimeout(function () { target.classList.remove("section-highlight"); }, 1500);
  }


  // ── Issue URL 规范化 / 错误详情格式化 / CDN 降级提示（自 app.js 移入的通用工具）──
  // 简写支持：owner/repo#123 → https://github.com/owner/repo/issues/123
  const ISSUE_SHORTHAND_PATTERN = /^([\w.-]+)\/([\w.-]+)#(\d+)$/;

  function normalizeIssueUrl(raw) {
    // 从可能粘贴的多行文本中提取第一个 GitHub issue URL
    const match = raw.match(/https:\/\/github\.com\/[^/\s]+\/[^/\s]+\/issues\/\d+(?:[/?#][^\s]*)?/i);
    if (match) return match[0];
    // 简写：owner/repo#123
    const shorthand = raw.trim().match(ISSUE_SHORTHAND_PATTERN);
    if (shorthand) return `https://github.com/${shorthand[1]}/${shorthand[2]}/issues/${shorthand[3]}`;
    return raw.split(/\s+/)[0];
  }

  function formatErrorDetail(detail) {
    if (detail == null) return "";
    if (typeof detail === "string") return detail;
    // FastAPI 422 返回 [{loc, msg, type}, ...] 数组，需要序列化为可读字符串
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc) ? item.loc.join(".") : String(item.loc ?? "");
            return (loc ? loc + ": " : "") + (item.msg || item.type || "");
          }
          return String(item);
        })
        .join("; ");
    }
    try {
      return JSON.stringify(detail);
    } catch (e) {
      return String(detail);
    }
  }

  // #33 CDN 降级统一提示：检测 CDN 脚本加载失败标志，展示统一可关闭的横幅
  function checkCdnFailures() {
    const failures = [];
    if (window.__echartsFailed) failures.push("ECharts");
    if (window.__markedFailed) failures.push("marked");
    if (window.__domPurifyFailed) failures.push("DOMPurify");
    if (window.__hljsFailed) failures.push("highlight.js");
    if (!failures.length) return;
    // 避免重复插入
    if (document.getElementById("cdn-notice")) return;
    const notice = document.createElement("div");
    notice.id = "cdn-notice";
    notice.className = "cdn-notice";
    notice.setAttribute("role", "alert");
    notice.innerHTML =
      `<div class="cdn-notice-icon" aria-hidden="true">${svgIcon("alert")}</div>` +
      `<div class="cdn-notice-body">` +
        `<div class="cdn-notice-title">${escapeHtml(translate("cdn_offline_notice"))}</div>` +
        `<div class="cdn-notice-detail">${escapeHtml(failures.join(", "))}</div>` +
      `</div>` +
      `<button type="button" class="cdn-notice-close" aria-label="${escapeHtml(translate("report_close"))}">×</button>`;
    notice.querySelector(".cdn-notice-close").addEventListener("click", function () {
      notice.remove();
    });
    // 插入到主区域顶部
    const main = document.getElementById("main");
    if (main && main.firstChild) {
      main.insertBefore(notice, main.firstChild);
    } else if (main) {
      main.appendChild(notice);
    }
  }

  // 估算费用展示：小额保留 4 位小数，避免显示成 $0.00
  function formatCostUsd(value) {
    if (value === undefined || value === null || value === "") return "";
    const cost = Number(value);
    if (!isFinite(cost)) return "";
    if (cost > 0 && cost < 0.01) return "$" + cost.toFixed(4);
    return "$" + cost.toFixed(2);
  }

  const ns = {
    apiJson,
    apiKey,
    authHeaders,
    updateI18n,
    escapeHtml,
    escapeAttr,
    safeClass,
    enumLabel,
    toolLabel,
    toolArgsSummary,
    notifyUnauthorized,
    announceProgress,
    setTranscriptBusy,
    translate,
    applyI18n,
    formatDuration,
    formatRelativeTime,
    formatCostUsd,
    svgIcon,
    copyToClipboard,
    downloadFile,
    highlightDiff,
    renderSideBySideDiff,
    buildGitHubUrl,
    parseSseEvents,
    ensureVendor,
    jumpToEvidence,
    jumpToSection,
    normalizeIssueUrl,
    formatErrorDetail,
    checkCdnFailures,
  };

  window.IssueAgent = ns;
})();
