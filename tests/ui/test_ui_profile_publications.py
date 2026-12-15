from __future__ import annotations

from pathlib import Path
import re

from tests.ui.test_latex_editor_unit import STATIC_DIR, _with_dashboard_page


def test_profile_publications_zero_cdn_and_markup_contract() -> None:
    forbidden = re.compile(
        r"https?://(cdn\.|unpkg\.com|jsdelivr\.net|cdnjs\.|fonts\.googleapis\.com|fonts\.gstatic\.com)",
        re.IGNORECASE,
    )
    for fname in ("index.html", "profile_publications.js", "profile_publications.css"):
        content = (STATIC_DIR / fname).read_text(encoding="utf-8")
        assert forbidden.search(content) is None, f"Found external CDN URL in {fname}"

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'href="/static/profile_publications.css"' in html
    assert 'src="/static/profile_publications.js"' in html

    # Publications subtab placed between Education and Skills
    edu_idx = html.index('data-rb-subtab="education"')
    pub_idx = html.index('data-rb-section="publications"')
    skills_idx = html.index('data-rb-subtab="skills"')
    assert edu_idx < pub_idx < skills_idx

    # Max Pubs in Selection Limits, Pinned Sections, and Restore Defaults
    assert 'id="rb-limit-pubs"' in html
    assert 'id="rb-pinned-sections-list"' in html
    assert 'id="rb-restore-defaults-btn"' in html
    assert 'id="rb-panel-publications"' in html
    assert 'id="rb-add-pub-btn"' in html


def test_publications_ui_pinned_sections_restore_defaults_and_event(tmp_path: Path) -> None:
    def check(page, _fx):
        page.click('button.tab-btn[data-tab="resume-bank"]')
        page.wait_for_selector("#rb-panel-header.active")
        page.wait_for_selector("#rb-pinned-sections-list input[data-pinned-section]")

        # 1. Pinned Sections defaults: Experience, Education, Skills checked; Publications, Projects unchecked
        pinned_state = page.evaluate(
            """() => {
                const out = {};
                document.querySelectorAll('#rb-pinned-sections-list input[data-pinned-section]').forEach(cb => {
                    out[cb.dataset.pinnedSection] = cb.checked;
                });
                return out;
            }"""
        )
        assert pinned_state == {
            "experience": True,
            "education": True,
            "publications": False,
            "skills": True,
            "projects": False,
        }

        # 2. Modify personal full_name + pinned_sections + selection_limits, then Restore Defaults
        original_name = page.locator("#rb-full-name").input_value()
        page.fill("#rb-limit-pubs", "5")
        page.locator('#rb-pinned-sections-list input[data-pinned-section="publications"]').check()
        page.locator('#rb-pinned-sections-list input[data-pinned-section="experience"]').uncheck()

        page.click("#rb-restore-defaults-btn")
        page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
        with page.expect_response("**/api/resume-bank/restore-defaults") as restore_resp:
            page.click("#ui-confirm-ok-btn")
        assert restore_resp.value.status == 200
        page.wait_for_timeout(100)

        # Personal info untouched; pinned_sections & selection_limits restored
        assert page.locator("#rb-full-name").input_value() == original_name
        assert page.locator("#rb-limit-pubs").input_value() == "3"
        restored_pinned = page.evaluate(
            """() => {
                const out = {};
                document.querySelectorAll('#rb-pinned-sections-list input[data-pinned-section]').forEach(cb => {
                    out[cb.dataset.pinnedSection] = cb.checked;
                });
                return out;
            }"""
        )
        assert restored_pinned == {
            "experience": True,
            "education": True,
            "publications": False,
            "skills": True,
            "projects": False,
        }

        # 3. pr:profile-saved event dispatched on Resume Bank save
        page.evaluate("() => { window.__prProfileSavedCount = 0; window.addEventListener('pr:profile-saved', () => { window.__prProfileSavedCount += 1; }); }")
        with page.expect_response("**/api/resume-bank/all") as resp_info:
            page.click("#rb-save-all-btn")
        assert resp_info.value.status == 200, f"Save bank failed: {resp_info.value.status} {resp_info.value.text()}"
        page.wait_for_timeout(400)
        saved_count = page.evaluate("() => window.__prProfileSavedCount")
        assert saved_count >= 1, f"Expected pr:profile-saved >= 1, got {saved_count}"

        # 4. Publications subtab & card UI (no bullets, compact LatexEditor in rich mode on text fields)
        page.click('button.rb-subtab-btn[data-rb-section="publications"]')
        page.wait_for_selector("#rb-panel-publications.active")
        initial_pub_count = page.locator("#rb-publications-list .rb-pub-card").count()
        page.click("#rb-add-pub-btn")
        page.wait_for_selector("#rb-publications-list .rb-pub-card")
        assert page.locator("#rb-publications-list .rb-pub-card").count() == initial_pub_count + 1

        card_metrics = page.evaluate(
            """() => {
                const cards = document.querySelectorAll('#rb-publications-list .rb-pub-card');
                const card = cards[cards.length - 1];
                const richSurfaces = card.querySelectorAll('.le-wrap:not(.is-raw) .le-rich-surface');
                const bulletControls = card.querySelectorAll('.rb-bullet-card, [data-bullet-mode]');
                const labels = Array.from(card.querySelectorAll('label')).map(l => l.textContent.trim());
                return {
                    richCount: richSurfaces.length,
                    bulletCount: bulletControls.length,
                    labels,
                    hasRemove: Array.from(card.querySelectorAll('button')).some(b => b.textContent.trim() === 'Remove'),
                };
            }"""
        )
        # Title, Authors, Venue, Format, Notes -> 5 LatexEditor rich surfaces
        assert card_metrics["richCount"] == 5
        assert card_metrics["bulletCount"] == 0
        assert card_metrics["hasRemove"] is True
        for expected_lbl in ("Pinned", "Author(s)", "Venue / Journal", "Link", "Format", "Tags", "Notes"):
            assert expected_lbl in card_metrics["labels"]

        # Remove button deletes the card
        page.locator('#rb-publications-list .rb-pub-card button:has-text("Remove")').last.click()
        assert page.locator("#rb-publications-list .rb-pub-card").count() == initial_pub_count

    _with_dashboard_page(tmp_path, check)
