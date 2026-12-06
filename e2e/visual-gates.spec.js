const { test, expect } = require("@playwright/test");
const path = require("node:path");

const AXE_PATH = path.join(path.dirname(require.resolve("axe-core/package.json")), "axe.min.js");

const DETERMINISTIC_TIME = "2026-07-20T10:00:00.000Z";

const enrichedReport = {
  summary: "认证令牌校验绕过导致空字符串被放行",
  root_cause: "verify_token 在 src/auth/verify.py:L2 直接返回 True，未校验空令牌或签名。",
  confidence: "high",
  evidence: [
    {
      path: "src/auth/verify.py",
      lines: "L1-L2",
      reason: "verify_token 无条件返回 True，导致空令牌绕过认证检查。",
      strength: "strong",
      kind: "code",
    },
    {
      path: "tests/test_auth_verify.py",
      lines: "L10-L18",
      reason: "回归测试可以稳定复现空令牌被误放行的缺陷。",
      strength: "strong",
      kind: "test",
    },
  ],
  proposed_changes: [
    "在 src/auth/verify.py 校验非空令牌并验证签名格式。",
    "补充空字符串与非法签名边界的回归测试用例。",
  ],
  patch:
    "--- a/src/auth/verify.py\n" +
    "+++ b/src/auth/verify.py\n" +
    "@@ -1,2 +1,2 @@\n" +
    " def verify_token(token):\n" +
    "-    return True\n" +
    "+    return bool(token and token.strip())\n",
  tests: ["验证空令牌返回 False 且合法令牌返回 True。"],
  risks: ["认证路径属于高风险安全模块，需谨慎核验兼容性。"],
  impact: { severity: "critical", likelihood: "high", blast_radius: ["src/auth/verify.py"] },
  review_audit: { status: "approved", summary: "根因与代码证据一致，建议补充测试后合并。", findings: [] },
  patch_audit: {
    applicability: "mismatch",
    files_touched: ["src/auth/verify.py"],
    hunk_count: 1,
    added_lines: 1,
    removed_lines: 1,
    unread_files: [],
    protected_paths: [],
    security_sensitive: true,
    has_test_changes: false,
    blast_radius_tier: "medium",
    review_effort: 4,
    warnings: [
      "One or more patch hunks do not match the inspected source context.",
      "Patch touches security-sensitive code or modules; careful manual review required.",
      "Patch modifies production code without accompanying test changes.",
    ],
    findings: [
      {
        rule_id: "patch-context-mismatch",
        group: "applicability",
        severity: "error",
        message: "One or more patch hunks do not match the inspected source context.",
        fix: "Re-copy exact unchanged context and '-' lines verbatim from the inspected source excerpts for src/auth/verify.py and recalculate the '@@ -old,count +new,count @@' header.",
        paths: ["src/auth/verify.py"],
      },
      {
        rule_id: "patch-security-sensitive",
        group: "safety",
        severity: "warning",
        message: "Patch touches security-sensitive code or modules; careful manual review required.",
        fix: "Keep the diff narrowly scoped to the defective security boundary, add negative/abuse-case assertions to 'tests', and document security/compatibility impact explicitly in 'risks'.",
        paths: ["src/auth/verify.py"],
      },
      {
        rule_id: "patch-missing-tests",
        group: "coverage",
        severity: "warning",
        message: "Patch modifies production code without accompanying test changes.",
        fix: "Add a causal regression test hunk under the repository's test suite that fails before the fix and passes after applying the patch.",
        paths: ["src/auth/verify.py"],
      },
    ],
  },
  patch_validation: {
    status: "passed",
    summary: "Before-patch test failed and after-patch + regression suites passed.",
    repository_path: "/repo/widget",
    base_sha: "abc1234def567890",
    patch_sha256: "0".repeat(64),
    before_patch: {
      command: "pytest tests/test_auth_verify.py -k empty_token",
      phase: "before_patch",
      status: "failed",
      exit_code: 1,
      duration_ms: 420,
      timeout_seconds: 120,
      stdout: "FAILED tests/test_auth_verify.py::test_rejects_empty_token",
      stderr: "AssertionError: assert True is False",
      stdout_truncated: false,
      stderr_truncated: false,
    },
    after_patch: {
      command: "pytest tests/test_auth_verify.py -k empty_token",
      phase: "after_patch",
      status: "passed",
      exit_code: 0,
      duration_ms: 360,
      timeout_seconds: 120,
      stdout: "1 passed in 0.36s",
      stderr: "",
      stdout_truncated: false,
      stderr_truncated: false,
    },
    regressions: [],
    workspace_cleaned: true,
    error: null,
  },
  source_coverage: [
    {
      path: "src/auth/verify.py",
      truncated: true,
      original_lines: 480,
      original_chars: 21000,
      captured_chars: 14000,
      included_ranges: [
        { start: 1, end: 120 },
        { start: 380, end: 480 },
      ],
      omitted_ranges: [{ start: 121, end: 379 }],
    },
  ],
};

function makeSessionSummary() {
  return {
    session_id: "session-visual-1",
    issue_url: "https://github.com/acme/widget/issues/42",
    owner: "acme",
    repo: "widget",
    issue_number: 42,
    title: "认证令牌校验绕过缺陷",
    status: "completed",
    phase: "done",
    error_message: null,
    archived: false,
    version: 1,
    metrics: { model_calls: 3, tool_calls: 5, files_read: 2, total_tokens: 1850, estimated_cost_usd: 0.0042 },
    created_at: DETERMINISTIC_TIME,
    updated_at: DETERMINISTIC_TIME,
  };
}

function makeSessionDetail() {
  return {
    ...makeSessionSummary(),
    files_read: ["src/auth/verify.py", "tests/test_auth_verify.py"],
    messages: [],
    events: [],
    report: enrichedReport,
  };
}

async function mockVisualSession(page) {
  await page.route("**/sessions?**", (route) => route.fulfill({ json: [makeSessionSummary()] }));
  await page.route(/\/session\/session-visual-1$/, (route) => route.fulfill({ json: makeSessionDetail() }));
}

async function freezeVisualTransitions(page) {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.addStyleTag({
    content: [
      "*, *::before, *::after {",
      "  animation-duration: 0s !important;",
      "  animation-delay: 0s !important;",
      "  animation-iteration-count: 1 !important;",
      "  transition-duration: 0s !important;",
      "  transition-delay: 0s !important;",
      "  scroll-behavior: auto !important;",
      "}",
    ].join("\n"),
  });
  await page.evaluate(async () => {
    if (document.fonts && document.fonts.ready) await document.fonts.ready;
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

/**
 * Staged overflow-release clipping check (inspired by diagram-design/scripts/lint-render.py):
 *   Stage 1: Measure baseline bounding boxes & visible text/badge paint union under normal CSS.
 *   Stage 2: Temporarily release overflow: visible + max-height: none on each card and its
 *            non-code descendants, forcing synchronous reflow, and re-measure visible paint bounds.
 *   Stage 3: Restore inline style overrides and flag any card whose content spilled or grew
 *            beyond its baseline frame (indicating unexpected visual clipping).
 */
async function auditZeroOverflowAndStagedClipping(page, cardSelectors, { label }) {
  const result = await page.evaluate((selectors) => {
    const viewportWidth = document.documentElement.clientWidth;
    const docScrollWidth = document.documentElement.scrollWidth;
    const violations = [];

    if (docScrollWidth > viewportWidth + 1) {
      violations.push({
        selector: "documentElement",
        reason: `horizontal document overflow (${docScrollWidth}px > ${viewportWidth}px)`,
      });
    }

    const SKIP_TAGS = new Set(["PRE", "CANVAS", "SVG", "SCRIPT", "STYLE"]);
    const isIntentionalScrollOrHidden = (node) => {
      if (!node || node.nodeType !== 1) return true;
      if (SKIP_TAGS.has(node.tagName)) return true;
      if (node.classList.contains("sr-only")) return true;
      if (node.classList.contains("pv-exec-cmd") || node.classList.contains("pv-stream-pre")) return true;
      const cs = getComputedStyle(node);
      if (cs.display === "none" || cs.visibility === "hidden") return true;
      return false;
    };

    const isInsideSkipped = (node, root) => {
      let cur = node;
      while (cur && cur !== root) {
        if (cur.nodeType === 1 && isIntentionalScrollOrHidden(cur)) return true;
        cur = cur.parentNode;
      }
      return false;
    };

    const measurePaintUnion = (card) => {
      let minLeft = Infinity;
      let minTop = Infinity;
      let maxRight = -Infinity;
      let maxBottom = -Infinity;
      let count = 0;

      const includeRect = (r) => {
        if (!r || (r.width <= 0 && r.height <= 0)) return;
        if (r.left < minLeft) minLeft = r.left;
        if (r.top < minTop) minTop = r.top;
        if (r.right > maxRight) maxRight = r.right;
        if (r.bottom > maxBottom) maxBottom = r.bottom;
        count += 1;
      };

      const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
      const range = document.createRange();
      let textNode = walker.nextNode();
      while (textNode) {
        if (textNode.nodeValue && textNode.nodeValue.trim() && !isInsideSkipped(textNode.parentElement, card)) {
          range.selectNodeContents(textNode);
          const rects = range.getClientRects();
          for (let i = 0; i < rects.length; i += 1) {
            includeRect(rects[i]);
          }
        }
        textNode = walker.nextNode();
      }

      const badges = card.querySelectorAll(".pa-chip, .pa-status-badge, .pa-finding-sev, button");
      for (const badge of badges) {
        if (isInsideSkipped(badge, card)) continue;
        includeRect(badge.getBoundingClientRect());
      }

      if (count === 0) return null;
      return {
        left: minLeft,
        top: minTop,
        right: maxRight,
        bottom: maxBottom,
        width: maxRight - minLeft,
        height: maxBottom - minTop,
      };
    };

    let checkedCount = 0;
    for (const selector of selectors) {
      const nodes = Array.from(document.querySelectorAll(selector));
      for (let idx = 0; idx < nodes.length; idx += 1) {
        const card = nodes[idx];
        const csCard = getComputedStyle(card);
        const rectBefore = card.getBoundingClientRect();
        if (csCard.display === "none" || csCard.visibility === "hidden" || rectBefore.width === 0 || rectBefore.height === 0) {
          continue;
        }
        checkedCount += 1;
        const tag = nodes.length > 1 ? `${selector}[${idx}]` : selector;

        // Baseline bounds & horizontal overflow checks
        if (rectBefore.right > viewportWidth + 1 || rectBefore.left < -1) {
          violations.push({
            selector: tag,
            reason: `card extends outside viewport [${Math.round(rectBefore.left)}, ${Math.round(rectBefore.right)}] vs [0, ${viewportWidth}]`,
          });
        }
        if (card.scrollWidth > card.clientWidth + 2) {
          violations.push({
            selector: tag,
            reason: `card horizontal scroll overflow (${card.scrollWidth}px > ${card.clientWidth}px)`,
          });
        }

        // Stage 1: Baseline painted text/badge bounds
        const paintBefore = measurePaintUnion(card);

        // Stage 2: Release overflow clipping on card + clipping non-code descendants
        const targets = [card];
        const descendants = card.querySelectorAll("*");
        for (const desc of descendants) {
          if (isInsideSkipped(desc, card)) continue;
          const cs = getComputedStyle(desc);
          if (
            cs.overflow === "hidden" ||
            cs.overflow === "clip" ||
            cs.overflowX === "hidden" ||
            cs.overflowX === "clip" ||
            cs.overflowY === "hidden" ||
            cs.overflowY === "clip" ||
            cs.maxHeight !== "none"
          ) {
            targets.push(desc);
          }
        }

        const saved = [];
        try {
          for (const el of targets) {
            saved.push({
              el,
              overflow: [el.style.getPropertyValue("overflow"), el.style.getPropertyPriority("overflow")],
              overflowX: [el.style.getPropertyValue("overflow-x"), el.style.getPropertyPriority("overflow-x")],
              overflowY: [el.style.getPropertyValue("overflow-y"), el.style.getPropertyPriority("overflow-y")],
              maxHeight: [el.style.getPropertyValue("max-height"), el.style.getPropertyPriority("max-height")],
              textOverflow: [el.style.getPropertyValue("text-overflow"), el.style.getPropertyPriority("text-overflow")],
            });
            el.style.setProperty("overflow", "visible", "important");
            el.style.setProperty("overflow-x", "visible", "important");
            el.style.setProperty("overflow-y", "visible", "important");
            el.style.setProperty("max-height", "none", "important");
            el.style.setProperty("text-overflow", "clip", "important");
          }

          // Force synchronous layout flush after overflow release
          void card.offsetHeight;
          const paintAfter = measurePaintUnion(card);

          if (paintBefore && paintAfter) {
            const spilledRight = paintAfter.right - rectBefore.right;
            const spilledBottom = paintAfter.bottom - rectBefore.bottom;
            const spilledLeft = rectBefore.left - paintAfter.left;
            const spilledTop = rectBefore.top - paintAfter.top;
            const widthDelta = paintAfter.width - paintBefore.width;
            const heightDelta = paintAfter.height - paintBefore.height;

            if (spilledRight > 2 || spilledBottom > 2 || spilledLeft > 2 || spilledTop > 2) {
              violations.push({
                selector: tag,
                reason: `content clipped by overflow/bounds (spill L=${spilledLeft.toFixed(1)} T=${spilledTop.toFixed(1)} R=${spilledRight.toFixed(1)} B=${spilledBottom.toFixed(1)})`,
              });
            } else if (widthDelta > 2 || heightDelta > 2) {
              violations.push({
                selector: tag,
                reason: `paint bounds expanded after overflow release (dW=${widthDelta.toFixed(1)}, dH=${heightDelta.toFixed(1)})`,
              });
            }
          }
        } finally {
          for (const entry of saved) {
            const restore = (prop, pair) => {
              if (pair[0]) entry.el.style.setProperty(prop, pair[0], pair[1]);
              else entry.el.style.removeProperty(prop);
            };
            restore("overflow", entry.overflow);
            restore("overflow-x", entry.overflowX);
            restore("overflow-y", entry.overflowY);
            restore("max-height", entry.maxHeight);
            restore("text-overflow", entry.textOverflow);
          }
        }
      }
    }

    return { checkedCount, violations };
  }, cardSelectors);

  expect(result.checkedCount, `${label}: expected at least one audited card`).toBeGreaterThan(0);
  expect(
    result.violations,
    `${label}: overflow/clipping violations:\n${JSON.stringify(result.violations, null, 2)}`,
  ).toEqual([]);
}

test("verifies deterministic zero-overflow and staged overflow-release clipping across dashboard, report, PatchAudit cards, and exported HTML", async ({
  page,
}) => {
  await page.addInitScript(() => localStorage.setItem("ds-theme", "light"));
  await mockVisualSession(page);
  await page.goto("/");
  await freezeVisualTransitions(page);

  // 1. Dashboard / Hero view on Desktop (1440x900)
  await expect(page.locator(".hero")).toBeVisible();
  await auditZeroOverflowAndStagedClipping(
    page,
    [".hero", ".hero-step", ".hero-example", "#sidebar"],
    { label: "Desktop dashboard (light)" },
  );

  // 2. Open report panel with PatchAudit scorecard + Fix directives + Red-Green validation + Source coverage
  await page.locator(".session-card", { hasText: "acme/widget #42" }).click();
  await page.getByRole("button", { name: "查看完整报告" }).click();
  await expect(page.getByRole("complementary", { name: "分析报告" })).toBeVisible();
  await freezeVisualTransitions(page);

  const scorecard = page.locator(".patch-audit-card");
  await expect(scorecard).toBeVisible();
  await expect(scorecard.locator(".pa-finding-rule").first()).toContainText("patch-context-mismatch");
  await expect(scorecard.locator(".pa-finding-fix").first()).toContainText("修复指引");
  await expect(scorecard.locator(".pa-finding-fix").first()).toContainText("src/auth/verify.py");

  // Expand source coverage pill so its internal rows are audited too
  const covPill = page.locator(".source-coverage-pill");
  await expect(covPill).toBeVisible();
  await covPill.locator("summary").click();
  await expect(covPill).toContainText("L121-L379");

  const reportCardSelectors = [
    ".report-conclusion",
    ".report-metrics-grid",
    ".report-metric-card",
    ".patch-audit-card",
    ".patch-validation-card",
    ".source-coverage-pill",
    ".evidence-item",
    ".change-item",
    ".risk-item",
  ];

  // Light theme side panel
  await auditZeroOverflowAndStagedClipping(page, reportCardSelectors, { label: "Desktop report panel (light)" });

  // Dark theme side panel
  await page.click("#theme-toggle-btn");
  await freezeVisualTransitions(page);
  await auditZeroOverflowAndStagedClipping(page, reportCardSelectors, { label: "Desktop report panel (dark)" });

  // Axe-core accessibility check on PatchAudit + Fix directives in dark & light themes
  await page.addScriptTag({ path: AXE_PATH });
  const darkAxe = await page.evaluate(async () => {
    const res = await window.axe.run(document.getElementById("report-panel"), { resultTypes: ["violations"] });
    return res.violations.map((v) => ({ id: v.id, help: v.help, targets: v.nodes.slice(0, 3).map((n) => n.target) }));
  });
  expect(darkAxe, `Desktop dark axe violations: ${JSON.stringify(darkAxe, null, 2)}`).toEqual([]);

  // 3. Offline exported HTML report (with PatchAudit Fix directives)
  const exportHtml = await page.evaluate(
    ([rep, sess]) => window.IssueAgent.Export.selfContainedHtml(rep, sess),
    [enrichedReport, makeSessionDetail()],
  );
  const exportPage = await page.context().newPage();
  const leakedRequests = [];
  await exportPage.route("**/*", (route) => {
    const url = route.request().url();
    if (/^https?:\/\//i.test(url)) {
      leakedRequests.push(url);
      return route.abort();
    }
    return route.continue();
  });
  await exportPage.setContent(exportHtml);
  await freezeVisualTransitions(exportPage);
  expect(leakedRequests).toEqual([]);
  await expect(exportPage.locator(".patch-audit-card")).toBeVisible();
  await expect(exportPage.locator(".pa-finding-fix").first()).toContainText("src/auth/verify.py");

  await auditZeroOverflowAndStagedClipping(
    exportPage,
    [".conclusion", ".metrics", ".metric", ".patch-audit-card", ".evidence-item", ".change-item", ".risk-item"],
    { label: "Exported offline HTML (dark)" },
  );

  // Switch exported HTML to light theme & re-audit both clipping and axe-core
  await exportPage.locator(".theme-toggle").click();
  await freezeVisualTransitions(exportPage);
  await auditZeroOverflowAndStagedClipping(
    exportPage,
    [".conclusion", ".metrics", ".metric", ".patch-audit-card", ".evidence-item", ".change-item", ".risk-item"],
    { label: "Exported offline HTML (light)" },
  );
  await exportPage.addScriptTag({ path: AXE_PATH });
  const exportAxe = await exportPage.evaluate(async () => {
    const res = await window.axe.run(document, { resultTypes: ["violations"] });
    return res.violations.map((v) => ({ id: v.id, help: v.help, targets: v.nodes.slice(0, 3).map((n) => n.target) }));
  });
  expect(exportAxe, `Exported HTML light axe violations: ${JSON.stringify(exportAxe, null, 2)}`).toEqual([]);
  await exportPage.close();
});

test("@mobile verifies deterministic zero-overflow and staged overflow-release clipping at 390x844 across dashboard, report, and PatchAudit cards", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => localStorage.setItem("ds-theme", "dark"));
  await mockVisualSession(page);
  await page.goto("/");
  await freezeVisualTransitions(page);

  // 1. Mobile Dashboard (390x844)
  await expect(page.locator(".hero")).toBeVisible();
  await auditZeroOverflowAndStagedClipping(page, [".hero", ".hero-step", ".hero-example", "#sidebar"], {
    label: "Mobile 390x844 dashboard",
  });

  // 2. Mobile Report + PatchAudit trust cards (390x844)
  await page.getByRole("button", { name: "会话历史" }).click();
  await page.locator(".session-card", { hasText: "acme/widget #42" }).click();
  await page.getByRole("button", { name: "查看完整报告" }).click();
  await expect(page.getByRole("complementary", { name: "分析报告" })).toBeVisible();
  await freezeVisualTransitions(page);

  await expect(page.locator(".patch-audit-card")).toBeVisible();
  await expect(page.locator(".patch-validation-card")).toBeVisible();
  const covPill = page.locator(".source-coverage-pill");
  await expect(covPill).toBeVisible();
  await covPill.locator("summary").click();

  await auditZeroOverflowAndStagedClipping(
    page,
    [
      ".report-header",
      ".report-conclusion",
      ".report-metrics-grid",
      ".report-metric-card",
      ".patch-audit-card",
      ".patch-validation-card",
      ".source-coverage-pill",
      ".evidence-item",
      ".change-item",
      ".risk-item",
    ],
    { label: "Mobile 390x844 report & PatchAudit cards" },
  );
});
