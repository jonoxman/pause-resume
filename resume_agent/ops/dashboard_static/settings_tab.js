(function () {
  "use strict";

  const SUBTABS = [
    { id: "ai-pipeline", label: "Pipeline" },
    { id: "ai-prompts", label: "AI Settings" },
    { id: "browser-assist", label: "Browser" },
    { id: "detection-phrases", label: "Detection" },
    { id: "system-scheduler", label: "System" },
  ];

  const state = {
    activeSubtab: "ai-pipeline",
    loaded: false,
    loading: false,
    saving: false,
    settings: null,
    lockedSafety: null,
    notices: {
      dashboard: "Host/port changes take effect on next dashboard restart.",
      scheduler: "Run setup_scheduler.bat --install after changing scheduler settings.",
    },
    loadError: null,
    schedulerStatus: null,
    schedulerLoading: false,
    schedulerAction: null,
    prompts: [],
    promptsLoaded: false,
    promptsLoading: false,
    promptsError: null,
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

    let configPanels = document.getElementById("settings-config-panels");
    if (!configPanels) {
      configPanels = document.createElement("div");
      configPanels.id = "settings-config-panels";
      configPanels.className = "settings-config-panels";
      tabOps.appendChild(configPanels);
    }

    return { tabOps, subtabsBar, configPanels };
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
        if (tab.id === "ai-prompts") {
          let triggeredLoad = false;
          if (!state.loaded && !state.loading) {
            triggeredLoad = true;
            loadSettings();
          }
          if (!state.promptsLoaded && !state.promptsLoading) {
            triggeredLoad = true;
            loadPrompts();
          }
          if (!triggeredLoad) {
            render();
          }
        } else if (!state.loaded && !state.loading) {
          loadSettings();
        } else {
          render();
          if (tab.id === "system-scheduler" && !state.schedulerStatus && !state.schedulerLoading) {
            runSchedulerAction("status", { silent: true });
          }
        }
      });
      row.appendChild(btn);
    });
    subtabsBar.appendChild(row);
    window.PauseResume?.bindResponsiveRow?.(row, { mode: "priority-nav" });
  }

  let fieldIdCounter = 0;

  function createFieldGroup(title, description) {
    const section = document.createElement("section");
    section.className = "card";

    const header = document.createElement("div");
    header.className = "card-header";
    const titleWrap = document.createElement("div");
    const h2 = document.createElement("h2");
    h2.textContent = title;
    titleWrap.appendChild(h2);
    if (description) {
      const p = document.createElement("p");
      p.className = "card-subtitle muted";
      p.textContent = description;
      titleWrap.appendChild(p);
    }
    header.appendChild(titleWrap);
    section.appendChild(header);

    const panelBody = document.createElement("div");
    panelBody.className = "rb-panel-body";
    const stack = document.createElement("div");
    stack.className = "setting-stack";
    panelBody.appendChild(stack);
    section.appendChild(panelBody);

    return { section, panelBody, stack };
  }

  function createSettingRow(stack, label, controlEl, opts = {}) {
    const row = document.createElement("div");
    row.className = opts.rowClass || "setting-row";

    const labelEl = document.createElement("label");
    labelEl.className = "setting-row-label";
    labelEl.textContent = label;
    if (controlEl.id) {
      labelEl.htmlFor = controlEl.id;
    }
    row.appendChild(labelEl);

    const controlWrap = document.createElement("div");
    controlWrap.className = "setting-row-control";
    controlWrap.appendChild(controlEl);
    row.appendChild(controlWrap);

    if (opts.hint) {
      const hint = document.createElement("small");
      hint.className = "setting-row-hint";
      hint.textContent = opts.hint;
      row.appendChild(hint);
    }

    stack.appendChild(row);
    return row;
  }

  function addTextField(stack, label, value, onChange, opts = {}) {
    const input = document.createElement("input");
    input.id = `setting-field-${++fieldIdCounter}`;
    input.type = opts.type || "text";
    input.value = value === null || value === undefined ? "" : String(value);
    if (opts.placeholder) input.placeholder = opts.placeholder;
    if (opts.min !== undefined) input.min = String(opts.min);
    if (opts.max !== undefined) input.max = String(opts.max);
    if (opts.step !== undefined) input.step = String(opts.step);
    if (opts.disabled) input.disabled = true;
    input.addEventListener("input", () => onChange(input.value));
    const row = createSettingRow(stack, label, input, opts);
    return { row, input };
  }

  function addCheckboxField(stack, label, checked, onChange, opts = {}) {
    const input = document.createElement("input");
    input.id = `setting-field-${++fieldIdCounter}`;
    input.type = "checkbox";
    input.checked = Boolean(checked);
    if (opts.disabled) input.disabled = true;
    input.addEventListener("change", () => onChange(input.checked));
    const row = createSettingRow(stack, label, input, opts);
    return { row, input };
  }

  function addSelectField(stack, label, value, options, onChange, opts = {}) {
    const select = document.createElement("select");
    select.id = `setting-field-${++fieldIdCounter}`;
    options.forEach((optVal) => {
      const opt = document.createElement("option");
      opt.value = String(optVal);
      opt.textContent = String(optVal);
      if (String(value) === String(optVal)) opt.selected = true;
      select.appendChild(opt);
    });
    select.addEventListener("change", () => onChange(select.value));
    createSettingRow(stack, label, select, opts);
  }

  function addLockedIndicator(stack, label, valueText, opts = {}) {
    const row = document.createElement("div");
    row.className = "setting-row settings-locked-row";

    const title = document.createElement("span");
    title.className = "setting-row-label";
    title.textContent = label;
    row.appendChild(title);

    const controlWrap = document.createElement("div");
    controlWrap.className = "setting-row-control";
    const badge = document.createElement("span");
    badge.className =
      opts.variant === "neutral" ? "badge badge-neutral" : "badge badge-accent";
    badge.textContent = valueText;
    controlWrap.appendChild(badge);
    row.appendChild(controlWrap);

    if (opts.hint) {
      const hint = document.createElement("small");
      hint.className = "setting-row-hint";
      hint.textContent = opts.hint;
      row.appendChild(hint);
    }

    stack.appendChild(row);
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

  function parseOptionalPosInt(val) {
    const trimmed = String(val ?? "").trim();
    if (trimmed === "") return null;
    const n = Number.parseInt(trimmed, 10);
    return Number.isNaN(n) || n < 1 ? null : n;
  }

  function renderAiPipeline(container, s) {
    const pipe = (s.pipeline = s.pipeline || {});
    const apply = (s.apply = s.apply || {});
    const life = (s.lifecycle = s.lifecycle || {});
    const maint = (s.maintenance = s.maintenance || {});

    // 1. Find Jobs
    const findJobsCard = createFieldGroup(
      "Find Jobs",
      "Discovery caps, ingested cache expiry, and stale job thresholds."
    );
    addTextField(
      findJobsCard.stack,
      "Max New Jobs per Run",
      pipe.discover_max_new_jobs ?? "",
      (v) => {
        pipe.discover_max_new_jobs = parseOptionalPosInt(v);
      },
      { type: "number", min: 1, placeholder: "Unlimited", hint: "Leave blank for unlimited." }
    );
    addTextField(
      findJobsCard.stack,
      "Max Run Time (seconds)",
      pipe.discover_max_runtime_sec ?? "",
      (v) => {
        pipe.discover_max_runtime_sec = parseOptionalPosInt(v);
      },
      { type: "number", min: 1, placeholder: "Unlimited", hint: "Leave blank for unlimited." }
    );
    addTextField(
      findJobsCard.stack,
      "Ingested Jobs Cache Expiry (days)",
      pipe.ingested_cache_ttl_days ?? 14,
      (v) => {
        pipe.ingested_cache_ttl_days = parseIntOr(v, 14);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      findJobsCard.stack,
      "Mark Stale After (days)",
      pipe.status_stale_days ?? 3,
      (v) => {
        pipe.status_stale_days = parseIntOr(v, 3);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(findJobsCard.section);

    // 2. Pre-Filter
    const preFilterCard = createFieldGroup(
      "Pre-Filter",
      "Deterministic rule filtering batch size and candidate highlight threshold."
    );
    addTextField(
      preFilterCard.stack,
      "Pre-Filter Batch Size (0 = all)",
      pipe.prefilter_batch_size ?? 0,
      (v) => {
        pipe.prefilter_batch_size = parseIntOr(v, 0);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      preFilterCard.stack,
      "Highlight Yellow Threshold (eligible jobs)",
      pipe.status_many_candidates_threshold ?? 20,
      (v) => {
        pipe.status_many_candidates_threshold = parseIntOr(v, 20);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(preFilterCard.section);

    // 3. Filter (AI)
    const aiFilterCard = createFieldGroup(
      "Filter (AI)",
      "LLM fit-scoring pass that evaluates PREFILTER_PASSED jobs before tailoring."
    );
    addTextField(
      aiFilterCard.stack,
      "Max Jobs per AI Filter Run",
      pipe.ai_filter_max_jobs ?? 0,
      (v) => {
        pipe.ai_filter_max_jobs = parseIntOr(v, 0);
      },
      { type: "number", min: 0, hint: "0 = all eligible jobs" }
    );
    addTextField(
      aiFilterCard.stack,
      "AI Filter Batch Size",
      pipe.fit_batch_size,
      (v) => {
        pipe.fit_batch_size = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      aiFilterCard.stack,
      "AI Filter Workers",
      pipe.fit_max_workers,
      (v) => {
        pipe.fit_max_workers = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      aiFilterCard.stack,
      "AI Filter Timeout (sec)",
      pipe.fit_timeout_sec ?? 300,
      (v) => {
        pipe.fit_timeout_sec = parseIntOr(v, 300);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(aiFilterCard.section);

    // 4. Tailor
    const tailorCard = createFieldGroup(
      "Tailor",
      "Resume tailoring batch sizing, pre-checks, and page-limit controls."
    );
    addTextField(
      tailorCard.stack,
      "Max Jobs per Tailor Run",
      pipe.max_tailor_per_run,
      (v) => {
        pipe.max_tailor_per_run = parseIntOr(v, 0);
      },
      { type: "number", min: 0, hint: "0 disables auto-tailoring" }
    );
    addTextField(
      tailorCard.stack,
      "Tailor Batch Size",
      pipe.tailor_batch_size,
      (v) => {
        pipe.tailor_batch_size = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      tailorCard.stack,
      "Tailor Workers",
      pipe.tailor_max_workers,
      (v) => {
        pipe.tailor_max_workers = parseIntOr(v, 1);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      tailorCard.stack,
      "Tailor Timeout (sec)",
      pipe.tailor_timeout_sec,
      (v) => {
        pipe.tailor_timeout_sec = parseIntOr(v, 900);
      },
      { type: "number", min: 1 }
    );
    addCheckboxField(
      tailorCard.stack,
      "Allow tailoring without AI filter",
      pipe.allow_tailor_without_ai_filter,
      (checked) => {
        pipe.allow_tailor_without_ai_filter = checked;
      },
      {
        hint: "When enabled, batch tailoring can also target PREFILTER_PASSED jobs without prior AI fit scoring.",
      }
    );
    addCheckboxField(
      tailorCard.stack,
      "Run Stale Check Before Tailor",
      pipe.run_stale_check_before_tailor,
      (checked) => {
        pipe.run_stale_check_before_tailor = checked;
      }
    );
    let maxPagesField = null;
    addCheckboxField(
      tailorCard.stack,
      "Allow multi-page resumes",
      pipe.allow_multi_page_resume,
      (checked) => {
        pipe.allow_multi_page_resume = checked;
        if (
          checked &&
          (pipe.max_resume_pages === undefined ||
            pipe.max_resume_pages === null ||
            pipe.max_resume_pages < 2)
        ) {
          pipe.max_resume_pages = 2;
          if (maxPagesField) {
            maxPagesField.input.value = "2";
          }
        }
        if (maxPagesField) {
          maxPagesField.input.disabled = !checked;
          maxPagesField.row.style.display = checked ? "" : "none";
        }
      },
      { hint: "Default off (1 page). Enable to allow 2-5 page tailored resumes." }
    );
    maxPagesField = addTextField(
      tailorCard.stack,
      "Maximum Resume Pages",
      pipe.max_resume_pages ?? 2,
      (v) => {
        const parsed = parseIntOr(v, 2);
        pipe.max_resume_pages = Math.min(5, Math.max(2, parsed));
      },
      {
        type: "number",
        min: 2,
        max: 5,
        step: 1,
        disabled: !pipe.allow_multi_page_resume,
        hint: "Allowed range: 2 to 5 pages when multi-page resumes are enabled.",
      }
    );
    maxPagesField.row.style.display = pipe.allow_multi_page_resume ? "" : "none";
    container.appendChild(tailorCard.section);

    // 5. Apply
    const applyCard = createFieldGroup(
      "Apply",
      "Batch apply limits, parallel browser tabs, and pre-apply AI answer drafting."
    );
    addTextField(
      applyCard.stack,
      "Apply Batch Limit",
      apply.limit ?? pipe.batch_apply_limit ?? 5,
      (v) => {
        apply.limit = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      applyCard.stack,
      "Parallel Browser Tabs",
      apply.parallel_tabs ?? pipe.parallel_tabs ?? 3,
      (v) => {
        apply.parallel_tabs = parseIntOr(v, 3);
      },
      { type: "number", min: 1 }
    );
    addCheckboxField(
      applyCard.stack,
      "Run AI Answer Drafting",
      pipe.run_answer_drafting,
      (checked) => {
        pipe.run_answer_drafting = checked;
      }
    );
    container.appendChild(applyCard.section);

    // 6. Maintenance
    const maintCard = createFieldGroup(
      "Maintenance",
      "Job lifecycle thresholds, retention windows, and link-check settings."
    );
    addTextField(
      maintCard.stack,
      "Stale Review Days",
      life.stale_review_days,
      (v) => {
        life.stale_review_days = parseIntOr(v, 7);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Follow-Up After Days",
      life.followup_after_days,
      (v) => {
        life.followup_after_days = parseIntOr(v, 10);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Ghosted After Days",
      life.ghosted_after_days,
      (v) => {
        life.ghosted_after_days = parseIntOr(v, 30);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Backup Keep Count",
      maint.backup_keep_count,
      (v) => {
        maint.backup_keep_count = parseIntOr(v, 14);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Screenshot Retention Days",
      maint.screenshot_retention_days,
      (v) => {
        maint.screenshot_retention_days = parseIntOr(v, 30);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Digest Retention Days (blank disables)",
      maint.digest_retention_days,
      (v) => {
        const trimmed = String(v || "").trim();
        maint.digest_retention_days = trimmed === "" ? null : parseIntOr(trimmed, 60);
      },
      { type: "number", min: 1, placeholder: "Null disables pruning" }
    );
    addTextField(
      maintCard.stack,
      "Link Check Timeout (sec)",
      maint.link_check_timeout_sec,
      (v) => {
        maint.link_check_timeout_sec = parseIntOr(v, 12);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      maintCard.stack,
      "Link Check Max Workers",
      maint.link_check_max_workers,
      (v) => {
        maint.link_check_max_workers = parseIntOr(v, 6);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(maintCard.section);
  }

  function renderBrowserAssist(container, s) {
    const safetyCard = createFieldGroup(
      "Locked Safety Controls",
      "Hard-enforced in backend validation and cannot be disabled."
    );
    addLockedIndicator(
      safetyCard.stack,
      "browser.headless",
      "false (Visible browser only)",
      { variant: "neutral" }
    );
    addLockedIndicator(safetyCard.stack, "safety.never_auto_submit", "true (Locked)");
    addLockedIndicator(
      safetyCard.stack,
      "safety.block_linkedin_automation",
      "true (Locked)"
    );
    container.appendChild(safetyCard.section);

    const browser = (s.browser = s.browser || {});
    const browserCard = createFieldGroup("Browser Settings");
    addTextField(browserCard.stack, "Channel", browser.channel, (v) => {
      browser.channel = v.trim();
    });
    addTextField(browserCard.stack, "User Data Dir", browser.user_data_dir, (v) => {
      browser.user_data_dir = v.trim();
    });
    addTextField(
      browserCard.stack,
      "Navigation Timeout (ms)",
      browser.navigation_timeout_ms,
      (v) => {
        browser.navigation_timeout_ms = parseIntOr(v, 30000);
      },
      { type: "number", min: 1000 }
    );
    addTextField(
      browserCard.stack,
      "Action Timeout (ms)",
      browser.action_timeout_ms,
      (v) => {
        browser.action_timeout_ms = parseIntOr(v, 10000);
      },
      { type: "number", min: 500 }
    );
    addCheckboxField(browserCard.stack, "No Viewport", browser.no_viewport, (c) => {
      browser.no_viewport = c;
    });
    container.appendChild(browserCard.section);

    const pacing = (s.pacing = s.pacing || {});
    const pacingCard = createFieldGroup("Human Pacing (ms)");
    addTextField(
      pacingCard.stack,
      "Typing Delay Min (ms)",
      pacing.typing_delay_min_ms,
      (v) => {
        pacing.typing_delay_min_ms = parseIntOr(v, 25);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.stack,
      "Typing Delay Max (ms)",
      pacing.typing_delay_max_ms,
      (v) => {
        pacing.typing_delay_max_ms = parseIntOr(v, 85);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.stack,
      "Field Pause Min (ms)",
      pacing.field_pause_min_ms,
      (v) => {
        pacing.field_pause_min_ms = parseIntOr(v, 150);
      },
      { type: "number", min: 0 }
    );
    addTextField(
      pacingCard.stack,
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
      diagCard.stack,
      "Screenshot on Error",
      safety.screenshot_on_error,
      (c) => {
        safety.screenshot_on_error = c;
      }
    );
    addTextField(diagCard.stack, "Screenshot Dir", safety.screenshot_dir, (v) => {
      safety.screenshot_dir = v.trim();
    });
    container.appendChild(diagCard.section);

    const assist = (s.custom_site_assist = s.custom_site_assist || {});
    const assistCard = createFieldGroup("Custom Site Assist");
    addCheckboxField(assistCard.stack, "Enabled", assist.enabled, (c) => {
      assist.enabled = c;
    });
    addCheckboxField(
      assistCard.stack,
      "Allow Authenticated Portals",
      assist.allow_authenticated_portals,
      (c) => {
        assist.allow_authenticated_portals = c;
      }
    );
    addTextField(
      assistCard.stack,
      "Timeout (sec)",
      assist.timeout_sec,
      (v) => {
        assist.timeout_sec = parseIntOr(v, 90);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.stack,
      "Max LLM Turns",
      assist.max_llm_turns,
      (v) => {
        assist.max_llm_turns = parseIntOr(v, 3);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.stack,
      "Max Actions Per Job",
      assist.max_actions_per_job,
      (v) => {
        assist.max_actions_per_job = parseIntOr(v, 15);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.stack,
      "Max Wizard Steps",
      assist.max_wizard_steps,
      (v) => {
        assist.max_wizard_steps = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      assistCard.stack,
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

    const filterRow = document.createElement("div");
    filterRow.className = "tag-filter-row";
    const filterInput = document.createElement("input");
    filterInput.type = "search";
    filterInput.placeholder = "Filter phrases...";
    filterRow.appendChild(filterInput);
    card.stack.appendChild(filterRow);

    const tagBox = document.createElement("div");
    tagBox.className = "tag-box";

    const inlineInput = document.createElement("input");
    inlineInput.type = "text";
    inlineInput.className = "tag-inline-input";
    inlineInput.placeholder = "Type phrase and press Enter...";

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.className = "btn btn-secondary btn-sm tag-add-btn";
    addBtn.textContent = "+ Add";

    tagBox.appendChild(inlineInput);
    tagBox.appendChild(addBtn);

    let filterQuery = "";

    function redrawPills() {
      tagBox.querySelectorAll(".tag-pill").forEach((el) => el.remove());
      const needle = filterQuery.trim().toLowerCase();
      items.forEach((phrase, idx) => {
        if (needle && !String(phrase).toLowerCase().includes(needle)) {
          return;
        }
        const pill = document.createElement("span");
        pill.className = "tag-pill";

        const text = document.createElement("span");
        text.textContent = phrase;
        pill.appendChild(text);

        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "tag-pill-remove";
        removeBtn.setAttribute("aria-label", "Remove");
        removeBtn.textContent = "×";
        removeBtn.addEventListener("click", () => {
          items.splice(idx, 1);
          onChange(items);
          redrawPills();
        });
        pill.appendChild(removeBtn);
        tagBox.insertBefore(pill, inlineInput);
      });
    }

    function addPhrase() {
      const val = inlineInput.value.trim();
      if (!val) return;
      if (!items.includes(val)) {
        items.push(val);
        onChange(items);
        redrawPills();
      }
      inlineInput.value = "";
    }

    filterInput.addEventListener("input", () => {
      filterQuery = filterInput.value;
      redrawPills();
    });

    addBtn.addEventListener("click", addPhrase);
    inlineInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addPhrase();
      }
    });

    redrawPills();
    card.stack.appendChild(tagBox);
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
      dashCard.stack,
      "Host (Loopback Only)",
      dash.host || "127.0.0.1",
      allowedHosts,
      (v) => {
        dash.host = v;
      }
    );
    addTextField(
      dashCard.stack,
      "Port",
      dash.port,
      (v) => {
        dash.port = parseIntOr(v, 8765);
      },
      { type: "number", min: 1024, max: 65535 }
    );
    addCheckboxField(
      dashCard.stack,
      "Auto Open Browser",
      dash.auto_open_browser,
      (c) => {
        dash.auto_open_browser = c;
      }
    );
    addInlineNotice(
      dashCard.panelBody,
      state.notices.dashboard ||
        "Host/port changes take effect on next dashboard restart."
    );
    container.appendChild(dashCard.section);

    const pipe = (s.pipeline = s.pipeline || {});
    const maint = (s.maintenance = s.maintenance || {});
    const pathsCard = createFieldGroup(
      "Pipeline Execution & Paths",
      "Control lockfile, digest, backup, and rotating log paths."
    );
    addTextField(pathsCard.stack, "Lockfile Path", pipe.lockfile_path, (v) => {
      pipe.lockfile_path = v.trim();
    });
    addTextField(pathsCard.stack, "Digest Directory", pipe.digest_dir, (v) => {
      pipe.digest_dir = v.trim();
    });
    addTextField(pathsCard.stack, "Backup Dir", maint.backup_dir, (v) => {
      maint.backup_dir = v.trim();
    });
    addTextField(pathsCard.stack, "Log Dir", maint.log_dir, (v) => {
      maint.log_dir = v.trim();
    });
    addTextField(
      pathsCard.stack,
      "Log Max Bytes",
      maint.log_max_bytes,
      (v) => {
        maint.log_max_bytes = parseIntOr(v, 2097152);
      },
      { type: "number", min: 1024 }
    );
    addTextField(
      pathsCard.stack,
      "Log Backup Count",
      maint.log_backup_count,
      (v) => {
        maint.log_backup_count = parseIntOr(v, 5);
      },
      { type: "number", min: 1 }
    );
    container.appendChild(pathsCard.section);

    const sched = (s.scheduler = s.scheduler || {});
    const schedCard = createFieldGroup("Windows Task Scheduler");
    addTextField(schedCard.stack, "Task Name", sched.task_name, (v) => {
      sched.task_name = v.trim();
    });
    addTextField(
      schedCard.stack,
      "Run Time (24h HH:MM)",
      sched.run_time,
      (v) => {
        sched.run_time = v.trim();
      },
      { placeholder: "08:00" }
    );
    addTextField(schedCard.stack, "Default Args", sched.default_args, (v) => {
      sched.default_args = v.trim();
    });
    addInlineNotice(
      schedCard.panelBody,
      state.notices.scheduler ||
        "Run setup_scheduler.bat --install after changing scheduler settings."
    );

    const schedPanel = document.createElement("div");
    schedPanel.className = "settings-scheduler-panel";

    const schedActions = document.createElement("div");
    schedActions.className = "action-buttons";

    const statusBtn = document.createElement("button");
    statusBtn.type = "button";
    statusBtn.id = "scheduler-check-status-btn";
    statusBtn.className = "btn btn-secondary btn-sm";
    statusBtn.textContent = "Check Status";
    statusBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "status" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(statusBtn, true);
    }
    statusBtn.addEventListener("click", () => runSchedulerAction("status"));

    const enableBtn = document.createElement("button");
    enableBtn.type = "button";
    enableBtn.id = "scheduler-enable-btn";
    enableBtn.className = "btn btn-primary btn-sm";
    enableBtn.textContent = "Enable Schedule";
    enableBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "install" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(enableBtn, true);
    }
    enableBtn.addEventListener("click", () => runSchedulerAction("install"));

    const disableBtn = document.createElement("button");
    disableBtn.type = "button";
    disableBtn.id = "scheduler-disable-btn";
    disableBtn.className = "btn btn-danger btn-sm";
    disableBtn.textContent = "Disable Schedule";
    disableBtn.disabled = state.schedulerLoading;
    if (state.schedulerLoading && state.schedulerAction === "uninstall" && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(disableBtn, true);
    }
    disableBtn.addEventListener("click", () => runSchedulerAction("uninstall"));

    schedActions.appendChild(statusBtn);
    schedActions.appendChild(enableBtn);
    schedActions.appendChild(disableBtn);
    schedPanel.appendChild(schedActions);

    const statusBox = document.createElement("div");
    statusBox.id = "scheduler-live-status";
    statusBox.className = "settings-scheduler-status mono";
    statusBox.textContent = formatSchedulerStatus(state.schedulerStatus);
    schedPanel.appendChild(statusBox);

    schedCard.panelBody.appendChild(schedPanel);
    container.appendChild(schedCard.section);
  }

  function formatSchedulerStatus(res) {
    if (state.schedulerLoading) {
      return "Checking Windows Task Scheduler...";
    }
    if (!res) {
      return "Status not checked yet. Click 'Check Status' to query Windows Task Scheduler.";
    }
    if (res.error) {
      return `Scheduler check error: ${res.error}`;
    }
    const parts = [];
    if (typeof res.installed === "boolean") {
      parts.push(`Installed: ${res.installed ? "Yes" : "No"}`);
    } else if (typeof res.enabled === "boolean") {
      parts.push(`Enabled: ${res.enabled ? "Yes" : "No"}`);
    }
    if (res.task_name) parts.push(`Task: ${res.task_name}`);
    if (res.run_time) parts.push(`Time: ${res.run_time}`);
    if (res.returncode !== undefined && res.returncode !== null) {
      parts.push(`Exit: ${res.returncode}`);
    }
    const summary = parts.join(" | ");
    const detail = (res.message || res.stdout || res.stderr || "").trim();
    return [summary, detail].filter(Boolean).join("\n") || "Scheduler status updated.";
  }

  async function runSchedulerAction(action, opts = {}) {
    if (state.schedulerLoading) return;
    state.schedulerLoading = true;
    state.schedulerAction = action;
    if (!opts.silent) render();

    try {
      const endpoint =
        action === "install"
          ? "/api/ops/scheduler/install"
          : action === "uninstall"
            ? "/api/ops/scheduler/uninstall"
            : "/api/ops/scheduler/status";
      const method = action === "status" ? "GET" : "POST";
      const data = await apiFetch(endpoint, { method });
      state.schedulerStatus = data || {};
      if (!opts.silent) {
        const msg =
          data?.message ||
          (action === "install"
            ? "Windows daily schedule enabled."
            : action === "uninstall"
              ? "Windows daily schedule disabled."
              : "Scheduler status refreshed.");
        showToast(msg, data?.ok === false ? "error" : "success");
      }
    } catch (err) {
      state.schedulerStatus = { error: err.message || String(err) };
      if (!opts.silent) {
        showToast(`Scheduler ${action} failed: ${err.message}`, "error");
      }
    } finally {
      state.schedulerLoading = false;
      state.schedulerAction = null;
      render();
    }
  }

  function normalizePromptsResponse(data) {
    if (Array.isArray(data?.prompts)) {
      return data.prompts;
    }
    if (Array.isArray(data?.items)) {
      return data.items;
    }
    if (Array.isArray(data)) {
      return data;
    }
    const source = data?.prompts && typeof data.prompts === "object" ? data.prompts : data;
    if (source && typeof source === "object") {
      return Object.entries(source)
        .filter(([, val]) => val && typeof val === "object")
        .map(([key, val]) => ({ key, ...val }));
    }
    return [];
  }

  async function loadPrompts() {
    if (state.promptsLoading) return;
    state.promptsLoading = true;
    state.promptsError = null;
    render();

    try {
      const data = await apiFetch("/api/settings/prompts");
      state.prompts = normalizePromptsResponse(data).map((item) => ({
        ...item,
        draftContent: item.content ?? "",
        saving: false,
        resetting: false,
        statusMsg: "",
        statusKind: "",
      }));
      state.promptsLoaded = true;
    } catch (err) {
      state.promptsError = err.message || String(err);
    } finally {
      state.promptsLoading = false;
      render();
    }
  }

  function renderAiSettingsConfig(container, s) {
    const llm = (s.llm = s.llm || {});
    const llmCard = createFieldGroup(
      "LLM Configuration",
      "Default model, CLI command, and stage model overrides (leave blank to use default_model)."
    );
    addTextField(llmCard.stack, "Default Model", llm.default_model, (v) => {
      llm.default_model = v.trim();
    });
    addTextField(llmCard.stack, "CLI Command", llm.cli_command, (v) => {
      llm.cli_command = v.trim();
    });
    addTextField(
      llmCard.stack,
      "AI Filter Fit Model (Optional)",
      llm.fit_model,
      (v) => {
        llm.fit_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.stack,
      "Tailor Model (Optional)",
      llm.tailor_model,
      (v) => {
        llm.tailor_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.stack,
      "Tailor Fallback Model (Optional)",
      llm.tailor_fallback_model,
      (v) => {
        llm.tailor_fallback_model = parseNullableString(v);
      },
      { placeholder: "Optional fallback" }
    );
    addTextField(
      llmCard.stack,
      "Answer Drafting Model (Optional)",
      llm.answer_drafting_model,
      (v) => {
        llm.answer_drafting_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    addTextField(
      llmCard.stack,
      "Custom Site Assist Model (Optional)",
      llm.custom_site_assist_model,
      (v) => {
        llm.custom_site_assist_model = parseNullableString(v);
      },
      { placeholder: "Uses default_model" }
    );
    container.appendChild(llmCard.section);

    const draft = (s.answer_drafting = s.answer_drafting || {});
    const draftCard = createFieldGroup("Answer Drafting");
    addCheckboxField(
      draftCard.stack,
      "Auto-Draft Unmatched Questions (AI)",
      draft.enabled,
      (c) => {
        draft.enabled = c;
        draft.auto_draft_on_apply = c;
      },
      {
        hint: "When off, unmatched application questions stay blank. When on, AI drafts answers and tags them 'Auto' in Q&A for review.",
      }
    );
    addCheckboxField(
      draftCard.stack,
      "Forbid Em-Dashes",
      draft.forbid_em_dashes,
      (c) => {
        draft.forbid_em_dashes = c;
      }
    );
    addTextField(
      draftCard.stack,
      "Timeout (sec)",
      draft.timeout_sec,
      (v) => {
        draft.timeout_sec = parseIntOr(v, 90);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      draftCard.stack,
      "Max Words Default",
      draft.max_words_default,
      (v) => {
        draft.max_words_default = parseIntOr(v, 120);
      },
      { type: "number", min: 1 }
    );
    addTextField(
      draftCard.stack,
      "Similarity Reuse Threshold",
      draft.similarity_reuse_threshold,
      (v) => {
        draft.similarity_reuse_threshold = parseFloatOr(v, 0.88);
      },
      { type: "number", min: 0, max: 1, step: 0.01 }
    );
    container.appendChild(draftCard.section);
  }

  function renderAiPrompts(container) {
    const warnBanner = document.createElement("div");
    warnBanner.className = "danger-zone-warning";
    warnBanner.style.marginBottom = "12px";
    warnBanner.setAttribute("role", "alert");
    warnBanner.textContent =
      "WARNING: These instructions are sent as prompts to your AI agent. Modifying them may increase token usage and cause other unexpected and possibly very bad effects. Be careful making changes in this section!";
    container.appendChild(warnBanner);

    if (state.promptsLoading && !state.prompts.length) {
      const loading = document.createElement("p");
      loading.className = "settings-loading";
      loading.textContent = "Loading AI instructions...";
      container.appendChild(loading);
      return;
    }

    if (state.promptsError) {
      const errBox = document.createElement("div");
      errBox.className = "settings-banner settings-banner-error";
      errBox.textContent = `Failed to load AI instructions: ${state.promptsError}`;
      container.appendChild(errBox);
    }

    if (!state.prompts.length) {
      const empty = document.createElement("p");
      empty.className = "settings-loading";
      empty.textContent = "No AI instruction prompts available.";
      container.appendChild(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "settings-prompts-list";

    state.prompts.forEach((item) => {
      const key = String(item.key || "");
      const card = document.createElement("section");
      card.className = "card settings-prompt-card";
      card.dataset.promptKey = key;

      const header = document.createElement("div");
      header.className = "card-header";

      const titleWrap = document.createElement("div");
      const h2 = document.createElement("h2");
      h2.textContent = item.label || item.title || key;
      titleWrap.appendChild(h2);
      if (item.description) {
        const desc = document.createElement("p");
        desc.className = "card-subtitle muted";
        desc.textContent = item.description;
        titleWrap.appendChild(desc);
      }

      const metaWrap = document.createElement("div");
      metaWrap.className = "settings-prompt-header-meta";

      const keyBadge = document.createElement("span");
      keyBadge.className = "badge badge-neutral mono";
      keyBadge.textContent = key;
      metaWrap.appendChild(keyBadge);

      const isOverride = Boolean(item.is_override || item.is_custom);
      const modeBadge = document.createElement("span");
      modeBadge.className = isOverride ? "badge badge-accent" : "badge badge-neutral";
      modeBadge.textContent = isOverride ? "Customized" : "Default";
      metaWrap.appendChild(modeBadge);

      header.appendChild(titleWrap);
      header.appendChild(metaWrap);
      card.appendChild(header);

      const body = document.createElement("div");
      body.className = "rb-panel-body";

      const textarea = document.createElement("textarea");
      textarea.className = "mono settings-prompt-textarea";
      textarea.value = item.draftContent ?? item.content ?? "";
      textarea.addEventListener("input", () => {
        item.draftContent = textarea.value;
      });
      body.appendChild(textarea);

      const actions = document.createElement("div");
      actions.className = "action-buttons";

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-primary btn-sm";
      saveBtn.textContent = item.saving ? "Saving..." : "Save";
      saveBtn.disabled = Boolean(item.saving || item.resetting);
      if (item.saving && typeof pr().setButtonLoading === "function") {
        pr().setButtonLoading(saveBtn, true, "Saving...");
      }
      saveBtn.addEventListener("click", async () => {
        item.saving = true;
        item.statusMsg = "";
        render();
        try {
          const res = await apiFetch(`/api/settings/prompts/${encodeURIComponent(key)}`, {
            method: "PUT",
            body: JSON.stringify({ content: item.draftContent ?? "" }),
          });
          const nextContent =
            res?.content ?? res?.prompt?.content ?? item.draftContent ?? "";
          item.content = nextContent;
          item.draftContent = nextContent;
          item.is_override = true;
          item.statusMsg = "Saved custom instruction override.";
          item.statusKind = "success";
          showToast(`Saved instruction '${key}'.`, "success");
          window.dispatchEvent(new CustomEvent("pr:prompts-updated"));
        } catch (err) {
          item.statusMsg = `Save failed: ${err.message}`;
          item.statusKind = "error";
          showToast(`Save instruction failed: ${err.message}`, "error");
        } finally {
          item.saving = false;
          render();
        }
      });

      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "btn btn-warn btn-sm";
      resetBtn.textContent = item.resetting ? "Resetting..." : "Reset to Default";
      resetBtn.disabled = Boolean(item.saving || item.resetting);
      if (item.resetting && typeof pr().setButtonLoading === "function") {
        pr().setButtonLoading(resetBtn, true, "Resetting...");
      }
      resetBtn.addEventListener("click", async () => {
        if (!window.confirm(`Reset '${item.label || key}' back to the built-in default?`)) {
          return;
        }
        item.resetting = true;
        item.statusMsg = "";
        render();
        try {
          const res = await apiFetch(
            `/api/settings/prompts/${encodeURIComponent(key)}/reset`,
            { method: "POST" }
          );
          const nextContent =
            res?.content ?? res?.default_content ?? res?.prompt?.content ?? item.content ?? "";
          item.content = nextContent;
          item.draftContent = nextContent;
          item.is_override = false;
          item.statusMsg = "Reset to built-in default.";
          item.statusKind = "success";
          showToast(`Reset instruction '${key}' to default.`, "success");
          window.dispatchEvent(new CustomEvent("pr:prompts-updated"));
        } catch (err) {
          item.statusMsg = `Reset failed: ${err.message}`;
          item.statusKind = "error";
          showToast(`Reset instruction failed: ${err.message}`, "error");
        } finally {
          item.resetting = false;
          render();
        }
      });

      actions.appendChild(saveBtn);
      actions.appendChild(resetBtn);
      body.appendChild(actions);

      if (item.statusMsg) {
        const statusEl = document.createElement("p");
        statusEl.className =
          "settings-prompt-status mono " +
          (item.statusKind === "error" ? "danger-zone-subtitle" : "muted");
        statusEl.textContent = item.statusMsg;
        body.appendChild(statusEl);
      }

      card.appendChild(body);
      list.appendChild(card);
    });

    container.appendChild(list);
  }

  async function saveSettings() {
    if (!state.settings || state.saving) return;
    state.saving = true;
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
      showToast(
        "Settings saved to settings.yaml and applied to dashboard actions.",
        "success"
      );
      window.dispatchEvent(new CustomEvent("pr:settings-saved", { detail: { source: "settings-tab" } }));
    } catch (err) {
      showToast(`Settings save failed: ${err.message || String(err)}`, "error");
    } finally {
      state.saving = false;
      render();
    }
  }

  async function loadSettings() {
    if (state.loading) return;
    state.loading = true;
    state.loadError = null;
    render();
    try {
      const data = await apiFetch("/api/settings");
      state.settings = deepClone(data.settings || {});
      state.lockedSafety = data.locked_safety || null;
      state.notices = data.notices || state.notices;
      state.loaded = true;
    } catch (err) {
      state.loadError = err.message || String(err);
      showToast(`Failed to load settings: ${state.loadError}`, "error");
    } finally {
      state.loading = false;
      render();
    }
  }

  function appendStickySaveBar(configPanels) {
    const stickyBar = document.createElement("div");
    stickyBar.className = "settings-sticky-save-bar";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "settings-save-btn";
    saveBtn.className = "btn btn-primary";
    saveBtn.disabled = state.saving;
    saveBtn.textContent = state.saving ? "Saving..." : "Save";
    if (state.saving && typeof pr().setButtonLoading === "function") {
      pr().setButtonLoading(saveBtn, true, "Saving...");
    }
    saveBtn.addEventListener("click", saveSettings);
    stickyBar.appendChild(saveBtn);
    configPanels.appendChild(stickyBar);
  }

  function render() {
    const els = ensureContainers();
    if (!els) return;
    const { subtabsBar, configPanels } = els;

    renderSubtabsBar(subtabsBar);

    configPanels.style.display = "";
    configPanels.innerHTML = "";

    if (state.activeSubtab === "ai-prompts") {
      const body = document.createElement("div");
      body.className = "settings-config-body";
      if (state.loading && !state.settings) {
        const loading = document.createElement("p");
        loading.className = "settings-loading";
        loading.textContent = "Loading settings...";
        body.appendChild(loading);
      } else if (state.settings) {
        renderAiSettingsConfig(body, state.settings);
      } else if (state.loadError) {
        const empty = document.createElement("p");
        empty.className = "settings-loading";
        empty.textContent = `Failed to load settings: ${state.loadError}`;
        body.appendChild(empty);
      }
      renderAiPrompts(body);
      configPanels.appendChild(body);
      if (state.settings) {
        appendStickySaveBar(configPanels);
      }
      return;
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
      empty.textContent = state.loadError
        ? `Failed to load settings: ${state.loadError}`
        : "Settings unavailable.";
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
    appendStickySaveBar(configPanels);
  }

  window.addEventListener("pause-resume:tab", (ev) => {
    if (ev && ev.detail && ev.detail.tab === "ops") {
      render();
      if (!state.loaded && !state.loading) {
        loadSettings();
      }
      if (state.activeSubtab === "ai-prompts") {
        if (!state.promptsLoaded && !state.promptsLoading) {
          loadPrompts();
        }
      } else if (
        state.activeSubtab === "system-scheduler" &&
        !state.schedulerStatus &&
        !state.schedulerLoading
      ) {
        runSchedulerAction("status", { silent: true });
      }
    }
  });

  window.addEventListener("pause-resume:refresh", () => {
    loadSettings();
    if (state.activeSubtab === "ai-prompts") {
      loadPrompts();
    } else if (state.activeSubtab === "system-scheduler") {
      runSchedulerAction("status", { silent: true });
    }
  });

  window.addEventListener("pr:settings-saved", (ev) => {
    if (ev && ev.detail && ev.detail.source === "settings-tab") return;
    loadSettings();
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", render);
  } else {
    render();
  }
})();
