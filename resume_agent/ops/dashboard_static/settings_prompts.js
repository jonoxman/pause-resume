(function () {
  "use strict";

  const S = window.PauseResumeSettingsSections;
  const {
    createFieldGroup,
    addTextField,
    addCheckboxField,
    addSelectField,
    parseNullableString,
    parseIntOr,
  } = S;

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


  window.PauseResumeSettingsPrompts = {
    renderChipEditor,
    renderDetectionPhrases,
    normalizePromptsResponse,
    renderAiSettingsConfig,
  };
})();
