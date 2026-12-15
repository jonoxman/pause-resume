from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil

import yaml
from fastapi.testclient import TestClient

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard

ATS_12 = [
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "rippling",
    "workday",
    "pinpoint",
    "breezy",
    "personio",
    "teamtailor",
]


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    sources_cfg = tmp_path / "sources.yaml"
    sources_cfg.write_text(
        yaml.safe_dump(
            {
                "ats_boards": [
                    {
                        "company": "SeedCo",
                        "ats": "lever",
                        "slug": "seedco",
                        "region": "global",
                        "enabled": True,
                    }
                ],
                "blocked_boards": [],
                "public_feeds": {"enabled": False},
                "api_aggregators": {"enabled": False},
                "jobspy_searches": {
                    "enabled": False,
                    "delay_between_queries_sec": 5,
                    "queries": [],
                },
                "board_harvesting": {"enabled": False},
                "settings": {
                    "request_timeout_sec": 20,
                    "ats_delay_sec": 0.5,
                    "resolve_aggregator_redirects": True,
                    "max_job_age_days": 30,
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    app = dashboard.create_app(
        db_path=db_path,
        sources_path=sources_cfg,
        project_root=tmp_path,
    )
    return TestClient(app), sources_cfg


def test_sources_tab_js_served_and_no_cdns(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    res = client.get("/static/sources_tab.js")
    assert res.status_code == 200
    js = res.text
    assert "http://" not in js
    assert "https://" not in js
    assert "about:blank" not in js
    for ats in ATS_12:
        assert f'"{ats}"' in js
    assert "^[A-Za-z_][A-Za-z0-9_]*$" in js
    for label in [
        '"Boards"',
        '"Feeds & APIs"',
        '"JobSpy"',
        '"Discovery"',
        '"Runs"',
    ]:
        assert label in js

    assert "rb-subtabs" in js
    assert "rb-subtab-btn" in js
    assert "bindResponsiveRow" in js
    assert "sources-add-board-card" not in js
    assert "boards-add-tbody" in js
    assert "boards-inline-add-row" in js
    assert 'classList.toggle("active"' in js
    assert ".hidden =" in js
    assert "loadSummary" in js
    assert ">Save</button>" in js

    # UX-1.17: single URL quick-add input + "Add Board" button (replaces 3-field + pinned form)
    assert 'id="add-board-url"' in js
    assert 'id="add-board-submit-btn"' in js
    assert ">Add Board</button>" in js
    assert 'id="add-board-error"' in js
    assert "/api/boards/from-url" in js
    assert 'id="add-board-pinned"' not in js
    assert 'id="add-board-ats"' not in js
    assert 'id="add-board-slug"' not in js
    assert 'id="add-board-region"' not in js

    # Item 6: no raw <fieldset> or unstyled .form-grid
    assert "<fieldset>" not in js
    assert "form-grid" not in js

    # Shared layout classes across Feeds & APIs, JobSpy, Discovery, Blocked Boards
    for cls in [
        "card-header",
        "rb-panel-body",
        "setting-stack",
        "setting-row",
        "setting-row-label",
        "setting-row-control",
        "sources-subcard",
        "sources-subcard-header",
        "query-row-card",
        "settings-sticky-save-bar",
        "blocked-board-row",
    ]:
        assert cls in js

    # Structured Adzuna & JSearch query cards (no raw JSON textareas)
    assert 'id="adzuna-queries"' not in js
    assert 'id="jsearch-queries"' not in js
    assert 'id="adzuna-queries-list"' in js
    assert 'id="adzuna-add-query-btn"' in js
    assert "data-adzuna-q-idx" in js
    assert "data-adzuna-del" in js
    assert 'id="jsearch-queries-list"' in js
    assert 'id="jsearch-add-query-btn"' in js
    assert "data-jsearch-q-idx" in js
    assert "data-jsearch-del" in js
    for dp in ["all", "today", "3days", "week", "month"]:
        assert f'"{dp}"' in js

    # Remotive schema keys (searches / category / limit, not categories)
    assert "pf-remotive-searches" in js
    assert "pf-remotive-category" in js
    assert "pf-remotive-limit" in js
    assert "pf-remotive-cats" not in js

    # Structured JobSpy query card fields
    for field_cls in [
        "js-q-name",
        "js-q-sites",
        "js-q-term",
        "js-q-loc",
        "js-q-country",
        "js-q-results",
        "js-q-hours",
        "js-q-remote",
        "js-q-enabled",
    ]:
        assert field_cls in js

    # Item 26: rearranged subtab container + AI populate button + sparkle icon + disclaimer
    assert "sources-subtabs-primary" in js
    assert "sources-ai-subtabs-group" in js
    assert "sources-ai-populate-btn" in js
    assert "ai-sparkle-icon" in js
    assert "sources-ai-populate-disclaimer" in js
    assert "/api/sources/ai-populate" in js


def test_sources_structured_queries_save_roundtrip(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    initial = client.get("/api/sources").json()
    initial.pop("allowed_ats", None)
    initial.pop("env_status", None)
    initial["public_feeds"]["remotive"] = {
        "enabled": True,
        "searches": ["python", "backend"],
        "category": "software-dev",
        "limit": 50,
    }
    initial["api_aggregators"] = {
        "enabled": True,
        "delay_between_requests_sec": 1.0,
        "adzuna": {
            "enabled": True,
            "app_id_env": "ADZUNA_APP_ID",
            "app_key_env": "ADZUNA_APP_KEY",
            "queries": [
                {
                    "name": "us_python",
                    "enabled": True,
                    "country": "us",
                    "what": "python engineer",
                    "where": "remote",
                    "max_days_old": 14,
                    "results_per_page": 50,
                    "max_pages": 1,
                }
            ],
        },
        "jsearch": {
            "enabled": True,
            "api_key_env": "JSEARCH_API_KEY",
            "queries": [
                {
                    "name": "remote_backend",
                    "enabled": True,
                    "query": "backend engineer remote",
                    "date_posted": "week",
                    "remote_jobs_only": True,
                    "num_pages": 1,
                }
            ],
        },
    }
    initial["jobspy_searches"]["queries"] = [
        {
            "name": "us_indeed",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "Software Engineer",
            "location": "Remote",
            "country_indeed": "USA",
            "is_remote": True,
            "hours_old": 72,
            "results_wanted": 25,
        }
    ]

    put_res = client.put("/api/sources", json=initial)
    assert put_res.status_code == 200
    saved = put_res.json()
    assert saved["public_feeds"]["remotive"]["searches"] == ["python", "backend"]
    assert saved["api_aggregators"]["adzuna"]["queries"][0]["what"] == "python engineer"
    assert saved["api_aggregators"]["jsearch"]["queries"][0]["date_posted"] == "week"
    assert saved["jobspy_searches"]["queries"][0]["sites"] == ["indeed", "linkedin"]


def test_root_blocked_boards_block_unblock_roundtrip(tmp_path: Path) -> None:
    client, sources_cfg = _make_client(tmp_path)
    add_res = client.post(
        "/api/boards",
        json={
            "company": "Acme",
            "ats": "greenhouse",
            "slug": "acme",
            "region": "global",
            "enabled": True,
        },
    )
    assert add_res.status_code == 200
    list_res = client.get("/api/boards")
    assert list_res.status_code == 200
    boards = [b for b in list_res.json()["items"] if b["slug"] == "acme"]
    assert len(boards) == 1
    board_id = boards[0]["id"]

    block_res = client.post(f"/api/boards/{board_id}/block")
    assert block_res.status_code == 200
    assert block_res.json()["blocked"] is True

    saved = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
    assert saved["blocked_boards"] == [
        {"ats": "greenhouse", "slug": "acme", "region": "global"}
    ]
    assert "blocked_boards" not in (saved.get("board_harvesting") or {})

    unblock_res = client.post(
        "/api/boards/unblock",
        json={"ats": "greenhouse", "slug": "acme", "region": "global"},
    )
    assert unblock_res.status_code == 200
    assert unblock_res.json()["unblocked"] is True
    assert unblock_res.json()["blocked_boards"] == []

    saved_after = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
    assert saved_after["blocked_boards"] == []


class _FakeSourcesLLM:
    def __init__(self, response_text: str) -> None:
        self.response_text = response_text
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.response_text


def test_sources_ai_populate_excludes_api_key_sections_and_never_writes_disk(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)

    filters_path = tmp_path / "filters.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml", filters_path)
    filters_data = yaml.safe_load(filters_path.read_text(encoding="utf-8"))
    filters_data["profiles"]["default"]["target_role_summary"] = "Distributed Systems & ML Engineer"
    filters_data["profiles"]["default"]["title_include"] = ["ML Engineer", "Backend Engineer"]
    filters_path.write_text(yaml.safe_dump(filters_data, sort_keys=False), encoding="utf-8")

    sources_path = tmp_path / "sources.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "sources.example.yaml", sources_path)
    raw_sources = yaml.safe_load(sources_path.read_text(encoding="utf-8"))
    raw_sources["api_aggregators"]["adzuna"]["enabled"] = True
    raw_sources["api_aggregators"]["adzuna"]["app_id_env"] = "MY_ADZUNA_ID"
    raw_sources["api_aggregators"]["jsearch"]["api_key_env"] = "MY_JSEARCH_KEY"
    sources_path.write_text(yaml.safe_dump(raw_sources, sort_keys=False), encoding="utf-8")
    before_sources_text = sources_path.read_text(encoding="utf-8")

    # Even if LLM attempts to inject api_aggregators or api_key_env, backend must strip them.
    malicious_or_noisy_llm_json = {
        "public_feeds": {
            "enabled": True,
            "himalayas": {
                "enabled": True,
                "queries": ["machine learning", "python"],
                "country": "US",
                "worldwide_only": False,
                "seniority": ["Mid-level", "Senior"],
                "limit": 40,
                "max_pages": 3,
                "api_key_env": "SHOULD_NOT_BE_RETURNED",
            },
            "remotive": {
                "enabled": True,
                "searches": ["pytorch", "backend"],
                "category": "software-dev",
                "limit": 75,
            },
            "jobicy": {
                "enabled": True,
                "tags": ["python", "ml"],
                "geo": "usa",
                "industry": "engineering",
                "count": 45,
            },
        },
        "api_aggregators": {
            "enabled": True,
            "adzuna": {"enabled": True, "app_id_env": "HACKED_ID", "queries": []},
            "jsearch": {"enabled": True, "api_key_env": "HACKED_KEY", "queries": []},
        },
        "jobspy_searches": {
            "enabled": True,
            "queries": [
                {
                    "name": "ml_remote",
                    "enabled": True,
                    "sites": ["indeed", "linkedin"],
                    "search_term": "Machine Learning Engineer",
                    "location": "Remote",
                    "country_indeed": "USA",
                    "is_remote": True,
                    "hours_old": 72,
                    "results_wanted": 35,
                }
            ],
        },
        "board_harvesting": {
            "enabled": True,
            "search_queries": ['site:job-boards.greenhouse.io "Machine Learning Engineer"'],
        },
        "settings": {
            "max_job_age_days": 45,
        },
    }
    fake_llm = _FakeSourcesLLM(json.dumps(malicious_or_noisy_llm_json))

    app = dashboard.create_app(
        db_path=db_path,
        filters_path=filters_path,
        sources_path=sources_path,
        resume_bank_dir=bank_dir,
        llm_client=fake_llm,
    )
    client = TestClient(app)
    res = client.post("/api/sources/ai-populate", json={})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True

    # Must NEVER include api_aggregators or api_key_env
    assert "api_aggregators" not in body
    assert "adzuna" not in body
    assert "jsearch" not in body
    assert "api_key_env" not in body["public_feeds"]["himalayas"]

    # Free public feeds, JobSpy, and Discovery fields populated
    assert body["public_feeds"]["himalayas"]["queries"] == ["machine learning", "python"]
    assert body["public_feeds"]["remotive"]["searches"] == ["pytorch", "backend"]
    assert body["public_feeds"]["jobicy"]["tags"] == ["python", "ml"]
    assert body["jobspy_searches"]["queries"][0]["search_term"] == "Machine Learning Engineer"
    assert body["board_harvesting"]["search_queries"] == [
        'site:job-boards.greenhouse.io "Machine Learning Engineer"'
    ]
    assert body["settings"]["max_job_age_days"] == 45

    # Prompt included active filters & resume bank context
    assert "Distributed Systems & ML Engineer" in fake_llm.prompts[0]
    assert "PyTorch" in fake_llm.prompts[0]

    # Disk must NOT be modified by AI populate
    assert sources_path.read_text(encoding="utf-8") == before_sources_text
