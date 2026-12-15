from __future__ import annotations

import copy
import csv
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader
from resume_agent.ops import dashboard
from resume_agent.core import db


def _write_test_apply_config(path: Path) -> Path:
    cfg = copy.deepcopy(config_loader.load_apply_config())
    cfg["dashboard"] = {
        "host": "127.0.0.1",
        "port": 8765,
        "auto_open_browser": False,
    }
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _write_test_operations_config(
    path: Path,
    *,
    stale_review_days: int = 7,
    followup_after_days: int = 10,
    backup_keep_count: int = 3,
) -> Path:
    cfg = copy.deepcopy(config_loader.load_operations_config(missing_ok=True))
    cfg["lifecycle"]["stale_review_days"] = stale_review_days
    cfg["lifecycle"]["followup_after_days"] = followup_after_days
    cfg["maintenance"]["backup_keep_count"] = backup_keep_count
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _seed_phase5_fixture(tmp_path: Path) -> dict[str, Any]:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"

    pdf_path = tailored_dir / "acme_swe.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%phase5\n%%EOF\n")

    apply_cfg_path = _write_test_apply_config(tmp_path / "apply.yaml")
    ops_cfg_path = _write_test_operations_config(tmp_path / "operations.yaml")
    filters_cfg_path = tmp_path / "filters.yaml"
    filters_tpl = Path("templates/config/filters.example.yaml")
    if filters_tpl.is_file():
        filters_cfg_path.write_text(filters_tpl.read_text(encoding="utf-8"), encoding="utf-8")

    db.init_db(db_path)

    job1_id, _ = db.upsert_job(
        raw_text="Acme Corp Backend Python Engineer role.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme Corp",
        role="Backend Python Engineer",
        job_id="101",
        ats_type="greenhouse",
        source="ats:greenhouse:acme",
        status="DISCOVERED",
        location="Waterloo, ON",
        db_path=db_path,
    )
    db.update_tailoring_result(
        job1_id,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong Python alignment.",
        tailored_pdf_path="tailored_resumes/acme_swe.pdf",
        db_path=db_path,
    )

    job2_id, _ = db.upsert_job(
        raw_text="Beta AI ML Engineer role.",
        canonical_url="https://jobs.lever.co/beta/202",
        company="Beta AI",
        role="ML Engineer",
        job_id="202",
        ats_type="lever",
        source="jobspy:indeed",
        status="DISCOVERED",
        location="Remote",
        db_path=db_path,
    )
    db.update_tailoring_result(
        job2_id,
        status="TAILORED",
        fit_score=7,
        fit_reason="Good ML fit.",
        db_path=db_path,
    )

    job3_id, _ = db.upsert_job(
        raw_text="Gamma Systems Platform Engineer role.",
        canonical_url="https://jobs.ashbyhq.com/gamma/303",
        company="Gamma Systems",
        role="Platform Engineer",
        job_id="303",
        ats_type="ashby",
        source="manual",
        status="PREFILTER_PASSED",
        location="Toronto, ON",
        db_path=db_path,
    )
    db.update_job_status(job3_id, "PREFILTER_PASSED", fit_score=5, db_path=db_path)

    return {
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "apply_cfg_path": apply_cfg_path,
        "ops_cfg_path": ops_cfg_path,
        "filters_cfg_path": filters_cfg_path,
        "job1_id": job1_id,
        "job2_id": job2_id,
        "job3_id": job3_id,
    }


def _make_client(fx: dict[str, Any], tmp_path: Path) -> TestClient:
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        filters_path=fx.get("filters_cfg_path"),
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
    )
    return TestClient(app)


def test_phase5_job_lifecycle_endpoint_and_csv(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # Disallowed statuses rejected with 422
    for bad_status in ("DISCOVERED", "REJECTED_RULES", "BOGUS_STATUS"):
        resp = client.post(
            f"/api/jobs/{fx['job1_id']}/lifecycle",
            json={"status": bad_status},
        )
        assert resp.status_code == 422

    # Invalid follow_up_at rejected with 422
    bad_date = client.post(
        f"/api/jobs/{fx['job1_id']}/lifecycle",
        json={"status": "SUBMITTED", "follow_up_at": "12/01/2026"},
    )
    assert bad_date.status_code == 422

    # Missing job returns 404
    missing = client.post(
        "/api/jobs/99999/lifecycle",
        json={"status": "SCREENING"},
    )
    assert missing.status_code == 404

    # Valid progression SUBMITTED -> SCREENING -> INTERVIEWING -> OFFER
    r_sub = client.post(
        f"/api/jobs/{fx['job1_id']}/lifecycle",
        json={
            "status": "SUBMITTED",
            "follow_up_at": "2026-12-01",
            "interview_stage": "Application Sent",
            "outcome_notes": "Submitted via Greenhouse",
            "note": "Applied in dashboard",
        },
    )
    assert r_sub.status_code == 200
    d_sub = r_sub.json()
    assert d_sub["status"] == "SUBMITTED"
    assert d_sub["applied_at"] is not None
    assert d_sub["follow_up_at"] == "2026-12-01"
    assert d_sub["interview_stage"] == "Application Sent"
    assert d_sub["outcome_notes"] == "Submitted via Greenhouse"
    assert d_sub["has_pdf"] is True

    r_int = client.post(
        f"/api/jobs/{fx['job1_id']}/lifecycle",
        json={
            "status": "INTERVIEWING",
            "interview_stage": "Technical Round 1",
            "outcome_notes": "45-min Python coding interview",
            "note": "Passed recruiter screen",
        },
    )
    assert r_int.status_code == 200
    d_int = r_int.json()
    assert d_int["status"] == "INTERVIEWING"
    assert d_int["interview_stage"] == "Technical Round 1"
    assert d_int["follow_up_at"] == "2026-12-01"

    # CSV refreshed with lifecycle columns
    assert fx["csv_path"].is_file()
    with fx["csv_path"].open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    acme_row = next(r for r in rows if int(r["DB_ID"]) == fx["job1_id"])
    assert acme_row["Status"] == "INTERVIEWING"
    assert acme_row["Follow_Up_At"] == "2026-12-01"
    assert acme_row["Interview_Stage"] == "Technical Round 1"
    assert acme_row["Outcome_Notes"] == "45-min Python coding interview"

    # Empty string clears follow_up_at, interview_stage, and outcome_notes
    r_clear = client.post(
        f"/api/jobs/{fx['job1_id']}/lifecycle",
        json={
            "status": "OFFER",
            "follow_up_at": "",
            "interview_stage": "",
            "outcome_notes": "",
        },
    )
    assert r_clear.status_code == 200
    d_clear = r_clear.json()
    assert d_clear["status"] == "OFFER"
    assert d_clear["follow_up_at"] is None
    assert d_clear["interview_stage"] is None
    assert d_clear["outcome_notes"] is None


def test_phase5_analytics_and_attention_endpoint(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)

    # Progress job1 to OFFER so funnel covers DISCOVERED -> OFFER
    db.update_job_lifecycle(
        fx["job1_id"],
        status="SUBMITTED",
        follow_up_at="2020-01-01",  # overdue follow-up
        db_path=fx["db_path"],
        csv_path=fx["csv_path"],
    )
    db.update_job_lifecycle(
        fx["job1_id"],
        status="INTERVIEWING",
        interview_stage="Onsite",
        db_path=fx["db_path"],
        csv_path=fx["csv_path"],
    )
    db.update_job_lifecycle(
        fx["job1_id"],
        status="OFFER",
        db_path=fx["db_path"],
        csv_path=fx["csv_path"],
    )

    # Make job2 (TAILORED) stale beyond 7 days and add an unanswered question
    old_ts = (datetime.now(timezone.utc) - timedelta(days=12)).replace(microsecond=0).isoformat()
    conn = db.get_connection(fx["db_path"])
    try:
        with conn:
            conn.execute(
                "UPDATE jobs SET updated_at = ?, created_at = ? WHERE id = ?",
                (old_ts, old_ts, fx["job2_id"]),
            )
    finally:
        conn.close()

    # Add a submitted job with overdue follow_up_at
    job4_id, _ = db.upsert_job(
        raw_text="Delta Cloud SWE role.",
        canonical_url="https://boards.greenhouse.io/delta/404",
        company="Delta Cloud",
        role="Backend SWE",
        job_id="404",
        ats_type="greenhouse",
        source="ats:greenhouse:delta",
        status="SUBMITTED",
        db_path=fx["db_path"],
    )
    db.update_job_lifecycle(
        job4_id,
        status="SUBMITTED",
        follow_up_at="2020-05-01",
        db_path=fx["db_path"],
        csv_path=fx["csv_path"],
    )
    db.upsert_application_answer(fx["job2_id"], "Why Beta AI?", None, source="human", db_path=fx["db_path"])

    client = _make_client(fx, tmp_path)
    resp = client.get("/api/analytics")
    assert resp.status_code == 200
    data = resp.json()

    assert data["total_jobs"] == 4
    assert data["funnel_counts"]["DISCOVERED"] == 4
    assert data["funnel_counts"]["PREFILTER_PASSED"] == 4
    assert data["funnel_counts"]["TAILORED"] == 3
    assert data["funnel_counts"]["SUBMITTED"] == 2
    assert data["funnel_counts"]["INTERVIEWING"] == 1
    assert data["funnel_counts"]["OFFER"] == 1
    assert [s["stage"] for s in data["funnel_stages"]] == list(db.FUNNEL_STAGES)
    assert data["conversion_rates"]["SUBMITTED_to_OFFER"] == 50.0
    assert "greenhouse" in data["by_ats"]
    assert "ats" in data["by_source"]
    assert data["fit_score_buckets"]["8-10"]["offer"] == 1
    assert "attention" not in data

    attention = db.get_attention_items(
        stale_review_days=7,
        followup_after_days=10,
        db_path=fx["db_path"],
    )
    assert [j["id"] for j in attention["expiring_tailored"]] == [fx["job2_id"]]
    assert [j["id"] for j in attention["followups_due"]] == [job4_id]
    assert attention["pending_unanswered"] == 1


def test_phase5_answer_vault_crud(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # Seed an Auto entry and a Human entry directly in the centralized answer_pool
    auto_row = db.upsert_pool_answer(
        "Why Acme Corp?",
        "Acme builds developer tools I use daily.",
        tag="Auto",
        db_path=fx["db_path"],
    )

    # Create standalone Human answer via /api/answer-vault alias
    r_create = client.post(
        "/api/answer-vault",
        json={
            "question_text": "What is your work authorization status?",
            "answer_text": "Authorized to work in Canada and the US.",
            "tag": "Human",
        },
    )
    assert r_create.status_code == 200
    created = r_create.json()
    assert created["tag"] == "Human"
    vault_id = created["id"]

    # Reject empty / sentinel / invalid tag on create
    assert client.post(
        "/api/answer-vault",
        json={"question_text": "Empty ans", "answer_text": "   "},
    ).status_code == 422
    assert client.post(
        "/api/answer-vault",
        json={"question_text": "Sentinel ans", "answer_text": "FILL_ME"},
    ).status_code == 422
    assert client.post(
        "/api/answer-pool",
        json={"question_text": "Invalid tag", "answer_text": "Valid", "tag": "llm_draft"},
    ).status_code == 422

    # List, counts & search via ?q=, ?search=, and ?tag=
    r_list = client.get("/api/answer-vault")
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 2
    assert r_list.json()["counts"] == {"total": 2, "human": 1, "auto": 1}

    r_q = client.get("/api/answer-vault?q=authorization")
    assert r_q.status_code == 200
    assert r_q.json()["total"] == 1
    assert r_q.json()["items"][0]["id"] == vault_id

    r_search = client.get("/api/answer-pool?search=Acme")
    assert r_search.status_code == 200
    assert r_search.json()["total"] == 1
    assert r_search.json()["items"][0]["id"] == auto_row["id"]

    r_tag = client.get("/api/answer-pool?tag=Auto")
    assert r_tag.status_code == 200
    assert r_tag.json()["total"] == 1
    assert r_tag.json()["items"][0]["tag"] == "Auto"
    assert client.get("/api/answer-pool?tag=Other").status_code == 422

    # Update answer_text and question_text via PUT (also promotes Auto -> Human)
    r_put = client.put(
        f"/api/answer-vault/{auto_row['id']}",
        json={
            "question_text": "Why do you want to work at Acme Corp?",
            "answer_text": "Yes, I build tools with Acme every day.",
        },
    )
    assert r_put.status_code == 200
    updated = r_put.json()
    assert updated["question_text"] == "Why do you want to work at Acme Corp?"
    assert updated["answer_text"] == "Yes, I build tools with Acme every day."
    assert updated["tag"] == "Human"

    # Duplicate normalized question collision -> 422
    assert client.put(
        f"/api/answer-vault/{vault_id}",
        json={
            "question_text": "  why do you want to work at acme corp? * ",
            "answer_text": "Duplicate collision",
        },
    ).status_code == 422

    # Reject empty / sentinel / missing on PUT
    assert client.put(
        f"/api/answer-vault/{vault_id}",
        json={"answer_text": "PAUSE_FOR_HUMAN"},
    ).status_code == 422
    assert client.put(
        f"/api/answer-vault/{vault_id}",
        json={"answer_text": ""},
    ).status_code == 422
    assert client.put(
        "/api/answer-vault/99999",
        json={"answer_text": "Valid text"},
    ).status_code == 404

    # Delete
    r_del = client.delete(f"/api/answer-vault/{vault_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert client.delete(f"/api/answer-vault/{vault_id}").status_code == 404


def test_phase5_company_overrides_endpoints(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    filters_template = Path("templates/config/filters.example.yaml")
    filters_before = filters_template.read_text(encoding="utf-8")

    # Legacy /api/company-overrides endpoints are retired
    assert client.get("/api/company-overrides").status_code == 404
    assert client.post("/api/company-overrides", json={"company": "Acme Corp", "rule": "preferred"}).status_code == 404

    # Add preferred & blocked rules to active filter preset
    r_pref = client.post(
        "/api/filters/company-rule",
        json={"company": "Acme Corp", "rule": "preferred"},
    )
    assert r_pref.status_code == 200
    assert "Acme Corp" in r_pref.json()["preferred_companies"]

    r_blk = client.post(
        "/api/filters/company-rule",
        json={"company": "Spam Recruiter LLC", "rule": "blocked"},
    )
    assert r_blk.status_code == 200
    assert "Spam Recruiter LLC" in r_blk.json()["blocked_companies"]

    # Switch preferred -> blocked moves company across lists (case-insensitive dedupe)
    r_move = client.post(
        "/api/filters/company-rule",
        json={"company": "acme corp", "rule": "blocked"},
    )
    assert r_move.status_code == 200
    assert all(c.lower() != "acme corp" for c in r_move.json()["preferred_companies"])
    assert "acme corp" in r_move.json()["blocked_companies"]

    # Invalid rule or empty company -> 422
    assert client.post(
        "/api/filters/company-rule",
        json={"company": "", "rule": "preferred"},
    ).status_code == 422
    assert client.post(
        "/api/filters/company-rule",
        json={"company": "Test Co", "rule": "ignore"},
    ).status_code == 422

    # Remove rule
    r_none = client.post(
        "/api/filters/company-rule",
        json={"company": "Acme Corp", "rule": "none"},
    )
    assert r_none.status_code == 200
    assert all(c.lower() != "acme corp" for c in r_none.json()["blocked_companies"])

    assert filters_template.read_text(encoding="utf-8") == filters_before


def test_phase5_ops_runs_and_backup_endpoints(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    run_id = db.start_pipeline_run(
        trigger="manual",
        profile_name="swe_entry",
        notes="Phase 5 test run",
        db_path=fx["db_path"],
    )
    db.finish_pipeline_run(
        run_id,
        status="completed",
        discovered_count=15,
        prefilter_passed_count=6,
        tailored_count=4,
        drafted_count=3,
        stale_closed_count=1,
        error_count=0,
        digest_path="data/digests/2026-11-26.md",
        db_path=fx["db_path"],
    )

    client = _make_client(fx, tmp_path)

    r_runs = client.get("/api/ops/runs?limit=10")
    assert r_runs.status_code == 200
    runs_payload = r_runs.json()
    assert runs_payload["total"] == 1
    assert runs_payload["items"][0]["id"] == run_id
    assert runs_payload["items"][0]["status"] == "completed"
    assert runs_payload["items"][0]["tailored_count"] == 4

    r_backup = client.post("/api/ops/backup")
    assert r_backup.status_code == 200
    b_data = r_backup.json()
    assert b_data["filename"].startswith("jobs_")
    assert b_data["filename"].endswith(".db")
    assert b_data["timestamp"]

    backup_file = fx["backup_dir"] / b_data["filename"]
    assert backup_file.is_file()
    conn = sqlite3.connect(str(backup_file))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()

    # Missing DB returns 404
    missing_client = TestClient(
        dashboard.create_app(
            db_path=tmp_path / "does_not_exist.db",
            apply_config_path=fx["apply_cfg_path"],
            operations_path=fx["ops_cfg_path"],
            digest_dir=fx["digest_dir"],
            backup_dir=fx["backup_dir"],
            project_root=tmp_path,
        )
    )
    assert missing_client.post("/api/ops/backup").status_code == 404


def test_phase5_ops_digest_latest_and_path_jailing(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # Empty / non-existent digest dir -> exists=False
    r_empty = client.get("/api/ops/digest/latest")
    assert r_empty.status_code == 200
    empty_data = r_empty.json()
    assert empty_data["exists"] is False
    assert empty_data["filename"] is None
    assert empty_data["text"] == ""

    # Create two digests and an outside secret file
    fx["digest_dir"].mkdir(parents=True, exist_ok=True)
    older = fx["digest_dir"] / "2026-11-24.md"
    newer = fx["digest_dir"] / "2026-11-25.md"
    older.write_text("# Digest 2026-11-24\nOld run\n", encoding="utf-8")
    newer.write_text("# Digest 2026-11-25\n- Tailored: 4\n", encoding="utf-8")
    older_ts = (datetime.now(timezone.utc) - timedelta(days=1)).timestamp()
    os.utime(older, (older_ts, older_ts))

    outside_secret = tmp_path / "outside_secret.md"
    outside_secret.write_text("TOP SECRET", encoding="utf-8")

    r_latest = client.get("/api/ops/digest/latest")
    assert r_latest.status_code == 200
    latest = r_latest.json()
    assert latest["exists"] is True
    assert latest["filename"] == "2026-11-25.md"
    assert latest["date"] == "2026-11-25"
    assert "# Digest 2026-11-25" in latest["text"]
    assert latest["content"] == latest["text"]

    # Explicit valid file inside digest_dir works
    r_named = client.get("/api/ops/digest/2026-11-24.md")
    assert r_named.status_code == 200
    assert r_named.json()["filename"] == "2026-11-24.md"

    # Path traversal outside data/digests/ MUST return 403
    assert client.get("/api/ops/digest/latest?file=../../outside_secret.md").status_code == 403
    assert client.get(f"/api/ops/digest/latest?file={outside_secret}").status_code == 403
    assert client.get("/api/ops/digest/..%2F..%2Foutside_secret.md").status_code == 403

    # Symlink escaping digest_dir MUST return 403 when OS permits symlink creation
    escape_link = fx["digest_dir"] / "2099-01-01.md"
    try:
        escape_link.symlink_to(outside_secret)
    except OSError:
        escape_link = None
    if escape_link is not None:
        assert client.get("/api/ops/digest/latest").status_code == 403
        assert client.get("/api/ops/digest/2099-01-01.md").status_code == 403


def test_phase5_frontend_assets_and_zero_external_cdns(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    static_dir = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static"
    html = client.get("/").text
    css = "\n".join(client.get(f"/static/{p.name}").text for p in sorted(static_dir.glob("*.css")))
    js = "\n".join(client.get(f"/static/{p.name}").text for p in sorted(static_dir.glob("*.js")))

    # Zero external CDN references
    for blob in (html, css, js):
        assert "cdn." not in blob.lower()
        assert "unpkg.com" not in blob.lower()
        assert "jsdelivr" not in blob.lower()
        assert "fonts.googleapis.com" not in blob.lower()

    # Phase 4 IDs preserved + Phase 5 IDs present
    for dom_id in (
        'id="filter-status"',
        'id="jobs-table"',
        'id="lifecycle-status"',
        'id="lifecycle-follow-up"',
        'id="lifecycle-stage"',
        'id="lifecycle-notes"',
        'id="save-lifecycle-btn"',
        'id="prefer-company-btn"',
        'id="block-company-btn"',
        'id="tab-analytics"',
        'id="funnel-chart-wrap"',
        'id="tab-vault"',
        'id="vault-search"',
        'id="vault-add-form"',
        'id="tab-filters"',
        'id="tab-ops"',
        'id="run-daily-btn"',
        'id="run-maintenance-btn"',
        'id="run-backup-btn"',
        'id="jobs-intake-toggle-btn"',
        'id="jobs-intake-panel"',
        'id="jobs-intake-profile"',
        'id="refilter-jobs-btn"',
        'id="jobs-filters-toggle-btn"',
        'id="tailor-job-pdf-btn"',
        'id="vault-panel-app-profile"',
        'id="sources-subtabs-bar"',
        'id="sources-panel-boards"',
        'id="sources-panel-runs"',
        'id="sources-extra-panels"',
        'id="settings-subtabs-bar"',
        'id="tab-operations"',
        'id="settings-config-panels"',
        'id="pipeline-runs-tbody"',
        'id="digest-viewer"',
        'id="digest-date-select"',
        'id="brand-home-btn"',
        'id="tab-home"',
        'id="home-markdown"',
        'id="detail-posting-section"',
        'id="detail-posting-text"',
        'id="boards-table"',
        'id="boards-add-tbody"',
        'id="danger-zone-card"',
    ):
        assert dom_id in html

    # Shortened button/control labels
    for label in (
        "+ Add Job",
        "Add &amp; Filter",
        ">Skip<",
        ">Apply<",
        ">Save<",
        ">Prefer<",
        ">Block<",
        ">Open PDF<",
        "+ Add Answer",
        ">Header<",
        ">Template<",
        ">Application Profile<",
        ">Run Full Pipeline<",
        ">Run All Maintenance<",
        ">Backup DB<",
    ):
        assert label in html

    assert "bindResponsiveRow" in js

    # Removed Attention, legacy Company Overrides, & deprecated per-job Q&A DOM elements
    for removed_id in (
        'id="an-attention-total"',
        'id="attention-expiring-list"',
        'id="attention-followups-list"',
        'id="overrides-tbody"',
        'id="detail-answers-section"',
        'id="open-answer-pool-btn"',
    ):
        assert removed_id not in html
    assert ">Open Q&amp;A Pool<" not in html

    # T6 header, tabs order, SVG icons, ATS options, and sibling script tags
    assert "<title>Pause-Resume</title>" in html
    assert 'id="brand-home-btn"' in html
    assert ">Pause-Resume</button>" in html
    assert "Localhost Operations Dashboard" not in html
    assert '<select id="jobs-intake-profile">' in html
    assert "http://www.w3.org/2000/svg" in html
    assert "theme-icon-sun" in html
    assert "theme-icon-moon" in html
    for script_src in (
        "/static/profile_tab.js",
        "/static/filters_tab.js",
        "/static/sources_tab.js",
        "/static/operations_tab.js",
        "/static/settings_tab.js",
    ):
        assert script_src in html

    tab_positions = [
        html.index('data-tab="jobs"'),
        html.index('data-tab="resume-bank"'),
        html.index('data-tab="filters"'),
        html.index('data-tab="boards"'),
        html.index('data-tab="vault"'),
        html.index('data-tab="analytics"'),
        html.index('data-tab="operations"'),
        html.index('id="topbar-settings-btn"'),
    ]
    assert tab_positions == sorted(tab_positions)
    assert 'data-tab-target="ops"' in html

    for ats in (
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
    ):
        assert f'<option value="{ats}">{ats}</option>' in html

    assert "createElementNS" in js
    assert "http://www.w3.org/2000/svg" in js
    assert "buildMarkdownTable" in js
    assert "parseTableAlignments" in js
    assert "formatLocationSummary" in js
    assert "attachScrollJumpTop" in js
    assert "makeCardCollapsible" in js
    assert "window.PauseResume" in js
    assert "pause-resume:tab" in js
    assert "pause-resume:rb-subtab" in js
    assert "pause-resume:refresh" in js
    assert "/api/jobs/refilter" in js
    assert "/api/filters/company-rule" in js
    assert "/tailor" in js
    assert ".digest-table" in css
    assert ".scrollable-list-box" in css
    assert ".jump-top-btn" in css
    assert ".collapse-toggle-btn" in css
    assert "flex-wrap: nowrap" in css
    assert "about:blank" not in js


def test_phase5_non_terminal_followup_appears_in_analytics_and_clears_on_terminal(tmp_path: Path):
    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # Saving a past follow_up_at on READY_FOR_REVIEW (without changing to SUBMITTED) appears in Follow-Ups Due
    r_save = client.post(
        f"/api/jobs/{fx['job1_id']}/lifecycle",
        json={
            "status": "READY_FOR_REVIEW",
            "follow_up_at": "2020-06-15",
            "outcome_notes": "Ping hiring manager",
        },
    )
    assert r_save.status_code == 200
    assert r_save.json()["status"] == "READY_FOR_REVIEW"
    assert r_save.json()["follow_up_at"] == "2020-06-15"

    r_an1 = client.get("/api/analytics")
    assert r_an1.status_code == 200
    assert "attention" not in r_an1.json()
    due_ids_1 = [j["id"] for j in db.get_attention_items(db_path=fx["db_path"])["followups_due"]]
    assert fx["job1_id"] in due_ids_1

    # Moving the same job to a terminal status excludes it from Follow-Ups Due even if follow_up_at remains set
    for term_status in ("REJECTED", "GHOSTED", "CLOSED_OR_SKIPPED", "OFFER"):
        r_term = client.post(
            f"/api/jobs/{fx['job1_id']}/lifecycle",
            json={"status": term_status},
        )
        assert r_term.status_code == 200
        due_ids_term = [j["id"] for j in db.get_attention_items(db_path=fx["db_path"])["followups_due"]]
        assert fx["job1_id"] not in due_ids_term


def test_phase5_browser_ui_digest_gfm_tables_xss_and_lifecycle_refresh(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_phase5_fixture(tmp_path)
    fx["digest_dir"].mkdir(parents=True, exist_ok=True)
    (fx["digest_dir"] / "2026-11-28.md").write_text(
        "\n".join(
            [
                "# Daily Pipeline Digest — 2026-11-28",
                "",
                "## Run Metrics",
                "",
                "| Metric | Count | Center | Plain |",
                "| :--- | ---: | :---: | --- |",
                "| **Tailored** | `12` | Core \\| Infra | <script>window.__xss=1</script><img src=x onerror=\"window.__xss=1\"> |",
                "| Errors | 0 | ok | safe |",
                "",
                "_None._",
            ]
        ),
        encoding="utf-8",
    )

    client = _make_client(fx, tmp_path)
    analytics_hits: list[int] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()

            def handle_route(route):
                req = route.request
                from urllib.parse import urlsplit

                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                if parsed.path == "/api/analytics":
                    analytics_hits.append(1)

                body_bytes = req.post_data_buffer
                resp = client.request(
                    req.method,
                    path_qs,
                    content=body_bytes,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    import json as _json

                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=_json.dumps({"content": "# Pause-Resume Home\n\nWelcome."}),
                    )
                    return
                route.fulfill(
                    status=resp.status_code,
                    headers=dict(resp.headers),
                    body=resp.content,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # 0. Home is the default landing tab with zero clickable elements inside #tab-home
            assert page.locator("#tab-home.active").count() == 1
            assert page.locator("#tab-jobs.active").count() == 0
            assert page.locator("#tab-home a, #tab-home button, #tab-home input").count() == 0
            assert page.locator("#home-markdown").inner_text().strip() != ""

            # Switch to Jobs tab
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")

            # 1. Select Job 1 (TAILORED with PDF), set READY_FOR_REVIEW + past follow_up_at, click Save Outcome
            page.locator("#jobs-tbody tr").first.click()
            page.wait_for_selector("#detail-content:not(.hidden)")
            page.wait_for_timeout(30)
            assert page.locator("#detail-posting-section").evaluate("el => el.open") is False
            posting_text = page.locator("#detail-posting-text").text_content().strip()
            assert posting_text == "Acme Corp Backend Python Engineer role."
            page.locator("#detail-posting-section summary").click()
            assert page.locator("#detail-posting-section").evaluate("el => el.open") is True
            assert page.locator("#detail-posting-text").inner_text().strip() == "Acme Corp Backend Python Engineer role."
            initial_pdf_src = page.locator("#pdf-iframe").get_attribute("src")
            assert initial_pdf_src == f"/api/jobs/{fx['job1_id']}/pdf"

            hits_before_save = len(analytics_hits)
            page.select_option("#lifecycle-status", "READY_FOR_REVIEW")
            page.fill("#job-follow-up-date", "2020-05-10")
            page.click("#save-job-notes-btn")
            page.wait_for_timeout(150)

            # Saving lifecycle refreshed analytics immediately
            assert len(analytics_hits) >= hits_before_save + 1

            # Switching to Job 2 (no PDF) clears src without about:blank and collapses Job Posting
            page.locator("#jobs-tbody tr").nth(1).click()
            page.wait_for_timeout(30)
            assert page.locator("#pdf-iframe").get_attribute("src") is None
            assert page.locator("#detail-posting-section").evaluate("el => el.open") is False

            # 2. Switch to Analytics tab and verify GFM pipe-table rendering + XSS safety
            page.click('.tab-btn[data-tab="analytics"]')
            page.wait_for_selector("#digest-viewer table.digest-table")

            headers = page.locator("#digest-viewer table.digest-table thead th")
            assert headers.count() == 4
            assert headers.nth(0).evaluate("el => el.style.textAlign") == "left"
            assert headers.nth(1).evaluate("el => el.style.textAlign") == "right"
            assert headers.nth(2).evaluate("el => el.style.textAlign") == "center"
            assert headers.nth(3).evaluate("el => el.style.textAlign") == ""

            body_rows = page.locator("#digest-viewer table.digest-table tbody tr")
            assert body_rows.count() == 2
            row0_cells = body_rows.nth(0).locator("td")
            assert row0_cells.nth(0).locator("strong").inner_text() == "Tailored"
            assert row0_cells.nth(1).locator("code").inner_text() == "12"
            assert row0_cells.nth(1).evaluate("el => el.classList.contains('align-right')") is True
            assert row0_cells.nth(2).inner_text() == "Core | Infra"

            # XSS attempt rendered strictly as inert text; zero script/img tags injected
            assert "<script>" in row0_cells.nth(3).inner_text()
            assert page.locator("#digest-viewer script").count() == 0
            assert page.locator("#digest-viewer img").count() == 0
            assert page.evaluate("() => window.__xss") is None
            assert page.locator("#digest-viewer em").inner_text() == "None."

            # 3. Brand home button, KPI tab switch, boards dataset.boardId, and responsive checks
            page.click("#brand-home-btn")
            page.wait_for_selector("#tab-home.active")

            page.click("#brand-home-btn")
            page.wait_for_selector("#tab-home.active")

            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")

            boards_btn = page.locator('.tab-btn[data-tab="boards"]')
            if not boards_btn.is_visible():
                more_btn = page.locator(".topbar .overflow-more-btn")
                if more_btn.is_visible():
                    more_btn.click()
                    page.wait_for_timeout(40)
            boards_btn.click()
            page.wait_for_selector("#tab-boards.active")
            assert page.locator("#boards-tbody tr[data-board-id]").count() >= 1

            # Narrow viewport (480px): brand stays visible, top tabs & filter bar fit without horizontal overflow
            page.set_viewport_size({"width": 480, "height": 800})
            page.wait_for_timeout(120)
            jobs_btn = page.locator('.tab-btn[data-tab="jobs"]')
            if not jobs_btn.is_visible():
                more_btn = page.locator(".topbar .overflow-more-btn")
                if more_btn.is_visible():
                    more_btn.click()
                    page.wait_for_timeout(40)
            jobs_btn.click()
            page.wait_for_timeout(120)
            assert page.locator("#brand-home-btn").is_visible() is True
            tabs_fit = page.locator(".topbar .tabs").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert tabs_fit is True
            assert page.locator("#jobs-filter-bar.filter-bar-collapsed").count() == 1
            assert page.locator("#jobs-filters-toggle-btn").is_visible() is True
            filter_fit = page.locator("#jobs-filter-bar").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert filter_fit is True
        finally:
            browser.close()


def test_phase5_jobs_intake_and_ops_triggers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx = _seed_phase5_fixture(tmp_path)
    filters_cfg = tmp_path / "filters.yaml"
    filters_cfg.write_text(
        "active_profile: default\nprofiles:\n  default:\n    min_llm_fit_score: 6\n    require_keywords: []\n    exclude_title_keywords: []\n",
        encoding="utf-8",
    )

    spawned_calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_popen(argv, **kwargs):
        spawned_calls.append((list(argv), dict(kwargs)))
        return type("Proc", (), {"pid": 43210})()

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        filters_path=filters_cfg,
        operations_path=fx["ops_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
        popen_fn=_fake_popen,
    )
    client = TestClient(app)

    # 1. Empty intake rejected with 422
    bad_intake = client.post("/api/jobs/intake", json={"input_text": "   "})
    assert bad_intake.status_code == 422

    # 2. Valid intake uses a temporary jobs.txt and returns counts
    from resume_agent.discovery import prep_queue

    seen_jobs_files: list[tuple[Path, str]] = []

    def _fake_run_prep_queue(**kwargs):
        jf = Path(kwargs["jobs_file"])
        seen_jobs_files.append((jf, jf.read_text(encoding="utf-8")))
        return {
            "inserted": 1,
            "duplicates": 0,
            "fetch_failed": 0,
            "passed": 1,
            "rejected": 0,
            "staged": 1,
        }

    monkeypatch.setattr(prep_queue, "run_prep_queue", _fake_run_prep_queue)
    intake_resp = client.post(
        "/api/jobs/intake",
        json={"input_text": "Senior ML Engineer at TestCo\n===JOB===\nBackend Engineer", "profile": "default"},
    )
    assert intake_resp.status_code == 200
    intake_body = intake_resp.json()
    assert intake_body["ingested"] == 1
    assert intake_body["passed"] == 1
    assert intake_body["staged"] == 1
    assert len(seen_jobs_files) == 1
    assert "user_data" not in str(seen_jobs_files[0][0])
    assert "Senior ML Engineer" in seen_jobs_files[0][1]

    # 3. POST /api/ops/run-daily spawns cmd.exe /k call run_pipeline.bat --trigger dashboard
    daily_resp = client.post("/api/ops/run-daily")
    assert daily_resp.status_code == 200
    assert daily_resp.json()["spawned"] is True
    assert len(spawned_calls) == 1
    argv, kwargs = spawned_calls[0]
    assert argv[:3] == ["cmd.exe", "/k", "call"]
    assert argv[3].endswith("run_pipeline.bat")
    assert argv[4:] == ["--trigger", "dashboard"]

    # 4. POST /api/ops/run-daily returns 409 when PipelineLock is held by a live PID
    from resume_agent.core import ops_utils

    ops_cfg = config_loader.load_operations_config(fx["ops_cfg_path"], missing_ok=True)
    lock_path = (tmp_path / ops_cfg["pipeline"]["lockfile_path"]).resolve()
    live_lock = ops_utils.PipelineLock(lock_path).acquire()
    try:
        conflict_resp = client.post("/api/ops/run-daily")
        assert conflict_resp.status_code == 409
    finally:
        live_lock.release()

    # 5. POST /api/ops/maintenance invokes maintenance.run_maintenance and returns summary counts
    from resume_agent.ops import maintenance

    monkeypatch.setattr(
        maintenance,
        "run_maintenance",
        lambda **kwargs: {
            "dry_run": False,
            "links": {"checked": 5, "closed": 2},
            "ghosted": {"count": 1, "job_ids": [99]},
            "backup": {"backup_path": str(tmp_path / "backups" / "jobs_test.db")},
            "cleanup": {"deleted": 0},
        },
    )
    maint_resp = client.post("/api/ops/maintenance")
    assert maint_resp.status_code == 200
    maint_body = maint_resp.json()
    assert maint_body["links_checked"] == 5
    assert maint_body["links_closed"] == 2
    assert maint_body["ghosted_count"] == 1
    assert maint_body["backup_file"] == "jobs_test.db"


def test_phase5_responsive_shell_progressive_overflow_and_bounds(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_phase5_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()

            def handle_route(route):
                req = route.request
                from urllib.parse import urlsplit

                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    import json as _json

                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=_json.dumps({"content": "# Home\n\nReady."}),
                    )
                    return
                route.fulfill(
                    status=resp.status_code,
                    headers=dict(resp.headers),
                    body=resp.content,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Verify all filter-drawer toggles are labeled "More"
            for btn_id in ("jobs-filters-toggle-btn", "boards-filters-toggle-btn", "vault-filters-toggle-btn"):
                label = page.locator(f"#{btn_id}").evaluate("el => el.textContent.trim()")
                assert label == "More", f"Expected {btn_id} label to be 'More', got {label!r}"

            def assert_bounds_and_no_hscroll(tab_name: str):
                if tab_name == "home":
                    page.click("#brand-home-btn")
                elif tab_name == "ops":
                    page.click("#topbar-settings-btn")
                else:
                    btn = page.locator(f'.tab-btn[data-tab="{tab_name}"]')
                    if not btn.is_visible():
                        more_btn = page.locator(".topbar .overflow-more-btn")
                        if more_btn.is_visible():
                            more_btn.click()
                            page.wait_for_timeout(40)
                    btn.click()
                page.wait_for_selector(f"#tab-{tab_name}.active")
                page.wait_for_timeout(120)
                no_hscroll = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                assert no_hscroll is True, f"Horizontal overflow on tab={tab_name}"
                escaped = page.evaluate(
                    """() => {
                        const bad = [];
                        document.querySelectorAll('.tab-panel.active .filter-bar, .topbar .tabs').forEach(parent => {
                            const pr = parent.getBoundingClientRect();
                            if (pr.width <= 0) return;
                            const children = parent.querySelectorAll('input, select, button, .filter-group');
                            for (const ch of children) {
                                const cr = ch.getBoundingClientRect();
                                if (cr.width <= 0 || cr.height <= 0) continue;
                                if (cr.left < pr.left - 1 || cr.right > pr.right + 1) {
                                    bad.push({ id: ch.id || ch.className, cl: cr.left, cr: cr.right, pl: pr.left, pr: pr.right });
                                }
                            }
                        });
                        return bad;
                    }"""
                )
                assert escaped == [], f"Escaped controls on tab={tab_name}: {escaped}"

            for width in (1440, 900, 600, 420, 360):
                page.set_viewport_size({"width": width, "height": 820})
                page.wait_for_timeout(120)

                # Jobs tab checks
                assert_bounds_and_no_hscroll("jobs")
                search_w = page.locator("#filter-search").evaluate("el => el.getBoundingClientRect().width")
                assert search_w <= 230, f"Jobs search width {search_w} > 230 at {width}px"

                jobs_more_visible = page.locator("#jobs-filters-toggle-btn").is_visible()
                if width == 1440:
                    assert jobs_more_visible is False, "Jobs More button should be hidden at 1440px"
                    assert page.locator("#filter-status").is_visible() is True
                    assert page.locator("#clear-filters-btn").is_visible() is True
                elif width == 900:
                    assert jobs_more_visible is True, "Jobs More button should be visible at 900px"
                    # Progressive hiding keeps partial controls visible in primary row
                    visible_in_primary = page.locator("#jobs-filter-bar .filter-bar-primary .filter-group").count()
                    assert visible_in_primary >= 2, f"Expected >=2 filter groups in primary at 900px, got {visible_in_primary}"
                    assert page.locator("#jobs-filters-panel").evaluate("el => el.children.length") >= 1
                else:
                    assert jobs_more_visible is True, f"Jobs More button should be visible at {width}px"
                    # Expanding More drawer stays within card bounds
                    page.click("#jobs-filters-toggle-btn")
                    page.wait_for_timeout(40)
                    assert page.locator("#jobs-filters-panel.expanded").count() == 1
                    assert_bounds_and_no_hscroll("jobs")
                    page.click("#jobs-filters-toggle-btn")
                    page.wait_for_timeout(40)

                # Q&A (Vault) tab checks
                assert_bounds_and_no_hscroll("vault")
                vault_search_w = page.locator("#vault-search").evaluate("el => el.getBoundingClientRect().width")
                assert vault_search_w <= 230, f"Vault search width {vault_search_w} > 230 at {width}px"
                vault_more_visible = page.locator("#vault-filters-toggle-btn").is_visible()
                vault_collapsed = page.locator("#vault-filter-bar.filter-bar-collapsed").count() == 1
                assert vault_more_visible is vault_collapsed, f"Vault More visibility mismatch at {width}px"
                if width in (1440, 900):
                    assert vault_more_visible is False, f"Vault More button should be hidden at {width}px"

                # Other tabs
                for extra_tab in ("boards", "operations", "ops", "home", "analytics", "resume-bank", "filters"):
                    assert_bounds_and_no_hscroll(extra_tab)
        finally:
            browser.close()
