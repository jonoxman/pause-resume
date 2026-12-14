"""Comprehensive edge-case unit tests for decoupled AI Fit Filtering vs Batch Tailoring."""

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
from resume_agent.filtering import fit_recalculator
from resume_agent.ops import daily_pipeline, dashboard, quota_tracker
from resume_agent.ops.task_runner import TaskRunner
from resume_agent.tailoring import build_resume, fit_scorer, run_agent


def _setup_workspace(tmp_path: Path) -> dict[str, Path]:
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    bank_dir = user_dir / "resume_bank"
    shutil.copytree("templates/resume_bank", bank_dir, dirs_exist_ok=True)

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


def _fake_popen_factory(recorded_cmds: list[list[str]]):
    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return SimpleNamespace(
            pid=4321,
            stdout=SimpleNamespace(readline=lambda: b"", close=lambda: None),
            wait=lambda timeout=None: 0,
            poll=lambda: 0,
        )

    return fake_popen


# ---------------------------------------------------------------------------
# db.py: constants, idempotent migration, funnel analytics, eligible_counts
# ---------------------------------------------------------------------------


def test_db_constants_include_ai_filter_passed() -> None:
    assert "AI_FILTER_PASSED" in db.ALLOWED_STATUSES
    assert "AI_FILTER_PASSED" in db.RESETTABLE_JOB_STATUSES
    assert "AI_FILTER_PASSED" in db.FUNNEL_STAGES
    assert db.FUNNEL_STAGES.index("PREFILTER_PASSED") < db.FUNNEL_STAGES.index("AI_FILTER_PASSED")
    assert db.FUNNEL_STAGES.index("AI_FILTER_PASSED") < db.FUNNEL_STAGES.index("TAILORED")


def test_legacy_db_migration_preserves_jobs_and_events_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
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
            VALUES
                (1, 'k1', 'AlphaCo', 'SWE', 'Python', 'PREFILTER_PASSED', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (2, 'k2', 'BetaCo', 'MLE', 'PyTorch', 'TAILORED', '2026-01-02T00:00:00Z', '2026-01-02T00:00:00Z');
            INSERT INTO job_events (id, job_db_id, old_status, new_status, note, created_at)
            VALUES
                (10, 1, 'DISCOVERED', 'PREFILTER_PASSED', 'passed rules', '2026-01-01T01:00:00Z'),
                (11, 2, 'PREFILTER_PASSED', 'TAILORED', 'tailored', '2026-01-02T01:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Run init_db multiple times to ensure idempotency
    db.init_db(db_path)
    db.init_db(db_path)
    db.init_db(db_path)

    job1 = db.get_job(1, db_path=db_path)
    job2 = db.get_job(2, db_path=db_path)
    assert job1 is not None and job1["company"] == "AlphaCo" and job1["status"] == "PREFILTER_PASSED"
    assert job2 is not None and job2["company"] == "BetaCo" and job2["status"] == "TAILORED"

    # Existing job_events preserved and new AI_FILTER_PASSED event allowed
    db.update_job_status(1, "AI_FILTER_PASSED", note="ai passed", db_path=db_path)
    assert db.get_job(1, db_path=db_path)["status"] == "AI_FILTER_PASSED"

    conn = sqlite3.connect(str(db_path))
    try:
        events = conn.execute("SELECT id, new_status FROM job_events ORDER BY id ASC").fetchall()
    finally:
        conn.close()
    assert events[0] == (10, "PREFILTER_PASSED")
    assert events[1] == (11, "TAILORED")
    assert any(row[1] == "AI_FILTER_PASSED" for row in events)


def test_get_funnel_analytics_distinct_prefilter_and_ai_filter_cumulative(tmp_path: Path) -> None:
    db_path = tmp_path / "funnel.db"
    db.init_db(db_path)

    # 1 job at DISCOVERED -> rank 0 (counts only in DISCOVERED)
    db.upsert_job(raw_text="d", canonical_url="https://ex.com/1", status="DISCOVERED", db_path=db_path)
    # 1 job at REJECTED_RULES -> rank 0 (counts only in DISCOVERED)
    db.upsert_job(raw_text="rr", canonical_url="https://ex.com/2", status="REJECTED_RULES", db_path=db_path)
    # 1 job at PREFILTER_PASSED -> rank 1 (DISCOVERED, PREFILTER_PASSED)
    db.upsert_job(raw_text="pf", canonical_url="https://ex.com/3", status="PREFILTER_PASSED", db_path=db_path)
    # 1 job at REJECTED_LLM -> rank 1 (DISCOVERED, PREFILTER_PASSED)
    db.upsert_job(raw_text="rl", canonical_url="https://ex.com/4", status="REJECTED_LLM", db_path=db_path)
    # 1 job at AI_FILTER_PASSED -> rank 2 (DISCOVERED, PREFILTER_PASSED, AI_FILTER_PASSED)
    db.upsert_job(raw_text="af", canonical_url="https://ex.com/5", status="AI_FILTER_PASSED", db_path=db_path)
    # 1 job at TAILORED -> rank 3
    db.upsert_job(raw_text="t", canonical_url="https://ex.com/6", status="TAILORED", db_path=db_path)
    # 1 job at SUBMITTED -> rank 4
    db.upsert_job(raw_text="s", canonical_url="https://ex.com/7", status="SUBMITTED", db_path=db_path)
    # 1 job at OFFER -> rank 7
    db.upsert_job(raw_text="o", canonical_url="https://ex.com/8", status="OFFER", db_path=db_path)

    analytics = db.get_funnel_analytics(db_path=db_path)
    funnel = {item["stage"]: item["count"] for item in analytics["funnel_stages"]}

    assert "PREFILTER_PASSED" in funnel
    assert "AI_FILTER_PASSED" in funnel
    assert analytics["funnel_counts"] == funnel
    assert funnel == {
        "DISCOVERED": 8,
        "PREFILTER_PASSED": 6,
        "AI_FILTER_PASSED": 4,
        "TAILORED": 3,
        "SUBMITTED": 2,
        "SCREENING": 1,
        "INTERVIEWING": 1,
        "OFFER": 1,
    }


def test_get_dashboard_summary_eligible_counts_all_statuses(tmp_path: Path) -> None:
    db_path = tmp_path / "summary.db"
    db.init_db(db_path)

    for idx, status in enumerate(db.ALLOWED_STATUSES):
        db.upsert_job(
            raw_text=f"job {status}",
            canonical_url=f"https://ex.com/{idx}",
            status=status,
            db_path=db_path,
        )

    db.upsert_discovered_board("greenhouse", "active1", company="A1", source="manual", db_path=db_path)
    db.upsert_discovered_board("lever", "active2", company="A2", source="manual", db_path=db_path)

    summary = db.get_dashboard_summary(db_path=db_path)
    elig = summary["eligible_counts"]
    assert summary["total_jobs"] == len(db.ALLOWED_STATUSES)
    assert elig["discover"] == 2
    assert elig["prefilter"] == 5  # DISCOVERED, PREFILTER_PASSED, REJECTED_RULES, REJECTED_LLM, AI_FILTER_PASSED
    assert elig["ai_filter"] == 1  # PREFILTER_PASSED
    assert elig["tailor"] == 1  # AI_FILTER_PASSED
    assert elig["tailor_with_override"] == 2  # AI_FILTER_PASSED + PREFILTER_PASSED
    assert elig["batch_apply"] == 2  # TAILORED + READY_FOR_REVIEW
    # TAILORED, READY_FOR_REVIEW, SUBMITTED, SCREENING, INTERVIEWING, PREFILTER_PASSED, AI_FILTER_PASSED
    assert elig["maintenance"] == 7


# ---------------------------------------------------------------------------
# config_loader.py: validation & setting isolation
# ---------------------------------------------------------------------------


def test_config_loader_pipeline_defaults_and_validation() -> None:
    cfg = config_loader.validate_settings_data({})
    pipe = cfg["pipeline"]
    assert pipe["ai_filter_max_jobs"] == 20
    assert pipe["fit_model"] == "gemini-4-hydrogen-low"
    assert pipe["fit_timeout_sec"] == 120
    assert pipe["allow_tailor_without_ai_filter"] is False
    assert pipe["tailor_model"] == "gemini-4-hydrogen-low"
    assert pipe["tailor_fallback_model"] == "gemini-4-hydrogen-medium"

    # ai_filter_max_jobs=0 means all
    cfg_all = config_loader.validate_settings_data({"pipeline": {"ai_filter_max_jobs": 0}})
    assert cfg_all["pipeline"]["ai_filter_max_jobs"] == 0

    invalid_cases = [
        {"pipeline": {"ai_filter_max_jobs": -1}},
        {"pipeline": {"ai_filter_max_jobs": True}},
        {"pipeline": {"fit_model": ""}},
        {"pipeline": {"fit_timeout_sec": 0}},
        {"pipeline": {"fit_timeout_sec": -10}},
        {"pipeline": {"fit_timeout_sec": True}},
        {"pipeline": {"allow_tailor_without_ai_filter": "yes"}},
        {"pipeline": {"tailor_model": "   "}},
        {"pipeline": {"tailor_fallback_model": 123}},
    ]
    for bad in invalid_cases:
        with pytest.raises(config_loader.ConfigValidationError):
            config_loader.validate_settings_data(bad)


def test_settings_isolation_tailor_vs_ai_filter(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    ws["settings_path"].write_text(
        "\n".join(
            [
                "pipeline:",
                "  ai_filter_max_jobs: 3",
                "  fit_model: fit-only-model",
                "  fit_timeout_sec: 77",
                "  fit_batch_size: 4",
                "  fit_max_workers: 1",
                "  allow_tailor_without_ai_filter: false",
                "  max_tailor_per_run: 1",
                "  tailor_model: tailor-only-model",
                "  tailor_fallback_model: tailor-fb-model",
                "  tailor_timeout_sec: 555",
            ]
        ),
        encoding="utf-8",
    )

    for i in range(3):
        db.upsert_job(
            raw_text=f"Python role {i}",
            canonical_url=f"https://boards.greenhouse.io/iso/{i}",
            company=f"IsoCo{i}",
            role="SWE",
            status="PREFILTER_PASSED",
            db_path=ws["db_path"],
        )

    fit_llm_inits: list[tuple[str, float]] = []

    class _CapturingFitLLM:
        def __init__(self, *, cli_command="agy", model="", timeout_sec=0, **_kwargs):
            fit_llm_inits.append((model, float(timeout_sec)))

        def generate(self, _prompt: str) -> str:
            jobs = db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=ws["db_path"])
            return json.dumps(
                [
                    {
                        "db_id": j["id"],
                        "company": j["company"],
                        "role": j["role"],
                        "job_id": str(j["id"]),
                        "score": 8,
                        "reason": "Good fit",
                        "pay": "",
                    }
                    for j in jobs
                ]
            )

    with patch.object(fit_scorer, "LLMClient", _CapturingFitLLM):
        res = fit_scorer.run_ai_filter(
            db_path=ws["db_path"],
            queue_dir=ws["queue_dir"],
            output_dir=ws["tailored_dir"],
            resume_bank_dir=ws["bank_dir"],
            settings_path=ws["settings_path"],
            filters_path=ws["filters_path"],
            profile_path=ws["profile_path"],
        )

    assert res["selected_count"] == 3  # used ai_filter_max_jobs=3, NOT max_tailor_per_run=1
    assert fit_llm_inits == [("fit-only-model", 77.0)]

    # Now verify run_agent uses tailor_model, tailor_fallback_model, tailor_timeout_sec (NOT fit_*)
    tailor_llm_inits: list[tuple[str, float]] = []
    loaded_bank = resume_bank.load_resume_bank(ws["bank_dir"])
    edu_id = loaded_bank.educations[0].id
    skill_ids = [s.id for s in loaded_bank.skills[:2]]
    exp_bullet_ids = [loaded_bank.experiences[0].bullets[0].id]

    class _CapturingTailorLLM:
        def __init__(self, *, cli_command="agy", model="", timeout_sec=0, **_kwargs):
            tailor_llm_inits.append((model, float(timeout_sec)))

        def generate(self, prompt: str) -> str:
            # Extract DB_ID from prompt
            for j in db.fetch_jobs_by_status("AI_FILTER_PASSED", db_path=ws["db_path"]):
                if f"DB_ID: {j['id']}" in prompt:
                    return json.dumps(
                        {
                            "db_id": j["id"],
                            "company": j["company"],
                            "role": j["role"],
                            "job_id": str(j["id"]),
                            "score": 8,
                            "reason": "Good",
                            "education_ids": [edu_id],
                            "skill_ids": skill_ids,
                            "experience_bullet_ids": exp_bullet_ids,
                            "project_bullet_ids": [],
                            "publication_ids": [],
                        }
                    )
            return "{}"

    with patch.object(run_agent, "LLMClient", _CapturingTailorLLM):
        rc = run_agent.run_headless_agent(
            workers=1,
            batch_size=1,
            resume_bank_dir=ws["bank_dir"],
            queue_dir=ws["queue_dir"],
            db_path=ws["db_path"],
            output_dir=ws["tailored_dir"],
            settings_path=ws["settings_path"],
            compile_fn=lambda _tex: build_resume.CompileResult(
                ok=True, pages=1, fill_ratio=0.9, pdf_bytes=b"%PDF-1.4"
            ),
        )

    assert rc == 0
    assert ("tailor-only-model", 555.0) in tailor_llm_inits
    assert ("tailor-fb-model", 555.0) in tailor_llm_inits
    assert all(m != "fit-only-model" and t != 77.0 for m, t in tailor_llm_inits)


# ---------------------------------------------------------------------------
# fit_scorer.py & fit_recalculator.py
# ---------------------------------------------------------------------------


def test_run_ai_filter_edge_cases_and_max_jobs_zero(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)

    with pytest.raises(ValueError):
        fit_scorer.run_ai_filter(max_jobs=-1, db_path=ws["db_path"], settings_path=ws["settings_path"])
    with pytest.raises(ValueError):
        fit_scorer.run_ai_filter(max_jobs=True, db_path=ws["db_path"], settings_path=ws["settings_path"])

    # Empty PREFILTER_PASSED returns cleanly
    empty_res = fit_scorer.run_ai_filter(
        max_jobs=0,
        db_path=ws["db_path"],
        queue_dir=ws["queue_dir"],
        output_dir=ws["tailored_dir"],
        resume_bank_dir=ws["bank_dir"],
        settings_path=ws["settings_path"],
    )
    assert empty_res["selected_count"] == 0
    assert empty_res["scored"] == 0

    j_disc, _ = db.upsert_job(
        raw_text="Discovered", canonical_url="https://ex.com/d", status="DISCOVERED", db_path=ws["db_path"]
    )
    j_ai_existing, _ = db.upsert_job(
        raw_text="Already AI", canonical_url="https://ex.com/a", status="AI_FILTER_PASSED", db_path=ws["db_path"]
    )
    p1, _ = db.upsert_job(
        raw_text="Python 1", canonical_url="https://ex.com/p1", company="P1", role="SWE", status="PREFILTER_PASSED", db_path=ws["db_path"]
    )
    p2, _ = db.upsert_job(
        raw_text="Python 2", canonical_url="https://ex.com/p2", company="P2", role="SWE", status="PREFILTER_PASSED", db_path=ws["db_path"]
    )
    p3, _ = db.upsert_job(
        raw_text="COBOL 3", canonical_url="https://ex.com/p3", company="P3", role="Dev", status="PREFILTER_PASSED", db_path=ws["db_path"]
    )

    # Dry run does not mutate DB or create queue/csv
    dry = fit_scorer.run_ai_filter(
        max_jobs=0,
        dry_run=True,
        db_path=ws["db_path"],
        queue_dir=ws["queue_dir"],
        output_dir=ws["tailored_dir"],
        resume_bank_dir=ws["bank_dir"],
        settings_path=ws["settings_path"],
        filters_path=ws["filters_path"],
    )
    assert dry["dry_run"] is True
    assert dry["selected_count"] == 3
    assert db.get_job(p1, db_path=ws["db_path"])["status"] == "PREFILTER_PASSED"
    assert not ws["csv_path"].exists()

    class _FakeLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps(
                [
                    {"db_id": p1, "company": "P1", "role": "SWE", "job_id": "1", "score": 7, "reason": "Threshold pass", "pay": ""},
                    {"db_id": p2, "company": "P2", "role": "SWE", "job_id": "2", "score": 9, "reason": "Strong pass", "pay": ""},
                    {"db_id": p3, "company": "P3", "role": "Dev", "job_id": "3", "score": 6, "reason": "Below threshold", "pay": ""},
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
        llm_client=_FakeLLM(),
    )
    assert res["scored"] == 3
    assert res["passed"] == 2
    assert res["rejected"] == 1
    assert db.get_job(p1, db_path=ws["db_path"])["status"] == "AI_FILTER_PASSED"
    assert db.get_job(p2, db_path=ws["db_path"])["status"] == "AI_FILTER_PASSED"
    assert db.get_job(p3, db_path=ws["db_path"])["status"] == "REJECTED_LLM"
    # Untouched statuses
    assert db.get_job(j_disc, db_path=ws["db_path"])["status"] == "DISCOVERED"
    assert db.get_job(j_ai_existing, db_path=ws["db_path"])["status"] == "AI_FILTER_PASSED"


@pytest.mark.parametrize("start_status", ["PREFILTER_PASSED", "REJECTED_LLM", "REJECTED_RULES"])
def test_recalculate_llm_fit_promotes_to_ai_filter_passed_and_respects_threshold(
    tmp_path: Path, start_status: str
) -> None:
    ws = _setup_workspace(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Python ML",
        canonical_url=f"https://ex.com/{start_status}",
        company="RecalcCo",
        role="MLE",
        status=start_status,
        db_path=ws["db_path"],
    )

    class _LowLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps({"score": 6, "reason": "Slightly below"})

    low_res = fit_recalculator.recalculate_llm_fit(
        ws["db_path"],
        jid,
        config={
            "resume_bank_dir": ws["bank_dir"],
            "fit_threshold": 7,
            "llm_client": _LowLLM(),
        },
    )
    assert low_res["status_upgraded"] is False
    assert db.get_job(jid, db_path=ws["db_path"])["status"] == start_status

    class _HighLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps({"score": 8, "reason": "Strong match"})

    high_res = fit_recalculator.recalculate_llm_fit(
        ws["db_path"],
        jid,
        config={
            "resume_bank_dir": ws["bank_dir"],
            "fit_threshold": 7,
            "llm_client": _HighLLM(),
        },
    )
    assert high_res["status_upgraded"] is True
    assert db.get_job(jid, db_path=ws["db_path"])["status"] == "AI_FILTER_PASSED"


@pytest.mark.parametrize(
    "accepted_status",
    ["AI_FILTER_PASSED", "TAILORED", "READY_FOR_REVIEW", "SUBMITTED", "SCREENING", "INTERVIEWING", "OFFER"],
)
def test_recalculate_llm_fit_never_downgrades_accepted_statuses(
    tmp_path: Path, accepted_status: str
) -> None:
    ws = _setup_workspace(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Python ML",
        canonical_url=f"https://ex.com/{accepted_status}",
        company="KeepCo",
        role="SWE",
        status=accepted_status,
        db_path=ws["db_path"],
    )

    class _LowLLM:
        def generate(self, _prompt: str) -> str:
            return json.dumps({"score": 1, "reason": "Low score"})

    res = fit_recalculator.recalculate_llm_fit(
        ws["db_path"],
        jid,
        config={
            "resume_bank_dir": ws["bank_dir"],
            "fit_threshold": 7,
            "llm_client": _LowLLM(),
        },
    )
    assert res["status_upgraded"] is False
    assert db.get_job(jid, db_path=ws["db_path"])["status"] == accepted_status
    assert db.get_job(jid, db_path=ws["db_path"])["fit_score"] == 1


# ---------------------------------------------------------------------------
# run_agent.py: CLI pre-pass flags
# ---------------------------------------------------------------------------


def test_run_agent_cli_prepass_default_skip_and_opt_in(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    ws["queue_dir"].mkdir(parents=True, exist_ok=True)

    with patch.object(fit_scorer, "score_staged_queue") as mock_fit:
        rc_default = run_agent.main(
            [
                "--queue-dir",
                str(ws["queue_dir"]),
                "--db-path",
                str(ws["db_path"]),
                "--output-dir",
                str(ws["tailored_dir"]),
                "--resume-bank-dir",
                str(ws["bank_dir"]),
                "--settings-path",
                str(ws["settings_path"]),
            ]
        )
        assert rc_default == 0
        mock_fit.assert_not_called()

        rc_noop = run_agent.main(
            [
                "--skip-fit-prepass",
                "--queue-dir",
                str(ws["queue_dir"]),
                "--db-path",
                str(ws["db_path"]),
                "--output-dir",
                str(ws["tailored_dir"]),
                "--resume-bank-dir",
                str(ws["bank_dir"]),
                "--settings-path",
                str(ws["settings_path"]),
            ]
        )
        assert rc_noop == 0
        mock_fit.assert_not_called()

        rc_optin = run_agent.main(
            [
                "--run-fit-prepass",
                "--queue-dir",
                str(ws["queue_dir"]),
                "--db-path",
                str(ws["db_path"]),
                "--output-dir",
                str(ws["tailored_dir"]),
                "--resume-bank-dir",
                str(ws["bank_dir"]),
                "--settings-path",
                str(ws["settings_path"]),
            ]
        )
        assert rc_optin == 0
        mock_fit.assert_called_once()


# ---------------------------------------------------------------------------
# routes_ops.py & task_runner.py
# ---------------------------------------------------------------------------


def test_ops_ai_filter_presets_all_dry_run_and_validation(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    recorded_cmds: list[list[str]] = []
    runner = TaskRunner(popen_fn=_fake_popen_factory(recorded_cmds))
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

    # Empty DB -> queued_count=0, task_id=None
    r_empty = client.post("/api/ops/ai-filter", json={"max_jobs": 5, "dry_run": False})
    assert r_empty.status_code == 200
    assert r_empty.json()["queued_count"] == 0
    assert r_empty.json()["task_id"] is None

    # Invalid max_jobs -> 422
    for bad in (0, -1, True, "invalid"):
        r_bad = client.post("/api/ops/ai-filter", json={"max_jobs": bad})
        assert r_bad.status_code == 422

    for i in range(25):
        db.upsert_job(
            raw_text=f"Python role {i}",
            canonical_url=f"https://boards.greenhouse.io/a/{i}",
            company=f"Co{i}",
            role="SWE",
            status="PREFILTER_PASSED",
            db_path=ws["db_path"],
        )

    for preset in (5, 10, 20, 7):
        r_dry = client.post("/api/ops/ai-filter", json={"max_jobs": preset, "dry_run": True})
        assert r_dry.status_code == 200
        assert r_dry.json()["queued_count"] == preset

    r_all_dry = client.post("/api/ops/ai-filter", json={"max_jobs": "all", "dry_run": True})
    assert r_all_dry.status_code == 200
    assert r_all_dry.json()["queued_count"] == 25

    r_all = client.post("/api/ops/ai-filter", json={"max_jobs": "all", "dry_run": False})
    assert r_all.status_code == 200
    runner.wait(timeout_sec=5.0)
    cmd = recorded_cmds[-1]
    assert "resume_agent.tailoring.fit_scorer" in cmd
    assert cmd[cmd.index("--max-jobs") + 1] == "0"
    assert "--fit-model" in cmd
    assert "--tailor-model" not in cmd


def test_ops_run_agent_include_unfiltered_and_settings_fallback(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    db.upsert_job(
        raw_text="Pre job",
        canonical_url="https://boards.greenhouse.io/p/1",
        company="PreCo",
        role="ML",
        status="PREFILTER_PASSED",
        db_path=ws["db_path"],
    )
    db.upsert_job(
        raw_text="AI job",
        canonical_url="https://boards.greenhouse.io/a/2",
        company="AiCo",
        role="SWE",
        status="AI_FILTER_PASSED",
        db_path=ws["db_path"],
    )

    recorded_cmds: list[list[str]] = []
    runner = TaskRunner(popen_fn=_fake_popen_factory(recorded_cmds))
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

    # Explicit False -> AI_FILTER_PASSED only
    r_false = client.post("/api/ops/run-agent", json={"max_jobs": "all", "dry_run": True, "include_unfiltered": False})
    assert r_false.status_code == 200
    assert r_false.json()["queued_count"] == 1

    # Explicit True -> AI_FILTER_PASSED + PREFILTER_PASSED
    r_true = client.post("/api/ops/run-agent", json={"max_jobs": "all", "dry_run": True, "include_unfiltered": True})
    assert r_true.status_code == 200
    assert r_true.json()["queued_count"] == 2

    # Omitted with allow_tailor_without_ai_filter: true in settings -> falls back to True
    ws["settings_path"].write_text(
        "pipeline:\n  allow_tailor_without_ai_filter: true\n  tailor_model: t-mod\n  tailor_fallback_model: t-fb\n",
        encoding="utf-8",
    )
    r_omitted = client.post("/api/ops/run-agent", json={"max_jobs": "all", "dry_run": False})
    assert r_omitted.status_code == 200
    assert r_omitted.json()["queued_count"] == 2
    runner.wait(timeout_sec=5.0)
    cmd = recorded_cmds[-1]
    assert "--skip-fit-prepass" in cmd
    assert "--tailor-model" in cmd
    assert "--tailor-fallback-model" in cmd
    assert "--fit-model" not in cmd


def test_task_runner_ai_filter_triggers_quota_refresh_on_completion(tmp_path: Path) -> None:
    recorded_cmds: list[list[str]] = []
    runner = TaskRunner(popen_fn=_fake_popen_factory(recorded_cmds))

    with patch.object(quota_tracker, "refresh_quota_async") as mock_refresh:
        runner.start(
            "ai-filter",
            ["python", "-m", "resume_agent.tailoring.fit_scorer"],
            cwd=tmp_path,
            lock_path=tmp_path / "ai.lock",
            label="AI Filter (10)",
            method="POST",
            path="/api/ops/ai-filter",
        )
        runner.wait(timeout_sec=5.0)

    mock_refresh.assert_called_once()


# ---------------------------------------------------------------------------
# daily_pipeline.py: stage order & flags
# ---------------------------------------------------------------------------


def test_daily_pipeline_runs_discover_prefilter_ai_filter_tailor_draft_cleanly(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)
    ws["settings_path"].write_text(
        ws["settings_path"].read_text(encoding="utf-8")
        + "\nanswer_drafting:\n  enabled: true\n",
        encoding="utf-8",
    )
    call_order: list[str] = []

    def fake_discover(**_kw):
        call_order.append("discover_and_prefilter")
        db.upsert_job(
            raw_text="Python role",
            canonical_url="https://boards.greenhouse.io/dp/1",
            company="DpCo",
            role="SWE",
            status="PREFILTER_PASSED",
            db_path=ws["db_path"],
        )
        return {"inserted": 1, "prefilter_passed": 1, "errors": []}

    def fake_ai_filter(**_kw):
        call_order.append("ai_filter")
        jobs = db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=ws["db_path"])
        for j in jobs:
            db.update_job_status(j["id"], "AI_FILTER_PASSED", fit_score=9, fit_reason="Great", db_path=ws["db_path"])
        return {"selected_count": len(jobs), "passed": len(jobs), "rejected": 0}

    def fake_subprocess(cmd, **_kw):
        call_order.append("tailor")
        assert "--skip-fit-prepass" in cmd
        for j in db.fetch_jobs_by_status("AI_FILTER_PASSED", db_path=ws["db_path"]):
            db.update_job_status(j["id"], "TAILORED", db_path=ws["db_path"])
            db.upsert_application_answer(
                job_db_id=j["id"],
                question_text="Why do you want to work here?",
                answer_text="",
                db_path=ws["db_path"],
            )
        return SimpleNamespace(returncode=0)

    def fake_draft(job_id, **_kw):
        call_order.append("draft")
        return {"counts": {"drafted": 1, "reused": 0}}

    fake_maint = SimpleNamespace(
        check_stale_open_jobs=lambda **_kw: call_order.append("stale_check") or {"checked": 0, "closed": 0}
    )

    with (
        patch.object(daily_pipeline.discover, "run_discovery", side_effect=fake_discover),
        patch.object(daily_pipeline, "_get_maintenance_module", return_value=fake_maint),
        patch.object(fit_scorer, "run_ai_filter", side_effect=fake_ai_filter),
        patch.object(daily_pipeline.question_harvester, "harvest_questions_for_jobs", return_value={"harvested": 0}),
        patch.object(daily_pipeline.answer_drafter, "draft_for_job", side_effect=fake_draft),
    ):
        summary = daily_pipeline.run_daily_pipeline(
            db_path=ws["db_path"],
            queue_dir=ws["queue_dir"],
            output_dir=ws["tailored_dir"],
            csv_path=ws["csv_path"],
            settings_path=ws["settings_path"],
            sources_path=ws["sources_path"],
            filters_path=ws["filters_path"],
            profile_path=ws["profile_path"],
            digest_dir=ws["digest_dir"],
            no_harvest=True,
            subprocess_runner=fake_subprocess,
        )

    assert call_order == ["discover_and_prefilter", "stale_check", "ai_filter", "tailor", "draft"]
    assert summary["status"] == "completed"
    assert summary["ai_filter_passed_count"] == 1
    assert summary["tailored_count"] == 1
    assert summary["drafted_count"] == 1
    assert "| AI Filter Passed | 1 |" in Path(summary["digest_path"]).read_text(encoding="utf-8")


def test_daily_pipeline_no_ai_filter_and_validation(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path)

    with pytest.raises(ValueError):
        daily_pipeline.run_daily_pipeline(max_ai_filter=-1, db_path=ws["db_path"], settings_path=ws["settings_path"])
    with pytest.raises(ValueError):
        daily_pipeline.run_daily_pipeline(max_ai_filter=True, db_path=ws["db_path"], settings_path=ws["settings_path"])

    fake_maint = SimpleNamespace(check_stale_open_jobs=lambda **_kw: {"checked": 0, "closed": 0})
    with (
        patch.object(daily_pipeline.discover, "run_discovery", return_value={"inserted": 0, "prefilter_passed": 0, "errors": []}),
        patch.object(daily_pipeline, "_get_maintenance_module", return_value=fake_maint),
        patch.object(fit_scorer, "run_ai_filter") as mock_ai,
        patch.object(daily_pipeline.question_harvester, "harvest_questions_for_jobs", return_value={"harvested": 0}),
        patch.object(daily_pipeline.answer_drafter, "draft_for_job", return_value={"counts": {"drafted": 0, "reused": 0}}),
    ):
        summary = daily_pipeline.run_daily_pipeline(
            db_path=ws["db_path"],
            queue_dir=ws["queue_dir"],
            output_dir=ws["tailored_dir"],
            csv_path=ws["csv_path"],
            settings_path=ws["settings_path"],
            sources_path=ws["sources_path"],
            filters_path=ws["filters_path"],
            profile_path=ws["profile_path"],
            digest_dir=ws["digest_dir"],
            no_harvest=True,
            no_ai_filter=True,
            subprocess_runner=lambda *_a, **_kw: SimpleNamespace(returncode=0),
        )

    mock_ai.assert_not_called()
    assert summary["ai_filter_passed_count"] == 0
