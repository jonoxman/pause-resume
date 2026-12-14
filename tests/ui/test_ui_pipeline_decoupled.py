from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app)


def _extract_js_block(js: str, signature: str) -> str:
    start = js.find(signature)
    assert start != -1, f"Missing JS block: {signature}"
    brace_start = js.find("{", start)
    assert brace_start != -1
    depth = 0
    for idx in range(brace_start, len(js)):
        ch = js[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js[start : idx + 1]
    raise AssertionError(f"Unclosed JS block: {signature}")


def test_zero_external_cdns_on_decoupled_assets(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    for route in (
        "/",
        "/static/app.js",
        "/static/operations.css",
        "/static/operations_tab.js",
        "/static/settings_tab.js",
    ):
        resp = client.get(route)
        assert resp.status_code == 200, route
        body = resp.text.replace("http://www.w3.org/2000/svg", "").replace('"https://..."', '""')
        assert "https://" not in body, route
        assert "http://" not in body, route
        assert "//cdn" not in body, route
        assert "about:blank" not in body, route


def test_settings_pipeline_subtab_and_distinct_sections(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/settings_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    subtabs_match = re.search(r"const SUBTABS = \[(.*?)\];", js, flags=re.DOTALL)
    assert subtabs_match is not None
    subtabs_src = subtabs_match.group(1)
    assert '{ id: "ai-pipeline", label: "Pipeline" }' in subtabs_src
    assert "AI & Pipeline" not in subtabs_src

    sec_js = client.get("/static/settings_sections.js").text.replace("\r\n", "\n")
    body = _extract_js_block(sec_js, "function renderAiPipeline(container, s)")
    find_idx = body.find('createFieldGroup(\n      "Find Jobs"')
    pre_idx = body.find('createFieldGroup(\n      "Pre-Filter"')
    ai_idx = body.find('createFieldGroup(\n      "Filter (AI)"')
    tailor_idx = body.find('createFieldGroup(\n      "Tailor"')
    apply_idx = body.find('createFieldGroup(\n      "Apply"')
    maint_idx = body.find('createFieldGroup(\n      "Maintenance"')
    assert all(
        i != -1 for i in (find_idx, pre_idx, ai_idx, tailor_idx, apply_idx, maint_idx)
    )
    assert find_idx < pre_idx < ai_idx < tailor_idx < apply_idx < maint_idx

    ai_section = body[ai_idx:tailor_idx]
    for key in (
        "pipe.ai_filter_max_jobs",
        "pipe.fit_batch_size",
        "pipe.fit_max_workers",
        "pipe.fit_timeout_sec",
    ):
        assert key in ai_section, f"Missing {key} in Filter (AI) section"

    tailor_section = body[tailor_idx:apply_idx]
    for key in (
        "pipe.max_tailor_per_run",
        "pipe.tailor_batch_size",
        "pipe.tailor_max_workers",
        "pipe.tailor_timeout_sec",
        "pipe.allow_tailor_without_ai_filter",
        "pipe.run_stale_check_before_tailor",
        "pipe.allow_multi_page_resume",
        "pipe.max_resume_pages",
    ):
        assert key in tailor_section, f"Missing {key} in Tailor section"

    prompts_js = client.get("/static/settings_prompts.js").text.replace("\r\n", "\n")
    ai_cfg_body = _extract_js_block(prompts_js, "function renderAiSettingsConfig(container, s)")
    for key in (
        "llm.fit_model",
        "llm.tailor_model",
        "llm.tailor_fallback_model",
    ):
        assert key in ai_cfg_body, f"Missing {key} in AI Settings config"


def test_operations_tab_ordered_steps_and_endpoints(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    html = client.get("/").text
    ops_start = html.find('id="tab-operations"')
    assert ops_start != -1
    ops_html = html[ops_start:]

    ordered_headings = [
        "1. Full Daily Pipeline",
        "2. Discovery (Find Jobs)",
        "3. Pre-Filter (Deterministic Rules)",
        "4. AI Fit Filtering",
        "5. Batch Tailoring (Tailoring Only)",
        "6. Batch Apply",
        "Maintenance &amp; Setup Health",
    ]
    positions = [ops_html.find(h) for h in ordered_headings]
    assert all(p != -1 for p in positions), f"Missing headings: {positions}"
    assert positions == sorted(positions), "Operations steps are out of order"

    for elem_id in (
        "run-daily-btn",
        "ops-discover-source",
        "ops-discover-btn",
        "ops-prefilter-btn",
        "ops-ai-filter-presets",
        "ops-ai-filter-custom-input",
        "ops-ai-filter-custom-btn",
        "ops-tailor-presets",
        "ops-tailor-custom-input",
        "ops-tailor-custom-btn",
        "ops-tailor-include-unfiltered",
        "ops-batch-apply-limit",
        "ops-batch-apply-tabs",
        "ops-batch-apply-btn",
        "ops-maint-links-btn",
        "run-maintenance-btn",
    ):
        assert f'id="{elem_id}"' in ops_html, f"Missing #{elem_id}"

    for preset in ("5", "10", "20", "all"):
        assert f'data-ai-filter-max="{preset}"' in ops_html

    ops_js = client.get("/static/operations_tab.js").text
    assert '"/api/jobs/refilter"' in ops_js
    assert '"/api/ops/ai-filter"' in ops_js
    assert '"/api/ops/run-agent"' in ops_js
    assert "include_unfiltered" in ops_js
    assert "pr:refilter-done" in ops_js
    assert "pr:settings-saved" in ops_js
    assert "allow_tailor_without_ai_filter" in ops_js


def test_jobs_status_dropdowns_and_analytics_funnel_support_ai_filter_passed(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    html = client.get("/").text
    for select_id in ("filter-status", "lifecycle-status"):
        m = re.search(rf'<select[^>]*id="{select_id}"[^>]*>(.*?)</select>', html, re.DOTALL)
        assert m is not None, f"Missing #{select_id}"
        assert '<option value="AI_FILTER_PASSED">AI_FILTER_PASSED</option>' in m.group(1)

    shell_js = client.get("/static/shell.js").text
    badge_fn = _extract_js_block(shell_js, "function statusBadgeClass(status)")
    assert '"AI_FILTER_PASSED"' in badge_fn

    analytics_js = client.get("/static/analytics_tab.js").text
    funnel_fn = _extract_js_block(analytics_js, "function renderFunnelSvg(stages)")
    assert "PREFILTER_PASSED:" in funnel_fn
    assert "AI_FILTER_PASSED:" in funnel_fn
    assert '"Prefilter Passed"' in funnel_fn
    assert '"AI Filter Passed"' in funnel_fn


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
        "pipeline": {
            "ai_filter_max_jobs": 0,
            "fit_batch_size": 10,
            "fit_max_workers": 2,
            "fit_timeout_sec": 300,
            "max_tailor_per_run": 10,
            "tailor_batch_size": 3,
            "tailor_max_workers": 2,
            "tailor_timeout_sec": 900,
            "allow_tailor_without_ai_filter": False,
            "allow_multi_page_resume": False,
            "max_resume_pages": 2,
            "lockfile_path": "data/pipeline.lock",
            "digest_dir": "data/digests",
            "run_stale_check_before_tailor": True,
            "run_answer_drafting": True,
            "run_maintenance": True,
        },
        "browser": {"headless": False, "timeout_sec": 30},
        "safety": {"never_auto_submit": True, "block_linkedin_automation": True},
        "detection": {"phrases": []},
        "scheduler": {"enabled": False, "time": "08:00"},
    }


def _install_common_mocks(
    page: Any,
    client: TestClient,
    *,
    settings_state: dict[str, Any],
    recorded_calls: list[tuple[str, str, Any]],
    jobs_payload: dict[str, Any] | None = None,
    analytics_payload: dict[str, Any] | None = None,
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
            fulfill_json(
                {
                    "counts_by_status": {"PREFILTER_PASSED": 3, "AI_FILTER_PASSED": 2},
                    "total_jobs": 5,
                    "recent_runs": [],
                }
            )
            return
        if parsed.path == "/api/filters/meta":
            fulfill_json({"statuses": ["PREFILTER_PASSED", "AI_FILTER_PASSED"], "sources": ["ats"], "tracks": ["swe"]})
            return
        if parsed.path == "/api/jobs":
            fulfill_json(jobs_payload or {"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if parsed.path == "/api/analytics":
            fulfill_json(
                analytics_payload
                or {
                    "days": 30,
                    "total_jobs": 20,
                    "conversion_rates": {"SUBMITTED_to_INTERVIEWING": 0, "SUBMITTED_to_OFFER": 0},
                    "funnel_stages": [
                        {"stage": "DISCOVERED", "count": 20},
                        {"stage": "PREFILTER_PASSED", "count": 12},
                        {"stage": "AI_FILTER_PASSED", "count": 6},
                        {"stage": "TAILORED", "count": 4},
                    ],
                    "fit_score_buckets": {},
                    "by_source": {},
                    "by_ats": {},
                }
            )
            return
        if parsed.path == "/api/settings":
            if req.method == "PUT":
                if isinstance(json_body, dict):
                    settings_state.update(json_body)
                fulfill_json({"settings": settings_state, "locked_safety": {}})
                return
            fulfill_json({"settings": settings_state, "locked_safety": {}})
            return
        if parsed.path == "/api/jobs/refilter":
            fulfill_json({"passed": 4, "rejected": 1, "staged": 0})
            return
        if parsed.path in ("/api/ops/ai-filter", "/api/ops/run-agent"):
            fulfill_json({"task_id": "t-202", "message": f"Launched {parsed.path}"})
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
        if parsed.path in ("/api/boards", "/api/vault", "/api/home", "/api/settings/prompts"):
            fulfill_json({})
            return
        fulfill_json({"ok": True})

    page.route("http://127.0.0.1:8765/**", handle_route)


def test_browser_settings_pipeline_ai_filtering_and_tailoring_cards(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _default_settings_payload()
    recorded_calls: list[tuple[str, str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_common_mocks(page, client, settings_state=settings_state, recorded_calls=recorded_calls)

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click('.tab-btn[data-tab="ops"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-pipeline"]')

            subtab_btn = page.locator('#settings-subtabs-bar [data-subtab="ai-pipeline"]')
            assert subtab_btn.inner_text().strip() == "Pipeline"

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

            def check_field(label_text: str) -> None:
                row = page.locator("#tab-ops .setting-row", has=page.locator("label", has_text=label_text)).first
                row.locator('input[type="checkbox"]').check()

            fill_field("Max Jobs per AI Filter Run", "25")
            fill_field("AI Filter Batch Size", "8")
            fill_field("AI Filter Workers", "4")
            fill_field("AI Filter Timeout (sec)", "420")

            fill_field("Max Jobs per Tailor Run", "15")
            fill_field("Tailor Batch Size", "5")
            fill_field("Tailor Workers", "3")
            fill_field("Tailor Timeout (sec)", "1200")
            check_field("Allow tailoring without AI filter")
            check_field("Allow multi-page resumes")
            fill_field("Maximum Resume Pages", "3")

            page.click('#settings-subtabs-bar [data-subtab="ai-prompts"]')
            page.wait_for_selector('#settings-subtabs-bar [data-subtab="ai-prompts"].active')
            fill_field("AI Filter Fit Model (Optional)", "claude-haiku")
            fill_field("Tailor Model (Optional)", "claude-sonnet")
            fill_field("Tailor Fallback Model (Optional)", "gpt-5.4")

            page.click("#settings-save-btn")
            page.wait_for_selector("#action-notice-bar.action-notice-bar.success")

            put_calls = [body for m, p, body in recorded_calls if m == "PUT" and p == "/api/settings"]
            assert len(put_calls) == 1
            saved = put_calls[0]
            assert saved["llm"]["fit_model"] == "claude-haiku"
            assert saved["llm"]["tailor_model"] == "claude-sonnet"
            assert saved["llm"]["tailor_fallback_model"] == "gpt-5.4"
            assert saved["pipeline"]["ai_filter_max_jobs"] == 25
            assert saved["pipeline"]["fit_batch_size"] == 8
            assert saved["pipeline"]["fit_max_workers"] == 4
            assert saved["pipeline"]["fit_timeout_sec"] == 420
            assert saved["pipeline"]["max_tailor_per_run"] == 15
            assert saved["pipeline"]["tailor_batch_size"] == 5
            assert saved["pipeline"]["tailor_max_workers"] == 3
            assert saved["pipeline"]["tailor_timeout_sec"] == 1200
            assert saved["pipeline"]["allow_tailor_without_ai_filter"] is True
            assert saved["pipeline"]["allow_multi_page_resume"] is True
            assert saved["pipeline"]["max_resume_pages"] == 3

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()


def test_browser_operations_decoupled_steps_and_sync(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _default_settings_payload()
    recorded_calls: list[tuple[str, str, Any]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_common_mocks(page, client, settings_state=settings_state, recorded_calls=recorded_calls)

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.evaluate("() => { window.__refilterEvents = 0; window.addEventListener('pr:refilter-done', () => { window.__refilterEvents += 1; }); }")

            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.check("#ops-dry-run-toggle")

            # Initially synced to false from settings
            assert page.is_checked("#ops-tailor-include-unfiltered") is False

            # Step 3: Pre-Filter
            page.click("#ops-prefilter-btn")
            page.wait_for_function(
                "() => document.getElementById('action-notice-message')?.textContent?.includes('Pre-Filter complete: 4 passed')"
            )
            assert page.evaluate("() => window.__refilterEvents") == 1

            # Step 4: AI Fit Filtering presets and custom
            for preset in ("5", "10", "20", "all"):
                page.click(f'#ops-ai-filter-presets button[data-ai-filter-max="{preset}"]')
            page.fill("#ops-ai-filter-custom-input", "12")
            page.click("#ops-ai-filter-custom-btn")

            # Step 5: Batch Tailoring with include_unfiltered unchecked then checked
            page.click('#ops-tailor-presets button[data-tailor-max="5"]')
            page.check("#ops-tailor-include-unfiltered")
            page.click('#ops-tailor-presets button[data-tailor-max="10"]')

            # Verify pr:settings-saved syncs checkbox from settings
            settings_state["pipeline"]["allow_tailor_without_ai_filter"] = True
            page.uncheck("#ops-tailor-include-unfiltered")
            page.evaluate("() => window.dispatchEvent(new CustomEvent('pr:settings-saved'))")
            page.wait_for_function(
                "() => document.getElementById('ops-tailor-include-unfiltered')?.checked === true"
            )

            assert ("POST", "/api/jobs/refilter", None) in recorded_calls
            for expected_max in (5, 10, 20, "all", 12):
                assert ("POST", "/api/ops/ai-filter", {"max_jobs": expected_max, "dry_run": True}) in recorded_calls
            assert ("POST", "/api/ops/run-agent", {"max_jobs": 5, "dry_run": True, "include_unfiltered": False}) in recorded_calls
            assert ("POST", "/api/ops/run-agent", {"max_jobs": 10, "dry_run": True, "include_unfiltered": True}) in recorded_calls

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()


def test_browser_jobs_status_badge_and_analytics_funnel_ai_filter_passed(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    settings_state = _default_settings_payload()
    recorded_calls: list[tuple[str, str, Any]] = []
    jobs_payload = {
        "items": [
            {
                "id": 101,
                "title": "Staff Backend Engineer",
                "company": "Acme AI",
                "location": "Remote",
                "status": "AI_FILTER_PASSED",
                "fit_score": 88,
                "source": "ats",
                "track": "swe",
                "created_at": "2026-12-10T10:00:00Z",
                "updated_at": "2026-12-10T10:00:00Z",
            }
        ],
        "total": 1,
        "limit": 50,
        "offset": 0,
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_common_mocks(
                page,
                client,
                settings_state=settings_state,
                recorded_calls=recorded_calls,
                jobs_payload=jobs_payload,
            )

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            assert page.locator('#filter-status option[value="AI_FILTER_PASSED"]').count() == 1
            assert page.locator('#lifecycle-status option[value="AI_FILTER_PASSED"]').count() == 1
            badge = page.locator("#jobs-tbody .badge", has_text="AI_FILTER_PASSED").first
            assert "badge-info" in (badge.get_attribute("class") or "")

            page.click('.tab-btn[data-tab="analytics"]')
            page.wait_for_selector("#funnel-chart-wrap svg")
            labels = page.locator("#funnel-chart-wrap svg text").all_text_contents()
            assert "Prefilter Passed" in labels
            assert "AI Filter Passed" in labels
            fills = [
                el.get_attribute("fill")
                for el in page.locator("#funnel-chart-wrap svg rect").all()
            ]
            assert "#2b6cb0" in fills
            assert "#0891b2" in fills

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()
