(function () {
  "use strict";

  const SUBTABS = [
    { id: "ai-pipeline", label: "Pipeline" },
    { id: "ai-prompts", label: "AI Settings" },
    { id: "browser-assist", label: "Browser" },
    { id: "detection-phrases", label: "Detection" },
    { id: "system-scheduler", label: "System" },
  ];

  const state = {
    activeSubtab: "ai-pipeline",
    loaded: false,
    loading: false,
    saving: false,
    settings: null,
    lockedSafety: null,
    notices: {
      dashboard: "Host/port changes take effect on next dashboard restart.",
      scheduler: "Run setup_scheduler.bat --install after changing scheduler settings.",
    },
    loadError: null,
    schedulerStatus: null,
    schedulerLoading: false,
    schedulerAction: null,
    prompts: [],
    promptsLoaded: false,
    promptsLoading: false,
    promptsError: null,
  };


  const C = window.PauseResumeCommon || {};
  const { apiFetch, showToast } = C;
  const pr = () => window.PauseResume || {};
  const S = window.PauseResumeSettingsSections;
  const {
    createFieldGroup,
    addTextField,
    addCheckboxField,
    addSelectField,
    addLockedIndicator,
    addInlineNotice,
    parseIntOr,
  } = S;
  const P = window.PauseResumeSettingsPrompts;
  const {
    renderDetectionPhrases,
    normalizePromptsResponse,
    renderAiSettingsConfig,
  } = P;

  function renderAiPipeline(container, s) {
    return S.renderAiPipeline(container, s);
  }

  function renderBrowserAssist(container, s) {
    return S.renderBrowserAssist(container, s);
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj || {}));
  }

  function ensureContainers() {
    const tabOps = document.getElementById("tab-ops");
    if (!tabOps) return null;

    let subtabsBar = document.getElementById("settings-subtabs-bar");
    if (!subtabsBar) {
      subtabsBar = document.createElement("div");
      subtabsBar.id = "settings-subtabs-bar";
      subtabsBar.className = "settings-subtabs-bar";
      tabOps.insertBefore(subtabsBar, tabOps.firstChild);
    }

    let configPanels = document.getElementById("settings-config-panels");
    if (!configPanels) {
      configPanels = document.createElement("div");
      configPanels.id = "settings-config-panels";
      configPanels.className = "settings-config-panels";
      tabOps.appendChild(configPanels);
    }

    return { tabOps, subtabsBar, configPanels };
  }

  function renderSubtabsBar(subtabsBar) {
    subtabsBar.innerHTML = "";
    const row = document.createElement("div");
    row.className = "rb-subtabs";
    SUBTABS.forEach((tab) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "rb-subtab-btn" + (state.activeSubtab === tab.id ? " active" : "");
      btn.dataset.subtab = tab.id;
      btn.textContent = tab.label;
      btn.addEventListener("click", () => {
        state.activeSubtab = tab.id;
        if (tab.id === "ai-prompts") {
          let triggeredLoad = false;
          if (!state.loaded && !state.loading) {
            triggeredLoad = true;
            loadSettings();
          }
          if (!state.promptsLoaded && !state.promptsLoading) {
            triggeredLoad = true;
            loadPrompts();
          }
          if (!triggeredLoad) {
            render();
          }
        } else if (!state.loaded && !state.loading) {
          loadSettings();
        } else {
          render();
          if (tab.id === "system-scheduler" && !state.schedulerStatus && !state.schedulerLoading) {
            runSchedulerAction("status", { silent: true });
          }
        }
      });
      row.appendChild(btn);
    });
    subtabsBar.appendChild(row);
    window.PauseResume?.bindResponsiveRow?.(row, { mode: "priority-nav" });
  }

  function renderSystemScheduler(container, s) {
    const dash = (s.dashboard = s.dashboard || {});
    const dashCard = createFieldGroup("Dashboard Server");
    const allowedHosts = (state.lockedSafety &&
      state.lockedSafety["dashboard.allowed_hosts"]) || ["127.0.0.1", "localhost"];
    addSelectField(
      dashCard.stack,
      "Host (Loopback Only)",
      dash.host || "127.0.0.1",
      allowedHosts,
      (v) => {
        dash.host = v;
      }
    );
    addTextField(
      dashCard.stack,
      "Port",
      dash.port,
      (v) => {
        dash.port = parseIntOr(v, 8765);
      },
      { type: "number", min: 1024, max: 65535 }
    );
    addCheckboxField(
      dashCard.stack,
      "Auto Open Browser",
      dash.auto_open_browser,
      (c) => {
        dash.auto_open_browser = c;
      }
    );
    addInlineNotice(
      dashCard.panelBody,
      state.notices.dashboard ||
        "Host/port changes take effect on next dashboard restart."
    );
    container.appendChild(dashCard.section);

    const pipe = (s.pipeline = s.pipeline || {});
    const maint = (s.maintenance = s.maintenance || {});
    const pathsCard = createFieldGroup(
      "Pipeline Execution & Paths",
      "Control lockfile, digest, backup, and rotating log paths."
    );
    addTextField(pathsCard.stack, "Lockfile Path", pipe.lockfile_path, (v) => {
      pipe.lockfile_path = v.trim();
    });
    addTextField(pathsCard.stack, "Digest Directory", pipe.digest_dir, (v) => {
      pipe.digest_dir = v.trim();
    });
    addTextField(pathsCard.stack, "Backup Dir", maint.backup_dir, (v) => {
      maint.backup_dir = v.trim();
    });
    addTextField(pathsCard.stack, "Log Dir", maint.log_dir, (v) => {
      maint.log_dir = v.trim();
    });
    addTextField(
      pathsCard.stack,
      "Log Max Bytes",
      maint.log_max_bytes,
      (v) => {
        maint.log_max_bytes = parseIntOr(v, 2097152);
      },
      { type: "number", min: 1024 }
    );
    addTextField(
      pathsCard.stack,
      "Log Backup Count",
      maint.log_backup_count,
      (v) => {
        maint.log_backup_count = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(pathsCard.section);

    const sched = (s.scheduler = s.scheduler || {});
    const schedCard = createFieldGroup("Windows Task Scheduler");
    addTextField(schedCard.stack, "Task Name", sched.task_name, (v) => {
      sched.task_name = v.trim();
    });
    addTextField(
      schedCard.stack,
      "Run Time (24h HH:MM)",
      sched.run_time,
      (v) => {
        sched.run_time = v.trim();
      },
      { placeholder: "08:00" }
    );
    addTextField(schedCard.stack, "Default Args", sched.default_args, (v) => {
      sched.default_args = v.trim();
    });
    addInlineNotice(
      schedCard.panelBody,
      state.notices.scheduler ||
        "Run setup_scheduler.bat --install after changing scheduler settings."
    );

    const schedPanel = document.createElement("div");
    schedPanel.className = "settings-scheduler-panel";

    const schedActions = document.createElement("div");
    schedActions.className = "action-buttons";

    const statusBtn = document.createElement("button");
    statusBtn.type = "button";
    statusBtn.id = "scheduler-check-status-btn";
    statusBtn.className = "btn btn-secondary btn-sm";
    statusBtn.textContent = "Check Status";
    statusBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "status" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(statusBtn, true);
    }
    statusBtn.addEventListener("click", () => runSchedulerAction("status"));

    const enableBtn = document.createElement("button");
    enableBtn.type = "button";
    enableBtn.id = "scheduler-enable-btn";
    enableBtn.className = "btn btn-primary btn-sm";
    enableBtn.textContent = "Enable Schedule";
    enableBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "install" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(enableBtn, true);
    }
    enableBtn.addEventListener("click", () => runSchedulerAction("install"));

    const disableBtn = document.createElement("button");
    disableBtn.type = "button";
    disableBtn.id = "scheduler-disable-btn";
    disableBtn.className = "btn btn-danger btn-sm";
    disableBtn.textContent = "Disable Schedule";
    disableBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "uninstall" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(disableBtn, true);
    }
    disableBtn.addEventListener("click", () => runSchedulerAction("uninstall"));

    schedActions.appendChild(statusBtn);
    schedActions.appendChild(enableBtn);
    schedActions.appendChild(disableBtn);
    schedPanel.appendChild(schedActions);

    const statusBox = document.createElement("div");
    statusBox.id = "scheduler-live-status";
    statusBox.className = "settings-scheduler-status mono";
    statusBox.textContent = formatSchedulerStatus(state.schedulerStatus);
    schedPanel.appendChild(statusBox);

    schedCard.panelBody.appendChild(schedPanel);
    container.appendChild(schedCard.section);
  }

  function formatSchedulerStatus(res) {
    if (state.schedulerLoading) {
      return "Checking Windows Task Scheduler...";
    }
    if (!res) {
      return "Status not checked yet. Click 'Check Status' to query Windows Task Scheduler.";
    }
    if (res.error) {
      return `Scheduler check error: ${res.error}`;
    }
    const parts = [];
    if (typeof res.installed === "boolean") {
      parts.push(`Installed: ${res.installed ? "Yes" : "No"}`);
    } else if (typeof res.enabled === "boolean") {
      parts.push(`Enabled: ${res.enabled ? "Yes" : "No"}`);
    }
    if (res.task_name) parts.push(`Task: ${res.task_name}`);
    if (res.run_time) parts.push(`Time: ${res.run_time}`);
    if (res.returncode !== undefined && res.returncode !== null) {
      parts.push(`Exit: ${res.returncode}`);
    }
    const summary = parts.join(" | ");
    const detail = (res.message || res.stdout || res.stderr || "").trim();
    return [summary, detail].filter(Boolean).join("\n") || "Scheduler status updated.";
  }

  async function runSchedulerAction(action, opts = {}) {
    if (state.schedulerLoading) return;
    state.schedulerLoading = true;
    state.schedulerAction = action;
    if (!opts.silent) render();

    try {
      const endpoint =
        action === "install"
          ? "/api/ops/scheduler/install"
          : action === "uninstall"
            ? "/api/ops/scheduler/uninstall"
            : "/api/ops/scheduler/status";
      const method = action === "status" ? "GET" : "POST";
      const data = await apiFetch(endpoint, { method });
      state.schedulerStatus = data || {};
      if (!opts.silent) {
        const msg =
          data?.message ||
          (action === "install"
            ? "Windows daily schedule enabled."
            : action === "uninstall"
              ? "Windows daily schedule disabled."
              : "Scheduler status refreshed.");
        showToast(msg, data?.ok === false ? "error" : "success");
      }
    } catch (err) {
      state.schedulerStatus = { error: err.message || String(err) };
      if (!opts.silent) {
        showToast(`Scheduler ${action} failed: ${err.message}`, "error");
      }
    } finally {
      state.schedulerLoading = false;
      state.schedulerAction = null;
      render();
    }
  }

  async function loadPrompts() {
    if (state.promptsLoading) return;
    state.promptsLoading = true;
    state.promptsError = null;
    render();

    try {
      const data = await apiFetch("/api/settings/prompts");
      state.prompts = normalizePromptsResponse(data).map((item) => ({
        ...item,
        draftContent: item.content ?? "",
        saving: false,
        resetting: false,
        statusMsg: "",
        statusKind: "",
      }));
      state.promptsLoaded = true;
    } catch (err) {
      state.promptsError = err.message || String(err);
    } finally {
      state.promptsLoading = false;
      render();
    }
  }

  function renderAiPrompts(container) {
    const warnBanner = document.createElement("div");
    warnBanner.className = "danger-zone-warning";
    warnBanner.style.marginBottom = "12px";
    warnBanner.setAttribute("role", "alert");
    warnBanner.textContent =
      "WARNING: These instructions are sent as prompts to your AI agent. Modifying them may increase token usage and cause other unexpected and possibly very bad effects. Be careful making changes in this section!";
    container.appendChild(warnBanner);

    if (state.promptsLoading && !state.prompts.length) {
      const loading = document.createElement("p");
      loading.className = "settings-loading";
      loading.textContent = "Loading AI instructions...";
      container.appendChild(loading);
      return;
    }

    if (state.promptsError) {
      const errBox = document.createElement("div");
      errBox.className = "settings-banner settings-banner-error";
      errBox.textContent = `Failed to load AI instructions: ${state.promptsError}`;
      container.appendChild(errBox);
    }

    if (!state.prompts.length) {
      const empty = document.createElement("p");
      empty.className = "settings-loading";
      empty.textContent = "No AI instruction prompts available.";
      container.appendChild(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "settings-prompts-list";

    state.prompts.forEach((item) => {
      const key = String(item.key || "");
      const card = document.createElement("section");
      card.className = "card settings-prompt-card";
      card.dataset.promptKey = key;

      const header = document.createElement("div");
      header.className = "card-header";

      const titleWrap = document.createElement("div");
      const h2 = document.createElement("h2");
      h2.textContent = item.label || item.title || key;
      titleWrap.appendChild(h2);
      if (item.description) {
        const desc = document.createElement("p");
        desc.className = "card-subtitle muted";
        desc.textContent = item.description;
        titleWrap.appendChild(desc);
      }

      const metaWrap = document.createElement("div");
      metaWrap.className = "settings-prompt-header-meta";

      const keyBadge = document.createElement("span");
      keyBadge.className = "badge badge-neutral mono";
      keyBadge.textContent = key;
      metaWrap.appendChild(keyBadge);

      const isOverride = Boolean(item.is_override || item.is_custom);
      const modeBadge = document.createElement("span");
      modeBadge.className = isOverride ? "badge badge-accent" : "badge badge-neutral";
      modeBadge.textContent = isOverride ? "Customized" : "Default";
      metaWrap.appendChild(modeBadge);

      header.appendChild(titleWrap);
      header.appendChild(metaWrap);
      card.appendChild(header);

      const body = document.createElement("div");
      body.className = "rb-panel-body";

      const textarea = document.createElement("textarea");
      textarea.className = "mono settings-prompt-textarea";
      textarea.value = item.draftContent ?? item.content ?? "";
      textarea.addEventListener("input", () => {
        item.draftContent = textarea.value;
      });
      body.appendChild(textarea);

      const actions = document.createElement("div");
      actions.className = "action-buttons";

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-primary btn-sm";
      saveBtn.textContent = item.saving ? "Saving..." : "Save";
      saveBtn.disabled = Boolean(item.saving || item.resetting);
      if (item.saving && typeof pr().setButtonLoading === "function") {
        pr().setButtonLoading(saveBtn, true, "Saving...");
      }
      saveBtn.addEventListener("click", async () => {
        item.saving = true;
        item.statusMsg = "";
        render();
        try {
          const res = await apiFetch(`/api/settings/prompts/${encodeURIComponent(key)}`, {
            method: "PUT",
            body: JSON.stringify({ content: item.draftContent ?? "" }),
          });
          const nextContent =
            res?.content ?? res?.prompt?.content ?? item.draftContent ?? "";
          item.content = nextContent;
          item.draftContent = nextContent;
          item.is_override = true;
          item.statusMsg = "Saved custom instruction override.";
          item.statusKind = "success";
          showToast(`Saved instruction '${key}'.`, "success");
          window.dispatchEvent(new CustomEvent("pr:prompts-updated"));
        } catch (err) {
          item.statusMsg = `Save failed: ${err.message}`;
          item.statusKind = "error";
          showToast(`Save instruction failed: ${err.message}`, "error");
        } finally {
          item.saving = false;
          render();
        }
      });

      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "btn btn-warn btn-sm";
      resetBtn.textContent = item.resetting ? "Resetting..." : "Reset to Default";
      resetBtn.disabled = Boolean(item.saving || item.resetting);
      if (item.resetting && typeof pr().setButtonLoading === "function") {
        pr().setButtonLoading(resetBtn, true, "Resetting...");
      }
      resetBtn.addEventListener("click", async () => {
        if (!window.confirm(`Reset '${item.label || key}' back to the built-in default?`)) {
          return;
        }
        item.resetting = true;
        item.statusMsg = "";
        render();
        try {
          const res = await apiFetch(
            `/api/settings/prompts/${encodeURIComponent(key)}/reset`,
            { method: "POST" }
          );
          const nextContent =
            res?.content ?? res?.default_content ?? res?.prompt?.content ?? item.content ?? "";
          item.content = nextContent;
          item.draftContent = nextContent;
          item.is_override = false;
          item.statusMsg = "Reset to built-in default.";
          item.statusKind = "success";
          showToast(`Reset instruction '${key}' to default.`, "success");
          window.dispatchEvent(new CustomEvent("pr:prompts-updated"));
        } catch (err) {
          item.statusMsg = `Reset failed: ${err.message}`;
          item.statusKind = "error";
          showToast(`Reset instruction failed: ${err.message}`, "error");
        } finally {
          item.resetting = false;
          render();
        }
      });

      actions.appendChild(saveBtn);
      actions.appendChild(resetBtn);
      body.appendChild(actions);

      if (item.statusMsg) {
        const statusEl = document.createElement("p");
        statusEl.className =
          "settings-prompt-status mono " +
          (item.statusKind === "error" ? "danger-zone-subtitle" : "muted");
        statusEl.textContent = item.statusMsg;
        body.appendChild(statusEl);
      }

      card.appendChild(body);
      list.appendChild(card);
    });

    container.appendChild(list);
  }

  async function saveSettings() {
    if (!state.settings || state.saving) return;
    state.saving = true;
    render();

    try {
      const payload = deepClone(state.settings);
      const data = await apiFetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.settings = deepClone(data.settings || payload);
      state.lockedSafety = data.locked_safety || state.lockedSafety;
      state.notices = data.notices || state.notices;
      showToast(
        "Settings saved to settings.yaml and applied to dashboard actions.",
        "success"
      );
      window.dispatchEvent(new CustomEvent("pr:settings-saved", { detail: { source: "settings-tab" } }));
    } catch (err) {
      showToast(`Settings save failed: ${err.message || String(err)}`, "error");
    } finally {
      state.saving = false;
      render();
    }
  }

  async function loadSettings() {
    if (state.loading) return;
    state.loading = true;
    state.loadError = null;
    render();
    try {
      const data = await apiFetch("/api/settings");
      state.settings = deepClone(data.settings || {});
      state.lockedSafety = data.locked_safety || null;
      state.notices = data.notices || state.notices;
      state.loaded = true;
    } catch (err) {
      state.loadError = err.message || String(err);
      showToast(`Failed to load settings: ${state.loadError}`, "error");
    } finally {
      state.loading = false;
      render();
    }
  }

  function appendStickySaveBar(configPanels) {
    const stickyBar = document.createElement("div");
    stickyBar.className = "settings-sticky-save-bar";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "settings-save-btn";
    saveBtn.className = "btn btn-primary";
    saveBtn.disabled = state.saving;
    saveBtn.textContent = state.saving ? "Saving..." : "Save";
    if (state.saving && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(saveBtn, true, "Saving...");
    }
    saveBtn.addEventListener("click", saveSettings);
    stickyBar.appendChild(saveBtn);
    configPanels.appendChild(stickyBar);
  }

  function render() {
    const els = ensureContainers();
    if (!els) return;
    const { subtabsBar, configPanels } = els;

    renderSubtabsBar(subtabsBar);

    configPanels.style.display = "";
    configPanels.innerHTML = "";

    if (state.activeSubtab === "ai-prompts") {
      const body = document.createElement("div");
      body.className = "settings-config-body";
      if (state.loading && !state.settings) {
        const loading = document.createElement("p");
        loading.className = "settings-loading";
        loading.textContent = "Loading settings...";
        body.appendChild(loading);
      } else if (state.settings) {
        renderAiSettingsConfig(body, state.settings);
      } else if (state.loadError) {
        const empty = document.createElement("p");
        empty.className = "settings-loading";
        empty.textContent = `Failed to load settings: ${state.loadError}`;
        body.appendChild(empty);
      }
      renderAiPrompts(body);
      configPanels.appendChild(body);
      if (state.settings) {
        appendStickySaveBar(configPanels);
      }
      return;
    }

    if (state.loading && !state.settings) {
      const loading = document.createElement("p");
      loading.className = "settings-loading";
      loading.textContent = "Loading settings...";
      configPanels.appendChild(loading);
      return;
    }

    if (!state.settings) {
      const empty = document.createElement("p");
      empty.className = "settings-loading";
      empty.textContent = state.loadError
        ? `Failed to load settings: ${state.loadError}`
        : "Settings unavailable.";
      configPanels.appendChild(empty);
      return;
    }

    const body = document.createElement("div");
    body.className = "settings-config-body";
    if (state.activeSubtab === "ai-pipeline") {
      renderAiPipeline(body, state.settings);
    } else if (state.activeSubtab === "browser-assist") {
      renderBrowserAssist(body, state.settings);
    } else if (state.activeSubtab === "detection-phrases") {
      renderDetectionPhrases(body, state.settings);
    } else if (state.activeSubtab === "system-scheduler") {
      renderSystemScheduler(body, state.settings);
    }
    configPanels.appendChild(body);
    appendStickySaveBar(configPanels);
  }

  window.addEventListener("pause-resume:tab", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "ops") {
      render();
      if (!state.loaded && !state.loading) {
        loadSettings();
      }
      if (state.activeSubtab === "ai-prompts") {
        if (!state.promptsLoaded && !state.promptsLoading) {
          loadPrompts();
        }
      } else if (
        state.activeSubtab === "system-scheduler" &&
        !state.schedulerStatus &&
        !state.schedulerLoading
      ) {
        runSchedulerAction("status", { silent: true });
      }
    }
  });

  window.addEventListener("pause-resume:refresh", () => {
    loadSettings();
    if (state.activeSubtab === "ai-prompts") {
      loadPrompts();
    } else if (state.activeSubtab === "system-scheduler") {
      runSchedulerAction("status", { silent: true });
    }
  });

  window.addEventListener("pr:settings-saved", (ev) => {
    if (ev && ev.detail && ev.detail.source === "settings-tab") return;
    loadSettings();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", render);
  } else {
    render();
  }
})();
