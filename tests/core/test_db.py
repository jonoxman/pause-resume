import csv
from pathlib import Path
import pytest

from resume_agent.core import db


def test_schema_and_pragmas(tmp_path: Path):
    db_file = tmp_path / "data" / "jobs.db"
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        busy = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert journal.lower() == "wal"
        assert fk == 1
        assert busy == 5000

        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"jobs", "application_answers", "answer_pool", "job_events"}.issubset(tables)
        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_answer_pool_tag" in indexes
    finally:
        conn.close()


def test_url_normalization_and_text_dedupe_keys():
    u1 = "HTTPS://Boards.Greenhouse.IO/Acme/jobs/12345/?utm_source=linkedin&gh_src=abc&ref=xyz&b=2&a=1#apply"
    u2 = "https://boards.greenhouse.io/Acme/jobs/12345?a=1&b=2"
    assert db.normalize_url(u1) == u2
    assert db.compute_dedupe_key("irrelevant body", u1) == u2

    t1 = "  Machine   Learning\n\nEngineer   at   Acme  "
    t2 = "machine learning engineer at acme"
    assert db.compute_text_dedupe_key(t1) == db.compute_text_dedupe_key(t2)
    assert db.compute_dedupe_key(t1, None).startswith("text_sha256:")


def test_upsert_deduplication_is_strict_noop(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    job_id_1, is_new_1 = db.upsert_job(
        raw_text="Senior Python Engineer",
        canonical_url="https://jobs.lever.co/acme/123/?utm_medium=cpc",
        company="Acme",
        role="Python Engineer",
        ats_type="lever",
        db_path=db_file,
    )
    assert is_new_1 is True

    db.update_tailoring_result(
        job_id_1,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong match",
        tailored_pdf_path="tailored_resumes/Acme_Python.pdf",
        db_path=db_file,
    )

    # Re-insert with different tracking params and altered text -> must be a strict no-op
    job_id_2, is_new_2 = db.upsert_job(
        raw_text="Overwritten text that must be ignored",
        canonical_url="https://JOBS.LEVER.CO/acme/123?gh_src=test",
        company="Other",
        status="DISCOVERED",
        db_path=db_file,
    )
    assert is_new_2 is False
    assert job_id_2 == job_id_1

    row = db.get_job(job_id_1, db_path=db_file)
    assert row["status"] == "TAILORED"
    assert row["fit_score"] == 9
    assert row["tailored_pdf_path"] == "tailored_resumes/Acme_Python.pdf"
    assert row["raw_text"] == "Senior Python Engineer"

    # Pasted text deduplication across whitespace/casing differences
    p_id_1, p_new_1 = db.upsert_job(raw_text="Role: Data Scientist\n\nPython & SQL", db_path=db_file)
    p_id_2, p_new_2 = db.upsert_job(raw_text="  role:   data scientist python & sql ", db_path=db_file)
    assert p_new_1 is True
    assert p_new_2 is False
    assert p_id_1 == p_id_2


def test_status_transitions_events_and_cascade_delete(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    jid, _ = db.upsert_job(raw_text="ML Engineer role with PyTorch", db_path=db_file)

    db.update_job_status(jid, "PREFILTER_PASSED", fit_reason="Rule pass", db_path=db_file)
    db.update_tailoring_result(
        jid,
        status="REJECTED_LLM",
        company="BetaCorp",
        role="ML Engineer",
        job_id="BC-10",
        fit_score=4,
        fit_reason="Requires PhD + 8 years",
        db_path=db_file,
    )

    events = db.fetch_job_events(jid, db_path=db_file)
    assert [(e["old_status"], e["new_status"]) for e in events] == [
        (None, "DISCOVERED"),
        ("DISCOVERED", "PREFILTER_PASSED"),
        ("PREFILTER_PASSED", "REJECTED_LLM"),
    ]

    # Insert an application_answers child row and verify ON DELETE CASCADE
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute(
                "INSERT INTO application_answers (job_db_id, question_text, answer_text, source) VALUES (?, ?, ?, ?)",
                (jid, "How did you hear?", "Job Board", "vault"),
            )
            conn.execute("DELETE FROM jobs WHERE id = ?", (jid,))
        rem_events = conn.execute("SELECT COUNT(*) FROM job_events WHERE job_db_id = ?", (jid,)).fetchone()[0]
        rem_ans = conn.execute("SELECT COUNT(*) FROM application_answers WHERE job_db_id = ?", (jid,)).fetchone()[0]
        assert rem_events == 0
        assert rem_ans == 0
    finally:
        conn.close()


def test_csv_export_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_file = tmp_path / "jobs.db"
    csv_file = tmp_path / "batch_summary.csv"

    jid, _ = db.upsert_job(
        raw_text="AI Engineer Python",
        canonical_url="https://jobs.ashbyhq.com/acme/999",
        ats_type="ashby",
        db_path=db_file,
    )
    db.update_tailoring_result(
        jid,
        status="TAILORED",
        company="Acme",
        role="AI Engineer",
        job_id="999",
        fit_score=8,
        fit_reason="Great fit",
        tailored_pdf_path="tailored_resumes/Acme_AI_Engineer_999.pdf",
        db_path=db_file,
    )

    db.main(["--db-path", str(db_file), "status"])
    status_out = capsys.readouterr().out
    assert "Total jobs: 1" in status_out
    assert "TAILORED" in status_out

    db.main(["--db-path", str(db_file), "list", "--status", "TAILORED"])
    list_out = capsys.readouterr().out
    assert "Acme" in list_out
    assert "AI Engineer" in list_out

    db.main(["--db-path", str(db_file), "export-csv", "--csv-path", str(csv_file)])
    assert csv_file.exists()
    with open(csv_file, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["Company"] == "Acme"
    assert rows[0]["Status"] == "TAILORED"
    assert rows[0]["ATS_Type"] == "ashby"
    assert rows[0]["DB_ID"] == str(jid)


def test_upsert_job_backfills_unknown_company_and_role(tmp_path: Path):
    db_file = tmp_path / "test_backfill.db"
    db.init_db(db_file)

    # 1. dedupe_key match: existing Unknown company & NULL role -> backfilled
    jid, inserted = db.upsert_job(
        raw_text="Job posting text",
        canonical_url="https://www.linkedin.com/jobs/view/123456",
        company="Unknown",
        role=None,
        source="jobspy:li",
        db_path=db_file,
    )
    assert inserted is True

    jid2, inserted2 = db.upsert_job(
        raw_text="Job posting text",
        canonical_url="https://www.linkedin.com/jobs/view/123456",
        company="Acme Corp",
        role="AI Engineer",
        source="jobspy:li",
        db_path=db_file,
    )
    assert inserted2 is False
    assert jid2 == jid
    row = db.get_job(jid, db_path=db_file)
    assert row["company"] == "Acme Corp"
    assert row["role"] == "AI Engineer"

    # 2. Do not overwrite valid company with "unknown"
    db.upsert_job(
        raw_text="Job posting text",
        canonical_url="https://www.linkedin.com/jobs/view/123456",
        company="unknown",
        role="",
        source="jobspy:li",
        db_path=db_file,
    )
    row_after = db.get_job(jid, db_path=db_file)
    assert row_after["company"] == "Acme Corp"
    assert row_after["role"] == "AI Engineer"


def test_answer_pool_crud_validation_and_tag_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_file = tmp_path / "answer_pool.db"
    db.init_db(db_file)

    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 0, "human": 0, "auto": 0}
    assert db.list_answer_pool(db_path=db_file) == []

    # Validation rejections on upsert_pool_answer
    for bad_q in ("", "   ", "***", " * "):
        with pytest.raises(ValueError):
            db.upsert_pool_answer(bad_q, "Valid answer", db_path=db_file)
    for bad_ans in ("", "   ", "FILL_ME", " FILL_ME ", "PAUSE_FOR_HUMAN"):
        with pytest.raises(ValueError):
            db.upsert_pool_answer("Valid question?", bad_ans, db_path=db_file)
    for bad_tag in ("", "Manual", "human", "auto", "vault"):
        with pytest.raises(ValueError):
            db.upsert_pool_answer("Valid question?", "Valid answer", tag=bad_tag, db_path=db_file)

    # Insert Human and Auto rows with controlled timestamps
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T10:00:00+00:00")
    human_row = db.upsert_pool_answer(
        "  Work   Authorization? * ",
        "  Authorized to work in Canada  ",
        tag="Human",
        db_path=db_file,
    )
    assert human_row["question_text"] == "Work   Authorization? *"
    assert human_row["question_normalized"] == "work authorization?"
    assert human_row["answer_text"] == "Authorized to work in Canada"
    assert human_row["tag"] == "Human"

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T11:00:00+00:00")
    auto_old = db.upsert_pool_answer(
        "Why Acme?",
        "Auto draft v1 (100% match)",
        tag="Auto",
        db_path=db_file,
    )
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T12:00:00+00:00")
    auto_new = db.upsert_pool_answer(
        "Relocation willingness_check?",
        "Open to relocate",
        tag="Auto",
        db_path=db_file,
    )

    # get_pool_answer & find_exact_pool_answer
    assert db.get_pool_answer(human_row["id"], db_path=db_file)["answer_text"] == "Authorized to work in Canada"
    assert db.get_pool_answer(999999, db_path=db_file) is None

    exact = db.find_exact_pool_answer("work authorization? *", db_path=db_file)
    assert exact is not None and exact["id"] == human_row["id"]
    assert db.find_exact_pool_answer("unknown question", db_path=db_file) is None
    assert db.find_exact_pool_answer("***", db_path=db_file) is None

    # NEVER downgrade existing 'Human' to 'Auto'
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T13:00:00+00:00")
    no_downgrade = db.upsert_pool_answer(
        "Work authorization?",
        "LLM tried to overwrite",
        tag="Auto",
        db_path=db_file,
    )
    assert no_downgrade["id"] == human_row["id"]
    assert no_downgrade["tag"] == "Human"
    assert no_downgrade["answer_text"] == "Authorized to work in Canada"
    assert no_downgrade["updated_at"] == "2026-12-01T10:00:00+00:00"

    # Upgrade 'Auto' -> 'Human'
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T14:00:00+00:00")
    upgraded = db.upsert_pool_answer(
        "Why Acme?",
        "Human edited Acme answer",
        tag="Human",
        db_path=db_file,
    )
    assert upgraded["id"] == auto_old["id"]
    assert upgraded["tag"] == "Human"
    assert upgraded["answer_text"] == "Human edited Acme answer"

    # Add a second Auto row so ordering tests cover multiple Auto + Human rows
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T15:00:00+00:00")
    auto_newest = db.upsert_pool_answer(
        "Notice period?",
        "2 weeks",
        tag="Auto",
        db_path=db_file,
    )

    # list_answer_pool: 'Auto' ordered first (newest first), then 'Human' (newest first)
    all_rows = db.list_answer_pool(db_path=db_file)
    assert [r["id"] for r in all_rows] == [
        auto_newest["id"],
        auto_new["id"],
        upgraded["id"],
        human_row["id"],
    ]
    assert [r["id"] for r in db.list_answer_pool(tag="Auto", db_path=db_file)] == [
        auto_newest["id"],
        auto_new["id"],
    ]
    assert [r["id"] for r in db.list_answer_pool(tag="Human", db_path=db_file)] == [
        upgraded["id"],
        human_row["id"],
    ]
    assert db.list_answer_pool(limit=0, db_path=db_file) == []
    assert len(db.list_answer_pool(limit=2, db_path=db_file)) == 2
    with pytest.raises(ValueError):
        db.list_answer_pool(tag="Invalid", db_path=db_file)

    # Search across question_text and answer_text, including escaped % / _
    assert [r["id"] for r in db.list_answer_pool(search="canada", db_path=db_file)] == [human_row["id"]]
    assert [r["id"] for r in db.list_answer_pool(search="2 weeks", db_path=db_file)] == [auto_newest["id"]]
    assert [r["id"] for r in db.list_answer_pool(search="willingness_check", db_path=db_file)] == [auto_new["id"]]
    assert db.list_answer_pool(search="100%", db_path=db_file) == []

    # Counts before update_pool_answer
    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 4, "human": 2, "auto": 2}

    # update_pool_answer: promotes 'Auto' -> 'Human' by default
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-12-01T16:00:00+00:00")
    promoted = db.update_pool_answer(
        auto_new["id"],
        "Relocation confirmed",
        question_text="  Relocation   willingness check? * ",
        db_path=db_file,
    )
    assert promoted["tag"] == "Human"
    assert promoted["answer_text"] == "Relocation confirmed"
    assert promoted["question_normalized"] == "relocation willingness check?"

    # Self-update with equivalent normalized question succeeds
    self_updated = db.update_pool_answer(
        promoted["id"],
        "Relocation confirmed v2",
        question_text="RELOCATION WILLINGNESS CHECK?",
        db_path=db_file,
    )
    assert self_updated["answer_text"] == "Relocation confirmed v2"

    # Error cases for update_pool_answer
    with pytest.raises(KeyError):
        db.update_pool_answer(999999, "Does not exist", db_path=db_file)
    with pytest.raises(ValueError):
        db.update_pool_answer(
            promoted["id"],
            "Collision",
            question_text="Work authorization?",
            db_path=db_file,
        )
    with pytest.raises(ValueError):
        db.update_pool_answer(promoted["id"], "FILL_ME", db_path=db_file)
    with pytest.raises(ValueError):
        db.update_pool_answer(promoted["id"], "Valid", tag="BadTag", db_path=db_file)

    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 4, "human": 3, "auto": 1}

    # delete_pool_answer & clear_answer_pool
    assert db.delete_pool_answer(auto_newest["id"], db_path=db_file) is True
    assert db.delete_pool_answer(auto_newest["id"], db_path=db_file) is False
    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 3, "human": 3, "auto": 0}

    deleted_cnt = db.clear_answer_pool(db_path=db_file)
    assert deleted_cnt == 3
    assert db.clear_answer_pool(db_path=db_file) == 0
    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 0, "human": 0, "auto": 0}


def test_clear_pipeline_metadata_and_dashboard_summary_answer_pool_counts(tmp_path: Path):
    db_file = tmp_path / "meta.db"
    db.init_db(db_file)

    # Populate preserved tables: jobs & answer_pool
    jid, _ = db.upsert_job(
        raw_text="ML Systems Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/777",
        company="Acme",
        role="ML Systems Engineer",
        ats_type="greenhouse",
        db_path=db_file,
    )
    db.update_job_status(jid, "PREFILTER_PASSED", note="passed rules", db_path=db_file)
    db.upsert_pool_answer("Q1", "A1", tag="Human", db_path=db_file)
    db.upsert_pool_answer("Q2", "A2", tag="Human", db_path=db_file)
    db.upsert_pool_answer("Q3", "A3", tag="Auto", db_path=db_file)

    # Populate all 6 pipeline metadata tables
    run_id = db.start_discovery_run("ats_poller", db_path=db_file)
    db.finish_discovery_run(run_id, fetched_count=5, inserted_count=1, duplicate_count=4, error_count=0, db_path=db_file)
    pr_id = db.start_pipeline_run(trigger="manual", profile_name="default", db_path=db_file)
    db.finish_pipeline_run(pr_id, status="completed", discovered_count=1, db_path=db_file)
    db.record_failed_board_candidate("workable", "deadco", db_path=db_file)
    db.upsert_discovered_board("greenhouse", "acme", "Acme", "manual", db_path=db_file)
    db.upsert_company_override("BadCo", "blocked", reason="test", db_path=db_file)

    summary_before = db.get_dashboard_summary(db_path=db_file)
    assert summary_before["total_jobs"] == 1
    assert summary_before["answer_pool_counts"] == {"total": 3, "human": 2, "auto": 1}

    counts = db.clear_pipeline_metadata(db_path=db_file)
    assert counts["discovery_runs"] == 1
    assert counts["pipeline_runs"] == 1
    assert counts["failed_board_candidates"] == 1
    assert counts["job_events"] == 2
    assert counts["ats_boards"] == 1
    assert counts["company_overrides"] == 1
    assert counts["total_deleted"] == 7

    conn = db.get_connection(db_file)
    try:
        for table in (
            "discovery_runs",
            "pipeline_runs",
            "failed_board_candidates",
            "job_events",
            "ats_boards",
            "company_overrides",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM answer_pool").fetchone()[0] == 3
    finally:
        conn.close()

    summary_after = db.get_dashboard_summary(db_path=db_file)
    assert summary_after["total_jobs"] == 1
    assert summary_after["answer_pool_counts"] == {"total": 3, "human": 2, "auto": 1}
    assert summary_after["recent_discovery_runs"] == []

