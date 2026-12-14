(function () {
  "use strict";

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast } = C;

  const analyticsState = {
    runs: [],
    analytics: null,
    pipelineRuns: [],
    digest: null,
  };

  function getShell() {
    return window.PauseResumeShell || {};
  }

  function renderRunsTable() {
    const { formatTimestamp } = getShell();
    const tbody = el("runs-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!analyticsState.runs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.className = "empty-cell";
      td.textContent = "No discovery runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of analyticsState.runs) {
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
    analyticsState.analytics = data;
    renderAnalytics(data);
    await loadDigestPickerAndLatest();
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

    const formatStageLabel = (stage) => {
      if (typeof C.formatStatusLabel === "function") {
        return C.formatStatusLabel(stage) || stage;
      }
      return stage;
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
      label.textContent = formatStageLabel(st.stage);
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

  async function loadPipelineRuns() {
    const tbody = el("pipeline-runs-tbody");
    if (!tbody) return;
    const data = await apiFetch("/api/ops/runs?limit=20");
    analyticsState.pipelineRuns = data.items || [];
    const countLabel = el("pipeline-runs-count-label");
    if (countLabel) {
      countLabel.textContent = `${data.total ?? analyticsState.pipelineRuns.length} runs`;
    }
    renderPipelineRunsTable();
  }

  function renderPipelineRunsTable() {
    const { formatTimestamp } = getShell();
    const tbody = el("pipeline-runs-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!analyticsState.pipelineRuns.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 13;
      td.className = "empty-cell";
      td.textContent = "No daily pipeline runs recorded.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const r of analyticsState.pipelineRuns) {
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

  function renderDigestPayload(data) {
    const { renderMarkdownSafe } = getShell();
    analyticsState.digest = data;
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

  function detachRawRunTablesFromAnalytics() {
    const pipelineRunsCard = el("pipeline-runs-card");
    if (pipelineRunsCard && pipelineRunsCard.closest("#tab-analytics")) {
      pipelineRunsCard.remove();
    }
  }

  function bindAnalyticsEvents() {
    detachRawRunTablesFromAnalytics();
    const digestSelect = el("digest-date-select");
    if (digestSelect) {
      digestSelect.addEventListener("change", () => {
        loadDigestByFilename(digestSelect.value).catch((e) => showToast(e.message, "error"));
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", detachRawRunTablesFromAnalytics);
  } else {
    detachRawRunTablesFromAnalytics();
  }

  window.PauseResumeAnalytics = {
    setRuns: (runs) => {
      analyticsState.runs = Array.isArray(runs) ? runs : [];
    },
    renderRunsTable,
    loadAnalytics,
    renderAnalytics,
    loadPipelineRuns,
    loadLatestDigest,
    renderDigestPayload,
    bindAnalyticsEvents,
  };
})();
