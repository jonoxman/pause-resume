(function () {
  "use strict";

  const S = window.PauseResumeSettingsSections;
  const {
    createFieldGroup,
    buildChipEditorControl,
    addTextField,
    addCheckboxField,
    parseIntOr,
    parseFloatOr,
  } = S;

  function renderChipEditor(container, title, description, items, onChange) {
    const card = createFieldGroup(title, description);
    card.stack.appendChild(buildChipEditorControl(items, onChange));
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
      "AI model slug and CLI command used across all pipeline stages."
    );
    addTextField(llmCard.stack, "Model Slug", llm.default_model, (v) => {
      llm.default_model = v.trim();
    });
    addTextField(llmCard.stack, "CLI Command", llm.cli_command, (v) => {
      llm.cli_command = v.trim();
    });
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
