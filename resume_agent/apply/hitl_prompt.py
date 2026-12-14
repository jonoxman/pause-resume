"""Interactive HITL disposition prompt loop for job applications."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from resume_agent.core import db as default_db
from resume_agent.apply.adapters import (
    PrefillReport,
    capture_filled_custom_answers as default_capture_filled_custom_answers,
)
from resume_agent.apply.browser import (
    save_error_screenshot as default_save_error_screenshot,
)
from resume_agent.apply.field_mapper import FieldSpec, _check_never_auto_fill, _is_sentinel


def _default_normalize_question_key(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def prompt_hitl_action(
    *,
    job_db_id: int,
    report: PrefillReport,
    page: Any,
    apply_config: dict[str, Any],
    db_path: Path | str,
    csv_path: Path | str,
    input_fn: Callable[[str], str],
    print_fn: Callable[[str], None],
    profile: Optional[dict[str, Any]] = None,
    job: Optional[Mapping[str, Any]] = None,
    db_module: Any = default_db,
    capture_fn: Callable[..., dict[str, str]] = default_capture_filled_custom_answers,
    screenshot_fn: Callable[..., Any] = default_save_error_screenshot,
    inject_fn: Optional[Callable[..., int]] = None,
    normalize_key_fn: Callable[[str], str] = _default_normalize_question_key,
) -> bool:
    """
    Runs the interactive HITL disposition prompt for a single job.
    Returns True if the user requested to quit the entire session, False otherwise.
    """
    prompt_text = (
        "[s] Submitted  [c] Capture custom answers  [d] Draft unanswered  "
        "[r] Defer (READY_FOR_REVIEW)  [x] Closed/Skip  [f] Failed  [q] Quit: "
    )
    while True:
        try:
            raw_choice = input_fn(prompt_text)
        except EOFError:
            raw_choice = "q"
        choice = (raw_choice or "").strip().lower()

        if choice == "s":
            db_module.record_apply_outcome(
                job_db_id,
                "SUBMITTED",
                note="Submitted via HITL",
                db_path=db_path,
                csv_path=csv_path,
            )
            print_fn(f"[DB #{job_db_id}] Marked SUBMITTED.")
            return False

        if choice == "c":
            if page is None:
                print_fn("No live browser page for manual_assist; cannot capture DOM custom answers.")
                continue
            captured = capture_fn(page, report.unanswered_questions)
            saved_count = 0
            upsert_pool = getattr(db_module, "upsert_pool_answer", None)
            for q_label, answer_text in captured.items():
                cleaned = (answer_text or "").strip() if isinstance(answer_text, str) else ""
                if not q_label or not cleaned or _is_sentinel(cleaned):
                    continue
                if callable(upsert_pool):
                    try:
                        upsert_pool(
                            q_label,
                            cleaned,
                            tag="Human",
                            db_path=db_path,
                        )
                        saved_count += 1
                    except ValueError as exc:
                        print_fn(f"[SKIP] {q_label}: {exc}")
            print_fn(f"Captured {saved_count} custom answer(s) into Answer Pool as Human.")
            continue

        if choice == "d":
            raw_questions = [
                str(q.get("label") or "").strip()
                for q in report.unanswered_questions
                if str(q.get("label") or "").strip()
            ]
            questions: list[str] = []
            seen_q_keys: set[str] = set()
            for q_text in raw_questions:
                q_key = normalize_key_fn(q_text)
                if q_key and q_key not in seen_q_keys:
                    seen_q_keys.add(q_key)
                    questions.append(q_text)
            if not questions:
                print_fn("No unanswered custom questions recorded for this job.")
                continue

            import resume_agent.apply.answer_drafter as answer_drafter

            job_ctx = dict(job) if isinstance(job, Mapping) else (db_module.get_job(job_db_id, db_path=db_path) or {})
            upsert_pool = getattr(db_module, "upsert_pool_answer", None)
            injectable: list[tuple[str, str]] = []
            for q_text in questions:
                blocked_term = _check_never_auto_fill(FieldSpec(label=q_text), profile or {})
                if blocked_term is not None:
                    print_fn(
                        f"[DRAFT BLOCKED_NEVER_AUTO_FILL] Q: {q_text} "
                        f"(Blocked by never_auto_fill: {blocked_term})"
                    )
                    continue

                ans_text = answer_drafter.draft_pool_answer(
                    q_text,
                    job=job_ctx,
                    profile=profile,
                    apply_config=apply_config,
                )
                clean_ans = (ans_text or "").strip() if isinstance(ans_text, str) else ""
                if clean_ans and not _is_sentinel(clean_ans):
                    if callable(upsert_pool):
                        try:
                            upsert_pool(q_text, clean_ans, tag="Auto", db_path=db_path)
                        except ValueError:
                            pass
                    print_fn(f"[LLM DRAFT - REVIEW BEFORE SUBMIT] (Auto) Q: {q_text}")
                    print_fn(f"  {clean_ans}")
                    injectable.append((q_text, clean_ans))
                else:
                    print_fn(f"[DRAFT FAILED] Q: {q_text} (Could not generate a valid answer.)")

            if injectable and page is not None and inject_fn is not None:
                try:
                    inject_choice = input_fn("Inject approved draft(s) into the open form? [y/N]: ")
                except EOFError:
                    inject_choice = "n"
                if str(inject_choice or "").strip().lower() in ("y", "yes"):
                    paused_labels = {
                        normalize_key_fn(p.get("label", ""))
                        for p in report.paused_fields
                    }
                    count = inject_fn(
                        page,
                        injectable,
                        profile=profile or {},
                        paused_labels=paused_labels,
                        pacing=dict(apply_config.get("pacing", {})),
                    )
                    print_fn(f"Injected {count} draft answer(s) into the open form.")
            continue

        if choice == "r":
            db_module.record_apply_outcome(
                job_db_id,
                "READY_FOR_REVIEW",
                note="Deferred for review",
                db_path=db_path,
                csv_path=csv_path,
            )
            print_fn(f"[DB #{job_db_id}] Marked READY_FOR_REVIEW.")
            return False

        if choice == "x":
            try:
                note_raw = input_fn("Optional note for Closed/Skip (Enter for default): ")
            except EOFError:
                note_raw = ""
            note = (note_raw or "").strip() or "Closed or skipped"
            db_module.record_apply_outcome(
                job_db_id,
                "CLOSED_OR_SKIPPED",
                note=note,
                db_path=db_path,
                csv_path=csv_path,
            )
            print_fn(f"[DB #{job_db_id}] Marked CLOSED_OR_SKIPPED.")
            return False

        if choice == "f":
            try:
                note_raw = input_fn("Optional failure note (Enter for default): ")
            except EOFError:
                note_raw = ""
            cleaned_note = (note_raw or "").strip()
            note = cleaned_note or "Marked failed in HITL"
            attempt_error = cleaned_note or report.error_message or "Marked failed in HITL"

            safety = apply_config.get("safety", {})
            if page is not None and safety.get("screenshot_on_error"):
                shot_dir = safety.get("screenshot_dir", "data/apply_screenshots")
                shot_path = screenshot_fn(page, job_db_id, shot_dir, tag="failed")
                if shot_path:
                    print_fn(f"Saved error screenshot: {shot_path}")

            db_module.record_apply_outcome(
                job_db_id,
                "FAILED",
                note=note,
                attempt_error=attempt_error,
                db_path=db_path,
                csv_path=csv_path,
            )
            print_fn(f"[DB #{job_db_id}] Marked FAILED.")
            return False

        if choice == "q":
            print_fn("Quitting HITL session without altering current job status.")
            return True

        print_fn("Invalid choice. Enter s, c, d, r, x, f, or q.")
