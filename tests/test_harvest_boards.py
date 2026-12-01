from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from resume_agent.core import db
from resume_agent.discovery import harvest_boards


def _write_sources(
    path: Path,
    *,
    blocked_boards: list[dict] | None = None,
    search_queries: list[str] | None = None,
    search_backends: list[str] | None = None,
    require_prefilter_match_on_search: bool = True,
    search_delay_sec: float = 0,
    max_results_per_query: int = 25,
    max_new_boards_per_run: int = 40,
) -> Path:
    harvest_cfg: dict = {
        "enabled": True,
        "harvest_from_db": True,
        "harvest_from_search": True,
        "require_prefilter_match_on_search": require_prefilter_match_on_search,
        "search_delay_sec": search_delay_sec,
        "max_results_per_query": max_results_per_query,
        "max_new_boards_per_run": max_new_boards_per_run,
        "search_queries": search_queries if search_queries is not None else [],
    }
    if search_backends is not None:
        harvest_cfg["search_backends"] = search_backends
    data = {
        "settings": {
            "request_timeout_sec": 12,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": True,
            "max_job_age_days": 30,
        },
        "ats_boards": [
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": True},
        ],
        "blocked_boards": blocked_boards or [],
        "board_harvesting": harvest_cfg,
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 1,
            "queries": [],
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _write_filters(
    path: Path,
    *,
    blocked_companies: list[str] | None = None,
    extra_profiles: dict | None = None,
) -> Path:
    profiles = {
        "default": {
            "target_role_summary": "ML and AI Engineer roles.",
            "title_include": ["machine learning engineer", "ai engineer"],
            "title_exclude": ["staff", "director"],
            "keywords_any": ["python", "pytorch"],
            "min_keyword_matches": 2,
            "keywords_exclude": ["top secret clearance"],
            "max_years_experience": 5,
            "allowed_locations": ["Canada", "Remote"],
            "blocked_companies": blocked_companies or [],
            "preferred_companies": [],
            "min_llm_fit_score": 7,
            "custom_llm_notes": "Test filter profile.",
        }
    }
    if extra_profiles:
        profiles.update(extra_profiles)
    data = {"active_profile": "default", "profiles": profiles}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _sample_job(*, company: str, role: str, location: str, body: str) -> dict:
    return {
        "company": company,
        "role": role,
        "job_id": "job-1",
        "location": location,
        "canonical_url": "https://jobs.ashbyhq.com/example/job-1",
        "raw_text": f"Company: {company}\nRole: {role}\nLocation: {location}\n\n{body}",
    }


def test_harvest_from_db_extracts_canonical_and_apply_urls_and_skips_disabled_and_blocked(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        blocked_boards=[{"ats": "lever", "slug": "blockedboard"}],
    )
    filters_file = _write_filters(
        tmp_path / "filters.yaml",
        blocked_companies=["Evil Corp", "HintBlocked Labs"],
    )

    # Pre-seed a disabled board and an enabled board in ats_boards
    db.upsert_discovered_board("greenhouse", "alreadydisabled", "OldCo", source="search_harvest", db_path=db_file)
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute(
                "UPDATE ats_boards SET enabled = 0 WHERE ats_type = 'greenhouse' AND slug = 'alreadydisabled'"
            )
    finally:
        conn.close()

    # Job 1: canonical_url Greenhouse board (new, company from DB row)
    db.upsert_job(
        raw_text="ML Engineer at NewGH",
        canonical_url="https://boards.greenhouse.io/newgh/jobs/101?gh_src=li",
        company="NewGH Inc",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 2: duplicate slug from Job 1 (should be deduplicated within run)
    db.upsert_job(
        raw_text="Another role at NewGH",
        canonical_url="https://job-boards.greenhouse.io/newgh/jobs/102",
        company="NewGH Inc",
        role="Data Scientist",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 3: apply_url Ashby board with empty DB company -> uses company_hint
    db.upsert_job(
        raw_text="AI Engineer role",
        canonical_url="https://ca.indeed.com/viewjob?jk=abc",
        apply_url="https://jobs.ashbyhq.com/newashby/job-55",
        company="",
        role="AI Engineer",
        ats_type="ashby",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 4: Lever EU board with no company and no company_hint -> title-cased slug fallback
    db.upsert_job(
        raw_text="ML role EU",
        canonical_url="https://jobs.eu.lever.co/deep-tech_ai/uuid-1",
        company="",
        role="ML Engineer",
        ats_type="lever",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 5: already disabled in ats_boards -> skipped_existing
    db.upsert_job(
        raw_text="Disabled board job",
        canonical_url="https://boards.greenhouse.io/alreadydisabled/jobs/1",
        company="OldCo",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 6: blocked_boards -> skipped_blocked
    db.upsert_job(
        raw_text="Blocked board job",
        canonical_url="https://jobs.lever.co/blockedboard/123",
        company="SomeCo",
        role="ML Engineer",
        ats_type="lever",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 7: blocked_companies via DB company ("Evil Corp LLC" normalizes to "evil corp") -> skipped_blocked
    db.upsert_job(
        raw_text="Blocked company job",
        canonical_url="https://boards.greenhouse.io/evilco/jobs/9",
        company="Evil Corp LLC",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 8: empty DB company, resolved company_hint matches blocked_companies -> skipped_blocked
    db.upsert_job(
        raw_text="Hint blocked job",
        canonical_url="https://jobs.ashbyhq.com/hintblocked/1",
        company="",
        role="ML Engineer",
        ats_type="ashby",
        source="jobspy:q1",
        db_path=db_file,
    )
    # Job 9: dead board (404 / ok=False) -> failed_verify
    db.upsert_job(
        raw_text="Dead board job",
        canonical_url="https://boards.greenhouse.io/deadco/jobs/404",
        company="DeadCo",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )

    verified_calls: list[tuple[str, str, str, int]] = []

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        verified_calls.append((ats_type, slug, region, timeout))
        if slug == "newgh":
            return {"ok": True, "status_code": 200, "company_hint": "NewGH Hint", "job_count": 3, "sample_jobs": [], "error": None}
        if slug == "newashby":
            return {"ok": True, "status_code": 200, "company_hint": "Ashby Hint Co", "job_count": 2, "sample_jobs": [], "error": None}
        if slug == "deep-tech_ai":
            return {"ok": True, "status_code": 200, "company_hint": None, "job_count": 1, "sample_jobs": [], "error": None}
        if slug == "hintblocked":
            return {"ok": True, "status_code": 200, "company_hint": "HintBlocked Labs", "job_count": 2, "sample_jobs": [], "error": None}
        return {"ok": False, "status_code": 404, "company_hint": None, "job_count": 0, "sample_jobs": [], "error": "HTTP 404"}

    with patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify):
        res = harvest_boards.harvest_from_db(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    assert res["candidates"] == 8
    assert res["verified"] == 4
    assert res["inserted"] == 3
    assert res["skipped_existing"] == 1
    assert res["skipped_blocked"] == 3
    assert res["failed_verify"] == 1

    # Disabled/blocked boards must not have been verified
    verified_slugs = {c[1] for c in verified_calls}
    assert "alreadydisabled" not in verified_slugs
    assert "blockedboard" not in verified_slugs
    assert "evilco" not in verified_slugs
    assert all(c[3] == 12 for c in verified_calls)

    newgh = db.get_board_by_key("greenhouse", "newgh", db_path=db_file)
    assert newgh is not None
    assert newgh["company"] == "NewGH Inc"
    assert newgh["source"] == "jobspy_harvest"

    newashby = db.get_board_by_key("ashby", "newashby", db_path=db_file)
    assert newashby is not None
    assert newashby["company"] == "Ashby Hint Co"

    deeptech = db.get_board_by_key("lever", "deep-tech_ai", region="eu", db_path=db_file)
    assert deeptech is not None
    assert deeptech["company"] == "Deep Tech Ai"

    # Disabled board must stay disabled
    disabled_row = db.get_board_by_key("greenhouse", "alreadydisabled", db_path=db_file)
    assert disabled_row is not None and disabled_row["enabled"] == 0
    assert db.get_board_by_key("ashby", "hintblocked", db_path=db_file) is None


def test_harvest_from_db_dry_run_does_not_create_or_write_db(tmp_path: Path):
    missing_db = tmp_path / "missing.db"
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")

    with patch("resume_agent.discovery.harvest_boards.db.init_db") as mock_init:
        res_missing = harvest_boards.harvest_from_db(
            db_path=missing_db,
            sources_path=sources_file,
            filters_path=filters_file,
            dry_run=True,
        )
    mock_init.assert_not_called()
    assert not missing_db.exists()
    assert res_missing["inserted"] == 0
    assert res_missing["candidates"] == 0

    # Existing DB with a job: dry_run reports candidate without inserting into ats_boards
    existing_db = tmp_path / "existing.db"
    db.upsert_job(
        raw_text="ML Engineer",
        canonical_url="https://boards.greenhouse.io/dryco/jobs/1",
        company="DryCo",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=existing_db,
    )
    with patch(
        "resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board",
        return_value={"ok": True, "status_code": 200, "company_hint": "DryCo", "job_count": 2, "sample_jobs": [], "error": None},
    ):
        res_existing = harvest_boards.harvest_from_db(
            db_path=existing_db,
            sources_path=sources_file,
            filters_path=filters_file,
            dry_run=True,
        )
    assert res_existing["inserted"] == 1
    assert len(res_existing["boards"]) == 1
    assert db.get_board_by_key("greenhouse", "dryco", db_path=existing_db) is None


def test_harvest_from_db_new_ats_and_failed_candidate_negative_cache(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")

    db.upsert_job(
        raw_text="Dead Workable Role",
        canonical_url="https://apply.workable.com/deadco/j/W1/",
        company="DeadCo",
        role="Engineer",
        ats_type="workable",
        source="jobspy:q1",
        db_path=db_file,
    )
    db.upsert_job(
        raw_text="Nvidia Workday Role",
        canonical_url="https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Santa-Clara/ML_JR1",
        company="Nvidia",
        role="ML Engineer",
        ats_type="workday",
        source="jobspy:q1",
        db_path=db_file,
    )

    def fake_verify(ats_type, slug, region="global", timeout=15):
        if ats_type == "workable":
            return {"ok": False, "status_code": 404, "company_hint": None, "job_count": 0, "sample_jobs": [], "error": "404"}
        return {"ok": True, "status_code": 200, "company_hint": None, "job_count": 3, "sample_jobs": [], "error": None}

    with patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify) as mock_verify:
        first = harvest_boards.harvest_from_db(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )
    assert first["inserted"] == 1
    assert first["failed_verify"] == 1
    assert mock_verify.call_count == 2
    assert db.get_board_by_key("workday", "nvidia|wd5|NVIDIAExternalCareerSite", db_path=db_file) is not None
    assert db.is_failed_board_candidate("workable", "deadco", ttl_days=14, db_path=db_file) is True

    # Second run skips deadco from negative cache without calling verify_ats_board
    with patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board") as mock_verify_2:
        second = harvest_boards.harvest_from_db(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )
    mock_verify_2.assert_not_called()
    assert second["skipped_existing"] == 1
    assert second["failed_verify"] == 1


def test_harvest_from_search_resilience_sleep_and_prefilter(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_queries=[
            'site:jobs.ashbyhq.com "Machine Learning Engineer"',
            'site:boards.greenhouse.io "Machine Learning Engineer"',
            'site:jobs.lever.co "Machine Learning Engineer"',
        ],
        require_prefilter_match_on_search=True,
        search_delay_sec=3.5,
        max_results_per_query=15,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")

    # Pre-register existing disabled board
    db.upsert_discovered_board("ashby", "existingco", "ExistingCo", source="manual", db_path=db_file)

    class FakeDDGS:
        def __init__(self):
            self.calls = []

        def text(self, query: str, max_results: int = 25):
            self.calls.append((query, max_results))
            if len(self.calls) == 1:
                raise RuntimeError("RatelimitException: 429 Too Many Requests")
            if len(self.calls) == 2:
                return [
                    {"href": "https://jobs.ashbyhq.com/existingco/111"},
                    {"href": "https://jobs.ashbyhq.com/goodml/222"},
                    {"url": "https://boards.greenhouse.io/nomatchco/jobs/333"},
                    {"href": "https://example.com/not-an-ats-board"},
                ]
            return [
                {"link": "https://jobs.lever.co/goodml-lever/444"},
            ]

    fake_ddgs = FakeDDGS()

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        if slug == "goodml":
            return {
                "ok": True,
                "status_code": 200,
                "company_hint": "GoodML",
                "job_count": 2,
                "sample_jobs": [
                    _sample_job(
                        company="GoodML",
                        role="Sales Representative",
                        location="Toronto, Canada",
                        body="Quota carrying sales role.",
                    ),
                    _sample_job(
                        company="GoodML",
                        role="Machine Learning Engineer",
                        location="Toronto, Canada",
                        body="Build PyTorch and Python LLM pipelines in production.",
                    ),
                ],
                "error": None,
            }
        if slug == "nomatchco":
            return {
                "ok": True,
                "status_code": 200,
                "company_hint": "NoMatchCo",
                "job_count": 1,
                "sample_jobs": [
                    _sample_job(
                        company="NoMatchCo",
                        role="Staff Frontend Engineer",
                        location="London, UK",
                        body="React and CSS UI development.",
                    ),
                ],
                "error": None,
            }
        if slug == "goodml-lever":
            return {
                "ok": True,
                "status_code": 200,
                "company_hint": None,
                "job_count": 1,
                "sample_jobs": [
                    _sample_job(
                        company="goodml-lever",
                        role="AI Engineer",
                        location="Remote",
                        body="Python and PyTorch training infrastructure.",
                    ),
                ],
                "error": None,
            }
        raise AssertionError(f"Unexpected verify call for {slug}")

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=fake_ddgs),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
        patch("resume_agent.discovery.harvest_boards.time.sleep") as mock_sleep,
    ):
        res = harvest_boards.harvest_from_search(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    assert res["queries_run"] == 3
    assert res["query_errors"] == 1
    assert res["candidates"] == 4
    assert res["skipped_existing"] == 1
    assert res["verified"] == 3
    assert res["prefilter_rejected"] == 1
    assert res["inserted"] == 2
    assert len(fake_ddgs.calls) == 3
    assert all(c[1] == 15 for c in fake_ddgs.calls)
    assert mock_sleep.call_count == 2
    mock_sleep.assert_called_with(3.5)

    goodml_row = db.get_board_by_key("ashby", "goodml", db_path=db_file)
    assert goodml_row is not None
    assert goodml_row["source"] == "search_harvest"
    assert goodml_row["last_match_at"] is not None

    assert db.get_board_by_key("greenhouse", "nomatchco", db_path=db_file) is None

    lever_row = db.get_board_by_key("lever", "goodml-lever", db_path=db_file)
    assert lever_row is not None
    assert lever_row["company"] == "Goodml Lever"


def test_harvest_from_search_max_new_cap_and_dry_run_no_db(tmp_path: Path):
    missing_db = tmp_path / "never_created.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_queries=["q1", "q2"],
        require_prefilter_match_on_search=False,
        search_delay_sec=2.0,
        max_new_boards_per_run=2,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")

    class FakeDDGS:
        def text(self, query: str, max_results: int = 25):
            if query == "q1":
                return [
                    {"href": "https://jobs.ashbyhq.com/co1/1"},
                    {"href": "https://jobs.ashbyhq.com/co2/2"},
                    {"href": "https://jobs.ashbyhq.com/co3/3"},
                ]
            return [{"href": "https://jobs.ashbyhq.com/co4/4"}]

    verify_calls = []

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        verify_calls.append(slug)
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": slug.upper(),
            "job_count": 1,
            "sample_jobs": [],
            "error": None,
        }

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=FakeDDGS()),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
        patch("resume_agent.discovery.harvest_boards.time.sleep") as mock_sleep,
    ):
        res = harvest_boards.harvest_from_search(
            db_path=missing_db,
            sources_path=sources_file,
            filters_path=filters_file,
            dry_run=True,
        )

    assert res["inserted"] == 2
    assert res["queries_run"] == 1  # stopped early before q2
    assert verify_calls == ["co1", "co2"]
    mock_sleep.assert_not_called()
    assert not missing_db.exists()


def test_run_harvest_shares_max_new_budget_and_cli_flags(tmp_path: Path, capsys):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_queries=["q1"],
        require_prefilter_match_on_search=True,
        max_new_boards_per_run=10,
    )
    filters_file = _write_filters(
        tmp_path / "filters.yaml",
        extra_profiles={
            "quant": {
                "target_role_summary": "Quantitative Developer roles.",
                "title_include": ["quantitative developer"],
                "title_exclude": [],
                "keywords_any": ["python", "c++"],
                "min_keyword_matches": 2,
                "keywords_exclude": [],
                "max_years_experience": 5,
                "allowed_locations": ["Remote"],
                "blocked_companies": [],
                "preferred_companies": [],
                "min_llm_fit_score": 7,
                "custom_llm_notes": "Quant profile.",
            }
        },
    )

    # Seed 2 DB jobs for Method A
    db.upsert_job(
        raw_text="DB Job 1",
        canonical_url="https://boards.greenhouse.io/dbone/jobs/1",
        company="DB One",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )
    db.upsert_job(
        raw_text="DB Job 2",
        canonical_url="https://boards.greenhouse.io/dbtwo/jobs/2",
        company="DB Two",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )

    class FakeDDGS:
        def text(self, query: str, max_results: int = 25):
            return [
                {"href": "https://jobs.ashbyhq.com/searchone/1"},
                {"href": "https://jobs.ashbyhq.com/searchtwo/2"},
            ]

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": slug,
            "job_count": 1,
            "sample_jobs": [
                _sample_job(
                    company=slug,
                    role="Quantitative Developer",
                    location="Remote",
                    body="Python and C++ low-latency pricing engine.",
                )
            ],
            "error": None,
        }

    # Test CLI default (--all) with --max-new 3 and --profile quant:
    # Method A takes 2 boards, Method C gets remaining budget = 1 board.
    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=FakeDDGS()),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
    ):
        cli_res = harvest_boards.main(
            [
                "--db-path",
                str(db_file),
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--profile",
                "quant",
                "--max-new",
                "3",
            ]
        )

    assert cli_res["db"]["inserted"] == 2
    assert cli_res["search"]["inserted"] == 1
    assert cli_res["inserted"] == 3
    out = capsys.readouterr().out
    assert "Board harvest complete" in out
    assert "Inserted: 3" in out

    # Test --from-db only and --from-search only flags
    with (
        patch("resume_agent.discovery.harvest_boards.harvest_from_db", return_value={"candidates": 0, "verified": 0, "inserted": 0, "skipped_existing": 0, "skipped_blocked": 0, "failed_verify": 0, "boards": []}) as mock_db,
        patch("resume_agent.discovery.harvest_boards.harvest_from_search") as mock_search,
    ):
        harvest_boards.main(["--from-db", "--sources-path", str(sources_file), "--db-path", str(db_file)])
    mock_db.assert_called_once()
    mock_search.assert_not_called()

    with (
        patch("resume_agent.discovery.harvest_boards.harvest_from_db") as mock_db,
        patch("resume_agent.discovery.harvest_boards.harvest_from_search", return_value={"queries_run": 0, "query_errors": 0, "candidates": 0, "verified": 0, "prefilter_rejected": 0, "inserted": 0, "skipped_existing": 0, "skipped_blocked": 0, "failed_verify": 0, "boards": []}) as mock_search,
    ):
        harvest_boards.main(["--from-search", "--sources-path", str(sources_file), "--db-path", str(db_file), "--dry-run"])
    mock_db.assert_not_called()
    mock_search.assert_called_once()


def test_harvest_missing_filters_for_db_and_search_blocked_and_failed_verify(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    missing_filters = tmp_path / "no_filters.yaml"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        blocked_boards=[{"ats": "ashby", "slug": "blocked-search"}],
        search_queries=["q1"],
        require_prefilter_match_on_search=False,
    )
    db.upsert_job(
        raw_text="ML job",
        canonical_url="https://boards.greenhouse.io/okco/jobs/1",
        company="OkCo",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobspy:q1",
        db_path=db_file,
    )

    with patch(
        "resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board",
        return_value={"ok": True, "status_code": 200, "company_hint": "OkCo", "job_count": 1, "sample_jobs": [], "error": None},
    ):
        db_res = harvest_boards.harvest_from_db(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=missing_filters,
        )
    assert db_res["inserted"] == 1

    filters_file = _write_filters(tmp_path / "filters.yaml", blocked_companies=["Bad Search Co"])

    class FakeDDGS:
        def text(self, query: str, max_results: int = 25):
            return [
                {"href": "https://jobs.ashbyhq.com/blocked-search/1"},
                {"href": "https://jobs.ashbyhq.com/bad-search-co/2"},
                {"href": "https://boards.greenhouse.io/emptyboard/jobs/3"},
            ]

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        if slug == "bad-search-co":
            return {"ok": True, "status_code": 200, "company_hint": "Bad Search Co", "job_count": 2, "sample_jobs": [], "error": None}
        return {"ok": True, "status_code": 200, "company_hint": "EmptyCo", "job_count": 0, "sample_jobs": [], "error": None}

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=FakeDDGS()),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
    ):
        search_res = harvest_boards.harvest_from_search(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    assert search_res["candidates"] == 3
    assert search_res["skipped_blocked"] == 2
    assert search_res["failed_verify"] == 1
    assert search_res["inserted"] == 0


def test_harvest_from_search_sequential_backend_fallback_ad_filtering_and_ashby_adaptation(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_backends=["yahoo", "duckduckgo", "brave"],
        search_queries=[
            'site:jobs.ashbyhq.com "Machine Learning Engineer"',
            'site:boards.greenhouse.io "Machine Learning Engineer"',
            'site:jobs.lever.co "Machine Learning Engineer"',
        ],
        require_prefilter_match_on_search=False,
        max_results_per_query=10,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")

    class MultiBackendDDGS:
        def __init__(self, timeout: int = 15):
            self.timeout = timeout
            self.calls: list[tuple[str, str, int, int]] = []

        def text(self, query: str, *, max_results: int = 25, backend: str = "auto", page: int = 1):
            self.calls.append((query, backend, page, max_results))
            # Query 1: Yahoo receives rewritten site:you.ashbyhq.com query, strips Bing ads, extracts you.ashbyhq.com slug
            if "ashbyhq.com" in query:
                assert backend == "yahoo"
                assert query == 'site:you.ashbyhq.com "Machine Learning Engineer"'
                return [
                    {"href": "https://www.bing.com/aclick?ld=ad123"},
                    {"href": "https://you.ashbyhq.com/ashbyportal/9d4d2727-27f3-4a63-857c-a96466130645"},
                ]
            # Query 2: Yahoo raises No results found, DuckDuckGo returns only ad trackers, Brave succeeds
            if "boards.greenhouse.io" in query:
                if backend == "yahoo":
                    raise RuntimeError("No results found.")
                if backend == "duckduckgo":
                    return [
                        {"href": "https://www.bing.com/aclick?ld=ad456"},
                        {"href": "https://duckduckgo.com/y.js?ad_domain=foo"},
                    ]
                assert backend == "brave"
                assert query == 'site:boards.greenhouse.io "Machine Learning Engineer"'
                return [{"href": "https://boards.greenhouse.io/braveml/jobs/99"}]
            # Query 3: All backends fail -> query_errors incremented once
            raise RuntimeError(f"No results found on {backend}")

    fake_client = MultiBackendDDGS()

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": slug.title(),
            "job_count": 3,
            "sample_jobs": [],
            "error": None,
        }

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=fake_client) as mock_ddgs_cls,
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
    ):
        res = harvest_boards.harvest_from_search(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    mock_ddgs_cls.assert_called_once_with(timeout=12)
    assert res["queries_run"] == 3
    assert res["query_errors"] == 1
    assert res["candidates"] == 2
    assert res["inserted"] == 2

    assert db.get_board_by_key("ashby", "ashbyportal", db_path=db_file) is not None
    assert db.get_board_by_key("greenhouse", "braveml", db_path=db_file) is not None

    # Verify exact backend sequence: Q1=[yahoo], Q2=[yahoo, duckduckgo, brave], Q3=[yahoo, duckduckgo, brave]
    assert [(b, p) for _, b, p, _ in fake_client.calls] == [
        ("yahoo", 1),
        ("yahoo", 1),
        ("duckduckgo", 1),
        ("brave", 1),
        ("yahoo", 1),
        ("duckduckgo", 1),
        ("brave", 1),
    ]


def test_harvest_from_search_multipage_pagination_and_desktop_client_config(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_backends=["yahoo"],
        search_queries=['site:jobs.lever.co "Machine Learning Engineer"'],
        require_prefilter_match_on_search=False,
        max_results_per_query=10,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")

    class PaginatedDDGS:
        def __init__(self):
            self.pages: list[int] = []

        def text(self, query: str, *, max_results: int = 25, backend: str = "yahoo", page: int = 1):
            self.pages.append(page)
            if page == 1:
                return [
                    {"href": f"https://jobs.lever.co/leverco{i}/job-{i}"}
                    for i in range(1, 8)
                ]
            if page == 2:
                return [
                    {"href": "https://jobs.lever.co/leverco1/job-1"},  # duplicate across pages
                    {"href": "https://jobs.lever.co/leverco8/job-8"},
                    {"href": "https://jobs.lever.co/leverco9/job-9"},
                    {"href": "https://jobs.lever.co/leverco10/job-10"},
                    {"href": "https://jobs.lever.co/leverco11/job-11"},
                ]
            raise RuntimeError("No results found.")

    paginated = PaginatedDDGS()

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": slug,
            "job_count": 1,
            "sample_jobs": [],
            "error": None,
        }

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=paginated),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
    ):
        res = harvest_boards.harvest_from_search(
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    assert paginated.pages == [1, 2]
    assert res["query_errors"] == 0
    assert res["candidates"] == 10
    assert res["inserted"] == 10

    # Also verify _configure_desktop_engine_clients sets desktop Chrome/Windows primp client
    class DummyHttpClient:
        def __init__(self):
            self.client = "old_random_client"

    class DummyEngine:
        headers_update = {"Referer": "https://search.yahoo.com/"}

        def __init__(self):
            self.http_client = DummyHttpClient()

    class DummyRealDDGS:
        _proxy = None
        _verify = True

        def __init__(self):
            self.eng = DummyEngine()

        def _get_engines(self, category: str, backend: str):
            assert category == "text"
            assert backend == "yahoo"
            return [self.eng]

    dummy_ddgs = DummyRealDDGS()
    harvest_boards._configure_desktop_engine_clients(dummy_ddgs, "yahoo", timeout=15)
    assert dummy_ddgs.eng.http_client.client != "old_random_client"


def test_harvest_from_db_and_search_supports_new_ats_providers(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        search_queries=[
            'site:pinpointhq.com "ML"',
            'site:breezy.hr "ML"',
            'site:jobs.personio.de "ML"',
            'site:teamtailor.com "ML"',
        ],
        require_prefilter_match_on_search=False,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")

    # Method A: jobs from feeds/aggregators carrying direct ATS links
    for idx, (company, url, ats_type) in enumerate(
        (
            ("PinCo", "https://pinco.pinpointhq.com/en/postings/101", "pinpoint"),
            ("BreezyCo", "https://breezyco.breezy.hr/p/abc-ml", "breezy"),
        ),
        start=1,
    ):
        db.upsert_job(
            raw_text=f"ML Engineer at {company}",
            canonical_url=f"https://himalayas.app/jobs/{idx}",
            apply_url=url,
            company=company,
            role="ML Engineer",
            ats_type=ats_type,
            source="feed:himalayas",
            db_path=db_file,
        )

    class _MockDDGS:
        def text(self, query, max_results=25, backend="yahoo", page=1):
            if "personio.de" in query:
                return [{"href": "https://bio.jobs.personio.de/job/99"}]
            if "teamtailor.com" in query:
                return [{"href": "https://nordic.teamtailor.com/jobs/88-ml"}]
            return []

    def fake_verify(ats_type, slug, region="global", timeout=15):
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": slug.title(),
            "job_count": 2,
            "sample_jobs": [],
            "error": None,
        }

    with (
        patch("resume_agent.discovery.harvest_boards.DDGS", return_value=_MockDDGS()),
        patch("resume_agent.discovery.harvest_boards.ats_classifier.verify_ats_board", side_effect=fake_verify),
    ):
        res = harvest_boards.run_harvest(
            from_db=True,
            from_search=True,
            db_path=db_file,
            sources_path=sources_file,
            filters_path=filters_file,
        )

    assert res["inserted"] == 4
    boards = {(b["ats_type"], b["slug"], b["region"]) for b in db.fetch_all_boards(db_path=db_file)}
    assert ("pinpoint", "pinco", "global") in boards
    assert ("breezy", "breezyco", "global") in boards
    assert ("personio", "bio", "eu") in boards
    assert ("teamtailor", "nordic", "global") in boards
