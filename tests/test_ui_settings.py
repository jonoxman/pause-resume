from pathlib import Path

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def test_settings_tab_js_served_and_valid(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    client = TestClient(app)

    resp = client.get("/static/settings_tab.js")
    assert resp.status_code == 200
    js = resp.text

    # Zero external CDNs or about:blank
    assert "https://" not in js
    assert "http://" not in js
    assert "//cdn" not in js
    assert "about:blank" not in js

    # Subtabs and key settings controls
    for label in (
        '"Operations"',
        '"AI & Pipeline"',
        '"Browser"',
        '"Detection"',
        '"System"',
    ):
        assert label in js

    assert "rb-subtabs" in js
    assert "rb-subtab-btn" in js
    assert "bindResponsiveRow" in js
    assert 'window.addEventListener("pause-resume:tab"' in js
    assert 'window.addEventListener("pause-resume:refresh"' in js
    assert 'document.addEventListener("pause-resume:' not in js
    assert '"Save"' in js
    assert "Save Settings" not in js

    assert "tailor_batch_size" in js
    assert "max_tailor_per_run" in js
    assert "browser.headless" in js
    assert "safety.never_auto_submit" in js
    assert "safety.block_linkedin_automation" in js
    assert "next dashboard restart" in js
    assert "setup_scheduler.bat --install" in js
    assert "/api/settings" in js

    # Card / header / single-column setting-row layout
    for cls in (
        '"card"',
        '"card-header"',
        '"card-subtitle muted"',
        '"rb-panel-body"',
        '"setting-stack"',
        '"setting-row"',
        '"setting-row-label"',
        '"setting-row-control"',
        '"setting-row-hint"',
        '"setting-row settings-locked-row"',
        '"badge badge-accent"',
        '"badge badge-neutral"',
        '"settings-inline-notice"',
        '"settings-sticky-save-bar"',
        "settings-banner settings-banner-",
    ):
        assert cls in js

    # Legacy grid/chip classes removed
    for legacy in (
        "settings-card",
        "settings-grid",
        "settings-field",
        "settings-locked-item",
        "settings-chip",
    ):
        assert legacy not in js

    # Unified Detection tag box classes & behavior
    for tag_token in (
        '"tag-filter-row"',
        '"search"',
        '"Filter phrases..."',
        '"tag-box"',
        '"tag-pill"',
        '"tag-pill-remove"',
        '"aria-label", "Remove"',
        '"tag-inline-input"',
        '"Type phrase and press Enter..."',
        '"btn btn-secondary btn-sm tag-add-btn"',
        '"+ Add"',
        'e.key === "Enter"',
        "!items.includes(val)",
        "items.splice(idx, 1)",
        "toLowerCase().includes(needle)",
    ):
        assert tag_token in js


def test_architecture_doc_invariants() -> None:
    arch_path = Path(__file__).resolve().parent.parent / "docs" / "ARCHITECTURE.md"
    content = arch_path.read_text(encoding="utf-8")
    lines = content.splitlines()
    assert len(lines) < 120, f"ARCHITECTURE.md has {len(lines)} lines (must be < 120)"
    assert "\u2014" not in content, "ARCHITECTURE.md must contain zero em-dashes"
