from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard
from resume_agent.ops.session_logs import SessionLogStore, describe_mutating_action
from resume_agent.ops.task_runner import TaskRunner


def _make_isolated_app(
    tmp_path: Path,
    *,
    popen_fn: Any = subprocess.Popen,
    session_logs: SessionLogStore | None = None,
) -> tuple[Any, SessionLogStore]:
    user_dir = tmp_path / "user_data"
    config_dir = user_dir / "config"
    bank_dir = user_dir / "resume_bank"
    backup_dir = user_dir / "backups"
    tailored_dir = tmp_path / "tailored"
    prompts_dir = tmp_path / "data" / "prompts"
    digest_dir = tmp_path / "digests"
    for d in (user_dir, config_dir, bank_dir, backup_dir, tailored_dir, prompts_dir, digest_dir):
        d.mkdir(parents=True, exist_ok=True)

    tpl_bank = Path(__file__).resolve().parents[2] / "templates" / "resume_bank"
    if tpl_bank.is_dir():
        shutil.copytree(tpl_bank, bank_dir, dirs_exist_ok=True)

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    tpl_profile = Path(__file__).resolve().parents[2] / "templates" / "config" / "profile.example.yaml"
    profile_path = config_dir / "profile.yaml"
    if tpl_profile.is_file():
        shutil.copyfile(tpl_profile, profile_path)
    else:
        profile_path.write_text(
            "name: Test User\nemail: test@example.com\nlocation: Seattle, WA\n",
            encoding="utf-8",
        )
    filters_path = config_dir / "filters.yaml"
    filters_path.write_text(
        "\n".join(
            [
                "active_profile: default",
                "profiles:",
                "  default:",
                "    target_role_summary: Software Engineer",
                "    title_include: []",
                "    title_exclude: []",
                "    keywords_any: []",
                "    min_keyword_matches: 0",
                "    keywords_exclude: []",
                "    max_years_experience: 10",
                "    allowed_locations: []",
                "    blocked_companies: []",
                "    preferred_companies: []",
                "    min_llm_fit_score: 5",
                "    custom_llm_notes: ''",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    sources_path = config_dir / "sources.yaml"
    sources_path.write_text("boards: []\nmanual_jobs: []\n", encoding="utf-8")
    settings_path = config_dir / "settings.yaml"
    settings_path.write_text("max_jobs_per_run: 10\n", encoding="utf-8")

    (prompts_dir / "fit_eval.txt").write_text("Default fit prompt", encoding="utf-8")

    store = session_logs if session_logs is not None else SessionLogStore()
    runner = TaskRunner(popen_fn=popen_fn, session_logs=store)
    app = dashboard.create_app(
        db_path=db_path,
        profile_path=profile_path,
        filters_path=filters_path,
        sources_path=sources_path,
        settings_path=settings_path,
        resume_bank_dir=bank_dir,
        tailored_dir=tailored_dir,
        project_root=tmp_path,
        digest_dir=digest_dir,
        backup_dir=backup_dir,
        prompts_dir=prompts_dir,
        popen_fn=popen_fn,
        task_runner=runner,
        session_logs=store,
    )
    return app, store


def _seed_job(db_path: Path, *, url: str = "https://example.com/jobs/1") -> int:
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO jobs (
                dedupe_key, canonical_url, company, role, source, raw_text, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,
            (
                f"manual|{url}",
                url,
                "Acme",
                "Software Engineer",
                "manual",
                "Software Engineer at Acme\nPython and FastAPI experience required.",
                "DISCOVERED",
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


# ---------------------------------------------------------------------------
# 1. SessionLogStore unit tests
# ---------------------------------------------------------------------------


def test_session_log_store_init_validation() -> None:
    for bad in (0, -5, True, False):
        with pytest.raises(ValueError):
            SessionLogStore(max_entries=bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            SessionLogStore(max_lines_per_entry=bad)  # type: ignore[arg-type]


def test_session_log_store_crud_and_line_cap() -> None:
    store = SessionLogStore(max_entries=10, max_lines_per_entry=3)

    eid = store.create_entry(
        "act:test",
        label="Test Action",
        method="post",
        path="/api/test",
        status="not-a-valid-status",
        lines=["init-1", "init-2"],
    )
    entry = store.get_entry(eid)
    assert entry is not None
    assert entry["status"] == "running"
    assert entry["method"] == "POST"
    assert entry["finished_at"] is None
    assert entry["lines"] == ["init-1", "init-2"]

    assert store.append_line(eid, "line-3") is True
    assert store.append_line(eid, "line-4") is True
    assert store.append_line("", "ignored") is False
    assert store.append_line("missing-id", "ignored") is False

    # max_lines_per_entry=3 evicts oldest line ("init-1")
    entry_after_append = store.get_entry(eid)
    assert entry_after_append is not None
    assert entry_after_append["lines"] == ["init-2", "line-3", "line-4"]

    # Mutating returned lines copy does not mutate internal store
    entry_after_append["lines"].append("tamper")
    assert store.get_entry(eid)["lines"] == ["init-2", "line-3", "line-4"]  # type: ignore[index]

    assert store.finish_entry("", "completed") is False
    assert store.finish_entry("missing-id", "completed") is False
    assert (
        store.finish_entry(
            eid,
            "completed",
            exit_code=0,
            summary_lines=["summary-line"],
        )
        is True
    )

    finished = store.get_entry(eid)
    assert finished is not None
    assert finished["status"] == "completed"
    assert finished["exit_code"] == 0
    assert finished["finished_at"] is not None
    assert finished["lines"] == ["line-3", "line-4", "summary-line"]

    # Pre-finished initial status sets finished_at immediately
    eid2 = store.create_entry("act:done", status="failed")
    e2 = store.get_entry(eid2)
    assert e2 is not None
    assert e2["status"] == "failed"
    assert e2["finished_at"] is not None

    # Invalid status in finish_entry defaults to completed; bool exit_code is ignored
    store.finish_entry(eid2, "unknown-status", exit_code=True)  # type: ignore[arg-type]
    e2_after = store.get_entry(eid2)
    assert e2_after is not None
    assert e2_after["status"] == "completed"
    assert e2_after["exit_code"] is None

    # list_entries returns newest first without full lines
    listed = store.list_entries()
    assert [item["id"] for item in listed] == [eid2, eid]
    assert "lines" not in listed[0]
    assert listed[1]["line_count"] == 3
    assert store.get_entry("") is None


def test_session_log_store_200_entry_rolling_cap() -> None:
    store = SessionLogStore()  # default max_entries=200
    created_ids: list[str] = []
    for idx in range(215):
        created_ids.append(store.create_entry(f"act:{idx}", f"Action {idx}"))

    listed = store.list_entries()
    assert len(listed) == 200
    # Newest first: 214 down to 15
    assert [item["id"] for item in listed] == list(reversed(created_ids[15:]))
    # Oldest 15 evicted
    for evicted_id in created_ids[:15]:
        assert store.get_entry(evicted_id) is None
    assert store.get_entry(created_ids[15]) is not None


def test_session_log_store_thread_safety() -> None:
    store = SessionLogStore(max_entries=100, max_lines_per_entry=50)
    errors: list[Exception] = []

    def worker(worker_idx: int) -> None:
        try:
            for step in range(25):
                eid = store.create_entry(f"w{worker_idx}:{step}", f"Worker {worker_idx} #{step}")
                store.append_line(eid, f"line-a-{step}")
                store.append_line(eid, f"line-b-{step}")
                store.finish_entry(eid, "completed", exit_code=0, summary_lines=["ok"])
                _ = store.list_entries()
                _ = store.get_entry(eid)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []
    listed = store.list_entries()
    assert len(listed) == 100
    assert all(item["status"] == "completed" for item in listed)


# ---------------------------------------------------------------------------
# 2. TaskRunner streaming into SessionLogStore
# ---------------------------------------------------------------------------


def test_task_runner_streams_completed_and_current_endpoint(tmp_path: Path) -> None:
    app, store = _make_isolated_app(tmp_path)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    runner: TaskRunner = app.state.task_runner

    task_id = runner.start(
        "stream-ok",
        [sys.executable, "-c", "import sys; print('alpha'); print('beta', file=sys.stderr)"],
        cwd=tmp_path,
        label="Stream OK",
        method="POST",
        path="/api/ops/stream-ok",
    )
    status = runner.wait(timeout_sec=5.0)
    assert status["task_id"] == task_id
    assert status["status"] == "completed"
    log_id = status["log_id"]
    assert log_id

    current_resp = client.get("/api/ops/tasks/current")
    assert current_resp.status_code == 200
    assert current_resp.json()["log_id"] == log_id

    entry = store.get_entry(log_id)
    assert entry is not None
    assert entry["status"] == "completed"
    assert entry["exit_code"] == 0
    assert "alpha" in entry["lines"]
    assert "beta" in entry["lines"]


def test_task_runner_streams_failed_transition(tmp_path: Path) -> None:
    store = SessionLogStore()
    runner = TaskRunner(session_logs=store)

    runner.start(
        "stream-fail",
        [sys.executable, "-c", "import sys; print('boom'); sys.exit(2)"],
        cwd=tmp_path,
        label="Stream Fail",
    )
    status = runner.wait(timeout_sec=5.0)
    assert status["status"] == "failed"
    assert status["exit_code"] == 2
    entry = store.get_entry(status["log_id"])
    assert entry is not None
    assert entry["status"] == "failed"
    assert entry["exit_code"] == 2
    assert "boom" in entry["lines"]


def test_task_runner_streams_cancelled_transition(tmp_path: Path) -> None:
    store = SessionLogStore()
    runner = TaskRunner(session_logs=store)

    runner.start(
        "stream-cancel",
        [
            sys.executable,
            "-c",
            "import time, sys; print('started'); sys.stdout.flush(); time.sleep(30)",
        ],
        cwd=tmp_path,
        label="Stream Cancel",
    )

    deadline = time.monotonic() + 3.0
    log_id = None
    while time.monotonic() < deadline:
        st = runner.get_status()
        log_id = st.get("log_id")
        if log_id and "started" in (store.get_entry(log_id) or {}).get("lines", []):
            break
        time.sleep(0.05)

    assert log_id is not None
    running_entry = store.get_entry(log_id)
    assert running_entry is not None
    assert running_entry["status"] == "running"

    assert runner.cancel(timeout_sec=3.0) is True
    cancelled_entry = store.get_entry(log_id)
    assert cancelled_entry is not None
    assert cancelled_entry["status"] == "cancelled"
    assert any("cancelled by user" in line.lower() for line in cancelled_entry["lines"])


# ---------------------------------------------------------------------------
# 3. Middleware logging & /api/ops/tasks/history endpoints
# ---------------------------------------------------------------------------


def test_middleware_logs_sync_mutating_actions_and_history_endpoints(tmp_path: Path) -> None:
    app, _ = _make_isolated_app(tmp_path)
    job_id = _seed_job(tmp_path / "jobs.db")
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    assert client.post("/api/jobs/refilter").status_code == 200
    assert (
        client.post(
            "/api/jobs/intake",
            json={"input_text": "Software Engineer at Beta\nhttps://example.com/jobs/2\nPython FastAPI"},
        ).status_code
        == 200
    )
    assert client.patch(f"/api/jobs/{job_id}/notes", json={"notes": "Looks good"}).status_code == 200
    assert client.post(f"/api/jobs/{job_id}/fit/deterministic").status_code == 200
    profile_payload = client.get("/api/profile").json()["profile"]
    assert client.put("/api/profile", json=profile_payload).status_code == 200
    bank_resp = client.get("/api/resume-bank").json()
    bank_data = bank_resp.get("bank", bank_resp)
    assert (
        client.put(
            "/api/resume-bank/bank",
            json={
                "schema_version": bank_data.get("schema_version", 1),
                "text_format": bank_data.get("text_format", "latex"),
                "header": bank_data["header"],
                "section_order": bank_data["section_order"],
                "section_titles": bank_data.get("section_titles", {}),
                "selection_limits": bank_data.get("selection_limits", {}),
            },
        ).status_code
        == 200
    )

    pool_create = client.post(
        "/api/answer-pool",
        json={"question_text": "Sponsorship?", "answer_text": "No", "tag": "Human"},
    )
    assert pool_create.status_code == 200
    answer_id = pool_create.json()["id"]
    assert (
        client.put(
            f"/api/answer-pool/{answer_id}",
            json={"question_text": "Sponsorship?", "answer_text": "Yes", "tag": "Human"},
        ).status_code
        == 200
    )
    assert client.delete(f"/api/answer-pool/{answer_id}").status_code == 200

    backup_create = client.post("/api/ops/backup")
    assert backup_create.status_code == 200
    backup_filename = backup_create.json()["filename"]
    assert client.delete(f"/api/ops/backups/{backup_filename}").status_code == 200

    settings_payload = client.get("/api/settings").json()["settings"]
    assert client.put("/api/settings", json=settings_payload).status_code == 200
    prompt_key = client.get("/api/settings/prompts").json()["prompts"][0]["key"]
    assert (
        client.put(
            f"/api/settings/prompts/{prompt_key}",
            json={"content": "Custom prompt override"},
        ).status_code
        == 200
    )
    notifs = client.get("/api/notifications").json()["notifications"]
    notif_key = next(n["key"] for n in notifs if n.get("dismissible"))
    assert client.post(f"/api/notifications/{notif_key}/dismiss").status_code == 200

    # Failing mutating action should be recorded as failed
    assert client.patch("/api/jobs/999999/notes", json={"notes": "missing"}).status_code == 404

    history_resp = client.get("/api/ops/tasks/history")
    assert history_resp.status_code == 200
    logs = history_resp.json()["logs"]
    assert len(logs) == 15

    # Newest first
    assert logs[0]["label"] == "Save Job #999999 Notes"
    assert logs[0]["status"] == "failed"
    assert logs[0]["exit_code"] == 1

    labels = [item["label"] for item in logs]
    expected_labels = [
        "Save Job #999999 Notes",
        f"Dismiss Notification ({notif_key})",
        f"Save Prompt ({prompt_key})",
        "Save Settings",
        f"Delete Backup ({backup_filename})",
        "Create Backup",
        f"Delete Answer Pool #{answer_id}",
        f"Update Answer Pool #{answer_id}",
        "Add Answer Pool Entry",
        "Save Resume Bank",
        "Save Profile",
        f"Recalculate Deterministic Fit #{job_id}",
        f"Save Job #{job_id} Notes",
        "Add Job",
        "Refilter Jobs",
    ]
    assert labels == expected_labels

    # Detail endpoint 200 + 404
    detail_resp = client.get(f"/api/ops/tasks/history/{logs[1]['id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert any(f"POST /api/notifications/{notif_key}/dismiss" in line for line in detail["lines"])
    assert any("HTTP 200" in line for line in detail["lines"])

    assert client.get("/api/ops/tasks/history/unknown-log-id").status_code == 404


def test_middleware_excludes_get_preview_quota_and_task_launchers_no_double_log(
    tmp_path: Path,
) -> None:
    class _FakeProc:
        def __init__(self) -> None:
            self.pid = 424242
            self.stdout = None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    app, _ = _make_isolated_app(tmp_path, popen_fn=lambda *a, **kw: _FakeProc())
    # Seed an AI_FILTER_PASSED job so /api/ops/run-agent launches a task instead of returning early
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                dedupe_key, canonical_url, company, role, source, raw_text, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """,
            (
                "manual|https://example.com/jobs/prefilter",
                "https://example.com/jobs/prefilter",
                "Acme",
                "Software Engineer",
                "manual",
                "Software Engineer at Acme\nPython",
                "AI_FILTER_PASSED",
            ),
        )
        conn.commit()
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    runner: TaskRunner = app.state.task_runner

    # GET requests excluded
    assert client.get("/api/ops/tasks/history").status_code == 200
    assert client.get("/api/ops/tasks/current").status_code == 200
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/settings").status_code == 200

    # Excluded POST endpoints (even if preview returns 404/422 without a template, it must not log)
    assert client.post("/api/resume-bank/preview", json={}).status_code in (200, 400, 404, 422)
    assert client.post("/api/ops/quota/refresh").status_code == 200
    assert client.post("/api/ops/tasks/cancel").status_code == 200
    assert client.get("/api/ops/tasks/history").json()["logs"] == []

    # TaskRunner launchers must create exactly 1 log entry each (no middleware double-logging)
    launchers = [
        ("/api/ops/run-agent", {"max_jobs": 5}),
        ("/api/ops/discover", {"source_mode": "ats", "dry_run": True}),
        ("/api/ops/run-pipeline", {"dry_run": True}),
        ("/api/ops/batch-apply", {"limit": 2, "parallel_tabs": 1, "dry_run": True}),
        ("/api/ops/maintenance", {"task": "check_links", "dry_run": True}),
    ]
    for idx, (endpoint, payload) in enumerate(launchers, start=1):
        resp = client.post(endpoint, json=payload)
        assert resp.status_code == 200, f"{endpoint} failed: {resp.text}"
        runner.wait(timeout_sec=5.0)
        logs = client.get("/api/ops/tasks/history").json()["logs"]
        assert len(logs) == idx, f"Expected {idx} log(s) after {endpoint}, got {len(logs)}"

    assert describe_mutating_action("POST", "/api/ops/run-daily")[1] == "Run Daily Pipeline (Sync)"


# ---------------------------------------------------------------------------
# 4. Operations UI tests (static + Playwright browser)
# ---------------------------------------------------------------------------


def test_operations_ui_two_pane_monitor_clear_spinner_and_no_cdns(tmp_path: Path) -> None:
    app, _ = _make_isolated_app(tmp_path)
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    html = client.get("/").text
    js = client.get("/static/operations_tab.js").text
    css = client.get("/static/operations.css").text
    shared_css = client.get("/static/styles.css").text

    assert 'class="ops-task-body ops-task-split"' in html
    assert 'class="ops-log-sidebar"' in html
    assert 'id="ops-log-history-list"' in html
    assert 'class="ops-log-terminal-pane"' in html
    assert 'id="ops-task-logs"' in html
    assert 'id="ops-clear-logs-btn"' in html

    assert "selectHistoryLog" in js
    assert "loadTaskHistory" in js
    assert "withButtonSpinner" in js
    assert "ops-log-history-list" in js

    assert ".ops-task-split" in css
    assert ".ops-log-sidebar" in css
    assert ".ops-log-item.active" in css
    assert ".btn-spinner" in shared_css
    assert "@keyframes btn-spin" in shared_css

    for asset in (html, js, css, shared_css):
        lowered = asset.lower()
        assert "cdn." not in lowered
        assert "https://unpkg.com" not in lowered
        assert "https://cdn.jsdelivr.net" not in lowered


def test_operations_ui_browser_history_click_clear_and_spinner(tmp_path: Path) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    sync_playwright = playwright.sync_playwright

    app, store = _make_isolated_app(tmp_path)
    e1 = store.create_entry("act:first", "First Action", method="POST", path="/api/ops/backup", status="completed")
    store.append_line(e1, "first-line-1")
    store.append_line(e1, "first-line-2")
    store.finish_entry(e1, "completed", exit_code=0)

    e2 = store.create_entry("act:second", "Second Action", method="PUT", path="/api/settings", status="completed")
    store.append_line(e2, "second-line-1")
    store.finish_entry(e2, "completed", exit_code=0)

    client = TestClient(app, base_url="http://127.0.0.1:8765")

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page()

            def handle_route(route: Any) -> None:
                req = route.request
                parsed = urlsplit(req.url)
                path_qs = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                if path_qs == "/api/ops/health-check":
                    # Small delay so .btn-spinner is observable in the DOM while in-flight
                    time.sleep(0.15)
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"checks": [{"name": "DB", "ok": True, "detail": "OK"}]}),
                    )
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

            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.wait_for_selector("#ops-log-history-list .ops-log-item")

            items = page.locator("#ops-log-history-list .ops-log-item")
            assert items.count() == 2
            # Newest entry (e2) selected by default
            page.wait_for_function(
                "() => document.getElementById('ops-task-logs').textContent.includes('second-line-1')"
            )

            # Click older entry (e1) and verify terminal updates
            page.click(f'#ops-log-history-list .ops-log-item[data-log-id="{e1}"]')
            page.wait_for_function(
                "() => document.getElementById('ops-task-logs').textContent.includes('first-line-1')"
            )
            assert "first-line-2" in page.locator("#ops-task-logs").inner_text()
            assert "First Action" in page.locator("#ops-task-name").inner_text()

            # Clear button clears terminal output without deleting sidebar history
            page.click("#ops-clear-logs-btn")
            page.wait_for_function(
                "() => document.getElementById('ops-task-logs').textContent === 'Logs cleared.'"
            )
            assert page.locator("#ops-log-history-list .ops-log-item").count() == 2

            # Operations button shows .btn-spinner while in-flight, then removes it
            page.click("#ops-health-check-btn")
            page.wait_for_selector("#ops-health-check-btn .btn-spinner", timeout=2000)
            page.wait_for_selector("#ops-health-check-list .ops-health-item", timeout=3000)
            assert page.locator("#ops-health-check-btn .btn-spinner").count() == 0
        finally:
            browser.close()
