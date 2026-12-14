from __future__ import annotations

import copy
from pathlib import Path
import shutil
import socket
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest
import uvicorn
import yaml

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.ops import dashboard


def _seed_profile_fx(tmp_path: Path) -> dict[str, Any]:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    (bank_dir / "template.tex").unlink(missing_ok=True)

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    apply_cfg = copy.deepcopy(config_loader.load_apply_config())
    apply_cfg["dashboard"] = {"host": "127.0.0.1", "port": 8765, "auto_open_browser": False}
    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")

    ops_cfg = copy.deepcopy(config_loader.load_operations_config(missing_ok=True))
    ops_cfg_path = tmp_path / "operations.yaml"
    ops_cfg_path.write_text(yaml.safe_dump(ops_cfg, sort_keys=False), encoding="utf-8")

    profile_cfg_path = tmp_path / "profile.yaml"
    shutil.copy2(config_loader.TEMPLATES_DIR / "config" / "profile.example.yaml", profile_cfg_path)
    filters_cfg_path = tmp_path / "filters.yaml"
    shutil.copy2(config_loader.TEMPLATES_DIR / "config" / "filters.example.yaml", filters_cfg_path)
    sources_cfg_path = tmp_path / "sources.yaml"
    shutil.copy2(config_loader.TEMPLATES_DIR / "config" / "sources.example.yaml", sources_cfg_path)

    return {
        "bank_dir": bank_dir,
        "db_path": db_path,
        "apply_cfg_path": apply_cfg_path,
        "ops_cfg_path": ops_cfg_path,
        "profile_cfg_path": profile_cfg_path,
        "filters_cfg_path": filters_cfg_path,
        "sources_cfg_path": sources_cfg_path,
    }


def _make_app(fx: dict[str, Any], tmp_path: Path):
    return dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        profile_path=fx["profile_cfg_path"],
        filters_path=fx["filters_cfg_path"],
        sources_path=fx["sources_cfg_path"],
        resume_bank_dir=fx["bank_dir"],
        tailored_dir=tmp_path / "tailored_resumes",
        queue_dir=tmp_path / "queue",
        csv_path=tmp_path / "tailored_resumes" / "batch_summary.csv",
        digest_dir=tmp_path / "data" / "digests",
        backup_dir=tmp_path / "data" / "backups",
        project_root=tmp_path,
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_latex_editor_assets_served_and_offline_clean(tmp_path: Path) -> None:
    fx = _seed_profile_fx(tmp_path)
    client = TestClient(_make_app(fx, tmp_path))

    html = client.get("/").text
    styles = client.get("/static/styles.css").text
    le_css = client.get("/static/latex_editor.css").text
    le_js = client.get("/static/latex_editor.js").text
    app_js = client.get("/static/app.js").text

    assert '<link rel="stylesheet" href="/static/latex_editor.css">' in html
    assert '<script src="/static/latex_editor.js"></script>' in html
    assert html.index("/static/latex_editor.js") < html.index("/static/app.js")

    for asset in (le_css, le_js):
        assert "http://" not in asset
        assert "https://" not in asset
        assert "about:blank" not in asset
        assert "cdn." not in asset.lower()

    # Concise Selection Limits labels and one-line CSS rules
    for lbl in ("Max Exp", "Exp Bullets", "Max Projects", "Proj Bullets", "Max Skills", "Max Pubs"):
        assert lbl in html
    assert "rb-limits-grid-6" in html
    assert 'id="rb-advanced-layout"' in html
    assert "Min Page Fill Ratio" in html
    assert ".rb-limits-grid.rb-limits-grid-6" in styles
    rb_js = client.get("/static/resume_bank_tab.js").text
    assert "window.LatexEditor" in le_js
    assert "attachLatexField" in rb_js


def test_profile_limits_one_line_and_latex_editor_browser_e2e(tmp_path: Path) -> None:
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
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.click('button.tab-btn[data-tab="resume-bank"]')
            page.wait_for_selector("#rb-panel-header.active")

            # 1. Selection Limits One-Line Invariant at 1024px, 1280px, 1440px
            for width in (1280, 1440, 1024):
                page.set_viewport_size({"width": width, "height": 900})
                box_tops = page.evaluate(
                    """() => Array.from(
                        document.querySelectorAll('#rb-panel-header .rb-limits-grid.rb-limits-grid-6 .filter-group')
                    ).map(el => {
                        const r = el.getBoundingClientRect();
                        return { top: Math.round(r.top), bottom: Math.round(r.bottom), width: Math.round(r.width) };
                    })"""
                )
                assert len(box_tops) == 6
                tops = {b["top"] for b in box_tops}
                assert len(tops) == 1, f"Expected all 6 Selection Limits on one line at {width}px, got {box_tops}"
                assert all(b["width"] >= 70 for b in box_tops)

            # Mobile viewport wraps gracefully without overflowing Selection Limits card
            page.set_viewport_size({"width": 375, "height": 812})
            limits_overflow = page.evaluate(
                """() => {
                    const grid = document.querySelector('#rb-panel-header .rb-limits-grid.rb-limits-grid-6');
                    const r = grid.getBoundingClientRect();
                    return grid.scrollWidth > grid.clientWidth + 2 || r.width > window.innerWidth;
                }"""
            )
            assert not limits_overflow
            mobile_rows = page.evaluate(
                """() => new Set(
                    Array.from(document.querySelectorAll('#rb-panel-header .rb-limits-grid.rb-limits-grid-6 .filter-group'))
                        .map(el => Math.round(el.getBoundingClientRect().top))
                ).size"""
            )
            assert mobile_rows >= 2
            page.set_viewport_size({"width": 1280, "height": 900})

            # 2. Default modes: Experience bullets in Rich mode; Template in Raw mode
            page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
            page.wait_for_selector("#rb-panel-experience.active")
            first_bullet_rich = page.locator("#rb-experience-list .rb-bullet-card .le-rich-surface").first
            first_bullet_rich.wait_for(state="visible")
            assert first_bullet_rich.is_visible()
            assert "95%" in first_bullet_rich.inner_text()
            assert "95\\%" not in first_bullet_rich.inner_text()

            page.click('button.rb-subtab-btn[data-rb-subtab="template"]')
            page.wait_for_selector("#rb-panel-template.active")
            assert page.locator("#rb-template-editor").is_visible()
            tpl_rich = page.locator("#rb-panel-template .le-rich-surface")
            assert not tpl_rich.is_visible()
            assert page.locator("#rb-panel-template .le-mode-btn").inner_text().strip() == "Rich"

            # Toggle Template Raw -> Rich -> Raw without corrupting template.tex
            tpl_before = page.locator("#rb-template-editor").input_value()
            page.locator("#rb-panel-template .le-mode-btn").click()
            assert tpl_rich.is_visible()
            page.locator("#rb-panel-template .le-mode-btn").click()
            assert page.locator("#rb-template-editor").is_visible()
            assert page.locator("#rb-template-editor").input_value() == tpl_before

            # 3. Formatting buttons + special character escaping + round-trip in Experience bullet
            page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
            first_wrap = page.locator("#rb-experience-list .rb-bullet-card .le-wrap").first
            rich_box = first_wrap.locator(".le-rich-surface")
            rich_box.click()

            # Replace contents via keyboard/DOM and test formatting commands + escaping
            page.evaluate(
                """() => {
                    const surf = document.querySelector('#rb-experience-list .rb-bullet-card .le-rich-surface');
                    surf.textContent = 'Bold Italic Under Code Sup Sub SmallCaps Link 100% R&D #1 _v $5 ~x ^2';
                    surf.dispatchEvent(new Event('input', { bubbles: true }));
                }"""
            )
            raw_after_typing = page.locator("#rb-experience-list .rb-bullet-card textarea").first.input_value()
            assert r"100\%" in raw_after_typing
            assert r"R\&D" in raw_after_typing
            assert r"\#1" in raw_after_typing
            assert r"\_v" in raw_after_typing
            assert r"\$5" in raw_after_typing
            assert r"\textasciitilde{}x" in raw_after_typing
            assert r"\textasciicircum{}2" in raw_after_typing

            # Select specific words and apply each formatting button
            for word, cmd in [
                ("Bold", "bold"),
                ("Italic", "italic"),
                ("Under", "underline"),
                ("Code", "code"),
                ("Sup", "sup"),
                ("Sub", "sub"),
                ("SmallCaps", "sc"),
            ]:
                page.evaluate(
                    """([targetWord]) => {
                        const surf = document.querySelector('#rb-experience-list .rb-bullet-card .le-rich-surface');
                        const walker = document.createTreeWalker(surf, NodeFilter.SHOW_TEXT);
                        let n;
                        while ((n = walker.nextNode())) {
                            const idx = n.nodeValue.indexOf(targetWord);
                            if (idx !== -1) {
                                const r = document.createRange();
                                r.setStart(n, idx);
                                r.setEnd(n, idx + targetWord.length);
                                const sel = window.getSelection();
                                sel.removeAllRanges();
                                sel.addRange(r);
                                break;
                            }
                        }
                    }""",
                    [word],
                )
                first_wrap.locator(f'button[data-le-cmd="{cmd}"]').click()

            # Apply Link via popover
            page.evaluate(
                """() => {
                    const surf = document.querySelector('#rb-experience-list .rb-bullet-card .le-rich-surface');
                    const walker = document.createTreeWalker(surf, NodeFilter.SHOW_TEXT);
                    let n;
                    while ((n = walker.nextNode())) {
                        const idx = n.nodeValue.indexOf('Link');
                        if (idx !== -1) {
                            const r = document.createRange();
                            r.setStart(n, idx);
                            r.setEnd(n, idx + 4);
                            const sel = window.getSelection();
                            sel.removeAllRanges();
                            sel.addRange(r);
                            break;
                        }
                    }
                }"""
            )
            first_wrap.locator('button[data-le-cmd="link"]').click()
            first_wrap.locator('.le-link-popover input[aria-label="Link URL"]').fill("https://example.com/my_repo")
            first_wrap.locator('.le-link-popover button:has-text("Apply")').click()

            formatted_tex = page.locator("#rb-experience-list .rb-bullet-card textarea").first.input_value()
            assert r"\textbf{Bold}" in formatted_tex
            assert r"\textit{Italic}" in formatted_tex
            assert r"\underline{Under}" in formatted_tex
            assert r"\texttt{Code}" in formatted_tex
            assert r"\textsuperscript{Sup}" in formatted_tex
            assert r"\textsubscript{Sub}" in formatted_tex
            assert r"\textsc{SmallCaps}" in formatted_tex
            assert r"\href{https://example.com/my_repo}{Link}" in formatted_tex

            # Clear formatting on 'Bold'
            page.evaluate(
                """() => {
                    const surf = document.querySelector('#rb-experience-list .rb-bullet-card .le-rich-surface');
                    const strong = surf.querySelector('strong');
                    const r = document.createRange();
                    r.selectNodeContents(strong);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(r);
                }"""
            )
            first_wrap.locator('button[data-le-cmd="clear"]').click()
            after_clear = page.locator("#rb-experience-list .rb-bullet-card textarea").first.input_value()
            assert r"\textbf{Bold}" not in after_clear
            assert "Bold" in after_clear

            # Save Experience and confirm backend validation accepts all generated LaTeX
            with page.expect_response("**/api/resume-bank/all") as exp_save_resp:
                page.click("#rb-save-all-btn")
            assert exp_save_resp.value.status == 200
            page.wait_for_function("() => !document.querySelector('#rb-save-all-btn')?.disabled")
            reloaded = resume_bank.load_resume_bank(fx["bank_dir"])
            assert r"\textit{Italic}" in reloaded.experiences[0].bullets[0].text
            assert r"\href{https://example.com/my_repo}{Link}" in reloaded.experiences[0].bullets[0].text

            # 4. Education notes natural Enter bullet creation
            page.click('button.rb-subtab-btn[data-rb-subtab="education"]')
            page.wait_for_selector("#rb-panel-education.active")
            edu_notes_rich = page.locator("#rb-education-list .le-bullet-notes .le-rich-surface").first
            edu_notes_rich.click()
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            page.keyboard.type("Dean's Honors List (Top 5%)")
            edu_notes_raw = page.locator("#rb-education-list .le-bullet-notes textarea").first.input_value()
            assert "GPA: 3.85/4.00\nDean's Honors List (Top 5\\%)" == edu_notes_raw

            with page.expect_response("**/api/resume-bank/all") as edu_save_resp:
                page.click("#rb-save-all-btn")
            assert edu_save_resp.value.status == 200
            page.wait_for_function("() => !document.querySelector('#rb-save-all-btn')?.disabled")
            reloaded_edu = resume_bank.load_resume_bank(fx["bank_dir"])
            assert list(reloaded_edu.educations[0].notes) == [
                "GPA: 3.85/4.00",
                r"Dean's Honors List (Top 5\%)",
            ]

            # 5. Backspace merge in Education notes + Single-bullet Enter guard
            edu_notes_second_li = page.locator("#rb-education-list .le-bullet-notes .le-note-item").nth(1)
            edu_notes_second_li.click()
            page.keyboard.press("Home")
            page.keyboard.press("Backspace")
            merged_raw = page.locator("#rb-education-list .le-bullet-notes textarea").first.input_value()
            assert "\n" not in merged_raw
            assert "GPA: 3.85/4.00Dean's Honors List" in merged_raw

            page.click('button.rb-subtab-btn[data-rb-subtab="projects"]')
            page.wait_for_selector("#rb-panel-projects.active")
            proj_bullet_rich = page.locator("#rb-project-editor .rb-bullet-card .le-rich-surface").first
            assert proj_bullet_rich.is_visible()
            proj_bullet_rich.click()
            page.keyboard.press("Enter")
            assert page.locator("#rb-project-editor .rb-bullet-card .le-rich-surface ul").count() == 0

            # 6. Skills category display label & inline Raw/Rich toggle + lossless round-trip
            page.click('button.rb-subtab-btn[data-rb-subtab="skills"]')
            page.wait_for_selector("#rb-panel-skills.active")
            ai_cat_rich = page.locator("#rb-skill-categories-list .le-wrap.le-inline .le-rich-surface").nth(1)
            assert ai_cat_rich.is_visible()
            assert ai_cat_rich.inner_text().strip() == "AI & ML"
            ai_cat_rich.click()
            page.locator("#rb-skill-categories-list .le-wrap.le-inline.is-focused .le-mode-btn").click()
            ai_cat_input = page.locator("#rb-skill-categories-list .le-wrap.le-inline .le-editor-body > input").nth(1)
            assert ai_cat_input.is_visible()
            assert ai_cat_input.input_value() == r"AI \& ML"

            # Lossless round-trip via UI Raw -> Rich -> Raw for math, nested macros, href URLs
            page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
            page.wait_for_selector("#rb-panel-experience.active")
            rt_wrap = page.locator("#rb-experience-list .rb-bullet-card .le-wrap").nth(1)
            rt_textarea = rt_wrap.locator(".le-editor-body > textarea")
            rt_rich = rt_wrap.locator(".le-rich-surface")
            rt_mode_btn = rt_wrap.locator(".le-mode-btn")
            samples = [
                r"Reduced P99 by 40\% using $O(n \log n)$ and \emph{async} queues.",
                r"\href{https://example.com/a_b?x=1&y=2}{\textbf{Docs}}",
                r"\textbf{\textit{Nested}} 100\% \textasciitilde{}50 \textasciicircum{}2",
            ]
            for sample in samples:
                rt_mode_btn.click()  # Rich -> Raw
                assert rt_textarea.is_visible()
                rt_textarea.fill(sample)
                rt_mode_btn.click()  # Raw -> Rich
                assert rt_rich.is_visible()
                # Trigger an input sync (append space then backspace) to verify serialization
                rt_rich.click()
                page.keyboard.press("End")
                page.keyboard.type(" ")
                page.keyboard.press("Backspace")
                assert rt_textarea.input_value() == sample

            # Toggle mutually-exclusive sup <-> sub inside existing sup/sub selection
            rt_mode_btn.click()  # Rich -> Raw
            rt_textarea.fill(r"\textsuperscript{2}")
            rt_mode_btn.click()  # Raw -> Rich
            page.evaluate(
                """() => {
                    const surf = document.querySelectorAll('#rb-experience-list .rb-bullet-card .le-rich-surface')[1];
                    const sup = surf.querySelector('sup');
                    const r = document.createRange();
                    r.selectNodeContents(sup);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(r);
                }"""
            )
            rt_wrap.locator('button[data-le-cmd="sub"]').click()
            assert rt_textarea.input_value() == r"\textsubscript{2}"
            rt_wrap.locator('button[data-le-cmd="sup"]').click()
            assert rt_textarea.input_value() == r"\textsuperscript{2}"

            # Toggle theme Light/Dark cleanly
            page.click("#theme-toggle-btn")
            assert page_errors == [], f"Unexpected JS page errors: {page_errors}"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
