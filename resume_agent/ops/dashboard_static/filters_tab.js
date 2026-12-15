(function () {
  "use strict";

  const C = window.PauseResumeCommon || {};
  const PR = window.PauseResume || {};

  function getApiFetch() {
    return C.apiFetch || PR.apiFetch;
  }

  const showToast = C.showToast || function (msg, type) {
    if (typeof PR.showToast === "function") PR.showToast(msg, type);
  };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "className") node.className = v;
        else if (k === "textContent") node.textContent = v;
        else if (k === "value") node.value = v === undefined || v === null ? "" : String(v);
        else if (k === "checked") node.checked = Boolean(v);
        else if (k === "selected") node.selected = Boolean(v);
        else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (v !== undefined && v !== null && v !== false) {
          node.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return node;
  }

  const state = {
    loaded: false,
    loading: false,
    saving: false,
    aiPopulating: false,
    activeProfile: "",
    selectedProfile: "",
    profiles: {},
    defaultResumeSkills: [],
  };

  function createAiSparkleIcon() {
    const wrap = document.createElement("span");
    wrap.innerHTML =
      '<svg class="qa-ai-icon ai-sparkle-icon" width="12" height="12" viewBox="0 0 24 24" fill="currentColor" role="img" aria-label="Uses AI" title="Uses AI"><title>Uses AI</title><path d="M12 2L14.4 8.6L21 11L14.4 13.4L12 20L9.6 13.4L3 11L9.6 8.6L12 2ZM19 15L20.1 17.9L23 19L20.1 20.1L19 23L17.9 20.1L15 19L17.9 17.9L19 15Z"/></svg>';
    return wrap.firstElementChild;
  }

  function getContainer() {
    return document.getElementById("tab-filters");
  }

  function clonePreset(preset) {
    return JSON.parse(JSON.stringify(preset || {}));
  }

  function ensurePresetShape(p) {
    const src = p && typeof p === "object" ? p : {};
    return {
      target_role_summary: typeof src.target_role_summary === "string" ? src.target_role_summary : "",
      title_include: Array.isArray(src.title_include) ? [...src.title_include] : [],
      title_exclude: Array.isArray(src.title_exclude) ? [...src.title_exclude] : [],
      keywords_any: Array.isArray(src.keywords_any) ? [...src.keywords_any] : [],
      min_keyword_matches: Number.isFinite(Number(src.min_keyword_matches)) ? Number(src.min_keyword_matches) : 1,
      keywords_exclude: Array.isArray(src.keywords_exclude) ? [...src.keywords_exclude] : [],
      allowed_locations: Array.isArray(src.allowed_locations) ? [...src.allowed_locations] : [],
      disallowed_locations: Array.isArray(src.disallowed_locations) ? [...src.disallowed_locations] : [],
      preferred_companies: Array.isArray(src.preferred_companies) ? [...src.preferred_companies] : [],
      blocked_companies: Array.isArray(src.blocked_companies) ? [...src.blocked_companies] : [],
      max_years_experience:
        src.max_years_experience === null || src.max_years_experience === undefined || src.max_years_experience === ""
          ? null
          : Number(src.max_years_experience),
      enforce_degree_match: Boolean(src.enforce_degree_match),
      min_resume_match_score:
        src.min_resume_match_score === null || src.min_resume_match_score === undefined || src.min_resume_match_score === ""
          ? null
          : (Number(src.min_resume_match_score) > 0 && Number(src.min_resume_match_score) < 1
              ? Math.max(1, Math.min(10, Math.round(Number(src.min_resume_match_score) * 10)))
              : Math.max(1, Math.min(10, Math.round(Number(src.min_resume_match_score))))),
      min_llm_fit_score: Number.isFinite(Number(src.min_llm_fit_score)) ? Number(src.min_llm_fit_score) : 6,
      custom_llm_notes: typeof src.custom_llm_notes === "string" ? src.custom_llm_notes : "",
    };
  }

  function getCurrentPreset() {
    if (!state.selectedProfile || !state.profiles[state.selectedProfile]) {
      const names = Object.keys(state.profiles);
      state.selectedProfile = names[0] || "";
    }
    return state.profiles[state.selectedProfile] || null;
  }

  function renderChipEditor(label, fieldKey, preset, placeholder, extraHeader) {
    const items = Array.isArray(preset[fieldKey]) ? preset[fieldKey] : [];
    const input = el("input", {
      type: "text",
      className: "input",
      placeholder: placeholder || `Add ${label.toLowerCase()}...`,
    });

    function addValue() {
      const raw = input.value.trim();
      if (!raw) return;
      if (!items.includes(raw)) {
        items.push(raw);
        preset[fieldKey] = items;
      }
      input.value = "";
      render();
    }

    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addValue();
      }
    });

    const chips = el(
      "div",
      { className: "chip-list", style: "display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;" },
      ...items.map((item, idx) =>
        el(
          "span",
          {
            className: "badge",
            style: "display:inline-flex;align-items:center;gap:6px;padding:4px 8px;",
          },
          el("span", { textContent: item }),
          el("button", {
            type: "button",
            className: "btn-icon",
            title: `Remove ${item}`,
            textContent: "×",
            style: "border:none;background:transparent;cursor:pointer;font-weight:bold;padding:0 2px;",
            onClick: () => {
              items.splice(idx, 1);
              preset[fieldKey] = items;
              render();
            },
          })
        )
      )
    );

    return el(
      "div",
      { className: "filter-group", style: "margin-bottom:12px;" },
      el(
        "div",
        { style: "display:flex;align-items:center;justify-content:space-between;gap:8px;" },
        el("label", { textContent: label }),
        extraHeader || null
      ),
      el(
        "div",
        { style: "display:flex;gap:6px;" },
        input,
        el("button", {
          type: "button",
          className: "btn btn-secondary",
          textContent: "+ Add",
          onClick: addValue,
        })
      ),
      items.length > 0 ? chips : el("div", { className: "muted", style: "font-size:12px;margin-top:4px;", textContent: "None configured." })
    );
  }

  function renderDefaultSkillsPreview() {
    const skills = Array.isArray(state.defaultResumeSkills) ? state.defaultResumeSkills : [];
    return el(
      "div",
      {
        className: "card",
        style: "padding:10px 12px;margin-top:6px;background:var(--bg-subtle, rgba(128,128,128,0.08));",
      },
      el(
        "div",
        { style: "display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap;" },
        el("span", { className: "badge badge-info", textContent: "Using default_resume_skills from skills.yaml" }),
        el("span", {
          className: "muted",
          style: "font-size:12px;",
          textContent: "Resume skills are used automatically unless custom keywords are added above.",
        })
      ),
      skills.length > 0
        ? el(
            "div",
            { style: "display:flex;flex-wrap:wrap;gap:6px;" },
            ...skills.map((s) => el("span", { className: "badge", textContent: s }))
          )
        : el("div", { className: "muted", style: "font-size:12px;", textContent: "No default_resume_skills found in skills.yaml." })
    );
  }

  function handleNewPreset() {
    const name = window.prompt("Enter a new preset name (letters, numbers, '-' or '_'):", "");
    if (name === null) return;
    const trimmed = name.trim();
    if (!trimmed) {
      showToast("Preset name cannot be empty.", "error");
      return;
    }
    if (!/^[a-zA-Z0-9_-]+$/.test(trimmed)) {
      showToast("Preset name may only contain letters, numbers, hyphens, and underscores.", "error");
      return;
    }
    if (state.profiles[trimmed]) {
      showToast(`Preset "${trimmed}" already exists.`, "error");
      return;
    }
    const base = getCurrentPreset();
    state.profiles[trimmed] = ensurePresetShape(clonePreset(base));
    state.selectedProfile = trimmed;
    render();
  }

  function handleDeletePreset() {
    const names = Object.keys(state.profiles);
    if (names.length <= 1) return;
    const target = state.selectedProfile;
    delete state.profiles[target];
    const remaining = Object.keys(state.profiles);
    state.selectedProfile = remaining[0] || "";
    if (state.activeProfile === target) {
      state.activeProfile = state.selectedProfile;
    }
    render();
  }

  async function handleSave(activateSelected) {
    if (state.saving) return;
    state.saving = true;
    if (activateSelected && state.selectedProfile) {
      state.activeProfile = state.selectedProfile;
    }
    render();

    try {
      const apiFetch = getApiFetch();
      const payload = {
        active_profile: state.activeProfile,
        profiles: state.profiles,
      };
      const data = await apiFetch("/api/filters", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      applyLoadedData(data);
      showToast(
        "Filters saved. Click Keyword Filter in the header whenever you want to re-check existing jobs.",
        "success"
      );
      if (typeof PR.loadFiltersMeta === "function") {
        Promise.resolve(PR.loadFiltersMeta()).catch(() => {});
      }
    } catch (err) {
      const msg = err && err.message ? err.message : "Failed to save filters.";
      showToast(msg, "error");
    } finally {
      state.saving = false;
      render();
    }
  }

  async function handleAiPopulate() {
    const preset = getCurrentPreset();
    if (!preset || state.aiPopulating || state.saving) return;
    state.aiPopulating = true;
    render();

    try {
      const apiFetch = getApiFetch();
      const resp = await apiFetch("/api/filters/ai-populate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_role_summary: preset.target_role_summary || "",
          preset_name: state.selectedProfile || "",
          current_filters: preset,
        }),
      });
      const suggested = resp && resp.filters ? resp.filters : resp;
      if (suggested && typeof suggested === "object") {
        const preservedSummary = String(preset.target_role_summary || "");
        state.profiles[state.selectedProfile] = ensurePresetShape({
          ...preset,
          ...suggested,
          target_role_summary: preservedSummary.trim()
            ? preservedSummary
            : (suggested.target_role_summary || ""),
        });
      }
      showToast("AI populated filter fields. Review all fields before saving.", "success");
    } catch (err) {
      const msg = err && err.message ? err.message : "Failed to auto-populate filters with AI.";
      showToast(msg, "error");
    } finally {
      state.aiPopulating = false;
      render();
    }
  }

  function applyLoadedData(data) {
    const profiles = {};
    const rawProfiles = (data && data.profiles) || {};
    for (const [k, v] of Object.entries(rawProfiles)) {
      profiles[k] = ensurePresetShape(v);
    }
    state.profiles = profiles;
    state.activeProfile = (data && data.active_profile) || Object.keys(profiles)[0] || "";
    if (!state.selectedProfile || !profiles[state.selectedProfile]) {
      state.selectedProfile = state.activeProfile;
    }
    state.defaultResumeSkills = Array.isArray(data && data.default_resume_skills) ? data.default_resume_skills : [];
    state.loaded = true;
  }

  async function loadFilters(force) {
    if (state.loading || (state.loaded && !force)) return;
    state.loading = true;
    render();
    try {
      const apiFetch = getApiFetch();
      const data = await apiFetch("/api/filters");
      applyLoadedData(data);
    } catch (err) {
      showToast(err && err.message ? err.message : "Failed to load filters.", "error");
    } finally {
      state.loading = false;
      render();
    }
  }

  function render() {
    const container = getContainer();
    if (!container) return;

    container.innerHTML = "";

    const presetNames = Object.keys(state.profiles);
    const preset = getCurrentPreset();
    const isActive = state.selectedProfile && state.selectedProfile === state.activeProfile;

    const presetSelect = el(
      "select",
      {
        className: "input",
        "aria-label": "Select Preset",
        onChange: (e) => {
          state.selectedProfile = e.target.value;
          render();
        },
      },
      ...presetNames.map((name) =>
        el("option", {
          value: name,
          selected: name === state.selectedProfile,
          textContent: name === state.activeProfile ? `${name} (Active)` : name,
        })
      )
    );

    const toolbarActionsEl = el(
      "div",
      { style: "display:flex;flex-wrap:wrap;align-items:center;gap:8px;" },
      el("label", { textContent: "Preset:", style: "font-weight:600;" }),
      presetSelect,
      isActive
        ? el("span", { className: "badge badge-success", textContent: "Active" })
        : el("span", { className: "badge badge-warning", textContent: "Inactive" }),
      el("button", {
        type: "button",
        className: "btn btn-secondary",
        textContent: "+ New",
        onClick: handleNewPreset,
      }),
      el("button", {
        type: "button",
        className: "btn btn-secondary",
        textContent: "Delete",
        disabled: presetNames.length <= 1,
        onClick: handleDeletePreset,
      })
    );

    const toolbar = el(
      "div",
      { className: "rb-sticky-header" },
      el(
        "div",
        { className: "rb-toolbar", style: "display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;" },
        toolbarActionsEl,
        el(
          "div",
          { style: "display:flex;align-items:center;gap:10px;" },
          el("button", {
            type: "button",
            className: "btn btn-primary",
            textContent: state.saving ? "Saving..." : (isActive ? "Save" : "Save & Use These Filters"),
            disabled: state.saving || state.aiPopulating || !preset,
            onClick: () => handleSave(!isActive),
          })
        )
      )
    );
    const saveBtnEl = toolbar.querySelector(".btn-primary");
    if (saveBtnEl && state.saving && typeof PR.setButtonLoading === "function") {
      PR.setButtonLoading(saveBtnEl, true, "Saving...");
    }

    if (state.loading && !state.loaded) {
      container.appendChild(
        el("div", { className: "card" }, toolbar, el("div", { className: "rb-panel-body muted", textContent: "Loading filters..." }))
      );
      return;
    }

    if (!preset) {
      container.appendChild(
        el("div", { className: "card" }, toolbar, el("div", { className: "rb-panel-body muted", textContent: "No filter presets found." }))
      );
      return;
    }

    const aiPopulateBtn = el(
      "button",
      {
        type: "button",
        id: "filters-ai-populate-btn",
        className: "btn btn-secondary ai-populate-btn",
        disabled: state.aiPopulating || state.saving,
        onClick: handleAiPopulate,
      },
      createAiSparkleIcon(),
      "Auto-Populate Filters with AI"
    );
    if (state.aiPopulating && typeof PR.setButtonLoading === "function") {
      PR.setButtonLoading(aiPopulateBtn, true, "Populating...");
    }

    const body = el(
      "div",
      { className: "rb-panel-body" },

      el(
        "div",
        { className: "rb-subsection" },
        el("h3", { textContent: "Role & Titles" }),
        el(
          "div",
          { className: "filter-group", style: "margin-bottom:12px;" },
          el("label", { textContent: "Target Role Summary" }),
          el("textarea", {
            className: "input",
            rows: 2,
            value: preset.target_role_summary,
            placeholder: "e.g., Backend / Distributed Systems Engineer...",
            onInput: (e) => {
              preset.target_role_summary = e.target.value;
            },
          }),
          el(
            "div",
            { className: "ai-populate-row", id: "filters-ai-populate-row" },
            aiPopulateBtn,
            el("span", {
              id: "filters-ai-populate-disclaimer",
              className: "muted ai-populate-disclaimer",
              textContent: "Please review AI-populated fields before saving; AI can make mistakes.",
            })
          )
        ),
        renderChipEditor("Title Include", "title_include", preset, "e.g., Software Engineer"),
        renderChipEditor("Title Exclude", "title_exclude", preset, "e.g., Intern, Staff")
      ),

      el(
        "div",
        { className: "rb-subsection" },
        el("h3", { textContent: "Keywords & Skills" }),
        renderChipEditor("Keywords Any", "keywords_any", preset, "e.g., Python, Go, Kubernetes"),
        preset.keywords_any.length === 0 ? renderDefaultSkillsPreview() : null,
        el(
          "div",
          { className: "filter-group", style: "margin-top:10px;margin-bottom:12px;max-width:240px;" },
          el("label", { textContent: "Min Keyword Matches" }),
          el("input", {
            type: "number",
            className: "input",
            min: 0,
            step: 1,
            value: preset.min_keyword_matches,
            onInput: (e) => {
              const v = parseInt(e.target.value, 10);
              preset.min_keyword_matches = Number.isNaN(v) ? 0 : v;
            },
          })
        ),
        renderChipEditor("Keywords Exclude", "keywords_exclude", preset, "e.g., PHP, WordPress")
      ),

      el(
        "div",
        { className: "rb-subsection" },
        el("h3", { textContent: "Locations & Companies" }),
        renderChipEditor("Allowed Locations", "allowed_locations", preset, "e.g., Remote, San Francisco"),
        renderChipEditor("Disallowed Locations", "disallowed_locations", preset, "e.g., On-site only"),
        renderChipEditor("Preferred Companies", "preferred_companies", preset, "e.g., Acme Corp"),
        renderChipEditor("Blocked Companies", "blocked_companies", preset, "e.g., Example Staffing")
      ),

      el(
        "div",
        { className: "rb-subsection" },
        el("h3", { textContent: "Thresholds & AI Notes" }),
        el(
          "div",
          { className: "rb-limits-grid" },
          el(
            "div",
            { className: "filter-group" },
            el("label", { textContent: "Max Years Experience (blank = no limit)" }),
            el("input", {
              type: "number",
              className: "input",
              min: 0,
              step: 1,
              placeholder: "No limit",
              value: preset.max_years_experience === null ? "" : String(preset.max_years_experience),
              onInput: (e) => {
                const raw = e.target.value.trim();
                preset.max_years_experience = raw === "" ? null : parseInt(raw, 10);
              },
            })
          ),
          el(
            "div",
            { className: "filter-group" },
            el("label", { textContent: "Min Resume Match Score (1 - 10, blank = null)" }),
            el("input", {
              type: "number",
              className: "input",
              min: 1,
              max: 10,
              step: 1,
              placeholder: "No minimum",
              value: preset.min_resume_match_score === null ? "" : String(preset.min_resume_match_score),
              onInput: (e) => {
                const raw = e.target.value.trim();
                if (raw === "") {
                  preset.min_resume_match_score = null;
                } else {
                  const v = parseInt(raw, 10);
                  preset.min_resume_match_score = Number.isNaN(v) ? null : v;
                }
              },
            })
          ),
          el(
            "div",
            { className: "filter-group" },
            el("label", { textContent: "Min AI Fit Score (1 - 10)" }),
            el("input", {
              type: "number",
              className: "input",
              min: 1,
              max: 10,
              step: 1,
              value: preset.min_llm_fit_score,
              onInput: (e) => {
                const v = parseInt(e.target.value, 10);
                preset.min_llm_fit_score = Number.isNaN(v) ? 1 : v;
              },
            })
          ),
          el(
            "div",
            { className: "filter-group", style: "display:flex;align-items:center;gap:8px;padding-top:20px;" },
            el("input", {
              type: "checkbox",
              id: "filters-enforce-degree-match",
              checked: Boolean(preset.enforce_degree_match),
              onChange: (e) => {
                preset.enforce_degree_match = Boolean(e.target.checked);
              },
            }),
            el("label", { for: "filters-enforce-degree-match", textContent: "Enforce Degree Match" })
          )
        ),
        el(
          "div",
          { className: "filter-group", style: "margin-top:12px;" },
          el("label", { textContent: "Custom AI Notes" }),
          el("textarea", {
            className: "input",
            rows: 3,
            value: preset.custom_llm_notes,
            placeholder: "Additional guidance for AI fit evaluation...",
            onInput: (e) => {
              preset.custom_llm_notes = e.target.value;
            },
          })
        )
      )
    );

    const inactiveBanner = !isActive
      ? el(
          "div",
          {
            className: "rb-inactive-banner",
            role: "status",
            style: "display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:12px 16px;margin:12px 16px 0;border-radius:8px;border:1px solid var(--warning, #d97706);background:var(--warning-bg, rgba(217, 119, 6, 0.12));",
          },
          el(
            "div",
            { style: "display:flex;flex-direction:column;gap:2px;" },
            el("strong", { textContent: "Viewing Inactive Filter Set" }),
            el("span", {
              className: "muted",
              style: "font-size:13px;",
              textContent: `"${state.selectedProfile}" is not currently active (active: "${state.activeProfile}"). Save and activate it to apply these filters.`,
            })
          )
        )
      : null;

    container.appendChild(el("div", { className: "card" }, toolbar, inactiveBanner, body));
    window.PauseResume?.bindResponsiveRow?.(toolbarActionsEl, { mode: "priority-nav" });
  }

  window.addEventListener("pause-resume:tab", (e) => {
    if (e && e.detail && e.detail.tab === "filters") {
      loadFilters(false);
    }
  });

  window.addEventListener("pause-resume:refresh", () => {
    const container = getContainer();
    if (container && container.classList.contains("active")) {
      loadFilters(true);
    }
  });

  window.addEventListener("pr:settings-saved", () => {
    loadFilters(true);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      const container = getContainer();
      if (container && container.classList.contains("active")) {
        loadFilters(false);
      }
    });
  } else {
    const container = getContainer();
    if (container && container.classList.contains("active")) {
      loadFilters(false);
    }
  }
})();
