import builtins
import csv
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from resume_agent.core import db


def _create_phase1_db(db_file: Path) -> int:
    """Creates a Phase 1 SQLite database with the old CHECK constraint and FK children."""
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
                        ats_type IN ('greenhouse', 'lever', 'ashby', 'workday', 'linkedin', 'custom', 'unknown')
                    ),
                    source TEXT,
                    raw_text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED',
                            'REJECTED_LLM', 'TAILORED', 'READY_FOR_REVIEW',
                            'SUBMITTED', 'FAILED'
                        )
                    ),
                    fit_score INTEGER,
                    fit_reason TEXT,
                    tailored_tex_path TEXT,
                    tailored_pdf_path TEXT,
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
                            'SUBMITTED', 'FAILED'
                        )
                    ),
                    note TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX idx_jobs_status ON jobs(status);
                """
            )
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    dedupe_key, canonical_url, company, role, job_id,
                    ats_type, source, raw_text, status, fit_score, fit_reason,
                    tailored_tex_path, tailored_pdf_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "https://www.linkedin.com/jobs/view/12345",
                    "https://www.linkedin.com/jobs/view/12345",
                    "Acme Corp",
                    "Senior ML Engineer",
                    "12345",
                    "linkedin",
                    "jobs_txt",
                    "Senior ML Engineer at Acme Corp",
                    "TAILORED",
                    9,
                    "Strong PyTorch + LLM match",
                    "tailored_resumes/Acme_Senior_ML.tex",
                    "tailored_resumes/Acme_Senior_ML.pdf",
                    "2026-11-01T10:00:00+00:00",
                    "2026-11-01T10:05:00+00:00",
                ),
            )
            tailored_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tailored_id, None, "DISCOVERED", "Initial insert", "2026-11-01T10:00:00+00:00"),
            )
            conn.execute(
                """
                INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tailored_id, "DISCOVERED", "TAILORED", "Tailored resume", "2026-11-01T10:05:00+00:00"),
            )
            conn.execute(
                """
                INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tailored_id, "Work authorization?", "Authorized", "vault", "2026-11-01T10:05:00+00:00"),
            )
        return tailored_id
    finally:
        conn.close()


def test_phase1_migration_preserves_rows_fks_and_widens_check(tmp_path: Path):
    db_file = tmp_path / "phase1_jobs.db"
    tailored_id = _create_phase1_db(db_file)

    # Run migration twice to confirm idempotency
    db.init_db(db_file)
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        assert {
            "apply_url",
            "location",
            "workplace_type",
            "posted_at",
            "requires_login",
            "last_seen_at",
        }.issubset(cols)

        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "discovery_runs" in tables

        indexes = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {"idx_jobs_status", "idx_jobs_company_role"}.issubset(indexes)

        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()

    # Existing TAILORED row and its FK children survived intact
    row = db.get_job(tailored_id, db_path=db_file)
    assert row is not None
    assert row["status"] == "TAILORED"
    assert row["ats_type"] == "linkedin"
    assert row["fit_score"] == 9
    assert row["tailored_tex_path"] == "tailored_resumes/Acme_Senior_ML.tex"
    assert row["tailored_pdf_path"] == "tailored_resumes/Acme_Senior_ML.pdf"
    assert row["requires_login"] == 0

    events = db.fetch_job_events(tailored_id, db_path=db_file)
    assert [(e["old_status"], e["new_status"]) for e in events] == [
        (None, "DISCOVERED"),
        ("DISCOVERED", "TAILORED"),
    ]

    conn = db.get_connection(db_file)
    try:
        ans = conn.execute(
            "SELECT question_text, answer_text FROM application_answers WHERE job_db_id = ?",
            (tailored_id,),
        ).fetchall()
        assert len(ans) == 1
        assert ans[0]["answer_text"] == "Authorized"
    finally:
        conn.close()

    # Phase 2 ATS types pass the widened CHECK constraint
    sr_id, sr_new = db.upsert_job(
        raw_text="SmartRecruiters ML Role",
        canonical_url="https://jobs.smartrecruiters.com/Acme/123",
        company="Acme",
        role="ML Role",
        ats_type="smartrecruiters",
        db_path=db_file,
    )
    li_id, li_new = db.upsert_job(
        raw_text="LinkedIn Easy Apply Role",
        canonical_url="https://www.linkedin.com/jobs/view/99999",
        company="Beta",
        role="AI Engineer",
        ats_type="linkedin_easy_apply",
        requires_login=True,
        db_path=db_file,
    )
    assert sr_new is True and li_new is True
    assert db.get_job(sr_id, db_path=db_file)["ats_type"] == "smartrecruiters"
    li_row = db.get_job(li_id, db_path=db_file)
    assert li_row["ats_type"] == "linkedin_easy_apply"
    assert li_row["requires_login"] == 1


def test_normalize_url_fallback_strips_lever_params(monkeypatch: pytest.MonkeyPatch):
    real_import = builtins.__import__

    def _block_ats_classifier(name, *args, **kwargs):
        if name == "ats_classifier":
            raise ImportError("blocked for fallback test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_ats_classifier)

    raw = "HTTPS://Jobs.Lever.CO/acme/abc-123/?lever-origin=applied&lever-source=Indeed&utm_campaign=fall&keep=1#form"
    assert db.normalize_url(raw) == "https://jobs.lever.co/acme/abc-123?keep=1"


def test_repeat_dedupe_key_updates_last_seen_at_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T01:00:00+00:00")
    jid, is_new = db.upsert_job(
        raw_text="Original JD",
        canonical_url="https://boards.greenhouse.io/co/jobs/1",
        company="Cohere",
        role="Research Engineer",
        ats_type="greenhouse",
        source="ats_poller",
        db_path=db_file,
    )
    assert is_new is True
    db.update_tailoring_result(
        jid,
        status="TAILORED",
        fit_score=9,
        fit_reason="Great fit",
        tailored_tex_path="tailored_resumes/cohere.tex",
        tailored_pdf_path="tailored_resumes/cohere.pdf",
        db_path=db_file,
    )
    before = db.get_job(jid, db_path=db_file)
    assert before["last_seen_at"] == "2026-11-25T01:00:00+00:00"

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T06:00:00+00:00")
    jid2, is_new2 = db.upsert_job(
        raw_text="Modified JD that must not overwrite",
        canonical_url="https://boards.greenhouse.io/co/jobs/1?utm_source=x",
        company="Different Name",
        role="Different Role",
        ats_type="greenhouse",
        source="ats_poller",
        status="DISCOVERED",
        db_path=db_file,
    )
    assert jid2 == jid
    assert is_new2 is False

    after = db.get_job(jid, db_path=db_file)
    assert after["last_seen_at"] == "2026-11-25T06:00:00+00:00"
    assert after["updated_at"] == before["updated_at"]
    assert after["status"] == "TAILORED"
    assert after["fit_score"] == 9
    assert after["fit_reason"] == "Great fit"
    assert after["raw_text"] == "Original JD"
    assert after["company"] == "Cohere"
    assert after["role"] == "Research Engineer"
    assert after["tailored_pdf_path"] == "tailored_resumes/cohere.pdf"


def test_cross_board_soft_dedupe_and_backfill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "jobs.db"
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T01:00:00+00:00")

    ats_id, is_new = db.upsert_job(
        raw_text="Direct ATS ML Engineer JD",
        canonical_url="https://boards.greenhouse.io/acme/jobs/555",
        company="Acme Inc.",
        role="Machine Learning Engineer",
        ats_type="greenhouse",
        source="ats_poller",
        location=None,
        apply_url=None,
        db_path=db_file,
    )
    assert is_new is True
    db.update_tailoring_result(
        ats_id,
        status="TAILORED",
        fit_score=8,
        tailored_pdf_path="tailored_resumes/acme_ml.pdf",
        db_path=db_file,
    )

    # JobSpy aggregator finds the same role under "Acme, LLC" with location & apply_url
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T04:00:00+00:00")
    js_id, js_new = db.upsert_job(
        raw_text="Indeed copy of ML Engineer JD",
        canonical_url="https://ca.indeed.com/viewjob?jk=999888",
        company="Acme, LLC",
        role="Machine Learning Engineer",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        apply_url="https://boards.greenhouse.io/acme/jobs/555#app",
        db_path=db_file,
    )
    assert js_new is False
    assert js_id == ats_id

    row = db.get_job(ats_id, db_path=db_file)
    assert row["status"] == "TAILORED"
    assert row["fit_score"] == 8
    assert row["tailored_pdf_path"] == "tailored_resumes/acme_ml.pdf"
    assert row["last_seen_at"] == "2026-11-25T04:00:00+00:00"
    assert row["location"] == "Toronto, ON"
    assert row["apply_url"] == "https://boards.greenhouse.io/acme/jobs/555#app"

    # Subsequent match must not overwrite already populated location/apply_url
    js_id2, js_new2 = db.upsert_job(
        raw_text="Another board copy",
        canonical_url="https://www.linkedin.com/jobs/view/777",
        company="Acme Corp.",
        role="Machine Learning Engineer",
        ats_type="linkedin_external",
        source="jobspy:canada_ml_ai",
        location="Toronto, Ontario, Canada",
        apply_url="https://other.example/apply",
        db_path=db_file,
    )
    assert js_new2 is False
    assert js_id2 == ats_id
    row2 = db.get_job(ats_id, db_path=db_file)
    assert row2["location"] == "Toronto, ON"
    assert row2["apply_url"] == "https://boards.greenhouse.io/acme/jobs/555#app"

    # Different city in same country -> NOT a soft duplicate
    van_id, van_new = db.upsert_job(
        raw_text="Vancouver ML Engineer",
        canonical_url="https://ca.indeed.com/viewjob?jk=vancouver1",
        company="Acme",
        role="Machine Learning Engineer",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Vancouver, Canada",
        db_path=db_file,
    )
    assert van_new is True
    assert van_id != ats_id

    # Remote + Remote soft-dedupes cleanly
    rem_id1, rem_new1 = db.upsert_job(
        raw_text="Remote AI Scientist",
        canonical_url="https://jobs.ashbyhq.com/cohere/r1",
        company="Cohere",
        role="AI Scientist",
        ats_type="ashby",
        source="ats_poller",
        location="Remote",
        workplace_type="remote",
        db_path=db_file,
    )
    assert rem_new1 is True
    rem_id2, rem_new2 = db.upsert_job(
        raw_text="Remote AI Scientist LinkedIn",
        canonical_url="https://www.linkedin.com/jobs/view/r2",
        company="Cohere Inc.",
        role="AI Scientist",
        ats_type="linkedin_easy_apply",
        source="jobspy:remote_ai",
        location="Remote (Canada)",
        workplace_type="remote",
        requires_login=True,
        db_path=db_file,
    )
    assert rem_new2 is False
    assert rem_id2 == rem_id1


def test_soft_dedupe_respects_cutoff_and_toggle(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    old_id, _ = db.upsert_job(
        raw_text="Old ML Role",
        canonical_url="https://boards.greenhouse.io/oldco/jobs/1",
        company="OldCo",
        role="ML Engineer",
        ats_type="greenhouse",
        source="ats_poller",
        location="Toronto, ON",
        db_path=db_file,
    )
    old_ts = (datetime.now(timezone.utc) - timedelta(days=90)).replace(microsecond=0).isoformat()
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (old_ts, old_id))
    finally:
        conn.close()

    # Outside 60-day window -> new row inserted
    new_id, is_new = db.upsert_job(
        raw_text="Fresh ML Role",
        canonical_url="https://ca.indeed.com/viewjob?jk=oldco2",
        company="OldCo",
        role="ML Engineer",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        soft_dedupe_days=60,
        db_path=db_file,
    )
    assert is_new is True
    assert new_id != old_id

    # Explicit enable_soft_dedupe=False disables soft dedupe even for jobspy source
    new_id2, is_new2 = db.upsert_job(
        raw_text="Fresh ML Role duplicate disabled",
        canonical_url="https://ca.indeed.com/viewjob?jk=oldco3",
        company="OldCo",
        role="ML Engineer",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        enable_soft_dedupe=False,
        db_path=db_file,
    )
    assert is_new2 is True
    assert new_id2 not in (old_id, new_id)


def test_discovery_runs_status_cli_and_csv_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    db_file = tmp_path / "jobs.db"
    csv_file = tmp_path / "summary.csv"

    db.upsert_job(
        raw_text="SmartRecruiters JD",
        canonical_url="https://jobs.smartrecruiters.com/Acme/111",
        company="Acme",
        role="Data Scientist",
        ats_type="smartrecruiters",
        source="ats_poller",
        location="Montreal, QC",
        workplace_type="hybrid",
        posted_at="2026-11-24T12:00:00+00:00",
        apply_url="https://jobs.smartrecruiters.com/Acme/111/apply",
        requires_login=False,
        db_path=db_file,
    )
    db.upsert_job(
        raw_text="LinkedIn Easy Apply JD",
        canonical_url="https://www.linkedin.com/jobs/view/222",
        company="Beta",
        role="MLOps Engineer",
        ats_type="linkedin_easy_apply",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        requires_login=True,
        db_path=db_file,
    )

    ats_counts = db.get_ats_counts(db_path=db_file)
    assert ats_counts["smartrecruiters"] == 1
    assert ats_counts["linkedin_easy_apply"] == 1

    run1 = db.start_discovery_run("ats_poller", notes="initial", db_path=db_file)
    db.finish_discovery_run(
        run1,
        fetched_count=10,
        inserted_count=2,
        duplicate_count=8,
        error_count=0,
        db_path=db_file,
    )
    for idx in range(2, 7):
        db.record_discovery_run(
            source=f"jobspy:q{idx}",
            started_at=f"2026-11-25T0{idx}:00:00+00:00",
            finished_at=f"2026-11-25T0{idx}:01:00+00:00",
            fetched_count=idx,
            inserted_count=1,
            duplicate_count=idx - 1,
            error_count=0,
            notes=f"run-{idx}",
            db_path=db_file,
        )

    recent = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(recent) == 5
    assert [r["source"] for r in recent] == [
        "jobspy:q6",
        "jobspy:q5",
        "jobspy:q4",
        "jobspy:q3",
        "jobspy:q2",
    ]

    db.main(["--db-path", str(db_file), "status"])
    status_out = capsys.readouterr().out
    assert "Total jobs: 2" in status_out
    assert "smartrecruiters" in status_out
    assert "linkedin_easy_apply" in status_out
    assert "jobspy:q6" in status_out
    assert "jobspy:q2" in status_out
    assert "ats_poller" not in status_out

    db.main(["--db-path", str(db_file), "export-csv", "--csv-path", str(csv_file)])
    with open(csv_file, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == db.CSV_HEADERS
        for col in ("ATS_Type", "Location", "Requires_Login", "Apply_URL"):
            assert col in reader.fieldnames
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["ATS_Type"] == "smartrecruiters"
    assert rows[0]["Location"] == "Montreal, QC"
    assert rows[0]["Requires_Login"] == "0"
    assert rows[0]["Apply_URL"] == "https://jobs.smartrecruiters.com/Acme/111/apply"
    assert rows[1]["ATS_Type"] == "linkedin_easy_apply"
    assert rows[1]["Location"] == "Toronto, ON"
    assert rows[1]["Requires_Login"] == "1"
    assert rows[1]["Apply_URL"] == ""


def test_fr302_ats_boards_and_jobs_migration_preserves_state_and_failed_cache_ttl(tmp_path: Path):
    db_file = tmp_path / "legacy_boards.db"
    conn = sqlite3.connect(str(db_file))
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
                        ats_type IN ('greenhouse', 'lever', 'ashby', 'smartrecruiters', 'workday', 'icims', 'taleo', 'linkedin_easy_apply', 'linkedin_external', 'linkedin', 'custom', 'unknown')
                    ),
                    source TEXT,
                    raw_text TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN (
                            'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED',
                            'REJECTED_LLM', 'TAILORED', 'READY_FOR_REVIEW',
                            'SUBMITTED', 'SCREENING', 'INTERVIEWING', 'OFFER',
                            'REJECTED', 'GHOSTED', 'CLOSED_OR_SKIPPED', 'FAILED'
                        )
                    ),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE ats_boards (
                    id INTEGER PRIMARY KEY,
                    ats_type TEXT NOT NULL CHECK (ats_type IN ('greenhouse', 'lever', 'ashby')),
                    slug TEXT NOT NULL,
                    region TEXT NOT NULL DEFAULT 'global' CHECK (region IN ('global', 'eu')),
                    company TEXT NOT NULL,
                    source TEXT NOT NULL CHECK (source IN ('manual', 'jobspy_harvest', 'search_harvest')),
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
                );
                """
            )
            conn.execute(
                """
                INSERT INTO ats_boards (
                    id, ats_type, slug, region, company, source,
                    enabled, user_disabled, pinned, consecutive_errors, created_at, updated_at
                ) VALUES (7, 'greenhouse', 'anthropic', 'global', 'Anthropic', 'manual', 0, 1, 1, 2, '2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')
                """
            )
    finally:
        conn.close()

    # Idempotent migration
    db.init_db(db_file)
    db.init_db(db_file)

    preserved = db.get_board_by_key("greenhouse", "anthropic", db_path=db_file)
    assert preserved is not None
    assert preserved["id"] == 7
    assert preserved["enabled"] == 0
    assert preserved["user_disabled"] == 1
    assert preserved["pinned"] == 1
    assert preserved["consecutive_errors"] == 2

    # Widened ats_boards & jobs constraints accept all new ATS types
    inserted, _ = db.upsert_discovered_board(
        "workday",
        "nvidia|wd5|NVIDIAExternalCareerSite",
        "Nvidia",
        "jobspy_harvest",
        db_path=db_file,
    )
    assert inserted is True
    wd_row = db.get_board_by_key("workday", "nvidia|wd5|NVIDIAExternalCareerSite", db_path=db_file)
    assert wd_row is not None
    assert wd_row["slug"] == "nvidia|wd5|NVIDIAExternalCareerSite"

    for ats in ("smartrecruiters", "workable", "recruitee", "rippling"):
        ok, _ = db.upsert_discovered_board(ats, f"{ats}co", ats.title(), "search_harvest", db_path=db_file)
        assert ok is True

    _, new_job = db.upsert_job(
        raw_text="Workable Backend Role",
        canonical_url="https://apply.workable.com/workco/j/W1/",
        ats_type="workable",
        source="ats:workable:workco",
        status="DISCOVERED",
        db_path=db_file,
    )
    assert new_job is True

    # Negative harvest cache 14-day TTL
    db.record_failed_board_candidate("workable", "deadco", db_path=db_file)
    assert db.is_failed_board_candidate("workable", "deadco", ttl_days=14, db_path=db_file) is True

    old_ts = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute(
                "INSERT INTO failed_board_candidates (ats_type, slug, region, failed_at) VALUES (?, ?, ?, ?)",
                ("recruitee", "expiredco", "global", old_ts),
            )
    finally:
        conn.close()
    assert db.is_failed_board_candidate("recruitee", "expiredco", ttl_days=14, db_path=db_file) is False


def test_answer_pool_legacy_migration_and_idempotency(tmp_path: Path):
    """Legacy `application_answers` migrate idempotently into `answer_pool` with Human > Auto & newest wins."""
    db_file = tmp_path / "legacy_answers.db"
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
                    ats_type TEXT DEFAULT 'unknown',
                    source TEXT,
                    raw_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE application_answers (
                    id INTEGER PRIMARY KEY,
                    job_db_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE,
                    question_text TEXT NOT NULL,
                    answer_text TEXT,
                    source TEXT CHECK (source IS NULL OR source IN ('vault', 'llm_draft', 'human')),
                    updated_at TEXT
                );
                """
            )
            cur = conn.execute(
                """
                INSERT INTO jobs (dedupe_key, raw_text, status, created_at, updated_at)
                VALUES ('https://jobs.lever.co/acme/1', 'JD text', 'TAILORED', '2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')
                """
            )
            jid = int(cur.lastrowid)
            legacy_rows = [
                # 1. Human (older) must beat llm_draft (newer) for same normalized question
                (jid, "Work authorization?", "Draft authorized", "llm_draft", "2026-11-10T12:00:00+00:00"),
                (jid, "  Work   authorization? * ", "Yes, citizen", "human", "2026-11-05T12:00:00+00:00"),
                # 2. Vault -> 'Human' beats llm_draft -> 'Auto'
                (jid, "Sponsorship required?", "Maybe", "llm_draft", "2026-11-11T00:00:00+00:00"),
                (None, "sponsorship required?", "No", "vault", "2026-11-02T00:00:00+00:00"),
                # 3. Multiple llm_draft rows -> newest updated_at wins as 'Auto'
                (jid, "Why this company?", "Old draft", "llm_draft", "2026-11-01T00:00:00+00:00"),
                (jid, "why this company? *", "Newest draft", "llm_draft", "2026-11-09T00:00:00+00:00"),
                # 4. Multiple human rows -> newest updated_at wins as 'Human'
                (jid, "Years of Python?", "4 years", "human", "2026-11-01T00:00:00+00:00"),
                (jid, "Years of Python?", "6 years", "human", "2026-11-08T00:00:00+00:00"),
                # 5. NULL updated_at still migrates with fallback timestamp
                (None, "Preferred start date?", "Immediately", "vault", None),
                # 6. Ignored empty / whitespace / NULL / sentinel / punctuation-only rows
                (jid, "Empty answer?", "", "human", "2026-11-12T00:00:00+00:00"),
                (jid, "Whitespace answer?", "   ", "vault", "2026-11-12T00:00:00+00:00"),
                (jid, "Null answer?", None, "human", "2026-11-12T00:00:00+00:00"),
                (jid, "Fill me sentinel?", "FILL_ME", "human", "2026-11-12T00:00:00+00:00"),
                (jid, "Pause sentinel?", " PAUSE_FOR_HUMAN ", "llm_draft", "2026-11-12T00:00:00+00:00"),
                (jid, "***", "Ignored punctuation question", "human", "2026-11-12T00:00:00+00:00"),
            ]
            conn.executemany(
                """
                INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                legacy_rows,
            )
    finally:
        conn.close()

    # Run init_db twice to verify migration & idempotency
    db.init_db(db_file)
    db.init_db(db_file)

    counts = db.get_answer_pool_counts(db_path=db_file)
    assert counts == {"total": 5, "human": 4, "auto": 1}

    work_auth = db.find_exact_pool_answer("work authorization?", db_path=db_file)
    assert work_auth is not None
    assert work_auth["tag"] == "Human"
    assert work_auth["answer_text"] == "Yes, citizen"

    sponsorship = db.find_exact_pool_answer("Sponsorship required?", db_path=db_file)
    assert sponsorship is not None
    assert sponsorship["tag"] == "Human"
    assert sponsorship["answer_text"] == "No"

    why_co = db.find_exact_pool_answer("Why this company?", db_path=db_file)
    assert why_co is not None
    assert why_co["tag"] == "Auto"
    assert why_co["answer_text"] == "Newest draft"

    py_years = db.find_exact_pool_answer("Years of Python?", db_path=db_file)
    assert py_years is not None
    assert py_years["tag"] == "Human"
    assert py_years["answer_text"] == "6 years"

    start_date = db.find_exact_pool_answer("Preferred start date?", db_path=db_file)
    assert start_date is not None
    assert start_date["tag"] == "Human"
    assert start_date["answer_text"] == "Immediately"
    assert bool(start_date["created_at"])

    # Sentinels and empty questions/answers were not migrated
    for ignored_q in (
        "Empty answer?",
        "Whitespace answer?",
        "Null answer?",
        "Fill me sentinel?",
        "Pause sentinel?",
    ):
        assert db.find_exact_pool_answer(ignored_q, db_path=db_file) is None

    # Schema check constraint on tag & preservation of legacy application_answers rows
    conn = db.get_connection(db_file)
    try:
        legacy_count = conn.execute("SELECT COUNT(*) FROM application_answers").fetchone()[0]
        assert legacy_count == 15

        idx_names = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_answer_pool_tag" in idx_names

        with pytest.raises(sqlite3.IntegrityError):
            with conn:
                conn.execute(
                    """
                    INSERT INTO answer_pool (
                        question_text, question_normalized, answer_text, tag, created_at, updated_at
                    ) VALUES ('Bad', 'bad', 'Ans', 'Invalid', '2026-11-01', '2026-11-01')
                    """
                )
    finally:
        conn.close()

    # Subsequent init_db does not re-migrate or resurrect deleted pool entries
    assert db.delete_pool_answer(why_co["id"], db_path=db_file) is True
    with db._WRITE_LOCK:
        db._INITIALIZED_DB_CACHE.clear()
    db.init_db(db_file)
    assert db.find_exact_pool_answer("Why this company?", db_path=db_file) is None
    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 4, "human": 4, "auto": 0}

