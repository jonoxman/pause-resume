(function () {
  "use strict";

  const state = {
    selectedJobId: null,
    selectedJobDetail: null,
    jobs: [],
    jobsPage: 1,
    jobsPageSize: 50,
    jobsTotal: 0,
    boards: [],
    runs: [],
    analytics: null,
    vaultItems: [],
    filtersMeta: null,
    preferredCompanies: [],
    blockedCompanies: [],
    pipelineRuns: [],
    digest: null,
    sort: "fit_desc",
    resumeBank: null,
    resumeBankLayoutIssues: [],
    rbSelectedProjectIdx: 0,
    rbPreviewUrl: null,
    rbPreviewActive: false,
  };

  function el(id) {
    return document.getElementById(id);
  }

  async function runWithBtnSpinner(btn, asyncFn, loadingLabel) {
    if (window.PauseResume && typeof window.PauseResume.withButtonSpinner === "function") {
      return await window.PauseResume.withButtonSpinner(btn, asyncFn, loadingLabel);
    }
    if (btn) btn.disabled = true;
    try {
      return await asyncFn();
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return null;
    try {
      const parsed = new URL(raw, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return parsed.href;
      }
    } catch (_) {
      return null;
    }
    return null;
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
    const btn = el("theme-toggle-btn");
    if (btn) {
      const effective = document.documentElement.dataset.theme || getSystemTheme();
      const sunIcon = btn.querySelector(".theme-icon-sun");
      const moonIcon = btn.querySelector(".theme-icon-moon");
      if (sunIcon && moonIcon) {
        sunIcon.classList.toggle("hidden", effective !== "dark");
        moonIcon.classList.toggle("hidden", effective === "dark");
      }
      btn.setAttribute("aria-pressed", effective === "dark" ? "true" : "false");
    }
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

  function formatApiDetail(detail) {
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
            return loc ? `${loc}: ${item.msg || JSON.stringify(item)}` : (item.msg || JSON.stringify(item));
          }
          return String(item);
        })
        .join("; ");
    }
    if (detail && typeof detail === "object") {
      return detail.message || JSON.stringify(detail);
    }
    return detail ? String(detail) : "";
  }

  const NOTICE_QUEUE_MAX = 10;
  const NOTICE_IDLE_PLACEHOLDER = "Status messages and confirmations will appear here.";
  const noticeQueue = [];

  function ensureNoticeCountEl(bar, dismissBtn) {
    let countEl = el("action-notice-count");
    if (!countEl) {
      countEl = document.createElement("span");
      countEl.id = "action-notice-count";
      countEl.className = "action-notice-count hidden";
      countEl.setAttribute("aria-live", "off");
      if (dismissBtn && dismissBtn.parentNode === bar) {
        bar.insertBefore(countEl, dismissBtn);
      } else {
        bar.appendChild(countEl);
      }
    }
    return countEl;
  }

  function renderNoticeBar() {
    const bar = el("action-notice-bar");
    if (!bar) return;
    const msgEl = el("action-notice-message");
    const dismissBtn = el("action-notice-dismiss");
    const countEl = ensureNoticeCountEl(bar, dismissBtn);

    if (noticeQueue.length === 0) {
      bar.className = "action-notice-bar is-empty";
      if (msgEl) {
        msgEl.textContent = "";
        msgEl.dataset.placeholder = NOTICE_IDLE_PLACEHOLDER;
      }
      if (countEl) {
        countEl.textContent = "";
        countEl.classList.add("hidden");
      }
      if (dismissBtn) dismissBtn.classList.add("hidden");
      return;
    }

    const current = noticeQueue[0];
    const waiting = noticeQueue.length - 1;
    bar.className = `action-notice-bar ${current.kind}`;
    if (msgEl) {
      delete msgEl.dataset.placeholder;
      msgEl.textContent = current.message;
    } else {
      bar.textContent = current.message;
    }
    if (countEl) {
      if (waiting > 0) {
        countEl.textContent = `(+${waiting})`;
        countEl.classList.remove("hidden");
      } else {
        countEl.textContent = "";
        countEl.classList.add("hidden");
      }
    }
    if (dismissBtn) dismissBtn.classList.remove("hidden");
  }

  function dismissToast() {
    if (noticeQueue.length > 0) {
      noticeQueue.shift();
    }
    renderNoticeBar();
  }

  function showToast(message, kind = "info") {
    const bar = el("action-notice-bar");
    if (!bar) return;
    const text = message ? String(message) : "";
    if (!text) {
      renderNoticeBar();
      return;
    }
    const normalizedKind =
      kind === "error" || kind === "success" || kind === "warn" ? kind : "info";
    while (noticeQueue.length >= NOTICE_QUEUE_MAX) {
      noticeQueue.shift();
    }
    noticeQueue.push({ message: text, kind: normalizedKind });
    renderNoticeBar();
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      headers: {
        "Content-Type": "application/json",
        "X-Resume-Agent-CSRF": "1",
        ...(options.headers || {}),
      },
      ...options,
    });
    const text = await resp.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch (_) {
      payload = { detail: text };
    }
    if (!resp.ok) {
      const msg = formatApiDetail(payload && payload.detail) || `HTTP ${resp.status}`;
      const err = new Error(msg);
      err.status = resp.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  const ISO_LOCATION_QUALIFIER_RE = /^(British|U\.S\.|U\.K\.|US|UK|The\b|Republic\b|Democratic\b|Federated\b|Plurinational\b|Bolivarian\b|Islamic\b|Arab\b|People's\b|United\b|Province\b|Special Administrative Region\b|SAR\b)/i;

  function formatLocationSummary(raw) {
    if (!raw || typeof raw !== "string") return "-";
    const trimmed = raw.trim();
    if (!trimmed) return "-";
    let items;
    if (/[;|•\n]/.test(trimmed)) {
      items = trimmed.split(/[;|•\n]+/).map((s) => s.trim()).filter(Boolean);
    } else {
      const parts = trimmed.split(",").map((s) => s.trim()).filter(Boolean);
      if (parts.length > 5) {
        items = [];
        for (const part of parts) {
          if (items.length > 0 && ISO_LOCATION_QUALIFIER_RE.test(part)) {
            items[items.length - 1] = `${items[items.length - 1]}, ${part}`;
          } else {
            items.push(part);
          }
        }
      } else {
        items = parts;
      }
    }
    if (items.length > 5) {
      return `${items.slice(0, 5).join("; ")} and another ${items.length - 5}`;
    }
    return trimmed;
  }

  function attachScrollJumpTop(scrollEl) {
    if (!scrollEl || scrollEl.dataset.jumpTopAttached) return;
    scrollEl.dataset.jumpTopAttached = "1";
    let host = scrollEl.parentElement;
    if (host && !host.classList.contains("scroll-jump-host")) {
      const wrapper = document.createElement("div");
      wrapper.className = "scroll-jump-host";
      host.insertBefore(wrapper, scrollEl);
      wrapper.appendChild(scrollEl);
      host = wrapper;
    } else if (!host) {
      host = scrollEl;
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "jump-top-btn hidden";
    btn.setAttribute("aria-label", "Jump to top");
    btn.title = "Jump to top";
    btn.textContent = "↑ Top";
    host.appendChild(btn);

    const updateVisibility = () => {
      btn.classList.toggle("hidden", scrollEl.scrollTop <= 80);
    };
    scrollEl.addEventListener("scroll", updateVisibility, { passive: true });
    updateVisibility();

    btn.addEventListener("click", () => {
      const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduced || scrollEl.scrollTop <= 0) {
        scrollEl.scrollTop = 0;
        return;
      }
      const start = scrollEl.scrollTop;
      const duration = 500;
      const startTime = performance.now();
      function step(now) {
        const elapsed = now - startTime;
        const t = Math.min(1, elapsed / duration);
        const eased = 1 - Math.pow(1 - t, 3);
        scrollEl.scrollTop = Math.round(start * (1 - eased));
        if (t < 1) {
          window.requestAnimationFrame(step);
        }
      }
      window.requestAnimationFrame(step);
    });
  }

  function makeCardCollapsible(cardEl) {
    if (!cardEl || cardEl.dataset.collapsibleAttached) return;
    cardEl.dataset.collapsibleAttached = "1";
    const header = cardEl.querySelector(":scope > .card-header") || cardEl.querySelector(":scope > .section-row");
    if (!header) return;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "collapse-toggle-btn";
    btn.setAttribute("aria-expanded", "true");
    btn.setAttribute("aria-label", "Toggle section");
    btn.title = "Collapse / expand";
    btn.textContent = "▾";

    const rightWrap = header.querySelector(":scope > .card-header-right");
    if (rightWrap) {
      rightWrap.appendChild(btn);
    } else if (header.classList.contains("card-header") && header.children.length > 1) {
      const wrap = document.createElement("div");
      wrap.className = "card-header-right";
      while (header.children.length > 1) {
        wrap.appendChild(header.children[1]);
      }
      wrap.appendChild(btn);
      header.appendChild(wrap);
    } else {
      header.appendChild(btn);
    }

    btn.addEventListener("click", () => {
      const collapsed = cardEl.classList.toggle("is-collapsed");
      btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
      btn.textContent = collapsed ? "▸" : "▾";
    });
  }

  function statusBadgeClass(status) {
    switch (status) {
      case "SUBMITTED":
      case "OFFER":
        return "badge badge-success";
      case "SCREENING":
      case "INTERVIEWING":
      case "AI_FILTER_PASSED":
        return "badge badge-info";
      case "TAILORED":
      case "READY_FOR_REVIEW":
        return "badge badge-accent";
      case "PREFILTER_PASSED":
        return "badge badge-neutral";
      case "CLOSED_OR_SKIPPED":
      case "GHOSTED":
        return "badge badge-warn";
      case "FAILED":
      case "REJECTED":
      case "REJECTED_LLM":
      case "REJECTED_RULES":
        return "badge badge-danger";
      default:
        return "badge badge-neutral";
    }
  }

  function formatTimestamp(iso) {
    if (!iso) return "-";
    return String(iso).replace("T", " ").replace("+00:00", "Z").slice(0, 19);
  }

  async function loadSummary() {
    const data = await apiFetch("/api/summary");
    const sc = data.status_counts || {};
    el("kpi-tailored").textContent = String(sc.TAILORED ?? 0);
    el("kpi-ready").textContent = String(sc.READY_FOR_REVIEW ?? 0);
    el("kpi-submitted").textContent = String(sc.SUBMITTED ?? 0);
    el("kpi-prefilter").textContent = String(sc.PREFILTER_PASSED ?? 0);

    const bc = data.board_counts || {};
    el("kpi-boards").textContent = `${bc.active ?? 0} / ${bc.total ?? 0}`;

    const apc = data.answer_pool_counts || {};
    const poolTotal = Number(apc.total ?? 0);
    const poolAuto = Number(apc.auto ?? 0);
    el("kpi-answer-pool").textContent = String(poolTotal);
    el("kpi-answer-pool-meta").textContent = `${poolAuto} Auto to review`;

    state.runs = data.recent_discovery_runs || [];
    renderRunsTable();
  }

  function buildJobsQueryString() {
    const params = new URLSearchParams();
    const status = el("filter-status").value.trim();
    const ats = el("filter-ats").value.trim();
    const minFit = el("filter-min-fit").value.trim();
    const login = el("filter-login").value.trim();
    const q = el("filter-search").value.trim();
    const sort = el("filter-sort").value.trim() || "fit_desc";
    const pageSize = Math.max(1, Number(state.jobsPageSize) || 50);
    const page = Math.max(1, Number(state.jobsPage) || 1);
    const offset = (page - 1) * pageSize;

    if (status) params.set("status", status);
    if (ats) params.set("ats_type", ats);
    if (minFit) params.set("min_fit", minFit);
    if (login) params.set("requires_login", login);
    if (q) params.set("q", q);
    params.set("sort", sort);
    params.set("limit", String(pageSize));
    params.set("offset", String(offset));
    return params.toString();
  }

  function buildPaginationPages(current, totalPages) {
    if (totalPages <= 7) {
      return Array.from({ length: totalPages }, (_, i) => i + 1);
    }
    const pages = [1];
    const start = Math.max(2, current - 1);
    const end = Math.min(totalPages - 1, current + 1);
    if (start > 2) pages.push("...");
    for (let p = start; p <= end; p += 1) {
      pages.push(p);
    }
    if (end < totalPages - 1) pages.push("...");
    pages.push(totalPages);
    return pages;
  }

  function renderJobsPagination() {
    const container = el("jobs-pagination");
    if (!container) return;
    container.innerHTML = "";

    const total = Math.max(0, Number(state.jobsTotal) || 0);
    const pageSize = Math.max(1, Number(state.jobsPageSize) || 50);
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const current = Math.min(Math.max(1, Number(state.jobsPage) || 1), totalPages);

    const info = document.createElement("span");
    info.className = "jobs-pagination-info";
    if (total === 0) {
      info.textContent = "0 jobs";
    } else {
      const start = (current - 1) * pageSize + 1;
      const end = Math.min(total, start + Math.max(0, state.jobs.length - 1));
      info.textContent = `Showing ${start}\u2013${end} of ${total}`;
    }
    container.appendChild(info);

    const controls = document.createElement("div");
    controls.className = "jobs-pagination-controls";

    const goToPage = (targetPage) => {
      if (targetPage === state.jobsPage || targetPage < 1 || targetPage > totalPages) return;
      state.jobsPage = targetPage;
      loadJobs()
        .then(() => {
          const wrap = el("jobs-table-wrap");
          if (wrap) wrap.scrollTop = 0;
        })
        .catch((e) => showToast(e.message, "error"));
    };

    const prevBtn = document.createElement("button");
    prevBtn.type = "button";
    prevBtn.className = "jobs-page-btn";
    prevBtn.textContent = "Previous";
    prevBtn.disabled = total === 0 || current <= 1;
    prevBtn.addEventListener("click", () => goToPage(current - 1));
    controls.appendChild(prevBtn);

    if (total > 0) {
      for (const item of buildPaginationPages(current, totalPages)) {
        if (item === "...") {
          const ell = document.createElement("span");
          ell.className = "jobs-pagination-ellipsis";
          ell.textContent = "\u2026";
          controls.appendChild(ell);
        } else {
          const pBtn = document.createElement("button");
          pBtn.type = "button";
          pBtn.className = `jobs-page-btn${item === current ? " active" : ""}`;
          pBtn.textContent = String(item);
          if (item === current) {
            pBtn.setAttribute("aria-current", "page");
          }
          pBtn.addEventListener("click", () => goToPage(item));
          controls.appendChild(pBtn);
        }
      }
    }

    const nextBtn = document.createElement("button");
    nextBtn.type = "button";
    nextBtn.className = "jobs-page-btn";
    nextBtn.textContent = "Next";
    nextBtn.disabled = total === 0 || current >= totalPages;
    nextBtn.addEventListener("click", () => goToPage(current + 1));
    controls.appendChild(nextBtn);

    container.appendChild(controls);
  }

  async function loadJobs(opts) {
    if (opts && opts.resetPage) {
      state.jobsPage = 1;
    }
    const qs = buildJobsQueryString();
    let data = await apiFetch(`/api/jobs?${qs}`);
    const total = Number(data.total ?? (data.items ? data.items.length : 0));
    const pageSize = Math.max(1, Number(state.jobsPageSize) || 50);
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    if (state.jobsPage > totalPages) {
      state.jobsPage = totalPages;
      data = await apiFetch(`/api/jobs?${buildJobsQueryString()}`);
    }
    state.jobs = data.items || [];
    state.jobsTotal = Number(data.total ?? state.jobs.length);
    el("jobs-count-label").textContent = `${state.jobsTotal} matching`;
    renderJobsTable();
    renderJobsPagination();
  }

  function formatJobPay(job, convertToAnnual) {
    const rawDisplay = job && job.pay_display != null ? String(job.pay_display).trim() : "";
    if (!convertToAnnual) {
      return rawDisplay || "—";
    }

    let minVal = job && job.pay_min != null && job.pay_min !== "" ? Number(job.pay_min) : null;
    let maxVal = job && job.pay_max != null && job.pay_max !== "" ? Number(job.pay_max) : null;
    let currency = job && job.pay_currency ? String(job.pay_currency).trim() : "";
    let period = job && job.pay_period ? String(job.pay_period).trim().toLowerCase() : "";

    if (!Number.isFinite(minVal)) minVal = null;
    if (!Number.isFinite(maxVal)) maxVal = null;

    if (minVal === null && maxVal === null && rawDisplay) {
      const m = rawDisplay.match(
        /^\s*[$€£]?\s*([\d,]+(?:\.\d+)?)\s*(?:[-–—to]+\s*[$€£]?\s*([\d,]+(?:\.\d+)?))?\s*([A-Za-z]{3})?\s*(?:\/\s*([A-Za-z]+))?/i
      );
      if (m) {
        minVal = Number(m[1].replace(/,/g, ""));
        if (m[2]) maxVal = Number(m[2].replace(/,/g, ""));
        if (!currency && m[3]) currency = m[3].toUpperCase();
        if (!period && m[4]) period = m[4].toLowerCase();
      }
    }

    if (minVal === null && maxVal === null) {
      return rawDisplay || "—";
    }

    let multiplier = 1;
    if (/^(hour|hr|hourly)$/.test(period)) {
      multiplier = 2080;
    } else if (/^(month|mo|monthly)$/.test(period)) {
      multiplier = 12;
    } else if (/^(year|yr|annual|annually)$/.test(period) || !period) {
      multiplier = 1;
    } else {
      return rawDisplay || "—";
    }

    const convMin = minVal !== null ? Math.round(minVal * multiplier) : null;
    const convMax = maxVal !== null ? Math.round(maxVal * multiplier) : null;
    const curSuffix = currency ? ` ${currency}` : "";
    if (convMin !== null && convMax !== null && convMin !== convMax) {
      return `${convMin}-${convMax}${curSuffix}/year`;
    }
    const single = convMin !== null ? convMin : convMax;
    return `${single}${curSuffix}/year`;
  }

  function renderJobsTable() {
    const tbody = el("jobs-tbody");
    tbody.innerHTML = "";
    if (!state.jobs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 10;
      td.className = "empty-cell";
      td.textContent = "No jobs match the current filters.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      window.dispatchEvent(new CustomEvent("pause-resume:jobs-rendered", { detail: { jobs: state.jobs } }));
      return;
    }

    const convertToAnnual = Boolean(el("jobs-convert-pay-annual")?.checked);

    for (const job of state.jobs) {
      const tr = document.createElement("tr");
      if (state.selectedJobId === job.id) {
        tr.classList.add("selected");
      }
      tr.addEventListener("click", () => selectJob(job.id));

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

      const tdId = document.createElement("td");
      tdId.className = "mono";
      tdId.textContent = String(job.id);
      tr.appendChild(tdId);

      const tdComp = document.createElement("td");
      tdComp.textContent = job.company || "-";
      tr.appendChild(tdComp);

      const tdRole = document.createElement("td");
      tdRole.textContent = job.role || "-";
      if (job.unanswered_count > 0) {
        const qBadge = document.createElement("span");
        qBadge.className = "badge badge-warn";
        qBadge.style.marginLeft = "6px";
        qBadge.textContent = `${job.unanswered_count} Q`;
        tdRole.appendChild(qBadge);
      }
      tr.appendChild(tdRole);

      const tdFit = document.createElement("td");
      tdFit.className = "mono";
      tdFit.textContent = job.fit_score != null ? String(job.fit_score) : "-";
      tr.appendChild(tdFit);

      const tdAts = document.createElement("td");
      tdAts.textContent = job.ats_type || "unknown";
      tr.appendChild(tdAts);

      const tdLoc = document.createElement("td");
      tdLoc.textContent = formatLocationSummary(job.location);
      if (job.location) {
        tdLoc.title = job.location;
      }
      tr.appendChild(tdLoc);

      const tdPay = document.createElement("td");
      tdPay.className = "mono";
      tdPay.textContent = formatJobPay(job, convertToAnnual);
      if (job.pay_display) {
        tdPay.title = job.pay_display;
      }
      tr.appendChild(tdPay);

      const tdStatus = document.createElement("td");
      const sBadge = document.createElement("span");
      sBadge.className = statusBadgeClass(job.status);
      sBadge.textContent = job.status || "";
      tdStatus.appendChild(sBadge);
      tr.appendChild(tdStatus);

      const tdUpd = document.createElement("td");
      tdUpd.className = "mono muted";
      tdUpd.textContent = formatTimestamp(job.updated_at);
      tr.appendChild(tdUpd);

      tbody.appendChild(tr);
    }
    window.dispatchEvent(new CustomEvent("pause-resume:jobs-rendered", { detail: { jobs: state.jobs } }));
  }

  async function selectJob(jobId) {
    state.selectedJobId = jobId;
    renderJobsTable();
    const detail = await apiFetch(`/api/jobs/${jobId}`);
    renderJobDetail(detail);
  }

  function activateTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    const brandBtn = el("brand-home-btn");
    if (brandBtn) {
      brandBtn.classList.toggle("active", tab === "home");
    }
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tab}`);
    });
    window.dispatchEvent(new CustomEvent("pause-resume:tab", { detail: { tab } }));
    window.requestAnimationFrame(() => refreshResponsiveRows());
  }

  function findCompanyOverride(company) {
    const clean = (company || "").trim().toLowerCase();
    if (!clean) return null;
    if (state.preferredCompanies.some((c) => String(c).trim().toLowerCase() === clean)) {
      return { company_display: company, rule: "preferred" };
    }
    if (state.blockedCompanies.some((c) => String(c).trim().toLowerCase() === clean)) {
      return { company_display: company, rule: "blocked" };
    }
    return null;
  }

  function updateDetailOverrideBadge(company) {
    const badge = el("detail-company-override-badge");
    if (!badge) return;
    const ov = findCompanyOverride(company);
    if (!ov) {
      badge.classList.add("hidden");
      badge.textContent = "";
      return;
    }
    badge.classList.remove("hidden");
    badge.className = ov.rule === "preferred" ? "badge badge-success" : "badge badge-danger";
    badge.textContent = ov.rule === "preferred" ? "Preferred Company" : "Blocked Company";
  }

  function renderJobDetail(job) {
    state.selectedJobDetail = job;
    el("detail-empty").classList.add("hidden");
    el("detail-content").classList.remove("hidden");

    el("detail-id").textContent = `#${job.id}`;
    const sBadge = el("detail-status-badge");
    sBadge.className = statusBadgeClass(job.status);
    sBadge.textContent = job.status || "";

    el("detail-ats-badge").textContent = job.ats_type || "unknown";
    if (job.requires_login) {
      el("detail-login-badge").classList.remove("hidden");
    } else {
      el("detail-login-badge").classList.add("hidden");
    }

    el("detail-title").textContent = `${job.company || "Unknown Company"} — ${job.role || "Unknown Role"}`;
    const subParts = [job.location, job.workplace_type, job.job_id ? `Job ID: ${job.job_id}` : null].filter(Boolean);
    el("detail-subtitle").textContent = subParts.join(" | ");
    el("detail-fit-pill").textContent = job.fit_score != null ? `${job.fit_score}/10` : "-";

    const linksWrap = el("detail-links");
    linksWrap.innerHTML = "";
    const postingHref = safeHttpUrl(job.canonical_url);
    if (postingHref) {
      const a = document.createElement("a");
      a.href = postingHref;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "btn btn-secondary btn-sm";
      a.textContent = "Open Posting";
      linksWrap.appendChild(a);
    }
    const applyHref = safeHttpUrl(job.apply_url);
    if (applyHref && applyHref !== postingHref) {
      const a = document.createElement("a");
      a.href = applyHref;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "btn btn-secondary btn-sm";
      a.textContent = "Apply Link";
      linksWrap.appendChild(a);
    }

    const postingDetails = el("detail-posting-section");
    if (postingDetails) {
      postingDetails.open = false;
    }
    const postingTextEl = el("detail-posting-text");
    if (postingTextEl) {
      const raw = String(job.raw_text || "").replace(/\r\n/g, "\n");
      const lines = raw.split("\n");
      let startIdx = 0;
      while (startIdx < lines.length) {
        const trimmed = lines[startIdx].trim();
        if (!trimmed || /^(SOURCE_URL|DB_ID|ATS_TYPE)\s*:/i.test(trimmed)) {
          startIdx += 1;
        } else {
          break;
        }
      }
      const cleaned = lines.slice(startIdx).join("\n").trim();
      if (cleaned) {
        postingTextEl.textContent = cleaned;
        postingTextEl.classList.remove("muted");
      } else {
        postingTextEl.textContent = "Full posting text not available.";
        postingTextEl.classList.add("muted");
      }
    }

    el("detail-fit-reason").textContent = job.fit_reason || "(No fit reason recorded)";
    el("launch-command-box").classList.add("hidden");
    el("launch-command-box").textContent = "";

    const lcStatus = el("lifecycle-status");
    const hasOpt = Array.from(lcStatus.options).some((o) => o.value === job.status);
    lcStatus.value = hasOpt ? job.status : "TAILORED";
    el("lifecycle-follow-up").value = job.follow_up_at ? String(job.follow_up_at).trim().slice(0, 10) : "";
    el("lifecycle-stage").value = job.interview_stage || "";
    el("lifecycle-notes").value = job.outcome_notes || "";
    updateDetailOverrideBadge(job.company);

    updatePdfPreview(job);

    renderEvents(job.events || []);
    window.dispatchEvent(new CustomEvent("pause-resume:job-detail", { detail: { job } }));
  }

  function updatePdfPreview(job) {
    const tailorBtn = el("tailor-job-pdf-btn");
    if (tailorBtn) {
      tailorBtn.textContent = job.has_pdf ? "Regenerate" : "Generate";
    }
    const openLink = el("open-pdf-link");
    const previewWrap = el("pdf-preview-wrap");
    const pdfIframe = el("pdf-iframe");
    const missingMsg = el("pdf-missing-msg");
    const pdfUrl = `/api/jobs/${job.id}/pdf`;

    window.clearTimeout(updatePdfPreview._timer);

    if (job.has_pdf) {
      openLink.href = pdfUrl;
      openLink.classList.remove("hidden");
      previewWrap.classList.remove("hidden");
      missingMsg.classList.add("hidden");
      if (pdfIframe.dataset.pdfUrl !== pdfUrl) {
        pdfIframe.dataset.pdfUrl = pdfUrl;
        // Defer iframe navigation outside active Promise microtask checkpoints (avoids Firefox microtask reordering).
        updatePdfPreview._timer = window.setTimeout(() => {
          if (pdfIframe.dataset.pdfUrl === pdfUrl) {
            pdfIframe.src = pdfUrl;
          }
        }, 0);
      }
    } else {
      openLink.classList.add("hidden");
      openLink.removeAttribute("href");
      previewWrap.classList.add("hidden");
      missingMsg.classList.remove("hidden");
      if (pdfIframe.dataset.pdfUrl || pdfIframe.hasAttribute("src")) {
        pdfIframe.dataset.pdfUrl = "";
        updatePdfPreview._timer = window.setTimeout(() => {
          if (!pdfIframe.dataset.pdfUrl) {
            pdfIframe.removeAttribute("src");
          }
        }, 0);
      }
    }
  }

  function renderEvents(events) {
    el("events-count").textContent = String(events.length);
    const list = el("events-list");
    list.innerHTML = "";
    if (!events.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "No events logged.";
      list.appendChild(li);
      return;
    }
    for (const ev of events) {
      const li = document.createElement("li");
      const transition = ev.old_status
        ? `${ev.old_status} -> ${ev.new_status}`
        : `${ev.new_status}`;
      const strong = document.createElement("strong");
      strong.textContent = transition;
      li.appendChild(strong);

      const meta = document.createElement("span");
      meta.className = "muted mono";
      meta.textContent = ` (${formatTimestamp(ev.created_at)})`;
      li.appendChild(meta);

      if (ev.note) {
        const noteDiv = document.createElement("div");
        noteDiv.textContent = ev.note;
        li.appendChild(noteDiv);
      }
      list.appendChild(li);
    }
  }

  async function loadBoards() {
    const data = await apiFetch("/api/boards");
    state.boards = data.items || [];
    renderBoardsTable();
  }

  function renderBoardsTable() {
    const atsFilter = el("board-filter-ats").value.trim();
    const srcFilter = el("board-filter-source").value.trim();
    const stateFilter = el("board-filter-state").value.trim();
    const search = el("board-filter-search").value.trim().toLowerCase();

    const filtered = state.boards.filter((b) => {
      if (atsFilter && b.ats_type !== atsFilter) return false;
      if (srcFilter && b.source !== srcFilter) return false;
      if (stateFilter === "enabled" && !b.enabled) return false;
      if (stateFilter === "disabled" && b.enabled) return false;
      if (search) {
        const hay = `${b.company || ""} ${b.slug || ""}`.toLowerCase();
        if (!hay.includes(search)) return false;
      }
      return true;
    });

    el("boards-count-label").textContent = `${filtered.length} / ${state.boards.length} boards`;
    const tbody = el("boards-tbody");
    tbody.innerHTML = "";
    if (!filtered.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 11;
      td.className = "empty-cell";
      td.textContent = "No matching ATS boards.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const b of filtered) {
      const tr = document.createElement("tr");
      tr.dataset.boardId = String(b.id);

      const cells = [
        { text: String(b.id), cls: "mono" },
        { text: b.company || "-" },
        { text: b.ats_type || "-" },
        { text: b.slug || "-", cls: "mono" },
        { text: b.region || "global" },
        { text: b.source || "-" },
        { text: b.pinned ? "Yes" : "No" },
        { text: String(b.consecutive_errors ?? 0), cls: "mono" },
        { text: formatTimestamp(b.last_match_at), cls: "mono muted" },
      ];
      for (const c of cells) {
        const td = document.createElement("td");
        if (c.cls) td.className = c.cls;
        td.textContent = c.text;
        tr.appendChild(td);
      }

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = b.enabled ? "badge badge-success" : "badge badge-neutral";
      badge.textContent = b.enabled ? "Enabled" : "Disabled";
      tdStatus.appendChild(badge);
      tr.appendChild(tdStatus);

      const tdAct = document.createElement("td");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-secondary btn-sm";
      btn.textContent = b.enabled ? "Disable" : "Enable";
      btn.addEventListener("click", async () => {
        await runWithBtnSpinner(btn, async () => {
          try {
            await apiFetch(`/api/boards/${b.id}/toggle`, {
              method: "POST",
              body: JSON.stringify({ enabled: !b.enabled }),
            });
            showToast(`Board ${b.company || b.slug} ${!b.enabled ? "enabled" : "disabled"}.`, "success");
            await Promise.all([loadBoards(), loadSummary()]);
          } catch (err) {
            showToast(`Board toggle failed: ${err.message}`, "error");
          }
        });
      });
      tdAct.appendChild(btn);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    }
  }

  function renderRunsTable() {
    const tbody = el("runs-tbody");
    tbody.innerHTML = "";
    if (!state.runs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "empty-cell";
      td.textContent = "No discovery runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of state.runs) {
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

  async function loadAnalytics() {
    const data = await apiFetch("/api/analytics");
    state.analytics = data;
    renderAnalytics(data);
    await Promise.allSettled([loadPipelineRuns(), loadDigestPickerAndLatest()]);
  }

  function renderAnalytics(data) {
    el("an-total-jobs").textContent = String(data.total_jobs ?? 0);
    const cr = data.conversion_rates || {};
    el("an-sub-interview").textContent = `${cr.SUBMITTED_to_INTERVIEWING ?? 0}%`;
    el("an-sub-offer").textContent = `${cr.SUBMITTED_to_OFFER ?? 0}%`;

    renderFunnelSvg(data.funnel_stages || []);
    renderFitBuckets(data.fit_score_buckets || {});
    renderSourceAtsTable(data.by_source || {}, data.by_ats || {});
  }

  function renderFunnelSvg(stages) {
    const wrap = el("funnel-chart-wrap");
    wrap.innerHTML = "";
    if (!stages.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No funnel stages available.";
      wrap.appendChild(p);
      return;
    }

    const ns = "http://www.w3.org/2000/svg";
    const rowHeight = 40;
    const width = 900;
    const height = stages.length * rowHeight + 16;
    const labelX = 12;
    const barX = 180;
    const maxBarWidth = 480;
    const maxCount = Math.max(1, ...stages.map((s) => Number(s.count || 0)));

    const stageColors = {
      DISCOVERED: "#59636e",
      PREFILTER_PASSED: "#2b6cb0",
      AI_FILTER_PASSED: "#0891b2",
      TAILORED: "#0f6cbd",
      SUBMITTED: "#107c10",
      INTERVIEWING: "#6b21a8",
      OFFER: "#0b6a0b",
    };

    const stageLabels = {
      DISCOVERED: "Discovered",
      PREFILTER_PASSED: "Prefilter Passed",
      AI_FILTER_PASSED: "AI Filter Passed",
      TAILORED: "Tailored",
      SUBMITTED: "Submitted",
      INTERVIEWING: "Interviewing",
      OFFER: "Offer",
    };

    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("class", "funnel-svg");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Pipeline conversion funnel chart");

    stages.forEach((st, idx) => {
      const y = 8 + idx * rowHeight;
      const count = Number(st.count || 0);
      const barWidth = count > 0 ? Math.max(8, Math.round((count / maxCount) * maxBarWidth)) : 0;
      const color = stageColors[st.stage] || "#0f6cbd";

      const label = document.createElementNS(ns, "text");
      label.setAttribute("x", String(labelX));
      label.setAttribute("y", String(y + 21));
      label.setAttribute("font-size", "12");
      label.setAttribute("font-weight", "600");
      label.setAttribute("fill", "var(--text)");
      label.textContent = stageLabels[st.stage] || st.stage;
      svg.appendChild(label);

      const track = document.createElementNS(ns, "rect");
      track.setAttribute("x", String(barX));
      track.setAttribute("y", String(y + 6));
      track.setAttribute("width", String(maxBarWidth));
      track.setAttribute("height", "22");
      track.setAttribute("rx", "4");
      track.setAttribute("fill", "var(--badge-neutral-bg)");
      svg.appendChild(track);

      if (barWidth > 0) {
        const bar = document.createElementNS(ns, "rect");
        bar.setAttribute("x", String(barX));
        bar.setAttribute("y", String(y + 6));
        bar.setAttribute("width", String(barWidth));
        bar.setAttribute("height", "22");
        bar.setAttribute("rx", "4");
        bar.setAttribute("fill", color);
        svg.appendChild(bar);
      }

      const metrics = document.createElementNS(ns, "text");
      metrics.setAttribute("x", String(barX + maxBarWidth + 14));
      metrics.setAttribute("y", String(y + 21));
      metrics.setAttribute("font-size", "12");
      metrics.setAttribute("fill", "var(--text)");
      const convText =
        idx === 0
          ? `${count} (100% of funnel)`
          : `${count} (${st.conversion_from_prev_pct ?? 0}% prev | ${st.conversion_from_top_pct ?? 0}% top)`;
      metrics.textContent = convText;
      svg.appendChild(metrics);
    });

    wrap.appendChild(svg);
  }

  function renderFitBuckets(buckets) {
    const tbody = el("fit-buckets-tbody");
    tbody.innerHTML = "";
    const keys = Object.keys(buckets);
    if (!keys.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = "No fit score data.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const key of keys) {
      const b = buckets[key] || {};
      const tr = document.createElement("tr");
      const cells = [
        { text: key, cls: "mono" },
        { text: String(b.total ?? 0), cls: "mono" },
        { text: String(b.submitted ?? 0), cls: "mono" },
        { text: String(b.interviewing ?? 0), cls: "mono" },
        { text: String(b.offer ?? 0), cls: "mono" },
        { text: `${b.interview_rate_pct ?? 0}%`, cls: "mono" },
      ];
      for (const c of cells) {
        const td = document.createElement("td");
        if (c.cls) td.className = c.cls;
        td.textContent = c.text;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  function renderSourceAtsTable(bySource, byAts) {
    const tbody = el("source-ats-tbody");
    tbody.innerHTML = "";
    const rows = [];
    for (const [k, v] of Object.entries(bySource)) {
      rows.push({ label: `source: ${k}`, ...v });
    }
    for (const [k, v] of Object.entries(byAts)) {
      rows.push({ label: `ats: ${k}`, ...v });
    }
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = "No source or ATS data.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of rows) {
      const tr = document.createElement("tr");
      const cells = [
        { text: r.label },
        { text: String(r.total ?? 0), cls: "mono" },
        { text: String(r.tailored ?? 0), cls: "mono" },
        { text: String(r.submitted ?? 0), cls: "mono" },
        { text: String(r.interviewing ?? 0), cls: "mono" },
        { text: String(r.offer ?? 0), cls: "mono" },
      ];
      for (const c of cells) {
        const td = document.createElement("td");
        if (c.cls) td.className = c.cls;
        td.textContent = c.text;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
  }

  async function loadVault() {
    const params = new URLSearchParams();
    const q = el("vault-search").value.trim();
    const tag = el("vault-source-filter").value.trim();
    if (q) params.set("q", q);
    if (tag) params.set("tag", tag);
    const qs = params.toString();
    const data = await apiFetch(qs ? `/api/answer-pool?${qs}` : "/api/answer-pool");
    state.vaultItems = data.items || [];
    const total = data.total ?? state.vaultItems.length;
    const counts = data.counts || {};
    if (typeof counts.human === "number" && typeof counts.auto === "number") {
      el("vault-count-label").textContent = `${total} answers (${counts.human} Human · ${counts.auto} Auto)`;
    } else {
      el("vault-count-label").textContent = `${total} answers`;
    }
    renderVaultList();
  }

  function renderVaultList() {
    const wrap = el("vault-list");
    wrap.innerHTML = "";
    if (!state.vaultItems.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No Answer Pool entries match your filter.";
      wrap.appendChild(p);
      return;
    }

    for (const ans of state.vaultItems) {
      const tag = ans.tag === "Auto" ? "Auto" : "Human";
      const isAuto = tag === "Auto";

      const card = document.createElement("div");
      card.className = isAuto ? "vault-item vault-item-auto" : "vault-item";

      const head = document.createElement("div");
      head.className = "vault-item-head";

      const qInput = document.createElement("input");
      qInput.type = "text";
      qInput.className = "vault-question-input";
      qInput.value = ans.question_text || "";
      qInput.setAttribute("aria-label", "Question text");
      head.appendChild(qInput);

      const tagBadge = document.createElement("span");
      tagBadge.className = isAuto ? "badge badge-auto" : "badge badge-human";
      tagBadge.textContent = tag;
      head.appendChild(tagBadge);

      card.appendChild(head);

      if (isAuto) {
        const hint = document.createElement("p");
        hint.className = "vault-auto-hint";
        hint.textContent = "Auto-drafted — review & save to mark as Human";
        card.appendChild(hint);
      }

      const aTextarea = document.createElement("textarea");
      aTextarea.value = ans.answer_text || "";
      aTextarea.setAttribute("aria-label", "Answer text");
      card.appendChild(aTextarea);

      const foot = document.createElement("div");
      foot.className = "answer-item-foot";

      const ts = document.createElement("span");
      ts.className = "muted mono";
      ts.style.fontSize = "11px";
      ts.textContent = ans.updated_at ? `Updated ${formatTimestamp(ans.updated_at)}` : "";
      foot.appendChild(ts);

      const btns = document.createElement("div");
      btns.className = "action-buttons";

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-secondary btn-sm";
      saveBtn.textContent = "Save";
      saveBtn.addEventListener("click", async () => {
        await runWithBtnSpinner(saveBtn, async () => {
          try {
            await apiFetch(`/api/answer-pool/${ans.id}`, {
              method: "PUT",
              body: JSON.stringify({
                question_text: qInput.value,
                answer_text: aTextarea.value,
              }),
            });
            showToast(
              isAuto ? "Saved answer and marked as Human." : "Answer Pool entry updated.",
              "success"
            );
            await Promise.all([loadVault(), loadSummary()]);
          } catch (err) {
            showToast(`Failed to update Answer Pool entry: ${err.message}`, "error");
          }
        }, "Saving...");
      });
      btns.appendChild(saveBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        await runWithBtnSpinner(delBtn, async () => {
          try {
            await apiFetch(`/api/answer-pool/${ans.id}`, { method: "DELETE" });
            showToast("Answer deleted from pool.", "success");
            await Promise.all([loadVault(), loadSummary()]);
          } catch (err) {
            showToast(`Delete failed: ${err.message}`, "error");
          }
        }, "Deleting...");
      });
      btns.appendChild(delBtn);

      foot.appendChild(btns);
      card.appendChild(foot);
      wrap.appendChild(card);
    }
  }

  async function loadFiltersMeta() {
    try {
      const data = await apiFetch("/api/filters");
      state.filtersMeta = data || {};
      const activeName = data?.active_preset || data?.active_profile || "";
      const presetsMap = data?.presets || data?.profiles || {};
      const activePreset = (activeName && presetsMap[activeName]) || data?.active || {};
      state.preferredCompanies = Array.isArray(activePreset?.preferred_companies)
        ? activePreset.preferred_companies
        : (Array.isArray(data?.preferred_companies) ? data.preferred_companies : []);
      state.blockedCompanies = Array.isArray(activePreset?.blocked_companies)
        ? activePreset.blocked_companies
        : (Array.isArray(data?.blocked_companies) ? data.blocked_companies : []);

      const select = el("jobs-intake-profile");
      if (select && select.tagName === "SELECT") {
        const prev = select.value;
        select.innerHTML = "";
        const defOpt = document.createElement("option");
        defOpt.value = "";
        defOpt.textContent = activeName ? `Active Preset (${activeName})` : "Active Preset (Default)";
        select.appendChild(defOpt);

        const names = Array.isArray(presetsMap) ? presetsMap : Object.keys(presetsMap);
        for (const name of names) {
          if (!name) continue;
          const opt = document.createElement("option");
          opt.value = name;
          opt.textContent = name;
          select.appendChild(opt);
        }
        if (prev && Array.from(select.options).some((o) => o.value === prev)) {
          select.value = prev;
        }
      }

      if (state.selectedJobDetail) {
        updateDetailOverrideBadge(state.selectedJobDetail.company);
      }
    } catch (_) {
      // Filters metadata is optional during early boot or minimal test fixtures
    }
  }

  async function loadPipelineRuns() {
    const data = await apiFetch("/api/ops/runs?limit=20");
    state.pipelineRuns = data.items || [];
    el("pipeline-runs-count-label").textContent = `${data.total ?? state.pipelineRuns.length} runs`;
    renderPipelineRunsTable();
  }

  function renderPipelineRunsTable() {
    const tbody = el("pipeline-runs-tbody");
    tbody.innerHTML = "";
    if (!state.pipelineRuns.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 13;
      td.className = "empty-cell";
      td.textContent = "No daily pipeline runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of state.pipelineRuns) {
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

  function appendInlineMarkdown(parent, text) {
    const str = String(text || "");
    if (/^_[^_]+_$/.test(str)) {
      const em = document.createElement("em");
      em.textContent = str.slice(1, -1);
      parent.appendChild(em);
      return;
    }
    const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
    let lastIdx = 0;
    let match = tokenRe.exec(str);
    while (match !== null) {
      if (match.index > lastIdx) {
        parent.appendChild(document.createTextNode(str.slice(lastIdx, match.index)));
      }
      const token = match[0];
      if (token.startsWith("**") && token.endsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = token.slice(2, -2);
        parent.appendChild(strong);
      } else if (token.startsWith("`") && token.endsWith("`")) {
        const code = document.createElement("code");
        code.textContent = token.slice(1, -1);
        parent.appendChild(code);
      }
      lastIdx = tokenRe.lastIndex;
      match = tokenRe.exec(str);
    }
    if (lastIdx < str.length) {
      parent.appendChild(document.createTextNode(str.slice(lastIdx)));
    }
  }

  function hasUnescapedPipe(line) {
    for (let i = 0; i < line.length; i++) {
      if (line[i] === "|") {
        let backslashes = 0;
        for (let j = i - 1; j >= 0 && line[j] === "\\"; j--) {
          backslashes++;
        }
        if (backslashes % 2 === 0) return true;
      }
    }
    return false;
  }

  function splitPipeTableRow(line) {
    let s = String(line || "").trim();
    if (s.startsWith("|")) {
      s = s.slice(1);
    }
    if (s.endsWith("|")) {
      let backslashes = 0;
      for (let j = s.length - 2; j >= 0 && s[j] === "\\"; j--) {
        backslashes++;
      }
      if (backslashes % 2 === 0) {
        s = s.slice(0, -1);
      }
    }

    const cells = [];
    let cur = "";
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (ch === "\\" && i + 1 < s.length && (s[i + 1] === "|" || s[i + 1] === "\\")) {
        cur += s[i + 1];
        i++;
      } else if (ch === "|") {
        cells.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    cells.push(cur.trim());
    return cells;
  }

  function parseTableAlignments(line, expectedCols) {
    if (!line || !hasUnescapedPipe(line)) return null;
    const cells = splitPipeTableRow(line);
    if (!cells.length || cells.length !== expectedCols) return null;
    const alignments = [];
    for (const raw of cells) {
      const spec = raw.trim();
      if (!/^:?-+:?$/.test(spec)) return null;
      const left = spec.startsWith(":");
      const right = spec.endsWith(":");
      if (left && right) {
        alignments.push("center");
      } else if (right) {
        alignments.push("right");
      } else if (left) {
        alignments.push("left");
      } else {
        alignments.push(null);
      }
    }
    return alignments;
  }

  function applyCellAlignment(cellEl, align) {
    if (align === "left" || align === "center" || align === "right") {
      cellEl.classList.add(`align-${align}`);
      cellEl.style.textAlign = align;
    }
  }

  function buildMarkdownTable(headerCells, alignments, bodyRows) {
    const wrap = document.createElement("div");
    wrap.className = "table-wrap digest-table-wrap";

    const table = document.createElement("table");
    table.className = "digest-table";

    const thead = document.createElement("thead");
    const headTr = document.createElement("tr");
    headerCells.forEach((cellText, colIdx) => {
      const th = document.createElement("th");
      applyCellAlignment(th, alignments[colIdx]);
      appendInlineMarkdown(th, cellText);
      headTr.appendChild(th);
    });
    thead.appendChild(headTr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    for (const rowCells of bodyRows) {
      const tr = document.createElement("tr");
      for (let colIdx = 0; colIdx < headerCells.length; colIdx++) {
        const td = document.createElement("td");
        applyCellAlignment(td, alignments[colIdx]);
        const val = colIdx < rowCells.length ? rowCells[colIdx] : "";
        appendInlineMarkdown(td, val);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderMarkdownSafe(container, mdText) {
    container.innerHTML = "";
    const lines = String(mdText || "").split(/\r?\n/);
    let currentList = null;

    const flushList = () => {
      if (currentList) {
        container.appendChild(currentList);
        currentList = null;
      }
    };

    let i = 0;
    while (i < lines.length) {
      const line = lines[i].trimEnd();
      const trimmed = line.trim();
      if (!trimmed) {
        flushList();
        i++;
        continue;
      }
      if (/^---+$/.test(trimmed)) {
        flushList();
        container.appendChild(document.createElement("hr"));
        i++;
        continue;
      }
      if (trimmed.startsWith("### ")) {
        flushList();
        const h3 = document.createElement("h3");
        appendInlineMarkdown(h3, trimmed.slice(4));
        container.appendChild(h3);
        i++;
        continue;
      }
      if (trimmed.startsWith("## ")) {
        flushList();
        const h2 = document.createElement("h2");
        appendInlineMarkdown(h2, trimmed.slice(3));
        container.appendChild(h2);
        i++;
        continue;
      }
      if (trimmed.startsWith("# ")) {
        flushList();
        const h1 = document.createElement("h1");
        appendInlineMarkdown(h1, trimmed.slice(2));
        container.appendChild(h1);
        i++;
        continue;
      }
      if (/^[-*]\s+/.test(trimmed)) {
        if (!currentList) {
          currentList = document.createElement("ul");
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, trimmed.replace(/^[-*]\s+/, ""));
        currentList.appendChild(li);
        i++;
        continue;
      }

      if (hasUnescapedPipe(trimmed) && i + 1 < lines.length) {
        const headerCells = splitPipeTableRow(trimmed);
        const alignments = parseTableAlignments(lines[i + 1].trim(), headerCells.length);
        if (alignments !== null) {
          flushList();
          i += 2;
          const bodyRows = [];
          while (i < lines.length) {
            const rowTrimmed = lines[i].trim();
            if (
              !rowTrimmed ||
              /^---+$/.test(rowTrimmed) ||
              /^#{1,6}\s+/.test(rowTrimmed) ||
              /^[-*]\s+/.test(rowTrimmed) ||
              !hasUnescapedPipe(rowTrimmed)
            ) {
              break;
            }
            bodyRows.push(splitPipeTableRow(rowTrimmed));
            i++;
          }
          container.appendChild(buildMarkdownTable(headerCells, alignments, bodyRows));
          continue;
        }
      }

      flushList();
      const p = document.createElement("p");
      appendInlineMarkdown(p, trimmed);
      container.appendChild(p);
      i++;
    }
    flushList();
  }

  async function loadHome() {
    const container = el("home-markdown");
    if (!container) return;
    const data = await apiFetch("/api/home");
    renderMarkdownSafe(container, (data && data.content) || "");
  }

  function renderDigestPayload(data) {
    state.digest = data;
    const viewer = el("digest-viewer");
    const meta = el("digest-meta");
    if (!viewer || !meta) return;
    if (!data || !data.exists) {
      meta.textContent = "No digest available";
      viewer.innerHTML = "";
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No daily Markdown digest found yet.";
      viewer.appendChild(p);
      return;
    }
    meta.textContent = `${data.filename || "digest.md"} (${data.date || ""})`;
    renderMarkdownSafe(viewer, data.text || data.content || "");
  }

  async function loadLatestDigest() {
    const data = await apiFetch("/api/ops/digest/latest");
    renderDigestPayload(data);
  }

  async function loadDigestByFilename(filename) {
    if (!filename) {
      await loadLatestDigest();
      return;
    }
    const encoded = String(filename)
      .split("/")
      .map((part) => encodeURIComponent(part))
      .join("/");
    const data = await apiFetch(`/api/ops/digest/${encoded}`);
    renderDigestPayload(data);
  }

  async function loadDigestPickerAndLatest() {
    const select = el("digest-date-select");
    if (!select) {
      await loadLatestDigest();
      return;
    }
    const prevValue = select.value;
    try {
      const listRes = await apiFetch("/api/ops/digests");
      const digests = Array.isArray(listRes?.digests) ? listRes.digests : [];
      select.innerHTML = "";
      if (!digests.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No digests available";
        select.appendChild(opt);
        await loadLatestDigest();
        return;
      }
      digests.forEach((d, idx) => {
        const opt = document.createElement("option");
        opt.value = d.filename || "";
        const dateLabel = d.date || d.filename || "";
        opt.textContent = idx === 0 ? `${dateLabel} (Latest)` : dateLabel;
        select.appendChild(opt);
      });
      const stillExists = prevValue && digests.some((d) => d.filename === prevValue);
      const chosen = stillExists ? prevValue : (digests[0].filename || "");
      select.value = chosen;
      await loadDigestByFilename(chosen);
    } catch (_) {
      await loadLatestDigest();
    }
  }

  function clearJobSelection() {
    state.selectedJobId = null;
    state.selectedJobDetail = null;
    const detailContent = el("detail-content");
    const detailEmpty = el("detail-empty");
    if (detailContent) detailContent.classList.add("hidden");
    if (detailEmpty) detailEmpty.classList.remove("hidden");
  }

  function splitCsvList(raw) {
    if (!raw || typeof raw !== "string") return [];
    return raw.split(",").map((s) => s.trim()).filter(Boolean);
  }

  function joinCsvList(arr) {
    return Array.isArray(arr) ? arr.join(", ") : "";
  }

  function activateResumeBankSubtab(subtab) {
    document.querySelectorAll(".rb-subtab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.rbSubtab === subtab);
    });
    document.querySelectorAll(".rb-subpanel").forEach((p) => {
      p.classList.toggle("active", p.id === `rb-panel-${subtab}`);
    });
    const previewCard = document.querySelector(".rb-preview-card");
    if (previewCard) {
      previewCard.classList.toggle("hidden", subtab === "app-profile");
    }
    window.dispatchEvent(new CustomEvent("pause-resume:rb-subtab", { detail: { subtab } }));
  }

  function showRbResetFeedback(actionLabel, _data) {
    const msg = `${actionLabel} Profile saved. Run Filter in Jobs to refresh job scores and resumes.`;
    showToast(msg, "success");
  }

  function syncRbHeaderFromDom() {
    if (!state.resumeBank) return null;
    const bank = state.resumeBank.bank;
    bank.header.full_name = el("rb-full-name").value;
    bank.selection_limits = {
      max_experience_entries: Number(el("rb-limit-exp").value),
      max_bullets_per_experience: Number(el("rb-limit-exp-bullets").value),
      max_projects: Number(el("rb-limit-proj").value),
      max_bullets_per_project: Number(el("rb-limit-proj-bullets").value),
      max_skills_per_category: Number(el("rb-limit-skills").value),
      max_publications: Number(el("rb-limit-pubs").value),
      min_page_fill_ratio: Number(el("rb-limit-fill").value),
    };
    if (window.ProfilePublications) {
      window.ProfilePublications.syncPinnedSectionsFromDom(bank, el("rb-pinned-sections-list"));
    }
    return bank;
  }

  function syncRbSkillsRulesFromDom() {
    if (!state.resumeBank) return null;
    state.resumeBank.skills.rules = {
      max_tier3_total: Number(el("rb-skills-max-tier3").value),
      prefer_substantiated: el("rb-skills-prefer-substantiated").checked,
    };
    return state.resumeBank.skills;
  }

  function syncRbTemplateFromDom() {
    if (!state.resumeBank) return null;
    const tplEl = el("rb-template-editor");
    if (!tplEl) return state.resumeBank.template || null;
    state.resumeBank.template = {
      ...(state.resumeBank.template || { is_custom: false }),
      content: tplEl.value,
    };
    return state.resumeBank.template;
  }

  function clearRbErrorEl(node) {
    if (!node) return;
    node.classList.remove("rb-field-error");
    if (node.dataset.rbOrigTitle !== undefined) {
      node.title = node.dataset.rbOrigTitle;
      delete node.dataset.rbOrigTitle;
    } else if (node.dataset.rbErrTitle) {
      node.removeAttribute("title");
    }
    delete node.dataset.rbErrTitle;
    if (node.classList.contains("le-wrap") || node.classList.contains("le-root")) {
      const rich = node.querySelector(".le-rich-surface");
      if (rich) rich.removeAttribute("title");
      node.querySelectorAll(":scope > .rb-field-error-msg").forEach((m) => m.remove());
    }
  }

  function markRbErrorEl(node, detail) {
    if (!node) return;
    node.classList.add("rb-field-error");
    if (detail) {
      if (node.dataset.rbOrigTitle === undefined && node.title) {
        node.dataset.rbOrigTitle = node.title;
      }
      node.dataset.rbErrTitle = "1";
      node.title = node.dataset.rbErrTitle && node.title && node.title !== detail && !node.dataset.rbOrigTitle
        ? `${node.title}\n${detail}`
        : detail;
      if (node.classList.contains("le-wrap") || node.classList.contains("le-root")) {
        const rich = node.querySelector(".le-rich-surface");
        if (rich) rich.title = node.title;
        let msgEl = node.querySelector(":scope > .rb-field-error-msg");
        if (!msgEl) {
          msgEl = document.createElement("div");
          msgEl.className = "rb-field-error-msg";
          node.appendChild(msgEl);
        }
        msgEl.textContent = node.title;
      }
    }
  }

  function applyResumeBankLayoutHighlights() {
    const root = el("tab-resume-bank");
    if (!root) return;

    root.querySelectorAll(".rb-subtab-btn.rb-subtab-has-error").forEach((btn) => {
      btn.classList.remove("rb-subtab-has-error");
      if (btn.dataset.rbOrigTitle !== undefined) {
        btn.title = btn.dataset.rbOrigTitle;
        delete btn.dataset.rbOrigTitle;
      } else if (btn.dataset.rbErrTitle) {
        btn.removeAttribute("title");
      }
      delete btn.dataset.rbErrTitle;
    });
    root.querySelectorAll(".rb-field-error").forEach((node) => clearRbErrorEl(node));

    const issues = Array.isArray(state.resumeBankLayoutIssues) ? state.resumeBankLayoutIssues : [];
    for (const issue of issues) {
      if (!issue || typeof issue !== "object") continue;
      const subtab = issue.subtab || "";
      const detail = issue.detail || "Resume layout overflow detected.";

      if (subtab) {
        root.querySelectorAll(".rb-subtab-btn").forEach((btn) => {
          if (btn.dataset.rbSubtab === subtab) {
            btn.classList.add("rb-subtab-has-error");
            btn.dataset.rbErrTitle = "1";
            btn.title = btn.title && btn.title !== detail ? `${btn.title}\n${detail}` : detail;
          }
        });
      }

      const targets = [];
      if (issue.bullet_id) {
        root.querySelectorAll("[data-rb-bullet-id]").forEach((node) => {
          if (
            node.dataset.rbBulletId === issue.bullet_id &&
            (!subtab || node.dataset.rbSubtab === subtab)
          ) {
            targets.push(node);
          }
        });
      } else if (issue.entry_id && issue.field) {
        root.querySelectorAll("[data-rb-entry-id][data-rb-field]").forEach((node) => {
          if (
            node.dataset.rbSubtab === subtab &&
            node.dataset.rbEntryId === issue.entry_id &&
            node.dataset.rbField === issue.field
          ) {
            targets.push(node);
          }
        });
      } else if (issue.field) {
        root.querySelectorAll("[data-rb-field]").forEach((node) => {
          if (
            (!subtab || node.dataset.rbSubtab === subtab || issue.kind === "page_overflow") &&
            node.dataset.rbField === issue.field
          ) {
            if (issue.kind === "page_overflow" && node.dataset.pinnedSection && node.dataset.pinnedSection !== subtab) {
              return;
            }
            targets.push(node);
          }
        });
      }

      if (issue.kind === "page_overflow" && subtab) {
        const pinnedCb = root.querySelector(`input[data-pinned-section="${CSS.escape(subtab)}"]`);
        if (pinnedCb) targets.push(pinnedCb.closest("label") || pinnedCb);
        root.querySelectorAll("[data-rb-pinned='true']").forEach((card) => {
          if (card.dataset.rbSubtab === subtab) targets.push(card);
        });
      }

      for (const target of targets) {
        markRbErrorEl(target, detail);
        const leWrap = target.closest ? target.closest(".le-wrap, .le-root") : null;
        if (leWrap) markRbErrorEl(leWrap, detail);
      }
    }
  }

  async function saveAllResumeBankSections(actionLabel, triggerBtn) {
    if (!state.resumeBank) return null;
    syncRbHeaderFromDom();
    syncRbSkillsRulesFromDom();
    syncRbTemplateFromDom();

    const tplContent = state.resumeBank.template?.content;
    if (typeof tplContent === "string" && !tplContent.trim()) {
      showToast("template.tex cannot be empty.", "error");
      return null;
    }

    const activeProjId =
      (state.resumeBank.projects || [])[state.rbSelectedProjectIdx]?.id || null;

    return await runWithBtnSpinner(triggerBtn, async () => {
      try {
        const res = await apiFetch("/api/resume-bank/all", {
          method: "PUT",
          body: JSON.stringify({
            bank: state.resumeBank.bank,
            experiences: state.resumeBank.experiences,
            educations: state.resumeBank.educations,
            publications: state.resumeBank.publications || [],
            skills: state.resumeBank.skills,
            projects: state.resumeBank.projects || [],
            template: state.resumeBank.template,
          }),
        });
        if (activeProjId && Array.isArray(res.projects)) {
          const nextIdx = res.projects.findIndex((p) => p.id === activeProjId);
          if (nextIdx >= 0) state.rbSelectedProjectIdx = nextIdx;
        }
        applyLoadedResumeBank(res);
        showRbResetFeedback(actionLabel || "Saved Resume Bank.", res);
        await afterResumeBankMutation();
        return res;
      } catch (err) {
        showToast(`Save Resume Bank failed: ${err.message}`, "error");
        return null;
      }
    }, "Saving...");
  }

  function attachLatexField(inputEl, opts) {
    if (window.LatexEditor && typeof window.LatexEditor.attach === "function") {
      window.LatexEditor.attach(inputEl, opts);
    }
    return inputEl;
  }

  function renderRbBulletCards(container, bullets, onMutate, subtab, entryId) {
    container.innerHTML = "";
    bullets.forEach((b, idx) => {
      const card = document.createElement("div");
      card.className = "rb-bullet-card";

      const rowTop = document.createElement("div");
      rowTop.className = "rb-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Bullet ID (e.g. exp_role_b1)";
      idIn.value = b.id || "";
      idIn.className = "mono rb-row-grow";
      idIn.addEventListener("input", () => {
        b.id = idIn.value;
      });
      rowTop.appendChild(idIn);

      const reqLbl = document.createElement("label");
      reqLbl.className = "rb-checkbox-label";
      const reqCb = document.createElement("input");
      reqCb.type = "checkbox";
      reqCb.checked = Boolean(b.required);
      reqCb.addEventListener("change", () => {
        b.required = reqCb.checked;
      });
      reqLbl.appendChild(reqCb);
      const reqTxt = document.createElement("span");
      reqTxt.textContent = "Required";
      reqLbl.appendChild(reqTxt);
      rowTop.appendChild(reqLbl);

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = bullets[idx - 1];
        bullets[idx - 1] = bullets[idx];
        bullets[idx] = tmp;
        onMutate();
      });
      rowTop.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === bullets.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = bullets[idx + 1];
        bullets[idx + 1] = bullets[idx];
        bullets[idx] = tmp;
        onMutate();
      });
      rowTop.appendChild(downBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => {
        bullets.splice(idx, 1);
        onMutate();
      });
      rowTop.appendChild(delBtn);
      card.appendChild(rowTop);

      const textIn = document.createElement("textarea");
      textIn.rows = 2;
      textIn.placeholder = "Bullet text (LaTeX special chars auto-escaped, or toggle Raw)...";
      if (subtab) textIn.dataset.rbSubtab = subtab;
      if (entryId) textIn.dataset.rbEntryId = entryId;
      textIn.dataset.rbField = "bullets";
      textIn.dataset.rbBulletId = b.id || "";
      textIn.value = b.text || "";
      textIn.addEventListener("input", () => {
        b.text = textIn.value;
      });
      card.appendChild(textIn);
      attachLatexField(textIn, {
        defaultMode: "rich",
        bulletMode: "single",
        multiline: false,
        inline: false,
      });

      const rowMeta = document.createElement("div");
      rowMeta.className = "rb-row";

      const exclIn = document.createElement("input");
      exclIn.type = "text";
      exclIn.placeholder = "exclusive_group (optional)";
      exclIn.value = b.exclusive_group || "";
      exclIn.className = "rb-row-grow";
      exclIn.addEventListener("input", () => {
        b.exclusive_group = exclIn.value.trim() || null;
      });
      rowMeta.appendChild(exclIn);

      const skillsIn = document.createElement("input");
      skillsIn.type = "text";
      skillsIn.placeholder = "skills (comma-separated IDs)";
      skillsIn.value = joinCsvList(b.skills);
      skillsIn.className = "rb-row-grow";
      skillsIn.addEventListener("input", () => {
        b.skills = splitCsvList(skillsIn.value);
      });
      rowMeta.appendChild(skillsIn);

      const tagsIn = document.createElement("input");
      tagsIn.type = "text";
      tagsIn.placeholder = "tags (comma-separated)";
      tagsIn.value = joinCsvList(b.tags);
      tagsIn.className = "rb-row-grow";
      tagsIn.addEventListener("input", () => {
        b.tags = splitCsvList(tagsIn.value);
      });
      rowMeta.appendChild(tagsIn);

      card.appendChild(rowMeta);
      container.appendChild(card);
    });
  }

  function renderRbHeaderSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const bank = rb.bank;
    const hdr = bank.header;

    const fullNameEl = el("rb-full-name");
    fullNameEl.dataset.rbSubtab = "header";
    fullNameEl.dataset.rbField = "full_name";
    fullNameEl.value = hdr.full_name || "";
    if (!fullNameEl.dataset.rbBound) {
      fullNameEl.dataset.rbBound = "1";
      fullNameEl.addEventListener("input", () => {
        if (state.resumeBank?.bank?.header) {
          state.resumeBank.bank.header.full_name = fullNameEl.value;
        }
      });
    }
    attachLatexField(fullNameEl, { defaultMode: "rich", inline: true });

    const contactsWrap = el("rb-contact-items-list");
    contactsWrap.dataset.rbSubtab = "header";
    contactsWrap.dataset.rbField = "contact_items";
    contactsWrap.innerHTML = "";
    (hdr.contact_items || []).forEach((item, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "rb-row-grow";
      inp.value = item;
      inp.addEventListener("input", () => {
        hdr.contact_items[idx] = inp.value;
      });
      row.appendChild(inp);
      attachLatexField(inp, { defaultMode: "rich", inline: true });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        hdr.contact_items.splice(idx, 1);
        renderRbHeaderSection();
      });
      row.appendChild(del);
      contactsWrap.appendChild(row);
    });

    const linksWrap = el("rb-links-list");
    linksWrap.innerHTML = "";
    (hdr.links || []).forEach((ln, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";

      const lblIn = document.createElement("input");
      lblIn.type = "text";
      lblIn.placeholder = "Label (e.g. GitHub)";
      lblIn.value = ln.label || "";
      lblIn.addEventListener("input", () => {
        ln.label = lblIn.value;
      });
      row.appendChild(lblIn);
      attachLatexField(lblIn, { defaultMode: "rich", inline: true });

      const urlIn = document.createElement("input");
      urlIn.type = "text";
      urlIn.placeholder = "https://...";
      urlIn.className = "rb-row-grow";
      urlIn.value = ln.url || "";
      urlIn.addEventListener("input", () => {
        ln.url = urlIn.value;
      });
      row.appendChild(urlIn);

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        hdr.links.splice(idx, 1);
        renderRbHeaderSection();
      });
      row.appendChild(del);
      linksWrap.appendChild(row);
    });

    const secWrap = el("rb-section-order-list");
    secWrap.innerHTML = "";
    const order = bank.section_order || [];
    const titles = bank.section_titles || {};
    order.forEach((secKey, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";

      const badge = document.createElement("span");
      badge.className = "badge badge-neutral mono";
      badge.textContent = secKey;
      row.appendChild(badge);

      const titleIn = document.createElement("input");
      titleIn.type = "text";
      titleIn.className = "rb-row-grow";
      titleIn.value = titles[secKey] || secKey;
      titleIn.addEventListener("input", () => {
        titles[secKey] = titleIn.value;
      });
      row.appendChild(titleIn);
      attachLatexField(titleIn, { defaultMode: "rich", inline: true });

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = order[idx - 1];
        order[idx - 1] = order[idx];
        order[idx] = tmp;
        renderRbHeaderSection();
      });
      row.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === order.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = order[idx + 1];
        order[idx + 1] = order[idx];
        order[idx] = tmp;
        renderRbHeaderSection();
      });
      row.appendChild(downBtn);
      secWrap.appendChild(row);
    });

    const lim = bank.selection_limits || {};
    el("rb-limit-exp").value = String(lim.max_experience_entries ?? 3);
    el("rb-limit-exp-bullets").value = String(lim.max_bullets_per_experience ?? 4);
    el("rb-limit-proj").value = String(lim.max_projects ?? 2);
    el("rb-limit-proj-bullets").value = String(lim.max_bullets_per_project ?? 3);
    el("rb-limit-skills").value = String(lim.max_skills_per_category ?? 10);
    el("rb-limit-pubs").value = String(lim.max_publications ?? 2);
    el("rb-limit-fill").value = String(lim.min_page_fill_ratio ?? 0.9);
    for (const limId of [
      "rb-limit-exp",
      "rb-limit-exp-bullets",
      "rb-limit-proj",
      "rb-limit-proj-bullets",
      "rb-limit-skills",
      "rb-limit-pubs",
      "rb-limit-fill",
    ]) {
      const limEl = el(limId);
      if (limEl && !limEl.dataset.rbBound) {
        limEl.dataset.rbBound = "1";
        limEl.addEventListener("input", () => {
          syncRbHeaderFromDom();
        });
      }
    }

    if (window.ProfilePublications) {
      window.ProfilePublications.renderPinnedSections(bank, el("rb-pinned-sections-list"));
    }
  }

  function renderRbExperienceSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const wrap = el("rb-experience-list");
    wrap.innerHTML = "";
    const exps = rb.experiences || [];
    if (!exps.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No experience roles yet. Click '+ Add Role' to add one.";
      wrap.appendChild(p);
      return;
    }

    exps.forEach((exp, idx) => {
      const card = document.createElement("div");
      card.className = "rb-entry-card";
      card.dataset.rbSubtab = "experience";
      card.dataset.rbEntryId = exp.id || "";
      card.dataset.rbPinned = exp.pinned ? "true" : "false";

      const head = document.createElement("div");
      head.className = "rb-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Role ID";
      idIn.className = "mono";
      idIn.value = exp.id || "";
      idIn.addEventListener("input", () => {
        exp.id = idIn.value;
        card.dataset.rbEntryId = exp.id;
        card.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
          elNode.dataset.rbEntryId = exp.id;
        });
      });
      head.appendChild(idIn);

      const compIn = document.createElement("input");
      compIn.type = "text";
      compIn.placeholder = "Company";
      compIn.className = "rb-row-grow";
      compIn.dataset.rbSubtab = "experience";
      compIn.dataset.rbEntryId = exp.id || "";
      compIn.dataset.rbField = "company";
      compIn.value = exp.company || "";
      compIn.addEventListener("input", () => {
        exp.company = compIn.value;
      });
      head.appendChild(compIn);
      attachLatexField(compIn, { defaultMode: "rich", inline: true });

      const pinLbl = document.createElement("label");
      pinLbl.className = "rb-checkbox-label";
      const pinCb = document.createElement("input");
      pinCb.type = "checkbox";
      pinCb.checked = Boolean(exp.pinned);
      pinCb.addEventListener("change", () => {
        exp.pinned = pinCb.checked;
        card.dataset.rbPinned = exp.pinned ? "true" : "false";
      });
      pinLbl.appendChild(pinCb);
      const pinTxt = document.createElement("span");
      pinTxt.textContent = "Pinned";
      pinLbl.appendChild(pinTxt);
      head.appendChild(pinLbl);

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "btn btn-secondary btn-sm";
      upBtn.textContent = "Up";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => {
        const tmp = exps[idx - 1];
        exps[idx - 1] = exps[idx];
        exps[idx] = tmp;
        renderRbExperienceSection();
      });
      head.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "btn btn-secondary btn-sm";
      downBtn.textContent = "Down";
      downBtn.disabled = idx === exps.length - 1;
      downBtn.addEventListener("click", () => {
        const tmp = exps[idx + 1];
        exps[idx + 1] = exps[idx];
        exps[idx] = tmp;
        renderRbExperienceSection();
      });
      head.appendChild(downBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Remove Role";
      delBtn.addEventListener("click", () => {
        exps.splice(idx, 1);
        renderRbExperienceSection();
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const row2 = document.createElement("div");
      row2.className = "rb-row";
      const fields = [
        ["title", "Job Title", "rb-row-grow"],
        ["location", "Location", ""],
        ["dates", "Display Dates (e.g. May 2025 -- Aug 2025)", "rb-row-grow"],
        ["start_date", "Start (YYYY-MM)", ""],
        ["end_date", "End (YYYY-MM)", ""],
      ];
      for (const [key, ph, cls] of fields) {
        const inp = document.createElement("input");
        inp.type = "text";
        inp.placeholder = ph;
        if (cls) inp.className = cls;
        inp.dataset.rbSubtab = "experience";
        inp.dataset.rbEntryId = exp.id || "";
        inp.dataset.rbField = key;
        inp.value = exp[key] || "";
        inp.addEventListener("input", () => {
          exp[key] = inp.value;
        });
        row2.appendChild(inp);
        if (key === "title" || key === "location" || key === "dates") {
          attachLatexField(inp, { defaultMode: "rich", inline: true });
        }
      }
      card.appendChild(row2);

      const bHead = document.createElement("div");
      bHead.className = "section-row";
      const bTitle = document.createElement("strong");
      bTitle.textContent = `Bullets (${(exp.bullets || []).length})`;
      bHead.appendChild(bTitle);
      const addB = document.createElement("button");
      addB.type = "button";
      addB.className = "btn btn-secondary btn-sm";
      addB.textContent = "+ Add Bullet";
      addB.addEventListener("click", () => {
        exp.bullets = exp.bullets || [];
        const n = exp.bullets.length + 1;
        exp.bullets.push({
          id: `${exp.id || "exp"}_b${n}_${Date.now().toString().slice(-4)}`,
          text: "",
          required: false,
          exclusive_group: null,
          skills: [],
          tags: [],
        });
        renderRbExperienceSection();
      });
      bHead.appendChild(addB);
      card.appendChild(bHead);

      const bulletsWrap = document.createElement("div");
      bulletsWrap.className = "rb-stack";
      exp.bullets = exp.bullets || [];
      renderRbBulletCards(bulletsWrap, exp.bullets, () => {
        renderRbExperienceSection();
        applyResumeBankLayoutHighlights();
      }, "experience", exp.id);
      card.appendChild(bulletsWrap);

      wrap.appendChild(card);
    });
  }

  function renderRbEducationSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const wrap = el("rb-education-list");
    wrap.innerHTML = "";
    const edus = rb.educations || [];
    if (!edus.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No education entries yet.";
      wrap.appendChild(p);
      return;
    }

    edus.forEach((ed, idx) => {
      const card = document.createElement("div");
      card.className = "rb-entry-card";
      card.dataset.rbSubtab = "education";
      card.dataset.rbEntryId = ed.id || "";
      card.dataset.rbPinned = ed.pinned ? "true" : "false";

      const head = document.createElement("div");
      head.className = "rb-row";
      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Education ID";
      idIn.className = "mono";
      idIn.value = ed.id || "";
      idIn.addEventListener("input", () => {
        ed.id = idIn.value;
        card.dataset.rbEntryId = ed.id;
        card.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
          elNode.dataset.rbEntryId = ed.id;
        });
      });
      head.appendChild(idIn);

      const instIn = document.createElement("input");
      instIn.type = "text";
      instIn.placeholder = "Institution";
      instIn.className = "rb-row-grow";
      instIn.dataset.rbSubtab = "education";
      instIn.dataset.rbEntryId = ed.id || "";
      instIn.dataset.rbField = "institution";
      instIn.value = ed.institution || "";
      instIn.addEventListener("input", () => {
        ed.institution = instIn.value;
      });
      head.appendChild(instIn);
      attachLatexField(instIn, { defaultMode: "rich", inline: true });

      const pinLbl = document.createElement("label");
      pinLbl.className = "rb-checkbox-label";
      const pinCb = document.createElement("input");
      pinCb.type = "checkbox";
      pinCb.checked = Boolean(ed.pinned);
      pinCb.addEventListener("change", () => {
        ed.pinned = pinCb.checked;
        card.dataset.rbPinned = ed.pinned ? "true" : "false";
      });
      pinLbl.appendChild(pinCb);
      const pinTxt = document.createElement("span");
      pinTxt.textContent = "Pinned";
      pinLbl.appendChild(pinTxt);
      head.appendChild(pinLbl);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", () => {
        edus.splice(idx, 1);
        renderRbEducationSection();
      });
      head.appendChild(delBtn);
      card.appendChild(head);

      const row2 = document.createElement("div");
      row2.className = "rb-row";
      for (const [key, ph, cls] of [
        ["degree", "Degree", "rb-row-grow"],
        ["field", "Field of Study", "rb-row-grow"],
        ["dates", "Display Dates", ""],
        ["graduation_date", "Graduation (YYYY-MM)", ""],
        ["location", "Location", ""],
      ]) {
        const inp = document.createElement("input");
        inp.type = "text";
        inp.placeholder = ph;
        if (cls) inp.className = cls;
        inp.dataset.rbSubtab = "education";
        inp.dataset.rbEntryId = ed.id || "";
        inp.dataset.rbField = key;
        inp.value = ed[key] || "";
        inp.addEventListener("input", () => {
          ed[key] = inp.value;
        });
        row2.appendChild(inp);
        if (key !== "graduation_date") {
          attachLatexField(inp, { defaultMode: "rich", inline: true });
        }
      }
      card.appendChild(row2);

      const notesGroup = document.createElement("div");
      notesGroup.className = "filter-group";
      const notesLbl = document.createElement("label");
      notesLbl.textContent = "Notes (one per line, e.g. GPA: 3.85/4.00)";
      const notesArea = document.createElement("textarea");
      notesArea.rows = 2;
      notesArea.placeholder = "Add note lines (Enter creates a new note bullet)...";
      notesArea.dataset.rbSubtab = "education";
      notesArea.dataset.rbEntryId = ed.id || "";
      notesArea.dataset.rbField = "notes";
      notesArea.value = (ed.notes || []).join("\n");
      notesArea.addEventListener("input", () => {
        ed.notes = notesArea.value.split("\n").map((s) => s.trim()).filter(Boolean);
      });
      notesGroup.appendChild(notesLbl);
      notesGroup.appendChild(notesArea);
      attachLatexField(notesArea, {
        defaultMode: "rich",
        bulletMode: "notes",
        multiline: true,
        inline: false,
      });
      card.appendChild(notesGroup);

      const cwHead = document.createElement("div");
      cwHead.className = "section-row";
      const cwTitle = document.createElement("strong");
      cwTitle.textContent = `Coursework (${(ed.coursework || []).length})`;
      cwHead.appendChild(cwTitle);
      const addCw = document.createElement("button");
      addCw.type = "button";
      addCw.className = "btn btn-secondary btn-sm";
      addCw.textContent = "+ Add Coursework";
      addCw.addEventListener("click", () => {
        ed.coursework = ed.coursework || [];
        ed.coursework.push({
          id: `cw_${ed.coursework.length + 1}_${Date.now().toString().slice(-4)}`,
          name: "",
          tags: [],
        });
        renderRbEducationSection();
      });
      cwHead.appendChild(addCw);
      card.appendChild(cwHead);

      const cwWrap = document.createElement("div");
      cwWrap.className = "rb-stack";
      (ed.coursework || []).forEach((cw, cwIdx) => {
        const crow = document.createElement("div");
        crow.className = "rb-row";

        const cidIn = document.createElement("input");
        cidIn.type = "text";
        cidIn.placeholder = "ID";
        cidIn.className = "mono";
        cidIn.value = cw.id || "";
        cidIn.addEventListener("input", () => {
          cw.id = cidIn.value;
        });
        crow.appendChild(cidIn);

        const cnameIn = document.createElement("input");
        cnameIn.type = "text";
        cnameIn.placeholder = "Course Name";
        cnameIn.className = "rb-row-grow";
        cnameIn.value = cw.name || "";
        cnameIn.addEventListener("input", () => {
          cw.name = cnameIn.value;
        });
        crow.appendChild(cnameIn);
        attachLatexField(cnameIn, { defaultMode: "rich", inline: true });

        const ctagsIn = document.createElement("input");
        ctagsIn.type = "text";
        ctagsIn.placeholder = "tags (comma-separated)";
        ctagsIn.value = joinCsvList(cw.tags);
        ctagsIn.addEventListener("input", () => {
          cw.tags = splitCsvList(ctagsIn.value);
        });
        crow.appendChild(ctagsIn);

        const cdel = document.createElement("button");
        cdel.type = "button";
        cdel.className = "btn btn-danger btn-sm";
        cdel.textContent = "Remove";
        cdel.addEventListener("click", () => {
          ed.coursework.splice(cwIdx, 1);
          renderRbEducationSection();
        });
        crow.appendChild(cdel);
        cwWrap.appendChild(crow);
      });
      card.appendChild(cwWrap);

      wrap.appendChild(card);
    });
  }

  function renderRbSkillsSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const skData = rb.skills;
    const maxTierEl = el("rb-skills-max-tier3");
    const prefSubEl = el("rb-skills-prefer-substantiated");
    maxTierEl.value = String(skData.rules?.max_tier3_total ?? 2);
    prefSubEl.checked = Boolean(skData.rules?.prefer_substantiated ?? true);
    if (!maxTierEl.dataset.rbBound) {
      maxTierEl.dataset.rbBound = "1";
      maxTierEl.addEventListener("input", () => syncRbSkillsRulesFromDom());
    }
    if (!prefSubEl.dataset.rbBound) {
      prefSubEl.dataset.rbBound = "1";
      prefSubEl.addEventListener("change", () => syncRbSkillsRulesFromDom());
    }

    const catWrap = el("rb-skill-categories-list");
    catWrap.innerHTML = "";
    (skData.categories || []).forEach((cat, idx) => {
      const row = document.createElement("div");
      row.className = "rb-row";
      row.dataset.rbSubtab = "skills";
      row.dataset.rbEntryId = cat.id || "";
      row.dataset.rbField = "skills";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Category ID";
      idIn.className = "mono";
      idIn.value = cat.id || "";
      idIn.addEventListener("input", () => {
        cat.id = idIn.value;
      });
      row.appendChild(idIn);

      const lblIn = document.createElement("input");
      lblIn.type = "text";
      lblIn.placeholder = "Display Label (e.g. AI \\& ML)";
      lblIn.className = "rb-row-grow";
      lblIn.value = cat.label || "";
      lblIn.addEventListener("input", () => {
        cat.label = lblIn.value;
      });
      row.appendChild(lblIn);
      attachLatexField(lblIn, { defaultMode: "rich", inline: true });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Remove";
      del.addEventListener("click", () => {
        skData.categories.splice(idx, 1);
        renderRbSkillsSection();
      });
      row.appendChild(del);
      catWrap.appendChild(row);
    });

    const skillsWrap = el("rb-skills-list");
    skillsWrap.innerHTML = "";
    const catIndexMap = new Map();
    (skData.categories || []).forEach((cat, idx) => {
      catIndexMap.set(cat.id, idx % 6);
    });
    const catLabelMap = new Map();
    (skData.categories || []).forEach((cat) => {
      const rawLbl = cat.label || cat.id;
      const dispLbl = window.LatexEditor ? window.LatexEditor.toPlainText(rawLbl) : rawLbl;
      catLabelMap.set(cat.id, dispLbl || rawLbl);
    });

    (skData.skills || []).forEach((sk, idx) => {
      const row = document.createElement("div");
      const tierVal = Number(sk.tier ?? 2);
      const catIdx = catIndexMap.get(sk.category) ?? 0;
      row.className = "rb-bullet-card rb-skill-card";
      row.dataset.tier = String(tierVal);
      row.dataset.catIdx = String(catIdx);
      row.dataset.rbSubtab = "skills";
      row.dataset.rbEntryId = sk.category || "";
      row.dataset.rbField = "skills";

      const r1 = document.createElement("div");
      r1.className = "rb-row";

      const catPill = document.createElement("span");
      catPill.className = "rb-cat-pill";
      catPill.dataset.catIdx = String(catIdx);
      catPill.textContent = catLabelMap.get(sk.category) || sk.category || "Category";
      r1.appendChild(catPill);

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.placeholder = "Skill ID";
      idIn.className = "mono";
      idIn.value = sk.id || "";
      idIn.addEventListener("input", () => {
        sk.id = idIn.value;
      });
      r1.appendChild(idIn);

      const nameIn = document.createElement("input");
      nameIn.type = "text";
      nameIn.placeholder = "Skill Name";
      nameIn.className = "rb-row-grow";
      nameIn.value = sk.name || "";
      nameIn.addEventListener("input", () => {
        sk.name = nameIn.value;
      });
      r1.appendChild(nameIn);
      attachLatexField(nameIn, { defaultMode: "rich", inline: true });

      const catSel = document.createElement("select");
      for (const cat of skData.categories || []) {
        const opt = document.createElement("option");
        opt.value = cat.id;
        opt.textContent = cat.id;
        catSel.appendChild(opt);
      }
      catSel.value = sk.category || (skData.categories?.[0]?.id ?? "");
      catSel.addEventListener("change", () => {
        sk.category = catSel.value;
        const nextCatIdx = catIndexMap.get(sk.category) ?? 0;
        row.dataset.catIdx = String(nextCatIdx);
        catPill.dataset.catIdx = String(nextCatIdx);
        catPill.textContent = catLabelMap.get(sk.category) || sk.category;
      });
      r1.appendChild(catSel);

      const tierSel = document.createElement("select");
      for (const t of [1, 2, 3]) {
        const opt = document.createElement("option");
        opt.value = String(t);
        opt.textContent = `Tier ${t}`;
        tierSel.appendChild(opt);
      }
      tierSel.value = String(tierVal);
      tierSel.addEventListener("change", () => {
        sk.tier = Number(tierSel.value);
        row.dataset.tier = String(sk.tier);
      });
      r1.appendChild(tierSel);

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Delete";
      del.addEventListener("click", () => {
        skData.skills.splice(idx, 1);
        renderRbSkillsSection();
      });
      r1.appendChild(del);
      row.appendChild(r1);

      const r2 = document.createElement("div");
      r2.className = "rb-row";

      const alwLbl = document.createElement("label");
      alwLbl.className = "rb-checkbox-label";
      const alwCb = document.createElement("input");
      alwCb.type = "checkbox";
      alwCb.checked = Boolean(sk.always_include);
      alwCb.addEventListener("change", () => {
        sk.always_include = alwCb.checked;
      });
      alwLbl.appendChild(alwCb);
      const alwTxt = document.createElement("span");
      alwTxt.textContent = "always_include";
      alwLbl.appendChild(alwTxt);
      r2.appendChild(alwLbl);

      const genLbl = document.createElement("label");
      genLbl.className = "rb-checkbox-label";
      const genCb = document.createElement("input");
      genCb.type = "checkbox";
      genCb.checked = Boolean(sk.generic_fill);
      genCb.addEventListener("change", () => {
        sk.generic_fill = genCb.checked;
      });
      genLbl.appendChild(genCb);
      const genTxt = document.createElement("span");
      genTxt.textContent = "generic_fill";
      genLbl.appendChild(genTxt);
      r2.appendChild(genLbl);

      const aliasIn = document.createElement("input");
      aliasIn.type = "text";
      aliasIn.placeholder = "aliases (comma-separated)";
      aliasIn.className = "rb-row-grow";
      aliasIn.value = joinCsvList(sk.aliases);
      aliasIn.addEventListener("input", () => {
        sk.aliases = splitCsvList(aliasIn.value);
      });
      r2.appendChild(aliasIn);

      row.appendChild(r2);
      skillsWrap.appendChild(row);
    });
  }

  function renderRbProjectsSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const sidebar = el("rb-projects-sidebar");
    const editor = el("rb-project-editor");
    sidebar.innerHTML = "";
    editor.innerHTML = "";

    const projects = rb.projects || [];
    if (!projects.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No projects yet. Click '+ New Project' to create one.";
      editor.appendChild(p);
      return;
    }

    if (state.rbSelectedProjectIdx >= projects.length || state.rbSelectedProjectIdx < 0) {
      state.rbSelectedProjectIdx = 0;
    }

    projects.forEach((proj, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `rb-project-tab${idx === state.rbSelectedProjectIdx ? " active" : ""}`;

      const nameEl = document.createElement("strong");
      nameEl.className = "rb-project-tab-title";
      nameEl.textContent = proj.name || proj.id || "Untitled";
      btn.appendChild(nameEl);

      const statusBadge = document.createElement("span");
      statusBadge.className = proj.pinned ? "badge badge-accent" : "badge badge-neutral";
      statusBadge.textContent = proj.pinned ? "Pinned" : "Pool";
      btn.appendChild(statusBadge);

      btn.addEventListener("click", () => {
        state.rbSelectedProjectIdx = idx;
        renderRbProjectsSection();
        applyResumeBankLayoutHighlights();
      });
      sidebar.appendChild(btn);
    });

    const proj = projects[state.rbSelectedProjectIdx];
    const isNew = Boolean(proj._isNew);

    const actions = document.createElement("div");
    actions.className = "rb-project-top-actions";

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "rb-save-project-btn";
    saveBtn.className = "btn btn-primary btn-sm";
    saveBtn.textContent = isNew ? "Create Project File" : "Save Project";
    saveBtn.addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", saveBtn);
    });
    actions.appendChild(saveBtn);

    const previewProjBtn = document.createElement("button");
    previewProjBtn.type = "button";
    previewProjBtn.id = "rb-preview-unsaved-project-btn";
    previewProjBtn.className = "btn btn-secondary btn-sm";
    previewProjBtn.textContent = "Preview";
    previewProjBtn.addEventListener("click", async () => {
      await runWithBtnSpinner(previewProjBtn, async () => {
        try {
          await fetchResumeBankPreview({
            project: {
              id: proj.id,
              name: proj.name,
              url: proj.url || null,
              dates: proj.dates || null,
              pinned: Boolean(proj.pinned),
              tags: proj.tags || [],
              skills: proj.skills || [],
              bullets: proj.bullets || [],
            },
            project_target_id: isNew ? null : (proj._savedId || proj.id),
          });
          showToast("Compiled unsaved project preview.", "success");
        } catch (err) {
          showToast(`Project preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });
    actions.appendChild(previewProjBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.id = "rb-delete-project-btn";
    delBtn.className = "btn btn-danger btn-sm";
    delBtn.textContent = isNew ? "Discard Draft" : "Delete Project";
    delBtn.addEventListener("click", async () => {
      if (isNew) {
        projects.splice(state.rbSelectedProjectIdx, 1);
        state.rbSelectedProjectIdx = Math.max(0, state.rbSelectedProjectIdx - 1);
        renderRbProjectsSection();
        showToast("Discarded unsaved project draft.", "info");
        return;
      }
      await runWithBtnSpinner(delBtn, async () => {
        try {
          const targetId = encodeURIComponent(proj._savedId || proj.id);
          const res = await apiFetch(`/api/resume-bank/projects/${targetId}`, {
            method: "DELETE",
          });
          applyLoadedResumeBank(res);
          state.rbSelectedProjectIdx = Math.max(0, state.rbSelectedProjectIdx - 1);
          renderRbProjectsSection();
          showRbResetFeedback(`Deleted project '${proj.id}'.`, res);
          await afterResumeBankMutation();
        } catch (err) {
          showToast(`Delete project failed: ${err.message}`, "error");
        }
      }, "Deleting...");
    });
    actions.appendChild(delBtn);

    editor.appendChild(actions);

    const headRow = document.createElement("div");
    headRow.className = "rb-row";
    const idIn = document.createElement("input");
    idIn.type = "text";
    idIn.placeholder = "Project ID (e.g. proj_my_tool)";
    idIn.className = "mono";
    idIn.value = proj.id || "";
    idIn.addEventListener("input", () => {
      proj.id = idIn.value;
      editor.querySelectorAll("[data-rb-entry-id]").forEach((elNode) => {
        elNode.dataset.rbEntryId = proj.id;
      });
    });
    headRow.appendChild(idIn);

    const nameIn = document.createElement("input");
    nameIn.type = "text";
    nameIn.placeholder = "Project Name";
    nameIn.className = "rb-row-grow";
    nameIn.dataset.rbSubtab = "projects";
    nameIn.dataset.rbEntryId = proj.id || "";
    nameIn.dataset.rbField = "name";
    nameIn.value = proj.name || "";
    nameIn.addEventListener("input", () => {
      proj.name = nameIn.value;
    });
    headRow.appendChild(nameIn);
    attachLatexField(nameIn, { defaultMode: "rich", inline: true });

    const pinLbl = document.createElement("label");
    pinLbl.className = "rb-checkbox-label";
    const pinCb = document.createElement("input");
    pinCb.type = "checkbox";
    pinCb.checked = Boolean(proj.pinned);
    pinCb.addEventListener("change", () => {
      proj.pinned = pinCb.checked;
    });
    pinLbl.appendChild(pinCb);
    const pinTxt = document.createElement("span");
    pinTxt.textContent = "Pinned";
    pinLbl.appendChild(pinTxt);
    headRow.appendChild(pinLbl);
    editor.appendChild(headRow);

    const metaRow = document.createElement("div");
    metaRow.className = "rb-row";

    const urlIn = document.createElement("input");
    urlIn.type = "text";
    urlIn.placeholder = "Project URL (optional)";
    urlIn.className = "rb-row-grow";
    urlIn.value = proj.url || "";
    urlIn.addEventListener("input", () => {
      proj.url = urlIn.value.trim() || null;
    });
    metaRow.appendChild(urlIn);

    const datesIn = document.createElement("input");
    datesIn.type = "text";
    datesIn.placeholder = "Dates (optional)";
    datesIn.dataset.rbSubtab = "projects";
    datesIn.dataset.rbEntryId = proj.id || "";
    datesIn.dataset.rbField = "dates";
    datesIn.value = proj.dates || "";
    datesIn.addEventListener("input", () => {
      proj.dates = datesIn.value.trim() || null;
    });
    metaRow.appendChild(datesIn);
    attachLatexField(datesIn, { defaultMode: "rich", inline: true });
    editor.appendChild(metaRow);

    const tagsRow = document.createElement("div");
    tagsRow.className = "rb-row";

    const pSkillsIn = document.createElement("input");
    pSkillsIn.type = "text";
    pSkillsIn.placeholder = "Project skills (comma-separated IDs)";
    pSkillsIn.className = "rb-row-grow";
    pSkillsIn.value = joinCsvList(proj.skills);
    pSkillsIn.addEventListener("input", () => {
      proj.skills = splitCsvList(pSkillsIn.value);
    });
    tagsRow.appendChild(pSkillsIn);

    const pTagsIn = document.createElement("input");
    pTagsIn.type = "text";
    pTagsIn.placeholder = "Project tags (comma-separated)";
    pTagsIn.className = "rb-row-grow";
    pTagsIn.value = joinCsvList(proj.tags);
    pTagsIn.addEventListener("input", () => {
      proj.tags = splitCsvList(pTagsIn.value);
    });
    tagsRow.appendChild(pTagsIn);
    editor.appendChild(tagsRow);

    const bHead = document.createElement("div");
    bHead.className = "section-row";
    const bLbl = document.createElement("strong");
    bLbl.textContent = `Bullets (${(proj.bullets || []).length})`;
    bHead.appendChild(bLbl);
    const addB = document.createElement("button");
    addB.type = "button";
    addB.className = "btn btn-secondary btn-sm";
    addB.textContent = "+ Add Bullet";
    addB.addEventListener("click", () => {
      proj.bullets = proj.bullets || [];
      proj.bullets.push({
        id: `${proj.id || "proj"}_b${proj.bullets.length + 1}_${Date.now().toString().slice(-4)}`,
        text: "",
        required: false,
        exclusive_group: null,
        skills: [],
        tags: [],
      });
      renderRbProjectsSection();
    });
    bHead.appendChild(addB);
    editor.appendChild(bHead);

    const bulletsWrap = document.createElement("div");
    bulletsWrap.className = "rb-stack";
    proj.bullets = proj.bullets || [];
    renderRbBulletCards(bulletsWrap, proj.bullets, () => {
      renderRbProjectsSection();
      applyResumeBankLayoutHighlights();
    }, "projects", proj.id);
    editor.appendChild(bulletsWrap);
  }

  function renderRbTemplateSection() {
    const rb = state.resumeBank;
    if (!rb) return;
    const tpl = rb.template || {};
    const badge = el("rb-template-badge");
    badge.textContent = tpl.is_custom ? "Custom template.tex" : "Default template";
    badge.className = tpl.is_custom ? "badge badge-accent" : "badge badge-neutral";
    const tplEl = el("rb-template-editor");
    tplEl.dataset.rbSubtab = "template";
    tplEl.dataset.rbField = "content";
    tplEl.value = tpl.content || "";
    if (!tplEl.dataset.rbBound) {
      tplEl.dataset.rbBound = "1";
      tplEl.addEventListener("input", () => {
        if (state.resumeBank) {
          state.resumeBank.template = {
            ...(state.resumeBank.template || { is_custom: false }),
            content: tplEl.value,
          };
        }
      });
    }
    attachLatexField(tplEl, {
      defaultMode: "raw",
      multiline: true,
      allowLists: true,
      isDocument: true,
      inline: false,
    });
  }

  function applyLoadedResumeBank(data) {
    state.resumeBank = data;
    if (data && data.layout_check && Array.isArray(data.layout_check.issues)) {
      state.resumeBankLayoutIssues = data.layout_check.issues;
    } else if (Array.isArray(data?.issues)) {
      state.resumeBankLayoutIssues = data.issues;
    } else {
      state.resumeBankLayoutIssues = [];
    }
    if (!Array.isArray(state.resumeBank.publications)) {
      state.resumeBank.publications = [];
    }
    for (const p of state.resumeBank.projects || []) {
      p._savedId = p.id;
      p._isNew = false;
    }
    const warnings = data.latex_warnings || [];
    const warnBox = el("rb-latex-warnings");
    const warnText = el("rb-latex-warnings-text");
    if (warnings.length) {
      const msg = `LaTeX validation notice: ${warnings.join(" | ")}`;
      if (warnText) {
        warnText.textContent = msg;
      } else {
        warnBox.textContent = msg;
      }
      warnBox.classList.remove("hidden");
    } else {
      if (warnText) {
        warnText.textContent = "";
      } else {
        warnBox.textContent = "";
      }
      warnBox.classList.add("hidden");
    }
    renderRbHeaderSection();
    renderRbExperienceSection();
    renderRbEducationSection();
    if (window.ProfilePublications) {
      window.ProfilePublications.renderPublicationsSection({
        resumeBank: state.resumeBank,
        attachLatexField,
        splitCsvList,
        joinCsvList,
        showToast,
      });
    }
    renderRbSkillsSection();
    renderRbProjectsSection();
    renderRbTemplateSection();
    applyResumeBankLayoutHighlights();
  }

  async function loadResumeBank() {
    const data = await apiFetch("/api/resume-bank");
    applyLoadedResumeBank(data);
  }

  async function afterResumeBankMutation() {
    window.dispatchEvent(new CustomEvent("pr:profile-saved"));
    await Promise.all([loadSummary(), loadJobs()]);
    if (state.rbPreviewActive) {
      await fetchResumeBankPreview(null).catch(() => {});
    }
  }

  async function fetchResumeBankPreview(overrides) {
    const mode = el("rb-preview-all-toggle").checked ? "all" : "default";
    const errBox = el("rb-preview-error");
    const errText = el("rb-preview-error-text");
    const wrap = el("rb-preview-wrap");
    const iframe = el("rb-preview-iframe");
    const emptyMsg = el("rb-preview-empty");
    const meta = el("rb-preview-meta");

    errBox.classList.add("hidden");
    if (errText) {
      errText.textContent = "";
    } else {
      errBox.textContent = "";
    }
    meta.textContent = `Compiling (${mode})...`;

    const payload =
      typeof overrides === "string"
        ? { mode, template_tex: overrides }
        : { mode, ...(overrides || {}) };

    const resp = await fetch("/api/resume-bank/preview", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Resume-Agent-CSRF": "1",
      },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const errPayload = await resp.json();
        detail = formatApiDetail(errPayload && errPayload.detail) || detail;
      } catch (_) {
        detail = (await resp.text()) || detail;
      }
      meta.textContent = "Preview failed";
      if (errText) {
        errText.textContent = detail;
      } else {
        errBox.textContent = detail;
      }
      errBox.classList.remove("hidden");
      throw new Error(detail);
    }

    const blob = await resp.blob();
    if (state.rbPreviewUrl) {
      URL.revokeObjectURL(state.rbPreviewUrl);
      state.rbPreviewUrl = null;
    }
    const blobUrl = URL.createObjectURL(blob);
    state.rbPreviewUrl = blobUrl;
    state.rbPreviewActive = true;

    const pages = resp.headers.get("X-Resume-Preview-Pages") || "?";
    const fill = resp.headers.get("X-Resume-Preview-Fill-Ratio");
    const fillTxt = fill ? ` | Fill: ${Math.round(Number(fill) * 100)}%` : "";
    meta.textContent = `${pages} page(s)${fillTxt} | Mode: ${mode}`;

    emptyMsg.classList.add("hidden");
    wrap.classList.remove("hidden");
    window.setTimeout(() => {
      if (state.rbPreviewUrl === blobUrl) {
        iframe.src = blobUrl;
      }
    }, 0);
  }

  function bindEvents() {
    const brandBtn = el("brand-home-btn");
    if (brandBtn) {
      brandBtn.addEventListener("click", () => {
        activateTab("home");
        loadHome().catch((e) => showToast(e.message, "error"));
      });
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        activateTab(tab);
        if (tab === "boards") {
          loadBoards().catch((e) => showToast(e.message, "error"));
        } else if (tab === "analytics") {
          loadAnalytics().catch((e) => showToast(e.message, "error"));
        } else if (tab === "vault") {
          loadVault().catch((e) => showToast(e.message, "error"));
        } else if (tab === "resume-bank") {
          if (!state.resumeBank) {
            loadResumeBank().catch((e) => showToast(e.message, "error"));
          } else {
            applyResumeBankLayoutHighlights();
          }
        }
      });
    });

    const digestSelect = el("digest-date-select");
    if (digestSelect) {
      digestSelect.addEventListener("change", () => {
        loadDigestByFilename(digestSelect.value).catch((e) => showToast(e.message, "error"));
      });
    }

    document.querySelectorAll(".kpi-card[data-filter-status]").forEach((card) => {
      card.addEventListener("click", () => {
        activateTab("jobs");
        el("filter-status").value = card.dataset.filterStatus || "";
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      });
    });

    document.querySelectorAll(".kpi-card[data-jump-tab]").forEach((card) => {
      card.addEventListener("click", () => {
        const tab = card.dataset.jumpTab;
        if (!tab) return;
        activateTab(tab);
        if (tab === "vault") {
          loadVault().catch((e) => showToast(e.message, "error"));
        }
      });
    });

    ["filter-status", "filter-ats", "filter-min-fit", "filter-login", "filter-sort"].forEach((id) => {
      el(id).addEventListener("change", () => {
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      });
    });

    const pageSizeEl = el("jobs-page-size");
    if (pageSizeEl) {
      const initialSize = Number(pageSizeEl.value);
      if (Number.isFinite(initialSize) && initialSize > 0) {
        state.jobsPageSize = initialSize;
      }
      pageSizeEl.addEventListener("change", () => {
        const nextSize = Number(pageSizeEl.value);
        state.jobsPageSize = Number.isFinite(nextSize) && nextSize > 0 ? nextSize : 50;
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      });
    }

    let searchTimer = null;
    el("filter-search").addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      }, 220);
    });

    el("clear-filters-btn").addEventListener("click", () => {
      el("filter-status").value = "";
      el("filter-ats").value = "";
      el("filter-min-fit").value = "";
      el("filter-login").value = "";
      el("filter-search").value = "";
      el("filter-sort").value = "fit_desc";
      loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
    });

    document.querySelectorAll("#jobs-table th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const current = el("filter-sort").value;
        const desc = th.dataset.sortDesc;
        const asc = th.dataset.sortAsc;
        el("filter-sort").value = current === desc ? asc : desc;
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      });
    });

    ["jobs-filters-toggle-btn", "boards-filters-toggle-btn", "vault-filters-toggle-btn"].forEach((toggleId) => {
      const toggleBtn = el(toggleId);
      if (!toggleBtn) return;
      toggleBtn.addEventListener("click", () => {
        const panelId = toggleBtn.getAttribute("aria-controls");
        const panel = panelId ? el(panelId) : null;
        if (!panel) return;
        const expanded = panel.classList.toggle("expanded");
        toggleBtn.setAttribute("aria-expanded", expanded ? "true" : "false");
      });
    });

    const convertPayCheckbox = el("jobs-convert-pay-annual");
    if (convertPayCheckbox) {
      convertPayCheckbox.addEventListener("change", () => {
        renderJobsTable();
      });
    }

    const refilterBtn = el("refilter-jobs-btn");
    if (refilterBtn) {
      refilterBtn.addEventListener("click", async () => {
        await runWithBtnSpinner(refilterBtn, async () => {
          try {
            const res = await apiFetch("/api/jobs/refilter", { method: "POST" });
            const passed = res?.passed ?? 0;
            const rejected = res?.rejected ?? 0;
            showToast(`Refilter complete: ${passed} passed, ${rejected} rejected.`, "success");
            await Promise.all([loadSummary(), loadJobs()]);
            window.dispatchEvent(new CustomEvent("pr:refilter-done"));
          } catch (err) {
            showToast(`Refilter failed: ${err.message}`, "error");
          }
        }, "Refiltering...");
      });
    }

    const tailorPdfBtn = el("tailor-job-pdf-btn");
    if (tailorPdfBtn) {
      tailorPdfBtn.addEventListener("click", async () => {
        const job = state.selectedJobDetail;
        if (!job) return;
        const submittedStatuses = new Set([
          "SUBMITTED",
          "SCREENING",
          "INTERVIEWING",
          "OFFER",
          "REJECTED",
          "GHOSTED",
        ]);
        let confirmSubmitted = false;
        if (job.applied_at || submittedStatuses.has(job.status)) {
          const ok = window.confirm(
            "This job is already marked as submitted (" + job.status + "). Regenerate anyway and reset status to TAILORED?"
          );
          if (!ok) return;
          confirmSubmitted = true;
        }

        await runWithBtnSpinner(tailorPdfBtn, async () => {
          try {
            try {
              await apiFetch(`/api/jobs/${job.id}/tailor`, {
                method: "POST",
                body: JSON.stringify({ confirm_submitted: confirmSubmitted }),
              });
            } catch (err) {
              if (err && err.status === 409 && !confirmSubmitted) {
                const ok = window.confirm(
                  "This job is already marked as submitted (" + job.status + "). Regenerate anyway and reset status to TAILORED?"
                );
                if (!ok) return;
                await apiFetch(`/api/jobs/${job.id}/tailor`, {
                  method: "POST",
                  body: JSON.stringify({ confirm_submitted: true }),
                });
              } else {
                throw err;
              }
            }
            showToast(`Tailored PDF generated for job #${job.id}.`, "success");
            await Promise.all([selectJob(job.id), loadJobs(), loadSummary()]);
          } catch (err) {
            showToast(`Generate PDF failed: ${err.message}`, "error");
          }
        }, "Generating...");
        if (state.selectedJobDetail && state.selectedJobDetail.id === job.id) {
          tailorPdfBtn.textContent = state.selectedJobDetail.has_pdf ? "Regenerate" : "Generate";
        }
      });
    }

    document.querySelectorAll("[data-status-action]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.selectedJobId) return;
        const nextStatus = btn.dataset.statusAction;
        const note = el("status-note-input").value.trim() || null;
        await runWithBtnSpinner(btn, async () => {
          try {
            const updated = await apiFetch(`/api/jobs/${state.selectedJobId}/status`, {
              method: "POST",
              body: JSON.stringify({ status: nextStatus, note }),
            });
            el("status-note-input").value = "";
            renderJobDetail(updated);
            showToast(`Job #${state.selectedJobId} marked ${nextStatus}.`, "success");
            await Promise.all([loadSummary(), loadJobs(), loadAnalytics()]);
          } catch (err) {
            showToast(`Status update failed: ${err.message}`, "error");
          }
        });
      });
    });

    el("launch-apply-btn").addEventListener("click", async () => {
      if (!state.selectedJobId) return;
      const btn = el("launch-apply-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch(`/api/jobs/${state.selectedJobId}/launch-apply`, {
            method: "POST",
            body: JSON.stringify({ spawn: true }),
          });
          const box = el("launch-command-box");
          box.textContent = res.command;
          box.classList.remove("hidden");
          showToast("Launched HITL Apply window.", "success");
        } catch (err) {
          showToast(`Launch failed: ${err.message}`, "error");
        }
      }, "Launching...");
    });

    ["board-filter-ats", "board-filter-source", "board-filter-state"].forEach((id) => {
      el(id).addEventListener("change", renderBoardsTable);
    });
    el("board-filter-search").addEventListener("input", renderBoardsTable);

    el("save-lifecycle-btn").addEventListener("click", async () => {
      if (!state.selectedJobId) return;
      const btn = el("save-lifecycle-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const updated = await apiFetch(`/api/jobs/${state.selectedJobId}/lifecycle`, {
            method: "POST",
            body: JSON.stringify({
              status: el("lifecycle-status").value,
              follow_up_at: el("lifecycle-follow-up").value,
              interview_stage: el("lifecycle-stage").value,
              outcome_notes: el("lifecycle-notes").value,
            }),
          });
          renderJobDetail(updated);
          showToast(`Saved outcome for job #${state.selectedJobId}.`, "success");
          await Promise.all([loadSummary(), loadJobs(), loadAnalytics()]);
        } catch (err) {
          showToast(`Failed to save outcome: ${err.message}`, "error");
        }
      }, "Saving...");
    });

    async function setCompanyOverrideFromDetail(targetRule) {
      const job = state.selectedJobDetail;
      if (!job || !job.company) return;
      const current = findCompanyOverride(job.company);
      const nextRule = current && current.rule === targetRule ? "none" : targetRule;
      const res = await apiFetch("/api/filters/company-rule", {
        method: "POST",
        body: JSON.stringify({
          company: job.company,
          rule: nextRule,
        }),
      });
      if (Array.isArray(res?.preferred_companies)) {
        state.preferredCompanies = res.preferred_companies;
      }
      if (Array.isArray(res?.blocked_companies)) {
        state.blockedCompanies = res.blocked_companies;
      }
      updateDetailOverrideBadge(job.company);
      if (nextRule === "none") {
        showToast(`Cleared company rule for '${job.company}'.`, "success");
      } else {
        showToast(`Company '${job.company}' marked ${nextRule}.`, "success");
      }
    }

    el("prefer-company-btn").addEventListener("click", async () => {
      const btn = el("prefer-company-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await setCompanyOverrideFromDetail("preferred");
        } catch (err) {
          showToast(`Prefer company failed: ${err.message}`, "error");
        }
      });
    });

    el("block-company-btn").addEventListener("click", async () => {
      const btn = el("block-company-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await setCompanyOverrideFromDetail("blocked");
        } catch (err) {
          showToast(`Block company failed: ${err.message}`, "error");
        }
      });
    });

    let vaultTimer = null;
    el("vault-search").addEventListener("input", () => {
      window.clearTimeout(vaultTimer);
      vaultTimer = window.setTimeout(() => {
        loadVault().catch((e) => showToast(e.message, "error"));
      }, 220);
    });
    el("vault-source-filter").addEventListener("change", () => {
      loadVault().catch((e) => showToast(e.message, "error"));
    });

    el("vault-add-toggle-btn").addEventListener("click", () => {
      el("vault-add-form").classList.toggle("hidden");
    });
    el("vault-cancel-new-btn").addEventListener("click", () => {
      el("vault-add-form").classList.add("hidden");
      el("vault-new-question").value = "";
      el("vault-new-answer").value = "";
    });
    el("vault-save-new-btn").addEventListener("click", async () => {
      const qVal = el("vault-new-question").value;
      const aVal = el("vault-new-answer").value;
      if (!qVal.trim() || !aVal.trim()) {
        showToast("Please enter both a question and a reusable answer before saving.", "error");
        return;
      }
      const btn = el("vault-save-new-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await apiFetch("/api/answer-pool", {
            method: "POST",
            body: JSON.stringify({
              question_text: qVal,
              answer_text: aVal,
              tag: "Human",
            }),
          });
          el("vault-new-question").value = "";
          el("vault-new-answer").value = "";
          el("vault-add-form").classList.add("hidden");
          showToast("Added Q&A to Answer Pool as Human.", "success");
          await Promise.all([loadVault(), loadSummary()]);
        } catch (err) {
          showToast(`Failed to add answer: ${err.message}`, "error");
        }
      }, "Saving...");
    });

    el("jobs-intake-toggle-btn").addEventListener("click", () => {
      el("jobs-intake-panel").classList.toggle("hidden");
    });

    el("jobs-intake-cancel-btn").addEventListener("click", () => {
      el("jobs-intake-panel").classList.add("hidden");
      el("jobs-intake-input").value = "";
      el("jobs-intake-profile").value = "";
      el("jobs-intake-status").textContent = "";
    });

    el("jobs-intake-submit-btn").addEventListener("click", async () => {
      const rawInput = el("jobs-intake-input").value;
      if (!rawInput.trim()) {
        showToast("Please paste at least one job URL or job description.", "error");
        return;
      }
      const btn = el("jobs-intake-submit-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/jobs/intake", {
            method: "POST",
            body: JSON.stringify({
              input_text: rawInput,
              profile: el("jobs-intake-profile").value || null,
            }),
          });
          const msg = `Ingested: ${res.ingested}, Passed: ${res.passed}, Rejected: ${res.rejected}, Duplicates: ${res.duplicates}, Staged: ${res.staged}`;
          el("jobs-intake-status").textContent = msg;
          el("jobs-intake-input").value = "";
          showToast(msg, "success");
          await Promise.all([loadSummary(), loadJobs()]);
        } catch (err) {
          showToast(`Job intake failed: ${err.message}`, "error");
        }
      }, "Adding...");
    });

    el("theme-toggle-btn").addEventListener("click", toggleTheme);
    el("action-notice-dismiss")?.addEventListener("click", dismissToast);
    renderNoticeBar();
    el("rb-latex-warnings-dismiss").addEventListener("click", () => {
      el("rb-latex-warnings").classList.add("hidden");
    });
    el("rb-preview-error-dismiss").addEventListener("click", () => {
      el("rb-preview-error").classList.add("hidden");
    });
    el("rb-import-error-dismiss").addEventListener("click", () => {
      el("rb-import-error").classList.add("hidden");
    });

    el("refresh-btn").addEventListener("click", async () => {
      const btn = el("refresh-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await Promise.all([loadSummary(), loadJobs(), loadBoards(), loadFiltersMeta()]);
          if (state.selectedJobId) {
            await selectJob(state.selectedJobId);
          }
          const activeTab = document.querySelector(".tab-btn.active")?.dataset.tab;
          if (el("tab-home")?.classList.contains("active")) {
            await loadHome();
          } else if (activeTab === "analytics") {
            await loadAnalytics();
          } else if (activeTab === "vault") {
            await loadVault();
          } else if (activeTab === "resume-bank") {
            await loadResumeBank();
          }
          window.dispatchEvent(new CustomEvent("pause-resume:refresh"));
          showToast("Dashboard refreshed.", "success");
        } catch (err) {
          showToast(`Refresh failed: ${err.message}`, "error");
        }
      });
    });

    document.querySelectorAll(".rb-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activateResumeBankSubtab(btn.dataset.rbSubtab);
      });
    });

    el("rb-add-contact-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      state.resumeBank.bank.header.contact_items.push("");
      renderRbHeaderSection();
    });

    el("rb-add-link-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      state.resumeBank.bank.header.links.push({ label: "", url: "" });
      renderRbHeaderSection();
    });

    el("rb-save-bank-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-bank-btn"));
    });

    el("rb-preview-unsaved-bank-btn").addEventListener("click", async () => {
      const bank = syncRbHeaderFromDom();
      if (!bank) return;
      const btn = el("rb-preview-unsaved-bank-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ bank });
          showToast("Compiled unsaved Header & Limits preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-add-exp-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.experiences.length + 1;
      state.resumeBank.experiences.push({
        id: `exp_role_${idx}_${Date.now().toString().slice(-4)}`,
        company: "",
        title: "",
        location: "",
        start_date: "",
        end_date: "",
        dates: "",
        pinned: false,
        bullets: [
          {
            id: `exp_role_${idx}_b1_${Date.now().toString().slice(-4)}`,
            text: "",
            required: true,
            exclusive_group: null,
            skills: [],
            tags: [],
          },
        ],
      });
      renderRbExperienceSection();
      showToast("Added new experience role draft.", "info");
    });

    el("rb-save-exp-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-exp-btn"));
    });

    el("rb-preview-unsaved-exp-btn").addEventListener("click", async () => {
      if (!state.resumeBank) return;
      const btn = el("rb-preview-unsaved-exp-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ experiences: state.resumeBank.experiences });
          showToast("Compiled unsaved Experience preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-add-edu-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.educations.length + 1;
      state.resumeBank.educations.push({
        id: `edu_${idx}_${Date.now().toString().slice(-4)}`,
        institution: "",
        degree: "",
        field: "",
        graduation_date: "",
        dates: "",
        location: "",
        pinned: false,
        notes: [],
        coursework: [],
      });
      renderRbEducationSection();
      showToast("Added new education entry draft.", "info");
    });

    el("rb-save-edu-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-edu-btn"));
    });

    el("rb-preview-unsaved-edu-btn").addEventListener("click", async () => {
      if (!state.resumeBank) return;
      const btn = el("rb-preview-unsaved-edu-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ educations: state.resumeBank.educations });
          showToast("Compiled unsaved Education preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    if (window.ProfilePublications) {
      window.ProfilePublications.initPublicationsControls({
        getResumeBank: () => state.resumeBank,
        apiFetch,
        applyLoadedResumeBank,
        applyResumeBankLayoutHighlights,
        saveAllResumeBankSections,
        renderRbHeaderSection,
        showRbResetFeedback,
        afterResumeBankMutation,
        fetchResumeBankPreview,
        attachLatexField,
        splitCsvList,
        joinCsvList,
        showToast,
      });
    }

    el("rb-add-cat-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.skills.categories.length + 1;
      state.resumeBank.skills.categories.push({ id: `cat_${idx}`, label: `Category ${idx}` });
      renderRbSkillsSection();
      showToast("Added new skill category.", "info");
    });

    el("rb-add-skill-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const cats = state.resumeBank.skills.categories || [];
      const idx = state.resumeBank.skills.skills.length + 1;
      state.resumeBank.skills.skills.push({
        id: `skill_${idx}_${Date.now().toString().slice(-4)}`,
        name: "",
        category: cats[0]?.id || "general",
        tier: 2,
        always_include: false,
        generic_fill: false,
        aliases: [],
      });
      renderRbSkillsSection();
      showToast("Added new skill draft.", "info");
    });

    el("rb-save-skills-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-skills-btn"));
    });

    el("rb-preview-unsaved-skills-btn").addEventListener("click", async () => {
      const skillsPayload = syncRbSkillsRulesFromDom();
      if (!skillsPayload) return;
      const btn = el("rb-preview-unsaved-skills-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ skills: skillsPayload });
          showToast("Compiled unsaved Skills preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-new-project-btn").addEventListener("click", () => {
      if (!state.resumeBank) return;
      const idx = state.resumeBank.projects.length + 1;
      state.resumeBank.projects.push({
        id: `proj_new_${idx}_${Date.now().toString().slice(-4)}`,
        name: "New Project",
        url: null,
        dates: null,
        pinned: false,
        tags: [],
        skills: [],
        bullets: [
          {
            id: `proj_new_${idx}_b1_${Date.now().toString().slice(-4)}`,
            text: "",
            required: true,
            exclusive_group: null,
            skills: [],
            tags: [],
          },
        ],
        _isNew: true,
      });
      state.rbSelectedProjectIdx = state.resumeBank.projects.length - 1;
      renderRbProjectsSection();
      showToast("Created new project draft.", "info");
    });

    el("rb-save-template-btn").addEventListener("click", async () => {
      await saveAllResumeBankSections("Saved Resume Bank.", el("rb-save-template-btn"));
    });

    el("rb-reset-template-btn").addEventListener("click", async () => {
      const btn = el("rb-reset-template-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/resume-bank/template", { method: "DELETE" });
          if (state.resumeBank) {
            state.resumeBank.template = { is_custom: res.is_custom, content: res.content };
            renderRbTemplateSection();
          }
          showRbResetFeedback("Reset to default template.", res);
          await afterResumeBankMutation();
        } catch (err) {
          showToast(`Reset template failed: ${err.message}`, "error");
        }
      }, "Resetting...");
    });

    el("rb-import-tex-btn").addEventListener("click", async () => {
      const texRaw = el("rb-import-tex-input").value;
      const errBox = el("rb-import-error");
      const errText = el("rb-import-error-text");
      if (!texRaw.trim()) {
        const msg = "Please paste a LaTeX (.tex) resume before clicking Import .tex.";
        if (errText) {
          errText.textContent = msg;
        } else {
          errBox.textContent = msg;
        }
        errBox.classList.remove("hidden");
        showToast(msg, "error");
        return;
      }
      errBox.classList.add("hidden");
      if (errText) errText.textContent = "";

      const btn = el("rb-import-tex-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          const res = await apiFetch("/api/resume-bank/import-tex", {
            method: "POST",
            body: JSON.stringify({
              tex_content: texRaw,
              smart_import: el("rb-import-smart-toggle").checked,
            }),
          });
          applyLoadedResumeBank(res);
          showRbResetFeedback("Imported .tex into Resume Bank.", res);
          await afterResumeBankMutation();
        } catch (err) {
          const msg = `Import .tex failed: ${err.message}`;
          if (errText) {
            errText.textContent = msg;
          } else {
            errBox.textContent = msg;
          }
          errBox.classList.remove("hidden");
          showToast(msg, "error");
        }
      }, "Importing...");
    });

    el("rb-preview-btn").addEventListener("click", async () => {
      const btn = el("rb-preview-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview(null);
          showToast("Compiled Base Resume Preview.", "success");
        } catch (err) {
          showToast(`Preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });

    el("rb-preview-unsaved-tpl-btn").addEventListener("click", async () => {
      const tplText = el("rb-template-editor").value;
      if (!tplText.trim()) {
        showToast("template.tex cannot be empty.", "error");
        return;
      }
      const btn = el("rb-preview-unsaved-tpl-btn");
      await runWithBtnSpinner(btn, async () => {
        try {
          await fetchResumeBankPreview({ template_tex: tplText });
          showToast("Compiled unsaved template preview.", "success");
        } catch (err) {
          showToast(`Template preview failed: ${err.message}`, "error");
        }
      }, "Compiling...");
    });
  }

  const responsiveEvaluators = [];

  function refreshResponsiveRows() {
    for (const fn of responsiveEvaluators) {
      try {
        fn();
      } catch (_err) {
        // Ignore transient detached DOM errors
      }
    }
  }

  function bindResponsiveRow(containerEl, opts = {}) {
    if (!containerEl || containerEl.dataset.responsiveBound === "1") {
      return () => {};
    }
    containerEl.dataset.responsiveBound = "1";
    const mode = opts.mode || "priority-nav";
    let evaluating = false;

    if (mode === "filter-bar") {
      const primary = containerEl.querySelector(".filter-bar-primary") || containerEl;
      const secondary = containerEl.querySelector(".filter-bar-secondary");
      const toggleBtn = containerEl.querySelector(".filter-drawer-toggle");
      const primaryActionsWrap = primary.querySelector(".filter-actions");

      const secondaryItems = secondary ? Array.from(secondary.children) : [];
      const primaryActionItems = primaryActionsWrap
        ? Array.from(primaryActionsWrap.children).filter((ch) => ch !== toggleBtn)
        : [];

      const restoreAllToPrimary = () => {
        const anchor = primaryActionsWrap || toggleBtn || null;
        for (const item of secondaryItems) {
          if (anchor && anchor.parentElement === primary) {
            primary.insertBefore(item, anchor);
          } else {
            primary.appendChild(item);
          }
        }
        for (const item of primaryActionItems) {
          if (primaryActionsWrap) {
            if (toggleBtn && toggleBtn.parentElement === primaryActionsWrap) {
              primaryActionsWrap.insertBefore(item, toggleBtn);
            } else {
              primaryActionsWrap.appendChild(item);
            }
          } else if (toggleBtn && toggleBtn.parentElement === primary) {
            primary.insertBefore(item, toggleBtn);
          } else {
            primary.appendChild(item);
          }
        }
      };

      const isOverflowing = () =>
        primary.scrollWidth > primary.clientWidth + 1 ||
        containerEl.scrollWidth > containerEl.clientWidth + 1;

      let lastWidth = 0;

      const evaluateFilterBar = () => {
        const width = containerEl.clientWidth;
        if (evaluating || width <= 0) return;
        evaluating = true;
        lastWidth = width;
        try {
          const wasExpanded = secondary ? secondary.classList.contains("expanded") : false;
          restoreAllToPrimary();
          containerEl.classList.remove("filter-bar-collapsed");
          if (secondary) secondary.classList.remove("expanded");
          if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "false");

          if (!isOverflowing()) {
            return;
          }

          containerEl.classList.add("filter-bar-collapsed");

          // Pass 1: move secondary controls from right to left first
          if (secondary) {
            for (let i = secondaryItems.length - 1; i >= 0; i--) {
              if (!isOverflowing()) break;
              secondary.insertBefore(secondaryItems[i], secondary.firstChild);
            }
            // Pass 2: only move primary action buttons if ultra-narrow
            if (isOverflowing()) {
              for (let i = primaryActionItems.length - 1; i >= 0; i--) {
                if (!isOverflowing()) break;
                secondary.appendChild(primaryActionItems[i]);
              }
            }
            if (!secondary.children.length) {
              containerEl.classList.remove("filter-bar-collapsed");
            } else if (wasExpanded) {
              secondary.classList.add("expanded");
              if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "true");
            }
          }
        } finally {
          evaluating = false;
        }
      };

      responsiveEvaluators.push(evaluateFilterBar);
      if (typeof window.ResizeObserver === "function") {
        const ro = new window.ResizeObserver(() => {
          if (containerEl.clientWidth === lastWidth) return;
          window.requestAnimationFrame(evaluateFilterBar);
        });
        ro.observe(containerEl);
      } else {
        window.addEventListener("resize", evaluateFilterBar);
      }
      window.requestAnimationFrame(evaluateFilterBar);
      return evaluateFilterBar;
    }

    // mode === "priority-nav"
    const moreWrap = document.createElement("div");
    moreWrap.className = "overflow-more-wrap hidden";

    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "overflow-more-btn";
    moreBtn.textContent = "More \u25BE";
    moreBtn.setAttribute("aria-expanded", "false");
    moreWrap.appendChild(moreBtn);

    const drawer = document.createElement("div");
    drawer.className = "overflow-drawer hidden";
    moreWrap.appendChild(drawer);
    containerEl.appendChild(moreWrap);

    const getManagedItems = () => {
      const direct = Array.from(containerEl.children).filter((ch) => ch !== moreWrap);
      const inDrawer = Array.from(drawer.children);
      if (!inDrawer.length) {
        return direct;
      }
      // Preserve original order stored in WeakMap/array if possible
      const known = containerEl._responsiveItems || [];
      const currentSet = new Set([...direct, ...inDrawer]);
      const ordered = known.filter((item) => currentSet.has(item));
      for (const item of currentSet) {
        if (!ordered.includes(item)) ordered.push(item);
      }
      return ordered;
    };

    const closeDrawer = () => {
      drawer.classList.add("hidden");
      moreBtn.setAttribute("aria-expanded", "false");
    };

    const clampDrawerBounds = () => {
      drawer.style.left = "";
      drawer.style.right = "";
      const rect = drawer.getBoundingClientRect();
      const boundEl = containerEl.closest(".card") || document.documentElement;
      const boundRect = boundEl.getBoundingClientRect();
      const minLeft = Math.max(8, boundRect.left + 8);
      const maxRight = Math.min(window.innerWidth - 8, boundRect.right - 8);
      if (rect.left < minLeft) {
        drawer.style.right = "auto";
        drawer.style.left = `${minLeft - moreWrap.getBoundingClientRect().left}px`;
      } else if (rect.right > maxRight) {
        drawer.style.left = "auto";
        drawer.style.right = `${moreWrap.getBoundingClientRect().right - maxRight}px`;
      }
    };

    moreBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = drawer.classList.contains("hidden");
      drawer.classList.toggle("hidden", !willOpen);
      moreBtn.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) {
        clampDrawerBounds();
      }
    });

    document.addEventListener("click", (e) => {
      if (!moreWrap.contains(e.target)) {
        closeDrawer();
      }
    });

    drawer.addEventListener("click", () => {
      closeDrawer();
      window.requestAnimationFrame(evaluatePriorityNav);
    });

    const evaluatePriorityNav = () => {
      if (evaluating || containerEl.clientWidth <= 0) return;
      evaluating = true;
      try {
        const items = getManagedItems();
        containerEl._responsiveItems = items;

        // Restore all items into main row in original order before measuring
        for (const item of items) {
          containerEl.insertBefore(item, moreWrap);
        }
        moreWrap.classList.add("hidden");
        closeDrawer();

        if (containerEl.scrollWidth <= containerEl.clientWidth + 1) {
          return;
        }

        moreWrap.classList.remove("hidden");
        const overflowed = [];
        // First pass: move non-active items from right to left
        for (let i = items.length - 1; i >= 0; i--) {
          if (containerEl.scrollWidth <= containerEl.clientWidth) break;
          const item = items[i];
          if (item.classList.contains("active")) continue;
          overflowed.unshift(item);
          drawer.insertBefore(item, drawer.firstChild);
        }
        // Second pass: if even active item + More overflows, move it too
        if (containerEl.scrollWidth > containerEl.clientWidth) {
          for (let i = items.length - 1; i >= 0; i--) {
            if (containerEl.scrollWidth <= containerEl.clientWidth) break;
            const item = items[i];
            if (item.parentElement === drawer) continue;
            overflowed.unshift(item);
            drawer.insertBefore(item, drawer.firstChild);
          }
        }
        // Ensure drawer items are in original order
        for (const item of items) {
          if (item.parentElement === drawer) {
            drawer.appendChild(item);
          }
        }
        if (!drawer.children.length) {
          moreWrap.classList.add("hidden");
        }
      } finally {
        evaluating = false;
      }
    };

    responsiveEvaluators.push(evaluatePriorityNav);
    if (typeof window.ResizeObserver === "function") {
      const ro = new window.ResizeObserver(() => {
        window.requestAnimationFrame(evaluatePriorityNav);
      });
      ro.observe(containerEl);
    } else {
      window.addEventListener("resize", evaluatePriorityNav);
    }
    window.addEventListener("pause-resume:rb-subtab", () => {
      window.requestAnimationFrame(evaluatePriorityNav);
    });
    window.requestAnimationFrame(evaluatePriorityNav);
    return evaluatePriorityNav;
  }

  function initResponsiveEngine() {
    ["jobs-filter-bar", "boards-filter-bar", "vault-filter-bar"].forEach((id) => {
      const node = el(id);
      if (node) bindResponsiveRow(node, { mode: "filter-bar" });
    });

    const topTabs = document.querySelector(".topbar .tabs");
    if (topTabs) bindResponsiveRow(topTabs, { mode: "priority-nav" });

    document.querySelectorAll(".rb-subtabs").forEach((node) => {
      bindResponsiveRow(node, { mode: "priority-nav" });
    });

    document.querySelectorAll("#job-detail-pane .action-buttons").forEach((node) => {
      if (node.closest(".detail-section")) {
        bindResponsiveRow(node, { mode: "priority-nav" });
      }
    });

    // Auto-bind dynamically populated subtab bars (Sources / Settings)
    ["sources-subtabs-bar", "settings-subtabs-bar"].forEach((barId) => {
      const bar = el(barId);
      if (!bar || typeof window.MutationObserver !== "function") return;
      const mo = new window.MutationObserver(() => {
        bar.querySelectorAll(".rb-subtabs").forEach((sub) => {
          bindResponsiveRow(sub, { mode: "priority-nav" });
        });
      });
      mo.observe(bar, { childList: true, subtree: true });
    });
  }

  window.PauseResume = {
    apiFetch,
    showToast,
    dismissToast,
    getNoticeQueue: () => noticeQueue.map((item) => ({ ...item })),
    el,
    activateTab,
    loadHome,
    loadSummary,
    loadJobs,
    loadBoards,
    loadAnalytics,
    loadFiltersMeta,
    loadPipelineRuns,
    loadLatestDigest,
    loadVault,
    clearJobSelection,
    formatTimestamp,
    selectJob,
    renderJobDetail,
    renderJobsTable,
    renderBoardsTable,
    getJobs: () => state.jobs,
    getSelectedJobId: () => state.selectedJobId,
    getSelectedJobDetail: () => state.selectedJobDetail,
    clearSelectedJob: () => {
      state.selectedJobId = null;
      state.selectedJobDetail = null;
      el("detail-content")?.classList.add("hidden");
      el("detail-empty")?.classList.remove("hidden");
    },
    getBoards: () => state.boards,
    getResumeBank: () => state.resumeBank,
    makeCardCollapsible,
    attachScrollJumpTop,
    formatLocationSummary,
    bindResponsiveRow,
  };

  async function init() {
    initTheme();
    bindEvents();
    initResponsiveEngine();

    [
      el("jobs-table-card"),
      el("analytics-fit-tiers-card"),
      el("analytics-source-ats-card"),
      el("analytics-digest-card"),
      el("vault-list-card"),
      el("boards-table-card"),
      el("runs-table-card"),
      el("pipeline-runs-card"),
    ].forEach(makeCardCollapsible);

    [
      el("jobs-table-wrap"),
      el("vault-list"),
      el("boards-table-wrap"),
      el("runs-table-wrap"),
      el("pipeline-runs-wrap"),
    ].forEach(attachScrollJumpTop);

    try {
      await Promise.all([loadHome(), loadSummary(), loadJobs(), loadBoards(), loadFiltersMeta()]);
    } catch (err) {
      showToast(`Failed to load dashboard data: ${err.message}`, "error");
    }
    refreshResponsiveRows();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
