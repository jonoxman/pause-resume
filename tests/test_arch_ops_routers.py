from __future__ import annotations

import importlib
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from resume_agent import PROJECT_ROOT
from resume_agent.core import db
from resume_agent.ops import dashboard, routes_ops_tasks, task_runner
from resume_agent.ops.dashboard_context import DashboardContext


def test_focused_router_modules_importable_and_context_attached(tmp_path: Path) -> None:
    module_names = [
        "resume_agent.ops.routes_jobs",
        "resume_agent.ops.routes_resume_bank",
        "resume_agent.ops.routes_config",
        "resume_agent.ops.routes_answer_pool",
        "resume_agent.ops.routes_boards",
        "resume_agent.ops.routes_ops_tasks",
        "resume_agent.ops.routes_ops_admin",
        "resume_agent.ops.dashboard_context",
        "resume_agent.ops.dashboard_schemas",
    ]
    for mod_name in module_names:
        mod = importlib.import_module(mod_name)
        assert mod is not None

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    assert hasattr(app.state, "ctx")
    assert isinstance(app.state.ctx, DashboardContext)
    assert app.state.ctx.db_path == db_path


def test_ops_tasks_current_exposes_conflicts_and_tile_mapping(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    client = TestClient(app)

    resp = client.get("/api/ops/tasks/current")
    assert resp.status_code == 200
    payload = resp.json()

    assert "running" in payload
    assert "active_tasks" in payload
    assert "log_id" in payload
    expected_conflicts = {k: sorted(v) for k, v in task_runner.TASK_CONFLICTS.items()}
    assert payload["task_conflicts"] == expected_conflicts
    assert payload["backend_to_tile_action"] == routes_ops_tasks.BACKEND_TO_TILE_ACTION


def test_answer_vault_deprecated_in_openapi_and_matches_answer_pool(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    client = TestClient(app)

    schema = app.openapi()
    paths = schema["paths"]
    assert paths["/api/answer-vault"]["get"].get("deprecated") is True
    assert paths["/api/answer-vault"]["post"].get("deprecated") is True
    assert paths["/api/answer-vault/{answer_id}"]["put"].get("deprecated") is True
    assert paths["/api/answer-vault/{answer_id}"]["delete"].get("deprecated") is True
    assert paths["/api/answer-pool"]["get"].get("deprecated") is not True

    created = client.post(
        "/api/answer-vault",
        json={
            "question_text": "Why do you want to work here?",
            "answer_text": "Strong engineering culture and product impact.",
            "tag": "Human",
        },
    )
    assert created.status_code == 200
    created_item = created.json()
    answer_id = created_item["id"]

    vault_list = client.get("/api/answer-vault")
    pool_list = client.get("/api/answer-pool")
    assert vault_list.status_code == 200
    assert pool_list.status_code == 200
    assert vault_list.json() == pool_list.json()

    updated = client.put(
        f"/api/answer-vault/{answer_id}",
        json={"answer_text": "Updated culture and impact answer."},
    )
    assert updated.status_code == 200
    assert updated.json()["answer_text"] == "Updated culture and impact answer."

    deleted = client.delete(f"/api/answer-vault/{answer_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": answer_id}
    assert client.get("/api/answer-pool").json()["total"] == 0


def test_routes_ops_modules_have_no_direct_sqlite3_connect() -> None:
    ops_dir = PROJECT_ROOT / "resume_agent" / "ops"
    route_files = sorted(ops_dir.glob("routes_ops*.py"))
    assert route_files
    offenders: list[str] = []
    for path in route_files:
        text = path.read_text(encoding="utf-8")
        if "sqlite3.connect(" in text:
            offenders.append(path.name)
    assert offenders == [], f"Direct sqlite3.connect( found in: {offenders}"


def test_dashboard_cli_check_succeeds() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "resume_agent.ops.dashboard", "--check"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "Dashboard check OK" in proc.stdout
