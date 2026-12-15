from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.discovery import resume_parser
from resume_agent.ops import dashboard


def _base_filter_profile(**overrides) -> dict:
    prof = {
        "target_role_summary": "Backend Software Engineer",
        "title_include": ["Software Engineer"],
        "title_exclude": ["Intern"],
        "keywords_any": ["Python"],
        "min_keyword_matches": 1,
        "keywords_exclude": ["PHP"],
        "allowed_locations": ["Remote"],
        "disallowed_locations": [],
        "preferred_companies": ["Acme"],
        "blocked_companies": ["BadCo"],
        "max_years_experience": 5,
        "enforce_degree_match": True,
        "min_resume_match_score": 3,
        "min_llm_fit_score": 6,
        "custom_llm_notes": "",
    }
    prof.update(overrides)
    return prof


def _setup_dashboard_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    filters_path = tmp_path / "filters.yaml"
    filters_data = {
        "active_profile": "default",
        "profiles": {
            "default": _base_filter_profile(min_resume_match_score=3),
            "ml_eng": _base_filter_profile(
                target_role_summary="ML Systems Engineer",
                title_include=["ML Engineer", "AI Engineer"],
                keywords_any=["PyTorch", "Python"],
                min_resume_match_score=6,
                min_llm_fit_score=8,
            ),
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


# ---------------------------------------------------------------------------
# Unit tests: 1..10 resume_match_score scale, validator, DB migration, template
# ---------------------------------------------------------------------------


def test_compute_resume_match_score_integer_1_to_10_scale() -> None:
    parsed = resume_parser.parse_resume_bank(Path("templates/resume_bank"))

    empty_score = resume_parser.compute_resume_match_score("", parsed)
    unrelated_score = resume_parser.compute_resume_match_score(
        "Registered Nurse: Provide bedside clinical patient care in hospital ICU.",
        parsed,
    )
    strong_score = resume_parser.compute_resume_match_score(
        (
            "ML Engineer: Build PyTorch sequence classifiers, hyperparameter sweeps, "
            "Scikit-Learn evaluation harnesses, Python, FastAPI, Docker, PostgreSQL."
        ),
        parsed,
    )

    for score in (empty_score, unrelated_score, strong_score):
        assert type(score) is int
        assert 1 <= score <= 10

    assert empty_score == 1
    assert unrelated_score == 1
    assert strong_score >= 4
    assert strong_score > unrelated_score


def test_config_loader_min_resume_match_score_validation_and_legacy_migration() -> None:
    base = {"active_profile": "default", "profiles": {"default": _base_filter_profile()}}

    # Valid integer bounds 1..10 and None
    for valid_val in (None, 1, 5, 10):
        payload = copy.deepcopy(base)
        payload["profiles"]["default"]["min_resume_match_score"] = valid_val
        validated = config_loader.validate_filters_data(payload)
        assert validated["profiles"]["default"]["min_resume_match_score"] == valid_val

    # Legacy 0 < v < 1 floats auto-convert in memory to 1..10 integers
    for legacy_float, expected_int in ((0.05, 1), (0.15, 2), (0.5, 5), (0.95, 10)):
        payload = copy.deepcopy(base)
        payload["profiles"]["default"]["min_resume_match_score"] = legacy_float
        validated = config_loader.validate_filters_data(payload)
        got = validated["profiles"]["default"]["min_resume_match_score"]
        assert type(got) is int
        assert got == expected_int

    # Out-of-range, bool, and non-legacy float values must be rejected
    for bad_val in (0, 0.0, -1, 11, 1.5, True, False, "5"):
        payload = copy.deepcopy(base)
        payload["profiles"]["default"]["min_resume_match_score"] = bad_val
        with pytest.raises(ConfigValidationError, match="min_resume_match_score"):
            config_loader.validate_filters_data(payload)


def test_init_db_idempotently_migrates_legacy_resume_match_score_rows(tmp_path: Path) -> None:
    from resume_agent.core.db import schema

    db_path = tmp_path / "legacy_jobs.db"
    db.init_db(db_path)

    with sqlite3.connect(db_path) as conn:
        # Insert legacy float scores (< 1.0), already-migrated integer scores (1..10), and NULL
        rows = [
            ("https://example.com/job/legacy-zero", "CoA", "Eng", 0.0),
            ("https://example.com/job/legacy-low", "CoB", "Eng", 0.15),
            ("https://example.com/job/legacy-mid", "CoC", "Eng", 0.50),
            ("https://example.com/job/legacy-high", "CoD", "Eng", 0.92),
            ("https://example.com/job/already-one", "CoE", "Eng", 1),
            ("https://example.com/job/already-seven", "CoF", "Eng", 7),
            ("https://example.com/job/already-ten", "CoG", "Eng", 10),
            ("https://example.com/job/null-score", "CoH", "Eng", None),
        ]
        for key, company, role, score in rows:
            conn.execute(
                """
                INSERT INTO jobs (
                    dedupe_key, canonical_url, company, role, raw_text, status,
                    resume_match_score, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'Job description', 'DISCOVERED', ?, '2026-12-14T00:00:00Z', '2026-12-14T00:00:00Z')
                """,
                (key, key, company, role, score),
            )
        conn.commit()

    # Clear init cache to simulate opening an existing legacy DB on startup
    schema._INITIALIZED_DB_CACHE.clear()
    db.init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        scores = dict(conn.execute("SELECT dedupe_key, resume_match_score FROM jobs").fetchall())

    assert scores["https://example.com/job/legacy-zero"] == 1
    assert scores["https://example.com/job/legacy-low"] == 2
    assert scores["https://example.com/job/legacy-mid"] == 5
    assert scores["https://example.com/job/legacy-high"] == 9
    assert scores["https://example.com/job/already-one"] == 1
    assert scores["https://example.com/job/already-seven"] == 7
    assert scores["https://example.com/job/already-ten"] == 10
    assert scores["https://example.com/job/null-score"] is None

    # Second init_db run (even with cache cleared) is strictly idempotent
    schema._INITIALIZED_DB_CACHE.clear()
    db.init_db(db_path)
    with sqlite3.connect(db_path) as conn:
        scores_after = dict(conn.execute("SELECT dedupe_key, resume_match_score FROM jobs").fetchall())

    assert scores_after == scores


def test_filters_example_yaml_uses_integer_1_to_10_scale() -> None:
    example_path = Path("templates/config/filters.example.yaml")
    raw = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    raw_score = raw["profiles"]["default"]["min_resume_match_score"]
    assert type(raw_score) is int
    assert 1 <= raw_score <= 10

    loaded = config_loader.load_filters(example_path)
    assert type(loaded["profiles"]["default"]["min_resume_match_score"]) is int
    assert 1 <= loaded["profiles"]["default"]["min_resume_match_score"] <= 10


# ---------------------------------------------------------------------------
# Playwright UI tests: 1-10 input attributes, inactive banner, one-click save
# ---------------------------------------------------------------------------


def test_filters_tab_ui_score_scale_and_one_click_save_and_activate(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    client, filters_path = _setup_dashboard_client(tmp_path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 840})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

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
            page.locator("#tab-filters select.input").wait_for(state="visible")

            # Verify Min Resume Match Score input uses whole-number 1..10 attributes
            score_input = page.locator(
                '#tab-filters .filter-group:has(label:text-is("Min Resume Match Score (1 - 10, blank = null)")) input'
            )
            assert score_input.get_attribute("min") == "1"
            assert score_input.get_attribute("max") == "10"
            assert score_input.get_attribute("step") == "1"
            assert score_input.input_value() == "3"

            # Active profile has no inactive banner and shows "Save"
            assert page.locator("#tab-filters .rb-inactive-banner").count() == 0
            assert page.locator('#tab-filters button:has-text("Save")').first.text_content() == "Save"

            # Select inactive profile "ml_eng" -> shows "Viewing Inactive Filter Set" banner
            # Item 19: duplicate Save & Use These Filters button is NOT in the inactive banner,
            # and no text tells the user where filters are saved.
            page.locator("#tab-filters select.input").select_option("ml_eng")
            banner = page.locator("#tab-filters .rb-inactive-banner")
            banner.wait_for(state="visible")
            assert "Viewing Inactive Filter Set" in (banner.text_content() or "")
            assert banner.locator('button:has-text("Save & Use These Filters")').count() == 0
            assert "filters.yaml" not in (page.locator("#tab-filters").text_content() or "")
            assert score_input.input_value() == "6"

            # Edit score to 7 and click top toolbar "Save & Use These Filters" -> saves AND activates in one click
            score_input.fill("7")
            with page.expect_response(
                lambda r: r.url.endswith("/api/filters") and r.request.method == "PUT"
            ) as put_info:
                page.locator('#tab-filters .rb-toolbar button:has-text("Save & Use These Filters")').click()

            put_resp = put_info.value
            assert put_resp.status == 200
            sent_payload = put_resp.request.post_data_json
            assert sent_payload["active_profile"] == "ml_eng"
            assert sent_payload["profiles"]["ml_eng"]["min_resume_match_score"] == 7

            # After save+activate, banner disappears and "Active" badge is shown
            page.locator("#tab-filters .rb-inactive-banner").wait_for(state="detached")
            assert page.locator('#tab-filters .badge-success:has-text("Active")').is_visible()

            persisted = yaml.safe_load(filters_path.read_text(encoding="utf-8"))
            assert persisted["active_profile"] == "ml_eng"
            assert persisted["profiles"]["ml_eng"]["min_resume_match_score"] == 7
            assert page_errors == []
        finally:
            browser.close()
