(function () {
  "use strict";

  const ATS_PLATFORMS = [
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "rippling",
    "workday",
    "pinpoint",
    "breezy",
    "personio",
    "teamtailor",
  ];

  const ENV_VAR_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

  const PRIMARY_SUBTABS = [
    { id: "boards", label: "Boards" },
    { id: "runs", label: "Runs" },
  ];

  const AI_SUBTABS = [
    { id: "feeds", label: "Feeds & APIs" },
    { id: "jobspy", label: "JobSpy" },
    { id: "discovery", label: "Discovery" },
  ];

  const AI_SPARKLE_SVG =
    '<svg class="qa-ai-icon ai-sparkle-icon" width="12" height="12" viewBox="0 0 24 24" fill="currentColor" role="img" aria-label="Uses AI" title="Uses AI"><title>Uses AI</title><path d="M12 2L14.4 8.6L21 11L14.4 13.4L12 20L9.6 13.4L3 11L9.6 8.6L12 2ZM19 15L20.1 17.9L23 19L20.1 20.1L19 23L17.9 20.1L15 19L17.9 17.9L19 15Z"/></svg>';

  let activeSubtab = "boards";
  let cachedSources = null;
  let boardsList = [];
  let cachedEnvStatus = {};
  let aiPopulating = false;
  let initialized = false;

  const C = window.PauseResumeCommon;
  const { el, apiFetch, showToast, escapeHtml, withButtonSpinner: withBtnSpinner, emit } = C;

  function pr() {
    return window.PauseResume || {};
  }

  function formatTs(iso) {
    if (window.PauseResumeShell && typeof window.PauseResumeShell.formatTimestamp === "function") {
      return window.PauseResumeShell.formatTimestamp(iso);
    }
    if (!iso) return "-";
    return String(iso).replace("T", " ").replace("+00:00", "Z").slice(0, 19);
  }

  function ensureAtsFilterOptions() {
    const sel = el("board-filter-ats");
    if (!sel) return;
    const existing = new Set(Array.from(sel.options).map((o) => o.value));
    ATS_PLATFORMS.forEach((ats) => {
      if (!existing.has(ats)) {
        const opt = document.createElement("option");
        opt.value = ats;
        opt.textContent = ats;
        sel.appendChild(opt);
      }
    });
  }

  function ensureContainers() {
    const tab = el("tab-boards");
    if (!tab) return null;

    let bar = el("sources-subtabs-bar");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "sources-subtabs-bar";
      bar.className = "sources-subtabs-bar";
      tab.insertBefore(bar, tab.firstChild);
    }

    let extra = el("sources-extra-panels");
    if (!extra) {
      extra = document.createElement("div");
      extra.id = "sources-extra-panels";
      tab.appendChild(extra);
    }

    return { tab, bar, extra };
  }

  function renderSubtabButtons(list) {
    return list
      .map(
        (st) =>
          `<button type="button" class="rb-subtab-btn${
            st.id === activeSubtab ? " active" : ""
          }" data-sources-subtab="${st.id}">${escapeHtml(st.label)}</button>`
      )
      .join("");
  }

  function applyAiSourcesSuggestions(data) {
    if (!data || typeof data !== "object") return;
    const src = cachedSources || {};
    const next = Object.assign({}, src);

    if (data.public_feeds && typeof data.public_feeds === "object") {
      const curPf = src.public_feeds || {};
      const aiPf = data.public_feeds;
      const curHim = curPf.himalayas || {};
      const aiHim = aiPf.himalayas || {};
      const curRem = curPf.remotive || {};
      const aiRem = aiPf.remotive || {};
      const curJob = curPf.jobicy || {};
      const aiJob = aiPf.jobicy || {};

      // Populate free public feeds only; never overwrite api_key_env or api_aggregators.
      const nextHim = Object.assign({}, curHim, {
        enabled: aiHim.enabled !== undefined ? Boolean(aiHim.enabled) : Boolean(curHim.enabled),
        queries: Array.isArray(aiHim.queries) ? [...aiHim.queries] : (curHim.queries || []),
        country: aiHim.country !== undefined ? String(aiHim.country || "") : (curHim.country || ""),
        worldwide_only:
          aiHim.worldwide_only !== undefined
            ? Boolean(aiHim.worldwide_only)
            : Boolean(curHim.worldwide_only),
        seniority: Array.isArray(aiHim.seniority) ? [...aiHim.seniority] : (curHim.seniority || []),
        limit: aiHim.limit !== undefined && aiHim.limit !== null ? Number(aiHim.limit) : (curHim.limit ?? 50),
        max_pages:
          aiHim.max_pages !== undefined && aiHim.max_pages !== null
            ? Number(aiHim.max_pages)
            : (curHim.max_pages ?? 2),
      });
      if (curHim.api_key_env !== undefined) {
        nextHim.api_key_env = curHim.api_key_env;
      }

      next.public_feeds = Object.assign({}, curPf, {
        enabled: aiPf.enabled !== undefined ? Boolean(aiPf.enabled) : Boolean(curPf.enabled),
        himalayas: nextHim,
        remotive: Object.assign({}, curRem, {
          enabled: aiRem.enabled !== undefined ? Boolean(aiRem.enabled) : Boolean(curRem.enabled),
          searches: Array.isArray(aiRem.searches) ? [...aiRem.searches] : (curRem.searches || []),
          category: aiRem.category !== undefined ? String(aiRem.category || "") : (curRem.category || ""),
          limit: aiRem.limit !== undefined ? aiRem.limit : curRem.limit,
        }),
        jobicy: Object.assign({}, curJob, {
          enabled: aiJob.enabled !== undefined ? Boolean(aiJob.enabled) : Boolean(curJob.enabled),
          tags: Array.isArray(aiJob.tags) ? [...aiJob.tags] : (curJob.tags || []),
          geo: aiJob.geo !== undefined ? String(aiJob.geo || "") : (curJob.geo || ""),
          industry: aiJob.industry !== undefined ? String(aiJob.industry || "") : (curJob.industry || ""),
          count: aiJob.count !== undefined && aiJob.count !== null ? Number(aiJob.count) : (curJob.count ?? 50),
        }),
      });
    }

    if (data.jobspy_searches && typeof data.jobspy_searches === "object") {
      const curJs = src.jobspy_searches || {};
      const aiJs = data.jobspy_searches;
      next.jobspy_searches = Object.assign({}, curJs, {
        enabled: aiJs.enabled !== undefined ? Boolean(aiJs.enabled) : Boolean(curJs.enabled),
        queries: Array.isArray(aiJs.queries) ? aiJs.queries.map((q) => Object.assign({}, q)) : (curJs.queries || []),
      });
    }

    if (data.board_harvesting && typeof data.board_harvesting === "object") {
      const curBh = src.board_harvesting || {};
      const aiBh = data.board_harvesting;
      next.board_harvesting = Object.assign({}, curBh, {
        enabled: aiBh.enabled !== undefined ? Boolean(aiBh.enabled) : Boolean(curBh.enabled),
        search_queries: Array.isArray(aiBh.search_queries)
          ? [...aiBh.search_queries]
          : (curBh.search_queries || []),
      });
    }

    if (data.settings && typeof data.settings === "object") {
      const curSt = src.settings || {};
      const aiSt = data.settings;
      if (aiSt.max_job_age_days !== undefined) {
        next.settings = Object.assign({}, curSt, {
          max_job_age_days: aiSt.max_job_age_days,
        });
      }
    }

    cachedSources = next;
  }

  async function handleAiPopulateSources(bar, btn) {
    if (aiPopulating) return;
    aiPopulating = true;
    await withBtnSpinner(btn, async () => {
      try {
        const res = await apiFetch("/api/sources/ai-populate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        applyAiSourcesSuggestions(res);
        const extra = el("sources-extra-panels");
        if (extra) {
          renderFeedsPanel(extra);
          renderJobSpyPanel(extra);
          renderDiscoveryPanel(extra);
        }
        if (activeSubtab === "boards" || activeSubtab === "runs") {
          activeSubtab = "feeds";
          renderSubtabBar(bar);
        }
        updateSubtabVisibility();
        showToast(
          "AI populated Feeds & APIs, JobSpy, and Discovery fields. Please review and save each section.",
          "success"
        );
      } catch (err) {
        showToast(err.message || "Failed to auto-populate sources with AI.", "error");
      } finally {
        aiPopulating = false;
      }
    }, "Populating...");
  }

  function renderSubtabBar(bar) {
    bar.innerHTML = `
      <div class="sources-subtabs-layout">
        <div class="rb-subtabs sources-subtabs-primary">${renderSubtabButtons(PRIMARY_SUBTABS)}</div>
        <div class="sources-ai-group" id="sources-ai-subtabs-group">
          <div class="rb-subtabs sources-subtabs-ai">${renderSubtabButtons(AI_SUBTABS)}</div>
          <div class="sources-ai-populate-controls">
            <button type="button" id="sources-ai-populate-btn" class="btn btn-secondary btn-sm ai-populate-btn"${
              aiPopulating ? " disabled" : ""
            }>${AI_SPARKLE_SVG}Auto-Populate with AI</button>
            <span id="sources-ai-populate-disclaimer" class="muted ai-populate-disclaimer">Review AI suggestions before saving; AI can make mistakes.</span>
          </div>
        </div>
      </div>
    `;

    bar.querySelectorAll(".rb-subtabs").forEach((subtabsEl) => {
      window.PauseResume?.bindResponsiveRow?.(subtabsEl, { mode: "priority-nav" });
    });

    bar.querySelectorAll("[data-sources-subtab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeSubtab = btn.getAttribute("data-sources-subtab") || "boards";
        renderSubtabBar(bar);
        updateSubtabVisibility();
        if (activeSubtab === "runs") {
          pr().loadSummary?.();
        }
      });
    });

    const aiBtn = el("sources-ai-populate-btn");
    if (aiBtn) {
      aiBtn.addEventListener("click", () => handleAiPopulateSources(bar, aiBtn));
    }
  }

  function updateSubtabVisibility() {
    const boardsPanel = el("sources-panel-boards");
    const runsPanel = el("sources-panel-runs");
    const extra = el("sources-extra-panels");
    if (boardsPanel) {
      const isBoards = activeSubtab === "boards";
      boardsPanel.classList.toggle("active", isBoards);
      boardsPanel.hidden = !isBoards;
    }
    if (runsPanel) {
      const isRuns = activeSubtab === "runs";
      runsPanel.classList.toggle("active", isRuns);
      runsPanel.hidden = !isRuns;
    }
    if (extra) {
      extra.querySelectorAll("[data-sources-panel]").forEach((panel) => {
        const isActive = panel.getAttribute("data-sources-panel") === activeSubtab;
        panel.classList.toggle("active", isActive);
        panel.hidden = !isActive;
      });
    }
  }

  function renderInlineAddBoardRow() {
    const addTbody = el("boards-add-tbody");
    if (!addTbody || addTbody.querySelector(".boards-inline-add-row")) return;

    const tr = document.createElement("tr");
    tr.className = "boards-inline-add-row";
    tr.innerHTML = `
      <td colspan="11">
        <div class="boards-url-add-bar">
          <input
            type="url"
            id="add-board-url"
            class="input input-sm boards-url-input"
            placeholder="Paste a company careers page URL (e.g. boards.greenhouse.io/stripe)..."
            aria-label="Company careers page URL"
          />
          <button type="button" id="add-board-submit-btn" class="btn btn-primary btn-sm">Add Board</button>
        </div>
        <div id="add-board-error" class="boards-url-add-error" role="alert" hidden></div>
      </td>
    `;
    addTbody.appendChild(tr);

    function setAddBoardError(msg) {
      const errEl = el("add-board-error");
      if (!errEl) return;
      if (msg) {
        errEl.textContent = msg;
        errEl.hidden = false;
      } else {
        errEl.textContent = "";
        errEl.hidden = true;
      }
    }

    async function submitInlineBoard() {
      const urlEl = el("add-board-url");
      const url = urlEl ? urlEl.value.trim() : "";
      if (!url) {
        const msg = "Please paste a company careers page URL.";
        setAddBoardError(msg);
        showToast(msg, "error");
        return;
      }
      setAddBoardError("");
      const btn = el("add-board-submit-btn");
      await withBtnSpinner(btn, async () => {
        try {
          const created = await apiFetch("/api/boards/from-url", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
          });
          if (urlEl) urlEl.value = "";
          const label = created?.company || created?.slug || "Board";
          const ats = created?.ats_type ? ` (${created.ats_type})` : "";
          showToast(`Added ${label}${ats}.`, "success");
          await refreshAll();
        } catch (err) {
          const msg = err.message || "Failed to add board from URL.";
          setAddBoardError(msg);
          showToast(msg, "error");
        }
      }, "Adding...");
    }

    const submitBtn = el("add-board-submit-btn");
    if (submitBtn) {
      submitBtn.addEventListener("click", submitInlineBoard);
    }
    const urlInput = el("add-board-url");
    if (urlInput) {
      urlInput.addEventListener("input", () => setAddBoardError(""));
      urlInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          submitInlineBoard();
        }
      });
    }
  }

  function renderBlockedBoardsSection() {
    const boardsPanel = el("sources-panel-boards");
    if (!boardsPanel) return;

    let section = el("sources-blocked-boards-section");
    if (!section) {
      section = document.createElement("div");
      section.id = "sources-blocked-boards-section";
      section.className = "card sources-blocked-boards-section";
      boardsPanel.appendChild(section);
    }

    const blocked = (cachedSources && cachedSources.blocked_boards) || [];
    const headerTitle = blocked.length ? `Blocked Boards (${blocked.length})` : "Blocked Boards";
    const bodyHtml = !blocked.length
      ? `<p class="muted">No blocked boards.</p>`
      : `<div class="blocked-boards-list">
          ${blocked
            .map(
              (b, idx) => `
            <div class="blocked-board-row">
              <span><strong>${escapeHtml(b.ats)}</strong> / <code>${escapeHtml(b.slug)}</code> (${escapeHtml(b.region || "global")})</span>
              <button type="button" class="btn btn-sm btn-secondary" data-unblock-idx="${idx}">Unblock</button>
            </div>`
            )
            .join("")}
        </div>`;

    section.innerHTML = `
      <div class="card-header">
        <div>
          <h2>${escapeHtml(headerTitle)}</h2>
          <p class="card-subtitle muted">Boards excluded from discovery and harvesting.</p>
        </div>
      </div>
      <div class="rb-panel-body">${bodyHtml}</div>
    `;

    section.querySelectorAll("[data-unblock-idx]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.getAttribute("data-unblock-idx"));
        const target = blocked[idx];
        if (!target) return;
        await withBtnSpinner(btn, async () => {
          try {
            await apiFetch("/api/boards/unblock", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                ats: target.ats,
                slug: target.slug,
                region: target.region || null,
              }),
            });
            showToast(`Unblocked ${target.ats}/${target.slug}`, "success");
            await refreshAll();
          } catch (err) {
            showToast(err.message || "Failed to unblock board", "error");
          }
        });
      });
    });
  }

  async function loadBoards() {
    const data = await apiFetch("/api/boards");
    boardsList = data.items || [];
    renderBoardsTable();
  }

  function renderBoardsTable() {
    const atsFilter = el("board-filter-ats")?.value.trim() || "";
    const srcFilter = el("board-filter-source")?.value.trim() || "";
    const stateFilter = el("board-filter-state")?.value.trim() || "";
    const search = (el("board-filter-search")?.value || "").trim().toLowerCase();

    const filtered = boardsList.filter((b) => {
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

    const countLabel = el("boards-count-label");
    if (countLabel) {
      countLabel.textContent = `${filtered.length} / ${boardsList.length} boards`;
    }
    const tbody = el("boards-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    if (!filtered.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 11;
      td.className = "empty-cell";
      td.textContent = "No matching ATS boards.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      emit("pause-resume:boards-rendered", { boards: filtered });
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
        { text: formatTs(b.last_match_at), cls: "mono muted" },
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
      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn btn-secondary btn-sm";
      toggleBtn.textContent = b.enabled ? "Disable" : "Enable";
      toggleBtn.addEventListener("click", async () => {
        await withBtnSpinner(toggleBtn, async () => {
          try {
            await apiFetch(`/api/boards/${b.id}/toggle`, {
              method: "POST",
              body: JSON.stringify({ enabled: !b.enabled }),
            });
            showToast(`Board ${b.company || b.slug} ${!b.enabled ? "enabled" : "disabled"}.`, "success");
            const summaryPromise = typeof pr().loadSummary === "function" ? pr().loadSummary() : Promise.resolve();
            await Promise.all([loadBoards(), summaryPromise]);
          } catch (err) {
            showToast(`Board toggle failed: ${err.message}`, "error");
          }
        });
      });
      tdAct.appendChild(toggleBtn);

      const wrap = document.createElement("span");
      wrap.setAttribute("data-sources-enhanced", "1");
      wrap.className = "sources-row-actions";

      const blockBtn = document.createElement("button");
      blockBtn.type = "button";
      blockBtn.className = "btn btn-sm btn-warning";
      blockBtn.textContent = "Block";
      blockBtn.addEventListener("click", async () => {
        await withBtnSpinner(blockBtn, async () => {
          try {
            await apiFetch(`/api/boards/${encodeURIComponent(String(b.id))}/block`, {
              method: "POST",
            });
            showToast("Board blocked.", "success");
            await refreshAll();
          } catch (err) {
            showToast(err.message || "Failed to block board", "error");
          }
        });
      });

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn-sm btn-danger";
      removeBtn.textContent = "Remove";
      removeBtn.addEventListener("click", async () => {
        await withBtnSpinner(removeBtn, async () => {
          try {
            await apiFetch(`/api/boards/${encodeURIComponent(String(b.id))}`, {
              method: "DELETE",
            });
            showToast("Board removed.", "success");
            await refreshAll();
          } catch (err) {
            showToast(err.message || "Failed to remove board", "error");
          }
        });
      });

      wrap.appendChild(blockBtn);
      wrap.appendChild(removeBtn);
      tdAct.appendChild(wrap);
      tr.appendChild(tdAct);

      tbody.appendChild(tr);
    }
    emit("pause-resume:boards-rendered", { boards: filtered });
  }

  const JSEARCH_DATE_POSTED = ["all", "today", "3days", "week", "month"];

  function envBadgeHtml(envName) {
    const name = (envName || "").trim();
    if (!name) return `<span class="badge badge-neutral">Not Set</span>`;
    const isSet = Boolean(cachedEnvStatus[name]);
    return isSet
      ? `<span class="badge badge-success">Env Set</span>`
      : `<span class="badge badge-warn">Not Set</span>`;
  }

  function splitCsv(val) {
    return String(val || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function optionalPosInt(val) {
    const trimmed = String(val == null ? "" : val).trim();
    if (!trimmed) return null;
    return Number(trimmed);
  }

  function settingRowHtml(label, controlHtml, hint) {
    return `
      <div class="setting-row">
        <div class="setting-row-label">${escapeHtml(label)}</div>
        <div class="setting-row-control">${controlHtml}</div>
        ${hint ? `<div class="setting-row-hint">${escapeHtml(hint)}</div>` : ""}
      </div>
    `;
  }

  function cardHtml(title, subtitle, bodyHtml) {
    return `
      <div class="card">
        <div class="card-header">
          <div>
            <h2>${escapeHtml(title)}</h2>
            ${subtitle ? `<p class="card-subtitle muted">${escapeHtml(subtitle)}</p>` : ""}
          </div>
        </div>
        <div class="rb-panel-body">${bodyHtml}</div>
      </div>
    `;
  }

  function subcardHtml(title, checkboxId, checked, bodyHtml) {
    return `
      <div class="sources-subcard">
        <div class="sources-subcard-header">
          <h3>${escapeHtml(title)}</h3>
          <label class="checkbox-label"><input type="checkbox" id="${checkboxId}" ${checked ? "checked" : ""} /> Enabled</label>
        </div>
        ${bodyHtml}
      </div>
    `;
  }

  function envControlHtml(inputId, value, envName) {
    return `<div class="sources-env-control"><input type="text" id="${inputId}" class="input input-sm" value="${escapeHtml(value)}" />${envBadgeHtml(envName)}</div>`;
  }

  function saveBarHtml(btnId) {
    return `<div class="settings-sticky-save-bar"><button type="button" id="${btnId}" class="btn btn-primary">Save</button></div>`;
  }

  function validateEnvName(name, label) {
    const trimmed = (name || "").trim();
    if (!trimmed) return "";
    if (!ENV_VAR_RE.test(trimmed)) {
      throw new Error(
        `${label} must be an environment variable name (matching ^[A-Za-z_][A-Za-z0-9_]*$), never a raw API key.`
      );
    }
    return trimmed;
  }

  function renderAdzunaQueryCard(q, idx) {
    return `
      <div class="query-row-card" data-adzuna-q-idx="${idx}">
        <div class="query-row-fields">
          <label class="query-field"><span>Name</span><input type="text" class="input input-sm az-q-name" value="${escapeHtml(q.name || "")}" placeholder="us_python" /></label>
          <label class="query-field"><span>Country</span><input type="text" class="input input-sm az-q-country" value="${escapeHtml(q.country || "us")}" placeholder="us" /></label>
          <label class="query-field"><span>What</span><input type="text" class="input input-sm az-q-what" value="${escapeHtml(q.what || "")}" placeholder="python engineer" /></label>
          <label class="query-field"><span>Where</span><input type="text" class="input input-sm az-q-where" value="${escapeHtml(q.where || "")}" placeholder="remote" /></label>
          <label class="query-field"><span>Max Days Old</span><input type="number" min="1" class="input input-sm az-q-max-days" value="${escapeHtml(q.max_days_old ?? "")}" placeholder="any" /></label>
          <label class="query-field"><span>Results / Page</span><input type="number" min="1" max="50" class="input input-sm az-q-rpp" value="${escapeHtml(q.results_per_page ?? 50)}" /></label>
          <label class="query-field"><span>Max Pages</span><input type="number" min="1" class="input input-sm az-q-max-pages" value="${escapeHtml(q.max_pages ?? 1)}" /></label>
          <label class="checkbox-label query-field-check"><input type="checkbox" class="az-q-enabled" ${q.enabled !== false ? "checked" : ""} /> Enabled</label>
        </div>
        <button type="button" class="btn btn-sm btn-danger" data-adzuna-del="${idx}">Delete</button>
      </div>
    `;
  }

  function renderJsearchQueryCard(q, idx) {
    const dp = q.date_posted || "week";
    return `
      <div class="query-row-card" data-jsearch-q-idx="${idx}">
        <div class="query-row-fields">
          <label class="query-field"><span>Name</span><input type="text" class="input input-sm jsch-q-name" value="${escapeHtml(q.name || "")}" placeholder="remote_backend" /></label>
          <label class="query-field"><span>Query</span><input type="text" class="input input-sm jsch-q-query" value="${escapeHtml(q.query || "")}" placeholder="backend engineer remote" /></label>
          <label class="query-field"><span>Date Posted</span>
            <select class="input input-sm jsch-q-date-posted">
              ${JSEARCH_DATE_POSTED.map((opt) => `<option value="${opt}" ${dp === opt ? "selected" : ""}>${opt}</option>`).join("")}
            </select>
          </label>
          <label class="query-field"><span>Num Pages</span><input type="number" min="1" class="input input-sm jsch-q-num-pages" value="${escapeHtml(q.num_pages ?? 1)}" /></label>
          <label class="checkbox-label query-field-check"><input type="checkbox" class="jsch-q-remote" ${q.remote_jobs_only ? "checked" : ""} /> Remote Only</label>
          <label class="checkbox-label query-field-check"><input type="checkbox" class="jsch-q-enabled" ${q.enabled !== false ? "checked" : ""} /> Enabled</label>
        </div>
        <button type="button" class="btn btn-sm btn-danger" data-jsearch-del="${idx}">Delete</button>
      </div>
    `;
  }

  function collectFeedsPayload(panel, validateEnv) {
    const src = cachedSources || {};
    const pf = src.public_feeds || {};
    const himalayas = pf.himalayas || {};
    const remotive = pf.remotive || {};
    const jobicy = pf.jobicy || {};
    const apiAgg = src.api_aggregators || {};
    const adzuna = apiAgg.adzuna || {};
    const jsearch = apiAgg.jsearch || {};

    const rawHimalayasEnv = el("pf-himalayas-api-key-env").value;
    const rawAdzunaIdEnv = el("adzuna-app-id-env").value;
    const rawAdzunaKeyEnv = el("adzuna-app-key-env").value;
    const rawJsearchKeyEnv = el("jsearch-api-key-env").value;

    const himalayasEnv = validateEnv
      ? validateEnvName(rawHimalayasEnv, "Himalayas API Key Env Var") || "HIMALAYAS_API_KEY"
      : rawHimalayasEnv.trim();
    const adzunaAppIdEnv = validateEnv
      ? validateEnvName(rawAdzunaIdEnv, "Adzuna App ID Env Var")
      : rawAdzunaIdEnv.trim();
    const adzunaAppKeyEnv = validateEnv
      ? validateEnvName(rawAdzunaKeyEnv, "Adzuna App Key Env Var")
      : rawAdzunaKeyEnv.trim();
    const jsearchKeyEnv = validateEnv
      ? validateEnvName(rawJsearchKeyEnv, "JSearch API Key Env Var")
      : rawJsearchKeyEnv.trim();

    const existingAdzunaQueries = Array.isArray(adzuna.queries) ? adzuna.queries : [];
    const adzunaQueries = Array.from(panel.querySelectorAll("[data-adzuna-q-idx]")).map((row, idx) => {
      const base = existingAdzunaQueries[idx] || {};
      return Object.assign({}, base, {
        name: row.querySelector(".az-q-name").value.trim(),
        enabled: row.querySelector(".az-q-enabled").checked,
        country: row.querySelector(".az-q-country").value.trim().toLowerCase(),
        what: row.querySelector(".az-q-what").value.trim(),
        where: row.querySelector(".az-q-where").value.trim(),
        max_days_old: optionalPosInt(row.querySelector(".az-q-max-days").value),
        results_per_page: Number(row.querySelector(".az-q-rpp").value || 50),
        max_pages: Number(row.querySelector(".az-q-max-pages").value || 1),
      });
    });

    const existingJsearchQueries = Array.isArray(jsearch.queries) ? jsearch.queries : [];
    const jsearchQueries = Array.from(panel.querySelectorAll("[data-jsearch-q-idx]")).map((row, idx) => {
      const base = existingJsearchQueries[idx] || {};
      return Object.assign({}, base, {
        name: row.querySelector(".jsch-q-name").value.trim(),
        enabled: row.querySelector(".jsch-q-enabled").checked,
        query: row.querySelector(".jsch-q-query").value.trim(),
        date_posted: row.querySelector(".jsch-q-date-posted").value || "week",
        remote_jobs_only: row.querySelector(".jsch-q-remote").checked,
        num_pages: Number(row.querySelector(".jsch-q-num-pages").value || 1),
      });
    });

    return Object.assign({}, src, {
      public_feeds: {
        ...pf,
        enabled: el("pf-enabled").checked,
        delay_between_requests_sec: Number(el("pf-delay").value || 1.0),
        himalayas: {
          ...himalayas,
          enabled: el("pf-himalayas-enabled").checked,
          max_pages: Number(el("pf-himalayas-pages").value || 2),
          limit: Number(el("pf-himalayas-limit").value || 50),
          queries: splitCsv(el("pf-himalayas-queries").value),
          country: el("pf-himalayas-country").value.trim(),
          seniority: splitCsv(el("pf-himalayas-seniority").value),
          worldwide_only: el("pf-himalayas-worldwide").checked,
          api_key_env: himalayasEnv,
        },
        remotive: {
          ...remotive,
          enabled: el("pf-remotive-enabled").checked,
          searches: splitCsv(el("pf-remotive-searches").value),
          category: el("pf-remotive-category").value.trim(),
          limit: optionalPosInt(el("pf-remotive-limit").value),
        },
        jobicy: {
          ...jobicy,
          enabled: el("pf-jobicy-enabled").checked,
          count: Number(el("pf-jobicy-count").value || 50),
          tags: splitCsv(el("pf-jobicy-tags").value),
          geo: el("pf-jobicy-geo").value.trim(),
          industry: el("pf-jobicy-industry").value.trim(),
        },
      },
      api_aggregators: {
        ...apiAgg,
        enabled: el("agg-enabled").checked,
        delay_between_requests_sec: Number(el("agg-delay").value || 1.0),
        adzuna: {
          ...adzuna,
          enabled: el("adzuna-enabled").checked,
          app_id_env: adzunaAppIdEnv,
          app_key_env: adzunaAppKeyEnv,
          queries: adzunaQueries,
        },
        jsearch: {
          ...jsearch,
          enabled: el("jsearch-enabled").checked,
          api_key_env: jsearchKeyEnv,
          queries: jsearchQueries,
        },
      },
    });
  }

  function renderFeedsPanel(extra) {
    let panel = extra.querySelector('[data-sources-panel="feeds"]');
    if (!panel) {
      panel = document.createElement("div");
      panel.setAttribute("data-sources-panel", "feeds");
      extra.appendChild(panel);
    }

    const prevAdvDetails = panel.querySelector("#feeds-advanced-sources");
    const wasAdvancedOpen = Boolean(prevAdvDetails && prevAdvDetails.open);

    const src = cachedSources || {};
    const pf = src.public_feeds || {};
    const himalayas = pf.himalayas || {};
    const remotive = pf.remotive || {};
    const jobicy = pf.jobicy || {};
    const apiAgg = src.api_aggregators || {};
    const adzuna = apiAgg.adzuna || {};
    const jsearch = apiAgg.jsearch || {};
    const adzunaQueries = Array.isArray(adzuna.queries) ? adzuna.queries : [];
    const jsearchQueries = Array.isArray(jsearch.queries) ? jsearch.queries : [];

    const publicFeedsBody = `
      <div class="setting-stack">
        ${settingRowHtml("Enabled", `<label class="checkbox-label"><input type="checkbox" id="pf-enabled" ${pf.enabled ? "checked" : ""} /> Enable public feeds</label>`)}
        ${settingRowHtml("Delay Between Requests (sec)", `<input type="number" step="0.1" min="0" id="pf-delay" class="input input-sm" value="${escapeHtml(pf.delay_between_requests_sec ?? 1.0)}" />`)}
      </div>
      ${subcardHtml(
        "Himalayas",
        "pf-himalayas-enabled",
        Boolean(himalayas.enabled),
        `<div class="setting-stack">
          ${settingRowHtml("Max Pages", `<input type="number" min="1" id="pf-himalayas-pages" class="input input-sm" value="${escapeHtml(himalayas.max_pages ?? 2)}" />`)}
          ${settingRowHtml("Limit", `<input type="number" min="1" id="pf-himalayas-limit" class="input input-sm" value="${escapeHtml(himalayas.limit ?? 50)}" />`)}
          ${settingRowHtml("Queries (comma-sep)", `<input type="text" id="pf-himalayas-queries" class="input input-sm" value="${escapeHtml((himalayas.queries || []).join(", "))}" />`)}
          ${settingRowHtml("Country", `<input type="text" id="pf-himalayas-country" class="input input-sm" value="${escapeHtml(himalayas.country || "")}" />`)}
          ${settingRowHtml("Seniority (comma-sep)", `<input type="text" id="pf-himalayas-seniority" class="input input-sm" value="${escapeHtml((himalayas.seniority || []).join(", "))}" />`)}
          ${settingRowHtml("Worldwide Only", `<label class="checkbox-label"><input type="checkbox" id="pf-himalayas-worldwide" ${himalayas.worldwide_only ? "checked" : ""} /> Restrict to worldwide remote</label>`)}
          ${settingRowHtml("API Key Env Var", envControlHtml("pf-himalayas-api-key-env", himalayas.api_key_env || "HIMALAYAS_API_KEY", himalayas.api_key_env || "HIMALAYAS_API_KEY"))}
        </div>`
      )}
      ${subcardHtml(
        "Remotive",
        "pf-remotive-enabled",
        Boolean(remotive.enabled),
        `<div class="setting-stack">
          ${settingRowHtml("Searches (comma-sep)", `<input type="text" id="pf-remotive-searches" class="input input-sm" value="${escapeHtml((remotive.searches || []).join(", "))}" />`)}
          ${settingRowHtml("Category", `<input type="text" id="pf-remotive-category" class="input input-sm" value="${escapeHtml(remotive.category || "")}" />`)}
          ${settingRowHtml("Limit", `<input type="number" min="1" id="pf-remotive-limit" class="input input-sm" value="${escapeHtml(remotive.limit ?? 100)}" placeholder="optional" />`)}
        </div>`
      )}
      ${subcardHtml(
        "Jobicy",
        "pf-jobicy-enabled",
        Boolean(jobicy.enabled),
        `<div class="setting-stack">
          ${settingRowHtml("Count", `<input type="number" min="1" max="100" id="pf-jobicy-count" class="input input-sm" value="${escapeHtml(jobicy.count ?? 50)}" />`)}
          ${settingRowHtml("Tags (comma-sep)", `<input type="text" id="pf-jobicy-tags" class="input input-sm" value="${escapeHtml((jobicy.tags || []).join(", "))}" />`)}
          ${settingRowHtml("Geo", `<input type="text" id="pf-jobicy-geo" class="input input-sm" value="${escapeHtml(jobicy.geo || "")}" />`)}
          ${settingRowHtml("Industry", `<input type="text" id="pf-jobicy-industry" class="input input-sm" value="${escapeHtml(jobicy.industry || "")}" />`)}
        </div>`
      )}
    `;

    const apiAggBody = `
      <div class="setting-stack">
        ${settingRowHtml("Enabled", `<label class="checkbox-label"><input type="checkbox" id="agg-enabled" ${apiAgg.enabled ? "checked" : ""} /> Enable API aggregators</label>`)}
        ${settingRowHtml("Delay Between Requests (sec)", `<input type="number" step="0.1" min="0" id="agg-delay" class="input input-sm" value="${escapeHtml(apiAgg.delay_between_requests_sec ?? 1.0)}" />`)}
      </div>
      ${subcardHtml(
        "Adzuna",
        "adzuna-enabled",
        Boolean(adzuna.enabled),
        `<div class="setting-stack">
          ${settingRowHtml("App ID Env Var", envControlHtml("adzuna-app-id-env", adzuna.app_id_env || "", adzuna.app_id_env))}
          ${settingRowHtml("App Key Env Var", envControlHtml("adzuna-app-key-env", adzuna.app_key_env || "", adzuna.app_key_env))}
        </div>
        <div class="sources-queries-section">
          <h4>Queries</h4>
          <div id="adzuna-queries-list">
            ${adzunaQueries.map((q, i) => renderAdzunaQueryCard(q, i)).join("")}
          </div>
          <button type="button" id="adzuna-add-query-btn" class="btn btn-sm btn-secondary">+ Add Query</button>
        </div>`
      )}
      ${subcardHtml(
        "JSearch",
        "jsearch-enabled",
        Boolean(jsearch.enabled),
        `<div class="setting-stack">
          ${settingRowHtml("API Key Env Var", envControlHtml("jsearch-api-key-env", jsearch.api_key_env || "", jsearch.api_key_env))}
        </div>
        <div class="sources-queries-section">
          <h4>Queries</h4>
          <div id="jsearch-queries-list">
            ${jsearchQueries.map((q, i) => renderJsearchQueryCard(q, i)).join("")}
          </div>
          <button type="button" id="jsearch-add-query-btn" class="btn btn-sm btn-secondary">+ Add Query</button>
        </div>`
      )}
    `;

    panel.innerHTML = `
      ${cardHtml("Public Feeds", "Configure free public remote job feeds.", publicFeedsBody)}
      <details class="sources-advanced-details" id="feeds-advanced-sources"${wasAdvancedOpen ? " open" : ""}>
        <summary class="sources-advanced-summary">Advanced Sources</summary>
        <div class="sources-advanced-body">
          ${cardHtml("API Aggregators", "Env-var names only; raw API keys are never stored.", apiAggBody)}
        </div>
      </details>
      ${saveBarHtml("save-feeds-btn")}
    `;

    el("adzuna-add-query-btn").addEventListener("click", () => {
      const next = collectFeedsPayload(panel, false);
      next.api_aggregators.adzuna.queries.push({
        name: "",
        enabled: true,
        country: "us",
        what: "",
        where: "",
        max_days_old: null,
        results_per_page: 50,
        max_pages: 1,
      });
      cachedSources = next;
      renderFeedsPanel(extra);
    });

    panel.querySelectorAll("[data-adzuna-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-adzuna-del"));
        const next = collectFeedsPayload(panel, false);
        next.api_aggregators.adzuna.queries = next.api_aggregators.adzuna.queries.filter((_, i) => i !== idx);
        cachedSources = next;
        renderFeedsPanel(extra);
      });
    });

    el("jsearch-add-query-btn").addEventListener("click", () => {
      const next = collectFeedsPayload(panel, false);
      next.api_aggregators.jsearch.queries.push({
        name: "",
        enabled: true,
        query: "",
        date_posted: "week",
        remote_jobs_only: false,
        num_pages: 1,
      });
      cachedSources = next;
      renderFeedsPanel(extra);
    });

    panel.querySelectorAll("[data-jsearch-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-jsearch-del"));
        const next = collectFeedsPayload(panel, false);
        next.api_aggregators.jsearch.queries = next.api_aggregators.jsearch.queries.filter((_, i) => i !== idx);
        cachedSources = next;
        renderFeedsPanel(extra);
      });
    });

    el("save-feeds-btn").addEventListener("click", async () => {
      const btn = el("save-feeds-btn");
      await withBtnSpinner(btn, async () => {
        try {
          const next = collectFeedsPayload(panel, true);
          await saveSourcesPayload(next, "Feeds & APIs saved.");
        } catch (err) {
          showToast(err.message || "Failed to save Feeds & APIs", "error");
        }
      }, "Saving...");
    });
  }

  function renderJobSpyQueryCard(q, idx) {
    return `
      <div class="query-row-card" data-js-q-idx="${idx}">
        <div class="query-row-fields">
          <label class="query-field"><span>Name</span><input type="text" class="input input-sm js-q-name" value="${escapeHtml(q.name || "")}" placeholder="us_python" /></label>
          <label class="query-field"><span>Sites (comma-sep)</span><input type="text" class="input input-sm js-q-sites" value="${escapeHtml((q.sites || ["indeed", "linkedin"]).join(", "))}" placeholder="indeed, linkedin" /></label>
          <label class="query-field"><span>Search Term</span><input type="text" class="input input-sm js-q-term" value="${escapeHtml(q.search_term || "")}" placeholder="Software Engineer" /></label>
          <label class="query-field"><span>Location</span><input type="text" class="input input-sm js-q-loc" value="${escapeHtml(q.location || "")}" placeholder="Remote" /></label>
          <label class="query-field"><span>Country (Indeed)</span><input type="text" class="input input-sm js-q-country" value="${escapeHtml(q.country_indeed ?? "")}" placeholder="USA" /></label>
          <label class="query-field"><span>Results Wanted</span><input type="number" min="1" class="input input-sm js-q-results" value="${escapeHtml(q.results_wanted ?? 25)}" /></label>
          <label class="query-field"><span>Hours Old</span><input type="number" min="1" class="input input-sm js-q-hours" value="${escapeHtml(q.hours_old ?? "")}" placeholder="any" /></label>
          <label class="checkbox-label query-field-check"><input type="checkbox" class="js-q-remote" ${q.is_remote ? "checked" : ""} /> Remote Only</label>
          <label class="checkbox-label query-field-check"><input type="checkbox" class="js-q-enabled" ${q.enabled !== false ? "checked" : ""} /> Enabled</label>
        </div>
        <button type="button" class="btn btn-sm btn-danger" data-js-del="${idx}">Delete</button>
      </div>
    `;
  }

  function collectJobSpyPayload(panel) {
    const src = cachedSources || {};
    const js = src.jobspy_searches || {};
    const existingQueries = Array.isArray(js.queries) ? js.queries : [];

    const updatedQueries = Array.from(panel.querySelectorAll("[data-js-q-idx]")).map((row, idx) => {
      const base = existingQueries[idx] || {};
      const sites = splitCsv(row.querySelector(".js-q-sites").value);
      const country = row.querySelector(".js-q-country").value.trim();
      return Object.assign({}, base, {
        name: row.querySelector(".js-q-name").value.trim(),
        enabled: row.querySelector(".js-q-enabled").checked,
        sites: sites.length ? sites : ["indeed"],
        search_term: row.querySelector(".js-q-term").value.trim(),
        location: row.querySelector(".js-q-loc").value.trim(),
        country_indeed: country || null,
        is_remote: row.querySelector(".js-q-remote").checked,
        hours_old: optionalPosInt(row.querySelector(".js-q-hours").value),
        results_wanted: Number(row.querySelector(".js-q-results").value || 25),
      });
    });

    return Object.assign({}, src, {
      jobspy_searches: {
        ...js,
        enabled: el("js-enabled").checked,
        delay_between_queries_sec: js.delay_between_queries_sec ?? 5,
        proxies: Array.isArray(js.proxies) ? js.proxies : [],
        linkedin_delay_sec: js.linkedin_delay_sec ?? 5,
        linkedin_jitter_sec: js.linkedin_jitter_sec ?? 2,
        linkedin_circuit_breaker:
          js.linkedin_circuit_breaker !== undefined
            ? Boolean(js.linkedin_circuit_breaker)
            : true,
        linkedin_search_fallback:
          js.linkedin_search_fallback !== undefined
            ? Boolean(js.linkedin_search_fallback)
            : true,
        linkedin_fallback_backends: Array.isArray(js.linkedin_fallback_backends)
          ? js.linkedin_fallback_backends
          : [],
        queries: updatedQueries,
      },
    });
  }

  function renderJobSpyPanel(extra) {
    let panel = extra.querySelector('[data-sources-panel="jobspy"]');
    if (!panel) {
      panel = document.createElement("div");
      panel.setAttribute("data-sources-panel", "jobspy");
      extra.appendChild(panel);
    }

    const js = (cachedSources && cachedSources.jobspy_searches) || {};
    const queries = Array.isArray(js.queries) ? js.queries : [];

    const jobspyBody = `
      <div class="setting-stack">
        ${settingRowHtml("Enabled", `<label class="checkbox-label"><input type="checkbox" id="js-enabled" ${js.enabled ? "checked" : ""} /> Enable JobSpy searches</label>`)}
      </div>
      <div class="sources-queries-section">
        <h4>Search Queries</h4>
        <div id="js-queries-list">
          ${queries.map((q, i) => renderJobSpyQueryCard(q, i)).join("")}
        </div>
        <button type="button" id="js-add-query-btn" class="btn btn-sm btn-secondary">+ Add Query</button>
      </div>
    `;

    panel.innerHTML = `
      ${cardHtml("Job Site Search", "Configure job board search keywords, locations, and posting age.", jobspyBody)}
      ${saveBarHtml("save-jobspy-btn")}
    `;

    el("js-add-query-btn").addEventListener("click", () => {
      const next = collectJobSpyPayload(panel);
      next.jobspy_searches.queries.push({
        name: "",
        enabled: true,
        sites: ["indeed", "linkedin"],
        search_term: "",
        location: "",
        country_indeed: "USA",
        is_remote: false,
        hours_old: null,
        results_wanted: 25,
      });
      cachedSources = next;
      renderJobSpyPanel(extra);
    });

    panel.querySelectorAll("[data-js-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-js-del"));
        const next = collectJobSpyPayload(panel);
        next.jobspy_searches.queries = next.jobspy_searches.queries.filter((_, i) => i !== idx);
        cachedSources = next;
        renderJobSpyPanel(extra);
      });
    });

    el("save-jobspy-btn").addEventListener("click", async () => {
      const btn = el("save-jobspy-btn");
      await withBtnSpinner(btn, async () => {
        try {
          const next = collectJobSpyPayload(panel);
          await saveSourcesPayload(next, "JobSpy settings saved.");
        } catch (err) {
          showToast(err.message || "Failed to save JobSpy settings", "error");
        }
      }, "Saving...");
    });
  }

  function renderDiscoveryPanel(extra) {
    let panel = extra.querySelector('[data-sources-panel="discovery"]');
    if (!panel) {
      panel = document.createElement("div");
      panel.setAttribute("data-sources-panel", "discovery");
      extra.appendChild(panel);
    }

    const src = cachedSources || {};
    const bh = src.board_harvesting || {};
    const st = src.settings || {};

    const harvestingBody = `
      <div class="setting-stack">
        ${settingRowHtml("Enabled", `<label class="checkbox-label"><input type="checkbox" id="bh-enabled" ${bh.enabled ? "checked" : ""} /> Enable board discovery</label>`)}
        ${settingRowHtml("Search Keywords (one per line)", `<textarea id="bh-queries" class="input" rows="3">${escapeHtml((bh.search_queries || []).join("\n"))}</textarea>`)}
      </div>
    `;

    const generalBody = `
      <div class="setting-stack">
        ${settingRowHtml("Max Job Age (days)", `<input type="number" min="1" id="st-max-age" class="input input-sm" value="${escapeHtml(st.max_job_age_days ?? 30)}" />`)}
      </div>
    `;

    panel.innerHTML = `
      ${cardHtml("Board Discovery", "Discover new company boards from your search keywords.", harvestingBody)}
      ${cardHtml("Posting Age", "Set the maximum age of job postings to keep.", generalBody)}
      ${saveBarHtml("save-discovery-btn")}
    `;

    el("save-discovery-btn").addEventListener("click", async () => {
      const btn = el("save-discovery-btn");
      await withBtnSpinner(btn, async () => {
        try {
          const next = Object.assign({}, cachedSources || {}, {
          board_harvesting: {
            ...bh,
            enabled: el("bh-enabled").checked,
            harvest_from_db: bh.harvest_from_db !== undefined ? Boolean(bh.harvest_from_db) : true,
            harvest_from_search: bh.harvest_from_search !== undefined ? Boolean(bh.harvest_from_search) : true,
            require_prefilter_match_on_search:
              bh.require_prefilter_match_on_search !== undefined
                ? Boolean(bh.require_prefilter_match_on_search)
                : true,
            search_delay_sec: bh.search_delay_sec ?? 2,
            max_results_per_query: bh.max_results_per_query ?? 20,
            max_new_boards_per_run: bh.max_new_boards_per_run ?? 25,
            search_backends: Array.isArray(bh.search_backends) ? bh.search_backends : [],
            search_queries: el("bh-queries").value.split("\n").map((s) => s.trim()).filter(Boolean),
          },
          settings: {
            ...st,
            request_timeout_sec: st.request_timeout_sec ?? 20,
            ats_delay_sec: st.ats_delay_sec ?? 0.5,
            ats_max_workers: st.ats_max_workers ?? 4,
            workday_max_jobs: st.workday_max_jobs ?? 200,
            prune_max_consecutive_errors: st.prune_max_consecutive_errors ?? 5,
            prune_stale_days: st.prune_stale_days ?? 30,
            resolve_aggregator_redirects:
              st.resolve_aggregator_redirects !== undefined
                ? Boolean(st.resolve_aggregator_redirects)
                : true,
            max_job_age_days: Number(el("st-max-age").value || 30),
          },
        });
          await saveSourcesPayload(next, "Discovery settings saved.");
        } catch (err) {
          showToast(err.message || "Failed to save discovery settings", "error");
        }
      }, "Saving...");
    });
  }

  function extractSourcesObject(data) {
    if (!data || typeof data !== "object") return {};
    const src = data.sources && typeof data.sources === "object" ? data.sources : data;
    const cleaned = Object.assign({}, src);
    delete cleaned.allowed_ats;
    delete cleaned.env_status;
    delete cleaned.boards;
    return cleaned;
  }

  async function saveSourcesPayload(payload, successMsg) {
    const cleanPayload = extractSourcesObject(payload);
    const res = await apiFetch("/api/sources", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cleanPayload),
    });
    cachedSources = extractSourcesObject(res);
    cachedEnvStatus = res.env_status || cachedEnvStatus;
    showToast(successMsg, "success");
    await refreshAll();
  }

  async function loadSourcesData() {
    const data = await apiFetch("/api/sources");
    cachedSources = extractSourcesObject(data);
    cachedEnvStatus = data.env_status || {};
    renderBlockedBoardsSection();
    const extra = el("sources-extra-panels");
    if (extra) {
      renderFeedsPanel(extra);
      renderJobSpyPanel(extra);
      renderDiscoveryPanel(extra);
      updateSubtabVisibility();
    }
  }

  async function refreshAll() {
    const jobs = [loadSourcesData(), loadBoards()];
    if (typeof pr().loadSummary === "function") jobs.push(pr().loadSummary());
    await Promise.all(jobs);
  }

  function init() {
    if (initialized) return;
    const containers = ensureContainers();
    if (!containers) return;
    initialized = true;

    ensureAtsFilterOptions();
    renderSubtabBar(containers.bar);
    renderInlineAddBoardRow();
    updateSubtabVisibility();

    ["board-filter-ats", "board-filter-source", "board-filter-state"].forEach((id) => {
      el(id)?.addEventListener("change", renderBoardsTable);
    });
    el("board-filter-search")?.addEventListener("input", renderBoardsTable);

    window.addEventListener("pause-resume:tab", (ev) => {
      if (ev && ev.detail && ev.detail.tab === "boards") {
        loadSourcesData().catch(() => {});
      }
    });

    window.addEventListener("pause-resume:refresh", () => {
      loadSourcesData().catch(() => {});
    });

    loadSourcesData().catch(() => {});
  }

  window.PauseResumeSources = {
    loadBoards,
    renderBoardsTable,
    getBoards: () => boardsList,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
