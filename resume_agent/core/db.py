import argparse
import csv
import difflib
import hashlib
import os
import random
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Tuple, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_T = TypeVar("_T")
_WRITE_LOCK = threading.RLock()
_CSV_EXPORT_LOCK = threading.RLock()

from resume_agent import PROJECT_ROOT
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"
DEFAULT_CSV_PATH = PROJECT_ROOT / "tailored_resumes" / "batch_summary.csv"

ALLOWED_STATUSES = (
    "DISCOVERED",
    "REJECTED_RULES",
    "PREFILTER_PASSED",
    "AI_FILTER_PASSED",
    "REJECTED_LLM",
    "TAILORED",
    "READY_FOR_REVIEW",
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
    "OFFER",
    "REJECTED",
    "GHOSTED",
    "FAILED",
    "CLOSED_OR_SKIPPED",
)

RESETTABLE_JOB_STATUSES = (
    "PREFILTER_PASSED",
    "AI_FILTER_PASSED",
    "REJECTED_RULES",
    "REJECTED_LLM",
    "TAILORED",
    "READY_FOR_REVIEW",
    "FAILED",
)

PROTECTED_JOB_STATUSES = (
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
    "OFFER",
    "REJECTED",
    "GHOSTED",
    "CLOSED_OR_SKIPPED",
)

ALLOWED_OVERRIDE_RULES = (
    "blocked",
    "preferred",
)

ALLOWED_PIPELINE_TRIGGERS = (
    "manual",
    "scheduled",
    "dashboard",
)

ALLOWED_PIPELINE_RUN_STATUSES = (
    "running",
    "completed",
    "partial",
    "failed",
)

FUNNEL_STAGES = (
    "DISCOVERED",
    "PREFILTER_PASSED",
    "AI_FILTER_PASSED",
    "TAILORED",
    "SUBMITTED",
    "SCREENING",
    "INTERVIEWING",
    "OFFER",
)

ALLOWED_ATS_TYPES = (
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "rippling",
    "workday",
    "pinpoint",
    "breezy",
    "personio",
    "teamtailor",
    "icims",
    "taleo",
    "linkedin_easy_apply",
    "linkedin_external",
    "linkedin",
    "custom",
    "unknown",
)

ALLOWED_WORKPLACE_TYPES = (
    "remote",
    "hybrid",
    "onsite",
    "unknown",
)

ALLOWED_ANSWER_SOURCES = (
    "vault",
    "llm_draft",
    "human",
)

ALLOWED_POOL_TAGS = (
    "Human",
    "Auto",
)

_SENTINEL_ANSWERS = {"FILL_ME", "PAUSE_FOR_HUMAN"}

_PIPELINE_METADATA_TABLES = (
    "discovery_runs",
    "pipeline_runs",
    "failed_board_candidates",
    "job_events",
    "ats_boards",
    "company_overrides",
)

ALLOWED_BOARD_ATS_TYPES = (
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "rippling",
    "workday",
    "pinpoint",
    "breezy",
    "personio",
    "teamtailor",
)

ALLOWED_BOARD_REGIONS = (
    "global",
    "eu",
)

ALLOWED_BOARD_SOURCES = (
    "manual",
    "jobspy_harvest",
    "search_harvest",
)

STRIP_QUERY_PARAMS = {
    "gh_src",
    "ref",
    "source",
    "fbclid",
    "gclid",
    "lever-origin",
    "lever-source",
    "mc_cid",
    "mc_eid",
    "igshid",
    "trk",
    "trkinfo",
    "refid",
    "trackingid",
    "xkcb",
    "camk",
    "from",
    "tk",
    "mtk",
}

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

_NEW_JOBS_COLUMNS = (
    ("apply_url", "TEXT"),
    ("location", "TEXT"),
    ("workplace_type", "TEXT"),
    ("posted_at", "TEXT"),
    ("requires_login", "INTEGER DEFAULT 0"),
    ("last_seen_at", "TEXT"),
    ("applied_at", "TEXT"),
    ("last_attempt_at", "TEXT"),
    ("attempt_error", "TEXT"),
    ("follow_up_at", "TEXT"),
    ("interview_stage", "TEXT"),
    ("outcome_notes", "TEXT"),
    ("resume_match_score", "REAL"),
    ("deterministic_fit_reason", "TEXT"),
    ("user_notes", "TEXT"),
    ("follow_up_date", "TEXT"),
    ("pay_display", "TEXT"),
    ("pay_min", "REAL"),
    ("pay_max", "REAL"),
    ("pay_currency", "TEXT"),
    ("pay_period", "TEXT"),
)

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


def utc_now_iso() -> str:
    """Returns current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _fallback_normalize_url(url: str) -> str:
    """Built-in URL normalization used when ats_classifier is unavailable."""
    raw = (url or "").strip()
    if not raw:
        return ""

    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    filtered_query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        k_low = k.lower()
        if k_low.startswith("utm_") or k_low in STRIP_QUERY_PARAMS:
            continue
        filtered_query.append((k, v))
    filtered_query.sort(key=lambda kv: (kv[0], kv[1]))
    query_str = urlencode(filtered_query, doseq=True)

    path = re.sub(r"/{2,}", "/", parts.path or "")
    if path.endswith("/"):
        path = path.rstrip("/")

    return urlunsplit((scheme, netloc, path, query_str, ""))


def normalize_url(url: str) -> str:
    """Normalizes a URL for deduplication (delegates to ats_classifier when available)."""
    try:
        from resume_agent.discovery.ats_classifier import normalize_url as _norm
    except ImportError:
        return _fallback_normalize_url(url)
    return _norm(url)


def compute_text_dedupe_key(raw_text: str) -> str:
    """Computes a deterministic hash key from whitespace-collapsed, lowercased job text."""
    collapsed = re.sub(r"\s+", " ", (raw_text or "")).strip().lower()
    digest = hashlib.sha256(collapsed.encode("utf-8")).hexdigest()
    return f"text_sha256:{digest}"


def compute_dedupe_key(raw_text: str, canonical_url: Optional[str] = None) -> str:
    """Uses normalized canonical_url when available, otherwise hashes normalized raw_text."""
    if canonical_url and canonical_url.strip():
        return normalize_url(canonical_url)
    return compute_text_dedupe_key(raw_text)


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Opens a SQLite connection with required WAL, FK, and busy_timeout pragmas."""
    resolved = Path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _run_write_transaction(
    db_path: Path | str,
    fn: Callable[[sqlite3.Connection], _T],
    *,
    max_retries: int = 6,
) -> _T:
    """
    Runs a serialized BEGIN IMMEDIATE SQLite write transaction with bounded retry
    on SQLITE_BUSY / locked errors across threads and processes.
    """
    with _WRITE_LOCK:
        init_db(db_path)
        for attempt in range(max_retries):
            conn = get_connection(db_path)
            conn.isolation_level = None
            try:
                conn.execute("BEGIN IMMEDIATE;")
                result = fn(conn)
                conn.execute("COMMIT;")
                return result
            except sqlite3.OperationalError as exc:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                msg = str(exc).lower()
                is_lock = "locked" in msg or "busy" in msg
                if is_lock and attempt < max_retries - 1:
                    time.sleep(0.05 * (2**attempt) + random.uniform(0.0, 0.05))
                    continue
                raise
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
        raise sqlite3.OperationalError("SQLite write transaction exhausted retries.")


def _ats_boards_table_ddl(table_name: str = "ats_boards") -> str:
    board_ats_sql = ", ".join(f"'{a}'" for a in ALLOWED_BOARD_ATS_TYPES)
    board_region_sql = ", ".join(f"'{r}'" for r in ALLOWED_BOARD_REGIONS)
    board_source_sql = ", ".join(f"'{s}'" for s in ALLOWED_BOARD_SOURCES)
    return f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY,
            ats_type TEXT NOT NULL CHECK (ats_type IN ({board_ats_sql})),
            slug TEXT NOT NULL,
            region TEXT NOT NULL DEFAULT 'global' CHECK (region IN ({board_region_sql})),
            company TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ({board_source_sql})),
            enabled INTEGER NOT NULL DEFAULT 1,
            user_disabled INTEGER NOT NULL DEFAULT 0,
            pinned INTEGER NOT NULL DEFAULT 0,
            consecutive_errors INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            last_polled_at TEXT,
            last_match_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(ats_type, slug, region)
        )
    """


def _migrate_ats_boards_check_constraint(conn: sqlite3.Connection) -> None:
    """Rebuilds ats_boards table with widened CHECK constraint while preserving all rows and columns."""
    existing_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(ats_boards)").fetchall()
    }
    target_cols = [
        "id",
        "ats_type",
        "slug",
        "region",
        "company",
        "source",
        "enabled",
        "user_disabled",
        "pinned",
        "consecutive_errors",
        "last_error",
        "last_polled_at",
        "last_match_at",
        "created_at",
        "updated_at",
    ]
    select_exprs = []
    for col in target_cols:
        if col in existing_cols:
            if col in ("enabled", "pinned"):
                select_exprs.append(f"COALESCE({col}, {1 if col == 'enabled' else 0})")
            elif col in ("user_disabled", "consecutive_errors"):
                select_exprs.append(f"COALESCE({col}, 0)")
            elif col == "region":
                select_exprs.append("COALESCE(region, 'global')")
            else:
                select_exprs.append(col)
        elif col in ("user_disabled", "pinned", "consecutive_errors"):
            select_exprs.append("0")
        elif col == "enabled":
            select_exprs.append("1")
        elif col == "region":
            select_exprs.append("'global'")
        else:
            select_exprs.append("NULL")

    cols_sql = ", ".join(target_cols)
    select_sql = ", ".join(select_exprs)

    conn.commit()
    try:
        conn.execute("BEGIN;")
        conn.execute("DROP TABLE IF EXISTS ats_boards__migrated;")
        conn.execute(_ats_boards_table_ddl("ats_boards__migrated"))
        conn.execute(
            f"INSERT INTO ats_boards__migrated ({cols_sql}) SELECT {select_sql} FROM ats_boards;"
        )
        conn.execute("DROP TABLE ats_boards;")
        conn.execute("ALTER TABLE ats_boards__migrated RENAME TO ats_boards;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ats_boards_enabled ON ats_boards(enabled);")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _jobs_table_ddl(table_name: str = "jobs") -> str:
    status_list_sql = ", ".join(f"'{s}'" for s in ALLOWED_STATUSES)
    ats_list_sql = ", ".join(f"'{a}'" for a in ALLOWED_ATS_TYPES)
    return f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY,
            dedupe_key TEXT UNIQUE NOT NULL,
            canonical_url TEXT,
            company TEXT,
            role TEXT,
            job_id TEXT,
            ats_type TEXT DEFAULT 'unknown' CHECK (ats_type IN ({ats_list_sql})),
            source TEXT,
            raw_text TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ({status_list_sql})),
            fit_score INTEGER,
            fit_reason TEXT,
            resume_match_score REAL,
            deterministic_fit_reason TEXT,
            tailored_tex_path TEXT,
            tailored_pdf_path TEXT,
            apply_url TEXT,
            location TEXT,
            workplace_type TEXT,
            posted_at TEXT,
            requires_login INTEGER DEFAULT 0,
            last_seen_at TEXT,
            applied_at TEXT,
            last_attempt_at TEXT,
            attempt_error TEXT,
            follow_up_at TEXT,
            interview_stage TEXT,
            outcome_notes TEXT,
            user_notes TEXT,
            follow_up_date TEXT,
            pay_display TEXT,
            pay_min REAL,
            pay_max REAL,
            pay_currency TEXT,
            pay_period TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """


def _job_events_table_ddl(table_name: str = "job_events") -> str:
    status_list_sql = ", ".join(f"'{s}'" for s in ALLOWED_STATUSES)
    return f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY,
            job_db_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            old_status TEXT,
            new_status TEXT NOT NULL CHECK (new_status IN ({status_list_sql})),
            note TEXT,
            created_at TEXT NOT NULL
        )
    """


def _application_answers_table_ddl(table_name: str = "application_answers") -> str:
    ans_src_sql = ", ".join(f"'{s}'" for s in ALLOWED_ANSWER_SOURCES)
    return f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY,
            job_db_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
            question_text TEXT NOT NULL,
            answer_text TEXT,
            source TEXT CHECK (source IS NULL OR source IN ({ans_src_sql})),
            updated_at TEXT
        )
    """


def _migrate_jobs_check_constraint(conn: sqlite3.Connection) -> None:
    """Rebuilds jobs table with widened CHECK constraint while preserving rows and FK children."""
    existing_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
    }
    target_cols = [
        "id",
        "dedupe_key",
        "canonical_url",
        "company",
        "role",
        "job_id",
        "ats_type",
        "source",
        "raw_text",
        "status",
        "fit_score",
        "fit_reason",
        "resume_match_score",
        "deterministic_fit_reason",
        "tailored_tex_path",
        "tailored_pdf_path",
        "apply_url",
        "location",
        "workplace_type",
        "posted_at",
        "requires_login",
        "last_seen_at",
        "applied_at",
        "last_attempt_at",
        "attempt_error",
        "follow_up_at",
        "interview_stage",
        "outcome_notes",
        "user_notes",
        "follow_up_date",
        "pay_display",
        "pay_min",
        "pay_max",
        "pay_currency",
        "pay_period",
        "created_at",
        "updated_at",
    ]
    select_exprs = []
    for col in target_cols:
        if col == "requires_login":
            if col in existing_cols:
                select_exprs.append("COALESCE(requires_login, 0)")
            else:
                select_exprs.append("0")
        elif col in existing_cols:
            select_exprs.append(col)
        else:
            select_exprs.append("NULL")

    cols_sql = ", ".join(target_cols)
    select_sql = ", ".join(select_exprs)

    # PRAGMA foreign_keys must be toggled outside an active transaction so DROP TABLE
    # does not trigger ON DELETE CASCADE on job_events or application_answers.
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN;")
        conn.execute("DROP TABLE IF EXISTS jobs__migrated;")
        conn.execute(_jobs_table_ddl("jobs__migrated"))
        conn.execute(
            f"INSERT INTO jobs__migrated ({cols_sql}) SELECT {select_sql} FROM jobs;"
        )
        conn.execute("DROP TABLE jobs;")
        conn.execute("ALTER TABLE jobs__migrated RENAME TO jobs;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company_role ON jobs(company, role);")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_job_events_check_constraint(conn: sqlite3.Connection) -> None:
    """Rebuilds job_events table with widened CHECK constraint while preserving rows."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN;")
        conn.execute("DROP TABLE IF EXISTS job_events__migrated;")
        conn.execute(_job_events_table_ddl("job_events__migrated"))
        conn.execute(
            """
            INSERT INTO job_events__migrated (id, job_db_id, old_status, new_status, note, created_at)
            SELECT id, job_db_id, old_status, new_status, note, created_at FROM job_events;
            """
        )
        conn.execute("DROP TABLE job_events;")
        conn.execute("ALTER TABLE job_events__migrated RENAME TO job_events;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_job_events_job_id ON job_events(job_db_id);")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_application_answers_nullable(conn: sqlite3.Connection) -> None:
    """Rebuilds application_answers with nullable job_db_id while preserving all rows and indexes."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN;")
        conn.execute("DROP TABLE IF EXISTS application_answers__migrated;")
        conn.execute(_application_answers_table_ddl("application_answers__migrated"))
        conn.execute(
            """
            INSERT INTO application_answers__migrated (id, job_db_id, question_text, answer_text, source, updated_at)
            SELECT id, job_db_id, question_text, answer_text, source, updated_at FROM application_answers;
            """
        )
        conn.execute("DROP TABLE application_answers;")
        conn.execute("ALTER TABLE application_answers__migrated RENAME TO application_answers;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_app_answers_job_id ON application_answers(job_db_id);")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")


def _migrate_application_answers_to_pool(conn: sqlite3.Connection) -> int:
    """
    Idempotently migrates non-empty, non-sentinel legacy `application_answers` rows
    into `answer_pool`, deduplicated by `normalize_question_text(question_text)`.
    Prefers source IN ('human', 'vault') -> tag='Human' over source='llm_draft' -> tag='Auto',
    with newest updated_at winning ties.
    """
    has_legacy = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_answers'"
    ).fetchone()
    if has_legacy is None:
        return 0

    existing_norms = {
        str(r["question_normalized"])
        for r in conn.execute("SELECT question_normalized FROM answer_pool").fetchall()
    }
    rows = conn.execute(
        """
        SELECT id, question_text, answer_text, source, updated_at
          FROM application_answers
         WHERE answer_text IS NOT NULL
           AND TRIM(answer_text) != ''
         ORDER BY CASE
                    WHEN source IN ('human', 'vault') THEN 0
                    WHEN source = 'llm_draft' THEN 1
                    ELSE 2
                  END ASC,
                  COALESCE(updated_at, '') DESC,
                  id DESC
        """
    ).fetchall()

    now = utc_now_iso()
    migrated = 0
    for r in rows:
        clean_q = str(r["question_text"] or "").strip()
        norm_q = normalize_question_text(clean_q)
        if not norm_q or norm_q in existing_norms:
            continue
        clean_ans = str(r["answer_text"] or "").strip()
        if not clean_ans or clean_ans in _SENTINEL_ANSWERS:
            continue

        src = str(r["source"] or "").strip().lower()
        tag = "Auto" if src == "llm_draft" else "Human"
        raw_ts = str(r["updated_at"] or "").strip()
        ts = raw_ts if raw_ts else now

        conn.execute(
            """
            INSERT INTO answer_pool (
                question_text, question_normalized, answer_text, tag, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clean_q, norm_q, clean_ans, tag, ts, ts),
        )
        existing_norms.add(norm_q)
        migrated += 1
    return migrated


_INITIALIZED_DB_CACHE: set[tuple[str, int, bool]] = set()


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    """Creates tables and indexes if they do not exist, and runs idempotent migrations."""
    db_str = str(db_path)
    is_memory = db_str == ":memory:" or db_str.startswith("file::memory:")
    resolved_path: Optional[Path] = None
    with _WRITE_LOCK:
        if not is_memory:
            resolved_path = Path(db_path).resolve()
            if resolved_path.exists():
                try:
                    st = resolved_path.stat()
                    if (str(resolved_path), st.st_ctime_ns, st.st_size > 0) in _INITIALIZED_DB_CACHE:
                        return
                except OSError:
                    pass

        status_list_sql = ", ".join(f"'{s}'" for s in ALLOWED_STATUSES)
        ans_src_sql = ", ".join(f"'{s}'" for s in ALLOWED_ANSWER_SOURCES)
        override_rule_sql = ", ".join(f"'{r}'" for r in ALLOWED_OVERRIDE_RULES)
        trigger_sql = ", ".join(f"'{t}'" for t in ALLOWED_PIPELINE_TRIGGERS)
        run_status_sql = ", ".join(f"'{s}'" for s in ALLOWED_PIPELINE_RUN_STATUSES)

        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'"
            ).fetchone()
            if row is None:
                with conn:
                    conn.execute(_jobs_table_ddl("jobs"))
            else:
                table_sql = row["sql"] or ""
                if (
                    "'smartrecruiters'" not in table_sql
                    or "'workable'" not in table_sql
                    or "'recruitee'" not in table_sql
                    or "'rippling'" not in table_sql
                    or "'pinpoint'" not in table_sql
                    or "'breezy'" not in table_sql
                    or "'personio'" not in table_sql
                    or "'teamtailor'" not in table_sql
                    or "'linkedin_easy_apply'" not in table_sql
                    or "'CLOSED_OR_SKIPPED'" not in table_sql
                    or "'GHOSTED'" not in table_sql
                    or "'AI_FILTER_PASSED'" not in table_sql
                ):
                    _migrate_jobs_check_constraint(conn)

                existing_cols = {
                    r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
                }
                with conn:
                    for col_name, col_def in _NEW_JOBS_COLUMNS:
                        if col_name not in existing_cols:
                            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def};")

            je_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='job_events'"
            ).fetchone()
            if je_row is not None:
                je_sql = je_row["sql"] or ""
                if (
                    "'CLOSED_OR_SKIPPED'" not in je_sql
                    or "'GHOSTED'" not in je_sql
                    or "'AI_FILTER_PASSED'" not in je_sql
                ):
                    _migrate_job_events_check_constraint(conn)

            aa_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='application_answers'"
            ).fetchone()
            if aa_row is not None:
                aa_cols = conn.execute("PRAGMA table_info(application_answers)").fetchall()
                if any(r["name"] == "job_db_id" and int(r["notnull"]) == 1 for r in aa_cols):
                    _migrate_application_answers_nullable(conn)

            ap_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='answer_pool'"
            ).fetchone()
            pool_tag_sql = ", ".join(f"'{t}'" for t in ALLOWED_POOL_TAGS)

            with conn:
                conn.executescript(
                    f"""
                    CREATE TABLE IF NOT EXISTS application_answers (
                        id INTEGER PRIMARY KEY,
                        job_db_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
                        question_text TEXT NOT NULL,
                        answer_text TEXT,
                        source TEXT CHECK (source IS NULL OR source IN ({ans_src_sql})),
                        updated_at TEXT
                    );

                    CREATE TABLE IF NOT EXISTS answer_pool (
                        id INTEGER PRIMARY KEY,
                        question_text TEXT NOT NULL,
                        question_normalized TEXT NOT NULL UNIQUE,
                        answer_text TEXT NOT NULL,
                        tag TEXT NOT NULL DEFAULT 'Human' CHECK (tag IN ({pool_tag_sql})),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS job_events (
                        id INTEGER PRIMARY KEY,
                        job_db_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                        old_status TEXT,
                        new_status TEXT NOT NULL CHECK (new_status IN ({status_list_sql})),
                        note TEXT,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS discovery_runs (
                        id INTEGER PRIMARY KEY,
                        source TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        fetched_count INTEGER DEFAULT 0,
                        inserted_count INTEGER DEFAULT 0,
                        duplicate_count INTEGER DEFAULT 0,
                        error_count INTEGER DEFAULT 0,
                        notes TEXT
                    );

                    CREATE TABLE IF NOT EXISTS pipeline_runs (
                        id INTEGER PRIMARY KEY,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        trigger TEXT NOT NULL DEFAULT 'manual' CHECK (trigger IN ({trigger_sql})),
                        profile_name TEXT,
                        status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ({run_status_sql})),
                        discovered_count INTEGER DEFAULT 0,
                        prefilter_passed_count INTEGER DEFAULT 0,
                        tailored_count INTEGER DEFAULT 0,
                        drafted_count INTEGER DEFAULT 0,
                        stale_closed_count INTEGER DEFAULT 0,
                        error_count INTEGER DEFAULT 0,
                        digest_path TEXT,
                        notes TEXT
                    );

                    CREATE TABLE IF NOT EXISTS company_overrides (
                        company_normalized TEXT PRIMARY KEY,
                        company_display TEXT NOT NULL,
                        rule TEXT NOT NULL CHECK (rule IN ({override_rule_sql})),
                        reason TEXT,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS failed_board_candidates (
                        ats_type TEXT NOT NULL,
                        slug TEXT NOT NULL,
                        region TEXT NOT NULL DEFAULT 'global',
                        failed_at TEXT NOT NULL,
                        PRIMARY KEY (ats_type, slug, region)
                    );

                    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                    CREATE INDEX IF NOT EXISTS idx_jobs_company_role ON jobs(company, role);
                    CREATE INDEX IF NOT EXISTS idx_job_events_job_id ON job_events(job_db_id);
                    CREATE INDEX IF NOT EXISTS idx_app_answers_job_id ON application_answers(job_db_id);
                    CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started_at ON pipeline_runs(started_at);
                    CREATE INDEX IF NOT EXISTS idx_company_overrides_rule ON company_overrides(rule);
                    CREATE INDEX IF NOT EXISTS idx_answer_pool_tag ON answer_pool(tag);
                    """
                )

            if ap_row is None:
                with conn:
                    _migrate_application_answers_to_pool(conn)

            ab_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='ats_boards'"
            ).fetchone()
            if ab_row is None:
                with conn:
                    conn.execute(_ats_boards_table_ddl("ats_boards"))
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_ats_boards_enabled ON ats_boards(enabled);")
            else:
                ab_sql = ab_row["sql"] or ""
                if (
                    "'smartrecruiters'" not in ab_sql
                    or "'workable'" not in ab_sql
                    or "'recruitee'" not in ab_sql
                    or "'rippling'" not in ab_sql
                    or "'workday'" not in ab_sql
                    or "'pinpoint'" not in ab_sql
                    or "'breezy'" not in ab_sql
                    or "'personio'" not in ab_sql
                    or "'teamtailor'" not in ab_sql
                ):
                    _migrate_ats_boards_check_constraint(conn)
                else:
                    with conn:
                        ats_board_cols = {
                            r["name"] for r in conn.execute("PRAGMA table_info(ats_boards)").fetchall()
                        }
                        if "user_disabled" not in ats_board_cols:
                            conn.execute(
                                "ALTER TABLE ats_boards ADD COLUMN user_disabled INTEGER NOT NULL DEFAULT 0"
                            )
                        conn.execute(
                            "CREATE INDEX IF NOT EXISTS idx_ats_boards_enabled ON ats_boards(enabled);"
                        )
        finally:
            conn.close()

        if not is_memory and resolved_path is not None and resolved_path.exists():
            try:
                st = resolved_path.stat()
                _INITIALIZED_DB_CACHE.add((str(resolved_path), st.st_ctime_ns, st.st_size > 0))
            except OSError:
                pass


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

    now = utc_now_iso()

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
        return new_id, True

    return _run_write_transaction(db_path, _tx)


def get_job(job_db_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[dict]:
    """Fetches a single job row by integer ID."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_db_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_job_by_dedupe_key(dedupe_key: str, db_path: Path | str = DEFAULT_DB_PATH) -> Optional[dict]:
    """Fetches a single job row by dedupe_key."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def fetch_jobs_by_status(
    statuses: str | Sequence[str],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns jobs matching one or more statuses, ordered by id ASC."""
    if isinstance(statuses, str):
        status_list = [statuses]
    else:
        status_list = list(statuses)

    if not status_list:
        return []
    for s in status_list:
        _validate_status(s)

    init_db(db_path)
    placeholders = ", ".join("?" for _ in status_list)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id ASC",
            tuple(status_list),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def fetch_all_jobs(db_path: Path | str = DEFAULT_DB_PATH) -> list[dict]:
    """Returns all jobs ordered by id ASC."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def fetch_job_events(job_db_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> list[dict]:
    """Returns audit trail events for a job ordered chronologically."""
    init_db(db_path)
    conn = get_connection(db_path)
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
    now = utc_now_iso()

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
    now = utc_now_iso()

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
        init_db(db_path)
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


def normalize_question_text(question_text: str) -> str:
    """Normalizes question text by collapsing whitespace, stripping trailing '*', and lowercasing."""
    return re.sub(r"\s+", " ", (question_text or "").strip().rstrip("*").strip()).lower()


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
    init_db(db_path)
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

    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def upsert_application_answer(
    job_db_id: int,
    question_text: str,
    answer_text: Optional[str],
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """
    Idempotently inserts or updates an application_answers row matched by (job_db_id, normalized question).
    Does not overwrite an existing non-empty answer_text with None. Returns the row ID.
    """
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    if source is not None and source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    norm_q = normalize_question_text(question_text)
    clean_q = question_text.strip()
    init_db(db_path)
    now = utc_now_iso()

    conn = get_connection(db_path)
    try:
        with conn:
            existing_rows = conn.execute(
                """
                SELECT id, question_text, answer_text
                  FROM application_answers
                 WHERE job_db_id = ?
                 ORDER BY id ASC
                """,
                (int(job_db_id),),
            ).fetchall()
            matched = None
            for r in existing_rows:
                if normalize_question_text(r["question_text"]) == norm_q:
                    matched = r
                    break

            if matched is not None:
                row_id = int(matched["id"])
                existing_has_answer = bool(
                    matched["answer_text"] is not None and str(matched["answer_text"]).strip()
                )
                if answer_text is None and existing_has_answer:
                    return row_id

                conn.execute(
                    """
                    UPDATE application_answers
                       SET question_text = ?,
                           answer_text = ?,
                           source = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (clean_q, answer_text, source, now, row_id),
                )
                return row_id

            cur = conn.execute(
                """
                INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(job_db_id), clean_q, answer_text, source, now),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def find_reusable_answer(
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[str]:
    """
    Returns the most recent non-empty human/vault answer matching normalized question_text,
    ignoring sentinel placeholders ('FILL_ME', 'PAUSE_FOR_HUMAN').
    """
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return None

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT question_text, answer_text
              FROM application_answers
             WHERE source IN ('human', 'vault')
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
        for r in rows:
            ans = str(r["answer_text"]).strip()
            if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
                continue
            if normalize_question_text(r["question_text"]) == norm_q:
                return ans
        return None
    finally:
        conn.close()


def find_answer_for_job_or_vault(
    job_db_id: int,
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[Optional[str], Optional[str]]:
    """
    Looks up a non-empty, non-sentinel answer for `job_db_id` matching normalized
    `question_text` (prioritizing source='human', then 'vault', then 'llm_draft').
    Falls back to `find_reusable_answer` and returns (ans, 'vault') if found,
    else (None, None).
    """
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return (None, None)

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT question_text, answer_text, source
              FROM application_answers
             WHERE job_db_id = ?
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY CASE source
                        WHEN 'human' THEN 0
                        WHEN 'vault' THEN 1
                        WHEN 'llm_draft' THEN 2
                        ELSE 3
                      END ASC,
                      updated_at DESC,
                      id DESC
            """,
            (int(job_db_id),),
        ).fetchall()
        for r in rows:
            ans = str(r["answer_text"]).strip()
            if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
                continue
            if normalize_question_text(r["question_text"]) == norm_q:
                return (ans, str(r["source"]) if r["source"] is not None else None)
    finally:
        conn.close()

    reusable = find_reusable_answer(question_text, db_path=db_path)
    if reusable is not None:
        return (reusable, "vault")
    return (None, None)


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
    now = utc_now_iso()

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

    _run_write_transaction(db_path, _tx)

    target_csv = _resolve_summary_csv_path(db_path, csv_path)
    export_summary_csv(csv_path=target_csv, db_path=db_path)


def get_status_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """Returns a dictionary mapping status -> count for all statuses present."""
    init_db(db_path)
    conn = get_connection(db_path)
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
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT ats_type, COUNT(*) AS cnt FROM jobs GROUP BY ats_type").fetchall()
        counts = {a: 0 for a in ALLOWED_ATS_TYPES}
        for r in rows:
            ats_key = r["ats_type"] or "unknown"
            counts[ats_key] = counts.get(ats_key, 0) + int(r["cnt"])
        return counts
    finally:
        conn.close()


def start_discovery_run(
    source: str,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a new discovery_runs row and returns its integer ID."""
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (source, started_at, notes)
                VALUES (?, ?, ?)
                """,
                (source, now, notes),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def finish_discovery_run(
    run_id: int,
    *,
    fetched_count: int = 0,
    inserted_count: int = 0,
    duplicate_count: int = 0,
    error_count: int = 0,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Marks an existing discovery_runs row finished with final counts."""
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE discovery_runs
                   SET finished_at = ?,
                       fetched_count = ?,
                       inserted_count = ?,
                       duplicate_count = ?,
                       error_count = ?,
                       notes = COALESCE(?, notes)
                 WHERE id = ?
                """,
                (
                    now,
                    int(fetched_count),
                    int(inserted_count),
                    int(duplicate_count),
                    int(error_count),
                    notes,
                    run_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Discovery run ID {run_id} does not exist in {db_path}")
    finally:
        conn.close()


def record_discovery_run(
    *,
    source: str,
    started_at: str,
    finished_at: Optional[str] = None,
    fetched_count: int = 0,
    inserted_count: int = 0,
    duplicate_count: int = 0,
    error_count: int = 0,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a complete discovery_runs record and returns its integer ID."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (
                    source, started_at, finished_at,
                    fetched_count, inserted_count, duplicate_count, error_count, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    started_at,
                    finished_at,
                    int(fetched_count),
                    int(inserted_count),
                    int(duplicate_count),
                    int(error_count),
                    notes,
                ),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def fetch_recent_discovery_runs(
    limit: int = 5,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns up to `limit` most recent discovery_runs rows ordered newest first."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM discovery_runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _normalize_board_ats(ats_type: Any) -> str:
    if not isinstance(ats_type, str):
        raise ValueError(f"Invalid board ats_type '{ats_type}'. Allowed: {ALLOWED_BOARD_ATS_TYPES}")
    cleaned = ats_type.strip().lower()
    if cleaned not in ALLOWED_BOARD_ATS_TYPES:
        raise ValueError(f"Invalid board ats_type '{ats_type}'. Allowed: {ALLOWED_BOARD_ATS_TYPES}")
    return cleaned


def _normalize_board_slug(slug: Any, ats_type: Optional[str] = None) -> str:
    if not isinstance(slug, str) or not slug.strip():
        raise ValueError("Board slug must be a non-empty string.")
    cleaned = slug.strip()
    if ats_type == "workday" or (ats_type is None and "|" in cleaned):
        parts = cleaned.split("|")
        if len(parts) != 3 or any(not p.strip() for p in parts):
            raise ValueError(
                "Workday board slug must be '{tenant}|{instance}|{site}' with three non-empty parts."
            )
        return f"{parts[0].strip().lower()}|{parts[1].strip().lower()}|{parts[2].strip()}"
    return cleaned.lower()


def _normalize_board_region(region: Optional[Any]) -> str:
    if region is None:
        return "global"
    if not isinstance(region, str):
        raise ValueError(f"Invalid board region '{region}'. Allowed: {ALLOWED_BOARD_REGIONS}")
    cleaned = region.strip().lower()
    if not cleaned:
        return "global"
    if cleaned not in ALLOWED_BOARD_REGIONS:
        raise ValueError(f"Invalid board region '{region}'. Allowed: {ALLOWED_BOARD_REGIONS}")
    return cleaned


def _normalize_board_source(source: Any) -> str:
    if not isinstance(source, str):
        raise ValueError(f"Invalid board source '{source}'. Allowed: {ALLOWED_BOARD_SOURCES}")
    cleaned = source.strip().lower()
    if cleaned not in ALLOWED_BOARD_SOURCES:
        raise ValueError(f"Invalid board source '{source}'. Allowed: {ALLOWED_BOARD_SOURCES}")
    return cleaned


def _board_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["ats"] = d["ats_type"]
    return d


def _parse_iso_utc(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def sync_manual_boards(
    boards: Sequence[Mapping[str, Any]],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Upserts YAML manual board dicts into ats_boards with source='manual' and
    pinned derived from entry.get('pinned', True) (1 or 0).
    Previously pinned rows absent from `boards` are kept in history with pinned=0.
    """
    normalized_entries: dict[tuple[str, str, str], tuple[str, int, int]] = {}
    for entry in boards:
        raw_ats = entry.get("ats") if entry.get("ats") is not None else entry.get("ats_type")
        ats_type = _normalize_board_ats(raw_ats)
        slug = _normalize_board_slug(entry.get("slug"), ats_type=ats_type)
        region = _normalize_board_region(entry.get("region"))
        company = str(entry.get("company") or "").strip() or slug
        enabled = 1 if entry.get("enabled", True) else 0
        pinned = 1 if entry.get("pinned", True) else 0
        normalized_entries[(ats_type, slug, region)] = (company, enabled, pinned)

    init_db(db_path)
    now = utc_now_iso()
    inserted = 0
    updated = 0
    unpinned = 0

    conn = get_connection(db_path)
    try:
        with conn:
            for (ats_type, slug, region), (company, enabled, pinned) in normalized_entries.items():
                existing = conn.execute(
                    "SELECT id, user_disabled FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
                    (ats_type, slug, region),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO ats_boards (
                            ats_type, slug, region, company, source,
                            enabled, pinned, consecutive_errors, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'manual', ?, ?, 0, ?, ?)
                        """,
                        (ats_type, slug, region, company, enabled, pinned, now, now),
                    )
                    inserted += 1
                else:
                    effective_enabled = (
                        0
                        if (int(existing["user_disabled"] or 0) == 1 and enabled == 1)
                        else enabled
                    )
                    conn.execute(
                        """
                        UPDATE ats_boards
                           SET company = ?,
                               source = 'manual',
                               enabled = ?,
                               pinned = ?,
                               updated_at = ?
                         WHERE id = ?
                        """,
                        (company, effective_enabled, pinned, now, int(existing["id"])),
                    )
                    updated += 1

            pinned_rows = conn.execute(
                "SELECT id, ats_type, slug, region FROM ats_boards WHERE pinned = 1"
            ).fetchall()
            to_unpin = [
                int(r["id"])
                for r in pinned_rows
                if (r["ats_type"], r["slug"], r["region"]) not in normalized_entries
            ]
            if to_unpin:
                placeholders = ", ".join("?" for _ in to_unpin)
                conn.execute(
                    f"UPDATE ats_boards SET pinned = 0, updated_at = ? WHERE id IN ({placeholders})",
                    (now, *to_unpin),
                )
                unpinned = len(to_unpin)
    finally:
        conn.close()

    return {"inserted": inserted, "updated": updated, "unpinned": unpinned}


def reconcile_manual_boards(
    boards: Sequence[Mapping[str, Any]],
    *,
    blocked_boards: Sequence[Mapping[str, Any]] = (),
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Syncs YAML manual boards into ats_boards, deletes removed source='manual' rows,
    and disables/removes any rows matching blocked_boards.
    """
    stats = sync_manual_boards(boards, db_path=db_path)

    normalized_keys: set[tuple[str, str, str]] = set()
    for entry in boards:
        raw_ats = entry.get("ats") if entry.get("ats") is not None else entry.get("ats_type")
        ats_type = _normalize_board_ats(raw_ats)
        slug = _normalize_board_slug(entry.get("slug"), ats_type=ats_type)
        region = _normalize_board_region(entry.get("region"))
        normalized_keys.add((ats_type, slug, region))

    blocked_any_region: set[tuple[str, str]] = set()
    blocked_with_region: set[tuple[str, str, str]] = set()
    for item in blocked_boards or ():
        raw_ats = item.get("ats") if item.get("ats") is not None else item.get("ats_type")
        raw_slug = item.get("slug")
        if not raw_ats or not raw_slug:
            continue
        b_ats = str(raw_ats).strip().lower()
        b_slug = _normalize_board_slug(raw_slug, ats_type=b_ats)
        raw_reg = item.get("region")
        if raw_reg is not None and str(raw_reg).strip():
            blocked_with_region.add((b_ats, b_slug, _normalize_board_region(raw_reg)))
        else:
            blocked_any_region.add((b_ats, b_slug))

    now = utc_now_iso()
    deleted = 0
    blocked_disabled = 0

    conn = get_connection(db_path)
    try:
        with conn:
            manual_rows = conn.execute(
                "SELECT id, ats_type, slug, region FROM ats_boards WHERE source = 'manual'"
            ).fetchall()
            to_delete = [
                int(r["id"])
                for r in manual_rows
                if (r["ats_type"], r["slug"], r["region"]) not in normalized_keys
            ]
            if to_delete:
                placeholders = ", ".join("?" for _ in to_delete)
                conn.execute(f"DELETE FROM ats_boards WHERE id IN ({placeholders})", to_delete)
                deleted = len(to_delete)

            if blocked_any_region or blocked_with_region:
                all_rows = conn.execute(
                    "SELECT id, ats_type, slug, region, source, enabled FROM ats_boards"
                ).fetchall()
                for row in all_rows:
                    r_ats = (row["ats_type"] or "").strip().lower()
                    r_slug = (row["slug"] or "").strip().lower()
                    r_reg = (row["region"] or "global").strip().lower()
                    is_blocked = (
                        (r_ats, r_slug) in blocked_any_region
                        or (r_ats, r_slug, r_reg) in blocked_with_region
                    )
                    if not is_blocked:
                        continue
                    if row["source"] == "manual":
                        conn.execute("DELETE FROM ats_boards WHERE id = ?", (int(row["id"]),))
                        deleted += 1
                    elif int(row["enabled"] or 0) == 1:
                        conn.execute(
                            """
                            UPDATE ats_boards
                               SET enabled = 0,
                                   user_disabled = 1,
                                   updated_at = ?
                             WHERE id = ?
                            """,
                            (now, int(row["id"])),
                        )
                        blocked_disabled += 1
    finally:
        conn.close()

    return {
        **stats,
        "deleted": deleted,
        "blocked_disabled": blocked_disabled,
    }


def delete_board(board_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    """Deletes an ats_boards row by id. Returns True if a row was deleted."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM ats_boards WHERE id = ?", (int(board_id),))
            return cur.rowcount > 0
    finally:
        conn.close()


def upsert_discovered_board(
    ats_type: str,
    slug: str,
    company: str,
    source: str,
    region: str = "global",
    pinned: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[bool, int]:
    """
    Inserts a newly discovered board if (ats_type, slug, region) does not exist.
    Never overwrites existing disabled/pinned/source/company state.
    Returns (inserted, board_id).
    """
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    norm_source = _normalize_board_source(source)
    norm_company = (company or "").strip() or norm_slug
    pinned_int = 1 if pinned else 0

    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            existing = conn.execute(
                "SELECT id FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
                (norm_ats, norm_slug, norm_region),
            ).fetchone()
            if existing is not None:
                return False, int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO ats_boards (
                    ats_type, slug, region, company, source,
                    enabled, pinned, consecutive_errors, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, 0, ?, ?)
                """,
                (norm_ats, norm_slug, norm_region, norm_company, norm_source, pinned_int, now, now),
            )
            return True, int(cur.lastrowid)
    finally:
        conn.close()


def get_board_by_key(
    ats_type: str,
    slug: str,
    region: str = "global",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict]:
    """Fetches a single ats_boards row by normalized (ats_type, slug, region)."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
            (norm_ats, norm_slug, norm_region),
        ).fetchone()
        return _board_row_to_dict(row) if row else None
    finally:
        conn.close()


def fetch_all_boards(
    include_disabled: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns ats_boards rows ordered by id ASC."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        query = "SELECT * FROM ats_boards"
        if not include_disabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"
        rows = conn.execute(query).fetchall()
        return [_board_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def list_active_boards(
    ats_filter: Optional[str] = None,
    company_filter: Optional[str] = None,
    blocked_boards: Optional[Sequence[Mapping[str, Any]]] = None,
    blocked_companies: Optional[Sequence[str]] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Returns enabled ats_boards rows ordered by id ASC, excluding blocked boards/companies
    and applying optional ats_filter and company_filter (company or slug).
    """
    ats_norm = ats_filter.strip().lower() if ats_filter and ats_filter.strip() else None
    comp_norm = company_filter.strip().lower() if company_filter and company_filter.strip() else None

    blocked_any_region: set[tuple[str, str]] = set()
    blocked_with_region: set[tuple[str, str, str]] = set()
    for item in blocked_boards or ():
        raw_ats = item.get("ats") if item.get("ats") is not None else item.get("ats_type")
        raw_slug = item.get("slug")
        if not raw_ats or not raw_slug:
            continue
        b_ats = str(raw_ats).strip().lower()
        b_slug = str(raw_slug).strip().lower()
        raw_reg = item.get("region")
        if raw_reg is not None and str(raw_reg).strip():
            blocked_with_region.add((b_ats, b_slug, str(raw_reg).strip().lower()))
        else:
            blocked_any_region.add((b_ats, b_slug))

    blocked_comp_raw: set[str] = set()
    blocked_comp_norm: set[str] = set()
    for comp in blocked_companies or ():
        raw = str(comp or "").strip().lower()
        if not raw:
            continue
        blocked_comp_raw.add(raw)
        norm = _normalize_company_name(raw)
        if norm:
            blocked_comp_norm.add(norm)

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM ats_boards WHERE enabled = 1 ORDER BY id ASC").fetchall()
    finally:
        conn.close()

    result: list[dict] = []
    for row in rows:
        row_ats = (row["ats_type"] or "").strip().lower()
        row_slug = (row["slug"] or "").strip().lower()
        row_reg = (row["region"] or "global").strip().lower()
        row_comp_raw = (row["company"] or "").strip().lower()
        row_comp_norm = _normalize_company_name(row["company"])

        if ats_norm and row_ats != ats_norm:
            continue
        if comp_norm and comp_norm not in (row_comp_raw, row_slug):
            continue
        if (row_ats, row_slug) in blocked_any_region or (row_ats, row_slug, row_reg) in blocked_with_region:
            continue
        if row_comp_raw in blocked_comp_raw or (row_comp_norm and row_comp_norm in blocked_comp_norm):
            continue

        result.append(_board_row_to_dict(row))
    return result


def record_board_poll_result(
    board_id: int,
    ok: bool,
    error_msg: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Records poll success or failure for a board ID."""
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            if ok:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET consecutive_errors = 0,
                           last_error = NULL,
                           last_polled_at = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, now, int(board_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET consecutive_errors = consecutive_errors + 1,
                           last_error = ?,
                           last_polled_at = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (error_msg, now, now, int(board_id)),
                )
            if cur.rowcount == 0:
                raise KeyError(f"Board ID {board_id} does not exist in {db_path}")
    finally:
        conn.close()


def mark_board_matched(
    ats_type: str,
    slug: str,
    region: str = "global",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Updates last_match_at for the matching board. Returns True if a row was updated."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)

    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE ats_boards
                   SET last_match_at = ?,
                       updated_at = ?
                 WHERE ats_type = ? AND slug = ? AND region = ?
                """,
                (now, now, norm_ats, norm_slug, norm_region),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def prune_boards(
    max_consecutive_errors: int = 2,
    max_stale_days: Optional[int] = 60,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Disables boards with consecutive_errors >= max_consecutive_errors, and (when max_stale_days
    is not None) disables non-pinned boards whose COALESCE(last_match_at, created_at) is
    strictly older than now - max_stale_days.
    """
    init_db(db_path)
    now = utc_now_iso()
    now_dt = _parse_iso_utc(now) or datetime.now(timezone.utc).replace(microsecond=0)

    error_pruned = 0
    stale_pruned = 0
    conn = get_connection(db_path)
    try:
        with conn:
            err_cur = conn.execute(
                """
                UPDATE ats_boards
                   SET enabled = 0,
                       updated_at = ?
                 WHERE enabled = 1
                   AND pinned = 0
                   AND consecutive_errors >= ?
                """,
                (now, int(max_consecutive_errors)),
            )
            error_pruned = int(err_cur.rowcount)

            if max_stale_days is not None:
                cutoff_dt = now_dt - timedelta(days=int(max_stale_days))
                candidates = conn.execute(
                    """
                    SELECT id, COALESCE(last_match_at, created_at) AS ref_ts
                      FROM ats_boards
                     WHERE enabled = 1
                       AND pinned = 0
                    """
                ).fetchall()
                stale_ids: list[int] = []
                for row in candidates:
                    ref_dt = _parse_iso_utc(row["ref_ts"])
                    if ref_dt is not None and ref_dt < cutoff_dt:
                        stale_ids.append(int(row["id"]))
                if stale_ids:
                    placeholders = ", ".join("?" for _ in stale_ids)
                    conn.execute(
                        f"UPDATE ats_boards SET enabled = 0, updated_at = ? WHERE id IN ({placeholders})",
                        (now, *stale_ids),
                    )
                    stale_pruned = len(stale_ids)
    finally:
        conn.close()

    return {
        "error_pruned": error_pruned,
        "stale_pruned": stale_pruned,
        "total_pruned": error_pruned + stale_pruned,
    }


def get_board_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Returns aggregate counts for ats_boards grouped by status, ats_type, and source."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT ats_type, source, enabled, pinned FROM ats_boards"
        ).fetchall()
    finally:
        conn.close()

    by_ats = {a: 0 for a in ALLOWED_BOARD_ATS_TYPES}
    by_source = {s: 0 for s in ALLOWED_BOARD_SOURCES}
    active = 0
    disabled = 0
    pinned = 0
    for r in rows:
        if r["enabled"]:
            active += 1
        else:
            disabled += 1
        if r["pinned"]:
            pinned += 1
        ats_k = r["ats_type"]
        if ats_k in by_ats:
            by_ats[ats_k] += 1
        src_k = r["source"]
        if src_k in by_source:
            by_source[src_k] += 1

    return {
        "total": len(rows),
        "active": active,
        "disabled": disabled,
        "pinned": pinned,
        "by_ats": by_ats,
        "by_source": by_source,
    }


def record_failed_board_candidate(
    ats_type: str,
    slug: str,
    region: str = "global",
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Records or refreshes a failed board candidate timestamp for negative-cache TTL skipping."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO failed_board_candidates (ats_type, slug, region, failed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ats_type, slug, region)
                DO UPDATE SET failed_at = excluded.failed_at
                """,
                (norm_ats, norm_slug, norm_region, now),
            )
    finally:
        conn.close()


def get_recent_failed_board_candidates(
    *,
    ttl_days: int = 14,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> set[tuple[str, str, str]]:
    """Returns (ats_type, slug, region) keys that failed verification within `ttl_days`."""
    init_db(db_path)
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(ttl_days))
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT ats_type, slug, region, failed_at FROM failed_board_candidates"
        ).fetchall()
    finally:
        conn.close()

    recent: set[tuple[str, str, str]] = set()
    for row in rows:
        failed_dt = _parse_iso_utc(row["failed_at"])
        if failed_dt is not None and failed_dt >= cutoff:
            recent.add((row["ats_type"], row["slug"], row["region"]))
    return recent


def is_failed_board_candidate(
    ats_type: str,
    slug: str,
    region: str = "global",
    *,
    ttl_days: int = 14,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Returns True when (ats_type, slug, region) failed verification within `ttl_days`."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    return (norm_ats, norm_slug, norm_region) in get_recent_failed_board_candidates(
        ttl_days=ttl_days, db_path=db_path
    )


def list_answers_for_job(
    job_db_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns all application_answers rows for a job ordered by id ASC."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM application_answers WHERE job_db_id = ? ORDER BY id ASC",
            (int(job_db_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_answer_by_id(
    answer_id: int,
    answer_text: Optional[str],
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict:
    """Updates answer_text, source, and updated_at for an application_answers row and returns it."""
    if source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE application_answers
                   SET answer_text = ?,
                       source = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (answer_text, source, now, int(answer_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Answer ID {answer_id} does not exist in {db_path}")
            row = conn.execute(
                "SELECT * FROM application_answers WHERE id = ?",
                (int(answer_id),),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def find_similar_human_answers(
    question_text: str,
    min_ratio: float = 0.75,
    limit: int = 3,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Finds prior non-empty, non-sentinel human answers fuzzy-matched against question_text,
    deduplicated by normalized question keeping newest, sorted by similarity DESC.
    """
    norm_target = normalize_question_text(question_text)
    if not norm_target or int(limit) <= 0:
        return []

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, job_db_id, question_text, answer_text, source, updated_at
              FROM application_answers
             WHERE source IN ('human', 'vault')
               AND answer_text IS NOT NULL
               AND TRIM(answer_text) != ''
             ORDER BY updated_at DESC, id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    seen_questions: set[str] = set()
    matches: list[dict] = []
    threshold = float(min_ratio)

    for r in rows:
        ans = str(r["answer_text"]).strip()
        if not ans or ans in ("FILL_ME", "PAUSE_FOR_HUMAN"):
            continue
        norm_q = normalize_question_text(r["question_text"])
        if not norm_q or norm_q in seen_questions:
            continue
        seen_questions.add(norm_q)

        ratio = float(difflib.SequenceMatcher(None, norm_target, norm_q).ratio())
        if ratio >= threshold:
            matches.append(
                {
                    "id": int(r["id"]),
                    "job_db_id": int(r["job_db_id"]) if r["job_db_id"] is not None else None,
                    "question_text": r["question_text"],
                    "answer_text": ans,
                    "source": r["source"],
                    "updated_at": r["updated_at"],
                    "similarity": ratio,
                    "ratio": ratio,
                }
            )

    matches.sort(key=lambda item: item["similarity"], reverse=True)
    return matches[: int(limit)]


def get_jobs_with_unanswered_questions(
    job_id: Optional[int] = None,
    statuses: Optional[Sequence[str]] = ("PREFILTER_PASSED", "TAILORED", "READY_FOR_REVIEW"),
    include_answered: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Returns jobs that have application_answers rows (unanswered by default, or all
    when include_answered=True), scoped to open actionable statuses when job_id is None,
    attaching 'unanswered_questions'.
    """
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        clauses = ["a.job_db_id IS NOT NULL"]
        params: list[Any] = []
        if not include_answered:
            clauses.append("(a.answer_text IS NULL OR TRIM(a.answer_text) = '')")

        if job_id is not None:
            clauses.append("a.job_db_id = ?")
            params.append(int(job_id))
        elif statuses is not None:
            status_list = [str(s) for s in statuses]
            if not status_list:
                return []
            status_placeholders = ", ".join("?" for _ in status_list)
            clauses.append(f"j.status IN ({status_placeholders})")
            params.extend(status_list)

        ans_rows = conn.execute(
            f"""
            SELECT a.*
              FROM application_answers a
              JOIN jobs j ON a.job_db_id = j.id
             WHERE {' AND '.join(clauses)}
             ORDER BY a.job_db_id ASC, a.id ASC
            """,
            tuple(params),
        ).fetchall()

        if not ans_rows:
            return []

        grouped: dict[int, list[dict]] = {}
        for r in ans_rows:
            jid = int(r["job_db_id"])
            grouped.setdefault(jid, []).append(dict(r))

        job_ids = list(grouped.keys())
        placeholders = ", ".join("?" for _ in job_ids)
        job_rows = conn.execute(
            f"""
            SELECT *
              FROM jobs
             WHERE id IN ({placeholders})
             ORDER BY (fit_score IS NULL) ASC, fit_score DESC, id ASC
            """,
            tuple(job_ids),
        ).fetchall()

        results: list[dict] = []
        for jr in job_rows:
            job_dict = dict(jr)
            job_dict["unanswered_questions"] = grouped.get(int(jr["id"]), [])
            results.append(job_dict)
        return results
    finally:
        conn.close()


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

    init_db(db_path)
    conn = get_connection(db_path)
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


def _fetch_job_row_on_conn(conn: sqlite3.Connection, job_db_id: int) -> dict[str, Any]:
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
    resume_match_score: float,
    deterministic_fit_reason: str,
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    conn: Optional[sqlite3.Connection] = None,
) -> dict[str, Any]:
    """
    Persists deterministic `resume_match_score` and `deterministic_fit_reason` on `jobs`
    without overwriting LLM `fit_score`, `fit_reason`, or `status`.
    """
    score_val = float(resume_match_score)
    reason_val = str(deterministic_fit_reason or "").strip()
    now = utc_now_iso()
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
) -> dict[str, Any]:
    """Persists extracted compensation fields on `jobs` without altering fit or status."""
    pay_display = str(pay_info.get("pay_display") or "").strip() or None
    pay_min = float(pay_info["pay_min"]) if pay_info.get("pay_min") is not None else None
    pay_max = float(pay_info["pay_max"]) if pay_info.get("pay_max") is not None else None
    pay_currency = str(pay_info.get("pay_currency") or "").strip() or None
    pay_period = str(pay_info.get("pay_period") or "").strip() or None
    now = utc_now_iso()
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
) -> tuple[dict[str, Any], bool]:
    """
    Updates LLM `fit_score` and `fit_reason` for a job.
    Promotes status to AI_FILTER_PASSED ONLY if the job was previously rejected
    (`REJECTED_LLM`/`REJECTED_RULES`) or `PREFILTER_PASSED` and `fit_score >= fit_threshold`. Never downgrades.
    Returns `(updated_job_dict, status_upgraded)`.
    """
    clean_score = max(1, min(10, int(fit_score)))
    clean_reason = str(fit_reason or "").strip()
    threshold = int(fit_threshold)
    now = utc_now_iso()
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
) -> dict[str, Any]:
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

    now = utc_now_iso()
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
    now = utc_now_iso()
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

    def _tx(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            f"DELETE FROM jobs WHERE id IN ({placeholders})",
            tuple(clean_ids),
        )
        return int(cur.rowcount)

    return _run_write_transaction(db_path, _tx)


def get_job_detail(
    job_db_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict]:
    """Returns full job dict with 'events' and 'answers', or None if job does not exist."""
    job = get_job(int(job_db_id), db_path=db_path)
    if job is None:
        return None
    job["events"] = fetch_job_events(int(job_db_id), db_path=db_path)
    job["answers"] = list_answers_for_job(int(job_db_id), db_path=db_path)
    return job


def _ensure_action_runs_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_runs (
            action TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            finished_at TEXT NOT NULL
        )
        """
    )


def record_action_run(
    action: str,
    status: str,
    *,
    finished_at: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Persists the latest run status and completion timestamp for a dashboard action."""
    init_db(db_path)
    ts = finished_at or utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            _ensure_action_runs_table(conn)
            conn.execute(
                """
                INSERT INTO action_runs (action, status, finished_at)
                VALUES (?, ?, ?)
                ON CONFLICT(action) DO UPDATE SET
                    status = excluded.status,
                    finished_at = excluded.finished_at
                """,
                (str(action), str(status), str(ts)),
            )
    finally:
        conn.close()


def fetch_action_runs(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, dict[str, Any]]:
    """Returns persisted latest run records keyed by action name."""
    if not Path(db_path).exists():
        return {}
    conn = get_connection(db_path)
    try:
        _ensure_action_runs_table(conn)
        rows = conn.execute(
            "SELECT action, status, finished_at FROM action_runs"
        ).fetchall()
        return {
            str(row["action"]): {
                "action": str(row["action"]),
                "status": str(row["status"]),
                "finished_at": str(row["finished_at"]),
            }
            for row in rows
        }
    finally:
        conn.close()


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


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
) -> dict[str, Any]:
    """Returns aggregate job, ATS, board, discovery run, and unanswered-question metrics."""
    status_counts = get_status_counts(db_path=db_path)
    ats_counts = get_ats_counts(db_path=db_path)
    board_counts = get_board_counts(db_path=db_path)
    recent_runs = fetch_recent_discovery_runs(limit=10, db_path=db_path)
    answer_pool_counts = get_answer_pool_counts(db_path=db_path)

    conn = get_connection(db_path)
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


def set_board_enabled(
    board_id: int,
    enabled: bool,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Toggles enabled state on an ats_boards row. Returns True if row existed, else False."""
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            if enabled:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET enabled = 1,
                           user_disabled = 0,
                           consecutive_errors = 0,
                           last_error = NULL,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, int(board_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET enabled = 0,
                           user_disabled = 1,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, int(board_id)),
                )
            return cur.rowcount > 0
    finally:
        conn.close()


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

    init_db(db_path)
    now = utc_now_iso()

    conn = get_connection(db_path)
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
    finally:
        conn.close()

    target_csv = _resolve_summary_csv_path(db_path, csv_path)
    export_summary_csv(csv_path=target_csv, db_path=db_path)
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
    now = utc_now_iso()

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
    export_summary_csv(csv_path=target_csv, db_path=db_path)

    return {
        "reset_count": len(tx_res["reset_ids"]),
        "preserved_count": tx_res["preserved_count"],
        "deleted_files": deleted_files,
    }


def get_funnel_analytics(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """
    Computes current status counts, cumulative pipeline funnel metrics & conversion rates,
    and breakdowns by ats_type, source prefix, and fit_score buckets.
    """
    init_db(db_path)
    conn = get_connection(db_path)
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


def local_today_iso() -> str:
    """Returns current local calendar date in YYYY-MM-DD format (derived from utc_now_iso)."""
    now_dt = _parse_iso_utc(utc_now_iso()) or datetime.now(timezone.utc).replace(microsecond=0)
    return now_dt.astimezone().date().isoformat()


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
    init_db(db_path)
    now_dt = _parse_iso_utc(utc_now_iso()) or datetime.now(timezone.utc).replace(microsecond=0)
    today_str = local_today_iso()
    stale_cutoff = now_dt - timedelta(days=int(stale_review_days))
    followup_cutoff = now_dt - timedelta(days=int(followup_after_days))

    terminal_sql = ", ".join(f"'{s}'" for s in TERMINAL_FOLLOWUP_STATUSES)
    auto_fu_sql = ", ".join(f"'{s}'" for s in AUTO_FOLLOWUP_STATUSES)

    conn = get_connection(db_path)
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
    init_db(db_path)
    now_iso = utc_now_iso()
    now_dt = _parse_iso_utc(now_iso) or datetime.now(timezone.utc).replace(microsecond=0)
    cutoff_dt = now_dt - timedelta(days=int(ghosted_after_days))

    conn = get_connection(db_path)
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

    init_db(db_path)
    conn = get_connection(db_path)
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

        now_iso = utc_now_iso()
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

    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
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
    init_db(db_path)
    conn = get_connection(db_path)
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
    init_db(db_path)
    conn = get_connection(db_path)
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


def list_reusable_answers(
    search: Optional[str] = None,
    source: Optional[str] = None,
    limit: int = 200,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """
    Lists non-empty, non-sentinel reusable answers (with optional source and case-insensitive
    search on question_text / answer_text), LEFT JOINing jobs for company and role.
    """
    if source is not None and source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")
    lim = int(limit)
    if lim <= 0:
        return []

    init_db(db_path)
    clauses = [
        "a.answer_text IS NOT NULL",
        "TRIM(a.answer_text) != ''",
        "TRIM(a.answer_text) NOT IN ('FILL_ME', 'PAUSE_FOR_HUMAN')",
    ]
    params: list[Any] = []

    if source is not None:
        clauses.append("a.source = ?")
        params.append(source)
    else:
        clauses.append("a.source IN ('human', 'vault')")

    if search is not None and str(search).strip():
        term = str(search).strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        clauses.append(
            "(LOWER(COALESCE(a.question_text, '')) LIKE ? ESCAPE '\\' "
            "OR LOWER(COALESCE(a.answer_text, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pat, pat])

    sql = f"""
        SELECT a.id, a.job_db_id, a.question_text, a.answer_text, a.source, a.updated_at,
               j.company, j.role
          FROM application_answers a
          LEFT JOIN jobs j ON a.job_db_id = j.id
         WHERE {' AND '.join(clauses)}
         ORDER BY (a.job_db_id IS NOT NULL) ASC, a.updated_at DESC, a.id DESC
    """

    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        seen: set[tuple[str, str]] = set()
        deduped: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            key = (
                normalize_question_text(item.get("question_text") or ""),
                str(item.get("answer_text") or "").strip(),
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            if len(deduped) >= lim:
                break
        return deduped
    finally:
        conn.close()


def create_reusable_answer(
    question_text: str,
    answer_text: str,
    source: str = "human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Upserts a standalone Answer Vault row (job_db_id IS NULL) matched by normalized question_text.
    Validates non-empty question_text and non-empty, non-sentinel answer_text.
    """
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    if not isinstance(answer_text, str) or not answer_text.strip():
        raise ValueError("answer_text must be a non-empty string.")
    clean_ans = answer_text.strip()
    if clean_ans in _SENTINEL_ANSWERS:
        raise ValueError(f"answer_text cannot be sentinel value '{clean_ans}'.")
    if source not in ALLOWED_ANSWER_SOURCES:
        raise ValueError(f"Invalid answer source '{source}'. Allowed: {ALLOWED_ANSWER_SOURCES}")

    norm_q = normalize_question_text(question_text)
    if not norm_q:
        raise ValueError("question_text must contain non-punctuation characters.")
    clean_q = question_text.strip()

    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            standalone_rows = conn.execute(
                """
                SELECT id, question_text
                  FROM application_answers
                 WHERE job_db_id IS NULL
                 ORDER BY id ASC
                """
            ).fetchall()
            matched_id: Optional[int] = None
            for r in standalone_rows:
                if normalize_question_text(r["question_text"]) == norm_q:
                    matched_id = int(r["id"])
                    break

            if matched_id is not None:
                conn.execute(
                    """
                    UPDATE application_answers
                       SET question_text = ?,
                           answer_text = ?,
                           source = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (clean_q, clean_ans, source, now, matched_id),
                )
                row_id = matched_id
            else:
                cur = conn.execute(
                    """
                    INSERT INTO application_answers (
                        job_db_id, question_text, answer_text, source, updated_at
                    ) VALUES (NULL, ?, ?, ?, ?)
                    """,
                    (clean_q, clean_ans, source, now),
                )
                row_id = int(cur.lastrowid)

            row = conn.execute(
                """
                SELECT id, job_db_id, question_text, answer_text, source, updated_at
                  FROM application_answers
                 WHERE id = ?
                """,
                (row_id,),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def delete_reusable_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Deletes an application_answers row by ID. Returns True if deleted, else False."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "DELETE FROM application_answers WHERE id = ?",
                (int(answer_id),),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def _validate_pool_tag(tag: str) -> str:
    if not isinstance(tag, str) or tag not in ALLOWED_POOL_TAGS:
        raise ValueError(f"Invalid pool tag '{tag}'. Allowed: {ALLOWED_POOL_TAGS}")
    return tag


def _validate_pool_question(question_text: str) -> tuple[str, str]:
    if not isinstance(question_text, str) or not question_text.strip():
        raise ValueError("question_text must be a non-empty string.")
    clean_q = question_text.strip()
    norm_q = normalize_question_text(clean_q)
    if not norm_q:
        raise ValueError("question_text must contain non-punctuation characters.")
    return clean_q, norm_q


def _validate_pool_answer(answer_text: str) -> str:
    if not isinstance(answer_text, str) or not answer_text.strip():
        raise ValueError("answer_text must be a non-empty string.")
    clean_ans = answer_text.strip()
    if clean_ans in _SENTINEL_ANSWERS:
        raise ValueError(f"answer_text cannot be sentinel value '{clean_ans}'.")
    return clean_ans


def list_answer_pool(
    search: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 500,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """
    Lists centralized `answer_pool` entries ordered with 'Auto' entries first for review,
    then newest updated_at DESC, id DESC.
    """
    if tag is not None:
        _validate_pool_tag(tag)
    lim = int(limit)
    if lim <= 0:
        return []

    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []

    if tag is not None:
        clauses.append("tag = ?")
        params.append(tag)

    if search is not None and str(search).strip():
        term = str(search).strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pat = f"%{escaped}%"
        clauses.append(
            "(LOWER(COALESCE(question_text, '')) LIKE ? ESCAPE '\\' "
            "OR LOWER(COALESCE(answer_text, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pat, pat])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
          FROM answer_pool
          {where_sql}
         ORDER BY CASE tag WHEN 'Auto' THEN 0 ELSE 1 END ASC, updated_at DESC, id DESC
         LIMIT ?
    """
    params.append(lim)

    conn = get_connection(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_pool_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict[str, Any]]:
    """Returns a single `answer_pool` row by ID, or None if not found."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (int(answer_id),),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def find_exact_pool_answer(
    question_text: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict[str, Any]]:
    """Finds an exact `answer_pool` entry matching `normalize_question_text(question_text)`."""
    norm_q = normalize_question_text(question_text)
    if not norm_q:
        return None
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE question_normalized = ?
            """,
            (norm_q,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def upsert_pool_answer(
    question_text: str,
    answer_text: str,
    tag: str = "Human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Upserts an `answer_pool` row keyed by `question_normalized`.
    Never downgrades an existing 'Human' row to 'Auto'.
    """
    clean_q, norm_q = _validate_pool_question(question_text)
    clean_ans = _validate_pool_answer(answer_text)
    valid_tag = _validate_pool_tag(tag)
    now = utc_now_iso()

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        existing = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE question_normalized = ?
            """,
            (norm_q,),
        ).fetchone()
        if existing is not None:
            if valid_tag == "Auto" and existing["tag"] == "Human":
                return dict(existing)
            conn.execute(
                """
                UPDATE answer_pool
                   SET question_text = ?,
                       answer_text = ?,
                       tag = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (clean_q, clean_ans, valid_tag, now, int(existing["id"])),
            )
            row = conn.execute(
                """
                SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
                  FROM answer_pool
                 WHERE id = ?
                """,
                (int(existing["id"]),),
            ).fetchone()
            return dict(row)

        cur = conn.execute(
            """
            INSERT INTO answer_pool (
                question_text, question_normalized, answer_text, tag, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (clean_q, norm_q, clean_ans, valid_tag, now, now),
        )
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (int(cur.lastrowid),),
        ).fetchone()
        return dict(row)

    return _run_write_transaction(db_path, _tx)


def update_pool_answer(
    answer_id: int,
    answer_text: str,
    question_text: Optional[str] = None,
    tag: str = "Human",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """
    Updates an `answer_pool` row by ID. Default tag='Human' promotes 'Auto' rows to 'Human'.
    Raises KeyError if answer_id does not exist, or ValueError on invalid input/collision.
    """
    clean_ans = _validate_pool_answer(answer_text)
    valid_tag = _validate_pool_tag(tag)
    parsed_q: Optional[tuple[str, str]] = None
    if question_text is not None:
        parsed_q = _validate_pool_question(question_text)
    now = utc_now_iso()
    target_id = int(answer_id)

    def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
        existing = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (target_id,),
        ).fetchone()
        if existing is None:
            raise KeyError(f"Answer pool entry {answer_id} does not exist.")

        if parsed_q is not None:
            new_q, new_norm = parsed_q
            collision = conn.execute(
                "SELECT id FROM answer_pool WHERE question_normalized = ? AND id != ?",
                (new_norm, target_id),
            ).fetchone()
            if collision is not None:
                raise ValueError(
                    f"Question '{new_q}' collides with existing answer pool entry #{collision['id']}."
                )
        else:
            new_q = str(existing["question_text"])
            new_norm = str(existing["question_normalized"])

        conn.execute(
            """
            UPDATE answer_pool
               SET question_text = ?,
                   question_normalized = ?,
                   answer_text = ?,
                   tag = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (new_q, new_norm, clean_ans, valid_tag, now, target_id),
        )
        row = conn.execute(
            """
            SELECT id, question_text, question_normalized, answer_text, tag, created_at, updated_at
              FROM answer_pool
             WHERE id = ?
            """,
            (target_id,),
        ).fetchone()
        return dict(row)

    return _run_write_transaction(db_path, _tx)


def delete_pool_answer(
    answer_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Deletes an `answer_pool` row by ID. Returns True if deleted, else False."""
    target_id = int(answer_id)

    def _tx(conn: sqlite3.Connection) -> bool:
        cur = conn.execute("DELETE FROM answer_pool WHERE id = ?", (target_id,))
        return cur.rowcount > 0

    return _run_write_transaction(db_path, _tx)


def clear_answer_pool(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Deletes all rows from `answer_pool` and returns the deleted row count."""
    def _tx(conn: sqlite3.Connection) -> int:
        deleted = int(conn.execute("SELECT COUNT(*) FROM answer_pool").fetchone()[0])
        conn.execute("DELETE FROM answer_pool")
        return deleted

    return _run_write_transaction(db_path, _tx)


def get_answer_pool_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """Returns `{"total": int, "human": int, "auto": int}` counts for `answer_pool`."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN tag = 'Human' THEN 1 ELSE 0 END), 0) AS human,
                   COALESCE(SUM(CASE WHEN tag = 'Auto' THEN 1 ELSE 0 END), 0) AS auto
              FROM answer_pool
            """
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "human": int(row["human"] or 0),
            "auto": int(row["auto"] or 0),
        }
    finally:
        conn.close()


def clear_pipeline_metadata(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """
    Clears all pipeline metadata tables (`discovery_runs`, `pipeline_runs`,
    `failed_board_candidates`, `job_events`, `ats_boards`, `company_overrides`)
    while preserving `jobs` and `answer_pool`.
    """
    def _tx(conn: sqlite3.Connection) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in _PIPELINE_METADATA_TABLES:
            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            conn.execute(f"DELETE FROM {table}")
            counts[table] = cnt
        counts["total_deleted"] = sum(counts.values())
        return counts

    return _run_write_transaction(db_path, _tx)


def start_pipeline_run(
    trigger: str = "manual",
    profile_name: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a new pipeline_runs row with status='running' and returns its integer ID."""
    if not isinstance(trigger, str) or trigger not in ALLOWED_PIPELINE_TRIGGERS:
        raise ValueError(f"Invalid trigger '{trigger}'. Allowed: {ALLOWED_PIPELINE_TRIGGERS}")
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO pipeline_runs (started_at, trigger, profile_name, status, notes)
                VALUES (?, ?, ?, 'running', ?)
                """,
                (now, trigger, profile_name, notes),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def finish_pipeline_run(
    run_id: int,
    status: str = "completed",
    discovered_count: int = 0,
    prefilter_passed_count: int = 0,
    tailored_count: int = 0,
    drafted_count: int = 0,
    stale_closed_count: int = 0,
    error_count: int = 0,
    digest_path: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Marks a pipeline_runs row finished with counts and returns the updated row dict."""
    if not isinstance(status, str) or status not in ALLOWED_PIPELINE_RUN_STATUSES:
        raise ValueError(
            f"Invalid pipeline run status '{status}'. Allowed: {ALLOWED_PIPELINE_RUN_STATUSES}"
        )
    init_db(db_path)
    now = utc_now_iso()
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE pipeline_runs
                   SET finished_at = ?,
                       status = ?,
                       discovered_count = ?,
                       prefilter_passed_count = ?,
                       tailored_count = ?,
                       drafted_count = ?,
                       stale_closed_count = ?,
                       error_count = ?,
                       digest_path = ?,
                       notes = COALESCE(?, notes)
                 WHERE id = ?
                """,
                (
                    now,
                    status,
                    int(discovered_count),
                    int(prefilter_passed_count),
                    int(tailored_count),
                    int(drafted_count),
                    int(stale_closed_count),
                    int(error_count),
                    digest_path,
                    notes,
                    int(run_id),
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Pipeline run ID {run_id} does not exist in {db_path}")
            row = conn.execute(
                "SELECT * FROM pipeline_runs WHERE id = ?",
                (int(run_id),),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def list_pipeline_runs(
    limit: int = 20,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Returns up to `limit` most recent pipeline_runs rows ordered newest first."""
    lim = int(limit)
    if lim <= 0:
        return []
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ?",
            (lim,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _cmd_status(args: argparse.Namespace) -> None:
    counts = get_status_counts(args.db_path)
    ats_counts = get_ats_counts(args.db_path)
    board_counts = get_board_counts(args.db_path)
    recent_runs = fetch_recent_discovery_runs(limit=5, db_path=args.db_path)
    total = sum(counts.values())
    print(f"Database: {Path(args.db_path).resolve()} (Total jobs: {total})")
    for status_name in ALLOWED_STATUSES:
        print(f"  {status_name:<18} {counts[status_name]}")

    print(
        f"ATS boards: {board_counts['active']} active, "
        f"{board_counts['disabled']} disabled ({board_counts['pinned']} pinned)"
    )

    print("By ATS type:")
    for ats_name in ALLOWED_ATS_TYPES:
        print(f"  {ats_name:<21} {ats_counts.get(ats_name, 0)}")

    print("Recent discovery runs:")
    if not recent_runs:
        print("  (none)")
    else:
        for run in recent_runs:
            note_suffix = f" | {run['notes']}" if run.get("notes") else ""
            print(
                f"  #{run['id']} {run['source']} | started={run['started_at']} | "
                f"fetched={run['fetched_count']} inserted={run['inserted_count']} "
                f"dup={run['duplicate_count']} err={run['error_count']}{note_suffix}"
            )


def _cmd_boards(args: argparse.Namespace) -> None:
    board_counts = get_board_counts(args.db_path)
    print(
        f"ATS boards: {board_counts['total']} total | "
        f"active={board_counts['active']} disabled={board_counts['disabled']} pinned={board_counts['pinned']}"
    )
    print(
        "By ATS type: "
        + ", ".join(f"{k}={board_counts['by_ats'][k]}" for k in ALLOWED_BOARD_ATS_TYPES)
    )
    print(
        "By source:   "
        + ", ".join(f"{k}={board_counts['by_source'][k]}" for k in ALLOWED_BOARD_SOURCES)
    )

    boards = fetch_all_boards(include_disabled=True, db_path=args.db_path)
    if args.disabled:
        boards = [b for b in boards if not b["enabled"]]

    if not boards:
        print("No disabled boards found." if args.disabled else "No ATS boards registered.")
        return

    print(
        f"{'ID':<4} {'ATS':<11} {'SLUG':<20} {'REG':<7} {'SOURCE':<15} "
        f"{'STATE':<9} {'PIN':<4} {'ERR':<4} {'COMPANY':<22} {'LAST_ERROR'}"
    )
    print("-" * 116)
    for b in boards:
        state = "active" if b["enabled"] else "disabled"
        pin_str = "yes" if b["pinned"] else "no"
        err_msg = (b["last_error"] or "-")[:40]
        print(
            f"{b['id']:<4} {b['ats_type']:<11} {b['slug'][:19]:<20} {b['region']:<7} "
            f"{b['source']:<15} {state:<9} {pin_str:<4} {b['consecutive_errors']:<4} "
            f"{(b['company'] or '-')[:21]:<22} {err_msg}"
        )


def _cmd_export_csv(args: argparse.Namespace) -> None:
    out = export_summary_csv(csv_path=args.csv_path, db_path=args.db_path)
    total = len(fetch_all_jobs(args.db_path))
    print(f"Exported {total} job(s) to {out.resolve()}")


def _cmd_list(args: argparse.Namespace) -> None:
    if args.status:
        jobs = fetch_jobs_by_status(args.status, db_path=args.db_path)
    else:
        jobs = fetch_all_jobs(db_path=args.db_path)

    if not jobs:
        print("No matching jobs found.")
        return

    print(f"{'ID':<5} {'STATUS':<18} {'SCORE':<6} {'ATS':<11} {'COMPANY':<24} {'ROLE':<30}")
    print("-" * 98)
    for j in jobs:
        score_str = "-" if j["fit_score"] is None else str(j["fit_score"])
        comp = (j["company"] or "-")[:23]
        role = (j["role"] or "-")[:29]
        ats = (j["ats_type"] or "unknown")[:10]
        print(f"{j['id']:<5} {j['status']:<18} {score_str:<6} {ats:<11} {comp:<24} {role:<30}")


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="SQLite Job State Manager & Inspector")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show job counts grouped by status")

    p_boards = sub.add_parser("boards", help="Inspect registered ATS boards")
    p_boards.add_argument("--disabled", action="store_true", help="Show only disabled boards")

    p_export = sub.add_parser("export-csv", help="Export jobs table to batch_summary.csv")
    p_export.add_argument("--csv-path", default=str(DEFAULT_CSV_PATH), help="Output CSV path")

    p_list = sub.add_parser("list", help="List jobs in the database")
    p_list.add_argument("--status", choices=ALLOWED_STATUSES, help="Filter by exact status")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "status":
        _cmd_status(args)
    elif args.command == "boards":
        _cmd_boards(args)
    elif args.command == "export-csv":
        _cmd_export_csv(args)
    elif args.command == "list":
        _cmd_list(args)


if __name__ == "__main__":
    main()
