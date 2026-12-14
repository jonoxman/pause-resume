"""Structural and modularization tests for the frontend dashboard split."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"

NEW_MODULES = (
    "common.js",
    "shell.js",
    "jobs_tab.js",
    "qa_tab.js",
    "analytics_tab.js",
    "resume_bank_tab.js",
    "notifications_widget.js",
    "quick_actions.js",
    "quota_widget.js",
    "settings_sections.js",
    "settings_prompts.js",
    "tokens.css",
    "base.css",
)


def _extract_assets(index_html: str) -> tuple[list[str], list[str]]:
    css_hrefs = re.findall(r'<link[^>]+rel="stylesheet"[^>]+href="([^"]+)"', index_html)
    js_srcs = re.findall(r'<script[^>]+src="([^"]+)"', index_html)
    return css_hrefs, js_srcs


def test_modular_assets_exist_loaded_in_order_without_cdns():
    for filename in NEW_MODULES:
        path = STATIC_DIR / filename
        assert path.is_file(), f"Missing modular asset: {path}"
        content = path.read_text(encoding="utf-8")
        urls = [
            u
            for u in re.findall(r"https?://[^\s'\"`)]+", content)
            if u not in {"http://www.w3.org/2000/svg", "https://..."}
        ]
        assert not urls, f"Unexpected external URL(s) in {filename}: {urls}"

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css_hrefs, js_srcs = _extract_assets(index_html)

    assert css_hrefs[:2] == ["/static/tokens.css", "/static/base.css"]
    assert js_srcs[0] == "/static/common.js"

    for filename in NEW_MODULES:
        expected = f"/static/{filename}"
        if filename.endswith(".css"):
            assert expected in css_hrefs, f"{expected} not loaded in index.html"
        else:
            assert expected in js_srcs, f"{expected} not loaded in index.html"

    for asset in css_hrefs + js_srcs:
        assert asset.startswith("/static/"), f"Non-local asset reference in index.html: {asset}"


def test_sources_tab_has_no_mutation_observer_on_boards_tbody():
    sources_js = (STATIC_DIR / "sources_tab.js").read_text(encoding="utf-8")
    assert "MutationObserver" not in sources_js


def test_quick_actions_consumes_task_conflicts_from_api():
    qa_js = (STATIC_DIR / "quick_actions.js").read_text(encoding="utf-8")
    assert "/api/ops/tasks/current" in qa_js
    assert "task_conflicts" in qa_js
    assert "backend_to_tile_action" in qa_js


def test_coordinator_files_are_slimmed_down():
    app_lines = (STATIC_DIR / "app.js").read_text(encoding="utf-8").splitlines()
    topbar_lines = (STATIC_DIR / "topbar_widgets.js").read_text(encoding="utf-8").splitlines()
    settings_lines = (STATIC_DIR / "settings_tab.js").read_text(encoding="utf-8").splitlines()

    assert len(app_lines) <= 350
    assert len(topbar_lines) <= 80
    assert len(settings_lines) <= 800


def test_qa_tab_uses_answer_pool_naming_and_preserves_dom_and_hooks():
    qa_js = (STATIC_DIR / "qa_tab.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    assert "answerPoolState" in qa_js
    assert "loadAnswerPool" in qa_js
    assert "loadVault: loadAnswerPool" in qa_js

    for dom_id in (
        "vault-search",
        "vault-source-filter",
        "vault-count-label",
        "vault-list",
        "vault-add-toggle-btn",
        "vault-add-form",
        "vault-cancel-new-btn",
        "vault-save-new-btn",
        "vault-new-question",
        "vault-new-answer",
    ):
        assert dom_id in qa_js, f"Missing preserved DOM id {dom_id} in qa_tab.js"

    assert "loadVault: Qa.loadAnswerPool" in app_js
    assert "loadAnswerPool: Qa.loadAnswerPool" in app_js
