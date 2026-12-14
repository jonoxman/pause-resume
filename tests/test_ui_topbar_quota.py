"""Unit and headless Chromium UI tests for topbar notifications, active boards link,
quick-action pipeline tiles, AI quota bar, and static asset CDN hygiene.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"


def _seed_ui_fixture(tmp_path: Path) -> dict[str, Any]:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"

    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(
        "apply:\n  dry_run: true\n  limit: 5\n  parallel_tabs: 3\n",
        encoding="utf-8",
    )
    ops_cfg_path = tmp_path / "operations.yaml"
    ops_cfg_path.write_text(
        "pipeline:\n  max_tailor_per_run: 3\n",
        encoding="utf-8",
    )
    filters_cfg_path = tmp_path / "filters.yaml"
    filters_tpl = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
    if filters_tpl.is_file():
        filters_cfg_path.write_text(filters_tpl.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        filters_cfg_path.write_text("active_profile: default\nprofiles: {}\n", encoding="utf-8")

    db.init_db(db_path)
    return {
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "apply_cfg_path": apply_cfg_path,
        "ops_cfg_path": ops_cfg_path,
        "filters_cfg_path": filters_cfg_path,
    }


def _make_client(fx: dict[str, Any], tmp_path: Path) -> TestClient:
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        filters_path=fx["filters_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Static asset & zero external CDN verification
# ---------------------------------------------------------------------------


def test_topbar_static_assets_present_and_zero_external_cdns():
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    topbar_css = (STATIC_DIR / "topbar_widgets.css").read_text(encoding="utf-8")
    topbar_js = (STATIC_DIR / "topbar_widgets.js").read_text(encoding="utf-8")

    # Required assets wired in index.html
    assert 'href="/static/topbar_widgets.css"' in index_html
    assert 'src="/static/topbar_widgets.js"' in index_html

    # Required DOM IDs present in index.html
    for required_id in (
        "tile-active-boards",
        "tile-notifications",
        "tile-notifications-title",
        "tile-notifications-meta",
        "tile-notifications-badge",
        "tile-notifications-dismiss",
        "quick-actions-strip",
        "qa-discover",
        "qa-refilter",
        "qa-tailor",
        "qa-batch-apply",
        "qa-maintenance",
        "topbar-quota-bar",
        "topbar-quota-groups",
    ):
        assert f'id="{required_id}"' in index_html
    assert 'id="topbar-quota-refresh-btn"' not in index_html

    # Zero external CDN / external script/stylesheet/font links in all new/modified static assets
    external_ref_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|@import\s+["']?https?://|url\(\s*["']?https?://|cdn\.|unpkg\.com|jsdelivr|fonts\.googleapis\.com""",
        re.IGNORECASE,
    )
    for asset_name, content in (
        ("index.html", index_html),
        ("topbar_widgets.css", topbar_css),
        ("topbar_widgets.js", topbar_js),
    ):
        matches = external_ref_re.findall(content)
        assert not matches, f"External CDN/URL found in {asset_name}: {matches}"


# ---------------------------------------------------------------------------
# 2. Headless Chromium UI tests
# ---------------------------------------------------------------------------


def test_notifications_tile_states_urgency_badge_navigation_and_dismiss(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    notifications_state: dict[str, Any] = {"items": []}
    dismiss_calls: list[str] = []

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

                if parsed.path == "/api/notifications" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"notifications": notifications_state["items"]}),
                    )
                    return

                if parsed.path.startswith("/api/notifications/") and parsed.path.endswith("/dismiss"):
                    key = parsed.path[len("/api/notifications/") : -len("/dismiss")]
                    dismiss_calls.append(key)
                    notifications_state["items"] = [
                        n for n in notifications_state["items"] if (n.get("key") or n.get("id")) != key
                    ]
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True}),
                    )
                    return

                if parsed.path == "/api/ops/quota":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "groups": []}),
                    )
                    return

                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False}),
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

            tile = page.locator("#tile-notifications")
            title = page.locator("#tile-notifications-title")
            meta = page.locator("#tile-notifications-meta")
            badge = page.locator("#tile-notifications-badge")
            dismiss_btn = page.locator("#tile-notifications-dismiss")

            # 1) 0 notifications -> pale green (notify-clear)
            assert "notify-clear" in (tile.get_attribute("class") or "")
            assert title.inner_text().strip() == "All clear"
            assert meta.inner_text().strip() == "No notifications"
            assert badge.is_hidden()
            assert dismiss_btn.is_hidden()

            # 2) Multiple notifications: yellow + red (red is second in array, must win!)
            notifications_state["items"] = [
                {
                    "key": "prompt_hint",
                    "urgency": "yellow",
                    "title": "Customize AI prompts",
                    "subtitle": "Review default tailoring prompts",
                    "dismissible": True,
                    "target_tab": "settings",
                    "target_subtab": "ai-prompts",
                },
                {
                    "key": "stale_filter",
                    "urgency": "red",
                    "title": "Filter rules changed",
                    "hint": "Run Filter to re-score jobs",
                    "dismissible": False,
                    "target_tab": "jobs",
                },
                {
                    "key": "low_info",
                    "urgency": "info",
                    "title": "Digest ready",
                    "dismissible": True,
                    "target_tab": "home",
                },
            ]
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-red')"
            )

            assert title.inner_text().strip() == "Filter rules changed"
            assert badge.is_visible()
            assert badge.inner_text().strip() == "+2"
            # dismissible: false -> dismiss button hidden, hint shown
            assert dismiss_btn.is_hidden()
            assert meta.inner_text().strip() == "Run Filter to clear" or meta.inner_text().strip() == "Run Filter to re-score jobs"
            assert meta.inner_text().strip() == "Run Filter to re-score jobs"

            # 3) Yellow urgency with dismissible: true -> dismiss button visible
            notifications_state["items"] = [
                {
                    "key": "prompt_hint",
                    "urgency": "yellow",
                    "title": "Customize AI prompts",
                    "subtitle": "Open AI Instructions",
                    "dismissible": True,
                    "target_tab": "settings",
                    "target_subtab": "ai-prompts",
                },
            ]
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-yellow')"
            )
            assert title.inner_text().strip() == "Customize AI prompts"
            assert badge.is_hidden()
            assert dismiss_btn.is_visible()

            # 4) Clicking tile navigates to Settings -> ai-prompts subtab
            tile.click()
            page.wait_for_selector("#tab-ops.active")
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-prompts"].active')

            # 5) Clicking dismiss button dismisses without navigating away and clears tile
            page.locator("#brand-home-btn").click()
            page.wait_for_selector("#tab-home.active")

            dismiss_btn.click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-clear')"
            )
            assert dismiss_calls == ["prompt_hint"]
            assert page.locator("#tab-home.active").count() == 1
            assert dismiss_btn.is_hidden()
            assert not errors
        finally:
            browser.close()


def test_active_boards_tile_navigates_and_expands_boards(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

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
                if parsed.path in ("/api/notifications", "/api/ops/quota", "/api/ops/tasks/current"):
                    payload = (
                        {"notifications": []}
                        if parsed.path == "/api/notifications"
                        else {"available": True, "groups": []}
                        if parsed.path == "/api/ops/quota"
                        else {"running": False}
                    )
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(payload),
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

            # Collapse the boards card and add a closed <details> inside #sources-panel-boards
            page.evaluate(
                """() => {
                    const card = document.getElementById('boards-table-card');
                    if (card) card.classList.add('is-collapsed');
                    const panel = document.getElementById('sources-panel-boards');
                    if (panel) {
                        const d = document.createElement('details');
                        d.id = 'test-closed-board-details';
                        d.innerHTML = '<summary>More</summary><p>Details</p>';
                        panel.appendChild(d);
                    }
                    const otherSubtab = document.querySelector('#sources-subtabs-bar [data-sources-subtab]:not([data-sources-subtab="boards"])');
                    if (otherSubtab) otherSubtab.click();
                }"""
            )
            assert page.locator("#boards-table-card.is-collapsed").count() == 1

            page.locator("#tile-active-boards").click()
            page.wait_for_selector("#tab-boards.active")

            assert page.locator("#boards-table-card.is-collapsed").count() == 0
            assert page.locator("#test-closed-board-details[open]").count() == 1
            boards_btn = page.locator('#sources-subtabs-bar [data-sources-subtab="boards"]')
            if boards_btn.count() > 0:
                assert "active" in (boards_btn.get_attribute("class") or "")
            assert not errors
        finally:
            browser.close()


def test_quick_actions_strip_subtitles_endpoints_navigation_and_spinners(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    recorded_calls: list[tuple[str, dict[str, Any]]] = []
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
                        body=json.dumps({"notifications": []}),
                    )
                    return

                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "settings": {
                                    "pipeline": {"max_tailor_per_run": 4},
                                    "apply": {"limit": 7, "parallel_tabs": 2},
                                    "answer_drafting": {"enabled": True},
                                    "lifecycle": {"ghosted_after_days": 21},
                                    "maintenance": {"digest_retention_days": 45},
                                }
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/filters" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "active_profile": "engineering",
                                "profiles": {"engineering": {"min_resume_match_score": 65}},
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
                                "board_counts": {"active": 2, "total": 3},
                                "answer_pool": {"total": 10, "auto": 3},
                                "status_counts": {
                                    "DISCOVERED": 10,
                                    "PREFILTER_PASSED": 5,
                                    "AI_FILTER_PASSED": 4,
                                    "TAILORED": 3,
                                    "READY_FOR_REVIEW": 2,
                                },
                                "eligible_counts": {
                                    "prefilter": 10,
                                    "ai_filter": 5,
                                    "tailor": 4,
                                    "batch_apply": 3,
                                    "maintenance": 24,
                                },
                                "action_statuses": {
                                    "initialize": {"color": "green", "reason": "Ready", "prereqs": []},
                                    "discover": {"color": "green", "reason": "Ready", "prereqs": []},
                                    "prefilter": {"color": "green", "reason": "10 eligible", "prereqs": []},
                                    "ai-filter": {"color": "green", "reason": "5 eligible", "prereqs": []},
                                    "tailor": {"color": "green", "reason": "4 eligible", "prereqs": []},
                                    "batch-apply": {"color": "green", "reason": "3 eligible", "prereqs": []},
                                    "maintenance": {"color": "green", "reason": "Ready", "prereqs": []},
                                    "run-pipeline": {"color": "green", "reason": "Ready", "prereqs": []},
                                },
                            }
                        ),
                    )
                    return

                if parsed.path == "/api/sources" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "ats_boards": [{"id": "b1"}, {"id": "b2"}],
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

                if parsed.path in (
                    "/api/ops/discover",
                    "/api/ops/ai-filter",
                    "/api/ops/run-agent",
                    "/api/ops/batch-apply",
                    "/api/ops/maintenance",
                    "/api/jobs/refilter",
                ) and req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    recorded_calls.append((parsed.path, body))
                    if parsed.path == "/api/jobs/refilter":
                        route.fulfill(
                            status=200,
                            headers={"content-type": "application/json"},
                            body=json.dumps({"passed": 2, "rejected": 1}),
                        )
                        return
                    task_name = parsed.path.rsplit("/", 1)[-1]
                    task_poll_state["running"] = True
                    task_poll_state["name"] = task_name
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "message": f"Started {task_name}"}),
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
                route.fulfill(
                    status=resp.status_code,
                    headers=dict(resp.headers),
                    body=resp.content,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Verify all 8 tiles & their settings subtitles (#qa-review-answers removed)
            assert page.locator("#qa-review-answers").count() == 0
            assert page.locator("#quick-actions-strip .quick-action-tile").count() == 8
            assert page.locator("#qa-discover-sub").inner_text().strip() == "All sources (2 boards)"
            assert page.locator("#qa-refilter-sub").inner_text().strip() == "engineering · ≥ 65"
            assert page.locator("#qa-ai-filter-sub").inner_text().strip() == "Batch: 20"
            assert page.locator("#qa-tailor-sub").inner_text().strip() == "Batch: 4"
            assert page.locator("#qa-batch-apply-sub").inner_text().strip() == "Limit: 7 · 2 tabs"
            assert page.locator("#qa-maintenance-sub").inner_text().strip() == "Ghosted: 21d · Keep: 45d"

            # Click Pre-Filter twice (2-click confirmation -> sync POST /api/jobs/refilter)
            page.locator("#qa-refilter .qa-head").click()
            assert "is-confirming" in (page.locator("#qa-refilter").get_attribute("class") or "")
            assert not any(p == "/api/jobs/refilter" for p, _ in recorded_calls)
            page.locator("#qa-refilter .qa-head").click()
            page.wait_for_timeout(100)
            assert any(p == "/api/jobs/refilter" for p, _ in recorded_calls)

            # Click each background task tile twice, verify spinner while running, then finish task
            for tile_id, expected_path, expected_payload in (
                ("#qa-discover", "/api/ops/discover", {"source_mode": "all", "dry_run": False}),
                ("#qa-ai-filter", "/api/ops/ai-filter", {"max_jobs": 20, "dry_run": False}),
                (
                    "#qa-tailor",
                    "/api/ops/run-agent",
                    {"max_jobs": 4, "dry_run": False, "include_unfiltered": False},
                ),
                ("#qa-batch-apply", "/api/ops/batch-apply", {"limit": 7, "parallel_tabs": 2, "dry_run": False}),
                ("#qa-maintenance", "/api/ops/maintenance", {"tasks": ["check_links", "mark_ghosted", "cleanup", "backup"], "dry_run": False}),
            ):
                page.locator(f"{tile_id} .qa-head").click()
                assert "is-confirming" in (page.locator(tile_id).get_attribute("class") or "")
                page.locator(f"{tile_id} .qa-head").click()
                page.wait_for_function(
                    f"() => document.querySelector('{tile_id}')?.classList.contains('is-loading')"
                )
                assert page.locator(f"{tile_id} .quick-action-spinner").is_visible()
                assert page.locator(tile_id).get_attribute("aria-busy") == "true"
                assert (expected_path, expected_payload) in recorded_calls

                # Mark task finished and wait for poll to clear loading state
                task_poll_state["running"] = False
                task_poll_state["name"] = ""
                page.wait_for_function(
                    f"() => !document.querySelector('{tile_id}')?.classList.contains('is-loading')",
                    timeout=5000,
                )
                assert page.locator(f"{tile_id} .quick-action-spinner").is_hidden()

            assert not errors
        finally:
            browser.close()


def test_topbar_quota_bar_thresholds_refresh_and_unavailable(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    quota_state: dict[str, Any] = {
        "payload": {
            "available": True,
            "groups": [
                {"family": "Configured-A", "weekly_pct": 51, "five_hour_pct": 50},
                {"family": "Configured-B", "weekly_pct": 25, "five_hour_pct": 24},
            ],
        }
    }
    refresh_calls: list[int] = []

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
                        body=json.dumps({"notifications": []}),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False}),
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
                    refresh_calls.append(1)
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(quota_state["payload"]),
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

            # Separate quota refresh button intentionally removed; refresh uses #refresh-btn & pr:ai-task-done
            assert page.locator("#topbar-quota-refresh-btn").count() == 0

            # Verify only configured model families render
            pills = page.locator("#topbar-quota-groups .quota-group-pill")
            assert pills.count() == 2
            assert pills.nth(0).locator(".quota-group-name").inner_text().strip() == "Configured-A"
            assert pills.nth(1).locator(".quota-group-name").inner_text().strip() == "Configured-B"

            # Exact color thresholds: >50 green, 25-50 yellow, <25 red (2-line Weekly & 5-Hour bars)
            rows_a = pills.nth(0).locator(".quota-bar-row")
            assert rows_a.count() == 2
            assert rows_a.nth(0).locator(".quota-bar-row-label").inner_text().strip() == "Weekly"
            assert rows_a.nth(0).locator(".quota-bar-pct").inner_text().strip() == "51%"
            assert "quota-green" in (rows_a.nth(0).locator(".quota-bar-fill").get_attribute("class") or "")
            assert rows_a.nth(1).locator(".quota-bar-row-label").inner_text().strip() == "5-Hour"
            assert rows_a.nth(1).locator(".quota-bar-pct").inner_text().strip() == "50%"
            assert "quota-yellow" in (rows_a.nth(1).locator(".quota-bar-fill").get_attribute("class") or "")

            rows_b = pills.nth(1).locator(".quota-bar-row")
            assert rows_b.count() == 2
            assert rows_b.nth(0).locator(".quota-bar-row-label").inner_text().strip() == "Weekly"
            assert rows_b.nth(0).locator(".quota-bar-pct").inner_text().strip() == "25%"
            assert "quota-yellow" in (rows_b.nth(0).locator(".quota-bar-fill").get_attribute("class") or "")
            assert rows_b.nth(1).locator(".quota-bar-row-label").inner_text().strip() == "5-Hour"
            assert rows_b.nth(1).locator(".quota-bar-pct").inner_text().strip() == "24%"
            assert "quota-red" in (rows_b.nth(1).locator(".quota-bar-fill").get_attribute("class") or "")

            # Refresh on pr:ai-task-done event
            quota_state["payload"] = {
                "available": True,
                "groups": [{"family": "Configured-A", "weekly_pct": 88, "five_hour_pct": 12}],
            }
            page.evaluate("() => window.dispatchEvent(new CustomEvent('pr:ai-task-done', { detail: { task: 'tailor' } }))")
            page.wait_for_function(
                "() => document.querySelectorAll('#topbar-quota-groups .quota-group-pill').length === 1"
            )
            assert len(refresh_calls) >= 1
            refreshed = page.locator("#topbar-quota-groups .quota-group-pill").first.locator(".quota-bar-row")
            assert refreshed.nth(0).locator(".quota-bar-pct").inner_text().strip() == "88%"
            assert "quota-green" in (refreshed.nth(0).locator(".quota-bar-fill").get_attribute("class") or "")
            assert refreshed.nth(1).locator(".quota-bar-pct").inner_text().strip() == "12%"
            assert "quota-red" in (refreshed.nth(1).locator(".quota-bar-fill").get_attribute("class") or "")

            # Unavailable agy handled gracefully via #refresh-btn
            before_refresh_count = len(refresh_calls)
            quota_state["payload"] = {"available": False, "message": "agy CLI unavailable"}
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.querySelector('#topbar-quota-groups .quota-muted')?.textContent?.includes('agy CLI unavailable')"
            )
            assert len(refresh_calls) > before_refresh_count
            assert page.locator("#topbar-quota-groups .quota-group-pill").count() == 0
            assert not errors
        finally:
            browser.close()
