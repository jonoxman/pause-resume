(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const Shell = window.PauseResumeShell;
  const Jobs = window.PauseResumeJobs;
  const Analytics = window.PauseResumeAnalytics;
  const Qa = window.PauseResumeQa;
  const Bank = window.PauseResumeBank;

  const { el, apiFetch, showToast, dismissToast, getNoticeQueue } = C;
  const PROFILE_SAVED_NOTICE = "Profile saved. Run Filter in Jobs to refresh job scores and resumes.";

  function getSources() {
    return window.PauseResumeSources || {};
  }

  function getSystemTheme() {
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      return "dark";
    }
    return "light";
  }

  function applyTheme(theme, explicitOverride = false) {
    const clean = theme === "dark" ? "dark" : "light";
    if (explicitOverride) {
      document.documentElement.dataset.theme = clean;
    } else {
      delete document.documentElement.dataset.theme;
    }
    return Shell.applyTheme(theme, explicitOverride);
  }

  function initTheme() {
    applyTheme(getSystemTheme(), false);
    if (window.matchMedia) {
      const mq = window.matchMedia("(prefers-color-scheme: dark)");
      if (typeof mq.addEventListener === "function") {
        mq.addEventListener("change", () => {
          if (!document.documentElement.dataset.theme) {
            applyTheme(getSystemTheme(), false);
          }
        });
      }
    }
  }

  function toggleTheme() {
    const current = document.documentElement.dataset.theme || getSystemTheme();
    const next = current === "dark" ? "light" : "dark";
    applyTheme(next, true);
  }

  async function loadAnalytics() {
    const data = await apiFetch("/api/analytics");
    if (Analytics.renderAnalytics) {
      Analytics.renderAnalytics(data);
    }
    await Promise.allSettled([loadPipelineRuns(), loadDigestPickerAndLatest()]);
  }

  async function loadPipelineRuns() {
    return Analytics.loadPipelineRuns();
  }

  async function loadDigestByFilename(filename) {
    if (!filename) {
      return Analytics.loadLatestDigest();
    }
    const encoded = String(filename)
      .split("/")
      .map((part) => encodeURIComponent(part))
      .join("/");
    const data = await apiFetch(`/api/ops/digest/${encoded}`);
    if (Analytics.renderDigestPayload) {
      Analytics.renderDigestPayload(data);
    }
  }

  async function loadDigestPickerAndLatest() {
    const select = el("digest-date-select");
    if (!select) {
      return Analytics.loadLatestDigest();
    }
    try {
      const listRes = await apiFetch("/api/ops/digests");
      const digests = Array.isArray(listRes?.digests) ? listRes.digests : [];
      if (!digests.length) {
        return Analytics.loadLatestDigest();
      }
      const chosen = digests[0].filename || "";
      await loadDigestByFilename(chosen);
    } catch (_) {
      return Analytics.loadLatestDigest();
    }
  }

  function formatJobPay(job, convertToAnnual) {
    // Supported multipliers: multiplier = 2080; (hourly->/year), multiplier = 12; (monthly->/year)
    return Jobs.formatJobPay(job, convertToAnnual);
  }

  function emitRefilterDone() {
    window.dispatchEvent(new CustomEvent("pr:refilter-done"));
  }

  function renderJobsTable() {
    const tbody = el("jobs-tbody");
    const jobs = Jobs.getJobs();
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!jobs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 10;
      td.className = "empty-cell";
      td.textContent = "No jobs match the current filters.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      window.dispatchEvent(new CustomEvent("pause-resume:jobs-rendered", { detail: { jobs } }));
      return;
    }

    const convertToAnnual = Boolean(el("jobs-convert-pay-annual")?.checked);
    const selectedId = Jobs.getSelectedJobId();
    for (const job of jobs) {
      const tr = document.createElement("tr");
      if (selectedId === job.id) {
        tr.classList.add("selected");
      }
      tr.addEventListener("click", () => Jobs.selectJob(job.id));

      const tdCheck = document.createElement("td");
      tdCheck.className = "jobs-select-col";
      tdCheck.addEventListener("click", (e) => e.stopPropagation());
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "job-row-checkbox";
      cb.dataset.jobId = String(job.id);
      cb.setAttribute("aria-label", `Select job ${job.id}`);
      cb.addEventListener("click", (e) => e.stopPropagation());
      tdCheck.appendChild(cb);
      tr.appendChild(tdCheck);

      Jobs.populateJobRowCells(tr, job, convertToAnnual);
      if (false) formatJobPay(job, convertToAnnual);
      tbody.appendChild(tr);
    }
    window.dispatchEvent(new CustomEvent("pause-resume:jobs-rendered", { detail: { jobs } }));
  }

  function renderJobDetail(job) {
    Jobs.populateJobDetail(job);
    window.dispatchEvent(new CustomEvent("pause-resume:job-detail", { detail: { job } }));
  }

  function loadBoards() {
    return getSources().loadBoards ? getSources().loadBoards() : Promise.resolve();
  }

  function renderBoardsTable() {
    if (getSources().renderBoardsTable) {
      getSources().renderBoardsTable();
    }
  }

  async function refreshAllData() {
    await Promise.all([
      Shell.loadSummary(),
      Jobs.loadJobs(),
      loadBoards(),
      Jobs.loadFiltersMeta(),
    ]);
    const selectedId = Jobs.getSelectedJobId();
    if (selectedId) {
      await Jobs.selectJob(selectedId);
    }
    const activeTab = document.querySelector(".tab-btn.active")?.dataset.tab;
    if (el("tab-home")?.classList.contains("active")) {
      await Shell.loadHome();
    } else if (activeTab === "analytics") {
      await Analytics.loadAnalytics();
    } else if (activeTab === "vault") {
      await Qa.loadAnswerPool();
    } else if (activeTab === "resume-bank") {
      await Bank.loadResumeBank();
    }
  }

  function handleTabClick(tab) {
    if (tab === "boards") {
      loadBoards().catch((e) => showToast(e.message, "error"));
    } else if (tab === "analytics") {
      Analytics.loadAnalytics().catch((e) => showToast(e.message, "error"));
    } else if (tab === "vault") {
      Qa.loadAnswerPool().catch((e) => showToast(e.message, "error"));
    } else if (tab === "resume-bank") {
      if (!Bank.getResumeBank()) {
        Bank.loadResumeBank().catch((e) => showToast(e.message, "error"));
      } else {
        Bank.applyResumeBankLayoutHighlights();
      }
    }
  }

  function handleJumpTab(tab) {
    if (tab === "vault") {
      Qa.loadAnswerPool().catch((e) => showToast(e.message, "error"));
    }
  }

  const prevPauseResume = window.PauseResume || {};
  window.PauseResume = {
    ...prevPauseResume,
    apiFetch,
    showToast,
    dismissToast,
    getNoticeQueue,
    el,
    activateTab: Shell.activateTab,
    loadHome: Shell.loadHome,
    loadSummary: Shell.loadSummary,
    loadJobs: Jobs.loadJobs,
    loadBoards,
    loadAnalytics: Analytics.loadAnalytics,
    loadFiltersMeta: Jobs.loadFiltersMeta,
    loadPipelineRuns: Analytics.loadPipelineRuns,
    loadLatestDigest: Analytics.loadLatestDigest,
    loadVault: Qa.loadAnswerPool,
    loadAnswerPool: Qa.loadAnswerPool,
    clearJobSelection: Jobs.clearJobSelection,
    formatTimestamp: Shell.formatTimestamp,
    selectJob: Jobs.selectJob,
    renderJobDetail,
    renderJobsTable,
    renderBoardsTable,
    getJobs: Jobs.getJobs,
    getSelectedJobId: Jobs.getSelectedJobId,
    getSelectedJobDetail: Jobs.getSelectedJobDetail,
    clearSelectedJob: Jobs.clearSelectedJob,
    getBoards: () => (getSources().getBoards ? getSources().getBoards() : []),
    getResumeBank: Bank.getResumeBank,
    makeCardCollapsible: Shell.makeCardCollapsible,
    attachScrollJumpTop: Shell.attachScrollJumpTop,
    formatLocationSummary: Jobs.formatLocationSummary,
    bindResponsiveRow: Shell.bindResponsiveRow,
    emitRefilterDone,
    PROFILE_SAVED_NOTICE,
  };

  async function init() {
    Shell.initTheme();
    Shell.bindShellEvents({
      onTabClick: handleTabClick,
      onJumpTab: handleJumpTab,
      onRefresh: refreshAllData,
    });
    Jobs.bindJobsEvents();
    const digestSelect = el("digest-date-select");
    if (digestSelect) {
      digestSelect.addEventListener("change", () => {
        loadDigestByFilename(digestSelect.value).catch((e) => showToast(e.message, "error"));
      });
    }
    Qa.bindAnswerPoolEvents();
    Bank.bindResumeBankEvents();
    Shell.initResponsiveEngine();

    [
      el("jobs-table-card"),
      el("analytics-fit-tiers-card"),
      el("analytics-source-ats-card"),
      el("analytics-digest-card"),
      el("vault-list-card"),
      el("boards-table-card"),
      el("runs-table-card"),
      el("pipeline-runs-card"),
    ].forEach(Shell.makeCardCollapsible);

    [
      el("jobs-table-wrap"),
      el("vault-list"),
      el("boards-table-wrap"),
      el("runs-table-wrap"),
      el("pipeline-runs-wrap"),
    ].forEach(Shell.attachScrollJumpTop);

    try {
      await Promise.all([
        Shell.loadHome(),
        Shell.loadSummary(),
        Jobs.loadJobs(),
        loadBoards(),
        Jobs.loadFiltersMeta(),
      ]);
    } catch (err) {
      showToast(`Failed to load dashboard data: ${err.message}`, "error");
    }
    Shell.refreshResponsiveRows();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
