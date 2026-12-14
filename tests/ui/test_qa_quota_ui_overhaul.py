"""Headless Chromium UI tests for Quick Actions & AI Quota Bar overhaul (T5)."""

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


def test_quick_actions_and_quota_static_structure() -> None:
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    topbar_js = "\n".join(
        (STATIC_DIR / name).read_text(encoding="utf-8")
        for name in ("topbar_widgets.js", "quick_actions.js")
    )
    topbar_css = (STATIC_DIR / "topbar_widgets.css").read_text(encoding="utf-8")

    # Zero external CDN links
    external_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|@import\s+["']?https?://|url\(\s*["']?https?://|cdn\.|unpkg\.com|jsdelivr|fonts\.googleapis\.com""",
        re.IGNORECASE,
    )
    assert not external_re.search(index_html)
    assert not external_re.search(topbar_js)
    assert not external_re.search(topbar_css)

    # Exact 8 tiles in order + 7 arrows
    expected_ids = [
        'id="qa-initialize"',
        'id="qa-discover"',
        'id="qa-refilter"',
        'id="qa-ai-filter"',
        'id="qa-tailor"',
        'id="qa-batch-apply"',
        'id="qa-maintenance"',
        'id="qa-run-pipeline"',
    ]
    positions = [index_html.index(tok) for tok in expected_ids]
    assert positions == sorted(positions)
    assert index_html.count('class="qa-arrow"') == 7
    assert 'class="topbar-quota-section"' in index_html

    # Key CSS classes & JS behaviors present
    for css_tok in (
        ".qa-group-hover",
        ".qa-status-green",
        ".qa-status-yellow",
        ".qa-status-red",
        ".qa-shake",
        ".qa-prereq-highlight",
        ".is-confirming-stop",
        ".quota-bar-track",
        ".quota-bar-fill",
        ".quota-bar-pct",
    ):
        assert css_tok in topbar_css

    for js_tok in (
        "/api/ops/init-workspace",
        "/api/ops/run-whole-pipeline",
        "/api/ops/quick-settings",
        "/cancel",
        "qa-group-hover",
        "qa-shake",
        "qa-prereq-highlight",
        "is-confirming-stop",
        "Click again to stop",
    ):
        assert js_tok in topbar_js


def test_quick_actions_overhaul_and_quota_bars(tmp_path: Path) -> None:
    sync_playwright = pytest.importorskip("patchright.sync_api").sync_playwright
    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    recorded_patches: list[dict[str, Any]] = []
    recorded_posts: list[tuple[str, dict[str, Any]]] = []

    task_poll_state: dict[str, Any] = {
        "running": True,
        "active_tasks": {
            "discover": {"running": True, "action": "discover", "name": "discover"},
            "tailor": {"running": True, "action": "tailor", "name": "tailor"},
        },
    }

    settings_state: dict[str, Any] = {
        "pipeline": {
            "discover_max_new_jobs": 50,
            "discover_max_runtime_sec": 180,
            "prefilter_batch_size": 25,
            "ai_filter_max_jobs": 10,
            "tailor_batch_size": 5,
            "allow_tailor_without_ai_filter": False,
            "maintenance_tasks": ["check_links", "mark_ghosted", "backup"],
        },
        "apply": {"limit": 5, "parallel_tabs": 3},
        "answer_drafting": {"enabled": True},
        "lifecycle": {"ghosted_after_days": 30},
        "maintenance": {"digest_retention_days": 60},
    }

    filters_state: dict[str, Any] = {
        "active_profile": "swe",
        "profiles": {
            "swe": {"min_resume_match_score": 0.3, "min_llm_fit_score": 7},
            "ml": {"min_resume_match_score": 0.4, "min_llm_fit_score": 8},
        },
    }

    summary_state: dict[str, Any] = {
        "status_counts": {
            "DISCOVERED": 10,
            "PREFILTER_PASSED": 5,
            "AI_FILTER_PASSED": 0,
            "TAILORED": 2,
            "READY_FOR_REVIEW": 1,
            "SUBMITTED": 3,
        },
        "eligible_counts": {
            "prefilter": 10,
            "ai_filter": 5,
            "tailor": 0,
            "batch_apply": 3,
            "maintenance": 21,
        },
        "board_counts": {"active": 4, "total": 6},
        "answer_pool_counts": {"total": 2, "auto": 1},
        "action_statuses": {
            "initialize": {"color": "green", "reason": "Workspace ready", "prereqs": []},
            "discover": {"color": "yellow", "reason": "Stale (>3d)", "prereqs": []},
            "prefilter": {"color": "green", "reason": "10 eligible", "prereqs": ["discover"]},
            "ai-filter": {"color": "yellow", "reason": "5 waiting", "prereqs": ["prefilter"]},
            "tailor": {"color": "red", "reason": "0 eligible jobs", "prereqs": ["ai-filter"]},
            "batch-apply": {"color": "green", "reason": "3 eligible", "prereqs": ["tailor"]},
            "maintenance": {"color": "green", "reason": "Up to date", "prereqs": []},
            "run-pipeline": {"color": "green", "reason": "Ready", "prereqs": []},
        },
    }

    quota_state: dict[str, Any] = {
        "available": True,
        "groups": [
            {"family": "Gemini Models", "weekly_pct": 92, "five_hour_pct": 40},
            {"family": "Claude and GPT models", "weekly_pct": 12, "five_hour_pct": 100},
        ],
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        def handle_all(route, req) -> None:
            parsed = urlsplit(req.url)
            if parsed.hostname not in ("127.0.0.1", "localhost"):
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

            if parsed.path == "/api/filters" and req.method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps(filters_state),
                )
                return

            if parsed.path == "/api/summary" and req.method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps(summary_state),
                )
                return

            if parsed.path == "/api/sources" and req.method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ats_boards": [{"id": "b1"}, {"id": "b2"}]}),
                )
                return

            if parsed.path == "/api/ops/quota" and req.method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps(quota_state),
                )
                return

            if parsed.path == "/api/ops/tasks/current" and req.method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps(task_poll_state),
                )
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
                    f_patch = body["filters"]
                    if "active_profile" in f_patch:
                        filters_state["active_profile"] = f_patch["active_profile"]
                    ap = filters_state["active_profile"]
                    if "min_resume_match_score" in f_patch:
                        filters_state["profiles"][ap]["min_resume_match_score"] = f_patch["min_resume_match_score"]
                    if "min_llm_fit_score" in f_patch:
                        filters_state["profiles"][ap]["min_llm_fit_score"] = f_patch["min_llm_fit_score"]
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "settings": settings_state, "filters": filters_state}),
                )
                return

            if parsed.path.startswith("/api/ops/tasks/") and parsed.path.endswith("/cancel") and req.method == "POST":
                recorded_posts.append((parsed.path, {}))
                task_poll_state["active_tasks"].pop("discover", None)
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "cancelled": True, "action": "discover", "message": "Cancelled discover"}),
                )
                return

            if parsed.path == "/api/ops/run-whole-pipeline" and req.method == "POST":
                body = json.loads(req.post_data or "{}")
                recorded_posts.append((parsed.path, body))
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "message": "Started pipeline"}),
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

        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.route("**/*", handle_all)
        page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

        # 1. Dividers (#15)
        dividers = page.evaluate("""() => {
            const qa = document.querySelector('.quick-actions-section');
            const qt = document.querySelector('.topbar-quota-section');
            const qaStyle = getComputedStyle(qa);
            const qtStyle = getComputedStyle(qt);
            return {
                qaTop: parseFloat(qaStyle.borderTopWidth),
                qaBottom: parseFloat(qaStyle.borderBottomWidth),
                qtBottom: parseFloat(qtStyle.borderBottomWidth),
            };
        }""")
        assert dividers["qaTop"] >= 1
        assert dividers["qaBottom"] >= 1
        assert dividers["qtBottom"] >= 1

        # 2. Two-Line AI Quota Health Bars (#14)
        quota_rows = page.locator("#topbar-quota-groups .quota-bar-row")
        assert quota_rows.count() == 4
        assert page.locator("#topbar-quota-groups .quota-bar-fill.quota-green").count() == 2  # 92%, 100%
        assert page.locator("#topbar-quota-groups .quota-bar-fill.quota-yellow").count() == 1  # 40%
        assert page.locator("#topbar-quota-groups .quota-bar-fill.quota-red").count() == 1  # 12%
        pct_positions = page.evaluate("""() => {
            return Array.from(document.querySelectorAll('.quota-bar-pct')).map(el => ({
                text: el.textContent.trim(),
                left: el.style.left,
                rect: el.getBoundingClientRect(),
                wrapRect: el.parentElement.getBoundingClientRect(),
            }));
        }""")
        assert [p["text"] for p in pct_positions] == ["92%", "40%", "12%", "100%"]
        assert [p["left"] for p in pct_positions] == ["92%", "40%", "12%", "100%"]
        for p in pct_positions:
            assert p["rect"]["left"] >= p["wrapRect"]["left"] - 1
            assert p["rect"]["right"] <= p["wrapRect"]["right"] + 1

        # 3. Exact 8 tiles, arrows, AI icons, equal height, and group hover
        tiles = page.locator("#quick-actions-strip .quick-action-tile")
        assert tiles.count() == 8
        expected = [
            ("qa-initialize", "Initialize"),
            ("qa-discover", "Find Jobs"),
            ("qa-refilter", "Pre-Filter"),
            ("qa-ai-filter", "Filter"),
            ("qa-tailor", "Tailor"),
            ("qa-batch-apply", "Apply"),
            ("qa-maintenance", "Maintenance"),
            ("qa-run-pipeline", "Run Whole Pipeline"),
        ]
        for idx, (tid, title) in enumerate(expected):
            assert tiles.nth(idx).get_attribute("id") == tid
            assert tiles.nth(idx).locator(".qa-title").inner_text().strip() == title

        assert page.locator("#quick-actions-strip .qa-arrow").count() == 7
        for tid in ("#qa-ai-filter", "#qa-tailor", "#qa-batch-apply"):
            assert page.locator(f"{tid} svg.qa-ai-icon").count() == 1
        for tid in ("#qa-initialize", "#qa-discover", "#qa-refilter", "#qa-maintenance", "#qa-run-pipeline"):
            assert page.locator(f"{tid} .qa-ai-icon").count() == 0

        heights = page.evaluate("""() => Array.from(document.querySelectorAll('#quick-actions-strip .quick-action-tile')).map(t => t.getBoundingClientRect().height)""")
        assert max(heights) - min(heights) <= 2

        page.locator("#qa-run-pipeline").hover()
        assert page.locator(".quick-action-tile.qa-group-hover").count() == 7
        page.locator("header").hover()
        assert page.locator(".quick-action-tile.qa-group-hover").count() == 0

        # 4. Inline controls: stopPropagation + PATCH /api/ops/quick-settings + Custom input + Profile sync + Maint popover
        page.select_option("#qa-ctl-prefilter-profile", "ml")
        page.wait_for_timeout(100)
        assert page.locator("#qa-refilter").evaluate("el => el.classList.contains('is-confirming')") is False
        assert page.locator("#qa-ctl-aifilter-profile").input_value() == "ml"
        assert any(p.get("filters", {}).get("active_profile") == "ml" for p in recorded_patches)

        # Custom numeric input on Tailor batch size
        page.select_option("#qa-ctl-tailor-batch", "__custom__")
        custom_input = page.locator("#qa-slot-tailor-batch .qa-custom-input")
        assert custom_input.is_visible()
        custom_input.fill("7")
        custom_input.press("Enter")
        page.wait_for_timeout(100)
        assert any(p.get("pipeline", {}).get("tailor_batch_size") == 7 for p in recorded_patches)
        assert page.locator("#qa-ctl-tailor-batch").input_value() == "7"

        # Maintenance multi-select popover
        page.locator("#qa-ctl-maint-btn").click()
        assert page.locator("#qa-ctl-maint-popover").is_visible()
        page.locator('#qa-ctl-maint-popover input[value="health_check"]').check()
        page.wait_for_timeout(100)
        assert "4 selected" in page.locator("#qa-ctl-maint-btn").inner_text()

        # 5. Concurrent loading + conflict toast + 2-click stop
        assert page.locator("#qa-discover").evaluate("el => el.classList.contains('is-loading')")
        assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('is-loading')")
        assert page.locator("#qa-run-pipeline").evaluate("el => el.classList.contains('is-blocked')")
        assert page.locator("#qa-maintenance").evaluate("el => el.classList.contains('is-blocked')")

        # Drain any prior queued notices (e.g. quick-settings saves) so the FIFO bar shows the new error
        for _ in range(10):
            if not page.locator("#action-notice-dismiss").is_visible():
                break
            page.locator("#action-notice-dismiss").click()

        # Click conflicting Maintenance -> error toast
        page.locator("#qa-maintenance").click()
        assert "is-confirming" not in (page.locator("#qa-maintenance").get_attribute("class") or "")
        assert "Cannot start maintenance" in page.locator("#action-notice-message").inner_text()

        # Click running Find Jobs -> 2-click stop
        page.locator("#qa-discover").click()
        assert page.locator("#qa-discover").evaluate("el => el.classList.contains('is-confirming-stop')")
        assert page.locator("#qa-discover-sub").inner_text().strip() == "Click again to stop"
        page.locator("#qa-discover").click()
        page.wait_for_function("() => !document.getElementById('qa-discover')?.classList.contains('is-loading')")
        assert any(path == "/api/ops/tasks/discover/cancel" for path, _ in recorded_posts)

        # 6. Green/Yellow/Red status + Red click shake & prereq highlight
        assert page.locator("#qa-initialize").evaluate("el => el.classList.contains('qa-status-green')")
        assert page.locator("#qa-ai-filter").evaluate("el => el.classList.contains('qa-status-yellow')")
        assert page.locator("#qa-tailor").evaluate("el => el.classList.contains('qa-status-red')")

        # Clear tailor from active_tasks so Tailor is idle & red
        task_poll_state["active_tasks"] = {}
        task_poll_state["running"] = False
        page.wait_for_function("() => !document.getElementById('qa-tailor')?.classList.contains('is-loading')")

        page.evaluate("window.scrollTo(0, 0)")
        page.locator("#qa-tailor .qa-head").click()
        cls_tailor = page.locator("#qa-tailor").get_attribute("class") or ""
        cls_filter = page.locator("#qa-ai-filter").get_attribute("class") or ""
        assert not page_errors, page_errors
        assert "is-confirming" not in cls_tailor, cls_tailor
        assert "qa-shake" in cls_tailor, f"tailor={cls_tailor!r} filter={cls_filter!r}"
        assert "qa-prereq-highlight" in cls_filter, f"tailor={cls_tailor!r} filter={cls_filter!r}"

        # Run Whole Pipeline 2-click confirm -> POST /api/ops/run-whole-pipeline
        page.locator("#qa-run-pipeline").click()
        assert page.locator("#qa-run-pipeline").evaluate("el => el.classList.contains('is-confirming')")
        page.locator("#qa-run-pipeline").click()
        page.wait_for_timeout(150)
        pipe_posts = [b for p, b in recorded_posts if p == "/api/ops/run-whole-pipeline"]
        assert len(pipe_posts) == 1
        assert pipe_posts[0]["tailor_batch_size"] == 7

        browser.close()
