"""Unit and Playwright UI tests for UX-1.19, UX-2.1, UX-2.2, UX-2.13, and UX-2.14."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "data" / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app)


def test_reset_job_history_endpoint_wipes_jobs_and_runs_but_preserves_user_data_and_answer_pool(
    tmp_path: Path,
) -> None:
    """UX-2.14: POST /api/ops/reset/job-history wipes jobs/runs/artifacts while keeping user_data/ and answer_pool."""
    db_path = tmp_path / "data" / "jobs.db"
    db.init_db(db_path)

    # Populate user_data/ files
    profile_yaml = tmp_path / "user_data" / "config" / "profile.yaml"
    bank_yaml = tmp_path / "user_data" / "resume_bank" / "bank.yaml"
    jobs_txt = tmp_path / "user_data" / "jobs.txt"
    profile_yaml.parent.mkdir(parents=True, exist_ok=True)
    bank_yaml.parent.mkdir(parents=True, exist_ok=True)
    profile_yaml.write_text("personal:\n  full_name: Ada Lovelace\n", encoding="utf-8")
    bank_yaml.write_text("schema_version: 1\n", encoding="utf-8")
    jobs_txt.write_text("https://boards.greenhouse.io/acme/jobs/1\n", encoding="utf-8")

    # Populate answer_pool in jobs.db
    db.upsert_pool_answer(
        question_text="Are you authorized to work in the US?",
        answer_text="Yes",
        tag="Human",
        db_path=db_path,
    )

    # Populate scraped jobs, discovery runs, and pipeline runs
    db.upsert_job(
        raw_text="Senior Python Engineer at Acme",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="Senior Python Engineer",
        db_path=db_path,
    )
    db.record_discovery_run(
        source="ats",
        started_at="2026-12-09T08:00:00Z",
        finished_at="2026-12-09T08:01:00Z",
        fetched_count=5,
        inserted_count=1,
        db_path=db_path,
    )
    with db.get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pipeline_runs (trigger, profile_name, status, started_at, discovered_count)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("manual", "default", "completed", "2026-12-09T08:00:00Z", 1),
        )
        conn.commit()

    # Populate generated artifacts
    artifacts = [
        tmp_path / "tailored_resumes" / "Acme_1.pdf",
        tmp_path / "data" / "backups" / "jobs_2026-12-09.db",
        tmp_path / "data" / "digests" / "2026-12-09.md",
        tmp_path / "data" / "logs" / "daily_pipeline.log",
    ]
    for artifact in artifacts:
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("generated", encoding="utf-8")

    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    client = TestClient(app)

    # Confirmation is required
    no_confirm = client.post("/api/ops/reset/job-history", json={})
    assert no_confirm.status_code == 400

    # Execute reset
    resp = client.post("/api/ops/reset/job-history", json={"confirm": True})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["reset"] == "job_history"
    assert payload["preserved"] == ["user_data", "answer_pool"]
    assert payload["errors"] == []
    assert payload["deleted_rows"] >= 3

    # Generated artifacts removed
    for artifact in artifacts:
        assert not artifact.exists(), f"Expected artifact to be removed: {artifact}"

    # Scraped jobs & runs wiped
    assert db.list_pipeline_runs(limit=10, db_path=db_path) == []
    with db.get_connection(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0] == 0

    # user_data/ files preserved
    assert profile_yaml.read_text(encoding="utf-8") == "personal:\n  full_name: Ada Lovelace\n"
    assert bank_yaml.read_text(encoding="utf-8") == "schema_version: 1\n"
    assert jobs_txt.read_text(encoding="utf-8") == "https://boards.greenhouse.io/acme/jobs/1\n"

    # answer_pool entries preserved
    pool_rows = db.list_answer_pool(db_path=db_path)
    assert len(pool_rows) == 1
    assert pool_rows[0]["question_text"] == "Are you authorized to work in the US?"
    assert pool_rows[0]["answer_text"] == "Yes"


def test_browser_ux_ops_and_analytics_overhaul(tmp_path: Path) -> None:
    """Playwright E2E check for UX-1.19, UX-2.1, UX-2.2, UX-2.13, and UX-2.14."""
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    recorded_calls: list[tuple[str, str, Any]] = []
    task_running = False

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                color_scheme="light",
                viewport={"width": 1600, "height": 900},
            )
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
                if parsed.path == "/api/analytics":
                    fulfill_json(
                        {
                            "total_jobs": 12,
                            "conversion_rates": {
                                "SUBMITTED_to_INTERVIEWING": 25,
                                "SUBMITTED_to_OFFER": 10,
                            },
                            "funnel_stages": [
                                {"stage": "DISCOVERED", "count": 12},
                                {"stage": "PREFILTER_PASSED", "count": 9},
                                {"stage": "AI_FILTER_PASSED", "count": 6},
                                {"stage": "TAILORED", "count": 5},
                                {"stage": "SUBMITTED", "count": 4},
                                {"stage": "INTERVIEWING", "count": 1},
                                {"stage": "OFFER", "count": 1},
                            ],
                            "fit_score_buckets": {"80-100": 4, "60-79": 5, "0-59": 3},
                            "by_source": {"ats": 10, "manual": 2},
                            "by_ats": {"greenhouse": 8, "lever": 4},
                        }
                    )
                    return
                if parsed.path == "/api/ops/digests":
                    fulfill_json(
                        {"digests": [{"filename": "2026-12-09.md", "date": "2026-12-09"}]}
                    )
                    return
                if parsed.path == "/api/ops/digest/2026-12-09.md":
                    fulfill_json(
                        {
                            "exists": True,
                            "filename": "2026-12-09.md",
                            "date": "2026-12-09",
                            "text": "# Daily Digest\n\nAll good.",
                        }
                    )
                    return
                if parsed.path == "/api/ops/runs":
                    fulfill_json(
                        {
                            "items": [
                                {
                                    "id": 42,
                                    "trigger": "manual",
                                    "profile_name": "default",
                                    "status": "completed",
                                    "started_at": "2026-12-09T08:00:00Z",
                                    "finished_at": "2026-12-09T08:02:00Z",
                                    "discovered_count": 12,
                                    "prefilter_passed_count": 9,
                                    "tailored_count": 5,
                                    "drafted_count": 3,
                                    "stale_closed_count": 1,
                                    "error_count": 0,
                                    "notes": "Morning run",
                                }
                            ],
                            "total": 1,
                        }
                    )
                    return
                if parsed.path == "/api/summary":
                    fulfill_json(
                        {
                            "total_jobs": 12,
                            "status_counts": {},
                            "recent_discovery_runs": [
                                {
                                    "id": 7,
                                    "source": "greenhouse",
                                    "started_at": "2026-12-09T08:00:00Z",
                                    "finished_at": "2026-12-09T08:00:30Z",
                                    "fetched_count": 15,
                                    "inserted_count": 12,
                                    "duplicate_count": 3,
                                    "error_count": 0,
                                    "notes": "ATS sync",
                                }
                            ],
                        }
                    )
                    return
                if parsed.path == "/api/ops/tasks/current":
                    if task_running:
                        fulfill_json(
                            {
                                "running": True,
                                "status": "running",
                                "task_id": "t-init-1",
                                "name": "Initialize Workspace",
                                "started_at": "2026-12-09T08:05:00Z",
                                "lines": ["Initializing workspace..."],
                            }
                        )
                    else:
                        fulfill_json({"running": False, "status": "idle", "lines": []})
                    return
                if parsed.path == "/api/ops/tasks/history":
                    fulfill_json({"logs": []})
                    return
                if parsed.path == "/api/ops/init-workspace":
                    task_running = True
                    fulfill_json({"task_id": "t-init-1", "message": "Workspace init started."})
                    return
                if parsed.path == "/api/ops/tasks/cancel":
                    task_running = False
                    fulfill_json({"ok": True, "message": "Cancelled."})
                    return
                if parsed.path == "/api/ops/backups":
                    fulfill_json({"backups": []})
                    return
                if parsed.path == "/api/ops/reset/job-history":
                    fulfill_json(
                        {
                            "reset": "job_history",
                            "deleted_rows": 14,
                            "removed_files": ["a.pdf"],
                            "removed_dirs": [],
                            "preserved": ["user_data", "answer_pool"],
                            "errors": [],
                        }
                    )
                    return
                if parsed.path == "/api/ops/reset/user-data":
                    fulfill_json(
                        {
                            "reset": "user_data",
                            "removed_files": ["jobs.db"],
                            "removed_dirs": [],
                            "restored_files": ["profile.yaml"],
                            "errors": [],
                        }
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

            # UX-2.13: Analytics tab keeps Funnel (with friendly labels), Fit Score Breakdown, Daily Digest; detaches raw run tables
            page.click('.tab-btn[data-tab="analytics"]')
            page.wait_for_selector("#tab-analytics.active")
            page.wait_for_selector("#funnel-chart-wrap svg")

            funnel_text = page.locator("#funnel-chart-wrap").inner_text()
            for friendly in ("New", "Passed Rules", "AI Approved", "Resume Ready", "Applied", "Interviewing", "Offer"):
                assert friendly in funnel_text, f"Expected friendly label {friendly!r} in funnel SVG"
            for raw_code in ("DISCOVERED", "PREFILTER_PASSED", "AI_FILTER_PASSED"):
                assert raw_code not in funnel_text, f"Raw status {raw_code!r} should not appear in funnel SVG"
            assert "%" not in funnel_text
            for count_str in ("12", "9", "6", "5", "4", "1"):
                assert count_str in funnel_text

            assert page.locator("#tab-analytics #analytics-fit-tiers-card").is_visible()
            assert page.locator("#tab-analytics #analytics-digest-card").is_visible()
            assert "All good." in page.locator("#digest-viewer").inner_text()
            assert page.locator("#tab-analytics #pipeline-runs-card").count() == 0

            # UX-1.19 & UX-2.2: Operations tab removes dry-run toggle and duplicate stage launchers
            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.wait_for_selector("#ops-run-logs-card")

            for removed_sel in (
                "#ops-dry-run-toggle",
                ".ops-mode-bar",
                "#run-daily-btn",
                "#ops-discover-btn",
                "#ops-prefilter-btn",
                "#ops-ai-filter-presets",
                "#ops-tailor-presets",
                "#ops-batch-apply-btn",
                "#run-maintenance-btn",
            ):
                assert page.locator(removed_sel).count() == 0, f"Removed control {removed_sel} still present"

            # UX-2.1: Setup Health card has Initialize Workspace button wired to POST /api/ops/init-workspace
            health_card = page.locator("#ops-init-workspace-btn").locator("xpath=ancestor::div[contains(@class, 'ops-card')]")
            assert "Setup Health" in health_card.locator(".card-header h2").inner_text()
            assert page.locator("#ops-init-workspace-btn").inner_text().strip() == "Initialize Workspace"

            page.click("#ops-init-workspace-btn")
            page.wait_for_function(
                "() => document.getElementById('ops-task-status-badge').textContent === 'running'"
            )
            page.click("#ops-task-stop-btn")
            page.wait_for_function(
                "() => document.getElementById('ops-task-status-badge').textContent === 'idle'"
            )

            # UX-2.13: Operations -> Run Logs shows Daily Pipeline Runs and Recent Discovery Runs
            run_logs_card = page.locator("#ops-run-logs-card")
            assert "Run Logs" in run_logs_card.locator(".card-header h2").inner_text()
            assert "Morning run" in page.locator("#ops-pipeline-runs-tbody").inner_text()
            assert "greenhouse" in page.locator("#ops-discovery-runs-tbody").inner_text()

            page.click("#ops-run-logs-refresh-btn")

            # UX-2.14: Danger Zone displays ONLY 2 buttons with exact labels and endpoints
            danger_btns = page.locator("#danger-zone-card .danger-zone-row button")
            assert danger_btns.count() == 2
            assert page.locator("#reset-job-history-btn").inner_text().strip() == "Clear Job History, Keep My Profile"
            assert page.locator("#reset-everything-btn").inner_text().strip() == "Reset Everything to Blank"

            assert page.locator("#ops-backups-delete-all-btn").is_disabled() is True

            page.click("#reset-job-history-btn")
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_function(
                "() => window.PauseResumeCommon.getNoticeQueue().some((n) => n.message.includes('Job history cleared'))"
            )
            page.click("#reset-everything-btn")
            page.wait_for_selector("#ui-confirm-modal:not(.hidden)")
            page.click("#ui-confirm-ok-btn")
            page.wait_for_function(
                "() => window.PauseResumeCommon.getNoticeQueue().some((n) => n.message.includes('Workspace reset to blank'))"
            )

            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"

            assert ("POST", "/api/ops/init-workspace", {}) in recorded_calls
            assert ("POST", "/api/ops/reset/job-history", {"confirm": True}) in recorded_calls
            assert ("POST", "/api/ops/reset/user-data", {"confirm": True}) in recorded_calls
        finally:
            browser.close()


def test_ops_delete_all_backups_ui_confirm_and_empty_state(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    client = _make_client(tmp_path)
    backups_state = [
        {"filename": "jobs_20261210_010000.db", "size_bytes": 2048, "modified_at": "2026-12-10T01:00:00Z"},
        {"filename": "jobs_20261210_020000.db", "size_bytes": 4096, "modified_at": "2026-12-10T02:00:00Z"},
    ]
    recorded_calls: list[tuple[str, str]] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            def handle_route(route: Any) -> None:
                req = route.request
                parsed = urlsplit(req.url)
                recorded_calls.append((req.method.upper(), parsed.path))
                if parsed.path == "/api/ops/backups" and req.method.upper() == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"backups": backups_state}),
                    )
                    return
                if parsed.path == "/api/ops/backups" and req.method.upper() == "DELETE":
                    count = len(backups_state)
                    deleted = [b["filename"] for b in backups_state]
                    backups_state.clear()
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "deleted": deleted, "deleted_count": count}),
                    )
                    return
                path_qs = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
                resp = client.request(
                    req.method,
                    path_qs,
                    content=req.post_data_buffer,
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                body = resp.content
                if parsed.path == "/static/common.js":
                    mock_snippet = (
                        "\n;(function(){"
                        "const calls=[];"
                        "window.uiConfirm = async (msg, opts) => {"
                        "  calls.push({msg, opts});"
                        "  document.documentElement.dataset.confirmCalls = JSON.stringify(calls);"
                        "  return document.documentElement.dataset.confirmReturn === 'true';"
                        "};"
                        "})();\n"
                    ).encode("utf-8")
                    body = body + mock_snippet
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=body)

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.evaluate("() => { document.documentElement.dataset.confirmReturn = 'false'; }")
            page.click('.tab-btn[data-tab="operations"]')
            page.wait_for_selector("#tab-operations.active")
            page.wait_for_selector("#ops-backups-tbody tr td.mono")

            del_all_btn = page.locator("#ops-backups-delete-all-btn")
            assert del_all_btn.inner_text().strip() == "Delete All"
            assert del_all_btn.is_disabled() is False

            # Cancelling uiConfirm keeps all backups and does not call DELETE
            del_all_btn.click()
            page.wait_for_timeout(100)
            calls = json.loads(page.evaluate("() => document.documentElement.dataset.confirmCalls || '[]'"))
            assert len(calls) == 1
            assert ("DELETE", "/api/ops/backups") not in recorded_calls
            assert del_all_btn.is_disabled() is False

            # Accepting uiConfirm deletes all backups and disables button
            page.evaluate("() => { document.documentElement.dataset.confirmReturn = 'true'; }")
            del_all_btn.click()
            page.wait_for_function(
                "() => (document.getElementById('ops-backups-tbody')?.innerText || '').includes('No database backups found')"
            )
            page.wait_for_function(
                "() => { const b = document.getElementById('ops-backups-delete-all-btn'); return b && b.disabled === true && !b.classList.contains('is-loading'); }"
            )
            assert ("DELETE", "/api/ops/backups") in recorded_calls
            assert "No database backups found" in page.locator("#ops-backups-tbody").inner_text()
            assert "Deleted 2 backup(s)." in page.locator("#backup-status-msg").inner_text()
        finally:
            browser.close()
