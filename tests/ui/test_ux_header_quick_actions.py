"""Focused unit and Playwright UI tests for UX-1.1, UX-1.2, UX-1.4, UX-1.5, and UX-2.1."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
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
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    quota_payload = {
        "available": True,
        "ok": True,
        "default_model": "gemini-2.5-pro",
        "groups": [
            {
                "family": "gemini",
                "label": "Gemini Models",
                "weekly_pct": 68,
                "weekly_resets": (now_utc + timedelta(days=5)).isoformat(),
                "five_hour_pct": 85,
                "five_hour_resets": (now_utc + timedelta(hours=3)).isoformat(),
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

            # Item 1 & Item 6: Quota pill shows provider name ("gemini") not full slug, and both Quota & Notifs have chevron icons
            assert page.locator("#topbar-quota-groups .quota-group-name").inner_text().strip() == "gemini"
            assert page.locator("#topbar-quota-bar svg.topbar-chevron-icon").count() == 1
            assert page.locator("#tile-notifications svg.topbar-chevron-icon").count() == 1

            # Desktop (>= 1440px): full bars visible, compact readout hidden
            assert page.locator("#topbar-quota-groups .quota-bars-stack").is_visible()
            assert not page.locator("#topbar-quota-groups .quota-compact-readout").is_visible()

            # UX-1.1 + Item 4: Responsive collapse at <= 1200px -> "AI" label stays visible + SVG icons replace Wk/5h
            page.set_viewport_size({"width": 1200, "height": 900})
            page.wait_for_timeout(100)
            assert not page.locator("#topbar-quota-groups .quota-bars-stack").is_visible()
            assert page.locator("#topbar-quota-bar .quota-bar-label").is_visible()
            assert page.locator("#topbar-quota-bar .quota-bar-label").inner_text().strip() == "AI"
            compact = page.locator("#topbar-quota-groups .quota-compact-readout")
            assert compact.is_visible()
            assert compact.locator("svg.quota-icon-weekly").count() == 1
            assert compact.locator("svg.quota-icon-5h").count() == 1
            compact_text = compact.inner_text()
            assert "68%" in compact_text
            assert "85%" in compact_text
            assert "Wk" not in compact_text
            assert "5h" not in compact_text

            # Item 5 & Item 7: Click #topbar-quota-bar -> opens #topbar-quota-popover with relative reset time and width >= bar width
            assert page.locator("#topbar-quota-popover").is_hidden()
            bar_box = page.locator("#topbar-quota-bar").bounding_box()
            page.locator("#topbar-quota-bar").click()
            assert page.locator("#topbar-quota-popover").is_visible()
            pop_box = page.locator("#topbar-quota-popover").bounding_box()
            assert bar_box and pop_box
            assert pop_box["width"] >= bar_box["width"] - 1
            popover_text = page.locator("#topbar-quota-popover").inner_text()
            assert "gemini-2.5-pro" in popover_text.lower()
            assert "5-Hour" in popover_text
            assert "Weekly" in popover_text
            assert "Resets in 3 hours" in popover_text
            assert "Resets in 5 days" in popover_text
            assert not re.search(r"\d{4}-\d{2}-\d{2}T", popover_text)  # No raw ISO timestamp

            # Item 2: Header stays strictly on one horizontal line across smaller screen widths
            for vp_w in (1024, 768, 600):
                page.set_viewport_size({"width": vp_w, "height": 900})
                page.wait_for_timeout(120)
                row_metrics = page.evaluate(
                    """() => {
                        const inner = document.querySelector('.topbar-inner');
                        const items = [
                            document.getElementById('brand-home-btn'),
                            document.querySelector('.tabs'),
                            document.getElementById('topbar-quota-bar'),
                            document.getElementById('tile-notifications'),
                            document.getElementById('topbar-settings-btn'),
                            document.getElementById('theme-toggle-btn'),
                            document.getElementById('refresh-btn'),
                        ].filter(Boolean);
                        const rects = items.map(el => el.getBoundingClientRect());
                        const minTop = Math.min(...rects.map(r => r.top));
                        const maxBottom = Math.max(...rects.map(r => r.bottom));
                        return {
                            flexWrap: getComputedStyle(inner).flexWrap,
                            innerHeight: inner.getBoundingClientRect().height,
                            spanHeight: maxBottom - minTop,
                            scrollOverflow: inner.scrollWidth > window.innerWidth + 2,
                        };
                    }"""
                )
                assert row_metrics["flexWrap"] == "nowrap"
                assert row_metrics["spanHeight"] <= 46, f"Header wrapped at {vp_w}px: {row_metrics}"
                assert not row_metrics["scrollOverflow"], f"Header overflowed at {vp_w}px: {row_metrics}"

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


def test_single_notif_popover_pulse_qa_settings_hover_tooltips_and_dark_ai_icon(tmp_path: Path) -> None:
    """Items 3, 8, 9, 10, 14, 15, 20, 21, 24: notifications pulse/click tiles, QA layout/hover/settings/tooltips, dark AI sparkle contrast."""
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3, hours=1)).replace(microsecond=0).isoformat()
    two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).isoformat()
    state_store: dict[str, Any] = {
        "settings": _base_settings(),
        "filters": _base_filters(),
        "summary": _base_summary(),
    }
    state_store["settings"]["pipeline"].update(
        {
            "ingested_cache_ttl_days": 14,
            "status_stale_days": 3,
            "fit_batch_size": 10,
            "run_stale_check_before_tailor": True,
            "allow_multi_page_resume": False,
            "max_resume_pages": 2,
            "run_answer_drafting": True,
        }
    )
    state_store["settings"]["answer_drafting"].update(
        {"forbid_em_dashes": True, "max_words_default": 120, "similarity_reuse_threshold": 0.88}
    )
    state_store["settings"]["lifecycle"] = {
        "stale_review_days": 7,
        "followup_after_days": 10,
        "ghosted_after_days": 30,
    }
    state_store["settings"]["maintenance"].update(
        {"backup_keep_count": 14, "screenshot_retention_days": 30, "digest_retention_days": 60}
    )
    state_store["summary"]["action_statuses"] = {
        "discover": {"color": "green", "reason": "Ran recently and succeeded.", "last_run_at": two_hours_ago, "prereqs": []},
        "prefilter": {"color": "yellow", "reason": "1 eligible job(s) waiting (>= 20).", "last_run_at": three_days_ago, "prereqs": ["discover"]},
        "ai-filter": {"color": "green", "reason": "Ran recently; 5 job(s) waiting (< 20).", "last_run_at": two_hours_ago, "prereqs": ["prefilter"]},
        "tailor": {"color": "yellow", "reason": "Never run yet.", "prereqs": ["ai-filter"]},
        "batch-apply": {"color": "green", "reason": "2 eligible job(s) waiting (<=20).", "last_run_at": two_hours_ago, "prereqs": ["tailor"]},
        "maintenance": {"color": "green", "reason": "Last run was 3d ago (>= 3d).", "last_run_at": three_days_ago, "prereqs": []},
        "run-pipeline": {"color": "yellow", "reason": "Never run yet.", "prereqs": []},
    }
    notifs_box: list[dict[str, Any]] = [
        {
            "key": "profile_outdated",
            "urgency": "red",
            "title": "Profile Updated",
            "message": "Your profile changed. Run Keyword Filter to update.",
            "hint": "Run Keyword Filter to clear",
            "target_tab": "jobs",
            "dismissible": False,
        }
    ]
    quick_patch_calls: list[dict[str, Any]] = []
    full_settings_puts: list[dict[str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle(route, req) -> None:
                parsed = urlsplit(req.url)
                if parsed.path == "/api/notifications" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"notifications": notifs_box}),
                    )
                    return
                if parsed.path == "/api/settings" and req.method == "PUT":
                    body = json.loads(req.post_data or "{}")
                    full_settings_puts.append(body)
                    state_store["settings"] = body
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": state_store["settings"]}),
                    )
                    return
                _fulfill_base_routes(
                    route,
                    req,
                    client,
                    notifications_override=notifs_box,
                    quick_patch_calls=quick_patch_calls,
                    state_store=state_store,
                )

            page.route("**/*", handle)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Item 15: Pulse is active when new notification appears, clears on mouseover, re-pulses when new notif arrives
            assert "notif-pulse" in (page.locator("#tile-notifications").get_attribute("class") or "")
            page.locator("#tile-notifications").hover()
            page.wait_for_function(
                "() => !document.getElementById('tile-notifications')?.classList.contains('notif-pulse')"
            )
            # Refresh with same notification -> stays cleared
            page.locator("#refresh-btn").click()
            page.wait_for_timeout(120)
            assert "notif-pulse" not in (page.locator("#tile-notifications").get_attribute("class") or "")
            # Add a new notification -> pulse returns
            notifs_box.append(
                {
                    "key": "custom_ai_instructions",
                    "urgency": "yellow",
                    "title": "Custom AI Instructions Active",
                    "message": "Review Settings -> AI Settings.",
                    "target_tab": "settings",
                    "target_subtab": "ai-prompts",
                    "dismissible": True,
                }
            )
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notif-pulse')"
            )

            # Reset to 1 notification and test Item 3 + Item 14: clicking single notif opens popover with clickable tile
            notifs_box.pop()
            page.locator("#refresh-btn").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications-badge')?.classList.contains('hidden')"
            )
            page.locator("#tile-notifications").click()
            assert page.locator("#notif-popover").is_visible()
            assert "Run Keyword Filter to update." in page.locator("#notif-popover").inner_text()
            tile_item = page.locator("#notif-popover .notif-popover-item-clickable").first
            assert tile_item.get_attribute("role") == "button"
            tile_item.click()
            page.wait_for_selector("#tab-jobs.active")
            assert page.locator("#notif-popover").is_hidden()

            # Item 8: Single-line QA subtitles without horizontal truncation on desktop
            sub_info = page.evaluate(
                """() => Array.from(document.querySelectorAll('.quick-action-tile .qa-subtitle, .quick-action-tile .qa-eligible')).map(el => ({
                    id: el.id,
                    text: el.textContent.trim(),
                    scrollW: el.scrollWidth,
                    clientW: el.clientWidth,
                    height: el.getBoundingClientRect().height,
                }))"""
            )
            for item in sub_info:
                assert item["scrollW"] <= item["clientW"] + 2, f"Truncated text in #{item['id']}: {item}"
                assert item["height"] <= 22, f"Wrapped line in #{item['id']}: {item}"

            # Item 9: Hovering .qa-settings-btn highlights its outline distinctly
            page.locator("#qa-discover .qa-settings-btn").hover()
            btn_after = page.evaluate(
                """() => {
                    const btn = document.querySelector('#qa-discover .qa-settings-btn');
                    return {
                        outlineStyle: getComputedStyle(btn).outlineStyle,
                        outlineWidth: parseFloat(getComputedStyle(btn).outlineWidth),
                    };
                }"""
            )
            assert btn_after["outlineStyle"] != "none" and btn_after["outlineWidth"] >= 1

            # Item 20 & Item 21: Dynamic relative hover text + singular/plural + no (s) or (<=20)
            titles = {
                tid: page.locator(f"#{tid}").get_attribute("title") or ""
                for tid in ("qa-discover", "qa-refilter", "qa-ai-filter", "qa-tailor", "qa-batch-apply", "qa-maintenance")
            }
            assert "Last ran 2 hours ago" in titles["qa-discover"]
            assert "Ran recently and succeeded" not in titles["qa-discover"]
            assert "1 eligible job waiting" in titles["qa-refilter"]
            assert "(s)" not in titles["qa-refilter"]
            assert "5 jobs waiting" in titles["qa-ai-filter"]
            assert "< 20" not in titles["qa-ai-filter"]
            assert "Never run" in titles["qa-tailor"]
            assert "2 eligible jobs waiting" in titles["qa-batch-apply"]
            assert "<=20" not in titles["qa-batch-apply"]
            assert "Last ran 3 days ago" in titles["qa-maintenance"]

            # Item 10: Expanded QA dropdown settings save pipeline/apply/answer_drafting and lifecycle/maintenance
            page.locator("#qa-tailor .qa-settings-btn").click()
            page.select_option("#qa-ctl-tailor-multi-page", "true")
            page.wait_for_function("() => !document.getElementById('qa-ctl-tailor-max-pages')?.disabled")
            assert any(p.get("pipeline", {}).get("allow_multi_page_resume") is True for p in quick_patch_calls)

            page.locator("#qa-maintenance .qa-settings-btn").click()
            page.select_option("#qa-ctl-maint-ghosted-days", "45")
            page.wait_for_function("() => document.getElementById('qa-maintenance-sub')?.textContent?.includes('Ghosted: 45d')")
            assert any(s.get("lifecycle", {}).get("ghosted_after_days") == 45 for s in full_settings_puts)

            # Item 24: AI sparkle icon contrast in dark theme is nearly white
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            sparkle_rgb = page.evaluate(
                """() => {
                    const icon = document.querySelector('.ai-sparkle-icon');
                    return getComputedStyle(icon).color;
                }"""
            )
            assert sparkle_rgb == "rgb(244, 247, 251)"

            assert not page_errors
        finally:
            browser.close()


def test_split_dropdown_hover_animation_isolated_and_tailor_empty_tooltip_plain_copy(
    tmp_path: Path,
) -> None:
    """Dropdown hover animates only .qa-settings-btn consistently with tile hover; empty tooltips/blockers have zero DB/LLM terms."""
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    state_store: dict[str, Any] = {
        "settings": _base_settings(),
        "filters": _base_filters(),
        "summary": _base_summary(),
    }
    state_store["summary"]["action_statuses"] = {
        "discover": {"color": "red", "reason": "No active job boards configured.", "prereqs": []},
        "prefilter": {"color": "red", "reason": "No discovered jobs to pre-filter. Run Discover first.", "prereqs": ["discover"]},
        "ai-filter": {"color": "red", "reason": "No PREFILTER_PASSED jobs available. Run Pre-Filter first.", "prereqs": ["prefilter"]},
        "tailor": {"color": "red", "reason": "No AI_FILTER_PASSED or PREFILTER_PASSED jobs available for tailoring.", "prereqs": ["ai-filter"]},
        "batch-apply": {"color": "green", "reason": "No LLM jobs waiting.", "prereqs": []},
        "maintenance": {"color": "green", "reason": "No active jobs for maintenance.", "prereqs": []},
        "run-pipeline": {"color": "red", "reason": "No active job boards configured.", "prereqs": []},
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.route(
                "**/*",
                lambda route, req: _fulfill_base_routes(route, req, client, state_store=state_store),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # 1) Whole-tile hover on non-blocked green tile (#qa-batch-apply .qa-main) animates the tile, not the dropdown button
            page.locator("#qa-batch-apply .qa-main").hover()
            page.wait_for_timeout(180)
            tile_hover = page.evaluate(
                """() => {
                    const tile = document.querySelector('#qa-batch-apply');
                    const btn = document.querySelector('#qa-batch-apply .qa-settings-btn');
                    return {
                        tileTransform: getComputedStyle(tile).transform,
                        tileTransition: getComputedStyle(tile).transitionDuration,
                        btnTransform: getComputedStyle(btn).transform,
                    };
                }"""
            )
            assert tile_hover["tileTransform"] != "none"
            assert tile_hover["btnTransform"] == "none"

            # 2) Dropdown hover (#qa-batch-apply .qa-settings-btn) animates ONLY the dropdown piece consistently (translateY(-1px) + shadow + 150ms)
            page.locator("#qa-batch-apply .qa-settings-btn").hover()
            page.wait_for_timeout(180)
            btn_hover = page.evaluate(
                """() => {
                    const tile = document.querySelector('#qa-batch-apply');
                    const btn = document.querySelector('#qa-batch-apply .qa-settings-btn');
                    return {
                        tileTransform: getComputedStyle(tile).transform,
                        btnTransform: getComputedStyle(btn).transform,
                        btnBoxShadow: getComputedStyle(btn).boxShadow,
                        btnTransition: getComputedStyle(btn).transitionDuration,
                        btnOutlineStyle: getComputedStyle(btn).outlineStyle,
                    };
                }"""
            )
            assert btn_hover["tileTransform"] == "none"
            assert btn_hover["btnTransform"] != "none"
            assert btn_hover["btnBoxShadow"] != "none"
            assert "0.15s" in btn_hover["btnTransition"]
            assert btn_hover["btnOutlineStyle"] != "none"

            # 3) All action tile tooltips & Tailor red-blocker toast sanitize DB/LLM terms
            assert page.locator("#qa-tailor").get_attribute("title") == "No eligible jobs"
            assert page.locator("#qa-ai-filter").get_attribute("title") == "No eligible jobs. Run Keyword Filter first."
            assert page.locator("#qa-refilter").get_attribute("title") == "No eligible jobs. Run Find Jobs first."
            assert "LLM" not in (page.locator("#qa-batch-apply").get_attribute("title") or "").upper()

            for tid in (
                "qa-discover",
                "qa-refilter",
                "qa-ai-filter",
                "qa-tailor",
                "qa-batch-apply",
                "qa-maintenance",
                "qa-run-pipeline",
            ):
                tip = page.locator(f"#{tid}").get_attribute("title") or ""
                for forbidden in ("AI_FILTER_PASSED", "PREFILTER_PASSED", "DISCOVERED", "TAILORED", "LLM"):
                    assert forbidden not in tip.upper(), f"Forbidden {forbidden!r} in #{tid} title: {tip!r}"

            # Clicking red Tailor tile shows sanitized blocker toast
            page.locator("#qa-tailor .qa-main").click()
            page.wait_for_function(
                "() => document.querySelector('#action-notice-message')?.textContent?.includes('No eligible jobs')"
            )
            notice_text = page.locator("#action-notice-message").inner_text()
            assert "AI_FILTER_PASSED" not in notice_text
            assert "PREFILTER_PASSED" not in notice_text

            assert not page_errors
        finally:
            browser.close()
