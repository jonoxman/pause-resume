"""Comprehensive unit and edge-case tests for concurrent TaskRunner, ops endpoints,
quick-settings, prefilter max_jobs cap, action_runs persistence, and action_statuses.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import shutil
import sys
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db
from resume_agent.discovery import prefilter
from resume_agent.ops import dashboard, maintenance
from resume_agent.ops.session_logs import SessionLogStore
from resume_agent.ops.task_runner import (
    KNOWN_ACTIONS,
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
    for name in (
        "profile.example.yaml",
        "filters.example.yaml",
        "sources.example.yaml",
        "settings.example.yaml",
    ):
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


def _make_client(
    tmp_path: Path,
    ws: dict[str, Path],
    *,
    task_runner: TaskRunner | None = None,
) -> tuple[Any, TestClient]:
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


class _ControlledProc:
    """Fake subprocess that stays alive until released or terminated."""

    def __init__(self, pid: int = 90001, rc: int = 0, lines: list[bytes] | None = None) -> None:
        self.pid = pid
        self._rc = rc
        self._done = threading.Event()
        self._cancelled = False
        self._lines = list(lines or [])
        self.stdout = self._Stream(self)

    class _Stream:
        def __init__(self, owner: "_ControlledProc") -> None:
            self._owner = owner
            self._idx = 0

        def readline(self) -> bytes:
            if self._idx < len(self._owner._lines):
                line = self._owner._lines[self._idx]
                self._idx += 1
                return line
            self._owner._done.wait(timeout=10.0)
            return b""

        def close(self) -> None:
            pass

    def release(self, rc: int | None = None) -> None:
        if rc is not None:
            self._rc = rc
        self._done.set()

    def terminate(self) -> None:
        self._cancelled = True
        self._rc = -15
        self._done.set()

    def kill(self) -> None:
        self._cancelled = True
        self._rc = -9
        self._done.set()

    def poll(self) -> int | None:
        return self._rc if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        self._done.wait(timeout=timeout)
        return self._rc


# ---------------------------------------------------------------------------
# 1. TaskRunner: normalize_action, TASK_CONFLICTS, concurrency & cancel
# ---------------------------------------------------------------------------


def test_normalize_action_and_conflict_matrix_edge_cases():
    assert normalize_action("run-agent") == "tailor"
    assert normalize_action("  RUN-AGENT ") == "tailor"
    assert normalize_action("discover:ats") == "discover"
    assert normalize_action("Discover:JobSpy") == "discover"
    assert normalize_action("maintenance:check_links,backup") == "maintenance"
    assert normalize_action("unknown:sub") == "unknown:sub"
    assert normalize_action("") == ""

    # Every KNOWN_ACTION conflicts with itself and with run-pipeline
    for action in KNOWN_ACTIONS:
        assert tasks_conflict(action, action) is True
        assert tasks_conflict(action, "run-pipeline") is True
        assert tasks_conflict("run-pipeline", action) is True

    # Unknown actions safely conflict with everything
    assert tasks_conflict("custom-unknown", "discover") is True
    assert tasks_conflict("discover", "custom-unknown") is True

    # Non-conflicting pairs among the 4 concurrent pipeline stages
    concurrent_four = ("discover", "ai-filter", "tailor", "batch-apply")
    for a in concurrent_four:
        for b in concurrent_four:
            if a != b:
                assert tasks_conflict(a, b) is False

    # Maintenance conflicts with everything except batch-apply
    for action in ("initialize", "discover", "prefilter", "ai-filter", "tailor", "maintenance", "run-pipeline"):
        assert tasks_conflict("maintenance", action) is True
        assert tasks_conflict(action, "maintenance") is True
    assert tasks_conflict("maintenance", "batch-apply") is False
    assert tasks_conflict("batch-apply", "maintenance") is False


def test_task_runner_four_concurrent_actions_selective_cancel_and_status(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    procs: list[_ControlledProc] = []
    lock = threading.Lock()

    def fake_popen(_argv, **_kwargs):
        with lock:
            p = _ControlledProc(pid=80000 + len(procs) + 1)
            procs.append(p)
            return p

    logs = SessionLogStore()
    runner = TaskRunner(popen_fn=fake_popen, session_logs=logs, db_path=ws["db_path"])
    _, client = _make_client(tmp_path, ws, task_runner=runner)

    # Start all 4 non-conflicting actions simultaneously
    id_disc = runner.start("discover:ats", ["echo", "1"], action="discover")
    id_ai = runner.start("ai-filter", ["echo", "2"], action="ai-filter")
    id_tailor = runner.start("run-agent", ["echo", "3"])  # normalized -> tailor
    id_apply = runner.start("batch-apply", ["echo", "4"], action="batch-apply")

    assert len({id_disc, id_ai, id_tailor, id_apply}) == 4
    for action in ("discover", "ai-filter", "tailor", "batch-apply"):
        assert runner.is_running(action) is True

    # Duplicate same-action blocked (including alias run-agent -> tailor)
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("discover:jobspy", ["echo", "dup"], action="discover")
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("tailor", ["echo", "dup"])

    # Conflicting actions blocked
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("run-pipeline", ["echo", "pipe"], action="run-pipeline")
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("maintenance:cleanup", ["echo", "maint"], action="maintenance")

    # /api/ops/tasks/current reports all 4 active_tasks accurately
    cur = client.get("/api/ops/tasks/current")
    assert cur.status_code == 200
    cur_body = cur.json()
    assert cur_body["running"] is True
    assert cur_body["status"] == "running"
    assert set(cur_body["active_tasks"].keys()) == {"discover", "ai-filter", "tailor", "batch-apply"}
    assert cur_body["active_tasks"]["tailor"]["task_id"] == id_tailor
    assert cur_body["active_tasks"]["tailor"]["action"] == "tailor"
    assert cur_body["active_tasks"]["discover"]["name"] == "discover:ats"
    assert cur_body["active_tasks"]["discover"]["log_id"] is not None

    # Cancel ONLY tailor via alias 'run-agent' endpoint
    r_cancel = client.post("/api/ops/tasks/run-agent/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["cancelled"] is True
    assert r_cancel.json()["action"] == "tailor"

    assert runner.is_running("tailor") is False
    assert runner.is_running("discover") is True
    assert runner.is_running("ai-filter") is True
    assert runner.is_running("batch-apply") is True

    # Cancelling an already-stopped action returns cancelled=False without touching others
    r_cancel_again = client.post("/api/ops/tasks/tailor/cancel")
    assert r_cancel_again.status_code == 200
    assert r_cancel_again.json()["cancelled"] is False
    assert runner.is_running("discover") is True

    # Complete discover cleanly while ai-filter and batch-apply remain running
    procs[0].release(rc=0)
    runner.wait(timeout_sec=5.0, action="discover")
    assert runner.is_running("discover") is False

    cur2 = client.get("/api/ops/tasks/current").json()
    assert cur2["running"] is True
    assert set(cur2["active_tasks"].keys()) == {"ai-filter", "batch-apply"}

    # Now maintenance can start only after ai-filter is done, wait: batch-apply doesn't conflict with maintenance!
    procs[1].release(rc=0)
    runner.wait(timeout_sec=5.0, action="ai-filter")
    id_maint = runner.start("maintenance:backup", ["echo", "m"], action="maintenance")
    assert id_maint
    assert runner.is_running("maintenance") is True
    assert runner.is_running("batch-apply") is True

    # Release remaining procs and verify action_runs persistence
    procs[3].release(rc=0)
    procs[4].release(rc=1)  # maintenance fails
    runner.wait(timeout_sec=5.0)
    assert runner.is_running() is False

    cur3 = client.get("/api/ops/tasks/current").json()
    assert cur3["running"] is False
    assert cur3["active_tasks"] == {}

    runs = db.fetch_action_runs(db_path=ws["db_path"])
    assert runs["discover"]["status"] == "completed"
    assert runs["ai-filter"]["status"] == "completed"
    assert runs["tailor"]["status"] == "cancelled"
    assert runs["batch-apply"]["status"] == "completed"
    assert runs["maintenance"]["status"] == "failed"


def test_run_pipeline_blocks_all_actions_and_global_cancel(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    procs: list[_ControlledProc] = []

    def fake_popen(_argv, **_kwargs):
        p = _ControlledProc(pid=81000 + len(procs) + 1)
        procs.append(p)
        return p

    runner = TaskRunner(popen_fn=fake_popen, db_path=ws["db_path"])
    _, client = _make_client(tmp_path, ws, task_runner=runner)

    r_pipe = client.post("/api/ops/run-whole-pipeline", json={"max_ai_filter": 5})
    assert r_pipe.status_code == 200

    # Every other action endpoint should return 409 while run-pipeline is active
    assert client.post("/api/ops/discover", json={"source_mode": "ats"}).status_code == 409
    assert client.post("/api/ops/init-workspace", json={}).status_code == 409
    assert client.post("/api/ops/batch-apply", json={"limit": 1}).status_code == 409
    assert client.post("/api/ops/maintenance", json={"tasks": ["backup"]}).status_code == 409

    # Global cancel stops it
    r_cancel = client.post("/api/ops/tasks/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["cancelled"] is True
    assert runner.is_running() is False


# ---------------------------------------------------------------------------
# 2. Ops endpoints: init-workspace, run-whole-pipeline, discover, maintenance
# ---------------------------------------------------------------------------


def test_init_workspace_and_run_whole_pipeline_validation_and_flags(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    recorded: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded.append(list(argv))
        p = _ControlledProc(pid=82001, lines=[b"done\n"])
        p.release(rc=0)
        return p

    runner = TaskRunner(popen_fn=fake_popen, db_path=ws["db_path"])
    _, client = _make_client(tmp_path, ws, task_runner=runner)

    # Dry-run init-workspace does not spawn subprocess
    r_dry = client.post("/api/ops/init-workspace", json={"dry_run": True})
    assert r_dry.status_code == 200
    assert r_dry.json()["dry_run"] is True
    assert r_dry.json()["task_id"] is None
    assert recorded == []

    # Full init-workspace flags
    r_init = client.post(
        "/api/ops/init-workspace",
        json={"force": True, "sync_from_resume": True, "no_git_hooks": True},
    )
    assert r_init.status_code == 200
    runner.wait(timeout_sec=5.0)
    cmd = recorded[-1]
    assert "resume_agent.ops.init_workspace" in cmd
    assert "--force" in cmd
    assert "--sync-from-resume" in cmd
    assert "--no-git-hooks" in cmd
    assert str(tmp_path) in cmd

    # run-whole-pipeline validation: bool and negative rejected with 422
    assert client.post("/api/ops/run-whole-pipeline", json={"max_ai_filter": True}).status_code == 422
    assert client.post("/api/ops/run-whole-pipeline", json={"max_tailor": -1}).status_code == 422

    r_whole = client.post(
        "/api/ops/run-whole-pipeline",
        json={
            "dry_run": True,
            "profile": "ml",
            "max_ai_filter": 0,
            "max_tailor": 2,
            "no_ai_filter": True,
            "no_tailor": True,
            "no_draft": True,
        },
    )
    assert r_whole.status_code == 200
    runner.wait(timeout_sec=5.0)
    w_cmd = recorded[-1]
    assert "resume_agent.ops.daily_pipeline" in w_cmd
    assert "--dry-run" in w_cmd
    assert "--profile" in w_cmd and "ml" in w_cmd
    assert "--max-ai-filter" in w_cmd and "0" in w_cmd
    assert "--max-tailor" in w_cmd and "2" in w_cmd
    assert "--no-ai-filter" in w_cmd
    assert "--no-tailor" in w_cmd
    assert "--no-draft" in w_cmd


def test_discover_caps_and_maintenance_multi_task_vs_legacy_sync(tmp_path: Path, monkeypatch):
    ws = _setup_ws(tmp_path)
    recorded: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded.append(list(argv))
        p = _ControlledProc(pid=83001, lines=[b"ok\n"])
        p.release(rc=0)
        return p

    runner = TaskRunner(popen_fn=fake_popen, db_path=ws["db_path"])
    _, client = _make_client(tmp_path, ws, task_runner=runner)

    # Discover validation edge cases
    assert client.post("/api/ops/discover", json={"max_new_jobs": 0}).status_code == 422
    assert client.post("/api/ops/discover", json={"max_new_jobs": True}).status_code == 422
    assert client.post("/api/ops/discover", json={"max_runtime_sec": 0}).status_code == 422
    assert client.post("/api/ops/discover", json={"max_runtime_sec": False}).status_code == 422
    assert client.post("/api/ops/discover", json={"source_mode": "invalid_mode"}).status_code == 422

    r_disc = client.post(
        "/api/ops/discover",
        json={"source_mode": "feeds", "max_new_jobs": 15, "max_runtime_sec": 45, "dry_run": True},
    )
    assert r_disc.status_code == 200
    runner.wait(timeout_sec=5.0)
    d_cmd = recorded[-1]
    assert "--feeds-only" in d_cmd
    assert "--dry-run" in d_cmd
    assert "--max-new-jobs" in d_cmd and "15" in d_cmd
    assert "--max-runtime-sec" in d_cmd and "45" in d_cmd

    # Maintenance multi-task validation edge cases
    assert client.post("/api/ops/maintenance", json={"tasks": []}).status_code == 422
    assert client.post("/api/ops/maintenance", json={"tasks": ["  "]}).status_code == 422
    assert client.post("/api/ops/maintenance", json={"tasks": ["check_links", "bogus"]}).status_code == 422

    # health_check-only routes to init_workspace --check
    r_hc = client.post("/api/ops/maintenance", json={"tasks": ["health_check"]})
    assert r_hc.status_code == 200
    assert r_hc.json()["tasks"] == ["health_check"]
    runner.wait(timeout_sec=5.0)
    assert "resume_agent.ops.init_workspace" in recorded[-1]
    assert "--check" in recorded[-1]

    # Multi-task list with all 4 maintenance flags
    r_multi = client.post(
        "/api/ops/maintenance",
        json={"tasks": ["check_links", "mark_ghosted", "cleanup", "backup"]},
    )
    assert r_multi.status_code == 200
    runner.wait(timeout_sec=5.0)
    m_cmd = recorded[-1]
    assert "--check-links" in m_cmd
    assert "--mark-ghosted" in m_cmd
    assert "--cleanup" in m_cmd
    assert "--backup" in m_cmd

    # Empty-body legacy sync maintenance response preserved
    def fake_run_maintenance(**_kwargs):
        return {
            "links": {"checked": 4, "closed": 1},
            "ghosted": {"count": 2},
            "pruned_rejected_text": 3,
            "backup": {"backup_path": str(ws["backup_dir"] / "jobs_backup_test.db")},
            "cleanup": {"deleted": 1},
        }

    monkeypatch.setattr(maintenance, "run_maintenance", fake_run_maintenance)
    r_sync = client.post("/api/ops/maintenance")
    assert r_sync.status_code == 200
    sync_body = r_sync.json()
    assert sync_body["ok"] is True
    assert sync_body["links_checked"] == 4
    assert sync_body["links_closed"] == 1
    assert sync_body["ghosted_count"] == 2
    assert sync_body["pruned_rejected_text"] == 3
    assert sync_body["backup_file"] == "jobs_backup_test.db"
    assert sync_body["cleanup"] == {"deleted": 1}
    assert "summary" in sync_body
    assert db.fetch_action_runs(db_path=ws["db_path"])["maintenance"]["status"] == "completed"


# ---------------------------------------------------------------------------
# 3. Quick-settings & Refilter max_jobs cap
# ---------------------------------------------------------------------------


def test_quick_settings_isolation_partial_updates_and_validation(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    _, client = _make_client(tmp_path, ws)

    # Partial update: settings only (filters_updated should be False)
    r1 = client.patch(
        "/api/ops/quick-settings",
        json={"pipeline": {"prefilter_batch_size": 12, "status_stale_days": 5}},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["settings_updated"] is True
    assert b1["filters_updated"] is False
    assert b1["settings"]["pipeline"]["prefilter_batch_size"] == 12
    assert b1["settings"]["pipeline"]["status_stale_days"] == 5

    # Verify persisted to tmp_path settings.yaml
    persisted_cfg = config_loader.load_settings(ws["settings_path"])
    assert persisted_cfg["pipeline"]["prefilter_batch_size"] == 12
    assert persisted_cfg["pipeline"]["status_stale_days"] == 5

    # Partial update: filters only (settings_updated should be False)
    r2 = client.patch(
        "/api/ops/quick-settings",
        json={"min_resume_match_score": 4, "min_llm_fit_score": 7},
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["settings_updated"] is False
    assert b2["filters_updated"] is True
    persisted_filters = config_loader.load_filters(ws["filters_path"])
    active = persisted_filters["active_profile"]
    assert persisted_filters["profiles"][active]["min_resume_match_score"] == 4
    assert persisted_filters["profiles"][active]["min_llm_fit_score"] == 7

    # Validation failures -> 422
    assert client.patch("/api/ops/quick-settings", json={"pipeline": {"status_stale_days": 0}}).status_code == 422
    assert client.patch("/api/ops/quick-settings", json={"active_profile": "nonexistent_prof"}).status_code == 422
    assert client.patch("/api/ops/quick-settings", json={"min_llm_fit_score": True}).status_code == 422
    assert client.patch("/api/ops/quick-settings", json={"min_resume_match_score": False}).status_code == 422


def test_refilter_max_jobs_cap_and_settings_fallback(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    _, client = _make_client(tmp_path, ws)

    for i in range(5):
        db.upsert_job(
            role=f"Backend Engineer {i}",
            company=f"Corp {i}",
            canonical_url=f"https://boards.greenhouse.io/corp{i}/jobs/{500 + i}",
            ats_type="greenhouse",
            status="DISCOVERED",
            raw_text="Python FastAPI SQLite distributed systems",
            db_path=ws["db_path"],
        )

    # Validation: bool and negative rejected
    assert client.post("/api/jobs/refilter", json={"max_jobs": True}).status_code == 422
    assert client.post("/api/jobs/refilter", json={"max_jobs": -2}).status_code == 422

    # Explicit max_jobs=2 caps evaluation to 2
    r_cap = client.post("/api/jobs/refilter", json={"max_jobs": 2})
    assert r_cap.status_code == 200
    assert r_cap.json()["evaluated"] == 2

    # Update settings prefilter_batch_size=3 and omit max_jobs in request -> uses 3
    client.patch("/api/ops/quick-settings", json={"pipeline": {"prefilter_batch_size": 3}})
    r_cfg_cap = client.post("/api/jobs/refilter", json={})
    assert r_cfg_cap.status_code == 200
    assert r_cfg_cap.json()["evaluated"] == 3

    # max_jobs=0 means unlimited -> evaluates all 5
    r_all = client.post("/api/jobs/refilter", json={"max_jobs": 0})
    assert r_all.status_code == 200
    assert r_all.json()["evaluated"] == 5

    # Direct prefilter.run_prefilter validation
    with pytest.raises(ValueError):
        prefilter.run_prefilter(db_path=ws["db_path"], filters_path=ws["filters_path"], max_jobs=-1)
    with pytest.raises(ValueError):
        prefilter.run_prefilter(db_path=ws["db_path"], filters_path=ws["filters_path"], max_jobs=True)


# ---------------------------------------------------------------------------
# 4. action_runs persistence & GET /api/summary action_statuses transitions
# ---------------------------------------------------------------------------


def test_action_runs_persistence_and_action_statuses_transitions(tmp_path: Path):
    ws = _setup_ws(tmp_path)
    _, client = _make_client(tmp_path, ws)

    # Empty workspace: discover & run-pipeline are red (no active boards),
    # count tiles are red with expected prereqs.
    s0 = client.get("/api/summary").json()["action_statuses"]
    assert s0["initialize"]["color"] == "green"
    assert s0["discover"]["color"] == "red"
    assert s0["discover"]["prereqs"] == []
    assert s0["run-pipeline"]["color"] == "red"
    assert s0["prefilter"]["color"] == "red"
    assert s0["prefilter"]["prereqs"] == ["discover"]
    assert s0["ai-filter"]["color"] == "red"
    assert s0["ai-filter"]["prereqs"] == ["prefilter"]
    assert s0["tailor"]["color"] == "red"
    assert s0["tailor"]["prereqs"] == ["ai-filter"]
    assert s0["batch-apply"]["color"] == "red"
    assert s0["batch-apply"]["prereqs"] == ["tailor"]

    # Add active board -> discover becomes yellow ("Never run yet.")
    db.upsert_discovered_board("greenhouse", "acme", "Acme", "manual", db_path=ws["db_path"])
    s1 = client.get("/api/summary").json()["action_statuses"]
    assert s1["discover"]["color"] == "yellow"
    assert s1["discover"]["eligible"] == 1

    # Failed run -> remains yellow with failure reason
    db.record_action_run("discover", "failed", db_path=ws["db_path"])
    s2 = client.get("/api/summary").json()["action_statuses"]
    assert s2["discover"]["color"] == "yellow"
    assert "did not complete" in s2["discover"]["reason"].lower()

    # Completed 2 days ago with default status_stale_days=3 -> green
    two_days_ago = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat()
    db.record_action_run("discover", "completed", finished_at=two_days_ago, db_path=ws["db_path"])
    s3 = client.get("/api/summary").json()["action_statuses"]
    assert s3["discover"]["color"] == "green"

    # Lower status_stale_days to 2 via quick-settings -> same 2-day-old run becomes yellow
    r_qs = client.patch(
        "/api/ops/quick-settings",
        json={"pipeline": {"status_stale_days": 2, "status_many_candidates_threshold": 3}},
    )
    assert r_qs.status_code == 200
    assert r_qs.json()["summary"]["action_statuses"]["discover"]["color"] == "yellow"

    # Count-based threshold: 2 PREFILTER_PASSED jobs < threshold 3, no run yet -> yellow
    for i in range(2):
        db.upsert_job(
            role=f"SWE {i}",
            company=f"Co {i}",
            canonical_url=f"https://boards.greenhouse.io/co{i}/jobs/{700 + i}",
            ats_type="greenhouse",
            status="PREFILTER_PASSED",
            raw_text="Python FastAPI",
            db_path=ws["db_path"],
        )
    s4 = client.get("/api/summary").json()["action_statuses"]
    assert s4["ai-filter"]["color"] == "yellow"
    assert s4["ai-filter"]["eligible"] == 2

    # Record ai-filter completed -> green (2 < 3)
    db.record_action_run("ai-filter", "completed", db_path=ws["db_path"])
    s5 = client.get("/api/summary").json()["action_statuses"]
    assert s5["ai-filter"]["color"] == "green"

    # Add 3rd PREFILTER_PASSED job -> 3 >= threshold 3 -> transitions to yellow
    db.upsert_job(
        role="SWE 2",
        company="Co 2",
        canonical_url="https://boards.greenhouse.io/co2/jobs/702",
        ats_type="greenhouse",
        status="PREFILTER_PASSED",
        raw_text="Python FastAPI",
        db_path=ws["db_path"],
    )
    s6 = client.get("/api/summary").json()["action_statuses"]
    assert s6["ai-filter"]["color"] == "yellow"
    assert s6["ai-filter"]["eligible"] == 3

    # When allow_tailor_without_ai_filter=True, tailor prereqs switch to ["prefilter"]
    r_allow = client.patch(
        "/api/ops/quick-settings",
        json={"pipeline": {"allow_tailor_without_ai_filter": True}},
    )
    assert r_allow.status_code == 200
    tailor_status = r_allow.json()["summary"]["action_statuses"]["tailor"]
    assert tailor_status["prereqs"] == ["prefilter"]
    assert tailor_status["eligible"] == 3


def test_action_statuses_empty_reasons_use_plain_user_copy(tmp_path: Path):
    """Empty action-tile status reasons contain zero DB status codes or 'LLM' text."""
    ws = _setup_ws(tmp_path)
    _, client = _make_client(tmp_path, ws)

    db_terms = (
        "DISCOVERED",
        "PREFILTER_PASSED",
        "AI_FILTER_PASSED",
        "TAILORED",
        "READY_FOR_REVIEW",
        "REJECTED_RULES",
        "REJECTED_LLM",
        "CLOSED_OR_SKIPPED",
        "LLM",
    )

    for allow_override in (False, True):
        if allow_override:
            r_patch = client.patch(
                "/api/ops/quick-settings",
                json={"pipeline": {"allow_tailor_without_ai_filter": True}},
            )
            assert r_patch.status_code == 200
            statuses = r_patch.json()["summary"]["action_statuses"]
        else:
            statuses = client.get("/api/summary").json()["action_statuses"]

        assert statuses["tailor"]["reason"] == "No eligible jobs"
        for action_key, entry in statuses.items():
            reason = entry.get("reason") or ""
            for term in db_terms:
                assert term not in reason.upper() if term == "LLM" else term not in reason, (
                    f"{action_key} reason leaked {term!r}: {reason!r}"
                )
