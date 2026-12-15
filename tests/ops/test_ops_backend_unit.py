from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import db, ops_utils
from resume_agent.ops import dashboard, init_workspace
from resume_agent.ops.task_runner import (
    TaskAlreadyRunningError,
    TaskRunner,
    release_stale_lock_if_safe,
)


class _DummyProc:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        returncode: int = 0,
        pid: int = 424242,
    ) -> None:
        self.stdout = io.BytesIO(b"".join(chunks))
        self._returncode = returncode
        self.pid = pid
        self.terminated = False

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def poll(self) -> int:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True


def _setup_workspace(tmp_path: Path) -> dict[str, Any]:
    db_path = tmp_path / "data" / "jobs.db"
    csv_path = tmp_path / "tailored_resumes" / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    queue_dir = tmp_path / "queue"
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    bank_dir = user_dir / "resume_bank"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    for name in ("profile", "filters", "sources", "settings"):
        shutil.copy2(
            PROJECT_ROOT / "templates" / "config" / f"{name}.example.yaml",
            cfg_dir / f"{name}.yaml",
        )
    (user_dir / "jobs.txt").write_text("", encoding="utf-8")

    filters_data = yaml.safe_load((cfg_dir / "filters.yaml").read_text(encoding="utf-8"))
    active = filters_data["active_profile"]
    filters_data["profiles"][active]["preferred_companies"] = ["PreferredCo"]
    (cfg_dir / "filters.yaml").write_text(
        yaml.safe_dump(filters_data, sort_keys=False),
        encoding="utf-8",
    )

    settings_data = yaml.safe_load((cfg_dir / "settings.yaml").read_text(encoding="utf-8"))
    settings_data["pipeline"]["lockfile_path"] = str(tmp_path / "data" / "pipeline.lock")
    settings_data["pipeline"]["digest_dir"] = str(digest_dir)
    settings_data["maintenance"]["backup_dir"] = str(backup_dir)
    (cfg_dir / "settings.yaml").write_text(
        yaml.safe_dump(settings_data, sort_keys=False),
        encoding="utf-8",
    )

    db.init_db(db_path)
    return {
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "queue_dir": queue_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "user_dir": user_dir,
        "settings_path": cfg_dir / "settings.yaml",
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "bank_dir": bank_dir,
        "lock_path": tmp_path / "data" / "pipeline.lock",
    }


def _make_app_and_client(
    tmp_path: Path,
    ws: dict[str, Any],
    *,
    task_runner: TaskRunner | None = None,
    scheduler_runner: Any = None,
):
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
        scheduler_runner=scheduler_runner,
    )
    return app, TestClient(app)


# ---------------------------------------------------------------------------
# TaskRunner unit tests
# ---------------------------------------------------------------------------


def test_task_runner_validation_and_popen_failure():
    with pytest.raises(ValueError):
        TaskRunner(max_lines=0)
    with pytest.raises(ValueError):
        TaskRunner(max_lines=-3)
    with pytest.raises(ValueError):
        TaskRunner(max_lines=True)

    runner = TaskRunner(max_lines=10)
    with pytest.raises(ValueError):
        runner.start("empty", [])

    def failing_popen(*_args, **_kwargs):
        raise FileNotFoundError("executable missing")

    fail_runner = TaskRunner(popen_fn=failing_popen)
    with pytest.raises(FileNotFoundError):
        fail_runner.start("bad-bin", ["nonexistent-exe"])
    assert fail_runner.is_running() is False
    assert fail_runner.get_status()["status"] == "idle"


def test_task_runner_rolling_buffer_non_utf8_and_exit_codes():
    runner = TaskRunner(max_lines=4)
    tid = runner.start(
        "buf-test",
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "sys.stdout.buffer.write(b'L1\\r\\nL2\\n\\x80\\xff_bad\\nL4\\nL5\\r\\nL6\\n'); "
                "sys.stdout.flush()"
            ),
        ],
    )
    st = runner.wait(timeout_sec=10.0)
    assert st["task_id"] == tid
    assert st["status"] == "completed"
    assert st["running"] is False
    assert st["exit_code"] == 0
    assert st["lines"] == ["\ufffd\ufffd_bad", "L4", "L5", "L6"]

    # Non-zero exit code -> failed status with captured exit_code
    fail_runner = TaskRunner(max_lines=10)
    fail_tid = fail_runner.start(
        "fail-cmd",
        [sys.executable, "-c", "import sys; print('err out'); sys.exit(7)"],
    )
    fail_st = fail_runner.wait(timeout_sec=10.0)
    assert fail_st["task_id"] == fail_tid
    assert fail_st["status"] == "failed"
    assert fail_st["running"] is False
    assert fail_st["exit_code"] == 7
    assert fail_st["lines"] == ["err out"]

    # Can start another task immediately after failure
    ok_tid = fail_runner.start("recover-cmd", [sys.executable, "-c", "print('ok')"])
    ok_st = fail_runner.wait(timeout_sec=10.0)
    assert ok_st["task_id"] == ok_tid
    assert ok_st["status"] == "completed"
    assert ok_st["exit_code"] == 0
    assert ok_st["lines"] == ["ok"]


def test_task_runner_concurrent_start_rejected_and_clean_cancel(tmp_path: Path):
    lock_path = tmp_path / "runner.lock"
    runner = TaskRunner(default_lock_path=lock_path)
    assert runner.cancel() is False

    script = (
        "import json, os, pathlib, time; "
        f"pathlib.Path({str(lock_path)!r}).write_text(json.dumps({{'pid': os.getpid()}}), encoding='utf-8'); "
        "print('ready', flush=True); "
        "time.sleep(30)"
    )
    runner.start("sleeper", [sys.executable, "-c", script])

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cur = runner.get_status()
        if "ready" in cur["lines"] and lock_path.exists():
            break
        time.sleep(0.05)

    assert runner.is_running() is True
    with pytest.raises(TaskAlreadyRunningError):
        runner.start("second", [sys.executable, "-c", "print('blocked')"])

    assert runner.cancel(timeout_sec=5.0) is True
    after = runner.get_status()
    assert after["running"] is False
    assert after["status"] == "cancelled"
    assert not lock_path.exists()
    assert runner.cancel() is False

    # Runner is reusable after cancel
    runner.start("post-cancel", [sys.executable, "-c", "print('resumed')"])
    res = runner.wait(timeout_sec=10.0)
    assert res["status"] == "completed"
    assert res["lines"] == ["resumed"]


def test_release_stale_lock_if_safe_edge_cases(tmp_path: Path):
    assert release_stale_lock_if_safe(None) is False
    assert release_stale_lock_if_safe(tmp_path / "missing.lock") is False

    corrupt = tmp_path / "corrupt.lock"
    corrupt.write_text("{not-json", encoding="utf-8")
    assert release_stale_lock_if_safe(corrupt) is True
    assert not corrupt.exists()

    non_dict = tmp_path / "list.lock"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    assert release_stale_lock_if_safe(non_dict) is True
    assert not non_dict.exists()

    bad_pid = tmp_path / "bad_pid.lock"
    bad_pid.write_text(json.dumps({"pid": True}), encoding="utf-8")
    assert release_stale_lock_if_safe(bad_pid) is True
    assert not bad_pid.exists()

    dead_pid = tmp_path / "dead.lock"
    dead_pid.write_text(json.dumps({"pid": 99999999}), encoding="utf-8")
    assert release_stale_lock_if_safe(dead_pid) is True
    assert not dead_pid.exists()

    live_pid = tmp_path / "live.lock"
    live_pid.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    assert release_stale_lock_if_safe(live_pid, expected_pid=os.getpid()) is False
    assert live_pid.exists()


# ---------------------------------------------------------------------------
# /api/ops/run-agent tests
# ---------------------------------------------------------------------------


def test_ops_run_agent_caps_validation_and_dry_run(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    for idx in range(22):
        db.upsert_job(
            raw_text=f"Python Engineer role {idx}",
            canonical_url=f"https://boards.greenhouse.io/co/{idx}",
            company="PreferredCo" if idx == 0 else f"Co{idx}",
            role=f"Engineer {idx}",
            ats_type="greenhouse",
            status="AI_FILTER_PASSED",
            posted_at=f"2026-12-{(idx % 28) + 1:02d}T10:00:00+00:00",
            db_path=ws["db_path"],
        )

    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return _DummyProc([b"done\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    # Dry-run with 5, 10, 20, custom int, "all", and omitted body
    for payload, expected_count in (
        ({"max_jobs": 5, "dry_run": True}, 5),
        ({"max_jobs": 10, "dry_run": True}, 10),
        ({"max_jobs": 20, "dry_run": True}, 20),
        ({"max_jobs": 7, "dry_run": True}, 7),
        ({"max_jobs": "all", "dry_run": True}, 22),
        ({"max_jobs": " ALL ", "dry_run": True}, 22),
        ({"dry_run": True}, 22),
    ):
        resp = client.post("/api/ops/run-agent", json=payload)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["task_id"] is None
        assert body["dry_run"] is True
        assert body["queued_count"] == expected_count
        assert not ws["queue_dir"].exists()
        assert recorded_cmds == []

    # Invalid max_jobs inputs
    for bad in (0, -1, -50, "0", "-5", "abc", True, False):
        resp = client.post("/api/ops/run-agent", json={"max_jobs": bad})
        assert resp.status_code == 422, f"Expected 422 for max_jobs={bad!r}, got {resp.status_code}"

    # Real run with max_jobs=5 stages 5 queue files and passes model flags from settings
    r_five = client.post("/api/ops/run-agent", json={"max_jobs": 5, "dry_run": False})
    assert r_five.status_code == 200
    assert r_five.json()["queued_count"] == 5
    assert r_five.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    assert len(list(ws["queue_dir"].glob("job_*.txt"))) == 5
    cmd = recorded_cmds[-1]
    assert "resume_agent.tailoring.run_agent" in cmd
    assert "--skip-fit-prepass" in cmd
    assert "--fit-model" not in cmd
    assert "--tailor-model" in cmd

    # Real run with max_jobs=10 and 20 and "all"
    for cap, expected in ((10, 10), (20, 20), ("all", 22)):
        for p in ws["queue_dir"].glob("job_*.txt"):
            p.unlink()
        resp = client.post("/api/ops/run-agent", json={"max_jobs": cap})
        assert resp.status_code == 200
        assert resp.json()["queued_count"] == expected
        runner.wait(timeout_sec=5.0)
        assert len(list(ws["queue_dir"].glob("job_*.txt"))) == expected


def test_ops_run_agent_no_jobs_and_dry_run_while_busy(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    recorded: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded.append(list(argv))
        return _DummyProc([b"ok\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    # Empty queue with dry_run=False returns 0 without launching subprocess
    r_empty = client.post("/api/ops/run-agent", json={"max_jobs": 5})
    assert r_empty.status_code == 200
    assert r_empty.json()["task_id"] is None
    assert r_empty.json()["queued_count"] == 0
    assert recorded == []

    # Add one passed job and test dry_run works even while another task is running
    db.upsert_job(
        raw_text="Python dev",
        canonical_url="https://boards.greenhouse.io/c/1",
        company="Co",
        role="Dev",
        status="AI_FILTER_PASSED",
        db_path=ws["db_path"],
    )
    real_runner = TaskRunner()
    _, busy_client = _make_app_and_client(tmp_path, ws, task_runner=real_runner)
    real_runner.start(
        "blocker",
        [sys.executable, "-c", "import time; time.sleep(10)"],
    )
    try:
        r_dry = busy_client.post("/api/ops/run-agent", json={"max_jobs": 5, "dry_run": True})
        assert r_dry.status_code == 200
        assert r_dry.json()["queued_count"] == 1
        assert r_dry.json()["task_id"] is None

        # Non-dry-run is rejected with 409 while task is active
        assert busy_client.post("/api/ops/run-agent", json={"max_jobs": 5}).status_code == 409
    finally:
        real_runner.cancel(timeout_sec=5.0)


# ---------------------------------------------------------------------------
# /api/ops/discover, /api/ops/run-pipeline, /api/ops/maintenance, /api/ops/batch-apply
# ---------------------------------------------------------------------------


def test_ops_discover_modes_dry_run_and_validation(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return _DummyProc([b"discovered\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    # Empty body defaults to all + no --dry-run
    r_def = client.post("/api/ops/discover")
    assert r_def.status_code == 200
    assert r_def.json()["ok"] is True
    runner.wait(timeout_sec=5.0)
    assert "--discover-only" in recorded_cmds[-1]
    assert "--dry-run" not in recorded_cmds[-1]

    for mode, expected_flag in (
        ("all", None),
        ("ats", "--ats-only"),
        ("jobspy", "--jobspy-only"),
        ("feeds", "--feeds-only"),
        ("aggregators", "--apis-only"),
        (" ATS ", "--ats-only"),
    ):
        resp = client.post("/api/ops/discover", json={"source_mode": mode, "dry_run": True})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["task_id"]
        assert "(dry run)" in data["message"]
        runner.wait(timeout_sec=5.0)
        cmd = recorded_cmds[-1]
        assert "resume_agent.ops.daily_pipeline" in cmd
        assert "--discover-only" in cmd
        assert "--dry-run" in cmd
        if expected_flag:
            assert expected_flag in cmd
        else:
            for flag in ("--ats-only", "--jobspy-only", "--feeds-only", "--apis-only"):
                assert flag not in cmd

    for bad_mode in ("unknown", "linkedin", "invalid_mode"):
        assert client.post("/api/ops/discover", json={"source_mode": bad_mode}).status_code == 422


def test_ops_run_pipeline_empty_and_dry_run(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return _DummyProc([b"pipeline\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    r_empty = client.post("/api/ops/run-pipeline")
    assert r_empty.status_code == 200
    assert r_empty.json()["ok"] is True
    assert r_empty.json()["task_id"]
    assert "(dry run)" not in r_empty.json()["message"]
    runner.wait(timeout_sec=5.0)
    assert "resume_agent.ops.daily_pipeline" in recorded_cmds[-1]
    assert "--dry-run" not in recorded_cmds[-1]

    r_dry = client.post("/api/ops/run-pipeline", json={"dry_run": True})
    assert r_dry.status_code == 200
    assert r_dry.json()["ok"] is True
    assert r_dry.json()["task_id"]
    assert "(dry run)" in r_dry.json()["message"]
    runner.wait(timeout_sec=5.0)
    assert "--dry-run" in recorded_cmds[-1]


def test_ops_maintenance_legacy_and_async_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _setup_workspace(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return _DummyProc([b"maint\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    # Empty body executes legacy synchronous run_maintenance and preserves response fields
    from resume_agent.ops import maintenance as maint_mod

    monkeypatch.setattr(
        maint_mod,
        "run_maintenance",
        lambda **_kw: {
            "dry_run": False,
            "links": {"checked": 4, "closed": 1},
            "ghosted": {"count": 2, "job_ids": [1, 2]},
            "backup": {"backup_path": str(ws["backup_dir"] / "jobs_20261209.db")},
            "cleanup": {"deleted_screenshots": 3},
            "pruned_rejected_text": 5,
        },
    )
    r_legacy = client.post("/api/ops/maintenance")
    assert r_legacy.status_code == 200
    legacy_data = r_legacy.json()
    assert legacy_data["ok"] is True
    assert legacy_data["timestamp"]
    assert legacy_data["links_checked"] == 4
    assert legacy_data["links_closed"] == 1
    assert legacy_data["ghosted_count"] == 2
    assert legacy_data["pruned_rejected_text"] == 5
    assert legacy_data["backup_file"] == "jobs_20261209.db"
    assert legacy_data["cleanup"] == {"deleted_screenshots": 3}
    assert isinstance(legacy_data["summary"], dict)
    assert recorded_cmds == []

    # JSON body triggers task_runner for all 4 tasks + dry_run
    for task_name, flag in (
        ("all", "--all"),
        ("check_links", "--check-links"),
        ("mark_ghosted", "--mark-ghosted"),
        ("cleanup", "--cleanup"),
    ):
        for dry_run in (False, True):
            r_async = client.post(
                "/api/ops/maintenance",
                json={"task": task_name, "dry_run": dry_run},
            )
            assert r_async.status_code == 200
            body = r_async.json()
            assert body["ok"] is True
            assert body["task_id"]
            runner.wait(timeout_sec=5.0)
            cmd = recorded_cmds[-1]
            assert "resume_agent.ops.maintenance" in cmd
            assert flag in cmd
            assert ("--dry-run" in cmd) is dry_run

    # Empty JSON dict {} uses default task="all" via task_runner
    r_obj = client.post("/api/ops/maintenance", json={})
    assert r_obj.status_code == 200
    assert r_obj.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    assert "--all" in recorded_cmds[-1]

    for bad_task in ("backup", "invalid", "ghosted"):
        assert client.post("/api/ops/maintenance", json={"task": bad_task}).status_code == 422


def test_ops_batch_apply_params_dry_run_and_validation(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **_kwargs):
        recorded_cmds.append(list(argv))
        return _DummyProc([b"applied\n"], returncode=0)

    runner = TaskRunner(popen_fn=fake_popen)
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    # Default empty body -> limit=5, parallel_tabs=3, dry_run=False
    r_def = client.post("/api/ops/batch-apply")
    assert r_def.status_code == 200
    assert r_def.json()["ok"] is True
    assert r_def.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    cmd_def = recorded_cmds[-1]
    assert "resume_agent.apply.apply_jobs" in cmd_def
    assert cmd_def[cmd_def.index("--limit") + 1] == "5"
    assert cmd_def[cmd_def.index("--parallel-tabs") + 1] == "3"
    assert "--dry-run" not in cmd_def

    # Valid boundary values + dry_run=True
    r_custom = client.post(
        "/api/ops/batch-apply",
        json={"limit": 500, "parallel_tabs": 20, "dry_run": True},
    )
    assert r_custom.status_code == 200
    assert "(dry run)" in r_custom.json()["message"]
    runner.wait(timeout_sec=5.0)
    cmd_c = recorded_cmds[-1]
    assert cmd_c[cmd_c.index("--limit") + 1] == "500"
    assert cmd_c[cmd_c.index("--parallel-tabs") + 1] == "20"
    assert "--dry-run" in cmd_c

    # Out-of-range and bool rejections
    for bad_payload in (
        {"limit": 0, "parallel_tabs": 3},
        {"limit": -1, "parallel_tabs": 3},
        {"limit": 501, "parallel_tabs": 3},
        {"limit": True, "parallel_tabs": 3},
        {"limit": 5, "parallel_tabs": 0},
        {"limit": 5, "parallel_tabs": -1},
        {"limit": 5, "parallel_tabs": 21},
        {"limit": 5, "parallel_tabs": False},
    ):
        assert client.post("/api/ops/batch-apply", json=bad_payload).status_code == 422


def test_ops_tasks_current_and_cancel_lifecycle(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    app, client = _make_app_and_client(tmp_path, ws)

    idle = client.get("/api/ops/tasks/current")
    assert idle.status_code == 200
    assert idle.json()["running"] is False
    assert idle.json()["status"] == "idle"

    c_idle = client.post("/api/ops/tasks/cancel")
    assert c_idle.status_code == 200
    assert c_idle.json() == {
        "ok": True,
        "cancelled": False,
        "message": "No active task running.",
    }

    app.state.task_runner.start(
        "long-job",
        [sys.executable, "-c", "import time; print('tick', flush=True); time.sleep(30)"],
    )
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if "tick" in client.get("/api/ops/tasks/current").json()["lines"]:
            break
        time.sleep(0.05)

    cur = client.get("/api/ops/tasks/current").json()
    assert cur["running"] is True
    assert cur["status"] == "running"
    assert cur["name"] == "long-job"
    assert "tick" in cur["lines"]

    # Conflict on endpoints while running
    assert client.post("/api/ops/discover", json={"source_mode": "all"}).status_code == 409
    assert client.post("/api/ops/run-pipeline").status_code == 409
    assert client.post("/api/ops/maintenance", json={"task": "cleanup"}).status_code == 409
    assert client.post("/api/ops/batch-apply", json={"limit": 1}).status_code == 409

    c_active = client.post("/api/ops/tasks/cancel")
    assert c_active.status_code == 200
    assert c_active.json() == {
        "ok": True,
        "cancelled": True,
        "message": "Active task cancelled.",
    }
    after = client.get("/api/ops/tasks/current").json()
    assert after["running"] is False
    assert after["status"] == "cancelled"


# ---------------------------------------------------------------------------
# Backups list & restore tests
# ---------------------------------------------------------------------------


def test_ops_backups_list_filtering_and_restore_security(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    app, client = _make_app_and_client(tmp_path, ws)

    # Missing backup directory -> empty list
    assert client.get("/api/ops/backups").json() == {"backups": []}

    # Seed DB state 1 and back it up
    db.upsert_job(
        raw_text="Alpha job",
        canonical_url="https://boards.greenhouse.io/alpha/1",
        company="AlphaCo",
        role="SWE",
        db_path=ws["db_path"],
    )
    backup_v1 = ops_utils.backup_database(ws["db_path"], ws["backup_dir"], keep_count=10)
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=3)).timestamp()
    os.utime(backup_v1, (old_ts, old_ts))

    # Mutate DB to state 2 and create backup v2
    db.upsert_job(
        raw_text="Beta job",
        canonical_url="https://boards.greenhouse.io/beta/2",
        company="BetaCo",
        role="MLE",
        db_path=ws["db_path"],
    )
    backup_v2 = ops_utils.backup_database(ws["db_path"], ws["backup_dir"], keep_count=10)

    # Noise entries in backup_dir: non-.db file, directory ending in .db, corrupt .db file
    (ws["backup_dir"] / "readme.txt").write_text("ignore", encoding="utf-8")
    (ws["backup_dir"] / "folder.db").mkdir()
    corrupt = ws["backup_dir"] / "corrupt.db"
    corrupt.write_bytes(b"definitely not a valid sqlite database header")
    os.utime(corrupt, (old_ts - 120, old_ts - 120))

    # Outside .db file that traversal must never reach
    outside_db = tmp_path / "outside.db"
    shutil.copy2(backup_v1, outside_db)

    r_list = client.get("/api/ops/backups")
    assert r_list.status_code == 200
    listed = r_list.json()["backups"]
    listed_names = [item["filename"] for item in listed]
    assert "readme.txt" not in listed_names
    assert "folder.db" not in listed_names
    assert listed_names[0] == backup_v2.name
    assert listed_names.index(backup_v2.name) < listed_names.index(backup_v1.name)

    # Path traversal and invalid filename attacks
    for bad_name in (
        "../outside.db",
        "..\\outside.db",
        "../../outside.db",
        "sub/file.db",
        "sub\\file.db",
        str(outside_db),
        "/tmp/evil.db",
        "..",
        ".",
        "",
        "   ",
        "readme.txt",
        "backup.sqlite",
    ):
        r_bad = client.post("/api/ops/backups/restore", json={"filename": bad_name})
        assert r_bad.status_code in (400, 403), f"Expected 400/403 for {bad_name!r}, got {r_bad.status_code}"

    # Subdirectory named folder.db is not a file -> 404
    assert client.post("/api/ops/backups/restore", json={"filename": "folder.db"}).status_code == 404
    # Missing file -> 404
    assert client.post("/api/ops/backups/restore", json={"filename": "missing.db"}).status_code == 404
    # Corrupt SQLite file -> 422
    assert client.post("/api/ops/backups/restore", json={"filename": "corrupt.db"}).status_code == 422

    # Conflict 409 if task_runner is running
    app.state.task_runner.start("busy", [sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        assert client.post("/api/ops/backups/restore", json={"filename": backup_v1.name}).status_code == 409
    finally:
        app.state.task_runner.cancel(timeout_sec=5.0)

    # Valid restore rolls live DB back to v1 and writes a safety backup with v2 data
    r_ok = client.post("/api/ops/backups/restore", json={"filename": backup_v1.name})
    assert r_ok.status_code == 200
    res = r_ok.json()
    assert res["ok"] is True
    assert res["restored"] == backup_v1.name
    assert res["safety_backup"].endswith(".db")
    safety_file = ws["backup_dir"] / res["safety_backup"]
    assert safety_file.is_file()

    live_companies = [j["company"] for j in db.query_jobs(limit=50, db_path=ws["db_path"])["items"]]
    assert live_companies == ["AlphaCo"]

    sconn = sqlite3.connect(str(safety_file))
    try:
        saved_companies = [row[0] for row in sconn.execute("SELECT company FROM jobs ORDER BY id").fetchall()]
    finally:
        sconn.close()
    assert saved_companies == ["AlphaCo", "BetaCo"]


def test_ops_backups_restore_when_live_db_missing(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    db.upsert_job(
        raw_text="Seeded job",
        canonical_url="https://boards.greenhouse.io/seed/1",
        company="SeedCo",
        role="SWE",
        db_path=ws["db_path"],
    )
    b1 = ops_utils.backup_database(ws["db_path"], ws["backup_dir"], keep_count=5)
    ws["db_path"].unlink()

    _, client = _make_app_and_client(tmp_path, ws)
    r_ok = client.post("/api/ops/backups/restore", json={"filename": b1.name})
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True
    assert r_ok.json()["safety_backup"] == ""
    assert ws["db_path"].is_file()
    live_companies = [j["company"] for j in db.query_jobs(limit=50, db_path=ws["db_path"])["items"]]
    assert live_companies == ["SeedCo"]


# ---------------------------------------------------------------------------
# Digests, Health Check, and Scheduler tests
# ---------------------------------------------------------------------------


def test_ops_digests_filtering_and_ordering(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    _, client = _make_app_and_client(tmp_path, ws)

    assert client.get("/api/ops/digests").json() == {"digests": []}

    ws["digest_dir"].mkdir(parents=True, exist_ok=True)
    d1 = ws["digest_dir"] / "2026-12-01.md"
    d2 = ws["digest_dir"] / "2026-12-05.md"
    d1.write_text("# Old\n", encoding="utf-8")
    d2.write_text("# New\n", encoding="utf-8")
    (ws["digest_dir"] / "notes.txt").write_text("ignore", encoding="utf-8")
    (ws["digest_dir"] / "nested.md").mkdir()
    old_ts = (datetime.now(timezone.utc) - timedelta(days=3)).timestamp()
    os.utime(d1, (old_ts, old_ts))

    r = client.get("/api/ops/digests")
    assert r.status_code == 200
    assert r.json() == {
        "digests": [
            {"filename": "2026-12-05.md", "date": "2026-12-05"},
            {"filename": "2026-12-01.md", "date": "2026-12-01"},
        ]
    }


def test_ops_health_check_healthy_and_degraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _setup_workspace(tmp_path)
    _, client = _make_app_and_client(tmp_path, ws)

    # Healthy dependencies (templates still have FILL_ME -> placeholders warn)
    monkeypatch.setattr(init_workspace.build_resume, "find_pdflatex", lambda: "C:\\MiKTeX\\pdflatex.exe")
    monkeypatch.setattr(init_workspace.ops_utils, "find_agy_executable", lambda: "C:\\agy\\agy.exe")
    monkeypatch.setattr(init_workspace.importlib.util, "find_spec", lambda _name: object())

    r_ok = client.get("/api/ops/health-check")
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["ok"] is True
    checks = {c["name"]: c for c in d_ok["checks"]}
    assert checks["python"]["status"] == "ok"
    assert checks["pdflatex"]["status"] == "ok"
    assert checks["agy_cli"]["status"] == "ok"
    assert checks["patchright"]["status"] == "ok"
    assert checks["key_files"]["status"] == "ok"
    assert checks["placeholders"]["status"] == "warn"

    # Degraded dependencies + missing key file -> ok=False, error statuses
    monkeypatch.setattr(init_workspace.build_resume, "find_pdflatex", lambda: None)
    monkeypatch.setattr(init_workspace.ops_utils, "find_agy_executable", lambda: None)
    monkeypatch.setattr(init_workspace.importlib.util, "find_spec", lambda _name: None)
    (ws["user_dir"] / "jobs.txt").unlink()

    r_bad = client.get("/api/ops/health-check")
    assert r_bad.status_code == 200
    d_bad = r_bad.json()
    assert d_bad["ok"] is False
    bad_checks = {c["name"]: c for c in d_bad["checks"]}
    assert bad_checks["pdflatex"]["status"] == "error"
    assert bad_checks["agy_cli"]["status"] == "error"
    assert bad_checks["patchright"]["status"] == "error"
    assert bad_checks["key_files"]["status"] == "error"


def test_ops_scheduler_status_install_uninstall_and_errors(tmp_path: Path):
    ws = _setup_workspace(tmp_path)
    calls: list[list[str]] = []
    next_outcomes: list[Any] = []

    def fake_runner(cmd, **_kwargs):
        calls.append(list(cmd))
        outcome = next_outcomes.pop(0) if next_outcomes else (0, "OK", "")
        if isinstance(outcome, BaseException):
            raise outcome
        rc, out, err = outcome

        class _Res:
            returncode = rc
            stdout = out
            stderr = err

        return _Res()

    _, client = _make_app_and_client(tmp_path, ws, scheduler_runner=fake_runner)

    # 1. Status when task not yet installed (returncode=1) still returns ok=True, installed=False
    next_outcomes.append((1, "", "ERROR: The system cannot find the file specified."))
    r_not_installed = client.get("/api/ops/scheduler/status")
    assert r_not_installed.status_code == 200
    assert r_not_installed.json()["ok"] is True
    assert r_not_installed.json()["installed"] is False
    assert calls[-1][:2] == ["schtasks.exe", "/Query"]

    # 2. Status when installed (returncode=0)
    next_outcomes.append((0, "TaskName: ResumeAgentDaily", ""))
    r_installed = client.get("/api/ops/scheduler/status")
    assert r_installed.status_code == 200
    assert r_installed.json()["ok"] is True
    assert r_installed.json()["installed"] is True

    # 3. Install with invalid time -> 422
    for bad_time in ("25:00", "9:30", "12:60", "nope"):
        assert client.post("/api/ops/scheduler/install", json={"time": bad_time}).status_code == 422

    # 4. Install success (runs schtasks /Create + powershell Set-ScheduledTask)
    next_outcomes.extend([(0, "SUCCESS", ""), (0, "", "")])
    r_inst = client.post("/api/ops/scheduler/install", json={"time": "08:30"})
    assert r_inst.status_code == 200
    d_inst = r_inst.json()
    assert d_inst["ok"] is True
    assert d_inst["installed"] is True
    assert d_inst["run_time"] == "08:30"
    assert calls[-2][:2] == ["schtasks.exe", "/Create"]
    assert calls[-1][0] == "powershell.exe"

    # 5. Install failure (returncode=1)
    next_outcomes.append((1, "", "Access denied"))
    r_inst_fail = client.post("/api/ops/scheduler/install")
    assert r_inst_fail.status_code == 200
    assert r_inst_fail.json()["ok"] is False
    assert r_inst_fail.json()["installed"] is False

    # 6. Uninstall success -> ok=True, installed=False
    next_outcomes.append((0, "Deleted", ""))
    r_uninst = client.post("/api/ops/scheduler/uninstall")
    assert r_uninst.status_code == 200
    assert r_uninst.json()["ok"] is True
    assert r_uninst.json()["installed"] is False
    assert calls[-1][:2] == ["schtasks.exe", "/Delete"]

    # 7. OS / FileNotFoundError handled cleanly without 500
    next_outcomes.append(FileNotFoundError("schtasks.exe not found"))
    r_missing_exe = client.post("/api/ops/scheduler/install", json={"time": "08:00"})
    assert r_missing_exe.status_code == 200
    assert r_missing_exe.json()["ok"] is False
    assert r_missing_exe.json()["installed"] is False
    assert "unavailable" in r_missing_exe.json()["message"].lower()

    next_outcomes.append(FileNotFoundError("schtasks.exe not found"))
    r_status_missing = client.get("/api/ops/scheduler/status")
    assert r_status_missing.status_code == 200
    assert r_status_missing.json()["ok"] is True
    assert r_status_missing.json()["installed"] is False


def test_ops_empty_queue_messages_avoid_db_terms(tmp_path: Path):
    """Empty-queue responses for AI Filter and Tailor use plain user-facing copy."""
    ws = _setup_workspace(tmp_path)
    runner = TaskRunner(popen_fn=lambda *_a, **_kw: _DummyProc([b"ok\n"], returncode=0))
    _, client = _make_app_and_client(tmp_path, ws, task_runner=runner)

    r_ai = client.post("/api/ops/ai-filter", json={"max_jobs": 10})
    assert r_ai.status_code == 200
    ai_msg = r_ai.json()["message"]
    assert ai_msg == "No eligible jobs available for AI filtering."
    assert "PREFILTER_PASSED" not in ai_msg
    assert "LLM" not in ai_msg.upper()

    for include_unfiltered in (False, True):
        r_tailor = client.post(
            "/api/ops/run-agent",
            json={"max_jobs": 5, "include_unfiltered": include_unfiltered},
        )
        assert r_tailor.status_code == 200
        t_msg = r_tailor.json()["message"]
        assert t_msg == "No eligible jobs available for tailoring."
        assert "AI_FILTER_PASSED" not in t_msg
        assert "PREFILTER_PASSED" not in t_msg
        assert "LLM" not in t_msg.upper()
