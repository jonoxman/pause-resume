import copy
import csv
import sqlite3
from pathlib import Path
import pytest

from resume_agent.core import config_loader
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.core import db

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_load_real_apply_config_and_alias():
    apply_template = PROJECT_ROOT / "templates" / "config" / "settings.example.yaml"
    cfg = config_loader.load_apply_config(apply_template)
    cfg_alias = config_loader.load_apply(apply_template)
    assert cfg == cfg_alias
    assert config_loader.DEFAULT_APPLY_PATH == PROJECT_ROOT / "user_data" / "config" / "apply.yaml"
    assert cfg["browser"]["channel"] == "chrome"
    assert cfg["browser"]["headless"] is False
    assert cfg["safety"]["never_auto_submit"] is True
    assert cfg["safety"]["block_linkedin_automation"] is True
    assert cfg["pacing"]["typing_delay_min_ms"] <= cfg["pacing"]["typing_delay_max_ms"]
    assert cfg["pacing"]["field_pause_min_ms"] <= cfg["pacing"]["field_pause_max_ms"]
    assert "no longer open" in cfg["eligibility_guard"]["detect_closed_phrases"]
    assert "unable to sponsor" in cfg["eligibility_guard"]["flag_knockout_phrases"]


def test_apply_config_validation_rejects_unsafe_and_invalid_values(tmp_path: Path):
    base = config_loader.load_apply_config(PROJECT_ROOT / "templates" / "config" / "settings.example.yaml")

    # Safety: never_auto_submit must strictly be bool True
    false_submit = copy.deepcopy(base)
    false_submit["safety"]["never_auto_submit"] = False
    with pytest.raises(ConfigValidationError, match="never_auto_submit"):
        config_loader.validate_apply_data(false_submit)

    str_submit = copy.deepcopy(base)
    str_submit["safety"]["never_auto_submit"] = "true"
    with pytest.raises(ConfigValidationError, match="never_auto_submit"):
        config_loader.validate_apply_data(str_submit)

    # Browser: headless must strictly be bool False
    true_headless = copy.deepcopy(base)
    true_headless["browser"]["headless"] = True
    with pytest.raises(ConfigValidationError, match="headless"):
        config_loader.validate_apply_data(true_headless)

    str_headless = copy.deepcopy(base)
    str_headless["browser"]["headless"] = "false"
    with pytest.raises(ConfigValidationError, match="headless"):
        config_loader.validate_apply_data(str_headless)

    # Timeouts must be positive integers (not bool)
    for timeout_key in ("navigation_timeout_ms", "action_timeout_ms"):
        zero_t = copy.deepcopy(base)
        zero_t["browser"][timeout_key] = 0
        with pytest.raises(ConfigValidationError, match=timeout_key):
            config_loader.validate_apply_data(zero_t)

        bool_t = copy.deepcopy(base)
        bool_t["browser"][timeout_key] = True
        with pytest.raises(ConfigValidationError, match=timeout_key):
            config_loader.validate_apply_data(bool_t)

    # Pacing min <= max and non-negative int
    bad_typing = copy.deepcopy(base)
    bad_typing["pacing"]["typing_delay_min_ms"] = 100
    bad_typing["pacing"]["typing_delay_max_ms"] = 50
    with pytest.raises(ConfigValidationError, match="typing_delay_min_ms"):
        config_loader.validate_apply_data(bad_typing)

    bad_pause = copy.deepcopy(base)
    bad_pause["pacing"]["field_pause_min_ms"] = 500
    bad_pause["pacing"]["field_pause_max_ms"] = 100
    with pytest.raises(ConfigValidationError, match="field_pause_min_ms"):
        config_loader.validate_apply_data(bad_pause)

    neg_delay = copy.deepcopy(base)
    neg_delay["pacing"]["typing_delay_min_ms"] = -1
    with pytest.raises(ConfigValidationError, match="typing_delay_min_ms"):
        config_loader.validate_apply_data(neg_delay)

    # Missing section / key
    missing_sec = copy.deepcopy(base)
    del missing_sec["eligibility_guard"]
    with pytest.raises(ConfigValidationError, match="eligibility_guard"):
        config_loader.validate_apply_data(missing_sec)

    missing_key = copy.deepcopy(base)
    del missing_key["safety"]["screenshot_dir"]
    with pytest.raises(ConfigValidationError, match="screenshot_dir"):
        config_loader.validate_apply_data(missing_key)

    # Bad phrase list item
    bad_phrases = copy.deepcopy(base)
    bad_phrases["eligibility_guard"]["flag_knockout_phrases"] = [""]
    with pytest.raises(ConfigValidationError, match="flag_knockout_phrases"):
        config_loader.validate_apply_data(bad_phrases)

    # Missing file
    with pytest.raises(ConfigValidationError, match="not found"):
        config_loader.load_apply_config(tmp_path / "missing_apply.yaml")


def _create_phase2_legacy_db(db_file: Path) -> int:
    """Creates a Phase 2 SQLite DB lacking CLOSED_OR_SKIPPED and apply lifecycle columns."""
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
                            'SUBMITTED', 'FAILED'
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
                CREATE INDEX idx_jobs_company_role ON jobs(company, role);
                CREATE INDEX idx_job_events_job_id ON job_events(job_db_id);
                """
            )
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    dedupe_key, canonical_url, company, role, job_id,
                    ats_type, source, raw_text, status, fit_score,
                    tailored_pdf_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "https://boards.greenhouse.io/legacy/jobs/101",
                    "https://boards.greenhouse.io/legacy/jobs/101",
                    "LegacyCo",
                    "ML Engineer",
                    "101",
                    "greenhouse",
                    "ats_poller",
                    "LegacyCo ML Engineer JD",
                    "TAILORED",
                    8,
                    "tailored_resumes/LegacyCo.pdf",
                    "2026-11-20T10:00:00+00:00",
                    "2026-11-20T10:05:00+00:00",
                ),
            )
            jid = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO job_events (job_db_id, old_status, new_status, note, created_at) VALUES (?, ?, ?, ?, ?)",
                (jid, None, "TAILORED", "Legacy tailored", "2026-11-20T10:05:00+00:00"),
            )
            conn.execute(
                "INSERT INTO application_answers (job_db_id, question_text, answer_text, source, updated_at) VALUES (?, ?, ?, ?, ?)",
                (jid, "Are you authorized?", "Yes", "human", "2026-11-20T10:05:00+00:00"),
            )
            return jid
    finally:
        conn.close()


def test_legacy_db_migration_widens_jobs_and_job_events_for_closed_or_skipped(tmp_path: Path):
    db_file = tmp_path / "legacy_phase2.db"
    jid = _create_phase2_legacy_db(db_file)

    # Idempotent double migration
    db.init_db(db_file)
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        assert {"applied_at", "last_attempt_at", "attempt_error"}.issubset(cols)

        indexes = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {"idx_jobs_status", "idx_jobs_company_role", "idx_job_events_job_id"}.issubset(indexes)

        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()

    # Transitioning to CLOSED_OR_SKIPPED succeeds in both jobs and job_events
    db.record_apply_outcome(
        jid,
        "CLOSED_OR_SKIPPED",
        note="Posting closed on site",
        db_path=db_file,
    )
    updated = db.get_job(jid, db_path=db_file)
    assert updated["status"] == "CLOSED_OR_SKIPPED"
    assert updated["applied_at"] is None
    assert updated["last_attempt_at"] is not None

    events = db.fetch_job_events(jid, db_path=db_file)
    assert [(e["old_status"], e["new_status"]) for e in events] == [
        (None, "TAILORED"),
        ("TAILORED", "CLOSED_OR_SKIPPED"),
    ]


def test_get_jobs_for_apply_ordering_filtering_and_job_id_bypass(tmp_path: Path):
    db_file = tmp_path / "apply_queue.db"

    def _add_job(company: str, ats: str, status: str, fit_score: int | None, requires_login: bool = False) -> int:
        jid, _ = db.upsert_job(
            raw_text=f"{company} JD",
            canonical_url=f"https://example.com/{company.lower()}",
            company=company,
            role="AI Engineer",
            ats_type=ats,
            requires_login=requires_login,
            db_path=db_file,
        )
        db.update_tailoring_result(jid, status=status, fit_score=fit_score, db_path=db_file)
        return jid

    gh_low = _add_job("GhLow", "greenhouse", "TAILORED", 7)
    gh_high = _add_job("GhHigh", "greenhouse", "READY_FOR_REVIEW", 9)
    lever_tie = _add_job("LeverTie", "lever", "TAILORED", 9)
    ashby_null = _add_job("AshbyNull", "ashby", "TAILORED", None)
    wd_login = _add_job("WorkdayLogin", "workday", "TAILORED", 10, requires_login=True)
    _add_job("SubmittedCo", "greenhouse", "SUBMITTED", 10)
    _add_job("ClosedCo", "greenhouse", "CLOSED_OR_SKIPPED", 10)
    _add_job("DiscoveredCo", "greenhouse", "DISCOVERED", 10)

    # Default: excludes requires_login=1, ordered by (fit_score IS NULL) ASC, fit_score DESC, id ASC
    all_eligible = db.get_jobs_for_apply(db_path=db_file)
    assert [j["id"] for j in all_eligible] == [gh_high, lever_tie, gh_low, ashby_null]

    # include_login_required=True brings in Workday
    with_login = db.get_jobs_for_apply(include_login_required=True, db_path=db_file)
    assert [j["id"] for j in with_login] == [wd_login, gh_high, lever_tie, gh_low, ashby_null]

    # Comma-separated string ATS filter
    gh_lever = db.get_jobs_for_apply(ats_filter="greenhouse, lever", db_path=db_file)
    assert [j["id"] for j in gh_lever] == [gh_high, lever_tie, gh_low]

    # Sequence ATS filter + limit
    gh_limited = db.get_jobs_for_apply(ats_filter=["greenhouse"], limit=1, db_path=db_file)
    assert [j["id"] for j in gh_limited] == [gh_high]

    # Empty sequence returns []
    assert db.get_jobs_for_apply(ats_filter=[], db_path=db_file) == []

    # job_id bypasses ats_filter and include_login_required
    targeted = db.get_jobs_for_apply(
        ats_filter="greenhouse",
        include_login_required=False,
        job_id=wd_login,
        db_path=db_file,
    )
    assert [j["id"] for j in targeted] == [wd_login]


def test_normalize_upsert_and_find_reusable_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "answers.db"
    assert db.normalize_question_text("  Why   Acme? * ") == "why acme?"
    assert db.normalize_question_text("Work Authorization**") == "work authorization"

    jid1, _ = db.upsert_job(
        raw_text="Job 1 JD",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        db_path=db_file,
    )
    jid2, _ = db.upsert_job(
        raw_text="Job 2 JD",
        canonical_url="https://jobs.lever.co/beta/2",
        ats_type="lever",
        db_path=db_file,
    )

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T01:00:00+00:00")
    ans_id_1 = db.upsert_application_answer(
        jid1, "Work Authorization? *", "Yes, authorized in Canada", source="human", db_path=db_file
    )
    # Updating same normalized question updates existing row instead of duplicating
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T02:00:00+00:00")
    ans_id_2 = db.upsert_application_answer(
        jid1, "  work   authorization?  ", "Yes, Canadian citizen", source="human", db_path=db_file
    )
    assert ans_id_2 == ans_id_1

    # Non-clobbering: passing answer_text=None must NOT erase existing non-empty answer
    ans_id_3 = db.upsert_application_answer(
        jid1, "Work Authorization?", None, source="human", db_path=db_file
    )
    assert ans_id_3 == ans_id_1
    assert db.find_reusable_answer("Work authorization? *", db_path=db_file) == "Yes, Canadian citizen"

    # Sentinel and llm_draft answers are ignored; newest valid human/vault answer wins
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T03:00:00+00:00")
    db.upsert_application_answer(jid2, "Work Authorization?", "FILL_ME", source="human", db_path=db_file)
    db.upsert_application_answer(jid2, "Portfolio note", "PAUSE_FOR_HUMAN", source="vault", db_path=db_file)
    db.upsert_application_answer(jid2, "Custom prompt", "Drafted text", source="llm_draft", db_path=db_file)
    assert db.find_reusable_answer("Work Authorization?", db_path=db_file) == "Yes, Canadian citizen"
    assert db.find_reusable_answer("Portfolio note", db_path=db_file) is None
    assert db.find_reusable_answer("Custom prompt", db_path=db_file) is None

    # Newer vault/human answer supersedes older one
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T04:00:00+00:00")
    db.upsert_application_answer(jid2, "Work authorization?", "Authorized (Updated)", source="vault", db_path=db_file)
    assert db.find_reusable_answer("work authorization?", db_path=db_file) == "Authorized (Updated)"

    # None -> real answer works cleanly
    unans_id = db.upsert_application_answer(jid2, "How did you hear?", None, source="human", db_path=db_file)
    assert db.find_reusable_answer("How did you hear?", db_path=db_file) is None
    updated_id = db.upsert_application_answer(jid2, "How did you hear? *", "Company careers page", source="human", db_path=db_file)
    assert updated_id == unans_id
    assert db.find_reusable_answer("How did you hear?", db_path=db_file) == "Company careers page"


def test_record_apply_outcome_and_csv_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "outcome.db"
    expected_auto_csv = tmp_path / "batch_summary.csv"

    jid_sub, _ = db.upsert_job(
        raw_text="ML Engineer JD",
        canonical_url="https://boards.greenhouse.io/co/jobs/1",
        company="Acme",
        role="ML Engineer",
        ats_type="greenhouse",
        db_path=db_file,
    )
    db.update_tailoring_result(jid_sub, status="TAILORED", fit_score=9, db_path=db_file)

    jid_fail, _ = db.upsert_job(
        raw_text="AI Engineer JD",
        canonical_url="https://jobs.lever.co/co/2",
        company="Beta",
        role="AI Engineer",
        ats_type="lever",
        db_path=db_file,
    )
    db.update_tailoring_result(jid_fail, status="TAILORED", fit_score=8, db_path=db_file)

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T12:00:00+00:00")
    db.record_apply_outcome(
        jid_sub,
        "SUBMITTED",
        note="Submitted via HITL",
        db_path=db_file,
    )

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T12:05:00+00:00")
    db.record_apply_outcome(
        jid_fail,
        "FAILED",
        note="Timeout loading form",
        attempt_error="Navigation timeout 30000ms",
        db_path=db_file,
    )

    sub_row = db.get_job(jid_sub, db_path=db_file)
    assert sub_row["status"] == "SUBMITTED"
    assert sub_row["applied_at"] == "2026-11-25T12:00:00+00:00"
    assert sub_row["last_attempt_at"] == "2026-11-25T12:00:00+00:00"
    assert sub_row["attempt_error"] is None

    fail_row = db.get_job(jid_fail, db_path=db_file)
    assert fail_row["status"] == "FAILED"
    assert fail_row["applied_at"] is None
    assert fail_row["last_attempt_at"] == "2026-11-25T12:05:00+00:00"
    assert fail_row["attempt_error"] == "Navigation timeout 30000ms"

    # Preserves existing applied_at if status changes later without SUBMITTED
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T12:10:00+00:00")
    db.record_apply_outcome(
        jid_sub,
        "READY_FOR_REVIEW",
        note="Re-opened for check",
        db_path=db_file,
    )
    sub_row_after = db.get_job(jid_sub, db_path=db_file)
    assert sub_row_after["applied_at"] == "2026-11-25T12:00:00+00:00"
    assert sub_row_after["last_attempt_at"] == "2026-11-25T12:10:00+00:00"

    assert expected_auto_csv.exists()
    with open(expected_auto_csv, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert "Applied_At" in reader.fieldnames
        assert reader.fieldnames == db.CSV_HEADERS
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["DB_ID"] == str(jid_sub)
    assert rows[0]["Applied_At"] == "2026-11-25T12:00:00+00:00"
    assert rows[1]["DB_ID"] == str(jid_fail)
    assert rows[1]["Applied_At"] == ""

    # Explicit csv_path overrides default sibling path
    custom_csv = tmp_path / "nested" / "custom.csv"
    db.record_apply_outcome(jid_sub, "SUBMITTED", db_path=db_file, csv_path=custom_csv)
    assert custom_csv.exists()


def test_fr304_apply_config_defaults_and_disallowed_ats():
    assert config_loader.DISALLOWED_CUSTOM_AI_ATS == (
        "linkedin_easy_apply",
        "linkedin_external",
        "linkedin",
    )
    apply_template = PROJECT_ROOT / "templates" / "config" / "settings.example.yaml"
    cfg = config_loader.load_apply_config(apply_template)
    assert cfg["answer_drafting"]["auto_draft_on_apply"] is True
    assert cfg["custom_site_assist"]["allow_authenticated_portals"] is False
    assert cfg["custom_site_assist"]["max_wizard_steps"] == 5

    # Omitting optional FR-304 keys in synthetic dicts defaults safely
    minimal = copy.deepcopy(cfg)
    del minimal["answer_drafting"]["auto_draft_on_apply"]
    del minimal["custom_site_assist"]["allow_authenticated_portals"]
    del minimal["custom_site_assist"]["max_wizard_steps"]
    validated = config_loader.validate_apply_data(minimal)
    assert validated["answer_drafting"]["auto_draft_on_apply"] is False
    assert validated["custom_site_assist"]["allow_authenticated_portals"] is False
    assert validated["custom_site_assist"]["max_wizard_steps"] == 5

    # LinkedIn remains unconditionally rejected in allowed_ats_types
    bad_li = copy.deepcopy(cfg)
    bad_li["custom_site_assist"]["allowed_ats_types"] = ["linkedin_easy_apply"]
    with pytest.raises(ConfigValidationError, match="disallowed ATS"):
        config_loader.validate_apply_data(bad_li)

    # Non-boolean allow_authenticated_portals / non-positive max_wizard_steps rejected
    bad_auth = copy.deepcopy(cfg)
    bad_auth["custom_site_assist"]["allow_authenticated_portals"] = "yes"
    with pytest.raises(ConfigValidationError, match="allow_authenticated_portals"):
        config_loader.validate_apply_data(bad_auth)

    bad_steps = copy.deepcopy(cfg)
    bad_steps["custom_site_assist"]["max_wizard_steps"] = 0
    with pytest.raises(ConfigValidationError, match="max_wizard_steps"):
        config_loader.validate_apply_data(bad_steps)
