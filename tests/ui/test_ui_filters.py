from __future__ import annotations

import copy
from pathlib import Path

from fastapi.testclient import TestClient
import yaml

from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard


def _setup_dashboard_client(tmp_path: Path, monkeypatch) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    filters_path = tmp_path / "filters.yaml"
    filters_data = {
        "active_profile": "default",
        "profiles": {
            "default": {
                "target_role_summary": "Backend Software Engineer",
                "title_include": ["Software Engineer"],
                "title_exclude": ["Intern"],
                "keywords_any": [],
                "min_keyword_matches": 1,
                "keywords_exclude": ["PHP"],
                "allowed_locations": ["Remote"],
                "disallowed_locations": [],
                "preferred_companies": ["Acme"],
                "blocked_companies": ["BadCo"],
                "max_years_experience": 5,
                "enforce_degree_match": False,
                "min_resume_match_score": 0.5,
                "min_llm_fit_score": 6,
                "custom_llm_notes": "Focus on distributed systems.",
            }
        },
    }
    filters_path.write_text(yaml.safe_dump(filters_data, sort_keys=False), encoding="utf-8")

    skills_path = tmp_path / "skills.yaml"
    skills_path.write_text(
        yaml.safe_dump({"default_resume_skills": ["Python", "FastAPI", "SQL"]}, sort_keys=False),
        encoding="utf-8",
    )

    apply_cfg = copy.deepcopy(config_loader.load_apply_config())
    apply_cfg["dashboard"] = {"host": "127.0.0.1", "port": 8765, "auto_open_browser": False}
    apply_path = tmp_path / "apply_config.yaml"
    apply_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")

    app = dashboard.create_app(db_path=db_path, apply_config_path=apply_path, filters_path=filters_path)
    return TestClient(app), filters_path


def test_filters_tab_js_served_and_valid(tmp_path: Path, monkeypatch) -> None:
    client, _ = _setup_dashboard_client(tmp_path, monkeypatch)
    resp = client.get("/static/filters_tab.js")
    assert resp.status_code == 200
    body = resp.text

    assert "https://" not in body
    assert "http://" not in body
    assert "about:blank" not in body

    for required in (
        "/api/filters",
        "pause-resume:tab",
        "pause-resume:refresh",
        "loadFiltersMeta",
        "default_resume_skills",
        "target_role_summary",
        "title_include",
        "title_exclude",
        "keywords_any",
        "min_keyword_matches",
        "keywords_exclude",
        "allowed_locations",
        "disallowed_locations",
        "preferred_companies",
        "blocked_companies",
        "max_years_experience",
        "enforce_degree_match",
        "min_resume_match_score",
        "min_llm_fit_score",
        "custom_llm_notes",
        '"Save"',
        '"+ New"',
        '"Delete"',
        "bindResponsiveRow",
        'mode: "priority-nav"',
    ):
        assert required in body

    assert "PR.el" not in body
    assert 'window.addEventListener("pause-resume:tab"' in body
    assert 'window.addEventListener("pause-resume:refresh"' in body
    assert 'document.addEventListener("pause-resume:' not in body
    assert "Save Filters" not in body
    assert "+ New Preset" not in body
    assert "Delete Preset" not in body


def test_filters_api_preset_crud_and_validation_roundtrip(tmp_path: Path, monkeypatch) -> None:
    client, filters_path = _setup_dashboard_client(tmp_path, monkeypatch)

    get_resp = client.get("/api/filters")
    assert get_resp.status_code == 200
    data = get_resp.json()
    assert data["active_profile"] == "default"
    assert "default" in data["profiles"]
    assert isinstance(data["default_resume_skills"], list)

    # Create a new preset and switch active_profile
    updated_profiles = copy.deepcopy(data["profiles"])
    updated_profiles["ml_eng"] = copy.deepcopy(updated_profiles["default"])
    updated_profiles["ml_eng"]["target_role_summary"] = "ML Systems Engineer"
    updated_profiles["ml_eng"]["keywords_any"] = ["PyTorch", "CUDA"]
    updated_profiles["ml_eng"]["min_llm_fit_score"] = 8
    updated_profiles["ml_eng"]["enforce_degree_match"] = True

    put_resp = client.put(
        "/api/filters",
        json={"active_profile": "ml_eng", "profiles": updated_profiles},
    )
    assert put_resp.status_code == 200
    put_data = put_resp.json()
    assert put_data["active_profile"] == "ml_eng"
    assert put_data["profiles"]["ml_eng"]["target_role_summary"] == "ML Systems Engineer"
    assert put_data["profiles"]["ml_eng"]["enforce_degree_match"] is True

    persisted = yaml.safe_load(filters_path.read_text(encoding="utf-8"))
    assert persisted["active_profile"] == "ml_eng"
    assert "ml_eng" in persisted["profiles"]

    # Validation error -> 422
    bad_resp = client.put(
        "/api/filters",
        json={"active_profile": "nonexistent_preset", "profiles": updated_profiles},
    )
    assert bad_resp.status_code == 422
