"""Unit and headless Chromium UI tests for the Settings tab reorganization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    return TestClient(app)


def _extract_js_block(js: str, signature: str) -> str:
    idx = js.index(signature)
    brace_start = js.index("{", idx)
    depth = 0
    for pos in range(brace_start, len(js)):
        if js[pos] == "{":
            depth += 1
        elif js[pos] == "}":
            depth -= 1
            if depth == 0:
                return js[brace_start + 1 : pos]
    raise AssertionError(f"Unclosed JS block for {signature}")


def _default_settings_payload() -> dict[str, Any]:
    return {
        "llm": {
            "default_model": "gpt-5.4-mini",
            "cli_command": "claude",
            "fit_model": None,
            "tailor_model": None,
            "tailor_fallback_model": None,
            "answer_drafting_model": None,
            "custom_site_assist_model": None,
        },
        "answer_drafting": {
            "enabled": True,
            "auto_draft_on_apply": True,
            "forbid_em_dashes": True,
            "timeout_sec": 90,
            "max_words_default": 120,
            "similarity_reuse_threshold": 0.88,
        },
        "pipeline": {
            "discover_max_new_jobs": None,
            "discover_max_runtime_sec": None,
            "ingested_cache_ttl_days": 14,
            "status_stale_days": 3,
            "prefilter_batch_size": 0,
            "status_many_candidates_threshold": 20,
            "ai_filter_max_jobs": 0,
            "fit_batch_size": 10,
            "fit_max_workers": 2,
            "fit_timeout_sec": 300,
            "max_tailor_per_run": 10,
            "tailor_batch_size": 3,
            "tailor_max_workers": 2,
            "tailor_timeout_sec": 900,
            "allow_tailor_without_ai_filter": False,
            "run_stale_check_before_tailor": True,
            "allow_multi_page_resume": False,
            "max_resume_pages": 2,
            "run_answer_drafting": True,
            "run_maintenance": True,
            "lockfile_path": "data/pipeline.lock",
            "digest_dir": "data/digests",
        },
        "apply": {
            "limit": 5,
            "parallel_tabs": 3,
        },
        "lifecycle": {
            "stale_review_days": 7,
            "followup_after_days": 10,
            "ghosted_after_days": 30,
        },
        "maintenance": {
            "backup_keep_count": 14,
            "screenshot_retention_days": 30,
            "digest_retention_days": 60,
            "link_check_timeout_sec": 12,
            "link_check_max_workers": 6,
            "backup_dir": "data/backups",
            "log_dir": "data/logs",
            "log_max_bytes": 2097152,
            "log_backup_count": 5,
        },
        "dashboard": {
            "host": "127.0.0.1",
            "port": 8765,
            "auto_open_browser": False,
        },
        "browser": {"headless": False, "timeout_sec": 30},
        "safety": {"never_auto_submit": True, "block_linkedin_automation": True},
        "eligibility_guard": {"detect_closed_phrases": [], "flag_knockout_phrases": []},
        "scheduler": {"task_name": "ResumeAgentDaily", "run_time": "08:00", "default_args": ""},
    }


def _default_prompts_payload() -> dict[str, Any]:
    return {
        "prompts": [
            {
                "key": "fit_scoring",
                "label": "AI Fit Scoring",
                "description": "Evaluates job fit.",
                "content": "Default fit scoring instructions.",
                "is_override": False,
            }
        ]
    }


def _install_mocks(
    page: Any,
    client: TestClient,
    *,
    settings_state: dict[str, Any],
    prompts_state: dict[str, Any],
    recorded_calls: list[tuple[str, str, Any]],
) -> None:
    def handle_route(route: Any) -> None:
        req = route.request
        parsed = urlsplit(req.url)
        raw_body = req.post_data
        json_body: Any = None
        if raw_body:
            try:
                json_body = json.loads(raw_body)
            except Exception:
                json_body = raw_body

        def fulfill_json(payload: Any, status: int = 200) -> None:
            route.fulfill(
                status=status,
                content_type="application/json",
                body=json.dumps(payload),
            )

        if not parsed.path.startswith("/api/"):
            resp = client.get(parsed.path)
            route.fulfill(
                status=resp.status_code,
                content_type=resp.headers.get("content-type", "text/plain"),
                body=resp.content,
            )
            return

        recorded_calls.append((req.method, parsed.path, json_body))

        if parsed.path == "/api/summary":
            fulfill_json({"counts_by_status": {}, "total_jobs": 0, "recent_runs": []})
            return
        if parsed.path == "/api/filters/meta":
            fulfill_json({"statuses": [], "sources": [], "tracks": []})
            return
        if parsed.path == "/api/jobs":
            fulfill_json({"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if parsed.path == "/api/settings":
            if req.method == "PUT":
                if isinstance(json_body, dict):
                    settings_state.clear()
                    settings_state.update(json_body)
                fulfill_json({"settings": settings_state, "locked_safety": {}})
                return
            fulfill_json({"settings": settings_state, "locked_safety": {}})
            return
        if parsed.path == "/api/settings/prompts":
            fulfill_json(prompts_state)
            return
        if parsed.path == "/api/settings/prompts/fit_scoring" and req.method == "PUT":
            next_content = (json_body or {}).get("content", "")
            prompts_state["prompts"][0]["content"] = next_content
            prompts_state["prompts"][0]["is_override"] = True
            fulfill_json({"content": next_content, "is_override": True})
            return
        if parsed.path == "/api/settings/prompts/fit_scoring/reset" and req.method == "POST":
            default_text = "Default fit scoring instructions."
            prompts_state["prompts"][0]["content"] = default_text
            prompts_state["prompts"][0]["is_override"] = False
            fulfill_json({"content": default_text, "default_content": default_text, "is_override": False})
            return
        if parsed.path == "/api/ops/scheduler/status":
            fulfill_json({"ok": True, "installed": False, "status": "not_installed"})
            return
        if parsed.path == "/api/ops/tasks/current":
            fulfill_json({"running": False, "status": "idle", "lines": []})
            return
        if parsed.path == "/api/ops/tasks/history":
            fulfill_json({"logs": []})
            return
        if parsed.path == "/api/ops/backups":
            fulfill_json({"backups": []})
            return
        if parsed.path == "/api/ops/digest":
            fulfill_json({"files": []})
            return
        fulfill_json({"ok": True})

    page.route("http://127.0.0.1:8765/**", handle_route)


# ---------------------------------------------------------------------------
# 1. Static & Structural Unit Tests
# ---------------------------------------------------------------------------


def test_settings_reorg_static_structure_and_zero_cdns(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/settings_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")
    sec_resp = client.get("/static/settings_sections.js")
    assert sec_resp.status_code == 200
    sec_js = sec_resp.text.replace("\r\n", "\n")

    # Zero external CDNs or about:blank
    for blob in (js, sec_js):
        assert "https://" not in blob
        assert "http://" not in blob
        assert "//cdn" not in blob
        assert "about:blank" not in blob

    # ai-prompts subtab preserves id and uses "AI Settings" label
    subtabs_block = js[js.index("const SUBTABS = [") : js.index("];", js.index("const SUBTABS = [")) + 2]
    assert '{ id: "ai-prompts", label: "AI Settings" }' in subtabs_block
    assert '{ id: "ai-pipeline", label: "Pipeline" }' in subtabs_block
    assert '{ id: "system-scheduler", label: "System" }' in subtabs_block

    # Save/reset confirmations route through showToast with no inline state.banner
    assert "state.banner" not in js
    assert 'className = `settings-banner' not in js
    save_fn = _extract_js_block(js, "async function saveSettings()")
    assert "showToast(" in save_fn
    assert "settings-banner" not in save_fn

    # Pipeline subtab sections in exact Quick Actions order
    pipe_fn = _extract_js_block(sec_js, "function renderAiPipeline(container, s)")
    section_titles = ["Find Jobs", "Pre-Filter", "Filter (AI)", "Tailor", "Apply", "Maintenance"]
    positions = [pipe_fn.find(f'"{title}"') for title in section_titles]
    assert all(p != -1 for p in positions)
    assert positions == sorted(positions)

    # Apply section has Run AI Answer Drafting bound to pipe.run_answer_drafting
    apply_pos = pipe_fn.find('"Apply"')
    maint_pos = pipe_fn.find('"Maintenance"')
    apply_slice = pipe_fn[apply_pos:maint_pos]
    assert '"Run AI Answer Drafting"' in apply_slice
    assert "pipe.run_answer_drafting" in apply_slice

    # System subtab hides Pipeline Execution & Paths and internal log/backup paths (UX-2.5)
    sys_fn = _extract_js_block(js, "function renderSystemScheduler(container, s)")
    assert '"Dashboard Server"' in sys_fn
    assert '"Windows Task Scheduler"' in sys_fn
    for hidden in (
        '"Pipeline Execution & Paths"',
        "pipe.lockfile_path",
        "pipe.digest_dir",
        "maint.backup_dir",
        "maint.log_dir",
        "maint.log_max_bytes",
        "maint.log_backup_count",
        "pipe.run_stale_check_before_tailor",
        "pipe.run_answer_drafting",
    ):
        assert hidden not in sys_fn


# ---------------------------------------------------------------------------
# 2. Headless Chromium UI Tests
# ---------------------------------------------------------------------------


def test_browser_ai_settings_subtab_order_and_toast(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _default_settings_payload()
    prompts_state = _default_prompts_payload()
    recorded_calls: list[tuple[str, str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_mocks(
                page,
                client,
                settings_state=settings_state,
                prompts_state=prompts_state,
                recorded_calls=recorded_calls,
            )

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click("#topbar-settings-btn")
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-prompts"]')

            ai_btn = page.locator('#settings-subtabs-bar [data-subtab="ai-prompts"]')
            assert ai_btn.inner_text().strip() == "AI Settings"
            ai_btn.click()
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-prompts"].active')
            details_loc = page.locator("details.settings-advanced-prompts-details")
            details_loc.wait_for()
            assert details_loc.get_attribute("open") is None

            # Expand Advanced: AI Instructions fold-out
            page.locator("summary.settings-advanced-prompts-summary").click()
            page.wait_for_selector('.settings-prompt-card[data-prompt-key="fit_scoring"]')

            # Verify ordering: AI Configuration -> Answer Drafting -> Advanced: AI Instructions (warning -> prompts)
            order_ok = page.evaluate(
                """() => {
                    const body = document.querySelector('#settings-config-panels .settings-config-body');
                    const children = Array.from(body.children);
                    const llmIdx = children.findIndex(el => el.querySelector('h2')?.textContent === 'AI Configuration');
                    const draftIdx = children.findIndex(el => el.querySelector('h2')?.textContent === 'Answer Drafting');
                    const detailsIdx = children.findIndex(el => el.classList.contains('settings-advanced-prompts-details'));
                    const detailsBody = detailsIdx !== -1 ? children[detailsIdx].querySelector('.rb-panel-body') : null;
                    const dChildren = detailsBody ? Array.from(detailsBody.children) : [];
                    const warnIdx = dChildren.findIndex(el => el.classList.contains('danger-zone-warning') && el.getAttribute('role') === 'alert');
                    const promptsIdx = dChildren.findIndex(el => el.classList.contains('settings-prompts-list'));
                    return llmIdx !== -1 && draftIdx !== -1 && detailsIdx !== -1 && warnIdx !== -1 && promptsIdx !== -1
                        && llmIdx < draftIdx && draftIdx < detailsIdx && warnIdx < promptsIdx;
                }"""
            )
            assert order_ok is True

            # Edit single Model Slug & CLI Command and save -> toast confirmation, no inline banner
            def fill_field(label_text: str, value: str) -> None:
                row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text=label_text)).first
                row.locator("input").fill(value)

            fill_field("Model Slug", "claude-sonnet-4")
            fill_field("CLI Command", "agy")

            page.click("#settings-save-btn")
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")
            assert page.locator("#settings-config-panels .settings-banner").count() == 0

            put_settings = [body for m, p, body in recorded_calls if m == "PUT" and p == "/api/settings"]
            assert len(put_settings) == 1
            assert put_settings[0]["llm"]["default_model"] == "claude-sonnet-4"
            assert put_settings[0]["llm"]["cli_command"] == "agy"

            # Save & reset a prompt -> toast confirmation, no inline banner
            prompt_card = page.locator('.settings-prompt-card[data-prompt-key="fit_scoring"]')
            prompt_card.locator("textarea").fill("Custom fit prompt")
            prompt_card.locator("button", has_text="Save Instruction").click()
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")
            assert page.locator("#settings-config-panels .settings-banner").count() == 0

            prompt_card.locator("button", has_text="Reset to Default").click()
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")
            assert page.locator("#settings-config-panels .settings-banner").count() == 0

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()


def test_browser_pipeline_and_system_subtabs(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _default_settings_payload()
    prompts_state = _default_prompts_payload()
    recorded_calls: list[tuple[str, str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_mocks(
                page,
                client,
                settings_state=settings_state,
                prompts_state=prompts_state,
                recorded_calls=recorded_calls,
            )

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click("#topbar-settings-btn")
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-pipeline"].active')

            # Verify exact Pipeline section order
            titles = page.locator("#tab-ops section.card .card-header h2").all_inner_texts()
            assert titles == [
                "Find Jobs",
                "Pre-Filter",
                "Filter (AI)",
                "Tailor",
                "Apply",
                "Maintenance",
            ]

            def fill_field(label_text: str, value: str) -> None:
                row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text=label_text)).first
                row.locator("input").fill(value)

            def toggle_field(label_text: str, checked: bool) -> None:
                row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text=label_text)).first
                cb = row.locator('input[type="checkbox"]')
                if checked:
                    cb.check()
                else:
                    cb.uncheck()

            # Find Jobs fields
            fill_field("Max New Jobs per Run", "75")
            fill_field("Max Run Time (seconds)", "600")
            fill_field("Ingested Jobs Cache Expiry (days)", "21")
            fill_field("Mark Stale After (days)", "5")

            # Pre-Filter fields (Highlight Yellow Threshold is hidden per UX-2.8)
            fill_field("Pre-Filter Batch Size (0 = all)", "25")
            assert page.locator("#tab-ops .setting-row label", has_text="Highlight Yellow Threshold").count() == 0

            # Tailor fields (stale check, allow without AI filter, multi-page)
            toggle_field("Allow tailoring without AI filter", True)
            toggle_field("Run Stale Check Before Tailor", False)
            toggle_field("Allow multi-page resumes", True)
            fill_field("Maximum Resume Pages", "4")

            # Apply field (Run AI Answer Drafting)
            toggle_field("Run AI Answer Drafting", False)

            page.click("#settings-save-btn")
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")
            assert page.locator("#settings-config-panels .settings-banner").count() == 0

            # Switch to System subtab and verify Pipeline Execution & Paths is hidden (UX-2.5)
            page.click('#settings-subtabs-bar [data-subtab="system-scheduler"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="system-scheduler"].active')

            sys_titles = page.locator("#tab-ops section.card .card-header h2").all_inner_texts()
            assert "Dashboard Server" in sys_titles
            assert "Windows Task Scheduler" in sys_titles
            assert "Pipeline Execution & Paths" not in sys_titles
            sys_labels = page.locator("#tab-ops .setting-row label").all_inner_texts()
            assert "Lockfile Path" not in sys_labels
            assert "Digest Directory" not in sys_labels
            assert "Run Stale Check Before Tailor" not in sys_labels
            assert "Run AI Answer Drafting" not in sys_labels

            put_calls = [body for m, p, body in recorded_calls if m == "PUT" and p == "/api/settings"]
            assert len(put_calls) == 1
            latest = put_calls[-1]
            assert latest["pipeline"]["discover_max_new_jobs"] == 75
            assert latest["pipeline"]["discover_max_runtime_sec"] == 600
            assert latest["pipeline"]["ingested_cache_ttl_days"] == 21
            assert latest["pipeline"]["status_stale_days"] == 5
            assert latest["pipeline"]["prefilter_batch_size"] == 25
            assert latest["pipeline"]["status_many_candidates_threshold"] == 20
            assert latest["pipeline"]["allow_tailor_without_ai_filter"] is True
            assert latest["pipeline"]["run_stale_check_before_tailor"] is False
            assert latest["pipeline"]["allow_multi_page_resume"] is True
            assert latest["pipeline"]["max_resume_pages"] == 4
            assert latest["pipeline"]["run_answer_drafting"] is False
            assert latest["pipeline"]["lockfile_path"] == "data/pipeline.lock"
            assert latest["pipeline"]["digest_dir"] == "data/digests"

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()
