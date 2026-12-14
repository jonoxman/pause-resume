(() => {
  "use strict";

  const pr = () => window.PauseResume || {};
  const byId = (id) => document.getElementById(id);

  const state = {
    notifications: [],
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

  const BACKEND_TO_TILE_ACTION = {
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

  const TASK_CONFLICTS = {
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

  const NOTIFICATION_KEY_HINTS = {
    resume_layout_overflow: "Fix profile fields to clear",
    profile_outdated: "Run Pre-Filter to clear",
    custom_ai_instructions: "Click to view",
  };

  async function requestJson(url, options = {}) {
    if (typeof pr().apiFetch === "function") {
      return pr().apiFetch(url, options);
    }
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    const resp = await fetch(url, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || data.message || `HTTP ${resp.status}`);
    }
    return data;
  }

  async function safeGet(url) {
    try {
      const resp = await fetch(url);
      if (!resp.ok) return null;
      return await resp.json().catch(() => null);
    } catch {
      return null;
    }
  }

  function showToast(msg, type = "info") {
    if (typeof pr().showToast === "function") {
      pr().showToast(msg, type);
    }
  }

  // ---------------------------------------------------------------------------
  // 1. NOTIFICATIONS Tile (#tile-notifications)
  // ---------------------------------------------------------------------------

  function urgencyRank(urgency) {
    const u = String(urgency || "").toLowerCase();
    if (u === "red" || u === "critical" || u === "error") return 3;
    if (u === "yellow" || u === "warn" || u === "warning") return 2;
    return 1;
  }

  function normalizeNotifications(data) {
    const raw = Array.isArray(data)
      ? data
      : Array.isArray(data?.notifications)
        ? data.notifications
        : Array.isArray(data?.items)
          ? data.items
          : [];
    return raw
      .filter((n) => n && typeof n === "object")
      .slice()
      .sort((a, b) => urgencyRank(b.urgency) - urgencyRank(a.urgency));
  }

  function getNotificationHint(notif) {
    if (!notif || typeof notif !== "object") return "Click to view";
    if (typeof notif.hint === "string" && notif.hint.trim()) {
      return notif.hint.trim();
    }
    const key = String(notif.key || notif.id || "").trim();
    if (key && NOTIFICATION_KEY_HINTS[key]) {
      return NOTIFICATION_KEY_HINTS[key];
    }
    if (notif.dismissible === true) {
      return notif.subtitle || notif.detail || "Click to view";
    }
    return "Click to view";
  }

  function renderNotifications() {
    const tile = byId("tile-notifications");
    const titleEl = byId("tile-notifications-title");
    const metaEl = byId("tile-notifications-meta");
    const badgeEl = byId("tile-notifications-badge");
    const dismissBtn = byId("tile-notifications-dismiss");
    if (!tile || !titleEl || !metaEl || !badgeEl || !dismissBtn) return;

    tile.classList.remove("notify-clear", "notify-yellow", "notify-red");

    const list = state.notifications;
    if (!list.length) {
      tile.classList.add("notify-clear");
      titleEl.textContent = "All clear";
      metaEl.textContent = "No notifications";
      badgeEl.classList.add("hidden");
      badgeEl.textContent = "";
      dismissBtn.classList.add("hidden");
      return;
    }

    const top = list[0];
    const u = String(top.urgency || "").toLowerCase();
    if (u === "red" || u === "critical" || u === "error") {
      tile.classList.add("notify-red");
    } else if (u === "yellow" || u === "warn" || u === "warning") {
      tile.classList.add("notify-yellow");
    } else {
      tile.classList.add("notify-clear");
    }

    titleEl.textContent = top.title || top.message || top.label || "Notification";

    if (list.length > 1) {
      badgeEl.textContent = `+${list.length - 1}`;
      badgeEl.classList.remove("hidden");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.add("hidden");
    }

    if (top.dismissible === true) {
      dismissBtn.classList.remove("hidden");
    } else {
      dismissBtn.classList.add("hidden");
    }
    metaEl.textContent = getNotificationHint(top);
  }

  async function loadNotifications() {
    const data = await safeGet("/api/notifications");
    state.notifications = data ? normalizeNotifications(data) : [];
    renderNotifications();
  }

  function switchSubtab(tabId, subtabId) {
    if (!subtabId) return;
    const tryClick = () => {
      if (tabId === "ops") {
        const btn = document.querySelector(
          `#settings-subtabs-bar [data-subtab="${CSS.escape(subtabId)}"]`,
        );
        if (btn) {
          btn.click();
          return true;
        }
      } else if (tabId === "boards") {
        const btn = document.querySelector(
          `#sources-subtabs-bar [data-sources-subtab="${CSS.escape(subtabId)}"]`,
        );
        if (btn) {
          btn.click();
          return true;
        }
      } else if (tabId === "resume-bank") {
        const esc = CSS.escape(subtabId);
        const btn =
          document.querySelector(`#tab-resume-bank .rb-subtabs [data-rb-subtab="${esc}"]`) ||
          document.querySelector(`#tab-resume-bank .rb-subtabs [data-rb-section="${esc}"]`) ||
          document.querySelector(`#rb-subtabs [data-rb-section="${esc}"]`);
        if (btn) {
          btn.click();
          return true;
        }
      }
      return false;
    };

    if (!tryClick()) {
      window.setTimeout(() => {
        if (!tryClick()) {
          window.setTimeout(tryClick, 200);
        }
      }, 60);
    }
  }

  function handleNotificationTileClick() {
    if (!state.notifications.length) return;
    const top = state.notifications[0];
    const rawTab = String(top.target_tab || "").trim();
    if (!rawTab) return;

    const resolvedTab = rawTab === "settings" ? "ops" : rawTab;
    pr().activateTab?.(resolvedTab);

    if (top.target_subtab) {
      switchSubtab(resolvedTab, String(top.target_subtab).trim());
    }
  }

  async function handleNotificationDismiss(event) {
    event.stopPropagation();
    const top = state.notifications[0];
    if (!top || top.dismissible !== true) return;
    const key = top.key || top.id;
    if (!key) return;

    const dismissBtn = byId("tile-notifications-dismiss");
    if (dismissBtn) dismissBtn.disabled = true;
    try {
      await requestJson(`/api/notifications/${encodeURIComponent(key)}/dismiss`, {
        method: "POST",
      });
      await loadNotifications();
    } catch (err) {
      showToast(`Failed to dismiss notification: ${err.message}`, "error");
    } finally {
      if (dismissBtn) dismissBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------------------
  // 2. ACTIVE BOARDS Tile Link (#tile-active-boards)
  // ---------------------------------------------------------------------------

  function handleActiveBoardsClick() {
    pr().activateTab?.("boards");

    const boardsSubtabBtn = document.querySelector(
      '#sources-subtabs-bar [data-sources-subtab="boards"]',
    );
    if (boardsSubtabBtn && !boardsSubtabBtn.classList.contains("active")) {
      boardsSubtabBtn.click();
    }

    const boardsCard = byId("boards-table-card");
    if (boardsCard && boardsCard.classList.contains("is-collapsed")) {
      boardsCard.classList.remove("is-collapsed");
      const toggleBtn = boardsCard.querySelector(".collapse-toggle-btn");
      if (toggleBtn) {
        toggleBtn.setAttribute("aria-expanded", "true");
        toggleBtn.textContent = "▾";
      }
    }

    const boardsPanel = byId("sources-panel-boards");
    if (boardsPanel) {
      boardsPanel.querySelectorAll("details:not([open])").forEach((d) => {
        d.open = true;
      });
    }

    pr().loadBoards?.();
  }

  function handleKpiStatusClick(status) {
    if (!status) return;
    pr().activateTab?.("jobs");
    const selectEl = byId("filter-status");
    if (selectEl) {
      const hasOption = Array.from(selectEl.options).some((opt) => opt.value === status);
      if (!hasOption) {
        const opt = document.createElement("option");
        opt.value = status;
        opt.textContent = status;
        selectEl.appendChild(opt);
      }
      selectEl.value = status;
    }
    pr().loadJobs?.({ resetPage: true });
  }

  function updateSummaryKpis(summary) {
    const aiFilteredEl = byId("kpi-ai-filtered");
    if (aiFilteredEl) {
      const sc = summary?.status_counts || {};
      aiFilteredEl.textContent = String(sc.AI_FILTER_PASSED ?? 0);
    }
  }

  // ---------------------------------------------------------------------------
  // 3. Second Row: One-Click Quick-Action Pipeline Tiles
  // ---------------------------------------------------------------------------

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
        if (st.reason) {
          tile.title = st.reason;
        }
      } else {
        tile.removeAttribute("title");
      }
    });
  }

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
      const resp = await fetch("/api/ops/quick-settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (resp.ok) {
        res = await resp.json().catch(() => null);
      } else if (resp.status === 404 || resp.status === 405 || resp.status === 501) {
        // Fallback to PUT /api/settings and/or PUT /api/filters
        if (patch.pipeline || patch.apply || patch.answer_drafting) {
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
          res = await requestJson("/api/settings", {
            method: "PUT",
            body: JSON.stringify(nextSettings),
          });
        }
        if (patch.filters) {
          const nextFilters = structuredClone(state.filters || {});
          if (patch.filters.active_profile) {
            nextFilters.active_profile = patch.filters.active_profile;
          }
          const activeProf = nextFilters.active_profile || "default";
          nextFilters.profiles = nextFilters.profiles || {};
          nextFilters.profiles[activeProf] = nextFilters.profiles[activeProf] || {};
          if (patch.filters.min_resume_match_score !== undefined) {
            nextFilters.profiles[activeProf].min_resume_match_score =
              patch.filters.min_resume_match_score;
          }
          if (patch.filters.min_llm_fit_score !== undefined) {
            nextFilters.profiles[activeProf].min_llm_fit_score = patch.filters.min_llm_fit_score;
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
      isFloat: true,
      step: "0.05",
      min: 0,
      max: 1,
      presets: [
        { value: "0.1", label: "0.1" },
        { value: "0.2", label: "0.2" },
        { value: "0.3", label: "0.3" },
        { value: "0.4", label: "0.4" },
        { value: "0.5", label: "0.5" },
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
        saveQuickSettings({ pipeline: { tailor_batch_size: parsed, max_tailor_per_run: parsed } });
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

    state.controls.applyDraft = mountComboControl({
      slotId: "qa-slot-apply-draft",
      selectId: "qa-ctl-apply-draft",
      allowCustom: false,
      presets: [
        { value: "true", label: "On" },
        { value: "false", label: "Off" },
      ],
      onChange: (val) => {
        saveQuickSettings({ answer_drafting: { enabled: val === "true" } });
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

    state.controls.discoverMaxNew?.setValue(getDiscoverMaxNewJobs() ?? "");
    state.controls.discoverRuntime?.setValue(getDiscoverMaxRuntimeSec() ?? "");
    state.controls.prefilterBatch?.setValue(getPrefilterBatchSize());
    state.controls.prefilterProfile?.setOptions(profilePresets, activeProfile);
    if (typeof activeCfg.min_resume_match_score === "number") {
      state.controls.prefilterScore?.setValue(activeCfg.min_resume_match_score);
    }

    state.controls.aifilterBatch?.setValue(getAiFilterMaxJobs());
    state.controls.aifilterProfile?.setOptions(profilePresets, activeProfile);
    if (typeof activeCfg.min_llm_fit_score === "number") {
      state.controls.aifilterScore?.setValue(activeCfg.min_llm_fit_score);
    }

    state.controls.tailorBatch?.setValue(getTailorBatchSize());

    const { limit } = getBatchApplyConfig();
    state.controls.applyBatch?.setValue(limit);
    state.controls.applyDraft?.setValue(getAnswerDraftingEnabled() ? "true" : "false");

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

  function quotaColorClass(pct) {
    if (pct > 50) return "quota-green";
    if (pct >= 25) return "quota-yellow";
    return "quota-red";
  }

  function createQuotaBarRow(label, rawPct) {
    const pct = Math.max(0, Math.min(100, Math.round(rawPct)));
    const colorCls = quotaColorClass(pct);

    const row = document.createElement("div");
    row.className = "quota-bar-row";

    const labelEl = document.createElement("span");
    labelEl.className = "quota-bar-row-label";
    labelEl.textContent = label;
    row.appendChild(labelEl);

    const wrap = document.createElement("div");
    wrap.className = "quota-bar-wrap";

    const track = document.createElement("div");
    track.className = "quota-bar-track";

    const fill = document.createElement("div");
    fill.className = `quota-bar-fill ${colorCls}`;
    fill.style.width = `${pct}%`;
    track.appendChild(fill);
    wrap.appendChild(track);

    const pctEl = document.createElement("span");
    pctEl.className = `quota-bar-pct ${colorCls}`;
    pctEl.style.left = `${pct}%`;
    pctEl.style.transform = `translateX(-${pct}%)`;
    pctEl.textContent = `${pct}%`;
    wrap.appendChild(pctEl);

    row.appendChild(wrap);
    return row;
  }

  function renderQuotaBar(data) {
    const container = byId("topbar-quota-groups");
    if (!container) return;

    if (!data || data.available === false) {
      container.innerHTML = `<span class="quota-muted">${escapeHtml(
        data?.message || data?.error || "AI Quota unavailable",
      )}</span>`;
      return;
    }

    const groups = Array.isArray(data.groups) ? data.groups : [];
    if (!groups.length) {
      container.innerHTML = `<span class="quota-muted">${escapeHtml(
        data.message || "No configured model families",
      )}</span>`;
      return;
    }

    container.innerHTML = "";
    for (const g of groups) {
      const pill = document.createElement("div");
      pill.className = "quota-group-pill";

      const nameEl = document.createElement("span");
      nameEl.className = "quota-group-name";
      nameEl.textContent = g.family || g.name || g.label || "Model";
      pill.appendChild(nameEl);

      const stack = document.createElement("div");
      stack.className = "quota-bars-stack";

      const weekly = g.weekly_pct ?? g.weekly_remaining_pct ?? g.weekly ?? null;
      const fiveHour =
        g.five_hour_pct ?? g.five_hour_remaining_pct ?? g.five_hour ?? g.session_pct ?? null;

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        stack.appendChild(createQuotaBarRow("Weekly", weekly));
      }

      if (typeof fiveHour === "number" && Number.isFinite(fiveHour)) {
        stack.appendChild(createQuotaBarRow("5-Hour", fiveHour));
      }

      if (
        (typeof weekly !== "number" || !Number.isFinite(weekly)) &&
        (typeof fiveHour !== "number" || !Number.isFinite(fiveHour))
      ) {
        const naEl = document.createElement("span");
        naEl.className = "quota-muted";
        naEl.textContent = "N/A";
        stack.appendChild(naEl);
      }

      pill.appendChild(stack);
      container.appendChild(pill);
    }
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = String(text ?? "");
    return div.innerHTML;
  }

  async function loadQuota(useRefresh = false) {
    try {
      let data = null;
      if (useRefresh) {
        const resp = await fetch("/api/ops/quota/refresh", { method: "POST" });
        if (resp.ok) {
          data = await resp.json().catch(() => null);
        }
      }
      if (!data) {
        data = await safeGet("/api/ops/quota");
      }
      renderQuotaBar(data);
    } catch {
      renderQuotaBar(null);
    }
  }

  // ---------------------------------------------------------------------------
  // Event Binding & Initialization
  // ---------------------------------------------------------------------------

  function bindKeyActivate(el, handler) {
    if (!el) return;
    el.addEventListener("keydown", (e) => {
      if (e.target && typeof e.target.closest === "function" && e.target.closest(".qa-controls")) {
        return;
      }
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        handler(e);
      }
    });
  }

  function renderStepArrows() {
    document.querySelectorAll(".quick-actions-strip .qa-arrow").forEach((el) => {
      el.innerHTML =
        '<svg class="qa-arrow-svg" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">' +
        '<circle cx="12" cy="12" r="10.5" fill="var(--surface)" stroke="var(--border-strong, var(--border))" stroke-width="1.5"/>' +
        '<path d="M8.5 12h7m0 0-3-3m3 3-3 3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
        "</svg>";
    });
  }

  function initTopbarWidgets() {
    renderStepArrows();
    const notifTile = byId("tile-notifications");
    const notifDismiss = byId("tile-notifications-dismiss");
    if (notifTile) {
      notifTile.addEventListener("click", handleNotificationTileClick);
      bindKeyActivate(notifTile, handleNotificationTileClick);
    }
    if (notifDismiss) {
      notifDismiss.addEventListener("click", handleNotificationDismiss);
    }

    const boardsTile = byId("tile-active-boards");
    if (boardsTile) {
      boardsTile.addEventListener("click", handleActiveBoardsClick);
      bindKeyActivate(boardsTile, handleActiveBoardsClick);
    }

    document.querySelectorAll("[data-kpi-status]").forEach((tile) => {
      const status = tile.dataset.kpiStatus;
      if (!status) return;
      tile.addEventListener("click", () => handleKpiStatusClick(status));
      bindKeyActivate(tile, () => handleKpiStatusClick(status));
    });

    document.querySelectorAll(".quick-action-tile[data-action]").forEach((tile) => {
      const action = tile.dataset.action;
      if (!action) return;
      tile.addEventListener("click", () => handleQuickActionClick(action));
      bindKeyActivate(tile, () => handleQuickActionClick(action));
    });

    // Group hover on #qa-run-pipeline highlights all other pipeline tiles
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
      (e) => {
        if (!state.confirmAction && !state.confirmStopAction) return;
        const target = e.target;
        if (target && typeof target.closest === "function" && target.closest(".quick-action-tile")) {
          return;
        }
        clearConfirmState();
        clearConfirmStopState();
      },
      true,
    );

    const refreshBtn = byId("refresh-btn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        loadNotifications();
        refreshQuickActionMetadata();
        loadQuota(true);
      });
    }

    ["pr:profile-saved", "pr:settings-saved", "pr:refilter-done", "pr:prompts-updated"].forEach((evt) => {
      window.addEventListener(evt, () => {
        if (state.suppressMetadataEvent) return;
        loadNotifications();
        refreshQuickActionMetadata();
      });
    });

    window.addEventListener("pr:ai-task-done", () => {
      loadQuota(true);
    });

    // Initial load (non-blocking)
    initQuickControls();
    loadNotifications();
    refreshQuickActionMetadata();
    loadQuota(false);
    pollCurrentTask();
  }

  document.addEventListener("DOMContentLoaded", initTopbarWidgets);
})();
