from __future__ import annotations

import copy
import re
from pathlib import Path

from fastapi.testclient import TestClient
import yaml

from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard

REPO_ROOT = Path(__file__).resolve().parents[2]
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

    assert "run_pipeline.bat" in cli_section
    assert "00_launch_dashboard.bat" in cli_section
    assert "00_launch_dashboard.bat" in dashboard_section


def _extract_numbered_steps(markdown: str) -> list[str]:
    """Return numbered step lines without their leading 'N. ' prefix."""
    steps: list[str] = []
    for line in markdown.splitlines():
        match = re.match(r"^\d+\.\s+(.+)$", line)
        if match:
            steps.append(match.group(1).strip())
    return steps


def test_readme_dashboard_quick_start_covers_full_ui_pipeline_without_cli_pipeline_cmds() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    quick_start = _extract_markdown_section(readme, "Quick Start", level=2)
    dashboard_section = _extract_markdown_section(quick_start, "Dashboard", level=3)

    required_ui_steps = [
        "00_launch_dashboard.bat",
        "slim 2-row header",
        "action buttons bar",
        "Settings",
        "Profile",
        "Form Responses",
        "Application Profile",
        "Answer Pool",
        "Sources",
        "Filters",
        "Find Jobs",
        "Run Whole Pipeline",
        "Keyword Filter",
        "AI Filter",
        "Jobs",
        "Tailor",
        "Apply",
        "Batch Apply",
        "Analytics",
        "Operations",
        "Maintenance",
    ]
    for marker in required_ui_steps:
        assert marker in dashboard_section, f"Dashboard Quick Start missing UI step marker: {marker}"

    assert "quick actions" not in quick_start.lower()
    assert "llm" not in quick_start.lower()
    assert "Review Answers" not in dashboard_section
    assert "\u2014" not in dashboard_section

    steps = _extract_numbered_steps(dashboard_section)
    assert len(steps) == 9
    # Each numbered step should be a single line (no indented sub-bullets or continuation lines)
    for line in dashboard_section.splitlines():
        assert not re.match(r"^\s+[-*0-9]", line), f"Unexpected multi-line/sub-bullet in Dashboard Quick Start: {line}"

    # Dashboard workflow should not require terminal pipeline commands
    forbidden_cli_pipeline_cmds = [
        "run_pipeline.bat",
        "01_find_jobs.bat",
        "02_pre_filter.bat",
        "03_ai_filter.bat",
        "04_tailor.bat",
        "05_apply.bat",
        "06_maintenance.bat",
    ]
    for cmd in forbidden_cli_pipeline_cmds:
        assert cmd not in dashboard_section, f"Dashboard Quick Start should not require {cmd}"


def test_dashboard_home_omits_launch_cmd_and_matches_readme_post_launch_steps() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    quick_start = _extract_markdown_section(readme, "Quick Start", level=2)
    dashboard_section = _extract_markdown_section(quick_start, "Dashboard", level=3)

    home_text = DASHBOARD_HOME_PATH.read_text(encoding="utf-8")
    assert "Welcome to your local job search workspace" not in home_text
    assert "\u2014" not in home_text
    assert "00_launch_dashboard.bat" not in home_text
    assert "Review Answers" not in home_text
    assert "quick actions" not in home_text.lower()
    assert "llm" not in home_text.lower()
    for marker in (
        "slim 2-row header",
        "action buttons bar",
        "Settings",
        "Profile",
        "Form Responses",
        "Application Profile",
        "Answer Pool",
        "Sources",
        "Filters",
        "Jobs",
        "Analytics",
        "Operations",
    ):
        assert marker in home_text, f"docs/dashboard_home.md missing UI marker: {marker}"
    assert home_text.startswith("# Dashboard Quick Start\n")

    home_body = _extract_markdown_section(home_text, "Dashboard Quick Start", level=1)
    home_steps = _extract_numbered_steps(home_body)
    readme_steps = _extract_numbered_steps(dashboard_section)

    assert len(readme_steps) == 9
    assert "00_launch_dashboard.bat" in readme_steps[0]
    assert home_steps == readme_steps[1:]

    # Concise single-line numbered steps with no branching multi-option phrasing
    for line in home_body.splitlines():
        assert not re.match(r"^\s+[-*0-9]", line), f"Unexpected multi-line/sub-bullet in dashboard_home.md: {line}"
    lowered = home_body.lower()
    for branching_phrase in ("or optionally", "alternatively", "either "):
        assert branching_phrase not in lowered, f"Branching phrasing {branching_phrase!r} found in dashboard_home.md"


def test_readme_detailed_docs_reference_dashboard_ui_and_no_stale_review_answers() -> None:
    readme = README_PATH.read_text(encoding="utf-8")
    assert "Review Answers" not in readme
    assert "\u2014" not in readme

    user_manual = _extract_markdown_section(readme, "User Manual", level=2)
    required_ui_elements = [
        "Quick Actions",
        "2-click",
        "Live Task Monitor",
        "Session Action Logs",
        "Jobs pagination",
        "Pay",
        "Refilter",
        "Publications",
        "Pinned Sections",
        "Restore Defaults",
        "Operations",
        "Sources",
        "Form Responses",
        "Analytics",
        "Settings",
    ]
    for marker in required_ui_elements:
        assert marker in user_manual, f"README User Manual missing dashboard UI reference: {marker}"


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
    assert "Tailor" in payload["content"]
