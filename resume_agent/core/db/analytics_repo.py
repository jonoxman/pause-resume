"""Analytics, dashboard summary, funnel metrics, attention items, and ghosted auto-marking."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from resume_agent.core.models import DashboardSummaryPayload

from .answer_pool_repo import get_answer_pool_counts
from .boards_repo import get_board_counts
from .connection import (
    DEFAULT_DB_PATH,
    _get_connection,
    _init_db,
    _local_today_iso,
    _parse_iso_utc,
    _run_write_transaction,
    _utc_now_iso,
)
from .runs_repo import fetch_action_runs, fetch_recent_discovery_runs
from .schema import (
    ALLOWED_ATS_TYPES,
    ALLOWED_STATUSES,
    FUNNEL_STAGES,
)

def get_status_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """Returns a dictionary mapping status -> count for all statuses present."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status").fetchall()
        counts = {s: 0 for s in ALLOWED_STATUSES}
        for r in rows:
            counts[r["status"]] = int(r["cnt"])
        return counts
    finally:
        conn.close()


def get_ats_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """Returns a dictionary mapping ats_type -> count across all jobs."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute("SELECT ats_type, COUNT(*) AS cnt FROM jobs GROUP BY ats_type").fetchall()
        counts = {a: 0 for a in ALLOWED_ATS_TYPES}
        for r in rows:
            ats_key = r["ats_type"] or "unknown"
            counts[ats_key] = counts.get(ats_key, 0) + int(r["cnt"])
        return counts
    finally:
        conn.close()



def _compute_action_statuses(
    *,
    eligible_counts: dict[str, int],
    action_runs: dict[str, dict[str, Any]],
    status_stale_days: int = 3,
    status_many_candidates_threshold: int = 20,
    allow_tailor_without_ai_filter: bool = False,
    workspace_initialized: Optional[bool] = None,
) -> dict[str, dict[str, Any]]:
    """Computes green/yellow/red status metadata for each dashboard action tile."""
    now = datetime.now(timezone.utc)
    stale_seconds = max(1, int(status_stale_days)) * 86400
    many_threshold = max(1, int(status_many_candidates_threshold))

    def _run_info(action_key: str) -> tuple[Optional[str], Optional[str], Optional[datetime]]:
        rec = action_runs.get(action_key)
        if not rec:
            return None, None, None
        finished_at = rec.get("finished_at")
        return rec.get("status"), finished_at, _parse_iso_utc(finished_at)

    def _timed_status(
        action_key: str,
        *,
        eligible: int,
        empty_reason: str,
        prereqs: list[str],
    ) -> dict[str, Any]:
        run_status, last_run_at, last_dt = _run_info(action_key)
        if eligible <= 0:
            return {
                "color": "red",
                "reason": empty_reason,
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": 0,
            }
        if run_status != "completed" or last_dt is None:
            reason = (
                "Last run did not complete successfully."
                if last_run_at is not None
                else "Never run yet."
            )
            return {
                "color": "yellow",
                "reason": reason,
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": eligible,
            }
        age_sec = (now - last_dt).total_seconds()
        if age_sec >= stale_seconds:
            age_days = max(1, int(age_sec // 86400))
            return {
                "color": "yellow",
                "reason": f"Last run was {age_days}d ago (>= {status_stale_days}d).",
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": eligible,
            }
        return {
            "color": "green",
            "reason": "Ran recently and succeeded.",
            "prereqs": prereqs,
            "last_run_at": last_run_at,
            "eligible": eligible,
        }

    def _count_status(
        action_key: str,
        *,
        eligible: int,
        empty_reason: str,
        prereqs: list[str],
    ) -> dict[str, Any]:
        run_status, last_run_at, _ = _run_info(action_key)
        if eligible <= 0:
            return {
                "color": "red",
                "reason": empty_reason,
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": 0,
            }
        if eligible >= many_threshold:
            return {
                "color": "yellow",
                "reason": f"{eligible} eligible job(s) waiting (>= {many_threshold}).",
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": eligible,
            }
        if run_status != "completed" or last_run_at is None:
            return {
                "color": "yellow",
                "reason": f"{eligible} eligible job(s) waiting; not run yet.",
                "prereqs": prereqs,
                "last_run_at": last_run_at,
                "eligible": eligible,
            }
        return {
            "color": "green",
            "reason": f"Ran recently; {eligible} job(s) waiting (< {many_threshold}).",
            "prereqs": prereqs,
            "last_run_at": last_run_at,
            "eligible": eligible,
        }

    init_status, init_last_run_at, _ = _run_info("initialize")
    if workspace_initialized is False:
        init_entry = {
            "color": "yellow",
            "reason": "Workspace files not yet initialized.",
            "prereqs": [],
            "last_run_at": init_last_run_at,
            "eligible": 1,
        }
    elif init_status == "completed" or workspace_initialized is True:
        init_entry = {
            "color": "green",
            "reason": "Workspace initialized.",
            "prereqs": [],
            "last_run_at": init_last_run_at,
            "eligible": 1,
        }
    else:
        init_entry = {
            "color": "yellow",
            "reason": "Workspace initialization has not been run yet.",
            "prereqs": [],
            "last_run_at": init_last_run_at,
            "eligible": 1,
        }

    tailor_eligible = (
        int(eligible_counts.get("tailor_with_override", 0))
        if allow_tailor_without_ai_filter
        else int(eligible_counts.get("tailor", 0))
    )
    tailor_prereqs = ["prefilter"] if allow_tailor_without_ai_filter else ["ai-filter"]
    tailor_empty = (
        "No AI_FILTER_PASSED or PREFILTER_PASSED jobs available for tailoring."
        if allow_tailor_without_ai_filter
        else "No AI_FILTER_PASSED jobs available for tailoring."
    )

    discover_eligible = int(eligible_counts.get("discover", 0))
    maint_eligible = max(1, int(eligible_counts.get("maintenance", 0)))

    return {
        "initialize": init_entry,
        "discover": _timed_status(
            "discover",
            eligible=discover_eligible,
            empty_reason="No active job boards configured.",
            prereqs=[],
        ),
        "prefilter": _count_status(
            "prefilter",
            eligible=int(eligible_counts.get("prefilter", 0)),
            empty_reason="No discovered jobs to pre-filter. Run Discover first.",
            prereqs=["discover"],
        ),
        "ai-filter": _count_status(
            "ai-filter",
            eligible=int(eligible_counts.get("ai_filter", 0)),
            empty_reason="No PREFILTER_PASSED jobs available. Run Pre-Filter first.",
            prereqs=["prefilter"],
        ),
        "tailor": _count_status(
            "tailor",
            eligible=tailor_eligible,
            empty_reason=tailor_empty,
            prereqs=tailor_prereqs,
        ),
        "batch-apply": _count_status(
            "batch-apply",
            eligible=int(eligible_counts.get("batch_apply", 0)),
            empty_reason="No tailored jobs ready for apply. Run Tailor first.",
            prereqs=["tailor"],
        ),
        "maintenance": _timed_status(
            "maintenance",
            eligible=maint_eligible,
            empty_reason="No active jobs for maintenance.",
            prereqs=[],
        ),
        "run-pipeline": _timed_status(
            "run-pipeline",
            eligible=discover_eligible,
            empty_reason="No active job boards configured.",
            prereqs=[],
        ),
    }


def get_dashboard_summary(
    db_path: Path | str = DEFAULT_DB_PATH,
    *,
    status_stale_days: int = 3,
    status_many_candidates_threshold: int = 20,
    allow_tailor_without_ai_filter: bool = False,
    workspace_initialized: Optional[bool] = None,
) -> DashboardSummaryPayload:
    """Returns aggregate job, ATS, board, discovery run, and unanswered-question metrics."""
    status_counts = get_status_counts(db_path=db_path)
    ats_counts = get_ats_counts(db_path=db_path)
    board_counts = get_board_counts(db_path=db_path)
    recent_runs = fetch_recent_discovery_runs(limit=10, db_path=db_path)
    answer_pool_counts = get_answer_pool_counts(db_path=db_path)

    conn = _get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT a.job_db_id) AS jobs_cnt,
                   COUNT(*) AS questions_cnt
              FROM application_answers a
              JOIN jobs j ON a.job_db_id = j.id
             WHERE (a.answer_text IS NULL OR TRIM(a.answer_text) = '')
               AND a.job_db_id IS NOT NULL
               AND j.status IN ('PREFILTER_PASSED', 'AI_FILTER_PASSED', 'TAILORED', 'READY_FOR_REVIEW')
            """
        ).fetchone()
        jobs_with_unanswered_count = int(row["jobs_cnt"] or 0)
        unanswered_questions_count = int(row["questions_cnt"] or 0)
    finally:
        conn.close()

    eligible_counts = {
        "discover": int(board_counts.get("active", 0)),
        "prefilter": sum(
            int(status_counts.get(s, 0))
            for s in (
                "DISCOVERED",
                "PREFILTER_PASSED",
                "REJECTED_RULES",
                "REJECTED_LLM",
                "AI_FILTER_PASSED",
            )
        ),
        "ai_filter": int(status_counts.get("PREFILTER_PASSED", 0)),
        "tailor": int(status_counts.get("AI_FILTER_PASSED", 0)),
        "tailor_with_override": (
            int(status_counts.get("AI_FILTER_PASSED", 0))
            + int(status_counts.get("PREFILTER_PASSED", 0))
        ),
        "batch_apply": (
            int(status_counts.get("TAILORED", 0))
            + int(status_counts.get("READY_FOR_REVIEW", 0))
        ),
        "maintenance": sum(
            int(status_counts.get(s, 0))
            for s in (
                "TAILORED",
                "READY_FOR_REVIEW",
                "SUBMITTED",
                "SCREENING",
                "INTERVIEWING",
                "PREFILTER_PASSED",
                "AI_FILTER_PASSED",
            )
        ),
    }

    action_runs = fetch_action_runs(db_path=db_path)
    action_statuses = _compute_action_statuses(
        eligible_counts=eligible_counts,
        action_runs=action_runs,
        status_stale_days=status_stale_days,
        status_many_candidates_threshold=status_many_candidates_threshold,
        allow_tailor_without_ai_filter=allow_tailor_without_ai_filter,
        workspace_initialized=workspace_initialized,
    )

    return {
        "total_jobs": sum(status_counts.values()),
        "status_counts": status_counts,
        "eligible_counts": eligible_counts,
        "action_statuses": action_statuses,
        "ats_counts": ats_counts,
        "board_counts": board_counts,
        "recent_discovery_runs": recent_runs,
        "jobs_with_unanswered_count": jobs_with_unanswered_count,
        "unanswered_questions_count": unanswered_questions_count,
        "answer_pool_counts": answer_pool_counts,
    }



_FUNNEL_STAGE_RANK = {
    "DISCOVERED": 0,
    "REJECTED_RULES": 0,
    "FAILED": 0,
    "CLOSED_OR_SKIPPED": 0,
    "PREFILTER_PASSED": 1,
    "REJECTED_LLM": 1,
    "AI_FILTER_PASSED": 2,
    "TAILORED": 3,
    "READY_FOR_REVIEW": 3,
    "SUBMITTED": 4,
    "REJECTED": 4,
    "GHOSTED": 4,
    "SCREENING": 5,
    "INTERVIEWING": 6,
    "OFFER": 7,
}


def _pct(num: int, den: int) -> float:
    return round((num / den) * 100.0, 1) if den > 0 else 0.0


def _classify_source_prefix(source: Optional[str]) -> str:
    src = (source or "").strip().lower()
    if src.startswith("ats"):
        return "ats"
    if src.startswith("jobspy"):
        return "jobspy"
    if src.startswith("manual") or src == "jobs_txt" or not src:
        return "manual"
    return src.split(":", 1)[0]



def get_funnel_analytics(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """
    Computes current status counts, cumulative pipeline funnel metrics & conversion rates,
    and breakdowns by ats_type, source prefix, and fit_score buckets.
    """
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        jobs_rows = conn.execute(
            "SELECT id, status, ats_type, source, fit_score, applied_at FROM jobs ORDER BY id ASC"
        ).fetchall()
        event_rows = conn.execute(
            "SELECT job_db_id, old_status, new_status FROM job_events"
        ).fetchall()
    finally:
        conn.close()

    event_max_rank: dict[int, int] = {}
    for ev in event_rows:
        jid = int(ev["job_db_id"])
        best = event_max_rank.get(jid, 0)
        for st in (ev["old_status"], ev["new_status"]):
            if st:
                best = max(best, _FUNNEL_STAGE_RANK.get(st, 0))
        event_max_rank[jid] = best

    status_counts = {s: 0 for s in ALLOWED_STATUSES}
    funnel_counts = {stage: 0 for stage in FUNNEL_STAGES}
    by_ats: dict[str, dict[str, int]] = {}
    by_source: dict[str, dict[str, int]] = {
        prefix: {"total": 0, "tailored": 0, "submitted": 0, "interviewing": 0, "offer": 0}
        for prefix in ("ats", "jobspy", "manual")
    }
    fit_score_buckets: dict[str, dict[str, Any]] = {
        bucket: {"total": 0, "submitted": 0, "interviewing": 0, "offer": 0, "interview_rate_pct": 0.0}
        for bucket in ("1-5", "6-7", "8-10")
    }

    for jr in jobs_rows:
        jid = int(jr["id"])
        cur_status = jr["status"]
        if cur_status in status_counts:
            status_counts[cur_status] += 1
        else:
            status_counts[cur_status] = status_counts.get(cur_status, 0) + 1

        rank = _FUNNEL_STAGE_RANK.get(cur_status, 0)
        if jr["applied_at"] and str(jr["applied_at"]).strip():
            rank = max(rank, 4)
        rank = max(rank, event_max_rank.get(jid, 0))

        for idx, stage in enumerate(FUNNEL_STAGES):
            if rank >= idx:
                funnel_counts[stage] += 1

        is_tailored = int(rank >= 3)
        is_submitted = int(rank >= 4)
        is_interviewing = int(rank >= 6)
        is_offer = int(rank >= 7)

        ats_key = (jr["ats_type"] or "unknown").strip().lower() or "unknown"
        ats_stats = by_ats.setdefault(
            ats_key,
            {"total": 0, "tailored": 0, "submitted": 0, "interviewing": 0, "offer": 0},
        )
        ats_stats["total"] += 1
        ats_stats["tailored"] += is_tailored
        ats_stats["submitted"] += is_submitted
        ats_stats["interviewing"] += is_interviewing
        ats_stats["offer"] += is_offer

        src_key = _classify_source_prefix(jr["source"])
        src_stats = by_source.setdefault(
            src_key,
            {"total": 0, "tailored": 0, "submitted": 0, "interviewing": 0, "offer": 0},
        )
        src_stats["total"] += 1
        src_stats["tailored"] += is_tailored
        src_stats["submitted"] += is_submitted
        src_stats["interviewing"] += is_interviewing
        src_stats["offer"] += is_offer

        score = jr["fit_score"]
        if score is not None:
            score_int = int(score)
            bucket_key: Optional[str] = None
            if 1 <= score_int <= 5:
                bucket_key = "1-5"
            elif 6 <= score_int <= 7:
                bucket_key = "6-7"
            elif 8 <= score_int <= 10:
                bucket_key = "8-10"
            if bucket_key is not None:
                b_stats = fit_score_buckets[bucket_key]
                b_stats["total"] += 1
                b_stats["submitted"] += is_submitted
                b_stats["interviewing"] += is_interviewing
                b_stats["offer"] += is_offer

    for b_stats in fit_score_buckets.values():
        b_stats["interview_rate_pct"] = _pct(b_stats["interviewing"], b_stats["submitted"])

    top_count = funnel_counts[FUNNEL_STAGES[0]]
    funnel_stages: list[dict[str, Any]] = []
    for idx, stage in enumerate(FUNNEL_STAGES):
        cnt = funnel_counts[stage]
        prev_cnt = cnt if idx == 0 else funnel_counts[FUNNEL_STAGES[idx - 1]]
        funnel_stages.append(
            {
                "stage": stage,
                "count": cnt,
                "conversion_from_prev_pct": _pct(cnt, prev_cnt),
                "conversion_from_top_pct": _pct(cnt, top_count),
            }
        )

    conversion_rates = {
        f"{FUNNEL_STAGES[i - 1]}_to_{FUNNEL_STAGES[i]}": _pct(
            funnel_counts[FUNNEL_STAGES[i]],
            funnel_counts[FUNNEL_STAGES[i - 1]],
        )
        for i in range(1, len(FUNNEL_STAGES))
    }
    conversion_rates["SUBMITTED_to_INTERVIEWING"] = _pct(
        funnel_counts["INTERVIEWING"], funnel_counts["SUBMITTED"]
    )
    conversion_rates["SUBMITTED_to_OFFER"] = _pct(
        funnel_counts["OFFER"], funnel_counts["SUBMITTED"]
    )
    conversion_rates["DISCOVERED_to_OFFER"] = _pct(
        funnel_counts["OFFER"], funnel_counts["DISCOVERED"]
    )

    by_ats_sorted = dict(
        sorted(by_ats.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    )

    return {
        "total_jobs": len(jobs_rows),
        "status_counts": status_counts,
        "funnel_counts": funnel_counts,
        "funnel_stages": funnel_stages,
        "conversion_rates": conversion_rates,
        "by_ats": by_ats_sorted,
        "by_source": by_source,
        "fit_score_buckets": fit_score_buckets,
    }


TERMINAL_FOLLOWUP_STATUSES = (
    "REJECTED",
    "GHOSTED",
    "CLOSED_OR_SKIPPED",
    "REJECTED_RULES",
    "REJECTED_LLM",
    "OFFER",
)

AUTO_FOLLOWUP_STATUSES = (
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
)



def _normalize_date_yyyy_mm_dd(value: Optional[str]) -> Optional[str]:
    """Normalizes a date or ISO timestamp string to 'YYYY-MM-DD', or returns None if empty/invalid."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:$|[\sT])", raw)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date().isoformat()
        except ValueError:
            return None
    dt = _parse_iso_utc(raw)
    if dt is not None:
        return dt.date().isoformat()
    return None


def get_attention_items(
    stale_review_days: int = 7,
    followup_after_days: int = 10,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Returns actionable items needing attention:
    - expiring_tailored: TAILORED/READY_FOR_REVIEW jobs older than stale_review_days
    - followups_due: any non-terminal job with normalized follow_up_at <= local today,
      plus SUBMITTED/SCREENING/INTERVIEWING jobs with no explicit follow_up_at that are
      stale past followup_after_days
    - pending_unanswered: count of unanswered job-specific application_answers rows
    """
    _init_db(db_path)
    now_dt = _parse_iso_utc(_utc_now_iso()) or datetime.now(timezone.utc).replace(microsecond=0)
    today_str = _local_today_iso()
    stale_cutoff = now_dt - timedelta(days=int(stale_review_days))
    followup_cutoff = now_dt - timedelta(days=int(followup_after_days))

    terminal_sql = ", ".join(f"'{s}'" for s in TERMINAL_FOLLOWUP_STATUSES)
    auto_fu_sql = ", ".join(f"'{s}'" for s in AUTO_FOLLOWUP_STATUSES)

    conn = _get_connection(db_path)
    try:
        tailored_rows = conn.execute(
            """
            SELECT *
              FROM jobs
             WHERE status IN ('TAILORED', 'READY_FOR_REVIEW')
             ORDER BY COALESCE(updated_at, created_at) ASC, id ASC
            """
        ).fetchall()
        active_rows = conn.execute(
            f"""
            SELECT *
              FROM jobs
             WHERE status NOT IN ({terminal_sql})
               AND (
                   (
                       date(TRIM(follow_up_at)) IS NOT NULL
                       AND date(TRIM(follow_up_at)) <= ?
                   )
                   OR (
                       date(TRIM(follow_up_at)) IS NULL
                       AND NULLIF(TRIM(COALESCE(follow_up_at, '')), '') IS NOT NULL
                   )
                   OR (
                       NULLIF(TRIM(COALESCE(follow_up_at, '')), '') IS NULL
                       AND status IN ({auto_fu_sql})
                   )
               )
             ORDER BY
                 COALESCE(
                     date(TRIM(follow_up_at)),
                     NULLIF(TRIM(follow_up_at), ''),
                     applied_at,
                     updated_at,
                     created_at
                 ) ASC,
                 id ASC
            """,
            (today_str,),
        ).fetchall()
        unanswered_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
              FROM application_answers a
              JOIN jobs j ON a.job_db_id = j.id
             WHERE (a.answer_text IS NULL OR TRIM(a.answer_text) = '')
               AND a.job_db_id IS NOT NULL
               AND j.status IN ('PREFILTER_PASSED', 'AI_FILTER_PASSED', 'TAILORED', 'READY_FOR_REVIEW')
            """
        ).fetchone()
    finally:
        conn.close()

    expiring_tailored: list[dict[str, Any]] = []
    for row in tailored_rows:
        ref_dt = _parse_iso_utc(row["updated_at"] or row["created_at"])
        if ref_dt is not None and ref_dt < stale_cutoff:
            expiring_tailored.append(dict(row))

    followups_due: list[dict[str, Any]] = []
    for row in active_rows:
        fu_raw = (row["follow_up_at"] or "").strip()
        if fu_raw:
            fu_norm = _normalize_date_yyyy_mm_dd(fu_raw)
            if fu_norm is not None and fu_norm <= today_str:
                item = dict(row)
                item["follow_up_at"] = fu_norm
                followups_due.append(item)
            continue

        if row["status"] not in AUTO_FOLLOWUP_STATUSES:
            continue

        applied_dt = _parse_iso_utc(row["applied_at"] or row["updated_at"] or row["created_at"])
        updated_dt = _parse_iso_utc(row["updated_at"] or row["created_at"])
        if (
            applied_dt is not None
            and applied_dt < followup_cutoff
            and updated_dt is not None
            and updated_dt < followup_cutoff
        ):
            followups_due.append(dict(row))

    followups_due.sort(
        key=lambda j: (
            j.get("follow_up_at")
            or _normalize_date_yyyy_mm_dd(
                j.get("applied_at") or j.get("updated_at") or j.get("created_at")
            )
            or "",
            int(j["id"]),
        )
    )

    return {
        "expiring_tailored": expiring_tailored,
        "followups_due": followups_due,
        "pending_unanswered": int(unanswered_row["cnt"] or 0),
    }


def auto_mark_ghosted(
    ghosted_after_days: int = 30,
    dry_run: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[int]:
    """
    Finds SUBMITTED jobs whose COALESCE(applied_at, updated_at, created_at) is older
    than ghosted_after_days with no job_events row newer than cutoff. Updates them to
    GHOSTED unless dry_run=True, and returns the affected job IDs.
    """
    _init_db(db_path)
    now_iso = _utc_now_iso()
    now_dt = _parse_iso_utc(now_iso) or datetime.now(timezone.utc).replace(microsecond=0)
    cutoff_dt = now_dt - timedelta(days=int(ghosted_after_days))

    conn = _get_connection(db_path)
    try:
        candidates = conn.execute(
            """
            SELECT id, applied_at, updated_at, created_at
              FROM jobs
             WHERE status = 'SUBMITTED'
             ORDER BY id ASC
            """
        ).fetchall()

        if not candidates:
            return []

        cand_ids = [int(r["id"]) for r in candidates]
        placeholders = ", ".join("?" for _ in cand_ids)
        ev_rows = conn.execute(
            f"""
            SELECT job_db_id, created_at
              FROM job_events
             WHERE job_db_id IN ({placeholders})
            """,
            tuple(cand_ids),
        ).fetchall()

        events_by_job: dict[int, list[str]] = {}
        for ev in ev_rows:
            events_by_job.setdefault(int(ev["job_db_id"]), []).append(ev["created_at"])

        affected_ids: list[int] = []
        for row in candidates:
            jid = int(row["id"])
            ref_dt = _parse_iso_utc(row["applied_at"] or row["updated_at"] or row["created_at"])
            if ref_dt is None or ref_dt >= cutoff_dt:
                continue

            has_recent_event = False
            for ev_ts in events_by_job.get(jid, ()):
                ev_dt = _parse_iso_utc(ev_ts)
                if ev_dt is not None and ev_dt >= cutoff_dt:
                    has_recent_event = True
                    break
            if not has_recent_event:
                affected_ids.append(jid)

        if not dry_run and affected_ids:
            with conn:
                for jid in affected_ids:
                    conn.execute(
                        "UPDATE jobs SET status = 'GHOSTED', updated_at = ? WHERE id = ?",
                        (now_iso, jid),
                    )
                    conn.execute(
                        """
                        INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                        VALUES (?, 'SUBMITTED', 'GHOSTED', 'auto_ghosted', ?)
                        """,
                        (jid, now_iso),
                    )
        return affected_ids
    finally:
        conn.close()


