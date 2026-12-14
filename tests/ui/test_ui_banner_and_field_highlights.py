from __future__ import annotations

import json
import re
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from tests.ui.test_ui_profile_latex import _make_app, _seed_profile_fx


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_static_global_banner_and_no_floating_toast(tmp_path: Path) -> None:
    fx = _seed_profile_fx(tmp_path)
    app = _make_app(fx, tmp_path)
    from fastapi.testclient import TestClient

    client = TestClient(app)
    html = client.get("/").text
    assert 'id="action-notice-bar"' in html
    assert 'id="action-notice-message"' in html
    assert 'id="action-notice-dismiss"' in html
    for removed_id in (
        'id="toast"',
        'id="toast-message"',
        'id="toast-dismiss-btn"',
        'id="rb-status-banner"',
        'id="danger-zone-status-msg"',
        'id="ops-action-status-msg"',
    ):
        assert removed_id not in html

    common_js = client.get("/static/common.js").text
    app_js = client.get("/static/app.js").text
    assert "5500" not in common_js
    assert "5500" not in app_js
    assert re.search(r"function\s+showToast\b", common_js) is not None
    assert "action-notice-bar" in common_js


def test_global_action_notice_bar_and_profile_field_highlights_e2e(tmp_path: Path) -> None:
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

    sample_issues = [
        {"subtab": "header", "kind": "line_overflow", "entry_id": None, "field": "full_name", "detail": "Name too wide"},
        {"subtab": "header", "kind": "line_overflow", "entry_id": None, "field": "contact_items", "detail": "Contacts too wide"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "company", "detail": "Company too wide"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "title", "detail": "Title too wide"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "dates", "detail": "Dates too wide"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "location", "detail": "Location too wide"},
        {"subtab": "experience", "kind": "line_overflow", "entry_id": "exp_example_corp", "field": "bullets", "bullet_id": "exp_example_etl", "detail": "Bullet too wide"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "institution", "detail": "Institution too wide"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "degree", "detail": "Degree too wide"},
        {"subtab": "education", "kind": "line_overflow", "entry_id": "edu_bs_cs", "field": "notes", "detail": "Notes too wide"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_distributed_cache_2025", "field": "title", "detail": "Pub title too wide"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_distributed_cache_2025", "field": "authors", "detail": "Pub authors too wide"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_distributed_cache_2025", "field": "venue", "detail": "Pub venue too wide"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_distributed_cache_2025", "field": "format", "detail": "Pub format too wide"},
        {"subtab": "publications", "kind": "line_overflow", "entry_id": "pub_distributed_cache_2025", "field": "notes", "detail": "Pub notes too wide"},
        {"subtab": "skills", "kind": "line_overflow", "entry_id": "languages", "field": "skills", "detail": "Skills line too wide"},
        {"subtab": "projects", "kind": "line_overflow", "entry_id": "proj_distributed_log_analyzer", "field": "name", "detail": "Project name too wide"},
        {"subtab": "template", "kind": "compile_error", "entry_id": None, "field": "content", "detail": "Template syntax error"},
    ]

    try:
        with patchright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(f"{msg.type}: {msg.text}") if msg.type == "error" else None)

            issues_state = {"active": True}

            def handle_resume_bank(route):
                req = route.request
                if req.method == "GET":
                    resp = route.fetch()
                    data = resp.json()
                    if not data.get("publications"):
                        data["publications"] = [
                            {
                                "id": "pub_distributed_cache_2025",
                                "title": "Paper Title",
                                "authors": "A. Author",
                                "venue": "NeurIPS",
                                "year": 2025,
                                "format": "Conference",
                                "notes": "Spotlight",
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

            page.route("**/api/resume-bank**", handle_resume_bank)
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            assert not page_errors, f"Page errors on load: {page_errors}"
            assert not console_errors, f"Console errors on load: {console_errors}"

            # 1. Verify #action-notice-bar position: below #topbar-quota-bar and above #tab-home
            positions = page.evaluate(
                """() => {
                    const quota = document.getElementById('topbar-quota-bar').getBoundingClientRect();
                    const notice = document.getElementById('action-notice-bar').getBoundingClientRect();
                    const home = document.getElementById('tab-home').getBoundingClientRect();
                    return {
                        quotaBottom: quota.bottom,
                        noticeTop: notice.top,
                        noticeBottom: notice.bottom,
                        homeTop: home.top,
                    };
                }"""
            )
            assert positions["noticeTop"] >= positions["quotaBottom"] - 1
            assert positions["homeTop"] >= positions["noticeBottom"] - 1
            assert "is-empty" in (page.locator("#action-notice-bar").get_attribute("class") or "")

            # 2. Switch to Profile tab and verify subtab + field red highlights across all 7 subtabs
            page.click('button.tab-btn[data-tab="resume-bank"]')
            page.wait_for_selector("#rb-panel-header.active")
            page.wait_for_function("() => (document.getElementById('rb-full-name')?.value || '').length > 0")

            # Verify error notice in #action-notice-bar via real UI action (empty template save)
            page.click('.rb-subtab-btn[data-rb-subtab="template"]')
            page.wait_for_selector("#rb-panel-template.active")
            orig_tpl = page.locator("#rb-template-editor").input_value()
            page.fill("#rb-template-editor", "")
            page.click("#rb-save-template-btn")
            assert "error" in (page.locator("#action-notice-bar").get_attribute("class") or "")
            assert "template.tex cannot be empty" in page.locator("#action-notice-message").inner_text()
            assert page.locator("#action-notice-dismiss").is_visible()

            # Wait briefly and confirm it does not auto-clear; then dismiss via x button
            page.wait_for_timeout(300)
            assert "template.tex cannot be empty" in page.locator("#action-notice-message").inner_text()
            page.click("#action-notice-dismiss")
            assert "is-empty" in (page.locator("#action-notice-bar").get_attribute("class") or "")
            assert page.locator("#action-notice-message").inner_text() == ""
            assert not page.locator("#action-notice-dismiss").is_visible()
            page.fill("#rb-template-editor", orig_tpl)

            # Switch back to header to check all subtabs and fields
            page.click('.rb-subtab-btn[data-rb-subtab="header"]')
            page.wait_for_selector("#rb-panel-header.active")

            for subtab in ("header", "experience", "education", "publications", "skills", "projects", "template"):
                btn = page.locator(f'.rb-subtab-btn[data-rb-subtab="{subtab}"]')
                assert "rb-subtab-has-error" in (btn.get_attribute("class") or ""), f"Missing subtab error on {subtab}"

            # Header fields
            assert "rb-field-error" in (page.locator("#rb-full-name").locator("xpath=ancestor::div[contains(@class,'le-root')]").get_attribute("class") or "")
            assert "rb-field-error" in (page.locator("#rb-contact-items-list").get_attribute("class") or "")

            # Experience fields
            page.click('.rb-subtab-btn[data-rb-subtab="experience"]')
            page.wait_for_selector("#rb-panel-experience.active")
            for field in ("company", "title", "dates", "location", "bullets"):
                le_root = page.locator(f'#rb-panel-experience [data-rb-field="{field}"]').first.locator("xpath=ancestor::div[contains(@class,'le-root')]")
                assert "rb-field-error" in (le_root.get_attribute("class") or ""), f"Missing .rb-field-error on experience.{field}"

            # Education fields
            page.click('.rb-subtab-btn[data-rb-subtab="education"]')
            page.wait_for_selector("#rb-panel-education.active")
            for field in ("institution", "degree", "notes"):
                le_root = page.locator(f'#rb-panel-education [data-rb-field="{field}"]').first.locator("xpath=ancestor::div[contains(@class,'le-root')]")
                assert "rb-field-error" in (le_root.get_attribute("class") or ""), f"Missing .rb-field-error on education.{field}"

            # Publications fields
            page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
            page.wait_for_selector("#rb-panel-publications.active")
            for field in ("title", "authors", "venue", "format", "notes"):
                le_root = page.locator(f'#rb-panel-publications [data-rb-field="{field}"]').first.locator("xpath=ancestor::div[contains(@class,'le-root')]")
                assert "rb-field-error" in (le_root.get_attribute("class") or ""), f"Missing .rb-field-error on publications.{field}"

            # Skills fields
            page.click('.rb-subtab-btn[data-rb-subtab="skills"]')
            page.wait_for_selector("#rb-panel-skills.active")
            assert page.locator("#rb-panel-skills .rb-field-error").count() >= 1

            # Projects fields
            page.click('.rb-subtab-btn[data-rb-subtab="projects"]')
            page.wait_for_selector("#rb-panel-projects.active")
            proj_le_root = page.locator('#rb-panel-projects [data-rb-field="name"]').first.locator("xpath=ancestor::div[contains(@class,'le-root')]")
            assert "rb-field-error" in (proj_le_root.get_attribute("class") or "")

            # Template fields
            page.click('.rb-subtab-btn[data-rb-subtab="template"]')
            page.wait_for_selector("#rb-panel-template.active")
            tpl_le_root = page.locator('#rb-panel-template [data-rb-field="content"]').first.locator("xpath=ancestor::div[contains(@class,'le-root')]")
            assert "rb-field-error" in (tpl_le_root.get_attribute("class") or "")

            # 4. Save and verify highlights clear immediately and confirmation shows in #action-notice-bar
            issues_state["active"] = False
            page.click("#rb-save-template-btn")
            page.wait_for_function("() => document.querySelectorAll('.rb-subtab-has-error').length === 0")
            assert page.locator("#tab-resume-bank .rb-field-error").count() == 0
            assert "Profile saved" in page.locator("#action-notice-message").inner_text()
            assert not page_errors

            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
