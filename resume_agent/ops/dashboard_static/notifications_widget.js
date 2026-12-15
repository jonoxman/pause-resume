(() => {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el: byId, apiFetch: requestJson, showToast } = C;
  const pr = () => window.PauseResume || {};

  const state = {
    notifications: [],
    acknowledgedSignatures: new Map(),
  };

  const NOTIFICATION_KEY_HINTS = {
    resume_layout_overflow: "Fix profile fields to clear",
    profile_outdated: "Run Keyword Filter to clear",
    custom_ai_instructions: "Click to view",
    quota_exhausted: "Wait for quota reset to clear",
    failed_jobs: "Click to view failed jobs",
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

  function notificationKey(notif) {
    return String(notif?.key || notif?.id || notif?.title || "").trim();
  }

  function notificationSignature(notif) {
    return [
      notificationKey(notif),
      String(notif?.updated_at || ""),
      String(notif?.title || ""),
      String(notif?.message || ""),
      String(notif?.urgency || ""),
    ].join("|");
  }

  function acknowledgeCurrentNotifications() {
    for (const notif of state.notifications) {
      const k = notificationKey(notif);
      if (k) {
        state.acknowledgedSignatures.set(k, notificationSignature(notif));
      }
    }
    const tile = byId("tile-notifications");
    if (tile) {
      tile.classList.remove("notif-pulse");
    }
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
    const activeKeys = new Set(list.map(notificationKey).filter(Boolean));
    for (const existingKey of Array.from(state.acknowledgedSignatures.keys())) {
      if (!activeKeys.has(existingKey)) {
        state.acknowledgedSignatures.delete(existingKey);
      }
    }

    if (!list.length) {
      tile.classList.add("notify-clear");
      tile.classList.remove("notif-pulse");
      titleEl.textContent = "All clear";
      metaEl.textContent = "No notifications";
      badgeEl.classList.add("hidden");
      badgeEl.textContent = "";
      dismissBtn.classList.add("hidden");
      renderNotificationsPopover();
      return;
    }

    const hasUnseen = list.some((notif) => {
      const k = notificationKey(notif);
      return !k || state.acknowledgedSignatures.get(k) !== notificationSignature(notif);
    });
    tile.classList.toggle("notif-pulse", hasUnseen);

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
    renderNotificationsPopover();
  }

  function navigateToNotification(notif) {
    if (!notif || typeof notif !== "object") return;
    const rawTab = String(notif.target_tab || "").trim();
    if (!rawTab) return;
    const resolvedTab = rawTab === "settings" ? "ops" : rawTab;
    if (resolvedTab === "jobs") {
      const filterStatus = String(
        notif.target_filter_status || (notificationKey(notif) === "failed_jobs" ? "FAILED" : ""),
      ).trim();
      if (filterStatus) {
        handleKpiStatusClick(filterStatus);
        return;
      }
    }
    pr().activateTab?.(resolvedTab);
    if (notif.target_subtab) {
      switchSubtab(resolvedTab, String(notif.target_subtab).trim());
    }
  }

  function setNotifPopoverOpen(open) {
    const popover = byId("notif-popover");
    const tile = byId("tile-notifications");
    if (!popover || !tile) return;
    popover.classList.toggle("hidden", !open);
    tile.setAttribute("aria-expanded", open ? "true" : "false");
  }

  async function dismissNotificationByKey(key, btnEl) {
    if (!key) return;
    if (btnEl) btnEl.disabled = true;
    try {
      await requestJson(`/api/notifications/${encodeURIComponent(key)}/dismiss`, {
        method: "POST",
      });
      await loadNotifications();
      if (state.notifications.length <= 1) {
        setNotifPopoverOpen(false);
      }
    } catch (err) {
      showToast(`Failed to dismiss notification: ${err.message}`, "error");
    } finally {
      if (btnEl) btnEl.disabled = false;
    }
  }

  function renderNotificationsPopover() {
    const popover = byId("notif-popover");
    if (!popover) return;
    popover.innerHTML = "";

    const list = state.notifications;
    if (!list.length) {
      setNotifPopoverOpen(false);
      return;
    }

    const header = document.createElement("div");
    header.className = "topbar-popover-header";
    const title = document.createElement("span");
    title.className = "topbar-popover-title";
    title.textContent = `Active Alerts (${list.length})`;
    header.appendChild(title);
    popover.appendChild(header);

    const listEl = document.createElement("div");
    listEl.className = "notif-popover-list";

    for (const notif of list) {
      const u = String(notif.urgency || "").toLowerCase();
      const urgencyCls =
        u === "red" || u === "critical" || u === "error"
          ? "notify-red"
          : u === "yellow" || u === "warn" || u === "warning"
            ? "notify-yellow"
            : "notify-clear";

      const item = document.createElement("div");
      const hasTarget = Boolean(notif.target_tab && String(notif.target_tab).trim());
      item.className = `notif-popover-item ${urgencyCls}${hasTarget ? " notif-popover-item-clickable" : ""}`;
      if (hasTarget) {
        item.setAttribute("role", "button");
        item.tabIndex = 0;
        const activateItem = () => {
          setNotifPopoverOpen(false);
          navigateToNotification(notif);
        };
        item.addEventListener("click", activateItem);
        item.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            activateItem();
          }
        });
      }

      const itemHead = document.createElement("div");
      itemHead.className = "notif-popover-item-head";

      const itemTitle = document.createElement("strong");
      itemTitle.className = "notif-popover-title";
      itemTitle.textContent = notif.title || notif.label || "Notification";
      itemHead.appendChild(itemTitle);

      if (notif.dismissible === true) {
        const dismissItemBtn = document.createElement("button");
        dismissItemBtn.type = "button";
        dismissItemBtn.className = "notif-popover-dismiss";
        dismissItemBtn.setAttribute("aria-label", `Dismiss ${itemTitle.textContent}`);
        dismissItemBtn.title = "Dismiss";
        dismissItemBtn.innerHTML = "&times;";
        dismissItemBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          dismissNotificationByKey(notif.key || notif.id, dismissItemBtn);
        });
        itemHead.appendChild(dismissItemBtn);
      }
      item.appendChild(itemHead);

      const fullDesc =
        (typeof notif.message === "string" && notif.message.trim()) ||
        (typeof notif.subtitle === "string" && notif.subtitle.trim()) ||
        getNotificationHint(notif);
      if (fullDesc) {
        const msgEl = document.createElement("div");
        msgEl.className = "notif-popover-message";
        msgEl.textContent = fullDesc;
        item.appendChild(msgEl);
      }

      listEl.appendChild(item);
    }

    popover.appendChild(listEl);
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
    const popover = byId("notif-popover");
    if (popover) {
      setNotifPopoverOpen(popover.classList.contains("hidden"));
    }
  }

  async function handleNotificationDismiss(event) {
    event.stopPropagation();
    const top = state.notifications[0];
    if (!top || top.dismissible !== true) return;
    const key = top.key || top.id;
    const dismissBtn = byId("tile-notifications-dismiss");
    await dismissNotificationByKey(key, dismissBtn);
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
    if (window.PauseResumeJobs && typeof window.PauseResumeJobs.setStatusFilter === "function") {
      window.PauseResumeJobs.setStatusFilter(status, { reload: true })?.catch?.((e) =>
        showToast(e.message, "error"),
      );
      return;
    }
    const selectEl = byId("filter-status");
    if (selectEl) {
      const hasOption = Array.from(selectEl.options).some((opt) => opt.value === status);
      if (!hasOption) {
        const opt = document.createElement("option");
        opt.value = status;
        opt.textContent = C.formatStatusLabel ? C.formatStatusLabel(status) : status;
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
      notifTile.addEventListener("mouseenter", acknowledgeCurrentNotifications);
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

    const notifWrap = byId("notif-widget-wrap");
    if (notifWrap && !notifWrap.dataset.outsideBound) {
      notifWrap.dataset.outsideBound = "1";
      document.addEventListener("click", (event) => {
        if (!notifWrap.contains(event.target)) {
          setNotifPopoverOpen(false);
        }
      });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          setNotifPopoverOpen(false);
        }
      });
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
