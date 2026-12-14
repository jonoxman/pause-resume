"""Focused unit and Playwright UI tests for Settings tab UX overhaul (UX-1.13, UX-1.20, UX-1.21, UX-2.3..UX-2.8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.core.config_loader.validators.settings import validate_settings_data
from resume_agent.ops import dashboard

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    return TestClient(app)


def _full_settings_payload() -> dict[str, Any]:
    return {
        "llm": {
            "cli_command": "agy",
            "default_model": "gemini-4-hydrogen-low",
        },
        "answer_drafting": {
            "enabled": True,
            "auto_draft_on_apply": True,
            "forbid_em_dashes": True,
            "timeout_sec": 90,
            "max_words_default": 120,
            "similarity_reuse_threshold": 0.88,
        },
        "custom_site_assist": {
            "enabled": True,
            "allow_authenticated_portals": False,
            "timeout_sec": 90,
            "allowed_ats_types": ["custom", "smartrecruiters"],
            "max_llm_turns": 4,
            "max_actions_per_job": 18,
            "max_wizard_steps": 6,
        },
        "pipeline": {
            "discover_max_new_jobs": None,
            "discover_max_runtime_sec": None,
            "ingested_cache_ttl_days": 14,
            "status_stale_days": 3,
            "prefilter_batch_size": 0,
            "status_many_candidates_threshold": 25,
            "ai_filter_max_jobs": 20,
            "fit_batch_size": 10,
            "fit_max_workers": 2,
            "fit_timeout_sec": 120,
            "max_tailor_per_run": 5,
            "tailor_batch_size": 3,
            "tailor_max_workers": 3,
            "tailor_timeout_sec": 900,
            "allow_tailor_without_ai_filter": False,
            "run_stale_check_before_tailor": True,
            "allow_multi_page_resume": False,
            "max_resume_pages": 2,
            "run_answer_drafting": True,
            "lockfile_path": "data/custom.lock",
            "digest_dir": "data/custom_digests",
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
            "link_check_timeout_sec": 15,
            "link_check_max_workers": 7,
            "backup_dir": "data/custom_backups",
            "log_dir": "data/custom_logs",
            "log_max_bytes": 4194304,
            "log_backup_count": 8,
        },
        "dashboard": {
            "host": "127.0.0.1",
            "port": 8765,
            "auto_open_browser": False,
        },
        "browser": {
            "channel": "chrome",
            "headless": False,
            "user_data_dir": "data/custom_browser_profile",
            "no_viewport": True,
            "navigation_timeout_ms": 45000,
            "action_timeout_ms": 12000,
        },
        "pacing": {
            "typing_delay_min_ms": 30,
            "typing_delay_max_ms": 95,
            "field_pause_min_ms": 200,
            "field_pause_max_ms": 500,
        },
        "safety": {
            "never_auto_submit": True,
            "block_linkedin_automation": True,
            "screenshot_on_error": True,
            "screenshot_dir": "data/apply_screenshots",
        },
        "eligibility_guard": {
            "detect_closed_phrases": ["this job is closed"],
            "flag_knockout_phrases": ["cannot sponsor"],
        },
        "scheduler": {
            "task_name": "ResumeAgentDailyPipeline",
            "run_time": "08:00",
            "default_args": "--trigger scheduled",
        },
    }


def _install_mocks(
    page: Any,
    client: TestClient,
    *,
    settings_state: dict[str, Any],
    profile_state: dict[str, Any],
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
                fulfill_json({"settings": settings_state, "locked_safety": {}, "notices": {"dashboard": "Host/port changes take effect on next dashboard restart."}})
                return
            fulfill_json({"settings": settings_state, "locked_safety": {}, "notices": {"dashboard": "Host/port changes take effect on next dashboard restart."}})
            return
        if parsed.path == "/api/profile":
            if req.method == "PUT":
                if isinstance(json_body, dict):
                    profile_state.clear()
                    profile_state.update(json_body)
                fulfill_json({"profile": profile_state})
                return
            fulfill_json({"profile": profile_state})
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
# 1. Config / Validator / API Unit Tests (UX-2.6, UX-1.21)
# ---------------------------------------------------------------------------


def test_ux_2_6_template_and_validator_canonicalize_llm_keys() -> None:
    tpl_path = PROJECT_ROOT / "templates" / "config" / "settings.example.yaml"
    raw_tpl = yaml.safe_load(tpl_path.read_text(encoding="utf-8"))

    assert set(raw_tpl["llm"].keys()) == {"cli_command", "default_model"}
    for legacy in (
        "fit_model",
        "tailor_model",
        "tailor_fallback_model",
        "answer_drafting_model",
        "custom_site_assist_model",
    ):
        assert legacy not in raw_tpl["llm"]
        assert legacy not in raw_tpl["pipeline"]
    assert "model" not in raw_tpl["answer_drafting"]
    assert "cli_command" not in raw_tpl["answer_drafting"]
    assert "model" not in raw_tpl["custom_site_assist"]
    assert "cli_command" not in raw_tpl["custom_site_assist"]

    # Legacy keys are safely ignored on read and stripped on validation/save
    legacy_input = {
        "llm": {
            "cli_command": "claude",
            "default_model": "claude-sonnet-4",
            "fit_model": "gpt-5.4-nano",
            "tailor_model": "gpt-5.4",
            "tailor_fallback_model": "gpt-5.4-mini",
            "answer_drafting_model": "gpt-5.4-nano",
            "custom_site_assist_model": "gpt-5.4-nano",
        },
        "pipeline": {
            "fit_model": "gpt-5.4-nano",
            "tailor_model": "gpt-5.4",
            "tailor_fallback_model": "gpt-5.4-mini",
        },
        "answer_drafting": {
            "enabled": True,
            "model": "legacy-draft-model",
            "cli_command": "legacy-cli",
        },
        "custom_site_assist": {
            "enabled": True,
            "model": "legacy-csa-model",
            "cli_command": "legacy-cli",
        },
    }
    validated = validate_settings_data(legacy_input)
    assert validated["llm"] == {
        "cli_command": "claude",
        "default_model": "claude-sonnet-4",
    }
    for legacy in (
        "fit_model",
        "tailor_model",
        "tailor_fallback_model",
        "answer_drafting_model",
        "custom_site_assist_model",
    ):
        assert legacy not in validated["llm"]
        assert legacy not in validated["pipeline"]
    assert "model" not in validated["answer_drafting"]
    assert "cli_command" not in validated["answer_drafting"]
    assert "model" not in validated["custom_site_assist"]
    assert "cli_command" not in validated["custom_site_assist"]


def test_ux_1_21_settings_api_has_no_scheduler_script_notice(tmp_path: Path, monkeypatch: Any) -> None:
    from resume_agent.core import config_loader

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cfg_dir / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump(_full_settings_payload(), sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(tmp_path))
    client = _make_client(tmp_path)

    resp = client.get("/api/settings")
    assert resp.status_code == 200
    data = resp.json()
    assert "scheduler" not in data.get("notices", {})
    assert "setup_scheduler.bat" not in json.dumps(data)


# ---------------------------------------------------------------------------
# 2. Playwright UI Tests (UX-1.13, UX-1.20, UX-1.21, UX-2.3..UX-2.8)
# ---------------------------------------------------------------------------


def test_browser_ux_settings_ai_browser_system_workflow_and_never_auto_fill(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _full_settings_payload()
    profile_state: dict[str, Any] = {
        "name": "Ada Lovelace",
        "never_auto_fill": ["salary expectation", "visa sponsorship"],
    }
    prompts_state = {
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
                profile_state=profile_state,
                prompts_state=prompts_state,
                recorded_calls=recorded_calls,
            )

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click('.tab-btn[data-tab="ops"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-pipeline"].active')

            # --- UX-2.8: Workflow (Pipeline) hides worker counts, timeouts, and highlight threshold ---
            pipe_labels = page.locator("#tab-ops .setting-row label").all_inner_texts()
            for hidden_label in (
                "Highlight Yellow Threshold",
                "AI Filter Max Workers",
                "AI Filter Timeout",
                "Tailor Max Workers",
                "Tailor Timeout",
                "Link Check Timeout",
                "Link Check Max Workers",
            ):
                assert all(hidden_label not in lbl for lbl in pipe_labels), f"Unexpected visible label: {hidden_label}"

            # --- UX-1.13: Never Auto-Fill Topics chip editor in Apply section ---
            assert "Never Auto-Fill Topics" in pipe_labels
            apply_row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text="Never Auto-Fill Topics")).first
            assert apply_row.locator(".tag-pill").count() == 2
            apply_row.locator(".tag-inline-input").fill("security clearance")
            apply_row.locator(".tag-add-btn").click()
            assert apply_row.locator(".tag-pill").count() == 3

            # Remove two pills leaving 1, then verify removing the last pill is blocked with error toast
            apply_row.locator(".tag-pill-remove").first.click()
            apply_row.locator(".tag-pill-remove").first.click()
            assert apply_row.locator(".tag-pill").count() == 1
            apply_row.locator(".tag-pill-remove").first.click()
            page.wait_for_selector("#action-notice-bar.action-notice-bar.error")
            assert apply_row.locator(".tag-pill").count() == 1
            page.click("#action-notice-dismiss")

            # --- UX-2.3 & UX-2.4: Browser subtab ---
            page.click('#settings-subtabs-bar [data-subtab="browser-assist"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="browser-assist"].active')
            browser_labels = page.locator("#tab-ops .setting-row label").all_inner_texts()
            assert "Preferred Browser" in browser_labels
            assert "Screenshot on Error" in browser_labels
            assert "Help Fill Custom Company Sites" in browser_labels
            for hidden_browser_label in (
                "User Data Dir",
                "Navigation Timeout",
                "Action Timeout",
                "Typing Delay",
                "Field Pause",
                "Allow Authenticated Portals",
                "Allowed ATS Types",
                "Max LLM Turns",
                "Max Actions per Job",
                "Max Wizard Steps",
            ):
                assert all(hidden_browser_label not in lbl for lbl in browser_labels)

            browser_row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text="Preferred Browser")).first
            browser_row.locator("select").select_option("msedge")
            assist_row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text="Help Fill Custom Company Sites")).first
            assist_row.locator('input[type="checkbox"]').uncheck()

            # Save from Browser subtab and verify hidden fields + never_auto_fill persist
            page.click("#settings-save-btn")
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")

            put_settings = [body for m, p, body in recorded_calls if m == "PUT" and p == "/api/settings"]
            assert len(put_settings) == 1
            saved = put_settings[0]
            assert saved["browser"]["channel"] == "msedge"
            assert saved["browser"]["user_data_dir"] == "data/custom_browser_profile"
            assert saved["browser"]["navigation_timeout_ms"] == 45000
            assert saved["pacing"]["typing_delay_min_ms"] == 30
            assert saved["custom_site_assist"]["enabled"] is False
            assert saved["custom_site_assist"]["max_llm_turns"] == 4
            assert saved["custom_site_assist"]["max_actions_per_job"] == 18
            assert saved["custom_site_assist"]["max_wizard_steps"] == 6
            assert saved["pipeline"]["fit_max_workers"] == 2
            assert saved["pipeline"]["tailor_timeout_sec"] == 900
            assert saved["pipeline"]["status_many_candidates_threshold"] == 25
            assert saved["pipeline"]["lockfile_path"] == "data/custom.lock"
            assert saved["pipeline"]["digest_dir"] == "data/custom_digests"

            put_profiles = [body for m, p, body in recorded_calls if m == "PUT" and p == "/api/profile"]
            assert len(put_profiles) == 1
            assert put_profiles[0]["never_auto_fill"] == ["security clearance"]

            # --- UX-2.6, UX-1.20, UX-2.7: AI Settings subtab ---
            page.click('#settings-subtabs-bar [data-subtab="ai-prompts"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-prompts"].active')

            llm_card = page.locator("#tab-ops section.card", has=page.locator("h2", has_text="LLM Configuration"))
            llm_labels = llm_card.locator(".setting-row label").all_inner_texts()
            assert llm_labels == ["Model Slug", "CLI Command"]

            draft_card = page.locator("#tab-ops section.card", has=page.locator("h2", has_text="Answer Drafting"))
            draft_labels = draft_card.locator(".setting-row label").all_inner_texts()
            assert all("Timeout" not in lbl for lbl in draft_labels)

            # Collapsed-by-default Advanced: AI Instructions <details>
            details = page.locator("details.settings-advanced-prompts-details")
            assert details.get_attribute("open") is None
            assert details.locator("summary").inner_text().strip() == "Advanced: AI Instructions"
            assert not page.locator('.settings-prompt-card[data-prompt-key="fit_scoring"]').is_visible()

            details.locator("summary").click()
            prompt_card = page.locator('.settings-prompt-card[data-prompt-key="fit_scoring"]')
            prompt_card.wait_for(state="visible")
            prompt_card.locator("textarea").fill("Updated fit scoring instructions")
            prompt_card.locator("button", has_text="Save Instruction").click()
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")
            assert prompt_card.locator(".badge", has_text="Customized").count() == 1
            assert "Saved custom instruction override" in prompt_card.locator(".settings-prompt-status").inner_text()

            # --- UX-2.5 & UX-1.21: System subtab ---
            page.click('#settings-subtabs-bar [data-subtab="system-scheduler"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="system-scheduler"].active')
            sys_titles = page.locator("#tab-ops section.card .card-header h2").all_inner_texts()
            assert sys_titles == ["Dashboard Server", "Windows Task Scheduler"]
            assert "setup_scheduler.bat" not in page.locator("#tab-ops").inner_text()

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()
