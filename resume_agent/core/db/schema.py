"""Database schema DDL, initialization, and idempotent migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from .connection import (
    DEFAULT_DB_PATH,
    _WRITE_LOCK,
    _get_connection,
    _utc_now_iso,
)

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
    ("resume_match_score", "INTEGER"),
    ("deterministic_fit_reason", "TEXT"),
    ("user_notes", "TEXT"),
    ("follow_up_date", "TEXT"),
    ("pay_display", "TEXT"),
    ("pay_min", "REAL"),
    ("pay_max", "REAL"),
    ("pay_currency", "TEXT"),
    ("pay_period", "TEXT"),
)



def _normalize_question_text(question_text: str) -> str:
    from .answer_pool_repo import normalize_question_text
    return normalize_question_text(question_text)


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
            resume_match_score INTEGER,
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
    into `answer_pool`, deduplicated by `_normalize_question_text(question_text)`.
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

    now = _utc_now_iso()
    migrated = 0
    for r in rows:
        clean_q = str(r["question_text"] or "").strip()
        norm_q = _normalize_question_text(clean_q)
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

        conn = _get_connection(db_path)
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
                    # Idempotent migration: convert legacy 0.0..1.0 float resume_match_score rows to 1..10 integers.
                    conn.execute(
                        """
                        UPDATE jobs
                           SET resume_match_score = MAX(1, MIN(10, CAST(ROUND(resume_match_score * 10.0) AS INTEGER)))
                         WHERE resume_match_score IS NOT NULL
                           AND resume_match_score >= 0.0
                           AND resume_match_score < 1.0
                        """
                    )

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

