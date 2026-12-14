(function () {
  "use strict";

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


  window.PauseResumeSettingsSections = {
    createFieldGroup,
    createSettingRow,
    addTextField,
    addCheckboxField,
    addSelectField,
    addLockedIndicator,
    addInlineNotice,
    parseNullableString,
    parseIntOr,
    parseFloatOr,
    parseOptionalPosInt,
    renderAiPipeline,
    renderBrowserAssist,
  };
})();
