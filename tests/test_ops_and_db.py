from __future__ import annotations

import copy
import csv
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from resume_agent.core import config_loader
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.core import db
from resume_agent.core import ops_utils
from resume_agent.discovery import prefilter
from resume_agent.discovery import prep_queue


def _create_phase4_legacy_db(db_file: Path) -> tuple[int, int]:
    """
    Creates a legacy Phase 1-4 SQLite DB lacking Phase 5 lifecycle statuses/columns,
    pipeline_runs, company_overrides, and having NOT NULL on application_answers.job_db_id.
    """
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        with conn:
            conn.executescript(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY,
                    dedupe_key TEXT UNIQUE NOT NULL,
                    canonical_url TEXT,
                    company TEXT,
                    role TEXT,
                    job_id TEXT,
                    ats_type TEXT DEFAULT 'unknown' CHECK (
                        ats_type IN (
                            'greenhouse', 'lever', 'ashby', 'smartrecruiters',
                            'workday', 'icims', 'taleo', 'linkedin_easy_apply',
                            'linkedin_external', 'linkedin', 'custom', 'unknown'
                        )
                    ),
                    source TEXT,
                    raw_text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED',
                            'REJECTED_LLM', 'TAILORED', 'READY_FOR_REVIEW',
                            'SUBMITTED', 'FAILED', 'CLOSED_OR_SKIPPED'
                        )
                    ),
                    fit_score INTEGER,
                    fit_reason TEXT,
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
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE application_answers (
                    id INTEGER PRIMARY KEY,
                    job_db_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    question_text TEXT NOT NULL,
                    answer_text TEXT,
                    source TEXT CHECK (source IS NULL OR source IN ('vault', 'llm_draft', 'human')),
                    updated_at TEXT
                );

                CREATE TABLE job_events (
                    id INTEGER PRIMARY KEY,
                    job_db_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    old_status TEXT,
                    new_status TEXT NOT NULL CHECK (
                        new_status IN (
                            'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED',
                            'REJECTED_LLM', 'TAILORED', 'READY_FOR_REVIEW',
                            'SUBMITTED', 'FAILED', 'CLOSED_OR_SKIPPED'
                        )
                    ),
                    note TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX idx_jobs_status ON jobs(status);
                CREATE INDEX idx_jobs_company_role ON jobs(company, role);
                CREATE INDEX idx_job_events_job_id ON job_events(job_db_id);
                CREATE INDEX idx_app_answers_job_id ON application_answers(job_db_id);
                """
            )
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    dedupe_key, canonical_url, company, role, job_id,
                    ats_type, source, raw_text, status, fit_score,
                    applied_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "https://boards.greenhouse.io/legacy/jobs/42",
                    "https://boards.greenhouse.io/legacy/jobs/42",
                    "LegacyAI",
                    "ML Engineer",
                    "42",
                    "greenhouse",
                    "ats:greenhouse:legacy",
                    "LegacyAI ML Engineer role",
                    "SUBMITTED",
                    9,
                    "2026-10-01T12:00:00+00:00",
                    "2026-10-01T10:00:00+00:00",
                    "2026-10-01T12:00:00+00:00",
                ),
            )
            jid = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (jid, None, "SUBMITTED", "Legacy submit", "2026-10-01T12:00:00+00:00"),
            )
            ans_cur = conn.execute(
                """
                INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (jid, "Why LegacyAI?", "Strong alignment.", "human", "2026-10-01T12:00:00+00:00"),
            )
            return jid, int(ans_cur.lastrowid)
    finally:
        conn.close()


def _sample_filter_profile(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "target_role_summary": "Early-career AI/ML Engineer roles.",
        "title_include": ["engineer", "scientist"],
        "title_exclude": ["director", "staff"],
        "keywords_any": ["python", "pytorch", "sql"],
        "min_keyword_matches": 2,
        "keywords_exclude": ["clearance"],
        "max_years_experience": 4,
        "allowed_locations": ["Toronto", "Remote"],
        "blocked_companies": ["BadCorp"],
        "preferred_companies": ["DreamLab"],
        "min_llm_fit_score": 6,
        "custom_llm_notes": "Highlight PyTorch.",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. operations.yaml & config_loader validation
# ---------------------------------------------------------------------------


def test_operations_config_loading_defaults_and_validation(tmp_path: Path):
    ops_template = Path(__file__).resolve().parent.parent / "templates" / "config" / "settings.example.yaml"
    cfg = config_loader.load_operations_config(ops_template)
    assert cfg == config_loader.load_operations(ops_template)
    assert cfg["pipeline"]["max_tailor_per_run"] == 5
    assert cfg["lifecycle"]["ghosted_after_days"] == 30
    assert cfg["maintenance"]["backup_keep_count"] == 14
    assert cfg["scheduler"]["run_time"] == "08:00"

    # missing_ok=True returns backward-compatible defaults without touching disk
    missing = tmp_path / "missing_ops.yaml"
    defaults = config_loader.load_operations_config(missing, missing_ok=True)
    assert defaults["pipeline"]["max_tailor_per_run"] == 5
    assert defaults["maintenance"]["log_backup_count"] == 5
    assert not missing.exists()

    # missing_ok=False raises ConfigValidationError
    with pytest.raises(ConfigValidationError, match="not found"):
        config_loader.load_operations_config(missing, missing_ok=False)

    # Partial dict populates omitted sections/keys cleanly
    partial = config_loader.validate_operations_data({"pipeline": {"max_tailor_per_run": 5}})
    assert partial["pipeline"]["max_tailor_per_run"] == 5
    assert partial["pipeline"]["tailor_timeout_sec"] == 900
    assert partial["scheduler"]["task_name"] == "ResumeAgentDailyPipeline"

    # Reject bools for int/number fields
    bad_bool = copy.deepcopy(cfg)
    bad_bool["pipeline"]["max_tailor_per_run"] = True
    with pytest.raises(ConfigValidationError, match="max_tailor_per_run"):
        config_loader.validate_operations_data(bad_bool)

    bad_timeout_bool = copy.deepcopy(cfg)
    bad_timeout_bool["pipeline"]["tailor_timeout_sec"] = False
    with pytest.raises(ConfigValidationError, match="tailor_timeout_sec"):
        config_loader.validate_operations_data(bad_timeout_bool)

    # Reject non-positive caps/days/bytes/workers and negative log_backup_count
    bad_zero = copy.deepcopy(cfg)
    bad_zero["lifecycle"]["stale_review_days"] = 0
    with pytest.raises(ConfigValidationError, match="stale_review_days"):
        config_loader.validate_operations_data(bad_zero)

    bad_neg_backup = copy.deepcopy(cfg)
    bad_neg_backup["maintenance"]["log_backup_count"] = -1
    with pytest.raises(ConfigValidationError, match="log_backup_count"):
        config_loader.validate_operations_data(bad_neg_backup)

    # Zero log_backup_count is allowed (non-negative int)
    zero_backup = copy.deepcopy(cfg)
    zero_backup["maintenance"]["log_backup_count"] = 0
    assert config_loader.validate_operations_data(zero_backup)["maintenance"]["log_backup_count"] == 0

    # Reject bad 24h HH:MM run_time and empty string paths
    for invalid_time in ("8:00", "24:00", "12:60", "08:00 AM", ""):
        bad_time = copy.deepcopy(cfg)
        bad_time["scheduler"]["run_time"] = invalid_time
        with pytest.raises(ConfigValidationError, match="run_time"):
            config_loader.validate_operations_data(bad_time)

    bad_path = copy.deepcopy(cfg)
    bad_path["pipeline"]["lockfile_path"] = "   "
    with pytest.raises(ConfigValidationError, match="lockfile_path"):
        config_loader.validate_operations_data(bad_path)


# ---------------------------------------------------------------------------
# 2. Idempotent DB migrations (legacy Phase 4 -> Phase 5)
# ---------------------------------------------------------------------------


def test_phase5_db_migration_idempotent_and_nullable_answers(tmp_path: Path):
    db_file = tmp_path / "legacy_phase4.db"
    jid, ans_id = _create_phase4_legacy_db(db_file)

    # Run init_db twice to verify idempotency
    db.init_db(db_file)
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        job_cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        assert {"follow_up_at", "interview_stage", "outcome_notes"}.issubset(job_cols)

        aa_cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(application_answers)").fetchall()}
        assert aa_cols["job_db_id"]["notnull"] == 0

        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"pipeline_runs", "company_overrides"}.issubset(tables)

        indexes = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {"idx_jobs_status", "idx_jobs_company_role", "idx_job_events_job_id", "idx_app_answers_job_id"}.issubset(indexes)

        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        # Existing job and answer rows survived intact
        ans_row = conn.execute("SELECT * FROM application_answers WHERE id = ?", (ans_id,)).fetchone()
        assert ans_row is not None
        assert ans_row["job_db_id"] == jid
        assert ans_row["answer_text"] == "Strong alignment."
    finally:
        conn.close()

    # Migrated DB accepts all new lifecycle statuses and standalone Answer Vault rows
    detail = db.update_job_lifecycle(
        jid,
        status="INTERVIEWING",
        follow_up_at="2026-12-01",
        interview_stage="Onsite",
        outcome_notes="3 rounds scheduled",
        note="Moved to onsite",
        db_path=db_file,
    )
    assert detail["status"] == "INTERVIEWING"
    assert detail["follow_up_at"] == "2026-12-01"
    assert detail["interview_stage"] == "Onsite"

    vault_row = db.create_reusable_answer(
        "Tell us about yourself?",
        "ML Engineer focused on production PyTorch systems.",
        db_path=db_file,
    )
    assert vault_row["job_db_id"] is None


# ---------------------------------------------------------------------------
# 3. Lifecycle updates, CSV export & export_csv alias
# ---------------------------------------------------------------------------


def test_update_job_lifecycle_validation_clearing_and_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "lifecycle.db"
    expected_csv = tmp_path / "batch_summary.csv"

    jid, _ = db.upsert_job(
        raw_text="AI Engineer at Orbit",
        canonical_url="https://jobs.lever.co/orbit/1",
        company="Orbit",
        role="AI Engineer",
        ats_type="lever",
        status="TAILORED",
        db_path=db_file,
    )

    with pytest.raises(KeyError):
        db.update_job_lifecycle(9999, status="SCREENING", db_path=db_file)
    with pytest.raises(ValueError):
        db.update_job_lifecycle(jid, status="INVALID_STATUS", db_path=db_file)
    for bad_date in ("2026-1-5", "2026-02-30", "not-a-date"):
        with pytest.raises(ValueError):
            db.update_job_lifecycle(jid, follow_up_at=bad_date, db_path=db_file)

    # Transition to SUBMITTED sets applied_at when empty
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-10T10:00:00+00:00")
    d1 = db.update_job_lifecycle(
        jid,
        status="SUBMITTED",
        follow_up_at="2026-11-20",
        interview_stage="  Recruiter Screen  ",
        outcome_notes="  Referred by alumni  ",
        note="Submitted via portal",
        db_path=db_file,
    )
    assert d1["status"] == "SUBMITTED"
    assert d1["applied_at"] == "2026-11-10T10:00:00+00:00"
    assert d1["follow_up_at"] == "2026-11-20"
    assert d1["interview_stage"] == "Recruiter Screen"
    assert d1["outcome_notes"] == "Referred by alumni"

    # Partial update with None keeps existing fields; "" clears to None
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-15T10:00:00+00:00")
    d2 = db.update_job_lifecycle(
        jid,
        status="SCREENING",
        follow_up_at="",
        interview_stage=None,
        outcome_notes="",
        db_path=db_file,
    )
    assert d2["status"] == "SCREENING"
    assert d2["applied_at"] == "2026-11-10T10:00:00+00:00"
    assert d2["follow_up_at"] is None
    assert d2["interview_stage"] == "Recruiter Screen"
    assert d2["outcome_notes"] is None

    # CSV refreshed automatically with new columns; export_csv alias matches export_summary_csv
    assert db.export_csv is db.export_summary_csv
    assert expected_csv.exists()
    with open(expected_csv, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == db.CSV_HEADERS
        assert {"Follow_Up_At", "Interview_Stage", "Outcome_Notes"}.issubset(set(reader.fieldnames or ()))
        rows = list(reader)
    assert len(rows) == 1
    assert rows[0]["Status"] == "SCREENING"
    assert rows[0]["Interview_Stage"] == "Recruiter Screen"
    assert rows[0]["Follow_Up_At"] == ""


# ---------------------------------------------------------------------------
# 4. company_overrides & prefilter.py merging/precedence
# ---------------------------------------------------------------------------


def test_company_overrides_and_prefilter_precedence(tmp_path: Path):
    db_file = tmp_path / "overrides.db"
    filters_file = tmp_path / "filters.yaml"
    cfg = {
        "active_profile": "default",
        "profiles": {"default": _sample_filter_profile()},
    }
    filters_file.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    # Dry-run safety: when db_path does not exist, load_effective_filter_profile must NOT create it
    nonexistent_db = tmp_path / "never_created.db"
    prof_name, eff = prefilter.load_effective_filter_profile(filters_file, db_path=nonexistent_db)
    assert prof_name == "default"
    assert eff["blocked_companies"] == ["BadCorp"]
    assert eff["preferred_companies"] == ["DreamLab"]
    assert not nonexistent_db.exists()

    # Upsert conflicting overrides: block DreamLab, prefer BadCorp
    ov1 = db.upsert_company_override("DreamLab Inc.", "blocked", reason="Hiring freeze", db_path=db_file)
    assert ov1["company_normalized"] == "dreamlab"
    assert ov1["rule"] == "blocked"
    ov2 = db.upsert_company_override("BadCorp", "preferred", reason="New team", db_path=db_file)
    assert ov2["company_normalized"] == "badcorp"

    assert len(db.list_company_overrides(db_path=db_file)) == 2
    assert [o["company_normalized"] for o in db.list_company_overrides(rule="blocked", db_path=db_file)] == ["dreamlab"]

    # By default, load_effective_filter_profile uses filters.yaml as single source of truth
    raw_yaml_before = filters_file.read_text(encoding="utf-8")
    _, default_eff = prefilter.load_effective_filter_profile(filters_file, db_path=db_file)
    assert "DreamLab" in default_eff["preferred_companies"]
    assert "BadCorp" in default_eff["blocked_companies"]

    # Explicit include_db_overrides=True applies SQLite precedence in-memory without mutating YAML
    _, merged = prefilter.load_effective_filter_profile(
        filters_file, db_path=db_file, include_db_overrides=True
    )
    assert filters_file.read_text(encoding="utf-8") == raw_yaml_before
    assert "DreamLab" not in merged["preferred_companies"]
    assert any("dreamlab" in c.lower() for c in merged["blocked_companies"])
    assert "BadCorp" not in merged["blocked_companies"]
    assert "BadCorp" in merged["preferred_companies"]

    # run_prefilter uses merged overrides
    j_dream, _ = db.upsert_job(
        raw_text="Company: DreamLab\nRole: AI Engineer\nPython and PyTorch in Toronto.",
        company="DreamLab",
        role="AI Engineer",
        db_path=db_file,
    )
    j_bad, _ = db.upsert_job(
        raw_text="Company: BadCorp\nRole: Research Scientist\nRemote in Zurich.",
        company="BadCorp",
        role="Research Scientist",
        db_path=db_file,
    )
    stats = prefilter.run_prefilter(db_path=db_file, filters_path=filters_file, include_db_overrides=True)
    assert stats["evaluated"] == 2
    assert db.get_job(j_dream, db_path=db_file)["status"] == "REJECTED_RULES"
    assert db.get_job(j_bad, db_path=db_file)["status"] == "PREFILTER_PASSED"

    assert db.delete_company_override("DreamLab, LLC", db_path=db_file) is True
    assert db.delete_company_override("DreamLab", db_path=db_file) is False


# ---------------------------------------------------------------------------
# 5. prep_queue.stage_passed_jobs(job_ids=...)
# ---------------------------------------------------------------------------


def test_stage_passed_jobs_with_job_ids_filter_and_empty_list(tmp_path: Path):
    db_file = tmp_path / "stage.db"
    queue_dir = tmp_path / "queue"
    filters_file = tmp_path / "filters.yaml"
    filters_file.write_text(
        yaml.safe_dump({"active_profile": "default", "profiles": {"default": _sample_filter_profile()}}),
        encoding="utf-8",
    )

    j1, _ = db.upsert_job(raw_text="Job 1 JD", canonical_url="https://example.com/1", status="PREFILTER_PASSED", db_path=db_file)
    j2, _ = db.upsert_job(raw_text="Job 2 JD", canonical_url="https://example.com/2", status="PREFILTER_PASSED", db_path=db_file)
    j3, _ = db.upsert_job(raw_text="Job 3 JD", canonical_url="https://example.com/3", status="DISCOVERED", db_path=db_file)

    # Empty list -> 0 job files staged, filter_context.txt still written
    staged_empty = prep_queue.stage_passed_jobs(
        db_path=db_file,
        queue_dir=queue_dir,
        filters_path=filters_file,
        job_ids=[],
    )
    assert staged_empty == 0
    assert (queue_dir / "filter_context.txt").exists()
    assert list(queue_dir.glob("job_*.txt")) == []

    # Subset + non-passed ID ignored + duplicates collapsed in caller order
    staged_sub = prep_queue.stage_passed_jobs(
        db_path=db_file,
        queue_dir=queue_dir,
        filters_path=filters_file,
        job_ids=[j2, j3, j2],
    )
    assert staged_sub == 1
    assert (queue_dir / f"job_{j2}.txt").exists()
    assert not (queue_dir / f"job_{j1}.txt").exists()
    assert not (queue_dir / f"job_{j3}.txt").exists()


# ---------------------------------------------------------------------------
# 6. Funnel analytics, attention items, and auto_mark_ghosted
# ---------------------------------------------------------------------------


def test_get_funnel_analytics_cumulative_and_breakdowns(tmp_path: Path):
    db_file = tmp_path / "analytics.db"
    empty = db.get_funnel_analytics(db_path=db_file)
    assert empty["total_jobs"] == 0
    assert empty["funnel_counts"]["DISCOVERED"] == 0
    assert empty["fit_score_buckets"]["8-10"]["interview_rate_pct"] == 0.0

    def _mk(suffix: str, ats: str, src: str, status: str, fit: int | None, applied_at: str | None = None) -> int:
        jid, _ = db.upsert_job(
            raw_text=f"JD {suffix}",
            canonical_url=f"https://example.com/{suffix}",
            ats_type=ats,
            source=src,
            status="DISCOVERED",
            db_path=db_file,
        )
        if status != "DISCOVERED":
            if status in ("SUBMITTED", "SCREENING", "INTERVIEWING", "OFFER"):
                db.update_tailoring_result(jid, status="TAILORED", fit_score=fit, db_path=db_file)
                db.update_job_lifecycle(jid, status="SUBMITTED", db_path=db_file)
                if status != "SUBMITTED":
                    db.update_job_lifecycle(jid, status=status, db_path=db_file)
            else:
                db.update_tailoring_result(jid, status=status, fit_score=fit, db_path=db_file)
        if applied_at:
            conn = db.get_connection(db_file)
            try:
                with conn:
                    conn.execute("UPDATE jobs SET applied_at = ? WHERE id = ?", (applied_at, jid))
            finally:
                conn.close()
        return jid

    _mk("1", "greenhouse", "ats:greenhouse:a", "REJECTED_RULES", None)
    _mk("2", "greenhouse", "ats:greenhouse:b", "REJECTED_LLM", 4)
    _mk("3", "lever", "jobspy:ml", "TAILORED", 7)
    _mk("4", "ashby", "manual", "SUBMITTED", 8)
    j_int_rej = _mk("5", "greenhouse", "ats:greenhouse:c", "INTERVIEWING", 9)
    db.update_job_lifecycle(j_int_rej, status="REJECTED", note="Final round reject", db_path=db_file)
    _mk("6", "lever", "jobspy:ai", "OFFER", 10)

    analytics = db.get_funnel_analytics(db_path=db_file)
    assert analytics["total_jobs"] == 6
    fc = analytics["funnel_counts"]
    assert fc == {
        "DISCOVERED": 6,
        "PREFILTER_PASSED": 5,  # excludes REJECTED_RULES
        "AI_FILTER_PASSED": 4,  # j3, j4, j5, j6
        "TAILORED": 4,          # j3, j4, j5, j6
        "SUBMITTED": 3,         # j4, j5, j6
        "SCREENING": 2,         # j5, j6
        "INTERVIEWING": 2,      # j5 (via history!), j6
        "OFFER": 1,             # j6
    }
    assert len(analytics["funnel_stages"]) == 8
    assert analytics["by_ats"]["greenhouse"]["total"] == 3
    assert analytics["by_ats"]["greenhouse"]["interviewing"] == 1
    assert analytics["by_source"]["ats"]["total"] == 3
    assert analytics["by_source"]["jobspy"]["offer"] == 1
    assert analytics["by_source"]["manual"]["submitted"] == 1
    assert analytics["fit_score_buckets"]["8-10"]["total"] == 3
    assert analytics["fit_score_buckets"]["8-10"]["submitted"] == 3
    assert analytics["fit_score_buckets"]["8-10"]["interviewing"] == 2
    assert analytics["fit_score_buckets"]["8-10"]["interview_rate_pct"] == 66.7


def test_attention_items_and_auto_mark_ghosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "attention.db"
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-26T12:00:00+00:00")

    j_expiring, _ = db.upsert_job(raw_text="Expiring Tailored", canonical_url="https://ex.com/1", status="TAILORED", db_path=db_file)
    j_fresh_tailored, _ = db.upsert_job(raw_text="Fresh Tailored", canonical_url="https://ex.com/2", status="READY_FOR_REVIEW", db_path=db_file)
    j_due_date, _ = db.upsert_job(raw_text="Due Followup Date", canonical_url="https://ex.com/3", status="SCREENING", db_path=db_file)
    j_future_date, _ = db.upsert_job(raw_text="Future Followup Date", canonical_url="https://ex.com/4", status="SUBMITTED", db_path=db_file)
    j_stale_sub, _ = db.upsert_job(raw_text="Stale Submitted", canonical_url="https://ex.com/5", status="SUBMITTED", db_path=db_file)
    j_ghost_cand, _ = db.upsert_job(raw_text="Ghost Candidate", canonical_url="https://ex.com/6", status="SUBMITTED", db_path=db_file)
    j_recent_event, _ = db.upsert_job(raw_text="Old Apply Recent Event", canonical_url="https://ex.com/7", status="SUBMITTED", db_path=db_file)

    db.upsert_application_answer(j_expiring, "Unanswered job Q?", None, source="human", db_path=db_file)
    # Standalone vault answer must not inflate pending_unanswered even if manually nulled
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute("UPDATE jobs SET updated_at = '2026-11-10T12:00:00+00:00' WHERE id = ?", (j_expiring,))
            conn.execute("UPDATE jobs SET updated_at = '2026-11-24T12:00:00+00:00' WHERE id = ?", (j_fresh_tailored,))
            conn.execute(
                "UPDATE jobs SET follow_up_at = '2026-11-26', updated_at = '2026-11-25T12:00:00+00:00' WHERE id = ?",
                (j_due_date,),
            )
            conn.execute(
                "UPDATE jobs SET follow_up_at = '2026-12-05', applied_at = '2026-10-01T12:00:00+00:00', updated_at = '2026-10-01T12:00:00+00:00' WHERE id = ?",
                (j_future_date,),
            )
            conn.execute(
                "UPDATE jobs SET applied_at = '2026-11-12T12:00:00+00:00', updated_at = '2026-11-12T12:00:00+00:00' WHERE id = ?",
                (j_stale_sub,),
            )
            conn.execute(
                "UPDATE jobs SET applied_at = '2026-10-15T12:00:00+00:00', updated_at = '2026-10-15T12:00:00+00:00', created_at = '2026-10-15T12:00:00+00:00' WHERE id = ?",
                (j_ghost_cand,),
            )
            conn.execute(
                "UPDATE job_events SET created_at = '2026-10-15T12:00:00+00:00' WHERE job_db_id = ?",
                (j_ghost_cand,),
            )
            conn.execute(
                "UPDATE jobs SET applied_at = '2026-10-15T12:00:00+00:00', updated_at = '2026-11-20T12:00:00+00:00' WHERE id = ?",
                (j_recent_event,),
            )
            conn.execute(
                "INSERT INTO application_answers (job_db_id, question_text, answer_text, source) VALUES (NULL, 'Standalone blank', '', 'human')"
            )
    finally:
        conn.close()

    attn = db.get_attention_items(stale_review_days=7, followup_after_days=10, db_path=db_file)
    assert [j["id"] for j in attn["expiring_tailored"]] == [j_expiring]
    assert {j["id"] for j in attn["followups_due"]} == {j_due_date, j_stale_sub, j_ghost_cand}
    assert j_future_date not in {j["id"] for j in attn["followups_due"]}
    assert attn["pending_unanswered"] == 1
    assert db.get_dashboard_summary(db_path=db_file)["unanswered_questions_count"] == 1
    assert len(db.get_jobs_with_unanswered_questions(db_path=db_file)) == 1

    # Dry-run finds j_ghost_cand (and j_future_date if old & no recent event -> check both!)
    # Wait: j_future_date only has its initial insert event from 2026-11-26, so let's verify exact behavior:
    dry_ids = db.auto_mark_ghosted(ghosted_after_days=30, dry_run=True, db_path=db_file)
    assert dry_ids == [j_ghost_cand]
    assert db.get_job(j_ghost_cand, db_path=db_file)["status"] == "SUBMITTED"

    live_ids = db.auto_mark_ghosted(ghosted_after_days=30, dry_run=False, db_path=db_file)
    assert live_ids == [j_ghost_cand]
    assert db.get_job(j_ghost_cand, db_path=db_file)["status"] == "GHOSTED"
    events = db.fetch_job_events(j_ghost_cand, db_path=db_file)
    assert events[-1]["new_status"] == "GHOSTED"
    assert events[-1]["note"] == "auto_ghosted"


# ---------------------------------------------------------------------------
# 7. Answer Vault CRUD + compatibility + pipeline_runs
# ---------------------------------------------------------------------------


def test_answer_vault_crud_and_reuse_compatibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "vault.db"

    with pytest.raises(ValueError):
        db.create_reusable_answer("", "Valid", db_path=db_file)
    with pytest.raises(ValueError):
        db.create_reusable_answer("Why us?", "FILL_ME", db_path=db_file)
    with pytest.raises(ValueError):
        db.create_reusable_answer("Why us?", "PAUSE_FOR_HUMAN", db_path=db_file)

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-26T01:00:00+00:00")
    v1 = db.create_reusable_answer("Work Authorization? *", "Canadian Citizen", db_path=db_file)
    assert v1["job_db_id"] is None

    # Upserts standalone row by normalized question text
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-26T02:00:00+00:00")
    v1_upd = db.create_reusable_answer("  work  authorization? ", "Authorized in Canada & US", db_path=db_file)
    assert v1_upd["id"] == v1["id"]

    jid, _ = db.upsert_job(raw_text="ML Engineer", canonical_url="https://ex.com/job1", company="Cohere", role="ML Eng", db_path=db_file)
    db.upsert_application_answer(jid, "Why Cohere?", "Love LLM evals.", source="human", db_path=db_file)
    db.upsert_application_answer(jid, "Draft Q?", "Drafted text", source="llm_draft", db_path=db_file)
    db.upsert_application_answer(jid, "Blank Q?", "FILL_ME", source="human", db_path=db_file)

    # list_reusable_answers returns human/vault non-sentinel rows with LEFT JOIN metadata & search
    all_reusable = db.list_reusable_answers(db_path=db_file)
    assert len(all_reusable) == 2
    assert any(r["company"] == "Cohere" and r["role"] == "ML Eng" for r in all_reusable)
    assert any(r["job_db_id"] is None and r["answer_text"] == "Authorized in Canada & US" for r in all_reusable)

    searched = db.list_reusable_answers(search="COHERE", db_path=db_file)
    assert len(searched) == 1 and searched[0]["question_text"] == "Why Cohere?"

    # Compatible with find_reusable_answer and find_similar_human_answers when job_db_id is None
    assert db.find_reusable_answer("work authorization?", db_path=db_file) == "Authorized in Canada & US"
    sim = db.find_similar_human_answers("Work authorization status?", min_ratio=0.7, db_path=db_file)
    assert len(sim) == 1
    assert sim[0]["job_db_id"] is None
    assert sim[0]["answer_text"] == "Authorized in Canada & US"

    assert db.delete_reusable_answer(v1["id"], db_path=db_file) is True
    assert db.delete_reusable_answer(v1["id"], db_path=db_file) is False


def test_pipeline_runs_lifecycle(tmp_path: Path):
    db_file = tmp_path / "runs.db"
    with pytest.raises(ValueError):
        db.start_pipeline_run(trigger="cron", db_path=db_file)

    r1 = db.start_pipeline_run(trigger="scheduled", profile_name="default", notes="Morning run", db_path=db_file)
    r2 = db.start_pipeline_run(trigger="manual", profile_name="alt", db_path=db_file)

    finished = db.finish_pipeline_run(
        r1,
        status="partial",
        discovered_count=40,
        prefilter_passed_count=12,
        tailored_count=10,
        drafted_count=8,
        stale_closed_count=2,
        error_count=1,
        digest_path="data/digests/2026-11-26.md",
        db_path=db_file,
    )
    assert finished["status"] == "partial"
    assert finished["tailored_count"] == 10
    assert finished["notes"] == "Morning run"
    assert finished["finished_at"] is not None

    with pytest.raises(KeyError):
        db.finish_pipeline_run(9999, db_path=db_file)

    runs = db.list_pipeline_runs(limit=10, db_path=db_file)
    assert [r["id"] for r in runs] == [r2, r1]
    assert runs[0]["status"] == "running"


# ---------------------------------------------------------------------------
# 8. ops_utils: PipelineLock, backup_database, get_pipeline_logger
# ---------------------------------------------------------------------------


def test_pipeline_lock_contention_and_stale_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lock_file = tmp_path / "locks" / "pipeline.lock"

    # Normal acquire/release via context manager
    with ops_utils.PipelineLock(lock_file) as lock:
        assert lock_file.exists()
        payload = json.loads(lock_file.read_text(encoding="utf-8"))
        assert payload["pid"] == os.getpid()
        assert isinstance(payload["started_at"], str)

        # Contention against active PID raises PipelineAlreadyRunningError
        with pytest.raises(ops_utils.PipelineAlreadyRunningError) as exc_info:
            ops_utils.PipelineLock(lock_file).acquire()
        assert exc_info.value.pid == os.getpid()
        assert exc_info.value.lock_path == lock_file
    assert not lock_file.exists()

    # Stale PID recovery (mock dead PID)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(json.dumps({"pid": 999999, "started_at": "2026-01-01T00:00:00+00:00"}), encoding="utf-8")
    monkeypatch.setattr(ops_utils, "is_pid_alive", lambda pid: pid == os.getpid())
    with ops_utils.PipelineLock(lock_file):
        recovered = json.loads(lock_file.read_text(encoding="utf-8"))
        assert recovered["pid"] == os.getpid()
    assert not lock_file.exists()

    # Corrupt JSON lockfile recovery
    lock_file.write_text("{corrupt json", encoding="utf-8")
    with ops_utils.PipelineLock(lock_file):
        assert json.loads(lock_file.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert not lock_file.exists()


def test_backup_database_atomic_and_retention_pruning(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    backup_dir = tmp_path / "backups"

    with pytest.raises(FileNotFoundError):
        ops_utils.backup_database(db_file, backup_dir)

    jid, _ = db.upsert_job(
        raw_text="ML Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="ML Engineer",
        db_path=db_file,
    )

    created: list[Path] = []
    for idx in range(4):
        b_path = ops_utils.backup_database(db_file, backup_dir, keep_count=2)
        assert b_path.exists()
        assert b_path.name.startswith("jobs_") and b_path.suffix == ".db"
        created.append(b_path)
        time.sleep(0.02)

    remaining = sorted(backup_dir.glob("jobs_*.db"))
    assert len(remaining) == 2
    assert set(remaining) == set(created[-2:])

    # Verify backup passes integrity_check and retains data
    conn = sqlite3.connect(str(remaining[-1]))
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        row = conn.execute("SELECT company FROM jobs WHERE id = ?", (jid,)).fetchone()
        assert row is not None and row[0] == "Acme"
    finally:
        conn.close()


def test_get_pipeline_logger_no_duplicate_handlers_and_clean_rotation(tmp_path: Path):
    log_dir1 = tmp_path / "logs1"
    log_dir2 = tmp_path / "logs2"
    logger_name = "test_phase5_pipeline_logger"

    lg1 = ops_utils.get_pipeline_logger(name=logger_name, log_dir=log_dir1, max_bytes=4096, backup_count=2)
    count_after_first = len(lg1.handlers)
    lg2 = ops_utils.get_pipeline_logger(name=logger_name, log_dir=log_dir1, max_bytes=4096, backup_count=2)
    assert lg1 is lg2
    assert len(lg2.handlers) == count_after_first

    lg2.info("Phase 5 UTF-8 check: café")
    log_text = (log_dir1 / "pipeline.log").read_text(encoding="utf-8")
    assert "Phase 5 UTF-8 check: café" in log_text

    # Switching log_dir closes old handler cleanly and logs to new directory
    lg3 = ops_utils.get_pipeline_logger(name=logger_name, log_dir=log_dir2, max_bytes=4096, backup_count=2)
    lg3.info("Switched dir")
    assert "Switched dir" in (log_dir2 / "pipeline.log").read_text(encoding="utf-8")
    for h in list(lg3.handlers):
        lg3.removeHandler(h)
        h.close()


# ---------------------------------------------------------------------------
# 9. Follow-Ups Due non-terminal / normalized local-today & production models
# ---------------------------------------------------------------------------


def test_attention_items_non_terminal_followups_normalized_dates_and_local_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_file = tmp_path / "followups_regression.db"
    # Simulate 2026-11-29T02:00:00+00:00 UTC while local today is 2026-11-28
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-29T02:00:00+00:00")
    monkeypatch.setattr(db, "local_today_iso", lambda: "2026-11-28")

    # Non-terminal statuses with explicit follow_up_at <= local today MUST appear
    j_ready_past, _ = db.upsert_job(
        raw_text="Ready past follow-up",
        canonical_url="https://ex.com/r1",
        status="READY_FOR_REVIEW",
        db_path=db_file,
    )
    j_tailored_today, _ = db.upsert_job(
        raw_text="Tailored due local today",
        canonical_url="https://ex.com/r2",
        status="TAILORED",
        db_path=db_file,
    )
    j_tailored_utc_tomorrow, _ = db.upsert_job(
        raw_text="Tailored due tomorrow local (today UTC)",
        canonical_url="https://ex.com/r3",
        status="TAILORED",
        db_path=db_file,
    )
    j_failed_unpadded, _ = db.upsert_job(
        raw_text="Failed with unpadded/timestamp follow-up",
        canonical_url="https://ex.com/r4",
        status="FAILED",
        db_path=db_file,
    )
    j_prefilter_iso_ts, _ = db.upsert_job(
        raw_text="Prefilter passed with ISO timestamp follow-up",
        canonical_url="https://ex.com/r5",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    # Stale non-submitted job WITHOUT explicit follow_up_at must NOT appear in followups_due
    j_stale_tailored_no_fu, _ = db.upsert_job(
        raw_text="Stale tailored without follow_up_at",
        canonical_url="https://ex.com/r6",
        status="TAILORED",
        db_path=db_file,
    )
    # Stale SUBMITTED job WITHOUT explicit follow_up_at MUST still appear via followup_after_days
    j_stale_submitted_auto, _ = db.upsert_job(
        raw_text="Stale submitted auto follow-up",
        canonical_url="https://ex.com/r7",
        status="SUBMITTED",
        db_path=db_file,
    )

    # Terminal statuses with past follow_up_at MUST all be excluded
    terminal_ids: list[int] = []
    for idx, term_status in enumerate(
        ("REJECTED", "GHOSTED", "CLOSED_OR_SKIPPED", "REJECTED_RULES", "REJECTED_LLM", "OFFER")
    ):
        tid, _ = db.upsert_job(
            raw_text=f"Terminal {term_status}",
            canonical_url=f"https://ex.com/term-{idx}",
            status=term_status,
            db_path=db_file,
        )
        terminal_ids.append(tid)

    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute("UPDATE jobs SET follow_up_at = '2026-11-27' WHERE id = ?", (j_ready_past,))
            conn.execute("UPDATE jobs SET follow_up_at = ' 2026-11-28 ' WHERE id = ?", (j_tailored_today,))
            conn.execute("UPDATE jobs SET follow_up_at = '2026-11-29' WHERE id = ?", (j_tailored_utc_tomorrow,))
            conn.execute("UPDATE jobs SET follow_up_at = '2026-5-3' WHERE id = ?", (j_failed_unpadded,))
            conn.execute(
                "UPDATE jobs SET follow_up_at = '2026-11-20T15:30:00Z' WHERE id = ?",
                (j_prefilter_iso_ts,),
            )
            conn.execute(
                "UPDATE jobs SET updated_at = '2026-10-01T12:00:00+00:00', created_at = '2026-10-01T12:00:00+00:00' WHERE id = ?",
                (j_stale_tailored_no_fu,),
            )
            conn.execute(
                "UPDATE jobs SET applied_at = '2026-11-10T12:00:00+00:00', updated_at = '2026-11-10T12:00:00+00:00' WHERE id = ?",
                (j_stale_submitted_auto,),
            )
            for tid in terminal_ids:
                conn.execute("UPDATE jobs SET follow_up_at = '2020-01-01' WHERE id = ?", (tid,))
    finally:
        conn.close()

    attn = db.get_attention_items(stale_review_days=7, followup_after_days=10, db_path=db_file)
    due_by_id = {j["id"]: j for j in attn["followups_due"]}

    assert set(due_by_id.keys()) == {
        j_ready_past,
        j_tailored_today,
        j_failed_unpadded,
        j_prefilter_iso_ts,
        j_stale_submitted_auto,
    }
    assert j_tailored_utc_tomorrow not in due_by_id
    assert j_stale_tailored_no_fu not in due_by_id
    for tid in terminal_ids:
        assert tid not in due_by_id

    # Dates are normalized to YYYY-MM-DD
    assert due_by_id[j_tailored_today]["follow_up_at"] == "2026-11-28"
    assert due_by_id[j_failed_unpadded]["follow_up_at"] == "2026-05-03"
    assert due_by_id[j_prefilter_iso_ts]["follow_up_at"] == "2026-11-20"


def test_production_model_tier_defaults(monkeypatch: pytest.MonkeyPatch):
    import importlib
    from resume_agent.tailoring import run_agent
    from resume_agent.apply import answer_drafter
    from resume_agent.apply.adapters.custom_ai import CustomAIAdapter
    from resume_agent.apply.llm_client import LLMClient

    monkeypatch.delenv("RESUME_AGENT_MODEL", raising=False)
    importlib.reload(run_agent)
    assert run_agent.DEFAULT_FIT_MODEL == "gemini-4-hydrogen-low"
    assert run_agent.DEFAULT_AGENT_MODEL == "gemini-4-hydrogen-low"
    assert run_agent.DEFAULT_TAILOR_FALLBACK_MODEL == "gemini-4-hydrogen-medium"

    ops_defaults = config_loader.validate_operations_data({})
    assert ops_defaults["pipeline"]["fit_model"] == "gemini-4-hydrogen-low"
    assert ops_defaults["pipeline"]["tailor_model"] == "gemini-4-hydrogen-low"
    assert ops_defaults["pipeline"]["tailor_fallback_model"] == "gemini-4-hydrogen-medium"

    apply_cfg = config_loader.load_apply_config()
    assert apply_cfg["answer_drafting"]["model"] == "gemini-4-hydrogen-low"
    assert apply_cfg["custom_site_assist"]["model"] == "gemini-4-hydrogen-low"

    # Omitted sections/keys also fall back to gemini-4-hydrogen-low
    minimal = copy.deepcopy(apply_cfg)
    del minimal["answer_drafting"]
    del minimal["custom_site_assist"]
    validated = config_loader.validate_apply_data(minimal)
    assert validated["answer_drafting"]["model"] == "gemini-4-hydrogen-low"
    assert validated["custom_site_assist"]["model"] == "gemini-4-hydrogen-low"

    assert answer_drafter._resolve_drafting_config({})["model"] == "gemini-4-hydrogen-low"
    assert LLMClient().model == "gemini-4-hydrogen-low"
    adapter = CustomAIAdapter(profile={}, apply_config={})
    assert adapter._get_llm_client().model == "gemini-4-hydrogen-low"


def test_fr102_vault_similarity_dedupe_job_lookup_and_open_unanswered_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "fr102.db"
    db.init_db(db_file)

    # 1. Vault rows (source='vault') are included in find_similar_human_answers
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-26T01:00:00+00:00")
    vault_row = db.create_reusable_answer(
        "Why do you want to work at our engineering team?",
        "I love building reliable ML systems.",
        source="vault",
        db_path=db_file,
    )
    sim = db.find_similar_human_answers(
        "Why do you want to work on our engineering team?",
        min_ratio=0.75,
        db_path=db_file,
    )
    assert len(sim) == 1
    assert sim[0]["source"] == "vault"
    assert sim[0]["answer_text"] == "I love building reliable ML systems."

    # 2. list_reusable_answers deduplicates identical (norm_q, answer_text) preferring job_db_id IS NULL
    j_open, _ = db.upsert_job(raw_text="Open SWE", canonical_url="https://ex.com/open", status="TAILORED", db_path=db_file)
    j_closed, _ = db.upsert_job(raw_text="Closed SWE", canonical_url="https://ex.com/closed", status="SUBMITTED", db_path=db_file)
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-26T03:00:00+00:00")
    db.upsert_application_answer(
        j_open,
        "Why do you want to work at our engineering team?",
        "I love building reliable ML systems.",
        source="vault",
        db_path=db_file,
    )
    listed = db.list_reusable_answers(db_path=db_file)
    matching_listed = [r for r in listed if r["answer_text"] == "I love building reliable ML systems."]
    assert len(matching_listed) == 1
    assert matching_listed[0]["id"] == vault_row["id"]
    assert matching_listed[0]["job_db_id"] is None

    # 3. find_answer_for_job_or_vault prioritizes human > vault > llm_draft on job, then vault fallback
    db.upsert_application_answer(j_open, "Custom Q1?", "Drafted Q1", source="llm_draft", db_path=db_file)
    assert db.find_answer_for_job_or_vault(j_open, "Custom Q1?", db_path=db_file) == ("Drafted Q1", "llm_draft")
    assert db.find_answer_for_job_or_vault(
        j_open,
        "Why do you want to work at our engineering team?",
        db_path=db_file,
    ) == ("I love building reliable ML systems.", "vault")
    assert db.find_answer_for_job_or_vault(j_open, "Unknown Q?", db_path=db_file) == (None, None)

    # 4. Unanswered queries & counts exclude closed/submitted jobs by default, include_answered works
    db.upsert_application_answer(j_open, "Open Unanswered?", None, source="human", db_path=db_file)
    db.upsert_application_answer(j_closed, "Closed Unanswered?", None, source="human", db_path=db_file)

    unanswered_open = db.get_jobs_with_unanswered_questions(db_path=db_file)
    assert [j["id"] for j in unanswered_open] == [j_open]
    assert len(unanswered_open[0]["unanswered_questions"]) == 1

    with_answered = db.get_jobs_with_unanswered_questions(include_answered=True, db_path=db_file)
    assert [j["id"] for j in with_answered] == [j_open]
    assert len(with_answered[0]["unanswered_questions"]) == 3

    summary = db.get_dashboard_summary(db_path=db_file)
    assert summary["jobs_with_unanswered_count"] == 1
    assert summary["unanswered_questions_count"] == 1

    attention = db.get_attention_items(db_path=db_file)
    assert attention["pending_unanswered"] == 1


def test_csv_formula_injection_init_db_cache_and_ops_digest_retention(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "cache_test.db"
    csv_file = tmp_path / "summary.csv"

    jid, _ = db.upsert_job(
        raw_text="JD",
        canonical_url="https://jobs.lever.co/evil/1",
        company="=CMD('calc')",
        role="+SUM(A1:A2)",
        job_id="@handle",
        ats_type="lever",
        db_path=db_file,
    )
    db.update_job_status(jid, "PREFILTER_PASSED", fit_reason="-notanumber", db_path=db_file)
    db.update_job_lifecycle(jid, outcome_notes="-42.5", db_path=db_file)
    db.export_summary_csv(csv_path=csv_file, db_path=db_file)

    raw_bytes = csv_file.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # utf-8-sig BOM
    with open(csv_file, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["Company"] == "'=CMD('calc')"
    assert rows[0]["Role"] == "'+SUM(A1:A2)"
    assert rows[0]["Job_ID"] == "'@handle"
    assert rows[0]["Reason"] == "'-notanumber"
    assert rows[0]["Outcome_Notes"] == "-42.5"

    # init_db cache skips redundant DDL, re-initializes if deleted, and never caches :memory:
    calls: list[str] = []
    orig_get_conn = db.get_connection

    def _spy_get_conn(path=db.DEFAULT_DB_PATH):
        calls.append(str(path))
        return orig_get_conn(path)

    monkeypatch.setattr(db, "get_connection", _spy_get_conn)
    db.init_db(db_file)
    assert calls == []  # cached from earlier calls
    db_file.unlink()
    db.init_db(db_file)
    assert len(calls) == 1  # re-initialized after deletion
    db.init_db(":memory:")
    db.init_db(":memory:")
    assert calls.count(":memory:") == 2  # never cached

    # operations.yaml digest_retention_days validation
    cfg_ok = config_loader.validate_operations_data({"maintenance": {"digest_retention_days": 14}})
    assert cfg_ok["maintenance"]["digest_retention_days"] == 14
    cfg_none = config_loader.validate_operations_data({"maintenance": {"digest_retention_days": None}})
    assert cfg_none["maintenance"]["digest_retention_days"] is None
    with pytest.raises(config_loader.ConfigValidationError):
        config_loader.validate_operations_data({"maintenance": {"digest_retention_days": 0}})


def test_dashboard_put_answer_rejects_empty_and_sentinels_and_maintenance_refreshes_csv(tmp_path: Path):
    from fastapi.testclient import TestClient
    from resume_agent.ops import dashboard, maintenance

    db_file = tmp_path / "dash.db"
    jid, _ = db.upsert_job(
        raw_text="JD",
        canonical_url="https://jobs.lever.co/dash/1",
        company="DashCo",
        role="SWE",
        ats_type="lever",
        status="SUBMITTED",
        db_path=db_file,
    )
    pool_row = db.upsert_pool_answer(
        "Why us?", "Initial answer", tag="Auto", db_path=db_file
    )
    ans_id = pool_row["id"]

    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(
        "safety:\n  never_auto_submit: true\nbrowser:\n  headless: false\n",
        encoding="utf-8",
    )
    app = dashboard.create_app(db_path=db_file, apply_config_path=apply_cfg_path)
    client = TestClient(app)

    for bad in ("", "   ", "FILL_ME", "PAUSE_FOR_HUMAN"):
        resp = client.put(f"/api/answer-pool/{ans_id}", json={"answer_text": bad})
        assert resp.status_code == 422

    # Maintenance auto-ghosting refreshes batch_summary.csv
    conn = db.get_connection(db_file)
    with conn:
        conn.execute(
            "UPDATE jobs SET applied_at = '2020-01-01T00:00:00+00:00', updated_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
            (jid,),
        )
        conn.execute(
            "UPDATE job_events SET created_at = '2020-01-01T00:00:00+00:00' WHERE job_db_id = ?",
            (jid,),
        )
    conn.close()

    ops_path = tmp_path / "operations.yaml"
    ops_path.write_text("lifecycle:\n  ghosted_after_days: 30\n", encoding="utf-8")
    res = maintenance.run_maintenance(
        mark_ghosted=True,
        db_path=db_file,
        operations_path=ops_path,
        dry_run=False,
    )
    assert res["ghosted"]["count"] == 1
    csv_file = tmp_path / "batch_summary.csv"
    assert csv_file.exists()
    with open(csv_file, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["Status"] == "GHOSTED"


def test_human_fill_short_vs_chunked_and_cap(monkeypatch: pytest.MonkeyPatch):
    from resume_agent.apply import browser

    typed_calls: list[tuple[str, Any]] = []
    sleeps: list[float] = []

    class _FakeTarget:
        def scroll_into_view_if_needed(self):
            pass

        def fill(self, val: str):
            pass

        def click(self):
            pass

        def press_sequentially(self, text: str, delay: int = 0):
            typed_calls.append((text, delay))

    class _FakeLocator:
        @property
        def first(self):
            return _FakeTarget()

    monkeypatch.setattr(browser.time, "sleep", lambda s: sleeps.append(s))

    # 1. Short text (<= 80 chars) types char-by-char
    short_text = "Jane Doe"
    browser.human_fill(_FakeLocator(), short_text, {"typing_delay_min_ms": 1, "typing_delay_max_ms": 1})
    assert [c[0] for c in typed_calls] == list(short_text)
    assert all(c[1] == 0 for c in typed_calls)

    # 2. Long text (> 80 chars) types in 16-char chunks and respects max_field_fill_ms
    typed_calls.clear()
    sleeps.clear()
    long_text = "A" * 100
    browser.human_fill(
        _FakeLocator(),
        long_text,
        {"field_pause_min_ms": 10, "field_pause_max_ms": 10, "max_field_fill_ms": 2500},
    )
    chunks = [c[0] for c in typed_calls]
    assert "".join(chunks) == long_text
    assert all(len(ch) <= 16 for ch in chunks)
    assert len(chunks) == 7  # ceil(100 / 16)
    assert all(c[1] == 0 for c in typed_calls)
    # 6 inter-chunk sleeps between 15-35ms + 1 post-field pause of 10ms
    assert len(sleeps) == 7
    assert all(0.015 <= s <= 0.035 for s in sleeps[:-1])

    # 3. max_field_fill_ms=0 skips all sleeps while still typing all chunks
    typed_calls.clear()
    sleeps.clear()
    browser.human_fill(_FakeLocator(), long_text, {"max_field_fill_ms": 0})
    assert "".join(c[0] for c in typed_calls) == long_text
    assert sleeps == []


def test_setup_scheduler_wake_catchup_command(tmp_path: Path, capsys):
    from resume_agent.ops import setup_scheduler

    ops_path = tmp_path / "operations.yaml"
    ops_path.write_text("scheduler:\n  task_name: TestWakeTask\n  run_time: '08:00'\n", encoding="utf-8")

    rc = setup_scheduler.main(["--print-command", "--operations-path", str(ops_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Set-ScheduledTask -TaskName 'TestWakeTask'" in out
    assert "-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries" in out

    recorded: list[list[str]] = []

    def _fake_runner(cmd, **kwargs):
        recorded.append(list(cmd))
        return type("Proc", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    res = setup_scheduler.run_scheduler_action(action="install", operations_path=ops_path, runner=_fake_runner)
    assert res["returncode"] == 0
    assert len(recorded) == 2
    assert recorded[0][0] == "schtasks.exe"
    assert recorded[1][0] == "powershell.exe"
    assert "-StartWhenAvailable" in recorded[1][-1]
