"""Standalone CLI to pre-draft answers for unanswered custom application questions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.apply.answer_drafter import draft_for_job
from resume_agent.apply import question_harvester

from resume_agent import PROJECT_ROOT


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Grounded Custom-Question Answer Drafter CLI"
    )
    parser.add_argument(
        "--job-id",
        type=int,
        default=None,
        help="Draft unanswered questions for a specific job database ID",
    )
    parser.add_argument(
        "--all-pending",
        action="store_true",
        help="Draft unanswered questions for all jobs with pending unanswered rows (default when --job-id is omitted)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing human or drafted answers",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect reuse/block/draft eligibility without calling the LLM or writing to the database",
    )
    parser.add_argument(
        "--no-harvest-questions",
        action="store_true",
        help="Skip lazy ATS API question harvesting before drafting",
    )
    parser.add_argument(
        "--db-path",
        default=str(db.DEFAULT_DB_PATH),
        help="Path to SQLite jobs.db",
    )
    parser.add_argument(
        "--profile-path",
        default=str(config_loader.get_default_profile_path()),
        help="Path to user_data/config/profile.yaml",
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml",
    )
    parser.add_argument(
        "--apply-config-path",
        default=None,
        help="Deprecated alias for --settings-path",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    db_path = Path(args.db_path)
    profile_path = Path(args.profile_path)
    cfg_override = args.settings_path or args.apply_config_path

    try:
        profile = config_loader.load_profile(profile_path)
        apply_config = config_loader.load_settings(cfg_override, missing_ok=(cfg_override is None))
    except config_loader.ConfigValidationError as exc:
        print(f"[ERROR] Configuration error: {exc}", file=sys.stderr)
        return 1

    if not bool((apply_config.get("answer_drafting") or {}).get("enabled", False)):
        print("Answer drafting is disabled (answer_drafting.enabled=false); skipping.")
        return 0

    if args.job_id is not None:
        job = db.get_job(args.job_id, db_path=db_path)
        if job is None:
            print(f"[ERROR] Job ID {args.job_id} not found in {db_path}.", file=sys.stderr)
            return 1
        if not args.no_harvest_questions and not args.dry_run:
            try:
                question_harvester.harvest_questions_for_jobs(
                    [job],
                    profile=profile,
                    db_path=db_path,
                )
            except Exception as exc:
                print(f"[WARN] Question harvest failed for job #{args.job_id}: {exc}", file=sys.stderr)
        target_jobs = [job]
    else:
        if not args.no_harvest_questions and not args.dry_run:
            try:
                harvest_candidates: list[dict[str, Any]] = []
                for status_name in ("TAILORED", "READY_FOR_REVIEW"):
                    for j_row in db.fetch_jobs_by_status(status_name, db_path=db_path):
                        ats = str(j_row.get("ats_type") or "").strip().lower()
                        if ats in question_harvester.SUPPORTED_ATS_TYPES and not db.list_answers_for_job(
                            int(j_row["id"]), db_path=db_path
                        ):
                            harvest_candidates.append(j_row)
                if harvest_candidates:
                    question_harvester.harvest_questions_for_jobs(
                        harvest_candidates,
                        profile=profile,
                        db_path=db_path,
                    )
            except Exception as exc:
                print(f"[WARN] Question harvest failed: {exc}", file=sys.stderr)
        target_jobs = db.get_jobs_with_unanswered_questions(
            include_answered=bool(args.force),
            db_path=db_path,
        )

    if not target_jobs:
        print("No jobs with unanswered custom questions found.")
        return 0

    totals = {
        "reused": 0,
        "drafted": 0,
        "would_draft": 0,
        "blocked": 0,
        "skipped": 0,
        "failed": 0,
    }

    for job in target_jobs:
        jid = int(job["id"])
        company = (job.get("company") or "Unknown").strip()
        role = (job.get("role") or "Unknown").strip()
        outcome = draft_for_job(
            jid,
            force=args.force,
            dry_run=args.dry_run,
            db_path=db_path,
            profile=profile,
            apply_config=apply_config,
            project_root=PROJECT_ROOT,
        )
        c = outcome["counts"]
        for k in totals:
            totals[k] += int(c.get(k, 0))

        action_label = f"would_draft={c['would_draft']}" if args.dry_run else f"drafted={c['drafted']}"
        print(
            f"[DB #{jid}] {company} - {role}: "
            f"reused={c['reused']} {action_label} blocked={c['blocked']} "
            f"skipped={c['skipped']} failed={c['failed']}"
        )

    mode_tag = "DRY-RUN " if args.dry_run else ""
    print(
        f"{mode_tag}Summary ({len(target_jobs)} job(s)): "
        f"reused={totals['reused']}, drafted={totals['drafted']}, "
        f"would_draft={totals['would_draft']}, blocked={totals['blocked']}, "
        f"skipped={totals['skipped']}, failed={totals['failed']}"
    )
    return 1 if totals["failed"] > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
