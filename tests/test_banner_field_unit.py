from __future__ import annotations

import json
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest
import uvicorn

from tests.test_ui_profile_latex import _make_app, _seed_profile_fx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _with_browser_page(
    tmp_path: Path,
    fn: Callable[[Any], None],
    *,
    route_handler: Callable[[Any], None] | None = None,
) -> None:
    patchright_sync = pytest.importorskip("patchright.sync_api")

    fx = _seed_profile_fx(tmp_path)
    app = _make_app(fx, tmp_path)
    port = _find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "Dashboard test server did not start"

    try:
        with patchright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(f"{msg.type}: {msg.text}")
                if msg.type == "error"
                else None,
            )

            if route_handler is not None:
                page.route("**/api/resume-bank**", route_handler)

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            assert not page_errors, f"Page errors on load: {page_errors}"
            assert not console_errors, f"Console errors on load: {console_errors}"

            fn(page)

            assert not page_errors, f"Uncaught page errors: {page_errors}"
            assert not console_errors, f"Console errors: {console_errors}"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_zero_external_cdn_links_across_all_dashboard_static_assets() -> None:
    forbidden_re = re.compile(
        r"(cdn\.|unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com"
        r"|fonts\.googleapis\.com|fonts\.gstatic\.com"
        r"|<script[^>]+src=[\"']https?://"
        r"|<link[^>]+href=[\"']https?://"
        r"|url\([\"']?https?://)",
        re.IGNORECASE,
    )
    static_files = sorted(
        p for p in STATIC_DIR.rglob("*") if p.is_file() and p.suffix.lower() in {".html", ".js", ".css"}
    )
    assert static_files, "Expected dashboard static assets to exist"
    for asset in static_files:
        content = asset.read_text(encoding="utf-8")
        match = forbidden_re.search(content)
        assert match is None, f"Found external CDN/URL reference in {asset.name}: {match.group(0)}"


def test_no_floating_toast_or_scattered_banners_in_static_assets() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    styles_css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    filters_js = (STATIC_DIR / "filters_tab.js").read_text(encoding="utf-8")
    profile_js = (STATIC_DIR / "profile_tab.js").read_text(encoding="utf-8")
    ops_js = (STATIC_DIR / "operations_tab.js").read_text(encoding="utf-8")

    # Persistent global action notice bar placed directly after #topbar-quota-bar and before #tab-home
    quota_idx = html.index('id="topbar-quota-bar"')
    notice_idx = html.index('id="action-notice-bar"')
    tab_home_idx = html.index('id="tab-home"')
    assert quota_idx < notice_idx < tab_home_idx

    for removed_id in (
        "toast",
        "toast-message",
        "toast-dismiss-btn",
        "rb-status-banner",
        "rb-status-banner-text",
        "rb-status-banner-dismiss",
        "ap-status-banner",
        "ap-dismiss-banner-btn",
        "danger-zone-status-msg",
        "ops-action-status-msg",
    ):
        assert f'id="{removed_id}"' not in html
        assert f'"{removed_id}"' not in app_js
        assert f"#{removed_id}" not in styles_css

    # No 5500ms auto-hide timeout or .toast floating styles
    assert "5500" not in app_js
    assert ".toast {" not in styles_css
    assert ".rb-status-banner" not in styles_css

    # Scattered inline banner state/helpers removed from sub-modules
    for forbidden in ("bannerError", "bannerSuccess", "clearBanner"):
        assert forbidden not in filters_js
    for forbidden in ("setBanner", "renderBanner", "ap-status-banner"):
        assert forbidden not in profile_js
    assert "ops-action-status-msg" not in ops_js
    assert "setActionStatus" not in ops_js


def test_action_notice_bar_single_message_persistence_and_dismiss_e2e(tmp_path: Path) -> None:
    def check(page: Any) -> None:
        # 1. Verify exact DOM placement: #topbar-quota-bar -> #action-notice-bar -> #tab-home
        placement = page.evaluate(
            """() => {
                const quota = document.getElementById('topbar-quota-bar');
                const quotaSection = quota.closest('.topbar-quota-section') || quota;
                const notice = document.getElementById('action-notice-bar');
                const home = document.getElementById('tab-home');
                const main = document.querySelector('main.container');
                return {
                    sameParent: quotaSection.parentElement === main && notice.parentElement === main && home.parentElement === main,
                    quotaNextIsNotice: quotaSection.nextElementSibling === notice,
                    noticeNextIsHome: notice.nextElementSibling === home,
                    quotaBottom: quota.getBoundingClientRect().bottom,
                    noticeTop: notice.getBoundingClientRect().top,
                    noticeBottom: notice.getBoundingClientRect().bottom,
                    homeTop: home.getBoundingClientRect().top,
                };
            }"""
        )
        assert placement["sameParent"]
        assert placement["quotaNextIsNotice"]
        assert placement["noticeNextIsHome"]
        assert placement["noticeTop"] >= placement["quotaBottom"] - 1
        assert placement["homeTop"] >= placement["noticeBottom"] - 1

        # 2. Verify zero removed toast/banner elements exist anywhere in DOM across tabs
        for tab in ("home", "filters", "resume-bank", "operations"):
            if tab == "home":
                page.click("#brand-home-btn")
            else:
                page.click(f'button.tab-btn[data-tab="{tab}"]')
            page.wait_for_selector(f"#tab-{tab}.active")
            if tab == "resume-bank":
                page.click('.rb-subtab-btn[data-rb-subtab="app-profile"]')
                page.wait_for_selector("#rb-panel-app-profile.active")
            for removed_sel in (
                "#toast",
                "#toast-message",
                "#toast-dismiss-btn",
                "#rb-status-banner",
                "#ap-status-banner",
                "#danger-zone-status-msg",
                "#ops-action-status-msg",
            ):
                assert page.locator(removed_sel).count() == 0, f"Unexpected {removed_sel} on tab {tab}"

        # 3. Spy on main-world window.setTimeout and test showToast kinds, replacement, persistence, and dismiss
        page.evaluate(
            """() => {
                const s = document.createElement('script');
                s.textContent = `
                    window.__toastTimers = 0;
                    const __origSetTimeout = window.setTimeout.bind(window);
                    window.setTimeout = function(fn, ms, ...args) {
                        if (ms >= 1000) window.__toastTimers += 1;
                        return __origSetTimeout(fn, ms, ...args);
                    };
                    window.__callShowToast = (m, k) => window.PauseResume.showToast(m, k);
                `;
                document.head.appendChild(s);
                s.remove();
            }"""
        )

        def call_show_toast(msg: str, kind: str) -> None:
            page.evaluate(
                """([m, k]) => {
                    const s = document.createElement('script');
                    s.textContent = `window.__callShowToast(${JSON.stringify(m)}, ${JSON.stringify(k)});`;
                    document.head.appendChild(s);
                    s.remove();
                }""",
                [msg, kind],
            )

        for msg, kind, expected_cls in (
            ("First info notice", "info", "info"),
            ("Second warn notice", "warn", "warn"),
            ("Third success notice", "success", "success"),
            ("Fourth error notice", "error", "error"),
            ("Fallback kind notice", "unknown-kind", "info"),
        ):
            call_show_toast(msg, kind)
            bar_cls = page.locator("#action-notice-bar").get_attribute("class") or ""
            assert f"action-notice-bar {expected_cls}" == bar_cls
            assert "is-empty" not in bar_cls
            assert page.locator("#action-notice-message").inner_text() == msg
            assert page.locator("#action-notice-dismiss").is_visible()
            # Strictly one message span inside #action-notice-bar
            assert page.locator("#action-notice-bar .notify-text").count() == 1

        # Verify no long auto-hide timer was scheduled and message persists
        assert page.evaluate(
            """() => {
                const el = document.createElement('div');
                const s = document.createElement('script');
                s.textContent = 'document.body.dataset.__toastTimers = String(window.__toastTimers);';
                document.head.appendChild(s);
                s.remove();
                return Number(document.body.dataset.__toastTimers || '-1');
            }"""
        ) == 0
        page.wait_for_timeout(450)
        assert page.locator("#action-notice-message").inner_text() == "Fallback kind notice"

        # 4. Dismiss clears only when #action-notice-dismiss is clicked
        page.click("#action-notice-dismiss")
        assert page.locator("#action-notice-message").inner_text() == ""
        assert (page.locator("#action-notice-bar").get_attribute("class") or "") == "action-notice-bar is-empty"
        assert not page.locator("#action-notice-dismiss").is_visible()

        # 5. Empty message resets to is-empty
        call_show_toast("Temporary", "info")
        assert page.locator("#action-notice-dismiss").is_visible()
        call_show_toast("", "info")
        assert (page.locator("#action-notice-bar").get_attribute("class") or "") == "action-notice-bar is-empty"
        assert not page.locator("#action-notice-dismiss").is_visible()

        # 6. Real UI action on Application Profile routes through #action-notice-bar
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#tab-resume-bank.active")
        page.click('.rb-subtab-btn[data-rb-subtab="app-profile"]')
        page.wait_for_selector("#rb-panel-app-profile.active")
        page.click("#ap-save-btn")
        page.wait_for_function(
            "() => (document.getElementById('action-notice-message')?.textContent || '').includes('Application profile saved')"
        )
        assert page.locator("#ap-status-banner").count() == 0
        assert "success" in (page.locator("#action-notice-bar").get_attribute("class") or "")

    _with_browser_page(tmp_path, check)


def test_latex_editor_attach_inherits_preexisting_rb_field_error(tmp_path: Path) -> None:
    le_js = (STATIC_DIR / "latex_editor.js").read_text(encoding="utf-8")

    def check(page: Any) -> None:
        # Patchright evaluates scripts in an isolated world; load LatexEditor there.
        page.evaluate(le_js)
        result = page.evaluate(
            """() => {
                const host = document.createElement('div');
                const inp = document.createElement('input');
                inp.type = 'text';
                inp.value = 'Example Corp';
                inp.className = 'rb-field-error';
                inp.title = 'Pre-mount overflow';
                inp.dataset.rbSubtab = 'experience';
                inp.dataset.rbEntryId = 'exp_1';
                inp.dataset.rbField = 'company';
                host.appendChild(inp);
                document.body.appendChild(host);

                window.LatexEditor.attach(inp, { inline: true });
                const root = host.querySelector('.le-root');
                const rich = root.querySelector('.le-rich-surface');
                const out = {
                    hasWrap: root.classList.contains('le-wrap'),
                    hasRoot: root.classList.contains('le-root'),
                    hasError: root.classList.contains('rb-field-error'),
                    rootTitle: root.title,
                    richTitle: rich ? rich.title : '',
                };
                host.remove();
                return out;
            }"""
        )
        assert result["hasWrap"]
        assert result["hasRoot"]
        assert result["hasError"]
        assert result["rootTitle"] == "Pre-mount overflow"
        assert result["richTitle"] == "Pre-mount overflow"

    _with_browser_page(tmp_path, check)


def test_profile_field_and_subtab_highlights_all_7_subtabs_and_clear_on_save_e2e(tmp_path: Path) -> None:
    sample_issues = [
        {"subtab": "header", "kind": "line_overflow", "entry_id": None, "field": "full_name", "detail": "Header name overflow"},
        {"subtab": "header", "kind": "line_overflow", "entry_id": None, "field": "contact_items", "detail": "Header contacts overflow"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "company", "detail": "Exp company overflow"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "title", "detail": "Exp title overflow"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "dates", "detail": "Exp dates overflow"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "location", "detail": "Exp location overflow"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "bullets", "bullet_id": "exp_example_etl", "detail": "Exp bullet overflow"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "institution", "detail": "Edu institution overflow"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "degree", "detail": "Edu degree overflow"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "notes", "detail": "Edu notes overflow"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_test_1", "field": "title", "detail": "Pub title overflow"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_test_1", "field": "authors", "detail": "Pub authors overflow"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_test_1", "field": "venue", "detail": "Pub venue overflow"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_test_1", "field": "format", "detail": "Pub format overflow"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_test_1", "field": "notes", "detail": "Pub notes overflow"},
        {"subtab": "skills", "kind": "line_overflow", "entry_id": "languages", "field": "skills", "detail": "Skills overflow"},
        {"subtab": "projects", "kind": "line_overflow", "entry_id": "proj_distributed_log_analyzer", "field": "name", "detail": "Proj name overflow"},
        {"subtab": "projects", "kind": "line_overflow", "entry_id": "proj_distributed_log_analyzer", "field": "dates", "detail": "Proj dates overflow"},
        {"subtab": "projects", "kind": "line_overflow", "entry_id": "proj_distributed_log_analyzer", "field": "bullets", "detail": "Proj bullets overflow"},
        {"subtab": "template", "kind": "compile_error", "entry_id": None, "field": "content", "detail": "Template compile error"},
    ]
    issues_state = {"active": True}

    def handle_resume_bank(route: Any) -> None:
        req = route.request
        if req.method == "GET":
            resp = route.fetch()
            data = resp.json()
            data["publications"] = [
                {
                    "id": "pub_test_1",
                    "title": "Test Paper",
                    "authors": "A. Researcher",
                    "venue": "ICML",
                    "year": 2025,
                    "format": "Conference",
                    "notes": "Oral",
                    "pinned": False,
                    "required": False,
                    "tags": [],
                }
            ]
            data["layout_check"] = {
                "ok": not issues_state["active"],
                "issues": sample_issues if issues_state["active"] else [],
            }
            route.fulfill(
                status=resp.status,
                headers={"content-type": "application/json"},
                body=json.dumps(data),
            )
            return
        if req.method == "PUT" and req.url.endswith("/api/resume-bank/all"):
            issues_state["active"] = False
            resp = route.fetch()
            data = resp.json()
            data["layout_check"] = {"ok": True, "issues": []}
            route.fulfill(
                status=resp.status,
                headers={"content-type": "application/json"},
                body=json.dumps(data),
            )
            return
        route.continue_()

    def assert_le_field_highlighted(page: Any, target_selector: str, expected_detail: str) -> None:
        info = page.evaluate(
            """(sel) => {
                const target = document.querySelector(sel);
                if (!target) return { found: false };
                const root = target.closest('.le-root');
                if (!root) return { found: true, hasRoot: false };
                const rich = root.querySelector('.le-rich-surface');
                const msgEl = root.querySelector(':scope > .rb-field-error-msg');
                const visual = root.classList.contains('le-inline') && rich ? rich : root;
                return {
                    found: true,
                    hasRoot: true,
                    hasError: root.classList.contains('rb-field-error'),
                    rootTitle: root.title || '',
                    richTitle: rich ? (rich.title || '') : '',
                    msgText: msgEl ? msgEl.textContent : '',
                    borderColor: getComputedStyle(visual).borderTopColor,
                };
            }""",
            target_selector,
        )
        assert info["found"], f"Missing target element: {target_selector}"
        assert info["hasRoot"], f"Target not wrapped in .le-root: {target_selector}"
        assert info["hasError"], f"Missing .rb-field-error on .le-root for {target_selector}"
        assert expected_detail in info["rootTitle"]
        assert expected_detail in info["richTitle"]
        assert expected_detail in info["msgText"]
        assert info["borderColor"] != "", f"Expected computed border color on {target_selector}"

    def check(page: Any) -> None:
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_function("() => (document.getElementById('rb-full-name')?.value || '').length > 0")

        # All 7 Profile subtab buttons have .rb-subtab-has-error
        for subtab in ("header", "experience", "education", "publications", "skills", "projects", "template"):
            btn = page.locator(f'.rb-subtab-btn[data-rb-subtab="{subtab}"]')
            assert "rb-subtab-has-error" in (btn.get_attribute("class") or ""), f"Missing .rb-subtab-has-error on {subtab}"
            assert (btn.get_attribute("title") or "").strip() != ""

        # Header
        assert_le_field_highlighted(page, '#rb-full-name', "Header name overflow")
        assert "rb-field-error" in (page.locator("#rb-contact-items-list").get_attribute("class") or "")

        # Experience
        page.click('.rb-subtab-btn[data-rb-subtab="experience"]')
        page.wait_for_selector("#rb-panel-experience.active")
        for field, detail in (
            ("company", "Exp company overflow"),
            ("title", "Exp title overflow"),
            ("dates", "Exp dates overflow"),
            ("location", "Exp location overflow"),
            ("bullets", "Exp bullet overflow"),
        ):
            assert_le_field_highlighted(page, f'#rb-panel-experience [data-rb-field="{field}"]', detail)

        # Education
        page.click('.rb-subtab-btn[data-rb-subtab="education"]')
        page.wait_for_selector("#rb-panel-education.active")
        for field, detail in (
            ("institution", "Edu institution overflow"),
            ("degree", "Edu degree overflow"),
            ("notes", "Edu notes overflow"),
        ):
            assert_le_field_highlighted(page, f'#rb-panel-education [data-rb-field="{field}"]', detail)

        # Publications (including title, authors, venue, format, notes)
        page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        for field, detail in (
            ("title", "Pub title overflow"),
            ("authors", "Pub authors overflow"),
            ("venue", "Pub venue overflow"),
            ("format", "Pub format overflow"),
            ("notes", "Pub notes overflow"),
        ):
            assert_le_field_highlighted(page, f'#rb-panel-publications [data-rb-field="{field}"]', detail)

        # Skills
        page.click('.rb-subtab-btn[data-rb-subtab="skills"]')
        page.wait_for_selector("#rb-panel-skills.active")
        assert page.locator("#rb-panel-skills .rb-field-error").count() >= 1

        # Projects
        page.click('.rb-subtab-btn[data-rb-subtab="projects"]')
        page.wait_for_selector("#rb-panel-projects.active")
        for field, detail in (
            ("name", "Proj name overflow"),
            ("dates", "Proj dates overflow"),
            ("bullets", "Proj bullets overflow"),
        ):
            assert_le_field_highlighted(page, f'#rb-panel-projects [data-rb-field="{field}"]', detail)

        # Template
        page.click('.rb-subtab-btn[data-rb-subtab="template"]')
        page.wait_for_selector("#rb-panel-template.active")
        assert_le_field_highlighted(page, '#rb-panel-template [data-rb-field="content"]', "Template compile error")

        # Save clears BOTH subtab and field red highlights immediately
        issues_state["active"] = False
        page.click("#rb-save-template-btn")
        page.wait_for_function("() => document.querySelectorAll('.rb-subtab-has-error').length === 0")
        assert page.locator("#tab-resume-bank .rb-field-error").count() == 0
        assert page.locator("#tab-resume-bank .rb-field-error-msg").count() == 0
        assert "Profile saved" in page.locator("#action-notice-message").inner_text()

    _with_browser_page(tmp_path, check, route_handler=handle_resume_bank)
