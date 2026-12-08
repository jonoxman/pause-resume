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

  const SUBTABS = [
    { id: "boards", label: "Boards" },
    { id: "feeds", label: "Feeds & APIs" },
    { id: "jobspy", label: "JobSpy" },
    { id: "discovery", label: "Discovery" },
    { id: "runs", label: "Runs" },
  ];

  let activeSubtab = "boards";
  let cachedSources = null;
  let cachedEnvStatus = {};
  let initialized = false;

  function pr() {
    return window.PauseResume || {};
  }

  function el(id) {
    return document.getElementById(id);
  }

  function showToast(msg, kind) {
    if (typeof pr().showToast === "function") {
      pr().showToast(msg, kind || "info");
    }
  }

  async function apiFetch(url, opts) {
    if (typeof pr().apiFetch === "function") {
      return pr().apiFetch(url, opts);
    }
    const res = await fetch(url, opts);
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const body = await res.json();
        detail = body.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  function escapeHtml(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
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

  function renderSubtabBar(bar) {
    bar.innerHTML = `<div class="rb-subtabs">${SUBTABS.map(
      (st) =>
        `<button type="button" class="rb-subtab-btn${
          st.id === activeSubtab ? " active" : ""
        }" data-sources-subtab="${st.id}">${escapeHtml(st.label)}</button>`
    ).join("")}</div>`;

    const subtabsEl = bar.querySelector(".rb-subtabs");
    if (subtabsEl) {
      window.PauseResume?.bindResponsiveRow?.(subtabsEl, { mode: "priority-nav" });
    }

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
      <td class="muted">New</td>
      <td><input type="text" id="add-board-company" class="input input-sm" placeholder="Acme Corp" aria-label="Company" /></td>
      <td>
        <select id="add-board-ats" class="input input-sm" aria-label="ATS">
          ${ATS_PLATFORMS.map((a) => `<option value="${a}">${a}</option>`).join("")}
        </select>
      </td>
      <td><input type="text" id="add-board-slug" class="input input-sm" placeholder="acme" aria-label="Slug" /></td>
      <td>
        <select id="add-board-region" class="input input-sm" aria-label="Region">
          <option value="global">global</option>
          <option value="eu">eu</option>
        </select>
      </td>
      <td class="muted">manual</td>
      <td class="muted">Yes</td>
      <td class="muted">-</td>
      <td class="muted">-</td>
      <td>
        <select id="add-board-enabled" class="input input-sm" aria-label="Status">
          <option value="true" selected>Enabled</option>
          <option value="false">Disabled</option>
        </select>
      </td>
      <td><button type="button" id="add-board-submit-btn" class="btn btn-primary btn-sm">Add</button></td>
    `;
    addTbody.appendChild(tr);

    async function submitInlineBoard() {
      const companyEl = el("add-board-company");
      const atsEl = el("add-board-ats");
      const slugEl = el("add-board-slug");
      const regionEl = el("add-board-region");
      const enabledEl = el("add-board-enabled");
      const company = companyEl ? companyEl.value.trim() : "";
      const slug = slugEl ? slugEl.value.trim() : "";
      if (!company || !slug) {
        showToast("Company and Slug are required.", "error");
        return;
      }
      try {
        await apiFetch("/api/boards", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            company,
            ats: atsEl ? atsEl.value : ATS_PLATFORMS[0],
            slug,
            region: regionEl ? regionEl.value : "global",
            enabled: enabledEl ? enabledEl.value === "true" : true,
          }),
        });
        if (companyEl) companyEl.value = "";
        if (atsEl) atsEl.value = ATS_PLATFORMS[0];
        if (slugEl) slugEl.value = "";
        if (regionEl) regionEl.value = "global";
        if (enabledEl) enabledEl.value = "true";
        showToast("Board added.", "success");
        await refreshAll();
      } catch (err) {
        showToast(err.message || "Failed to add board", "error");
      }
    }

    const submitBtn = el("add-board-submit-btn");
    if (submitBtn) {
      submitBtn.addEventListener("click", submitInlineBoard);
    }
    [el("add-board-company"), el("add-board-slug")].forEach((inp) => {
      if (inp) {
        inp.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            submitInlineBoard();
          }
        });
      }
    });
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
    if (!blocked.length) {
      section.innerHTML = `<h3>Blocked Boards</h3><p class="muted">No blocked boards.</p>`;
      return;
    }

    section.innerHTML = `
      <h3>Blocked Boards (${blocked.length})</h3>
      <div class="blocked-boards-list">
        ${blocked
          .map(
            (b, idx) => `
          <div class="blocked-board-row">
            <span><strong>${escapeHtml(b.ats)}</strong> / <code>${escapeHtml(b.slug)}</code> (${escapeHtml(b.region || "global")})</span>
            <button type="button" class="btn btn-sm btn-secondary" data-unblock-idx="${idx}">Unblock</button>
          </div>`
          )
          .join("")}
      </div>
    `;

    section.querySelectorAll("[data-unblock-idx]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.getAttribute("data-unblock-idx"));
        const target = blocked[idx];
        if (!target) return;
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
  }

  function enhanceBoardRowActions() {
    const tbody = el("boards-tbody");
    if (!tbody) return;
    tbody.querySelectorAll("tr").forEach((tr) => {
      const actionCell = tr.lastElementChild;
      if (!actionCell || actionCell.querySelector("[data-sources-enhanced]")) return;
      const toggleBtn = actionCell.querySelector("[data-board-id], button");
      const boardId =
        tr.getAttribute("data-board-id") ||
        (toggleBtn && toggleBtn.getAttribute("data-board-id"));
      if (!boardId) return;

      const wrap = document.createElement("span");
      wrap.setAttribute("data-sources-enhanced", "1");
      wrap.className = "sources-row-actions";

      const blockBtn = document.createElement("button");
      blockBtn.type = "button";
      blockBtn.className = "btn btn-sm btn-warning";
      blockBtn.textContent = "Block";
      blockBtn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/boards/${encodeURIComponent(boardId)}/block`, {
            method: "POST",
          });
          showToast("Board blocked.", "success");
          await refreshAll();
        } catch (err) {
          showToast(err.message || "Failed to block board", "error");
        }
      });

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn-sm btn-danger";
      removeBtn.textContent = "Remove";
      removeBtn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/boards/${encodeURIComponent(boardId)}`, {
            method: "DELETE",
          });
          showToast("Board removed.", "success");
          await refreshAll();
        } catch (err) {
          showToast(err.message || "Failed to remove board", "error");
        }
      });

      wrap.appendChild(blockBtn);
      wrap.appendChild(removeBtn);
      actionCell.appendChild(wrap);
    });
  }

  function envBadgeHtml(envName) {
    const name = (envName || "").trim();
    if (!name) return `<span class="badge badge-muted">Not Set</span>`;
    const isSet = Boolean(cachedEnvStatus[name]);
    return isSet
      ? `<span class="badge badge-success">Env Set</span>`
      : `<span class="badge badge-warning">Not Set</span>`;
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

  function renderFeedsPanel(extra) {
    let panel = extra.querySelector('[data-sources-panel="feeds"]');
    if (!panel) {
      panel = document.createElement("div");
      panel.setAttribute("data-sources-panel", "feeds");
      extra.appendChild(panel);
    }

    const src = cachedSources || {};
    const pf = src.public_feeds || {};
    const himalayas = pf.himalayas || {};
    const remotive = pf.remotive || {};
    const jobicy = pf.jobicy || {};
    const apiAgg = src.api_aggregators || {};
    const adzuna = apiAgg.adzuna || {};
    const jsearch = apiAgg.jsearch || {};

    panel.innerHTML = `
      <div class="card">
        <h3>Public Feeds</h3>
        <div class="form-grid">
          <label class="checkbox-label"><input type="checkbox" id="pf-enabled" ${pf.enabled ? "checked" : ""} /> Enabled</label>
          <label>Delay Between Requests (sec) <input type="number" step="0.1" id="pf-delay" value="${escapeHtml(pf.delay_between_requests_sec ?? 1.0)}" /></label>
        </div>
        <div class="form-grid">
          <fieldset><legend>Himalayas</legend>
            <label class="checkbox-label"><input type="checkbox" id="pf-himalayas-enabled" ${himalayas.enabled ? "checked" : ""} /> Enabled</label>
            <label>Max Pages <input type="number" id="pf-himalayas-pages" value="${escapeHtml(himalayas.max_pages ?? 3)}" /></label>
          </fieldset>
          <fieldset><legend>Remotive</legend>
            <label class="checkbox-label"><input type="checkbox" id="pf-remotive-enabled" ${remotive.enabled ? "checked" : ""} /> Enabled</label>
            <label>Categories (comma-sep) <input type="text" id="pf-remotive-cats" value="${escapeHtml((remotive.categories || []).join(", "))}" /></label>
          </fieldset>
          <fieldset><legend>Jobicy</legend>
            <label class="checkbox-label"><input type="checkbox" id="pf-jobicy-enabled" ${jobicy.enabled ? "checked" : ""} /> Enabled</label>
            <label>Count <input type="number" id="pf-jobicy-count" value="${escapeHtml(jobicy.count ?? 50)}" /></label>
          </fieldset>
        </div>
      </div>

      <div class="card">
        <h3>API Aggregators (Env-Var Names Only)</h3>
        <div class="form-grid">
          <label class="checkbox-label"><input type="checkbox" id="agg-enabled" ${apiAgg.enabled ? "checked" : ""} /> Enabled</label>
          <label>Delay Between Requests (sec) <input type="number" step="0.1" id="agg-delay" value="${escapeHtml(apiAgg.delay_between_requests_sec ?? 1.0)}" /></label>
        </div>
        <fieldset><legend>Adzuna</legend>
          <label class="checkbox-label"><input type="checkbox" id="adzuna-enabled" ${adzuna.enabled ? "checked" : ""} /> Enabled</label>
          <label>App ID Env Var <input type="text" id="adzuna-app-id-env" value="${escapeHtml(adzuna.app_id_env || "")}" /> ${envBadgeHtml(adzuna.app_id_env)}</label>
          <label>App Key Env Var <input type="text" id="adzuna-app-key-env" value="${escapeHtml(adzuna.app_key_env || "")}" /> ${envBadgeHtml(adzuna.app_key_env)}</label>
          <label>Queries (JSON array) <textarea id="adzuna-queries" rows="3">${escapeHtml(JSON.stringify(adzuna.queries || [], null, 2))}</textarea></label>
        </fieldset>
        <fieldset><legend>JSearch</legend>
          <label class="checkbox-label"><input type="checkbox" id="jsearch-enabled" ${jsearch.enabled ? "checked" : ""} /> Enabled</label>
          <label>API Key Env Var <input type="text" id="jsearch-api-key-env" value="${escapeHtml(jsearch.api_key_env || "")}" /> ${envBadgeHtml(jsearch.api_key_env)}</label>
          <label>Queries (JSON array) <textarea id="jsearch-queries" rows="3">${escapeHtml(JSON.stringify(jsearch.queries || [], null, 2))}</textarea></label>
        </fieldset>
        <button type="button" id="save-feeds-btn" class="btn btn-primary">Save</button>
      </div>
    `;

    el("save-feeds-btn").addEventListener("click", async () => {
      try {
        const adzunaAppIdEnv = validateEnvName(el("adzuna-app-id-env").value, "Adzuna App ID Env Var");
        const adzunaAppKeyEnv = validateEnvName(el("adzuna-app-key-env").value, "Adzuna App Key Env Var");
        const jsearchKeyEnv = validateEnvName(el("jsearch-api-key-env").value, "JSearch API Key Env Var");

        const next = Object.assign({}, cachedSources || {}, {
          public_feeds: {
            ...(pf || {}),
            enabled: el("pf-enabled").checked,
            delay_between_requests_sec: Number(el("pf-delay").value || 1.0),
            himalayas: { ...(himalayas || {}), enabled: el("pf-himalayas-enabled").checked, max_pages: Number(el("pf-himalayas-pages").value || 3) },
            remotive: { ...(remotive || {}), enabled: el("pf-remotive-enabled").checked, categories: el("pf-remotive-cats").value.split(",").map((s) => s.trim()).filter(Boolean) },
            jobicy: { ...(jobicy || {}), enabled: el("pf-jobicy-enabled").checked, count: Number(el("pf-jobicy-count").value || 50) },
          },
          api_aggregators: {
            ...(apiAgg || {}),
            enabled: el("agg-enabled").checked,
            delay_between_requests_sec: Number(el("agg-delay").value || 1.0),
            adzuna: {
              ...(adzuna || {}),
              enabled: el("adzuna-enabled").checked,
              app_id_env: adzunaAppIdEnv,
              app_key_env: adzunaAppKeyEnv,
              queries: JSON.parse(el("adzuna-queries").value || "[]"),
            },
            jsearch: {
              ...(jsearch || {}),
              enabled: el("jsearch-enabled").checked,
              api_key_env: jsearchKeyEnv,
              queries: JSON.parse(el("jsearch-queries").value || "[]"),
            },
          },
        });
        await saveSourcesPayload(next, "Feeds & APIs saved.");
      } catch (err) {
        showToast(err.message || "Failed to save Feeds & APIs", "error");
      }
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

    panel.innerHTML = `
      <div class="card">
        <h3>JobSpy Searches</h3>
        <div class="form-grid">
          <label class="checkbox-label"><input type="checkbox" id="js-enabled" ${js.enabled ? "checked" : ""} /> Enabled</label>
          <label>Delay Between Queries (sec) <input type="number" step="0.5" id="js-delay" value="${escapeHtml(js.delay_between_queries_sec ?? 5)}" /></label>
          <label>Proxies (comma-sep) <input type="text" id="js-proxies" value="${escapeHtml((js.proxies || []).join(", "))}" /></label>
          <label>LinkedIn Delay (sec) <input type="number" step="0.5" id="js-li-delay" value="${escapeHtml(js.linkedin_delay_sec ?? 5)}" /></label>
          <label>LinkedIn Jitter (sec) <input type="number" step="0.5" id="js-li-jitter" value="${escapeHtml(js.linkedin_jitter_sec ?? 2)}" /></label>
          <label class="checkbox-label"><input type="checkbox" id="js-li-cb" ${js.linkedin_circuit_breaker ? "checked" : ""} /> LinkedIn Circuit Breaker</label>
          <label class="checkbox-label"><input type="checkbox" id="js-li-fb" ${js.linkedin_search_fallback ? "checked" : ""} /> LinkedIn Search Fallback</label>
          <label>Fallback Backends (comma-sep) <input type="text" id="js-li-backends" value="${escapeHtml((js.linkedin_fallback_backends || []).join(", "))}" /></label>
        </div>
        <h4>Queries</h4>
        <div id="js-queries-list">
          ${queries
            .map(
              (q, i) => `
            <div class="query-card" data-js-q-idx="${i}">
              <input type="text" class="js-q-term" value="${escapeHtml(q.search_term || "")}" placeholder="search_term" />
              <input type="text" class="js-q-loc" value="${escapeHtml(q.location || "")}" placeholder="location" />
              <button type="button" class="btn btn-sm btn-danger" data-js-del="${i}">Delete</button>
            </div>`
            )
            .join("")}
        </div>
        <button type="button" id="js-add-query-btn" class="btn btn-sm btn-secondary">+ Add Query</button>
        <button type="button" id="save-jobspy-btn" class="btn btn-primary">Save</button>
      </div>
    `;

    el("js-add-query-btn").addEventListener("click", () => {
      const nextQueries = queries.concat([{ search_term: "", location: "" }]);
      cachedSources = Object.assign({}, cachedSources || {}, {
        jobspy_searches: Object.assign({}, js, { queries: nextQueries }),
      });
      renderJobSpyPanel(extra);
    });

    panel.querySelectorAll("[data-js-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-js-del"));
        const nextQueries = queries.filter((_, i) => i !== idx);
        cachedSources = Object.assign({}, cachedSources || {}, {
          jobspy_searches: Object.assign({}, js, { queries: nextQueries }),
        });
        renderJobSpyPanel(extra);
      });
    });

    el("save-jobspy-btn").addEventListener("click", async () => {
      try {
        const updatedQueries = Array.from(panel.querySelectorAll("[data-js-q-idx]")).map((row, idx) => {
          const base = queries[idx] || {};
          return Object.assign({}, base, {
            search_term: row.querySelector(".js-q-term").value.trim(),
            location: row.querySelector(".js-q-loc").value.trim(),
          });
        });

        const next = Object.assign({}, cachedSources || {}, {
          jobspy_searches: {
            ...js,
            enabled: el("js-enabled").checked,
            delay_between_queries_sec: Number(el("js-delay").value || 5),
            proxies: el("js-proxies").value.split(",").map((s) => s.trim()).filter(Boolean),
            linkedin_delay_sec: Number(el("js-li-delay").value || 5),
            linkedin_jitter_sec: Number(el("js-li-jitter").value || 2),
            linkedin_circuit_breaker: el("js-li-cb").checked,
            linkedin_search_fallback: el("js-li-fb").checked,
            linkedin_fallback_backends: el("js-li-backends").value.split(",").map((s) => s.trim()).filter(Boolean),
            queries: updatedQueries,
          },
        });
        await saveSourcesPayload(next, "JobSpy settings saved.");
      } catch (err) {
        showToast(err.message || "Failed to save JobSpy settings", "error");
      }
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

    panel.innerHTML = `
      <div class="card">
        <h3>Board Harvesting</h3>
        <div class="form-grid">
          <label class="checkbox-label"><input type="checkbox" id="bh-enabled" ${bh.enabled ? "checked" : ""} /> Enabled</label>
          <label class="checkbox-label"><input type="checkbox" id="bh-from-db" ${bh.harvest_from_db ? "checked" : ""} /> Harvest from DB</label>
          <label class="checkbox-label"><input type="checkbox" id="bh-from-search" ${bh.harvest_from_search ? "checked" : ""} /> Harvest from Search</label>
          <label class="checkbox-label"><input type="checkbox" id="bh-prefilter" ${bh.require_prefilter_match_on_search ? "checked" : ""} /> Require Prefilter Match on Search</label>
          <label>Search Delay (sec) <input type="number" step="0.5" id="bh-delay" value="${escapeHtml(bh.search_delay_sec ?? 2)}" /></label>
          <label>Max Results / Query <input type="number" id="bh-max-res" value="${escapeHtml(bh.max_results_per_query ?? 20)}" /></label>
          <label>Max New Boards / Run <input type="number" id="bh-max-new" value="${escapeHtml(bh.max_new_boards_per_run ?? 25)}" /></label>
          <label>Search Backends (comma-sep) <input type="text" id="bh-backends" value="${escapeHtml((bh.search_backends || []).join(", "))}" /></label>
          <label>Search Queries (newline-sep) <textarea id="bh-queries" rows="3">${escapeHtml((bh.search_queries || []).join("\n"))}</textarea></label>
        </div>
      </div>

      <div class="card">
        <h3>General Source Settings</h3>
        <div class="form-grid">
          <label>Request Timeout (sec) <input type="number" id="st-timeout" value="${escapeHtml(st.request_timeout_sec ?? 20)}" /></label>
          <label>ATS Delay (sec) <input type="number" step="0.1" id="st-ats-delay" value="${escapeHtml(st.ats_delay_sec ?? 0.5)}" /></label>
          <label>ATS Max Workers <input type="number" id="st-ats-workers" value="${escapeHtml(st.ats_max_workers ?? 4)}" /></label>
          <label>Workday Max Jobs <input type="number" id="st-wd-max" value="${escapeHtml(st.workday_max_jobs ?? 200)}" /></label>
          <label>Prune Max Consecutive Errors <input type="number" id="st-prune-err" value="${escapeHtml(st.prune_max_consecutive_errors ?? 5)}" /></label>
          <label>Prune Stale Days <input type="number" id="st-prune-days" value="${escapeHtml(st.prune_stale_days ?? 30)}" /></label>
          <label class="checkbox-label"><input type="checkbox" id="st-resolve-redir" ${st.resolve_aggregator_redirects ? "checked" : ""} /> Resolve Aggregator Redirects</label>
          <label>Max Job Age (days) <input type="number" id="st-max-age" value="${escapeHtml(st.max_job_age_days ?? 30)}" /></label>
        </div>
        <button type="button" id="save-discovery-btn" class="btn btn-primary">Save</button>
      </div>
    `;

    el("save-discovery-btn").addEventListener("click", async () => {
      try {
        const next = Object.assign({}, cachedSources || {}, {
          board_harvesting: {
            ...bh,
            enabled: el("bh-enabled").checked,
            harvest_from_db: el("bh-from-db").checked,
            harvest_from_search: el("bh-from-search").checked,
            require_prefilter_match_on_search: el("bh-prefilter").checked,
            search_delay_sec: Number(el("bh-delay").value || 2),
            max_results_per_query: Number(el("bh-max-res").value || 20),
            max_new_boards_per_run: Number(el("bh-max-new").value || 25),
            search_backends: el("bh-backends").value.split(",").map((s) => s.trim()).filter(Boolean),
            search_queries: el("bh-queries").value.split("\n").map((s) => s.trim()).filter(Boolean),
          },
          settings: {
            ...st,
            request_timeout_sec: Number(el("st-timeout").value || 20),
            ats_delay_sec: Number(el("st-ats-delay").value || 0.5),
            ats_max_workers: Number(el("st-ats-workers").value || 4),
            workday_max_jobs: Number(el("st-wd-max").value || 200),
            prune_max_consecutive_errors: Number(el("st-prune-err").value || 5),
            prune_stale_days: Number(el("st-prune-days").value || 30),
            resolve_aggregator_redirects: el("st-resolve-redir").checked,
            max_job_age_days: Number(el("st-max-age").value || 30),
          },
        });
        await saveSourcesPayload(next, "Discovery settings saved.");
      } catch (err) {
        showToast(err.message || "Failed to save discovery settings", "error");
      }
    });
  }

  async function saveSourcesPayload(payload, successMsg) {
    const res = await apiFetch("/api/sources", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sources: payload }),
    });
    cachedSources = res.sources || payload;
    cachedEnvStatus = res.env_status || cachedEnvStatus;
    showToast(successMsg, "success");
    await refreshAll();
  }

  async function loadSourcesData() {
    const data = await apiFetch("/api/sources");
    cachedSources = data.sources || {};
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
    const jobs = [loadSourcesData()];
    if (typeof pr().loadBoards === "function") jobs.push(pr().loadBoards());
    if (typeof pr().loadSummary === "function") jobs.push(pr().loadSummary());
    await Promise.all(jobs);
    enhanceBoardRowActions();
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

    const tbody = el("boards-tbody");
    if (tbody && typeof MutationObserver !== "undefined") {
      const obs = new MutationObserver(() => enhanceBoardRowActions());
      obs.observe(tbody, { childList: true });
    }

    window.addEventListener("pause-resume:tab", (ev) => {
      if (ev && ev.detail && ev.detail.tab === "boards") {
        loadSourcesData().catch(() => {});
        enhanceBoardRowActions();
      }
    });

    window.addEventListener("pause-resume:refresh", () => {
      loadSourcesData().catch(() => {});
      enhanceBoardRowActions();
    });

    loadSourcesData().catch(() => {});
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
