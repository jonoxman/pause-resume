from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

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
