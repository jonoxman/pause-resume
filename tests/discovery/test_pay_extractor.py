import csv
import sqlite3
from pathlib import Path

from resume_agent.core import db
from resume_agent.discovery import pay_extractor


def test_extract_compensation_formats_and_currencies():
    r1 = pay_extractor.extract_compensation("Base salary: $60,000 per year + health benefits")
    assert r1 == {
        "pay_display": "60000 USD/year",
        "pay_min": 60000.0,
        "pay_max": 60000.0,
        "pay_currency": "USD",
        "pay_period": "year",
    }

    r2 = pay_extractor.extract_compensation("Pay: $50 - $80/hr", location="Toronto, ON, Canada")
    assert r2 == {
        "pay_display": "50-80 CAD/hour",
        "pay_min": 50.0,
        "pay_max": 80.0,
        "pay_currency": "CAD",
        "pay_period": "hour",
    }

    r3 = pay_extractor.extract_compensation("Compensation: CA$80,000 - CA$120,000 annually + equity + 401k")
    assert r3 == {
        "pay_display": "80000-120000 CAD/year",
        "pay_min": 80000.0,
        "pay_max": 120000.0,
        "pay_currency": "CAD",
        "pay_period": "year",
    }

    r4 = pay_extractor.extract_compensation("Salary £45,000 - £55,000 per annum", location="London, UK")
    assert r4["pay_display"] == "45000-55000 GBP/year"
    assert r4["pay_currency"] == "GBP"

    r5 = pay_extractor.extract_compensation("€65,000 - €80,000 / year", location="Berlin, Germany")
    assert r5["pay_display"] == "65000-80000 EUR/year"
    assert r5["pay_currency"] == "EUR"

    r6 = pay_extractor.extract_compensation("S/ 8,000 - S/ 10,000 monthly", location="Lima, Perú")
    assert r6["pay_display"] == "8000-10000 PEN/month"
    assert r6["pay_currency"] == "PEN"
    assert r6["pay_period"] == "month"

    r7 = pay_extractor.extract_compensation("$32.50/hour", location="Austin, TX")
    assert r7["pay_display"] == "32.5 USD/hour"
    assert r7["pay_min"] == 32.5

    r8 = pay_extractor.extract_compensation("$120k-$150k + bonus + RSUs")
    assert r8["pay_display"] == "120000-150000 USD/year"


def test_extract_compensation_ignores_non_pay_numbers():
    r = pay_extractor.extract_compensation(
        "5+ years of Python experience. 401k match, 100% remote, 500+ employees."
    )
    assert r == {
        "pay_display": None,
        "pay_min": None,
        "pay_max": None,
        "pay_currency": None,
        "pay_period": None,
    }


def test_db_pay_columns_migration_and_csv_export(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    # Simulate legacy DB without pay_* columns
    conn = sqlite3.connect(db_path)
    conn.execute(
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
            fit_score INTEGER,
            fit_reason TEXT,
            tailored_tex_path TEXT,
            tailored_pdf_path TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()

    db.init_db(db_path)
    jid, inserted = db.upsert_job(
        dedupe_key="pay-test-1",
        canonical_url="https://example.com/jobs/1",
        company="Acme",
        role="ML Engineer",
        job_id="1",
        ats_type="greenhouse",
        source="test",
        raw_text="ML Engineer paying 80000-120000 CAD/year",
        location="Toronto, ON",
        db_path=db_path,
    )
    assert inserted is True

    pay_info = pay_extractor.extract_compensation(
        "80000-120000 CAD/year",
        location="Toronto, ON",
    )
    updated = db.update_job_pay(jid, pay_info, db_path=db_path)
    assert updated["pay_display"] == "80000-120000 CAD/year"
    assert updated["pay_min"] == 80000.0
    assert updated["pay_max"] == 120000.0
    assert updated["pay_currency"] == "CAD"
    assert updated["pay_period"] == "year"

    fetched = db.get_job(jid, db_path=db_path)
    assert fetched["pay_display"] == "80000-120000 CAD/year"
    listed = db.list_jobs(db_path=db_path)
    assert listed[0]["pay_display"] == "80000-120000 CAD/year"

    csv_path = db.export_summary_csv(csv_path=tmp_path / "summary.csv", db_path=db_path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["Pay"] == "80000-120000 CAD/year"
