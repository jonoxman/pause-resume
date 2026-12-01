(function () {
  "use strict";

  const state = {
    selectedJobId: null,
    selectedJobDetail: null,
    jobs: [],
    boards: [],
    runs: [],
    analytics: null,
    vaultItems: [],
    overrides: [],
    pipelineRuns: [],
    digest: null,
    sort: "fit_desc",
  };

  function el(id) {
    return document.getElementById(id);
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

  function showToast(message, kind = "info") {
    const toast = el("toast");
    toast.textContent = message;
    toast.className = `toast ${kind === "error" ? "error" : kind === "success" ? "success" : ""}`;
    window.clearTimeout(showToast._timer);
    showToast._timer = window.setTimeout(() => {
      toast.classList.add("hidden");
    }, 4500);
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
      const msg = (payload && payload.detail) || `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return payload;
  }

  function statusBadgeClass(status) {
    switch (status) {
      case "SUBMITTED":
      case "OFFER":
        return "badge badge-success";
      case "SCREENING":
      case "INTERVIEWING":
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

  function answerSourceBadgeClass(source, hasAnswer) {
    if (!hasAnswer) return "badge badge-warn";
    if (source === "human") return "badge badge-success";
    if (source === "llm_draft") return "badge badge-accent";
    if (source === "vault") return "badge badge-neutral";
    return "badge badge-neutral";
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

    el("kpi-unanswered").textContent = String(data.unanswered_questions_count ?? 0);
    const jobCnt = data.jobs_with_unanswered_count ?? 0;
    el("kpi-unanswered-jobs").textContent = `${jobCnt} job${jobCnt === 1 ? "" : "s"}`;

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

    if (status) params.set("status", status);
    if (ats) params.set("ats_type", ats);
    if (minFit) params.set("min_fit", minFit);
    if (login) params.set("requires_login", login);
    if (q) params.set("q", q);
    params.set("sort", sort);
    params.set("limit", "200");
    return params.toString();
  }

  async function loadJobs() {
    const qs = buildJobsQueryString();
    const data = await apiFetch(`/api/jobs?${qs}`);
    state.jobs = data.items || [];
    el("jobs-count-label").textContent = `${data.total ?? state.jobs.length} matching`;
    renderJobsTable();
  }

  function renderJobsTable() {
    const tbody = el("jobs-tbody");
    tbody.innerHTML = "";
    if (!state.jobs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-cell";
      td.textContent = "No jobs match the current filters.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const job of state.jobs) {
      const tr = document.createElement("tr");
      if (state.selectedJobId === job.id) {
        tr.classList.add("selected");
      }
      tr.addEventListener("click", () => selectJob(job.id));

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
      tdLoc.textContent = job.location || "-";
      tr.appendChild(tdLoc);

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
  }

  async function selectJob(jobId) {
    state.selectedJobId = jobId;
    renderJobsTable();
    const detail = await apiFetch(`/api/jobs/${jobId}`);
    renderJobDetail(detail);
  }

  function activateTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tab}`);
    });
  }

  function findCompanyOverride(company) {
    const clean = (company || "").trim().toLowerCase();
    if (!clean) return null;
    return state.overrides.find((ov) => (ov.company_display || "").trim().toLowerCase() === clean) || null;
  }

  function updateDetailOverrideBadge(company) {
    const badge = el("detail-company-override-badge");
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
      a.textContent = "Open Apply URL";
      linksWrap.appendChild(a);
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

    renderAnswers(job.answers || []);
    renderEvents(job.events || []);
  }

  function updatePdfPreview(job) {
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

  function renderAnswers(answers) {
    const wrap = el("answers-list");
    wrap.innerHTML = "";
    if (!answers.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No custom application questions recorded for this job.";
      wrap.appendChild(p);
      return;
    }

    for (const ans of answers) {
      const item = document.createElement("div");
      item.className = "answer-item";

      const head = document.createElement("div");
      head.className = "answer-item-head";

      const qSpan = document.createElement("span");
      qSpan.className = "answer-question";
      qSpan.textContent = ans.question_text || "";
      head.appendChild(qSpan);

      const hasAnswer = Boolean(ans.answer_text && String(ans.answer_text).trim());
      const badge = document.createElement("span");
      badge.className = answerSourceBadgeClass(ans.source, hasAnswer);
      badge.textContent = hasAnswer ? (ans.source || "human") : "unanswered";
      head.appendChild(badge);
      item.appendChild(head);

      const textarea = document.createElement("textarea");
      textarea.value = ans.answer_text || "";
      textarea.placeholder = "Enter answer...";
      item.appendChild(textarea);

      const foot = document.createElement("div");
      foot.className = "answer-item-foot";

      const ts = document.createElement("span");
      ts.className = "muted mono";
      ts.style.fontSize = "11px";
      ts.textContent = ans.updated_at ? `Updated ${formatTimestamp(ans.updated_at)}` : "";
      foot.appendChild(ts);

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-secondary btn-sm";
      saveBtn.textContent = "Save (Human)";
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        try {
          await apiFetch(`/api/answers/${ans.id}`, {
            method: "PUT",
            body: JSON.stringify({ answer_text: textarea.value }),
          });
          showToast("Saved answer as human.", "success");
          await Promise.all([selectJob(state.selectedJobId), loadSummary(), loadJobs()]);
        } catch (err) {
          showToast(`Failed to save answer: ${err.message}`, "error");
        } finally {
          saveBtn.disabled = false;
        }
      });
      foot.appendChild(saveBtn);
      item.appendChild(foot);
      wrap.appendChild(item);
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
        btn.disabled = true;
        try {
          await apiFetch(`/api/boards/${b.id}/toggle`, {
            method: "POST",
            body: JSON.stringify({ enabled: !b.enabled }),
          });
          showToast(`Board ${b.company || b.slug} ${!b.enabled ? "enabled" : "disabled"}.`, "success");
          await Promise.all([loadBoards(), loadSummary()]);
        } catch (err) {
          showToast(`Board toggle failed: ${err.message}`, "error");
        } finally {
          btn.disabled = false;
        }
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
  }

  function renderAnalytics(data) {
    el("an-total-jobs").textContent = String(data.total_jobs ?? 0);
    const cr = data.conversion_rates || {};
    el("an-sub-interview").textContent = `${cr.SUBMITTED_to_INTERVIEWING ?? 0}%`;
    el("an-sub-offer").textContent = `${cr.SUBMITTED_to_OFFER ?? 0}%`;

    const att = data.attention || {};
    const expiring = att.expiring_tailored || [];
    const followups = att.followups_due || [];
    el("an-attention-total").textContent = String(expiring.length + followups.length);
    el("an-attention-meta").textContent = `${expiring.length} expiring / ${followups.length} follow-ups`;

    renderFunnelSvg(data.funnel_stages || []);
    renderFitBuckets(data.fit_score_buckets || {});
    renderSourceAtsTable(data.by_source || {}, data.by_ats || {});
    renderAttentionList("attention-expiring-list", "expiring-count-label", expiring, "expiring");
    renderAttentionList("attention-followups-list", "followups-count-label", followups, "followup");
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
      TAILORED: "#0f6cbd",
      SUBMITTED: "#107c10",
      INTERVIEWING: "#6b21a8",
      OFFER: "#0b6a0b",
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
      label.setAttribute("fill", "#1f2328");
      label.textContent = st.stage;
      svg.appendChild(label);

      const track = document.createElementNS(ns, "rect");
      track.setAttribute("x", String(barX));
      track.setAttribute("y", String(y + 6));
      track.setAttribute("width", String(maxBarWidth));
      track.setAttribute("height", "22");
      track.setAttribute("rx", "4");
      track.setAttribute("fill", "#eef1f5");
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
      metrics.setAttribute("fill", "#1f2328");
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

  function renderAttentionList(containerId, countId, items, kind) {
    el(countId).textContent = `${items.length} item${items.length === 1 ? "" : "s"}`;
    const wrap = el(containerId);
    wrap.innerHTML = "";
    if (!items.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = kind === "expiring" ? "No expiring tailored jobs." : "No follow-ups due.";
      wrap.appendChild(p);
      return;
    }

    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "attention-item";
      btn.addEventListener("click", async () => {
        activateTab("jobs");
        await selectJob(item.id);
      });

      const left = document.createElement("div");
      left.className = "attention-item-main";

      const title = document.createElement("span");
      title.className = "attention-item-title";
      title.textContent = `${item.company || "Unknown"} — ${item.role || "Role"}`;
      left.appendChild(title);

      const meta = document.createElement("span");
      meta.className = "attention-item-meta";
      if (kind === "expiring") {
        meta.textContent = `#${item.id} | Updated ${formatTimestamp(item.updated_at || item.created_at)} | Fit ${item.fit_score ?? "-"}`;
      } else {
        const dueRef = item.follow_up_at ? `Follow-up ${item.follow_up_at}` : `Applied ${formatTimestamp(item.applied_at || item.updated_at)}`;
        const stage = item.interview_stage ? ` | ${item.interview_stage}` : "";
        meta.textContent = `#${item.id} | ${dueRef}${stage}`;
      }
      left.appendChild(meta);
      btn.appendChild(left);

      const badge = document.createElement("span");
      badge.className = statusBadgeClass(item.status);
      badge.textContent = item.status || "";
      btn.appendChild(badge);

      wrap.appendChild(btn);
    }
  }

  async function loadVault() {
    const params = new URLSearchParams();
    const q = el("vault-search").value.trim();
    const src = el("vault-source-filter").value.trim();
    if (q) params.set("q", q);
    if (src) params.set("source", src);
    const qs = params.toString();
    const data = await apiFetch(qs ? `/api/answer-vault?${qs}` : "/api/answer-vault");
    state.vaultItems = data.items || [];
    el("vault-count-label").textContent = `${data.total ?? state.vaultItems.length} answers`;
    renderVaultList();
  }

  function renderVaultList() {
    const wrap = el("vault-list");
    wrap.innerHTML = "";
    if (!state.vaultItems.length) {
      const p = document.createElement("p");
      p.className = "empty-cell";
      p.textContent = "No reusable answers match your filter.";
      wrap.appendChild(p);
      return;
    }

    for (const ans of state.vaultItems) {
      const card = document.createElement("div");
      card.className = "vault-item";

      const head = document.createElement("div");
      head.className = "vault-item-head";

      const qInput = document.createElement("input");
      qInput.type = "text";
      qInput.className = "vault-question-input";
      qInput.value = ans.question_text || "";
      qInput.setAttribute("aria-label", "Question text");
      head.appendChild(qInput);

      const ctxBadge = document.createElement("span");
      ctxBadge.className = "badge badge-neutral";
      ctxBadge.textContent = ans.company ? `${ans.company}${ans.role ? ` — ${ans.role}` : ""}` : "Global Vault";
      head.appendChild(ctxBadge);

      const srcBadge = document.createElement("span");
      srcBadge.className = answerSourceBadgeClass(ans.source, true);
      srcBadge.textContent = ans.source || "human";
      head.appendChild(srcBadge);

      card.appendChild(head);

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
        saveBtn.disabled = true;
        try {
          await apiFetch(`/api/answer-vault/${ans.id}`, {
            method: "PUT",
            body: JSON.stringify({
              question_text: qInput.value,
              answer_text: aTextarea.value,
              source: "human",
            }),
          });
          showToast("Vault answer updated.", "success");
          await loadVault();
        } catch (err) {
          showToast(`Failed to update vault answer: ${err.message}`, "error");
        } finally {
          saveBtn.disabled = false;
        }
      });
      btns.appendChild(saveBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        delBtn.disabled = true;
        try {
          await apiFetch(`/api/answer-vault/${ans.id}`, { method: "DELETE" });
          showToast("Vault answer deleted.", "success");
          await loadVault();
        } catch (err) {
          showToast(`Delete failed: ${err.message}`, "error");
        } finally {
          delBtn.disabled = false;
        }
      });
      btns.appendChild(delBtn);

      foot.appendChild(btns);
      card.appendChild(foot);
      wrap.appendChild(card);
    }
  }

  async function loadOverrides() {
    const data = await apiFetch("/api/company-overrides");
    state.overrides = data.items || [];
    el("overrides-count-label").textContent = `${data.total ?? state.overrides.length} rules`;
    renderOverridesTable();
    if (state.selectedJobDetail) {
      updateDetailOverrideBadge(state.selectedJobDetail.company);
    }
  }

  function renderOverridesTable() {
    const tbody = el("overrides-tbody");
    tbody.innerHTML = "";
    if (!state.overrides.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-cell";
      td.textContent = "No company overrides set.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const ov of state.overrides) {
      const tr = document.createElement("tr");

      const tdComp = document.createElement("td");
      tdComp.textContent = ov.company_display || ov.company_normalized || "-";
      tr.appendChild(tdComp);

      const tdRule = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = ov.rule === "preferred" ? "badge badge-success" : "badge badge-danger";
      badge.textContent = ov.rule || "";
      tdRule.appendChild(badge);
      tr.appendChild(tdRule);

      const tdReason = document.createElement("td");
      tdReason.textContent = ov.reason || "-";
      tr.appendChild(tdReason);

      const tdAct = document.createElement("td");
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-sm";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", async () => {
        delBtn.disabled = true;
        try {
          const target = encodeURIComponent(ov.company_display || ov.company_normalized);
          await apiFetch(`/api/company-overrides/${target}`, { method: "DELETE" });
          showToast(`Removed override for ${ov.company_display}.`, "success");
          await loadOverrides();
        } catch (err) {
          showToast(`Remove override failed: ${err.message}`, "error");
        } finally {
          delBtn.disabled = false;
        }
      });
      tdAct.appendChild(delBtn);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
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

  async function loadLatestDigest() {
    const data = await apiFetch("/api/ops/digest/latest");
    state.digest = data;
    const viewer = el("digest-viewer");
    if (!data.exists) {
      el("digest-meta").textContent = "No digest available";
      viewer.innerHTML = "";
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "No daily Markdown digest found yet.";
      viewer.appendChild(p);
      return;
    }
    el("digest-meta").textContent = `${data.filename || "digest.md"} (${data.date || ""})`;
    renderMarkdownSafe(viewer, data.text || data.content || "");
  }

  async function loadOperations() {
    await Promise.all([loadOverrides(), loadPipelineRuns(), loadLatestDigest()]);
  }

  function bindEvents() {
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
        } else if (tab === "ops") {
          loadOperations().catch((e) => showToast(e.message, "error"));
        }
      });
    });

    document.querySelectorAll(".kpi-card[data-filter-status]").forEach((card) => {
      card.addEventListener("click", () => {
        el("filter-status").value = card.dataset.filterStatus || "";
        loadJobs().catch((e) => showToast(e.message, "error"));
      });
    });

    ["filter-status", "filter-ats", "filter-min-fit", "filter-login", "filter-sort"].forEach((id) => {
      el(id).addEventListener("change", () => {
        loadJobs().catch((e) => showToast(e.message, "error"));
      });
    });

    let searchTimer = null;
    el("filter-search").addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        loadJobs().catch((e) => showToast(e.message, "error"));
      }, 220);
    });

    el("clear-filters-btn").addEventListener("click", () => {
      el("filter-status").value = "";
      el("filter-ats").value = "";
      el("filter-min-fit").value = "";
      el("filter-login").value = "";
      el("filter-search").value = "";
      el("filter-sort").value = "fit_desc";
      loadJobs().catch((e) => showToast(e.message, "error"));
    });

    document.querySelectorAll("#jobs-table th.sortable").forEach((th) => {
      th.addEventListener("click", () => {
        const current = el("filter-sort").value;
        const desc = th.dataset.sortDesc;
        const asc = th.dataset.sortAsc;
        el("filter-sort").value = current === desc ? asc : desc;
        loadJobs().catch((e) => showToast(e.message, "error"));
      });
    });

    document.querySelectorAll("[data-status-action]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.selectedJobId) return;
        const nextStatus = btn.dataset.statusAction;
        const note = el("status-note-input").value.trim() || null;
        btn.disabled = true;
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
        } finally {
          btn.disabled = false;
        }
      });
    });

    el("launch-apply-btn").addEventListener("click", async () => {
      if (!state.selectedJobId) return;
      const btn = el("launch-apply-btn");
      btn.disabled = true;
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
      } finally {
        btn.disabled = false;
      }
    });

    el("draft-answers-btn").addEventListener("click", async () => {
      if (!state.selectedJobId) return;
      const btn = el("draft-answers-btn");
      btn.disabled = true;
      btn.textContent = "Drafting...";
      try {
        const res = await apiFetch(`/api/jobs/${state.selectedJobId}/draft-answers`, {
          method: "POST",
          body: JSON.stringify({ force: false }),
        });
        const c = (res.draft_result && res.draft_result.counts) || {};
        showToast(
          `Draft complete: ${c.drafted || 0} drafted, ${c.reused || 0} reused, ${c.blocked || 0} blocked.`,
          "success"
        );
        await Promise.all([selectJob(state.selectedJobId), loadSummary(), loadJobs()]);
      } catch (err) {
        showToast(`Drafting failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Draft Unanswered";
      }
    });

    ["board-filter-ats", "board-filter-source", "board-filter-state"].forEach((id) => {
      el(id).addEventListener("change", renderBoardsTable);
    });
    el("board-filter-search").addEventListener("input", renderBoardsTable);

    el("save-lifecycle-btn").addEventListener("click", async () => {
      if (!state.selectedJobId) return;
      const btn = el("save-lifecycle-btn");
      btn.disabled = true;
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
      } finally {
        btn.disabled = false;
      }
    });

    async function setCompanyOverrideFromDetail(rule) {
      const job = state.selectedJobDetail;
      if (!job || !job.company) return;
      await apiFetch("/api/company-overrides", {
        method: "POST",
        body: JSON.stringify({
          company: job.company,
          rule,
          reason: `Marked ${rule} from dashboard job #${job.id}`,
        }),
      });
      await loadOverrides();
      showToast(`Company '${job.company}' marked ${rule}.`, "success");
    }

    el("prefer-company-btn").addEventListener("click", async () => {
      const btn = el("prefer-company-btn");
      btn.disabled = true;
      try {
        await setCompanyOverrideFromDetail("preferred");
      } catch (err) {
        showToast(`Prefer company failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    el("block-company-btn").addEventListener("click", async () => {
      const btn = el("block-company-btn");
      btn.disabled = true;
      try {
        await setCompanyOverrideFromDetail("blocked");
      } catch (err) {
        showToast(`Block company failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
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
      const btn = el("vault-save-new-btn");
      btn.disabled = true;
      try {
        await apiFetch("/api/answer-vault", {
          method: "POST",
          body: JSON.stringify({
            question_text: el("vault-new-question").value,
            answer_text: el("vault-new-answer").value,
            source: "human",
          }),
        });
        el("vault-new-question").value = "";
        el("vault-new-answer").value = "";
        el("vault-add-form").classList.add("hidden");
        showToast("Reusable answer added to vault.", "success");
        await loadVault();
      } catch (err) {
        showToast(`Failed to add answer: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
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
      const btn = el("jobs-intake-submit-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/jobs/intake", {
          method: "POST",
          body: JSON.stringify({
            input_text: el("jobs-intake-input").value,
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
      } finally {
        btn.disabled = false;
      }
    });

    el("run-daily-btn").addEventListener("click", async () => {
      const btn = el("run-daily-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/ops/run-daily", { method: "POST" });
        el("ops-action-status-msg").textContent = `Daily pipeline spawned (${res.trigger}): ${res.command}`;
        showToast("Daily pipeline launched in a new console window.", "success");
      } catch (err) {
        showToast(`Run daily failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    el("run-maintenance-btn").addEventListener("click", async () => {
      const btn = el("run-maintenance-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/ops/maintenance", { method: "POST" });
        const msg = `Maintenance complete: checked ${res.links_checked} links (${res.links_closed} closed), ghosted ${res.ghosted_count}.`;
        el("ops-action-status-msg").textContent = msg;
        showToast(msg, "success");
        await Promise.all([loadSummary(), loadJobs(), loadOperations()]);
      } catch (err) {
        showToast(`Maintenance failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    el("run-backup-btn").addEventListener("click", async () => {
      const btn = el("run-backup-btn");
      btn.disabled = true;
      try {
        const res = await apiFetch("/api/ops/backup", { method: "POST" });
        el("backup-status-msg").textContent = `Last backup: ${res.filename} at ${formatTimestamp(res.timestamp)}`;
        showToast(`Backup created: ${res.filename}`, "success");
      } catch (err) {
        showToast(`Backup failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    el("override-add-btn").addEventListener("click", async () => {
      const btn = el("override-add-btn");
      btn.disabled = true;
      try {
        await apiFetch("/api/company-overrides", {
          method: "POST",
          body: JSON.stringify({
            company: el("override-company-input").value,
            rule: el("override-rule-select").value,
            reason: el("override-reason-input").value,
          }),
        });
        el("override-company-input").value = "";
        el("override-reason-input").value = "";
        showToast("Company override saved.", "success");
        await loadOverrides();
      } catch (err) {
        showToast(`Save override failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    el("refresh-btn").addEventListener("click", async () => {
      try {
        await Promise.all([loadSummary(), loadJobs(), loadBoards(), loadOverrides()]);
        if (state.selectedJobId) {
          await selectJob(state.selectedJobId);
        }
        const activeTab = document.querySelector(".tab-btn.active")?.dataset.tab;
        if (activeTab === "analytics") {
          await loadAnalytics();
        } else if (activeTab === "vault") {
          await loadVault();
        } else if (activeTab === "ops") {
          await loadOperations();
        }
        showToast("Dashboard refreshed.", "success");
      } catch (err) {
        showToast(`Refresh failed: ${err.message}`, "error");
      }
    });
  }

  async function init() {
    bindEvents();
    try {
      await Promise.all([loadSummary(), loadJobs(), loadBoards(), loadOverrides()]);
    } catch (err) {
      showToast(`Failed to load dashboard data: ${err.message}`, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
