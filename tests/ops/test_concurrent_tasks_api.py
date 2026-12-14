"""Unit and API tests for concurrent TaskRunner, per-action cancel, quick-settings, and action_statuses."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard
from resume_agent.ops.task_runner import (
    TASK_CONFLICTS,
    TaskAlreadyRunningError,
    TaskRunner,
    normalize_action,
    tasks_conflict,
)


def _setup_ws(tmp_path: Path) -> dict[str, Path]:
    tpl_root = PROJECT_ROOT / "templates"
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    bank_dir = user_dir / "resume_bank"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(tpl_root / "resume_bank", bank_dir, dirs_exist_ok=True)
    for name in ("profile.example.yaml", "filters.example.yaml", "sources.example.yaml", "settings.example.yaml"):
        shutil.copy2(tpl_root / "config" / name, cfg_dir / name.replace(".example", ""))

    db_path = tmp_path / "data" / "jobs.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db.init_db(db_path)

    settings_path = cfg_dir / "settings.yaml"
    settings_data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    settings_data["pipeline"]["lockfile_path"] = str(tmp_path / "data" / "pipeline.lock")
    settings_data["pipeline"]["digest_dir"] = str(tmp_path / "data" / "digests")
    settings_data["maintenance"]["backup_dir"] = str(tmp_path / "data" / "backups")
    settings_path.write_text(yaml.safe_dump(settings_data, sort_keys=False), encoding="utf-8")

    return {
        "user_dir": user_dir,
        "db_path": db_path,
        "settings_path": settings_path,
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "bank_dir": bank_dir,
        "tailored_dir": tmp_path / "tailored_resumes",
        "queue_dir": tmp_path / "queue",
        "csv_path": tmp_path / "data" / "batch_summary.csv",
        "digest_dir": tmp_path / "data" / "digests",
        "backup_dir": tmp_path / "data" / "backups",
    }


def _make_client(tmp_path: Path, ws: dict[str, Path], *, task_runner: TaskRunner | None = None):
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
        task_runner=task_runner,
    )
    return app, TestClient(app)


def test_task_conflict_matrix_and_concurrent_execution(tmp_path: Path):
    assert normalize_action("discover:ats") == "discover"
    assert normalize_action("run-agent") == "tailor"
    assert tasks_conflict("discover", "ai-filter") is False
    assert tasks_conflict("ai-filter", "tailor") is False
    assert tasks_conflict("tailor", "batch-apply") is False
    assert tasks_conflict("run-pipeline", "discover") is True
    assert tasks_conflict("maintenance", "tailor") is True
    assert tasks_conflict("maintenance", "batch-apply") is False
    assert "run-pipeline" in TASK_CONFLICTS["initialize"]

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    runner = TaskRunner(db_path=db_path)

    sleep_cmd = [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(30)"]
    runner.start("discover:ats", sleep_cmd, action="discover")
    runner.start("ai-filter", sleep_cmd, action="ai-filter")

    status = runner.get_status()
    assert status["running"] is True
    assert set(status["active_tasks"].keys()) == {"discover", "ai-filter"}

    # Same action blocked
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("discover:jobspy", sleep_cmd, action="discover")

    # Conflicting action blocked
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("run-pipeline", sleep_cmd, action="run-pipeline")
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("maintenance:cleanup", sleep_cmd, action="maintenance")

    # Per-action cancel stops ONLY discover, leaving ai-filter running
    assert runner.cancel("discover") is True
    assert runner.is_running("discover") is False
    assert runner.is_running("ai-filter") is True

    # Cancel remaining task
    assert runner.cancel("ai-filter") is True
    assert runner.is_running() is False

    runs = db.fetch_action_runs(db_path=db_path)
    assert runs["discover"]["status"] == "cancelled"
    assert runs["ai-filter"]["status"] == "cancelled"


def test_per_action_cancel_and_new_ops_endpoints(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    recorded: list[list[str]] = []

    class _DummyProc:
        def __init__(self, lines: list[bytes], rc: int = 0) -> None:
            import io

            self.pid = 424242
            self.stdout = io.BytesIO(b"".join(lines))
            self._rc = rc

        def wait(self, timeout=None):
            return self._rc

        def poll(self):
            return self._rc

        def terminate(self):
            pass

    def fake_popen(argv, **_kwargs):
        recorded.append(list(argv))
        return _DummyProc([b"ok\n"], rc=0)

    runner = TaskRunner(popen_fn=fake_popen, db_path=ws["db_path"])
    _, client = _make_client(tmp_path, ws, task_runner=runner)

    # 1. init-workspace
    r_init = client.post("/api/ops/init-workspace", json={"sync_from_resume": True})
    assert r_init.status_code == 200
    assert r_init.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    assert "resume_agent.ops.init_workspace" in recorded[-1]
    assert "--sync-from-resume" in recorded[-1]

    # 2. discover with max_new_jobs & max_runtime_sec
    r_disc = client.post(
        "/api/ops/discover",
        json={"source_mode": "ats", "max_new_jobs": 25, "max_runtime_sec": 90},
    )
    assert r_disc.status_code == 200
    runner.wait(timeout_sec=5.0)
    cmd = recorded[-1]
    assert "--max-new-jobs" in cmd and "25" in cmd
    assert "--max-runtime-sec" in cmd and "90" in cmd

    # 3. maintenance with tasks list
    r_maint = client.post(
        "/api/ops/maintenance",
        json={"tasks": ["check_links", "backup"], "dry_run": True},
    )
    assert r_maint.status_code == 200
    assert r_maint.json()["tasks"] == ["check_links", "backup"]
    runner.wait(timeout_sec=5.0)
    m_cmd = recorded[-1]
    assert "--check-links" in m_cmd
    assert "--backup" in m_cmd
    assert "--dry-run" in m_cmd

    # 4. run-whole-pipeline
    r_whole = client.post(
        "/api/ops/run-whole-pipeline",
        json={"max_ai_filter": 10, "max_tailor": 3, "no_draft": True},
    )
    assert r_whole.status_code == 200
    runner.wait(timeout_sec=5.0)
    w_cmd = recorded[-1]
    assert "resume_agent.ops.daily_pipeline" in w_cmd
    assert "--max-ai-filter" in w_cmd and "10" in w_cmd
    assert "--max-tailor" in w_cmd and "3" in w_cmd
    assert "--no-draft" in w_cmd

    # 5. per-action cancel endpoint when idle
    r_cancel = client.post("/api/ops/tasks/discover/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["cancelled"] is False
    assert r_cancel.json()["action"] == "discover"


def test_quick_settings_prefilter_cap_and_action_statuses(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    _, client = _make_client(tmp_path, ws)

    # New pipeline settings defaults
    cfg = config_loader.load_settings(ws["settings_path"])
    assert cfg["pipeline"]["prefilter_batch_size"] == 0
    assert cfg["pipeline"]["status_stale_days"] == 3
    assert cfg["pipeline"]["status_many_candidates_threshold"] == 20
    assert cfg["pipeline"]["maintenance_tasks"] == ["check_links", "mark_ghosted", "cleanup", "backup"]

    # PATCH /api/ops/quick-settings updates both settings.yaml and filters.yaml
    r_qs = client.patch(
        "/api/ops/quick-settings",
        json={
            "pipeline": {"prefilter_batch_size": 2, "status_many_candidates_threshold": 2},
            "apply": {"batch_limit": 7},
            "min_llm_fit_score": 8,
            "min_resume_match_score": 0.45,
        },
    )
    assert r_qs.status_code == 200
    qs_body = r_qs.json()
    assert qs_body["ok"] is True
    assert qs_body["settings_updated"] is True
    assert qs_body["filters_updated"] is True
    assert qs_body["settings"]["pipeline"]["prefilter_batch_size"] == 2
    assert qs_body["settings"]["apply"]["batch_limit"] == 7
    active_prof = qs_body["filters"]["active_profile"]
    assert qs_body["filters"]["profiles"][active_prof]["min_llm_fit_score"] == 8
    assert qs_body["filters"]["profiles"][active_prof]["min_resume_match_score"] == pytest.approx(0.45)

    # Insert 3 DISCOVERED jobs and verify refilter max_jobs cap + action_statuses
    for i in range(3):
        db.upsert_job(
            role=f"ML Engineer {i}",
            company=f"Acme {i}",
            canonical_url=f"https://boards.greenhouse.io/acme{i}/jobs/{100 + i}",
            ats_type="greenhouse",
            status="DISCOVERED",
            raw_text="Python PyTorch machine learning engineer",
            db_path=ws["db_path"],
        )

    r_refilter = client.post("/api/jobs/refilter", json={"max_jobs": 2})
    assert r_refilter.status_code == 200
    assert r_refilter.json()["evaluated"] == 2

    # Check action_runs recorded prefilter
    runs = db.fetch_action_runs(db_path=ws["db_path"])
    assert runs["prefilter"]["status"] == "completed"

    # Check GET /api/summary action_statuses
    summary = client.get("/api/summary").json()
    statuses = summary["action_statuses"]
    assert statuses["initialize"]["color"] == "green"
    assert statuses["discover"]["color"] == "red"
    assert statuses["discover"]["prereqs"] == []
    # prefilter has 3 eligible >= threshold 2 -> yellow
    assert statuses["prefilter"]["color"] == "yellow"
    assert statuses["prefilter"]["eligible"] == 3

    # Record recent discover run + active board -> discover becomes green
    db.upsert_discovered_board("greenhouse", "acme", "Acme", "manual", db_path=ws["db_path"])
    db.record_action_run("discover", "completed", db_path=ws["db_path"])
    summary2 = client.get("/api/summary").json()
    assert summary2["action_statuses"]["discover"]["color"] == "green"

    # Stale discover run -> yellow
    stale_ts = (datetime.now(timezone.utc) - timedelta(days=5)).replace(microsecond=0).isoformat()
    db.record_action_run("discover", "completed", finished_at=stale_ts, db_path=ws["db_path"])
    summary3 = client.get("/api/summary").json()
    assert summary3["action_statuses"]["discover"]["color"] == "yellow"
