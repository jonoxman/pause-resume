from __future__ import annotations

import copy
import re
from pathlib import Path

from fastapi.testclient import TestClient
import yaml

from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard

REPO_ROOT = Path(__file__).resolve().parents[1]
README_PATH = REPO_ROOT / "README.md"
DASHBOARD_HOME_PATH = REPO_ROOT / "docs" / "dashboard_home.md"


def _extract_markdown_section(markdown: str, heading: str, level: int) -> str:
    """Return the body of a markdown heading up to the next heading of equal or higher level."""
    prefix = "#" * level
    pattern = re.compile(
        rf"^{re.escape(prefix)}\s+{re.escape(heading)}\s*$",
        re.MULTILINE,
    )
    match = pattern.search(markdown)
    assert match is not None, f"Missing heading: {prefix} {heading}"

    rest = markdown[match.end() :]
    next_heading = re.search(rf"^#{{1,{level}}}\s+\S", rest, re.MULTILINE)
    body = rest[: next_heading.start()].strip() if next_heading else rest.strip()
    return re.sub(r"\n+---\s*$", "", body).strip()


def test_readme_quick_start_split_into_cli_and_dashboard() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    quick_start = _extract_markdown_section(readme, "Quick Start", level=2)

    cli_section = _extract_markdown_section(quick_start, "CLI", level=3)
    dashboard_section = _extract_markdown_section(quick_start, "Dashboard", level=3)

    assert "run_daily.bat" in cli_section
    assert "launch_dashboard.bat" in cli_section
    assert "launch_dashboard.bat" in dashboard_section


def test_readme_dashboard_quick_start_covers_full_ui_pipeline_without_cli_pipeline_cmds() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    quick_start = _extract_markdown_section(readme, "Quick Start", level=2)
    dashboard_section = _extract_markdown_section(quick_start, "Dashboard", level=3)

    required_ui_steps = [
        "Profile",
        "Sources",
        "Filters",
        "Find Jobs",
        "Filter",
        "Jobs",
        "Fit Assessment",
        "Batch Tailor",
        "Review Answers",
        "Batch Apply",
        "Analytics",
        "Application Outcome",
        "Maintenance",
        "Database Backups & Restore",
    ]
    for marker in required_ui_steps:
        assert marker in dashboard_section, f"Dashboard Quick Start missing UI step marker: {marker}"

    # Dashboard workflow should not require terminal pipeline commands
    forbidden_cli_pipeline_cmds = [
        "run_daily.bat",
        "discover_and_prep.bat",
        "prep_batch.bat",
        "run_agent.bat",
        "draft_answers.bat",
        "apply_batch.bat",
        "run_maintenance.bat",
    ]
    for cmd in forbidden_cli_pipeline_cmds:
        assert cmd not in dashboard_section, f"Dashboard Quick Start should not require {cmd}"


def test_dashboard_home_matches_readme_dashboard_quickstart_and_replaces_placeholder() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    quick_start = _extract_markdown_section(readme, "Quick Start", level=2)
    dashboard_section = _extract_markdown_section(quick_start, "Dashboard", level=3)

    home_text = DASHBOARD_HOME_PATH.read_text(encoding="utf-8")
    assert "Welcome to your local job search workspace" not in home_text
    assert "\u2014" not in home_text
    assert home_text.startswith("# Dashboard Quick Start\n")

    home_body = _extract_markdown_section(home_text, "Dashboard Quick Start", level=1)
    assert home_body == dashboard_section


def test_api_home_returns_updated_dashboard_home_markdown(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    apply_cfg = copy.deepcopy(config_loader.load_apply_config())
    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")

    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    csv_path = tmp_path / "batch_summary.csv"

    app = dashboard.create_app(
        db_path=db_path,
        apply_config_path=apply_cfg_path,
        tailored_dir=tailored_dir,
        csv_path=csv_path,
        project_root=REPO_ROOT,
    )
    client = TestClient(app)

    resp = client.get("/api/home")
    assert resp.status_code == 200

    expected_content = DASHBOARD_HOME_PATH.read_text(encoding="utf-8")
    payload = resp.json()
    assert payload == {"content": expected_content}
    assert "Welcome to your local job search workspace" not in payload["content"]
    assert "Batch Tailor" in payload["content"]
