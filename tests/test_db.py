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
        assert {"jobs", "application_answers", "job_events"}.issubset(tables)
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
