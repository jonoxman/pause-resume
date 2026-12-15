(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, safeHttpUrl, withButtonSpinner, emit, formatStatusLabel, STATUS_LABELS } = C;

  const FILTER_STATUS_ORDER = [
    "DISCOVERED",
    "PREFILTER_PASSED",
    "AI_FILTER_PASSED",
    "TAILORED",
    "READY_FOR_REVIEW",
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
    "OFFER",
    "REJECTED_RULES",
    "REJECTED_LLM",
    "REJECTED",
    "GHOSTED",
    "CLOSED_OR_SKIPPED",
    "FAILED",
  ];

  const LIFECYCLE_STATUS_ORDER = [
    "TAILORED",
    "READY_FOR_REVIEW",
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
    "OFFER",
    "REJECTED",
    "GHOSTED",
    "CLOSED_OR_SKIPPED",
    "FAILED",
  ];

  const jobsState = {
    selectedJobId: null,
    selectedJobDetail: null,
    jobs: [],
    jobsPage: 1,
    jobsPageSize: 50,
    jobsTotal: 0,
    filtersMeta: null,
    preferredCompanies: [],
    blockedCompanies: [],
    statusFilterTouched: false,
  };

  function getShell() {
    return window.PauseResumeShell || {};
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

  function buildJobsQueryString() {
    const params = new URLSearchParams();
    const status = el("filter-status").value.trim();
    const ats = el("filter-ats").value.trim();
    const minFit = el("filter-min-fit").value.trim();
    const login = el("filter-login").value.trim();
    const q = el("filter-search").value.trim();
    const sort = el("filter-sort").value.trim() || "fit_desc";
    const pageSize = Math.max(1, Number(jobsState.jobsPageSize) || 50);
    const page = Math.max(1, Number(jobsState.jobsPage) || 1);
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

    const total = Math.max(0, Number(jobsState.jobsTotal) || 0);
    const pageSize = Math.max(1, Number(jobsState.jobsPageSize) || 50);
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    const current = Math.min(Math.max(1, Number(jobsState.jobsPage) || 1), totalPages);

    const info = document.createElement("span");
    info.className = "jobs-pagination-info";
    if (total === 0) {
      info.textContent = "0 jobs";
    } else {
      const start = (current - 1) * pageSize + 1;
      const end = Math.min(total, start + Math.max(0, jobsState.jobs.length - 1));
      info.textContent = `Showing ${start}\u2013${end} of ${total}`;
    }
    container.appendChild(info);

    const controls = document.createElement("div");
    controls.className = "jobs-pagination-controls";

    const goToPage = (targetPage) => {
      if (targetPage === jobsState.jobsPage || targetPage < 1 || targetPage > totalPages) return;
      jobsState.jobsPage = targetPage;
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
      jobsState.jobsPage = 1;
    }
    const qs = buildJobsQueryString();
    let data = await apiFetch(`/api/jobs?${qs}`);
    const total = Number(data.total ?? (data.items ? data.items.length : 0));
    const pageSize = Math.max(1, Number(jobsState.jobsPageSize) || 50);
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    if (jobsState.jobsPage > totalPages) {
      jobsState.jobsPage = totalPages;
      data = await apiFetch(`/api/jobs?${buildJobsQueryString()}`);
    }
    jobsState.jobs = data.items || [];
    jobsState.jobsTotal = Number(data.total ?? jobsState.jobs.length);
    el("jobs-count-label").textContent = `${jobsState.jobsTotal} matching`;
    if (window.PauseResume && typeof window.PauseResume.renderJobsTable === "function") {
      window.PauseResume.renderJobsTable();
    } else {
      renderJobsTableCore();
    }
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

  function populateJobRowCells(tr, job, convertToAnnual) {
    const { statusBadgeClass, formatTimestamp } = getShell();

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
    tdFit.textContent = job.fit_score != null ? String(Math.round(Number(job.fit_score))) : "-";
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
    sBadge.textContent = formatStatusLabel(job.status);
    if (job.status) sBadge.title = job.status;
    tdStatus.appendChild(sBadge);
    tr.appendChild(tdStatus);

    const tdUpd = document.createElement("td");
    tdUpd.className = "mono muted";
    tdUpd.textContent = formatTimestamp(job.updated_at);
    tr.appendChild(tdUpd);
  }

  function renderJobsTableCore() {
    const tbody = el("jobs-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!jobsState.jobs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 10;
      td.className = "empty-cell";
      td.textContent = "No jobs match the current filters.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      emit("pause-resume:jobs-rendered", { jobs: jobsState.jobs });
      return;
    }
    const convertToAnnual = Boolean(el("jobs-convert-pay-annual")?.checked);
    for (const job of jobsState.jobs) {
      const tr = document.createElement("tr");
      if (jobsState.selectedJobId === job.id) {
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

      populateJobRowCells(tr, job, convertToAnnual);
      tbody.appendChild(tr);
    }
    emit("pause-resume:jobs-rendered", { jobs: jobsState.jobs });
  }

  async function selectJob(jobId) {
    jobsState.selectedJobId = jobId;
    if (window.PauseResume && typeof window.PauseResume.renderJobsTable === "function") {
      window.PauseResume.renderJobsTable();
    } else {
      renderJobsTableCore();
    }
    const detail = await apiFetch(`/api/jobs/${jobId}`);
    if (window.PauseResume && typeof window.PauseResume.renderJobDetail === "function") {
      window.PauseResume.renderJobDetail(detail);
    } else {
      populateJobDetail(detail);
      emit("pause-resume:job-detail", { job: detail });
    }
  }

  function findCompanyOverride(company) {
    const clean = (company || "").trim().toLowerCase();
    if (!clean) return null;
    if (jobsState.preferredCompanies.some((c) => String(c).trim().toLowerCase() === clean)) {
      return { company_display: company, rule: "preferred" };
    }
    if (jobsState.blockedCompanies.some((c) => String(c).trim().toLowerCase() === clean)) {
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

  function populateJobDetail(job) {
    const { statusBadgeClass } = getShell();
    jobsState.selectedJobDetail = job;
    el("detail-empty").classList.add("hidden");
    el("detail-content").classList.remove("hidden");

    el("detail-id").textContent = `#${job.id}`;
    const sBadge = el("detail-status-badge");
    sBadge.className = statusBadgeClass(job.status);
    sBadge.textContent = formatStatusLabel(job.status);
    if (job.status) sBadge.title = job.status;

    el("detail-ats-badge").textContent = job.ats_type || "unknown";
    if (job.requires_login) {
      el("detail-login-badge").classList.remove("hidden");
    } else {
      el("detail-login-badge").classList.add("hidden");
    }

    el("detail-title").textContent = `${job.company || "Unknown Company"} — ${job.role || "Unknown Role"}`;
    const subParts = [job.location, job.workplace_type, job.job_id ? `Job ID: ${job.job_id}` : null].filter(Boolean);
    el("detail-subtitle").textContent = subParts.join(" | ");
    el("detail-fit-pill").textContent = job.fit_score != null ? `${Math.round(Number(job.fit_score))}/10` : "-";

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
    if (lcStatus) {
      Array.from(lcStatus.querySelectorAll("option[data-current-status='1']")).forEach((o) => o.remove());
      const hasOpt = Array.from(lcStatus.options).some((o) => o.value === job.status);
      if (!hasOpt && job.status) {
        const curOpt = document.createElement("option");
        curOpt.value = job.status;
        curOpt.textContent = `${formatStatusLabel(job.status)} (Current)`;
        curOpt.disabled = true;
        curOpt.dataset.currentStatus = "1";
        lcStatus.insertBefore(curOpt, lcStatus.firstChild);
      }
      lcStatus.value = job.status || "TAILORED";
    }
    const lcStage = el("lifecycle-stage");
    if (lcStage) {
      lcStage.value = job.interview_stage || "";
    }
    const followUpEl = el("job-follow-up-date");
    if (followUpEl) {
      const rawFollowUp = job.follow_up_date || job.follow_up_at || "";
      followUpEl.value = rawFollowUp ? String(rawFollowUp).trim().slice(0, 10) : "";
    }
    const notesEl = el("job-user-notes");
    if (notesEl) {
      notesEl.value = job.user_notes || job.outcome_notes || "";
    }
    updateDetailOverrideBadge(job.company);

    updatePdfPreview(job);
    renderEvents(job.events || []);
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
    const { formatTimestamp } = getShell();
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
        ? `${formatStatusLabel(ev.old_status)} -> ${formatStatusLabel(ev.new_status)}`
        : `${formatStatusLabel(ev.new_status)}`;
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

  function clearJobSelection() {
    jobsState.selectedJobId = null;
    jobsState.selectedJobDetail = null;
    el("detail-content")?.classList.add("hidden");
    el("detail-empty")?.classList.remove("hidden");
    renderJobsTableCore();
  }

  async function loadFiltersMeta() {
    try {
      const data = await apiFetch("/api/filters");
      jobsState.filtersMeta = data || {};
      const activeName = data?.active_preset || data?.active_profile || "";
      const presetsMap = data?.presets || data?.profiles || {};
      const activePreset = (activeName && presetsMap[activeName]) || data?.active || {};
      jobsState.preferredCompanies = Array.isArray(activePreset?.preferred_companies)
        ? activePreset.preferred_companies
        : (Array.isArray(data?.preferred_companies) ? data.preferred_companies : []);
      jobsState.blockedCompanies = Array.isArray(activePreset?.blocked_companies)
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

      if (jobsState.selectedJobDetail) {
        updateDetailOverrideBadge(jobsState.selectedJobDetail.company);
      }
    } catch (_) {
      // Filters metadata is optional during early boot or minimal test fixtures
    }
  }

  function applyStatusFilterLabels() {
    const filterStatus = el("filter-status");
    if (!filterStatus) return;
    const prevValue = filterStatus.value;
    const existingOpts = Array.from(filterStatus.options);
    const allOpt = existingOpts.find((opt) => opt.value === "") || null;
    const byValue = new Map();
    for (const opt of existingOpts) {
      if (opt.value) {
        opt.textContent = formatStatusLabel(opt.value);
        byValue.set(opt.value, opt);
      }
    }

    const ordered = [];
    if (allOpt) ordered.push(allOpt);
    const tailAnchor = new Set(["CLOSED_OR_SKIPPED", "FAILED"]);
    for (const statusCode of FILTER_STATUS_ORDER) {
      if (tailAnchor.has(statusCode)) continue;
      const opt = byValue.get(statusCode);
      if (opt) {
        ordered.push(opt);
        byValue.delete(statusCode);
      }
    }
    const closedOpt = byValue.get("CLOSED_OR_SKIPPED");
    if (closedOpt) byValue.delete("CLOSED_OR_SKIPPED");
    const failedOpt = byValue.get("FAILED");
    if (failedOpt) byValue.delete("FAILED");
    for (const opt of byValue.values()) {
      ordered.push(opt);
    }
    if (closedOpt) ordered.push(closedOpt);
    if (failedOpt) ordered.push(failedOpt);

    filterStatus.innerHTML = "";
    for (const opt of ordered) {
      filterStatus.appendChild(opt);
    }
    if (prevValue && Array.from(filterStatus.options).some((o) => o.value === prevValue)) {
      filterStatus.value = prevValue;
    } else if (allOpt) {
      allOpt.selected = true;
      filterStatus.value = "";
    }
  }

  function setStatusFilter(status, opts) {
    const selectEl = el("filter-status");
    const target = status ? String(status).trim() : "";
    jobsState.statusFilterTouched = Boolean(target);
    if (selectEl) {
      if (target) {
        const hasOption = Array.from(selectEl.options).some((opt) => opt.value === target);
        if (!hasOption) {
          const opt = document.createElement("option");
          opt.value = target;
          opt.textContent = formatStatusLabel(target);
          selectEl.appendChild(opt);
        }
      }
      selectEl.value = target;
    }
    if (!opts || opts.reload !== false) {
      return loadJobs({ resetPage: true });
    }
    return Promise.resolve();
  }

  function reshapeJobDetailSections() {
    const refilterBtn = el("refilter-jobs-btn");
    if (refilterBtn) {
      refilterBtn.textContent = "Keyword Filter";
    }

    const detLabel = document.querySelector("#detail-det-fit-section .fit-sub-label");
    if (detLabel) detLabel.textContent = "Keyword Filter & Resume Match";
    const recalcDetBtn = el("recalc-det-fit-btn");
    if (recalcDetBtn) recalcDetBtn.textContent = "Recalculate Resume Match";

    const llmLabel = document.querySelector("#detail-llm-fit-section .fit-sub-label");
    if (llmLabel) llmLabel.textContent = "AI Filter";
    const recalcLlmBtn = el("recalc-llm-fit-btn");
    if (recalcLlmBtn) recalcLlmBtn.textContent = "Recalculate AI Filter";

    const launchBtn = el("launch-apply-btn");
    const reviewSection = launchBtn ? launchBtn.closest(".detail-section") : null;
    const lcSection = el("lifecycle-section");
    const lcStatus = el("lifecycle-status");
    const lcStage = el("lifecycle-stage");
    const overrideBadge = el("detail-company-override-badge");
    const preferBtn = el("prefer-company-btn");
    const blockBtn = el("block-company-btn");

    if (lcStatus) {
      lcStatus.innerHTML = "";
      for (const statusCode of LIFECYCLE_STATUS_ORDER) {
        const opt = document.createElement("option");
        opt.value = statusCode;
        opt.textContent = formatStatusLabel(statusCode);
        lcStatus.appendChild(opt);
      }
    }

    if (reviewSection) {
      reviewSection.id = "detail-status-actions-section";
      const heading = reviewSection.querySelector("h3");
      if (heading) {
        heading.textContent = "Status & Actions";
        if (overrideBadge) {
          const headerRow = document.createElement("div");
          headerRow.className = "section-row";
          heading.parentNode.insertBefore(headerRow, heading);
          headerRow.appendChild(heading);
          headerRow.appendChild(overrideBadge);
        }
      }

      const noteRow = el("status-note-input")?.closest(".note-row") || el("status-note-input");
      if (noteRow) noteRow.remove();
      reviewSection.querySelectorAll("[data-status-action]").forEach((btn) => btn.remove());

      const actionButtons = reviewSection.querySelector(".action-buttons");
      if (lcStatus) {
        const grid = document.createElement("div");
        grid.className = "lifecycle-grid";

        const statusGroup = document.createElement("div");
        statusGroup.className = "filter-group";
        const statusLabel = document.createElement("label");
        statusLabel.setAttribute("for", "lifecycle-status");
        statusLabel.textContent = "Status";
        statusGroup.appendChild(statusLabel);
        statusGroup.appendChild(lcStatus);
        grid.appendChild(statusGroup);

        if (lcStage) {
          const stageGroup = document.createElement("div");
          stageGroup.className = "filter-group";
          const stageLabel = document.createElement("label");
          stageLabel.setAttribute("for", "lifecycle-stage");
          stageLabel.textContent = "Interview Stage";
          stageGroup.appendChild(stageLabel);
          stageGroup.appendChild(lcStage);
          grid.appendChild(stageGroup);
        }

        if (actionButtons) {
          reviewSection.insertBefore(grid, actionButtons);
        } else {
          reviewSection.appendChild(grid);
        }
      }

      if (actionButtons) {
        if (preferBtn) actionButtons.appendChild(preferBtn);
        if (blockBtn) actionButtons.appendChild(blockBtn);
      }
    }

    if (lcSection) {
      lcSection.remove();
    }

    const detailContent = el("detail-content");
    const notesSection = el("detail-notes-section");
    if (detailContent && notesSection) {
      detailContent.appendChild(notesSection);
    }
  }

  function bindJobsEvents() {
    const shell = getShell();
    const initialStatusEl = el("filter-status");
    if (initialStatusEl && !jobsState.statusFilterTouched) {
      initialStatusEl.value = "";
    }
    applyStatusFilterLabels();
    reshapeJobDetailSections();

    document.querySelectorAll(".kpi-card[data-filter-status]").forEach((card) => {
      card.addEventListener("click", () => {
        shell.activateTab("jobs");
        setStatusFilter(card.dataset.filterStatus || "", { reload: true }).catch((e) =>
          showToast(e.message, "error"),
        );
      });
    });

    ["filter-status", "filter-ats", "filter-min-fit", "filter-login", "filter-sort"].forEach((id) => {
      el(id).addEventListener("change", () => {
        if (id === "filter-status") {
          jobsState.statusFilterTouched = Boolean(el("filter-status").value.trim());
        }
        loadJobs({ resetPage: true }).catch((e) => showToast(e.message, "error"));
      });
    });

    const pageSizeEl = el("jobs-page-size");
    if (pageSizeEl) {
      const initialSize = Number(pageSizeEl.value);
      if (Number.isFinite(initialSize) && initialSize > 0) {
        jobsState.jobsPageSize = initialSize;
      }
      pageSizeEl.addEventListener("change", () => {
        const nextSize = Number(pageSizeEl.value);
        jobsState.jobsPageSize = Number.isFinite(nextSize) && nextSize > 0 ? nextSize : 50;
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
      jobsState.statusFilterTouched = false;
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
        if (window.PauseResume && typeof window.PauseResume.renderJobsTable === "function") {
          window.PauseResume.renderJobsTable();
        } else {
          renderJobsTableCore();
        }
      });
    }

    const refilterBtn = el("refilter-jobs-btn");
    if (refilterBtn) {
      refilterBtn.addEventListener("click", async () => {
        await withButtonSpinner(refilterBtn, async () => {
          try {
            const res = await apiFetch("/api/jobs/refilter", { method: "POST" });
            const passed = res?.passed ?? 0;
            const rejected = res?.rejected ?? 0;
            showToast(`Keyword Filter complete: ${passed} passed, ${rejected} rejected.`, "success");
            await Promise.all([
              shell.loadSummary(),
              loadJobs(),
              window.PauseResumeNotifications?.loadNotifications?.(),
            ]);
            emit("pr:refilter-done");
          } catch (err) {
            showToast(`Keyword Filter failed: ${err.message}`, "error");
          }
        }, "Filtering...");
      });
    }

    const tailorPdfBtn = el("tailor-job-pdf-btn");
    if (tailorPdfBtn) {
      tailorPdfBtn.addEventListener("click", async () => {
        const job = jobsState.selectedJobDetail;
        if (!job) return;
        const submittedStatuses = new Set([
          "SUBMITTED",
          "SCREENING",
          "INTERVIEWING",
          "OFFER",
          "REJECTED",
          "GHOSTED",
        ]);
        const confirmMsg =
          "This job is already marked as " + formatStatusLabel(job.status) + ". Regenerate anyway and reset status to " + formatStatusLabel("TAILORED") + "?";
        let confirmSubmitted = false;
        if (job.applied_at || submittedStatuses.has(job.status)) {
          const ok = await (window.uiConfirm
            ? window.uiConfirm(confirmMsg, { title: "Regenerate Tailored Resume", confirmText: "Regenerate", danger: true })
            : Promise.resolve(window.confirm(confirmMsg)));
          if (!ok) return;
          confirmSubmitted = true;
        }

        await withButtonSpinner(tailorPdfBtn, async () => {
          try {
            try {
              await apiFetch(`/api/jobs/${job.id}/tailor`, {
                method: "POST",
                body: JSON.stringify({ confirm_submitted: confirmSubmitted }),
              });
            } catch (err) {
              if (err && err.status === 409 && !confirmSubmitted) {
                const ok = await (window.uiConfirm
                  ? window.uiConfirm(confirmMsg, { title: "Regenerate Tailored Resume", confirmText: "Regenerate", danger: true })
                  : Promise.resolve(window.confirm(confirmMsg)));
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
            await Promise.all([
              selectJob(job.id),
              loadJobs(),
              shell.loadSummary(),
              window.PauseResumeNotifications?.loadNotifications?.(),
            ]);
          } catch (err) {
            window.PauseResumeNotifications?.loadNotifications?.();
            showToast(`Generate PDF failed: ${err.message}`, "error");
          }
        }, "Generating...");
        if (jobsState.selectedJobDetail && jobsState.selectedJobDetail.id === job.id) {
          tailorPdfBtn.textContent = jobsState.selectedJobDetail.has_pdf ? "Regenerate" : "Generate";
        }
      });
    }

    const lcStatusEl = el("lifecycle-status");
    const lcStageEl = el("lifecycle-stage");

    async function saveUnifiedStatusOrStage(changedStatus) {
      if (!jobsState.selectedJobId || !lcStatusEl) return;
      const nextStatus = lcStatusEl.value;
      const stageVal = lcStageEl ? lcStageEl.value : "";
      const payload = { interview_stage: stageVal };
      if (changedStatus && LIFECYCLE_STATUS_ORDER.includes(nextStatus)) {
        payload.status = nextStatus;
      }
      try {
        const updated = await apiFetch(`/api/jobs/${jobsState.selectedJobId}/lifecycle`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (window.PauseResume && typeof window.PauseResume.renderJobDetail === "function") {
          window.PauseResume.renderJobDetail(updated);
        } else {
          populateJobDetail(updated);
        }
        const msg = changedStatus
          ? `Job #${jobsState.selectedJobId} marked ${formatStatusLabel(nextStatus)}.`
          : `Saved interview stage for job #${jobsState.selectedJobId}.`;
        showToast(msg, "success");
        await Promise.all([
          shell.loadSummary(),
          loadJobs(),
          window.PauseResumeAnalytics?.loadAnalytics ? window.PauseResumeAnalytics.loadAnalytics() : Promise.resolve(),
          window.PauseResumeNotifications?.loadNotifications?.(),
        ]);
      } catch (err) {
        showToast(`Status update failed: ${err.message}`, "error");
      }
    }

    if (lcStatusEl) {
      lcStatusEl.addEventListener("change", () => {
        saveUnifiedStatusOrStage(true);
      });
    }
    if (lcStageEl) {
      lcStageEl.addEventListener("change", () => {
        saveUnifiedStatusOrStage(false);
      });
    }

    el("launch-apply-btn").addEventListener("click", async () => {
      if (!jobsState.selectedJobId) return;
      const btn = el("launch-apply-btn");
      await withButtonSpinner(btn, async () => {
        try {
          const res = await apiFetch(`/api/jobs/${jobsState.selectedJobId}/launch-apply`, {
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

    async function setCompanyOverrideFromDetail(targetRule) {
      const job = jobsState.selectedJobDetail;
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
        jobsState.preferredCompanies = res.preferred_companies;
      }
      if (Array.isArray(res?.blocked_companies)) {
        jobsState.blockedCompanies = res.blocked_companies;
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
      await withButtonSpinner(btn, async () => {
        try {
          await setCompanyOverrideFromDetail("preferred");
        } catch (err) {
          showToast(`Prefer company failed: ${err.message}`, "error");
        }
      });
    });

    el("block-company-btn").addEventListener("click", async () => {
      const btn = el("block-company-btn");
      await withButtonSpinner(btn, async () => {
        try {
          await setCompanyOverrideFromDetail("blocked");
        } catch (err) {
          showToast(`Block company failed: ${err.message}`, "error");
        }
      });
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
      await withButtonSpinner(btn, async () => {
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
          await Promise.all([
            shell.loadSummary(),
            loadJobs(),
            window.PauseResumeNotifications?.loadNotifications?.(),
          ]);
        } catch (err) {
          showToast(`Job intake failed: ${err.message}`, "error");
        }
      }, "Adding...");
    });
  }

  window.PauseResumeJobs = {
    formatLocationSummary,
    formatJobPay,
    loadJobs,
    selectJob,
    populateJobRowCells,
    populateJobDetail,
    renderJobsTableCore,
    clearJobSelection,
    setStatusFilter,
    loadFiltersMeta,
    bindJobsEvents,
    getJobs: () => jobsState.jobs,
    getSelectedJobId: () => jobsState.selectedJobId,
    getSelectedJobDetail: () => jobsState.selectedJobDetail,
    clearSelectedJob: () => {
      jobsState.selectedJobId = null;
      jobsState.selectedJobDetail = null;
      el("detail-content")?.classList.add("hidden");
      el("detail-empty")?.classList.remove("hidden");
    },
  };
})();
