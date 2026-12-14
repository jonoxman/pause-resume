"""Quota-safe daily pipeline orchestrator and Markdown digest generator."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.discovery import discover
from resume_agent.core import ops_utils
from resume_agent.discovery import prefilter
from resume_agent.discovery import prep_queue
from resume_agent.discovery import resume_parser
from resume_agent.tailoring import fit_scorer
from resume_agent.apply import answer_drafter
from resume_agent.apply import question_harvester

try:
    from resume_agent.ops import maintenance
except ImportError:  # pragma: no cover - maintenance.py may be imported lazily or mocked
    maintenance = None  # type: ignore[assignment]

from resume_agent import PROJECT_ROOT


def _resolve_project_path(raw_path: Path | str, project_root: Path = PROJECT_ROOT) -> Path:
    """Resolves relative paths against `project_root` while preserving absolute paths."""
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else (project_root / candidate)


def _parse_sort_timestamp(job: dict[str, Any]) -> float:
    """Parses COALESCE(posted_at, created_at) into a UTC timestamp for deterministic sorting."""
    raw = (job.get("posted_at") or "").strip() or (job.get("created_at") or "").strip()
    if not raw:
        return 0.0
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).timestamp()
    except ValueError:
        return 0.0


def select_jobs_for_tailoring(
    jobs: Sequence[dict[str, Any]],
    preferred_companies: Sequence[str],
    max_tailor: int,
    *,
    parsed_resume: Optional[resume_parser.ParsedResume] = None,
    resume_bank_dir: Optional[Path | str] = None,
) -> list[dict[str, Any]]:
    """
    Orders PREFILTER_PASSED jobs by:
      (a) preferred company first (via prefilter.term_matches on extract_company_header),
      (b) resume match score DESC (when resume_bank/ is available),
      (c) newest COALESCE(posted_at, created_at) DESC,
      (d) id ASC,
    and returns up to `max_tailor` jobs.
    """
    cap = max(0, int(max_tailor))
    if cap == 0 or not jobs:
        return []

    resolved_resume = parsed_resume
    if resolved_resume is None:
        bank_dir = (
            Path(resume_bank_dir)
            if resume_bank_dir is not None
            else config_loader.get_default_resume_bank_dir()
        )
        if bank_dir.is_dir():
            try:
                resolved_resume = resume_parser.parse_resume_bank(bank_dir)
            except Exception:
                resolved_resume = None

    prefs = [p for p in preferred_companies if isinstance(p, str) and p.strip()]

    def _sort_key(job: dict[str, Any]) -> tuple[int, float, float, int]:
        header = prefilter.extract_company_header(job)
        is_preferred = any(prefilter.term_matches(pref, header) for pref in prefs)
        recency = _parse_sort_timestamp(job)
        if resolved_resume is not None:
            job_text = f"{job.get('role') or ''}\n{job.get('raw_text') or ''}"
            resume_score = resume_parser.compute_resume_match_score(job_text, resolved_resume)
        else:
            resume_score = 0.0
        return (0 if is_preferred else 1, -resume_score, -recency, int(job["id"]))

    ordered = sorted(jobs, key=_sort_key)
    return ordered[:cap]


def _escape_md_cell(value: Any) -> str:
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").strip()
    return text.replace("|", "\\|") or "-"


def build_daily_digest_markdown(
    *,
    run_date: str,
    trigger: str,
    profile_name: Optional[str],
    status: str,
    metrics: dict[str, int],
    newly_tailored_jobs: Sequence[dict[str, Any]],
    attention_items: dict[str, Any],
    step_errors: Sequence[str] = (),
) -> str:
    """Formats the daily Markdown digest for `data/digests/YYYY-MM-DD.md`."""
    lines: list[str] = [
        f"# Daily Pipeline Digest — {run_date}",
        "",
        f"- **Trigger:** `{trigger}`",
        f"- **Profile:** `{profile_name or 'default'}`",
        f"- **Run Status:** `{status}`",
        "",
        "## Run Metrics",
        "",
        "| Metric | Count |",
        "| --- | ---: |",
        f"| Discovered (inserted) | {metrics.get('discovered_count', 0)} |",
        f"| Prefilter Passed | {metrics.get('prefilter_passed_count', 0)} |",
        f"| AI Filter Passed | {metrics.get('ai_filter_passed_count', 0)} |",
        f"| Tailored | {metrics.get('tailored_count', 0)} |",
        f"| Drafted / Reused Answers | {metrics.get('drafted_count', 0)} |",
        f"| Stale Closed | {metrics.get('stale_closed_count', 0)} |",
        f"| Auto-Ghosted | {metrics.get('ghosted_count', 0)} |",
        f"| Errors | {metrics.get('error_count', 0)} |",
        "",
        "## Top Newly Tailored Jobs",
        "",
    ]

    if newly_tailored_jobs:
        ordered_tailored = sorted(
            newly_tailored_jobs,
            key=lambda j: (j.get("fit_score") is None, -(int(j["fit_score"]) if j.get("fit_score") is not None else 0), int(j["id"])),
        )
        lines.extend(
            [
                "| ID | Company | Role | Fit Score | ATS | Location |",
                "| ---: | --- | --- | ---: | --- | --- |",
            ]
        )
        for job in ordered_tailored:
            score_str = "-" if job.get("fit_score") is None else str(job["fit_score"])
            lines.append(
                f"| {job['id']} | {_escape_md_cell(job.get('company'))} | "
                f"{_escape_md_cell(job.get('role'))} | {score_str} | "
                f"{_escape_md_cell(job.get('ats_type') or 'unknown')} | "
                f"{_escape_md_cell(job.get('location'))} |"
            )
    else:
        lines.append("_No newly tailored jobs in this run._")

    expiring = attention_items.get("expiring_tailored") or []
    followups = attention_items.get("followups_due") or []
    pending_unanswered = int(attention_items.get("pending_unanswered") or 0)

    lines.extend(
        [
            "",
            "## Needs Attention",
            "",
            f"- **Pending Unanswered Questions:** {pending_unanswered}",
            "",
            f"### Expiring Tailored Jobs ({len(expiring)})",
            "",
        ]
    )
    if expiring:
        for job in expiring:
            lines.append(
                f"- **#{job['id']}** {job.get('company') or 'Unknown'} — "
                f"{job.get('role') or 'Unknown'} (`{job.get('status')}`, updated `{job.get('updated_at') or '-'}`)"
            )
    else:
        lines.append("_None._")

    lines.extend(
        [
            "",
            f"### Follow-Ups Due ({len(followups)})",
            "",
        ]
    )
    if followups:
        for job in followups:
            due_ref = job.get("follow_up_at") or job.get("applied_at") or job.get("updated_at") or "-"
            lines.append(
                f"- **#{job['id']}** {job.get('company') or 'Unknown'} — "
                f"{job.get('role') or 'Unknown'} (`{job.get('status')}`, due/ref `{due_ref}`)"
            )
    else:
        lines.append("_None._")

    if step_errors:
        lines.extend(["", "## Step Errors", ""])
        for err in step_errors:
            lines.append(f"- {err}")

    lines.append("")
    return "\n".join(lines)


def _get_maintenance_module() -> Any:
    global maintenance
    if maintenance is None:
        from resume_agent.ops import maintenance as _maintenance

        maintenance = _maintenance
    return maintenance


def run_daily_pipeline(
    *,
    profile_override: Optional[str] = None,
    ats_only: bool = False,
    jobspy_only: bool = False,
    feeds_only: bool = False,
    apis_only: bool = False,
    no_feeds: bool = False,
    no_apis: bool = False,
    no_harvest: bool = False,
    discover_only: bool = False,
    no_ai_filter: bool = False,
    no_tailor: bool = False,
    no_draft: bool = False,
    max_ai_filter: Optional[int] = None,
    max_tailor: Optional[int] = None,
    max_new_jobs: Optional[int] = None,
    max_runtime_sec: Optional[int] = None,
    trigger: str = "manual",
    dry_run: bool = False,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    sources_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    queue_dir: Path | str = prep_queue.DEFAULT_QUEUE_DIR,
    output_dir: Optional[Path | str] = None,
    csv_path: Path | str = db.DEFAULT_CSV_PATH,
    digest_dir: Optional[Path | str] = None,
    subprocess_runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """
    Runs the lock-protected, quota-capped daily job pipeline with per-step exception isolation.
    """
    active_modes = [
        flag
        for flag, enabled in (
            ("--ats-only", ats_only),
            ("--jobspy-only", jobspy_only),
            ("--feeds-only", feeds_only),
            ("--apis-only", apis_only),
        )
        if enabled
    ]
    if len(active_modes) > 1:
        raise ValueError(f"Cannot specify both {active_modes[0]} and {active_modes[1]}.")
    if feeds_only and no_feeds:
        raise ValueError("Cannot specify both --feeds-only and --no-feeds.")
    if apis_only and no_apis:
        raise ValueError("Cannot specify both --apis-only and --no-apis.")
    if trigger not in db.ALLOWED_PIPELINE_TRIGGERS:
        raise ValueError(f"Invalid trigger '{trigger}'. Allowed: {db.ALLOWED_PIPELINE_TRIGGERS}")
    if max_ai_filter is not None and (isinstance(max_ai_filter, bool) or int(max_ai_filter) < 0):
        raise ValueError(f"--max-ai-filter must be an integer >= 0, got {max_ai_filter!r}.")
    if max_tailor is not None and (isinstance(max_tailor, bool) or int(max_tailor) < 0):
        raise ValueError(f"--max-tailor must be an integer >= 0, got {max_tailor!r}.")

    sources_path = Path(sources_path) if sources_path is not None else config_loader.get_default_sources_path()
    filters_path = Path(filters_path) if filters_path is not None else config_loader.get_default_filters_path()
    profile_path = Path(profile_path) if profile_path is not None else config_loader.get_default_profile_path()

    effective_settings_override = (
        settings_path
        if settings_path is not None
        else (operations_path if operations_path is not None else apply_config_path)
    )
    ops_cfg = config_loader.load_settings(effective_settings_override, missing_ok=True)
    pipe_cfg = ops_cfg["pipeline"]
    life_cfg = ops_cfg["lifecycle"]
    maint_cfg = ops_cfg["maintenance"]

    lock_path = _resolve_project_path(pipe_cfg["lockfile_path"])
    resolved_digest_dir = _resolve_project_path(digest_dir if digest_dir is not None else pipe_cfg["digest_dir"])
    backup_dir = _resolve_project_path(maint_cfg["backup_dir"])
    log_dir = _resolve_project_path(maint_cfg["log_dir"])

    logger: Optional[logging.Logger] = None
    if not dry_run:
        logger = ops_utils.get_pipeline_logger(
            "daily_pipeline",
            log_dir=log_dir,
            max_bytes=int(maint_cfg["log_max_bytes"]),
            backup_count=int(maint_cfg["log_backup_count"]),
        )
    else:
        logger = logging.getLogger("daily_pipeline")

    effective_ai_filter_max = (
        int(max_ai_filter) if max_ai_filter is not None else int(pipe_cfg.get("ai_filter_max_jobs", 20))
    )
    effective_max_tailor = int(max_tailor) if max_tailor is not None else int(pipe_cfg["max_tailor_per_run"])
    tailor_timeout_sec = float(pipe_cfg["tailor_timeout_sec"])

    profile_name, effective_profile = prefilter.load_effective_filter_profile(
        filters_path,
        profile_override=profile_override,
        db_path=db_path,
    )

    lock = ops_utils.PipelineLock(lock_path)
    with lock:
        logger.info(
            "Starting daily pipeline (trigger=%s, profile=%s, dry_run=%s, max_tailor=%s)",
            trigger,
            profile_name,
            dry_run,
            effective_max_tailor,
        )

        discovered_count = 0
        prefilter_passed_count = 0
        ai_filter_passed_count = 0
        tailored_count = 0
        drafted_count = 0
        stale_closed_count = 0
        ghosted_count = 0
        error_count = 0
        steps_attempted = 0
        steps_succeeded = 0
        step_errors: list[str] = []
        newly_tailored_jobs: list[dict[str, Any]] = []
        selected_ids: list[int] = []
        digest_file: Optional[Path] = None
        run_id: Optional[int] = None

        resolved_db = Path(db_path)
        if not dry_run:
            if resolved_db.exists():
                try:
                    backup_path = ops_utils.backup_database(
                        resolved_db,
                        backup_dir,
                        keep_count=int(maint_cfg["backup_keep_count"]),
                    )
                    logger.info("Created SQLite backup: %s", backup_path)
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"backup: {exc}")
                    logger.exception("Database backup failed: %s", exc)
            run_id = db.start_pipeline_run(
                trigger=trigger,
                profile_name=profile_name,
                db_path=resolved_db,
            )

        try:
            # Step 1: Discover & Prefilter (no_stage=True so queue/ is capped in Step 3)
            steps_attempted += 1
            try:
                disc_summary = discover.run_discovery(
                    sources_path=sources_path,
                    filters_path=filters_path,
                    db_path=resolved_db,
                    queue_dir=queue_dir,
                    csv_path=csv_path,
                    ats_only=ats_only,
                    jobspy_only=jobspy_only,
                    feeds_only=feeds_only,
                    apis_only=apis_only,
                    no_feeds=no_feeds,
                    no_apis=no_apis,
                    no_harvest=no_harvest,
                    profile_override=profile_override,
                    dry_run=dry_run,
                    no_stage=True,
                    max_new_jobs=max_new_jobs,
                    max_runtime_sec=max_runtime_sec,
                )
                discovered_count = int(disc_summary.get("inserted", 0))
                prefilter_passed_count = int(disc_summary.get("prefilter_passed", 0))
                steps_succeeded += 1
                logger.info(
                    "Step 1 (discover) complete: inserted=%d, prefilter_passed=%d",
                    discovered_count,
                    prefilter_passed_count,
                )
            except Exception as exc:
                error_count += 1
                step_errors.append(f"discover: {exc}")
                logger.exception("Step 1 (discover) failed: %s", exc)

            # Step 2: Stale-Link Pruning
            if pipe_cfg.get("run_stale_check_before_tailor", True):
                steps_attempted += 1
                try:
                    maint_mod = _get_maintenance_module()
                    stale_res = maint_mod.check_stale_open_jobs(
                        db_path=resolved_db,
                        settings_path=settings_path,
                        operations_path=operations_path,
                        apply_config_path=apply_config_path,
                        dry_run=dry_run,
                    )
                    stale_closed_count = int(stale_res.get("closed", 0))
                    steps_succeeded += 1
                    logger.info(
                        "Step 2 (stale check) complete: checked=%s, closed=%d",
                        stale_res.get("checked", 0),
                        stale_closed_count,
                    )
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"stale_check: {exc}")
                    logger.exception("Step 2 (stale check) failed: %s", exc)

            # Step 2b: AI Fit Filtering
            if not discover_only and not no_ai_filter:
                steps_attempted += 1
                try:
                    ai_res = fit_scorer.run_ai_filter(
                        max_jobs=effective_ai_filter_max,
                        dry_run=dry_run,
                        db_path=resolved_db,
                        queue_dir=queue_dir,
                        output_dir=output_dir or (PROJECT_ROOT / "tailored_resumes"),
                        settings_path=effective_settings_override,
                        filters_path=filters_path,
                        profile_path=profile_path,
                        fit_model=pipe_cfg.get("fit_model"),
                        batch_size=int(pipe_cfg.get("fit_batch_size", 10)),
                        max_workers=int(pipe_cfg.get("fit_max_workers", 2)),
                        timeout_sec=float(pipe_cfg.get("fit_timeout_sec", 120)),
                    )
                    ai_filter_passed_count = int(ai_res.get("passed", 0))
                    steps_succeeded += 1
                    logger.info(
                        "Step 2b (ai_filter) complete: selected=%d, passed=%d, rejected=%d",
                        int(ai_res.get("selected_count", 0)),
                        ai_filter_passed_count,
                        int(ai_res.get("rejected", 0)),
                    )
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"ai_filter: {exc}")
                    logger.exception("Step 2b (ai_filter) failed: %s", exc)

            # Step 3: Quota-Capped Tailoring
            if not discover_only and not no_tailor and effective_max_tailor > 0:
                steps_attempted += 1
                try:
                    profile_name, effective_profile = prefilter.load_effective_filter_profile(
                        filters_path,
                        profile_override=profile_override,
                        db_path=resolved_db,
                    )
                    preferred_companies = effective_profile.get("preferred_companies") or []
                    include_unfiltered = bool(pipe_cfg.get("allow_tailor_without_ai_filter", False))
                    eligible_jobs: list[dict[str, Any]] = []
                    if not dry_run or resolved_db.exists():
                        eligible_jobs.extend(db.fetch_jobs_by_status("AI_FILTER_PASSED", db_path=resolved_db))
                        if include_unfiltered:
                            eligible_jobs.extend(db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=resolved_db))

                    selected_jobs = select_jobs_for_tailoring(
                        eligible_jobs,
                        preferred_companies,
                        effective_max_tailor,
                    )
                    selected_ids = [int(j["id"]) for j in selected_jobs]
                    pre_status_by_id = {int(j["id"]): str(j.get("status") or "AI_FILTER_PASSED") for j in selected_jobs}

                    if dry_run:
                        logger.info(
                            "Step 3 (tailor) [DRY-RUN]: would stage %d/%d eligible job(s): %s",
                            len(selected_ids),
                            len(eligible_jobs),
                            selected_ids,
                        )
                        steps_succeeded += 1
                    else:
                        prep_queue.stage_jobs_by_ids(
                            selected_ids,
                            db_path=resolved_db,
                            queue_dir=queue_dir,
                            filters_path=filters_path,
                            profile_override=profile_override,
                            profile_path=profile_path,
                        )
                        step3_ok = True
                        if selected_ids:
                            cmd = [
                                sys.executable,
                                "-m",
                                "resume_agent.tailoring.run_agent",
                                "--skip-fit-prepass",
                                "--queue-dir",
                                str(queue_dir),
                                "--db-path",
                                str(resolved_db),
                            ]
                            if output_dir is not None:
                                cmd.extend(["--output-dir", str(output_dir)])
                            if settings_path is not None:
                                cmd.extend(["--settings-path", str(settings_path)])
                            elif operations_path is not None:
                                cmd.extend(["--operations-path", str(operations_path)])
                            if pipe_cfg.get("tailor_model"):
                                cmd.extend(["--tailor-model", str(pipe_cfg["tailor_model"])])
                            if pipe_cfg.get("tailor_fallback_model"):
                                cmd.extend(["--tailor-fallback-model", str(pipe_cfg["tailor_fallback_model"])])
                            logger.info(
                                "Step 3 (tailor): running %s for %d job(s): %s",
                                cmd,
                                len(selected_ids),
                                selected_ids,
                            )
                            try:
                                proc = subprocess_runner(
                                    cmd,
                                    cwd=str(PROJECT_ROOT),
                                    timeout=tailor_timeout_sec,
                                    check=False,
                                )
                                rc = int(getattr(proc, "returncode", 0))
                                if rc != 0:
                                    step3_ok = False
                                    error_count += 1
                                    step_errors.append(f"tailor: run_agent.py exited with code {rc}")
                                    logger.error("run_agent.py exited with code %d", rc)
                            except subprocess.TimeoutExpired:
                                step3_ok = False
                                error_count += 1
                                step_errors.append(
                                    f"tailor: run_agent.py timed out after {tailor_timeout_sec}s"
                                )
                                logger.error("run_agent.py timed out after %ss", tailor_timeout_sec)

                            if not step3_ok:
                                resolved_queue = Path(queue_dir)
                                for jid in selected_ids:
                                    if (resolved_queue / f"job_{jid}.txt").exists():
                                        job_row = db.get_job(jid, db_path=resolved_db)
                                        if job_row and job_row.get("status") == "FAILED":
                                            db.update_job_status(
                                                jid,
                                                pre_status_by_id.get(jid, "AI_FILTER_PASSED"),
                                                note="Reverted interrupted tailoring failure for retry",
                                                db_path=resolved_db,
                                            )

                            for jid in selected_ids:
                                job_row = db.get_job(jid, db_path=resolved_db)
                                if job_row and job_row.get("status") in ("TAILORED", "READY_FOR_REVIEW"):
                                    newly_tailored_jobs.append(job_row)
                            tailored_count = len(newly_tailored_jobs)
                        if step3_ok:
                            steps_succeeded += 1
                        logger.info("Step 3 (tailor) complete: tailored=%d", tailored_count)
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"tailor: {exc}")
                    logger.exception("Step 3 (tailor) failed: %s", exc)
            elif not dry_run:
                try:
                    prep_queue.stage_passed_jobs(
                        db_path=resolved_db,
                        queue_dir=queue_dir,
                        filters_path=filters_path,
                        profile_override=profile_override,
                    )
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"queue_sync: {exc}")
                    logger.exception("Queue sync failed: %s", exc)

            # Step 4: Answer Pre-Drafting
            auto_draft_enabled = bool((ops_cfg.get("answer_drafting") or {}).get("enabled", False))
            if (
                pipe_cfg.get("run_answer_drafting", True)
                and auto_draft_enabled
                and not discover_only
                and not no_draft
                and not dry_run
            ):
                steps_attempted += 1
                try:
                    try:
                        harvest_targets: list[dict[str, Any]] = list(newly_tailored_jobs)
                        seen_harvest_ids = {int(j["id"]) for j in harvest_targets if j.get("id") is not None}
                        for t_job in db.fetch_jobs_by_status("TAILORED", db_path=resolved_db):
                            tid = int(t_job["id"])
                            if tid not in seen_harvest_ids and not db.list_answers_for_job(tid, db_path=resolved_db):
                                harvest_targets.append(t_job)
                                seen_harvest_ids.add(tid)
                        if harvest_targets:
                            harvest_profile = config_loader.load_profile(profile_path)
                            harvest_stats = question_harvester.harvest_questions_for_jobs(
                                harvest_targets,
                                profile=harvest_profile,
                                db_path=resolved_db,
                            )
                            logger.info("Question harvest before Step 4: %s", harvest_stats)
                    except Exception as harvest_exc:
                        logger.warning("Question harvest before Step 4 failed (continuing): %s", harvest_exc)

                    unanswered_jobs = db.get_jobs_with_unanswered_questions(db_path=resolved_db)
                    step4_had_error = False
                    for job_row in unanswered_jobs:
                        jid = int(job_row["id"])
                        try:
                            draft_res = answer_drafter.draft_for_job(
                                jid,
                                db_path=resolved_db,
                                profile_path=profile_path,
                                settings_path=settings_path,
                                apply_config_path=apply_config_path,
                            )
                            counts = draft_res.get("counts") or {}
                            drafted_count += int(counts.get("drafted", 0)) + int(counts.get("reused", 0))
                            failed_q = int(counts.get("failed", 0))
                            if failed_q > 0:
                                step4_had_error = True
                                error_count += failed_q
                                step_errors.append(f"draft job #{jid}: {failed_q} question(s) failed")
                        except Exception as job_exc:
                            step4_had_error = True
                            error_count += 1
                            step_errors.append(f"draft job #{jid}: {job_exc}")
                            logger.exception("Step 4 (draft) failed for job #%d: %s", jid, job_exc)
                    if not step4_had_error:
                        steps_succeeded += 1
                    logger.info("Step 4 (draft) complete: drafted_or_reused=%d", drafted_count)
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"draft: {exc}")
                    logger.exception("Step 4 (draft) failed: %s", exc)

            # Step 5: Lifecycle & CSV Refresh
            steps_attempted += 1
            try:
                if not dry_run or resolved_db.exists():
                    ghosted_ids = db.auto_mark_ghosted(
                        ghosted_after_days=int(life_cfg["ghosted_after_days"]),
                        dry_run=dry_run,
                        db_path=resolved_db,
                    )
                    ghosted_count = len(ghosted_ids)
                if not dry_run:
                    db.export_csv(csv_path=csv_path, db_path=resolved_db)
                steps_succeeded += 1
                logger.info("Step 5 (lifecycle/csv) complete: ghosted=%d", ghosted_count)
            except Exception as exc:
                error_count += 1
                step_errors.append(f"lifecycle: {exc}")
                logger.exception("Step 5 (lifecycle/csv) failed: %s", exc)

            # Determine status prior to Step 6 digest generation
            if error_count == 0:
                run_status = "completed"
            elif steps_succeeded == 0 and steps_attempted > 0:
                run_status = "failed"
            else:
                run_status = "partial"

            # Step 6: Daily Digest Generation
            if not dry_run:
                steps_attempted += 1
                try:
                    attention = db.get_attention_items(
                        stale_review_days=int(life_cfg["stale_review_days"]),
                        followup_after_days=int(life_cfg["followup_after_days"]),
                        db_path=resolved_db,
                    )
                    today_str = datetime.now().strftime("%Y-%m-%d")
                    resolved_digest_dir.mkdir(parents=True, exist_ok=True)
                    digest_file = resolved_digest_dir / f"{today_str}.md"
                    digest_md = build_daily_digest_markdown(
                        run_date=today_str,
                        trigger=trigger,
                        profile_name=profile_name,
                        status=run_status,
                        metrics={
                            "discovered_count": discovered_count,
                            "prefilter_passed_count": prefilter_passed_count,
                            "ai_filter_passed_count": ai_filter_passed_count,
                            "tailored_count": tailored_count,
                            "drafted_count": drafted_count,
                            "stale_closed_count": stale_closed_count,
                            "ghosted_count": ghosted_count,
                            "error_count": error_count,
                        },
                        newly_tailored_jobs=newly_tailored_jobs,
                        attention_items=attention,
                        step_errors=step_errors,
                    )
                    if digest_file.exists():
                        existing_md = digest_file.read_text(encoding="utf-8")
                        digest_file.write_text(existing_md + "\n---\n\n" + digest_md, encoding="utf-8")
                    else:
                        digest_file.write_text(digest_md, encoding="utf-8")
                    steps_succeeded += 1
                    logger.info("Step 6 (digest) wrote %s", digest_file)
                except Exception as exc:
                    error_count += 1
                    step_errors.append(f"digest: {exc}")
                    logger.exception("Step 6 (digest) failed: %s", exc)
                    run_status = "failed" if steps_succeeded == 0 else "partial"
        finally:
            if not dry_run and run_id is not None:
                if error_count == 0:
                    final_status = "completed"
                elif steps_succeeded == 0 and steps_attempted > 0:
                    final_status = "failed"
                else:
                    final_status = "partial"
                notes_text = "; ".join(step_errors) if step_errors else None
                db.finish_pipeline_run(
                    run_id,
                    status=final_status,
                    discovered_count=discovered_count,
                    prefilter_passed_count=prefilter_passed_count,
                    tailored_count=tailored_count,
                    drafted_count=drafted_count,
                    stale_closed_count=stale_closed_count,
                    error_count=error_count,
                    digest_path=str(digest_file) if digest_file is not None else None,
                    notes=notes_text,
                    db_path=resolved_db,
                )
            else:
                final_status = "completed" if error_count == 0 else ("failed" if steps_succeeded == 0 else "partial")

        return {
            "run_id": run_id,
            "trigger": trigger,
            "profile_name": profile_name,
            "dry_run": dry_run,
            "status": final_status,
            "discovered_count": discovered_count,
            "prefilter_passed_count": prefilter_passed_count,
            "ai_filter_passed_count": ai_filter_passed_count,
            "selected_job_ids": selected_ids,
            "tailored_count": tailored_count,
            "drafted_count": drafted_count,
            "stale_closed_count": stale_closed_count,
            "ghosted_count": ghosted_count,
            "error_count": error_count,
            "digest_path": str(digest_file) if digest_file is not None else None,
            "errors": step_errors,
        }


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Quota-safe daily job pipeline orchestrator")
    parser.add_argument("--profile", default=None, help="Override active_profile in filters.yaml")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--ats-only", action="store_true", help="Run ATS discovery only")
    mode_group.add_argument("--jobspy-only", action="store_true", help="Run JobSpy discovery only")
    mode_group.add_argument("--feeds-only", action="store_true", help="Run public remote JSON feeds only")
    mode_group.add_argument("--apis-only", action="store_true", help="Run optional API aggregators only")
    parser.add_argument("--no-feeds", action="store_true", help="Skip public remote JSON feeds during discovery")
    parser.add_argument("--no-apis", action="store_true", help="Skip optional API aggregators during discovery")
    parser.add_argument("--no-harvest", action="store_true", help="Skip board harvesting during discovery")
    parser.add_argument("--discover-only", action="store_true", help="Skip AI filtering, tailoring, and answer drafting")
    parser.add_argument("--no-ai-filter", action="store_true", help="Skip AI fit filtering step")
    parser.add_argument("--no-tailor", action="store_true", help="Skip tailoring step")
    parser.add_argument("--no-draft", action="store_true", help="Skip answer drafting step")
    parser.add_argument("--max-ai-filter", type=int, default=None, help="Override pipeline.ai_filter_max_jobs cap")
    parser.add_argument("--max-tailor", type=int, default=None, help="Override pipeline.max_tailor_per_run cap")
    parser.add_argument("--max-new-jobs", type=int, default=None, help="Override pipeline.discover_max_new_jobs cap")
    parser.add_argument("--max-runtime-sec", type=int, default=None, help="Override pipeline.discover_max_runtime_sec cap")
    parser.add_argument(
        "--trigger",
        choices=db.ALLOWED_PIPELINE_TRIGGERS,
        default="manual",
        help="Pipeline trigger source (default: manual)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without mutating DB, queue, CSV, backups, or digests")

    # Path overrides for testing and isolated runs
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    parser.add_argument("--settings-path", default=None, help="Path to user_data/config/settings.yaml")
    parser.add_argument("--operations-path", default=None, help="Deprecated alias for --settings-path")
    parser.add_argument("--sources-path", default=None, help="Path to user_data/config/sources.yaml")
    parser.add_argument("--filters-path", default=None, help="Path to user_data/config/filters.yaml")
    parser.add_argument("--apply-config-path", default=None, help="Deprecated alias for --settings-path")
    parser.add_argument("--profile-path", default=None, help="Path to user_data/config/profile.yaml")
    parser.add_argument("--queue-dir", default=str(prep_queue.DEFAULT_QUEUE_DIR), help="Path to queue/ directory")
    parser.add_argument("--csv-path", default=str(db.DEFAULT_CSV_PATH), help="Path to batch_summary.csv")
    parser.add_argument("--digest-dir", default=None, help="Override digest output directory")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        summary = run_daily_pipeline(
            profile_override=args.profile,
            ats_only=args.ats_only,
            jobspy_only=args.jobspy_only,
            feeds_only=args.feeds_only,
            apis_only=args.apis_only,
            no_feeds=args.no_feeds,
            no_apis=args.no_apis,
            no_harvest=args.no_harvest,
            discover_only=args.discover_only,
            no_ai_filter=args.no_ai_filter,
            no_tailor=args.no_tailor,
            no_draft=args.no_draft,
            max_ai_filter=args.max_ai_filter,
            max_tailor=args.max_tailor,
            max_new_jobs=args.max_new_jobs,
            max_runtime_sec=args.max_runtime_sec,
            trigger=args.trigger,
            dry_run=args.dry_run,
            db_path=args.db_path,
            settings_path=args.settings_path,
            operations_path=args.operations_path,
            sources_path=args.sources_path,
            filters_path=args.filters_path,
            apply_config_path=args.apply_config_path,
            profile_path=args.profile_path,
            queue_dir=args.queue_dir,
            csv_path=args.csv_path,
            digest_dir=args.digest_dir,
        )
    except ops_utils.PipelineAlreadyRunningError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    except (ValueError, config_loader.ConfigValidationError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    print(
        f"Daily pipeline {summary['status']} | discovered={summary['discovered_count']} | "
        f"passed={summary['prefilter_passed_count']} | stale_closed={summary['stale_closed_count']} | "
        f"tailored={summary['tailored_count']} | drafted={summary['drafted_count']} | "
        f"ghosted={summary['ghosted_count']} | errors={summary['error_count']}"
    )
    return 0 if summary["status"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
