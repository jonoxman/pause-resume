from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    return TestClient(app)


class _DOMTracker(HTMLParser):
    """Minimal HTML parser capturing element hierarchy, ids, classes, and text."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, object]] = []
        self.elements: list[dict[str, object]] = []
        self._void_tags = {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        ancestors = [e["id"] for e in self.stack if e.get("id")]
        node = {
            "tag": tag,
            "id": attr_map.get("id", ""),
            "classes": attr_map.get("class", "").split(),
            "attrs": attr_map,
            "ancestors": ancestors,
            "text_parts": [],
        }
        self.elements.append(node)
        if tag not in self._void_tags:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx]["tag"] == tag:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        for node in self.stack:
            node["text_parts"].append(data)

    def by_id(self, elem_id: str) -> dict[str, object] | None:
        for node in self.elements:
            if node["id"] == elem_id:
                return node
        return None


def _extract_css_block(css: str, selector: str) -> str:
    idx = css.index(selector)
    brace_start = css.index("{", idx)
    depth = 0
    for pos in range(brace_start, len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                return css[brace_start + 1 : pos]
    raise AssertionError(f"Unclosed CSS block for {selector}")


def test_settings_tab_js_served_and_valid(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    resp = client.get("/static/settings_tab.js")
    assert resp.status_code == 200
    js = resp.text

    # Zero external CDNs or about:blank
    assert "https://" not in js
    assert "http://" not in js
    assert "//cdn" not in js
    assert "about:blank" not in js

    # Subtabs and key settings controls ("Operations" moved to top-level Operations tab)
    assert '"Operations"' not in js
    assert '"operations"' not in js
    assert 'activeSubtab: "ai-pipeline"' in js
    for label in (
        '"Pipeline"',
        '"AI Settings"',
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

    sec_resp = client.get("/static/settings_sections.js")
    assert sec_resp.status_code == 200
    prompts_resp = client.get("/static/settings_prompts.js")
    assert prompts_resp.status_code == 200
    js = js + "\n" + sec_resp.text + "\n" + prompts_resp.text

    assert "tailor_batch_size" in js
    assert "max_tailor_per_run" in js
    assert "browser.headless" in js
    assert "safety.never_auto_submit" in js
    assert "safety.block_linkedin_automation" in js
    assert "next dashboard restart" in js
    assert "setup_scheduler.bat --install" not in js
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
        "showToast(",
    ):
        assert cls in js
    assert "settings-banner-success" not in js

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


def test_danger_zone_html_structure_and_copy(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200

    tracker = _DOMTracker()
    tracker.feed(resp.text)

    assert tracker.by_id("settings-panel-operations") is None

    ops_tab = tracker.by_id("tab-operations")
    assert ops_tab is not None

    danger_card = tracker.by_id("danger-zone-card")
    assert danger_card is not None
    assert "card" in danger_card["classes"]
    assert "danger-zone-card" in danger_card["classes"]
    assert "tab-operations" in danger_card["ancestors"]

    card_text = "".join(danger_card["text_parts"])
    assert "Danger Zone" in card_text
    assert "Destructive Actions" in card_text
    assert "Irreversible actions" in card_text

    warnings = [
        e
        for e in tracker.elements
        if "danger-zone-warning" in e["classes"]
        and "danger-zone-card" in e["ancestors"]
    ]
    assert len(warnings) == 1
    assert warnings[0]["attrs"].get("role") == "alert"
    warning_text = "".join(warnings[0]["text_parts"])
    assert "Warning:" in warning_text
    assert "destructive and irreversible" in warning_text

    subtitles = [
        e
        for e in tracker.elements
        if "danger-zone-subtitle" in e["classes"]
        and "danger-zone-card" in e["ancestors"]
    ]
    assert len(subtitles) == 1

    expected_buttons = {
        "reset-pipeline-data-btn": "Reset All Pipeline Data",
        "reset-pipeline-metadata-btn": "Clear Pipeline Metadata",
        "reset-user-data-btn": "Clear All Data & User Data",
        "reset-answer-pool-btn": "Reset Answer Pool",
    }
    for btn_id, expected_label in expected_buttons.items():
        btn = tracker.by_id(btn_id)
        assert btn is not None, f"Missing button #{btn_id}"
        assert btn["tag"] == "button"
        assert btn["attrs"].get("type") == "button"
        assert "btn" in btn["classes"]
        assert "btn-danger" in btn["classes"]
        assert "danger-zone-card" in btn["ancestors"]
        assert "".join(btn["text_parts"]).strip() == expected_label

    assert tracker.by_id("danger-zone-status-msg") is None


def test_danger_zone_light_and_dark_css_tokens_and_rules(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    tokens_resp = client.get("/static/tokens.css")
    assert tokens_resp.status_code == 200
    tokens_css = tokens_resp.text

    resp = client.get("/static/styles.css")
    assert resp.status_code == 200
    css = resp.text

    # Light theme danger tokens in :root
    light_root = _extract_css_block(tokens_css, ":root {")
    for token in ("--danger:", "--danger-soft:", "--danger-border:"):
        assert token in light_root

    # Dark theme danger tokens under both prefers-color-scheme and data-theme="dark"
    dark_media = _extract_css_block(tokens_css, "@media (prefers-color-scheme: dark)")
    assert ':root:not([data-theme="light"])' in dark_media
    for token in ("--danger:", "--danger-soft:", "--danger-border:"):
        assert token in dark_media

    dark_attr = _extract_css_block(tokens_css, ':root[data-theme="dark"]')
    for token in ("--danger:", "--danger-soft:", "--danger-border:"):
        assert token in dark_attr

    # Danger zone component rules use the theme CSS variables
    card_rule = _extract_css_block(css, ".danger-zone-card {")
    assert "var(--danger-border)" in card_rule
    assert "var(--danger)" in card_rule

    header_rule = _extract_css_block(css, ".danger-zone-card .card-header {")
    assert "var(--danger-soft)" in header_rule
    assert "var(--danger-border)" in header_rule

    header_h2_rule = _extract_css_block(css, ".danger-zone-card .card-header h2 {")
    assert "var(--danger)" in header_h2_rule

    subtitle_rule = _extract_css_block(css, ".danger-zone-subtitle {")
    assert "var(--danger)" in subtitle_rule

    warning_rule = _extract_css_block(css, ".danger-zone-warning {")
    assert "var(--danger-border)" in warning_rule
    assert "var(--danger-soft)" in warning_rule
    assert "var(--danger)" in warning_rule

    row_rule = _extract_css_block(css, ".danger-zone-row {")
    assert "var(--danger-border)" in row_rule

    base_resp = client.get("/static/base.css")
    assert base_resp.status_code == 200
    base_css = base_resp.text

    btn_hover_rule = _extract_css_block(base_css, ".btn-danger:hover:not(:disabled) {")
    assert "var(--danger-soft)" in btn_hover_rule
    assert "var(--danger)" in btn_hover_rule

    assert ".action-notice-bar" in css


def _extract_js_block(js: str, signature: str) -> str:
    idx = js.index(signature)
    brace_start = js.index("{", idx)
    depth = 0
    in_str: str | None = None
    escaped = False
    for pos in range(brace_start, len(js)):
        ch = js[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js[brace_start + 1 : pos]
    raise AssertionError(f"Unclosed JS block for {signature}")


def test_danger_zone_reset_buttons_confirm_endpoints_and_refresh_wiring(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/operations_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    # Both buttons listed in dangerResetIds and dangerConfigs
    expected_routes = {
        "reset-job-history-btn": "/api/ops/reset/job-history",
        "reset-everything-btn": "/api/ops/reset/user-data",
    }
    for btn_id, endpoint in expected_routes.items():
        assert f'"{btn_id}"' in js
        assert f'"{endpoint}"' in js
        block_match = re.search(
            rf'id:\s*"{re.escape(btn_id)}".*?formatResult:',
            js,
            flags=re.DOTALL,
        )
        assert block_match is not None, f"Missing dangerConfigs entry for {btn_id}"
        block = block_match.group(0)
        assert f'endpoint: "{endpoint}"' in block
        assert "confirmText:" in block
        assert "cannot be undone" in block.lower()
        assert "pendingText:" in block

    # Confirmation guard, confirm: true body, status updates, and state refreshes
    fn_body = _extract_js_block(js, "async function runDangerZoneReset(opts, triggerBtn)")

    assert "window.uiConfirm" in fn_body
    assert "window.confirm(opts.confirmText)" in fn_body
    assert "b.disabled = true;" in fn_body
    assert "b.disabled = false;" in fn_body
    assert "showToast(opts.pendingText" in fn_body
    assert "apiFetch(opts.endpoint" in fn_body
    assert 'method: "POST"' in fn_body
    assert "JSON.stringify({ confirm: true })" in fn_body
    assert "showToast(" in fn_body
    assert "if (opts.clearSelection" in fn_body
    assert "clearJobSelection" in fn_body
    for refresh_call in (
        "loadBackups()",
        "loadSummary()",
        "loadJobs()",
        "loadBoards()",
        "loadVault()",
        "loadAnalytics()",
        "loadFiltersMeta()",
        "loadHome()",
    ):
        assert refresh_call in fn_body


def test_settings_auto_draft_single_toggle_syncs_both_fields(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/settings_prompts.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    draft_match = re.search(
        r'createFieldGroup\("Answer Drafting"\);.*?container\.appendChild\(draftCard\.section\);',
        js,
        flags=re.DOTALL,
    )
    assert draft_match is not None
    draft_section = draft_match.group(0)

    assert '"Auto-Draft Unmatched Questions (AI)"' in draft_section
    assert "draft.enabled," in draft_section
    assert "draft.enabled = c;" in draft_section
    assert "draft.auto_draft_on_apply = c;" in draft_section
    assert "tags them 'Auto' in Q&A for review" in draft_section

    # Old separate Enabled / Auto Draft on Apply checkboxes must not exist
    assert '"Auto Draft on Apply"' not in js
    assert 'createFieldGroup("Answer Drafting");\n    addCheckboxField(draftCard.stack, "Enabled"' not in js


def test_architecture_doc_invariants() -> None:
    arch_path = Path(__file__).resolve().parents[2] / "docs" / "ARCHITECTURE.md"
    content = arch_path.read_text(encoding="utf-8")
    lines = content.splitlines()
    assert len(lines) < 120, f"ARCHITECTURE.md has {len(lines)} lines (must be < 120)"
    assert "\u2014" not in content, "ARCHITECTURE.md must contain zero em-dashes"


def test_settings_multipage_resume_controls_and_event(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    tab_resp = client.get("/static/settings_tab.js")
    sec_resp = client.get("/static/settings_sections.js")
    assert tab_resp.status_code == 200
    assert sec_resp.status_code == 200
    js = (tab_resp.text + "\n" + sec_resp.text).replace("\r\n", "\n")

    assert '"Allow multi-page resumes"' in js
    assert "pipe.allow_multi_page_resume" in js
    assert '"Maximum Resume Pages"' in js
    assert "pipe.max_resume_pages" in js
    assert 'min: 2' in js
    assert 'max: 5' in js
    assert 'step: 1' in js
    assert 'new CustomEvent("pr:settings-saved"' in js


def test_settings_reorg_pipeline_ai_settings_and_system_paths(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/settings_sections.js")
    tab_resp = client.get("/static/settings_tab.js")
    prompts_resp = client.get("/static/settings_prompts.js")
    assert resp.status_code == 200
    assert tab_resp.status_code == 200
    assert prompts_resp.status_code == 200
    js = (resp.text + "\n" + tab_resp.text + "\n" + prompts_resp.text).replace("\r\n", "\n")

    # 1. Pipeline sections match Quick Actions in exact order
    pipe_fn = _extract_js_block(js, "function renderAiPipeline(container, s)")
    section_titles = [
        "Find Jobs",
        "Pre-Filter",
        "Filter (AI)",
        "Tailor",
        "Apply",
        "Maintenance",
    ]
    indices = [pipe_fn.find(f'"{title}"') for title in section_titles]
    assert all(i != -1 for i in indices), f"Missing pipeline sections: {indices}"
    assert indices == sorted(indices), f"Pipeline sections out of order: {indices}"

    # New Find Jobs & Pre-Filter fields
    for key in (
        "pipe.discover_max_new_jobs",
        "pipe.discover_max_runtime_sec",
        "pipe.ingested_cache_ttl_days",
        "pipe.status_stale_days",
        "pipe.prefilter_batch_size",
        "pipe.run_stale_check_before_tailor",
        "pipe.run_answer_drafting",
        '"Run AI Answer Drafting"',
        "apply.limit",
        "apply.parallel_tabs",
    ):
        assert key in pipe_fn, f"Missing {key} in renderAiPipeline"

    # Low-level worker/timeout/threshold knobs & paths & LLM models hidden/moved out of renderAiPipeline
    for hidden_key in (
        "pipe.status_many_candidates_threshold",
        "pipe.fit_max_workers",
        "pipe.fit_timeout_sec",
        "pipe.tailor_max_workers",
        "pipe.tailor_timeout_sec",
        "maint.link_check_timeout_sec",
        "maint.link_check_max_workers",
        "pipe.lockfile_path",
        "pipe.digest_dir",
        "llm.fit_model",
        "llm.tailor_model",
    ):
        assert hidden_key not in pipe_fn

    # 2. System subtab hides internal paths/log rotation (UX-2.5)
    sys_fn = _extract_js_block(js, "function renderSystemScheduler(container, s)")
    assert "pipe.lockfile_path" not in sys_fn
    assert "pipe.digest_dir" not in sys_fn
    assert "pipe.run_stale_check_before_tailor" not in sys_fn
    assert "pipe.run_answer_drafting" not in sys_fn

    # 3. AI Settings holds single LLM config + Answer Drafting (UX-2.6)
    ai_fn = _extract_js_block(js, "function renderAiSettingsConfig(container, s)")
    for key in (
        "llm.default_model",
        "llm.cli_command",
        "draft.enabled",
    ):
        assert key in ai_fn, f"Missing {key} in renderAiSettingsConfig"
    for removed_key in (
        "llm.fit_model",
        "llm.tailor_model",
        "llm.tailor_fallback_model",
        "llm.answer_drafting_model",
        "llm.custom_site_assist_model",
    ):
        assert removed_key not in ai_fn


def test_owned_js_files_use_ai_copy_and_uiconfirm(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    # Verify user-facing LLM -> AI copy in owned JS modules
    sections_js = client.get("/static/settings_sections.js").text
    assert "LLM fit-scoring" not in sections_js
    assert "AI fit-scoring pass that evaluates PREFILTER_PASSED jobs before tailoring." in sections_js

    prompts_js = client.get("/static/settings_prompts.js").text
    assert '"LLM Configuration"' not in prompts_js
    assert '"AI Configuration"' in prompts_js

    # Verify all native confirm callers in owned JS files route through window.uiConfirm
    for static_path in (
        "/static/operations_tab.js",
        "/static/jobs_tab.js",
        "/static/jobs_enhancements.js",
        "/static/settings_tab.js",
        "/static/profile_publications.js",
    ):
        src = client.get(static_path).text
        assert "window.uiConfirm" in src, f"{static_path} should call window.uiConfirm"
        for line in src.splitlines():
            if "window.confirm(" in line:
                assert "Promise.resolve(window.confirm(" in line, (
                    f"Bare window.confirm without uiConfirm wrapper in {static_path}: {line}"
                )


def test_cross_slice_dashboard_uiconfirm_ai_copy_sparkle_and_tabs(tmp_path: Path) -> None:
    import re

    client = _make_client(tmp_path)
    static_dir = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static"

    # 1. Repo-wide check: zero bare browser confirm/alert popups across all dashboard JS files
    for js_path in sorted(static_dir.glob("*.js")):
        src = js_path.read_text(encoding="utf-8")
        for lineno, line in enumerate(src.splitlines(), start=1):
            if "window.alert(" in line:
                raise AssertionError(f"Bare window.alert in {js_path.name}:{lineno}: {line}")
            if "window.confirm(" in line:
                assert "Promise.resolve(window.confirm(" in line and "window.uiConfirm" in src, (
                    f"Bare window.confirm without window.uiConfirm in {js_path.name}:{lineno}: {line}"
                )

    # 2. Repo-wide check: zero user-facing 'LLM' copy in dashboard HTML/JS (internal keys/codes allowed)
    allowed_llm_tokens = ("REJECTED_LLM",)
    for asset_path in [static_dir / "index.html", *sorted(static_dir.glob("*.js"))]:
        text = asset_path.read_text(encoding="utf-8")
        cleaned = text
        for token in allowed_llm_tokens:
            cleaned = cleaned.replace(token, "")
        matches = [
            (idx + 1, line.strip())
            for idx, line in enumerate(cleaned.splitlines())
            if re.search(r"\bLLM\b", line)
        ]
        assert matches == [], f"Unexpected user-facing 'LLM' in {asset_path.name}: {matches}"

    # 3. High-contrast dark-theme AI sparkle icon across Quick Actions, Filters, and Sources
    index_html = client.get("/").text
    assert index_html.count("ai-sparkle-icon") >= 3
    assert "ai-sparkle-icon" in client.get("/static/filters_tab.js").text
    assert "ai-sparkle-icon" in client.get("/static/sources_tab.js").text

    topbar_css = client.get("/static/topbar_widgets.css").text
    sources_css = client.get("/static/jobs_sources.css").text
    assert ':root[data-theme="dark"] .ai-sparkle-icon' in topbar_css
    assert ':root[data-theme="dark"] .ai-sparkle-icon' in sources_css
    assert "#f4f7fb" in topbar_css or "#f0f6fc" in topbar_css
    assert "#f0f6fc" in sources_css

    # 4. Header tab order + Settings gear button
    tabs = re.findall(r'<button[^>]+class="tab-btn"[^>]+data-tab="([^"]+)"[^>]*>([^<]+)</button>', index_html)
    assert tabs == [
        ("jobs", "Jobs"),
        ("resume-bank", "Profile"),
        ("filters", "Filters"),
        ("boards", "Sources"),
        ("vault", "Form Responses"),
        ("analytics", "Analytics"),
        ("operations", "Operations"),
    ]
    assert 'id="topbar-settings-btn"' in index_html
    assert 'data-tab-target="ops"' in index_html
