from __future__ import annotations

import copy
from pathlib import Path
import re
import shutil
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
import yaml

from resume_agent.core import config_loader, db
from resume_agent.ops import dashboard

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"
LATEX_EDITOR_JS = STATIC_DIR / "latex_editor.js"
LATEX_EDITOR_CSS = STATIC_DIR / "latex_editor.css"


def _seed_profile_fx(tmp_path: Path) -> dict[str, Any]:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)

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


def _with_sandbox_page(fn):
    """Launch headless Chromium with only latex_editor.css + latex_editor.js loaded."""
    patchright_sync = pytest.importorskip("patchright.sync_api")
    css_src = LATEX_EDITOR_CSS.read_text(encoding="utf-8")
    js_src = LATEX_EDITOR_JS.read_text(encoding="utf-8")
    with patchright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.set_content(
            f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>LatexEditor Sandbox</title>
<style>{css_src}</style>
</head>
<body>
<div id="host"></div>
</body>
</html>"""
        )
        # Patchright evaluates scripts in an isolated world; load LatexEditor there
        # so window.LatexEditor is directly testable alongside shared DOM events.
        page.evaluate(js_src)
        try:
            fn(page)
            assert page_errors == [], f"Unexpected JS page errors: {page_errors}"
        finally:
            browser.close()


def _with_dashboard_page(tmp_path: Path, fn):
    """Start local dashboard server and run fn(page) in headless Chromium."""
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
            try:
                fn(page, fx)
                assert page_errors == [], f"Unexpected JS page errors: {page_errors}"
            finally:
                browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# 1. Static hygiene, zero CDN links, and Selection Limits markup/CSS
# ---------------------------------------------------------------------------


def test_static_files_zero_external_cdn_and_offline_clean() -> None:
    forbidden_patterns = [
        r"cdn\.",
        r"unpkg\.com",
        r"jsdelivr\.net",
        r"cdnjs\.cloudflare\.com",
        r"fonts\.googleapis\.com",
        r"fonts\.gstatic\.com",
        r"<script[^>]+src=[\"']https?://",
        r"<link[^>]+href=[\"']https?://",
        r"url\([\"']?https?://",
        r"about:blank",
    ]
    combined_re = re.compile("|".join(forbidden_patterns), re.IGNORECASE)

    for fname in ("latex_editor.js", "latex_editor.css", "index.html", "styles.css", "app.js"):
        content = (STATIC_DIR / fname).read_text(encoding="utf-8")
        match = combined_re.search(content)
        assert match is None, f"Found external CDN/forbidden URL reference in {fname}: {match.group(0)}"

    # New LaTeX editor assets must contain zero http(s) URLs anywhere
    for fname in ("latex_editor.js", "latex_editor.css", "styles.css"):
        content = (STATIC_DIR / fname).read_text(encoding="utf-8")
        assert "http://" not in content
        assert "https://" not in content


def test_selection_limits_markup_concise_labels_and_css() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")

    expected_labels = [
        ("rb-limit-exp", "Max Experiences", "Max Exp"),
        ("rb-limit-exp-bullets", "Max Bullets per Experience", "Exp Bullets"),
        ("rb-limit-proj", "Max Projects", "Max Projects"),
        ("rb-limit-proj-bullets", "Max Bullets per Project", "Proj Bullets"),
        ("rb-limit-skills", "Max Skills per Category", "Max Skills"),
        ("rb-limit-pubs", "Max Publications", "Max Pubs"),
    ]
    for input_id, title_attr, short_label in expected_labels:
        pattern = rf'<label\s+for="{input_id}"\s+title="{re.escape(title_attr)}">{re.escape(short_label)}</label>'
        assert re.search(pattern, html), f"Missing concise Selection Limits label for {input_id}"

    assert 'class="rb-limits-grid rb-limits-grid-6"' in html
    assert '<details id="rb-advanced-layout"' in html
    assert 'for="rb-limit-fill" title="Min Page Fill Ratio">Min Page Fill Ratio</label>' in html
    assert ".rb-limits-grid.rb-limits-grid-6" in styles
    assert "repeat(auto-fit, minmax(76px, 1fr))" in styles
    assert "@media (max-width: 640px)" in styles


# ---------------------------------------------------------------------------
# 2. Selection Limits 1-line layout invariant & responsive mobile wrap
# ---------------------------------------------------------------------------


def test_selection_limits_desktop_one_line_and_mobile_wrap(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")

        for width in (1024, 1200, 1280, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            metrics = page.evaluate(
                """() => {
                    const grid = document.querySelector('#rb-panel-header .rb-limits-grid.rb-limits-grid-6');
                    const groups = Array.from(grid.querySelectorAll('.filter-group'));
                    return {
                        scrollOverflow: grid.scrollWidth > grid.clientWidth + 1,
                        items: groups.map(g => {
                            const r = g.getBoundingClientRect();
                            const lbl = g.querySelector('label');
                            const inp = g.querySelector('input');
                            const lr = lbl.getBoundingClientRect();
                            const ir = inp.getBoundingClientRect();
                            return {
                                top: Math.round(r.top),
                                width: Math.round(r.width),
                                labelHeight: Math.round(lr.height),
                                labelText: lbl.textContent.trim(),
                                inputWidth: Math.round(ir.width),
                                inputHeight: Math.round(ir.height),
                            };
                        }),
                    };
                }"""
            )
            assert not metrics["scrollOverflow"], f"Grid overflowed horizontally at {width}px"
            assert len(metrics["items"]) == 6
            tops = {item["top"] for item in metrics["items"]}
            assert len(tops) == 1, f"All 6 Selection Limits must sit on 1 row at {width}px: {metrics['items']}"
            for item in metrics["items"]:
                assert item["width"] >= 70
                assert item["labelHeight"] <= 24, f"Label wrapped at {width}px: {item}"
                assert item["inputWidth"] >= 60 and item["inputHeight"] >= 24

        for mobile_w in (375, 480):
            page.set_viewport_size({"width": mobile_w, "height": 812})
            mobile = page.evaluate(
                """() => {
                    const grid = document.querySelector('#rb-panel-header .rb-limits-grid.rb-limits-grid-6');
                    const r = grid.getBoundingClientRect();
                    const tops = new Set(
                        Array.from(grid.querySelectorAll('.filter-group'))
                            .map(g => Math.round(g.getBoundingClientRect().top))
                    );
                    return {
                        overflow: grid.scrollWidth > grid.clientWidth + 2 || r.right > window.innerWidth + 1,
                        rows: tops.size,
                    };
                }"""
            )
            assert not mobile["overflow"], f"Selection Limits overflowed at mobile width {mobile_w}px"
            assert mobile["rows"] >= 2, f"Expected multi-row wrap at mobile width {mobile_w}px"

    _with_dashboard_page(tmp_path, check)


# ---------------------------------------------------------------------------
# 3. window.LatexEditor escaping, conversion & repeated toggle round-trips
# ---------------------------------------------------------------------------


def test_latex_editor_escaping_and_repeated_toggle_roundtrips() -> None:
    def check(page):
        res = page.evaluate(
            """() => {
                const LE = window.LatexEditor;
                const chars = [
                    ["%", "\\\\%"],
                    ["&", "\\\\&"],
                    ["_", "\\\\_"],
                    ["#", "\\\\#"],
                    ["$", "\\\\$"],
                    ["~", "\\\\textasciitilde{}"],
                    ["^", "\\\\textasciicircum{}"],
                    ["{", "\\\\{"],
                    ["}", "\\\\}"],
                    ["\\\\", "\\\\textbackslash{}"],
                ];
                const singleEscapes = chars.map(([raw, expected]) => ({
                    raw,
                    expected,
                    actual: LE.escapeLatexText(raw),
                }));
                const combinedPlain = "100% R&D #1 _v $5 ~x ^2 {a} \\\\path";
                const combinedEscaped = LE.escapeLatexText(combinedPlain);

                // Null/undefined safety
                const nullEsc = LE.escapeLatexText(null);
                const undefEsc = LE.escapeLatexText(undefined);

                // Round-trip repeated Rich -> Raw -> Rich -> Raw toggles via controller
                const host = document.getElementById("host");
                const ta = document.createElement("textarea");
                const sample = "Saved 100\\\\% on R\\\\&D \\\\#1: v\\\\_2 costs \\\\$5, ~\\\\textasciitilde{}1, x\\\\textasciicircum{}2, \\\\{set\\\\}, C:\\\\textbackslash{}bin";
                ta.value = sample;
                host.appendChild(ta);

                const ctrl = LE.attach(ta, { defaultMode: "rich", multiline: false, inline: false });
                const states = [];
                for (let cycle = 0; cycle < 3; cycle++) {
                    // Rich -> Raw
                    ctrl.setMode("raw");
                    states.push({ step: `cycle${cycle}_raw1`, val: ta.value, mode: ctrl.getMode() });
                    // Raw -> Rich
                    ctrl.setMode("rich");
                    const surf = host.querySelector(".le-rich-surface");
                    // Trigger live DOM->LaTeX sync via input event
                    surf.dispatchEvent(new Event("input", { bubbles: true }));
                    states.push({ step: `cycle${cycle}_rich_sync`, val: ta.value, mode: ctrl.getMode(), text: surf.textContent });
                }
                ctrl.setMode("raw");
                states.push({ step: "final_raw", val: ta.value, mode: ctrl.getMode() });

                // Also test clicking the actual UI mode button repeatedly
                const modeBtn = host.querySelector(".le-mode-btn");
                const btnToggles = [];
                for (let i = 0; i < 4; i++) {
                    modeBtn.click();
                    btnToggles.push({ mode: ctrl.getMode(), val: ta.value });
                }

                // Plain text extraction
                const plainOut = LE.toPlainText("\\\\textbf{99\\\\%} R\\\\&D \\\\href{https://example.com}{Docs}");

                return {
                    singleEscapes,
                    combinedEscaped,
                    nullEsc,
                    undefEsc,
                    sample,
                    states,
                    btnToggles,
                    plainOut,
                };
            }"""
        )

        for entry in res["singleEscapes"]:
            assert entry["actual"] == entry["expected"], f"Mismatch for {entry['raw']}: {entry}"

        assert res["combinedEscaped"] == (
            r"100\% R\&D \#1 \_v \$5 \textasciitilde{}x \textasciicircum{}2 \{a\} \textbackslash{}path"
        )
        assert res["nullEsc"] == ""
        assert res["undefEsc"] == ""

        for st in res["states"]:
            assert st["val"] == res["sample"], f"Double-escape or drift at {st['step']}: {st['val']}"
        for bt in res["btnToggles"]:
            assert bt["val"] == res["sample"]

        assert res["plainOut"] == "99% R&D Docs"

    _with_sandbox_page(check)


def test_latex_editor_opaque_tokens_document_lists_and_malformed_inputs() -> None:
    def check(page):
        res = page.evaluate(
            """() => {
                const LE = window.LatexEditor;
                const host = document.getElementById("host");

                const cases = [
                    { latex: "Complexity $O(n \\\\log n)$ with tie A~B", opts: {} },
                    { latex: "Inline \\\\(a^2 + b^2 = c^2\\\\) equation", opts: {} },
                    { latex: "Line one\\\\\\\\Line two\\\\\\\\[2mm]Line three", opts: {} },
                    { latex: "Built with \\\\LaTeX{} and {grouped} and \\\\custom[opt]{arg}", opts: {} },
                    { latex: "% Header comment\\n\\\\textbf{Title}\\n% Footer", opts: { isDocument: true, multiline: true } },
                    {
                        latex: "\\\\begin{itemize}\\n  \\\\item First 100\\\\%\\n  \\\\item Second R\\\\&D\\n\\\\end{itemize}",
                        opts: { allowLists: true, multiline: true },
                    },
                    {
                        latex: "\\\\begin{enumerate}\\n  \\\\item Step 1\\n  \\\\item Step 2\\n\\\\end{enumerate}",
                        opts: { allowLists: true, multiline: true },
                    },
                ];

                const roundTrips = cases.map((c) => {
                    const box = document.createElement("div");
                    box.appendChild(LE.latexToFragment(c.latex, c.opts));
                    const rawTokens = Array.from(box.querySelectorAll(".le-latex-raw")).map(el => el.dataset.latexRaw);
                    const serialized = LE.domToLatex(box, c.opts);
                    return { input: c.latex, serialized, rawTokens, html: box.innerHTML };
                });

                // Malformed inputs should not throw
                const malformed = ["\\\\textbf{unclosed", "trailing\\\\", "{unbalanced", "\\\\href{only_url}"];
                const malformedOut = malformed.map((m) => {
                    const html = LE.latexToHtml(m, {});
                    return { m, html };
                });

                return { roundTrips, malformedOut };
            }"""
        )

        for rt in res["roundTrips"]:
            assert rt["serialized"] == rt["input"], f"Round-trip mismatch: {rt['serialized']!r} != {rt['input']!r}"

        # Verify opaque raw tokens were created for math, comments, line breaks, and unknown macros
        assert "$O(n \\log n)$" in res["roundTrips"][0]["rawTokens"]
        assert "~" in res["roundTrips"][0]["rawTokens"]
        assert r"\(a^2 + b^2 = c^2\)" in res["roundTrips"][1]["rawTokens"]
        assert r"\\" in res["roundTrips"][2]["rawTokens"]
        assert r"\\[2mm]" in res["roundTrips"][2]["rawTokens"]
        assert r"\LaTeX{}" in res["roundTrips"][3]["rawTokens"]
        assert "{grouped}" in res["roundTrips"][3]["rawTokens"]
        assert r"\custom[opt]{arg}" in res["roundTrips"][3]["rawTokens"]
        assert "% Header comment" in res["roundTrips"][4]["rawTokens"]
        assert '<ul class="le-rich-list">' in res["roundTrips"][5]["html"].lower()
        assert '<ol class="le-rich-list">' in res["roundTrips"][6]["html"].lower()
        assert len(res["malformedOut"]) == 4

    _with_sandbox_page(check)


# ---------------------------------------------------------------------------
# 4. Nested/combined formatting, splitting, link popover & Clear Formatting
# ---------------------------------------------------------------------------


def test_nested_combined_formatting_shortcuts_and_clear_formatting() -> None:
    def check(page):
        page.evaluate(
            """() => {
                const host = document.getElementById("host");
                const ta = document.createElement("textarea");
                ta.id = "fmt-ta";
                ta.value = "\\\\textbf{\\\\textit{BoldItalic}} \\\\emph{Emph} \\\\underline{Under} \\\\texttt{Code} \\\\textsuperscript{2} \\\\textsubscript{i} \\\\textsc{SmallCaps} \\\\href{https://example.com/a_b?x=1&y=2}{\\\\textbf{\\\\texttt{code_link}}}";
                host.appendChild(ta);
                window.LatexEditor.attach(ta, { defaultMode: "rich", multiline: false });
            }"""
        )

        # Verify initial rich -> raw preserves nested macros and \emph
        initial_roundtrip = page.evaluate(
            """() => {
                const ta = document.getElementById("fmt-ta");
                const surf = document.querySelector(".le-rich-surface");
                surf.dispatchEvent(new Event("input", { bubbles: true }));
                return {
                    val: ta.value,
                    hasStrongEm: Boolean(surf.querySelector("strong > em")),
                    hasEmphAttr: surf.querySelector('em[data-latex-cmd="emph"]')?.textContent,
                    hasLinkCode: Boolean(surf.querySelector("a > strong > code")),
                    hasSc: surf.querySelector("span.le-sc")?.textContent,
                    hasSup: surf.querySelector("sup")?.textContent,
                    hasSub: surf.querySelector("sub")?.textContent,
                };
            }"""
        )
        assert initial_roundtrip["hasStrongEm"] is True
        assert initial_roundtrip["hasEmphAttr"] == "Emph"
        assert initial_roundtrip["hasLinkCode"] is True
        assert initial_roundtrip["hasSc"] == "SmallCaps"
        assert initial_roundtrip["hasSup"] == "2"
        assert initial_roundtrip["hasSub"] == "i"
        assert r"\textbf{\textit{BoldItalic}}" in initial_roundtrip["val"]
        assert r"\emph{Emph}" in initial_roundtrip["val"]
        assert r"\href{https://example.com/a_b?x=1&y=2}{\textbf{\texttt{code\_link}}}" in initial_roundtrip["val"]

        # Test interactive shortcuts, partial unbold splitting, sup/sub mutual exclusion, and Clear Formatting
        page.evaluate(
            """() => {
                const ctrl = document.getElementById("fmt-ta")._latexEditor;
                ctrl.setValue("Hello World x2");
            }"""
        )
        surf = page.locator(".le-rich-surface")
        surf.click()

        def select_word(word: str):
            page.evaluate(
                """([w]) => {
                    const surf = document.querySelector(".le-rich-surface");
                    const walker = document.createTreeWalker(surf, NodeFilter.SHOW_TEXT);
                    let n;
                    while ((n = walker.nextNode())) {
                        const idx = n.nodeValue.indexOf(w);
                        if (idx !== -1) {
                            const r = document.createRange();
                            r.setStart(n, idx);
                            r.setEnd(n, idx + w.length);
                            const sel = window.getSelection();
                            sel.removeAllRanges();
                            sel.addRange(r);
                            return;
                        }
                    }
                    throw new Error("Word not found: " + w);
                }""",
                [word],
            )

        # Ctrl+B on "Hello World", then toggle Ctrl+B off on "World" -> splits strong!
        select_word("Hello World")
        page.keyboard.press("Control+b")
        assert page.locator("#fmt-ta").input_value() == r"\textbf{Hello World} x2"

        select_word("World")
        page.keyboard.press("Control+b")
        assert page.locator("#fmt-ta").input_value() == r"\textbf{Hello }World x2"

        # Ctrl+I and Ctrl+U combined on "World"
        select_word("World")
        page.keyboard.press("Control+i")
        select_word("World")
        page.keyboard.press("Control+u")
        val_after_iu = page.locator("#fmt-ta").input_value()
        assert val_after_iu in (
            r"\textbf{Hello }\underline{\textit{World}} x2",
            r"\textbf{Hello }\textit{\underline{World}} x2",
        )

        # Sup then Sub on "2" -> mutually exclusive
        select_word("2")
        page.locator('button[data-le-cmd="sup"]').click()
        assert r"\textsuperscript{2}" in page.locator("#fmt-ta").input_value()
        select_word("2")
        page.locator('button[data-le-cmd="sub"]').click()
        val_after_sub = page.locator("#fmt-ta").input_value()
        assert r"\textsubscript{2}" in val_after_sub
        assert r"\textsuperscript{2}" not in val_after_sub

        # Clear formatting on "World" removes both italic and underline
        select_word("World")
        page.locator('button[data-le-cmd="clear"]').click()
        val_after_clear = page.locator("#fmt-ta").input_value()
        assert r"\textit" not in val_after_clear
        assert r"\underline" not in val_after_clear
        assert r"\textbf{Hello }World x\textsubscript{2}" == val_after_clear

        # Link popover: reject unsafe javascript: URL, apply safe URL, then unlink
        select_word("World")
        page.keyboard.press("Control+k")
        assert page.locator(".le-link-popover").is_visible()
        page.locator('.le-link-popover input[aria-label="Link URL"]').fill("javascript:alert(1)")
        page.locator('.le-link-popover button:has-text("Apply")').click()
        # Popover stays open on unsafe URL
        assert page.locator(".le-link-popover").is_visible()

        page.locator('.le-link-popover input[aria-label="Link URL"]').fill("https://github.com/org/repo_1")
        page.locator('.le-link-popover button:has-text("Apply")').click()
        assert not page.locator(".le-link-popover").is_visible()
        assert r"\href{https://github.com/org/repo_1}{World}" in page.locator("#fmt-ta").input_value()

        # Re-open on link and click Unlink
        select_word("World")
        page.locator('button[data-le-cmd="link"]').click()
        assert page.locator('.le-link-popover button:has-text("Unlink")').is_visible()
        page.locator('.le-link-popover button:has-text("Unlink")').click()
        assert r"\href" not in page.locator("#fmt-ta").input_value()

    _with_sandbox_page(check)


# ---------------------------------------------------------------------------
# 5. Natural bullet editing (Education notes vs single-bullet cards)
# ---------------------------------------------------------------------------


def test_natural_bullet_editing_notes_and_single_bullet_modes() -> None:
    def check(page):
        page.evaluate(
            """() => {
                const host = document.getElementById("host");

                const notesTa = document.createElement("textarea");
                notesTa.id = "notes-ta";
                notesTa.value = "First note 100\\\\%";
                host.appendChild(notesTa);
                window.LatexEditor.attach(notesTa, {
                    defaultMode: "rich",
                    bulletMode: "notes",
                    multiline: true,
                    inline: false,
                });

                const singleTa = document.createElement("textarea");
                singleTa.id = "single-ta";
                singleTa.value = "Built API";
                host.appendChild(singleTa);
                window.LatexEditor.attach(singleTa, {
                    defaultMode: "rich",
                    bulletMode: "single",
                    multiline: false,
                    inline: false,
                });
            }"""
        )

        # Notes: Enter at end creates a new bullet, and Enter in the middle splits bullet into two <li> items
        notes_li = page.locator("#notes-ta").locator("xpath=ancestor::div[contains(@class,'le-wrap')]").locator(".le-note-item")
        assert notes_li.count() == 1
        notes_li.first.click()
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.keyboard.type("Second note")
        assert notes_li.count() == 2
        assert page.locator("#notes-ta").input_value() == "First note 100\\%\nSecond note"

        # Backspace at start of 2nd item merges back into 1st item
        notes_li.nth(1).click()
        page.keyboard.press("Home")
        page.keyboard.press("Backspace")
        assert notes_li.count() == 1
        assert page.locator("#notes-ta").input_value() == "First note 100\\%Second note"

        # Reset back and test mid-line Enter split
        page.evaluate(
            """() => {
                document.getElementById("notes-ta")._latexEditor.setValue("AlphaBeta 100\\\\%");
            }"""
        )
        notes_li.first.click()
        page.keyboard.press("Home")
        for _ in range(5):
            page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")
        assert notes_li.count() == 2
        assert page.locator("#notes-ta").input_value() == "Alpha\nBeta 100\\%"
        notes_li.nth(1).click()
        page.keyboard.press("Home")
        page.keyboard.press("Backspace")
        assert notes_li.count() == 1
        assert page.locator("#notes-ta").input_value() == "AlphaBeta 100\\%"

        # Backspace at start of the sole remaining item must NOT delete the <ul>/<li.le-note-item>
        notes_li.first.click()
        page.keyboard.press("Home")
        page.keyboard.press("Backspace")
        assert notes_li.count() == 1

        # Multi-line paste in notes strips bullet markers and creates separate <li> items
        page.evaluate(
            """() => {
                const wrap = document.getElementById("notes-ta").closest(".le-wrap");
                const surf = wrap.querySelector(".le-rich-surface");
                const li = surf.querySelector("li.le-note-item");
                li.innerHTML = "<br>";
                const r = document.createRange();
                r.setStart(li, 0);
                r.collapse(true);
                const sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(r);
                const dt = new DataTransfer();
                dt.setData("text/plain", "• GPA: 3.9/4.0\\n- Magna Cum Laude\\n* 100% Scholarship");
                surf.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
            }"""
        )
        assert notes_li.count() == 3
        assert page.locator("#notes-ta").input_value() == "GPA: 3.9/4.0\nMagna Cum Laude\n100\\% Scholarship"

        # Single-bullet mode: shows dot in Rich, hides in Raw, blocks Enter, flattens pasted newlines
        single_wrap = page.locator("#single-ta").locator("xpath=ancestor::div[contains(@class,'le-wrap')]")
        assert single_wrap.locator(".le-bullet-dot").is_visible()
        single_rich = single_wrap.locator(".le-rich-surface")
        single_rich.click()
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        assert "\n" not in page.locator("#single-ta").input_value()
        assert single_rich.locator("ul, div, br").count() == 0

        # Toggle single-bullet to Raw -> dot hidden; back to Rich -> dot visible
        single_wrap.locator(".le-mode-btn").click()
        assert not single_wrap.locator(".le-bullet-dot").is_visible()
        single_wrap.locator(".le-mode-btn").click()
        assert single_wrap.locator(".le-bullet-dot").is_visible()

    _with_sandbox_page(check)


# ---------------------------------------------------------------------------
# 6. Default modes across all Profile & Resume Bank subtabs
# ---------------------------------------------------------------------------


def test_profile_default_modes_across_all_subtabs(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")

        # Header tab: full name, contact items, link labels, section titles default to Rich; link URLs remain plain inputs
        page.locator("#rb-panel-header .le-wrap .le-rich-surface").first.wait_for(state="visible")
        assert page.locator("#rb-panel-header .le-wrap .le-rich-surface").first.is_visible()
        assert not page.locator("#rb-full-name").is_visible()
        assert page.locator("#rb-full-name").locator("xpath=ancestor::div[contains(@class,'le-wrap')]").locator(".le-mode-btn").inner_text().strip() == "Raw"
        assert page.locator('#rb-links-list input[placeholder="https://..."]').first.is_visible()

        # Experience tab: company/title/location/dates & bullets in Rich; YYYY-MM/tags remain plain inputs; short-code ID hidden
        page.click('button.rb-subtab-btn[data-rb-subtab="experience"]')
        page.wait_for_selector("#rb-panel-experience.active")
        exp_rich_count = page.locator("#rb-experience-list .le-wrap .le-rich-surface").count()
        assert exp_rich_count >= 5
        assert page.locator("#rb-experience-list .le-wrap.is-raw").count() == 0
        assert page.locator('#rb-experience-list input[placeholder="Role ID"]').count() == 0
        assert page.locator('#rb-experience-list input[placeholder="Start (YYYY-MM)"]').first.is_visible()

        # Education tab: institution/degree/field/dates/location/notes/coursework name in Rich; graduation YYYY-MM plain
        page.click('button.rb-subtab-btn[data-rb-subtab="education"]')
        page.wait_for_selector("#rb-panel-education.active")
        assert page.locator("#rb-education-list .le-bullet-notes .le-rich-surface").first.is_visible()
        assert page.locator("#rb-education-list .le-wrap.is-raw").count() == 0
        assert page.locator('#rb-education-list input[placeholder="Graduation (YYYY-MM)"]').first.is_visible()

        # Projects tab: name/dates/bullets in Rich; project URL & CSV fields plain
        page.click('button.rb-subtab-btn[data-rb-subtab="projects"]')
        page.wait_for_selector("#rb-panel-projects.active")
        assert page.locator("#rb-project-editor .rb-bullet-card .le-rich-surface").first.is_visible()
        assert page.locator("#rb-project-editor .le-wrap.is-raw").count() == 0
        assert page.locator('#rb-project-editor input[placeholder="Project URL (optional)"]').is_visible()

        # Skills tab: category labels & skill names in Rich; aliases plain
        page.click('button.rb-subtab-btn[data-rb-subtab="skills"]')
        page.wait_for_selector("#rb-panel-skills.active")
        assert page.locator("#rb-skill-categories-list .le-wrap .le-rich-surface").first.is_visible()
        assert page.locator("#rb-skills-list .le-wrap .le-rich-surface").first.is_visible()
        assert page.locator("#rb-panel-skills .le-wrap.is-raw").count() == 0
        assert page.locator('#rb-skills-list input[placeholder="aliases (comma-separated)"]').first.is_visible()

        # Template tab: #rb-template-editor defaults to Raw mode
        page.click('button.rb-subtab-btn[data-rb-subtab="template"]')
        page.wait_for_selector("#rb-panel-template.active")
        assert page.locator("#rb-panel-template .le-wrap.is-raw").count() == 1
        assert page.locator("#rb-template-editor").is_visible()
        assert not page.locator("#rb-panel-template .le-rich-surface").is_visible()
        assert page.locator("#rb-panel-template .le-mode-btn").inner_text().strip() == "Rich"

    _with_dashboard_page(tmp_path, check)


# ---------------------------------------------------------------------------
# 7. XSS safety on paste & malicious LaTeX href/HTML payloads
# ---------------------------------------------------------------------------


def test_xss_safety_paste_and_rendering() -> None:
    def check(page):
        res = page.evaluate(
            """() => {
                window.__xssTriggered = false;
                document.documentElement.dataset.xss = "clean";
                const LE = window.LatexEditor;
                const host = document.getElementById("host");

                // 1. latexToHtml on raw HTML/script string and unsafe \\href
                const htmlFromScript = LE.latexToHtml("<script>document.documentElement.dataset.xss='hit'<\\/script><img src=x onerror='document.documentElement.dataset.xss=1'>", {});
                const fragEvilHref = LE.latexToFragment("\\\\href{javascript:document.documentElement.dataset.xss='hit'}{Click}", {});
                const hrefBox = document.createElement("div");
                hrefBox.appendChild(fragEvilHref);
                const evilAnchorAttr = hrefBox.querySelector("a")?.getAttribute("href");

                // 2. Attach editor and simulate adversarial HTML + plain-text paste payloads
                const ta = document.createElement("textarea");
                host.appendChild(ta);
                LE.attach(ta, { defaultMode: "rich", multiline: false });
                const surf = host.querySelector(".le-rich-surface");

                const payloads = [
                    {
                        html: "<script>document.documentElement.dataset.xss='hit';<\\/script>",
                        plain: "<script>document.documentElement.dataset.xss='hit';</script>",
                    },
                    {
                        html: "<b>Bold</b><img src=x onerror='document.documentElement.dataset.xss=1'><svg onload='document.documentElement.dataset.xss=1'></svg>",
                        plain: "Bold",
                    },
                    {
                        html: "<a href='javascript:document.documentElement.dataset.xss=1'>ClickMe</a>",
                        plain: "ClickMe",
                    },
                    {
                        html: "<a href='data:text/html,<script>document.documentElement.dataset.xss=1</script>'>DataLink</a>",
                        plain: "DataLink",
                    },
                    {
                        html: "<span onclick='document.documentElement.dataset.xss=1' style='color:red'>Styled</span>",
                        plain: "Styled",
                    },
                ];

                const pasteResults = payloads.map((p) => {
                    surf.innerHTML = "";
                    const r = document.createRange();
                    r.selectNodeContents(surf);
                    r.collapse(true);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(r);

                    const dt = new DataTransfer();
                    dt.setData("text/html", p.html);
                    dt.setData("text/plain", p.plain);
                    surf.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));

                    const dangerousEls = surf.querySelectorAll("script, img, svg, iframe, object, embed, style").length;
                    const hasEventAttr = Array.from(surf.querySelectorAll("*")).some((el) =>
                        Array.from(el.attributes).some((attr) => attr.name.toLowerCase().startsWith("on"))
                    );
                    const unsafeLinks = Array.from(surf.querySelectorAll("a")).filter((a) => {
                        const h = (a.getAttribute("href") || "").trim().toLowerCase();
                        return h.startsWith("javascript:") || h.startsWith("data:") || h.startsWith("vbscript:");
                    }).length;

                    return {
                        dangerousEls,
                        hasEventAttr,
                        unsafeLinks,
                        innerHTML: surf.innerHTML,
                        rawValue: ta.value,
                    };
                });

                return {
                    xssTriggered: window.__xssTriggered,
                    domXssState: document.documentElement.dataset.xss,
                    htmlFromScript,
                    evilAnchorAttr,
                    pasteResults,
                };
            }"""
        )

        assert res["xssTriggered"] is False
        assert res["domXssState"] == "clean"
        assert "<script" not in res["htmlFromScript"].lower()
        assert "&lt;script&gt;" in res["htmlFromScript"]
        assert res["evilAnchorAttr"] == "#"

        for pr in res["pasteResults"]:
            assert pr["dangerousEls"] == 0, f"Dangerous tag survived paste: {pr['innerHTML']}"
            assert pr["hasEventAttr"] is False, f"Inline event handler survived paste: {pr['innerHTML']}"
            assert pr["unsafeLinks"] == 0, f"Unsafe href survived paste: {pr['innerHTML']}"

        # Verify <b>Bold</b> survived sanitization as <strong>Bold</strong> -> \textbf{Bold}
        assert r"\textbf{Bold}" in res["pasteResults"][1]["rawValue"]
        # Verify unsafe <a> stripped down to plain text ClickMe / DataLink
        assert "<a" not in res["pasteResults"][2]["innerHTML"].lower()
        assert "<a" not in res["pasteResults"][3]["innerHTML"].lower()

    _with_sandbox_page(check)
