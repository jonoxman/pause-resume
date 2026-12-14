"""Unit tests for ARCH-10 module decomposition and backwards-compatible seams."""

from __future__ import annotations

from types import SimpleNamespace

from resume_agent.apply import answer_drafter, apply_jobs, draft_prompts, field_mapper, field_rules, hitl_prompt
from resume_agent.apply.adapters import action_executor, custom_ai, dom_snapshot
from resume_agent.apply.adapters.base import PrefillReport
from resume_agent.core import latex_text
from resume_agent.tailoring import page_fitter, prompt_builder, run_agent


def test_latex_text_cleaning_and_answer_drafter_delegation() -> None:
    raw_commented = "Keep this 100\\% real % strip this comment\n   % pure comment line\nNext line"
    assert latex_text.strip_latex_comments(raw_commented) == "Keep this 100\\% real \nNext line"

    escaped = r"A \& B, 50\%, \$10, \#1, foo\_bar, \{x\}, a~b"
    assert latex_text.unescape_latex(escaped, include_tilde=False) == "A & B, 50%, $10, #1, foo_bar, {x}, a~b"
    assert latex_text.unescape_latex(escaped, include_tilde=True) == "A & B, 50%, $10, #1, foo_bar, {x}, a b"

    inline = r"\textbf{Built} \href{https://example.com}{Fast API} & CLI~tool \\"
    assert latex_text.clean_latex_inline(inline) == "Built Fast API CLI tool"
    assert latex_text.clean_latex_inline("   ") == ""

    tex_doc = (
        r"\documentclass{article}" "\n"
        r"\begin{document}" "\n"
        r"% hidden comment" "\n"
        r"\section{Experience}" "\n"
        r"\item \textbf{Engineer} at \href{https://acme.test}{Acme} — 99\% uptime." "\n"
        r"\end{document}"
    )
    cleaned = latex_text.clean_latex_resume(tex_doc)
    assert "hidden comment" not in cleaned
    assert "=== Experience ===" in cleaned
    assert "- Engineer at Acme (https://acme.test) — 99% uptime." in cleaned

    assert answer_drafter.clean_latex_resume is latex_text.clean_latex_resume
    assert answer_drafter.clean_latex_resume(tex_doc) == cleaned


def test_tailoring_modules_importable_and_run_agent_reexports() -> None:
    assert run_agent.fit_and_compile_selection is page_fitter.fit_and_compile_selection
    assert run_agent._remove_bullet_from_selection is page_fitter._remove_bullet_from_selection
    assert run_agent.build_selection_prompt is prompt_builder.build_selection_prompt
    assert run_agent.build_batch_selection_prompt is prompt_builder.build_batch_selection_prompt
    assert run_agent._build_resume_catalog is prompt_builder._build_resume_catalog
    assert run_agent._format_filter_context_header is prompt_builder._format_filter_context_header


def test_custom_ai_dom_snapshot_and_action_executor_seams(monkeypatch) -> None:
    assert "submit" in dom_snapshot.SUBMIT_DOM_CHECK_JS
    adapter = custom_ai.CustomAIAdapter(profile={}, apply_config={})

    class _FailPage:
        def evaluate(self, *_args, **_kwargs):
            raise RuntimeError("dom error")

    class _SafePage:
        def __init__(self, unsafe: bool) -> None:
            self.unsafe = unsafe
            self.locators: list[str] = []

        def evaluate(self, *_args, **_kwargs):
            return self.unsafe

        def locator(self, selector: str):
            self.locators.append(selector)
            return SimpleNamespace(count=lambda: 1, selector=selector)

    # Fails closed on evaluation error, and mirrors live DOM check otherwise.
    assert adapter._is_live_dom_submit_or_unsafe(_FailPage(), 0) is True
    assert adapter._is_live_dom_submit_or_unsafe(_SafePage(True), 2) is True
    assert adapter._is_live_dom_submit_or_unsafe(_SafePage(False), 2) is False

    safe_page = _SafePage(False)
    adapter._control_locator(safe_page, {"index": 4, "kind": "text"})
    adapter._control_locator(safe_page, {"index": 5, "kind": "radio_group", "radio_name": "work_auth"})
    assert safe_page.locators == [
        '[data-custom-ai-idx="4"]',
        'input[type="radio"][name="work_auth"]',
    ]

    filled: list[str] = []
    selected: list[str] = []
    monkeypatch.setattr(custom_ai, "human_fill", lambda _loc, val, _pacing: filled.append(val))
    monkeypatch.setattr(
        custom_ai,
        "select_option_best_match",
        lambda _page, _loc, val, options=None: selected.append(val) or True,
    )

    assert adapter._fill_control(safe_page, {"index": 1, "kind": "text"}, "Jane Doe", {}) is True
    assert adapter._fill_control(
        safe_page,
        {"index": 2, "kind": "select", "options": ["Yes", "No"]},
        "Yes",
        {},
    ) is True
    assert filled == ["Jane Doe"]
    assert selected == ["Yes"]
    assert action_executor.fill_control(safe_page, {"index": 3, "kind": "file"}, "resume.pdf", {}) is False


def test_apply_reexports_and_hitl_monkeypatch_seams(monkeypatch, tmp_path) -> None:
    # answer_drafter <-> draft_prompts re-exports
    for name in (
        "DEFAULT_MAX_WORDS",
        "MAX_RAW_TEXT_CHARS",
        "BANNED_ANSWER_CLICHES",
        "sanitize_draft_text",
        "_classify_question_budget",
        "_lint_draft_answer",
        "_build_draft_prompt",
        "_build_batch_draft_prompt",
        "_extract_safe_profile_context",
        "_is_sentinel_or_empty",
        "_budget_guidance",
    ):
        assert getattr(answer_drafter, name) is getattr(draft_prompts, name)

    # field_mapper <-> field_rules re-exports
    for name in (
        "SENTINEL_VALUES",
        "SKIPPED_INPUT_TYPES",
        "FieldDecision",
        "FieldSpec",
        "match_option_index",
        "_check_never_auto_fill",
        "_is_sentinel",
        "_parse_yes_no_value",
        "_split_full_name",
        "_canonical_country",
        "_normalize_text",
    ):
        assert getattr(field_mapper, name) is getattr(field_rules, name)

    # apply_jobs._prompt_hitl_action delegates to hitl_prompt.prompt_hitl_action with monkeypatch seams
    assert callable(hitl_prompt.prompt_hitl_action)
    recorded: list[tuple[int, str]] = []
    fake_db = SimpleNamespace(
        record_apply_outcome=lambda job_id, status, **_kw: recorded.append((job_id, status)),
    )
    monkeypatch.setattr(apply_jobs, "db", fake_db)

    outputs: list[str] = []
    report = PrefillReport(job_db_id=42, ats_type="custom", url="https://example.com/apply")
    quit_flag = apply_jobs._prompt_hitl_action(
        job_db_id=42,
        report=report,
        page=None,
        apply_config={},
        db_path=tmp_path / "jobs.db",
        csv_path=tmp_path / "jobs.csv",
        input_fn=lambda _prompt: "s",
        print_fn=outputs.append,
    )
    assert quit_flag is False
    assert recorded == [(42, "SUBMITTED")]
    assert any("Marked SUBMITTED" in line for line in outputs)

    quit_flag_q = apply_jobs._prompt_hitl_action(
        job_db_id=42,
        report=report,
        page=None,
        apply_config={},
        db_path=tmp_path / "jobs.db",
        csv_path=tmp_path / "jobs.csv",
        input_fn=lambda _prompt: "q",
        print_fn=outputs.append,
    )
    assert quit_flag_q is True
