(function () {
  "use strict";

  const state = {
    pollTimer: null,
    historyTimer: null,
    pollInFlight: false,
    wasRunning: false,
    lastTaskId: null,
    currentTaskId: null,
    currentLogId: null,
    currentLineCount: 0,
    clearedTaskId: null,
    clearedLineCount: 0,
    selectedLogId: null,
    userSelectedLog: false,
    historyLogs: [],
    backups: [],
    healthChecks: null,
  };

  function pr() {
    return window.PauseResume || {};
  }

  function el(id) {
    return typeof pr().el === "function" ? pr().el(id) : document.getElementById(id);
  }

  function apiFetch(url, options) {
    if (typeof pr().apiFetch === "function") {
      return pr().apiFetch(url, options);
    }
    return fetch(url, options).then(async (resp) => {
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      return data;
    });
  }

  function showToast(msg, kind) {
    if (typeof pr().showToast === "function") {
      pr().showToast(msg, kind);
    }
  }

  async function withButtonSpinner(btn, fn) {
    if (typeof pr().withButtonSpinner === "function") {
      return pr().withButtonSpinner(btn, fn);
    }
    if (!btn) {
      return fn();
    }
    const prevDisabled = Boolean(btn.disabled);
    btn.disabled = true;
    const spinner = document.createElement("span");
    spinner.className = "btn-spinner";
    spinner.setAttribute("aria-hidden", "true");
    btn.insertBefore(spinner, btn.firstChild);
    try {
      return await fn();
    } finally {
      spinner.remove();
      btn.disabled = prevDisabled;
    }
  }

  function formatTimestamp(iso) {
    if (typeof pr().formatTimestamp === "function") {
      return pr().formatTimestamp(iso);
    }
    if (!iso) return "-";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
  }

  function formatBytes(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return "-";
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function isDryRun() {
    return Boolean(el("ops-dry-run-toggle")?.checked);
  }

  function setActionStatus(msg) {
    const node = el("ops-action-status-msg");
    if (node) {
      node.textContent = msg || "";
    }
  }

  function taskStatusBadgeClass(status) {
    switch (status) {
      case "running":
        return "badge badge-accent";
      case "completed":
        return "badge badge-success";
      case "cancelled":
        return "badge badge-warn";
      case "failed":
        return "badge badge-danger";
      default:
        return "badge badge-neutral";
    }
  }

  function renderLogTerminal({
    id,
    name,
    status,
    running,
    startedAt,
    finishedAt,
    exitCode,
    lines,
    emptyMessage,
  }) {
    const badge = el("ops-task-status-badge");
    const nameEl = el("ops-task-name");
    const metaEl = el("ops-task-meta");
    const logsEl = el("ops-task-logs");
    if (!badge || !nameEl || !metaEl || !logsEl) return;

    badge.className = taskStatusBadgeClass(status);
    badge.textContent = status;
    nameEl.textContent = name || (running ? "Running task..." : "No active task");

    const metaParts = [];
    if (id) metaParts.push(`ID: ${id}`);
    if (startedAt) metaParts.push(`Started: ${formatTimestamp(startedAt)}`);
    if (finishedAt && !running) metaParts.push(`Finished: ${formatTimestamp(finishedAt)}`);
    if (exitCode !== null && exitCode !== undefined) {
      metaParts.push(`Exit: ${exitCode}`);
    }
    metaEl.textContent = metaParts.join(" | ");

    const safeLines = Array.isArray(lines) ? lines : [];
    const viewKey = id || null;
    if (viewKey !== state.clearedTaskId) {
      state.clearedTaskId = viewKey;
      state.clearedLineCount = 0;
    }
    state.currentTaskId = viewKey;
    state.currentLineCount = safeLines.length;

    const visibleLines =
      state.clearedLineCount > 0 ? safeLines.slice(state.clearedLineCount) : safeLines;

    const wasNearBottom =
      logsEl.scrollHeight - logsEl.scrollTop - logsEl.clientHeight < 28;
    if (visibleLines.length) {
      logsEl.textContent = visibleLines.join("\n");
    } else if (running) {
      logsEl.textContent =
        state.clearedLineCount > 0
          ? "Logs cleared. Waiting for new output..."
          : "Waiting for output...";
    } else if (state.clearedLineCount > 0 && safeLines.length > 0) {
      logsEl.textContent = "Logs cleared.";
    } else {
      logsEl.textContent =
        emptyMessage || "No active task. Start an operation below to stream live output.";
    }
    if (wasNearBottom || running) {
      logsEl.scrollTop = logsEl.scrollHeight;
    }
  }

  function renderTaskState(task) {
    const stopBtn = el("ops-task-stop-btn");
    const status = String(task?.status || (task?.running ? "running" : "idle"));
    const running = Boolean(task?.running || status === "running");
    if (stopBtn) stopBtn.disabled = !running;
    state.currentLogId = task?.log_id || null;

    if (running && (!state.userSelectedLog || state.selectedLogId === task?.log_id)) {
      state.selectedLogId = task?.log_id || state.selectedLogId;
      renderLogTerminal({
        id: task?.log_id || task?.task_id || null,
        name: task?.name,
        status,
        running: true,
        startedAt: task?.started_at,
        finishedAt: null,
        exitCode: task?.exit_code,
        lines: task?.lines,
      });
      return;
    }

    if (!state.selectedLogId && !state.historyLogs.length) {
      renderLogTerminal({
        id: task?.log_id || task?.task_id || null,
        name: task?.name,
        status,
        running,
        startedAt: task?.started_at,
        finishedAt: null,
        exitCode: task?.exit_code,
        lines: task?.lines,
      });
    }
  }

  function renderHistoryList() {
    const listEl = el("ops-log-history-list");
    const countEl = el("ops-log-history-count");
    if (countEl) countEl.textContent = String(state.historyLogs.length);
    if (!listEl) return;

    listEl.innerHTML = "";
    if (!state.historyLogs.length) {
      const empty = document.createElement("div");
      empty.className = "ops-log-empty muted";
      empty.textContent = "No actions recorded yet.";
      listEl.appendChild(empty);
      return;
    }

    for (const entry of state.historyLogs) {
      const btn = document.createElement("button");
      btn.type = "button";
      const isActive = entry.id === state.selectedLogId;
      btn.className = `ops-log-item${isActive ? " active" : ""}`;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", isActive ? "true" : "false");
      btn.dataset.logId = entry.id;

      const top = document.createElement("div");
      top.className = "ops-log-item-top";

      const labelWrap = document.createElement("span");
      labelWrap.className = "ops-log-item-label-wrap";

      const dot = document.createElement("span");
      const st = String(entry.status || "completed").toLowerCase();
      dot.className = `ops-log-dot ${st}`;
      labelWrap.appendChild(dot);

      const label = document.createElement("span");
      label.className = "ops-log-item-label";
      label.textContent = entry.label || entry.name || "Action";
      labelWrap.appendChild(label);

      const badge = document.createElement("span");
      badge.className = taskStatusBadgeClass(st);
      badge.textContent = st;

      top.appendChild(labelWrap);
      top.appendChild(badge);

      const meta = document.createElement("div");
      meta.className = "ops-log-item-meta mono";
      const timeSpan = document.createElement("span");
      timeSpan.textContent = formatTimestamp(entry.started_at);
      const countSpan = document.createElement("span");
      countSpan.textContent = `${Number(entry.line_count ?? 0)}L`;
      meta.appendChild(timeSpan);
      meta.appendChild(countSpan);

      btn.appendChild(top);
      btn.appendChild(meta);
      btn.addEventListener("click", () => {
        selectHistoryLog(entry.id, true);
      });
      listEl.appendChild(btn);
    }
  }

  async function selectHistoryLog(logId, fromUser) {
    if (!logId) return;
    state.selectedLogId = logId;
    if (fromUser) {
      state.userSelectedLog = true;
    }
    renderHistoryList();
    try {
      const entry = await apiFetch(`/api/ops/tasks/history/${encodeURIComponent(logId)}`);
      if (state.selectedLogId !== logId) return;
      const st = String(entry?.status || "completed").toLowerCase();
      renderLogTerminal({
        id: entry?.id,
        name: entry?.label || entry?.name,
        status: st,
        running: st === "running",
        startedAt: entry?.started_at,
        finishedAt: entry?.finished_at,
        exitCode: entry?.exit_code,
        lines: entry?.lines,
        emptyMessage: "No output lines recorded for this action.",
      });
    } catch (_) {
      // Ignore transient fetch errors when selecting an entry
    }
  }

  async function loadTaskHistory() {
    try {
      const data = await apiFetch("/api/ops/tasks/history");
      const logs = Array.isArray(data?.logs) ? data.logs : [];
      state.historyLogs = logs;

      const hasSelected = logs.some((item) => item.id === state.selectedLogId);
      if (!hasSelected) {
        state.userSelectedLog = false;
        state.selectedLogId = null;
      }

      if (!state.userSelectedLog && logs.length) {
        const runningEntry = logs.find((item) => item.status === "running");
        const targetId = runningEntry ? runningEntry.id : logs[0].id;
        if (targetId && targetId !== state.selectedLogId) {
          state.selectedLogId = targetId;
        }
      }

      renderHistoryList();
      if (
        state.selectedLogId &&
        !(state.wasRunning && state.selectedLogId === state.currentLogId)
      ) {
        await selectHistoryLog(state.selectedLogId, false);
      }
    } catch (_) {
      // Ignore history polling errors
    }
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function scheduleNextPoll() {
    stopPolling();
    state.pollTimer = window.setTimeout(() => {
      pollCurrentTask();
    }, 1200);
  }

  function scheduleHistoryRefresh() {
    if (state.historyTimer !== null) {
      window.clearTimeout(state.historyTimer);
      state.historyTimer = null;
    }
    if (!el("tab-operations")?.classList.contains("active")) return;
    state.historyTimer = window.setTimeout(async () => {
      await loadTaskHistory();
      scheduleHistoryRefresh();
    }, 5000);
  }

  async function refreshAfterTaskCompletion() {
    const calls = [loadTaskHistory(), loadBackups()];
    if (typeof pr().loadSummary === "function") calls.push(pr().loadSummary());
    if (typeof pr().loadJobs === "function") calls.push(pr().loadJobs());
    if (typeof pr().loadBoards === "function") calls.push(pr().loadBoards());
    if (typeof pr().loadAnalytics === "function") calls.push(pr().loadAnalytics());
    await Promise.allSettled(calls);
  }

  async function pollCurrentTask() {
    if (state.pollInFlight) return;
    state.pollInFlight = true;
    try {
      const task = await apiFetch("/api/ops/tasks/current");
      renderTaskState(task);
      const running = Boolean(task?.running || task?.status === "running");
      if (running) {
        state.wasRunning = true;
        state.lastTaskId = task?.task_id || state.lastTaskId;
        await loadTaskHistory();
        scheduleNextPoll();
      } else {
        stopPolling();
        if (state.wasRunning) {
          state.wasRunning = false;
          const label = task?.name || "Task";
          const st = task?.status || "finished";
          const kind = st === "completed" ? "success" : st === "failed" ? "error" : "info";
          showToast(`${label} ${st}.`, kind);
          window.dispatchEvent(new CustomEvent("pr:ai-task-done", { detail: { task: label } }));
          await refreshAfterTaskCompletion();
        } else {
          await loadTaskHistory();
        }
      }
    } catch (_) {
      stopPolling();
    } finally {
      state.pollInFlight = false;
    }
  }

  async function handleTaskLaunchResponse(res, fallbackLabel) {
    const msg = res?.message || `${fallbackLabel} started.`;
    setActionStatus(msg);
    if (res?.task_id) {
      state.wasRunning = true;
      state.userSelectedLog = false;
      state.lastTaskId = res.task_id;
      showToast(msg, "success");
      await pollCurrentTask();
    } else {
      showToast(msg, "success");
      await loadTaskHistory();
    }
  }

  function renderHealthChecks(data) {
    const list = el("ops-health-check-list");
    if (!list) return;
    list.innerHTML = "";

    const checks = Array.isArray(data?.checks) ? data.checks : [];
    if (!checks.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No health checks returned.";
      list.appendChild(p);
      return;
    }

    for (const chk of checks) {
      const row = document.createElement("div");
      row.className = "ops-health-item";

      const main = document.createElement("div");
      main.className = "ops-health-main";

      const name = document.createElement("span");
      name.className = "ops-health-name";
      name.textContent = chk.name || "Check";
      main.appendChild(name);

      if (chk.detail) {
        const detail = document.createElement("span");
        detail.className = "ops-health-detail mono";
        detail.textContent = chk.detail;
        main.appendChild(detail);
      }

      const st = String(chk.status || "ok").toLowerCase();
      const badge = document.createElement("span");
      badge.className =
        st === "error"
          ? "badge badge-danger"
          : st === "warn"
            ? "badge badge-warn"
            : "badge badge-success";
      badge.textContent = st.toUpperCase();

      row.appendChild(main);
      row.appendChild(badge);
      list.appendChild(row);
    }
  }

  function renderBackupsTable(backups) {
    const tbody = el("ops-backups-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";

    if (!backups.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-cell";
      td.textContent = "No database backups found in data/backups/.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const item of backups) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      tdName.className = "mono";
      tdName.textContent = item.filename || "";
      tr.appendChild(tdName);

      const tdSize = document.createElement("td");
      tdSize.className = "mono";
      tdSize.textContent = formatBytes(item.size_bytes);
      tr.appendChild(tdSize);

      const tdMod = document.createElement("td");
      tdMod.className = "mono";
      tdMod.textContent = formatTimestamp(item.modified_at);
      tr.appendChild(tdMod);

      const tdAction = document.createElement("td");
      const actionsWrap = document.createElement("div");
      actionsWrap.className = "action-buttons";

      const restoreBtn = document.createElement("button");
      restoreBtn.type = "button";
      restoreBtn.className = "btn btn-warn btn-sm";
      restoreBtn.textContent = "Restore";
      restoreBtn.addEventListener("click", () => restoreBackup(item.filename, restoreBtn));
      actionsWrap.appendChild(restoreBtn);

      const deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.className = "btn btn-danger btn-sm";
      deleteBtn.textContent = "Delete";
      deleteBtn.addEventListener("click", () => deleteBackup(item.filename, deleteBtn));
      actionsWrap.appendChild(deleteBtn);

      tdAction.appendChild(actionsWrap);
      tr.appendChild(tdAction);

      tbody.appendChild(tr);
    }
  }

  async function loadBackups() {
    const tbody = el("ops-backups-tbody");
    try {
      const data = await apiFetch("/api/ops/backups");
      const backups = Array.isArray(data?.backups) ? data.backups : [];
      state.backups = backups;
      renderBackupsTable(backups);
    } catch (err) {
      if (tbody) {
        tbody.innerHTML = "";
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 4;
        td.className = "empty-cell";
        td.textContent = `Could not load backups: ${err.message}`;
        tr.appendChild(td);
        tbody.appendChild(tr);
      }
    }
  }

  async function restoreBackup(filename, btn) {
    if (!filename) return;
    const confirmed = window.confirm(
      `Restore database from "${filename}"?\n\nA safety backup of the current database will be created first before replacing data/jobs.db.`
    );
    if (!confirmed) return;

    await withButtonSpinner(btn, async () => {
      try {
        const res = await apiFetch("/api/ops/backups/restore", {
          method: "POST",
          body: JSON.stringify({ filename }),
        });
        const safety = res?.safety_backup ? ` (safety backup: ${res.safety_backup})` : "";
        const msg = `Restored ${res?.restored || filename}${safety}.`;
        const statusEl = el("backup-status-msg");
        if (statusEl) statusEl.textContent = msg;
        showToast(msg, "success");

        const refreshes = [loadBackups(), loadTaskHistory()];
        if (typeof pr().loadSummary === "function") refreshes.push(pr().loadSummary());
        if (typeof pr().loadJobs === "function") refreshes.push(pr().loadJobs());
        if (typeof pr().loadBoards === "function") refreshes.push(pr().loadBoards());
        if (typeof pr().loadVault === "function") refreshes.push(pr().loadVault());
        if (typeof pr().loadAnalytics === "function") refreshes.push(pr().loadAnalytics());
        await Promise.allSettled(refreshes);
      } catch (err) {
        showToast(`Restore failed: ${err.message}`, "error");
        await loadTaskHistory();
      }
    });
  }

  async function deleteBackup(filename, btn) {
    if (!filename) return;
    const confirmed = window.confirm(
      `Delete backup "${filename}"?\n\nThis permanently removes the backup file from data/backups/.`
    );
    if (!confirmed) return;

    await withButtonSpinner(btn, async () => {
      try {
        await apiFetch(`/api/ops/backups/${encodeURIComponent(filename)}`, {
          method: "DELETE",
        });
        const msg = `Deleted backup ${filename}.`;
        const statusEl = el("backup-status-msg");
        if (statusEl) statusEl.textContent = msg;
        showToast(msg, "success");
        await Promise.allSettled([loadBackups(), loadTaskHistory()]);
      } catch (err) {
        showToast(`Delete backup failed: ${err.message}`, "error");
        await loadTaskHistory();
      }
    });
  }

  function bindDangerZone() {
    const dangerResetIds = [
      "reset-pipeline-data-btn",
      "reset-pipeline-metadata-btn",
      "reset-user-data-btn",
      "reset-answer-pool-btn",
    ];

    async function runDangerZoneReset(opts, triggerBtn) {
      if (!window.confirm(opts.confirmText)) return;
      const buttons = dangerResetIds.map((id) => el(id)).filter(Boolean);
      buttons.forEach((b) => {
        b.disabled = true;
      });
      const statusEl = el("danger-zone-status-msg");
      if (statusEl) {
        statusEl.textContent = opts.pendingText;
      }
      await withButtonSpinner(triggerBtn, async () => {
        try {
          const res = await apiFetch(opts.endpoint, {
            method: "POST",
            body: JSON.stringify({ confirm: true }),
          });
          const msg = opts.formatResult(res);
          const errList = Array.isArray(res?.errors) ? res.errors : [];
          if (statusEl) {
            statusEl.textContent = errList.length ? `${msg} Errors: ${errList.join("; ")}` : msg;
          }
          showToast(msg, errList.length ? "error" : "success");
          if (opts.clearSelection && typeof pr().clearJobSelection === "function") {
            pr().clearJobSelection();
          }
          const refreshes = [loadBackups(), loadTaskHistory()];
          if (typeof pr().loadSummary === "function") refreshes.push(pr().loadSummary());
          if (typeof pr().loadJobs === "function") refreshes.push(pr().loadJobs());
          if (typeof pr().loadBoards === "function") refreshes.push(pr().loadBoards());
          if (typeof pr().loadVault === "function") refreshes.push(pr().loadVault());
          if (typeof pr().loadAnalytics === "function") refreshes.push(pr().loadAnalytics());
          if (opts.refreshMeta) {
            if (typeof pr().loadFiltersMeta === "function") refreshes.push(pr().loadFiltersMeta());
            if (typeof pr().loadHome === "function") refreshes.push(pr().loadHome());
          }
          await Promise.allSettled(refreshes);
        } catch (err) {
          const errMsg = `${opts.label} failed: ${err.message}`;
          if (statusEl) {
            statusEl.textContent = errMsg;
          }
          showToast(errMsg, "error");
          await loadTaskHistory();
        } finally {
          buttons.forEach((b) => {
            b.disabled = false;
          });
        }
      });
    }

    const dangerConfigs = [
      {
        id: "reset-pipeline-data-btn",
        label: "Reset All Pipeline Data",
        endpoint: "/api/ops/reset/pipeline-data",
        pendingText: "Resetting all pipeline runtime data...",
        confirmText:
          "Reset All Pipeline Data?\n\nThis permanently deletes the SQLite DB, jobs, tailored resumes, backups, digests, logs, queues, and Answer Pool. Your user_data/ folder and browser profile will be kept.\n\nThis cannot be undone.",
        clearSelection: true,
        refreshMeta: false,
        formatResult: (res) => {
          const files = Array.isArray(res?.removed_files) ? res.removed_files.length : 0;
          const dirs = Array.isArray(res?.removed_dirs) ? res.removed_dirs.length : 0;
          return `Pipeline data reset complete: removed ${files} file(s) and ${dirs} directory(ies).`;
        },
      },
      {
        id: "reset-pipeline-metadata-btn",
        label: "Clear Pipeline Metadata",
        endpoint: "/api/ops/reset/pipeline-metadata",
        pendingText: "Clearing pipeline metadata...",
        confirmText:
          "Clear Pipeline Metadata?\n\nThis permanently clears discovery runs, pipeline runs, job events, failed board cache, tracked ATS boards, and company overrides. Jobs, Answer Pool, and user_data/ will be kept.\n\nThis cannot be undone.",
        clearSelection: false,
        refreshMeta: true,
        formatResult: (res) =>
          `Pipeline metadata cleared (${Number(res?.total_deleted ?? 0)} row(s) deleted).`,
      },
      {
        id: "reset-user-data-btn",
        label: "Clear All Data & User Data",
        endpoint: "/api/ops/reset/user-data",
        pendingText: "Clearing all pipeline data and user_data/...",
        confirmText:
          "Clear All Data & User Data?\n\nThis permanently wipes ALL pipeline runtime data AND deletes your user_data/ profile, config, filters, and resume bank, restoring blank template files.\n\nThis cannot be undone.",
        clearSelection: true,
        refreshMeta: true,
        formatResult: (res) => {
          const files = Array.isArray(res?.removed_files) ? res.removed_files.length : 0;
          const dirs = Array.isArray(res?.removed_dirs) ? res.removed_dirs.length : 0;
          const restored = Array.isArray(res?.restored_files) ? res.restored_files.length : 0;
          return `All data & user_data cleared: removed ${files} file(s), ${dirs} directory(ies), restored ${restored} template file(s).`;
        },
      },
      {
        id: "reset-answer-pool-btn",
        label: "Reset Answer Pool",
        endpoint: "/api/ops/reset/answer-pool",
        pendingText: "Resetting Answer Pool...",
        confirmText:
          "Reset Answer Pool?\n\nThis permanently deletes all saved Human and Auto entries in the Answer Pool. Jobs, pipeline metadata, and user_data/ will be kept.\n\nThis cannot be undone.",
        clearSelection: false,
        refreshMeta: false,
        formatResult: (res) =>
          `Answer Pool reset complete (${Number(res?.deleted_count ?? 0)} entry(ies) deleted).`,
      },
    ];

    for (const cfg of dangerConfigs) {
      const btn = el(cfg.id);
      if (btn) {
        btn.addEventListener("click", () => runDangerZoneReset(cfg, btn));
      }
    }
  }

  function bindOperationsEvents() {
    const runDailyBtn = el("run-daily-btn");
    if (runDailyBtn) {
      runDailyBtn.addEventListener("click", () =>
        withButtonSpinner(runDailyBtn, async () => {
          try {
            const res = await apiFetch("/api/ops/run-pipeline", {
              method: "POST",
              body: JSON.stringify({ dry_run: isDryRun() }),
            });
            await handleTaskLaunchResponse(res, "Daily pipeline");
          } catch (err) {
            showToast(`Run pipeline failed: ${err.message}`, "error");
          }
        })
      );
    }

    const discoverBtn = el("ops-discover-btn");
    if (discoverBtn) {
      discoverBtn.addEventListener("click", () =>
        withButtonSpinner(discoverBtn, async () => {
          const sourceMode = el("ops-discover-source")?.value || "all";
          try {
            const res = await apiFetch("/api/ops/discover", {
              method: "POST",
              body: JSON.stringify({
                source_mode: sourceMode,
                dry_run: isDryRun(),
              }),
            });
            await handleTaskLaunchResponse(res, `Discovery (${sourceMode})`);
          } catch (err) {
            showToast(`Discovery failed: ${err.message}`, "error");
          }
        })
      );
    }

    const prefilterBtn = el("ops-prefilter-btn");
    if (prefilterBtn) {
      prefilterBtn.addEventListener("click", () =>
        withButtonSpinner(prefilterBtn, async () => {
          try {
            const res = await apiFetch("/api/jobs/refilter", { method: "POST" });
            const passed = res?.passed ?? 0;
            const rejected = res?.rejected ?? 0;
            const staged = res?.staged ?? 0;
            const msg = `Pre-Filter complete: ${passed} passed, ${rejected} rejected, ${staged} staged.`;
            setActionStatus(msg);
            showToast(msg, "success");
            window.dispatchEvent(new CustomEvent("pr:refilter-done"));
            await refreshAfterTaskCompletion();
          } catch (err) {
            showToast(`Pre-Filter failed: ${err.message}`, "error");
          }
        })
      );
    }

    async function launchAiFilter(maxJobs, triggerBtn) {
      await withButtonSpinner(triggerBtn, async () => {
        try {
          const res = await apiFetch("/api/ops/ai-filter", {
            method: "POST",
            body: JSON.stringify({
              max_jobs: maxJobs,
              dry_run: isDryRun(),
            }),
          });
          await handleTaskLaunchResponse(res, `AI Fit Filter (${maxJobs})`);
        } catch (err) {
          showToast(`AI Fit Filtering failed: ${err.message}`, "error");
        }
      });
    }

    document.querySelectorAll("#ops-ai-filter-presets [data-ai-filter-max]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const raw = btn.dataset.aiFilterMax;
        const maxJobs = raw === "all" ? "all" : Number.parseInt(raw, 10);
        launchAiFilter(maxJobs, btn);
      });
    });

    const aiFilterCustomBtn = el("ops-ai-filter-custom-btn");
    if (aiFilterCustomBtn) {
      aiFilterCustomBtn.addEventListener("click", () => {
        const input = el("ops-ai-filter-custom-input");
        const val = Number.parseInt(input?.value || "", 10);
        if (!Number.isFinite(val) || val < 1) {
          showToast("Enter a valid positive integer for custom AI filter batch size.", "error");
          return;
        }
        launchAiFilter(val, aiFilterCustomBtn);
      });
    }

    async function launchBatchTailor(maxJobs, triggerBtn) {
      const includeUnfiltered = Boolean(el("ops-tailor-include-unfiltered")?.checked);
      await withButtonSpinner(triggerBtn, async () => {
        try {
          const res = await apiFetch("/api/ops/run-agent", {
            method: "POST",
            body: JSON.stringify({
              max_jobs: maxJobs,
              dry_run: isDryRun(),
              include_unfiltered: includeUnfiltered,
            }),
          });
          await handleTaskLaunchResponse(res, `Batch tailor (${maxJobs})`);
        } catch (err) {
          showToast(`Batch tailoring failed: ${err.message}`, "error");
        }
      });
    }

    document.querySelectorAll("#ops-tailor-presets [data-tailor-max]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const raw = btn.dataset.tailorMax;
        const maxJobs = raw === "all" ? "all" : Number.parseInt(raw, 10);
        launchBatchTailor(maxJobs, btn);
      });
    });

    const tailorCustomBtn = el("ops-tailor-custom-btn");
    if (tailorCustomBtn) {
      tailorCustomBtn.addEventListener("click", () => {
        const input = el("ops-tailor-custom-input");
        const val = Number.parseInt(input?.value || "", 10);
        if (!Number.isFinite(val) || val < 1) {
          showToast("Enter a valid positive integer for custom batch size.", "error");
          return;
        }
        launchBatchTailor(val, tailorCustomBtn);
      });
    }

    const batchApplyBtn = el("ops-batch-apply-btn");
    if (batchApplyBtn) {
      batchApplyBtn.addEventListener("click", () =>
        withButtonSpinner(batchApplyBtn, async () => {
          const limitVal = Number.parseInt(el("ops-batch-apply-limit")?.value || "5", 10);
          const tabsVal = Number.parseInt(el("ops-batch-apply-tabs")?.value || "3", 10);
          if (!Number.isFinite(limitVal) || limitVal < 1) {
            showToast("Job limit must be at least 1.", "error");
            return;
          }
          if (!Number.isFinite(tabsVal) || tabsVal < 1) {
            showToast("Parallel tabs must be at least 1.", "error");
            return;
          }
          try {
            const res = await apiFetch("/api/ops/batch-apply", {
              method: "POST",
              body: JSON.stringify({
                limit: limitVal,
                parallel_tabs: tabsVal,
                dry_run: isDryRun(),
              }),
            });
            await handleTaskLaunchResponse(res, "Batch apply");
          } catch (err) {
            showToast(`Batch apply failed: ${err.message}`, "error");
          }
        })
      );
    }

    async function launchMaintenance(taskName, btn) {
      await withButtonSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/ops/maintenance", {
            method: "POST",
            body: JSON.stringify({
              task: taskName,
              dry_run: isDryRun(),
            }),
          });
          if (res && "task_id" in res) {
            await handleTaskLaunchResponse(res, `Maintenance (${taskName})`);
          } else {
            const msg = `Maintenance complete: checked ${res?.links_checked ?? 0} links (${res?.links_closed ?? 0} closed), ghosted ${res?.ghosted_count ?? 0}.`;
            setActionStatus(msg);
            showToast(msg, "success");
            await refreshAfterTaskCompletion();
          }
        } catch (err) {
          showToast(`Maintenance failed: ${err.message}`, "error");
        }
      });
    }

    const maintAllBtn = el("run-maintenance-btn");
    if (maintAllBtn) {
      maintAllBtn.addEventListener("click", () => launchMaintenance("all", maintAllBtn));
    }
    document.querySelectorAll("[data-maint-task]").forEach((btn) => {
      btn.addEventListener("click", () => {
        launchMaintenance(btn.dataset.maintTask || "all", btn);
      });
    });

    const clearLogsBtn = el("ops-clear-logs-btn");
    if (clearLogsBtn) {
      clearLogsBtn.addEventListener("click", () => {
        state.clearedTaskId = state.currentTaskId;
        state.clearedLineCount = state.currentLineCount;
        const logsEl = el("ops-task-logs");
        if (logsEl) {
          logsEl.textContent =
            state.currentLineCount > 0
              ? "Logs cleared."
              : "No active task. Start an operation below to stream live output.";
        }
      });
    }

    const stopBtn = el("ops-task-stop-btn");
    if (stopBtn) {
      stopBtn.addEventListener("click", async () => {
        await withButtonSpinner(stopBtn, async () => {
          try {
            const res = await apiFetch("/api/ops/tasks/cancel", { method: "POST" });
            showToast(res?.message || "Task cancellation requested.", "info");
            await pollCurrentTask();
          } catch (err) {
            showToast(`Stop task failed: ${err.message}`, "error");
          }
        });
        stopBtn.disabled = !state.wasRunning;
      });
    }

    const healthBtn = el("ops-health-check-btn");
    if (healthBtn) {
      healthBtn.addEventListener("click", () =>
        withButtonSpinner(healthBtn, async () => {
          try {
            const res = await apiFetch("/api/ops/health-check");
            state.healthChecks = res;
            renderHealthChecks(res);
            showToast(
              res?.ok ? "Setup health check passed." : "Setup health check found warnings or errors.",
              res?.ok ? "success" : "info"
            );
          } catch (err) {
            showToast(`Health check failed: ${err.message}`, "error");
          }
        })
      );
    }

    const backupBtn = el("run-backup-btn");
    if (backupBtn) {
      backupBtn.addEventListener("click", () =>
        withButtonSpinner(backupBtn, async () => {
          try {
            const res = await apiFetch("/api/ops/backup", { method: "POST" });
            const msg = `Last backup: ${res.filename} at ${formatTimestamp(res.timestamp)}`;
            const statusEl = el("backup-status-msg");
            if (statusEl) statusEl.textContent = msg;
            showToast(`Backup created: ${res.filename}`, "success");
            await Promise.allSettled([loadBackups(), loadTaskHistory()]);
          } catch (err) {
            showToast(`Backup failed: ${err.message}`, "error");
            await loadTaskHistory();
          }
        })
      );
    }

    const refreshBackupsBtn = el("ops-backups-refresh-btn");
    if (refreshBackupsBtn) {
      refreshBackupsBtn.addEventListener("click", () =>
        withButtonSpinner(refreshBackupsBtn, () => loadBackups())
      );
    }
  }

  async function syncTailorIncludeUnfilteredFromSettings() {
    const cb = el("ops-tailor-include-unfiltered");
    if (!cb) return;
    try {
      const data = await apiFetch("/api/settings");
      const pipe = data?.settings?.pipeline ?? data?.pipeline;
      cb.checked = Boolean(pipe?.allow_tailor_without_ai_filter);
    } catch (_) {
      // Ignore transient settings load errors
    }
  }

  function refreshOperationsTab() {
    pollCurrentTask();
    loadBackups();
    scheduleHistoryRefresh();
    syncTailorIncludeUnfilteredFromSettings();
  }

  function init() {
    if (!el("tab-operations")) return;
    bindOperationsEvents();
    bindDangerZone();
    syncTailorIncludeUnfilteredFromSettings();

    if (typeof pr().makeCardCollapsible === "function") {
      pr().makeCardCollapsible(el("ops-backups-card"));
    }
    if (typeof pr().attachScrollJumpTop === "function") {
      pr().attachScrollJumpTop(el("ops-backups-wrap"));
    }
  }

  window.addEventListener("pr:settings-saved", () => {
    syncTailorIncludeUnfilteredFromSettings();
  });

  window.addEventListener("pause-resume:tab", (ev) => {
    if (ev?.detail?.tab === "operations") {
      refreshOperationsTab();
    }
  });

  window.addEventListener("pause-resume:refresh", () => {
    if (el("tab-operations")?.classList.contains("active")) {
      refreshOperationsTab();
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
