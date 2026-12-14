"""Unit and headless Chromium UI tests for topbar split, AI counts, and hints."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from resume_agent.core import db
from resume_agent.ops import notifications
from tests.ui.test_ui_topbar_quota import _make_client, _seed_ui_fixture

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"


def test_notifications_per_key_hints_and_api_response(tmp_path: Path) -> None:
    fx = _seed_ui_fixture(tmp_path)
    db_path = fx["db_path"]

    # Raise both resume_layout_overflow and profile_outdated simultaneously
    overflow = notifications.raise_resume_layout_notification(
        db_path, offending_subtab="header", summary="Header line too wide."
    )
    outdated = notifications.raise_profile_outdated_notification(db_path)

    assert overflow["hint"] == "Fix profile fields to clear"
    assert outdated["hint"] == "Run Pre-Filter to clear"

    # Also enable custom_ai_instructions via data/prompts override
    prompts_dir = tmp_path / "data" / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "fit_scoring.txt").write_text("Custom prompt", encoding="utf-8")

    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    by_key = {item["key"]: item for item in active}
    assert by_key["resume_layout_overflow"]["hint"] == "Fix profile fields to clear"
    assert by_key["profile_outdated"]["hint"] == "Run Pre-Filter to clear"
    assert by_key["custom_ai_instructions"]["hint"] == "Click to view"

    # Fallback hints for unknown keys
    assert notifications._hint_for_notification("unknown_dismissible", True) == "Click to view"
    assert notifications._hint_for_notification("unknown_blocking", False) == "Resolve issue to clear"

    # Verify /api/notifications endpoint returns the exact per-key hints
    client = _make_client(fx, tmp_path)
    resp = client.get("/api/notifications")
    assert resp.status_code == 200
    api_by_key = {item["key"]: item for item in resp.json()["notifications"]}
    assert api_by_key["resume_layout_overflow"]["hint"] == "Fix profile fields to clear"
    assert api_by_key["profile_outdated"]["hint"] == "Run Pre-Filter to clear"
    assert api_by_key["custom_ai_instructions"]["hint"] == "Click to view"


def test_zero_external_cdn_links_in_topbar_assets() -> None:
    external_ref_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|@import\s+["']?https?://|url\(\s*["']?https?://|cdn\.|unpkg\.com|jsdelivr|fonts\.googleapis\.com""",
        re.IGNORECASE,
    )
    for asset_name in ("index.html", "topbar_widgets.css", "topbar_widgets.js"):
        content = (STATIC_DIR / asset_name).read_text(encoding="utf-8")
        matches = external_ref_re.findall(content)
        assert not matches, f"External CDN/URL found in {asset_name}: {matches}"


def test_ui_notification_hint_coactive_overflow_and_profile_outdated(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    notifications.raise_resume_layout_notification(
        fx["db_path"], offending_subtab="header", summary="Header overflow."
    )
    notifications.raise_profile_outdated_notification(fx["db_path"])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route):
                req = route.request
                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return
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

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Both resume_layout_overflow and profile_outdated are active; overflow hint must win
            assert page.locator("#tile-notifications-badge").inner_text().strip() == "+1"
            assert page.locator("#tile-notifications-title").inner_text().strip() == "Resume Layout Issue"
            assert page.locator("#tile-notifications-meta").inner_text().strip() == "Fix profile fields to clear"
            assert not errors
        finally:
            browser.close()


def test_ui_kpi_strip_all_five_status_tiles_navigate_filter_and_reset_page(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    jobs_queries: list[dict[str, list[str]]] = []
    summary_payload: dict[str, Any] = {
        "status_counts": {
            "DISCOVERED": 10,
            "PREFILTER_PASSED": 8,
            "AI_FILTER_PASSED": 6,
            "TAILORED": 4,
            "READY_FOR_REVIEW": 3,
            "SUBMITTED": 5,
        },
        "eligible_counts": {
            "prefilter": 10,
            "ai_filter": 8,
            "tailor": 6,
            "tailor_with_override": 14,
            "batch_apply": 7,
            "maintenance": 36,
        },
        "board_counts": {"active": 2, "total": 3},
        "answer_pool_counts": {"total": 0, "auto": 0},
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route):
                req = route.request
                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")

                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(summary_payload),
                    )
                    return

                if parsed.path == "/api/jobs" and req.method == "GET":
                    qs_map = parse_qs(parsed.query)
                    jobs_queries.append(qs_map)
                    cur_page = int(qs_map.get("page", ["1"])[0])
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "items": [
                                    {
                                        "id": 101,
                                        "title": "Software Engineer",
                                        "company": "Acme",
                                        "status": "PREFILTER_PASSED",
                                    }
                                ],
                                "total": 120,
                                "page": cur_page,
                                "page_size": 50,
                            }
                        ),
                    )
                    return

                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return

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

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # #tile-ai-filtered renders AI_FILTER_PASSED count
            assert page.locator("#tile-ai-filtered #kpi-ai-filtered").inner_text().strip() == "6"

            # Advance to page 2 on Jobs tab so we can prove KPI click resets page to 1
            page.locator('.tab-btn[data-tab="jobs"]').click()
            page.wait_for_function("() => document.getElementById('tab-jobs')?.classList.contains('active')")
            next_btn = page.locator("#jobs-pagination button:has-text('Next')")
            next_btn.click()
            page.wait_for_function(
                "() => document.querySelector('#jobs-pagination .jobs-pagination-info')?.textContent?.includes('Showing 51')"
            )

            expected_statuses = [
                "TAILORED",
                "READY_FOR_REVIEW",
                "SUBMITTED",
                "PREFILTER_PASSED",
                "AI_FILTER_PASSED",
            ]
            assert page.locator("[data-kpi-status]").count() == 5

            for status in expected_statuses:
                # Switch away to Analytics tab first so navigation to Jobs is verified each time
                page.locator('.tab-btn[data-tab="analytics"]').click()
                page.wait_for_function("() => document.getElementById('tab-analytics')?.classList.contains('active')")

                before_count = len(jobs_queries)
                page.locator(f'[data-kpi-status="{status}"]').click()
                page.wait_for_function(
                    f"() => document.getElementById('tab-jobs')?.classList.contains('active') && document.getElementById('filter-status')?.value === '{status}'"
                )
                assert len(jobs_queries) > before_count
                last_q = jobs_queries[-1]
                assert last_q.get("status") == [status]
                assert last_q.get("offset") == ["0"]

            # Missing AI_FILTER_PASSED defaults to 0
            summary_payload["status_counts"].pop("AI_FILTER_PASSED", None)
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('kpi-ai-filtered')?.textContent?.trim() === '0'"
            )
            assert not errors
        finally:
            browser.close()


def test_ui_quick_actions_six_tiles_ai_icons_eligible_counts_and_tailor_flag(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    external_urls: list[str] = []
    recorded_posts: list[tuple[str, dict[str, Any]]] = []
    settings_state: dict[str, Any] = {
        "pipeline": {
            "ai_filter_max_jobs": 20,
            "max_tailor_per_run": 3,
            "allow_tailor_without_ai_filter": False,
        },
        "apply": {"limit": 5, "parallel_tabs": 3},
        "lifecycle": {"ghosted_after_days": 30},
        "maintenance": {"digest_retention_days": 60},
    }
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_all(route):
                req = route.request
                parsed = urlsplit(req.url)
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    external_urls.append(req.url)
                    route.abort()
                    return

                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": settings_state}),
                    )
                    return

                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "status_counts": {
                                    "DISCOVERED": 15,
                                    "PREFILTER_PASSED": 11,
                                    "AI_FILTER_PASSED": 4,
                                    "TAILORED": 2,
                                    "READY_FOR_REVIEW": 3,
                                    "SUBMITTED": 8,
                                },
                                "eligible_counts": {
                                    "prefilter": 15,
                                    "ai_filter": 11,
                                    "tailor": 4,
                                    "tailor_with_override": 15,
                                    "batch_apply": 5,
                                    "maintenance": 43,
                                },
                                "board_counts": {"active": 3, "total": 5},
                                "answer_pool_counts": {"total": 0, "auto": 0},
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/sources" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ats_boards": [{"id": "b1"}, {"id": "b2"}, {"id": "b3"}]}),
                    )
                    return

                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(task_poll_state),
                    )
                    return

                if parsed.path == "/api/ops/run-agent" and req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    recorded_posts.append((parsed.path, body))
                    task_poll_state["running"] = True
                    task_poll_state["name"] = "run-agent"
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "message": "Started run-agent"}),
                    )
                    return

                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return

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

            page.route("**/*", handle_all)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Inline SVG .qa-ai-icon present ONLY on Filter, Tailor, Batch Apply
            for tile_id in ("#qa-ai-filter", "#qa-tailor", "#qa-batch-apply"):
                icon = page.locator(f"{tile_id} svg.qa-ai-icon")
                assert icon.count() == 1
                assert icon.is_visible()
            for tile_id in ("#qa-discover", "#qa-refilter", "#qa-maintenance"):
                assert page.locator(f"{tile_id} .qa-ai-icon").count() == 0

            # Live .qa-eligible counts with allow_tailor_without_ai_filter=False
            assert page.locator("#qa-discover-eligible").inner_text().strip() == "3 active boards"
            assert page.locator("#qa-refilter-eligible").inner_text().strip() == "15 eligible"
            assert page.locator("#qa-ai-filter-sub").inner_text().strip() == "Batch: 20"
            assert page.locator("#qa-ai-filter-eligible").inner_text().strip() == "11 eligible"
            assert page.locator("#qa-tailor-eligible").inner_text().strip() == "4 eligible"
            assert page.locator("#qa-batch-apply-eligible").inner_text().strip() == "5 eligible"
            assert page.locator("#qa-maintenance-eligible").inner_text().strip() == "43 tracked"

            # Tailor sends include_unfiltered=False when setting is False
            page.locator("#qa-tailor").click()
            page.locator("#qa-tailor").click()
            page.wait_for_function("() => document.querySelector('#qa-tailor')?.classList.contains('is-loading')")
            assert (
                "/api/ops/run-agent",
                {"max_jobs": 3, "dry_run": False, "include_unfiltered": False},
            ) in recorded_posts

            # Finish task & flip allow_tailor_without_ai_filter=True -> Tailor count updates to 15
            task_poll_state["running"] = False
            task_poll_state["name"] = ""
            page.wait_for_function("() => !document.querySelector('#qa-tailor')?.classList.contains('is-loading')")

            settings_state["pipeline"]["allow_tailor_without_ai_filter"] = True
            settings_state["pipeline"]["ai_filter_max_jobs"] = 0
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('qa-tailor-eligible')?.textContent?.trim() === '15 eligible'"
            )
            assert page.locator("#qa-ai-filter-sub").inner_text().strip() == "Batch: All"

            assert external_urls == []
            assert not errors
        finally:
            browser.close()


def test_ui_ai_filter_confirm_outside_cancel_lock_and_quota_refresh(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_posts: list[tuple[str, dict[str, Any]]] = []
    quota_refreshes: list[str] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route):
                req = route.request
                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")

                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "settings": {
                                    "pipeline": {"ai_filter_max_jobs": 15, "max_tailor_per_run": 3},
                                    "apply": {"limit": 5, "parallel_tabs": 3},
                                    "lifecycle": {"ghosted_after_days": 30},
                                    "maintenance": {"digest_retention_days": 60},
                                }
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/summary" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "status_counts": {
                                    "DISCOVERED": 10,
                                    "PREFILTER_PASSED": 5,
                                    "AI_FILTER_PASSED": 3,
                                    "TAILORED": 2,
                                    "READY_FOR_REVIEW": 1,
                                },
                                "eligible_counts": {
                                    "prefilter": 10,
                                    "ai_filter": 5,
                                    "tailor": 3,
                                    "batch_apply": 2,
                                    "maintenance": 21,
                                },
                                "action_statuses": {
                                    "ai-filter": {"color": "green", "reason": "5 eligible", "prereqs": []},
                                    "tailor": {"color": "green", "reason": "3 eligible", "prereqs": []},
                                    "maintenance": {"color": "green", "reason": "Ready", "prereqs": []},
                                },
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(task_poll_state),
                    )
                    return

                if parsed.path == "/api/ops/ai-filter" and req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    recorded_posts.append((parsed.path, body))
                    task_poll_state["running"] = True
                    task_poll_state["name"] = "ai-filter"
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "message": "Started ai-filter"}),
                    )
                    return

                if parsed.path == "/api/ops/quota/refresh":
                    quota_refreshes.append("refresh")
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return

                if parsed.path == "/api/ops/quota":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return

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

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            ai_filter_tile = page.locator("#qa-ai-filter")
            ai_filter_head = page.locator("#qa-ai-filter .qa-head")

            # 1) Outside-click cancels confirmation immediately
            ai_filter_head.click()
            assert "is-confirming" in (ai_filter_tile.get_attribute("class") or "")
            page.locator("#tile-notifications").click()
            assert "is-confirming" not in (ai_filter_tile.get_attribute("class") or "")
            assert recorded_posts == []

            # 2) 2-second auto-revert when unconfirmed
            ai_filter_head.click()
            assert "is-confirming" in (ai_filter_tile.get_attribute("class") or "")
            page.wait_for_function(
                "() => !document.getElementById('qa-ai-filter')?.classList.contains('is-confirming')",
                timeout=4500,
            )
            assert recorded_posts == []

            # 3) 2-click confirm -> POST /api/ops/ai-filter + conflict lock on incompatible tiles
            ai_filter_head.click()
            ai_filter_head.click()
            page.wait_for_function(
                "() => document.getElementById('qa-ai-filter')?.classList.contains('is-loading')"
            )
            assert ("/api/ops/ai-filter", {"max_jobs": 15, "dry_run": False}) in recorded_posts

            for other_id in ("#qa-maintenance", "#qa-run-pipeline"):
                assert "is-blocked" in (page.locator(other_id).get_attribute("class") or "")

            # Clicking a blocked tile shows error notice and does not arm confirmation
            page.locator("#qa-maintenance .qa-head").click()
            assert page.locator(".quick-action-tile.is-confirming").count() == 0
            # Advance past any prior queued success notice in the FIFO #action-notice-bar queue
            for _ in range(5):
                cls = page.locator("#action-notice-bar").get_attribute("class") or ""
                if "error" in cls:
                    break
                if page.locator("#action-notice-dismiss").is_visible():
                    page.locator("#action-notice-dismiss").click()
            assert "error" in (page.locator("#action-notice-bar").get_attribute("class") or "")

            # 4) Finishing ai-filter refreshes AI quota
            with page.expect_request("**/api/ops/quota/refresh", timeout=5000):
                task_poll_state["running"] = False
                task_poll_state["name"] = ""
            page.wait_for_function(
                "() => !document.getElementById('qa-ai-filter')?.classList.contains('is-loading')",
                timeout=5000,
            )
            assert len(quota_refreshes) >= 1
            assert not errors
        finally:
            browser.close()
