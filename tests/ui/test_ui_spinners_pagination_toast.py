from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
import pytest

from resume_agent.core import db
from resume_agent.ops import dashboard


STATIC_DIR = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static"

MODIFIED_STATIC_FILES = (
    "action_spinner.js",
    "app.js",
    "filters_tab.js",
    "index.html",
    "jobs_enhancements.js",
    "profile_tab.js",
    "settings_tab.js",
    "sources_enhancements.js",
    "sources_tab.js",
    "styles.css",
)


class _SelectParser(HTMLParser):
    def __init__(self, target_id: str) -> None:
        super().__init__()
        self.target_id = target_id
        self.in_select = False
        self.options: list[tuple[str, str, bool]] = []
        self._cur_opt_val: str | None = None
        self._cur_opt_selected = False
        self._cur_opt_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "select" and attr_map.get("id") == self.target_id:
            self.in_select = True
        elif self.in_select and tag == "option":
            self._cur_opt_val = attr_map.get("value", "")
            self._cur_opt_selected = "selected" in attr_map
            self._cur_opt_text = []

    def handle_endtag(self, tag: str) -> None:
        if self.in_select and tag == "option" and self._cur_opt_val is not None:
            self.options.append(
                (self._cur_opt_val, "".join(self._cur_opt_text).strip(), self._cur_opt_selected)
            )
            self._cur_opt_val = None
        elif self.in_select and tag == "select":
            self.in_select = False

    def handle_data(self, data: str) -> None:
        if self.in_select and self._cur_opt_val is not None:
            self._cur_opt_text.append(data)


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "dashboard_ui_polish.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    return TestClient(app), db_path


def _install_client_bridge(page: Any, client: TestClient, overrides: dict[str, Any] | None = None) -> None:
    """Route all local dashboard requests through FastAPI TestClient, with optional per-route overrides."""
    overrides = overrides or {}

    def handle_route(route: Any) -> None:
        req = route.request
        parsed = urlparse(req.url)
        path = parsed.path
        method = req.method
        key = f"{method} {path}"

        if key in overrides:
            overrides[key](route, req, parsed)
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


def test_zero_external_cdn_links_in_modified_static_files() -> None:
    cdn_re = re.compile(
        r"""(?:https?:)?//(?:cdn\.|cdnjs\.|unpkg\.com|jsdelivr\.net|fonts\.googleapis\.com|fonts\.gstatic\.com|ajax\.googleapis\.com|stackpath\.|maxcdn\.)""",
        re.IGNORECASE,
    )
    ext_tag_re = re.compile(
        r"""<(?:script|link)\b[^>]+(?:src|href)\s*=\s*["']https?://""",
        re.IGNORECASE,
    )
    css_import_re = re.compile(r"""@import\s+(?:url\()?["']?https?://""", re.IGNORECASE)

    for rel in MODIFIED_STATIC_FILES:
        path = STATIC_DIR / rel
        assert path.exists(), f"Missing static file: {rel}"
        text = path.read_text(encoding="utf-8")
        assert not cdn_re.search(text), f"External CDN URL found in {rel}"
        assert not ext_tag_re.search(text), f"External <script>/<link> tag found in {rel}"
        assert not css_import_re.search(text), f"External @import URL found in {rel}"


def test_static_markup_and_css_for_spinners_and_pagination(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    resp_js = client.get("/static/action_spinner.js")
    assert resp_js.status_code == 200
    assert "setButtonLoading" in resp_js.text
    assert "withButtonSpinner" in resp_js.text

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert '<script src="/static/action_spinner.js"></script>' in html
    assert 'id="jobs-pagination"' in html

    # action_spinner.js must load before tab modules
    spinner_idx = html.index('/static/action_spinner.js')
    for tab_script in (
        "/static/profile_tab.js",
        "/static/filters_tab.js",
        "/static/sources_tab.js",
        "/static/settings_tab.js",
        "/static/jobs_enhancements.js",
        "/static/sources_enhancements.js",
    ):
        assert spinner_idx < html.index(tab_script), f"action_spinner.js must precede {tab_script}"

    parser = _SelectParser("jobs-page-size")
    parser.feed(html)
    assert [opt[0] for opt in parser.options] == ["25", "50", "100", "200"]
    assert [opt[0] for opt in parser.options if opt[2]] == ["50"]

    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    for token in (
        ".btn.is-loading",
        ".btn-spinner",
        "@keyframes btn-spin",
        ".jobs-page-size-label",
        ".jobs-pagination",
        ".jobs-page-btn",
        ".jobs-pagination-ellipsis",
    ):
        assert token in css, f"Missing CSS rule/token: {token}"


def test_stale_reset_to_discovered_removed_from_static_js() -> None:
    for rel in ("app.js", "profile_tab.js"):
        text = (STATIC_DIR / rel).read_text(encoding="utf-8")
        assert not re.search(r"Reset\b.*\bto DISCOVERED", text), (
            f"Stale 'Reset ... to DISCOVERED' copy still present in {rel}"
        )

    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "Profile saved. Run Filter in Jobs to refresh job scores and resumes." in app_js


def test_action_spinner_unit_behavior_in_browser(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")
    client, _ = _make_client(tmp_path)

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            _install_client_bridge(page, client)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.PauseResume && typeof window.PauseResume.setButtonLoading === 'function')"
            )

            page.evaluate(
                """() => {
                  const script = document.createElement("script");
                  script.textContent = `(async () => {
                    const pr = window.PauseResume;
                    if (!pr || typeof pr.setButtonLoading !== "function" || typeof pr.withButtonSpinner !== "function") {
                      document.documentElement.dataset.prUnitResult = JSON.stringify({
                        missing: true,
                        hasPr: Boolean(pr),
                        keys: pr ? Object.keys(pr) : [],
                      });
                      return;
                    }

                    // 1. setButtonLoading without loadingLabel preserves DOM and restores disabled state
                    const btn1 = document.createElement("button");
                    btn1.innerHTML = '<span class="lbl">Apply</span>';
                    document.body.appendChild(btn1);

                    pr.setButtonLoading(btn1, true);
                    const during1 = {
                      disabled: btn1.disabled,
                      hasLoading: btn1.classList.contains("is-loading"),
                      ariaBusy: btn1.getAttribute("aria-busy"),
                      spinnerCount: btn1.querySelectorAll(".btn-spinner").length,
                      hasOrigLabel: btn1.textContent.includes("Apply"),
                    };

                    pr.setButtonLoading(btn1, false);
                    const after1 = {
                      disabled: btn1.disabled,
                      hasLoading: btn1.classList.contains("is-loading"),
                      ariaBusy: btn1.getAttribute("aria-busy"),
                      spinnerCount: btn1.querySelectorAll(".btn-spinner").length,
                      innerHTML: btn1.innerHTML,
                    };

                    // 2. setButtonLoading with loadingLabel replaces innerHTML and restores exact HTML
                    const btn2 = document.createElement("button");
                    btn2.innerHTML = '<span>Save</span> <b>Changes</b>';
                    document.body.appendChild(btn2);

                    pr.setButtonLoading(btn2, true, "Saving...");
                    const during2 = {
                      disabled: btn2.disabled,
                      hasLoading: btn2.classList.contains("is-loading"),
                      spinnerCount: btn2.querySelectorAll(".btn-spinner").length,
                      text: btn2.textContent,
                    };

                    pr.setButtonLoading(btn2, false);
                    const after2 = {
                      disabled: btn2.disabled,
                      hasLoading: btn2.classList.contains("is-loading"),
                      spinnerCount: btn2.querySelectorAll(".btn-spinner").length,
                      innerHTML: btn2.innerHTML,
                    };

                    // 3. Previously disabled button stays disabled after loading ends
                    const btnDisabled = document.createElement("button");
                    btnDisabled.disabled = true;
                    btnDisabled.textContent = "Locked";
                    document.body.appendChild(btnDisabled);
                    pr.setButtonLoading(btnDisabled, true);
                    pr.setButtonLoading(btnDisabled, false);
                    const stayedDisabled = btnDisabled.disabled;

                    // 4. withButtonSpinner resolves and cleans up
                    const btn3 = document.createElement("button");
                    btn3.innerHTML = "Run Action";
                    document.body.appendChild(btn3);
                    let during3 = null;
                    const resolved = await pr.withButtonSpinner(btn3, async () => {
                      during3 = {
                        disabled: btn3.disabled,
                        hasLoading: btn3.classList.contains("is-loading"),
                        spinnerCount: btn3.querySelectorAll(".btn-spinner").length,
                        text: btn3.textContent,
                      };
                      return 42;
                    }, "Running...");
                    const after3 = {
                      disabled: btn3.disabled,
                      hasLoading: btn3.classList.contains("is-loading"),
                      spinnerCount: btn3.querySelectorAll(".btn-spinner").length,
                      innerHTML: btn3.innerHTML,
                    };

                    // 5. withButtonSpinner rejects and still cleans up
                    let caughtMsg = null;
                    try {
                      await pr.withButtonSpinner(btn3, async () => {
                        throw new Error("boom");
                      }, "Failing...");
                    } catch (err) {
                      caughtMsg = err.message;
                    }
                    const afterReject = {
                      disabled: btn3.disabled,
                      hasLoading: btn3.classList.contains("is-loading"),
                      spinnerCount: btn3.querySelectorAll(".btn-spinner").length,
                      innerHTML: btn3.innerHTML,
                    };

                    // 6. Null button safety
                    pr.setButtonLoading(null, true, "Noop");
                    const nullRes = await pr.withButtonSpinner(null, async () => "ok", "Noop");

                    document.documentElement.dataset.prUnitResult = JSON.stringify({
                      missing: false,
                      during1,
                      after1,
                      during2,
                      after2,
                      stayedDisabled,
                      resolved,
                      during3,
                      after3,
                      caughtMsg,
                      afterReject,
                      nullRes,
                    });
                  })();`;
                  document.head.appendChild(script);
                }"""
            )
            page.wait_for_function("() => Boolean(document.documentElement.dataset.prUnitResult)")
            result = json.loads(
                page.evaluate("() => document.documentElement.dataset.prUnitResult")
            )

            assert result["missing"] is False, f"PauseResume spinner helpers missing: {result}"
            assert result["during1"] == {
                "disabled": True,
                "hasLoading": True,
                "ariaBusy": "true",
                "spinnerCount": 1,
                "hasOrigLabel": True,
            }
            assert result["after1"] == {
                "disabled": False,
                "hasLoading": False,
                "ariaBusy": None,
                "spinnerCount": 0,
                "innerHTML": '<span class="lbl">Apply</span>',
            }
            assert result["during2"] == {
                "disabled": True,
                "hasLoading": True,
                "spinnerCount": 1,
                "text": "Saving...",
            }
            assert result["after2"] == {
                "disabled": False,
                "hasLoading": False,
                "spinnerCount": 0,
                "innerHTML": "<span>Save</span> <b>Changes</b>",
            }
            assert result["stayedDisabled"] is True
            assert result["resolved"] == 42
            assert result["during3"] == {
                "disabled": True,
                "hasLoading": True,
                "spinnerCount": 1,
                "text": "Running...",
            }
            assert result["after3"] == {
                "disabled": False,
                "hasLoading": False,
                "spinnerCount": 0,
                "innerHTML": "Run Action",
            }
            assert result["caughtMsg"] == "boom"
            assert result["afterReject"] == {
                "disabled": False,
                "hasLoading": False,
                "spinnerCount": 0,
                "innerHTML": "Run Action",
            }
            assert result["nullRes"] == "ok"
        finally:
            browser.close()


def test_action_spinners_across_all_tabs_and_profile_save_copy(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")
    client, db_path = _make_client(tmp_path)

    job_id, _ = db.upsert_job(
        company="Acme",
        role="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        location="Remote",
        raw_text="Python distributed systems.",
        status="DISCOVERED",
        db_path=db_path,
    )

    def make_override(status: int, body: dict[str, Any]):
        def _handler(route: Any, _req: Any, _parsed: Any) -> None:
            route.fulfill(
                status=status,
                headers={"content-type": "application/json"},
                body=json.dumps(body),
            )

        return _handler

    def assert_spinner_lifecycle(page: Any, btn_selector: str, expected_label: str | None = None) -> None:
        page.evaluate("document.documentElement.dataset.prFetchDelayMs = '250';")
        btn = page.locator(btn_selector)
        btn.click()
        page.wait_for_function(
            """(sel) => {
              const b = document.querySelector(sel);
              return Boolean(b && b.classList.contains("is-loading") && b.querySelector(".btn-spinner") && b.disabled);
            }""",
            arg=btn_selector,
        )
        if expected_label is not None:
            assert expected_label in btn.inner_text()
        page.evaluate("document.documentElement.dataset.prFetchDelayMs = '0';")
        page.wait_for_function(
            """(sel) => {
              const b = document.querySelector(sel);
              return Boolean(b && !b.classList.contains("is-loading") && !b.querySelector(".btn-spinner") && !b.disabled);
            }""",
            arg=btn_selector,
        )

    vault_answer_id = 77
    overrides = {
        f"POST /api/jobs/{job_id}/fit/deterministic": make_override(
            200,
            {"ok": True, "resume_match_score": 0.88, "deterministic_fit_reason": "Matched Python"},
        ),
        "GET /api/profile": lambda route, _req, _p: route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {
                    "profile": {
                        "personal": {"full_name": "Jane Doe", "email": "jane@example.com"},
                        "links": {},
                        "work_authorization": {},
                        "eeo_defaults": {},
                        "job_preferences": {},
                        "custom_answers": {},
                    },
                    "effective": {"personal": {"full_name": "Jane Doe", "email": "jane@example.com"}},
                    "errors": [],
                }
            ),
        ),
        "PUT /api/profile": make_override(
            200,
            {
                "ok": True,
                "profile": {
                    "personal": {"full_name": "Jane Doe", "email": "jane@example.com"},
                    "links": {},
                    "work_authorization": {},
                    "eeo_defaults": {},
                    "job_preferences": {},
                    "custom_answers": {},
                },
                "effective": {"personal": {"full_name": "Jane Doe", "email": "jane@example.com"}},
            },
        ),
        "GET /api/resume-bank": make_override(
            200,
            {
                "bank": {
                    "header": {"full_name": "Jane Doe", "email": "jane@example.com", "links": []},
                    "selection_limits": {
                        "max_experience_entries": 4,
                        "max_bullets_per_experience": 4,
                        "max_projects": 3,
                        "max_bullets_per_project": 3,
                        "max_skills_per_category": 10,
                        "max_publications": 3,
                        "min_page_fill_ratio": 0.75,
                    },
                    "education_summary": "",
                    "summary_variants": [],
                },
                "experiences": [],
                "educations": [],
                "skills": {"categories": [], "skills": [], "rules": {"max_tier3_total": 3, "prefer_substantiated": True}},
                "projects": [],
                "publications": [],
                "template": {"content": "\\documentclass{article}\n\\begin{document}x\\end{document}\n", "is_custom": False},
                "errors": [],
            },
        ),
        "PUT /api/resume-bank/all": make_override(
            200,
            {
                "ok": True,
                "bank": {
                    "header": {"full_name": "Jane Doe", "email": "jane@example.com", "links": []},
                    "selection_limits": {
                        "max_experience_entries": 4,
                        "max_bullets_per_experience": 4,
                        "max_projects": 3,
                        "max_bullets_per_project": 3,
                        "max_skills_per_category": 10,
                        "max_publications": 3,
                        "min_page_fill_ratio": 0.75,
                    },
                    "education_summary": "",
                    "summary_variants": [],
                },
                "experiences": [],
                "educations": [],
                "skills": {"categories": [], "skills": [], "rules": {"max_tier3_total": 3, "prefer_substantiated": True}},
                "projects": [],
                "publications": [],
                "template": {"content": "\\documentclass{article}\n\\begin{document}x\\end{document}\n", "is_custom": False},
                "errors": [],
            },
        ),
        "GET /api/answer-pool": lambda route, _req, _p: route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {
                    "items": [
                        {
                            "id": vault_answer_id,
                            "question_key": "work_auth",
                            "question_text": "Authorized to work?",
                            "answer_text": "Yes",
                            "source": "human",
                            "ats_type": "greenhouse",
                            "company": "Acme",
                            "usage_count": 1,
                        }
                    ]
                }
            ),
        ),
        f"PUT /api/answer-pool/{vault_answer_id}": make_override(
            200,
            {"ok": True},
        ),
        "GET /api/filters": lambda route, _req, _p: route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {
                    "active_profile": "default",
                    "profiles": {
                        "default": {
                            "target_role_summary": "Backend Engineer",
                            "title_include": ["Software Engineer"],
                            "title_exclude": [],
                            "keywords_any": ["python"],
                            "min_keyword_matches": 1,
                            "keywords_exclude": [],
                            "allowed_locations": ["Remote"],
                            "disallowed_locations": [],
                            "preferred_companies": [],
                            "blocked_companies": [],
                            "max_years_experience": 5,
                            "enforce_degree_match": False,
                            "min_resume_match_score": 0.5,
                            "min_llm_fit_score": 6,
                            "custom_llm_notes": "",
                        }
                    },
                }
            ),
        ),
        "PUT /api/filters": make_override(
            200,
            {"ok": True, "active_profile": "default", "profiles": {"default": {"title_include": ["Software Engineer"]}}},
        ),
        "GET /api/sources/manual-jobs": lambda route, _req, _p: route.fulfill(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps({"content": "https://boards.greenhouse.io/acme/jobs/1\n", "line_count": 1}),
        ),
        "POST /api/sources/boards/bulk": make_override(
            200,
            {"added": 1, "skipped": 0, "errors": []},
        ),
        "PUT /api/settings": make_override(
            200,
            {"ok": True},
        ),
    }

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.add_init_script(
                """() => {
                  document.documentElement.dataset.prFetchDelayMs = "0";
                  const origFetch = window.fetch.bind(window);
                  window.fetch = async (...args) => {
                    const delay = Number(document.documentElement.dataset.prFetchDelayMs) || 0;
                    if (delay > 0) {
                      await new Promise((r) => setTimeout(r, delay));
                    }
                    return await origFetch(...args);
                  };
                }"""
            )
            _install_client_bridge(page, client, overrides=overrides)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.PauseResume && typeof window.PauseResume.setButtonLoading === 'function')"
            )

            def click_nav_tab(tab_name: str) -> None:
                tab_btn = page.locator(f'.tab-btn[data-tab="{tab_name}"]')
                if not tab_btn.is_visible():
                    more_btn = page.locator(".topbar .overflow-more-btn")
                    if more_btn.is_visible():
                        more_btn.click()
                        page.wait_for_timeout(40)
                tab_btn.click()

            # 1. Jobs tab spinner
            click_nav_tab("jobs")
            page.wait_for_selector("#tab-jobs.active")
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job_id}"])').click()
            page.wait_for_selector("#detail-content:not(.hidden)")
            assert_spinner_lifecycle(page, "#recalc-det-fit-btn", "Recalculating...")

            # 2. Form Responses (Vault) Application Profile Save + Profile Resume Bank Save + no DISCOVERED copy
            click_nav_tab("vault")
            page.wait_for_selector("#tab-vault.active")
            page.wait_for_selector("#vault-panel-app-profile.active")
            page.wait_for_selector("#ap-save-btn")
            if page.locator("#action-notice-dismiss").is_visible():
                page.click("#action-notice-dismiss")
            assert_spinner_lifecycle(page, "#ap-save-btn", "Saving...")
            ap_notice_text = page.locator("#action-notice-message").inner_text()
            assert "Application profile saved." in ap_notice_text
            assert "DISCOVERED" not in ap_notice_text
            page.click("#action-notice-dismiss")

            click_nav_tab("resume-bank")
            page.wait_for_selector("#tab-resume-bank.active")
            page.click('.rb-subtab-btn[data-rb-subtab="header"]')
            page.wait_for_selector("#rb-save-all-btn")
            page.wait_for_function("() => document.querySelector('#rb-full-name')?.value === 'Jane Doe'")
            assert_spinner_lifecycle(page, "#rb-save-all-btn", "Saving...")
            rb_notice_text = page.locator("#action-notice-message").inner_text()
            assert "Profile saved." in rb_notice_text
            assert "DISCOVERED" not in rb_notice_text

            # 3. Form Responses (Vault) Answer Pool tab spinner
            click_nav_tab("vault")
            page.wait_for_selector("#tab-vault.active")
            page.wait_for_selector("#vault-panel-answer-pool.active")
            page.wait_for_selector("#vault-list .action-buttons .btn-secondary")
            assert_spinner_lifecycle(page, "#vault-list .action-buttons .btn-secondary", "Saving...")

            # 4. Filters tab spinner
            click_nav_tab("filters")
            page.wait_for_selector("#tab-filters.active")
            page.wait_for_selector("#tab-filters .btn-primary")
            assert_spinner_lifecycle(page, "#tab-filters .btn-primary", "Saving...")

            # 5. Sources tab spinner
            boards_btn = page.locator('.tab-btn[data-tab="boards"]')
            if not boards_btn.is_visible():
                more_btn = page.locator(".topbar .overflow-more-btn")
                if more_btn.is_visible():
                    more_btn.click()
                    page.wait_for_timeout(40)
            boards_btn.click()
            page.wait_for_selector("#tab-boards.active")
            page.fill("#bulk-boards-textarea", "https://boards.greenhouse.io/acme")
            page.wait_for_selector("#bulk-boards-import-btn")
            assert_spinner_lifecycle(page, "#bulk-boards-import-btn", "Importing...")

            # 6. Settings tab spinner
            ops_btn = page.locator("#topbar-settings-btn")
            ops_btn.click()
            page.wait_for_selector("#tab-ops.active")
            page.wait_for_selector("#settings-save-btn")
            assert_spinner_lifecycle(page, "#settings-save-btn", "Saving...")
        finally:
            browser.close()


def test_jobs_pagination_controls_queries_and_resets_in_browser(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")
    client, db_path = _make_client(tmp_path)

    # Seed 260 jobs so pageSize=50 -> 6 pages, pageSize=25 -> 11 pages (triggers ellipsis)
    for i in range(1, 261):
        ats = "lever" if i % 5 == 0 else "greenhouse"
        company = f"TargetCo{i:03d}" if i <= 30 else f"Company{i:03d}"
        db.upsert_job(
            company=company,
            role=f"Software Engineer {i:03d}",
            canonical_url=f"https://boards.greenhouse.io/company{i}/jobs/{i}",
            ats_type=ats,
            location="Remote",
            raw_text="Build backend services.",
            status="DISCOVERED",
            db_path=db_path,
        )

    jobs_queries: list[dict[str, list[str]]] = []

    def record_jobs_get(route: Any, req: Any, parsed: Any) -> None:
        jobs_queries.append(parse_qs(parsed.query))
        path_qs = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
        resp = client.get(path_qs)
        route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            _install_client_bridge(page, client, overrides={"GET /api/jobs": record_jobs_get})
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(window.PauseResume && typeof window.PauseResume.setButtonLoading === 'function')"
            )

            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_selector("#jobs-pagination .jobs-page-btn")

            # Verify #jobs-page-size options and default
            page_size_options = page.locator("#jobs-page-size option").all_inner_texts()
            assert [o.strip() for o in page_size_options] == ["25", "50", "100", "200"]
            assert page.locator("#jobs-page-size").input_value() == "50"

            assert jobs_queries[-1].get("limit") == ["50"]
            assert jobs_queries[-1].get("offset") == ["0"]
            assert page.locator("#jobs-pagination .jobs-pagination-info").inner_text() == "Showing 1–50 of 260"
            assert page.locator('#jobs-pagination .jobs-page-btn:has-text("Previous")').is_disabled() is True
            assert page.locator('#jobs-pagination .jobs-page-btn:has-text("Next")').is_disabled() is False
            assert page.locator("#jobs-pagination .jobs-page-btn.active").inner_text() == "1"

            # Change page size to 25 -> 11 pages, resets to page 1, renders ellipsis
            jobs_queries.clear()
            page.select_option("#jobs-page-size", "25")
            page.wait_for_function(
                """() => {
                  const info = document.querySelector('#jobs-pagination .jobs-pagination-info');
                  return info && info.textContent === 'Showing 1\u201325 of 260';
                }"""
            )
            assert jobs_queries[-1].get("limit") == ["25"]
            assert jobs_queries[-1].get("offset") == ["0"]
            assert page.locator("#jobs-pagination .jobs-pagination-ellipsis").count() >= 1
            assert page.locator('#jobs-pagination .jobs-page-btn:has-text("11")').count() == 1

            # Click Next -> page 2 (offset 25)
            page.click('#jobs-pagination .jobs-page-btn:has-text("Next")')
            page.wait_for_function(
                """() => {
                  const info = document.querySelector('#jobs-pagination .jobs-pagination-info');
                  return info && info.textContent === 'Showing 26\u201350 of 260';
                }"""
            )
            assert jobs_queries[-1].get("limit") == ["25"]
            assert jobs_queries[-1].get("offset") == ["25"]
            assert page.locator('#jobs-pagination .jobs-page-btn:has-text("Previous")').is_disabled() is False

            # Navigate to page 5 via page buttons -> both-side ellipses and offset=100
            page.click('#jobs-pagination .jobs-page-btn:has-text("3")')
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '3'"""
            )
            page.click('#jobs-pagination .jobs-page-btn:has-text("4")')
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '4'"""
            )
            page.click('#jobs-pagination .jobs-page-btn:has-text("5")')
            page.wait_for_function(
                """() => {
                  const info = document.querySelector('#jobs-pagination .jobs-pagination-info');
                  return info && info.textContent === 'Showing 101\u2013125 of 260';
                }"""
            )
            assert jobs_queries[-1].get("limit") == ["25"]
            assert jobs_queries[-1].get("offset") == ["100"]
            assert page.locator("#jobs-pagination .jobs-pagination-ellipsis").count() == 2

            # Changing filter resets to page 1 (offset=0)
            jobs_queries.clear()
            page.select_option("#filter-ats", "lever")
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '1'"""
            )
            assert jobs_queries[-1].get("offset") == ["0"]
            assert jobs_queries[-1].get("ats_type") == ["lever"]

            # Go to page 2 of lever results, then change page-size -> resets to page 1
            page.click('#jobs-pagination .jobs-page-btn:has-text("Next")')
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '2'"""
            )
            jobs_queries.clear()
            page.select_option("#jobs-page-size", "50")
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '1'"""
            )
            assert jobs_queries[-1].get("limit") == ["50"]
            assert jobs_queries[-1].get("offset") == ["0"]

            # Switch back to 25, go to page 2, then type in #filter-search -> resets to page 1
            page.select_option("#filter-ats", "")
            page.select_option("#jobs-page-size", "25")
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '1'"""
            )
            page.click('#jobs-pagination .jobs-page-btn:has-text("Next")')
            page.wait_for_function(
                """() => document.querySelector('#jobs-pagination .jobs-page-btn.active')?.textContent === '2'"""
            )
            jobs_queries.clear()
            page.fill("#filter-search", "TargetCo")
            page.wait_for_function(
                """() => {
                  const info = document.querySelector('#jobs-pagination .jobs-pagination-info');
                  return info && info.textContent === 'Showing 1\u201325 of 30';
                }"""
            )
            assert jobs_queries[-1].get("offset") == ["0"]
            assert jobs_queries[-1].get("q") == ["TargetCo"]
        finally:
            browser.close()
