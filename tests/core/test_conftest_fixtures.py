from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops.dashboard_context import DashboardContext


def test_tmp_db_fixture_initializes_isolated_sqlite(tmp_db: Path, tmp_path: Path) -> None:
    assert tmp_db.is_file()
    assert tmp_db.parent == tmp_path
    job_id, created = db.upsert_job(
        raw_text="Python Backend Engineer",
        canonical_url="https://example.com/jobs/1",
        company="Acme",
        role="Backend Engineer",
        db_path=tmp_db,
    )
    assert created is True
    assert job_id > 0


def test_tmp_workspace_fixture_creates_isolated_config_and_bank(tmp_workspace: dict[str, Any]) -> None:
    root = tmp_workspace["root"]
    assert root.is_dir()
    assert tmp_workspace["db_path"].is_file()
    assert tmp_workspace["settings_path"].is_file()
    assert tmp_workspace["profile_path"].is_file()
    assert tmp_workspace["filters_path"].is_file()
    assert tmp_workspace["sources_path"].is_file()
    assert tmp_workspace["bank_dir"].is_dir()
    assert tmp_workspace["tailored_dir"].is_dir()
    assert (tmp_workspace["user_dir"] / "jobs.txt").is_file()


def test_dashboard_client_fixture_attaches_context_and_serves_health(
    dashboard_client: TestClient, tmp_db: Path
) -> None:
    assert isinstance(dashboard_client.app.state.ctx, DashboardContext)
    assert dashboard_client.app.state.ctx.db_path == tmp_db
    resp = dashboard_client.get("/api/ops/tasks/current")
    assert resp.status_code == 200
    assert "active_tasks" in resp.json()
