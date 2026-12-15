from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi.testclient import TestClient
import pytest

from resume_agent.core import db
from resume_agent.ops import dashboard


EXPECTED_STATUS_LABELS: dict[str, str] = {
    "DISCOVERED": "New",
    "PREFILTER_PASSED": "Passed Rules",
    "AI_FILTER_PASSED": "AI Approved",
    "TAILORED": "Resume Ready",
    "READY_FOR_REVIEW": "Ready to Review",
    "SUBMITTED": "Applied",
    "SCREENING": "Screening",
    "INTERVIEWING": "Interviewing",
    "OFFER": "Offer",
    "REJECTED_RULES": "Filtered Out",
    "REJECTED_LLM": "Low AI Fit",
    "REJECTED": "Rejected",
    "GHOSTED": "No Response",
    "CLOSED_OR_SKIPPED": "Skipped",
    "FAILED": "Failed",
}


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path=db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app), db_path


def test_common_js_exports_all_15_status_labels(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    common_js = client.get("/static/common.js").text
    for code, label in EXPECTED_STATUS_LABELS.items():
        assert f'{code}: "{label}"' in common_js
    assert "function formatStatusLabel(status)" in common_js
    assert "STATUS_LABELS," in common_js
    assert "formatStatusLabel," in common_js


def test_ux_jobs_tab_browser_flow(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")

    client, db_path = _make_client(tmp_path)

    job1_id, _ = db.upsert_job(
        company="Acme",
        role="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        location="Remote",
        raw_text="Build distributed Python services.",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    db.update_job_status(
        job1_id,
        "PREFILTER_PASSED",
        fit_score=7,
        fit_reason="Strong Python match",
        db_path=db_path,
    )
    with db.get_connection(db_path) as conn:
        conn.execute(
            "UPDATE jobs SET resume_match_score = ?, deterministic_fit_reason = ? WHERE id = ?",
            (0.72, "Matched Python, Backend", job1_id),
        )
        conn.commit()

    job2_id, _ = db.upsert_job(
        company="Beta",
        role="Platform Engineer",
        canonical_url="https://jobs.lever.co/beta/2",
        ats_type="lever",
        location="Toronto, ON",
        raw_text="Kubernetes and Go platform.",
        status="AI_FILTER_PASSED",
        db_path=db_path,
    )
    job3_id, _ = db.upsert_job(
        company="Gamma",
        role="Data Engineer",
        canonical_url="https://jobs.ashbyhq.com/gamma/3",
        ats_type="ashby",
        location="Remote",
        raw_text="ETL pipelines.",
        status="CLOSED_OR_SKIPPED",
        db_path=db_path,
    )

    api_calls: list[tuple[str, str, Any]] = []
    job1_state: dict[str, Any] = {
        "status": "PREFILTER_PASSED",
        "interview_stage": "",
        "user_notes": "",
        "follow_up_date": "",
    }

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})

            def handle_route(route: Any) -> None:
                req = route.request
                parsed = urlparse(req.url)
                path = parsed.path
                method = req.method

                if path == "/api/jobs/intake" and method == "POST":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    new_id, _ = db.upsert_job(
                        company="ManualCo",
                        role="Staff Engineer",
                        canonical_url="https://boards.greenhouse.io/manualco/jobs/99",
                        ats_type="greenhouse",
                        location="Remote",
                        raw_text="Manual link intake job.",
                        status="PREFILTER_PASSED",
                        db_path=db_path,
                    )
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(
                            {
                                "ok": True,
                                "ingested": 1,
                                "passed": 1,
                                "rejected": 0,
                                "duplicates": 0,
                                "staged": 0,
                                "job_ids": [new_id],
                            }
                        ),
                    )
                    return

                if path == f"/api/jobs/{job1_id}/lifecycle" and method == "POST":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    if payload.get("status"):
                        job1_state["status"] = payload["status"]
                        db.update_job_status(job1_id, payload["status"], db_path=db_path)
                    if "interview_stage" in payload:
                        job1_state["interview_stage"] = payload["interview_stage"]
                    if "outcome_notes" in payload:
                        job1_state["user_notes"] = payload["outcome_notes"]
                    if "follow_up_at" in payload:
                        job1_state["follow_up_date"] = payload["follow_up_at"]
                    job_data = db.get_job(job1_id, db_path=db_path) or {}
                    job_data.update(
                        {
                            "status": job1_state["status"],
                            "interview_stage": job1_state["interview_stage"],
                            "user_notes": job1_state["user_notes"],
                            "outcome_notes": job1_state["user_notes"],
                            "follow_up_date": job1_state["follow_up_date"],
                            "follow_up_at": job1_state["follow_up_date"],
                        }
                    )
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(job_data),
                    )
                    return

                if path == f"/api/jobs/{job1_id}/notes" and method == "PATCH":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    job1_state["user_notes"] = payload.get("user_notes", "")
                    job1_state["follow_up_date"] = payload.get("follow_up_date", "")
                    job_data = db.get_job(job1_id, db_path=db_path) or {}
                    job_data.update(
                        {
                            "status": job1_state["status"],
                            "interview_stage": job1_state["interview_stage"],
                            "user_notes": job1_state["user_notes"],
                            "outcome_notes": job1_state["user_notes"],
                            "follow_up_date": job1_state["follow_up_date"],
                            "follow_up_at": job1_state["follow_up_date"],
                        }
                    )
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "job": job_data}),
                    )
                    return

                if path == "/api/home" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return

                path_qs = f"{path}?{parsed.query}" if parsed.query else path
                resp = client.request(
                    method,
                    path_qs,
                    content=req.post_data_buffer or b"",
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                if path == f"/api/jobs/{job1_id}" and method == "GET" and resp.status_code == 200:
                    data = resp.json()
                    data.update(
                        {
                            "status": job1_state["status"],
                            "interview_stage": job1_state["interview_stage"],
                            "user_notes": job1_state["user_notes"],
                            "outcome_notes": job1_state["user_notes"],
                            "follow_up_date": job1_state["follow_up_date"],
                            "follow_up_at": job1_state["follow_up_date"],
                        }
                    )
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps(data),
                    )
                    return
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Switch to Jobs tab
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_selector("#jobs-tbody tr")

            # 1. Verify #filter-status options use friendly labels in exact progression order
            filter_options = page.evaluate(
                """() => Array.from(document.querySelectorAll('#filter-status option'))
                    .map(o => [o.value, o.textContent])"""
            )
            assert filter_options == [
                ["", "All Statuses"],
                ["DISCOVERED", "New"],
                ["PREFILTER_PASSED", "Passed Rules"],
                ["AI_FILTER_PASSED", "AI Approved"],
                ["TAILORED", "Resume Ready"],
                ["READY_FOR_REVIEW", "Ready to Review"],
                ["SUBMITTED", "Applied"],
                ["SCREENING", "Screening"],
                ["INTERVIEWING", "Interviewing"],
                ["OFFER", "Offer"],
                ["REJECTED_RULES", "Filtered Out"],
                ["REJECTED_LLM", "Low AI Fit"],
                ["REJECTED", "Rejected"],
                ["GHOSTED", "No Response"],
                ["CLOSED_OR_SKIPPED", "Skipped"],
                ["FAILED", "Failed"],
            ]
            assert dict(opt for opt in filter_options if opt[0]) == EXPECTED_STATUS_LABELS

            lifecycle_values = page.evaluate(
                """() => Array.from(document.querySelectorAll('#lifecycle-status option'))
                    .filter(o => !o.dataset.currentStatus)
                    .map(o => o.value)"""
            )
            assert lifecycle_values == [
                "TAILORED",
                "READY_FOR_REVIEW",
                "SUBMITTED",
                "SCREENING",
                "INTERVIEWING",
                "OFFER",
                "REJECTED",
                "GHOSTED",
                "CLOSED_OR_SKIPPED",
                "FAILED",
            ]

            # 2. Verify no ALL-CAPS status strings in Jobs table badges or #filter-status options
            tbody_badges = page.locator("#jobs-tbody .badge").all_inner_texts()
            assert "Passed Rules" in tbody_badges
            assert "AI Approved" in tbody_badges
            assert "Skipped" in tbody_badges
            for raw_code in ("PREFILTER_PASSED", "AI_FILTER_PASSED", "CLOSED_OR_SKIPPED"):
                assert raw_code not in tbody_badges

            filter_option_texts = [label for _, label in filter_options]
            for raw_code in ("PREFILTER_PASSED", "AI_FILTER_PASSED", "CLOSED_OR_SKIPPED"):
                assert raw_code not in filter_option_texts

            # Open job 1 detail pane
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job1_id}"])').click()
            page.wait_for_selector("#detail-content:not(.hidden)")

            # Detail header status badge uses friendly label
            assert page.locator("#detail-status-badge").inner_text() == "Passed Rules"
            assert page.locator("#detail-status-badge").get_attribute("title") == "PREFILTER_PASSED"

            # Resume Match displays as whole-number X/10
            assert page.locator("#detail-det-fit-score").inner_text() == "7/10"

            # 3. Single unified status control replaces Review Actions + separate lifecycle section
            assert page.locator("#lifecycle-section").count() == 0
            assert page.locator("[data-status-action]").count() == 0
            assert page.locator("#status-note-input").count() == 0
            assert page.locator("#detail-status-actions-section h3").text_content() == "Status & Actions"
            assert page.locator("#lifecycle-status").count() == 1

            # Updating unified status dropdown updates status cleanly
            page.select_option("#lifecycle-status", "SUBMITTED")
            page.wait_for_timeout(120)
            assert any(
                c[0] == "POST" and c[1] == f"/api/jobs/{job1_id}/lifecycle" and c[2].get("status") == "SUBMITTED"
                for c in api_calls
            )
            assert page.locator("#detail-status-badge").inner_text() == "Applied"
            assert f"Job #{job1_id} marked Applied." in page.locator("#action-notice-message").inner_text()

            # 4. Single merged Notes & Follow-Up card at bottom of #detail-content
            assert page.locator("#save-lifecycle-btn").count() == 0
            assert page.locator("#lifecycle-follow-up").count() == 0
            assert page.locator("#lifecycle-notes").count() == 0

            last_section_id = page.evaluate(
                """() => {
                    const sections = Array.from(document.querySelectorAll('#detail-content > .detail-section'));
                    return sections.length ? sections[sections.length - 1].id : null;
                }"""
            )
            assert last_section_id == "detail-notes-section"
            assert page.locator("#detail-notes-section input[type='date']").count() == 1
            assert page.locator("#detail-notes-section textarea").count() == 1
            assert page.locator("#detail-notes-section button").count() == 1

            page.fill("#job-follow-up-date", "2026-12-28")
            page.fill("#job-user-notes", "Follow up with hiring manager")
            page.click("#save-job-notes-btn")
            page.wait_for_timeout(120)

            assert any(
                c == (
                    "PATCH",
                    f"/api/jobs/{job1_id}/notes",
                    {"user_notes": "Follow up with hiring manager", "follow_up_date": "2026-12-28"},
                )
                for c in api_calls
            )
            assert any(
                c[0] == "POST"
                and c[1] == f"/api/jobs/{job1_id}/lifecycle"
                and c[2].get("outcome_notes") == "Follow up with hiring manager"
                and c[2].get("follow_up_at") == "2026-12-28"
                for c in api_calls
            )

            # Re-open another job then return to job 1 to confirm persistence
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job2_id}"])').click()
            page.wait_for_timeout(80)
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job1_id}"])').click()
            page.wait_for_timeout(100)
            assert page.locator("#job-follow-up-date").input_value() == "2026-12-28"
            assert page.locator("#job-user-notes").input_value() == "Follow up with hiring manager"

            # 5. + Add Job manual link intake continues working cleanly
            assert page.locator("#jobs-intake-panel").evaluate("el => el.classList.contains('hidden')") is True
            page.click("#jobs-intake-toggle-btn")
            assert page.locator("#jobs-intake-panel").evaluate("el => el.classList.contains('hidden')") is False

            manual_url = "https://boards.greenhouse.io/manualco/jobs/99"
            page.fill("#jobs-intake-input", manual_url)
            page.click("#jobs-intake-submit-btn")
            page.wait_for_timeout(120)

            assert any(
                c[0] == "POST" and c[1] == "/api/jobs/intake" and c[2].get("input_text") == manual_url
                for c in api_calls
            )
            assert "Ingested: 1, Passed: 1" in page.locator("#jobs-intake-status").inner_text()
            assert page.locator("#jobs-intake-input").input_value() == ""
        finally:
            browser.close()


def test_ux_jobs_default_all_statuses_and_failed_jobs_notification_flow(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")

    client, db_path = _make_client(tmp_path)
    j1, _ = db.upsert_job(
        company="Alpha",
        role="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/alpha/jobs/1",
        ats_type="greenhouse",
        location="Remote",
        raw_text="Python systems.",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    j2, _ = db.upsert_job(
        company="Beta",
        role="Platform Engineer",
        canonical_url="https://jobs.lever.co/beta/2",
        ats_type="lever",
        location="Remote",
        raw_text="Go infrastructure.",
        status="TAILORED",
        db_path=db_path,
    )

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route: Any) -> None:
                req = route.request
                parsed = urlparse(req.url)
                if parsed.path == "/api/home" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return
                if parsed.path in ("/api/ops/quota", "/api/ops/quota/refresh"):
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "groups": []}),
                    )
                    return
                if parsed.path == "/api/ops/tasks/current":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False}),
                    )
                    return
                path_qs = f"{parsed.query}"
                target = f"{parsed.path}?{path_qs}" if path_qs else parsed.path
                resp = client.request(
                    req.method,
                    target,
                    content=req.post_data_buffer or b"",
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Requirement 1: Defaults to All Statuses ("") initially and before user selects a filter
            assert page.evaluate("() => document.getElementById('filter-status')?.value") == ""
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_selector("#jobs-tbody tr")
            assert page.evaluate("() => document.getElementById('filter-status')?.value") == ""
            assert page.locator("#jobs-tbody .job-row-checkbox").count() == 2

            # Manually mark job 1 as FAILED in Jobs tab -> singleton notification appears
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{j1}"])').click()
            page.wait_for_selector("#detail-content:not(.hidden)")
            page.select_option("#lifecycle-status", "FAILED")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-red')"
            )
            assert page.locator("#tile-notifications-title").inner_text().strip() == "1 Failed Job"
            assert page.locator("#tile-notifications-badge").is_hidden()
            assert page.locator("#tile-notifications-dismiss").is_visible()

            # Switch away to Home tab, then click the failed_jobs notification item -> navigates to Jobs filtered by FAILED
            page.locator("#brand-home-btn").click()
            page.wait_for_selector("#tab-home.active")
            page.locator("#tile-notifications").click()
            page.wait_for_selector("#notif-popover:not(.hidden)")
            page.locator("#notif-popover .notif-popover-item-clickable").first.click()

            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_function(
                "() => document.getElementById('filter-status')?.value === 'FAILED' && document.querySelectorAll('#jobs-tbody .job-row-checkbox').length === 1"
            )
            assert page.locator(f'#jobs-tbody .job-row-checkbox[data-job-id="{j1}"]').count() == 1

            # Dismiss notification -> topbar tile clears
            page.locator("#tile-notifications-dismiss").click()
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-clear')"
            )

            # Clear status filter back to All Statuses, then manually mark job 2 FAILED -> notification reappears (singleton)
            page.click("#clear-filters-btn")
            page.wait_for_function(
                "() => document.getElementById('filter-status')?.value === '' && document.querySelectorAll('#jobs-tbody .job-row-checkbox').length === 2"
            )
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{j2}"])').click()
            page.select_option("#lifecycle-status", "FAILED")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-red') && document.getElementById('tile-notifications-title')?.textContent.trim() === '2 Failed Jobs'"
            )
            assert page.locator("#tile-notifications-badge").is_hidden()

            # Resolve both FAILED jobs -> notification auto-clears
            page.select_option("#lifecycle-status", "SUBMITTED")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications-title')?.textContent.trim() === '1 Failed Job'"
            )
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{j1}"])').click()
            page.select_option("#lifecycle-status", "SUBMITTED")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-clear')"
            )
            assert not errors
        finally:
            browser.close()
