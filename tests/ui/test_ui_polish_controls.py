from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from fastapi.testclient import TestClient
import pytest

from resume_agent.core import db
from resume_agent.ops import dashboard


class _DomParser(HTMLParser):
    """Lightweight HTML parser tracking element hierarchy, attributes, classes, and text."""

    _VOID_TAGS = {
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

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, Any]] = []
        self.nodes: list[dict[str, Any]] = []
        self.by_id_map: dict[str, dict[str, Any]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = {k: (v if v is not None else "") for k, v in attrs}
        ancestors = [n["id"] for n in self.stack if n.get("id")]
        node = {
            "tag": tag,
            "attrs": attr_dict,
            "id": attr_dict.get("id", ""),
            "classes": attr_dict.get("class", "").split(),
            "ancestors": ancestors,
            "text_parts": [],
        }
        self.nodes.append(node)
        if node["id"]:
            self.by_id_map[node["id"]] = node
        if tag not in self._VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx]["tag"] == tag:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        for node in self.stack:
            node["text_parts"].append(data)

    def by_id(self, dom_id: str) -> dict[str, Any] | None:
        return self.by_id_map.get(dom_id)

    def text_of(self, dom_id: str) -> str:
        node = self.by_id(dom_id)
        if not node:
            return ""
        return "".join(node["text_parts"]).strip()


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app), db_path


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


EXPECTED_AI_PROMPTS_WARNING = (
    "WARNING: These instructions are sent as prompts to your AI agent. "
    "Modifying them may increase token usage and cause other unexpected and possibly very bad effects. "
    "Each instruction saves independently from the main Settings Save button."
)


def test_zero_external_cdns_in_modified_static_assets(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    paths = [
        "/",
        "/static/app.js",
        "/static/jobs_enhancements.js",
        "/static/jobs_sources.css",
        "/static/operations_tab.js",
        "/static/settings_tab.js",
    ]
    cdn_markers = (
        "//cdn.",
        "unpkg.com",
        "jsdelivr.net",
        "cdnjs.cloudflare.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
    )
    for path in paths:
        resp = client.get(path)
        assert resp.status_code == 200, f"Failed to fetch {path}"
        body = resp.text
        lowered = body.lower()
        for marker in cdn_markers:
            assert marker not in lowered, f"External URL/CDN marker {marker!r} found in {path}"
        cleaned = body.replace("http://www.w3.org/2000/svg", "")
        if path == "/static/app.js":
            cleaned = cleaned.replace('placeholder = "https://..."', "")
        assert "https://" not in cleaned, f"Unexpected https:// URL in {path}"
        assert "http://" not in cleaned, f"Unexpected http:// URL in {path}"
        if path == "/":
            assert not re.search(r'<script[^>]+src=["\'](?:https?:)?//', body, re.IGNORECASE)
            assert not re.search(r'<link[^>]+href=["\'](?:https?:)?//', body, re.IGNORECASE)
        if path.endswith(".css"):
            assert "@import" not in lowered


def test_ats_boards_actions_column_css_and_markup(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    css = client.get("/static/jobs_sources.css").text
    assert "#boards-table th:last-child" in css
    assert "#boards-table td:last-child" in css
    assert "min-width: 240px;" in css
    assert "white-space: nowrap;" in css
    assert "#boards-table .sources-row-actions" in css
    assert "flex-wrap: nowrap;" in css


def test_btn_primary_action_styling_matches_add_job(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    parser = _DomParser()
    parser.feed(html)

    for btn_id in ("refilter-jobs-btn", "export-jobs-csv-btn", "jobs-intake-toggle-btn"):
        node = parser.by_id(btn_id)
        assert node is not None, f"Missing button #{btn_id}"
        assert node["tag"] == "button"
        assert "btn" in node["classes"]
        assert "btn-primary" in node["classes"], f"#{btn_id} should have btn-primary"


def test_jobs_pay_column_header_colspan_and_annual_toggle_markup(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    app_js = client.get("/static/app.js").text.replace("\r\n", "\n")
    jobs_js = client.get("/static/jobs_enhancements.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    header_ths = [
        "".join(n["text_parts"]).strip()
        for n in parser.nodes
        if n["tag"] == "th" and "jobs-table" in n["ancestors"]
    ]
    assert len(header_ths) == 10
    assert "Pay" in header_ths
    assert header_ths.index("Pay") == header_ths.index("Location") + 1

    empty_tds = [
        n for n in parser.nodes
        if n["tag"] == "td" and "jobs-tbody" in n["ancestors"]
    ]
    assert empty_tds and empty_tds[0]["attrs"].get("colspan") == "10"

    cb = parser.by_id("jobs-convert-pay-annual")
    assert cb is not None
    assert cb["tag"] == "input"
    assert cb["attrs"].get("type") == "checkbox"
    assert "checked" not in cb["attrs"]

    format_pay_body = _extract_js_block(app_js, "function formatJobPay(job, convertToAnnual)")
    assert "multiplier = 2080;" in format_pay_body
    assert "multiplier = 12;" in format_pay_body
    assert "/year" in format_pay_body

    render_table_body = _extract_js_block(app_js, "function renderJobsTable()")
    assert "td.colSpan = 10;" in render_table_body
    assert "formatJobPay(job, convertToAnnual)" in render_table_body

    assert 'new CustomEvent("pr:refilter-done")' in app_js
    assert 'new CustomEvent("pr:ai-task-done")' in jobs_js


def test_ops_clear_logs_button_and_backups_delete_markup(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    ops_js = client.get("/static/operations_tab.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    clear_btn = parser.by_id("ops-clear-logs-btn")
    assert clear_btn is not None
    assert clear_btn["tag"] == "button"
    assert "tab-operations" in clear_btn["ancestors"]
    assert parser.text_of("ops-clear-logs-btn") == "Clear"

    assert "viewKey !== state.clearedTaskId" in ops_js
    assert "safeLines.slice(state.clearedLineCount)" in ops_js
    render_task_body = _extract_js_block(ops_js, "function renderTaskState(task)")
    assert "renderLogTerminal(" in render_task_body

    delete_backup_body = _extract_js_block(ops_js, "async function deleteBackup(filename, btn)")
    assert "window.confirm(" in delete_backup_body
    assert "/api/ops/backups/${encodeURIComponent(filename)}" in delete_backup_body
    assert 'method: "DELETE"' in delete_backup_body


def test_settings_ai_instructions_warning_banner_and_events(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    settings_js = client.get("/static/settings_tab.js").text.replace("\r\n", "\n")

    render_prompts_body = _extract_js_block(settings_js, "function renderAiPrompts(container)")
    assert EXPECTED_AI_PROMPTS_WARNING in render_prompts_body
    assert 'warnBanner.className = "danger-zone-warning"' in render_prompts_body
    assert 'warnBanner.setAttribute("role", "alert")' in render_prompts_body
    assert settings_js.count('new CustomEvent("pr:prompts-updated")') >= 2


def test_ui_polish_controls_browser_flows(tmp_path: Path) -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")
    client, db_path = _make_client(tmp_path)

    with db.get_conn(db_path) as conn:
        job_hourly_id = db.upsert_job(
            conn,
            source="lever",
            external_id="job-hourly-1",
            company="Acme Hourly",
            role="Platform Contractor",
            location="Remote",
            url="https://jobs.lever.co/acme/hourly-1",
            status="NEW",
            fit_score=6,
            fit_reason="Good match",
            pay_display="$50/hr",
            pay_min=50.0,
            pay_max=60.0,
            pay_currency="USD",
            pay_period="hour",
        )
        db.upsert_job(
            conn,
            source="greenhouse",
            external_id="job-monthly-1",
            company="Beta Monthly",
            role="Systems Engineer",
            location="Austin, TX",
            url="https://boards.greenhouse.io/beta/jobs/monthly-1",
            status="NEW",
            fit_score=7,
            fit_reason="Strong match",
            pay_display="$8,000/mo",
            pay_min=8000.0,
            pay_max=8000.0,
            pay_currency="USD",
            pay_period="month",
        )

    api_calls: list[tuple[str, str, Any]] = []
    dialog_actions: list[tuple[str, bool]] = []
    next_confirm_accept = True

    task_state_seq = [
        {
            "running": True,
            "status": "running",
            "task_id": "task-1",
            "name": "Discover Jobs",
            "lines": ["line 1", "line 2"],
        },
        {
            "running": True,
            "status": "running",
            "task_id": "task-1",
            "name": "Discover Jobs",
            "lines": ["line 1", "line 2"],
        },
        {
            "running": True,
            "status": "running",
            "task_id": "task-1",
            "name": "Discover Jobs",
            "lines": ["line 1", "line 2", "line 3"],
        },
        {
            "running": True,
            "status": "running",
            "task_id": "task-2",
            "name": "Prefilter Jobs",
            "lines": ["new task line 1"],
        },
    ]
    task_poll_idx = 0

    backups_list = [
        {
            "filename": "jobs-backup-2026-12-09.db",
            "size_bytes": 4096,
            "modified": "2026-12-09T12:00:00Z",
        }
    ]

    with playwright_sync.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium unavailable for Playwright: {exc}")

        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            def on_dialog(dialog: Any) -> None:
                dialog_actions.append((dialog.message, next_confirm_accept))
                if next_confirm_accept:
                    dialog.accept()
                else:
                    dialog.dismiss()

            page.on("dialog", on_dialog)

            def handle_route(route: Any) -> None:
                nonlocal task_poll_idx
                req = route.request
                parsed = urlparse(req.url)
                path = parsed.path
                method = req.method.upper()

                if path == "/api/home" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return

                if path == "/api/jobs/refilter" and method == "POST":
                    api_calls.append((method, path, None))
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "passed": 1, "rejected": 0}),
                    )
                    return

                if path == f"/api/jobs/{job_hourly_id}/fit/llm" and method == "POST":
                    api_calls.append((method, path, None))
                    job_data = client.get(f"/api/jobs/{job_hourly_id}").json()
                    job_data["fit_score"] = 8
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "ok": True,
                            "job": job_data,
                            "fit_score": 8,
                            "fit_reason": "Upgraded",
                            "status_upgraded": False,
                        }),
                    )
                    return

                if path == "/api/sources/boards" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "boards": [
                                {
                                    "id": 1,
                                    "ats_type": "greenhouse",
                                    "slug": "stripe",
                                    "url": "https://boards.greenhouse.io/stripe",
                                    "enabled": True,
                                    "jobs_count": 12,
                                }
                            ]
                        }),
                    )
                    return

                if path == "/api/ops/task/current" and method == "GET":
                    idx = min(task_poll_idx, len(task_state_seq) - 1)
                    payload = task_state_seq[idx]
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(payload),
                    )
                    return

                if path == "/api/ops/backups" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"backups": backups_list}),
                    )
                    return

                if path == "/api/ops/backups/jobs-backup-2026-12-09.db" and method == "DELETE":
                    api_calls.append((method, path, None))
                    backups_list.clear()
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True}),
                    )
                    return

                if path == "/api/settings/prompts" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "prompts": [
                                {
                                    "key": "fit_system",
                                    "label": "Fit System Prompt",
                                    "description": "Evaluates job fit.",
                                    "content": "Default fit prompt",
                                    "default_content": "Default fit prompt",
                                    "is_overridden": False,
                                }
                            ]
                        }),
                    )
                    return

                if path == "/api/settings/prompts/fit_system" and method in ("PUT", "DELETE"):
                    api_calls.append((method, path, None))
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True}),
                    )
                    return

                path_qs = f"{path}?{parsed.query}" if parsed.query else path
                resp = client.request(
                    method,
                    path_qs,
                    content=req.post_data_buffer or b"",
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Attach event listeners to verify CustomEvents
            page.evaluate(
                """() => {
                    window.__prEvents = [];
                    for (const name of ["pr:refilter-done", "pr:ai-task-done", "pr:prompts-updated"]) {
                        window.addEventListener(name, () => window.__prEvents.push(name));
                    }
                }"""
            )

            # 1. Jobs tab: primary buttons, Pay column, annual toggle, pr:refilter-done, pr:ai-task-done
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_selector("#jobs-tbody tr td.mono")

            for btn_id in ("refilter-jobs-btn", "export-jobs-csv-btn", "jobs-intake-toggle-btn"):
                assert page.locator(f"#{btn_id}").evaluate("el => el.classList.contains('btn-primary')") is True

            assert page.locator("#jobs-convert-pay-annual").is_checked() is False
            hourly_row = page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job_hourly_id}"])')
            # Pay cell is column index 7 (0:cb, 1:role, 2:company, 3:score, 4:fit, 5:ats, 6:location, 7:pay)
            assert hourly_row.locator("td").nth(7).inner_text() == "$50/hr"
            monthly_row = page.locator('#jobs-tbody tr:has-text("Beta Monthly")')
            assert monthly_row.locator("td").nth(7).inner_text() == "$8,000/mo"

            # Toggle annual pay conversion ON
            page.check("#jobs-convert-pay-annual")
            assert hourly_row.locator("td").nth(7).inner_text() == "104000-124800 USD/year"
            assert monthly_row.locator("td").nth(7).inner_text() == "96000 USD/year"

            # Toggle annual pay conversion OFF
            page.uncheck("#jobs-convert-pay-annual")
            assert hourly_row.locator("td").nth(7).inner_text() == "$50/hr"

            # Refilter emits pr:refilter-done
            page.click("#refilter-jobs-btn")
            page.wait_for_timeout(120)
            assert "pr:refilter-done" in page.evaluate("() => window.__prEvents")

            # AI Fit recalculation emits pr:ai-task-done
            hourly_row.click()
            page.wait_for_selector("#detail-content:not(.hidden)")
            page.click("#recalc-llm-fit-btn")
            page.wait_for_timeout(120)
            assert "pr:ai-task-done" in page.evaluate("() => window.__prEvents")

            # 2. Sources tab: ATS Boards Actions column single-row layout
            page.click('.tab-btn[data-tab="boards"]')
            page.wait_for_selector("#tab-boards.active")
            page.wait_for_selector("#boards-tbody tr td:last-child button")

            last_cell_style = page.locator("#boards-tbody tr td:last-child").first.evaluate(
                """td => {
                    const cs = getComputedStyle(td);
                    const btns = Array.from(td.querySelectorAll('button'));
                    const tops = btns.map(b => Math.round(b.getBoundingClientRect().top));
                    return { whiteSpace: cs.whiteSpace, minWidth: cs.minWidth, tops };
                }"""
            )
            assert last_cell_style["whiteSpace"] == "nowrap"
            assert last_cell_style["minWidth"] == "240px"
            assert len(last_cell_style["tops"]) >= 2
            assert max(last_cell_style["tops"]) - min(last_cell_style["tops"]) <= 2

            # 3. Operations tab: Clear button offset across polls & Backups Delete button
            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.wait_for_timeout(120)

            assert page.locator("#ops-task-logs").inner_text() == "line 1\nline 2"

            # Click Clear
            page.click("#ops-clear-logs-btn")
            assert page.locator("#ops-task-logs").inner_text() == "Logs cleared."

            # Poll 2: same task, no new lines -> remains cleared
            task_poll_idx = 1
            page.wait_for_timeout(1600)
            assert "Logs cleared" in page.locator("#ops-task-logs").inner_text()

            # Poll 3: same task, new line 3 arrives -> only line 3 shown
            task_poll_idx = 2
            page.wait_for_timeout(1600)
            assert page.locator("#ops-task-logs").inner_text() == "line 3"

            # Poll 4: new task-2 starts -> offset resets, full new task output shown
            task_poll_idx = 3
            page.wait_for_timeout(1600)
            assert page.locator("#ops-task-logs").inner_text() == "new task line 1"

            # Backups Delete button with confirm gate
            page.wait_for_selector('#ops-backups-tbody button:has-text("Delete")')
            next_confirm_accept = False
            page.click('#ops-backups-tbody button:has-text("Delete")')
            page.wait_for_timeout(100)
            assert not any(c[0] == "DELETE" for c in api_calls)

            next_confirm_accept = True
            page.click('#ops-backups-tbody button:has-text("Delete")')
            page.wait_for_timeout(150)
            assert ("DELETE", "/api/ops/backups/jobs-backup-2026-12-09.db", None) in api_calls

            # 4. Settings -> AI Instructions warning banner + pr:prompts-updated
            page.click('.tab-btn[data-tab="settings"]')
            page.wait_for_selector("#tab-settings.active")
            page.click('.settings-subtab-btn[data-settings-subtab="prompts"]')
            page.wait_for_selector('#settings-subtab-prompts .danger-zone-warning[role="alert"]')

            banner_text = page.locator('#settings-subtab-prompts .danger-zone-warning[role="alert"]').inner_text()
            assert banner_text == EXPECTED_AI_PROMPTS_WARNING

            page.click('#settings-subtab-prompts button:has-text("Save")')
            page.wait_for_timeout(120)
            page.click('#settings-subtab-prompts button:has-text("Reset to Default")')
            page.wait_for_timeout(120)
            events = page.evaluate("() => window.__prEvents")
            assert events.count("pr:prompts-updated") >= 2
        finally:
            browser.close()
