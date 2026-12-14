from __future__ import annotations

import copy
import re
from pathlib import Path

from fastapi.testclient import TestClient
import yaml

from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCH_PATH = REPO_ROOT / "docs" / "ARCHITECTURE.md"
README_PATH = REPO_ROOT / "README.md"
PIPELINE_REVIEW_PATH = REPO_ROOT / "PIPELINE_REVIEW.md"
DASHBOARD_HOME_PATH = REPO_ROOT / "docs" / "dashboard_home.md"

NUMBERED_SCRIPT_STEMS = (
    "00_launch_dashboard",
    "01_find_jobs",
    "02_pre_filter",
    "03_ai_filter",
    "04_tailor",
    "05_apply",
    "06_maintenance",
)

QUICK_ACTION_TILES = (
    "Initialize",
    "Find Jobs",
    "Pre-Filter",
    "Filter",
    "Tailor",
    "Apply",
    "Maintenance",
    "Run Whole Pipeline",
)

SETTINGS_SECTIONS = ("Pipeline", "AI Settings", "System")


def test_architecture_md_constraints_and_sync() -> None:
    text = ARCH_PATH.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) < 120, f"docs/ARCHITECTURE.md has {len(lines)} lines (must be < 120)"
    assert "\u2014" not in text, "docs/ARCHITECTURE.md must not contain em-dashes"

    for stem in NUMBERED_SCRIPT_STEMS:
        assert stem in text, f"docs/ARCHITECTURE.md missing numbered script reference: {stem}"

    for marker in ("scripts/setup_scheduler.bat", "ingested_cache.py", "#action-notice-bar"):
        assert marker in text, f"docs/ARCHITECTURE.md missing required marker: {marker}"


def test_readme_and_pipeline_review_synced_to_ui_and_scripts() -> None:
    for doc_path in (README_PATH, PIPELINE_REVIEW_PATH):
        text = doc_path.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"{doc_path.name} must not contain em-dashes"

        for stem in NUMBERED_SCRIPT_STEMS:
            assert f"{stem}.bat" in text, f"{doc_path.name} missing {stem}.bat"
        assert "scripts/setup_scheduler.bat" in text, f"{doc_path.name} missing scripts/setup_scheduler.bat"

        for tile in QUICK_ACTION_TILES:
            assert tile in text, f"{doc_path.name} missing Quick Actions tile: {tile}"

        for section in SETTINGS_SECTIONS:
            assert section in text, f"{doc_path.name} missing Settings section: {section}"


def test_dashboard_home_concise_and_served_by_api_home(tmp_path: Path) -> None:
    home_text = DASHBOARD_HOME_PATH.read_text(encoding="utf-8")
    assert "\u2014" not in home_text, "docs/dashboard_home.md must not contain em-dashes"
    assert "00_launch_dashboard.bat" not in home_text

    numbered_lines = [ln for ln in home_text.splitlines() if re.match(r"^\d+\.\s+\S", ln)]
    assert len(numbered_lines) >= 6
    for line in home_text.splitlines():
        assert not re.match(r"^\s+[-*0-9]", line), f"Multi-line/sub-bullet found in dashboard_home.md: {line}"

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
    assert resp.json() == {"content": home_text}
