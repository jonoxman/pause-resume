from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from resume_agent.core import db
from resume_agent.ops import dashboard


class _DomParser(HTMLParser):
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
            "ancestors": ancestors,
            "text_parts": [],
        }
        self.nodes.append(node)
        if node["id"]:
            self.by_id_map[node["id"]] = node
        if tag not in {"input", "br", "hr", "img", "link", "meta"}:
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


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path=db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app), db_path


def test_jobs_and_sources_static_assets_served_and_no_cdns(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    html = client.get("/").text
    app_js = client.get("/static/app.js").text
    jobs_js = client.get("/static/jobs_enhancements.js").text
    sources_js = client.get("/static/sources_enhancements.js").text
    css = client.get("/static/jobs_sources.css").text

    for name, status_expected in [
        ("/static/jobs_enhancements.js", 200),
        ("/static/sources_enhancements.js", 200),
        ("/static/jobs_sources.css", 200),
    ]:
        assert client.get(name).status_code == status_expected

    for blob in (html, jobs_js, sources_js, css):
        low = blob.lower()
        assert "cdn." not in low
        assert "unpkg.com" not in low
        assert "jsdelivr" not in low
        assert "fonts.googleapis.com" not in low

    for asset in (jobs_js, sources_js, css):
        assert "http://" not in asset
        assert "https://" not in asset
        assert "about:blank" not in asset

    assert '<link rel="stylesheet" href="/static/jobs_sources.css">' in html
    assert '<script src="/static/jobs_enhancements.js"></script>' in html
    assert '<script src="/static/sources_enhancements.js"></script>' in html

    # Required API wiring in modular scripts
    assert "/fit/deterministic" in jobs_js
    assert "/fit/llm" in jobs_js
    assert "/notes" in jobs_js
    assert "/api/jobs/bulk-action" in jobs_js
    assert "/api/jobs/export.csv" in jobs_js

    assert "/api/sources/manual-jobs" in sources_js
    assert "/api/sources/manual-jobs/import" in sources_js
    assert "/api/sources/boards/bulk" in sources_js


def test_jobs_and_sources_dom_structure_and_deprecated_qa_removed(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    app_js = client.get("/static/app.js").text

    parser = _DomParser()
    parser.feed(html)

    # Deprecated per-job application Q&A section removed; top-level Answer Pool tab intact
    assert parser.by_id("detail-answers-section") is None
    assert parser.by_id("open-answer-pool-btn") is None
    assert "detail-answers-section" not in app_js
    assert "open-answer-pool-btn" not in app_js
    assert parser.by_id("tab-vault") is not None

    # Split Fit Assessment subsections inside #detail-fit-reason-wrap
    for dom_id in (
        "detail-det-fit-section",
        "detail-det-fit-score",
        "detail-det-fit-reason",
        "recalc-det-fit-btn",
        "detail-llm-fit-section",
        "detail-llm-fit-score",
        "detail-fit-reason",
        "recalc-llm-fit-btn",
    ):
        node = parser.by_id(dom_id)
        assert node is not None, f"Missing #{dom_id}"
        assert "detail-fit-reason-wrap" in node["ancestors"]

    # Notes & Follow-Up inside job detail pane
    for dom_id in ("detail-notes-section", "job-user-notes", "job-follow-up-date", "save-job-notes-btn"):
        node = parser.by_id(dom_id)
        assert node is not None, f"Missing #{dom_id}"
        assert "job-detail-pane" in node["ancestors"]
    assert parser.by_id("job-follow-up-date")["attrs"].get("type") == "date"

    # Bulk selection + actions + Export Spreadsheet inside #tab-jobs
    assert parser.by_id("jobs-select-all") is not None
    assert parser.by_id("jobs-bulk-bar") is not None
    assert parser.by_id("bulk-selected-count") is not None
    assert parser.by_id("export-jobs-csv-btn") is not None
    for action in ("skip", "defer", "tailor", "delete"):
        assert f'data-bulk-action="{action}"' in html

    # Sources enhancements inside #sources-panel-boards (#tab-boards)
    for dom_id in (
        "sources-manual-jobs-card",
        "manual-jobs-textarea",
        "manual-jobs-save-btn",
        "manual-jobs-clear-btn",
        "manual-jobs-import-btn",
        "sources-bulk-boards-card",
        "bulk-boards-textarea",
        "bulk-boards-import-btn",
    ):
        node = parser.by_id(dom_id)
        assert node is not None, f"Missing #{dom_id}"
        assert "sources-panel-boards" in node["ancestors"]


def test_jobs_and_sources_ui_playwright_interactions(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")

    client, db_path = _make_client(tmp_path)
    job1_id, _ = db.upsert_job(
        company="Acme",
        role="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        location="Remote",
        raw_text="Build distributed Python services.",
        status="REJECTED_LLM",
        db_path=db_path,
    )
    db.update_job_status(
        job1_id,
        "REJECTED_LLM",
        fit_score=4,
        fit_reason="Initial LLM score",
        db_path=db_path,
    )
    job2_id, _ = db.upsert_job(
        company="Beta",
        role="Platform Engineer",
        canonical_url="https://jobs.lever.co/beta/2",
        ats_type="lever",
        location="San Francisco, CA",
        raw_text="Kubernetes and Go infrastructure.",
        status="TAILORED",
        db_path=db_path,
    )
    db.update_job_status(
        job2_id,
        "TAILORED",
        fit_score=8,
        fit_reason="Strong match",
        db_path=db_path,
    )

    api_calls: list[tuple[str, str, Any]] = []
    manual_jobs_content = "https://boards.greenhouse.io/acme/jobs/1"

    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")

        page = browser.new_page(viewport={"width": 1280, "height": 900})

        def handle_route(route) -> None:
            nonlocal manual_jobs_content
            req = route.request
            from urllib.parse import urlparse

            parsed = urlparse(req.url)
            path = parsed.path
            method = req.method

            if path == f"/api/jobs/{job1_id}" and method == "GET":
                resp = client.get(path)
                data = resp.json()
                data.setdefault("resume_match_score", 0.72)
                data.setdefault("deterministic_fit_reason", "Matched Python, Backend")
                data.setdefault("user_notes", "Check referral")
                data.setdefault("follow_up_date", "2026-12-20")
                route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(data))
                return

            if path == f"/api/jobs/{job1_id}/fit/deterministic" and method == "POST":
                api_calls.append((method, path, None))
                resp = client.get(f"/api/jobs/{job1_id}")
                job_data = resp.json()
                job_data["resume_match_score"] = 0.85
                job_data["deterministic_fit_reason"] = "BM25 0.85 + 5 skills"
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({
                        "ok": True,
                        "job": job_data,
                        "resume_match_score": 0.85,
                        "deterministic_fit_reason": "BM25 0.85 + 5 skills",
                    }),
                )
                return

            if path == f"/api/jobs/{job1_id}/fit/llm" and method == "POST":
                api_calls.append((method, path, None))
                resp = client.get(f"/api/jobs/{job1_id}")
                job_data = resp.json()
                job_data["fit_score"] = 8
                job_data["fit_reason"] = "Upgraded after recalculation"
                job_data["status"] = "PREFILTER_PASSED"
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({
                        "ok": True,
                        "job": job_data,
                        "fit_score": 8,
                        "fit_reason": "Upgraded after recalculation",
                        "status_upgraded": True,
                    }),
                )
                return

            if path == f"/api/jobs/{job1_id}/notes" and method == "PATCH":
                payload = json.loads(req.post_data or "{}")
                api_calls.append((method, path, payload))
                resp = client.get(f"/api/jobs/{job1_id}")
                job_data = resp.json()
                job_data["user_notes"] = payload.get("user_notes", "")
                job_data["follow_up_date"] = payload.get("follow_up_date", "")
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "job": job_data}),
                )
                return

            if path == "/api/jobs/bulk-action" and method == "POST":
                payload = json.loads(req.post_data or "{}")
                api_calls.append((method, path, payload))
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "affected": len(payload.get("job_ids", [])), "message": "Bulk updated"}),
                )
                return

            if path == "/api/sources/manual-jobs" and method == "GET":
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"content": manual_jobs_content, "line_count": 1}),
                )
                return

            if path == "/api/sources/manual-jobs" and method == "PUT":
                payload = json.loads(req.post_data or "{}")
                manual_jobs_content = payload.get("content", "")
                api_calls.append((method, path, payload))
                lines = [ln for ln in manual_jobs_content.splitlines() if ln.strip()]
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "line_count": len(lines)}),
                )
                return

            if path == "/api/sources/manual-jobs/import" and method == "POST":
                api_calls.append((method, path, None))
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "imported": 2, "skipped": 0, "errors": []}),
                )
                return

            if path == "/api/sources/boards/bulk" and method == "POST":
                payload = json.loads(req.post_data or "{}")
                api_calls.append((method, path, payload))
                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True, "added": 2, "skipped": 1, "errors": []}),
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
            route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

        page.route("http://127.0.0.1:8765/**", handle_route)
        page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

        # Switch to Jobs tab and select job 1
        page.click('.tab-btn[data-tab="jobs"]')
        page.wait_for_selector("#tab-jobs.active")
        page.locator("#jobs-tbody tr").nth(1).click()
        page.wait_for_selector("#detail-content:not(.hidden)")

        assert page.locator("#detail-det-fit-score").inner_text() == "7/10"
        assert page.locator("#detail-det-fit-reason").inner_text() == "Matched Python, Backend"
        assert page.locator("#detail-llm-fit-score").inner_text() == "4/10"
        assert page.locator("#job-user-notes").input_value() == "Check referral"
        assert page.locator("#job-follow-up-date").input_value() == "2026-12-20"

        # Recalculate Deterministic Fit
        page.click("#recalc-det-fit-btn")
        page.wait_for_timeout(100)
        assert page.locator("#detail-det-fit-score").inner_text() == "9/10"
        assert page.locator("#detail-det-fit-reason").inner_text() == "BM25 0.85 + 5 skills"

        # Recalculate AI Fit
        page.click("#recalc-llm-fit-btn")
        page.wait_for_timeout(100)
        assert page.locator("#detail-llm-fit-score").inner_text() == "8/10"
        assert "Status upgraded" in page.locator("#action-notice-message").inner_text()

        # Save Notes & Follow-Up
        page.fill("#job-user-notes", "Reached out to Alice")
        page.fill("#job-follow-up-date", "2026-12-24")
        page.click("#save-job-notes-btn")
        page.wait_for_timeout(100)
        assert any(c[1] == f"/api/jobs/{job1_id}/notes" and c[2]["user_notes"] == "Reached out to Alice" for c in api_calls)

        # Bulk selection & actions
        assert page.locator("#jobs-bulk-bar").evaluate("el => el.classList.contains('hidden')") is True
        page.click("#jobs-select-all")
        assert page.locator("#jobs-bulk-bar").evaluate("el => el.classList.contains('hidden')") is False
        assert page.locator("#bulk-selected-count").inner_text() == "2 selected"
        page.click('[data-bulk-action="defer"]')
        page.wait_for_timeout(100)
        assert any(
            c[1] == "/api/jobs/bulk-action"
            and c[2]["action"] == "defer"
            and set(c[2]["job_ids"]) == {job1_id, job2_id}
            for c in api_calls
        )
        assert page.locator("#jobs-bulk-bar").evaluate("el => el.classList.contains('hidden')") is True

        # Switch to Sources tab
        page.click('.tab-btn[data-tab="boards"]')
        page.wait_for_selector("#tab-boards.active")
        page.wait_for_timeout(100)
        assert "acme/jobs/1" in page.locator("#manual-jobs-textarea").input_value()

        page.fill("#manual-jobs-textarea", "https://boards.greenhouse.io/acme/jobs/1\nhttps://jobs.lever.co/beta/2")
        page.click("#manual-jobs-save-btn")
        page.wait_for_timeout(100)
        assert "2 links" in page.locator("#manual-jobs-count").inner_text()

        page.click("#manual-jobs-import-btn")
        page.wait_for_timeout(100)
        assert "Imported: 2" in page.locator("#manual-jobs-status").inner_text()

        page.fill("#bulk-boards-textarea", "https://boards.greenhouse.io/stripe")
        page.click("#bulk-boards-import-btn")
        page.wait_for_timeout(100)
        assert "Added: 2, Skipped: 1" in page.locator("#bulk-boards-status").inner_text()

        browser.close()
