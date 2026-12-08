(function () {
  "use strict";

  const SUBTABS = [
    { id: "operations", label: "Operations" },
    { id: "ai-pipeline", label: "AI & Pipeline" },
    { id: "browser-assist", label: "Browser" },
    { id: "detection-phrases", label: "Detection" },
    { id: "system-scheduler", label: "System" },
  ];

  const state = {
    activeSubtab: "operations",
    loaded: false,
    loading: false,
    saving: false,
    settings: null,
    lockedSafety: null,
    notices: {
      dashboard: "Host/port changes take effect on next dashboard restart.",
      scheduler: "Run setup_scheduler.bat --install after changing scheduler settings.",
    },
    banner: null, // { type: "success" | "error", text: string }
  };

  function pr() {
    return window.PauseResume || {};
  }

  function apiFetch(path, options) {
    if (typeof pr().apiFetch === "function") {
      return pr().apiFetch(path, options);
    }
    return fetch(path, options).then(async (resp) => {
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      return data;
    });
  }

  function showToast(msg, type) {
    if (typeof pr().showToast === "function") {
      pr().showToast(msg, type);
    }
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj || {}));
  }

  function ensureContainers() {
    const tabOps = document.getElementById("tab-ops");
    if (!tabOps) return null;

    let subtabsBar = document.getElementById("settings-subtabs-bar");
    if (!subtabsBar) {
      subtabsBar = document.createElement("div");
      subtabsBar.id = "settings-subtabs-bar";
      subtabsBar.className = "settings-subtabs-bar";
      tabOps.insertBefore(subtabsBar, tabOps.firstChild);
    }

    const opsPanel = document.getElementById("settings-panel-operations");
    let configPanels = document.getElementById("settings-config-panels");
    if (!configPanels) {
      configPanels = document.createElement("div");
      configPanels.id = "settings-config-panels";
      configPanels.className = "settings-config-panels";
      tabOps.appendChild(configPanels);
    }

    return { tabOps, subtabsBar, opsPanel, configPanels };
  }

  function renderSubtabsBar(subtabsBar) {
    subtabsBar.innerHTML = "";
    const row = document.createElement("div");
    row.className = "rb-subtabs";
    SUBTABS.forEach((tab) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "rb-subtab-btn" + (state.activeSubtab === tab.id ? " active" : "");
      btn.dataset.subtab = tab.id;
      btn.textContent = tab.label;
      btn.addEventListener("click", () => {
        state.activeSubtab = tab.id;
        if (tab.id !== "operations" && !state.loaded && !state.loading) {
          loadSettings();
        } else {
          render();
        }
      });
      row.appendChild(btn);
    });
    subtabsBar.appendChild(row);
    window.PauseResume?.bindResponsiveRow?.(row, { mode: "priority-nav" });
  }

  function createFieldGroup(title, description) {
    const section = document.createElement("section");
    section.className = "settings-card";
    const h3 = document.createElement("h3");
    h3.textContent = title;
    section.appendChild(h3);
    if (description) {
      const p = document.createElement("p");
      p.className = "settings-card-desc";
      p.textContent = description;
      section.appendChild(p);
    }
    const grid = document.createElement("div");
    grid.className = "settings-grid";
    section.appendChild(grid);
    return { section, grid };
  }

  function addTextField(grid, label, value, onChange, opts = {}) {
    const wrap = document.createElement("label");
    wrap.className = "settings-field";
    const span = document.createElement("span");
    span.className = "settings-field-label";
    span.textContent = label;
    wrap.appendChild(span);

    const input = document.createElement("input");
    input.type = opts.type || "text";
    input.value = value === null || value === undefined ? "" : String(value);
    if (opts.placeholder) input.placeholder = opts.placeholder;
    if (opts.min !== undefined) input.min = String(opts.min);
    if (opts.max !== undefined) input.max = String(opts.max);
    if (opts.step !== undefined) input.step = String(opts.step);
    if (opts.disabled) input.disabled = true;
    input.addEventListener("input", () => onChange(input.value));
    wrap.appendChild(input);

    if (opts.hint) {
      const hint = document.createElement("small");
      hint.className = "settings-field-hint";
      hint.textContent = opts.hint;
      wrap.appendChild(hint);
    }
    grid.appendChild(wrap);
  }

  function addCheckboxField(grid, label, checked, onChange, opts = {}) {
    const wrap = document.createElement("label");
    wrap.className = "settings-field settings-field-checkbox";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = Boolean(checked);
    if (opts.disabled) input.disabled = true;
    input.addEventListener("change", () => onChange(input.checked));
    wrap.appendChild(input);

    const span = document.createElement("span");
    span.className = "settings-field-label";
    span.textContent = label;
    wrap.appendChild(span);

    if (opts.hint) {
      const hint = document.createElement("small");
      hint.className = "settings-field-hint";
      hint.textContent = opts.hint;
      wrap.appendChild(hint);
    }
    grid.appendChild(wrap);
  }

  function addSelectField(grid, label, value, options, onChange, opts = {}) {
    const wrap = document.createElement("label");
    wrap.className = "settings-field";
    const span = document.createElement("span");
    span.className = "settings-field-label";
    span.textContent = label;
    wrap.appendChild(span);

    const select = document.createElement("select");
    options.forEach((optVal) => {
      const opt = document.createElement("option");
      opt.value = String(optVal);
      opt.textContent = String(optVal);
      if (String(value) === String(optVal)) opt.selected = true;
      select.appendChild(opt);
    });
    select.addEventListener("change", () => onChange(select.value));
    wrap.appendChild(select);

    if (opts.hint) {
      const hint = document.createElement("small");
      hint.className = "settings-field-hint";
      hint.textContent = opts.hint;
      wrap.appendChild(hint);
    }
    grid.appendChild(wrap);
  }

  function addLockedIndicator(grid, label, valueText) {
    const box = document.createElement("div");
    box.className = "settings-locked-item";
    const title = document.createElement("span");
    title.className = "settings-locked-label";
    title.textContent = label;
    const badge = document.createElement("span");
    badge.className = "settings-locked-badge";
    badge.textContent = valueText;
    box.appendChild(title);
    box.appendChild(badge);
    grid.appendChild(box);
  }

  function addInlineNotice(container, text) {
    const notice = document.createElement("div");
    notice.className = "settings-inline-notice";
    notice.textContent = text;
    container.appendChild(notice);
  }

  function parseNullableString(val) {
    const trimmed = String(val || "").trim();
    return trimmed === "" ? null : trimmed;
  }

  function parseIntOr(val, fallback) {
    const n = Number.parseInt(val, 10);
    return Number.isNaN(n) ? fallback : n;
  }

  function parseFloatOr(val, fallback) {
    const n = Number.parseFloat(val);
    return Number.isNaN(n) ? fallback : n;
  }

  function renderAiPipeline(container, s) {
    const llm = (s.llm = s.llm || {});
    const llmCard = createFieldGroup(
      "LLM Configuration",
      "Default model and optional per-stage overrides (leave blank to use default_model)."
    );
    addTextField(llmCard.grid, "Default Model", llm.default_model, (v) => {
      llm.default_model = v.trim();
    });
    addTextField(llmCard.grid, "CLI Command", llm.cli_command, (v) => {
      llm.cli_command = v.trim();
    });
    addTextField(
      llmCard.grid,
      "Fit Model (Optional)",
      llm.fit_model,
      (v) => {
        llm.fit_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.grid,
      "Tailor Model (Optional)",
      llm.tailor_model,
      (v) => {
        llm.tailor_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.grid,
      "Tailor Fallback Model (Optional)",
      llm.tailor_fallback_model,
      (v) => {
        llm.tailor_fallback_model = parseNullableString(v);
      },
      { placeholder: "Optional fallback" }
    );
    addTextField(
      llmCard.grid,
      "Answer Drafting Model (Optional)",
      llm.answer_drafting_model,
      (v) => {
        llm.answer_drafting_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.grid,
      "Custom Site Assist Model (Optional)",
      llm.custom_site_assist_model,
      (v) => {
        llm.custom_site_assist_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    container.appendChild(llmCard.section);

    const pipe = (s.pipeline = s.pipeline || {});
    const pipeCard = createFieldGroup(
      "Pipeline Batching & Execution",
      "Control daily tailoring caps, batch sizes, worker counts, and paths."
    );
    addTextField(
      pipeCard.grid,
      "Max Tailor Per Run (>= 0)",
      pipe.max_tailor_per_run,
      (v) => {
        pipe.max_tailor_per_run = parseIntOr(v, 0);
      },
      { type: "number", min: 0, hint: "0 disables auto-tailoring" }
    );
    addTextField(
      pipeCard.grid,
      "Tailor Batch Size (>= 1)",
      pipe.tailor_batch_size,
      (v) => {
        pipe.tailor_batch_size = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      pipeCard.grid,
      "Tailor Max Workers (>= 1)",
      pipe.tailor_max_workers,
      (v) => {
        pipe.tailor_max_workers = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      pipeCard.grid,
      "Fit Batch Size (>= 1)",
      pipe.fit_batch_size,
      (v) => {
        pipe.fit_batch_size = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      pipeCard.grid,
      "Fit Max Workers (>= 1)",
      pipe.fit_max_workers,
      (v) => {
        pipe.fit_max_workers = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      pipeCard.grid,
      "Tailor Timeout (sec)",
      pipe.tailor_timeout_sec,
      (v) => {
        pipe.tailor_timeout_sec = parseIntOr(v, 900);
      },
      { type: "number", min: 1 }
    );
    addTextField(pipeCard.grid, "Lockfile Path", pipe.lockfile_path, (v) => {
      pipe.lockfile_path = v.trim();
    });
    addTextField(pipeCard.grid, "Digest Directory", pipe.digest_dir, (v) => {
      pipe.digest_dir = v.trim();
    });
    addCheckboxField(
      pipeCard.grid,
      "Run Stale Check Before Tailor",
      pipe.run_stale_check_before_tailor,
      (checked) => {
        pipe.run_stale_check_before_tailor = checked;
      }
    );
    addCheckboxField(
      pipeCard.grid,
      "Run Answer Drafting",
      pipe.run_answer_drafting,
      (checked) => {
        pipe.run_answer_drafting = checked;
      }
    );
    container.appendChild(pipeCard.section);
  }

  function renderBrowserAssist(container, s) {
    const safetyCard = createFieldGroup(
      "Locked Safety Controls",
      "Hard-enforced in backend validation and cannot be disabled."
    );
    addLockedIndicator(
      safetyCard.grid,
      "browser.headless",
      "false (Visible browser only)"
    );
    addLockedIndicator(safetyCard.grid, "safety.never_auto_submit", "true (Locked)");
    addLockedIndicator(
      safetyCard.grid,
      "safety.block_linkedin_automation",
      "true (Locked)"
    );
    container.appendChild(safetyCard.section);

    const browser = (s.browser = s.browser || {});
    const browserCard = createFieldGroup("Browser Settings");
    addTextField(browserCard.grid, "Channel", browser.channel, (v) => {
      browser.channel = v.trim();
    });
    addTextField(browserCard.grid, "User Data Dir", browser.user_data_dir, (v) => {
      browser.user_data_dir = v.trim();
    });
    addTextField(
      browserCard.grid,
      "Navigation Timeout (ms)",
      browser.navigation_timeout_ms,
      (v) => {
        browser.navigation_timeout_ms = parseIntOr(v, 30000);
      },
      { type: "number", min: 1000 }
    );
    addTextField(
      browserCard.grid,
      "Action Timeout (ms)",
      browser.action_timeout_ms,
      (v) => {
        browser.action_timeout_ms = parseIntOr(v, 10000);
      },
      { type: "number", min: 500 }
    );
    addCheckboxField(browserCard.grid, "No Viewport", browser.no_viewport, (c) => {
      browser.no_viewport = c;
    });
    container.appendChild(browserCard.section);

    const pacing = (s.pacing = s.pacing || {});
    const pacingCard = createFieldGroup("Human Pacing (ms)");
    addTextField(
      pacingCard.grid,
      "Typing Delay Min (ms)",
      pacing.typing_delay_min_ms,
      (v) => {
        pacing.typing_delay_min_ms = parseIntOr(v, 25);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.grid,
      "Typing Delay Max (ms)",
      pacing.typing_delay_max_ms,
      (v) => {
        pacing.typing_delay_max_ms = parseIntOr(v, 85);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.grid,
      "Field Pause Min (ms)",
      pacing.field_pause_min_ms,
      (v) => {
        pacing.field_pause_min_ms = parseIntOr(v, 150);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.grid,
      "Field Pause Max (ms)",
      pacing.field_pause_max_ms,
      (v) => {
        pacing.field_pause_max_ms = parseIntOr(v, 450);
      },
      { type: "number", min: 0 }
    );
    container.appendChild(pacingCard.section);

    const safety = (s.safety = s.safety || {});
    const diagCard = createFieldGroup("Error Diagnostics");
    addCheckboxField(
      diagCard.grid,
      "Screenshot on Error",
      safety.screenshot_on_error,
      (c) => {
        safety.screenshot_on_error = c;
      }
    );
    addTextField(diagCard.grid, "Screenshot Dir", safety.screenshot_dir, (v) => {
      safety.screenshot_dir = v.trim();
    });
    container.appendChild(diagCard.section);

    const draft = (s.answer_drafting = s.answer_drafting || {});
    const draftCard = createFieldGroup("Answer Drafting");
    addCheckboxField(draftCard.grid, "Enabled", draft.enabled, (c) => {
      draft.enabled = c;
    });
    addCheckboxField(
      draftCard.grid,
      "Auto Draft on Apply",
      draft.auto_draft_on_apply,
      (c) => {
        draft.auto_draft_on_apply = c;
      }
    );
    addCheckboxField(
      draftCard.grid,
      "Forbid Em-Dashes",
      draft.forbid_em_dashes,
      (c) => {
        draft.forbid_em_dashes = c;
      }
    );
    addTextField(
      draftCard.grid,
      "Timeout (sec)",
      draft.timeout_sec,
      (v) => {
        draft.timeout_sec = parseIntOr(v, 90);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      draftCard.grid,
      "Max Words Default",
      draft.max_words_default,
      (v) => {
        draft.max_words_default = parseIntOr(v, 120);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      draftCard.grid,
      "Similarity Reuse Threshold",
      draft.similarity_reuse_threshold,
      (v) => {
        draft.similarity_reuse_threshold = parseFloatOr(v, 0.88);
      },
      { type: "number", min: 0, max: 1, step: 0.01 }
    );
    container.appendChild(draftCard.section);

    const assist = (s.custom_site_assist = s.custom_site_assist || {});
    const assistCard = createFieldGroup("Custom Site Assist");
    addCheckboxField(assistCard.grid, "Enabled", assist.enabled, (c) => {
      assist.enabled = c;
    });
    addCheckboxField(
      assistCard.grid,
      "Allow Authenticated Portals",
      assist.allow_authenticated_portals,
      (c) => {
        assist.allow_authenticated_portals = c;
      }
    );
    addTextField(
      assistCard.grid,
      "Timeout (sec)",
      assist.timeout_sec,
      (v) => {
        assist.timeout_sec = parseIntOr(v, 90);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.grid,
      "Max LLM Turns",
      assist.max_llm_turns,
      (v) => {
        assist.max_llm_turns = parseIntOr(v, 3);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.grid,
      "Max Actions Per Job",
      assist.max_actions_per_job,
      (v) => {
        assist.max_actions_per_job = parseIntOr(v, 15);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.grid,
      "Max Wizard Steps",
      assist.max_wizard_steps,
      (v) => {
        assist.max_wizard_steps = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.grid,
      "Allowed ATS Types (comma-separated)",
      Array.isArray(assist.allowed_ats_types)
        ? assist.allowed_ats_types.join(", ")
        : "",
      (v) => {
        assist.allowed_ats_types = v
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean);
      }
    );
    container.appendChild(assistCard.section);
  }

  function renderChipEditor(container, title, description, items, onChange) {
    const card = createFieldGroup(title, description);
    card.grid.className = "settings-chip-editor";

    const listWrap = document.createElement("div");
    listWrap.className = "settings-chip-list";

    function redrawChips() {
      listWrap.innerHTML = "";
      items.forEach((phrase, idx) => {
        const chip = document.createElement("span");
        chip.className = "settings-chip";
        const text = document.createElement("span");
        text.textContent = phrase;
        chip.appendChild(text);

        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "settings-chip-remove";
        removeBtn.textContent = "×";
        removeBtn.title = "Remove phrase";
        removeBtn.addEventListener("click", () => {
          items.splice(idx, 1);
          onChange(items);
          redrawChips();
        });
        chip.appendChild(removeBtn);
        listWrap.appendChild(chip);
      });
    }

    redrawChips();
    card.grid.appendChild(listWrap);

    const addRow = document.createElement("div");
    addRow.className = "settings-chip-add-row";
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "Add phrase and press Enter or Add";
    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.className = "btn btn-secondary";
    addBtn.textContent = "Add Phrase";

    function addPhrase() {
      const val = input.value.trim();
      if (!val) return;
      if (!items.includes(val)) {
        items.push(val);
        onChange(items);
        redrawChips();
      }
      input.value = "";
    }

    addBtn.addEventListener("click", addPhrase);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addPhrase();
      }
    });

    addRow.appendChild(input);
    addRow.appendChild(addBtn);
    card.grid.appendChild(addRow);
    container.appendChild(card.section);
  }

  function renderDetectionPhrases(container, s) {
    const guard = (s.eligibility_guard = s.eligibility_guard || {});
    if (!Array.isArray(guard.detect_closed_phrases)) {
      guard.detect_closed_phrases = [];
    }
    if (!Array.isArray(guard.flag_knockout_phrases)) {
      guard.flag_knockout_phrases = [];
    }

    renderChipEditor(
      container,
      "Detect Closed Phrases",
      "Phrases that indicate a job posting is closed or expired.",
      guard.detect_closed_phrases,
      (next) => {
        guard.detect_closed_phrases = next;
      }
    );
    renderChipEditor(
      container,
      "Flag Knockout Phrases",
      "Phrases that flag visa sponsorship or clearance knockouts.",
      guard.flag_knockout_phrases,
      (next) => {
        guard.flag_knockout_phrases = next;
      }
    );
  }

  function renderSystemScheduler(container, s) {
    const dash = (s.dashboard = s.dashboard || {});
    const dashCard = createFieldGroup("Dashboard Server");
    const allowedHosts = (state.lockedSafety &&
      state.lockedSafety["dashboard.allowed_hosts"]) || ["127.0.0.1", "localhost"];
    addSelectField(
      dashCard.grid,
      "Host (Loopback Only)",
      dash.host || "127.0.0.1",
      allowedHosts,
      (v) => {
        dash.host = v;
      }
    );
    addTextField(
      dashCard.grid,
      "Port",
      dash.port,
      (v) => {
        dash.port = parseIntOr(v, 8765);
      },
      { type: "number", min: 1024, max: 65535 }
    );
    addCheckboxField(
      dashCard.grid,
      "Auto Open Browser",
      dash.auto_open_browser,
      (c) => {
        dash.auto_open_browser = c;
      }
    );
    addInlineNotice(
      dashCard.section,
      state.notices.dashboard ||
        "Host/port changes take effect on next dashboard restart."
    );
    container.appendChild(dashCard.section);

    const life = (s.lifecycle = s.lifecycle || {});
    const lifeCard = createFieldGroup("Job Lifecycle Thresholds (Days)");
    addTextField(
      lifeCard.grid,
      "Stale Review Days",
      life.stale_review_days,
      (v) => {
        life.stale_review_days = parseIntOr(v, 7);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      lifeCard.grid,
      "Follow-Up After Days",
      life.followup_after_days,
      (v) => {
        life.followup_after_days = parseIntOr(v, 10);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      lifeCard.grid,
      "Ghosted After Days",
      life.ghosted_after_days,
      (v) => {
        life.ghosted_after_days = parseIntOr(v, 30);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(lifeCard.section);

    const maint = (s.maintenance = s.maintenance || {});
    const maintCard = createFieldGroup("Maintenance, Backups & Retention");
    addTextField(maintCard.grid, "Backup Dir", maint.backup_dir, (v) => {
      maint.backup_dir = v.trim();
    });
    addTextField(
      maintCard.grid,
      "Backup Keep Count",
      maint.backup_keep_count,
      (v) => {
        maint.backup_keep_count = parseIntOr(v, 14);
      },
      { type: "number", min: 1 }
    );
    addTextField(maintCard.grid, "Log Dir", maint.log_dir, (v) => {
      maint.log_dir = v.trim();
    });
    addTextField(
      maintCard.grid,
      "Log Max Bytes",
      maint.log_max_bytes,
      (v) => {
        maint.log_max_bytes = parseIntOr(v, 2097152);
      },
      { type: "number", min: 1024 }
    );
    addTextField(
      maintCard.grid,
      "Log Backup Count",
      maint.log_backup_count,
      (v) => {
        maint.log_backup_count = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.grid,
      "Screenshot Retention Days",
      maint.screenshot_retention_days,
      (v) => {
        maint.screenshot_retention_days = parseIntOr(v, 30);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.grid,
      "Digest Retention Days (blank disables)",
      maint.digest_retention_days,
      (v) => {
        const trimmed = String(v || "").trim();
        maint.digest_retention_days = trimmed === "" ? null : parseIntOr(trimmed, 60);
      },
      { type: "number", min: 1, placeholder: "Null disables pruning" }
    );
    addTextField(
      maintCard.grid,
      "Link Check Timeout (sec)",
      maint.link_check_timeout_sec,
      (v) => {
        maint.link_check_timeout_sec = parseIntOr(v, 12);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.grid,
      "Link Check Max Workers",
      maint.link_check_max_workers,
      (v) => {
        maint.link_check_max_workers = parseIntOr(v, 6);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(maintCard.section);

    const sched = (s.scheduler = s.scheduler || {});
    const schedCard = createFieldGroup("Windows Task Scheduler");
    addTextField(schedCard.grid, "Task Name", sched.task_name, (v) => {
      sched.task_name = v.trim();
    });
    addTextField(
      schedCard.grid,
      "Run Time (24h HH:MM)",
      sched.run_time,
      (v) => {
        sched.run_time = v.trim();
      },
      { placeholder: "08:00" }
    );
    addTextField(schedCard.grid, "Default Args", sched.default_args, (v) => {
      sched.default_args = v.trim();
    });
    addInlineNotice(
      schedCard.section,
      state.notices.scheduler ||
        "Run setup_scheduler.bat --install after changing scheduler settings."
    );
    container.appendChild(schedCard.section);
  }

  async function saveSettings() {
    if (!state.settings || state.saving) return;
    state.saving = true;
    state.banner = null;
    render();

    try {
      const payload = deepClone(state.settings);
      const data = await apiFetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.settings = deepClone(data.settings || payload);
      state.lockedSafety = data.locked_safety || state.lockedSafety;
      state.notices = data.notices || state.notices;
      state.banner = {
        type: "success",
        text: "Settings saved to settings.yaml and applied to dashboard actions.",
      };
      showToast("Settings saved", "success");
    } catch (err) {
      state.banner = {
        type: "error",
        text: `Save failed: ${err.message || String(err)}`,
      };
      showToast(`Settings save failed: ${err.message || String(err)}`, "error");
    } finally {
      state.saving = false;
      render();
    }
  }

  async function loadSettings() {
    if (state.loading) return;
    state.loading = true;
    state.banner = null;
    render();
    try {
      const data = await apiFetch("/api/settings");
      state.settings = deepClone(data.settings || {});
      state.lockedSafety = data.locked_safety || null;
      state.notices = data.notices || state.notices;
      state.loaded = true;
    } catch (err) {
      state.banner = {
        type: "error",
        text: `Failed to load settings: ${err.message || String(err)}`,
      };
    } finally {
      state.loading = false;
      render();
    }
  }

  function render() {
    const els = ensureContainers();
    if (!els) return;
    const { subtabsBar, opsPanel, configPanels } = els;

    renderSubtabsBar(subtabsBar);

    const isOps = state.activeSubtab === "operations";
    if (opsPanel) {
      opsPanel.style.display = isOps ? "" : "none";
    }
    configPanels.style.display = isOps ? "none" : "";

    if (isOps) {
      return;
    }

    configPanels.innerHTML = "";

    if (state.banner) {
      const banner = document.createElement("div");
      banner.className = `settings-banner settings-banner-${state.banner.type}`;
      banner.textContent = state.banner.text;
      configPanels.appendChild(banner);
    }

    if (state.loading && !state.settings) {
      const loading = document.createElement("p");
      loading.className = "settings-loading";
      loading.textContent = "Loading settings...";
      configPanels.appendChild(loading);
      return;
    }

    if (!state.settings) {
      const empty = document.createElement("p");
      empty.className = "settings-loading";
      empty.textContent = "Settings unavailable.";
      configPanels.appendChild(empty);
      return;
    }

    const body = document.createElement("div");
    body.className = "settings-config-body";
    if (state.activeSubtab === "ai-pipeline") {
      renderAiPipeline(body, state.settings);
    } else if (state.activeSubtab === "browser-assist") {
      renderBrowserAssist(body, state.settings);
    } else if (state.activeSubtab === "detection-phrases") {
      renderDetectionPhrases(body, state.settings);
    } else if (state.activeSubtab === "system-scheduler") {
      renderSystemScheduler(body, state.settings);
    }
    configPanels.appendChild(body);

    const stickyBar = document.createElement("div");
    stickyBar.className = "settings-sticky-save-bar";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "settings-save-btn";
    saveBtn.className = "btn btn-primary";
    saveBtn.disabled = state.saving;
    saveBtn.textContent = state.saving ? "Saving..." : "Save";
    saveBtn.addEventListener("click", saveSettings);
    stickyBar.appendChild(saveBtn);
    configPanels.appendChild(stickyBar);
  }

  window.addEventListener("pause-resume:tab", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "ops") {
      render();
      if (state.activeSubtab !== "operations" && !state.loaded && !state.loading) {
        loadSettings();
      }
    }
  });

  window.addEventListener("pause-resume:refresh", () => {
    if (state.activeSubtab !== "operations") {
      loadSettings();
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", render);
  } else {
    render();
  }
})();
