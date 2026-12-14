(() => {
  "use strict";

  const C = window.PauseResumeCommon || {};
  const byId = C.el || ((id) => document.getElementById(id));

  function initTopbarWidgets() {
    const notifications = window.PauseResumeNotifications;
    const quickActions = window.PauseResumeQuickActions;
    const quota = window.PauseResumeQuota;

    if (notifications && typeof notifications.initNotifications === "function") {
      notifications.initNotifications();
    }
    if (quickActions && typeof quickActions.initQuickActions === "function") {
      quickActions.initQuickActions();
    }

    const refreshBtn = byId("refresh-btn");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        notifications?.loadNotifications?.();
        quickActions?.refreshQuickActionMetadata?.();
        quota?.loadQuota?.(true);
      });
    }

    ["pr:profile-saved", "pr:settings-saved", "pr:refilter-done", "pr:prompts-updated"].forEach((evt) => {
      window.addEventListener(evt, () => {
        if (quickActions?.isMetadataEventSuppressed?.()) return;
        notifications?.loadNotifications?.();
        quickActions?.refreshQuickActionMetadata?.();
      });
    });

    window.addEventListener("pr:ai-task-done", () => {
      quota?.loadQuota?.(true);
    });

    notifications?.loadNotifications?.();
    quickActions?.refreshQuickActionMetadata?.();
    quota?.loadQuota?.(false);
    quickActions?.pollCurrentTask?.();
  }

  document.addEventListener("DOMContentLoaded", initTopbarWidgets);
})();
