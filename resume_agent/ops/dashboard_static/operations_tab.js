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

  const C = window.PauseResumeCommon || {};
  const { el, apiFetch, showToast, withButtonSpinner } = C;

  function pr() {
    return window.PauseResume || {};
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
        emptyMessage || "No active task. Start an operation from Quick Actions to stream live output.";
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
    const calls = [loadTaskHistory(), loadBackups(), loadRunLogs()];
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

  function syncDeleteAllBackupsButton() {
    const deleteAllBtn = el("ops-backups-delete-all-btn");
    if (!deleteAllBtn) return;
    deleteAllBtn.disabled = !Array.isArray(state.backups) || state.backups.length === 0;
  }

  function renderBackupsTable(backups) {
    const tbody = el("ops-backups-tbody");
    syncDeleteAllBackupsButton();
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
      state.backups = [];
      syncDeleteAllBackupsButton();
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
    const msg = `Restore database from "${filename}"?\n\nA safety backup of the current database will be created first before replacing data/jobs.db.`;
    const confirmed = await (window.uiConfirm
      ? window.uiConfirm(msg, { title: "Restore Backup", confirmText: "Restore", danger: true })
      : Promise.resolve(window.confirm(msg)));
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
    const msg = `Delete backup "${filename}"?\n\nThis permanently removes the backup file from data/backups/.`;
    const confirmed = await (window.uiConfirm
      ? window.uiConfirm(msg, { title: "Delete Backup", confirmText: "Delete", danger: true })
      : Promise.resolve(window.confirm(msg)));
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

  async function deleteAllBackups(btn) {
    if (!Array.isArray(state.backups) || !state.backups.length) {
      syncDeleteAllBackupsButton();
      return;
    }
    const count = state.backups.length;
    const confirmMsg = `Delete all ${count} database backup(s)?\n\nThis permanently removes all backup files from data/backups/.`;
    const confirmed = await (window.uiConfirm
      ? window.uiConfirm(confirmMsg, { title: "Delete All Backups", confirmText: "Delete All", danger: true })
      : Promise.resolve(window.confirm(confirmMsg)));
    if (!confirmed) return;

    await withButtonSpinner(btn, async () => {
      try {
        const res = await apiFetch("/api/ops/backups", {
          method: "DELETE",
        });
        const deletedCount = Number(res?.deleted_count ?? count);
        const msg =
          deletedCount > 0
            ? `Deleted ${deletedCount} backup(s).`
            : "No database backups to delete.";
        const statusEl = el("backup-status-msg");
        if (statusEl) statusEl.textContent = msg;
        showToast(msg, "success");
        await Promise.allSettled([loadBackups(), loadTaskHistory()]);
      } catch (err) {
        showToast(`Delete all backups failed: ${err.message}`, "error");
        await loadTaskHistory();
      }
    });
    syncDeleteAllBackupsButton();
  }

  function buildRunLogsCard() {
    if (el("ops-run-logs-card")) return;
    const opsTab = el("tab-operations");
    const dangerCard = el("danger-zone-card");
    if (!opsTab) return;

    const card = document.createElement("div");
    card.className = "card";
    card.id = "ops-run-logs-card";
    card.innerHTML = `
      <div class="card-header">
        <div>
          <h2>Run Logs</h2>
          <p class="card-subtitle muted">Recent daily pipeline and discovery execution history.</p>
        </div>
        <div class="action-buttons">
          <button type="button" id="ops-run-logs-refresh-btn" class="btn btn-secondary btn-sm">Refresh</button>
        </div>
      </div>
      <div class="ops-card-body">
        <div class="ops-subsection">
          <div class="ops-subsection-head">
            <h3>Daily Pipeline Runs</h3>
            <span class="muted" id="ops-pipeline-runs-count-label">0 runs</span>
          </div>
          <div class="table-wrap scrollable-list-box" id="ops-pipeline-runs-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Trigger</th>
                  <th>Profile</th>
                  <th>Status</th>
                  <th>Started</th>
                  <th>Finished</th>
                  <th>Discovered</th>
                  <th>Passed</th>
                  <th>Tailored</th>
                  <th>Drafted</th>
                  <th>Stale Closed</th>
                  <th>Errors</th>
                  <th>Notes</th>
                </tr>
              </thead>
              <tbody id="ops-pipeline-runs-tbody">
                <tr><td colspan="13" class="empty-cell">No daily pipeline runs recorded.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div class="ops-subsection">
          <div class="ops-subsection-head">
            <h3>Recent Discovery Runs</h3>
            <span class="muted" id="ops-discovery-runs-count-label">0 runs</span>
          </div>
          <div class="table-wrap scrollable-list-box" id="ops-discovery-runs-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Source</th>
                  <th>Started</th>
                  <th>Finished</th>
                  <th>Fetched</th>
                  <th>Inserted</th>
                  <th>Duplicates</th>
                  <th>Errors</th>
                  <th>Notes</th>
                </tr>
              </thead>
              <tbody id="ops-discovery-runs-tbody">
                <tr><td colspan="9" class="empty-cell">No discovery runs recorded.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    if (dangerCard && dangerCard.parentElement === opsTab) {
      opsTab.insertBefore(card, dangerCard);
    } else {
      opsTab.appendChild(card);
    }
  }

  function renderOpsPipelineRuns(runs) {
    const tbody = el("ops-pipeline-runs-tbody");
    const countLabel = el("ops-pipeline-runs-count-label");
    if (countLabel) countLabel.textContent = `${runs.length} runs`;
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!runs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 13;
      td.className = "empty-cell";
      td.textContent = "No daily pipeline runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of runs) {
      const tr = document.createElement("tr");
      const preCells = [
        { text: String(r.id), cls: "mono" },
        { text: r.trigger || "-" },
        { text: r.profile_name || "-" },
      ];
      for (const c of preCells) {
        const td = document.createElement("td");
        if (c.cls) td.className = c.cls;
        td.textContent = c.text;
        tr.appendChild(td);
      }

      const tdSt = document.createElement("td");
      const stBadge = document.createElement("span");
      const st = r.status || "running";
      stBadge.className =
        st === "completed"
          ? "badge badge-success"
          : st === "partial"
            ? "badge badge-warn"
            : st === "failed"
              ? "badge badge-danger"
              : "badge badge-accent";
      stBadge.textContent = st;
      tdSt.appendChild(stBadge);
      tr.appendChild(tdSt);

      const postCells = [
        { text: formatTimestamp(r.started_at), cls: "mono" },
        { text: formatTimestamp(r.finished_at), cls: "mono" },
        { text: String(r.discovered_count ?? 0), cls: "mono" },
        { text: String(r.prefilter_passed_count ?? 0), cls: "mono" },
        { text: String(r.tailored_count ?? 0), cls: "mono" },
        { text: String(r.drafted_count ?? 0), cls: "mono" },
        { text: String(r.stale_closed_count ?? 0), cls: "mono" },
        { text: String(r.error_count ?? 0), cls: "mono" },
        { text: r.notes || "" },
      ];
      for (const c of postCells) {
        const td = document.createElement("td");
        if (c.cls) td.className = c.cls;
        td.textContent = c.text;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  function renderOpsDiscoveryRuns(runs) {
    const tbody = el("ops-discovery-runs-tbody");
    const countLabel = el("ops-discovery-runs-count-label");
    if (countLabel) countLabel.textContent = `${runs.length} runs`;
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!runs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "empty-cell";
      td.textContent = "No discovery runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of runs) {
      const tr = document.createElement("tr");
      const vals = [
        { text: String(r.id), cls: "mono" },
        { text: r.source || "-" },
        { text: formatTimestamp(r.started_at), cls: "mono" },
        { text: formatTimestamp(r.finished_at), cls: "mono" },
        { text: String(r.fetched_count ?? 0), cls: "mono" },
        { text: String(r.inserted_count ?? 0), cls: "mono" },
        { text: String(r.duplicate_count ?? 0), cls: "mono" },
        { text: String(r.error_count ?? 0), cls: "mono" },
        { text: r.notes || "" },
      ];
      for (const v of vals) {
        const td = document.createElement("td");
        if (v.cls) td.className = v.cls;
        td.textContent = v.text;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  async function loadRunLogs() {
    const [pipelineRes, summaryRes] = await Promise.allSettled([
      apiFetch("/api/ops/runs?limit=20"),
      apiFetch("/api/summary"),
    ]);
    if (pipelineRes.status === "fulfilled") {
      const items = Array.isArray(pipelineRes.value?.items) ? pipelineRes.value.items : [];
      renderOpsPipelineRuns(items);
    }
    if (summaryRes.status === "fulfilled") {
      const runs = Array.isArray(summaryRes.value?.recent_discovery_runs)
        ? summaryRes.value.recent_discovery_runs
        : [];
      renderOpsDiscoveryRuns(runs);
    }
  }

  function streamlineOperationsLayout() {
    const opsTab = el("tab-operations");
    if (!opsTab) return;

    // UX-2.2: Remove Dry Run switch bar
    opsTab.querySelector(".ops-mode-bar")?.remove();

    // UX-1.19: Remove duplicate stage launchers card and maintenance launcher subsection
    const topGrid = opsTab.querySelector(".ops-top-grid");
    if (topGrid) {
      const dailyBtn = el("run-daily-btn");
      const launchersCard = dailyBtn?.closest(".ops-card");
      if (launchersCard) {
        launchersCard.remove();
      }

      const maintBtn = el("run-maintenance-btn");
      const maintSubsection = maintBtn?.closest(".ops-subsection");
      if (maintSubsection) {
        maintSubsection.remove();
      }

      const healthBtn = el("ops-health-check-btn");
      const healthCard = healthBtn?.closest(".ops-card");
      const healthCardTitle = healthCard?.querySelector(".card-header h2");
      if (healthCardTitle) {
        healthCardTitle.textContent = "Setup Health";
      }

      // UX-2.1: Add Initialize Workspace button inside Operations -> Setup Health
      const healthSubHead = healthBtn?.closest(".ops-subsection-head");
      if (healthSubHead && !el("ops-init-workspace-btn")) {
        const btnGroup = document.createElement("div");
        btnGroup.className = "action-buttons";
        const initBtn = document.createElement("button");
        initBtn.type = "button";
        initBtn.id = "ops-init-workspace-btn";
        initBtn.className = "btn btn-primary btn-sm";
        initBtn.textContent = "Initialize Workspace";
        healthBtn.replaceWith(btnGroup);
        btnGroup.appendChild(initBtn);
        btnGroup.appendChild(healthBtn);
      }
    }

    const backupsActions = el("ops-backups-card")?.querySelector(".card-header .action-buttons");
    if (backupsActions && !el("ops-backups-delete-all-btn")) {
      const deleteAllBtn = document.createElement("button");
      deleteAllBtn.type = "button";
      deleteAllBtn.id = "ops-backups-delete-all-btn";
      deleteAllBtn.className = "btn btn-danger btn-sm";
      deleteAllBtn.textContent = "Delete All";
      deleteAllBtn.disabled = !Array.isArray(state.backups) || state.backups.length === 0;
      backupsActions.appendChild(deleteAllBtn);
    }

    // UX-2.13: Add dedicated Run Logs section
    buildRunLogsCard();
  }

  function bindDangerZone() {
    const listEl = el("danger-zone-card")?.querySelector(".danger-zone-list");
    if (listEl) {
      listEl.innerHTML = `
        <div class="danger-zone-row">
          <div class="danger-zone-row-info">
            <strong>Clear Job History, Keep My Profile</strong>
            <p class="muted">Clears scraped jobs, pipeline and discovery runs, tailored resumes, backups, digests, and logs while preserving your <span class="mono">user_data/</span> profile and Form Responses (Answer Pool).</p>
          </div>
          <button type="button" id="reset-job-history-btn" class="btn btn-danger">Clear Job History, Keep My Profile</button>
        </div>
        <div class="danger-zone-row">
          <div class="danger-zone-row-info">
            <strong>Reset Everything to Blank</strong>
            <p class="muted">Wipes all scraped jobs, run history, Form Responses (Answer Pool), and <span class="mono">user_data/</span> profile files, restoring blank template files.</p>
          </div>
          <button type="button" id="reset-everything-btn" class="btn btn-danger">Reset Everything to Blank</button>
        </div>
      `;
    }

    const dangerResetIds = ["reset-job-history-btn", "reset-everything-btn"];

    async function runDangerZoneReset(opts, triggerBtn) {
      const confirmed = await (window.uiConfirm
        ? window.uiConfirm(opts.confirmText, { title: opts.label, confirmText: "Confirm", danger: true })
        : Promise.resolve(window.confirm(opts.confirmText)));
      if (!confirmed) return;
      const buttons = dangerResetIds.map((id) => el(id)).filter(Boolean);
      buttons.forEach((b) => {
        b.disabled = true;
      });
      showToast(opts.pendingText, "info");
      await withButtonSpinner(triggerBtn, async () => {
        try {
          const res = await apiFetch(opts.endpoint, {
            method: "POST",
            body: JSON.stringify({ confirm: true }),
          });
          const msg = opts.formatResult(res);
          const errList = Array.isArray(res?.errors) ? res.errors : [];
          const fullMsg = errList.length ? `${msg} Errors: ${errList.join("; ")}` : msg;
          showToast(fullMsg, errList.length ? "error" : "success");
          if (opts.clearSelection && typeof pr().clearJobSelection === "function") {
            pr().clearJobSelection();
          }
          const refreshes = [loadBackups(), loadTaskHistory(), loadRunLogs()];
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
        id: "reset-job-history-btn",
        label: "Clear Job History, Keep My Profile",
        endpoint: "/api/ops/reset/job-history",
        pendingText: "Clearing job history while keeping profile and Form Responses...",
        confirmText:
          "Clear Job History, Keep My Profile?\n\nThis permanently deletes scraped jobs, pipeline/discovery runs, tailored resumes, backups, digests, and logs. Your user_data/ profile and Form Responses (Answer Pool) will be kept.\n\nThis cannot be undone.",
        clearSelection: true,
        refreshMeta: false,
        formatResult: (res) => {
          const rows = Number(res?.deleted_rows ?? 0);
          const files = Array.isArray(res?.removed_files) ? res.removed_files.length : 0;
          const dirs = Array.isArray(res?.removed_dirs) ? res.removed_dirs.length : 0;
          return `Job history cleared (${rows} DB row(s), ${files} file(s), ${dirs} directory(ies)). Profile & Form Responses preserved.`;
        },
      },
      {
        id: "reset-everything-btn",
        label: "Reset Everything to Blank",
        endpoint: "/api/ops/reset/user-data",
        pendingText: "Resetting everything to blank...",
        confirmText:
          "Reset Everything to Blank?\n\nThis permanently wipes ALL job history, Form Responses (Answer Pool), and your user_data/ profile, config, filters, and resume bank, restoring blank template files.\n\nThis cannot be undone.",
        clearSelection: true,
        refreshMeta: true,
        formatResult: (res) => {
          const files = Array.isArray(res?.removed_files) ? res.removed_files.length : 0;
          const dirs = Array.isArray(res?.removed_dirs) ? res.removed_dirs.length : 0;
          const restored = Array.isArray(res?.restored_files) ? res.restored_files.length : 0;
          return `Workspace reset to blank: removed ${files} file(s), ${dirs} directory(ies), restored ${restored} template file(s).`;
        },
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
              : "No active task. Start an operation from Quick Actions to stream live output.";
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

    const initWorkspaceBtn = el("ops-init-workspace-btn");
    if (initWorkspaceBtn) {
      initWorkspaceBtn.addEventListener("click", () =>
        withButtonSpinner(initWorkspaceBtn, async () => {
          try {
            const res = await apiFetch("/api/ops/init-workspace", {
              method: "POST",
              body: JSON.stringify({}),
            });
            await handleTaskLaunchResponse(res, "Initialize Workspace");
          } catch (err) {
            showToast(`Initialize Workspace failed: ${err.message}`, "error");
          }
        })
      );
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

    const deleteAllBackupsBtn = el("ops-backups-delete-all-btn");
    if (deleteAllBackupsBtn) {
      deleteAllBackupsBtn.addEventListener("click", () => deleteAllBackups(deleteAllBackupsBtn));
    }

    const refreshRunLogsBtn = el("ops-run-logs-refresh-btn");
    if (refreshRunLogsBtn) {
      refreshRunLogsBtn.addEventListener("click", () =>
        withButtonSpinner(refreshRunLogsBtn, () => loadRunLogs())
      );
    }
  }

  function refreshOperationsTab() {
    pollCurrentTask();
    loadBackups();
    loadRunLogs();
    scheduleHistoryRefresh();
  }

  function init() {
    if (!el("tab-operations")) return;
    streamlineOperationsLayout();
    bindOperationsEvents();
    bindDangerZone();

    if (typeof pr().makeCardCollapsible === "function") {
      pr().makeCardCollapsible(el("ops-backups-card"));
      pr().makeCardCollapsible(el("ops-run-logs-card"));
    }
    if (typeof pr().attachScrollJumpTop === "function") {
      pr().attachScrollJumpTop(el("ops-backups-wrap"));
      pr().attachScrollJumpTop(el("ops-pipeline-runs-wrap"));
      pr().attachScrollJumpTop(el("ops-discovery-runs-wrap"));
    }
  }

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
