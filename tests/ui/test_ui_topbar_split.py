"""Tests for T3 topbar split: notification hints, KPI status links, 6 Quick Actions tiles, AI icons, and eligible counts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from resume_agent.core import db
from resume_agent.ops import notifications
from tests.ui.test_ui_topbar_quota import _make_client, _seed_ui_fixture


def test_notifications_include_explicit_hint_per_key(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(db_path)

    overflow = notifications.raise_resume_layout_notification(
        db_path, offending_subtab="header", summary="Header line too wide."
    )
    assert overflow["hint"] == "Fix profile fields to clear"

    outdated = notifications.raise_profile_outdated_notification(db_path)
    assert outdated["hint"] == "Run Pre-Filter to clear"

    (prompts_dir / "fit_scoring.txt").write_text("Custom prompt", encoding="utf-8")
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    by_key = {item["key"]: item for item in active}
    assert by_key["resume_layout_overflow"]["hint"] == "Fix profile fields to clear"
    assert by_key["profile_outdated"]["hint"] == "Run Pre-Filter to clear"
    assert by_key["custom_ai_instructions"]["hint"] == "Click to view"


def test_topbar_notification_hints_kpi_links_and_quick_actions_split(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    notifs_state: dict[str, list[dict[str, Any]]] = {
        "items": [
            {
                "key": "resume_layout_overflow",
                "urgency": "red",
                "title": "Resume Layout Issue",
                "message": "Header overflow.",
                "target_tab": "resume-bank",
                "target_subtab": "header",
                "dismissible": False,
                "hint": "Fix profile fields to clear",
            }
        ]
    }
    settings_state: dict[str, Any] = {
        "pipeline": {
            "ai_filter_max_jobs": 0,
            "max_tailor_per_run": 5,
            "allow_tailor_without_ai_filter": True,
        },
        "apply": {"limit": 6, "parallel_tabs": 2},
        "lifecycle": {"ghosted_after_days": 30},
        "maintenance": {"digest_retention_days": 60},
    }
    recorded_posts: list[tuple[str, dict[str, Any]]] = []
    jobs_queries: list[str] = []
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

                if parsed.path == "/api/notifications":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"notifications": notifs_state["items"]}),
                    )
                    return

                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": settings_state}),
                    )
                    return

                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "active_profile": "default",
                                "profiles": {"default": {"min_resume_match_score": 50}},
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
                                    "DISCOVERED": 12,
                                    "PREFILTER_PASSED": 9,
                                    "AI_FILTER_PASSED": 4,
                                    "TAILORED": 3,
                                    "READY_FOR_REVIEW": 2,
                                    "SUBMITTED": 7,
                                },
                                "eligible_counts": {
                                    "prefilter": 12,
                                    "ai_filter": 9,
                                    "tailor": 4,
                                    "tailor_with_override": 13,
                                    "batch_apply": 5,
                                    "maintenance": 37,
                                },
                                "board_counts": {"active": 4, "total": 6},
                                "answer_pool_counts": {"total": 2, "auto": 1},
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/sources" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ats_boards": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]}),
                    )
                    return

                if parsed.path == "/api/jobs" and req.method == "GET":
                    jobs_queries.append(parsed.query)
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"jobs": [], "total": 0, "page": 1, "page_size": 50}),
                    )
                    return

                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(task_poll_state),
                    )
                    return

                if parsed.path in ("/api/ops/ai-filter", "/api/ops/run-agent") and req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    recorded_posts.append((parsed.path, body))
                    task_name = parsed.path.rsplit("/", 1)[-1]
                    task_poll_state["running"] = True
                    task_poll_state["name"] = task_name
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "message": f"Started {task_name}"}),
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
                route.fulfill(
                    status=resp.status_code,
                    headers=dict(resp.headers),
                    body=resp.content,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # 1) Notification hint never leaks "Run Filter to clear"
            assert page.locator("#tile-notifications-title").inner_text().strip() == "Resume Layout Issue"
            assert page.locator("#tile-notifications-meta").inner_text().strip() == "Fix profile fields to clear"

            # Fallback by key even when API omits hint
            notifs_state["items"] = [
                {
                    "key": "profile_outdated",
                    "urgency": "red",
                    "title": "Profile Updated",
                    "dismissible": False,
                }
            ]
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications-meta')?.textContent?.trim() === 'Run Pre-Filter to clear'"
            )

            # 2) AI Filtered KPI tile + clickable status links
            assert page.locator("#kpi-ai-filtered").inner_text().strip() == "4"
            assert page.locator("[data-kpi-status]").count() == 5
            page.locator("#tile-ai-filtered").click()
            page.wait_for_function(
                "() => document.getElementById('tab-jobs')?.classList.contains('active')"
            )
            assert page.locator("#filter-status").input_value() == "AI_FILTER_PASSED"
            assert any("status=AI_FILTER_PASSED" in q for q in jobs_queries)

            # Keyboard activation on Prefilter Passed KPI tile
            prefilter_tile = page.locator('[data-kpi-status="PREFILTER_PASSED"]')
            prefilter_tile.focus()
            prefilter_tile.press("Enter")
            page.wait_for_function(
                "() => document.getElementById('filter-status')?.value === 'PREFILTER_PASSED'"
            )

            # 3) 8 Quick Actions tiles, AI icons ONLY on Filter / Tailor / Apply, eligible counts
            assert page.locator("#quick-actions-strip .quick-action-tile").count() == 8
            assert page.locator("#qa-initialize .qa-title").inner_text().strip() == "Initialize"
            assert page.locator("#qa-discover .qa-title").inner_text().strip() == "Find Jobs"
            assert page.locator("#qa-refilter .qa-title").inner_text().strip() == "Pre-Filter"
            assert page.locator("#qa-ai-filter .qa-title").inner_text().strip() == "Filter"
            assert page.locator("#qa-tailor .qa-title").inner_text().strip() == "Tailor"
            assert page.locator("#qa-batch-apply .qa-title").inner_text().strip() == "Apply"
            assert page.locator("#qa-maintenance .qa-title").inner_text().strip() == "Maintenance"
            assert page.locator("#qa-run-pipeline .qa-title").inner_text().strip() == "Run Whole Pipeline"

            assert page.locator("#qa-initialize .qa-ai-icon").count() == 0
            assert page.locator("#qa-discover .qa-ai-icon").count() == 0
            assert page.locator("#qa-refilter .qa-ai-icon").count() == 0
            assert page.locator("#qa-ai-filter .qa-ai-icon").count() == 1
            assert page.locator("#qa-tailor .qa-ai-icon").count() == 1
            assert page.locator("#qa-batch-apply .qa-ai-icon").count() == 1
            assert page.locator("#qa-maintenance .qa-ai-icon").count() == 0
            assert page.locator("#qa-run-pipeline .qa-ai-icon").count() == 0

            assert page.locator("#qa-discover-eligible").inner_text().strip() == "4 active boards"
            assert page.locator("#qa-refilter-eligible").inner_text().strip() == "12 eligible"
            assert page.locator("#qa-ai-filter-sub").inner_text().strip() == "Batch: All"
            assert page.locator("#qa-ai-filter-eligible").inner_text().strip() == "9 eligible"
            assert page.locator("#qa-tailor-eligible").inner_text().strip() == "13 eligible"
            assert page.locator("#qa-batch-apply-eligible").inner_text().strip() == "5 eligible"
            assert page.locator("#qa-maintenance-eligible").inner_text().strip() == "37 tracked"

            # Trigger Filter (#qa-ai-filter) -> sends max_jobs="all" & refreshes AI quota on finish
            page.locator("#qa-ai-filter .qa-head").click()
            page.locator("#qa-ai-filter .qa-head").click()
            page.wait_for_function(
                "() => document.querySelector('#qa-ai-filter')?.classList.contains('is-loading')"
            )
            assert ("/api/ops/ai-filter", {"max_jobs": "all", "dry_run": False}) in recorded_posts

            with page.expect_request("**/api/ops/quota/refresh", timeout=5000):
                task_poll_state["running"] = False
                task_poll_state["name"] = ""
            page.wait_for_function(
                "() => !document.querySelector('#qa-ai-filter')?.classList.contains('is-loading')",
                timeout=5000,
            )
            assert len(quota_refreshes) >= 1

            # Trigger Tailor (#qa-tailor) -> sends include_unfiltered=True from settings
            page.locator("#qa-tailor").click()
            page.locator("#qa-tailor").click()
            page.wait_for_function(
                "() => document.querySelector('#qa-tailor')?.classList.contains('is-loading')"
            )
            assert (
                "/api/ops/run-agent",
                {"max_jobs": 5, "dry_run": False, "include_unfiltered": True},
            ) in recorded_posts

            assert not errors
        finally:
            browser.close()
