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
