"""Unit and headless Chromium UI tests for Profile cross-subtab caching,
field-level layout error highlights, structured resume_health locators,
unified PUT /api/resume-bank/all, and Jobs ↑ Top button positioning.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient

from resume_agent.core import db, resume_health
from resume_agent.ops import dashboard
from tests.ui.test_latex_editor_unit import (
    STATIC_DIR,
    _find_free_port,
    _make_app,
    _seed_profile_fx,
    _with_dashboard_page,
)


def _seed_clean_bank(tmp_path: Path) -> Path:
    bank_dir = tmp_path / "resume_bank"
    template_bank = Path(__file__).resolve().parents[2] / "templates" / "resume_bank"
    import shutil

    shutil.copytree(template_bank, bank_dir)
    return bank_dir


# ---------------------------------------------------------------------------
# 1. Zero external CDN links
# ---------------------------------------------------------------------------


def test_zero_external_cdn_links_in_modified_assets() -> None:
    forbidden_re = re.compile(
        r"(cdn\.|unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com"
        r"|fonts\.googleapis\.com|fonts\.gstatic\.com"
        r"|<script[^>]+src=[\"']https?://"
        r"|<link[^>]+href=[\"']https?://"
        r"|url\([\"']?https?://)",
        re.IGNORECASE,
    )
    for fname in ("index.html", "styles.css", "app.js", "profile_publications.js"):
        content = (STATIC_DIR / fname).read_text(encoding="utf-8")
        match = forbidden_re.search(content)
        assert match is None, f"Found external CDN/URL reference in {fname}: {match.group(0)}"

    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert "http://" not in styles
    assert "https://" not in styles


# ---------------------------------------------------------------------------
# 2. Jobs ↑ Top button CSS & headless Chromium positioning
# ---------------------------------------------------------------------------


def test_jobs_jump_top_btn_css_and_browser_position(tmp_path: Path) -> None:
    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    m = re.search(r"\.jump-top-btn\s*\{([^}]*)\}", styles, re.DOTALL)
    assert m is not None, ".jump-top-btn rule not found in styles.css"
    rule = m.group(1)
    assert "bottom: 24px;" in rule
    assert "left: 50%;" in rule
    assert "transform: translateX(-50%);" in rule

    patchright_sync = pytest.importorskip("patchright.sync_api")
    fx = _seed_profile_fx(tmp_path)
    for i in range(45):
        db.upsert_job(
            raw_text=f"Backend Engineer role {i}",
            canonical_url=f"https://boards.greenhouse.io/acme/jobs/{1000 + i}",
            company=f"Acme Corp {i}",
            role=f"Backend Engineer {i}",
            status="PREFILTER_PASSED",
            db_path=fx["db_path"],
        )

    app = _make_app(fx, tmp_path)
    port = _find_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    try:
        with patchright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.click('button.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active #jobs-tbody tr")

            metrics = page.evaluate(
                """() => {
                    const wrap = document.querySelector("#tab-jobs .table-wrap");
                    const host = wrap.closest(".scroll-jump-host");
                    const btn = host.querySelector(".jump-top-btn");
                    wrap.style.maxHeight = "260px";
                    wrap.style.overflowY = "auto";
                    wrap.scrollTop = 200;
                    wrap.dispatchEvent(new Event("scroll"));
                    const cs = window.getComputedStyle(btn);
                    const hostRect = host.getBoundingClientRect();
                    const btnRect = btn.getBoundingClientRect();
                    return {
                        hidden: btn.classList.contains("hidden"),
                        bottom: cs.bottom,
                        hostCenter: hostRect.left + hostRect.width / 2,
                        btnCenter: btnRect.left + btnRect.width / 2,
                        bottomOffset: hostRect.bottom - btnRect.bottom,
                    };
                }"""
            )
            assert metrics["hidden"] is False
            assert metrics["bottom"] == "24px"
            assert abs(metrics["hostCenter"] - metrics["btnCenter"]) <= 2.0
            assert metrics["bottomOffset"] >= 22.0
            assert page_errors == []
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# 3. resume_health.py structured locators across all 7 subtabs & GET /api/resume-bank
# ---------------------------------------------------------------------------


def test_resume_health_structured_locators_all_subtabs(tmp_path: Path) -> None:
    bank_dir = _seed_clean_bank(tmp_path)

    # Header: full_name & contact_items
    bank_data = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "A" * 60
    bank_data["header"]["contact_items"] = ["X" * 130]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    # Experience: company & bullet
    exp_data = yaml.safe_load((bank_dir / "experience.yaml").read_text(encoding="utf-8"))
    exp_id = exp_data["experiences"][0]["id"]
    bullet_id = exp_data["experiences"][0]["bullets"][0]["id"]
    exp_data["experiences"][0]["company"] = "C" * 105
    exp_data["experiences"][0]["bullets"][0]["text"] = "B" * 500
    (bank_dir / "experience.yaml").write_text(yaml.safe_dump(exp_data, sort_keys=False), encoding="utf-8")

    # Education: degree
    edu_data = yaml.safe_load((bank_dir / "education.yaml").read_text(encoding="utf-8"))
    edu_id = edu_data["educations"][0]["id"]
    edu_data["educations"][0]["degree"] = "D" * 110
    (bank_dir / "education.yaml").write_text(yaml.safe_dump(edu_data, sort_keys=False), encoding="utf-8")

    # Publications: title & venue
    pub_data = yaml.safe_load((bank_dir / "publications.yaml").read_text(encoding="utf-8"))
    pub_id = pub_data["publications"][0]["id"]
    pub_data["publications"][0]["title"] = "P" * 120
    pub_data["publications"][0]["venue"] = "V" * 120
    (bank_dir / "publications.yaml").write_text(yaml.safe_dump(pub_data, sort_keys=False), encoding="utf-8")

    # Skills: skills row
    skills_data = yaml.safe_load((bank_dir / "skills.yaml").read_text(encoding="utf-8"))
    cat_id = skills_data["categories"][0]["id"]
    for idx in range(10):
        skills_data["skills"].append(
            {
                "id": f"overflow_skill_{idx}",
                "name": f"VeryLongOverflowSkillName{idx}",
                "category": cat_id,
                "tier": 1,
                "always_include": True,
                "generic_fill": False,
                "aliases": [],
            }
        )
    (bank_dir / "skills.yaml").write_text(yaml.safe_dump(skills_data, sort_keys=False), encoding="utf-8")

    # Projects: name
    proj_files = sorted((bank_dir / "projects").glob("*.yaml"))
    proj_data = yaml.safe_load(proj_files[0].read_text(encoding="utf-8"))
    proj_id = proj_data["id"]
    proj_data["name"] = "J" * 110
    proj_files[0].write_text(yaml.safe_dump(proj_data, sort_keys=False), encoding="utf-8")

    # Trigger page_overflow + check all 6 content subtabs
    result = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _src: {
            "ok": True,
            "pages": 2,
            "error": "",
            "log_text": "",
        },
    )
    assert result["ok"] is False
    issues = result["issues"]

    assert any(i["subtab"] == "header" and i["field"] == "full_name" and i["entry_id"] is None for i in issues)
    assert any(i["subtab"] == "header" and i["field"] == "contact_items" and i["entry_id"] is None for i in issues)
    assert any(i["subtab"] == "experience" and i["entry_id"] == exp_id and i["field"] == "company" for i in issues)
    assert any(
        i["subtab"] == "experience"
        and i["entry_id"] == exp_id
        and i["field"] == "bullets"
        and i.get("bullet_id") == bullet_id
        for i in issues
    )
    assert any(i["subtab"] == "education" and i["entry_id"] == edu_id and i["field"] == "degree" for i in issues)
    assert any(i["subtab"] == "publications" and i["entry_id"] == pub_id and i["field"] == "title" for i in issues)
    assert any(i["subtab"] == "publications" and i["entry_id"] == pub_id and i["field"] == "venue" for i in issues)
    assert any(i["subtab"] == "skills" and i["entry_id"] == cat_id and i["field"] == "skills" for i in issues)
    assert any(i["subtab"] == "projects" and i["entry_id"] == proj_id and i["field"] == "name" for i in issues)
    assert any(i["kind"] == "page_overflow" and i["field"] == "pinned_sections" for i in issues)

    # Trigger template compile error -> template subtab + field="content"
    tpl_result = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _src: {
            "ok": False,
            "pages": None,
            "error": "Undefined control sequence \\badcmd",
            "log_text": "! Undefined control sequence.",
        },
    )
    assert tpl_result["ok"] is False
    assert any(
        i["subtab"] == "template" and i["field"] == "content" and i["entry_id"] is None
        for i in tpl_result["issues"]
    )


def test_get_resume_bank_endpoint_returns_layout_check(tmp_path: Path) -> None:
    fx = _seed_profile_fx(tmp_path)
    app = _make_app(fx, tmp_path)
    client = TestClient(app)

    clean_res = client.get("/api/resume-bank")
    assert clean_res.status_code == 200
    clean_body = clean_res.json()
    assert "layout_check" in clean_body
    assert clean_body["layout_check"]["ok"] is True

    bank_data = yaml.safe_load((fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "A" * 60
    (fx["bank_dir"] / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    bad_res = client.get("/api/resume-bank")
    assert bad_res.status_code == 200
    bad_body = bad_res.json()
    assert bad_body["layout_check"]["ok"] is False
    assert any(
        i["subtab"] == "header" and i["field"] == "full_name"
        for i in bad_body["layout_check"]["issues"]
    )


# ---------------------------------------------------------------------------
# 4. Field-level red highlight UI (.rb-field-error & .rb-subtab-has-error)
# ---------------------------------------------------------------------------


def test_ui_field_highlights_appear_with_tooltips_and_clear_on_save(tmp_path: Path) -> None:
    def check(page, fx):
        # Seed layout overflows in header, experience bullet, and publication venue
        bank_data = yaml.safe_load((fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8"))
        bank_data["header"]["full_name"] = "A" * 60
        (fx["bank_dir"] / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

        exp_data = yaml.safe_load((fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8"))
        exp_bullet_id = exp_data["experiences"][0]["bullets"][0]["id"]
        exp_data["experiences"][0]["bullets"][0]["text"] = "B" * 500
        (fx["bank_dir"] / "experience.yaml").write_text(yaml.safe_dump(exp_data, sort_keys=False), encoding="utf-8")

        pub_data = yaml.safe_load((fx["bank_dir"] / "publications.yaml").read_text(encoding="utf-8"))
        pub_id = pub_data["publications"][0]["id"]
        pub_data["publications"][0]["venue"] = "V" * 120
        (fx["bank_dir"] / "publications.yaml").write_text(yaml.safe_dump(pub_data, sort_keys=False), encoding="utf-8")

        page.reload(wait_until="networkidle")
        with page.expect_response(lambda r: r.url.endswith("/api/resume-bank") and r.request.method == "GET"):
            page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector('.rb-subtab-btn.rb-subtab-has-error[data-rb-subtab="header"]')

        # Subtab error badges on header, experience, publications
        for subtab in ("header", "experience", "publications"):
            btn = page.locator(f'.rb-subtab-btn[data-rb-subtab="{subtab}"]')
            assert btn.evaluate("el => el.classList.contains('rb-subtab-has-error')")
            assert (btn.get_attribute("title") or "").strip() != ""

        # Header full_name highlighted with tooltip
        name_el = page.locator("#rb-full-name")
        assert name_el.evaluate("el => el.classList.contains('rb-field-error')")
        assert "exceeds" in (name_el.get_attribute("title") or "").lower() or "wrap" in (name_el.get_attribute("title") or "").lower()

        # Experience bullet highlighted (both textarea and .le-wrap)
        page.click('.rb-subtab-btn[data-rb-subtab="experience"]')
        page.wait_for_selector("#rb-panel-experience.active")
        bullet_el = page.locator(f'textarea[data-rb-bullet-id="{exp_bullet_id}"]')
        assert bullet_el.evaluate("el => el.classList.contains('rb-field-error')")
        assert bullet_el.evaluate("el => Boolean(el.closest('.le-wrap')?.classList.contains('rb-field-error'))")

        # Publications venue highlighted
        page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        venue_el = page.locator(f'input[data-rb-subtab="publications"][data-rb-entry-id="{pub_id}"][data-rb-field="venue"]')
        assert venue_el.evaluate("el => el.classList.contains('rb-field-error')")
        assert venue_el.evaluate("el => Boolean(el.closest('.le-wrap')?.classList.contains('rb-field-error'))")

        # Fix all three offending fields across subtabs
        page.click('.rb-subtab-btn[data-rb-subtab="header"]')
        page.evaluate(
            """() => {
                const inp = document.querySelector('#rb-full-name');
                const surface = inp.closest('.le-wrap')?.querySelector('.le-rich-surface');
                if (surface) {
                    surface.textContent = 'Ada Lovelace';
                    surface.dispatchEvent(new Event('input', { bubbles: true }));
                } else {
                    inp.value = 'Ada Lovelace';
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }"""
        )

        page.click('.rb-subtab-btn[data-rb-subtab="experience"]')
        page.evaluate(
            """(bid) => {
                const ta = document.querySelector(`textarea[data-rb-bullet-id="${bid}"]`);
                ta.value = "Built low-latency Python microservices.";
                ta.dispatchEvent(new Event("input", { bubbles: true }));
            }""",
            exp_bullet_id,
        )

        page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
        page.evaluate(
            """(pid) => {
                const inp = document.querySelector(`input[data-rb-subtab="publications"][data-rb-entry-id="${pid}"][data-rb-field="venue"]`);
                inp.value = "NeurIPS 2024";
                inp.dispatchEvent(new Event("input", { bubbles: true }));
            }""",
            pub_id,
        )

        # Save from Publications -> unified Save All clears all highlights automatically
        with page.expect_response(lambda r: r.url.endswith("/api/resume-bank/all") and r.request.method == "PUT") as resp_info:
            page.click("#rb-save-pub-btn")
        assert resp_info.value.status == 200
        page.wait_for_timeout(150)

        assert page.locator("#tab-resume-bank .rb-field-error").count() == 0
        assert page.locator("#tab-resume-bank .rb-subtab-has-error").count() == 0

    _with_dashboard_page(tmp_path, check)


# ---------------------------------------------------------------------------
# 5. Cross-subtab caching & unified Save All (PUT /api/resume-bank/all)
# ---------------------------------------------------------------------------


def test_put_resume_bank_all_atomic_and_missing_profile_yaml(tmp_path: Path) -> None:
    fx = _seed_profile_fx(tmp_path)
    profile_path = fx["profile_cfg_path"]
    profile_tpl = Path("templates/config/profile.example.yaml").read_text(encoding="utf-8")
    profile_data = yaml.safe_load(profile_tpl)
    profile_data["work_authorization"]["willing_to_relocate"] = "Yes"
    profile_data["eeo_defaults"]["veteran_status"] = "No"
    profile_path.write_text(yaml.safe_dump(profile_data, sort_keys=False), encoding="utf-8")

    client = TestClient(_make_app(fx, tmp_path))
    loaded = client.get("/api/resume-bank").json()

    # Staged validation failure must 422 and leave disk untouched
    bad_res = client.put(
        "/api/resume-bank/all",
        json={
            "bank": {**loaded["bank"], "header": {**loaded["bank"]["header"], "full_name": "Should Not Save"}},
            "template": {"is_custom": True, "content": "missing required template markers"},
        },
    )
    assert bad_res.status_code == 422
    assert client.get("/api/resume-bank").json()["bank"]["header"]["full_name"] == loaded["bank"]["header"]["full_name"]

    # Valid save syncs derived fields to profile.yaml without clobbering EEO/work_auth
    good_bank = copy.deepcopy(loaded["bank"])
    good_bank["header"]["full_name"] = "Katherine Johnson"
    res = client.put("/api/resume-bank/all", json={"bank": good_bank})
    assert res.status_code == 200
    body = res.json()
    assert body["profile_synced"] is True
    assert body["profile_outdated_notified"] is True
    assert "layout_check" in body

    synced = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    assert synced["personal"]["full_name"] == "Katherine Johnson"
    assert synced["work_authorization"]["willing_to_relocate"] == "Yes"
    assert synced["eeo_defaults"]["veteran_status"] == "No"

    # Absent profile.yaml must not fail
    profile_path.unlink()
    res_no_profile = client.put("/api/resume-bank/all", json={"bank": good_bank})
    assert res_no_profile.status_code == 200
    assert res_no_profile.json()["profile_synced"] is False


def test_ui_cross_subtab_caching_and_unified_save_all(tmp_path: Path) -> None:
    def check(page, fx):
        profile_tpl = Path("templates/config/profile.example.yaml").read_text(encoding="utf-8")
        profile_data = yaml.safe_load(profile_tpl)
        profile_data["work_authorization"]["willing_to_relocate"] = "Yes"
        profile_data["eeo_defaults"]["veteran_status"] = "No"
        fx["profile_cfg_path"].write_text(yaml.safe_dump(profile_data, sort_keys=False), encoding="utf-8")

        with page.expect_response(lambda r: r.url.endswith("/api/resume-bank") and r.request.method == "GET"):
            page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")

        # 1. Edit Header
        page.evaluate(
            """() => {
                const inp = document.querySelector('#rb-full-name');
                const surface = inp.closest('.le-wrap')?.querySelector('.le-rich-surface');
                if (surface) {
                    surface.textContent = 'Grace Hopper';
                    surface.dispatchEvent(new Event('input', { bubbles: true }));
                } else {
                    inp.value = 'Grace Hopper';
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }"""
        )

        # 2. Switch to Publications and edit title
        page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        page.evaluate(
            """() => {
                const inp = document.querySelector('#rb-publications-list .rb-pub-card input[data-rb-field="title"]');
                const surface = inp.closest('.le-wrap')?.querySelector('.le-rich-surface');
                if (surface) {
                    surface.textContent = 'Compiler Design Paper';
                    surface.dispatchEvent(new Event('input', { bubbles: true }));
                } else {
                    inp.value = 'Compiler Design Paper';
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }"""
        )

        # 3. Switch to Projects and edit project name
        page.click('.rb-subtab-btn[data-rb-subtab="projects"]')
        page.wait_for_selector("#rb-panel-projects.active")
        page.wait_for_selector('#rb-panel-projects input[data-rb-field="name"]', state="attached")
        page.evaluate(
            """() => {
                const inp = document.querySelector('#rb-panel-projects input[data-rb-field="name"]');
                const surface = inp.closest('.le-wrap')?.querySelector('.le-rich-surface');
                if (surface) {
                    surface.textContent = 'COBOL Flow Engine';
                    surface.dispatchEvent(new Event('input', { bubbles: true }));
                } else {
                    inp.value = 'COBOL Flow Engine';
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }"""
        )

        # 4. Switch to Template and edit template content
        page.click('.rb-subtab-btn[data-rb-subtab="template"]')
        page.wait_for_selector("#rb-panel-template.active")
        tpl_val = page.locator("#rb-template-editor").input_value()
        updated_tpl = tpl_val + "\n% cross-subtab cached comment\n"
        page.fill("#rb-template-editor", updated_tpl)

        # Verify all unsaved edits remain preserved in DOM/memory across subtab switches
        page.click('.rb-subtab-btn[data-rb-subtab="header"]')
        assert page.locator("#rb-full-name").input_value() == "Grace Hopper"

        page.click('.rb-subtab-btn[data-rb-subtab="publications"]')
        assert page.locator('#rb-publications-list .rb-pub-card input[data-rb-field="title"]').first.input_value() == "Compiler Design Paper"

        page.click('.rb-subtab-btn[data-rb-subtab="projects"]')
        assert page.locator('#rb-panel-projects input[data-rb-field="name"]').first.input_value() == "COBOL Flow Engine"

        page.click('.rb-subtab-btn[data-rb-subtab="template"]')
        assert "% cross-subtab cached comment" in page.locator("#rb-template-editor").input_value()

        # Track network calls during single Save click
        save_all_calls = 0
        notif_calls = 0

        def on_request(req):
            nonlocal save_all_calls, notif_calls
            if req.url.endswith("/api/resume-bank/all") and req.method == "PUT":
                save_all_calls += 1
            elif req.url.endswith("/api/notifications") and req.method == "GET":
                notif_calls += 1

        page.on("request", on_request)
        with page.expect_response(lambda r: r.url.endswith("/api/resume-bank/all") and r.request.method == "PUT") as resp_info:
            page.click("#rb-save-template-btn")
        assert resp_info.value.status == 200
        page.wait_for_timeout(200)
        page.remove_listener("request", on_request)

        assert save_all_calls == 1
        assert notif_calls == 1

        # Verify all 4 sections persisted on disk and profile.yaml synced safely
        saved_bank = yaml.safe_load((fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8"))
        assert saved_bank["header"]["full_name"] == "Grace Hopper"

        saved_pubs = yaml.safe_load((fx["bank_dir"] / "publications.yaml").read_text(encoding="utf-8"))
        assert saved_pubs["publications"][0]["title"] == "Compiler Design Paper"

        proj_files = sorted((fx["bank_dir"] / "projects").glob("*.yaml"))
        assert any(yaml.safe_load(pf.read_text(encoding="utf-8"))["name"] == "COBOL Flow Engine" for pf in proj_files)

        assert "% cross-subtab cached comment" in (fx["bank_dir"] / "template.tex").read_text(encoding="utf-8")

        synced_profile = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert synced_profile["personal"]["full_name"] == "Grace Hopper"
        assert synced_profile["work_authorization"]["willing_to_relocate"] == "Yes"
        assert synced_profile["eeo_defaults"]["veteran_status"] == "No"

    _with_dashboard_page(tmp_path, check)
