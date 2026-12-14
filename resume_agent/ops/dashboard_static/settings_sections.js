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

  function buildChipEditorControl(items, onChange, opts = {}) {
    const wrap = document.createElement("div");
    wrap.className = "chip-editor-wrap";

    if (opts.searchable !== false) {
      const filterRow = document.createElement("div");
      filterRow.className = "tag-filter-row";
      const filterInput = document.createElement("input");
      filterInput.type = "search";
      filterInput.placeholder = opts.filterPlaceholder || "Filter phrases...";
      filterRow.appendChild(filterInput);
      wrap.appendChild(filterRow);

      filterInput.addEventListener("input", () => {
        filterQuery = filterInput.value;
        redrawPills();
      });
    }

    const tagBox = document.createElement("div");
    tagBox.className = "tag-box";

    const inlineInput = document.createElement("input");
    inlineInput.type = "text";
    inlineInput.className = "tag-inline-input";
    inlineInput.placeholder = opts.inputPlaceholder || "Type phrase and press Enter...";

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
          if (opts.minItems && items.length <= opts.minItems) {
            if (typeof opts.onMinItemsBlocked === "function") {
              opts.onMinItemsBlocked();
            }
            return;
          }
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

    addBtn.addEventListener("click", addPhrase);
    inlineInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addPhrase();
      }
    });

    redrawPills();
    wrap.appendChild(tagBox);
    return wrap;
  }

  function renderAiPipeline(container, s) {
    const extra = arguments[2] || {};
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
      "Deterministic rule filtering batch size."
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
    if (Array.isArray(extra.neverAutoFill)) {
      const chipControl = buildChipEditorControl(
        extra.neverAutoFill,
        (next) => {
          if (typeof extra.onNeverAutoFillChange === "function") {
            extra.onNeverAutoFillChange(next);
          }
        },
        {
          filterPlaceholder: "Filter topics...",
          inputPlaceholder: "Type topic and press Enter...",
          minItems: 1,
          onMinItemsBlocked: extra.onNeverAutoFillMinBlocked,
        }
      );
      createSettingRow(applyCard.stack, "Never Auto-Fill Topics", chipControl, {
        hint: "Form questions matching these topics will never be auto-filled (saved to profile.yaml).",
      });
    } else if (extra.neverAutoFillLoading) {
      addInlineNotice(applyCard.stack, "Loading Never Auto-Fill Topics...");
    }
    container.appendChild(applyCard.section);

    // 6. Maintenance
    const maintCard = createFieldGroup(
      "Maintenance",
      "Job lifecycle thresholds and retention windows."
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
    const browserOptions = ["chrome", "msedge", "chromium"];
    const currentChannel = String(browser.channel || "chrome").trim();
    if (currentChannel && !browserOptions.includes(currentChannel)) {
      browserOptions.push(currentChannel);
    }
    addSelectField(
      browserCard.stack,
      "Preferred Browser",
      currentChannel || "chrome",
      browserOptions,
      (v) => {
        browser.channel = v;
      }
    );
    container.appendChild(browserCard.section);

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
    container.appendChild(diagCard.section);

    const assist = (s.custom_site_assist = s.custom_site_assist || {});
    const assistCard = createFieldGroup("Custom Site Assist");
    addCheckboxField(
      assistCard.stack,
      "Help Fill Custom Company Sites",
      assist.enabled,
      (c) => {
        assist.enabled = c;
      },
      {
        hint: "Uses AI assistance to fill non-standard company application forms while keeping human review before submit.",
      }
    );
    container.appendChild(assistCard.section);
  }


  window.PauseResumeSettingsSections = {
    createFieldGroup,
    createSettingRow,
    buildChipEditorControl,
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
