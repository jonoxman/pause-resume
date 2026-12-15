from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db
from resume_agent.ops import ai_autopopulate, dashboard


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
                "min_resume_match_score": 5,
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

    # Item 19: no text telling user where filters are saved
    assert "filters.yaml" not in body

    # Item 23: AI populate button, sparkle icon class, and disclaimer present
    assert "/api/filters/ai-populate" in body
    assert "filters-ai-populate-btn" in body
    assert "ai-sparkle-icon" in body
    assert "filters-ai-populate-disclaimer" in body

    # Item 25: user-facing copy uses AI instead of LLM
    assert "Thresholds & AI Notes" in body
    assert "Min AI Fit Score" in body
    assert "Custom AI Notes" in body
    assert "Thresholds & LLM Notes" not in body
    assert "Min LLM Fit Score" not in body
    assert "Custom LLM Notes" not in body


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


class _FakeFiltersLLM:
    def __init__(self, response_text: str) -> None:
        self.response_text = response_text
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.response_text


def test_filters_ai_populate_endpoint_and_model_selection(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)

    profile_path = tmp_path / "profile.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "profile.example.yaml", profile_path)

    filters_path = tmp_path / "filters.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml", filters_path)
    original_yaml = filters_path.read_text(encoding="utf-8")

    settings_cfg = copy.deepcopy(config_loader.load_settings(None, missing_ok=True))
    settings_cfg["llm"]["default_model"] = "gemini-test-model"
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump(settings_cfg, sort_keys=False), encoding="utf-8")

    fake_payload = {
        "target_role_summary": "Should be ignored because user provided summary",
        "title_include": ["Machine Learning Engineer", "Backend Engineer"],
        "title_exclude": ["Intern", "Director"],
        "keywords_any": ["PyTorch", "Python", "FastAPI"],
        "min_keyword_matches": 2,
        "keywords_exclude": ["PHP"],
        "allowed_locations": ["Remote", "United States"],
        "disallowed_locations": ["Antarctica"],
        "preferred_companies": ["Anthropic"],
        "blocked_companies": ["BadStaffing"],
        "max_years_experience": 4,
        "enforce_degree_match": True,
        "min_resume_match_score": 6,
        "min_llm_fit_score": 8,
        "custom_llm_notes": "Prioritize PyTorch and distributed systems.",
    }
    fake_llm = _FakeFiltersLLM(f"```json\n{json.dumps(fake_payload)}\n```")

    app = dashboard.create_app(
        db_path=db_path,
        settings_path=settings_path,
        profile_path=profile_path,
        filters_path=filters_path,
        resume_bank_dir=bank_dir,
        llm_client=fake_llm,
    )
    client = TestClient(app)

    # Verify default client helper reads llm.default_model
    built = ai_autopopulate._build_llm_client(app.state.ctx)
    assert built.model == "gemini-test-model"

    resp = client.post(
        "/api/filters/ai-populate",
        json={"target_role_summary": "Senior ML Systems Engineer", "preset_name": "default"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    f = data["filters"]
    assert f["target_role_summary"] == "Senior ML Systems Engineer"
    assert f["title_include"] == ["Machine Learning Engineer", "Backend Engineer"]
    assert f["keywords_any"] == ["PyTorch", "Python", "FastAPI"]
    assert f["min_keyword_matches"] == 2
    assert f["min_resume_match_score"] == 6
    assert f["min_llm_fit_score"] == 8
    assert "Senior ML Systems Engineer" in fake_llm.prompts[0]
    assert "PyTorch" in fake_llm.prompts[0]
    # Disk must NOT be overwritten until Save is clicked
    assert filters_path.read_text(encoding="utf-8") == original_yaml

    # Invalid AI JSON returns 422
    bad_app = dashboard.create_app(
        db_path=db_path,
        settings_path=settings_path,
        profile_path=profile_path,
        filters_path=filters_path,
        resume_bank_dir=bank_dir,
        llm_client=_FakeFiltersLLM("not json"),
    )
    bad_client = TestClient(bad_app)
    assert bad_client.post("/api/filters/ai-populate", json={"target_role_summary": "ML"}).status_code == 422


def test_filters_ai_populate_ui_flow_and_cleanup(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)

    filters_path = tmp_path / "filters.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml", filters_path)
    before_yaml = filters_path.read_text(encoding="utf-8")

    fake_llm = _FakeFiltersLLM(
        json.dumps(
            {
                "title_include": ["AI Systems Engineer"],
                "title_exclude": ["Sales"],
                "keywords_any": ["Python", "PyTorch"],
                "min_keyword_matches": 2,
                "keywords_exclude": ["COBOL"],
                "allowed_locations": ["Remote"],
                "disallowed_locations": [],
                "preferred_companies": ["AcmeAI"],
                "blocked_companies": [],
                "max_years_experience": 3,
                "enforce_degree_match": True,
                "min_resume_match_score": 5,
                "min_llm_fit_score": 8,
                "custom_llm_notes": "Focus on ML inference.",
            }
        )
    )
    app = dashboard.create_app(
        db_path=db_path,
        filters_path=filters_path,
        resume_bank_dir=bank_dir,
        llm_client=fake_llm,
    )
    client = TestClient(app)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 840})

            def handle_route(route, req) -> None:
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    route.abort()
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.locator('button.tab-btn[data-tab="filters"]').click()

            ai_btn = page.locator("#filters-ai-populate-btn")
            ai_btn.wait_for(state="visible")
            assert ai_btn.locator("svg.ai-sparkle-icon").count() == 1
            disclaimer = page.locator("#filters-ai-populate-disclaimer")
            assert disclaimer.is_visible()
            assert "review" in (disclaimer.text_content() or "").lower()
            assert "mistakes" in (disclaimer.text_content() or "").lower()

            # Check Item 25 user-facing copy
            tab_text = page.locator("#tab-filters").text_content() or ""
            assert "LLM" not in tab_text
            assert "Thresholds & AI Notes" in tab_text
            assert "filters.yaml" not in tab_text

            # Fill target role summary and click AI populate
            summary_box = page.locator("#tab-filters textarea").first
            summary_box.fill("AI Systems Engineer")
            with page.expect_response(lambda r: r.url.endswith("/api/filters/ai-populate")) as resp_info:
                ai_btn.click()
            assert resp_info.value.status == 200

            page.wait_for_function(
                "() => (document.getElementById('tab-filters')?.innerText || '').includes('AI Systems Engineer')"
            )
            assert "AcmeAI" in page.locator("#tab-filters").inner_text()
            assert "Focus on ML inference." == page.locator("#tab-filters textarea").nth(1).input_value()
            # Disk unchanged until Save
            assert filters_path.read_text(encoding="utf-8") == before_yaml
        finally:
            browser.close()
