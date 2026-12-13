"""Unit and integration tests for decoupled AI Fit Filtering vs Batch Tailoring backend."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.ops import dashboard
from resume_agent.ops.task_runner import TaskRunner
from resume_agent.tailoring import build_resume, fit_scorer, run_agent


def _write_minimal_bank(bank_dir: Path) -> None:
    shutil.copytree("templates/resume_bank", bank_dir, dirs_exist_ok=True)


def _setup_workspace(tmp_path: Path) -> dict[str, Path]:
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    bank_dir = user_dir / "resume_bank"
    _write_minimal_bank(bank_dir)

    settings_path = cfg_dir / "settings.yaml"
    settings_path.write_text(
        Path("templates/config/settings.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    filters_path = cfg_dir / "filters.yaml"
    filters_path.write_text(
        Path("templates/config/filters.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    profile_path = cfg_dir / "profile.yaml"
    profile_path.write_text(
        Path("templates/config/profile.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    sources_path = cfg_dir / "sources.yaml"
    sources_path.write_text(
        Path("templates/config/sources.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    db_path = tmp_path / "data" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db.init_db(db_path)

    return {
        "user_dir": user_dir,
        "bank_dir": bank_dir,
        "settings_path": settings_path,
        "filters_path": filters_path,
        "profile_path": profile_path,
        "sources_path": sources_path,
        "db_path": db_path,
        "queue_dir": tmp_path / "queue",
        "tailored_dir": tmp_path / "tailored_resumes",
        "csv_path": tmp_path / "tailored_resumes" / "batch_summary.csv",
        "digest_dir": tmp_path / "data" / "digests",
        "backup_dir": tmp_path / "data" / "backups",
    }


def test_db_migration_adds_ai_filter_passed_and_summary_eligible_counts(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    try:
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
                status TEXT NOT NULL CHECK (status IN (
                    'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED', 'REJECTED_LLM',
                    'TAILORED', 'READY_FOR_REVIEW', 'SUBMITTED', 'SCREENING',
                    'INTERVIEWING', 'OFFER', 'REJECTED', 'GHOSTED', 'FAILED', 'CLOSED_OR_SKIPPED'
                )),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE job_events (
                id INTEGER PRIMARY KEY,
                job_db_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                old_status TEXT,
                new_status TEXT NOT NULL CHECK (new_status IN (
                    'DISCOVERED', 'REJECTED_RULES', 'PREFILTER_PASSED', 'REJECTED_LLM',
                    'TAILORED', 'READY_FOR_REVIEW', 'SUBMITTED', 'SCREENING',
                    'INTERVIEWING', 'OFFER', 'REJECTED', 'GHOSTED', 'FAILED', 'CLOSED_OR_SKIPPED'
                )),
                note TEXT,
                created_at TEXT NOT NULL
            );
            INSERT INTO jobs (id, dedupe_key, company, role, raw_text, status, created_at, updated_at)
            VALUES (1, 'k1', 'LegacyCo', 'SWE', 'Python role', 'PREFILTER_PASSED', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Idempotent migration
    db.init_db(db_path)
    db.init_db(db_path)

    migrated_row = db.get_job(1, db_path=db_path)
    assert migrated_row is not None
    assert migrated_row["company"] == "LegacyCo"

    db.update_job_status(1, "AI_FILTER_PASSED", fit_score=8, fit_reason="Good fit", db_path=db_path)
    assert db.get_job(1, db_path=db_path)["status"] == "AI_FILTER_PASSED"

    # Seed additional statuses for eligible_counts
    db.upsert_job(raw_text="D", canonical_url="https://ex.com/d", status="DISCOVERED", db_path=db_path)
    db.upsert_job(raw_text="P", canonical_url="https://ex.com/p", status="PREFILTER_PASSED", db_path=db_path)
    db.upsert_job(raw_text="T", canonical_url="https://ex.com/t", status="TAILORED", db_path=db_path)
    db.upsert_job(raw_text="R", canonical_url="https://ex.com/r", status="READY_FOR_REVIEW", db_path=db_path)
    db.upsert_job(raw_text="S", canonical_url="https://ex.com/s", status="SUBMITTED", db_path=db_path)
    db.upsert_job(raw_text="RR", canonical_url="https://ex.com/rr", status="REJECTED_RULES", db_path=db_path)
    db.upsert_discovered_board("greenhouse", "acme", company="Acme", source="manual", db_path=db_path)

    summary = db.get_dashboard_summary(db_path=db_path)
    elig = summary["eligible_counts"]
    assert elig["discover"] == 1
    assert elig["prefilter"] == 4  # DISCOVERED + PREFILTER_PASSED + AI_FILTER_PASSED + REJECTED_RULES
    assert elig["ai_filter"] == 1  # PREFILTER_PASSED
    assert elig["tailor"] == 1  # AI_FILTER_PASSED
    assert elig["tailor_with_override"] == 2  # AI_FILTER_PASSED + PREFILTER_PASSED
    assert elig["batch_apply"] == 2  # TAILORED + READY_FOR_REVIEW
    assert elig["maintenance"] == 5  # TAILORED + READY_FOR_REVIEW + SUBMITTED + PREFILTER_PASSED + AI_FILTER_PASSED


def test_config_loader_pipeline_ai_filter_and_tailor_defaults() -> None:
    cfg = config_loader.validate_settings_data({})
    pipe = cfg["pipeline"]
    assert pipe["ai_filter_max_jobs"] == 20
    assert pipe["fit_model"] == "gemini-4-hydrogen-low"
    assert pipe["fit_timeout_sec"] == 120
    assert pipe["allow_tailor_without_ai_filter"] is False
    assert pipe["tailor_model"] == "gemini-4-hydrogen-low"
    assert pipe["tailor_fallback_model"] == "gemini-4-hydrogen-medium"


def test_fit_scorer_run_ai_filter_updates_db_and_supports_dry_run(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    j_pass, _ = db.upsert_job(
        raw_text="Python FastAPI ML role",
        canonical_url="https://boards.greenhouse.io/a/1",
        company="PassCo",
        role="ML Engineer",
        status="PREFILTER_PASSED",
        db_path=ws["db_path"],
    )
    j_fail, _ = db.upsert_job(
        raw_text="Java COBOL Mainframe role",
        canonical_url="https://boards.greenhouse.io/b/2",
        company="FailCo",
        role="COBOL Dev",
        status="PREFILTER_PASSED",
        db_path=ws["db_path"],
    )

    dry = fit_scorer.run_ai_filter(
        max_jobs=1,
        dry_run=True,
        db_path=ws["db_path"],
        queue_dir=ws["queue_dir"],
        output_dir=ws["tailored_dir"],
        resume_bank_dir=ws["bank_dir"],
        settings_path=ws["settings_path"],
        filters_path=ws["filters_path"],
        profile_path=ws["profile_path"],
    )
    assert dry["dry_run"] is True
    assert dry["selected_count"] == 1
    assert not ws["queue_dir"].exists()

    class _FakeFitLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps(
                [
                    {"db_id": j_pass, "company": "PassCo", "role": "ML Engineer", "job_id": "1", "score": 9, "reason": "Strong Python fit.", "pay": "150000 USD/year"},
                    {"db_id": j_fail, "company": "FailCo", "role": "COBOL Dev", "job_id": "2", "score": 2, "reason": "Wrong stack.", "pay": ""},
                ]
            )

    res = fit_scorer.run_ai_filter(
        max_jobs=0,
        dry_run=False,
        db_path=ws["db_path"],
        queue_dir=ws["queue_dir"],
        output_dir=ws["tailored_dir"],
        resume_bank_dir=ws["bank_dir"],
        settings_path=ws["settings_path"],
        filters_path=ws["filters_path"],
        profile_path=ws["profile_path"],
        llm_client=_FakeFitLLM(),
    )
    assert res["scored"] == 2
    assert res["passed"] == 1
    assert res["rejected"] == 1
    assert db.get_job(j_pass, db_path=ws["db_path"])["status"] == "AI_FILTER_PASSED"
    assert db.get_job(j_pass, db_path=ws["db_path"])["fit_score"] == 9
    assert db.get_job(j_fail, db_path=ws["db_path"])["status"] == "REJECTED_LLM"
    assert ws["csv_path"].exists()


def test_run_agent_is_tailoring_only_by_default(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    ws["queue_dir"].mkdir(parents=True, exist_ok=True)
    jid, _ = db.upsert_job(
        raw_text="Python SWE role",
        canonical_url="https://boards.greenhouse.io/c/1",
        company="TailorCo",
        role="SWE",
        status="AI_FILTER_PASSED",
        db_path=ws["db_path"],
    )
    (ws["queue_dir"] / f"job_{jid}.txt").write_text(
        f"DB_ID: {jid}\nCOMPANY: TailorCo\nROLE: SWE\nJOB_ID: 1\nFIT_SCORE: 9\nFIT_REASON: Strong fit.\n\nPython SWE role\n",
        encoding="utf-8",
    )

    loaded_bank = resume_bank.load_resume_bank(ws["bank_dir"])
    edu_id = loaded_bank.educations[0].id
    skill_ids = [s.id for s in loaded_bank.skills[:2]]
    exp_bullet_ids = [loaded_bank.experiences[0].bullets[0].id]

    class _FakeTailorLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps(
                {
                    "db_id": jid,
                    "company": "TailorCo",
                    "role": "SWE",
                    "job_id": "1",
                    "score": 9,
                    "reason": "Strong fit.",
                    "education_ids": [edu_id],
                    "skill_ids": skill_ids,
                    "experience_bullet_ids": exp_bullet_ids,
                    "project_bullet_ids": [],
                    "publication_ids": [],
                }
            )

    with patch.object(fit_scorer, "score_staged_queue") as mock_fit:
        rc = run_agent.run_headless_agent(
            workers=1,
            batch_size=1,
            resume_bank_dir=ws["bank_dir"],
            queue_dir=ws["queue_dir"],
            db_path=ws["db_path"],
            output_dir=ws["tailored_dir"],
            settings_path=ws["settings_path"],
            tailor_llm_client=_FakeTailorLLM(),
            compile_fn=lambda _tex: build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.9, pdf_bytes=b"%PDF-1.4"),
        )
    assert rc == 0
    mock_fit.assert_not_called()
    assert db.get_job(jid, db_path=ws["db_path"])["status"] == "TAILORED"


def test_ops_ai_filter_and_run_agent_include_unfiltered(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    j_pre, _ = db.upsert_job(
        raw_text="Python ML",
        canonical_url="https://boards.greenhouse.io/p/1",
        company="PreCo",
        role="ML",
        status="PREFILTER_PASSED",
        db_path=ws["db_path"],
    )
    j_ai, _ = db.upsert_job(
        raw_text="Python Backend",
        canonical_url="https://boards.greenhouse.io/a/2",
        company="AiCo",
        role="Backend",
        status="AI_FILTER_PASSED",
        db_path=ws["db_path"],
    )

    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return SimpleNamespace(
            pid=1234,
            stdout=SimpleNamespace(readline=lambda: b"", close=lambda: None),
            wait=lambda timeout=None: 0,
            poll=lambda: 0,
        )

    runner = TaskRunner(popen_fn=fake_popen)
    app = dashboard.create_app(
        db_path=ws["db_path"],
        settings_path=ws["settings_path"],
        profile_path=ws["profile_path"],
        filters_path=ws["filters_path"],
        sources_path=ws["sources_path"],
        resume_bank_dir=ws["bank_dir"],
        tailored_dir=ws["tailored_dir"],
        queue_dir=ws["queue_dir"],
        csv_path=ws["csv_path"],
        digest_dir=ws["digest_dir"],
        backup_dir=ws["backup_dir"],
        project_root=tmp_path,
        task_runner=runner,
    )
    client = TestClient(app)

    # 1. AI filter dry-run selects PREFILTER_PASSED only
    r_ai_dry = client.post("/api/ops/ai-filter", json={"max_jobs": 10, "dry_run": True})
    assert r_ai_dry.status_code == 200
    assert r_ai_dry.json()["queued_count"] == 1

    # 2. AI filter real run launches fit_scorer
    r_ai = client.post("/api/ops/ai-filter", json={"max_jobs": 5, "dry_run": False})
    assert r_ai.status_code == 200
    runner.wait(timeout_sec=5.0)
    assert "resume_agent.tailoring.fit_scorer" in recorded_cmds[-1]
    assert "--max-jobs" in recorded_cmds[-1]

    # 3. run-agent default (include_unfiltered=False) selects only AI_FILTER_PASSED (1 job)
    r_tailor_default = client.post("/api/ops/run-agent", json={"max_jobs": "all", "dry_run": True})
    assert r_tailor_default.status_code == 200
    assert r_tailor_default.json()["queued_count"] == 1

    # 4. run-agent with include_unfiltered=True selects both AI_FILTER_PASSED + PREFILTER_PASSED (2 jobs)
    r_tailor_override = client.post(
        "/api/ops/run-agent",
        json={"max_jobs": "all", "dry_run": True, "include_unfiltered": True},
    )
    assert r_tailor_override.status_code == 200
    assert r_tailor_override.json()["queued_count"] == 2
