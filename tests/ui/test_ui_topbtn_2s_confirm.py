"""Unit and headless Chromium UI tests for:
- Jobs ↑ Top button (.jump-top-btn) inside .scroll-jump-host around #jobs-table-wrap
  (strictly above #jobs-pagination with zero overlap, centered horizontally, smooth scroll to top,
  and verified across all other scrollable lists)
- Quick Actions 2-second confirmation countdown, outside-click immediate cancellation,
  switching confirmation between tiles, and second-click execution within 2s
- Zero external CDN links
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

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"

CDN_HOSTS = (
    "cdn.jsdelivr.net",
    "unpkg.com",
    "cdnjs.cloudflare.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "ajax.googleapis.com",
    "stackpath.bootstrapcdn.com",
    "maxcdn.bootstrapcdn.com",
)

SCROLL_CONTAINERS = (
    ("jobs-table-wrap", "jobs", None),
    ("boards-table-wrap", "boards", '#sources-subtabs-bar [data-sources-subtab="boards"]'),
    ("runs-table-wrap", "boards", '#sources-subtabs-bar [data-sources-subtab="runs"]'),
    ("ops-pipeline-runs-wrap", "operations", None),
    ("vault-list", "vault", None),
)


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
) -> None:
    req = route.request
    parsed = urlsplit(req.url)
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    target = f"{path}{query}"
    method = req.method.upper()

    if method == "GET" and path == "/api/settings":
        route.fulfill(
            status=200,
            content_type="application/json",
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

    if method == "GET" and path == "/api/filters":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "active_profile": "engineering",
                    "profiles": {"engineering": {"min_resume_match_score": 65}},
                }
            ),
        )
        return

    if method == "GET" and path == "/api/summary":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"board_counts": {"active": 2, "total": 3}}),
        )
        return

    if method == "GET" and path == "/api/sources":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ats_boards": [{"id": "b1"}, {"id": "b2"}]}),
        )
        return

    if method == "GET" and path == "/api/ops/tasks/current":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(task_poll_state),
        )
        return

    if method == "GET" and path == "/api/topbar/meta":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": True,
                    "active_boards": 2,
                    "board_names": ["Greenhouse", "Lever"],
                    "unscored_jobs": 4,
                    "tailor_eligible_jobs": 3,
                    "batch_apply_ready": 2,
                    "last_applied_at": "2026-04-08T12:00:00Z",
                    "last_applied_relative": "1h ago",
                    "running_task": {"running": False, "name": ""},
                }
            ),
        )
        return

    if method == "GET" and path == "/api/quota":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "available": False, "buckets": []}),
        )
        return

    if method == "GET" and path == "/api/notifications":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "count": 0, "items": []}),
        )
        return

    if method == "GET" and path == "/api/task/status":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "ok": True,
                    "running": bool(task_poll_state.get("running")),
                    "name": task_poll_state.get("name", ""),
                    "started_at": "2026-04-08T12:00:00Z" if task_poll_state.get("running") else None,
                    "pid": 1234 if task_poll_state.get("running") else None,
                    "returncode": None if task_poll_state.get("running") else 0,
                    "log_tail": [],
                }
            ),
        )
        return

    if method == "POST" and path in {
        "/api/ops/discover",
        "/api/jobs/refilter",
        "/api/ops/run-agent",
        "/api/ops/batch-apply",
        "/api/ops/maintenance",
    }:
        payload: dict[str, Any] = {}
        if req.post_data:
            try:
                payload = json.loads(req.post_data)
            except Exception:
                payload = {"raw": req.post_data}
        recorded_calls.append((path, payload))
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "started": path}),
        )
        return

    headers = {k: v for k, v in req.headers.items() if k.lower() not in {"host", "content-length"}}
    resp = client.request(method, target, content=req.post_data_buffer, headers=headers)
    route.fulfill(
        status=resp.status_code,
        headers=dict(resp.headers),
        body=resp.content,
    )


def test_static_css_js_topbtn_2s_confirm_and_zero_cdn():
    styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    shell_js = (STATIC_DIR / "shell.js").read_text(encoding="utf-8")
    topbar_js = "\n".join(
        (STATIC_DIR / name).read_text(encoding="utf-8")
        for name in ("topbar_widgets.js", "quick_actions.js")
    )
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    # .scroll-jump-host & centered .jump-top-btn CSS
    assert re.search(r"\.scroll-jump-host\s*\{[^}]*position:\s*relative", styles_css, re.S)
    assert re.search(
        r"\.jump-top-btn\s*\{[^}]*left:\s*50%[^}]*transform:\s*translateX\(-50%\)",
        styles_css,
        re.S,
    )
    assert re.search(
        r"\.jump-top-btn:hover\s*\{[^}]*transform:\s*translateX\(-50%\)\s*translateY\(-1px\)",
        styles_css,
        re.S,
    )

    # shell.js wraps scrollEl inside .scroll-jump-host
    assert "scroll-jump-host" in shell_js
    assert "attachScrollJumpTop" in shell_js

    # topbar_widgets.js uses 2000ms confirm timeout and capture-phase outside-click cancel
    assert "2000" in topbar_js
    assert "5000" not in topbar_js
    assert 'closest(".quick-action-tile")' in topbar_js
    assert "clearConfirmState()" in topbar_js

    # Zero external CDN links in static assets
    for content in (index_html, styles_css, app_js, topbar_js):
        for host in CDN_HOSTS:
            assert host not in content, f"Unexpected CDN host {host} found in static assets"
        assert not re.search(r"<script[^>]+src=[\"']https?://", content, re.I)
        assert not re.search(r"<link[^>]+href=[\"']https?://", content, re.I)


def test_jobs_jump_top_btn_wrapped_centered_above_pagination_and_smooth_scrolls(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900})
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

            # Verify #jobs-table-wrap is inside .scroll-jump-host and #jobs-pagination is NOT
            dom_check = page.evaluate(
                """() => {
                    const wrap = document.getElementById('jobs-table-wrap');
                    const host = wrap?.parentElement;
                    const pag = document.getElementById('jobs-pagination');
                    const btn = host?.querySelector(':scope > .jump-top-btn');
                    return {
                        wrapInHost: Boolean(host && host.classList.contains('scroll-jump-host')),
                        pagInHost: Boolean(pag && pag.closest('.scroll-jump-host')),
                        btnInHost: Boolean(btn),
                        btnInitiallyHidden: Boolean(btn && btn.classList.contains('hidden')),
                        btnText: btn ? btn.textContent.trim() : '',
                    };
                }"""
            )
            assert dom_check["wrapInHost"] is True
            assert dom_check["pagInHost"] is False
            assert dom_check["btnInHost"] is True
            assert dom_check["btnInitiallyHidden"] is True
            assert dom_check["btnText"] == "↑ Top"

            # Make #jobs-table-wrap scrollable, populate #jobs-pagination, and scroll past 80px
            page.evaluate(
                """() => {
                    const wrap = document.getElementById('jobs-table-wrap');
                    const tbody = document.getElementById('jobs-tbody');
                    const pag = document.getElementById('jobs-pagination');
                    wrap.style.maxHeight = '160px';
                    let rows = '';
                    for (let i = 0; i < 25; i++) {
                        rows += `<tr><td>Company ${i}</td><td>Role ${i}</td><td>TAILORED</td></tr>`;
                    }
                    tbody.innerHTML = rows;
                    pag.innerHTML = '<span class="jobs-pagination-info">1-25 of 50</span><div class="jobs-pagination-controls"><button class="jobs-page-btn">1</button><button class="jobs-page-btn">2</button></div>';
                    wrap.scrollTop = 220;
                    wrap.dispatchEvent(new Event('scroll'));
                }"""
            )

            btn = page.locator("#jobs-table-card .scroll-jump-host > .jump-top-btn")
            page.wait_for_function(
                "() => { const b = document.querySelector('#jobs-table-card .scroll-jump-host > .jump-top-btn'); return b && !b.classList.contains('hidden'); }"
            )

            def measure_geometry() -> dict[str, float]:
                return page.evaluate(
                    """() => {
                        const wrap = document.getElementById('jobs-table-wrap');
                        const pag = document.getElementById('jobs-pagination');
                        const btnEl = document.querySelector('#jobs-table-card .scroll-jump-host > .jump-top-btn');
                        const wr = wrap.getBoundingClientRect();
                        const pr = pag.getBoundingClientRect();
                        const br = btnEl.getBoundingClientRect();
                        const cs = window.getComputedStyle(btnEl);
                        return {
                            wrapLeft: wr.left,
                            wrapRight: wr.right,
                            wrapCenter: wr.left + wr.width / 2,
                            wrapBottom: wr.bottom,
                            btnLeft: br.left,
                            btnRight: br.right,
                            btnCenter: br.left + br.width / 2,
                            btnTop: br.top,
                            btnBottom: br.bottom,
                            btnWidth: br.width,
                            btnHeight: br.height,
                            pagTop: pr.top,
                            pagBottom: pr.bottom,
                            cssLeft: cs.left,
                        };
                    }"""
                )

            geom = measure_geometry()
            assert geom["btnWidth"] > 0 and geom["btnHeight"] > 0
            assert abs(geom["btnCenter"] - geom["wrapCenter"]) <= 2.5
            # Strictly above #jobs-pagination with zero overlap
            assert geom["btnBottom"] <= geom["pagTop"]
            assert geom["btnBottom"] <= geom["wrapBottom"]

            # Hovering must preserve horizontal centering (translateX(-50%))
            btn.hover()
            hover_geom = measure_geometry()
            assert abs(hover_geom["btnCenter"] - hover_geom["wrapCenter"]) <= 2.5
            assert hover_geom["btnBottom"] <= hover_geom["pagTop"]

            # Clicking smoothly scrolls back to top (scrollTop === 0) and hides button again
            btn.click()
            page.wait_for_function(
                "() => document.getElementById('jobs-table-wrap')?.scrollTop === 0",
                timeout=3000,
            )
            page.wait_for_function(
                "() => document.querySelector('#jobs-table-card .scroll-jump-host > .jump-top-btn')?.classList.contains('hidden')",
                timeout=2000,
            )
            assert not errors
        finally:
            browser.close()


def test_scroll_jump_top_across_all_scrollable_lists(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            for container_id, tab_name, subtab_selector in SCROLL_CONTAINERS:
                page.locator(f'.tab-btn[data-tab="{tab_name}"]').click()
                page.wait_for_selector(f"#tab-{tab_name}.active")
                if subtab_selector:
                    page.locator(subtab_selector).click()
                page.wait_for_selector(f"#{container_id}", state="attached")

                # Populate container with enough content to scroll, scroll down, check centering, click ↑ Top
                scroll_info = page.evaluate(
                    """(cid) => {
                        const el = document.getElementById(cid);
                        el.style.maxHeight = '140px';
                        el.style.overflowY = 'auto';
                        const filler = document.createElement('div');
                        filler.style.height = '600px';
                        filler.style.minHeight = '600px';
                        filler.style.flexShrink = '0';
                        filler.textContent = 'Scrollable test filler';
                        el.appendChild(filler);
                        el.scrollTop = 200;
                        el.dispatchEvent(new Event('scroll'));
                        return {
                            scrollTop: el.scrollTop,
                            scrollHeight: el.scrollHeight,
                            clientHeight: el.clientHeight,
                        };
                    }""",
                    container_id,
                )
                assert scroll_info["scrollTop"] > 80, f"{container_id} did not scroll: {scroll_info}"

                page.wait_for_function(
                    """(cid) => {
                        const el = document.getElementById(cid);
                        const btn = el?.parentElement?.querySelector(':scope > .jump-top-btn');
                        return btn && !btn.classList.contains('hidden');
                    }""",
                    arg=container_id,
                    timeout=5000,
                )

                geom = page.evaluate(
                    """(cid) => {
                        const el = document.getElementById(cid);
                        const host = el.parentElement;
                        const btn = host.querySelector(':scope > .jump-top-btn');
                        const er = el.getBoundingClientRect();
                        const br = btn.getBoundingClientRect();
                        return {
                            isHost: host.classList.contains('scroll-jump-host'),
                            elCenter: er.left + er.width / 2,
                            btnCenter: br.left + br.width / 2,
                            btnBottom: br.bottom,
                            elBottom: er.bottom,
                        };
                    }""",
                    container_id,
                )
                assert geom["isHost"] is True, f"{container_id} not wrapped in .scroll-jump-host"
                assert abs(geom["btnCenter"] - geom["elCenter"]) <= 2.5, f"{container_id} button not centered"
                assert geom["btnBottom"] <= geom["elBottom"], f"{container_id} button overflows bottom"

                page.evaluate(
                    """(cid) => {
                        const el = document.getElementById(cid);
                        el.parentElement.querySelector(':scope > .jump-top-btn').click();
                    }""",
                    container_id,
                )
                page.wait_for_function(
                    "(cid) => document.getElementById(cid)?.scrollTop === 0",
                    arg=container_id,
                    timeout=3000,
                )

            assert not errors
        finally:
            browser.close()


def test_quick_actions_2s_countdown_outside_cancel_switch_and_execute(tmp_path: Path):
    from patchright.sync_api import sync_playwright

    fx = _seed_ui_fixture(tmp_path)
    client = _make_client(fx, tmp_path)
    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    task_poll_state: dict[str, Any] = {"running": False, "name": ""}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: _common_route_handler(
                    route, client, recorded_calls=recorded_calls, task_poll_state=task_poll_state
                ),
            )
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Verify zero external CDN <script>/<link> in live DOM
            external_refs = page.evaluate(
                """() => {
                    const srcs = Array.from(document.querySelectorAll('script[src]')).map(s => s.getAttribute('src') || '');
                    const hrefs = Array.from(document.querySelectorAll('link[href]')).map(l => l.getAttribute('href') || '');
                    return [...srcs, ...hrefs].filter(u => /^https?:\\/\\//i.test(u));
                }"""
            )
            assert external_refs == []

            # 1) Click enters .is-confirming and auto-resets after ~2s (2000ms)
            armed_at = time.monotonic()
            page.locator("#qa-discover").click()
            assert "is-confirming" in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "Click again to confirm"
            assert recorded_calls == []

            page.wait_for_function(
                "() => !document.getElementById('qa-discover')?.classList.contains('is-confirming')",
                timeout=4500,
            )
            elapsed = time.monotonic() - armed_at
            assert 1.5 <= elapsed < 3.5, f"Expected ~2s auto-reset, got {elapsed:.2f}s"
            assert page.locator("#qa-discover-sub").inner_text().strip() == "All sources (2 boards)"
            assert recorded_calls == []

            # 2) Clicking ANYWHERE outside .quick-action-tile immediately cancels before 2s
            for outside_selector in ("#brand-home-btn", "#topbar-quota-bar", '.tab-btn[data-tab="jobs"]'):
                page.locator("#qa-tailor").click()
                assert "is-confirming" in (page.locator("#qa-tailor").get_attribute("class") or "")
                click_at = time.monotonic()
                page.locator(outside_selector).click()
                cancel_elapsed = time.monotonic() - click_at
                assert cancel_elapsed < 1.8, f"Outside click ({outside_selector}) took too long ({cancel_elapsed:.2f}s)"
                assert "is-confirming" not in (page.locator("#qa-tailor").get_attribute("class") or "")
                assert page.locator("#qa-tailor-sub").inner_text().strip() == "Batch: 4"
                assert recorded_calls == []

            # 3) Clicking a different tile moves confirmation to that tile
            page.locator("#qa-discover").click()
            assert "is-confirming" in (page.locator("#qa-discover").get_attribute("class") or "")
            page.locator("#qa-refilter .qa-head").click()
            assert "is-confirming" not in (page.locator("#qa-discover").get_attribute("class") or "")
            assert page.locator("#qa-discover-sub").inner_text().strip() == "All sources (2 boards)"
            assert "is-confirming" in (page.locator("#qa-refilter").get_attribute("class") or "")
            assert page.locator("#qa-refilter-sub").inner_text().strip() == "Click again to confirm"
            assert recorded_calls == []

            # 4) Clicking the same tile within 2s executes it
            with page.expect_response("**/api/jobs/refilter"):
                page.locator("#qa-refilter .qa-head").click()
            assert "is-confirming" not in (page.locator("#qa-refilter").get_attribute("class") or "")
            assert len(recorded_calls) == 1
            assert recorded_calls[0][0] == "/api/jobs/refilter"

            assert not errors
        finally:
            browser.close()
