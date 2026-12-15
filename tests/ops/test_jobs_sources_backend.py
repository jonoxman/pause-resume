from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from resume_agent import PROJECT_ROOT
from resume_agent.core import db
from resume_agent.filtering import fit_recalculator
from resume_agent.ops import dashboard


class _FakeLLM:
    def __init__(self, responses: list[str] | str) -> None:
        if isinstance(responses, str):
            self._responses = [responses]
        else:
            self._responses = list(responses)
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


def _setup_isolated_env(tmp_path: Path) -> dict[str, Path]:
    import shutil

    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    bank_dir = user_dir / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    for name in ("profile", "filters", "sources", "settings"):
        shutil.copy2(
            PROJECT_ROOT / "templates" / "config" / f"{name}.example.yaml",
            cfg_dir / f"{name}.yaml",
        )
    return {
        "project_root": tmp_path,
        "user_dir": user_dir,
        "db_path": tmp_path / "data" / "jobs.db",
        "bank_dir": bank_dir,
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "settings_path": cfg_dir / "settings.yaml",
        "jobs_file": user_dir / "jobs.txt",
        "prompts_dir": tmp_path / "data" / "prompts",
        "queue_dir": tmp_path / "queue",
        "tailored_dir": tmp_path / "tailored_resumes",
    }


def test_db_idempotent_column_migration_and_helpers(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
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
            fit_score INTEGER,
            fit_reason TEXT,
            tailored_tex_path TEXT,
            tailored_pdf_path TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO jobs (
            id, dedupe_key, company, role, raw_text, status, fit_score, fit_reason, created_at, updated_at
        ) VALUES (
            1, 'k1', 'Acme', 'ML Engineer', 'Python PyTorch SQL', 'REJECTED_LLM', 5, 'Initial LLM reason',
            '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.commit()
    conn.close()

    # Clear cache so init_db runs cleanly on this new path
    db.init_db(db_file)
    db.init_db(db_file)

    check_conn = db.get_connection(db_file)
    try:
        cols = {r["name"] for r in check_conn.execute("PRAGMA table_info(jobs)").fetchall()}
    finally:
        check_conn.close()

    assert {"resume_match_score", "deterministic_fit_reason", "user_notes", "follow_up_date"}.issubset(cols)

    job = db.get_job(1, db_path=db_file)
    assert job is not None
    assert job["resume_match_score"] is None
    assert job["user_notes"] is None

    # Deterministic fit preserves LLM fit_score & fit_reason
    det_job = db.update_deterministic_fit(1, 8, "BM25=0.80, Skills=0.75", db_path=db_file)
    assert det_job["resume_match_score"] == 8
    assert det_job["deterministic_fit_reason"] == "BM25=0.80, Skills=0.75"
    assert det_job["fit_score"] == 5
    assert det_job["fit_reason"] == "Initial LLM reason"

    # LLM fit upgrade when previously rejected and score >= threshold
    up_job, upgraded = db.update_llm_fit(1, 8, "Strong match", fit_threshold=7, db_path=db_file)
    assert upgraded is True
    assert up_job["status"] == "AI_FILTER_PASSED"
    assert up_job["fit_score"] == 8

    # Never downgrade AI_FILTER_PASSED even if score drops
    kept_job, downgraded_flag = db.update_llm_fit(1, 3, "Lower score", fit_threshold=7, db_path=db_file)
    assert downgraded_flag is False
    assert kept_job["status"] == "AI_FILTER_PASSED"
    assert kept_job["fit_score"] == 3

    # Notes & follow_up_date
    noted = db.update_job_notes(1, user_notes="Ping recruiter", follow_up_date="2026-12-20", db_path=db_file)
    assert noted["user_notes"] == "Ping recruiter"
    assert noted["follow_up_date"] == "2026-12-20"
    assert len(db.list_jobs(search="Ping recruiter", db_path=db_file)) == 1

    with pytest.raises(ValueError):
        db.update_job_notes(1, follow_up_date="12/20/2026", db_path=db_file)

    # Bulk update & delete
    jid2, _ = db.upsert_job(raw_text="Second role", company="Beta", role="SWE", db_path=db_file)
    assert db.bulk_update_job_status([1, jid2], "CLOSED_OR_SKIPPED", note="Bulk skip", db_path=db_file) == 2
    assert db.get_job(jid2, db_path=db_file)["status"] == "CLOSED_OR_SKIPPED"
    assert db.bulk_delete_jobs([jid2], db_path=db_file) == 1
    assert db.get_job(jid2, db_path=db_file) is None


def test_fit_recalculator_deterministic_and_llm_status_rules(tmp_path: Path) -> None:
    env = _setup_isolated_env(tmp_path)
    db_file = env["db_path"]

    jid_rej, _ = db.upsert_job(
        raw_text="Build PyTorch, Python, FastAPI, Docker, PostgreSQL ML evaluation harnesses.",
        company="TensorLab",
        role="ML Engineer",
        status="REJECTED_RULES",
        db_path=db_file,
    )
    db.update_job_status(jid_rej, "REJECTED_LLM", fit_score=4, fit_reason="Old low score", db_path=db_file)

    jid_tailored, _ = db.upsert_job(
        raw_text="Backend Python Engineer working on distributed systems.",
        company="CloudCo",
        role="Backend Engineer",
        status="TAILORED",
        db_path=db_file,
    )
    db.update_tailoring_result(jid_tailored, status="TAILORED", fit_score=9, fit_reason="Great fit", db_path=db_file)

    # 1. Deterministic fit via sqlite3.Connection preserves LLM fit_score/fit_reason
    conn = db.get_connection(db_file)
    try:
        det_res = fit_recalculator.recalculate_deterministic_fit(
            conn,
            jid_rej,
            config={
                "resume_bank_dir": env["bank_dir"],
                "filters_path": env["filters_path"],
                "profile_path": env["profile_path"],
            },
        )
    finally:
        conn.close()

    assert 1 <= det_res["resume_match_score"] <= 10
    assert "BM25=" in det_res["deterministic_fit_reason"]
    assert "Skills=" in det_res["deterministic_fit_reason"]
    assert det_res["job"]["fit_score"] == 4
    assert det_res["job"]["fit_reason"] == "Old low score"

    # 2. LLM fit promotes REJECTED_LLM -> AI_FILTER_PASSED when score >= 7
    fake_llm_up = _FakeLLM(
        json.dumps([{"db_id": jid_rej, "company": "TensorLab", "role": "ML Engineer", "job_id": "NoID", "score": 8, "reason": "Strong PyTorch and FastAPI alignment."}])
    )
    llm_res_up = fit_recalculator.recalculate_llm_fit(
        db_file,
        jid_rej,
        config={
            "resume_bank_dir": env["bank_dir"],
            "filters_path": env["filters_path"],
            "profile_path": env["profile_path"],
            "fit_threshold": 7,
            "llm_client": fake_llm_up,
        },
    )
    assert llm_res_up["fit_score"] == 8
    assert llm_res_up["status_upgraded"] is True
    assert llm_res_up["job"]["status"] == "AI_FILTER_PASSED"

    # 3. LLM fit NEVER downgrades TAILORED job even if new score is 2
    fake_llm_down = _FakeLLM(
        json.dumps({"db_id": jid_tailored, "score": 2, "reason": "Strict re-evaluation."})
    )
    llm_res_down = fit_recalculator.recalculate_llm_fit(
        db_file,
        jid_tailored,
        config={
            "resume_bank_dir": env["bank_dir"],
            "filters_path": env["filters_path"],
            "profile_path": env["profile_path"],
            "fit_threshold": 7,
            "llm_client": fake_llm_down,
        },
    )
    assert llm_res_down["fit_score"] == 2
    assert llm_res_down["status_upgraded"] is False
    assert llm_res_down["job"]["status"] == "TAILORED"


def test_routes_jobs_sources_and_prompts_end_to_end(tmp_path: Path) -> None:
    env = _setup_isolated_env(tmp_path)
    db_file = env["db_path"]

    j1, _ = db.upsert_job(
        raw_text="Python, PyTorch, FastAPI, Docker, PostgreSQL ML Engineer role.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="ML Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        status="REJECTED_LLM",
        db_path=db_file,
    )
    db.update_job_status(j1, "REJECTED_LLM", fit_score=5, fit_reason="Initial score", db_path=db_file)

    j2, _ = db.upsert_job(
        raw_text="Software Engineer building distributed systems in Python and SQL.",
        canonical_url="https://jobs.lever.co/beta/2",
        company="=BetaCorp",
        role="Backend Engineer",
        location="Remote",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    db.update_job_status(j2, "PREFILTER_PASSED", fit_score=8, fit_reason="Good fit", db_path=db_file)

    j3, _ = db.upsert_job(
        raw_text="Frontend Engineer React TypeScript.",
        canonical_url="https://jobs.ashbyhq.com/gamma/3",
        company="Gamma",
        role="Frontend Engineer",
        location="Remote",
        ats_type="ashby",
        status="DISCOVERED",
        db_path=db_file,
    )

    fake_llm = _FakeLLM(
        json.dumps([{"db_id": j1, "score": 9, "reason": "Direct ML bank alignment."}])
    )
    spawned_cmds: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        spawned_cmds.append(list(cmd))
        return type("FakeProc", (), {"pid": 4321})()

    app = dashboard.create_app(
        db_path=db_file,
        settings_path=env["settings_path"],
        profile_path=env["profile_path"],
        filters_path=env["filters_path"],
        sources_path=env["sources_path"],
        resume_bank_dir=env["bank_dir"],
        tailored_dir=env["tailored_dir"],
        queue_dir=env["queue_dir"],
        project_root=env["project_root"],
        jobs_file=env["jobs_file"],
        prompts_dir=env["prompts_dir"],
        llm_client=fake_llm,
        popen_fn=fake_popen,
    )
    client = TestClient(app)

    # 1. Deterministic fit endpoint
    r_det = client.post(f"/api/jobs/{j1}/fit/deterministic")
    assert r_det.status_code == 200
    d_det = r_det.json()
    assert d_det["ok"] is True
    assert d_det["resume_match_score"] > 0.0
    assert "BM25=" in d_det["deterministic_fit_reason"]
    assert d_det["job"]["fit_score"] == 5  # untouched

    # 2. LLM fit endpoint (promotes REJECTED_LLM -> AI_FILTER_PASSED)
    r_llm = client.post(f"/api/jobs/{j1}/fit/llm")
    assert r_llm.status_code == 200
    d_llm = r_llm.json()
    assert d_llm["ok"] is True
    assert d_llm["fit_score"] == 9
    assert d_llm["status_upgraded"] is True
    assert d_llm["job"]["status"] == "AI_FILTER_PASSED"

    assert client.post("/api/jobs/999999/fit/deterministic").status_code == 404
    assert client.post("/api/jobs/999999/fit/llm").status_code == 404

    # 3. Notes PATCH endpoint
    r_notes = client.patch(
        f"/api/jobs/{j2}/notes",
        json={"user_notes": "Referred by Alex", "follow_up_date": "2026-12-22"},
    )
    assert r_notes.status_code == 200
    assert r_notes.json()["job"]["user_notes"] == "Referred by Alex"
    assert r_notes.json()["job"]["follow_up_date"] == "2026-12-22"
    assert (
        client.patch(f"/api/jobs/{j2}/notes", json={"follow_up_date": "bad-date"}).status_code
        == 422
    )

    # 4. CSV export endpoint (not shadowed by /api/jobs/{job_id})
    r_csv = client.get("/api/jobs/export.csv", params={"min_fit": 8})
    assert r_csv.status_code == 200
    assert "jobs_export.csv" in r_csv.headers.get("content-disposition", "")
    parsed_csv = list(csv.DictReader(io.StringIO(r_csv.content.decode("utf-8-sig"))))
    assert len(parsed_csv) == 2
    assert list(parsed_csv[0].keys()) == [
        "id",
        "company",
        "title",
        "location",
        "status",
        "resume_match_score",
        "fit_score",
        "user_notes",
        "follow_up_date",
        "url",
        "created_at",
    ]
    beta_row = next(r for r in parsed_csv if r["id"] == str(j2))
    assert beta_row["company"] == "'=BetaCorp"  # formula injection sanitized
    assert beta_row["user_notes"] == "Referred by Alex"

    # 5. Bulk actions: tailor, skip, defer, delete
    r_tailor = client.post("/api/jobs/bulk-action", json={"job_ids": [j1, j2], "action": "tailor"})
    assert r_tailor.status_code == 200
    assert r_tailor.json()["affected"] == 2
    assert (env["queue_dir"] / f"job_{j1}.txt").is_file()
    assert (env["queue_dir"] / f"job_{j2}.txt").is_file()
    assert len(spawned_cmds) == 1
    assert "resume_agent.tailoring.run_agent" in spawned_cmds[0]

    r_defer = client.post("/api/jobs/bulk-action", json={"job_ids": [j2], "action": "defer"})
    assert r_defer.status_code == 200
    assert db.get_job(j2, db_path=db_file)["status"] == "READY_FOR_REVIEW"

    r_skip = client.post("/api/jobs/bulk-action", json={"job_ids": [j3], "action": "skip"})
    assert r_skip.status_code == 200
    assert db.get_job(j3, db_path=db_file)["status"] == "CLOSED_OR_SKIPPED"

    r_del = client.post("/api/jobs/bulk-action", json={"job_ids": [j3], "action": "delete"})
    assert r_del.status_code == 200
    assert r_del.json()["affected"] == 1
    assert db.get_job(j3, db_path=db_file) is None

    assert client.post("/api/jobs/bulk-action", json={"job_ids": [], "action": "skip"}).status_code == 422
    assert client.post("/api/jobs/bulk-action", json={"job_ids": [j1], "action": "nope"}).status_code == 422

    # 6. Manual jobs GET / PUT / import
    r_mj_empty = client.get("/api/sources/manual-jobs")
    assert r_mj_empty.status_code == 200
    assert r_mj_empty.json() == {"content": "", "line_count": 0}
    assert not env["jobs_file"].exists()

    jobs_txt_payload = (
        "https://boards.greenhouse.io/newco/jobs/777\n"
        "https://boards.greenhouse.io/acme/jobs/1\n"
    )
    r_mj_put = client.put("/api/sources/manual-jobs", json={"content": jobs_txt_payload})
    assert r_mj_put.status_code == 200
    assert r_mj_put.json() == {"ok": True, "line_count": 2}
    assert env["jobs_file"].read_text(encoding="utf-8") == jobs_txt_payload

    fake_posting = {
        "company": "NewCo",
        "role": "ML Engineer",
        "job_id": "777",
        "location": "Remote",
        "canonical_url": "https://boards.greenhouse.io/newco/jobs/777",
        "raw_text": "Company: NewCo\nRole: ML Engineer\n\nBuild Python and PyTorch models.",
    }
    with patch("resume_agent.discovery.prep_queue._fetch_ats_posting", return_value=fake_posting):
        r_mj_imp = client.post("/api/sources/manual-jobs/import")
    assert r_mj_imp.status_code == 200
    imp_data = r_mj_imp.json()
    assert imp_data["ok"] is True
    assert imp_data["imported"] == 1
    assert imp_data["skipped"] == 1
    assert imp_data["errors"] == []

    # 7. Bulk boards import
    bulk_text = "\n".join(
        [
            "# Comment line",
            "https://boards.greenhouse.io/stripe",
            "Cohere,lever,https://jobs.lever.co/cohere",
            "Stripe,greenhouse,https://boards.greenhouse.io/stripe",  # duplicate
            "https://not-a-supported-ats.example/careers",
        ]
    )
    r_bulk = client.post("/api/sources/boards/bulk", json={"text": bulk_text})
    assert r_bulk.status_code == 200
    b_data = r_bulk.json()
    assert b_data["ok"] is True
    assert b_data["added"] == 2
    assert b_data["skipped"] == 1
    assert len(b_data["errors"]) == 1
    assert db.get_board_by_key("greenhouse", "stripe", "global", db_path=db_file) is not None
    assert db.get_board_by_key("lever", "cohere", "global", db_path=db_file)["company"] == "Cohere"

    # 8. Prompt settings GET / PUT / reset + allowlist
    r_prompts = client.get("/api/settings/prompts")
    assert r_prompts.status_code == 200
    prompts_list = r_prompts.json()["prompts"]
    keys = {p["key"] for p in prompts_list}
    assert {"fit_scoring", "resume_tailoring", "answer_drafting", "cover_letter"}.issubset(keys)
    assert all(p["is_overridden"] is False for p in prompts_list)
    by_key = {p["key"]: p for p in prompts_list}
    assert "LLM" not in by_key["answer_drafting"]["content"]
    assert "AI cliches" in by_key["answer_drafting"]["content"]

    custom_prompt = "Custom fit scorer instructions: prioritize distributed Python systems."
    r_p_put = client.put("/api/settings/prompts/fit_scoring", json={"content": custom_prompt})
    assert r_p_put.status_code == 200
    assert r_p_put.json()["is_overridden"] is True
    assert (env["prompts_dir"] / "fit_scoring.txt").read_text(encoding="utf-8") == custom_prompt

    # Verify LLM fit recalculator picks up the prompt override
    client.post(f"/api/jobs/{j1}/fit/llm")
    assert custom_prompt in fake_llm.prompts[-1]

    # Reset restores default and deletes override
    r_p_reset = client.post("/api/settings/prompts/fit_scoring/reset")
    assert r_p_reset.status_code == 200
    assert r_p_reset.json()["is_overridden"] is False
    assert not (env["prompts_dir"] / "fit_scoring.txt").exists()

    # Invalid / traversal keys rejected against allowlist
    assert client.put("/api/settings/prompts/unknown_key", json={"content": "x"}).status_code == 422
    assert client.post("/api/settings/prompts/unknown_key/reset").status_code == 422
    assert client.put("/api/settings/prompts/fit_scoring", json={"content": "   "}).status_code == 422
