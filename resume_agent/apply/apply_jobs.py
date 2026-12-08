from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.apply import answer_matcher
from resume_agent.apply.adapters import (
    AshbyAdapter,
    CustomAIAdapter,
    GreenhouseAdapter,
    LeverAdapter,
    ManualAssistAdapter,
    PrefillReport,
    SmartRecruitersAdapter,
    capture_filled_custom_answers,
    is_linkedin_job,
    resolve_adapter_name,
)
from resume_agent.apply.adapters.custom_ai import (
    AUTHENTICATED_PORTAL_ATS_TYPES,
    HARD_BLOCKED_ATS_TYPES,
    _SUBMIT_DOM_CHECK_JS,
)
from resume_agent.apply.browser import (
    StealthBrowserSession,
    human_fill,
    save_error_screenshot,
    select_option_best_match,
)
from resume_agent.apply.field_mapper import FieldSpec, _check_never_auto_fill, _is_sentinel

from resume_agent import PROJECT_ROOT

MANUAL_ATS_TYPES: tuple[str, ...] = (
    "workday",
    "icims",
    "taleo",
    "smartrecruiters",
    "custom",
    "unknown",
    "linkedin_easy_apply",
    "linkedin_external",
    "linkedin",
)

AUTOMATED_ADAPTER_NAMES = frozenset(
    {"greenhouse", "lever", "ashby", "custom_ai", "smartrecruiters"}
)


def _get_adapter_class(adapter_name: str) -> Any:
    """Resolves the adapter class by name so module-level monkeypatching works cleanly."""
    if adapter_name == "greenhouse":
        return GreenhouseAdapter
    if adapter_name == "lever":
        return LeverAdapter
    if adapter_name == "ashby":
        return AshbyAdapter
    if adapter_name == "smartrecruiters":
        return SmartRecruitersAdapter
    if adapter_name == "custom_ai":
        return CustomAIAdapter
    return ManualAssistAdapter


def resolve_ats_filter(ats_arg: str, include_manual: bool = False) -> Optional[tuple[str, ...]]:
    """Parses the --ats flag and --include-manual into an ATS filter tuple or None for all."""
    raw_tokens = [tok.strip().lower() for tok in (ats_arg or "").split(",") if tok.strip()]
    if not raw_tokens:
        raise ValueError("--ats must specify at least one ATS type, 'manual', or 'all'.")

    if "all" in raw_tokens:
        return None

    allowed_tokens = set(db.ALLOWED_ATS_TYPES) | {"manual", "all"}
    expanded: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        if item not in seen:
            seen.add(item)
            expanded.append(item)

    for token in raw_tokens:
        if token not in allowed_tokens:
            raise ValueError(f"Unsupported --ats value '{token}'. Allowed: {sorted(allowed_tokens)}")
        if token == "manual":
            for manual_ats in MANUAL_ATS_TYPES:
                _add(manual_ats)
        else:
            _add(token)

    if include_manual:
        for manual_ats in MANUAL_ATS_TYPES:
            _add(manual_ats)

    return tuple(expanded)


def resolve_pdf_path(job: dict[str, Any], project_root: Path = PROJECT_ROOT) -> Optional[Path]:
    """Resolves a job's tailored_pdf_path against project_root if relative."""
    raw = (job.get("tailored_pdf_path") or "").strip()
    if not raw:
        return None
    pdf_path = Path(raw)
    if not pdf_path.is_absolute():
        pdf_path = project_root / pdf_path
    return pdf_path


def resolve_target_url(job: dict[str, Any]) -> str:
    """Returns the preferred target URL (apply_url first, falling back to canonical_url)."""
    return (job.get("apply_url") or job.get("canonical_url") or "").strip()


def resolve_effective_adapter(
    job: Mapping[str, Any],
    *,
    ats_arg: str,
    apply_config: Mapping[str, Any],
    enable_custom_ai: Optional[bool] = None,
    bypass_ats_arg: bool = False,
    include_login_required: bool = False,
) -> str:
    """
    Resolves the runtime adapter for a job, routing eligible custom/smartrecruiters
    (and opt-in authenticated workday/icims/taleo) jobs to custom_ai while forcing
    LinkedIn jobs to manual_assist.
    """
    base_adapter = resolve_adapter_name(job)
    if base_adapter != "manual_assist":
        return base_adapter
    if enable_custom_ai is False:
        return "manual_assist"
    if is_linkedin_job(job):
        return "manual_assist"

    csa_cfg = apply_config.get("custom_site_assist") if isinstance(apply_config, Mapping) else None
    if not isinstance(csa_cfg, Mapping):
        csa_cfg = {}

    allow_auth = bool(csa_cfg.get("allow_authenticated_portals", False))
    job_ats = str(job.get("ats_type") or "unknown").strip().lower()
    if job_ats in HARD_BLOCKED_ATS_TYPES:
        return "manual_assist"
    if bool(job.get("requires_login")) and not allow_auth:
        return "manual_assist"

    raw_tokens = [tok.strip().lower() for tok in (ats_arg or "").split(",") if tok.strip()]
    custom_ai_active = (
        enable_custom_ai is True
        or (
            enable_custom_ai is None
            and bool(csa_cfg.get("enabled", False))
            and (
                bypass_ats_arg
                or any(
                    tok in ("custom", "smartrecruiters", "workday", "icims", "taleo", "all")
                    for tok in raw_tokens
                )
            )
        )
    )
    if not custom_ai_active:
        return "manual_assist"

    if job_ats in AUTHENTICATED_PORTAL_ATS_TYPES:
        if allow_auth and (include_login_required or bypass_ats_arg):
            return "custom_ai"
        return "manual_assist"

    raw_allowed = csa_cfg.get("allowed_ats_types", ("custom", "smartrecruiters"))
    allowed_ats = {
        str(item).strip().lower()
        for item in (raw_allowed if isinstance(raw_allowed, (list, tuple, set)) else ())
        if str(item).strip()
    } - HARD_BLOCKED_ATS_TYPES

    if job_ats not in allowed_ats:
        return "manual_assist"
    return "custom_ai"


def _resolve_default_ats_arg(
    ats_arg: Optional[str],
    apply_config: Mapping[str, Any],
    enable_custom_ai: Optional[bool],
) -> str:
    """Expands default --ats to include custom/smartrecruiters when custom_site_assist is enabled."""
    if ats_arg is not None:
        return ats_arg
    tokens = ["greenhouse", "lever", "ashby"]
    csa_cfg = apply_config.get("custom_site_assist") if isinstance(apply_config, Mapping) else None
    if isinstance(csa_cfg, Mapping) and csa_cfg.get("enabled") and enable_custom_ai is not False:
        for extra in ("custom", "smartrecruiters"):
            if extra not in tokens:
                tokens.append(extra)
        raw_allowed = csa_cfg.get("allowed_ats_types") or []
        for candidate in ("workable", "recruitee", "rippling"):
            if candidate in [str(x).strip().lower() for x in raw_allowed] and candidate in db.ALLOWED_ATS_TYPES:
                if candidate not in tokens:
                    tokens.append(candidate)
    return ",".join(tokens)


def validate_apply_safety(apply_config: dict[str, Any]) -> None:
    """Hard-enforces never_auto_submit=True before running any application workflow."""
    safety = apply_config.get("safety") if isinstance(apply_config, dict) else None
    if not isinstance(safety, dict) or safety.get("never_auto_submit") is not True:
        raise config_loader.ConfigValidationError(
            "Safety violation: apply_config['safety']['never_auto_submit'] must be True."
        )


def format_review_card(job: dict[str, Any], pdf_path: Path, report: PrefillReport) -> str:
    """Formats a scannable terminal HITL review card for a prefilled job."""
    job_db_id = job["id"]
    company = (job.get("company") or "Unknown Company").strip()
    role = (job.get("role") or "Unknown Role").strip()
    ats_type = report.ats_type or job.get("ats_type") or "unknown"
    fit_score = job.get("fit_score")
    fit_display = str(fit_score) if fit_score is not None else "?"
    target_url = report.url or resolve_target_url(job)
    uploaded_label = "YES" if report.resume_uploaded else "NO"

    lines: list[str] = [
        "=" * 78,
        f"[DB #{job_db_id}] {company} — {role} | ATS: {ats_type} | Fit: {fit_display}/10",
        f"URL: {target_url or '(none)'}",
        f"PDF: {pdf_path.name} (Uploaded: {uploaded_label})",
    ]

    warning_lines: list[str] = []
    if report.page_status == "closed":
        warning_lines.append("Page status is CLOSED — posting may no longer be accepting applications.")
    elif report.page_status in ("captcha_or_blocked", "login_required", "error"):
        warning_lines.append(f"Page status: {report.page_status}")
    if report.error_message:
        warning_lines.append(f"Error: {report.error_message}")
    for kw in report.knockout_warnings:
        warning_lines.append(f"Knockout phrase detected: {kw}")

    if warning_lines:
        lines.append("-" * 78)
        lines.append("WARNING:")
        for w in warning_lines:
            lines.append(f"  [!] {w}")

    lines.append("-" * 78)
    lines.append(f"Auto-filled fields ({len(report.filled_fields)}):")
    if not report.filled_fields:
        lines.append("  (none)")
    else:
        for item in report.filled_fields:
            label = item.get("label") or "(unlabeled)"
            val = item.get("value")
            val_display = "" if val is None else str(val)
            if item.get("highlight_for_review"):
                lines.append(f"  [REVIEW] {label}: {val_display}")
            else:
                lines.append(f"  - {label}: {val_display}")

    lines.append(f"PAUSED fields ({len(report.paused_fields)}):")
    if not report.paused_fields:
        lines.append("  (none)")
    else:
        for item in report.paused_fields:
            label = item.get("label") or "(unlabeled)"
            reason = item.get("reason") or "paused"
            lines.append(f"  - {label} ({reason})")

    lines.append(f"UNANSWERED custom questions ({len(report.unanswered_questions)}):")
    if not report.unanswered_questions:
        lines.append("  (none)")
    else:
        for idx, q in enumerate(report.unanswered_questions, start=1):
            label = q.get("label") or "(unlabeled)"
            req_tag = " [required]" if q.get("required") else ""
            lines.append(f"  {idx}. {label}{req_tag}")

    lines.append("=" * 78)
    return "\n".join(lines)


def _save_unanswered_questions(
    job_db_id: int,
    unanswered_questions: Sequence[dict[str, Any]],
    db_path: Path | str,
) -> None:
    """Deprecated no-op: unanswered questions are no longer written to per-job application_answers."""
    return None


def _normalize_question_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).rstrip("*").strip().lower()


def _inject_draft_answers_into_page(
    page: Any,
    drafts: Sequence[tuple[str, str]],
    *,
    profile: dict[str, Any],
    paused_labels: set[str],
    pacing: dict[str, Any],
) -> int:
    """
    Safely injects user-approved draft answers into matching visible unanswered DOM fields.
    Never touches paused, never_auto_fill, file, or submit/button controls.
    """
    if page is None or not drafts:
        return 0

    targets: list[Any] = [page]
    try:
        for frame in getattr(page, "frames", []) or []:
            if frame != getattr(page, "main_frame", None):
                targets.append(frame)
    except Exception:
        pass

    injected = 0
    for q_text, answer_text in drafts:
        q_clean = str(q_text or "").strip()
        ans_clean = str(answer_text or "").strip()
        if not q_clean or not ans_clean:
            continue
        if _normalize_question_key(q_clean) in paused_labels:
            continue
        if _check_never_auto_fill(FieldSpec(label=q_clean), profile) is not None:
            continue

        for target in targets:
            try:
                match_info = target.evaluate(
                    f"""(targetLabel) => {{
                        const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().replace(/\\*+$/, '').trim().toLowerCase();
                        const isVisible = (el) => {{
                            if (!el) return false;
                            const style = window.getComputedStyle(el);
                            if (style.display === 'none' || style.visibility === 'hidden') return false;
                            return el.getClientRects().length > 0;
                        }};
                        const isSubmitControl = {_SUBMIT_DOM_CHECK_JS};
                        const getLabel = (el) => {{
                            if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
                            const labelledBy = el.getAttribute('aria-labelledby');
                            if (labelledBy) {{
                                const ref = document.getElementById(labelledBy.split(/\\s+/)[0]);
                                if (ref) return ref.innerText || ref.textContent || '';
                            }}
                            if (el.id) {{
                                const lbl = document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
                                if (lbl) return lbl.innerText || lbl.textContent || '';
                            }}
                            const wrap = el.closest('label');
                            if (wrap) {{
                                const clone = wrap.cloneNode(true);
                                clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
                                const txt = (clone.innerText || clone.textContent || '').trim();
                                if (txt) return txt;
                            }}
                            const container = el.closest('.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, [class*="form-group"], div');
                            if (container) {{
                                const lbl = container.querySelector('label, legend, .application-label, [class*="label"]');
                                if (lbl && !lbl.contains(el)) return lbl.innerText || lbl.textContent || '';
                            }}
                            return el.getAttribute('placeholder') || el.getAttribute('name') || '';
                        }};

                        document.querySelectorAll('[data-draft-inject-idx]').forEach((n) => n.removeAttribute('data-draft-inject-idx'));
                        const targetKey = norm(targetLabel);
                        if (!targetKey) return null;

                        const controls = Array.from(document.querySelectorAll('input, textarea, select, [role="combobox"]'));
                        for (const el of controls) {{
                            if (!isVisible(el) || isSubmitControl(el)) continue;
                            const tag = (el.tagName || '').toLowerCase();
                            const type = (el.getAttribute('type') || '').toLowerCase();
                            if (tag === 'input' && ['hidden', 'file', 'submit', 'button', 'reset', 'image'].includes(type)) continue;
                            const elKey = norm(getLabel(el));
                            if (!elKey) continue;
                            if (elKey === targetKey || elKey.includes(targetKey) || targetKey.includes(elKey)) {{
                                el.setAttribute('data-draft-inject-idx', '1');
                                const kind = el.getAttribute('role') === 'combobox'
                                    ? 'combobox'
                                    : (tag === 'select' ? 'select' : (type === 'radio' ? 'radio_group' : (type === 'checkbox' ? 'checkbox' : 'text')));
                                const options = tag === 'select'
                                    ? Array.from(el.options || []).filter((o) => !o.disabled && o.value !== '').map((o) => (o.textContent || '').replace(/\\s+/g, ' ').trim()).filter(Boolean)
                                    : [];
                                return {{
                                    kind,
                                    radio_name: type === 'radio' ? (el.getAttribute('name') || '') : '',
                                    options,
                                }};
                            }}
                        }}
                        return null;
                    }}""",
                    q_clean,
                )
            except Exception:
                continue

            if not match_info:
                continue

            kind = match_info.get("kind")
            if kind == "radio_group" and match_info.get("radio_name"):
                r_name = str(match_info["radio_name"]).replace('"', '\\"')
                locator = target.locator(f'input[type="radio"][name="{r_name}"]')
            else:
                locator = target.locator('[data-draft-inject-idx="1"]')

            if locator.count() == 0:
                continue

            filled = False
            if kind in ("select", "combobox", "radio_group"):
                filled = select_option_best_match(
                    page,
                    locator,
                    ans_clean,
                    options=list(match_info.get("options") or []),
                )
            elif kind == "checkbox":
                if ans_clean.lower() in ("yes", "true", "1", "checked"):
                    locator.first.check()
                    filled = True
            else:
                human_fill(locator, ans_clean, pacing)
                filled = True

            if filled:
                injected += 1
                break

    return injected


def _prompt_hitl_action(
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
            db.record_apply_outcome(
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
            captured = capture_filled_custom_answers(page, report.unanswered_questions)
            saved_count = 0
            upsert_pool = getattr(db, "upsert_pool_answer", None)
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
                q_key = _normalize_question_key(q_text)
                if q_key and q_key not in seen_q_keys:
                    seen_q_keys.add(q_key)
                    questions.append(q_text)
            if not questions:
                print_fn("No unanswered custom questions recorded for this job.")
                continue

            import resume_agent.apply.answer_drafter as answer_drafter

            job_ctx = dict(job) if isinstance(job, Mapping) else (db.get_job(job_db_id, db_path=db_path) or {})
            upsert_pool = getattr(db, "upsert_pool_answer", None)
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

            if injectable and page is not None:
                try:
                    inject_choice = input_fn("Inject approved draft(s) into the open form? [y/N]: ")
                except EOFError:
                    inject_choice = "n"
                if str(inject_choice or "").strip().lower() in ("y", "yes"):
                    paused_labels = {
                        _normalize_question_key(p.get("label", ""))
                        for p in report.paused_fields
                    }
                    count = _inject_draft_answers_into_page(
                        page,
                        injectable,
                        profile=profile or {},
                        paused_labels=paused_labels,
                        pacing=dict(apply_config.get("pacing", {})),
                    )
                    print_fn(f"Injected {count} draft answer(s) into the open form.")
            continue

        if choice == "r":
            db.record_apply_outcome(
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
            db.record_apply_outcome(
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
                shot_path = save_error_screenshot(page, job_db_id, shot_dir, tag="failed")
                if shot_path:
                    print_fn(f"Saved error screenshot: {shot_path}")

            db.record_apply_outcome(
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


def _run_dry_run(
    *,
    ats_filter: Optional[tuple[str, ...]],
    ats_arg: str = "greenhouse,lever,ashby",
    include_login_required: bool,
    job_id: Optional[int],
    enable_custom_ai: Optional[bool] = None,
    limit: int,
    db_path: Path | str,
    settings_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    print_fn: Callable[[str], None],
) -> int:
    """Lists eligible jobs, verifies PDF presence on disk, and prints planned adapters."""
    resolved_db = Path(db_path)
    if not resolved_db.exists():
        print_fn(f"Database not found: {resolved_db} (dry-run; no files modified).")
        return 0

    apply_config: dict[str, Any] = {}
    if settings_path is not None:
        if Path(settings_path).is_file():
            apply_config = config_loader.load_settings(settings_path)
    elif apply_config_path is not None:
        if Path(apply_config_path).is_file():
            apply_config = config_loader.load_apply_config(apply_config_path)
    elif config_loader.get_default_settings_path().is_file() or config_loader.get_default_apply_path().is_file():
        apply_config = config_loader.load_apply_config(None)

    jobs = db.get_jobs_for_apply(
        ats_filter=ats_filter,
        include_login_required=include_login_required,
        job_id=job_id,
        limit=limit,
        db_path=resolved_db,
    )
    if not jobs:
        print_fn("Dry-run: no eligible jobs found.")
        return 0

    print_fn(f"Dry-run: {len(jobs)} eligible job(s):")
    for job in jobs:
        pdf_path = resolve_pdf_path(job)
        pdf_ok = bool(pdf_path is not None and pdf_path.is_file())
        pdf_status = f"OK ({pdf_path})" if pdf_ok else f"MISSING ({pdf_path or '<none>'})"
        adapter_name = resolve_effective_adapter(
            job,
            ats_arg=ats_arg,
            apply_config=apply_config,
            enable_custom_ai=enable_custom_ai,
            bypass_ats_arg=(job_id is not None),
            include_login_required=include_login_required,
        )
        company = (job.get("company") or "Unknown").strip()
        role = (job.get("role") or "Unknown").strip()
        ats_type = job.get("ats_type") or "unknown"
        fit = job.get("fit_score")
        fit_display = str(fit) if fit is not None else "?"
        target_url = resolve_target_url(job)
        print_fn(
            f"  [DB #{job['id']}] {company} — {role} | ATS: {ats_type} | Fit: {fit_display}/10 | "
            f"Adapter: {adapter_name} | PDF: {pdf_status} | URL: {target_url or '(none)'}"
        )
    return 0


def run_apply_jobs(
    *,
    job_id: Optional[int] = None,
    ats: Optional[str] = None,
    include_manual: bool = False,
    include_login_required: bool = False,
    enable_custom_ai: Optional[bool] = None,
    parallel_tabs: int = 1,
    limit: int = 10,
    dry_run: bool = False,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    profile_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    csv_path: Path | str = db.DEFAULT_CSV_PATH,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> int:
    """Executes the Phase 3 HITL application loop (or --dry-run preview)."""
    if limit is not None and limit <= 0:
        raise ValueError(f"--limit must be a positive integer, got {limit}.")
    if parallel_tabs <= 0:
        raise ValueError(f"--parallel-tabs must be a positive integer, got {parallel_tabs}.")

    if dry_run:
        dry_cfg: dict[str, Any] = {}
        if settings_path is not None:
            if Path(settings_path).is_file():
                dry_cfg = config_loader.load_settings(settings_path)
        elif apply_config_path is not None:
            if Path(apply_config_path).is_file():
                dry_cfg = config_loader.load_apply_config(apply_config_path)
        elif config_loader.get_default_settings_path().is_file() or config_loader.get_default_apply_path().is_file():
            dry_cfg = config_loader.load_apply_config(None)
        effective_ats = _resolve_default_ats_arg(ats, dry_cfg, enable_custom_ai)
        ats_filter = resolve_ats_filter(effective_ats, include_manual=include_manual)
        return _run_dry_run(
            ats_filter=ats_filter,
            ats_arg=effective_ats,
            include_login_required=include_login_required,
            job_id=job_id,
            enable_custom_ai=enable_custom_ai,
            limit=limit,
            db_path=db_path,
            settings_path=settings_path,
            apply_config_path=apply_config_path,
            print_fn=print_fn,
        )

    if settings_path is not None:
        apply_config = config_loader.load_settings(settings_path, missing_ok=False)
    else:
        apply_config = config_loader.load_apply_config(apply_config_path)
    validate_apply_safety(apply_config)
    profile = config_loader.load_profile(profile_path)
    effective_ats = _resolve_default_ats_arg(ats, apply_config, enable_custom_ai)
    ats_filter = resolve_ats_filter(effective_ats, include_manual=include_manual)

    jobs = db.get_jobs_for_apply(
        ats_filter=ats_filter,
        include_login_required=include_login_required,
        job_id=job_id,
        limit=limit,
        db_path=db_path,
    )
    if not jobs:
        print_fn("No eligible jobs found.")
        return 0

    session: Optional[StealthBrowserSession] = None

    try:
        for batch_start in range(0, len(jobs), parallel_tabs):
            batch_jobs = jobs[batch_start : batch_start + parallel_tabs]
            staged_entries: list[tuple[int, dict[str, Any], Path, PrefillReport, Any]] = []

            try:
                for job in batch_jobs:
                    job_db_id = int(job["id"])
                    company = (job.get("company") or "Unknown").strip()
                    role = (job.get("role") or "Unknown").strip()
                    pdf_path = resolve_pdf_path(job)

                    if pdf_path is None or not pdf_path.is_file():
                        raw_pdf = (job.get("tailored_pdf_path") or "").strip() or "<none>"
                        print_fn(
                            f"[SKIP] [DB #{job_db_id}] {company} — {role}: "
                            f"tailored PDF missing on disk ({raw_pdf})."
                        )
                        continue

                    job_payload = dict(job)
                    target_url = resolve_target_url(job_payload)
                    if target_url and not job_payload.get("apply_url"):
                        job_payload["apply_url"] = target_url
                    reusable_lookup = (
                        lambda q, jp=job_payload: answer_matcher.resolve_custom_question_answer(
                            q,
                            job=jp,
                            profile=profile,
                            apply_config=apply_config,
                            db_path=db_path,
                        )
                    )

                    adapter_name = resolve_effective_adapter(
                        job_payload,
                        ats_arg=effective_ats,
                        apply_config=apply_config,
                        enable_custom_ai=enable_custom_ai,
                        bypass_ats_arg=(job_id is not None),
                        include_login_required=include_login_required,
                    )
                    needs_browser = (
                        not is_linkedin_job(job_payload)
                        and adapter_name in AUTOMATED_ADAPTER_NAMES
                    )

                    page: Any = None
                    if needs_browser:
                        if session is None:
                            session = StealthBrowserSession(apply_config)
                            session.start()
                        page = session.new_page()
                        adapter_cls = _get_adapter_class(adapter_name)
                        if adapter_cls is CustomAIAdapter or issubclass(adapter_cls, CustomAIAdapter):
                            adapter = adapter_cls(
                                profile,
                                apply_config,
                                reusable_answer_lookup=reusable_lookup,
                                input_fn=input_fn,
                            )
                        else:
                            adapter = adapter_cls(
                                profile,
                                apply_config,
                                reusable_answer_lookup=reusable_lookup,
                            )
                    else:
                        adapter = ManualAssistAdapter(
                            profile,
                            apply_config,
                            reusable_answer_lookup=reusable_lookup,
                            prompt_fn=input_fn,
                        )

                    try:
                        report = adapter.prefill(job_payload, pdf_path, page=page)
                    except Exception as exc:
                        shot_path: Optional[str] = None
                        safety = apply_config.get("safety", {})
                        if page is not None and safety.get("screenshot_on_error"):
                            shot_path = save_error_screenshot(
                                page,
                                job_db_id,
                                safety.get("screenshot_dir", "data/apply_screenshots"),
                                tag="error",
                            )
                        report = PrefillReport(
                            job_db_id=job_db_id,
                            ats_type=job_payload.get("ats_type") or "unknown",
                            url=target_url,
                            page_status="error",
                            resume_uploaded=False,
                            filled_fields=[],
                            paused_fields=[],
                            unanswered_questions=[],
                            knockout_warnings=[],
                            screenshot_path=shot_path,
                            error_message=str(exc),
                        )

                    staged_entries.append((job_db_id, job_payload, pdf_path, report, page))

                should_quit = False
                for job_db_id, job_payload, pdf_path, report, page in staged_entries:
                    if page is not None:
                        try:
                            page.bring_to_front()
                        except Exception:
                            pass
                    print_fn(format_review_card(job_payload, pdf_path, report))
                    should_quit = _prompt_hitl_action(
                        job_db_id=job_db_id,
                        report=report,
                        page=page,
                        apply_config=apply_config,
                        db_path=db_path,
                        csv_path=csv_path,
                        input_fn=input_fn,
                        print_fn=print_fn,
                        profile=profile,
                        job=job_payload,
                    )
                    if page is not None:
                        try:
                            page.close()
                        except Exception:
                            pass
                    if should_quit:
                        break
                if should_quit:
                    break
            finally:
                for _jid, _jp, _pp, _rep, pg in staged_entries:
                    if pg is not None:
                        try:
                            pg.close()
                        except Exception:
                            pass
    finally:
        if session is not None:
            session.close()

    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Human-in-the-Loop (HITL) ATS application pre-filler using Patchright."
    )
    parser.add_argument(
        "--job-id",
        type=int,
        default=None,
        help="Target a single database job ID (bypasses --ats and --include-login-required).",
    )
    parser.add_argument(
        "--ats",
        type=str,
        default=None,
        help="ATS filter: comma-separated types, 'manual', or 'all' (default: greenhouse,lever,ashby, plus custom/smartrecruiters when custom_site_assist is enabled).",
    )
    parser.add_argument(
        "--include-manual",
        action="store_true",
        help="Include manual-assist ATS types alongside automated ones.",
    )
    parser.add_argument(
        "--include-login-required",
        action="store_true",
        help="Include requires_login=1 jobs (Workday/iCIMS/Taleo/LinkedIn) via opt-in prefill or manual assist.",
    )
    parser.add_argument(
        "--enable-custom-ai",
        dest="enable_custom_ai",
        action="store_true",
        default=None,
        help="Enable bounded CustomAIAdapter for eligible custom/smartrecruiters sites.",
    )
    parser.add_argument(
        "--no-custom-ai",
        dest="enable_custom_ai",
        action="store_false",
        help="Force ManualAssistAdapter for custom/smartrecruiters sites even if enabled in apply.yaml.",
    )
    parser.add_argument(
        "--parallel-tabs",
        type=int,
        default=1,
        help="Prefill up to N tabs in the persistent browser before tab-by-tab HITL review (default: 1).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of jobs to process in this session (default: 10).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List eligible jobs, verify tailored PDFs on disk, and print planned adapters without opening a browser or modifying SQLite.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=db.DEFAULT_DB_PATH,
        help="Path to SQLite database (default: data/jobs.db).",
    )
    parser.add_argument(
        "--profile-path",
        type=Path,
        default=None,
        help="Path to candidate profile YAML (default: user_data/config/profile.yaml).",
    )
    parser.add_argument(
        "--settings-path",
        type=Path,
        default=None,
        help="Path to unified settings YAML (default: user_data/config/settings.yaml).",
    )
    parser.add_argument(
        "--apply-config-path",
        type=Path,
        default=None,
        help="Deprecated alias for --settings-path.",
    )
    parser.add_argument(
        "--csv-path",
        type=Path,
        default=db.DEFAULT_CSV_PATH,
        help="Path to summary CSV output (default: tailored_resumes/batch_summary.csv).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_apply_jobs(
        job_id=args.job_id,
        ats=args.ats,
        include_manual=args.include_manual,
        include_login_required=args.include_login_required,
        enable_custom_ai=args.enable_custom_ai,
        parallel_tabs=args.parallel_tabs,
        limit=args.limit,
        dry_run=args.dry_run,
        db_path=args.db_path,
        profile_path=args.profile_path,
        settings_path=args.settings_path,
        apply_config_path=args.apply_config_path,
        csv_path=args.csv_path,
    )


if __name__ == "__main__":
    raise SystemExit(main())
