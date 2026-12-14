"""Unit and headless Chromium UI tests for the 6-tile Quick Actions section,
2-click 2-second confirmation, concurrency lock, and zero external CDN hygiene.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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


def _common_route_handler(
    route,
    client: TestClient,
    *,
    recorded_calls: list[tuple[str, dict[str, Any]]],
    task_poll_state: dict[str, Any],
    refilter_delay_s: float = 0.0,
) -> None:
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
            body=json.dumps({"ats_boards": [{"id": "b1"}, {"id": "b2"}]}),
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
        "/api/ops/run-agent",
        "/api/ops/batch-apply",
        "/api/ops/maintenance",
        "/api/jobs/refilter",
    ) and req.method == "POST":
        body = json.loads(req.post_data or "{}")
        recorded_calls.append((parsed.path, body))
        if parsed.path == "/api/jobs/refilter":
            if refilter_delay_s > 0:
                time.sleep(refilter_delay_s)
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


def test_quick_actions_structure_five_tiles_section_header_and_zero_cdn(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    topbar_css = (STATIC_DIR / "topbar_widgets.css").read_text(encoding="utf-8")
    topbar_js = (STATIC_DIR / "topbar_widgets.js").read_text(encoding="utf-8")

    # Static checks: #qa-review-answers completely removed, section & header present
    assert "qa-review-answers" not in index_html
    assert "qa-review-answers" not in topbar_js
    assert 'class="quick-actions-section"' in index_html
    assert 'class="quick-actions-header">Quick Actions<' in index_html
    assert ".quick-actions-section" in topbar_css
    assert ".quick-actions-header" in topbar_css

    # Zero external CDN links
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

    # Headless Chromium DOM & layout check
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
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            assert page.locator("#qa-review-answers").count() == 0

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
            actual = [
                (
                    tiles.nth(i).get_attribute("id"),
                    tiles.nth(i).locator(".qa-title").inner_text().strip(),
                )
                for i in range(tiles.count())
            ]
            assert actual == expected

            section = page.locator(".quick-actions-section")
            header = section.locator(".quick-actions-header")
            assert section.count() == 1
            assert header.is_visible()
            assert header.text_content().strip() == "Quick Actions"
            assert section.locator("#quick-actions-strip").count() == 1

            styles = page.evaluate(
                """() => {
                    const sec = document.querySelector('.quick-actions-section');
                    const cs = sec ? window.getComputedStyle(sec) : null;
                    return cs ? {
                        borderTopWidth: parseFloat(cs.borderTopWidth),
                        marginTop: parseFloat(cs.marginTop),
                        paddingTop: parseFloat(cs.paddingTop),
                    } : null;
                }"""
            )
            assert styles is not None
            assert styles["borderTopWidth"] >= 1
            assert styles["marginTop"] > 0
            assert styles["paddingTop"] > 0
            assert not errors
        finally:
            browser.close()


def test_quick_actions_two_click_confirm_switch_and_2s_auto_revert(tmp_path: Path):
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
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # 1) First click enters .is-confirming without triggering backend call
            page.locator("#qa-discover").click()
            assert "is-confirming" in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "Click again to confirm"
            assert recorded_calls == []

            # 2) Switching tiles moves confirmation and restores previous tile's subtitle
            page.locator("#qa-tailor").click()
            assert "is-confirming" not in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "All sources (2 boards)"
            assert "is-confirming" in (page.locator("#qa-tailor").get_attribute("class") or "")
            assert page.locator("#qa-tailor-sub").inner_text().strip() == "Click again to confirm"
            assert recorded_calls == []

            # 3) Auto-revert after 2 seconds
            armed_at = time.monotonic()
            page.wait_for_function(
                "() => !document.getElementById('qa-tailor')?.classList.contains('is-confirming')",
                timeout=5000,
            )
            elapsed = time.monotonic() - armed_at
            assert 1.5 <= elapsed < 3.5, f"Confirmation reverted in unexpected time ({elapsed:.2f}s)"
            assert page.locator("#qa-tailor-sub").inner_text().strip() == "Batch: 4"
            assert recorded_calls == []

            # 4) Second click within 2s executes the task
            page.locator("#qa-batch-apply").click()
            assert "is-confirming" in (page.locator("#qa-batch-apply").get_attribute("class") or "")
            assert recorded_calls == []

            page.locator("#qa-batch-apply").click()
            page.wait_for_function(
                "() => document.getElementById('qa-batch-apply')?.classList.contains('is-loading')"
            )
            assert "is-confirming" not in (page.locator("#qa-batch-apply").get_attribute("class") or "")
            assert recorded_calls == [
                ("/api/ops/batch-apply", {"limit": 7, "parallel_tabs": 2, "dry_run": False})
            ]

            task_poll_state["running"] = False
            task_poll_state["name"] = ""
            page.wait_for_function(
                "() => !document.getElementById('qa-batch-apply')?.classList.contains('is-loading')",
                timeout=5000,
            )
            assert page.locator("#qa-batch-apply-sub").inner_text().strip() == "Limit: 7 · 2 tabs"
            assert not errors
        finally:
            browser.close()


def test_quick_actions_concurrency_lock_blocks_and_shows_error_toast(tmp_path: Path):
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
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Start Discover (2 clicks)
            page.locator("#qa-discover .qa-head").click()
            page.locator("#qa-discover .qa-head").click()
            page.wait_for_function(
                "() => document.getElementById('qa-discover')?.classList.contains('is-loading')"
            )
            assert page.locator("#qa-discover .quick-action-spinner").is_visible()
            assert len(recorded_calls) == 1

            # Conflicting tiles (#qa-maintenance, #qa-run-pipeline) must be .is-blocked
            for other_id in ("#qa-maintenance", "#qa-run-pipeline"):
                assert "is-blocked" in (page.locator(other_id).get_attribute("class") or "")
                assert page.locator(f"{other_id} .quick-action-spinner").is_hidden()

            # Non-conflicting tiles (#qa-refilter, #qa-ai-filter, #qa-tailor, #qa-batch-apply) are NOT blocked
            for compat_id in ("#qa-refilter", "#qa-ai-filter", "#qa-tailor", "#qa-batch-apply"):
                assert "is-blocked" not in (page.locator(compat_id).get_attribute("class") or "")

            # Clicking any conflicting tile (even twice) must NOT start a task, must NOT arm confirmation,
            # must display an error toast, and must preserve #qa-discover's spinner.
            for other_id in ("#qa-maintenance", "#qa-run-pipeline"):
                while page.locator("#action-notice-dismiss").is_visible():
                    page.click("#action-notice-dismiss")
                page.locator(f"{other_id} .qa-head").click()
                page.locator(f"{other_id} .qa-head").click()
                assert page.locator(".quick-action-tile.is-confirming").count() == 0
                assert len(recorded_calls) == 1

                notice = page.locator("#action-notice-bar")
                assert notice.is_visible()
                assert "error" in (notice.get_attribute("class") or "")
                assert "while discover is running" in notice.inner_text().lower()

                assert "is-loading" in (page.locator("#qa-discover").get_attribute("class") or "")
                assert page.locator("#qa-discover .quick-action-spinner").is_visible()

            # Clicking the running tile itself once arms 2-click stop (.is-confirming-stop) without starting another task
            page.locator("#qa-discover .qa-head").click()
            assert len(recorded_calls) == 1
            assert page.locator(".quick-action-tile.is-confirming").count() == 0
            assert "is-confirming-stop" in (page.locator("#qa-discover").get_attribute("class") or "")

            # Finish task -> lock releases and tiles can execute again
            task_poll_state["running"] = False
            task_poll_state["name"] = ""
            page.wait_for_function(
                "() => !document.getElementById('qa-discover')?.classList.contains('is-loading')",
                timeout=5000,
            )
            assert page.locator(".quick-action-tile.is-blocked").count() == 0

            page.locator("#qa-refilter .qa-head").click()
            assert "is-confirming" in (page.locator("#qa-refilter").get_attribute("class") or "")
            page.locator("#qa-refilter .qa-head").click()
            page.wait_for_timeout(150)
            assert any(path == "/api/jobs/refilter" for path, _ in recorded_calls)
            assert not errors
        finally:
            browser.close()


def test_quick_actions_sync_refilter_lock_prevents_concurrent_clicks(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}
    held_refilter_routes: list[Any] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route):
                req = route.request
                parsed = urlsplit(req.url)
                if parsed.path == "/api/jobs/refilter" and req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    recorded_calls.append((parsed.path, body))
                    held_refilter_routes.append(route)
                    return
                _common_route_handler(
                    route,
                    client,
                    recorded_calls=recorded_calls,
                    task_poll_state=task_poll_state,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Arm and trigger sync refilter (route is held in-flight)
            page.locator("#qa-refilter .qa-head").click()
            page.locator("#qa-refilter .qa-head").click()
            page.wait_for_function(
                "() => document.getElementById('qa-refilter')?.classList.contains('is-loading')"
            )
            assert len(held_refilter_routes) == 1
            assert page.locator("#qa-refilter .quick-action-spinner").is_visible()
            assert "is-blocked" in (page.locator("#qa-maintenance").get_attribute("class") or "")
            assert "is-blocked" in (page.locator("#qa-run-pipeline").get_attribute("class") or "")

            # Clicking #qa-maintenance while refilter is in-flight must not arm or call backend
            while page.locator("#action-notice-dismiss").is_visible():
                page.click("#action-notice-dismiss")
            page.locator("#qa-maintenance .qa-head").click()
            assert page.locator(".quick-action-tile.is-confirming").count() == 0
            assert len(recorded_calls) == 1
            assert "error" in (page.locator("#action-notice-bar").get_attribute("class") or "")
            assert page.locator("#qa-refilter .quick-action-spinner").is_visible()

            # Fulfill held refilter route and wait for lock to release
            held_refilter_routes[0].fulfill(
                status=200,
                headers={"content-type": "application/json"},
                body=json.dumps({"passed": 2, "rejected": 1}),
            )
            page.wait_for_function(
                "() => !document.getElementById('qa-refilter')?.classList.contains('is-loading')",
                timeout=5000,
            )
            assert page.locator(".quick-action-tile.is-blocked").count() == 0
            assert not errors
        finally:
            browser.close()


def test_quick_actions_outside_click_cancels_confirm_immediately(tmp_path: Path):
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
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Arm #qa-discover
            page.locator("#qa-discover").click()
            assert "is-confirming" in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "Click again to confirm"

            # Click outside any .quick-action-tile (e.g. header brand)
            page.locator("#brand-home-btn").click()
            assert "is-confirming" not in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "All sources (2 boards)"
            assert recorded_calls == []

            # Re-arm and click another outside element (e.g. a tab button)
            page.locator("#qa-refilter .qa-head").click()
            assert "is-confirming" in (page.locator("#qa-refilter").get_attribute("class") or "")
            page.locator('.tab-btn[data-tab="jobs"]').click()
            assert "is-confirming" not in (page.locator("#qa-refilter").get_attribute("class") or "")
            assert recorded_calls == []
            assert not errors
        finally:
            browser.close()


def test_scroll_jump_top_button_placement_and_pagination_no_overlap(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.locator('.tab-btn[data-tab="jobs"]').click()
            page.wait_for_selector("#tab-jobs.active")

            # Verify all 5 scrollable containers are wrapped in .scroll-jump-host
            # and #jobs-pagination is NOT inside .scroll-jump-host
            host_check = page.evaluate(
                """() => {
                    const ids = ['jobs-table-wrap', 'vault-list', 'boards-table-wrap', 'runs-table-wrap', 'pipeline-runs-wrap'];
                    const wrapped = ids.every(id => {
                        const el = document.getElementById(id);
                        return el && el.parentElement && el.parentElement.classList.contains('scroll-jump-host');
                    });
                    const pag = document.getElementById('jobs-pagination');
                    const pagOutsideHost = pag && !pag.closest('.scroll-jump-host');
                    return { wrapped, pagOutsideHost };
                }"""
            )
            assert host_check["wrapped"] is True
            assert host_check["pagOutsideHost"] is True

            # Force #jobs-table-wrap to be scrollable and populate #jobs-pagination
            page.evaluate(
                """() => {
                    const wrap = document.getElementById('jobs-table-wrap');
                    const tbody = document.getElementById('jobs-tbody');
                    const pag = document.getElementById('jobs-pagination');
                    wrap.style.maxHeight = '140px';
                    let rows = '';
                    for (let i = 0; i < 20; i++) {
                        rows += `<tr><td>Company ${i}</td><td>Role ${i}</td><td>TAILORED</td></tr>`;
                    }
                    tbody.innerHTML = rows;
                    pag.innerHTML = '<span class="jobs-pagination-info">1-20 of 40</span><div class="jobs-pagination-controls"><button class="jobs-page-btn">1</button><button class="jobs-page-btn">2</button></div>';
                    wrap.scrollTop = 180;
                    wrap.dispatchEvent(new Event('scroll'));
                }"""
            )

            btn = page.locator("#jobs-table-card .scroll-jump-host .jump-top-btn")
            page.wait_for_function(
                "() => { const b = document.querySelector('#jobs-table-card .jump-top-btn'); return b && !b.classList.contains('hidden'); }"
            )

            geom = page.evaluate(
                """() => {
                    const wrap = document.getElementById('jobs-table-wrap');
                    const pag = document.getElementById('jobs-pagination');
                    const btn = document.querySelector('#jobs-table-card .scroll-jump-host .jump-top-btn');
                    const wr = wrap.getBoundingClientRect();
                    const pr = pag.getBoundingClientRect();
                    const br = btn.getBoundingClientRect();
                    return {
                        wrapCenter: wr.left + wr.width / 2,
                        btnCenter: br.left + br.width / 2,
                        btnBottom: br.bottom,
                        wrapBottom: wr.bottom,
                        pagTop: pr.top,
                    };
                }"""
            )
            assert abs(geom["btnCenter"] - geom["wrapCenter"]) <= 2.5
            assert geom["btnBottom"] <= geom["pagTop"]
            assert geom["btnBottom"] <= geom["wrapBottom"]

            # Click jump-top button and verify it scrolls back to top
            btn.click()
            page.wait_for_function(
                "() => document.getElementById('jobs-table-wrap')?.scrollTop === 0",
                timeout=3000,
            )
            assert not errors
        finally:
            browser.close()
