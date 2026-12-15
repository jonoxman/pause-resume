from __future__ import annotations

import json
import re
from html.parser import HTMLParser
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


class _DOMTracker(HTMLParser):
    """Minimal HTML parser tracking element order, ids, classes, attrs, and ancestors."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, Any]] = []
        self.elements: list[dict[str, Any]] = []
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
        node: dict[str, Any] = {
            "order": len(self.elements),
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

    def by_id(self, elem_id: str) -> dict[str, Any] | None:
        for node in self.elements:
            if node["id"] == elem_id:
                return node
        return None


def _extract_js_block(js: str, signature: str) -> str:
    idx = js.index(signature)
    search_from = idx + len(signature) - 1 if signature.endswith("{") else idx + len(signature)
    brace_start = js.index("{", search_from)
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


def test_zero_external_cdns_across_new_and_modified_static_assets(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    paths = [
        "/",
        "/static/app.js",
        "/static/operations_tab.js",
        "/static/operations.css",
        "/static/settings_tab.js",
    ]
    for path in paths:
        resp = client.get(path)
        assert resp.status_code == 200, f"Failed to fetch {path}"
        body = resp.text
        lowered = body.lower()

        for forbidden in ("cdn.", "unpkg.com", "jsdelivr", "fonts.googleapis.com", "about:blank"):
            assert forbidden not in lowered, f"Forbidden token {forbidden!r} found in {path}"

        cleaned = body.replace("http://www.w3.org/2000/svg", "")
        if path == "/static/app.js":
            cleaned = cleaned.replace('placeholder = "https://..."', "")
        assert "https://" not in cleaned, f"Unexpected https:// URL in {path}"
        assert "http://" not in cleaned, f"Unexpected http:// URL in {path}"
        assert "//cdn" not in cleaned, f"Unexpected //cdn reference in {path}"


def test_non_persistent_session_theme_in_app_js(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/app.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    assert "THEME_STORAGE_KEY" not in js
    assert "localStorage" not in js

    get_sys_body = _extract_js_block(js, "function getSystemTheme()")
    assert 'prefers-color-scheme: dark' in get_sys_body
    assert '"dark"' in get_sys_body
    assert '"light"' in get_sys_body

    apply_body = _extract_js_block(js, "function applyTheme(theme, explicitOverride = false)")
    assert "if (explicitOverride)" in apply_body
    assert "document.documentElement.dataset.theme = clean;" in apply_body
    assert "delete document.documentElement.dataset.theme;" in apply_body

    init_body = _extract_js_block(js, "function initTheme()")
    assert "applyTheme(getSystemTheme(), false);" in init_body
    assert 'window.matchMedia("(prefers-color-scheme: dark)")' in init_body
    assert "if (!document.documentElement.dataset.theme)" in init_body

    toggle_body = _extract_js_block(js, "function toggleTheme()")
    assert "applyTheme(next, true);" in toggle_body


def test_top_level_nav_order_and_assets(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text

    assert '<link rel="stylesheet" href="/static/operations.css">' in html
    assert '<script src="/static/operations_tab.js"></script>' in html

    tracker = _DOMTracker()
    tracker.feed(html)

    tab_buttons = [
        (e["attrs"].get("data-tab", ""), "".join(e["text_parts"]).strip())
        for e in tracker.elements
        if e["tag"] == "button" and "tab-btn" in e["classes"]
    ]
    assert tab_buttons == [
        ("jobs", "Jobs"),
        ("resume-bank", "Profile"),
        ("filters", "Filters"),
        ("boards", "Sources"),
        ("vault", "Form Responses"),
        ("analytics", "Analytics"),
        ("operations", "Operations"),
    ]
    settings_gear = tracker.by_id("topbar-settings-btn")
    assert settings_gear is not None
    assert settings_gear["tag"] == "button"
    assert settings_gear["attrs"].get("data-tab-target") == "ops"


def test_operations_tab_dom_and_exclusion_of_digest_and_runs(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200

    tracker = _DOMTracker()
    tracker.feed(resp.text)

    assert tracker.by_id("settings-panel-operations") is None
    ops_tab = tracker.by_id("tab-operations")
    assert ops_tab is not None
    assert "tab-panel" in ops_tab["classes"]

    expected_inside_ops = (
        "ops-dry-run-toggle",
        "ops-task-card",
        "ops-task-status-badge",
        "ops-task-name",
        "ops-task-meta",
        "ops-task-logs",
        "ops-task-stop-btn",
        "run-daily-btn",
        "ops-discover-source",
        "ops-discover-btn",
        "ops-tailor-presets",
        "ops-tailor-custom-input",
        "ops-tailor-custom-btn",
        "ops-batch-apply-limit",
        "ops-batch-apply-tabs",
        "ops-batch-apply-btn",
        "run-maintenance-btn",
        "ops-maint-links-btn",
        "ops-maint-ghosted-btn",
        "ops-maint-cleanup-btn",
        "ops-health-check-btn",
        "ops-health-check-list",
        "ops-backups-card",
        "run-backup-btn",
        "ops-backups-refresh-btn",
        "ops-backups-tbody",
        "danger-zone-card",
        "reset-pipeline-data-btn",
        "reset-pipeline-metadata-btn",
        "reset-user-data-btn",
        "reset-answer-pool-btn",
    )
    for elem_id in expected_inside_ops:
        node = tracker.by_id(elem_id)
        assert node is not None, f"Missing #{elem_id}"
        assert "tab-operations" in node["ancestors"], f"#{elem_id} must live inside #tab-operations"

    tailor_presets = [
        e["attrs"].get("data-tailor-max")
        for e in tracker.elements
        if "data-tailor-max" in e["attrs"] and "tab-operations" in e["ancestors"]
    ]
    assert tailor_presets == ["5", "10", "20", "all"]

    maint_tasks = [
        e["attrs"].get("data-maint-task")
        for e in tracker.elements
        if "data-maint-task" in e["attrs"] and "tab-operations" in e["ancestors"]
    ]
    assert maint_tasks == ["check_links", "mark_ghosted", "cleanup"]

    # Daily Pipeline Runs & Daily Digest must NOT be inside #tab-operations
    for moved_id in (
        "pipeline-runs-card",
        "pipeline-runs-tbody",
        "analytics-digest-card",
        "digest-viewer",
        "digest-date-select",
    ):
        node = tracker.by_id(moved_id)
        assert node is not None
        assert "tab-operations" not in node["ancestors"]


def test_analytics_tab_order_runs_digest_and_picker(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200

    tracker = _DOMTracker()
    tracker.feed(resp.text)

    ordered_ids = [
        "funnel-chart-wrap",
        "pipeline-runs-card",
        "analytics-digest-card",
        "analytics-fit-tiers-card",
        "analytics-source-ats-card",
    ]
    orders: list[int] = []
    for elem_id in ordered_ids:
        node = tracker.by_id(elem_id)
        assert node is not None, f"Missing #{elem_id}"
        assert "tab-analytics" in node["ancestors"], f"#{elem_id} must live inside #tab-analytics"
        orders.append(node["order"])
    assert orders == sorted(orders), f"Unexpected order in #tab-analytics: {orders}"

    picker = tracker.by_id("digest-date-select")
    assert picker is not None
    assert picker["tag"] == "select"
    assert "analytics-digest-card" in picker["ancestors"]

    viewer = tracker.by_id("digest-viewer")
    assert viewer is not None
    assert "analytics-digest-card" in viewer["ancestors"]

    app_js = client.get("/static/app.js").text.replace("\r\n", "\n")
    load_analytics_body = _extract_js_block(app_js, "async function loadAnalytics()")
    assert "loadPipelineRuns()" in load_analytics_body
    assert "loadDigestPickerAndLatest()" in load_analytics_body

    picker_body = _extract_js_block(app_js, "async function loadDigestPickerAndLatest()")
    assert '"/api/ops/digests"' in picker_body
    assert "loadDigestByFilename(chosen)" in picker_body

    by_name_body = _extract_js_block(app_js, "async function loadDigestByFilename(filename)")
    assert "`/api/ops/digest/${encoded}`" in by_name_body
    assert "encodeURIComponent(part)" in by_name_body

    assert 'el("digest-date-select")' in app_js
    assert "digestSelect.addEventListener(\"change\"" in app_js


def test_operations_tab_js_all_controls_and_endpoints(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/operations_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    assert 'window.addEventListener("pause-resume:tab"' in js
    assert 'ev?.detail?.tab === "operations"' in js
    assert 'window.addEventListener("pause-resume:refresh"' in js

    assert "function isDryRun()" not in js
    assert "ops-dry-run-toggle" not in js

    # Live Task Monitor + Cancel
    poll_body = _extract_js_block(js, "async function pollCurrentTask()")
    assert '"/api/ops/tasks/current"' in poll_body
    assert "renderTaskState(task)" in poll_body

    layout_body = _extract_js_block(js, "function streamlineOperationsLayout()")
    assert '".ops-mode-bar"' in layout_body
    assert 'el("run-daily-btn")' in layout_body
    assert 'el("run-maintenance-btn")' in layout_body
    assert '"ops-init-workspace-btn"' in layout_body
    assert '"Initialize Workspace"' in layout_body
    assert "buildRunLogsCard()" in layout_body

    bind_body = _extract_js_block(js, "function bindOperationsEvents()")
    for snippet in (
        '"/api/ops/tasks/cancel"',
        '"/api/ops/init-workspace"',
        '"/api/ops/health-check"',
        '"/api/ops/backup"',
        "renderHealthChecks(res)",
        "loadRunLogs()",
    ):
        assert snippet in bind_body
    for removed_endpoint in (
        '"/api/ops/run-pipeline"',
        '"/api/ops/discover"',
        '"/api/ops/run-agent"',
        '"/api/ops/batch-apply"',
        '"/api/ops/maintenance"',
    ):
        assert removed_endpoint not in bind_body

    run_logs_body = _extract_js_block(js, "async function loadRunLogs()")
    assert '"/api/ops/runs?limit=20"' in run_logs_body
    assert '"/api/summary"' in run_logs_body

    # Backups list & restore
    load_backups_body = _extract_js_block(js, "async function loadBackups()")
    assert '"/api/ops/backups"' in load_backups_body
    assert "renderBackupsTable(backups)" in load_backups_body

    restore_body = _extract_js_block(js, "async function restoreBackup(filename, btn)")
    assert "window.confirm(" in restore_body
    assert '"/api/ops/backups/restore"' in restore_body
    assert "JSON.stringify({ filename })" in restore_body

    # 2 Danger Zone routes (UX-2.14)
    danger_body = _extract_js_block(js, "function bindDangerZone()")
    for route in (
        "/api/ops/reset/job-history",
        "/api/ops/reset/user-data",
    ):
        assert f'"{route}"' in danger_body
    for legacy_route in (
        "/api/ops/reset/pipeline-data",
        "/api/ops/reset/pipeline-metadata",
        "/api/ops/reset/answer-pool",
    ):
        assert legacy_route not in danger_body


def test_settings_tab_js_subtabs_scheduler_and_ai_prompts(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/settings_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    subtabs_match = re.search(r"const SUBTABS = \[(.*?)\];", js, flags=re.DOTALL)
    assert subtabs_match is not None
    subtabs_src = subtabs_match.group(1)
    assert "operations" not in subtabs_src.lower()
    assert re.findall(r'id:\s*"([^"]+)"', subtabs_src) == [
        "ai-pipeline",
        "ai-prompts",
        "browser-assist",
        "detection-phrases",
        "system-scheduler",
    ]
    assert re.findall(r'label:\s*"([^"]+)"', subtabs_src) == [
        "Pipeline",
        "AI Settings",
        "Browser",
        "Detection",
        "System",
    ]
    assert 'activeSubtab: "ai-pipeline"' in js

    # Scheduler controls in System subtab
    sys_body = _extract_js_block(js, "function renderSystemScheduler(container, s)")
    for btn_id, action in (
        ("scheduler-check-status-btn", "status"),
        ("scheduler-enable-btn", "install"),
        ("scheduler-disable-btn", "uninstall"),
    ):
        assert f'"{btn_id}"' in sys_body
        assert f'runSchedulerAction("{action}")' in sys_body
    assert '"scheduler-live-status"' in sys_body

    sched_action_body = _extract_js_block(js, "async function runSchedulerAction(action, opts = {}) {")
    assert '"/api/ops/scheduler/status"' in sched_action_body
    assert '"/api/ops/scheduler/install"' in sched_action_body
    assert '"/api/ops/scheduler/uninstall"' in sched_action_body

    # AI Instructions (ai-prompts) subtab
    load_prompts_body = _extract_js_block(js, "async function loadPrompts()")
    assert '"/api/settings/prompts"' in load_prompts_body

    prompts_body = _extract_js_block(js, "function renderAiPrompts(container)")
    assert '"/api/settings/prompts/${encodeURIComponent(key)}"' in prompts_body.replace("`", '"')
    assert 'method: "PUT"' in prompts_body
    assert '"/api/settings/prompts/${encodeURIComponent(key)}/reset"' in prompts_body.replace("`", '"')
    assert 'method: "POST"' in prompts_body
    assert "window.confirm(" in prompts_body
    assert '"Reset to Default"' in prompts_body


def test_browser_non_persistent_theme_and_nav_analytics_ops_settings_flows(
    tmp_path: Path,
) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    recorded_calls: list[tuple[str, str, Any]] = []
    task_running = False
    prompt_state = {
        "key": "fit_eval",
        "label": "Fit Evaluation",
        "description": "Scores job fit.",
        "content": "Default fit prompt",
        "is_override": False,
    }

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context(color_scheme="light", viewport={"width": 1600, "height": 900})
            page = context.new_page()
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("dialog", lambda dlg: dlg.accept())

            def handle_route(route):
                nonlocal task_running
                req = route.request
                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                raw_body = req.post_data or ""
                json_body = None
                if raw_body:
                    try:
                        json_body = json.loads(raw_body)
                    except json.JSONDecodeError:
                        json_body = raw_body
                recorded_calls.append((req.method, parsed.path, json_body))

                def fulfill_json(payload: Any, status: int = 200) -> None:
                    route.fulfill(
                        status=status,
                        headers={"content-type": "application/json"},
                        body=json.dumps(payload),
                    )

                if parsed.path == "/api/home":
                    fulfill_json({"content": "# Home\n\nReady."})
                    return
                if parsed.path == "/api/ops/digests":
                    fulfill_json(
                        {
                            "digests": [
                                {"filename": "2026-12-09.md", "date": "2026-12-09"},
                                {"filename": "2026-12-08.md", "date": "2026-12-08"},
                            ]
                        }
                    )
                    return
                if parsed.path == "/api/ops/digest/2026-12-09.md":
                    fulfill_json(
                        {
                            "exists": True,
                            "filename": "2026-12-09.md",
                            "date": "2026-12-09",
                            "text": "# Digest Dec 9\n\nLatest content.",
                        }
                    )
                    return
                if parsed.path == "/api/ops/digest/2026-12-08.md":
                    fulfill_json(
                        {
                            "exists": True,
                            "filename": "2026-12-08.md",
                            "date": "2026-12-08",
                            "text": "# Digest Dec 8\n\nOlder archive content.",
                        }
                    )
                    return
                if parsed.path == "/api/ops/tasks/current":
                    if task_running:
                        fulfill_json(
                            {
                                "running": True,
                                "status": "running",
                                "task_id": "t-101",
                                "name": "Daily Pipeline",
                                "started_at": "2026-12-09T12:00:00Z",
                                "lines": ["Starting pipeline...", "Discovery complete."],
                            }
                        )
                    else:
                        fulfill_json({"running": False, "status": "idle", "lines": []})
                    return
                if parsed.path == "/api/ops/tasks/cancel":
                    task_running = False
                    fulfill_json({"ok": True, "message": "Cancellation requested."})
                    return
                if parsed.path == "/api/ops/init-workspace":
                    task_running = True
                    fulfill_json(
                        {"task_id": "t-101", "message": "Launched workspace initialization"}
                    )
                    return
                if parsed.path == "/api/ops/maintenance":
                    fulfill_json(
                        {
                            "links_checked": 4,
                            "links_closed": 1,
                            "ghosted_count": 2,
                        }
                    )
                    return
                if parsed.path == "/api/ops/health-check":
                    fulfill_json(
                        {
                            "ok": False,
                            "checks": [
                                {"name": "Python", "status": "ok", "detail": "3.12"},
                                {"name": "pdflatex", "status": "warn", "detail": "MiKTeX"},
                            ],
                        }
                    )
                    return
                if parsed.path == "/api/ops/backups":
                    fulfill_json(
                        {
                            "backups": [
                                {
                                    "filename": "jobs_20261209_080000.db",
                                    "size_bytes": 4096,
                                    "modified_at": "2026-12-09T08:00:00Z",
                                }
                            ]
                        }
                    )
                    return
                if parsed.path == "/api/ops/backups/restore":
                    fulfill_json(
                        {
                            "restored": json_body["filename"],
                            "safety_backup": "jobs_safety.db",
                        }
                    )
                    return
                if parsed.path == "/api/ops/scheduler/status":
                    fulfill_json(
                        {
                            "ok": True,
                            "installed": False,
                            "task_name": "ResumeAgentDaily",
                            "run_time": "08:00",
                        }
                    )
                    return
                if parsed.path == "/api/ops/scheduler/install":
                    fulfill_json(
                        {
                            "ok": True,
                            "installed": True,
                            "task_name": "ResumeAgentDaily",
                            "run_time": "08:00",
                            "message": "Schedule enabled.",
                        }
                    )
                    return
                if parsed.path == "/api/ops/scheduler/uninstall":
                    fulfill_json(
                        {
                            "ok": True,
                            "installed": False,
                            "task_name": "ResumeAgentDaily",
                            "message": "Schedule disabled.",
                        }
                    )
                    return
                if parsed.path == "/api/settings/prompts":
                    fulfill_json({"prompts": [prompt_state]})
                    return
                if parsed.path == "/api/settings/prompts/fit_eval":
                    prompt_state["content"] = json_body["content"]
                    prompt_state["is_override"] = True
                    fulfill_json({"content": prompt_state["content"], "is_override": True})
                    return
                if parsed.path == "/api/settings/prompts/fit_eval/reset":
                    prompt_state["content"] = "Default fit prompt"
                    prompt_state["is_override"] = False
                    fulfill_json({"content": "Default fit prompt", "is_override": False})
                    return

                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                route.fulfill(
                    status=resp.status_code,
                    headers=dict(resp.headers),
                    body=resp.content,
                )

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # 1. Non-persistent theme: toggle works for session, zero localStorage, resets on reload
            assert page.evaluate("() => window.localStorage.length") == 0
            assert page.evaluate("() => document.documentElement.dataset.theme || ''") == ""
            page.click("#theme-toggle-btn")
            assert page.evaluate("() => document.documentElement.dataset.theme") == "dark"
            assert page.evaluate("() => window.localStorage.length") == 0
            page.reload(wait_until="networkidle")
            assert page.evaluate("() => document.documentElement.dataset.theme || ''") == ""
            assert page.evaluate("() => window.localStorage.length") == 0

            # 2. Analytics tab: Daily Pipeline Runs & Past Digests picker
            page.click('.tab-btn[data-tab="analytics"]')
            page.wait_for_selector("#tab-analytics.active")
            page.wait_for_selector("#digest-date-select option[value='2026-12-08.md']", state="attached")
            assert "Latest content." in page.locator("#digest-viewer").inner_text()
            page.select_option("#digest-date-select", "2026-12-08.md")
            page.wait_for_function(
                "() => document.getElementById('digest-viewer').innerText.includes('Older archive content.')"
            )

            # 3. Operations tab: No Dry Run/launchers, Setup Health + Initialize Workspace, Run Logs, Monitor Stop, Health, Restore, 2 Danger Zone buttons
            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.wait_for_selector("#ops-backups-tbody tr button")
            assert "jobs_20261209_080000.db" in page.locator("#ops-backups-tbody").inner_text()

            assert page.locator("#ops-dry-run-toggle").count() == 0
            assert page.locator("#run-daily-btn").count() == 0
            assert page.locator("#ops-discover-btn").count() == 0
            assert page.locator("#ops-tailor-presets").count() == 0
            assert page.locator("#ops-batch-apply-btn").count() == 0
            assert page.locator("#run-maintenance-btn").count() == 0
            assert page.locator("#ops-run-logs-card").count() == 1

            page.click("#ops-init-workspace-btn")
            page.wait_for_function(
                "() => document.getElementById('ops-task-status-badge').textContent === 'running'"
            )
            assert page.locator("#ops-task-stop-btn").is_disabled() is False
            page.click("#ops-task-stop-btn")
            page.wait_for_function(
                "() => document.getElementById('ops-task-status-badge').textContent === 'idle'"
            )

            page.click("#ops-health-check-btn")
            page.wait_for_selector("#ops-health-check-list .ops-health-item")
            assert "MiKTeX" in page.locator("#ops-health-check-list").inner_text()

            page.locator("#ops-backups-tbody tr button").first.click()
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_function(
                "() => document.getElementById('backup-status-msg').textContent.includes('jobs_20261209_080000.db')"
            )

            assert page.locator("#danger-zone-card .danger-zone-row button").count() == 2
            page.click("#reset-job-history-btn")
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_function(
                "() => window.PauseResumeCommon.getNoticeQueue().some((n) => n.message.includes('Job history cleared'))"
            )
            while page.locator("#action-notice-dismiss").is_visible():
                if "Job history cleared" in page.locator("#action-notice-message").inner_text():
                    break
                page.click("#action-notice-dismiss")
            assert "Job history cleared" in page.locator("#action-notice-message").inner_text()

            # 4. Settings tab: default ai-pipeline, no operations subtab, AI Instructions save/reset, System scheduler
            page.click("#topbar-settings-btn")
            page.wait_for_selector("#tab-ops.active")
            assert "active" in (page.locator("#topbar-settings-btn").get_attribute("class") or "").split()
            page.wait_for_selector("#settings-subtabs-bar .rb-subtab-btn")
            assert page.locator('#settings-subtabs-bar [data-subtab="operations"]').count() == 0
            assert page.locator('#settings-subtabs-bar [data-subtab="ai-pipeline"].active').count() == 1

            page.click('#settings-subtabs-bar [data-subtab="ai-prompts"]')
            page.wait_for_selector("summary.settings-advanced-prompts-summary")
            page.click("summary.settings-advanced-prompts-summary")
            page.wait_for_selector('.settings-prompt-card[data-prompt-key="fit_eval"]')
            page.fill('.settings-prompt-card[data-prompt-key="fit_eval"] textarea', "Custom prompt text")
            page.click('.settings-prompt-card[data-prompt-key="fit_eval"] button.btn-primary')
            page.wait_for_function(
                "() => document.querySelector('.settings-prompt-card[data-prompt-key=\"fit_eval\"]').innerText.includes('Saved custom instruction override')"
            )
            page.click('.settings-prompt-card[data-prompt-key="fit_eval"] button.btn-warn')
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_function(
                "() => document.querySelector('.settings-prompt-card[data-prompt-key=\"fit_eval\"]').innerText.includes('Reset to built-in default.')"
            )

            page.click('#settings-subtabs-bar [data-subtab="system-scheduler"]')
            page.wait_for_selector("#scheduler-enable-btn")
            page.click("#scheduler-enable-btn")
            page.wait_for_function(
                "() => document.getElementById('scheduler-live-status').innerText.includes('Installed: Yes')"
            )
            page.click("#scheduler-disable-btn")
            page.wait_for_function(
                "() => document.getElementById('scheduler-live-status').innerText.includes('Installed: No')"
            )

            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"

            # Verify exact API payloads sent by UI controls
            assert ("POST", "/api/ops/init-workspace", {}) in recorded_calls
            assert ("POST", "/api/ops/tasks/cancel", None) in recorded_calls
            assert ("POST", "/api/ops/backups/restore", {"filename": "jobs_20261209_080000.db"}) in recorded_calls
            assert ("POST", "/api/ops/reset/job-history", {"confirm": True}) in recorded_calls
            assert ("PUT", "/api/settings/prompts/fit_eval", {"content": "Custom prompt text"}) in recorded_calls
            assert ("POST", "/api/settings/prompts/fit_eval/reset", None) in recorded_calls
            assert ("POST", "/api/ops/scheduler/install", None) in recorded_calls
            assert ("POST", "/api/ops/scheduler/uninstall", None) in recorded_calls
        finally:
            browser.close()
