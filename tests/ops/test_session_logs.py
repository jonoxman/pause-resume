from __future__ import annotations

from pathlib import Path
import sys

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard
from resume_agent.ops.session_logs import SessionLogStore, describe_mutating_action
from resume_agent.ops.task_runner import TaskRunner


def test_session_log_store_lifecycle_and_cap() -> None:
    store = SessionLogStore(max_entries=3, max_lines_per_entry=5)
    id1 = store.create_entry("act1", "Action 1", method="POST", path="/api/a")
    assert store.append_line(id1, "line 1") is True
    assert store.finish_entry(id1, "completed", exit_code=0, summary_lines=["done 1"]) is True

    id2 = store.create_entry("act2", "Action 2", method="PUT", path="/api/b")
    store.finish_entry(id2, "failed", exit_code=1)

    id3 = store.create_entry("act3", "Action 3", method="POST", path="/api/c")
    id4 = store.create_entry("act4", "Action 4", method="DELETE", path="/api/d")

    entries = store.list_entries()
    assert [e["id"] for e in entries] == [id4, id3, id2]
    assert store.get_entry(id1) is None

    e2 = store.get_entry(id2)
    assert e2 is not None
    assert e2["status"] == "failed"
    assert e2["exit_code"] == 1
    assert e2["finished_at"] is not None
    assert store.get_entry("nonexistent") is None


def test_describe_mutating_action_labels() -> None:
    assert describe_mutating_action("POST", "/api/jobs/refilter")[1] == "Refilter Jobs"
    assert describe_mutating_action("PUT", "/api/profile")[1] == "Save Profile"
    assert describe_mutating_action("POST", "/api/ops/backup")[1] == "Create Backup"
    assert (
        describe_mutating_action("POST", "/api/jobs/42/fit/llm")[1]
        == "Recalculate AI Fit #42"
    )
    assert (
        describe_mutating_action("POST", "/api/jobs/bulk-action", {"action": "mark_submitted"})[1]
        == "Bulk Action (mark_submitted)"
    )


def test_task_runner_streams_into_session_logs(tmp_path: Path) -> None:
    store = SessionLogStore()
    runner = TaskRunner(session_logs=store)

    task_id = runner.start(
        "echo-test",
        [sys.executable, "-c", "print('hello log'); print('second line')"],
        cwd=tmp_path,
        label="Echo Test",
        method="POST",
        path="/api/ops/echo",
    )
    status = runner.wait(timeout_sec=5.0)
    assert status["task_id"] == task_id
    log_id = status["log_id"]
    assert log_id

    entry = store.get_entry(log_id)
    assert entry is not None
    assert entry["label"] == "Echo Test"
    assert entry["status"] == "completed"
    assert entry["exit_code"] == 0
    assert "hello log" in entry["lines"]
    assert "second line" in entry["lines"]


def test_dashboard_middleware_and_history_endpoints(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    user_dir = tmp_path / "user_data"
    user_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    app = dashboard.create_app(
        db_path=db_path,
        backup_dir=backup_dir,
        project_root=Path(__file__).resolve().parents[2],
    )
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    # Read-only GET should not be logged
    resp = client.get("/api/ops/tasks/history")
    assert resp.status_code == 200
    assert resp.json() == {"logs": []}

    # Excluded POST endpoints should not be logged
    cancel_resp = client.post("/api/ops/tasks/cancel")
    assert cancel_resp.status_code == 200
    assert client.get("/api/ops/tasks/history").json()["logs"] == []

    # Synchronous mutating action should be logged
    backup_resp = client.post("/api/ops/backup")
    assert backup_resp.status_code == 200

    # Another synchronous mutating action (Answer Pool)
    pool_resp = client.post(
        "/api/answer-pool",
        json={"question_text": "Work auth?", "answer_text": "Yes", "tag": "Human"},
    )
    assert pool_resp.status_code == 200

    history = client.get("/api/ops/tasks/history").json()["logs"]
    assert len(history) == 2
    assert history[0]["label"] == "Add Answer Pool Entry"
    assert history[0]["status"] == "completed"
    assert history[1]["label"] == "Create Backup"
    assert history[1]["status"] == "completed"

    detail_resp = client.get(f"/api/ops/tasks/history/{history[0]['id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert any("POST /api/answer-pool" in line for line in detail["lines"])
    assert any("HTTP 200" in line for line in detail["lines"])

    missing_resp = client.get("/api/ops/tasks/history/doesnotexist")
    assert missing_resp.status_code == 404


def test_operations_ui_session_log_monitor_assets() -> None:
    static_dir = (
        Path(__file__).resolve().parents[2]
        / "resume_agent"
        / "ops"
        / "dashboard_static"
    )
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "operations_tab.js").read_text(encoding="utf-8")
    css = (static_dir / "operations.css").read_text(encoding="utf-8")
    shared_css = (static_dir / "styles.css").read_text(encoding="utf-8")

    assert 'id="ops-log-history-list"' in html
    assert 'id="ops-task-logs"' in html
    assert "/api/ops/tasks/history" in js
    assert "ops-log-history-list" in js
    assert "withButtonSpinner" in js
    assert ".ops-task-split" in css
    assert ".ops-log-sidebar" in css
    assert ".btn-spinner" in shared_css
    for content in (html, js, css, shared_css):
        assert "cdn." not in content.lower()
