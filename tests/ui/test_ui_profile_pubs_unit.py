from __future__ import annotations

from pathlib import Path
import re

from tests.ui.test_latex_editor_unit import STATIC_DIR, _with_dashboard_page


def test_zero_external_cdn_links_in_new_and_modified_static_assets() -> None:
    forbidden_re = re.compile(
        r"(cdn\.|unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com"
        r"|fonts\.googleapis\.com|fonts\.gstatic\.com"
        r"|<script[^>]+src=[\"']https?://"
        r"|<link[^>]+href=[\"']https?://"
        r"|url\([\"']?https?://)",
        re.IGNORECASE,
    )
    for fname in ("index.html", "app.js", "profile_publications.js", "profile_publications.css"):
        content = (STATIC_DIR / fname).read_text(encoding="utf-8")
        match = forbidden_re.search(content)
        assert match is None, f"Found external CDN/URL reference in {fname}: {match.group(0)}"

    css = (STATIC_DIR / "profile_publications.css").read_text(encoding="utf-8")
    assert "http://" not in css
    assert "https://" not in css


def test_publications_subtab_strictly_between_education_and_skills(tmp_path: Path) -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    edu_idx = html.index('data-rb-subtab="education"')
    pub_idx = html.index('data-rb-section="publications"')
    skills_idx = html.index('data-rb-subtab="skills"')
    assert edu_idx < pub_idx < skills_idx

    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")

        order = page.evaluate(
            """() => Array.from(document.querySelectorAll('.rb-subtab-btn')).map(b => ({
                subtab: b.dataset.rbSubtab || null,
                section: b.dataset.rbSection || null,
                text: b.textContent.trim(),
            }))"""
        )
        subtabs = [item["subtab"] for item in order]
        assert "education" in subtabs
        assert "publications" in subtabs
        assert "skills" in subtabs
        edu_pos = subtabs.index("education")
        pub_pos = subtabs.index("publications")
        skills_pos = subtabs.index("skills")
        assert pub_pos == edu_pos + 1
        assert skills_pos == pub_pos + 1
        assert order[pub_pos]["section"] == "publications"
        assert order[pub_pos]["text"] == "Publications"

        page.click('button.rb-subtab-btn[data-rb-section="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        assert not page.locator("#rb-panel-header").evaluate("el => el.classList.contains('active')")

    _with_dashboard_page(tmp_path, check)


def test_publications_card_ui_editors_plain_inputs_no_bullets_and_crud(tmp_path: Path) -> None:
    def check(page, _fx):
        with page.expect_response(lambda r: r.url.endswith("/api/resume-bank") and r.request.method == "GET"):
            page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.click('button.rb-subtab-btn[data-rb-section="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")

        # Remove any seeded template entries to verify empty state
        while page.locator("#rb-publications-list .rb-pub-card").count() > 0:
            page.locator('#rb-publications-list .rb-pub-card button:has-text("Remove")').first.click()
        assert "No publication entries yet." in page.locator("#rb-publications-list").inner_text()

        # Add two publications
        page.click("#rb-add-pub-btn")
        page.click("#rb-add-pub-btn")
        page.wait_for_selector("#rb-publications-list .rb-pub-card")
        assert page.locator("#rb-publications-list .rb-pub-card").count() == 2

        # Inspect first card structure:
        # - Rich LatexEditor attached to Title, Authors, Venue, Format, Notes (5 total)
        # - Plain inputs (no .le-wrap) for ID, Link, Tags (3 total)
        # - Pinned checkbox and Remove button
        # - NO bullet UI anywhere in #rb-panel-publications
        structure = page.evaluate(
            """() => {
                const panel = document.querySelector('#rb-panel-publications');
                const card = panel.querySelector('.rb-pub-card');
                const richWraps = Array.from(card.querySelectorAll('.le-wrap'));
                const richPlaceholders = richWraps.map(w => w.querySelector('input.le-hidden-raw')?.placeholder || '');
                const plainInputs = Array.from(card.querySelectorAll('input[type="text"]'))
                    .filter(inp => !inp.closest('.le-wrap'))
                    .map(inp => inp.placeholder);
                const bullets = panel.querySelectorAll('.rb-bullet-card, [data-bullet-mode], .rb-add-bullet-btn');
                const hasRemove = Array.from(card.querySelectorAll('button')).some(b => b.textContent.trim() === 'Remove');
                const hasPinned = Boolean(card.querySelector('input[type="checkbox"]'));
                return {
                    richCount: richWraps.length,
                    allRichMode: richWraps.every(w => !w.classList.contains('is-raw') && Boolean(w.querySelector('.le-rich-surface'))),
                    richPlaceholders,
                    plainInputs,
                    bulletCount: bullets.length,
                    hasRemove,
                    hasPinned,
                };
            }"""
        )
        assert structure["richCount"] == 5
        assert structure["allRichMode"] is True
        assert structure["bulletCount"] == 0
        assert structure["hasRemove"] is True
        assert structure["hasPinned"] is True
        for expected_ph in ("Title", "comma-separated", "Venue / Journal", "Journal, Conference", "Optional notes"):
            assert any(expected_ph in ph for ph in structure["richPlaceholders"]), (
                f"Missing rich LatexEditor for {expected_ph}: {structure['richPlaceholders']}"
            )
        assert len(structure["plainInputs"]) == 2
        assert any("https://" in ph for ph in structure["plainInputs"])
        assert any("tags" in ph.lower() for ph in structure["plainInputs"])

        # Populate first publication via rich editors and plain inputs, then save
        page.evaluate(
            """() => {
                const card = document.querySelector('#rb-publications-list .rb-pub-card');
                const setPlain = (phSubstr, val) => {
                    const inp = Array.from(card.querySelectorAll('input[type="text"]'))
                        .find(i => !i.closest('.le-wrap') && i.placeholder.includes(phSubstr));
                    inp.value = val;
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                };
                const setRich = (phSubstr, val) => {
                    const wrap = Array.from(card.querySelectorAll('.le-wrap'))
                        .find(w => (w.querySelector('input.le-hidden-raw')?.placeholder || '').includes(phSubstr));
                    const surface = wrap.querySelector('.le-rich-surface');
                    surface.textContent = val;
                    surface.dispatchEvent(new Event('input', { bubbles: true }));
                };
                setPlain('https://', 'https://arxiv.org/abs/2501.00001');
                setPlain('tags', 'ml, systems');
                card.querySelector('input[type="checkbox"]').click();
                setRich('Title', 'Scaling Distributed Systems');
                setRich('comma-separated', 'Jane Doe, John Smith');
                setRich('Venue / Journal', 'NeurIPS 2025');
                setRich('Journal, Conference', 'Conference');
                setRich('Optional notes', 'Spotlight');
            }"""
        )

        # Remove second card before saving so only pub_neurips_2025 remains
        page.locator('#rb-publications-list .rb-pub-card').nth(1).locator('button:has-text("Remove")').click()
        assert page.locator("#rb-publications-list .rb-pub-card").count() == 1

        # Fetch current bank payload so the mocked PUT /api/resume-bank/publications
        # response returns a complete ResumeBank object for applyLoadedResumeBank().
        base_bank = page.evaluate("() => fetch('/api/resume-bank').then(r => r.json())")
        captured_pubs = []

        def handle_save_pubs(route):
            req_data = route.request.post_data_json
            captured_pubs.append(req_data)
            merged = dict(base_bank)
            merged["publications"] = req_data.get("publications", [])
            import json
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(merged),
            )

        page.route("**/api/resume-bank/all", handle_save_pubs)
        page.evaluate("() => { window.__pubSavedEvents = 0; window.addEventListener('pr:profile-saved', () => { window.__pubSavedEvents += 1; }); }")
        with page.expect_response("**/api/resume-bank/all") as save_resp:
            page.click("#rb-save-all-btn")
        assert save_resp.value.status == 200
        page.wait_for_timeout(300)
        page.unroute("**/api/resume-bank/all", handle_save_pubs)

        assert page.evaluate("() => window.__pubSavedEvents") >= 1
        assert len(captured_pubs) == 1
        saved_list = captured_pubs[0]["publications"]
        assert len(saved_list) == 1
        pub = saved_list[0]
        assert bool(pub["id"])
        assert pub["url"] == "https://arxiv.org/abs/2501.00001"
        assert pub["tags"] == ["ml", "systems"]
        assert pub["pinned"] is True
        assert pub["title"] == "Scaling Distributed Systems"
        assert pub["authors"] == "Jane Doe, John Smith"
        assert pub["venue"] == "NeurIPS 2025"
        assert pub["format"] == "Conference"
        assert pub["notes"] == "Spotlight"

    _with_dashboard_page(tmp_path, check)


def test_max_pubs_selection_limits_desktop_one_line_and_mobile_wrap(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")

        for width in (1024, 1280, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            metrics = page.evaluate(
                """() => {
                    const grid = document.querySelector('#rb-panel-header .rb-limits-grid');
                    const groups = Array.from(grid.querySelectorAll('.filter-group'));
                    const maxPubsInput = document.querySelector('#rb-limit-pubs');
                    return {
                        scrollOverflow: grid.scrollWidth > grid.clientWidth + 1,
                        hasMaxPubs: Boolean(maxPubsInput),
                        maxPubsMin: maxPubsInput ? maxPubsInput.getAttribute('min') : null,
                        items: groups.map(g => {
                            const r = g.getBoundingClientRect();
                            const lbl = g.querySelector('label');
                            const inp = g.querySelector('input');
                            return {
                                id: inp.id,
                                top: Math.round(r.top),
                                width: Math.round(r.width),
                                labelHeight: Math.round(lbl.getBoundingClientRect().height),
                            };
                        }),
                    };
                }"""
            )
            assert metrics["hasMaxPubs"] is True
            assert metrics["maxPubsMin"] == "0"
            assert not metrics["scrollOverflow"], f"Overflowed horizontally at {width}px"
            assert len(metrics["items"]) == 6
            tops = {item["top"] for item in metrics["items"]}
            assert len(tops) == 1, f"All 6 Selection Limits must sit on 1 row at {width}px: {metrics['items']}"
            assert any(item["id"] == "rb-limit-pubs" for item in metrics["items"])
            for item in metrics["items"]:
                assert item["labelHeight"] <= 24, f"Label wrapped at {width}px: {item}"

        # Mobile wrap at 375px
        page.set_viewport_size({"width": 375, "height": 812})
        mobile = page.evaluate(
            """() => {
                const grid = document.querySelector('#rb-panel-header .rb-limits-grid');
                const r = grid.getBoundingClientRect();
                const tops = new Set(
                    Array.from(grid.querySelectorAll('.filter-group'))
                        .map(g => Math.round(g.getBoundingClientRect().top))
                );
                return {
                    overflow: grid.scrollWidth > grid.clientWidth + 2 || r.right > window.innerWidth + 1,
                    rowCount: tops.size,
                };
            }"""
        )
        assert not mobile["overflow"], "Selection Limits overflowed horizontally at 375px"
        assert mobile["rowCount"] >= 2, f"Expected Selection Limits to wrap at 375px, got {mobile['rowCount']} rows"

    _with_dashboard_page(tmp_path, check)


def test_pinned_sections_defaults_persistence_and_normalize_helper(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        # Verify default checked state
        defaults = page.evaluate(
            """() => {
                const out = {};
                document.querySelectorAll('#rb-pinned-sections-list input[data-pinned-section]').forEach(cb => {
                    out[cb.dataset.pinnedSection] = cb.checked;
                });
                return out;
            }"""
        )
        assert defaults == {
            "experience": True,
            "education": True,
            "publications": False,
            "skills": True,
            "projects": False,
        }

        # Verify normalizePinnedSections helper handles array, partial object, and null
        # (Patchright runs page.evaluate in an isolated world, so evaluate the script there)
        pub_js = (STATIC_DIR / "profile_publications.js").read_text(encoding="utf-8")
        page.evaluate(pub_js)
        norm = page.evaluate(
            """() => ({
                fromNull: window.ProfilePublications.normalizePinnedSections(null),
                fromArray: window.ProfilePublications.normalizePinnedSections(['publications', 'skills']),
                fromObj: window.ProfilePublications.normalizePinnedSections({ experience: false, projects: true }),
            })"""
        )
        assert norm["fromNull"] == defaults
        assert norm["fromArray"] == {
            "experience": False,
            "education": False,
            "publications": True,
            "skills": True,
            "projects": False,
        }
        assert norm["fromObj"] == {
            "experience": False,
            "education": True,
            "publications": False,
            "skills": True,
            "projects": True,
        }

        # Toggle pinned sections + Max Pubs, save bank, verify request payload & pr:profile-saved
        page.locator('#rb-pinned-sections-list input[data-pinned-section="publications"]').check()
        page.locator('#rb-pinned-sections-list input[data-pinned-section="experience"]').uncheck()
        page.fill("#rb-limit-pubs", "4")

        captured_bank = []

        def handle_save_bank(route):
            captured_bank.append(route.request.post_data_json)
            route.continue_()

        page.route("**/api/resume-bank/all", handle_save_bank)
        page.evaluate("() => { window.__bankSavedEvents = 0; window.addEventListener('pr:profile-saved', () => { window.__bankSavedEvents += 1; }); }")
        with page.expect_response("**/api/resume-bank/all") as save_resp:
            page.click("#rb-save-all-btn")
        assert save_resp.value.status == 200
        page.wait_for_timeout(300)
        page.unroute("**/api/resume-bank/all", handle_save_bank)

        assert page.evaluate("() => window.__bankSavedEvents") >= 1
        assert len(captured_bank) == 1
        assert captured_bank[0]["bank"]["pinned_sections"] == {
            "experience": False,
            "education": True,
            "publications": True,
            "skills": True,
            "projects": False,
        }
        assert captured_bank[0]["bank"]["selection_limits"]["max_publications"] == 4

    _with_dashboard_page(tmp_path, check)


def test_restore_defaults_api_cancel_and_fallback_preserve_personal_info(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        # Save personal full name ('Ada Lovelace') first so it is persisted in bank,
        # then modify Max Pubs and Pinned Sections as unsaved changes before Restore Defaults.
        page.evaluate(
            """() => {
                const inp = document.querySelector('#rb-full-name');
                const surface = inp.closest('.le-wrap').querySelector('.le-rich-surface');
                surface.textContent = 'Ada Lovelace';
                surface.dispatchEvent(new Event('input', { bubbles: true }));
            }"""
        )
        with page.expect_response("**/api/resume-bank/all") as save_name_resp:
            page.click("#rb-save-all-btn")
        assert save_name_resp.value.status == 200
        page.wait_for_timeout(150)

        page.fill("#rb-limit-pubs", "7")
        page.locator('#rb-pinned-sections-list input[data-pinned-section="publications"]').check()
        page.locator('#rb-pinned-sections-list input[data-pinned-section="skills"]').uncheck()

        # 1. Dismissing confirm dialog cancels restore
        page.click("#rb-restore-defaults-btn")
        page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
        page.click("#ui-confirm-cancel-btn")
        page.wait_for_selector("#ui-confirm-modal.hidden", state="attached")
        assert page.locator("#rb-limit-pubs").input_value() == "7"
        assert page.locator('#rb-pinned-sections-list input[data-pinned-section="publications"]').is_checked() is True

        # 2. Accepting confirm dialog calls POST /api/resume-bank/restore-defaults
        def handle_restore_200(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body='{"pinned_sections":{"experience":true,"education":true,"publications":false,"skills":true,"projects":false},"selection_limits":{"max_publications":2}}',
            )

        page.route("**/api/resume-bank/restore-defaults", handle_restore_200)
        page.click("#rb-restore-defaults-btn")
        page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
        with page.expect_response("**/api/resume-bank/restore-defaults") as resp_info:
            page.click("#ui-confirm-ok-btn")
        assert resp_info.value.request.method == "POST"
        assert resp_info.value.status == 200
        page.wait_for_timeout(200)
        page.unroute("**/api/resume-bank/restore-defaults", handle_restore_200)

        # Personal info preserved; non-personal defaults restored
        assert page.locator("#rb-full-name").input_value() == "Ada Lovelace"
        assert page.locator("#rb-limit-pubs").input_value() == "2"
        assert page.locator('#rb-pinned-sections-list input[data-pinned-section="publications"]').is_checked() is False
        assert page.locator('#rb-pinned-sections-list input[data-pinned-section="skills"]').is_checked() is True

        # 3. Graceful fallback when endpoint returns 404
        page.fill("#rb-limit-pubs", "9")
        page.locator('#rb-pinned-sections-list input[data-pinned-section="projects"]').check()

        def handle_404(route):
            route.fulfill(status=404, content_type="application/json", body='{"detail":"Not Found"}')

        page.route("**/api/resume-bank/restore-defaults", handle_404)
        page.click("#rb-restore-defaults-btn")
        page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
        page.click("#ui-confirm-ok-btn")
        page.wait_for_timeout(250)
        page.unroute("**/api/resume-bank/restore-defaults", handle_404)

        assert page.locator("#rb-full-name").input_value() == "Ada Lovelace"
        assert page.locator("#rb-limit-pubs").input_value() == "3"
        assert page.locator('#rb-pinned-sections-list input[data-pinned-section="projects"]').is_checked() is False

    _with_dashboard_page(tmp_path, check)
