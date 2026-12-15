"""Jobs, job events, CSV export, lifecycle, and company overrides repository."""

from __future__ import annotations

import csv
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple

from resume_agent import PROJECT_ROOT
from resume_agent.core.models import JobEventRecord, JobRecord

from .answer_pool_repo import list_answers_for_job
from .connection import (
    DEFAULT_CSV_PATH,
    DEFAULT_DB_PATH,
    _CSV_EXPORT_LOCK,
    _get_connection,
    _init_db,
    _pkg_attr,
    _run_write_transaction,
    _utc_now_iso,
    compute_dedupe_key,
    normalize_url,
)
from .schema import (
    ALLOWED_ATS_TYPES,
    ALLOWED_OVERRIDE_RULES,
    ALLOWED_STATUSES,
    ALLOWED_WORKPLACE_TYPES,
    PROTECTED_JOB_STATUSES,
    RESETTABLE_JOB_STATUSES,
)

def _export_summary_csv(*args: Any, **kwargs: Any) -> Path:
    return _pkg_attr("export_summary_csv", export_summary_csv)(*args, **kwargs)


def _sync_failed_jobs_notification(
    conn: sqlite3.Connection,
    *,
    now_iso: str,
    reactivate: bool,
) -> None:
    try:
        from resume_agent.ops import notifications
    except ImportError:
        return
    sync_fn = getattr(notifications, "sync_failed_jobs_on_conn", None)
    if callable(sync_fn):
        sync_fn(conn, now_iso=now_iso, reactivate=reactivate)

CSV_HEADERS = [
    "Company",
    "Role",
    "Job_ID",
    "Fit_Score",
    "Status",
    "PDF_Path",
    "Reason",
    "DB_ID",
    "ATS_Type",
    "Canonical_URL",
    "Updated_At",
    "Location",
    "Requires_Login",
    "Apply_URL",
    "Applied_At",
    "Follow_Up_At",
    "Interview_Stage",
    "Outcome_Notes",
    "Pay",
]


_CORP_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "llp",
    "lp",
    "ltd",
    "limited",
    "corp",
    "corporation",
    "co",
    "plc",
    "gmbh",
    "sarl",
    "bv",
    "nv",
    "ag",
}

_COUNTRY_ALIASES = {
    "us": "country:us",
    "usa": "country:us",
    "u s": "country:us",
    "u s a": "country:us",
    "united states": "country:us",
    "united states of america": "country:us",
    "canada": "country:ca",
    "uk": "country:uk",
    "u k": "country:uk",
    "united kingdom": "country:uk",
    "great britain": "country:uk",
    "gb": "country:uk",
    "england": "country:uk",
    "germany": "country:de",
    "deutschland": "country:de",
    "france": "country:fr",
    "australia": "country:au",
    "india": "country:in",
    "singapore": "country:sg",
    "ireland": "country:ie",
    "netherlands": "country:nl",
}

_REGION_ALIASES = {
    "on": "region:on",
    "ontario": "region:on",
    "bc": "region:bc",
    "british columbia": "region:bc",
    "qc": "region:qc",
    "quebec": "region:qc",
    "ab": "region:ab",
    "alberta": "region:ab",
    "ca": "region:ca",
    "california": "region:ca",
    "ny": "region:ny",
    "new york": "region:ny",
    "wa": "region:wa",
    "washington": "region:wa",
    "tx": "region:tx",
    "texas": "region:tx",
    "ma": "region:ma",
    "massachusetts": "region:ma",
    "il": "region:il",
    "illinois": "region:il",
    "co": "region:co",
    "colorado": "region:co",
}



def _validate_status(status: str) -> None:
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Allowed: {ALLOWED_STATUSES}")


def _validate_ats_type(ats_type: str) -> None:
    if ats_type not in ALLOWED_ATS_TYPES:
        raise ValueError(f"Invalid ats_type '{ats_type}'. Allowed: {ALLOWED_ATS_TYPES}")


def _normalize_workplace_type(workplace_type: Optional[str]) -> Optional[str]:
    if workplace_type is None:
        return None
    if not isinstance(workplace_type, str):
        raise ValueError(f"Invalid workplace_type '{workplace_type}'. Allowed: {ALLOWED_WORKPLACE_TYPES}")
    cleaned = workplace_type.strip().lower()
    if not cleaned:
        return None
    if cleaned not in ALLOWED_WORKPLACE_TYPES:
        raise ValueError(f"Invalid workplace_type '{workplace_type}'. Allowed: {ALLOWED_WORKPLACE_TYPES}")
    return cleaned


def _normalize_company_name(company: Optional[str]) -> str:
    if not company:
        return ""
    cleaned = re.sub(r"[^\w\s]", " ", company.lower())
    tokens = [t for t in cleaned.split() if t]
    while len(tokens) > 1 and tokens[-1] in _CORP_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _normalize_role_name(role: Optional[str]) -> str:
    if not role:
        return ""
    cleaned = re.sub(r"[^\w\s+#]", " ", role.lower())
    return " ".join(cleaned.split())


def _parse_location_components(location: str) -> dict:
    raw = location.strip().lower()
    is_remote = bool(re.search(r"\bremote\b|\bwfh\b|\bwork from home\b", raw))
    parts = [re.sub(r"[^\w\s]", " ", p).strip() for p in re.split(r"[,;/|()]+", raw)]
    parts = [" ".join(p.split()) for p in parts if p and p.strip()]

    countries: set[str] = set()
    regions: set[str] = set()
    cities: set[str] = set()
    tokens: set[str] = set()

    for idx, part in enumerate(parts):
        # Strip leading workplace keywords like "hybrid" / "onsite" / "remote" from segment.
        cleaned_part = re.sub(r"\b(remote|hybrid|onsite|on site|in office)\b", "", part).strip()
        cleaned_part = " ".join(cleaned_part.split())
        if not cleaned_part:
            continue

        if cleaned_part in _COUNTRY_ALIASES:
            countries.add(_COUNTRY_ALIASES[cleaned_part])
        elif cleaned_part == "ca" and (
            (regions & {"region:on", "region:bc", "region:qc", "region:ab"})
            or (cities & {"toronto", "vancouver", "montreal", "ottawa", "waterloo", "calgary", "edmonton"})
        ):
            countries.add("country:ca")
        elif cleaned_part in _REGION_ALIASES and (idx > 0 or len(parts) == 1):
            regions.add(_REGION_ALIASES[cleaned_part])
        else:
            cities.add(cleaned_part)

        for tok in cleaned_part.split():
            if len(tok) > 1 or tok in {"c", "x"}:
                tokens.add(tok)

    norm_full = " ".join(re.sub(r"[^\w\s]", " ", raw).split())
    return {
        "norm_full": norm_full,
        "is_remote": is_remote,
        "countries": countries,
        "regions": regions,
        "cities": cities,
        "tokens": tokens,
    }


def _locations_compatible(loc_a: Optional[str], loc_b: Optional[str]) -> bool:
    a = (loc_a or "").strip()
    b = (loc_b or "").strip()
    if not a or not b:
        return True

    pa = _parse_location_components(a)
    pb = _parse_location_components(b)

    if pa["is_remote"] and pb["is_remote"]:
        return True

    if pa["countries"] and pb["countries"] and pa["countries"].isdisjoint(pb["countries"]):
        return False
    if pa["regions"] and pb["regions"] and pa["regions"].isdisjoint(pb["regions"]):
        return False

    if pa["cities"] and pb["cities"]:
        city_match = any(
            ca == cb
            for ca in pa["cities"]
            for cb in pb["cities"]
        )
        if not city_match:
            return False

    if pa["norm_full"] in pb["norm_full"] or pb["norm_full"] in pa["norm_full"]:
        return True
    if pa["tokens"] and pb["tokens"] and not pa["tokens"].isdisjoint(pb["tokens"]):
        return True
    return False


def _find_soft_duplicate(
    conn: sqlite3.Connection,
    *,
    company: str,
    role: str,
    location: Optional[str],
    soft_dedupe_days: int,
    restrict_to_jobspy: bool = False,
) -> Optional[sqlite3.Row]:
    norm_company = _normalize_company_name(company)
    norm_role = _normalize_role_name(role)
    if not norm_company or not norm_role:
        return None

    cutoff_dt = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(
        days=max(0, int(soft_dedupe_days))
    )
    cutoff_iso = cutoff_dt.isoformat()

    source_clause = "AND source LIKE 'jobspy%'" if restrict_to_jobspy else ""
    candidates = conn.execute(
        f"""
        SELECT id, company, role, location, apply_url, status,
               job_id, workplace_type, posted_at, created_at
          FROM jobs
         WHERE created_at >= ?
           AND company IS NOT NULL
           AND role IS NOT NULL
           {source_clause}
         ORDER BY id DESC
        """,
        (cutoff_iso,),
    ).fetchall()

    for row in candidates:
        if (
            _normalize_company_name(row["company"]) == norm_company
            and _normalize_role_name(row["role"]) == norm_role
            and _locations_compatible(row["location"], location)
        ):
            return row
    return None


def upsert_job(
    *,
    raw_text: str,
    canonical_url: Optional[str] = None,
    dedupe_key: Optional[str] = None,
    company: Optional[str] = None,
    role: Optional[str] = None,
    job_id: Optional[str] = None,
    ats_type: str = "unknown",
    source: str = "jobs_txt",
    status: str = "DISCOVERED",
    apply_url: Optional[str] = None,
    location: Optional[str] = None,
    workplace_type: Optional[str] = None,
    posted_at: Optional[str] = None,
    requires_login: int | bool = 0,
    enable_soft_dedupe: Optional[bool] = None,
    soft_dedupe_days: int = 60,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Tuple[int, bool]:
    """
    Inserts a new job or updates last_seen_at if dedupe_key (or soft match) already exists.
    Returns (job_db_id, inserted_new).
    """
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("raw_text must be a non-empty string.")
    _validate_status(status)
    _validate_ats_type(ats_type)
    norm_workplace = _normalize_workplace_type(workplace_type)

    norm_url = normalize_url(canonical_url) if canonical_url and canonical_url.strip() else None
    norm_apply_url = apply_url.strip() if apply_url and apply_url.strip() else None
    norm_location = location.strip() if location and location.strip() else None
    norm_posted_at = posted_at.strip() if posted_at and posted_at.strip() else None
    norm_job_id = job_id.strip() if job_id and str(job_id).strip() else None
    req_login_int = 1 if requires_login else 0
    is_ats_source = bool(source and (source.startswith("ats:") or source.startswith("ats_poller")))
    is_jobspy_source = bool(source and source.startswith("jobspy"))
    use_soft_dedupe = (
        (is_jobspy_source or is_ats_source)
        if enable_soft_dedupe is None
        else bool(enable_soft_dedupe)
    )
    key = dedupe_key.strip() if dedupe_key and dedupe_key.strip() else compute_dedupe_key(raw_text, norm_url)

    now = _utc_now_iso()

    def _is_missing_or_unknown(val: Optional[str]) -> bool:
        cleaned = str(val or "").strip()
        return not cleaned or cleaned.lower() == "unknown"

    def _tx(conn: sqlite3.Connection) -> Tuple[int, bool]:
        existing = conn.execute(
            "SELECT id, company, role FROM jobs WHERE dedupe_key = ?", (key,)
        ).fetchone()
        if existing is not None:
            existing_id = int(existing["id"])
            next_company = existing["company"]
            if _is_missing_or_unknown(next_company) and not _is_missing_or_unknown(company):
                next_company = str(company).strip()
            next_role = existing["role"]
            if _is_missing_or_unknown(next_role) and not _is_missing_or_unknown(role):
                next_role = str(role).strip()
            conn.execute(
                "UPDATE jobs SET last_seen_at = ?, company = ?, role = ? WHERE id = ?",
                (now, next_company, next_role, existing_id),
            )
            return existing_id, False

        if use_soft_dedupe and company and company.strip() and role and role.strip():
            matched = _find_soft_duplicate(
                conn,
                company=company,
                role=role,
                location=norm_location,
                soft_dedupe_days=soft_dedupe_days,
                restrict_to_jobspy=is_ats_source,
            )
            if matched is not None:
                matched_id = int(matched["id"])
                if is_ats_source and matched["status"] == "DISCOVERED":
                    next_company = matched["company"]
                    if _is_missing_or_unknown(next_company) and not _is_missing_or_unknown(company):
                        next_company = str(company).strip()
                    next_role = matched["role"]
                    if _is_missing_or_unknown(next_role) and not _is_missing_or_unknown(role):
                        next_role = str(role).strip()
                    next_job_id = norm_job_id if norm_job_id else matched["job_id"]
                    next_apply = norm_apply_url if norm_apply_url else matched["apply_url"]
                    next_location = norm_location if norm_location else matched["location"]
                    next_workplace = norm_workplace if norm_workplace else matched["workplace_type"]
                    next_posted = norm_posted_at if norm_posted_at else matched["posted_at"]
                    conn.execute(
                        """
                        UPDATE jobs
                           SET dedupe_key = ?,
                               canonical_url = ?,
                               company = ?,
                               role = ?,
                               ats_type = ?,
                               requires_login = ?,
                               raw_text = ?,
                               job_id = ?,
                               apply_url = ?,
                               location = ?,
                               workplace_type = ?,
                               posted_at = ?,
                               last_seen_at = ?,
                               updated_at = ?
                         WHERE id = ?
                        """,
                        (
                            key,
                            norm_url,
                            next_company,
                            next_role,
                            ats_type,
                            req_login_int,
                            raw_text,
                            next_job_id,
                            next_apply,
                            next_location,
                            next_workplace,
                            next_posted,
                            now,
                            now,
                            matched_id,
                        ),
                    )
                    return matched_id, False

                next_company = matched["company"]
                if _is_missing_or_unknown(next_company) and not _is_missing_or_unknown(company):
                    next_company = str(company).strip()
                next_role = matched["role"]
                if _is_missing_or_unknown(next_role) and not _is_missing_or_unknown(role):
                    next_role = str(role).strip()
                next_apply = matched["apply_url"]
                if (not next_apply or not str(next_apply).strip()) and norm_apply_url:
                    next_apply = norm_apply_url
                next_location = matched["location"]
                if (not next_location or not str(next_location).strip()) and norm_location:
                    next_location = norm_location
                conn.execute(
                    """
                    UPDATE jobs
                       SET last_seen_at = ?,
                           company = ?,
                           role = ?,
                           apply_url = ?,
                           location = ?
                     WHERE id = ?
                    """,
                    (now, next_company, next_role, next_apply, next_location, matched_id),
                )
                return matched_id, False

        cur = conn.execute(
            """
            INSERT INTO jobs (
                dedupe_key, canonical_url, company, role, job_id,
                ats_type, source, raw_text, status,
                apply_url, location, workplace_type, posted_at,
                requires_login, last_seen_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                norm_url,
                company,
                role,
                job_id,
                ats_type,
                source,
                raw_text,
                status,
                norm_apply_url,
                norm_location,
                norm_workplace,
                norm_posted_at,
                req_login_int,
                now,
                now,
                now,
            ),
        )
        new_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (new_id, None, status, f"Initial insert via {source}", now),
        )
        if status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
        return new_id, True

    return _run_write_transaction(db_path, _tx)


def get_job(job_db_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[JobRecord]:
    """Fetches a single job row by integer ID."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_db_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_job_by_dedupe_key(dedupe_key: str, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[JobRecord]:
    """Fetches a single job row by dedupe_key."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def fetch_jobs_by_status(
    statuses: str | Sequence[str],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[JobRecord]:
    """Returns jobs matching one or more statuses, ordered by id ASC."""
    if isinstance(statuses, str):
        status_list = [statuses]
    else:
        status_list = list(statuses)

    if not status_list:
        return []
    for s in status_list:
        _validate_status(s)

    _init_db(db_path)
    placeholders = ", ".join("?" for _ in status_list)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id ASC",
            tuple(status_list),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def fetch_all_jobs(db_path: Path | str = DEFAULT_DB_PATH) -> list[JobRecord]:
    """Returns all jobs ordered by id ASC."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def fetch_job_events(job_db_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[JobEventRecord]:
    """Returns audit trail events for a job ordered chronologically."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM job_events WHERE job_db_id = ? ORDER BY id ASC",
            (job_db_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_job_status(
    job_db_id: int,
    new_status: str,
    *,
    fit_reason: Optional[str] = None,
    fit_score: Optional[int] = None,
    company: Optional[str] = None,
    role: Optional[str] = None,
    note: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Updates a job's status (and optional metadata) and appends a job_events audit record."""
    _validate_status(new_status)
    now = _utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> None:
        existing = conn.execute(
            "SELECT status, fit_reason, fit_score, company, role FROM jobs WHERE id = ?",
            (job_db_id,),
        ).fetchone()
        if not existing:
            raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

        old_status = existing["status"]
        next_reason = fit_reason if fit_reason is not None else existing["fit_reason"]
        next_score = fit_score if fit_score is not None else existing["fit_score"]
        next_company = company if company is not None else existing["company"]
        next_role = role if role is not None else existing["role"]

        conn.execute(
            """
            UPDATE jobs
               SET status = ?,
                   fit_reason = ?,
                   fit_score = ?,
                   company = ?,
                   role = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (new_status, next_reason, next_score, next_company, next_role, now, job_db_id),
        )
        conn.execute(
            """
            INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (job_db_id, old_status, new_status, note if note is not None else fit_reason, now),
        )
        if new_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
        elif old_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)

    _run_write_transaction(db_path, _tx)


def update_tailoring_result(
    job_db_id: int,
    *,
    status: str,
    company: Optional[str] = None,
    role: Optional[str] = None,
    job_id: Optional[str] = None,
    fit_score: Optional[int] = None,
    fit_reason: Optional[str] = None,
    tailored_tex_path: Optional[str] = None,
    tailored_pdf_path: Optional[str] = None,
    note: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Updates job metadata, tailoring output paths, status, and logs an event in job_events."""
    _validate_status(status)
    now = _utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> None:
        existing = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_db_id,)).fetchone()
        if not existing:
            raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

        old_status = existing["status"]
        conn.execute(
            """
            UPDATE jobs
               SET company = ?,
                   role = ?,
                   job_id = ?,
                   status = ?,
                   fit_score = ?,
                   fit_reason = ?,
                   tailored_tex_path = ?,
                   tailored_pdf_path = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (
                company if company is not None else existing["company"],
                role if role is not None else existing["role"],
                job_id if job_id is not None else existing["job_id"],
                status,
                fit_score if fit_score is not None else existing["fit_score"],
                fit_reason if fit_reason is not None else existing["fit_reason"],
                tailored_tex_path if tailored_tex_path is not None else existing["tailored_tex_path"],
                tailored_pdf_path if tailored_pdf_path is not None else existing["tailored_pdf_path"],
                now,
                job_db_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                job_db_id,
                old_status,
                status,
                note if note is not None else fit_reason,
                now,
            ),
        )
        if status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
        elif old_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)

    _run_write_transaction(db_path, _tx)


def _resolve_summary_csv_path(
    db_path: Path | str,
    csv_path: Path | str | None = None,
) -> Path:
    if csv_path is not None:
        return Path(csv_path)
    if Path(db_path).resolve() == DEFAULT_DB_PATH.resolve():
        return DEFAULT_CSV_PATH
    return Path(db_path).resolve().parent / "batch_summary.csv"


_CSV_NUMERIC_NEG_RE = re.compile(r"^-\d+(?:\.\d+)?$")


def _sanitize_csv_cell(val: Any) -> Any:
    if isinstance(val, str) and val:
        first = val[0]
        if first in ("=", "+", "@") or (first == "-" and not _CSV_NUMERIC_NEG_RE.match(val)):
            return "'" + val
    return val


def export_summary_csv(
    csv_path: Path | str = DEFAULT_CSV_PATH,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Path:
    """Exports the jobs table atomically to an Excel-ready UTF-8 CSV."""
    with _CSV_EXPORT_LOCK:
        _init_db(db_path)
        out_path = Path(csv_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        jobs = fetch_all_jobs(db_path)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(out_path.parent),
            prefix=f".{out_path.stem}_",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(CSV_HEADERS)
                for j in jobs:
                    row = [
                        j["company"] or "",
                        j["role"] or "",
                        j["job_id"] or "",
                        "" if j["fit_score"] is None else j["fit_score"],
                        j["status"] or "",
                        j["tailored_pdf_path"] or "",
                        j["fit_reason"] or "",
                        j["id"],
                        j["ats_type"] or "unknown",
                        j["canonical_url"] or "",
                        j["updated_at"] or "",
                        j["location"] or "",
                        1 if j["requires_login"] else 0,
                        j["apply_url"] or "",
                        j.get("applied_at") or "",
                        j.get("follow_up_at") or "",
                        j.get("interview_stage") or "",
                        j.get("outcome_notes") or "",
                        j.get("pay_display") or "",
                    ]
                    writer.writerow([_sanitize_csv_cell(cell) for cell in row])

            for attempt in range(6):
                try:
                    os.replace(tmp_path, out_path)
                    break
                except PermissionError:
                    if attempt >= 5:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return out_path


export_csv = export_summary_csv



def get_jobs_for_apply(
    ats_filter: Sequence[str] | str | None = None,
    include_login_required: bool = False,
    job_id: int | None = None,
    limit: int | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Returns jobs with status TAILORED or READY_FOR_REVIEW ordered by fit_score DESC (nulls last), id ASC.
    When job_id is given, filters by exact id and bypasses ats_filter and include_login_required.
    """
    _init_db(db_path)
    clauses = ["status IN ('TAILORED', 'READY_FOR_REVIEW')"]
    params: list[Any] = []

    if job_id is not None:
        clauses.append("id = ?")
        params.append(int(job_id))
    else:
        if ats_filter is not None:
            if isinstance(ats_filter, str):
                ats_list: Optional[list[str]] = (
                    [a.strip().lower() for a in ats_filter.split(",") if a.strip()]
                    if ats_filter.strip()
                    else None
                )
            else:
                ats_list = [str(a).strip().lower() for a in ats_filter if str(a).strip()]
                if not ats_list:
                    return []
            if ats_list:
                placeholders = ", ".join("?" for _ in ats_list)
                clauses.append(f"LOWER(COALESCE(ats_type, 'unknown')) IN ({placeholders})")
                params.extend(ats_list)

        if not include_login_required:
            clauses.append("COALESCE(requires_login, 0) = 0")

    sql = (
        f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} "
        "ORDER BY (fit_score IS NULL) ASC, fit_score DESC, id ASC"
    )
    if limit is not None:
        if int(limit) <= 0:
            return []
        sql += " LIMIT ?"
        params.append(int(limit))

    conn = _get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()



def record_apply_outcome(
    job_db_id: int,
    new_status: str,
    note: Optional[str] = None,
    attempt_error: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
    csv_path: Path | str | None = None,
) -> None:
    """
    Records an apply attempt outcome, logs to job_events, sets applied_at on SUBMITTED,
    and refreshes the summary CSV.
    """
    _validate_status(new_status)
    now = _utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> None:
        existing = conn.execute(
            "SELECT status, applied_at FROM jobs WHERE id = ?",
            (int(job_db_id),),
        ).fetchone()
        if not existing:
            raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

        old_status = existing["status"]
        next_applied_at = now if new_status == "SUBMITTED" else existing["applied_at"]

        conn.execute(
            """
            UPDATE jobs
               SET status = ?,
                   applied_at = ?,
                   last_attempt_at = ?,
                   attempt_error = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (new_status, next_applied_at, now, attempt_error, now, int(job_db_id)),
        )
        event_note = note if note is not None else attempt_error
        conn.execute(
            """
            INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (int(job_db_id), old_status, new_status, event_note, now),
        )
        if new_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
        elif old_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)

    _run_write_transaction(db_path, _tx)

    target_csv = _resolve_summary_csv_path(db_path, csv_path)
    _export_summary_csv(csv_path=target_csv, db_path=db_path)



_JOB_SORT_SQL = {
    "fit_desc": "(j.fit_score IS NULL) ASC, j.fit_score DESC, j.id ASC",
    "fit_asc": "(j.fit_score IS NULL) ASC, j.fit_score ASC, j.id ASC",
    "updated_desc": "j.updated_at DESC, j.id DESC",
    "updated_asc": "j.updated_at ASC, j.id ASC",
    "created_desc": "j.created_at DESC, j.id DESC",
    "company_asc": "(j.company IS NULL OR TRIM(j.company) = '') ASC, LOWER(j.company) ASC, j.id ASC",
    "id_desc": "j.id DESC",
    "id_asc": "j.id ASC",
}



def _parse_filter_values(raw: str | Sequence[str]) -> Optional[list[str]]:
    if isinstance(raw, str):
        vals = [v.strip() for v in raw.split(",") if v.strip()]
        return vals if vals else None
    vals = [str(v).strip() for v in raw if str(v).strip()]
    return vals


def query_jobs(
    status: Optional[str | Sequence[str]] = None,
    ats_type: Optional[str | Sequence[str]] = None,
    min_fit: Optional[int] = None,
    requires_login: Optional[bool | int | str] = None,
    search: Optional[str] = None,
    sort_by: str = "fit_desc",
    limit: int = 100,
    offset: int = 0,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Filters, searches, sorts, and paginates jobs with per-job unanswered_count.
    Returns {"total": int, "items": list[dict]}.
    """
    sort_key = sort_by or "fit_desc"
    if sort_key not in _JOB_SORT_SQL:
        raise ValueError(f"Unsupported sort_by '{sort_by}'. Allowed: {tuple(_JOB_SORT_SQL.keys())}")

    clauses: list[str] = []
    params: list[Any] = []

    if status is not None:
        status_vals = _parse_filter_values(status)
        if status_vals == []:
            return {"total": 0, "items": []}
        if status_vals:
            placeholders = ", ".join("?" for _ in status_vals)
            clauses.append(f"UPPER(j.status) IN ({placeholders})")
            params.extend(v.upper() for v in status_vals)

    if ats_type is not None:
        ats_vals = _parse_filter_values(ats_type)
        if ats_vals == []:
            return {"total": 0, "items": []}
        if ats_vals:
            placeholders = ", ".join("?" for _ in ats_vals)
            clauses.append(f"LOWER(COALESCE(j.ats_type, 'unknown')) IN ({placeholders})")
            params.extend(v.lower() for v in ats_vals)

    if min_fit is not None:
        clauses.append("j.fit_score IS NOT NULL AND j.fit_score >= ?")
        params.append(int(min_fit))

    if requires_login is not None:
        if isinstance(requires_login, str):
            req_int = 1 if requires_login.strip().lower() in ("1", "true", "yes") else 0
        else:
            req_int = 1 if requires_login else 0
        clauses.append("COALESCE(j.requires_login, 0) = ?")
        params.append(req_int)

    if search is not None and str(search).strip():
        term = str(search).strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        clauses.append(
            "("
            "LOWER(COALESCE(j.company, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(j.role, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(j.location, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(j.job_id, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(j.fit_reason, '')) LIKE ? ESCAPE '\\' OR "
            "LOWER(COALESCE(j.user_notes, '')) LIKE ? ESCAPE '\\'"
            ")"
        )
        params.extend([pat, pat, pat, pat, pat, pat])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = _JOB_SORT_SQL[sort_key]

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM jobs j {where_sql}", tuple(params)).fetchone()[0]
        )
        lim = int(limit)
        off = max(0, int(offset))
        if lim <= 0:
            return {"total": total, "items": []}

        rows = conn.execute(
            f"""
            SELECT j.*,
                   (
                       SELECT COUNT(*)
                         FROM application_answers a
                        WHERE a.job_db_id = j.id
                          AND (a.answer_text IS NULL OR TRIM(a.answer_text) = '')
                   ) AS unanswered_count
              FROM jobs j
              {where_sql}
             ORDER BY {order_sql}
             LIMIT ? OFFSET ?
            """,
            (*params, lim, off),
        ).fetchall()

        items: list[dict] = []
        for r in rows:
            item = dict(r)
            item["unanswered_count"] = int(item.get("unanswered_count") or 0)
            items.append(item)
        return {"total": total, "items": items}
    finally:
        conn.close()


def list_jobs(
    *,
    status: Optional[str | Sequence[str]] = None,
    ats_type: Optional[str | Sequence[str]] = None,
    min_fit: Optional[int] = None,
    requires_login: Optional[bool | int | str] = None,
    search: Optional[str] = None,
    sort_by: str = "fit_desc",
    limit: int = 100,
    offset: int = 0,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Returns filtered, sorted job rows as a list of dicts."""
    return query_jobs(
        status=status,
        ats_type=ats_type,
        min_fit=min_fit,
        requires_login=requires_login,
        search=search,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        db_path=db_path,
    )["items"]



_UPGRADEABLE_REJECTED_STATUSES = frozenset(
    {
        "PREFILTER_PASSED",
        "REJECTED_LLM",
        "REJECTED_RULES",
        "FIT_REJECTED",
        "PREFILTER_REJECTED",
    }
)



def _fetch_job_row_on_conn(conn: sqlite3.Connection, job_db_id: int) -> JobRecord:
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_db_id),)).fetchone()
    finally:
        conn.row_factory = prev_factory
    if row is None:
        raise KeyError(f"Job ID {job_db_id} does not exist")
    return dict(row)


def update_deterministic_fit(
    job_db_id: int,
    resume_match_score: int | float,
    deterministic_fit_reason: str,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    conn: Optional[sqlite3.Connection] = None,
) -> JobRecord:
    """
    Persists deterministic `resume_match_score` (1..10 integer) and
    `deterministic_fit_reason` on `jobs` without overwriting LLM `fit_score`,
    `fit_reason`, or `status`.
    """
    score_val = max(1, min(10, int(round(resume_match_score))))
    reason_val = str(deterministic_fit_reason or "").strip()
    now = _utc_now_iso()
    jid = int(job_db_id)

    def _apply(active_conn: sqlite3.Connection) -> dict[str, Any]:
        _fetch_job_row_on_conn(active_conn, jid)
        active_conn.execute(
            """
            UPDATE jobs
               SET resume_match_score = ?,
                   deterministic_fit_reason = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (score_val, reason_val, now, jid),
        )
        return _fetch_job_row_on_conn(active_conn, jid)

    if conn is not None:
        updated = _apply(conn)
        if conn.in_transaction:
            conn.commit()
        return updated

    return _run_write_transaction(db_path, _apply)


def update_job_pay(
    job_db_id: int,
    pay_info: Mapping[str, Any],
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    conn: Optional[sqlite3.Connection] = None,
) -> JobRecord:
    """Persists extracted compensation fields on `jobs` without altering fit or status."""
    pay_display = str(pay_info.get("pay_display") or "").strip() or None
    pay_min = float(pay_info["pay_min"]) if pay_info.get("pay_min") is not None else None
    pay_max = float(pay_info["pay_max"]) if pay_info.get("pay_max") is not None else None
    pay_currency = str(pay_info.get("pay_currency") or "").strip() or None
    pay_period = str(pay_info.get("pay_period") or "").strip() or None
    now = _utc_now_iso()
    jid = int(job_db_id)

    def _apply(active_conn: sqlite3.Connection) -> dict[str, Any]:
        _fetch_job_row_on_conn(active_conn, jid)
        active_conn.execute(
            """
            UPDATE jobs
               SET pay_display = ?,
                   pay_min = ?,
                   pay_max = ?,
                   pay_currency = ?,
                   pay_period = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (pay_display, pay_min, pay_max, pay_currency, pay_period, now, jid),
        )
        return _fetch_job_row_on_conn(active_conn, jid)

    if conn is not None:
        updated = _apply(conn)
        if conn.in_transaction:
            conn.commit()
        return updated

    return _run_write_transaction(db_path, _apply)


def update_llm_fit(
    job_db_id: int,
    fit_score: int,
    fit_reason: str,
    *,
    fit_threshold: int = 7,
    db_path: Path | str = DEFAULT_DB_PATH,
    conn: Optional[sqlite3.Connection] = None,
) -> tuple[JobRecord, bool]:
    """
    Updates LLM `fit_score` and `fit_reason` for a job.
    Promotes status to AI_FILTER_PASSED ONLY if the job was previously rejected
    (`REJECTED_LLM`/`REJECTED_RULES`) or `PREFILTER_PASSED` and `fit_score >= fit_threshold`. Never downgrades.
    Returns `(updated_job_dict, status_upgraded)`.
    """
    clean_score = max(1, min(10, int(fit_score)))
    clean_reason = str(fit_reason or "").strip()
    threshold = int(fit_threshold)
    now = _utc_now_iso()
    jid = int(job_db_id)

    def _apply(active_conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
        existing = _fetch_job_row_on_conn(active_conn, jid)
        old_status = str(existing.get("status") or "")
        upgraded = old_status in _UPGRADEABLE_REJECTED_STATUSES and clean_score >= threshold
        next_status = "AI_FILTER_PASSED" if upgraded else old_status

        active_conn.execute(
            """
            UPDATE jobs
               SET fit_score = ?,
                   fit_reason = ?,
                   status = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (clean_score, clean_reason, next_status, now, jid),
        )
        if upgraded:
            active_conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    jid,
                    old_status,
                    next_status,
                    f"LLM fit recalculated (score={clean_score} >= {threshold}); promoted to {next_status}",
                    now,
                ),
            )
        return _fetch_job_row_on_conn(active_conn, jid), upgraded

    if conn is not None:
        result = _apply(conn)
        if conn.in_transaction:
            conn.commit()
        return result

    return _run_write_transaction(db_path, _apply)


def update_job_notes(
    job_db_id: int,
    *,
    user_notes: Optional[str] = None,
    follow_up_date: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> JobRecord:
    """Updates personal `user_notes` and/or `follow_up_date` (YYYY-MM-DD or empty) on `jobs`."""
    parsed_date: Optional[str] = None
    update_date = follow_up_date is not None
    if update_date:
        if not isinstance(follow_up_date, str):
            raise ValueError("follow_up_date must be a YYYY-MM-DD string or empty.")
        cleaned_date = follow_up_date.strip()
        parsed_date = _validate_yyyy_mm_dd(cleaned_date) if cleaned_date else None

    update_notes = user_notes is not None
    parsed_notes: Optional[str] = None
    if update_notes:
        if not isinstance(user_notes, str):
            raise ValueError("user_notes must be a string.")
        cleaned_notes = user_notes.strip()
        parsed_notes = cleaned_notes if cleaned_notes else None

    now = _utc_now_iso()
    jid = int(job_db_id)

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        existing = _fetch_job_row_on_conn(conn, jid)
        next_notes = parsed_notes if update_notes else existing.get("user_notes")
        next_date = parsed_date if update_date else existing.get("follow_up_date")
        conn.execute(
            """
            UPDATE jobs
               SET user_notes = ?,
                   follow_up_date = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (next_notes, next_date, now, jid),
        )
        return _fetch_job_row_on_conn(conn, jid)

    return _run_write_transaction(db_path, _tx)


def bulk_update_job_status(
    job_ids: Sequence[int],
    new_status: str,
    *,
    note: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Bulk updates status for the given job IDs and logs job_events rows. Returns affected count."""
    _validate_status(new_status)
    clean_ids = list(dict.fromkeys(int(jid) for jid in job_ids))
    if not clean_ids:
        return 0
    now = _utc_now_iso()
    placeholders = ", ".join("?" for _ in clean_ids)

    def _tx(conn: sqlite3.Connection) -> int:
        rows = conn.execute(
            f"SELECT id, status FROM jobs WHERE id IN ({placeholders})",
            tuple(clean_ids),
        ).fetchall()
        if not rows:
            return 0
        conn.execute(
            f"UPDATE jobs SET status = ?, updated_at = ? WHERE id IN ({placeholders})",
            (new_status, now, *clean_ids),
        )
        for row in rows:
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(row["id"]), row["status"], new_status, note, now),
            )
        if new_status == "FAILED":
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
        elif any(str(row["status"]).upper() == "FAILED" for row in rows):
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)
        return len(rows)

    return _run_write_transaction(db_path, _tx)


def bulk_delete_jobs(
    job_ids: Sequence[int],
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Bulk deletes jobs by ID (cascading to events/answers). Returns deleted count."""
    clean_ids = list(dict.fromkeys(int(jid) for jid in job_ids))
    if not clean_ids:
        return 0
    placeholders = ", ".join("?" for _ in clean_ids)
    now = _utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> int:
        had_failed = (
            conn.execute(
                f"SELECT 1 FROM jobs WHERE id IN ({placeholders}) AND UPPER(status) = 'FAILED' LIMIT 1",
                tuple(clean_ids),
            ).fetchone()
            is not None
        )
        cur = conn.execute(
            f"DELETE FROM jobs WHERE id IN ({placeholders})",
            tuple(clean_ids),
        )
        deleted = int(cur.rowcount)
        if deleted > 0 and had_failed:
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)
        return deleted

    return _run_write_transaction(db_path, _tx)


def get_job_detail(
    job_db_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[JobRecord]:
    """Returns full job dict with 'events' and 'answers', or None if job does not exist."""
    job = get_job(int(job_db_id), db_path=db_path)
    if job is None:
        return None
    job["events"] = fetch_job_events(int(job_db_id), db_path=db_path)
    job["answers"] = list_answers_for_job(int(job_db_id), db_path=db_path)
    return job



def _normalize_override_company(company: str) -> tuple[str, str]:
    if not isinstance(company, str) or not company.strip():
        raise ValueError("company must be a non-empty string.")
    display = company.strip()
    norm = _normalize_company_name(display) or display.lower()
    return norm, display


def _validate_override_rule(rule: str) -> str:
    if not isinstance(rule, str):
        raise ValueError(f"Invalid override rule '{rule}'. Allowed: {ALLOWED_OVERRIDE_RULES}")
    cleaned = rule.strip().lower()
    if cleaned not in ALLOWED_OVERRIDE_RULES:
        raise ValueError(f"Invalid override rule '{rule}'. Allowed: {ALLOWED_OVERRIDE_RULES}")
    return cleaned


def _validate_yyyy_mm_dd(value: str) -> str:
    cleaned = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        raise ValueError(f"Invalid follow_up_at '{value}'. Expected YYYY-MM-DD.")
    datetime.strptime(cleaned, "%Y-%m-%d")
    return cleaned



def update_job_lifecycle(
    job_db_id: int,
    status: Optional[str] = None,
    follow_up_at: Optional[str] = None,
    interview_stage: Optional[str] = None,
    outcome_notes: Optional[str] = None,
    note: Optional[str] = None,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    csv_path: Path | str | None = None,
) -> dict:
    """
    Updates post-application lifecycle status/fields, logs a job_events row,
    refreshes batch_summary.csv, and returns get_job_detail().
    """
    if status is not None:
        _validate_status(status)

    parsed_follow_up: Optional[str] = None
    update_follow_up = follow_up_at is not None
    if update_follow_up:
        if not isinstance(follow_up_at, str):
            raise ValueError("follow_up_at must be a YYYY-MM-DD string or empty.")
        cleaned_fu = follow_up_at.strip()
        parsed_follow_up = _validate_yyyy_mm_dd(cleaned_fu) if cleaned_fu else None

    _init_db(db_path)
    now = _utc_now_iso()

    conn = _get_connection(db_path)
    try:
        with conn:
            existing = conn.execute(
                """
                SELECT status, applied_at, follow_up_at, interview_stage, outcome_notes
                  FROM jobs
                 WHERE id = ?
                """,
                (int(job_db_id),),
            ).fetchone()
            if not existing:
                raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

            old_status = existing["status"]
            next_status = status if status is not None else old_status
            next_applied_at = existing["applied_at"]
            if next_status == "SUBMITTED" and not (next_applied_at and str(next_applied_at).strip()):
                next_applied_at = now

            next_follow_up = parsed_follow_up if update_follow_up else existing["follow_up_at"]

            if interview_stage is None:
                next_stage = existing["interview_stage"]
            else:
                cleaned_stage = str(interview_stage).strip()
                next_stage = cleaned_stage if cleaned_stage else None

            if outcome_notes is None:
                next_notes = existing["outcome_notes"]
            else:
                cleaned_notes = str(outcome_notes).strip()
                next_notes = cleaned_notes if cleaned_notes else None

            conn.execute(
                """
                UPDATE jobs
                   SET status = ?,
                       applied_at = ?,
                       follow_up_at = ?,
                       interview_stage = ?,
                       outcome_notes = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    next_status,
                    next_applied_at,
                    next_follow_up,
                    next_stage,
                    next_notes,
                    now,
                    int(job_db_id),
                ),
            )
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(job_db_id), old_status, next_status, note, now),
            )
            if status is not None and status == "FAILED":
                _sync_failed_jobs_notification(conn, now_iso=now, reactivate=True)
            elif old_status == "FAILED" and next_status != "FAILED":
                _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)
    finally:
        conn.close()

    target_csv = _resolve_summary_csv_path(db_path, csv_path)
    _export_summary_csv(csv_path=target_csv, db_path=db_path)
    detail = get_job_detail(int(job_db_id), db_path=db_path)
    assert detail is not None
    return detail


def _resolve_jailed_tailored_path(
    raw_path: Optional[str],
    project_root: Path,
    tailored_dir_resolved: Path,
) -> Optional[Path]:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return None
    p = Path(cleaned)
    resolved = (project_root / p).resolve() if not p.is_absolute() else p.resolve()
    if not resolved.is_relative_to(tailored_dir_resolved) or resolved == tailored_dir_resolved:
        return None
    return resolved


def reset_unsubmitted_jobs_for_reprocessing(
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    queue_dir: Optional[Path | str] = None,
    tailored_dir: Optional[Path | str] = None,
    project_root: Path | str = PROJECT_ROOT,
    csv_path: Optional[Path | str] = None,
    note: str = "Resume bank updated; reset for reprocessing",
) -> dict[str, int]:
    """
    Resets unsubmitted/in-flight jobs back to DISCOVERED so they get reprocessed
    against an updated Resume Bank, leaving all protected lifecycle jobs untouched.
    """
    resolved_root = Path(project_root).resolve()
    resolved_tailored_dir = (
        Path(tailored_dir).resolve()
        if tailored_dir is not None
        else (resolved_root / "tailored_resumes").resolve()
    )
    resolved_queue_dir = (
        Path(queue_dir).resolve()
        if queue_dir is not None
        else (resolved_root / "queue").resolve()
    )
    now = _utc_now_iso()

    reset_placeholders = ", ".join("?" for _ in RESETTABLE_JOB_STATUSES)
    protected_placeholders = ", ".join("?" for _ in PROTECTED_JOB_STATUSES)

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        reset_rows = conn.execute(
            f"""
            SELECT id, status, tailored_pdf_path, tailored_tex_path
              FROM jobs
             WHERE status IN ({reset_placeholders})
             ORDER BY id ASC
            """,
            RESETTABLE_JOB_STATUSES,
        ).fetchall()

        preserved_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ({protected_placeholders})",
            PROTECTED_JOB_STATUSES,
        ).fetchone()
        preserved_count = int(preserved_row["cnt"]) if preserved_row is not None else 0

        keep_rows = conn.execute(
            f"""
            SELECT tailored_pdf_path, tailored_tex_path
              FROM jobs
             WHERE status NOT IN ({reset_placeholders})
            """,
            RESETTABLE_JOB_STATUSES,
        ).fetchall()

        reset_ids: list[int] = []
        candidate_files: list[str] = []
        for row in reset_rows:
            jid = int(row["id"])
            old_status = row["status"]
            reset_ids.append(jid)
            if row["tailored_pdf_path"]:
                candidate_files.append(str(row["tailored_pdf_path"]))
            if row["tailored_tex_path"]:
                candidate_files.append(str(row["tailored_tex_path"]))

            conn.execute(
                """
                UPDATE jobs
                   SET status = 'DISCOVERED',
                       fit_score = NULL,
                       fit_reason = NULL,
                       tailored_pdf_path = NULL,
                       tailored_tex_path = NULL,
                       attempt_error = NULL,
                       updated_at = ?
                 WHERE id = ?
                """,
                (now, jid),
            )
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, 'DISCOVERED', ?, ?)
                """,
                (jid, old_status, note, now),
            )

        if any(str(r["status"]).upper() == "FAILED" for r in reset_rows):
            _sync_failed_jobs_notification(conn, now_iso=now, reactivate=False)

        keep_files: list[str] = []
        for row in keep_rows:
            if row["tailored_pdf_path"]:
                keep_files.append(str(row["tailored_pdf_path"]))
            if row["tailored_tex_path"]:
                keep_files.append(str(row["tailored_tex_path"]))

        prefilter_rows = conn.execute(
            "SELECT id FROM jobs WHERE status = 'PREFILTER_PASSED'"
        ).fetchall()
        prefilter_ids = {int(r["id"]) for r in prefilter_rows}

        return {
            "reset_ids": reset_ids,
            "preserved_count": preserved_count,
            "candidate_files": candidate_files,
            "keep_files": keep_files,
            "prefilter_ids": prefilter_ids,
        }

    tx_res = _run_write_transaction(db_path, _tx)

    keep_resolved: set[Path] = set()
    for raw in tx_res["keep_files"]:
        resolved = _resolve_jailed_tailored_path(raw, resolved_root, resolved_tailored_dir)
        if resolved is not None:
            keep_resolved.add(resolved)

    deleted_files = 0
    seen_candidates: set[Path] = set()
    for raw in tx_res["candidate_files"]:
        resolved = _resolve_jailed_tailored_path(raw, resolved_root, resolved_tailored_dir)
        if resolved is None or resolved in seen_candidates or resolved in keep_resolved:
            continue
        seen_candidates.add(resolved)
        if resolved.is_file():
            try:
                resolved.unlink()
                deleted_files += 1
            except OSError:
                pass

    reset_id_set = set(tx_res["reset_ids"])
    prefilter_ids = tx_res["prefilter_ids"]
    if resolved_queue_dir.is_dir():
        for jid in reset_id_set:
            q_file = (resolved_queue_dir / f"job_{jid}.txt").resolve()
            if q_file.is_relative_to(resolved_queue_dir) and q_file.is_file():
                try:
                    q_file.unlink()
                except OSError:
                    pass
        for q_file in sorted(resolved_queue_dir.glob("job_*.txt")):
            resolved_q = q_file.resolve()
            if not resolved_q.is_relative_to(resolved_queue_dir):
                continue
            m = re.match(r"^job_(\d+)\.txt$", q_file.name, re.IGNORECASE)
            if not m:
                continue
            qid = int(m.group(1))
            if qid in reset_id_set or qid not in prefilter_ids:
                try:
                    resolved_q.unlink()
                except OSError:
                    pass

    target_csv = _resolve_summary_csv_path(db_path, csv_path)
    _export_summary_csv(csv_path=target_csv, db_path=db_path)

    return {
        "reset_count": len(tx_res["reset_ids"]),
        "preserved_count": tx_res["preserved_count"],
        "deleted_files": deleted_files,
    }



def prune_rejected_raw_text(
    db_path: Path | str = DEFAULT_DB_PATH,
    *,
    dry_run: bool = False,
) -> int:
    """
    Clears raw_text (sets to '') for rejected jobs (REJECTED_RULES, REJECTED_LLM)
    that still have non-empty raw_text. When dry_run=True, returns the count of
    matching rows without modifying the database.
    """
    if dry_run and not Path(db_path).exists():
        return 0

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        if dry_run:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                  FROM jobs
                 WHERE status IN ('REJECTED_RULES', 'REJECTED_LLM')
                   AND raw_text != ''
                """
            ).fetchone()
            return int(row["cnt"] or 0) if row is not None else 0

        now_iso = _utc_now_iso()
        with conn:
            cur = conn.execute(
                """
                UPDATE jobs
                   SET raw_text = '',
                       updated_at = ?
                 WHERE status IN ('REJECTED_RULES', 'REJECTED_LLM')
                   AND raw_text != ''
                """,
                (now_iso,),
            )
            return int(cur.rowcount)
    finally:
        conn.close()


def upsert_company_override(
    company: str,
    rule: str,
    reason: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Inserts or updates a SQLite company_overrides rule ('blocked' or 'preferred')."""
    norm, display = _normalize_override_company(company)
    valid_rule = _validate_override_rule(rule)
    clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None

    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO company_overrides (
                    company_normalized, company_display, rule, reason, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(company_normalized) DO UPDATE SET
                    company_display = excluded.company_display,
                    rule = excluded.rule,
                    reason = excluded.reason,
                    created_at = excluded.created_at
                """,
                (norm, display, valid_rule, clean_reason, now),
            )
            row = conn.execute(
                "SELECT * FROM company_overrides WHERE company_normalized = ?",
                (norm,),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def delete_company_override(
    company: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Deletes a company override by normalized name. Returns True if a row was deleted."""
    if not isinstance(company, str) or not company.strip():
        return False
    norm, _ = _normalize_override_company(company)
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "DELETE FROM company_overrides WHERE company_normalized = ?",
                (norm,),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def list_company_overrides(
    rule: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Lists SQLite company overrides, optionally filtered by rule ('blocked'|'preferred')."""
    valid_rule = _validate_override_rule(rule) if rule is not None else None
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        if valid_rule is not None:
            rows = conn.execute(
                "SELECT * FROM company_overrides WHERE rule = ? ORDER BY LOWER(company_display) ASC",
                (valid_rule,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM company_overrides ORDER BY LOWER(company_display) ASC"
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


