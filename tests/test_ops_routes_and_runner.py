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
from resume_agent.core import config_loader, db, ops_utils
from resume_agent.ops import dashboard, init_workspace
from resume_agent.ops.task_runner import (
    TaskAlreadyRunningError,
    TaskRunner,
    release_stale_lock_if_safe,
)


def _setup_isolated_workspace(tmp_path: Path) -> dict[str, Any]:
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

    # Configure filters with a preferred company and permissive keywords for tests
    filters_data = yaml.safe_load((cfg_dir / "filters.yaml").read_text(encoding="utf-8"))
    active = filters_data["active_profile"]
    filters_data["profiles"][active]["preferred_companies"] = ["PreferredCo"]
    (cfg_dir / "filters.yaml").write_text(
        yaml.safe_dump(filters_data, sort_keys=False),
        encoding="utf-8",
    )

    # Configure lockfile inside tmp_path so tests never touch repo data/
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
    }


class _FakeProc:
    def __init__(self, lines: list[bytes], returncode: int = 0, pid: int = 999999) -> None:
        self.stdout = io.BytesIO(b"".join(lines))
        self._returncode = returncode
        self.pid = pid
        self.terminated = False

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def poll(self) -> int:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True


def test_task_runner_lifecycle_utf8_rolling_buffer_and_conflict():
    runner = TaskRunner(max_lines=3)
    assert runner.get_status() == {
        "running": False,
        "task_id": None,
        "name": None,
        "status": "idle",
        "started_at": None,
        "exit_code": None,
        "lines": [],
        "active_tasks": {},
    }

    script = (
        "import sys; "
        "sys.stdout.buffer.write(b'line1\\n\\xff\\xfe_bad_utf8\\nline3\\nline4\\n'); "
        "sys.stdout.flush(); "
        "print('line5', file=sys.stderr)"
    )
    tid = runner.start("echo-test", [sys.executable, "-c", script])
    status = runner.wait(timeout_sec=10.0)
    assert status["task_id"] == tid
    assert status["name"] == "echo-test"
    assert status["running"] is False
    assert status["status"] == "completed"
    assert status["exit_code"] == 0
    assert status["started_at"] is not None
    # max_lines=3 keeps only the last 3 lines and replaces invalid UTF-8 bytes cleanly
    assert len(status["lines"]) == 3
    assert status["lines"] == ["line3", "line4", "line5"]

    # Verify invalid UTF-8 replacement works when captured directly
    runner_full = TaskRunner(max_lines=20)
    runner_full.start("utf8-test", [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok\\xffend\\n')"])
    res_full = runner_full.wait(timeout_sec=10.0)
    assert res_full["lines"] == ["ok\ufffdend"]

    # Failing exit code sets status='failed'
    runner_fail = TaskRunner()
    runner_fail.start("fail-test", [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"])
    res_fail = runner_fail.wait(timeout_sec=10.0)
    assert res_fail["status"] == "failed"
    assert res_fail["exit_code"] == 3
    assert res_fail["lines"] == ["boom"]


def test_task_runner_cancel_terminates_tree_and_releases_stale_lock(tmp_path: Path):
    lock_path = tmp_path / "pipeline.lock"
    runner = TaskRunner(default_lock_path=lock_path)

    # Sleep subprocess that writes its own lockfile using its PID
    child_code = (
        "import json, os, pathlib, time; "
        f"p = pathlib.Path({str(lock_path)!r}); "
        "p.write_text(json.dumps({'pid': os.getpid(), 'started_at': 'now'}), encoding='utf-8'); "
        "print('started', flush=True); "
        "time.sleep(30)"
    )
    runner.start("sleeper", [sys.executable, "-c", child_code], lock_path=lock_path)

    # Wait until child outputs 'started' and lockfile exists
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        st = runner.get_status()
        if "started" in st["lines"] and lock_path.exists():
            break
        time.sleep(0.05)

    assert runner.is_running() is True
    assert lock_path.exists()

    with pytest.raises(TaskAlreadyRunningError):
        runner.start("duplicate", [sys.executable, "-c", "print('nope')"])

    cancelled = runner.cancel(timeout_sec=5.0)
    assert cancelled is True
    st_after = runner.get_status()
    assert st_after["running"] is False
    assert st_after["status"] == "cancelled"
    assert not lock_path.exists()

    # Cancelling when idle returns False
    assert runner.cancel() is False

    # Live unrelated PID lock must NOT be removed by release_stale_lock_if_safe
    live_lock = tmp_path / "live.lock"
    live_lock.write_text(json.dumps({"pid": os.getpid(), "started_at": "now"}), encoding="utf-8")
    assert release_stale_lock_if_safe(live_lock, expected_pid=999999) is False
    assert live_lock.exists()


def test_ops_run_agent_discover_pipeline_maintenance_batch_apply_and_tasks(tmp_path: Path):
    ws = _setup_isolated_workspace(tmp_path)

    # Seed 3 AI_FILTER_PASSED jobs (one from PreferredCo)
    j1, _ = db.upsert_job(
        raw_text="Python Backend Engineer at RegularCo",
        canonical_url="https://boards.greenhouse.io/reg/1",
        company="RegularCo",
        role="Backend Engineer",
        ats_type="greenhouse",
        status="AI_FILTER_PASSED",
        posted_at="2026-12-01T10:00:00+00:00",
        db_path=ws["db_path"],
    )
    j2, _ = db.upsert_job(
        raw_text="Python Systems Engineer at PreferredCo",
        canonical_url="https://boards.greenhouse.io/pref/2",
        company="PreferredCo",
        role="Systems Engineer",
        ats_type="greenhouse",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-20T10:00:00+00:00",
        db_path=ws["db_path"],
    )
    j3, _ = db.upsert_job(
        raw_text="Junior Analyst at OtherCo",
        canonical_url="https://boards.greenhouse.io/other/3",
        company="OtherCo",
        role="Analyst",
        ats_type="greenhouse",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-10T10:00:00+00:00",
        db_path=ws["db_path"],
    )

    recorded_cmds: list[list[str]] = []

    def fake_popen(argv, **kwargs):
        recorded_cmds.append(list(argv))
        return _FakeProc([b"step 1\n", b"step 2\n"], returncode=0)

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

    # 1. Idle task status
    r_idle = client.get("/api/ops/tasks/current")
    assert r_idle.status_code == 200
    assert r_idle.json()["status"] == "idle"
    assert r_idle.json()["running"] is False

    # 2. run-agent dry_run=True does not write queue/ or spawn subprocess
    r_agent_dry = client.post("/api/ops/run-agent", json={"max_jobs": 2, "dry_run": True})
    assert r_agent_dry.status_code == 200
    d_dry = r_agent_dry.json()
    assert d_dry["ok"] is True
    assert d_dry["task_id"] is None
    assert d_dry["queued_count"] == 2
    assert d_dry["dry_run"] is True
    assert not ws["queue_dir"].exists()
    assert len(recorded_cmds) == 0

    # Validation errors on max_jobs
    assert client.post("/api/ops/run-agent", json={"max_jobs": 0}).status_code == 422
    assert client.post("/api/ops/run-agent", json={"max_jobs": "invalid"}).status_code == 422
    assert client.post("/api/ops/run-agent", json={"max_jobs": True}).status_code == 422

    # 3. run-agent max_jobs=1 stages top job (PreferredCo) and spawns run_agent
    r_agent = client.post("/api/ops/run-agent", json={"max_jobs": 1, "dry_run": False})
    assert r_agent.status_code == 200
    d_agent = r_agent.json()
    assert d_agent["ok"] is True
    assert d_agent["queued_count"] == 1
    assert d_agent["dry_run"] is False
    assert d_agent["task_id"]
    runner.wait(timeout_sec=5.0)
    staged_files = sorted(p.name for p in ws["queue_dir"].glob("job_*.txt"))
    assert staged_files == [f"job_{j2}.txt"]
    assert "resume_agent.tailoring.run_agent" in recorded_cmds[-1]

    # 4. run-agent max_jobs="all" stages all 3
    r_agent_all = client.post("/api/ops/run-agent", json={"max_jobs": "all", "dry_run": False})
    assert r_agent_all.status_code == 200
    assert r_agent_all.json()["queued_count"] == 3
    runner.wait(timeout_sec=5.0)
    assert {p.name for p in ws["queue_dir"].glob("job_*.txt")} == {
        f"job_{j1}.txt",
        f"job_{j2}.txt",
        f"job_{j3}.txt",
    }

    # 5. discover modes
    for mode, expected_flag in (
        ("all", None),
        ("ats", "--ats-only"),
        ("jobspy", "--jobspy-only"),
        ("feeds", "--feeds-only"),
        ("aggregators", "--apis-only"),
    ):
        r_disc = client.post("/api/ops/discover", json={"source_mode": mode, "dry_run": True})
        assert r_disc.status_code == 200
        assert r_disc.json()["ok"] is True
        assert r_disc.json()["task_id"]
        runner.wait(timeout_sec=5.0)
        cmd = recorded_cmds[-1]
        assert "resume_agent.ops.daily_pipeline" in cmd
        assert "--discover-only" in cmd
        assert "--dry-run" in cmd
        if expected_flag:
            assert expected_flag in cmd

    assert client.post("/api/ops/discover", json={"source_mode": "bad"}).status_code == 422

    # 6. run-pipeline works with empty body and with JSON body
    r_pipe_empty = client.post("/api/ops/run-pipeline")
    assert r_pipe_empty.status_code == 200
    assert r_pipe_empty.json()["ok"] is True
    assert r_pipe_empty.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    assert "resume_agent.ops.daily_pipeline" in recorded_cmds[-1]
    assert "--dry-run" not in recorded_cmds[-1]

    r_pipe_dry = client.post("/api/ops/run-pipeline", json={"dry_run": True})
    assert r_pipe_dry.status_code == 200
    runner.wait(timeout_sec=5.0)
    assert "--dry-run" in recorded_cmds[-1]

    # 7. maintenance JSON body launches maintenance.py via task_runner
    for task_name, expected_flag in (
        ("all", "--all"),
        ("check_links", "--check-links"),
        ("mark_ghosted", "--mark-ghosted"),
        ("cleanup", "--cleanup"),
    ):
        r_m = client.post("/api/ops/maintenance", json={"task": task_name, "dry_run": True})
        assert r_m.status_code == 200
        assert r_m.json()["ok"] is True
        assert r_m.json()["task_id"]
        runner.wait(timeout_sec=5.0)
        cmd = recorded_cmds[-1]
        assert "resume_agent.ops.maintenance" in cmd
        assert expected_flag in cmd
        assert "--dry-run" in cmd

    assert client.post("/api/ops/maintenance", json={"task": "nope"}).status_code == 422

    # 8. batch-apply launches apply_jobs with limit and parallel_tabs
    r_apply = client.post("/api/ops/batch-apply", json={"limit": 7, "parallel_tabs": 2, "dry_run": True})
    assert r_apply.status_code == 200
    assert r_apply.json()["ok"] is True
    assert r_apply.json()["task_id"]
    runner.wait(timeout_sec=5.0)
    apply_cmd = recorded_cmds[-1]
    assert "resume_agent.apply.apply_jobs" in apply_cmd
    assert "--limit" in apply_cmd and apply_cmd[apply_cmd.index("--limit") + 1] == "7"
    assert "--parallel-tabs" in apply_cmd and apply_cmd[apply_cmd.index("--parallel-tabs") + 1] == "2"
    assert "--dry-run" in apply_cmd

    # Task status reflects completed task output
    r_cur = client.get("/api/ops/tasks/current")
    assert r_cur.status_code == 200
    assert r_cur.json()["status"] == "completed"
    assert r_cur.json()["lines"] == ["step 1", "step 2"]

    # Cancel when idle returns ok=True, cancelled=False
    r_cancel = client.post("/api/ops/tasks/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["ok"] is True
    assert r_cancel.json()["cancelled"] is False

    # Empty-body /api/ops/maintenance preserves synchronous legacy response + ok=True
    from resume_agent.ops import maintenance as maint_mod

    orig_run_maint = maint_mod.run_maintenance
    try:
        maint_mod.run_maintenance = lambda **_kw: {
            "dry_run": False,
            "links": {"checked": 1, "closed": 0},
            "ghosted": {"count": 0, "job_ids": []},
            "backup": {"backup_path": ""},
            "cleanup": {},
            "pruned_rejected_text": 0,
        }
        r_maint_legacy = client.post("/api/ops/maintenance")
        assert r_maint_legacy.status_code == 200
        assert r_maint_legacy.json()["ok"] is True
        assert r_maint_legacy.json()["links_checked"] == 1
    finally:
        maint_mod.run_maintenance = orig_run_maint


def test_ops_tasks_conflict_and_cancel_endpoint(tmp_path: Path):
    ws = _setup_isolated_workspace(tmp_path)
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
    )
    client = TestClient(app)

    # Start a real short-lived sleeping process via task_runner directly, then test 409 + cancel
    app.state.task_runner.start(
        "long-task",
        [sys.executable, "-c", "import time; print('working', flush=True); time.sleep(30)"],
    )
    assert client.post("/api/ops/run-pipeline", json={"dry_run": True}).status_code == 409
    assert client.post("/api/ops/discover", json={"source_mode": "ats"}).status_code == 409

    r_cancel = client.post("/api/ops/tasks/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["ok"] is True
    assert r_cancel.json()["cancelled"] is True
    assert client.get("/api/ops/tasks/current").json()["status"] == "cancelled"


def test_ops_backups_list_and_safe_restore(tmp_path: Path):
    ws = _setup_isolated_workspace(tmp_path)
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
    )
    client = TestClient(app)

    # Empty initially
    assert client.get("/api/ops/backups").json() == {"backups": []}

    # Seed job #1 and create backup A
    db.upsert_job(
        raw_text="Original job",
        canonical_url="https://boards.greenhouse.io/orig/1",
        company="OrigCo",
        role="SWE",
        db_path=ws["db_path"],
    )
    b1 = ops_utils.backup_database(ws["db_path"], ws["backup_dir"], keep_count=10)
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()
    os.utime(b1, (old_ts, old_ts))

    # Add a second job, then create backup B + a non-.db noise file
    db.upsert_job(
        raw_text="Second job",
        canonical_url="https://boards.greenhouse.io/second/2",
        company="SecondCo",
        role="MLE",
        db_path=ws["db_path"],
    )
    b2 = ops_utils.backup_database(ws["db_path"], ws["backup_dir"], keep_count=10)
    (ws["backup_dir"] / "notes.txt").write_text("ignore me", encoding="utf-8")
    corrupt_path = ws["backup_dir"] / "corrupt.db"
    corrupt_path.write_text("not sqlite", encoding="utf-8")
    os.utime(corrupt_path, (old_ts - 60, old_ts - 60))

    r_list = client.get("/api/ops/backups")
    assert r_list.status_code == 200
    items = r_list.json()["backups"]
    names = [item["filename"] for item in items]
    assert "notes.txt" not in names
    assert names[0] == b2.name
    assert names.index(b2.name) < names.index(b1.name)
    assert all(isinstance(i["size_bytes"], int) and i["modified_at"] for i in items)

    # Path traversal & invalid filename guards
    for bad_name in ("../jobs.db", "..\\jobs.db", "sub/a.db", "notes.txt", "", ".."):
        r_bad = client.post("/api/ops/backups/restore", json={"filename": bad_name})
        assert r_bad.status_code in (400, 403)

    assert client.post("/api/ops/backups/restore", json={"filename": "missing.db"}).status_code == 404
    assert client.post("/api/ops/backups/restore", json={"filename": "corrupt.db"}).status_code == 422

    # Restore older backup b1 -> creates safety backup first, and removes SecondCo from live DB
    r_restore = client.post("/api/ops/backups/restore", json={"filename": b1.name})
    assert r_restore.status_code == 200
    res_data = r_restore.json()
    assert res_data["ok"] is True
    assert res_data["restored"] == b1.name
    assert res_data["safety_backup"].endswith(".db")
    assert (ws["backup_dir"] / res_data["safety_backup"]).is_file()

    # Live DB now reflects b1 (only OrigCo)
    live_jobs = db.query_jobs(limit=50, db_path=ws["db_path"])["items"]
    assert [j["company"] for j in live_jobs] == ["OrigCo"]

    # Safety backup preserved SecondCo
    safety_conn = sqlite3.connect(str(ws["backup_dir"] / res_data["safety_backup"]))
    try:
        companies = [r[0] for r in safety_conn.execute("SELECT company FROM jobs ORDER BY id").fetchall()]
    finally:
        safety_conn.close()
    assert companies == ["OrigCo", "SecondCo"]


def test_ops_digests_health_check_and_scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _setup_isolated_workspace(tmp_path)
    ws["digest_dir"].mkdir(parents=True, exist_ok=True)
    d1 = ws["digest_dir"] / "2026-12-01.md"
    d2 = ws["digest_dir"] / "2026-12-03.md"
    d1.write_text("# Digest 1\n", encoding="utf-8")
    d2.write_text("# Digest 2\n", encoding="utf-8")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=2)).timestamp()
    os.utime(d1, (old_ts, old_ts))

    sched_calls: list[list[str]] = []

    def fake_scheduler_runner(cmd, **kwargs):
        sched_calls.append(list(cmd))

        class _Proc:
            returncode = 0
            stdout = "OK"
            stderr = ""

        return _Proc()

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
        scheduler_runner=fake_scheduler_runner,
    )
    client = TestClient(app)

    # 1. Digests list newest first & integrates with /api/ops/digest/{filename}
    r_dig = client.get("/api/ops/digests")
    assert r_dig.status_code == 200
    assert r_dig.json() == {
        "digests": [
            {"filename": "2026-12-03.md", "date": "2026-12-03"},
            {"filename": "2026-12-01.md", "date": "2026-12-01"},
        ]
    }
    r_named = client.get("/api/ops/digest/2026-12-01.md")
    assert r_named.status_code == 200
    assert r_named.json()["text"] == "# Digest 1\n"

    # 2. Health check (read-only on isolated user_dir)
    monkeypatch.setattr(init_workspace.build_resume, "find_pdflatex", lambda: "C:\\MiKTeX\\pdflatex.exe")
    monkeypatch.setattr(init_workspace.ops_utils, "find_agy_executable", lambda: "C:\\agy\\agy.exe")
    monkeypatch.setattr(init_workspace.importlib.util, "find_spec", lambda name: object())

    profile_before = ws["profile_path"].read_text(encoding="utf-8")
    r_hc = client.get("/api/ops/health-check")
    assert r_hc.status_code == 200
    hc = r_hc.json()
    assert hc["ok"] is True
    by_name = {c["name"]: c for c in hc["checks"]}
    assert by_name["python"]["status"] == "ok"
    assert by_name["pdflatex"]["status"] == "ok"
    assert by_name["agy_cli"]["status"] == "ok"
    assert by_name["patchright"]["status"] == "ok"
    assert by_name["key_files"]["status"] == "ok"
    # Template profile/filters have FILL_ME placeholders -> warn
    assert by_name["placeholders"]["status"] == "warn"
    assert ws["profile_path"].read_text(encoding="utf-8") == profile_before

    # 3. Scheduler endpoints
    r_st = client.get("/api/ops/scheduler/status")
    assert r_st.status_code == 200
    assert r_st.json()["ok"] is True
    assert r_st.json()["installed"] is True
    assert sched_calls[-1][:2] == ["schtasks.exe", "/Query"]

    r_bad_time = client.post("/api/ops/scheduler/install", json={"time": "25:99"})
    assert r_bad_time.status_code == 422

    r_inst = client.post("/api/ops/scheduler/install", json={"time": "07:15"})
    assert r_inst.status_code == 200
    assert r_inst.json()["ok"] is True
    assert r_inst.json()["installed"] is True
    assert any(cmd[:2] == ["schtasks.exe", "/Create"] for cmd in sched_calls)

    r_uninst = client.post("/api/ops/scheduler/uninstall")
    assert r_uninst.status_code == 200
    assert r_uninst.json()["ok"] is True
    assert r_uninst.json()["installed"] is False
    assert sched_calls[-1][:2] == ["schtasks.exe", "/Delete"]
