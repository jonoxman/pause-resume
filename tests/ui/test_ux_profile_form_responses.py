from __future__ import annotations

from pathlib import Path
import threading
import time

import pytest
import uvicorn
import yaml

from resume_agent.core import resume_bank
from tests.ui.test_latex_editor_unit import (
    STATIC_DIR,
    _find_free_port,
    _make_app,
    _seed_profile_fx,
    _with_dashboard_page,
)


def _with_seeded_dashboard(tmp_path: Path, profile_overrides: dict | None, fn) -> None:
    patchright_sync = pytest.importorskip("patchright.sync_api")
    fx = _seed_profile_fx(tmp_path)
    if profile_overrides:
        data = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8")) or {}
        data.update(profile_overrides)
        fx["profile_cfg_path"].write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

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
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            try:
                fn(page, fx)
                assert page_errors == [], f"Unexpected JS page errors: {page_errors}"
            finally:
                browser.close()
    finally:
        server.should_exit = True


def test_ux_1_13_form_responses_two_column_split_and_never_auto_fill_preservation(tmp_path: Path) -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="vault">Form Responses</button>' in html
    assert 'data-rb-subtab="app-profile"' not in html
    assert 'id="rb-panel-app-profile"' not in html

    seeded_topics = ["salary_expectations", "ssn_last4", "custom_protected_topic"]

    def check(page, fx):
        with page.expect_response("**/api/profile"):
            page.click('button.tab-btn[data-tab="vault"]')
        page.wait_for_selector("#tab-vault.active")
        page.wait_for_selector("#vault-split-layout")
        page.wait_for_selector("#vault-panel-answer-pool.active")
        page.wait_for_selector("#vault-panel-app-profile.active")
        page.wait_for_selector("#ap-save-btn")

        # Subtab toggle buttons replaced by side-by-side 2-column layout
        assert page.locator('button[data-vault-subtab="answer-pool"]').count() == 0
        assert page.locator('button[data-vault-subtab="app-profile"]').count() == 0
        assert page.locator('button[data-rb-subtab="app-profile"]').count() == 0
        assert page.locator("#form-responses-split-styles").count() == 1

        left_box = page.locator("#vault-col-answer-pool").bounding_box()
        right_box = page.locator("#vault-col-app-profile").bounding_box()
        assert left_box is not None and right_box is not None
        assert left_box["x"] < right_box["x"]
        assert abs(left_box["y"] - right_box["y"]) < 5

        panel_text = page.locator("#vault-panel-app-profile").inner_text()
        assert "Never Auto-Fill Topics" not in panel_text
        assert "never_auto_fill" not in panel_text

        page.fill("#ap-personal-country", "Canada")
        with page.expect_response(
            lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT"
        ) as save_resp:
            page.click("#ap-save-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#ap-save-btn')?.disabled")

        saved_yaml = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert saved_yaml["personal"]["country"] == "Canada"
        assert saved_yaml["never_auto_fill"] == seeded_topics

    _with_seeded_dashboard(tmp_path, {"never_auto_fill": seeded_topics}, check)


def test_ux_1_12_application_profile_human_labels_and_yaml_persistence(tmp_path: Path) -> None:
    def check(page, fx):
        with page.expect_response("**/api/profile"):
            page.click('button.tab-btn[data-tab="vault"]')
        page.wait_for_selector("#vault-panel-app-profile.active")
        page.wait_for_selector("#ap-willing-to-relocate")

        option_texts = page.evaluate(
            """() => Array.from(
                document.querySelectorAll('#vault-panel-app-profile select option')
            ).map(o => o.textContent.trim())"""
        )
        assert "Yes" in option_texts
        assert "No" in option_texts
        assert "Force Manual Fill" in option_texts
        for raw_tok in ("true", "false", "PAUSE_FOR_HUMAN"):
            assert raw_tok not in option_texts, f"Raw token {raw_tok!r} leaked into select option text"

        panel_text = page.locator("#vault-panel-app-profile").inner_text()
        assert "PAUSE_FOR_HUMAN" not in panel_text

        # Persist boolean false ("No") and PAUSE_FOR_HUMAN ("Force Manual Fill")
        page.select_option("#ap-willing-to-relocate", "false")
        page.click("#ap-add-sponsor-btn")
        sponsor_row = page.locator("#ap-sponsor-list .ap-kv-row").last
        sponsor_row.locator(".ap-sponsor-country").fill("United Kingdom")
        sponsor_row.locator(".ap-sponsor-val").select_option("PAUSE_FOR_HUMAN")

        with page.expect_response(
            lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT"
        ) as save_resp:
            page.click("#ap-save-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#ap-save-btn')?.disabled")

        saved_yaml = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert saved_yaml["work_authorization"]["willing_to_relocate"] is False
        assert saved_yaml["work_authorization"]["requires_sponsorship_by_country"]["United Kingdom"] == "PAUSE_FOR_HUMAN"

        # Also test willing_to_relocate = PAUSE_FOR_HUMAN
        page.select_option("#ap-willing-to-relocate", "PAUSE_FOR_HUMAN")
        with page.expect_response(
            lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT"
        ) as save_resp2:
            page.click("#ap-save-btn")
        assert save_resp2.value.status == 200
        page.wait_for_function("() => !document.querySelector('#ap-save-btn')?.disabled")

        saved_yaml2 = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert saved_yaml2["work_authorization"]["willing_to_relocate"] == "PAUSE_FOR_HUMAN"

    _with_seeded_dashboard(tmp_path, None, check)


def test_ux_1_11_unified_save_all_profile_changes_button(tmp_path: Path) -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    rb_js = (STATIC_DIR / "resume_bank_tab.js").read_text(encoding="utf-8")
    pub_js = (STATIC_DIR / "profile_publications.js").read_text(encoding="utf-8")

    assert 'id="rb-save-all-btn"' in html
    assert "Save All Profile Changes" in html
    for removed_id in (
        "rb-save-bank-btn",
        "rb-save-exp-btn",
        "rb-save-edu-btn",
        "rb-save-pub-btn",
        "rb-save-skills-btn",
        "rb-save-template-btn",
        "rb-save-project-btn",
    ):
        assert f'id="{removed_id}"' not in html
        assert removed_id not in rb_js
        assert removed_id not in pub_js

    def check(page, fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        assert page.locator("#rb-save-all-btn").is_visible()
        assert page.locator("#rb-save-all-btn").inner_text().strip() == "Save All Profile Changes"

        # Edit across Header + Experience + Skills, then save once with #rb-save-all-btn
        page.fill("#rb-limit-exp", "4")

        page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
        page.wait_for_selector("#rb-panel-experience.active")
        exp_bullet = page.locator("#rb-experience-list .rb-bullet-card .le-rich-surface").first
        exp_bullet.click()
        page.keyboard.press("End")
        page.keyboard.type(" unified-save")

        page.click('button.rb-subtab-btn[data-rb-subtab="skills"]')
        page.wait_for_selector("#rb-panel-skills.active")
        page.click("#rb-add-skill-btn")
        new_skill_rich = page.locator("#rb-skills-list .le-rich-surface").last
        new_skill_rich.click()
        page.keyboard.type("UnifiedTestSkill")

        with page.expect_response("**/api/resume-bank/all") as save_resp:
            page.click("#rb-save-all-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#rb-save-all-btn')?.disabled")

        reloaded = resume_bank.load_resume_bank(fx["bank_dir"])
        assert reloaded.selection_limits.max_experience_entries == 4
        assert "unified-save" in reloaded.experiences[0].bullets[0].text
        assert len(reloaded.skills) >= 1

    _with_dashboard_page(tmp_path, check)


def test_ux_1_14_hidden_short_code_ids_plain_bullet_hints_and_template_note(tmp_path: Path) -> None:
    def check(page, fx):
        before = resume_bank.load_resume_bank(fx["bank_dir"])
        existing_exp_id = before.experiences[0].id
        existing_edu_id = before.educations[0].id

        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        # Experience: no visible short-code ID inputs; plain bullet placeholder without LaTeX hints
        page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
        page.wait_for_selector("#rb-panel-experience.active")
        assert page.locator('#rb-experience-list input[placeholder="Role ID"]').count() == 0
        assert page.locator('#rb-experience-list input[placeholder="Bullet ID"]').count() == 0
        exp_placeholder = page.locator("#rb-experience-list .rb-bullet-card textarea").first.get_attribute("placeholder")
        assert exp_placeholder == "Bullet text..."
        assert "\\" not in exp_placeholder and "LaTeX" not in exp_placeholder

        page.click("#rb-add-exp-btn")
        new_exp_card = page.locator("#rb-experience-list .rb-entry-card").last
        new_exp_card.locator(".le-rich-surface").nth(0).click()
        page.keyboard.type("Acme Corp")
        new_exp_card.locator(".le-rich-surface").nth(1).click()
        page.keyboard.type("Software Engineer")
        new_exp_card.locator(".rb-bullet-card .le-rich-surface").first.click()
        page.keyboard.type("Built reliable test coverage")

        # Education: no visible Edu ID or Coursework ID inputs
        page.click('button.rb-subtab-btn[data-rb-subtab="education"]')
        page.wait_for_selector("#rb-panel-education.active")
        assert page.locator('#rb-education-list input[placeholder="Edu ID"]').count() == 0
        assert page.locator('#rb-education-list input[placeholder="Coursework ID"]').count() == 0
        page.click("#rb-add-edu-btn")
        new_edu_card = page.locator("#rb-education-list .rb-entry-card").last
        new_edu_card.locator(".le-rich-surface").nth(0).click()
        page.keyboard.type("State University")
        new_edu_card.locator(".le-rich-surface").nth(1).click()
        page.keyboard.type("B.S.")

        # Projects: no visible Project ID or Bullet ID inputs; plain bullet placeholder
        page.click('button.rb-subtab-btn[data-rb-subtab="projects"]')
        page.wait_for_selector("#rb-panel-projects.active")
        assert page.locator('#rb-project-editor input[placeholder="Project ID"]').count() == 0
        assert page.locator('#rb-project-editor input[placeholder="Bullet ID"]').count() == 0
        proj_placeholder = page.locator("#rb-project-editor .rb-bullet-card textarea").first.get_attribute("placeholder")
        assert proj_placeholder == "Bullet text..."
        page.click("#rb-new-project-btn")
        page.locator("#rb-project-editor .rb-bullet-card .le-rich-surface").first.click()
        page.keyboard.type("Implemented clean project bullet")

        # Publications: no visible Publication ID input
        page.click('button.rb-subtab-btn[data-rb-section="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        assert page.locator('#rb-publications-list input[placeholder="Publication ID"]').count() == 0
        page.click("#rb-add-pub-btn")
        new_pub_card = page.locator("#rb-publications-list .rb-pub-card").last
        new_pub_card.locator(".le-rich-surface").nth(0).click()
        page.keyboard.type("Test Paper Title")
        new_pub_card.locator(".le-rich-surface").nth(1).click()
        page.keyboard.type("Jane Doe")
        new_pub_card.locator(".le-rich-surface").nth(2).click()
        page.keyboard.type("NeurIPS")

        # Template: LaTeX editor present with optional note banner
        page.click('button.rb-subtab-btn[data-rb-subtab="template"]')
        page.wait_for_selector("#rb-panel-template.active")
        assert page.locator("#rb-template-editor").is_visible()
        note = page.locator("#rb-template-optional-note")
        assert note.is_visible()
        note_text = note.inner_text().lower()
        assert "optional" in note_text
        assert "default" in note_text

        # Save all and verify existing IDs preserved + newly added items got non-empty auto-generated IDs
        with page.expect_response("**/api/resume-bank/all") as save_resp:
            page.click("#rb-save-all-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#rb-save-all-btn')?.disabled")

        after = resume_bank.load_resume_bank(fx["bank_dir"])
        assert after.experiences[0].id == existing_exp_id
        assert after.educations[0].id == existing_edu_id
        assert len(after.experiences) == len(before.experiences) + 1
        assert after.experiences[-1].id.strip() != ""
        assert len(after.educations) == len(before.educations) + 1
        assert after.educations[-1].id.strip() != ""
        assert len(after.projects) == len(before.projects) + 1
        assert after.projects[-1].id.strip() != ""
        assert len(after.publications) == len(before.publications) + 1
        assert after.publications[-1].id.strip() != ""

    _with_dashboard_page(tmp_path, check)


def test_ux_2_12_advanced_layout_collapsed_and_preserves_defaults(tmp_path: Path) -> None:
    def check(page, fx):
        before = resume_bank.load_resume_bank(fx["bank_dir"])
        expected_fill = before.selection_limits.min_page_fill_ratio
        expected_tier3 = before.skills_rules.max_tier3_total

        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        details = page.locator("#rb-advanced-layout")
        assert details.is_visible()
        assert details.evaluate("el => el.tagName.toLowerCase()") == "details"
        assert details.evaluate("el => el.open") is False
        assert details.locator("summary").inner_text().strip() == "Advanced Layout"

        # Min Page Fill Ratio and Max Tier 3 Skills sit inside collapsed #rb-advanced-layout
        assert details.locator("#rb-limit-fill").count() == 1
        assert details.locator("#rb-skills-max-tier3").count() == 1
        assert not page.locator("#rb-limit-fill").is_visible()
        assert not page.locator("#rb-skills-max-tier3").is_visible()

        # Save without opening Advanced Layout and confirm defaults preserved
        with page.expect_response("**/api/resume-bank/all") as save_resp:
            page.click("#rb-save-all-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#rb-save-all-btn')?.disabled")

        after = resume_bank.load_resume_bank(fx["bank_dir"])
        assert after.selection_limits.min_page_fill_ratio == expected_fill
        assert after.skills_rules.max_tier3_total == expected_tier3

        # Opening Advanced Layout reveals both inputs
        details.locator("summary").click()
        assert details.evaluate("el => el.open") is True
        assert page.locator("#rb-limit-fill").is_visible()
        assert page.locator("#rb-skills-max-tier3").is_visible()

    _with_dashboard_page(tmp_path, check)


def test_form_responses_two_column_collapse_and_responsive_default(tmp_path: Path) -> None:
    def check(page, fx):
        with page.expect_response("**/api/profile"):
            page.click('button.tab-btn[data-tab="vault"]')
        page.wait_for_selector("#vault-split-layout")
        page.wait_for_selector("#vault-panel-answer-pool.active")
        page.wait_for_selector("#vault-panel-app-profile.active")

        split_box = page.locator("#vault-split-layout").bounding_box()
        assert split_box is not None

        # Collapse left column (Answer Pool) -> thin strip on left, right fills width
        page.click("#vault-collapse-answer-pool-btn")
        assert page.locator("#vault-col-answer-pool.is-collapsed").count() == 1
        assert page.locator("#vault-col-app-profile.is-collapsed").count() == 0
        left_strip = page.locator("#vault-col-answer-pool").bounding_box()
        right_full = page.locator("#vault-col-app-profile").bounding_box()
        assert left_strip is not None and right_full is not None
        assert left_strip["width"] <= 48
        assert left_strip["x"] < right_full["x"]
        assert right_full["width"] > split_box["width"] * 0.85

        # Restore left column
        page.click("#vault-restore-answer-pool-btn")
        assert page.locator("#vault-col-answer-pool.is-collapsed").count() == 0
        assert page.locator("#vault-col-app-profile.is-collapsed").count() == 0

        # Collapse right column (Application Profile) -> thin strip on right, left fills width
        page.click("#vault-collapse-app-profile-btn")
        assert page.locator("#vault-col-app-profile.is-collapsed").count() == 1
        assert page.locator("#vault-col-answer-pool.is-collapsed").count() == 0
        left_full = page.locator("#vault-col-answer-pool").bounding_box()
        right_strip = page.locator("#vault-col-app-profile").bounding_box()
        assert left_full is not None and right_strip is not None
        assert right_strip["width"] <= 48
        assert left_full["x"] < right_strip["x"]
        assert left_full["width"] > split_box["width"] * 0.85

        # Restore right column
        page.click("#vault-restore-app-profile-btn")
        assert page.locator("#vault-col-app-profile.is-collapsed").count() == 0

        # Narrow viewport auto-collapses Application Profile by default
        page.set_viewport_size({"width": 800, "height": 900})
        page.wait_for_function(
            "() => document.querySelector('#vault-col-app-profile')?.classList.contains('is-collapsed')"
        )
        assert page.locator("#vault-col-answer-pool.is-collapsed").count() == 0

        # Restoring Application Profile on narrow viewport swaps to collapse Answer Pool
        page.click("#vault-restore-app-profile-btn")
        assert page.locator("#vault-col-app-profile.is-collapsed").count() == 0
        assert page.locator("#vault-col-answer-pool.is-collapsed").count() == 1

    _with_seeded_dashboard(tmp_path, None, check)


def test_application_profile_live_badges_missing_placeholders_education_and_reset(tmp_path: Path) -> None:
    def check(page, fx):
        with page.expect_response("**/api/profile"):
            page.click('button.tab-btn[data-tab="vault"]')
        page.wait_for_selector("#vault-panel-app-profile.active")
        page.wait_for_selector("#ap-override-full_name")

        # 1. No duplicate inherited preview elements
        assert page.locator(".ap-inherited-preview").count() == 0

        # 2. Resume-pulled fields prefilled directly with Pulled from Resume badge
        baseline_name = page.input_value("#ap-override-full_name")
        assert baseline_name == "Jane Doe"
        assert page.locator("#ap-badge-full_name").inner_text().strip() == "Pulled from Resume"

        # 3. Missing resume field shows Not Set in Resume, empty input, and faded placeholder
        assert page.input_value("#ap-override-portfolio_url") == ""
        assert page.locator("#ap-badge-portfolio_url").inner_text().strip() == "Not Set in Resume"
        assert (page.get_attribute("#ap-override-portfolio_url", "placeholder") or "").strip() != ""

        # Live transition on missing field: typing -> Manually Entered; clearing -> Not Set in Resume
        page.fill("#ap-override-portfolio_url", "mysite.dev")
        assert page.locator("#ap-badge-portfolio_url").inner_text().strip() == "Manually Entered"
        page.fill("#ap-override-portfolio_url", "")
        assert page.locator("#ap-badge-portfolio_url").inner_text().strip() == "Not Set in Resume"

        # 4. Live transition on resume-pulled field: edit -> Manually Entered; re-enter exact -> Pulled from Resume
        page.fill("#ap-override-full_name", "Jane Override")
        assert page.locator("#ap-badge-full_name").inner_text().strip() == "Manually Entered"
        page.fill("#ap-override-full_name", baseline_name)
        assert page.locator("#ap-badge-full_name").inner_text().strip() == "Pulled from Resume"

        # Set a real manual override + edit Education + add an Education entry and Save
        page.fill("#ap-override-full_name", "Jane Manual")
        assert page.locator("#ap-edu-0-institution").input_value().strip() != ""
        edu_badge_0 = page.locator('.ap-edu-badge[data-edu-idx="0"][data-edu-field="degree"]')
        assert edu_badge_0.inner_text().strip() == "Pulled from Resume"
        page.fill("#ap-edu-0-degree", "Ph.D. Override")
        assert edu_badge_0.inner_text().strip() == "Manually Entered"

        page.click("#ap-add-edu-btn")
        page.wait_for_selector('.ap-edu-card[data-edu-idx="2"]')
        page.fill("#ap-edu-2-institution", "Second University")
        page.fill("#ap-edu-2-degree", "M.Eng.")

        with page.expect_response(
            lambda r: r.url.endswith("/api/profile") and r.request.method == "PUT"
        ) as save_resp:
            page.click("#ap-save-btn")
        assert save_resp.value.status == 200, save_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#ap-save-btn')?.disabled")

        saved_yaml = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert saved_yaml["personal"]["full_name"] == "Jane Manual"
        assert saved_yaml["education"][0]["degree"] == "Ph.D. Override"
        assert saved_yaml["education"][2]["institution"] == "Second University"

        # 5. Reset to Resume Defaults: first test cancel via window.confirm fallback, then confirm via window.uiConfirm
        dialog_messages: list[str] = []

        def handle_dismiss(dialog):
            dialog_messages.append(dialog.message)
            dialog.dismiss()

        page.once("dialog", handle_dismiss)
        page.click("#ap-reset-defaults-btn")
        assert len(dialog_messages) == 1
        assert page.input_value("#ap-override-full_name") == "Jane Manual"

        # Inject window.uiConfirm in the page's main world (Patchright evaluate uses an isolated world)
        page.evaluate(
            """() => {
                const s = document.createElement('script');
                s.textContent = 'window.__uiConfirmCalls = []; window.uiConfirm = async (msg, opts) => { window.__uiConfirmCalls.push({ msg, opts }); return true; };';
                document.head.appendChild(s);
                const out = document.createElement('div');
                out.id = 'test-uiconfirm-probe';
                document.body.appendChild(out);
            }"""
        )
        with page.expect_response(
            lambda r: r.url.endswith("/api/profile/reset-defaults") and r.request.method == "POST"
        ) as reset_resp:
            page.click("#ap-reset-defaults-btn")
        assert reset_resp.value.status == 200, reset_resp.value.text()
        page.wait_for_function("() => !document.querySelector('#ap-reset-defaults-btn')?.disabled")

        confirm_count = page.evaluate(
            """() => {
                const s = document.createElement('script');
                s.textContent = 'document.getElementById("test-uiconfirm-probe").dataset.count = String((window.__uiConfirmCalls || []).length);';
                document.head.appendChild(s);
                return Number(document.getElementById('test-uiconfirm-probe').dataset.count || '0');
            }"""
        )
        assert confirm_count == 1
        assert page.input_value("#ap-override-full_name") == baseline_name
        assert page.locator("#ap-badge-full_name").inner_text().strip() == "Pulled from Resume"
        assert page.locator('.ap-edu-card[data-edu-idx="2"]').count() == 0

        reset_yaml = yaml.safe_load(fx["profile_cfg_path"].read_text(encoding="utf-8"))
        assert reset_yaml["personal"]["full_name"] == ""
        assert reset_yaml["education"] == []

    _with_seeded_dashboard(tmp_path, None, check)
