(() => {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el: byId, apiFetch: requestJson, showToast } = C;
  const pr = () => window.PauseResume || {};

  const state = {
    notifications: [],
  };

  const NOTIFICATION_KEY_HINTS = {
    resume_layout_overflow: "Fix profile fields to clear",
    profile_outdated: "Run Pre-Filter to clear",
    custom_ai_instructions: "Click to view",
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


  function initNotifications() {
    const notifTile = byId("tile-notifications");
    if (notifTile) {
      notifTile.addEventListener("click", handleNotificationTileClick);
      notifTile.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          handleNotificationTileClick();
        }
      });
    }

    const notifDismiss = byId("tile-notifications-dismiss");
    if (notifDismiss) {
      notifDismiss.addEventListener("click", handleNotificationDismiss);
    }

    const boardsTile = byId("tile-active-boards");
    if (boardsTile) {
      boardsTile.addEventListener("click", handleActiveBoardsClick);
      boardsTile.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          handleActiveBoardsClick();
        }
      });
    }

    document.querySelectorAll("[data-kpi-status]").forEach((tile) => {
      const status = tile.dataset.kpiStatus;
      if (!status) return;
      tile.addEventListener("click", () => handleKpiStatusClick(status));
      tile.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          handleKpiStatusClick(status);
        }
      });
    });
  }

  window.PauseResumeNotifications = {
    loadNotifications,
    renderNotifications,
    updateSummaryKpis,
    switchSubtab,
    initNotifications,
  };
})();
