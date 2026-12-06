/*
 * patch-audit.js — Modular Web UI trust cards for AnalysisReport:
 *   1. Patch Risk & Hygiene Scorecard (above #report-patch) for report.patch_audit
 *   2. Red-Green Patch Validation Card (after #report-patch) for report.patch_validation
 *   3. Source Truncation Disclosure Pill (inside/near #report-evidence) for report.source_coverage
 *
 * Non-invasive design (same MutationObserver + IA namespace pattern as pr-panel.js):
 *   - Keeps app.js completely untouched within its line/function budget.
 *   - Uses DOM node construction + textContent exclusively (XSS-safe for untrusted repo data).
 *   - Injects zero DOM nodes when a report has none of the optional fields.
 */
(function () {
  "use strict";

  const IA = window.IssueAgent;
  if (!IA) return;

  const t = IA.translate;
  const enumLabel = IA.enumLabel;
  const formatDuration = IA.formatDuration;

  const REPORT_ID = "report";
  const PATCH_ID = "report-patch";
  const EVIDENCE_ID = "report-evidence";
  const WIDGET_ATTR = "data-patch-audit-widget";

  let observedReport = null;
  let rafId = 0;
  let lastRenderKey = "";
  let state = {
    hasScorecard: false,
    hasValidation: false,
    hasCoveragePill: false,
    hasVerificationCard: false,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function reportRoot() {
    return document.getElementById(REPORT_ID);
  }

  function reportReady(root) {
    if (!root || !root.firstElementChild) return false;
    if (root.querySelector(".report-skeleton")) return false;
    return !!(
      root.querySelector(".report-section") ||
      root.querySelector("#" + PATCH_ID) ||
      root.querySelector(".report-conclusion") ||
      root.querySelector(".report-toc")
    );
  }

  function currentReport() {
    if (typeof IA.getReport === "function") {
      const rep = IA.getReport();
      if (rep && typeof rep === "object") return rep;
    }
    if (typeof IA.getActiveSession === "function") {
      const sess = IA.getActiveSession();
      if (sess && sess.report && typeof sess.report === "object") return sess.report;
    }
    return null;
  }

  function clearWidgets(root) {
    if (!root) return;
    const nodes = root.querySelectorAll("[" + WIDGET_ATTR + "]");
    for (let i = 0; i < nodes.length; i++) nodes[i].remove();
  }

  function applicabilityVariant(value) {
    switch (String(value || "")) {
      case "verified":
        return "good";
      case "unverified":
        return "warn";
      case "mismatch":
      case "invalid_diff":
        return "danger";
      default:
        return "neutral";
    }
  }

  function blastVariant(tier) {
    switch (String(tier || "")) {
      case "small":
        return "good";
      case "medium":
        return "warn";
      case "large":
        return "danger";
      default:
        return "neutral";
    }
  }

  function effortVariant(score) {
    const num = Number(score) || 1;
    if (num <= 2) return "good";
    if (num === 3) return "warn";
    return "danger";
  }

  function validationStatusVariant(status) {
    switch (String(status || "")) {
      case "passed":
        return "good";
      case "not_reproduced":
      case "timeout":
        return "warn";
      case "failed":
      case "error":
        return "danger";
      default:
        return "neutral";
    }
  }

  function buildChip(label, value, variant) {
    const chip = el("span", "pa-chip pa-tone-" + variant);
    if (label) {
      chip.appendChild(el("span", "pa-chip-label", label));
    }
    if (value !== undefined && value !== null && value !== "") {
      chip.appendChild(el("span", "pa-chip-value", value));
    }
    return chip;
  }

  /* ── 1. Patch Risk & Hygiene Scorecard ──────────────────── */

  function buildScorecard(audit) {
    const card = el("div", "patch-audit-card");
    card.setAttribute(WIDGET_ATTR, "scorecard");
    card.setAttribute("role", "region");
    card.setAttribute("aria-label", t("patch_audit_title"));

    const head = el("div", "pa-card-head");
    head.appendChild(el("div", "pa-card-title", t("patch_audit_title")));

    const appStatus = String(audit.applicability || "unverified");
    const appBadge = el(
      "span",
      "pa-status-badge pa-tone-" + applicabilityVariant(appStatus),
      enumLabel("patch_applicability", appStatus),
    );
    appBadge.setAttribute("data-applicability", appStatus);
    head.appendChild(appBadge);
    card.appendChild(head);

    const chips = el("div", "pa-chip-row");
    const tier = String(audit.blast_radius_tier || "small");
    chips.appendChild(
      buildChip(t("patch_audit_blast_radius"), enumLabel("blast_tier", tier), blastVariant(tier)),
    );

    const effort = Math.max(1, Math.min(5, Number(audit.review_effort) || 1));
    chips.appendChild(
      buildChip(
        t("patch_audit_effort"),
        t("patch_audit_effort_score", { score: effort }),
        effortVariant(effort),
      ),
    );

    const filesCount = Array.isArray(audit.files_touched) ? audit.files_touched.length : 0;
    const added = Number(audit.added_lines) || 0;
    const removed = Number(audit.removed_lines) || 0;
    if (filesCount > 0 || added > 0 || removed > 0) {
      chips.appendChild(
        buildChip(
          "",
          t("patch_audit_files_churn", { files: filesCount, added: added, removed: removed }),
          "neutral",
        ),
      );
    }

    const hasTests = Boolean(audit.has_test_changes);
    chips.appendChild(
      buildChip(
        "",
        hasTests ? t("patch_audit_tests_included") : t("patch_audit_tests_missing"),
        hasTests ? "good" : "warn",
      ),
    );

    if (audit.security_sensitive) {
      chips.appendChild(buildChip("", t("patch_audit_security"), "danger"));
    }

    card.appendChild(chips);

    if (Array.isArray(audit.findings) && audit.findings.length) {
      const list = el("ul", "patch-audit-warnings patch-audit-findings");
      audit.findings.forEach(function (finding) {
        if (!finding || typeof finding !== "object") return;
        const sev = String(finding.severity || "warning") === "error" ? "error" : "warning";
        const li = el("li", "patch-audit-warning-item pa-finding-item pa-finding-" + sev);
        const row = el("div", "pa-finding-head");
        row.appendChild(
          el(
            "span",
            "pa-finding-sev pa-tone-" + (sev === "error" ? "danger" : "warn"),
            t(sev === "error" ? "patch_audit_severity_error" : "patch_audit_severity_warning"),
          ),
        );
        if (finding.rule_id) {
          row.appendChild(el("code", "pa-finding-rule", String(finding.rule_id)));
        }
        li.appendChild(row);
        if (finding.message) {
          li.appendChild(el("div", "pa-finding-msg", String(finding.message)));
        }
        if (finding.fix) {
          const fixBox = el("div", "pa-finding-fix");
          fixBox.appendChild(el("span", "pa-fix-label", t("patch_audit_fix_label") + ": "));
          fixBox.appendChild(el("span", "pa-fix-text", String(finding.fix)));
          li.appendChild(fixBox);
        }
        list.appendChild(li);
      });
      if (list.childNodes.length) card.appendChild(list);
    } else if (Array.isArray(audit.warnings) && audit.warnings.length) {
      const list = el("ul", "patch-audit-warnings");
      audit.warnings.forEach(function (warning) {
        if (!warning) return;
        list.appendChild(el("li", "patch-audit-warning-item", String(warning)));
      });
      if (list.childNodes.length) card.appendChild(list);
    }

    return card;
  }

  /* ── 2. Red-Green Patch Validation Card ─────────────────── */

  function buildExecutionRow(exec) {
    const row = el("div", "pv-exec-row");
    const phase = String(exec.phase || "regression");
    const status = String(exec.status || "not_run");

    const top = el("div", "pv-exec-head");
    top.appendChild(el("span", "pv-exec-phase", enumLabel("patch_val_phase", phase)));
    top.appendChild(
      el("span", "pa-status-badge pa-tone-" + validationStatusVariant(status), enumLabel("patch_val_cmd", status)),
    );

    if (exec.exit_code !== null && exec.exit_code !== undefined) {
      top.appendChild(el("span", "pv-exec-meta", t("patch_val_exit_code", { code: exec.exit_code })));
    }
    if (typeof exec.duration_ms === "number" && exec.duration_ms >= 0) {
      top.appendChild(el("span", "pv-exec-meta", formatDuration(exec.duration_ms)));
    }
    row.appendChild(top);

    if (exec.command) {
      row.appendChild(el("code", "pv-exec-cmd", String(exec.command)));
    }

    const hasOut = Boolean(exec.stdout && String(exec.stdout).trim());
    const hasErr = Boolean(exec.stderr && String(exec.stderr).trim());
    if (hasOut || hasErr) {
      const details = el("details", "pv-exec-output");
      details.appendChild(el("summary", "pv-exec-output-toggle", t("patch_val_output")));
      if (hasOut) {
        details.appendChild(el("div", "pv-stream-label", t("patch_val_stdout")));
        details.appendChild(el("pre", "pv-stream-pre", String(exec.stdout)));
      }
      if (hasErr) {
        details.appendChild(el("div", "pv-stream-label", t("patch_val_stderr")));
        details.appendChild(el("pre", "pv-stream-pre pv-stream-stderr", String(exec.stderr)));
      }
      row.appendChild(details);
    }

    return row;
  }

  function buildValidationCard(validation) {
    const card = el("div", "patch-validation-card");
    card.setAttribute(WIDGET_ATTR, "validation");
    card.setAttribute("role", "region");
    card.setAttribute("aria-label", t("patch_val_title"));

    const head = el("div", "pa-card-head");
    head.appendChild(el("div", "pa-card-title", t("patch_val_title")));
    const status = String(validation.status || "error");
    const statusBadge = el(
      "span",
      "pa-status-badge pa-tone-" + validationStatusVariant(status),
      enumLabel("patch_val_status", status),
    );
    statusBadge.setAttribute("data-validation-status", status);
    head.appendChild(statusBadge);
    card.appendChild(head);

    if (validation.summary) {
      card.appendChild(el("p", "pv-summary", String(validation.summary)));
    }

    const meta = el("div", "pv-meta-row");
    if (validation.base_sha) {
      const shaChip = el("span", "pa-chip pa-tone-neutral");
      shaChip.appendChild(el("span", "pa-chip-label", t("patch_val_base_sha")));
      shaChip.appendChild(el("code", "pa-chip-code", String(validation.base_sha).slice(0, 12)));
      meta.appendChild(shaChip);
    }
    if (validation.workspace_cleaned) {
      meta.appendChild(buildChip("", t("patch_val_cleaned"), "good"));
    }
    if (meta.childNodes.length) card.appendChild(meta);

    const executions = [];
    if (validation.before_patch) executions.push(validation.before_patch);
    if (validation.after_patch) executions.push(validation.after_patch);
    if (Array.isArray(validation.regressions)) {
      validation.regressions.forEach(function (reg) {
        if (reg) executions.push(reg);
      });
    }

    if (executions.length) {
      const list = el("div", "pv-exec-list");
      executions.forEach(function (exec) {
        list.appendChild(buildExecutionRow(exec));
      });
      card.appendChild(list);
    }

    if (validation.error) {
      card.appendChild(el("p", "pv-error", String(validation.error)));
    }

    return card;
  }

  /* ── 3. Source Truncation Disclosure Pill ───────────────── */

  function formatRange(range) {
    if (!range) return "";
    const start = Number(range.start);
    const end = Number(range.end);
    if (!start) return "";
    return end && end > start ? "L" + start + "-L" + end : "L" + start;
  }

  function buildCoveragePill(truncatedItems) {
    const details = el("details", "source-coverage-pill");
    details.setAttribute(WIDGET_ATTR, "coverage");
    details.setAttribute("aria-label", t("source_cov_label"));

    const summary = el("summary", "source-coverage-summary");
    summary.appendChild(el("span", "source-coverage-dot"));
    summary.appendChild(
      el("span", "source-coverage-text", t("source_cov_pill", { count: truncatedItems.length })),
    );
    details.appendChild(summary);

    const list = el("ul", "source-coverage-list");
    truncatedItems.forEach(function (item) {
      const li = el("li", "source-coverage-item");
      const head = el("div", "source-coverage-item-head");
      head.appendChild(el("code", "source-coverage-path", String(item.path || "")));
      if (typeof item.captured_chars === "number" && typeof item.original_chars === "number") {
        head.appendChild(
          el(
            "span",
            "source-coverage-stats",
            t("source_cov_captured", {
              captured: item.captured_chars,
              total: item.original_chars,
              lines: item.original_lines || 0,
            }),
          ),
        );
      }
      li.appendChild(head);

      const omitted = Array.isArray(item.omitted_ranges) ? item.omitted_ranges : [];
      if (omitted.length) {
        const rangesRow = el("div", "source-coverage-ranges");
        rangesRow.appendChild(el("span", "source-coverage-ranges-label", t("source_cov_omitted")));
        omitted.forEach(function (rng) {
          const text = formatRange(rng);
          if (text) rangesRow.appendChild(el("code", "source-coverage-range-chip", text));
        });
        li.appendChild(rangesRow);
      }
      list.appendChild(li);
    });
    details.appendChild(list);

    return details;
  }

  function disprovalVariant(verdict) {
    switch (String(verdict || "")) {
      case "confirmed":
        return "good";
      case "needs_validation":
        return "warn";
      case "rejected":
        return "danger";
      default:
        return "neutral";
    }
  }

  function buildVerificationCard(disproval, ledger) {
    const card = el("div", "patch-audit-card verification-proof-card");
    card.setAttribute(WIDGET_ATTR, "verification");
    card.setAttribute("role", "region");
    card.setAttribute("aria-label", t("verification_proof_title"));

    const head = el("div", "pa-card-head");
    head.appendChild(el("div", "pa-card-title", t("verification_proof_title")));
    if (disproval && disproval.verdict) {
      const verdict = String(disproval.verdict);
      const badge = el(
        "span",
        "pa-status-badge pa-tone-" + disprovalVariant(verdict),
        enumLabel("disproval_verdict", verdict),
      );
      badge.setAttribute("data-disproval-verdict", verdict);
      head.appendChild(badge);
    }
    card.appendChild(head);

    const chips = el("div", "pa-chip-row");
    if (ledger && typeof ledger === "object") {
      const inspected = Array.isArray(ledger.files_inspected) ? ledger.files_inspected.length : 0;
      const listed = Array.isArray(ledger.files_listed) ? ledger.files_listed.length : 0;
      const ratio = typeof ledger.coverage_ratio === "number" ? ledger.coverage_ratio : 0;
      const pct = Math.round(ratio * 100);
      chips.appendChild(
        buildChip(
          "",
          t("coverage_ledger_ratio", { inspected: inspected, listed: listed, pct: pct }),
          pct >= 80 ? "good" : pct >= 40 ? "warn" : "danger",
        ),
      );
      const blindCount = Array.isArray(ledger.blind_spots) ? ledger.blind_spots.length : 0;
      chips.appendChild(
        buildChip("", t("coverage_ledger_blind_spots", { count: blindCount }), blindCount === 0 ? "good" : "warn"),
      );
      const symCount = Array.isArray(ledger.symbols_queried) ? ledger.symbols_queried.length : 0;
      if (symCount > 0) {
        chips.appendChild(buildChip("", t("coverage_ledger_symbols", { count: symCount }), "neutral"));
      }
    }
    if (chips.childNodes.length) card.appendChild(chips);

    if (disproval && disproval.summary) {
      card.appendChild(el("p", "pv-summary", String(disproval.summary)));
    }

    const notes = [];
    if (disproval && Array.isArray(disproval.contradictions)) {
      disproval.contradictions.slice(0, 3).forEach(function (item) {
        if (item) notes.push(String(item));
      });
    }
    if (disproval && Array.isArray(disproval.unresolved_facts)) {
      disproval.unresolved_facts.slice(0, 3).forEach(function (item) {
        if (item) notes.push(String(item));
      });
    }
    if (notes.length) {
      const list = el("ul", "patch-audit-warnings");
      notes.forEach(function (note) {
        list.appendChild(el("li", "patch-audit-warning-item", note));
      });
      card.appendChild(list);
    }

    return card;
  }

  /* ── Injection & Reconciliation ─────────────────────────── */

  function computeKey(report) {
    const lang = document.documentElement.lang || "";
    const sid = typeof IA.sessionId === "string" ? IA.sessionId : "";
    let payload = "";
    try {
      payload = JSON.stringify({
        a: report.patch_audit || null,
        v: report.patch_validation || null,
        c: report.source_coverage || null,
        d: report.disproval || null,
        l: report.coverage_ledger || null,
      });
    } catch (error) {
      payload = String(Date.now());
    }
    return sid + "|" + lang + "|" + payload;
  }

  function reconcile() {
    const root = reportRoot();
    if (!root || !reportReady(root)) {
      lastRenderKey = "";
      state = { hasScorecard: false, hasValidation: false, hasCoveragePill: false, hasVerificationCard: false };
      return;
    }

    const report = currentReport();
    if (!report) {
      clearWidgets(root);
      lastRenderKey = "";
      state = { hasScorecard: false, hasValidation: false, hasCoveragePill: false, hasVerificationCard: false };
      return;
    }

    const truncated = Array.isArray(report.source_coverage)
      ? report.source_coverage.filter(function (item) {
          return item && item.truncated;
        })
      : [];
    const hasScorecard = Boolean(report.patch_audit && typeof report.patch_audit === "object");
    const hasValidation = Boolean(report.patch_validation && typeof report.patch_validation === "object");
    const hasCoverage = truncated.length > 0;
    const hasVerification = Boolean(
      (report.disproval && typeof report.disproval === "object") ||
        (report.coverage_ledger && typeof report.coverage_ledger === "object"),
    );

    const key = computeKey(report);
    const existingWidgets = root.querySelectorAll("[" + WIDGET_ATTR + "]").length;
    const expectedWidgets =
      (hasScorecard ? 1 : 0) + (hasValidation ? 1 : 0) + (hasCoverage ? 1 : 0) + (hasVerification ? 1 : 0);

    if (key === lastRenderKey && existingWidgets === expectedWidgets) {
      return;
    }

    // Pause observer while mutating #report to prevent re-entrant scheduling
    observer.disconnect();
    try {
      clearWidgets(root);

      const patchNode = root.querySelector("#" + PATCH_ID);
      const evidenceNode = root.querySelector("#" + EVIDENCE_ID);

      if (hasVerification) {
        const verCard = buildVerificationCard(report.disproval || null, report.coverage_ledger || null);
        if (evidenceNode && evidenceNode.parentNode) {
          evidenceNode.parentNode.insertBefore(verCard, evidenceNode);
        } else if (patchNode && patchNode.parentNode) {
          patchNode.parentNode.insertBefore(verCard, patchNode);
        } else {
          root.appendChild(verCard);
        }
      }

      if (hasScorecard) {
        const scorecard = buildScorecard(report.patch_audit);
        if (patchNode && patchNode.parentNode) {
          patchNode.parentNode.insertBefore(scorecard, patchNode);
        } else {
          root.appendChild(scorecard);
        }
      }

      if (hasValidation) {
        const valCard = buildValidationCard(report.patch_validation);
        if (patchNode && patchNode.parentNode) {
          if (patchNode.nextSibling) patchNode.parentNode.insertBefore(valCard, patchNode.nextSibling);
          else patchNode.parentNode.appendChild(valCard);
        } else {
          root.appendChild(valCard);
        }
      }

      if (hasCoverage) {
        const pill = buildCoveragePill(truncated);
        if (evidenceNode) {
          const heading = evidenceNode.querySelector("h3");
          if (heading && heading.nextSibling) {
            evidenceNode.insertBefore(pill, heading.nextSibling);
          } else {
            evidenceNode.appendChild(pill);
          }
        } else {
          const metricsGrid = root.querySelector(".report-metrics-grid");
          if (metricsGrid && metricsGrid.parentNode) {
            if (metricsGrid.nextSibling) metricsGrid.parentNode.insertBefore(pill, metricsGrid.nextSibling);
            else metricsGrid.parentNode.appendChild(pill);
          } else {
            root.appendChild(pill);
          }
        }
      }

      lastRenderKey = key;
      state = {
        hasScorecard: hasScorecard,
        hasValidation: hasValidation,
        hasCoveragePill: hasCoverage,
        hasVerificationCard: hasVerification,
      };
    } finally {
      if (observedReport) observer.observe(observedReport, { childList: true });
    }
  }

  function scheduleReconcile() {
    if (rafId) return;
    rafId = window.requestAnimationFrame(function () {
      rafId = 0;
      reconcile();
    });
  }

  const observer = new MutationObserver(scheduleReconcile);
  const langObserver = new MutationObserver(scheduleReconcile);

  function ensureObserved() {
    const root = reportRoot();
    if (!root) return false;
    if (root !== observedReport) {
      if (observedReport) observer.disconnect();
      observer.observe(root, { childList: true });
      observedReport = root;
      scheduleReconcile();
    }
    return true;
  }

  function boot() {
    ensureObserved();
    if (document.documentElement) {
      langObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
    }
    window.setTimeout(scheduleReconcile, 0);
    window.setTimeout(scheduleReconcile, 300);
  }

  document.addEventListener("DOMContentLoaded", boot);
  if (document.readyState !== "loading") {
    boot();
  }

  IA.PatchAudit = {
    reconcile: reconcile,
    getState: function () {
      return Object.assign({}, state);
    },
  };
})();
