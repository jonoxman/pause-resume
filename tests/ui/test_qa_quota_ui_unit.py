"""Comprehensive unit and headless Chromium UI tests for the Quick Actions & AI Quota Bar overhaul."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.ui.test_ui_topbar_quota import _make_client, _seed_ui_fixture

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"


def _base_summary() -> dict[str, Any]:
    return {
        "status_counts": {
            "DISCOVERED": 10,
            "PREFILTER_PASSED": 5,
            "AI_FILTER_PASSED": 4,
            "TAILORED": 3,
            "READY_FOR_REVIEW": 2,
            "SUBMITTED": 1,
        },
        "eligible_counts": {
            "prefilter": 10,
            "ai_filter": 5,
            "tailor": 4,
            "batch_apply": 3,
            "maintenance": 25,
        },
        "board_counts": {"active": 3, "total": 5},
        "answer_pool_counts": {"total": 4, "auto": 2},
        "action_statuses": {
            "initialize": {"color": "green", "reason": "Workspace ready", "prereqs": []},
            "discover": {"color": "green", "reason": "Ready", "prereqs": []},
            "prefilter": {"color": "green", "reason": "10 eligible", "prereqs": ["discover"]},
            "ai-filter": {"color": "green", "reason": "5 eligible", "prereqs": ["prefilter"]},
            "tailor": {"color": "green", "reason": "4 eligible", "prereqs": ["ai-filter"]},
            "batch-apply": {"color": "green", "reason": "3 eligible", "prereqs": ["tailor"]},
            "maintenance": {"color": "green", "reason": "Up to date", "prereqs": []},
            "run-pipeline": {"color": "green", "reason": "Ready", "prereqs": []},
        },
    }


def _base_settings() -> dict[str, Any]:
    return {
        "pipeline": {
            "discover_max_new_jobs": 50,
            "discover_max_runtime_sec": 180,
            "prefilter_batch_size": 25,
            "ai_filter_max_jobs": 20,
            "tailor_batch_size": 5,
            "allow_tailor_without_ai_filter": False,
            "maintenance_tasks": ["check_links", "mark_ghosted", "cleanup", "backup"],
        },
        "apply": {"limit": 5, "parallel_tabs": 3},
        "answer_drafting": {"enabled": True},
        "lifecycle": {"ghosted_after_days": 30},
        "maintenance": {"digest_retention_days": 60},
    }


def _base_filters() -> dict[str, Any]:
    return {
        "active_profile": "swe",
        "profiles": {
            "swe": {"min_resume_match_score": 0.3, "min_llm_fit_score": 7},
            "ml": {"min_resume_match_score": 0.4, "min_llm_fit_score": 8},
        },
    }


def test_static_dividers_zero_cdn_and_eight_tile_dom_order(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    topbar_css = (STATIC_DIR / "topbar_widgets.css").read_text(encoding="utf-8")
    topbar_js = (STATIC_DIR / "topbar_widgets.js").read_text(encoding="utf-8")

    external_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|@import\s+["']?https?://|url\(\s*["']?https?://|cdn\.|unpkg\.com|jsdelivr|fonts\.googleapis\.com""",
        re.IGNORECASE,
    )
    for name, txt in (("index.html", index_html), ("topbar_widgets.css", topbar_css), ("topbar_widgets.js", topbar_js)):
        assert not external_re.search(txt), f"External CDN/URL in {name}"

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
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"settings": _base_settings()}))
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_filters()))
                    return
                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_summary()))
                    return
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"available": True, "groups": []}))
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"running": False, "active_tasks": {}}))
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(req.method, path_qs, content=req.post_data_buffer, headers={"content-type": req.headers.get("content-type", "application/json")})
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"content": "# Home"}))
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Exact 8 tiles in order + 7 interleaved .qa-arrow connectors
            dom_info = page.evaluate(
                """() => {
                    const strip = document.getElementById('quick-actions-strip');
                    const children = Array.from(strip.children);
                    return children.map(el => ({
                        tag: el.tagName.toLowerCase(),
                        id: el.id || null,
                        cls: el.className,
                        title: el.querySelector('.qa-title')?.textContent?.trim() || null,
                        height: el.classList.contains('quick-action-tile') ? el.getBoundingClientRect().height : null,
                    }));
                }"""
            )
            expected_tiles = [
                ("qa-initialize", "Initialize"),
                ("qa-discover", "Find Jobs"),
                ("qa-refilter", "Pre-Filter"),
                ("qa-ai-filter", "Filter"),
                ("qa-tailor", "Tailor"),
                ("qa-batch-apply", "Apply"),
                ("qa-maintenance", "Maintenance"),
                ("qa-run-pipeline", "Run Whole Pipeline"),
            ]
            assert len(dom_info) == 15
            for idx, (tid, title) in enumerate(expected_tiles):
                tile_item = dom_info[idx * 2]
                assert tile_item["id"] == tid
                assert tile_item["title"] == title
                if idx < 7:
                    arrow_item = dom_info[idx * 2 + 1]
                    assert "qa-arrow" in arrow_item["cls"]

            heights = [item["height"] for item in dom_info if item["height"] is not None]
            assert max(heights) - min(heights) <= 2

            # AI sparkle icon strictly on Filter, Tailor, Apply
            for tid in ("#qa-ai-filter", "#qa-tailor", "#qa-batch-apply"):
                assert page.locator(f"{tid} svg.qa-ai-icon").count() == 1
            for tid in ("#qa-initialize", "#qa-discover", "#qa-refilter", "#qa-maintenance", "#qa-run-pipeline"):
                assert page.locator(f"{tid} .qa-ai-icon").count() == 0

            # Persistent divider lines above QA, between QA & Quota, and below Quota
            dividers = page.evaluate(
                """() => {
                    const qa = document.querySelector('.quick-actions-section');
                    const qt = document.querySelector('.topbar-quota-section');
                    const qaCs = getComputedStyle(qa);
                    const qtCs = getComputedStyle(qt);
                    return {
                        qaTopW: parseFloat(qaCs.borderTopWidth),
                        qaTopS: qaCs.borderTopStyle,
                        qaBotW: parseFloat(qaCs.borderBottomWidth),
                        qaBotS: qaCs.borderBottomStyle,
                        qtBotW: parseFloat(qtCs.borderBottomWidth),
                        qtBotS: qtCs.borderBottomStyle,
                    };
                }"""
            )
            assert dividers["qaTopW"] >= 1 and dividers["qaTopS"] != "none"
            assert dividers["qaBotW"] >= 1 and dividers["qaBotS"] != "none"
            assert dividers["qtBotW"] >= 1 and dividers["qtBotS"] != "none"

            # #qa-run-pipeline hover highlights all 7 other tiles with .qa-group-hover
            page.locator("#qa-run-pipeline").hover()
            assert page.locator(".quick-action-tile.qa-group-hover").count() == 7
            assert not page.locator("#qa-run-pipeline").evaluate("el => el.classList.contains('qa-group-hover')")
            page.locator("header").hover()
            assert page.locator(".quick-action-tile.qa-group-hover").count() == 0
            assert not page_errors
        finally:
            browser.close()


def test_inline_controls_stop_propagation_custom_input_and_maint_popover(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    settings_state = _base_settings()
    filters_state = _base_filters()
    recorded_patches: list[dict[str, Any]] = []
    recorded_runs: list[str] = []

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
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"settings": settings_state}))
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(filters_state))
                    return
                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_summary()))
                    return
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"available": True, "groups": []}))
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"running": False, "active_tasks": {}}))
                    return
                if parsed.path == "/api/ops/quick-settings" and req.method == "PATCH":
                    body = json.loads(req.post_data or "{}")
                    recorded_patches.append(body)
                    if "pipeline" in body:
                        settings_state["pipeline"].update(body["pipeline"])
                    if "apply" in body:
                        settings_state["apply"].update(body["apply"])
                    if "answer_drafting" in body:
                        settings_state["answer_drafting"].update(body["answer_drafting"])
                    if "filters" in body:
                        fp = body["filters"]
                        if "active_profile" in fp:
                            filters_state["active_profile"] = fp["active_profile"]
                        ap = filters_state["active_profile"]
                        if "min_resume_match_score" in fp:
                            filters_state["profiles"][ap]["min_resume_match_score"] = fp["min_resume_match_score"]
                        if "min_llm_fit_score" in fp:
                            filters_state["profiles"][ap]["min_llm_fit_score"] = fp["min_llm_fit_score"]
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"ok": True, "settings": settings_state, "filters": filters_state}))
                    return
                if parsed.path in ("/api/ops/discover", "/api/ops/ai-filter", "/api/ops/run-agent", "/api/ops/batch-apply", "/api/ops/maintenance", "/api/jobs/refilter") and req.method == "POST":
                    recorded_runs.append(parsed.path)
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"ok": True}))
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(req.method, path_qs, content=req.post_data_buffer, headers={"content-type": req.headers.get("content-type", "application/json")})
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"content": "# Home"}))
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Initialize & Run Whole Pipeline have NO inline controls
            assert page.locator("#qa-initialize .qa-controls").count() == 0
            assert page.locator("#qa-run-pipeline .qa-controls").count() == 0

            # 1) Discover max-new & runtime (presets + custom + back button)
            page.select_option("#qa-ctl-discover-max-new", "")
            page.wait_for_timeout(150)
            assert any(p.get("pipeline", {}).get("discover_max_new_jobs") is None for p in recorded_patches)

            page.select_option("#qa-ctl-discover-runtime", "__custom__")
            rt_input = page.locator("#qa-slot-discover-runtime .qa-custom-input")
            assert rt_input.is_visible()
            rt_input.fill("45")
            rt_input.press("Enter")
            page.wait_for_function("() => document.getElementById('qa-ctl-discover-runtime')?.value === '45'")
            assert any(p.get("pipeline", {}).get("discover_max_runtime_sec") == 45 for p in recorded_patches)
            assert "45s" in page.locator('#qa-ctl-discover-runtime option[value="45"]').inner_text()

            # 2) Pre-Filter & Filter profile sync + min scores
            page.select_option("#qa-ctl-prefilter-profile", "ml")
            page.wait_for_function("() => document.getElementById('qa-ctl-aifilter-profile')?.value === 'ml'")
            assert any(p.get("filters", {}).get("active_profile") == "ml" for p in recorded_patches)

            page.select_option("#qa-ctl-prefilter-score", "__custom__")
            pf_score = page.locator("#qa-slot-prefilter-score .qa-custom-input")
            pf_score.fill("0.55")
            pf_score.press("Enter")
            page.wait_for_function("() => document.getElementById('qa-ctl-prefilter-score')?.value === '0.55'")
            assert any(p.get("filters", {}).get("min_resume_match_score") == 0.55 for p in recorded_patches)

            page.select_option("#qa-ctl-aifilter-batch", "0")
            page.wait_for_timeout(150)
            assert any(p.get("pipeline", {}).get("ai_filter_max_jobs") == 0 for p in recorded_patches)

            page.select_option("#qa-ctl-aifilter-score", "__custom__")
            ai_score = page.locator("#qa-slot-aifilter-score .qa-custom-input")
            ai_score.fill("9")
            ai_score.press("Enter")
            page.wait_for_function("() => document.getElementById('qa-ctl-aifilter-score')?.value === '9'")
            assert any(p.get("filters", {}).get("min_llm_fit_score") == 9 for p in recorded_patches)

            # 3) Tailor batch: Escape & Back button cancel without patching, then commit custom value 8
            patch_count_before = len(recorded_patches)
            page.select_option("#qa-ctl-tailor-batch", "__custom__")
            t_input = page.locator("#qa-slot-tailor-batch .qa-custom-input")
            t_input.fill("12")
            t_input.press("Escape")
            assert not t_input.is_visible()
            assert len(recorded_patches) == patch_count_before

            page.select_option("#qa-ctl-tailor-batch", "__custom__")
            page.locator("#qa-slot-tailor-batch .qa-custom-back").click()
            assert not t_input.is_visible()
            assert len(recorded_patches) == patch_count_before

            page.select_option("#qa-ctl-tailor-batch", "__custom__")
            t_input.fill("8")
            t_input.press("Enter")
            page.wait_for_function("() => document.getElementById('qa-ctl-tailor-batch')?.value === '8'")
            assert any(p.get("pipeline", {}).get("tailor_batch_size") == 8 for p in recorded_patches)

            # 4) Apply batch & AI Draft toggle
            page.select_option("#qa-ctl-apply-batch", "10")
            page.select_option("#qa-ctl-apply-draft", "false")
            page.wait_for_timeout(150)
            assert any(p.get("apply", {}).get("limit") == 10 for p in recorded_patches)
            assert any(p.get("answer_drafting", {}).get("enabled") is False for p in recorded_patches)

            # 5) Maintenance multi-select popover + outside click close
            page.locator("#qa-ctl-maint-btn").click()
            pop = page.locator("#qa-ctl-maint-popover")
            assert pop.is_visible()
            pop.locator('input[value="backup"]').uncheck()
            page.wait_for_function("() => document.getElementById('qa-ctl-maint-btn')?.textContent?.includes('3 selected')")
            assert any(p.get("pipeline", {}).get("maintenance_tasks") == ["check_links", "mark_ghosted", "cleanup"] for p in recorded_patches)
            page.locator("header").click()
            assert not pop.is_visible()

            # Crucial: none of the control interactions armed or ran any tile!
            assert page.locator(".quick-action-tile.is-confirming").count() == 0
            assert recorded_runs == []
            assert not page_errors
        finally:
            browser.close()


def test_concurrent_loading_conflict_toast_and_two_click_stop(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    task_poll_state: dict[str, Any] = {
        "running": True,
        "active_tasks": {
            "initialize": {"running": True, "action": "initialize"},
            "discover": {"running": True, "action": "discover"},
            "ai-filter": {"running": True, "action": "ai-filter"},
            "tailor": {"running": True, "action": "tailor"},
            "batch-apply": {"running": True, "action": "batch-apply"},
        },
    }
    cancel_calls: list[str] = []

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
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"settings": _base_settings()}))
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_filters()))
                    return
                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_summary()))
                    return
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"available": True, "groups": []}))
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(task_poll_state))
                    return
                if parsed.path.startswith("/api/ops/tasks/") and parsed.path.endswith("/cancel") and req.method == "POST":
                    action = parsed.path.split("/")[4]
                    cancel_calls.append(action)
                    task_poll_state["active_tasks"].pop(action, None)
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"ok": True, "cancelled": True, "message": f"Cancelled {action}"}))
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(req.method, path_qs, content=req.post_data_buffer, headers={"content-type": req.headers.get("content-type", "application/json")})
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"content": "# Home"}))
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Multiple non-conflicting tiles show .is-loading simultaneously
            for tid in ("#qa-initialize", "#qa-discover", "#qa-ai-filter", "#qa-tailor", "#qa-batch-apply"):
                assert page.locator(tid).evaluate("el => el.classList.contains('is-loading')")
            assert not page.locator("#qa-refilter").evaluate("el => el.classList.contains('is-blocked')")
            assert page.locator("#qa-maintenance").evaluate("el => el.classList.contains('is-blocked')")
            assert page.locator("#qa-run-pipeline").evaluate("el => el.classList.contains('is-blocked')")

            # Clicking incompatible blocked tile -> error toast, no confirm
            page.locator("#qa-run-pipeline .qa-head").click()
            assert not page.locator("#qa-run-pipeline").evaluate("el => el.classList.contains('is-confirming')")
            assert "Cannot start run-pipeline" in page.locator("#action-notice-message").inner_text()

            # 2-click stop: outside click cancels .is-confirming-stop without calling /cancel
            page.locator("#qa-tailor .qa-head").click()
            assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('is-confirming-stop')")
            assert page.locator("#qa-tailor-sub").inner_text().strip() == "Click again to stop"
            page.locator("header").click()
            assert not page.locator("#qa-tailor").evaluate("el => el.classList.contains('is-confirming-stop')")
            assert cancel_calls == []

            # 2-click stop: second click calls POST /api/ops/tasks/tailor/cancel
            page.locator("#qa-tailor .qa-head").click()
            assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('is-confirming-stop')")
            page.locator("#qa-tailor .qa-head").click()
            page.wait_for_function("() => !document.getElementById('qa-tailor')?.classList.contains('is-loading')")
            assert cancel_calls == ["tailor"]

            # Maintenance running blocks initialize..tailor & run-pipeline, but NOT batch-apply
            task_poll_state["active_tasks"] = {"maintenance": {"running": True, "action": "maintenance"}}
            page.wait_for_function("() => document.getElementById('qa-maintenance')?.classList.contains('is-loading')")
            for blocked in ("#qa-initialize", "#qa-discover", "#qa-refilter", "#qa-ai-filter", "#qa-tailor", "#qa-run-pipeline"):
                assert page.locator(blocked).evaluate("el => el.classList.contains('is-blocked')")
            assert not page.locator("#qa-batch-apply").evaluate("el => el.classList.contains('is-blocked')")

            # Run Whole Pipeline running blocks all 7 other tiles
            task_poll_state["active_tasks"] = {"run-pipeline": {"running": True, "action": "run-pipeline"}}
            page.wait_for_function("() => document.getElementById('qa-run-pipeline')?.classList.contains('is-loading')")
            for other in ("#qa-initialize", "#qa-discover", "#qa-refilter", "#qa-ai-filter", "#qa-tailor", "#qa-batch-apply", "#qa-maintenance"):
                assert page.locator(other).evaluate("el => el.classList.contains('is-blocked')")

            assert not page_errors
        finally:
            browser.close()


def test_action_status_colors_and_red_tile_shake_prereq_highlight(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    summary = _base_summary()
    summary["action_statuses"] = {
        "initialize": {"color": "green", "reason": "Workspace ready", "prereqs": []},
        "discover": {"color": "yellow", "reason": "Stale (>3d)", "prereqs": []},
        "prefilter": {"color": "green", "reason": "10 eligible", "prereqs": ["discover"]},
        "ai-filter": {"color": "yellow", "reason": "5 waiting", "prereqs": ["prefilter"]},
        "tailor": {"color": "red", "reason": "0 eligible jobs", "prereqs": ["ai-filter", "prefilter"]},
        "batch-apply": {"color": "red", "reason": "0 tailored", "prereqs": ["tailor"]},
        "maintenance": {"color": "green", "reason": "Up to date", "prereqs": []},
        "run-pipeline": {"color": "green", "reason": "Ready", "prereqs": []},
    }
    recorded_posts: list[str] = []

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
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"settings": _base_settings()}))
                    return
                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(_base_filters()))
                    return
                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(summary))
                    return
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"available": True, "groups": []}))
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"running": False, "active_tasks": {}}))
                    return
                if parsed.path.startswith("/api/ops/") and req.method == "POST":
                    recorded_posts.append(parsed.path)
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"ok": True}))
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(req.method, path_qs, content=req.post_data_buffer, headers={"content-type": req.headers.get("content-type", "application/json")})
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"content": "# Home"}))
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            assert page.locator("#qa-initialize").evaluate("el => el.classList.contains('qa-status-green')")
            assert page.locator("#qa-discover").evaluate("el => el.classList.contains('qa-status-yellow')")
            assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('qa-status-red')")
            assert page.locator("#qa-tailor").get_attribute("title") == "0 eligible jobs"

            # Clicking red tile: no confirm, no POST, shakes red tile, highlights all prereqs
            page.locator("#qa-tailor .qa-head").click()
            page.locator("#qa-tailor .qa-head").click()
            assert not page.locator("#qa-tailor").evaluate("el => el.classList.contains('is-confirming')")
            assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('qa-shake')")
            assert page.locator("#qa-ai-filter").evaluate("el => el.classList.contains('qa-prereq-highlight')")
            assert page.locator("#qa-refilter").evaluate("el => el.classList.contains('qa-prereq-highlight')")
            assert recorded_posts == []

            # Shake & prereq highlight auto-clear
            page.wait_for_function("() => !document.getElementById('qa-tailor')?.classList.contains('qa-shake')", timeout=2000)
            page.wait_for_function("() => !document.getElementById('qa-ai-filter')?.classList.contains('qa-prereq-highlight')", timeout=3000)

            # Yellow tile CAN be armed and confirmed
            page.locator("#qa-discover .qa-head").click()
            assert page.locator("#qa-discover").evaluate("el => el.classList.contains('is-confirming')")
            assert not page_errors
        finally:
            browser.close()


def test_two_line_quota_bars_thresholds_clamping_and_missing_fields(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    quota_payload: dict[str, Any] = {
        "available": True,
        "groups": [
            {"family": "Bounds-Low", "weekly_pct": -5, "five_hour_pct": 24},
            {"family": "Bounds-Mid", "weekly_pct": 25, "five_hour_pct": 50},
            {"family": "Bounds-High", "weekly_pct": 51, "five_hour_pct": 130},
            {"family": "Weekly-Only", "weekly_pct": 75},
            {"family": "No-Data"},
        ],
    }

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
                if parsed.path == "/api/ops/quota" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(quota_payload))
                    return
                if parsed.path == "/api/ops/quota/refresh" and req.method == "POST":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(quota_payload))
                    return
                if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"running": False, "active_tasks": {}}))
                    return
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                resp = client.request(req.method, path_qs, content=req.post_data_buffer, headers={"content-type": req.headers.get("content-type", "application/json")})
                if parsed.path == "/api/home" and resp.status_code == 404:
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps({"content": "# Home"}))
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            assert page.locator("#topbar-quota-refresh-btn").count() == 0

            pills = page.locator("#topbar-quota-groups .quota-group-pill")
            assert pills.count() == 5

            rows_info = page.evaluate(
                """() => Array.from(document.querySelectorAll('#topbar-quota-groups .quota-bar-row')).map(row => {
                    const fill = row.querySelector('.quota-bar-fill');
                    const pct = row.querySelector('.quota-bar-pct');
                    const wrap = row.querySelector('.quota-bar-wrap');
                    const pctRect = pct.getBoundingClientRect();
                    const wrapRect = wrap.getBoundingClientRect();
                    return {
                        label: row.querySelector('.quota-bar-row-label').textContent.trim(),
                        fillCls: fill.className,
                        fillWidth: fill.style.width,
                        pctText: pct.textContent.trim(),
                        pctLeft: pct.style.left,
                        pctTransform: pct.style.transform,
                        inBounds: pctRect.left >= wrapRect.left - 1 && pctRect.right <= wrapRect.right + 1,
                    };
                })"""
            )
            assert len(rows_info) == 7
            expected = [
                ("Weekly", "quota-red", "0%", "0%"),
                ("5-Hour", "quota-red", "24%", "24%"),
                ("Weekly", "quota-yellow", "25%", "25%"),
                ("5-Hour", "quota-yellow", "50%", "50%"),
                ("Weekly", "quota-green", "51%", "51%"),
                ("5-Hour", "quota-green", "100%", "100%"),
                ("Weekly", "quota-green", "75%", "75%"),
            ]
            for row, (lbl, cls, w, txt) in zip(rows_info, expected):
                assert row["label"] == lbl
                assert cls in row["fillCls"]
                assert row["fillWidth"] == w
                assert row["pctText"] == txt
                assert row["pctLeft"] == w
                expected_transform = "translateX(0%)" if w == "0%" else f"translateX(-{w})"
                assert row["pctTransform"] == expected_transform
                assert row["inBounds"]

            assert pills.nth(4).locator(".quota-muted").inner_text().strip() == "N/A"

            # Empty groups state (refreshed via #refresh-btn)
            quota_payload.update({"available": True, "groups": [], "message": "No configured model families"})
            page.locator("#refresh-btn").click()
            page.wait_for_function("() => document.querySelector('#topbar-quota-groups .quota-muted')?.textContent?.includes('No configured model families')")

            # Unavailable state (refreshed via AI task completion)
            quota_payload.update({"available": False, "message": "Quota offline"})
            page.evaluate("() => window.dispatchEvent(new CustomEvent('pr:ai-task-done', { detail: { task: 'filter' } }))")
            page.wait_for_function("() => document.querySelector('#topbar-quota-groups .quota-muted')?.textContent?.includes('Quota offline')")
            assert not page_errors
        finally:
            browser.close()
