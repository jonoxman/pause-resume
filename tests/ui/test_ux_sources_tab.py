"""Focused unit and Playwright UI tests for Sources tab UX overhaul (UX-1.17, UX-1.18, UX-2.10, UX-2.11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _sources_seed_payload() -> dict[str, Any]:
    return {
        "ats_boards": [
            {
                "company": "SeedCo",
                "ats": "lever",
                "slug": "seedco",
                "region": "global",
                "enabled": True,
                "pinned": True,
            }
        ],
        "blocked_boards": [],
        "public_feeds": {
            "enabled": True,
            "delay_between_requests_sec": 1.5,
            "himalayas": {
                "enabled": True,
                "max_pages": 2,
                "limit": 50,
                "queries": ["python"],
                "country": "",
                "seniority": [],
                "worldwide_only": False,
                "api_key_env": "HIMALAYAS_API_KEY",
            },
            "remotive": {
                "enabled": False,
                "searches": ["backend"],
                "category": "software-dev",
                "limit": 50,
            },
            "jobicy": {
                "enabled": False,
                "count": 50,
                "tags": [],
                "geo": "",
                "industry": "",
            },
        },
        "api_aggregators": {
            "enabled": True,
            "delay_between_requests_sec": 2.5,
            "adzuna": {
                "enabled": True,
                "app_id_env": "CUSTOM_ADZUNA_ID",
                "app_key_env": "CUSTOM_ADZUNA_KEY",
                "queries": [
                    {
                        "name": "us_python",
                        "enabled": True,
                        "country": "us",
                        "what": "python engineer",
                        "where": "remote",
                        "max_days_old": 14,
                        "results_per_page": 50,
                        "max_pages": 1,
                    }
                ],
            },
            "jsearch": {
                "enabled": True,
                "api_key_env": "CUSTOM_JSEARCH_KEY",
                "queries": [
                    {
                        "name": "remote_backend",
                        "enabled": True,
                        "query": "backend engineer remote",
                        "date_posted": "week",
                        "remote_jobs_only": True,
                        "num_pages": 1,
                    }
                ],
            },
        },
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 9,
            "proxies": ["http://proxy.internal:8080"],
            "linkedin_delay_sec": 7,
            "linkedin_jitter_sec": 3,
            "linkedin_circuit_breaker": False,
            "linkedin_search_fallback": False,
            "linkedin_fallback_backends": ["duckduckgo"],
            "queries": [
                {
                    "name": "us_indeed",
                    "enabled": True,
                    "sites": ["indeed", "linkedin"],
                    "search_term": "Software Engineer",
                    "location": "Remote",
                    "country_indeed": "USA",
                    "is_remote": True,
                    "hours_old": 72,
                    "results_wanted": 25,
                }
            ],
        },
        "board_harvesting": {
            "enabled": True,
            "harvest_from_db": False,
            "harvest_from_search": True,
            "require_prefilter_match_on_search": False,
            "search_delay_sec": 4,
            "max_results_per_query": 35,
            "max_new_boards_per_run": 15,
            "search_backends": ["duckduckgo", "brave"],
            "search_queries": ["site:boards.greenhouse.io python"],
        },
        "settings": {
            "request_timeout_sec": 33,
            "ats_delay_sec": 1.2,
            "ats_max_workers": 6,
            "workday_max_jobs": 150,
            "prune_max_consecutive_errors": 9,
            "prune_stale_days": 45,
            "resolve_aggregator_redirects": False,
            "max_job_age_days": 30,
        },
    }


def _make_client(tmp_path: Path, *, llm_client: Any = None) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    sources_cfg = tmp_path / "sources.yaml"
    sources_cfg.write_text(
        yaml.safe_dump(_sources_seed_payload(), sort_keys=False),
        encoding="utf-8",
    )
    app = dashboard.create_app(
        db_path=db_path,
        sources_path=sources_cfg,
        project_root=tmp_path,
        llm_client=llm_client,
    )
    return TestClient(app), sources_cfg


def _install_routes(page: Any, client: TestClient) -> None:
    def handle_route(route: Any) -> None:
        req = route.request
        parsed = urlsplit(req.url)
        path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")

        if parsed.path in ("/", "") or parsed.path.startswith("/static/"):
            resp = client.get(path_with_query)
            route.fulfill(
                status=resp.status_code,
                content_type=resp.headers.get("content-type", "text/plain"),
                body=resp.content,
            )
            return

        if parsed.path.startswith("/api/sources") or parsed.path.startswith("/api/boards"):
            headers = {"Content-Type": "application/json"}
            body = req.post_data or None
            resp = client.request(req.method, path_with_query, content=body, headers=headers)
            route.fulfill(
                status=resp.status_code,
                content_type=resp.headers.get("content-type", "application/json"),
                body=resp.content,
            )
            return

        def fulfill_json(payload: dict[str, Any], status: int = 200) -> None:
            route.fulfill(
                status=status,
                content_type="application/json",
                body=json.dumps(payload),
            )

        if parsed.path == "/api/summary":
            fulfill_json({"counts_by_status": {}, "total_jobs": 0, "recent_runs": []})
            return
        if parsed.path == "/api/filters/meta":
            fulfill_json({"statuses": [], "sources": [], "tracks": []})
            return
        if parsed.path == "/api/jobs":
            fulfill_json({"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if parsed.path == "/api/ops/tasks/current":
            fulfill_json({"running": False, "status": "idle", "lines": []})
            return
        if parsed.path == "/api/ops/scheduler/status":
            fulfill_json({"ok": True, "installed": False, "status": "not_installed"})
            return
        fulfill_json({"ok": True})

    page.route("http://127.0.0.1:8765/**", handle_route)


# ---------------------------------------------------------------------------
# 1. API Unit Tests for UX-1.17 (/api/boards/from-url)
# ---------------------------------------------------------------------------


def test_ux_1_17_from_url_auto_detects_ats_and_persists(tmp_path: Path) -> None:
    client, sources_cfg = _make_client(tmp_path)

    # Greenhouse URL
    res_gh = client.post("/api/boards/from-url", json={"url": "https://boards.greenhouse.io/stripe"})
    assert res_gh.status_code == 200
    gh = res_gh.json()
    assert gh["ats"] == "greenhouse"
    assert gh["slug"] == "stripe"
    assert gh["company"] == "Stripe"
    assert gh["region"] == "global"
    assert bool(gh["enabled"]) is True

    # Lever URL without scheme + hyphenated slug -> title-cased company
    res_lv = client.post("/api/boards/from-url", json={"url": "jobs.lever.co/acme-robotics"})
    assert res_lv.status_code == 200
    lv = res_lv.json()
    assert lv["ats"] == "lever"
    assert lv["slug"] == "acme-robotics"
    assert lv["company"] == "Acme Robotics"
    assert lv["region"] == "global"

    # Ashby URL with explicit company override
    res_ab = client.post(
        "/api/boards/from-url",
        json={"url": "https://jobs.ashbyhq.com/openai", "company": "OpenAI"},
    )
    assert res_ab.status_code == 200
    ab = res_ab.json()
    assert ab["ats"] == "ashby"
    assert ab["slug"] == "openai"
    assert ab["company"] == "OpenAI"

    # EU Greenhouse URL
    res_eu = client.post(
        "/api/boards/from-url",
        json={"url": "https://job-boards.eu.greenhouse.io/eu-startup"},
    )
    assert res_eu.status_code == 200
    eu = res_eu.json()
    assert eu["ats"] == "greenhouse"
    assert eu["slug"] == "eu-startup"
    assert eu["region"] == "eu"

    saved = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
    slugs = {(b["ats"], b["slug"], b["region"]) for b in saved["ats_boards"]}
    assert ("greenhouse", "stripe", "global") in slugs
    assert ("lever", "acme-robotics", "global") in slugs
    assert ("ashby", "openai", "global") in slugs
    assert ("greenhouse", "eu-startup", "eu") in slugs


def test_ux_1_17_from_url_rejects_empty_and_unsupported_urls(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    empty_res = client.post("/api/boards/from-url", json={"url": "   "})
    assert empty_res.status_code == 422
    assert "careers page URL" in empty_res.json()["detail"]

    bad_res = client.post("/api/boards/from-url", json={"url": "https://example.com/careers"})
    assert bad_res.status_code == 422
    detail = bad_res.json()["detail"]
    assert "supported careers board" in detail
    assert "Greenhouse" in detail


# ---------------------------------------------------------------------------
# 2. Playwright UI Tests (UX-1.17, UX-1.18, UX-2.10, UX-2.11)
# ---------------------------------------------------------------------------


def test_ux_sources_tab_playwright_e2e(tmp_path: Path) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        from patchright.sync_api import sync_playwright

    client, sources_cfg = _make_client(tmp_path)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_routes(page, client)

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click('.tab-btn[data-tab="boards"]')
            page.wait_for_selector("#add-board-url")

            # --- UX-1.18: Manual Job Links card is removed ---
            assert page.locator("#sources-manual-jobs-card").count() == 0
            assert page.locator("#sources-enhancements-grid.sources-enhancements-grid--single").count() == 1

            # --- UX-1.17: Single URL quick-add replaces 3-field form ---
            assert page.locator("#add-board-submit-btn").inner_text().strip() == "Add Board"
            for old_id in (
                "#add-board-company",
                "#add-board-ats",
                "#add-board-slug",
                "#add-board-region",
                "#add-board-pinned",
            ):
                assert page.locator(old_id).count() == 0

            # Unsupported URL shows friendly inline error
            page.fill("#add-board-url", "https://example.com/jobs")
            page.click("#add-board-submit-btn")
            page.wait_for_selector("#add-board-error:not([hidden])")
            assert "supported careers board" in page.locator("#add-board-error").inner_text()

            # Valid Greenhouse URL adds board, clears input & error, and renders in table
            page.fill("#add-board-url", "https://boards.greenhouse.io/stripe")
            page.click("#add-board-submit-btn")
            page.wait_for_function(
                "() => document.querySelector('#boards-tbody') && document.querySelector('#boards-tbody').innerText.includes('Stripe')"
            )
            assert page.locator("#add-board-url").input_value() == ""
            assert page.locator("#add-board-error").is_hidden()

            # --- UX-2.10: Paid API aggregators collapsed inside Advanced Sources ---
            page.click('.rb-subtab-btn[data-sources-subtab="feeds"]')
            page.wait_for_selector("#feeds-advanced-sources")
            adv = page.locator("#feeds-advanced-sources")
            assert adv.get_attribute("open") is None
            assert adv.locator("summary").inner_text().strip() == "Advanced Sources"
            assert adv.locator("#adzuna-enabled").count() == 1
            assert adv.locator("#adzuna-app-id-env").count() == 1
            assert adv.locator("#jsearch-enabled").count() == 1
            assert adv.locator("#jsearch-api-key-env").count() == 1

            # Save Feeds & APIs without opening Advanced Sources; existing API aggregator config persists
            page.uncheck("#pf-enabled")
            page.click("#save-feeds-btn")
            page.wait_for_selector("#action-notice-bar")
            saved_after_feeds = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
            assert saved_after_feeds["public_feeds"]["enabled"] is False
            assert saved_after_feeds["api_aggregators"]["adzuna"]["app_id_env"] == "CUSTOM_ADZUNA_ID"
            assert saved_after_feeds["api_aggregators"]["adzuna"]["app_key_env"] == "CUSTOM_ADZUNA_KEY"
            assert saved_after_feeds["api_aggregators"]["jsearch"]["api_key_env"] == "CUSTOM_JSEARCH_KEY"
            assert saved_after_feeds["api_aggregators"]["adzuna"]["queries"][0]["what"] == "python engineer"

            # --- UX-2.11: JobSpy surfaces keywords/locations/posting age & preserves hidden tuning ---
            page.click('.rb-subtab-btn[data-sources-subtab="jobspy"]')
            page.wait_for_selector("#js-enabled")
            jobspy_panel = page.locator('[data-sources-panel="jobspy"]')
            assert "Job Site Search" in jobspy_panel.inner_text()
            assert jobspy_panel.locator(".js-q-term").count() == 1
            assert jobspy_panel.locator(".js-q-loc").count() == 1
            assert jobspy_panel.locator(".js-q-hours").count() == 1
            for hidden_js_text in ("Proxies", "LinkedIn Delay", "Circuit Breaker", "Fallback"):
                assert hidden_js_text not in jobspy_panel.inner_text()

            jobspy_panel.locator(".js-q-hours").first.fill("48")
            page.click("#save-jobspy-btn")
            page.wait_for_function(
                "() => true"
            )
            page.wait_for_timeout(150)
            saved_after_jobspy = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
            js_cfg = saved_after_jobspy["jobspy_searches"]
            assert js_cfg["queries"][0]["hours_old"] == 48
            assert js_cfg["delay_between_queries_sec"] == 9
            assert js_cfg["proxies"] == ["http://proxy.internal:8080"]
            assert js_cfg["linkedin_delay_sec"] == 7
            assert js_cfg["linkedin_jitter_sec"] == 3
            assert js_cfg["linkedin_circuit_breaker"] is False
            assert js_cfg["linkedin_search_fallback"] is False
            assert js_cfg["linkedin_fallback_backends"] == ["duckduckgo"]

            # --- UX-2.11: Discovery surfaces keywords + max age & preserves hidden tuning ---
            page.click('.rb-subtab-btn[data-sources-subtab="discovery"]')
            page.wait_for_selector("#bh-enabled")
            disc_panel = page.locator('[data-sources-panel="discovery"]')
            disc_text = disc_panel.inner_text()
            assert "Board Discovery" in disc_text
            assert "Posting Age" in disc_text
            assert disc_panel.locator("#bh-queries").count() == 1
            assert disc_panel.locator("#st-max-age").count() == 1
            for hidden_disc_id in (
                "#bh-from-db",
                "#bh-from-search",
                "#bh-prefilter",
                "#bh-delay",
                "#bh-max-res",
                "#bh-max-new",
                "#bh-backends",
                "#st-timeout",
                "#st-ats-delay",
                "#st-ats-workers",
                "#st-wd-max",
                "#st-prune-err",
                "#st-prune-days",
                "#st-resolve-redir",
            ):
                assert disc_panel.locator(hidden_disc_id).count() == 0

            page.fill("#st-max-age", "21")
            page.click("#save-discovery-btn")
            page.wait_for_timeout(150)
            saved_after_disc = yaml.safe_load(sources_cfg.read_text(encoding="utf-8"))
            bh_cfg = saved_after_disc["board_harvesting"]
            st_cfg = saved_after_disc["settings"]
            assert st_cfg["max_job_age_days"] == 21
            assert bh_cfg["harvest_from_db"] is False
            assert bh_cfg["require_prefilter_match_on_search"] is False
            assert bh_cfg["search_delay_sec"] == 4
            assert bh_cfg["max_results_per_query"] == 35
            assert bh_cfg["max_new_boards_per_run"] == 15
            assert bh_cfg["search_backends"] == ["duckduckgo", "brave"]
            assert st_cfg["request_timeout_sec"] == 33
            assert st_cfg["ats_delay_sec"] == 1.2
            assert st_cfg["ats_max_workers"] == 6
            assert st_cfg["workday_max_jobs"] == 150
            assert st_cfg["prune_max_consecutive_errors"] == 9
            assert st_cfg["prune_stale_days"] == 45
            assert st_cfg["resolve_aggregator_redirects"] is False

            # --- Item 26: Subtab bar layout (Boards & Runs first, then separate AI container) ---
            layout_info = page.evaluate(
                """() => {
                    const bar = document.getElementById('sources-subtabs-bar');
                    const primaryBtns = Array.from(bar.querySelectorAll('.sources-subtabs-primary [data-sources-subtab]')).map(b => b.getAttribute('data-sources-subtab'));
                    const aiGroup = document.getElementById('sources-ai-subtabs-group');
                    const aiBtns = Array.from(aiGroup.querySelectorAll('[data-sources-subtab]')).map(b => b.getAttribute('data-sources-subtab'));
                    const allBtns = Array.from(bar.querySelectorAll('[data-sources-subtab]')).map(b => b.getAttribute('data-sources-subtab'));
                    return {
                        primaryBtns,
                        aiBtns,
                        allBtns,
                        hasAiBtn: Boolean(aiGroup.querySelector('#sources-ai-populate-btn')),
                        hasSparkle: Boolean(aiGroup.querySelector('#sources-ai-populate-btn .ai-sparkle-icon')),
                        disclaimerText: (aiGroup.querySelector('#sources-ai-populate-disclaimer')?.textContent || ''),
                    };
                }"""
            )
            assert layout_info["primaryBtns"] == ["boards", "runs"]
            assert layout_info["aiBtns"] == ["feeds", "jobspy", "discovery"]
            assert layout_info["allBtns"] == ["boards", "runs", "feeds", "jobspy", "discovery"]
            assert layout_info["hasAiBtn"] is True
            assert layout_info["hasSparkle"] is True
            assert "review" in layout_info["disclaimerText"].lower()

            assert page_errors == []
        finally:
            browser.close()


def test_ux_sources_ai_populate_e2e_preserves_api_key_sections(tmp_path: Path) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        from patchright.sync_api import sync_playwright

    import shutil
    from resume_agent import PROJECT_ROOT

    class _FakeSourcesLLM:
        def complete(self, prompt: str) -> str:
            del prompt
            return json.dumps(
                {
                    "public_feeds": {
                        "enabled": True,
                        "himalayas": {
                            "enabled": True,
                            "queries": ["distributed systems", "rust"],
                            "country": "CA",
                            "worldwide_only": True,
                            "seniority": ["Senior"],
                            "limit": 30,
                            "max_pages": 2,
                        },
                        "remotive": {
                            "enabled": True,
                            "searches": ["systems"],
                            "category": "software-dev",
                            "limit": 80,
                        },
                        "jobicy": {
                            "enabled": True,
                            "tags": ["golang"],
                            "geo": "canada",
                            "industry": "engineering",
                            "count": 25,
                        },
                    },
                    "api_aggregators": {
                        "enabled": False,
                        "adzuna": {"enabled": False, "app_id_env": "OVERRIDDEN", "queries": []},
                        "jsearch": {"enabled": False, "api_key_env": "OVERRIDDEN", "queries": []},
                    },
                    "jobspy_searches": {
                        "enabled": True,
                        "queries": [
                            {
                                "name": "ai_systems_ca",
                                "enabled": True,
                                "sites": ["indeed", "linkedin"],
                                "search_term": "Systems Engineer",
                                "location": "Toronto, ON",
                                "country_indeed": "Canada",
                                "is_remote": False,
                                "hours_old": 48,
                                "results_wanted": 40,
                            }
                        ],
                    },
                    "board_harvesting": {
                        "enabled": True,
                        "search_queries": ['site:jobs.ashbyhq.com "Systems Engineer"'],
                    },
                    "settings": {"max_job_age_days": 14},
                }
            )

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    filters_path = tmp_path / "filters.yaml"
    shutil.copy2(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml", filters_path)

    sources_cfg = tmp_path / "sources.yaml"
    sources_cfg.write_text(
        yaml.safe_dump(_sources_seed_payload(), sort_keys=False),
        encoding="utf-8",
    )
    before_yaml = sources_cfg.read_text(encoding="utf-8")

    app = dashboard.create_app(
        db_path=db_path,
        filters_path=filters_path,
        sources_path=sources_cfg,
        resume_bank_dir=bank_dir,
        project_root=tmp_path,
        llm_client=_FakeSourcesLLM(),
    )
    client = TestClient(app)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            _install_routes(page, client)

            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")
            page.click('.tab-btn[data-tab="boards"]')
            page.wait_for_selector("#sources-ai-populate-btn")

            with page.expect_response(lambda r: r.url.endswith("/api/sources/ai-populate")) as resp_info:
                page.click("#sources-ai-populate-btn")
            assert resp_info.value.status == 200

            # Auto-switches to Feeds & APIs and populates free feeds
            page.wait_for_selector('[data-sources-panel="feeds"].active')
            assert page.locator("#pf-himalayas-queries").input_value() == "distributed systems, rust"
            assert page.locator("#pf-remotive-searches").input_value() == "systems"
            assert page.locator("#pf-jobicy-tags").input_value() == "golang"

            # API-key-gated Advanced Sources (Adzuna/JSearch) remain completely untouched!
            assert page.locator("#adzuna-app-id-env").input_value() == "CUSTOM_ADZUNA_ID"
            assert page.locator("#adzuna-app-key-env").input_value() == "CUSTOM_ADZUNA_KEY"
            assert page.locator("#jsearch-api-key-env").input_value() == "CUSTOM_JSEARCH_KEY"
            assert page.locator("#adzuna-queries-list .az-q-what").first.input_value() == "python engineer"
            assert page.locator("#jsearch-queries-list .jsch-q-query").first.input_value() == "backend engineer remote"

            # JobSpy & Discovery also populated in memory
            page.click('.rb-subtab-btn[data-sources-subtab="jobspy"]')
            assert page.locator('[data-sources-panel="jobspy"] .js-q-term').first.input_value() == "Systems Engineer"
            page.click('.rb-subtab-btn[data-sources-subtab="discovery"]')
            assert 'site:jobs.ashbyhq.com "Systems Engineer"' in page.locator("#bh-queries").input_value()
            assert page.locator("#st-max-age").input_value() == "14"

            # Disk unchanged until user clicks Save
            assert sources_cfg.read_text(encoding="utf-8") == before_yaml
            assert page_errors == []
        finally:
            browser.close()
