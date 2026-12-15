(() => {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el: byId, apiFetch: requestJson, showToast, emit } = C;
  const pr = () => window.PauseResume || {};

  const state = {
    settings: null,
    filters: null,
    summary: null,
    activeTasks: {},
    prevActiveActions: new Set(),
    pollTimer: null,
    pollInFlight: false,
    syncActionInFlight: null,
    confirmAction: null,
    confirmTimer: null,
    confirmStopAction: null,
    confirmStopTimer: null,
    actionStatuses: {},
    controlsInitialized: false,
    controls: {},
    maintenanceTasks: ["check_links", "mark_ghosted", "cleanup", "backup"],
    suppressMetadataEvent: false,
  };

  async function safeGet(url) {
    try {
      const resp = await fetch(url);
      if (!resp.ok) return null;
      return await resp.json().catch(() => null);
    } catch {
      return null;
    }
  }

  function loadQuota(useRefresh) {
    if (window.PauseResumeQuota && typeof window.PauseResumeQuota.loadQuota === "function") {
      return window.PauseResumeQuota.loadQuota(useRefresh);
    }
    return Promise.resolve();
  }

  function loadNotifications() {
    if (window.PauseResumeNotifications && typeof window.PauseResumeNotifications.loadNotifications === "function") {
      return window.PauseResumeNotifications.loadNotifications();
    }
    return Promise.resolve();
  }

  function updateSummaryKpis(summary) {
    if (window.PauseResumeNotifications && typeof window.PauseResumeNotifications.updateSummaryKpis === "function") {
      window.PauseResumeNotifications.updateSummaryKpis(summary);
    }
  }

  const DEFAULT_BACKEND_TO_TILE_ACTION = {
    initialize: "initialize",
    "init-workspace": "initialize",
    discover: "discover",
    prefilter: "refilter",
    refilter: "refilter",
    "ai-filter": "ai-filter",
    ai_filter: "ai-filter",
    "run-agent": "tailor",
    tailor: "tailor",
    "batch-apply": "batch-apply",
    maintenance: "maintenance",
    "run-pipeline": "run-pipeline",
    "run-whole-pipeline": "run-pipeline",
  };

  let BACKEND_TO_TILE_ACTION = { ...DEFAULT_BACKEND_TO_TILE_ACTION };

  const TILE_TO_BACKEND_ACTION = {
    initialize: "initialize",
    discover: "discover",
    refilter: "prefilter",
    "ai-filter": "ai-filter",
    tailor: "tailor",
    "batch-apply": "batch-apply",
    maintenance: "maintenance",
    "run-pipeline": "run-pipeline",
  };

  const DEFAULT_TASK_CONFLICTS = {
    "run-pipeline": new Set([
      "initialize",
      "discover",
      "refilter",
      "ai-filter",
      "tailor",
      "batch-apply",
      "maintenance",
    ]),
    maintenance: new Set([
      "initialize",
      "discover",
      "refilter",
      "ai-filter",
      "tailor",
      "run-pipeline",
    ]),
    initialize: new Set(["maintenance", "run-pipeline"]),
    discover: new Set(["maintenance", "run-pipeline"]),
    refilter: new Set(["maintenance", "run-pipeline"]),
    "ai-filter": new Set(["maintenance", "run-pipeline"]),
    tailor: new Set(["maintenance", "run-pipeline"]),
    "batch-apply": new Set(["run-pipeline"]),
  };

  function cloneConflictMap(src) {
    const out = {};
    for (const [k, v] of Object.entries(src || {})) {
      out[k] = new Set(v);
    }
    return out;
  }

  let TASK_CONFLICTS = cloneConflictMap(DEFAULT_TASK_CONFLICTS);

  function applyDynamicTaskMetadata(taskPayload) {
    if (!taskPayload || typeof taskPayload !== "object") return;
    if (taskPayload.backend_to_tile_action && typeof taskPayload.backend_to_tile_action === "object") {
      const merged = { ...DEFAULT_BACKEND_TO_TILE_ACTION };
      for (const [rawKey, rawVal] of Object.entries(taskPayload.backend_to_tile_action)) {
        if (rawKey && rawVal) {
          merged[String(rawKey).trim().toLowerCase()] = String(rawVal).trim().toLowerCase();
        }
      }
      BACKEND_TO_TILE_ACTION = merged;
    } else {
      BACKEND_TO_TILE_ACTION = { ...DEFAULT_BACKEND_TO_TILE_ACTION };
    }

    if (taskPayload.task_conflicts && typeof taskPayload.task_conflicts === "object") {
      const next = {};
      for (const [rawKey, rawConflicts] of Object.entries(taskPayload.task_conflicts)) {
        if (!Array.isArray(rawConflicts) && !(rawConflicts instanceof Set)) continue;
        const tileKey = normalizeTileAction(rawKey);
        if (!tileKey) continue;
        const set = new Set();
        for (const item of rawConflicts) {
          const normItem = normalizeTileAction(item);
          if (normItem) set.add(normItem);
        }
        next[tileKey] = set;
      }
      TASK_CONFLICTS = Object.keys(next).length > 0 ? next : cloneConflictMap(DEFAULT_TASK_CONFLICTS);
    } else {
      TASK_CONFLICTS = cloneConflictMap(DEFAULT_TASK_CONFLICTS);
    }
  }

  const AI_TASK_TYPES = new Set([
    "filter",
    "ai-filter",
    "ai_filter",
    "run-agent",
    "tailor",
    "pipeline",
    "run-pipeline",
    "run-whole-pipeline",
    "draft-answers",
    "batch-apply",
    "apply",
  ]);


  function normalizeTileAction(raw) {
    const key = String(raw || "").trim().toLowerCase();
    return BACKEND_TO_TILE_ACTION[key] || key;
  }

  function toBackendAction(tileAction) {
    return TILE_TO_BACKEND_ACTION[tileAction] || tileAction;
  }

  function getDiscoverMaxNewJobs() {
    const raw = state.settings?.pipeline?.discover_max_new_jobs;
    if (raw === undefined || raw === null || raw === "" || Number(raw) <= 0) return null;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : null;
  }

  function getDiscoverMaxRuntimeSec() {
    const raw = state.settings?.pipeline?.discover_max_runtime_sec;
    if (raw === undefined || raw === null || raw === "" || Number(raw) <= 0) return null;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : null;
  }

  function getPrefilterBatchSize() {
    const raw = state.settings?.pipeline?.prefilter_batch_size;
    if (raw === undefined || raw === null || raw === "") return 0;
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 0;
  }

  function getAiFilterMaxJobs() {
    const p = state.settings?.pipeline || {};
    const raw = p.ai_filter_max_jobs;
    if (raw === undefined || raw === null || raw === "") return 20;
    if (String(raw).trim().toLowerCase() === "all") return 0;
    const parsed = Number(raw);
    if (Number.isFinite(parsed) && parsed === 0) return 0;
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 20;
  }

  function getAllowTailorWithoutAiFilter() {
    return Boolean(state.settings?.pipeline?.allow_tailor_without_ai_filter);
  }

  function getTailorBatchSize() {
    const p = state.settings?.pipeline || {};
    const val = p.tailor_batch_size ?? p.max_tailor_per_run ?? p.max_tailor ?? 3;
    if (String(val).trim().toLowerCase() === "all" || Number(val) === 0) return 0;
    const parsed = Number(val);
    return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : 3;
  }

  function getBatchApplyConfig() {
    const s = state.settings || {};
    const limitVal = s.apply?.limit ?? s.pipeline?.batch_apply_limit ?? 5;
    const tabsVal = s.apply?.parallel_tabs ?? s.pipeline?.parallel_tabs ?? 3;
    const limit = Number.isFinite(Number(limitVal)) && Number(limitVal) > 0 ? Math.round(Number(limitVal)) : 5;
    const parallelTabs =
      Number.isFinite(Number(tabsVal)) && Number(tabsVal) > 0 ? Math.round(Number(tabsVal)) : 3;
    return { limit, parallelTabs };
  }

  function getAnswerDraftingEnabled() {
    return Boolean(state.settings?.answer_drafting?.enabled);
  }

  function getMaintenanceTasks() {
    const raw = state.settings?.pipeline?.maintenance_tasks;
    if (Array.isArray(raw) && raw.length) {
      return raw.map((t) => String(t).trim()).filter(Boolean);
    }
    return state.maintenanceTasks.slice();
  }

  function isActionRunning(action) {
    return Boolean(state.activeTasks[action] || state.syncActionInFlight === action);
  }

  function getRunningActionsList() {
    const running = new Set(Object.keys(state.activeTasks));
    if (state.syncActionInFlight) {
      running.add(state.syncActionInFlight);
    }
    return Array.from(running);
  }

  function findConflictingRunningAction(action) {
    const conflicts = TASK_CONFLICTS[action];
    if (!conflicts) return null;
    for (const runningAction of getRunningActionsList()) {
      if (runningAction !== action && conflicts.has(runningAction)) {
        return runningAction;
      }
    }
    return null;
  }

  function clearConfirmState() {
    if (state.confirmTimer !== null) {
      window.clearTimeout(state.confirmTimer);
      state.confirmTimer = null;
    }
    if (state.confirmAction) {
      const tile = document.querySelector(
        `.quick-action-tile[data-action="${state.confirmAction}"]`,
      );
      if (tile) {
        tile.classList.remove("is-confirming");
        const subEl = tile.querySelector(".qa-subtitle");
        if (subEl && tile.dataset.originalSubtitle !== undefined) {
          subEl.textContent = tile.dataset.originalSubtitle;
        }
        delete tile.dataset.originalSubtitle;
      }
      state.confirmAction = null;
    }
  }

  function clearConfirmStopState() {
    if (state.confirmStopTimer !== null) {
      window.clearTimeout(state.confirmStopTimer);
      state.confirmStopTimer = null;
    }
    if (state.confirmStopAction) {
      const tile = document.querySelector(
        `.quick-action-tile[data-action="${state.confirmStopAction}"]`,
      );
      if (tile) {
        tile.classList.remove("is-confirming-stop");
        const subEl = tile.querySelector(".qa-subtitle");
        if (subEl && tile.dataset.originalSubtitle !== undefined) {
          subEl.textContent = tile.dataset.originalSubtitle;
        }
        delete tile.dataset.originalSubtitle;
      }
      state.confirmStopAction = null;
    }
  }

  function armConfirmState(action) {
    clearConfirmState();
    clearConfirmStopState();
    const tile = document.querySelector(`.quick-action-tile[data-action="${action}"]`);
    if (!tile) return;
    state.confirmAction = action;
    const subEl = tile.querySelector(".qa-subtitle");
    if (subEl) {
      tile.dataset.originalSubtitle = subEl.textContent;
      subEl.textContent = "Click again to confirm";
    }
    tile.classList.add("is-confirming");
    state.confirmTimer = window.setTimeout(() => {
      clearConfirmState();
    }, 2000);
  }

  function armConfirmStopState(action) {
    clearConfirmState();
    clearConfirmStopState();
    const tile = document.querySelector(`.quick-action-tile[data-action="${action}"]`);
    if (!tile) return;
    state.confirmStopAction = action;
    const subEl = tile.querySelector(".qa-subtitle");
    if (subEl) {
      tile.dataset.originalSubtitle = subEl.textContent;
      subEl.textContent = "Click again to stop";
    }
    tile.classList.add("is-confirming-stop");
    state.confirmStopTimer = window.setTimeout(() => {
      clearConfirmStopState();
    }, 2000);
  }

  function setTileSubtitle(subEl, text) {
    if (!subEl) return;
    const tile = subEl.closest(".quick-action-tile");
    if (
      tile &&
      (tile.classList.contains("is-confirming") || tile.classList.contains("is-confirming-stop"))
    ) {
      tile.dataset.originalSubtitle = text;
      return;
    }
    subEl.textContent = text;
  }

  function setTileState(tile, isLoading, isBlocked) {
    if (!tile) return;
    const spinner = tile.querySelector(".quick-action-spinner");
    tile.classList.toggle("is-loading", isLoading);
    tile.classList.toggle("is-blocked", isBlocked);
    tile.setAttribute("aria-busy", isLoading ? "true" : "false");
    if (spinner) {
      spinner.classList.toggle("hidden", !isLoading);
    }
  }

  function syncQuickActionLoadingStates() {
    if (state.confirmAction && (isActionRunning(state.confirmAction) || findConflictingRunningAction(state.confirmAction))) {
      clearConfirmState();
    }
    if (state.confirmStopAction && !isActionRunning(state.confirmStopAction)) {
      clearConfirmStopState();
    }
    document.querySelectorAll(".quick-action-tile[data-action]").forEach((tile) => {
      const action = tile.dataset.action;
      const isLoading = isActionRunning(action);
      const isBlocked = Boolean(!isLoading && findConflictingRunningAction(action));
      setTileState(tile, isLoading, isBlocked);
    });
  }

  function formatRelativeTimeAgo(isoTimestamp, nowMs = Date.now()) {
    if (!isoTimestamp) return null;
    const ms = Date.parse(String(isoTimestamp));
    if (!Number.isFinite(ms)) return null;
    const diffSec = Math.max(0, Math.round((nowMs - ms) / 1000));
    if (diffSec < 60) return "just now";
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) {
      return `${mins} ${mins === 1 ? "minute" : "minutes"} ago`;
    }
    const hours = Math.floor(mins / 60);
    if (hours < 24) {
      return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
    }
    const days = Math.floor(hours / 24);
    return `${days} ${days === 1 ? "day" : "days"} ago`;
  }

  function lastRanPhrase(lastRunAt) {
    const ago = formatRelativeTimeAgo(lastRunAt);
    if (!ago) return "Never run";
    return ago === "just now" ? "Last ran just now" : `Last ran ${ago}`;
  }

  function pluralizeNoun(count, singular, plural = `${singular}s`) {
    const n = Number(count) || 0;
    return `${n} ${n === 1 ? singular : plural}`;
  }

  function stripTechnicalTerms(text) {
    return String(text || "")
      .replace(
        /\b(?:AI_FILTER_PASSED|PREFILTER_PASSED|READY_FOR_REVIEW|REJECTED_RULES|REJECTED_LLM|CLOSED_OR_SKIPPED|DISCOVERED|TAILORED)\b/g,
        "eligible",
      )
      .replace(/\bLLM\b/gi, "AI")
      .replace(/\beligible\s+eligible\b/gi, "eligible")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function cleanStaticPhrasing(text) {
    return stripTechnicalTerms(
      String(text || "")
        .replace(/(\d+)\s+([a-zA-Z]+)\(s\)/g, (_, num, word) =>
          pluralizeNoun(Number(num), word),
        )
        .replace(/\s*\(\s*(?:<=|>=|<|>)\s*\d+\s*\)/g, ""),
    );
  }

  function sanitizeActionReason(_action, rawReason) {
    const raw = String(rawReason || "").trim();
    if (!raw) return "";
    if (
      /^No\s+(?:AI_FILTER_PASSED|PREFILTER_PASSED)(?:\s+or\s+PREFILTER_PASSED)?\s+jobs\s+available\s+for\s+tailoring\.?$/i.test(
        raw,
      )
    ) {
      return "No eligible jobs";
    }
    if (/^No\s+PREFILTER_PASSED\s+jobs\s+available\.?\s*Run\s+Pre-Filter\s+first\.?$/i.test(raw)) {
      return "No eligible jobs. Run Keyword Filter first.";
    }
    if (/^No\s+discovered\s+jobs\s+to\s+pre-filter\.?\s*Run\s+Discover\s+first\.?$/i.test(raw)) {
      return "No eligible jobs. Run Find Jobs first.";
    }
    return stripTechnicalTerms(raw);
  }

  function formatQuickActionTooltip(action, st) {
    if (!st || typeof st !== "object") return "";
    const raw = sanitizeActionReason(action, st.reason);
    const hasLastRun = Boolean(st.last_run_at && formatRelativeTimeAgo(st.last_run_at));

    if (!raw) {
      return hasLastRun ? `${lastRanPhrase(st.last_run_at)}.` : "";
    }

    if (raw === "Ran recently and succeeded.") {
      return hasLastRun
        ? `${lastRanPhrase(st.last_run_at)} (succeeded).`
        : "Last run succeeded.";
    }
    if (raw === "Never run yet.") {
      return "Never run.";
    }
    if (/^Last run was \d+d ago/i.test(raw)) {
      return hasLastRun
        ? `${lastRanPhrase(st.last_run_at)} — due for a refresh.`
        : cleanStaticPhrasing(raw);
    }
    if (raw === "Last run did not complete successfully.") {
      if (hasLastRun) {
        return `Last run failed (${formatRelativeTimeAgo(st.last_run_at)}).`;
      }
      return "Last run did not complete successfully.";
    }

    let m = raw.match(/^(\d+)\s+eligible\s+job\(s\)\s+waiting\s*\([^)]*\)\.?$/i);
    if (m) {
      const cnt = Number(m[1]);
      const jobsLabel = `${cnt} eligible ${cnt === 1 ? "job" : "jobs"}`;
      return hasLastRun
        ? `${jobsLabel} waiting. ${lastRanPhrase(st.last_run_at)}.`
        : `${jobsLabel} waiting.`;
    }

    m = raw.match(/^(\d+)\s+eligible\s+job\(s\)\s+waiting;\s*not run yet\.?$/i);
    if (m) {
      const cnt = Number(m[1]);
      const jobsLabel = `${cnt} eligible ${cnt === 1 ? "job" : "jobs"}`;
      return `${jobsLabel} waiting — never run.`;
    }

    m = raw.match(/^Ran recently;\s*(\d+)\s+job\(s\)\s+waiting\s*\([^)]*\)\.?$/i);
    if (m) {
      const cnt = Number(m[1]);
      const jobsLabel = pluralizeNoun(cnt, "job");
      const ran = hasLastRun ? lastRanPhrase(st.last_run_at) : "Completed recently";
      return `${ran}; ${jobsLabel} waiting.`;
    }

    return cleanStaticPhrasing(raw);
  }

  function applyActionStatuses(summary) {
    const rawStatuses = summary?.action_statuses || {};
    state.actionStatuses = rawStatuses;
    document.querySelectorAll(".quick-action-tile[data-action]").forEach((tile) => {
      const action = tile.dataset.action;
      const backendKey = toBackendAction(action);
      const st = rawStatuses[action] || rawStatuses[backendKey] || null;
      tile.classList.remove("qa-status-green", "qa-status-yellow", "qa-status-red");
      if (st && (st.color === "green" || st.color === "yellow" || st.color === "red")) {
        tile.classList.add(`qa-status-${st.color}`);
        const tooltip = formatQuickActionTooltip(action, st);
        if (tooltip) {
          tile.title = tooltip;
        } else {
          tile.removeAttribute("title");
        }
      } else {
        tile.removeAttribute("title");
      }
    });
  }

  const ACTION_LABELS = {
    initialize: "Initialize",
    discover: "Find Jobs",
    refilter: "Keyword Filter",
    "ai-filter": "AI Filter",
    tailor: "Tailor",
    "batch-apply": "Apply",
    maintenance: "Maintenance",
    "run-pipeline": "Run Whole Pipeline",
  };

  function triggerRedTileFeedback(tile, action) {
    if (!tile) return;
    tile.classList.remove("qa-shake");
    void tile.offsetWidth;
    tile.classList.add("qa-shake");
    window.setTimeout(() => {
      tile.classList.remove("qa-shake");
    }, 500);

    const backendKey = toBackendAction(action);
    const st = state.actionStatuses[action] || state.actionStatuses[backendKey] || {};
    const prereqs = Array.isArray(st.prereqs) ? st.prereqs : [];
    for (const rawPrereq of prereqs) {
      const targetAction = normalizeTileAction(rawPrereq);
      const prereqTile = document.querySelector(`.quick-action-tile[data-action="${targetAction}"]`);
      if (prereqTile) {
        prereqTile.classList.remove("qa-prereq-highlight");
        void prereqTile.offsetWidth;
        prereqTile.classList.add("qa-prereq-highlight");
        window.setTimeout(() => {
          prereqTile.classList.remove("qa-prereq-highlight");
        }, 1500);
      }
    }

    const label = ACTION_LABELS[action] || action;
    const reason = sanitizeActionReason(action, st.reason);
    const prereqLabels = prereqs.map((p) => ACTION_LABELS[normalizeTileAction(p)] || p);
    let msg = `${label} is blocked: prerequisite not met.`;
    if (reason) {
      msg = `${label} is blocked: ${reason}`;
    } else if (prereqLabels.length) {
      msg = `${label} is blocked: complete ${prereqLabels.join(", ")} first.`;
    }
    showToast(msg, "error");
  }

  // ---------------------------------------------------------------------------
  // 3b. Inline Quick-Settings Controls
  // ---------------------------------------------------------------------------

  function stopControlEvents(el) {
    if (!el) return;
    ["click", "mousedown", "pointerdown"].forEach((evt) => {
      el.addEventListener(evt, (e) => e.stopPropagation());
    });
    el.addEventListener("keydown", (e) => {
      if (e.key !== "Tab") {
        e.stopPropagation();
      }
    });
  }

  function mountComboControl(cfg) {
    const slot = byId(cfg.slotId);
    if (!slot) return null;
    slot.innerHTML = "";

    const select = document.createElement("select");
    select.className = "qa-select";
    if (cfg.selectId) select.id = cfg.selectId;
    stopControlEvents(select);

    const populateOptions = (presets) => {
      select.innerHTML = "";
      for (const opt of presets || []) {
        const o = document.createElement("option");
        o.value = String(opt.value);
        o.textContent = opt.label;
        select.appendChild(o);
      }
      if (cfg.allowCustom !== false) {
        const customOpt = document.createElement("option");
        customOpt.value = "__custom__";
        customOpt.textContent = "Custom...";
        select.appendChild(customOpt);
      }
    };

    populateOptions(cfg.presets);
    slot.appendChild(select);

    let customWrap = null;
    let customInput = null;
    let lastValue = "";

    if (cfg.allowCustom !== false) {
      customWrap = document.createElement("div");
      customWrap.className = "qa-custom-wrap hidden";
      stopControlEvents(customWrap);

      customInput = document.createElement("input");
      customInput.type = "number";
      customInput.className = "qa-custom-input";
      if (cfg.step !== undefined) customInput.step = String(cfg.step);
      if (cfg.min !== undefined) customInput.min = String(cfg.min);
      if (cfg.max !== undefined) customInput.max = String(cfg.max);
      stopControlEvents(customInput);

      const backBtn = document.createElement("button");
      backBtn.type = "button";
      backBtn.className = "qa-custom-back";
      backBtn.title = "Back to presets";
      backBtn.innerHTML = "&times;";
      stopControlEvents(backBtn);

      customWrap.appendChild(customInput);
      customWrap.appendChild(backBtn);
      slot.appendChild(customWrap);

      backBtn.addEventListener("click", () => {
        customWrap.classList.add("hidden");
        select.classList.remove("hidden");
        setValue(lastValue);
      });

      const commitCustom = () => {
        if (customWrap.classList.contains("hidden")) return;
        const raw = customInput.value.trim();
        if (!raw) {
          customWrap.classList.add("hidden");
          select.classList.remove("hidden");
          setValue(lastValue);
          return;
        }
        const num = cfg.isFloat ? parseFloat(raw) : parseInt(raw, 10);
        if (!Number.isFinite(num)) return;
        if (cfg.min !== undefined && num < cfg.min) return;
        if (cfg.max !== undefined && num > cfg.max) return;
        customWrap.classList.add("hidden");
        select.classList.remove("hidden");
        setValue(num);
        cfg.onChange?.(String(num));
      };

      customInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commitCustom();
        } else if (e.key === "Escape") {
          e.preventDefault();
          customWrap.classList.add("hidden");
          select.classList.remove("hidden");
          setValue(lastValue);
        }
      });

      customInput.addEventListener("change", commitCustom);
    }

    function setValue(val) {
      const strVal = val === null || val === undefined ? "" : String(val);
      lastValue = strVal;
      const existingDynamic = select.querySelector('option[data-dynamic-custom="1"]');
      if (existingDynamic) existingDynamic.remove();

      const hasMatch = Array.from(select.options).some(
        (o) => o.value === strVal && o.value !== "__custom__",
      );
      if (hasMatch) {
        select.value = strVal;
      } else if (cfg.allowCustom !== false && strVal !== "") {
        const dyn = document.createElement("option");
        dyn.value = strVal;
        dyn.textContent = cfg.formatCustom ? cfg.formatCustom(strVal) : strVal;
        dyn.dataset.dynamicCustom = "1";
        const customOpt = select.querySelector('option[value="__custom__"]');
        select.insertBefore(dyn, customOpt || null);
        select.value = strVal;
      } else if (select.options.length) {
        select.selectedIndex = 0;
      }
    }

    select.addEventListener("change", () => {
      if (select.value === "__custom__" && customWrap && customInput) {
        select.classList.add("hidden");
        customWrap.classList.remove("hidden");
        customInput.value = lastValue && lastValue !== "0" ? lastValue : "";
        customInput.focus();
        customInput.select();
        return;
      }
      lastValue = select.value;
      cfg.onChange?.(select.value);
    });

    return {
      select,
      setValue,
      setOptions(newPresets, selectedVal) {
        populateOptions(newPresets);
        setValue(selectedVal);
      },
    };
  }

  async function saveQuickSettings(patch) {
    try {
      let res = null;
      const hasFullOnlySections = Boolean(patch.lifecycle || patch.maintenance);
      const hasQuickSections = Boolean(
        patch.pipeline || patch.apply || patch.answer_drafting || patch.filters,
      );

      if (hasFullOnlySections) {
        const nextSettings = structuredClone(state.settings || {});
        if (patch.pipeline) {
          nextSettings.pipeline = { ...(nextSettings.pipeline || {}), ...patch.pipeline };
        }
        if (patch.apply) {
          nextSettings.apply = { ...(nextSettings.apply || {}), ...patch.apply };
        }
        if (patch.answer_drafting) {
          nextSettings.answer_drafting = {
            ...(nextSettings.answer_drafting || {}),
            ...patch.answer_drafting,
          };
        }
        if (patch.lifecycle) {
          nextSettings.lifecycle = { ...(nextSettings.lifecycle || {}), ...patch.lifecycle };
        }
        if (patch.maintenance) {
          nextSettings.maintenance = {
            ...(nextSettings.maintenance || {}),
            ...patch.maintenance,
          };
        }
        res = await requestJson("/api/settings", {
          method: "PUT",
          body: JSON.stringify(nextSettings),
        });
      }

      if (hasQuickSections) {
        const quickPatch = {};
        if (patch.pipeline) quickPatch.pipeline = patch.pipeline;
        if (patch.apply) quickPatch.apply = patch.apply;
        if (patch.answer_drafting) quickPatch.answer_drafting = patch.answer_drafting;
        if (patch.filters) quickPatch.filters = patch.filters;

        const resp = await fetch("/api/ops/quick-settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(quickPatch),
        });
        if (resp.ok) {
          res = await resp.json().catch(() => null);
        } else if (resp.status === 404 || resp.status === 405 || resp.status === 501) {
          // Fallback to PUT /api/settings and/or PUT /api/filters
          if (quickPatch.pipeline || quickPatch.apply || quickPatch.answer_drafting) {
            const nextSettings = structuredClone(state.settings || {});
            if (quickPatch.pipeline) {
              nextSettings.pipeline = { ...(nextSettings.pipeline || {}), ...quickPatch.pipeline };
            }
            if (quickPatch.apply) {
              nextSettings.apply = { ...(nextSettings.apply || {}), ...quickPatch.apply };
            }
            if (quickPatch.answer_drafting) {
              nextSettings.answer_drafting = {
                ...(nextSettings.answer_drafting || {}),
                ...quickPatch.answer_drafting,
              };
            }
            res = await requestJson("/api/settings", {
              method: "PUT",
              body: JSON.stringify(nextSettings),
            });
          }
          if (quickPatch.filters) {
            const nextFilters = structuredClone(state.filters || {});
            if (quickPatch.filters.active_profile) {
              nextFilters.active_profile = quickPatch.filters.active_profile;
            }
            const activeProf = nextFilters.active_profile || "default";
            nextFilters.profiles = nextFilters.profiles || {};
            nextFilters.profiles[activeProf] = nextFilters.profiles[activeProf] || {};
            if (quickPatch.filters.min_resume_match_score !== undefined) {
              nextFilters.profiles[activeProf].min_resume_match_score =
                quickPatch.filters.min_resume_match_score;
            }
            if (quickPatch.filters.min_llm_fit_score !== undefined) {
              nextFilters.profiles[activeProf].min_llm_fit_score =
                quickPatch.filters.min_llm_fit_score;
            }
            await requestJson("/api/filters", {
              method: "PUT",
              body: JSON.stringify(nextFilters),
            });
          }
        } else {
          const errData = await resp.json().catch(() => ({}));
          throw new Error(errData.detail || errData.message || `HTTP ${resp.status}`);
        }
      }

      if (res?.settings) state.settings = res.settings;
      if (res?.filters) state.filters = res.filters;
      if (res?.summary) state.summary = res.summary;

      showToast("Settings saved to settings.yaml and applied to dashboard actions.", "success");
      state.suppressMetadataEvent = true;
      try {
        window.dispatchEvent(new CustomEvent("pr:settings-saved", { detail: { source: "quick-actions" } }));
      } finally {
        state.suppressMetadataEvent = false;
      }
      await refreshQuickActionMetadata();
    } catch (err) {
      showToast(`Failed to save setting: ${err.message}`, "error");
    }
  }

  function updateMaintenanceButtonLabel() {
    const btn = byId("qa-ctl-maint-btn");
    if (!btn) return;
    const count = state.maintenanceTasks.length;
    const label = count === 5 ? "All 5" : count === 0 ? "None" : `${count} selected`;
    btn.textContent = `${label} \u25BE`;
  }

  function initQuickControls() {
    if (state.controlsInitialized) return;
    state.controlsInitialized = true;

    state.controls.discoverMaxNew = mountComboControl({
      slotId: "qa-slot-discover-max-new",
      selectId: "qa-ctl-discover-max-new",
      min: 1,
      presets: [
        { value: "", label: "Unlimited" },
        { value: "25", label: "25" },
        { value: "50", label: "50" },
        { value: "100", label: "100" },
      ],
      onChange: (val) => {
        const parsed = val === "" || Number(val) <= 0 ? null : Number(val);
        saveQuickSettings({ pipeline: { discover_max_new_jobs: parsed } });
      },
    });

    state.controls.discoverRuntime = mountComboControl({
      slotId: "qa-slot-discover-runtime",
      selectId: "qa-ctl-discover-runtime",
      min: 1,
      formatCustom: (v) => `${v}s`,
      presets: [
        { value: "", label: "Unlimited" },
        { value: "60", label: "60s" },
        { value: "180", label: "180s" },
        { value: "300", label: "300s" },
        { value: "600", label: "600s" },
      ],
      onChange: (val) => {
        const parsed = val === "" || Number(val) <= 0 ? null : Number(val);
        saveQuickSettings({ pipeline: { discover_max_runtime_sec: parsed } });
      },
    });

    state.controls.discoverCacheTtl = mountComboControl({
      slotId: "qa-slot-discover-cache-ttl",
      selectId: "qa-ctl-discover-cache-ttl",
      min: 0,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "7", label: "7d" },
        { value: "14", label: "14d" },
        { value: "30", label: "30d" },
        { value: "60", label: "60d" },
      ],
      onChange: (val) => {
        const parsed = Math.max(0, Number(val) || 0);
        saveQuickSettings({ pipeline: { ingested_cache_ttl_days: parsed } });
      },
    });

    state.controls.discoverStaleDays = mountComboControl({
      slotId: "qa-slot-discover-stale-days",
      selectId: "qa-ctl-discover-stale-days",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "1", label: "1d" },
        { value: "3", label: "3d" },
        { value: "7", label: "7d" },
        { value: "14", label: "14d" },
      ],
      onChange: (val) => {
        const parsed = Math.max(1, Number(val) || 3);
        saveQuickSettings({ pipeline: { status_stale_days: parsed } });
      },
    });

    state.controls.prefilterBatch = mountComboControl({
      slotId: "qa-slot-prefilter-batch",
      selectId: "qa-ctl-prefilter-batch",
      min: 0,
      presets: [
        { value: "0", label: "All" },
        { value: "25", label: "25" },
        { value: "50", label: "50" },
        { value: "100", label: "100" },
      ],
      onChange: (val) => {
        const parsed = Number(val) <= 0 ? 0 : Number(val);
        saveQuickSettings({ pipeline: { prefilter_batch_size: parsed } });
      },
    });

    const onProfileChange = (val) => {
      if (!val) return;
      saveQuickSettings({ filters: { active_profile: val } });
    };

    state.controls.prefilterProfile = mountComboControl({
      slotId: "qa-slot-prefilter-profile",
      selectId: "qa-ctl-prefilter-profile",
      allowCustom: false,
      presets: [{ value: "default", label: "default" }],
      onChange: onProfileChange,
    });

    state.controls.prefilterScore = mountComboControl({
      slotId: "qa-slot-prefilter-score",
      selectId: "qa-ctl-prefilter-score",
      min: 1,
      max: 10,
      presets: [
        { value: "1", label: "1" },
        { value: "3", label: "3" },
        { value: "5", label: "5" },
        { value: "7", label: "7" },
        { value: "9", label: "9" },
      ],
      onChange: (val) => {
        saveQuickSettings({ filters: { min_resume_match_score: Number(val) } });
      },
    });

    state.controls.aifilterBatch = mountComboControl({
      slotId: "qa-slot-aifilter-batch",
      selectId: "qa-ctl-aifilter-batch",
      min: 0,
      presets: [
        { value: "5", label: "5" },
        { value: "10", label: "10" },
        { value: "20", label: "20" },
        { value: "0", label: "All" },
      ],
      onChange: (val) => {
        const parsed = Number(val) <= 0 ? 0 : Number(val);
        saveQuickSettings({ pipeline: { ai_filter_max_jobs: parsed } });
      },
    });

    state.controls.aifilterFitBatch = mountComboControl({
      slotId: "qa-slot-aifilter-fit-batch",
      selectId: "qa-ctl-aifilter-fit-batch",
      min: 1,
      presets: [
        { value: "5", label: "5" },
        { value: "10", label: "10" },
        { value: "20", label: "20" },
        { value: "30", label: "30" },
      ],
      onChange: (val) => {
        const parsed = Math.max(1, Number(val) || 10);
        saveQuickSettings({ pipeline: { fit_batch_size: parsed } });
      },
    });

    state.controls.aifilterProfile = mountComboControl({
      slotId: "qa-slot-aifilter-profile",
      selectId: "qa-ctl-aifilter-profile",
      allowCustom: false,
      presets: [{ value: "default", label: "default" }],
      onChange: onProfileChange,
    });

    state.controls.aifilterScore = mountComboControl({
      slotId: "qa-slot-aifilter-score",
      selectId: "qa-ctl-aifilter-score",
      min: 1,
      max: 10,
      presets: [
        { value: "5", label: "5" },
        { value: "6", label: "6" },
        { value: "7", label: "7" },
        { value: "8", label: "8" },
        { value: "9", label: "9" },
      ],
      onChange: (val) => {
        saveQuickSettings({ filters: { min_llm_fit_score: Number(val) } });
      },
    });

    state.controls.tailorBatch = mountComboControl({
      slotId: "qa-slot-tailor-batch",
      selectId: "qa-ctl-tailor-batch",
      min: 0,
      presets: [
        { value: "3", label: "3" },
        { value: "5", label: "5" },
        { value: "10", label: "10" },
        { value: "20", label: "20" },
        { value: "0", label: "All" },
      ],
      onChange: (val) => {
        const parsed = Number(val) <= 0 ? 0 : Number(val);
        const patch = { max_tailor_per_run: parsed };
        if (parsed > 0) {
          patch.tailor_batch_size = parsed;
        }
        saveQuickSettings({ pipeline: patch });
      },
    });

    state.controls.tailorInnerBatch = mountComboControl({
      slotId: "qa-slot-tailor-inner-batch",
      selectId: "qa-ctl-tailor-inner-batch",
      min: 1,
      presets: [
        { value: "1", label: "1" },
        { value: "3", label: "3" },
        { value: "5", label: "5" },
        { value: "10", label: "10" },
      ],
      onChange: (val) => {
        const parsed = Math.max(1, Number(val) || 3);
        saveQuickSettings({ pipeline: { tailor_batch_size: parsed } });
      },
    });

    state.controls.tailorIncludeUnfiltered = mountComboControl({
      slotId: "qa-slot-tailor-include-unfiltered",
      selectId: "qa-ctl-tailor-include-unfiltered",
      allowCustom: false,
      presets: [
        { value: "false", label: "Off" },
        { value: "true", label: "On" },
      ],
      onChange: (val) => {
        saveQuickSettings({ pipeline: { allow_tailor_without_ai_filter: val === "true" } });
      },
    });

    state.controls.tailorStaleCheck = mountComboControl({
      slotId: "qa-slot-tailor-stale-check",
      selectId: "qa-ctl-tailor-stale-check",
      allowCustom: false,
      presets: [
        { value: "true", label: "On" },
        { value: "false", label: "Off" },
      ],
      onChange: (val) => {
        saveQuickSettings({ pipeline: { run_stale_check_before_tailor: val === "true" } });
      },
    });

    state.controls.tailorMultiPage = mountComboControl({
      slotId: "qa-slot-tailor-multi-page",
      selectId: "qa-ctl-tailor-multi-page",
      allowCustom: false,
      presets: [
        { value: "false", label: "Off" },
        { value: "true", label: "On" },
      ],
      onChange: (val) => {
        const enabled = val === "true";
        const patch = { allow_multi_page_resume: enabled };
        if (enabled && (!state.settings?.pipeline?.max_resume_pages || state.settings.pipeline.max_resume_pages < 2)) {
          patch.max_resume_pages = 2;
        }
        saveQuickSettings({ pipeline: patch });
      },
    });

    state.controls.tailorMaxPages = mountComboControl({
      slotId: "qa-slot-tailor-max-pages",
      selectId: "qa-ctl-tailor-max-pages",
      allowCustom: false,
      presets: [
        { value: "2", label: "2" },
        { value: "3", label: "3" },
        { value: "4", label: "4" },
        { value: "5", label: "5" },
      ],
      onChange: (val) => {
        const parsed = Math.min(5, Math.max(2, Number(val) || 2));
        saveQuickSettings({ pipeline: { max_resume_pages: parsed } });
      },
    });

    state.controls.applyBatch = mountComboControl({
      slotId: "qa-slot-apply-batch",
      selectId: "qa-ctl-apply-batch",
      min: 1,
      presets: [
        { value: "3", label: "3" },
        { value: "5", label: "5" },
        { value: "10", label: "10" },
        { value: "20", label: "20" },
      ],
      onChange: (val) => {
        saveQuickSettings({ apply: { limit: Number(val) } });
      },
    });

    state.controls.applyTabs = mountComboControl({
      slotId: "qa-slot-apply-tabs",
      selectId: "qa-ctl-apply-tabs",
      min: 1,
      max: 20,
      presets: [
        { value: "1", label: "1" },
        { value: "2", label: "2" },
        { value: "3", label: "3" },
        { value: "5", label: "5" },
        { value: "10", label: "10" },
      ],
      onChange: (val) => {
        const parsed = Math.min(20, Math.max(1, Number(val) || 3));
        saveQuickSettings({ apply: { parallel_tabs: parsed } });
      },
    });

    state.controls.applyRunDrafting = mountComboControl({
      slotId: "qa-slot-apply-run-drafting",
      selectId: "qa-ctl-apply-run-drafting",
      allowCustom: false,
      presets: [
        { value: "true", label: "On" },
        { value: "false", label: "Off" },
      ],
      onChange: (val) => {
        saveQuickSettings({ pipeline: { run_answer_drafting: val === "true" } });
      },
    });

    state.controls.applyDraft = mountComboControl({
      slotId: "qa-slot-apply-draft",
      selectId: "qa-ctl-apply-draft",
      allowCustom: false,
      presets: [
        { value: "true", label: "On" },
        { value: "false", label: "Off" },
      ],
      onChange: (val) => {
        const enabled = val === "true";
        saveQuickSettings({ answer_drafting: { enabled, auto_draft_on_apply: enabled } });
      },
    });

    state.controls.applyForbidEmdash = mountComboControl({
      slotId: "qa-slot-apply-forbid-emdash",
      selectId: "qa-ctl-apply-forbid-emdash",
      allowCustom: false,
      presets: [
        { value: "true", label: "On" },
        { value: "false", label: "Off" },
      ],
      onChange: (val) => {
        saveQuickSettings({ answer_drafting: { forbid_em_dashes: val === "true" } });
      },
    });

    state.controls.applyMaxWords = mountComboControl({
      slotId: "qa-slot-apply-max-words",
      selectId: "qa-ctl-apply-max-words",
      min: 1,
      presets: [
        { value: "80", label: "80" },
        { value: "120", label: "120" },
        { value: "150", label: "150" },
        { value: "200", label: "200" },
      ],
      onChange: (val) => {
        const parsed = Math.max(1, Number(val) || 120);
        saveQuickSettings({ answer_drafting: { max_words_default: parsed } });
      },
    });

    state.controls.applySimThresh = mountComboControl({
      slotId: "qa-slot-apply-sim-thresh",
      selectId: "qa-ctl-apply-sim-thresh",
      isFloat: true,
      min: 0.05,
      max: 1,
      step: 0.01,
      presets: [
        { value: "0.75", label: "0.75" },
        { value: "0.85", label: "0.85" },
        { value: "0.88", label: "0.88" },
        { value: "0.92", label: "0.92" },
        { value: "0.95", label: "0.95" },
      ],
      onChange: (val) => {
        const parsed = Math.min(1, Math.max(0.01, Number(val) || 0.88));
        saveQuickSettings({ answer_drafting: { similarity_reuse_threshold: parsed } });
      },
    });

    state.controls.maintStaleReview = mountComboControl({
      slotId: "qa-slot-maint-stale-review",
      selectId: "qa-ctl-maint-stale-review",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "3", label: "3d" },
        { value: "7", label: "7d" },
        { value: "14", label: "14d" },
        { value: "30", label: "30d" },
      ],
      onChange: (val) => {
        saveQuickSettings({ lifecycle: { stale_review_days: Math.max(1, Number(val) || 7) } });
      },
    });

    state.controls.maintFollowupDays = mountComboControl({
      slotId: "qa-slot-maint-followup-days",
      selectId: "qa-ctl-maint-followup-days",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "5", label: "5d" },
        { value: "7", label: "7d" },
        { value: "10", label: "10d" },
        { value: "14", label: "14d" },
        { value: "21", label: "21d" },
      ],
      onChange: (val) => {
        saveQuickSettings({ lifecycle: { followup_after_days: Math.max(1, Number(val) || 10) } });
      },
    });

    state.controls.maintGhostedDays = mountComboControl({
      slotId: "qa-slot-maint-ghosted-days",
      selectId: "qa-ctl-maint-ghosted-days",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "14", label: "14d" },
        { value: "21", label: "21d" },
        { value: "30", label: "30d" },
        { value: "45", label: "45d" },
        { value: "60", label: "60d" },
      ],
      onChange: (val) => {
        saveQuickSettings({ lifecycle: { ghosted_after_days: Math.max(1, Number(val) || 30) } });
      },
    });

    state.controls.maintBackupKeep = mountComboControl({
      slotId: "qa-slot-maint-backup-keep",
      selectId: "qa-ctl-maint-backup-keep",
      min: 1,
      presets: [
        { value: "7", label: "7" },
        { value: "14", label: "14" },
        { value: "30", label: "30" },
        { value: "60", label: "60" },
      ],
      onChange: (val) => {
        saveQuickSettings({ maintenance: { backup_keep_count: Math.max(1, Number(val) || 14) } });
      },
    });

    state.controls.maintScreenshotDays = mountComboControl({
      slotId: "qa-slot-maint-screenshot-days",
      selectId: "qa-ctl-maint-screenshot-days",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "7", label: "7d" },
        { value: "14", label: "14d" },
        { value: "30", label: "30d" },
        { value: "60", label: "60d" },
      ],
      onChange: (val) => {
        saveQuickSettings({
          maintenance: { screenshot_retention_days: Math.max(1, Number(val) || 30) },
        });
      },
    });

    state.controls.maintDigestDays = mountComboControl({
      slotId: "qa-slot-maint-digest-days",
      selectId: "qa-ctl-maint-digest-days",
      min: 1,
      formatCustom: (v) => `${v}d`,
      presets: [
        { value: "", label: "Disabled" },
        { value: "14", label: "14d" },
        { value: "30", label: "30d" },
        { value: "60", label: "60d" },
        { value: "90", label: "90d" },
      ],
      onChange: (val) => {
        const parsed = val === "" || Number(val) <= 0 ? null : Math.round(Number(val));
        saveQuickSettings({ maintenance: { digest_retention_days: parsed } });
      },
    });

    // Maintenance multi-select popover
    const maintBtn = byId("qa-ctl-maint-btn");
    const maintPop = byId("qa-ctl-maint-popover");
    if (maintBtn && maintPop) {
      stopControlEvents(maintBtn);
      stopControlEvents(maintPop);

      maintBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const willOpen = maintPop.classList.contains("hidden");
        maintPop.classList.toggle("hidden", !willOpen);
        maintBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      });

      maintPop.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
        stopControlEvents(cb);
        cb.addEventListener("change", () => {
          const checked = Array.from(
            maintPop.querySelectorAll('input[type="checkbox"]:checked'),
          ).map((el) => el.value);
          state.maintenanceTasks = checked;
          updateMaintenanceButtonLabel();
          saveQuickSettings({ pipeline: { maintenance_tasks: checked } });
        });
      });

      document.addEventListener("click", (e) => {
        if (maintPop.classList.contains("hidden")) return;
        if (maintBtn.contains(e.target) || maintPop.contains(e.target)) return;
        maintPop.classList.add("hidden");
        maintBtn.setAttribute("aria-expanded", "false");
      });
    }
  }

  function syncQuickControlsFromState() {
    initQuickControls();
    const f = state.filters || {};
    const profilesObj = f.profiles || {};
    const profileNames = Object.keys(profilesObj);
    const activeProfile = f.active_profile || profileNames[0] || "default";
    const profilePresets = (profileNames.length ? profileNames : [activeProfile]).map((name) => ({
      value: name,
      label: name,
    }));
    const activeCfg = profilesObj[activeProfile] || {};

    const p = state.settings?.pipeline || {};
    const ad = state.settings?.answer_drafting || {};
    const life = state.settings?.lifecycle || {};
    const maint = state.settings?.maintenance || {};

    state.controls.discoverMaxNew?.setValue(getDiscoverMaxNewJobs() ?? "");
    state.controls.discoverRuntime?.setValue(getDiscoverMaxRuntimeSec() ?? "");
    state.controls.discoverCacheTtl?.setValue(p.ingested_cache_ttl_days ?? 14);
    state.controls.discoverStaleDays?.setValue(p.status_stale_days ?? 3);
    state.controls.prefilterBatch?.setValue(getPrefilterBatchSize());
    state.controls.prefilterProfile?.setOptions(profilePresets, activeProfile);
    if (typeof activeCfg.min_resume_match_score === "number") {
      state.controls.prefilterScore?.setValue(activeCfg.min_resume_match_score);
    }

    state.controls.aifilterBatch?.setValue(getAiFilterMaxJobs());
    state.controls.aifilterFitBatch?.setValue(p.fit_batch_size ?? 10);
    state.controls.aifilterProfile?.setOptions(profilePresets, activeProfile);
    if (typeof activeCfg.min_llm_fit_score === "number") {
      state.controls.aifilterScore?.setValue(activeCfg.min_llm_fit_score);
    }

    const tailorMaxVal =
      p.max_tailor_per_run !== undefined && p.max_tailor_per_run !== null
        ? Number(p.max_tailor_per_run)
        : getTailorBatchSize();
    state.controls.tailorBatch?.setValue(
      Number.isFinite(tailorMaxVal) && tailorMaxVal >= 0 ? Math.round(tailorMaxVal) : 3,
    );
    state.controls.tailorInnerBatch?.setValue(p.tailor_batch_size ?? 3);
    state.controls.tailorIncludeUnfiltered?.setValue(
      p.allow_tailor_without_ai_filter ? "true" : "false",
    );
    state.controls.tailorStaleCheck?.setValue(
      p.run_stale_check_before_tailor === false ? "false" : "true",
    );
    const multiPageOn = Boolean(p.allow_multi_page_resume);
    state.controls.tailorMultiPage?.setValue(multiPageOn ? "true" : "false");
    state.controls.tailorMaxPages?.setValue(Math.min(5, Math.max(2, Number(p.max_resume_pages ?? 2))));
    const maxPagesRow = byId("qa-row-tailor-max-pages");
    if (maxPagesRow) {
      maxPagesRow.classList.toggle("hidden", !multiPageOn);
    }
    if (state.controls.tailorMaxPages?.select) {
      state.controls.tailorMaxPages.select.disabled = !multiPageOn;
    }

    const { limit, parallelTabs } = getBatchApplyConfig();
    state.controls.applyBatch?.setValue(limit);
    state.controls.applyTabs?.setValue(parallelTabs);
    state.controls.applyRunDrafting?.setValue(
      p.run_answer_drafting === false ? "false" : "true",
    );
    state.controls.applyDraft?.setValue(getAnswerDraftingEnabled() ? "true" : "false");
    state.controls.applyForbidEmdash?.setValue(ad.forbid_em_dashes === false ? "false" : "true");
    state.controls.applyMaxWords?.setValue(ad.max_words_default ?? 120);
    state.controls.applySimThresh?.setValue(ad.similarity_reuse_threshold ?? 0.88);

    state.controls.maintStaleReview?.setValue(life.stale_review_days ?? 7);
    state.controls.maintFollowupDays?.setValue(life.followup_after_days ?? 10);
    state.controls.maintGhostedDays?.setValue(life.ghosted_after_days ?? 30);
    state.controls.maintBackupKeep?.setValue(maint.backup_keep_count ?? 14);
    state.controls.maintScreenshotDays?.setValue(maint.screenshot_retention_days ?? 30);
    state.controls.maintDigestDays?.setValue(maint.digest_retention_days ?? "");

    state.maintenanceTasks = getMaintenanceTasks();
    const maintPop = byId("qa-ctl-maint-popover");
    if (maintPop) {
      const selectedSet = new Set(state.maintenanceTasks);
      maintPop.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
        cb.checked = selectedSet.has(cb.value);
      });
    }
    updateMaintenanceButtonLabel();
  }

  async function refreshQuickActionMetadata() {
    const [settingsRes, filtersRes, summaryRes, sourcesRes] = await Promise.allSettled([
      safeGet("/api/settings"),
      safeGet("/api/filters"),
      safeGet("/api/summary"),
      safeGet("/api/sources"),
    ]);

    if (settingsRes.status === "fulfilled" && settingsRes.value?.settings) {
      state.settings = settingsRes.value.settings;
    } else if (settingsRes.status === "fulfilled" && settingsRes.value) {
      state.settings = settingsRes.value;
    }

    if (filtersRes.status === "fulfilled" && filtersRes.value) {
      state.filters = filtersRes.value;
    }

    if (summaryRes.status === "fulfilled" && summaryRes.value) {
      state.summary = summaryRes.value;
    }

    updateSummaryKpis(state.summary);
    applyActionStatuses(state.summary);
    syncQuickControlsFromState();

    const sc = state.summary?.status_counts || {};
    const ec = state.summary?.eligible_counts || {};

    // 1. Initialize
    const initSub = byId("qa-initialize-sub");
    const initElig = byId("qa-initialize-eligible");
    if (initSub) setTileSubtitle(initSub, "Bootstrap workspace");
    if (initElig) {
      const st = state.actionStatuses.initialize;
      initElig.textContent = st?.reason || "Ready";
    }

    // 2. Find Jobs subtitle & eligible count
    const discoverSub = byId("qa-discover-sub");
    const discoverElig = byId("qa-discover-eligible");
    const src = sourcesRes.status === "fulfilled" ? sourcesRes.value : null;
    const boardCount = Array.isArray(src?.ats_boards)
      ? src.ats_boards.length
      : state.summary?.board_counts?.active;
    if (discoverSub) {
      setTileSubtitle(
        discoverSub,
        typeof boardCount === "number" ? `All sources (${boardCount} boards)` : "All sources",
      );
    }
    if (discoverElig) {
      const activeBoards = state.summary?.board_counts?.active ?? boardCount ?? 0;
      discoverElig.textContent = `${activeBoards} active boards`;
    }

    // 3. Pre-Filter subtitle & eligible count
    const refilterSub = byId("qa-refilter-sub");
    const refilterElig = byId("qa-refilter-eligible");
    if (refilterSub) {
      const f = state.filters;
      const profileName = f?.active_profile || "default";
      const profileCfg = f?.profiles?.[profileName] || {};
      const minScore = profileCfg.min_resume_match_score;
      setTileSubtitle(
        refilterSub,
        typeof minScore === "number"
          ? `${profileName} \u00B7 \u2265 ${minScore}`
          : `Profile: ${profileName}`,
      );
    }
    if (refilterElig) {
      const prefilterCount = ec.prefilter ?? ec.refilter ?? sc.DISCOVERED ?? 0;
      refilterElig.textContent = `${prefilterCount} eligible`;
    }

    // 4. Filter (AI Fit Assessment) subtitle & eligible count
    const aiFilterSub = byId("qa-ai-filter-sub");
    const aiFilterElig = byId("qa-ai-filter-eligible");
    if (aiFilterSub) {
      const aiMax = getAiFilterMaxJobs();
      setTileSubtitle(aiFilterSub, aiMax === 0 ? "Batch: All" : `Batch: ${aiMax}`);
    }
    if (aiFilterElig) {
      const aiFilterCount = ec.ai_filter ?? sc.PREFILTER_PASSED ?? 0;
      aiFilterElig.textContent = `${aiFilterCount} eligible`;
    }

    // 5. Tailor subtitle & eligible count
    const tailorSub = byId("qa-tailor-sub");
    const tailorElig = byId("qa-tailor-eligible");
    if (tailorSub) {
      const tailorMax = getTailorBatchSize();
      setTileSubtitle(tailorSub, tailorMax === 0 ? "Batch: All" : `Batch: ${tailorMax}`);
    }
    if (tailorElig) {
      const allowOverride = getAllowTailorWithoutAiFilter();
      const tailorFallback = allowOverride
        ? Number(sc.AI_FILTER_PASSED ?? 0) + Number(sc.PREFILTER_PASSED ?? 0)
        : Number(sc.AI_FILTER_PASSED ?? 0);
      const tailorCount = allowOverride
        ? (ec.tailor_with_override ?? tailorFallback)
        : (ec.tailor ?? tailorFallback);
      tailorElig.textContent = `${tailorCount} eligible`;
    }

    // 6. Apply subtitle & eligible count
    const applySub = byId("qa-batch-apply-sub");
    const applyElig = byId("qa-batch-apply-eligible");
    if (applySub) {
      const { limit, parallelTabs } = getBatchApplyConfig();
      setTileSubtitle(applySub, `Limit: ${limit} \u00B7 ${parallelTabs} tabs`);
    }
    if (applyElig) {
      const applyFallback = Number(sc.TAILORED ?? 0) + Number(sc.READY_FOR_REVIEW ?? 0);
      const applyCount = ec.batch_apply ?? applyFallback;
      applyElig.textContent = `${applyCount} eligible`;
    }

    // 7. Maintenance subtitle & eligible count
    const maintSub = byId("qa-maintenance-sub");
    const maintElig = byId("qa-maintenance-eligible");
    if (maintSub) {
      const ghosted = state.settings?.lifecycle?.ghosted_after_days ?? 30;
      const keep = state.settings?.maintenance?.digest_retention_days ?? 60;
      setTileSubtitle(maintSub, `Ghosted: ${ghosted}d \u00B7 Keep: ${keep ?? "all"}d`);
    }
    if (maintElig) {
      const totalTracked = Object.values(sc).reduce((acc, v) => acc + (Number(v) || 0), 0);
      const maintCount = ec.maintenance ?? state.summary?.total_jobs ?? totalTracked;
      maintElig.textContent = `${maintCount} tracked`;
    }

    // 8. Run Whole Pipeline
    const pipeSub = byId("qa-run-pipeline-sub");
    const pipeElig = byId("qa-run-pipeline-eligible");
    if (pipeSub) setTileSubtitle(pipeSub, "All pipeline steps");
    if (pipeElig) pipeElig.textContent = "Uses current settings";
  }

  function stopTaskPolling() {
    if (state.pollTimer !== null) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function scheduleTaskPoll() {
    stopTaskPolling();
    state.pollTimer = window.setTimeout(() => {
      pollCurrentTask();
    }, 1500);
  }

  async function onBackgroundTaskFinished(finishedType) {
    await Promise.allSettled([
      pr().loadSummary?.(),
      pr().loadJobs?.(),
      loadNotifications(),
      refreshQuickActionMetadata(),
    ]);

    if (finishedType && AI_TASK_TYPES.has(finishedType)) {
      window.dispatchEvent(new CustomEvent("pr:ai-task-done", { detail: { task: finishedType } }));
      await loadQuota(true);
    }
    window.dispatchEvent(new CustomEvent("pr:task-done", { detail: { task: finishedType } }));
  }

  async function pollCurrentTask() {
    if (state.pollInFlight) return;
    state.pollInFlight = true;
    try {
      const task = await safeGet("/api/ops/tasks/current");
      applyDynamicTaskMetadata(task);
      const nextActive = {};

      if (task?.active_tasks && typeof task.active_tasks === "object") {
        for (const [rawKey, info] of Object.entries(task.active_tasks)) {
          if (info && (info.running === undefined || info.running || info.status === "running")) {
            const tileAction = normalizeTileAction(info.action || info.name || rawKey);
            nextActive[tileAction] = info;
          }
        }
      } else if (task?.running || task?.status === "running") {
        const rawType = String(task?.name || task?.task_type || "").toLowerCase();
        const tileAction = normalizeTileAction(rawType);
        if (tileAction) {
          nextActive[tileAction] = task;
        }
      }

      const prevSet = state.prevActiveActions;
      const currSet = new Set(Object.keys(nextActive));
      const finishedActions = [];
      for (const prevAct of prevSet) {
        if (!currSet.has(prevAct)) {
          finishedActions.push(prevAct);
        }
      }

      state.activeTasks = nextActive;
      state.prevActiveActions = currSet;
      syncQuickActionLoadingStates();

      if (currSet.size > 0) {
        scheduleTaskPoll();
      } else {
        stopTaskPolling();
      }

      for (const fin of finishedActions) {
        await onBackgroundTaskFinished(fin);
      }
    } finally {
      state.pollInFlight = false;
    }
  }

  async function cancelRunningAction(action) {
    const backendAction = toBackendAction(action);
    try {
      const res = await requestJson(`/api/ops/tasks/${encodeURIComponent(backendAction)}/cancel`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      showToast(res?.message || `Stopping ${action}...`, "info");
      await pollCurrentTask();
    } catch (err) {
      showToast(`Failed to stop ${action}: ${err.message}`, "error");
    }
  }

  async function runQuickAction(action) {
    const conflict = findConflictingRunningAction(action);
    if (conflict) {
      showToast(
        `Cannot start ${action} while ${conflict} is running.`,
        "error",
      );
      return;
    }

    if (action === "refilter") {
      state.syncActionInFlight = "refilter";
      syncQuickActionLoadingStates();
      try {
        const maxJobs = getPrefilterBatchSize();
        const res = await requestJson("/api/jobs/refilter", {
          method: "POST",
          body: JSON.stringify({ max_jobs: maxJobs > 0 ? maxJobs : null }),
        });
        showToast(
          res?.message ||
            `Refiltered jobs: ${res?.passed ?? 0} passed, ${res?.rejected ?? 0} rejected.`,
          "success",
        );
        window.dispatchEvent(new CustomEvent("pr:refilter-done"));
        await Promise.allSettled([
          pr().loadSummary?.(),
          pr().loadJobs?.(),
          loadNotifications(),
          refreshQuickActionMetadata(),
        ]);
      } catch (err) {
        showToast(`Pre-Filter failed: ${err.message}`, "error");
      } finally {
        state.syncActionInFlight = null;
        syncQuickActionLoadingStates();
      }
      return;
    }

    state.activeTasks[action] = { running: true, name: action };
    state.prevActiveActions.add(action);
    syncQuickActionLoadingStates();

    try {
      let res;
      if (action === "initialize") {
        res = await requestJson("/api/ops/init-workspace", {
          method: "POST",
          body: JSON.stringify({}),
        });
      } else if (action === "discover") {
        const payload = { source_mode: "all", dry_run: false };
        const maxNew = getDiscoverMaxNewJobs();
        const maxRuntime = getDiscoverMaxRuntimeSec();
        if (maxNew !== null) payload.max_new_jobs = maxNew;
        if (maxRuntime !== null) payload.max_runtime_sec = maxRuntime;
        res = await requestJson("/api/ops/discover", {
          method: "POST",
          body: JSON.stringify(payload),
        });
      } else if (action === "ai-filter") {
        const maxJobsRaw = getAiFilterMaxJobs();
        res = await requestJson("/api/ops/ai-filter", {
          method: "POST",
          body: JSON.stringify({
            max_jobs: maxJobsRaw === 0 ? "all" : maxJobsRaw,
            dry_run: false,
          }),
        });
      } else if (action === "tailor") {
        const maxJobs = getTailorBatchSize();
        res = await requestJson("/api/ops/run-agent", {
          method: "POST",
          body: JSON.stringify({
            max_jobs: maxJobs === 0 ? "all" : maxJobs,
            dry_run: false,
            include_unfiltered: getAllowTailorWithoutAiFilter(),
          }),
        });
      } else if (action === "batch-apply") {
        const { limit, parallelTabs } = getBatchApplyConfig();
        res = await requestJson("/api/ops/batch-apply", {
          method: "POST",
          body: JSON.stringify({ limit, parallel_tabs: parallelTabs, dry_run: false }),
        });
      } else if (action === "maintenance") {
        const tasks = getMaintenanceTasks();
        res = await requestJson("/api/ops/maintenance", {
          method: "POST",
          body: JSON.stringify({ tasks, dry_run: false }),
        });
      } else if (action === "run-pipeline") {
        const { limit, parallelTabs } = getBatchApplyConfig();
        res = await requestJson("/api/ops/run-whole-pipeline", {
          method: "POST",
          body: JSON.stringify({
            discover_max_new_jobs: getDiscoverMaxNewJobs(),
            discover_max_runtime_sec: getDiscoverMaxRuntimeSec(),
            prefilter_batch_size: getPrefilterBatchSize(),
            ai_filter_max_jobs: getAiFilterMaxJobs(),
            tailor_batch_size: getTailorBatchSize(),
            apply_limit: limit,
            parallel_tabs: parallelTabs,
            maintenance_tasks: getMaintenanceTasks(),
            dry_run: false,
          }),
        });
      }

      if (res?.message) {
        showToast(res.message, "success");
      }
      await pollCurrentTask();
    } catch (err) {
      delete state.activeTasks[action];
      state.prevActiveActions.delete(action);
      syncQuickActionLoadingStates();
      showToast(`Action failed: ${err.message}`, "error");
    }
  }

  function handleQuickActionClick(action) {
    if (isActionRunning(action)) {
      if (state.confirmStopAction === action) {
        clearConfirmStopState();
        cancelRunningAction(action);
      } else {
        armConfirmStopState(action);
      }
      return;
    }

    const tile = document.querySelector(`.quick-action-tile[data-action="${action}"]`);
    if (tile && tile.classList.contains("qa-status-red")) {
      clearConfirmState();
      triggerRedTileFeedback(tile, action);
      return;
    }

    const conflict = findConflictingRunningAction(action);
    if (conflict) {
      showToast(
        `Cannot start ${action} while ${conflict} is running.`,
        "error",
      );
      return;
    }

    if (state.confirmAction === action) {
      clearConfirmState();
      runQuickAction(action);
    } else {
      armConfirmState(action);
    }
  }

  // ---------------------------------------------------------------------------
  // 4. AI Quota Bar (#topbar-quota-bar)
  // ---------------------------------------------------------------------------


  function bindKeyActivate(el, handler) {
    if (!el) return;
    el.addEventListener("keydown", (e) => {
      if (
        e.target &&
        typeof e.target.closest === "function" &&
        e.target.closest(".qa-controls, .qa-controls-popover, .qa-settings-btn")
      ) {
        return;
      }
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        handler(e);
      }
    });
  }

  function closeAllSettingsPopovers(exceptTile = null) {
    document.querySelectorAll(".quick-action-tile").forEach((tile) => {
      if (exceptTile && tile === exceptTile) return;
      const pop = tile.querySelector(".qa-controls-popover");
      const btn = tile.querySelector(".qa-settings-btn");
      if (pop) pop.classList.add("hidden");
      if (btn) btn.setAttribute("aria-expanded", "false");
      tile.classList.remove("is-settings-open");
    });
  }

  function renderStepArrows() {
    document.querySelectorAll(".quick-actions-strip .qa-arrow").forEach((el) => {
      el.innerHTML =
        '<svg class="qa-arrow-svg" viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">' +
        '<circle cx="12" cy="12" r="10.5" fill="var(--surface)" stroke="var(--border-strong, var(--border))" stroke-width="1.5"/>' +
        '<path d="M8.5 12h7m0 0-3-3m3 3-3 3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
        "</svg>";
    });
  }


  function initQuickActions() {
    renderStepArrows();
    initQuickControls();

    document.querySelectorAll(".quick-action-tile[data-action]").forEach((tile) => {
      const action = tile.dataset.action;
      if (!action) return;
      tile.addEventListener("click", (e) => {
        if (
          e.target &&
          typeof e.target.closest === "function" &&
          e.target.closest(".qa-controls-popover, .qa-settings-btn")
        ) {
          return;
        }
        closeAllSettingsPopovers();
        handleQuickActionClick(action);
      });
      bindKeyActivate(tile, () => handleQuickActionClick(action));

      const settingsBtn = tile.querySelector(".qa-settings-btn");
      const popover = tile.querySelector(".qa-controls-popover");
      if (popover) {
        stopControlEvents(popover);
      }
      if (settingsBtn && popover) {
        settingsBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const willOpen = popover.classList.contains("hidden");
          closeAllSettingsPopovers(tile);
          popover.classList.toggle("hidden", !willOpen);
          settingsBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
          tile.classList.toggle("is-settings-open", willOpen);
          if (willOpen) {
            popover.style.left = "";
            popover.style.right = "";
            const rect = popover.getBoundingClientRect();
            if (rect.left < 8) {
              popover.style.right = "auto";
              popover.style.left = "0";
              const shifted = popover.getBoundingClientRect();
              if (shifted.right > window.innerWidth - 8) {
                popover.style.left = `${Math.max(8 - tile.getBoundingClientRect().left, window.innerWidth - 8 - shifted.width - tile.getBoundingClientRect().left)}px`;
              }
            }
          }
        });
      }
    });

    const runPipelineTile = byId("qa-run-pipeline");
    if (runPipelineTile) {
      const setGroupHover = (active) => {
        document.querySelectorAll(".quick-action-tile:not(#qa-run-pipeline)").forEach((t) => {
          t.classList.toggle("qa-group-hover", active);
        });
      };
      runPipelineTile.addEventListener("mouseenter", () => setGroupHover(true));
      runPipelineTile.addEventListener("mouseleave", () => setGroupHover(false));
    }

    document.addEventListener(
      "click",
      (event) => {
        const target = event.target;
        const inSettings =
          target && typeof target.closest === "function"
            ? target.closest(".qa-controls-popover, .qa-settings-btn")
            : null;
        if (!inSettings) {
          closeAllSettingsPopovers();
        }
        if (!state.confirmAction && !state.confirmStopAction) return;
        const inTile = target && typeof target.closest === "function" ? target.closest(".quick-action-tile") : null;
        if (inTile) return;
        clearConfirmState();
        clearConfirmStopState();
      },
      true,
    );

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeAllSettingsPopovers();
      }
    });
  }

  window.PauseResumeQuickActions = {
    initQuickActions,
    refreshQuickActionMetadata,
    pollCurrentTask,
    syncQuickControlsFromState,
    isMetadataEventSuppressed: () => state.suppressMetadataEvent,
    setState: (patch) => Object.assign(state, patch || {}),
  };
})();
