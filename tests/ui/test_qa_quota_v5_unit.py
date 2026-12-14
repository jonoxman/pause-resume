"""Focused unit and Playwright UI tests for feat/qa-quota-v5 requirements."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from resume_agent.core import db
from resume_agent.ops import daily_pipeline
from tests.ops.test_daily_pipeline import (
    _write_apply_and_profile,
    _write_filters,
    _write_operations,
    _write_sources,
)
from tests.ui.test_qa_quota_ui_unit import _base_filters, _base_settings, _base_summary
from tests.ui.test_ui_topbar_quota import _make_client, _seed_ui_fixture


def test_quick_action_tile_contrast_light_and_dark_modes(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    summary = _base_summary()
    summary["action_statuses"]["discover"] = {"color": "green", "reason": "Ready", "prereqs": []}
    summary["action_statuses"]["refilter"] = {"color": "yellow", "reason": "0 eligible", "prereqs": ["discover"]}
    summary["action_statuses"]["tailor"] = {"color": "red", "reason": "Blocked", "prereqs": ["ai-filter"]}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle_route(route, req) -> None:
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    route.abort()
                    return
                if parsed.path in ("/api/summary", "/api/ops/summary") and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                **summary,
                                "settings": _base_settings(),
                                "filters": _base_filters(),
                            }
                        ),
                    )
                    return
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": _base_settings()}),
                    )
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(_base_filters()),
                    )
                    return
                if parsed.path == "/api/ops/quota" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False, "active_tasks": {}}),
                    )
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.wait_for_function(
                "() => document.querySelector('#qa-discover')?.classList.contains('qa-status-green')"
            )

            def read_tile_styles() -> dict[str, dict[str, str]]:
                return page.evaluate(
                    """() => {
                        const out = {};
                        for (const [key, id] of [['green', 'qa-discover'], ['yellow', 'qa-refilter'], ['red', 'qa-tailor']]) {
                            const el = document.getElementById(id);
                            const cs = window.getComputedStyle(el);
                            out[key] = {
                                borderColor: cs.borderTopColor,
                                backgroundImage: cs.backgroundImage,
                                boxShadow: cs.boxShadow,
                            };
                        }
                        return out;
                    }"""
                )

            # Light mode
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
            light_styles = read_tile_styles()
            assert len({v["borderColor"] for v in light_styles.values()}) == 3
            for k, st in light_styles.items():
                assert "gradient" in st["backgroundImage"], f"Light {k} missing gradient"
                assert st["boxShadow"] != "none", f"Light {k} missing boxShadow"

            # Explicit dark theme (wait for 150ms CSS border-color transition to complete)
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            page.wait_for_function(
                "(prev) => window.getComputedStyle(document.getElementById('qa-discover')).borderTopColor === 'rgb(74, 222, 128)'",
                arg=light_styles["green"]["borderColor"],
            )
            dark_styles = read_tile_styles()
            assert len({v["borderColor"] for v in dark_styles.values()}) == 3
            for k, st in dark_styles.items():
                assert "gradient" in st["backgroundImage"], f"Dark {k} missing gradient"
                assert st["borderColor"] != light_styles[k]["borderColor"], f"Dark {k} border should differ from light"

            # OS prefers-color-scheme: dark without data-theme attribute
            page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
            page.emulate_media(color_scheme="dark")
            page.wait_for_function(
                "() => window.getComputedStyle(document.getElementById('qa-discover')).borderTopColor === 'rgb(74, 222, 128)'"
            )
            media_dark_styles = read_tile_styles()
            for k in ("green", "yellow", "red"):
                assert media_dark_styles[k]["borderColor"] == dark_styles[k]["borderColor"]

            assert not page_errors
        finally:
            browser.close()


def test_quick_action_circled_svg_arrows_and_tile_overlap(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle_route(route, req) -> None:
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    route.abort()
                    return
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": _base_settings()}),
                    )
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(_base_filters()),
                    )
                    return
                if parsed.path == "/api/ops/quota" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False, "active_tasks": {}}),
                    )
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            arrow_checks = page.evaluate(
                """() => {
                    const arrows = Array.from(document.querySelectorAll('#quick-actions-strip .qa-arrow'));
                    return arrows.map((arrow) => {
                        const svg = arrow.querySelector('svg.qa-arrow-svg');
                        const circle = svg ? svg.querySelector('circle') : null;
                        const path = svg ? svg.querySelector('path') : null;
                        const prev = arrow.previousElementSibling;
                        const next = arrow.nextElementSibling;
                        const ar = arrow.getBoundingClientRect();
                        const pr = prev ? prev.getBoundingClientRect() : null;
                        const nr = next ? next.getBoundingClientRect() : null;
                        const prevMain = prev ? (prev.querySelector('.qa-main') || prev) : null;
                        const nextMain = next ? (next.querySelector('.qa-main') || next) : null;
                        const prevSettings = prev ? prev.querySelector('.qa-settings-btn') : null;
                        const prevPadRight = (prevMain ? parseFloat(window.getComputedStyle(prevMain).paddingRight) : 0) + (prevSettings ? prevSettings.getBoundingClientRect().width : 0);
                        const nextPadLeft = nextMain ? parseFloat(window.getComputedStyle(nextMain).paddingLeft) : 0;
                        return {
                            hasSvg: Boolean(svg),
                            hasCircle: Boolean(circle),
                            hasPath: Boolean(path),
                            leftOverlap: pr ? (pr.right - ar.left) : 0,
                            rightOverlap: nr ? (ar.right - nr.left) : 0,
                            prevPadRight,
                            nextPadLeft,
                        };
                    });
                }"""
            )
            assert len(arrow_checks) == 6
            for idx, item in enumerate(arrow_checks):
                assert item["hasSvg"], f"Arrow {idx} missing svg.qa-arrow-svg"
                assert item["hasCircle"], f"Arrow {idx} missing <circle>"
                assert item["hasPath"], f"Arrow {idx} missing <path>"
                assert item["leftOverlap"] > 0, f"Arrow {idx} leftOverlap={item['leftOverlap']}"
                assert item["rightOverlap"] > 0, f"Arrow {idx} rightOverlap={item['rightOverlap']}"
                assert item["leftOverlap"] <= item["prevPadRight"], (
                    f"Arrow {idx} leftOverlap {item['leftOverlap']} > tile paddingRight {item['prevPadRight']}"
                )
                assert item["rightOverlap"] <= item["nextPadLeft"], (
                    f"Arrow {idx} rightOverlap {item['rightOverlap']} > tile paddingLeft {item['nextPadLeft']}"
                )

            assert not page_errors
        finally:
            browser.close()


def test_quick_settings_api_supports_answer_drafting_and_filters(tmp_path: Path) -> None:
    fx = _seed_ui_fixture(tmp_path)
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "pipeline:\n  discover_max_new_jobs: 50\nanswer_drafting:\n  enabled: true\n",
        encoding="utf-8",
    )
    client = _make_client(fx, tmp_path)

    resp = client.patch(
        "/api/ops/quick-settings",
        json={
            "answer_drafting": {"enabled": False},
            "filters": {
                "active_profile": "default",
                "min_resume_match_score": 0.45,
                "min_llm_fit_score": 8,
            },
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["settings"]["answer_drafting"]["enabled"] is False
    assert data["filters"]["active_profile"] == "default"
    active = data["filters"]["profiles"]["default"]
    assert active["min_resume_match_score"] == pytest.approx(0.45)
    assert active["min_llm_fit_score"] == 8

    # Bool rejection for numeric filter thresholds
    bad_resume = client.patch(
        "/api/ops/quick-settings",
        json={"filters": {"min_resume_match_score": True}},
    )
    assert bad_resume.status_code == 422

    bad_llm = client.patch(
        "/api/ops/quick-settings",
        json={"filters": {"min_llm_fit_score": False}},
    )
    assert bad_llm.status_code == 422


def test_quick_settings_persists_toast_and_syncs_settings_and_filters_tabs(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    state_store: dict[str, Any] = {
        "settings": _base_settings(),
        "filters": _base_filters(),
        "summary": _base_summary(),
    }
    quick_patch_calls: list[dict[str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle_route(route, req) -> None:
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    route.abort()
                    return
                if parsed.path in ("/api/summary", "/api/ops/summary") and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                **state_store["summary"],
                                "settings": state_store["settings"],
                                "filters": state_store["filters"],
                            }
                        ),
                    )
                    return
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": state_store["settings"]}),
                    )
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(state_store["filters"]),
                    )
                    return
                if parsed.path == "/api/ops/quick-settings" and req.method == "PATCH":
                    patch = json.loads(req.post_data or "{}")
                    quick_patch_calls.append(patch)
                    if "pipeline" in patch:
                        state_store["settings"]["pipeline"].update(patch["pipeline"])
                    if "apply" in patch:
                        state_store["settings"]["apply"].update(patch["apply"])
                    if "answer_drafting" in patch:
                        state_store["settings"]["answer_drafting"].update(patch["answer_drafting"])
                    if "filters" in patch:
                        fp = patch["filters"]
                        if "active_profile" in fp:
                            state_store["filters"]["active_profile"] = fp["active_profile"]
                        ap = state_store["filters"]["active_profile"]
                        if "min_resume_match_score" in fp:
                            state_store["filters"]["profiles"][ap]["min_resume_match_score"] = fp[
                                "min_resume_match_score"
                            ]
                        if "min_llm_fit_score" in fp:
                            state_store["filters"]["profiles"][ap]["min_llm_fit_score"] = fp["min_llm_fit_score"]
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "status": "ok",
                                "settings": state_store["settings"],
                                "filters": state_store["filters"],
                                "summary": state_store["summary"],
                            }
                        ),
                    )
                    return
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": _base_settings()}),
                    )
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(_base_filters()),
                    )
                    return
                if parsed.path == "/api/ops/quota" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False, "active_tasks": {}}),
                    )
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Open split-button popover & change setting inside Quick Action tile -> persists + toast + updates Settings tab without reload
            page.locator("#qa-discover .qa-settings-btn").click()
            page.locator("#qa-ctl-discover-max-new").select_option("25")
            page.wait_for_function(
                "() => document.querySelector('#action-notice-bar')?.textContent?.includes('Settings saved to settings.yaml and applied to dashboard actions.')"
            )
            assert any(
                p.get("pipeline", {}).get("discover_max_new_jobs") == 25 for p in quick_patch_calls
            )

            page.locator('button.tab-btn[data-tab="ops"]').click()
            page.wait_for_function(
                """() => {
                    const labels = Array.from(document.querySelectorAll('#tab-ops label'));
                    const lbl = labels.find(l => l.textContent.includes('Max New Jobs per Run'));
                    const input = lbl ? lbl.parentElement.querySelector('input') : null;
                    return input && input.value === '25';
                }"""
            )

            # Open split-button popover & change filter profile inside Quick Action tile -> updates Filters tab without reload
            page.locator("#qa-refilter .qa-settings-btn").click()
            page.locator("#qa-ctl-prefilter-profile").select_option("ml")
            page.wait_for_function(
                "() => document.querySelector('#qa-ctl-aifilter-profile')?.value === 'ml'"
            )
            assert any(
                p.get("filters", {}).get("active_profile") == "ml" for p in quick_patch_calls
            )

            page.locator('button.tab-btn[data-tab="filters"]').click()
            page.wait_for_function(
                """() => {
                    const opts = Array.from(document.querySelectorAll('#tab-filters select option'));
                    return opts.some(o => o.value === 'ml' && o.textContent.includes('(Active)'));
                }"""
            )
            assert not page_errors
        finally:
            browser.close()


def test_daily_pipeline_cli_max_new_jobs_and_max_runtime_sec(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    filters_path = _write_filters(tmp_path / "filters.yaml")
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    digest_dir = tmp_path / "digests"

    captured: dict[str, Any] = {}

    def fake_run_discovery(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"inserted": 0, "prefilter_passed": 0}

    monkeypatch.setattr(daily_pipeline.discover, "run_discovery", fake_run_discovery)

    rc = daily_pipeline.main(
        [
            "--max-new-jobs",
            "25",
            "--max-runtime-sec",
            "60",
            "--discover-only",
            "--db-path",
            str(db_path),
            "--operations-path",
            str(ops_path),
            "--sources-path",
            str(sources_path),
            "--filters-path",
            str(filters_path),
            "--apply-config-path",
            str(apply_path),
            "--profile-path",
            str(profile_path),
            "--digest-dir",
            str(digest_dir),
        ]
    )
    assert rc == 0
    assert captured["max_new_jobs"] == 25
    assert captured["max_runtime_sec"] == 60


def test_compact_single_line_quota_bar_layout_and_refresh_triggers(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    quota_state: dict[str, Any] = {
        "payload": {
            "available": True,
            "groups": [
                {"family": "Gemini-Pro", "weekly_pct": 80, "five_hour_pct": 45},
                {"family": "Claude", "weekly_pct": 60, "five_hour_pct": 20},
            ],
        }
    }
    refresh_calls = 0

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle_route(route, req) -> None:
                nonlocal refresh_calls
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    route.abort()
                    return
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": _base_settings()}),
                    )
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(_base_filters()),
                    )
                    return
                if parsed.path == "/api/ops/quota" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(quota_state["payload"]),
                    )
                    return
                if parsed.path == "/api/ops/quota/refresh" and req.method == "POST":
                    refresh_calls += 1
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(quota_state["payload"]),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False, "active_tasks": {}}),
                    )
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # #topbar-quota-refresh-btn must be absent
            assert page.locator("#topbar-quota-refresh-btn").count() == 0

            # Single-line compact layout checks
            layout = page.evaluate(
                """() => {
                    const bar = document.getElementById('topbar-quota-bar');
                    const barRect = bar.getBoundingClientRect();
                    const pills = Array.from(document.querySelectorAll('#topbar-quota-groups .quota-group-pill')).map(pill => {
                        const nameRect = pill.querySelector('.quota-group-name').getBoundingClientRect();
                        const stackRect = pill.querySelector('.quota-bars-stack').getBoundingClientRect();
                        const rows = Array.from(pill.querySelectorAll('.quota-bar-row')).map(r => r.getBoundingClientRect());
                        return {
                            nameRight: nameRect.right,
                            stackLeft: stackRect.left,
                            nameCenterY: (nameRect.top + nameRect.bottom) / 2,
                            stackCenterY: (stackRect.top + stackRect.bottom) / 2,
                            row0Right: rows[0].right,
                            row1Left: rows[1].left,
                            row0CenterY: (rows[0].top + rows[0].bottom) / 2,
                            row1CenterY: (rows[1].top + rows[1].bottom) / 2,
                        };
                    });
                    return { barHeight: barRect.height, pills };
                }"""
            )
            assert layout["barHeight"] <= 44, f"Expected compact barHeight <= 44, got {layout['barHeight']}"
            assert len(layout["pills"]) == 2
            for idx, pill in enumerate(layout["pills"]):
                assert pill["nameRight"] <= pill["stackLeft"] + 1, f"Pill {idx} model name not to the left of bars"
                assert abs(pill["nameCenterY"] - pill["stackCenterY"]) <= 6, f"Pill {idx} name not on same row"
                assert pill["row0Right"] < pill["row1Left"], f"Pill {idx} Weekly and 5-Hour bars lack horizontal spacing"
                assert abs(pill["row0CenterY"] - pill["row1CenterY"]) <= 4, f"Pill {idx} bars not on same horizontal line"

            # Refresh on #refresh-btn click
            quota_state["payload"] = {
                "available": True,
                "groups": [{"family": "Gemini-Pro", "weekly_pct": 91, "five_hour_pct": 55}],
            }
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.querySelectorAll('#topbar-quota-groups .quota-group-pill').length === 1"
            )
            assert refresh_calls == 1

            # Refresh on AI task completion for all 4 required task types
            for expected_calls, task_type in enumerate(("filter", "tailor", "apply", "pipeline"), start=2):
                quota_state["payload"] = {
                    "available": True,
                    "groups": [{"family": "Gemini-Pro", "weekly_pct": 90 - expected_calls, "five_hour_pct": 50}],
                }
                page.evaluate(
                    "(task) => window.dispatchEvent(new CustomEvent('pr:ai-task-done', { detail: { task } }))",
                    task_type,
                )
                page.wait_for_function(
                    f"() => document.querySelector('#topbar-quota-groups .quota-bar-pct')?.textContent?.trim() === '{90 - expected_calls}%'"
                )
                assert refresh_calls == expected_calls

            assert not page_errors
        finally:
            browser.close()
