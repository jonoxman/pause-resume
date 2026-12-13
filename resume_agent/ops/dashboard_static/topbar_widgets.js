(() => {
  "use strict";

  const pr = () => window.PauseResume || {};
  const byId = (id) => document.getElementById(id);

  const state = {
    notifications: [],
    settings: null,
    summary: null,
    activeTaskAction: null,
    lastRunningTaskType: null,
    backgroundTaskRunning: false,
    pollTimer: null,
    pollInFlight: false,
    syncActionInFlight: null,
    confirmAction: null,
    confirmTimer: null,
  };

  const TASK_TO_ACTION = {
    discover: "discover",
    "ai-filter": "ai-filter",
    ai_filter: "ai-filter",
    "run-agent": "tailor",
    tailor: "tailor",
    "batch-apply": "batch-apply",
    maintenance: "maintenance",
  };

  const AI_TASK_TYPES = new Set([
    "ai-filter",
    "ai_filter",
    "run-agent",
    "tailor",
    "run-pipeline",
    "draft-answers",
    "batch-apply",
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

  function getAiFilterMaxJobs() {
    const p = state.settings?.pipeline || {};
    const raw = p.ai_filter_max_jobs;
    if (raw === undefined || raw === null || raw === "") return 20;
    if (String(raw).trim().toLowerCase() === "all") return 0;
    const parsed = Number(raw);
    if (Number.isFinite(parsed) && parsed === 0) return 0;
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 20;
  }

  function getAllowTailorWithoutAiFilter() {
    return Boolean(state.settings?.pipeline?.allow_tailor_without_ai_filter);
  }

  function getTailorBatchSize() {
    const p = state.settings?.pipeline || {};
    const val = p.max_tailor_per_run ?? p.max_tailor ?? p.tailor_batch_size ?? 3;
    const parsed = Number(val);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 3;
  }

  function getBatchApplyConfig() {
    const s = state.settings || {};
    const limitVal = s.apply?.limit ?? s.pipeline?.batch_apply_limit ?? 5;
    const tabsVal = s.apply?.parallel_tabs ?? s.pipeline?.parallel_tabs ?? 3;
    const limit = Number.isFinite(Number(limitVal)) && Number(limitVal) > 0 ? Number(limitVal) : 5;
    const parallelTabs =
      Number.isFinite(Number(tabsVal)) && Number(tabsVal) > 0 ? Number(tabsVal) : 3;
    return { limit, parallelTabs };
  }

  function isAnyQuickActionRunning() {
    return Boolean(
      state.syncActionInFlight || state.activeTaskAction || state.backgroundTaskRunning,
    );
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

  function armConfirmState(action) {
    clearConfirmState();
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

  function setTileSubtitle(subEl, text) {
    if (!subEl) return;
    const tile = subEl.closest(".quick-action-tile");
    if (tile && tile.classList.contains("is-confirming")) {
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
    const anyRunning = isAnyQuickActionRunning();
    if (anyRunning && state.confirmAction) {
      clearConfirmState();
    }
    document.querySelectorAll(".quick-action-tile[data-action]").forEach((tile) => {
      const action = tile.dataset.action;
      const isLoading = Boolean(
        (state.activeTaskAction && state.activeTaskAction === action) ||
          (state.syncActionInFlight && state.syncActionInFlight === action),
      );
      const isBlocked = Boolean(anyRunning && !isLoading);
      setTileState(tile, isLoading, isBlocked);
    });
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

    if (summaryRes.status === "fulfilled" && summaryRes.value) {
      state.summary = summaryRes.value;
    }

    updateSummaryKpis(state.summary);

    const sc = state.summary?.status_counts || {};
    const ec = state.summary?.eligible_counts || {};

    // 1. Find Jobs subtitle & eligible count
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

    // 2. Pre-Filter subtitle & eligible count
    const refilterSub = byId("qa-refilter-sub");
    const refilterElig = byId("qa-refilter-eligible");
    if (refilterSub) {
      const f = filtersRes.status === "fulfilled" ? filtersRes.value : null;
      const profileName = f?.active_profile || "default";
      const profileCfg = f?.profiles?.[profileName] || {};
      const minScore = profileCfg.min_resume_match_score;
      setTileSubtitle(
        refilterSub,
        typeof minScore === "number"
          ? `${profileName} · ≥ ${minScore}`
          : `Profile: ${profileName}`,
      );
    }
    if (refilterElig) {
      const prefilterCount = ec.prefilter ?? ec.refilter ?? sc.DISCOVERED ?? 0;
      refilterElig.textContent = `${prefilterCount} eligible`;
    }

    // 3. Filter (AI Fit Assessment) subtitle & eligible count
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

    // 4. Tailor subtitle & eligible count
    const tailorSub = byId("qa-tailor-sub");
    const tailorElig = byId("qa-tailor-eligible");
    if (tailorSub) {
      setTileSubtitle(tailorSub, `Batch: ${getTailorBatchSize()}`);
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

    // 5. Batch Apply subtitle & eligible count
    const applySub = byId("qa-batch-apply-sub");
    const applyElig = byId("qa-batch-apply-eligible");
    if (applySub) {
      const { limit, parallelTabs } = getBatchApplyConfig();
      setTileSubtitle(applySub, `Limit: ${limit} · ${parallelTabs} tabs`);
    }
    if (applyElig) {
      const applyFallback = Number(sc.TAILORED ?? 0) + Number(sc.READY_FOR_REVIEW ?? 0);
      const applyCount = ec.batch_apply ?? applyFallback;
      applyElig.textContent = `${applyCount} eligible`;
    }

    // 6. Maintenance subtitle & eligible count
    const maintSub = byId("qa-maintenance-sub");
    const maintElig = byId("qa-maintenance-eligible");
    if (maintSub) {
      const ghosted = state.settings?.lifecycle?.ghosted_after_days ?? 30;
      const keep = state.settings?.maintenance?.digest_retention_days ?? 60;
      setTileSubtitle(maintSub, `Ghosted: ${ghosted}d · Keep: ${keep ?? "all"}d`);
    }
    if (maintElig) {
      const totalTracked = Object.values(sc).reduce((acc, v) => acc + (Number(v) || 0), 0);
      const maintCount = ec.maintenance ?? state.summary?.total_jobs ?? totalTracked;
      maintElig.textContent = `${maintCount} tracked`;
    }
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
      const running = Boolean(task?.running || task?.status === "running");
      const taskType = String(task?.name || task?.task_type || "").toLowerCase();

      if (running) {
        state.backgroundTaskRunning = true;
        state.lastRunningTaskType = taskType || state.lastRunningTaskType || "task";
        state.activeTaskAction = TASK_TO_ACTION[taskType] || state.activeTaskAction;
        syncQuickActionLoadingStates();
        scheduleTaskPoll();
      } else {
        stopTaskPolling();
        const prevType = state.lastRunningTaskType;
        state.backgroundTaskRunning = false;
        state.lastRunningTaskType = null;
        state.activeTaskAction = null;
        syncQuickActionLoadingStates();
        if (prevType) {
          await onBackgroundTaskFinished(prevType);
        }
      }
    } finally {
      state.pollInFlight = false;
    }
  }

  async function runQuickAction(action) {
    if (isAnyQuickActionRunning()) {
      showToast(
        "Another quick action is already running. Wait for it to finish before starting a new task.",
        "error",
      );
      return;
    }

    if (action === "refilter") {
      state.syncActionInFlight = "refilter";
      syncQuickActionLoadingStates();
      try {
        const res = await requestJson("/api/jobs/refilter", {
          method: "POST",
          body: JSON.stringify({}),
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

    // Background ops tasks: discover, ai-filter, tailor, batch-apply, maintenance
    state.activeTaskAction = action;
    state.backgroundTaskRunning = true;
    syncQuickActionLoadingStates();

    try {
      let res;
      if (action === "discover") {
        res = await requestJson("/api/ops/discover", {
          method: "POST",
          body: JSON.stringify({ source_mode: "all", dry_run: false }),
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
            max_jobs: maxJobs,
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
        res = await requestJson("/api/ops/maintenance", {
          method: "POST",
          body: JSON.stringify({ task: "all", dry_run: false }),
        });
      }

      if (res?.message) {
        showToast(res.message, "success");
      }
      state.lastRunningTaskType =
        action === "tailor" ? "run-agent" : action;
      await pollCurrentTask();
    } catch (err) {
      state.activeTaskAction = null;
      state.backgroundTaskRunning = false;
      syncQuickActionLoadingStates();
      showToast(`Action failed: ${err.message}`, "error");
    }
  }

  function handleQuickActionClick(action) {
    if (isAnyQuickActionRunning()) {
      showToast(
        "Another quick action is already running. Wait for it to finish before starting a new task.",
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
      const pill = document.createElement("span");
      pill.className = "quota-group-pill";

      const nameEl = document.createElement("span");
      nameEl.className = "quota-group-name";
      nameEl.textContent = g.family || g.name || g.label || "Model";
      pill.appendChild(nameEl);

      const weekly = g.weekly_pct ?? g.weekly_remaining_pct ?? g.weekly ?? null;
      const fiveHour =
        g.five_hour_pct ?? g.five_hour_remaining_pct ?? g.five_hour ?? g.session_pct ?? null;

      if (typeof weekly === "number" && Number.isFinite(weekly)) {
        const wEl = document.createElement("span");
        wEl.className = `quota-metric ${quotaColorClass(weekly)}`;
        wEl.textContent = `Weekly ${Math.round(weekly)}%`;
        pill.appendChild(wEl);
      }

      if (typeof fiveHour === "number" && Number.isFinite(fiveHour)) {
        const hEl = document.createElement("span");
        hEl.className = `quota-metric ${quotaColorClass(fiveHour)}`;
        hEl.textContent = `5h ${Math.round(fiveHour)}%`;
        pill.appendChild(hEl);
      }

      if (
        (typeof weekly !== "number" || !Number.isFinite(weekly)) &&
        (typeof fiveHour !== "number" || !Number.isFinite(fiveHour))
      ) {
        const naEl = document.createElement("span");
        naEl.className = "quota-muted";
        naEl.textContent = "N/A";
        pill.appendChild(naEl);
      }

      container.appendChild(pill);
    }
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = String(text ?? "");
    return div.innerHTML;
  }

  async function loadQuota(useRefresh = false) {
    const btn = byId("topbar-quota-refresh-btn");
    if (btn) btn.disabled = true;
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
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Event Binding & Initialization
  // ---------------------------------------------------------------------------

  function bindKeyActivate(el, handler) {
    if (!el) return;
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        handler(e);
      }
    });
  }

  function initTopbarWidgets() {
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
      tile.addEventListener("click", () => {
        const action = tile.dataset.action;
        if (action) handleQuickActionClick(action);
      });
    });

    document.addEventListener(
      "click",
      (e) => {
        if (!state.confirmAction) return;
        const target = e.target;
        if (target && typeof target.closest === "function" && target.closest(".quick-action-tile")) {
          return;
        }
        clearConfirmState();
      },
      true,
    );

    const quotaRefreshBtn = byId("topbar-quota-refresh-btn");
    if (quotaRefreshBtn) {
      quotaRefreshBtn.addEventListener("click", () => loadQuota(true));
    }

    const refreshBtn = byId("refresh-btn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        loadNotifications();
        refreshQuickActionMetadata();
        loadQuota(false);
      });
    }

    ["pr:profile-saved", "pr:settings-saved", "pr:refilter-done", "pr:prompts-updated"].forEach((evt) => {
      window.addEventListener(evt, () => {
        loadNotifications();
        refreshQuickActionMetadata();
      });
    });

    window.addEventListener("pr:ai-task-done", () => {
      loadQuota(true);
    });

    // Initial load (non-blocking)
    loadNotifications();
    refreshQuickActionMetadata();
    loadQuota(false);
    pollCurrentTask();
  }

  document.addEventListener("DOMContentLoaded", initTopbarWidgets);
})();
