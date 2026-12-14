"""Focused unit and Playwright UI tests for UX-1.1, UX-1.2, UX-1.4, UX-1.5, and UX-2.1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from resume_agent.core import db
from resume_agent.ops import notifications
from tests.ui.test_qa_quota_ui_unit import _base_filters, _base_settings, _base_summary
from tests.ui.test_ui_topbar_quota import _make_client, _seed_ui_fixture


def _fulfill_base_routes(
    route,
    req,
    client,
    *,
    summary_override: dict[str, Any] | None = None,
    quota_override: dict[str, Any] | None = None,
    notifications_override: list[dict[str, Any]] | None = None,
    quick_patch_calls: list[dict[str, Any]] | None = None,
    state_store: dict[str, Any] | None = None,
) -> bool:
    parsed = urlsplit(req.url)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        route.abort()
        return True

    settings_data = state_store["settings"] if state_store else _base_settings()
    filters_data = state_store["filters"] if state_store else _base_filters()
    summary_data = summary_override or (state_store["summary"] if state_store else _base_summary())

    if parsed.path in ("/api/summary", "/api/ops/summary") and req.method == "GET":
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {
                    **summary_data,
                    "settings": settings_data,
                    "filters": filters_data,
                }
            ),
        )
        return True

    if parsed.path == "/api/settings" and req.method == "GET":
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps({"settings": settings_data}),
        )
        return True

    if parsed.path == "/api/filters" and req.method == "GET":
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(filters_data),
        )
        return True

    if parsed.path == "/api/notifications" and req.method == "GET":
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps({"notifications": notifications_override or []}),
        )
        return True

    if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
        payload = quota_override or {"available": True, "ok": True, "default_model": "gemini-2.5-pro", "groups": []}
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(payload),
        )
        return True

    if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps({"running": False, "active_tasks": {}}),
        )
        return True

    if parsed.path == "/api/ops/quick-settings" and req.method == "PATCH":
        patch = json.loads(req.post_data or "{}")
        if quick_patch_calls is not None:
            quick_patch_calls.append(patch)
        if state_store:
            if "pipeline" in patch:
                state_store["settings"]["pipeline"].update(patch["pipeline"])
            if "apply" in patch:
                state_store["settings"]["apply"].update(patch["apply"])
            if "answer_drafting" in patch:
                state_store["settings"]["answer_drafting"].update(patch["answer_drafting"])
        route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {
                    "status": "ok",
                    "settings": settings_data,
                    "filters": filters_data,
                    "summary": summary_data,
                }
            ),
        )
        return True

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
        return True
    route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)
    return True


def test_quota_exhausted_notification_lifecycle_and_profile_hint(tmp_path: Path) -> None:
    """UX-1.1 & UX-1.2: quota_exhausted activates at 0% and auto-clears above 0%; profile_outdated hint."""
    db_path = tmp_path / "app.db"
    db.init_db(db_path)

    # UX-1.2: profile_outdated hint mentions Keyword Filter
    profile_notif = notifications.raise_profile_outdated_notification(db_path)
    assert "Keyword Filter" in profile_notif["hint"]

    # UX-1.1: quota_exhausted activates when 5h or weekly reaches 0%
    triggered = notifications.sync_quota_exhausted_notification(
        db_path,
        quota_data={
            "ok": True,
            "groups": [{"family": "gemini", "five_hour_pct": 0, "weekly_pct": 42}],
        },
    )
    assert triggered is True
    active = notifications.get_active_notifications(db_path, prompts_dir=tmp_path / "prompts")
    quota_rows = [n for n in active if n["key"] == notifications.QUOTA_EXHAUSTED_KEY]
    assert len(quota_rows) == 1
    assert quota_rows[0]["urgency"] == "red"
    assert quota_rows[0]["dismissible"] is False
    assert "5-Hour" in quota_rows[0]["message"]

    # Non-dismissible via dismiss_notification
    with pytest.raises(ValueError):
        notifications.dismiss_notification(db_path, notifications.QUOTA_EXHAUSTED_KEY)

    # Auto-clears once both 5h and weekly recover above 0%
    cleared = notifications.sync_quota_exhausted_notification(
        db_path,
        quota_data={
            "ok": True,
            "groups": [{"family": "gemini", "five_hour_pct": 15, "weekly_pct": 42}],
        },
    )
    assert cleared is False
    active_after = notifications.get_active_notifications(db_path, prompts_dir=tmp_path / "prompts")
    assert all(n["key"] != notifications.QUOTA_EXHAUSTED_KEY for n in active_after)

    # Also triggers on weekly == 0%
    triggered_weekly = notifications.sync_quota_exhausted_notification(
        db_path,
        quota_data={
            "ok": True,
            "groups": [{"family": "gemini", "five_hour_pct": 80, "weekly_pct": 0}],
        },
    )
    assert triggered_weekly is True
    active_weekly = notifications.get_active_notifications(db_path, prompts_dir=tmp_path / "prompts")
    quota_weekly = [n for n in active_weekly if n["key"] == notifications.QUOTA_EXHAUSTED_KEY]
    assert len(quota_weekly) == 1
    assert "Weekly" in quota_weekly[0]["message"]


def test_ux_header_layout_responsive_quota_and_labels(tmp_path: Path) -> None:
    """UX-1.1, UX-1.2, UX-2.1: 2-row slim header, Row 1 order, responsive quota collapse + popover, labels, no #qa-initialize."""
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    quota_payload = {
        "available": True,
        "ok": True,
        "default_model": "gemini-2.5-pro",
        "groups": [
            {
                "family": "gemini",
                "label": "Gemini Models",
                "weekly_pct": 68,
                "weekly_resets": "2026-12-20T00:00:00Z",
                "five_hour_pct": 85,
                "five_hour_resets": "2026-12-14T22:00:00Z",
            }
        ],
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(
                "**/*",
                lambda route, req: _fulfill_base_routes(
                    route, req, client, quota_override=quota_payload
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # UX-1.1: No 8-box KPI strip
            assert page.locator("#tile-active-boards").count() == 0
            assert page.locator(".kpi-strip, .kpi-grid").count() == 0

            # UX-2.1: #qa-initialize is absent; 7 Quick Action tiles present
            assert page.locator("#qa-initialize").count() == 0
            assert page.locator("#quick-actions-strip .quick-action-tile").count() == 7

            # UX-1.2: Tile & nav labels
            assert page.locator("#qa-refilter .qa-title").inner_text().strip() == "Keyword Filter"
            assert page.locator("#qa-ai-filter .qa-title").inner_text().strip() == "AI Filter"
            assert page.locator('button.tab-btn[data-tab="vault"]').inner_text().strip() == "Form Responses"

            # UX-1.1: Row 1 right-aligned order [AI Quota] [Notifications] [Theme & Refresh]
            boxes = page.evaluate(
                """() => {
                    const q = document.getElementById('topbar-quota-bar')?.getBoundingClientRect();
                    const n = document.getElementById('notif-widget-wrap')?.getBoundingClientRect();
                    const a = document.querySelector('.topbar-actions')?.getBoundingClientRect();
                    return { q, n, a };
                }"""
            )
            assert boxes["q"] and boxes["n"] and boxes["a"]
            assert boxes["q"]["x"] < boxes["n"]["x"] < boxes["a"]["x"]

            # Desktop (>= 1440px): full bars visible, compact readout hidden
            assert page.locator("#topbar-quota-groups .quota-bars-stack").is_visible()
            assert not page.locator("#topbar-quota-groups .quota-compact-readout").is_visible()

            # UX-1.1: Responsive collapse at <= 1200px -> compact percentage-only readout + full detail popover
            page.set_viewport_size({"width": 1200, "height": 900})
            page.wait_for_timeout(100)
            assert not page.locator("#topbar-quota-groups .quota-bars-stack").is_visible()
            compact = page.locator("#topbar-quota-groups .quota-compact-readout")
            assert compact.is_visible()
            compact_text = compact.inner_text()
            assert "Wk:68%" in compact_text
            assert "5h:85%" in compact_text

            # Click #topbar-quota-bar -> opens #topbar-quota-popover with full detail
            assert page.locator("#topbar-quota-popover").is_hidden()
            page.locator("#topbar-quota-bar").click()
            assert page.locator("#topbar-quota-popover").is_visible()
            popover_text = page.locator("#topbar-quota-popover").inner_text()
            assert "gemini-2.5-pro" in popover_text.lower()
            assert "5-Hour" in popover_text
            assert "Weekly" in popover_text

            assert not page_errors
        finally:
            browser.close()


def test_split_button_popovers_blocked_toast_and_multi_notif_popover(tmp_path: Path) -> None:
    """UX-1.1, UX-1.4, UX-1.5: split-button popover saves via PATCH, blocked tile shows error toast, multi-alert popover shows all alerts."""
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    state_store: dict[str, Any] = {
        "settings": _base_settings(),
        "filters": _base_filters(),
        "summary": _base_summary(),
    }
    state_store["summary"]["action_statuses"]["tailor"] = {
        "color": "red",
        "reason": "Run AI Filter first (0 eligible jobs).",
        "prereqs": ["ai-filter"],
    }
    quick_patch_calls: list[dict[str, Any]] = []
    multi_notifs = [
        {
            "key": "profile_outdated",
            "urgency": "red",
            "title": "Profile Updated",
            "message": "Your profile changed.",
            "hint": "Run Keyword Filter to clear",
            "target_tab": "jobs",
            "dismissible": False,
        },
        {
            "key": "custom_ai_instructions",
            "urgency": "yellow",
            "title": "Custom AI Instructions Active",
            "message": "You have modified AI instructions.",
            "hint": "Click to view",
            "target_tab": "settings",
            "target_subtab": "ai-prompts",
            "dismissible": True,
        },
    ]

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(
                "**/*",
                lambda route, req: _fulfill_base_routes(
                    route,
                    req,
                    client,
                    notifications_override=multi_notifs,
                    quick_patch_calls=quick_patch_calls,
                    state_store=state_store,
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # UX-1.5: Clicking Row 1 Notification pill when multiple alerts are active opens #notif-popover with ALL alerts
            assert page.locator("#tile-notifications-badge").inner_text().strip() == "+1"
            assert page.locator("#notif-popover").is_hidden()
            page.locator("#tile-notifications").click()
            assert page.locator("#notif-popover").is_visible()
            items = page.locator("#notif-popover .notif-popover-item")
            assert items.count() == 2
            popover_text = page.locator("#notif-popover").inner_text()
            assert "Profile Updated" in popover_text
            assert "Custom AI Instructions Active" in popover_text

            # Close notif popover before testing quick actions
            page.locator("#tile-notifications").click()
            assert page.locator("#notif-popover").is_hidden()

            # UX-1.1: Split-button settings popover opens via .qa-settings-btn and saves via PATCH /api/ops/quick-settings
            assert page.locator("#qa-tailor .qa-controls-popover").is_hidden()
            page.locator("#qa-tailor .qa-settings-btn").click()
            assert page.locator("#qa-tailor .qa-controls-popover").is_visible()
            page.locator("#qa-ctl-tailor-batch").select_option("5")
            page.wait_for_function(
                "() => document.querySelector('#action-notice-bar')?.textContent?.includes('Settings saved to settings.yaml')"
            )
            assert any(p.get("pipeline", {}).get("max_tailor_per_run") == 5 for p in quick_patch_calls)
            page.locator("#action-notice-dismiss").click()

            # UX-1.4: Clicking a red/blocked Quick Action tile triggers red error toast in #action-notice-bar
            assert "qa-status-red" in (page.locator("#qa-tailor").get_attribute("class") or "")
            page.locator("#qa-tailor .qa-head").click()
            page.wait_for_function(
                "() => document.querySelector('#action-notice-bar')?.textContent?.includes('Run AI Filter first')"
            )
            notice_classes = (page.locator("#action-notice-bar").get_attribute("class") or "").split()
            assert "error" in notice_classes

            assert not page_errors
        finally:
            browser.close()
