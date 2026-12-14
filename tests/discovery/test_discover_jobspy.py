from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
import yaml

from resume_agent.core import db
from resume_agent.discovery import discover_jobspy


LONG_DESC = (
    "We are building production machine learning systems in Python, PyTorch, and SQL. "
    "You will design, train, evaluate, and deploy scalable inference services with cross-functional teams."
)


def _write_sources_yaml(
    path: Path,
    *,
    jobspy_enabled: bool = True,
    resolve_redirects: bool = True,
    max_job_age_days: int | None = 30,
    delay_between_queries_sec: float = 0.0,
    queries: list[dict] | None = None,
) -> Path:
    if queries is None:
        queries = [
            {
                "name": "canada_ml_ai",
                "enabled": True,
                "sites": ["indeed", "linkedin"],
                "search_term": "Machine Learning Engineer",
                "location": "Canada",
                "country_indeed": "Canada",
                "is_remote": False,
                "hours_old": 72,
                "results_wanted": 20,
                "linkedin_fetch_description": True,
            }
        ]
    payload = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": resolve_redirects,
            "max_job_age_days": max_job_age_days,
        },
        "ats_boards": [
            {
                "company": "Anthropic",
                "ats": "greenhouse",
                "slug": "anthropic",
                "enabled": True,
            }
        ],
        "jobspy_searches": {
            "enabled": jobspy_enabled,
            "delay_between_queries_sec": delay_between_queries_sec,
            "queries": queries,
        },
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def test_jobspy_prefers_direct_url_resolves_redirect_and_formats_raw_text(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml")
    db_path = tmp_path / "jobs.db"

    recent_date = (datetime.now(timezone.utc) - timedelta(days=2)).date()
    very_long_desc = (LONG_DESC + " ") * 50  # > 7000 chars should be preserved in raw_text

    df = pd.DataFrame(
        [
            {
                "id": "in-9911",
                "site": "indeed",
                "title": "Machine Learning Engineer",
                "company": "Acme AI",
                "location": "Toronto, ON, Canada",
                "job_url": "https://ca.indeed.com/viewjob?jk=9911",
                "job_url_direct": "https://indeed.com/rc/clk?jk=9911&from=serp",
                "is_remote": False,
                "work_from_home_type": "Hybrid",
                "date_posted": recent_date,
                "job_type": "fulltime",
                "description": very_long_desc,
            }
        ]
    )

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df) as mock_scrape,
        patch(
            "resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url",
            return_value="https://boards.greenhouse.io/acmeai/jobs/424242",
        ) as mock_resolve,
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts == {
        "fetched": 1,
        "inserted": 1,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }
    mock_scrape.assert_called_once()
    mock_resolve.assert_called_once_with(
        "https://indeed.com/rc/clk?jk=9911&from=serp",
        timeout=15,
    )

    jobs = db.fetch_all_jobs(db_path)
    assert len(jobs) == 1
    job = jobs[0]
    assert job["company"] == "Acme AI"
    assert job["role"] == "Machine Learning Engineer"
    assert job["job_id"] == "in-9911"
    assert job["ats_type"] == "greenhouse"
    assert job["requires_login"] == 0
    assert job["source"] == "jobspy:canada_ml_ai"
    assert job["status"] == "DISCOVERED"
    assert job["canonical_url"] == "https://boards.greenhouse.io/acmeai/jobs/424242"
    assert job["apply_url"] == "https://boards.greenhouse.io/acmeai/jobs/424242"
    assert job["location"] == "Toronto, ON, Canada"
    assert job["workplace_type"] == "hybrid"

    header, body = job["raw_text"].split("\n\n", 1)
    assert header.splitlines() == [
        "Company: Acme AI",
        "Role: Machine Learning Engineer",
        "Job ID: in-9911",
        "Location: Toronto, ON, Canada",
        "Workplace: hybrid",
        "Source URL: https://boards.greenhouse.io/acmeai/jobs/424242",
    ]
    assert len(body) > 7000
    assert body == very_long_desc.strip()


def test_linkedin_easy_apply_when_direct_url_missing_or_nan(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml")
    db_path = tmp_path / "jobs.db"

    df = pd.DataFrame(
        [
            {
                "id": "li-101",
                "site": "linkedin",
                "title": "Applied AI Engineer",
                "company": "Beta Labs",
                "location": "Montreal, QC",
                "job_url": "https://www.linkedin.com/jobs/view/101/?trk=public_jobs",
                "job_url_direct": np.nan,
                "is_remote": True,
                "is_easy_apply": True,
                "work_from_home_type": pd.NA,
                "date_posted": None,
                "description": LONG_DESC,
            },
            {
                "id": "li-102",
                "site": "linkedin",
                "title": "MLOps Engineer",
                "company": "Gamma Corp",
                "location": "Remote, Canada",
                "job_url": "https://www.linkedin.com/jobs/view/102/",
                "job_url_direct": "   ",
                "is_remote": np.nan,
                "work_from_home_type": "Remote",
                "date_posted": pd.NaT,
                "description": LONG_DESC + " Extra MLOps details.",
            },
        ]
    )

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch("resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url") as mock_resolve,
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts["inserted"] == 2
    mock_resolve.assert_not_called()

    jobs = db.fetch_all_jobs(db_path)
    assert len(jobs) == 2
    by_id = {j["job_id"]: j for j in jobs}
    assert by_id["li-101"]["ats_type"] == "linkedin_easy_apply"
    assert by_id["li-102"]["ats_type"] == "linkedin_external"
    for job in jobs:
        assert job["requires_login"] == 1
        assert job["apply_url"] is None
        assert job["workplace_type"] == "remote"


def test_linkedin_empty_description_synthesized_when_fetch_disabled(tmp_path: Path):
    sources_path = _write_sources_yaml(
        tmp_path / "sources.yaml",
        queries=[
            {
                "name": "li_no_desc",
                "enabled": True,
                "sites": ["linkedin"],
                "search_term": "Data Engineer",
                "location": "Canada",
                "is_remote": False,
                "results_wanted": 10,
                "linkedin_fetch_description": False,
            }
        ],
    )
    db_path = tmp_path / "jobs.db"

    df = pd.DataFrame(
        [
            {
                "id": "li-201",
                "site": "linkedin",
                "title": "Data Engineer",
                "company": "Delta Co",
                "location": "Toronto, ON",
                "job_url": "https://www.linkedin.com/jobs/view/201/",
                "job_url_direct": np.nan,
                "is_remote": False,
                "is_easy_apply": False,
                "description": "",
            }
        ]
    )

    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts["inserted"] == 1
    assert counts["skipped_short"] == 0
    jobs = db.fetch_all_jobs(db_path)
    assert len(jobs) == 1
    assert jobs[0]["ats_type"] == "linkedin_external"
    assert "Data Engineer at Delta Co (Toronto, ON)" in jobs[0]["raw_text"]


def test_skips_short_nan_descriptions_stale_dates_and_missing_columns(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml", max_job_age_days=30)
    db_path = tmp_path / "jobs.db"

    stale_date = (datetime.now(timezone.utc) - timedelta(days=45)).date().isoformat()
    fresh_date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()

    # Deliberately omit optional columns like job_url_direct, work_from_home_type, id, job_type
    df = pd.DataFrame(
        [
            {
                "site": "indeed",
                "title": "Role Nan Desc",
                "company": "Co1",
                "location": "Ottawa, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=1",
                "date_posted": fresh_date,
                "description": np.nan,
            },
            {
                "site": "indeed",
                "title": "Role Pandas NA Desc",
                "company": "Co2",
                "location": "Ottawa, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=2",
                "date_posted": fresh_date,
                "description": pd.NA,
            },
            {
                "site": "indeed",
                "title": "Role Short Desc",
                "company": "Co3",
                "location": "Ottawa, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=3",
                "date_posted": fresh_date,
                "description": "Too short",
            },
            {
                "site": "indeed",
                "title": "Role Stale",
                "company": "Co4",
                "location": "Ottawa, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=4",
                "date_posted": stale_date,
                "description": LONG_DESC,
            },
            {
                "site": "indeed",
                "title": "Role Valid",
                "company": "Co5",
                "location": "Vancouver, BC",
                "job_url": "https://ca.indeed.com/viewjob?jk=5",
                "date_posted": fresh_date,
                "description": LONG_DESC,
            },
        ]
    )

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch("resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url", side_effect=lambda u, **_: u),
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
            record_run=True,
        )

    assert counts == {
        "fetched": 5,
        "inserted": 1,
        "duplicates": 0,
        "skipped_short": 3,
        "skipped_stale": 1,
        "errors": 0,
    }
    jobs = db.fetch_all_jobs(db_path)
    assert len(jobs) == 1
    assert jobs[0]["role"] == "Role Valid"

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_path)
    assert len(runs) == 1
    assert runs[0]["source"] == "jobspy"
    assert runs[0]["fetched_count"] == 5
    assert runs[0]["inserted_count"] == 1
    assert "skipped_short=3" in (runs[0]["notes"] or "")
    assert "skipped_stale=1" in (runs[0]["notes"] or "")


def test_per_query_error_isolation_and_sleep_between_queries(tmp_path: Path):
    queries = [
        {
            "name": "q1_429",
            "enabled": True,
            "sites": ["indeed"],
            "search_term": "ML",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
        },
        {
            "name": "q2_bad_return",
            "enabled": True,
            "sites": ["indeed"],
            "search_term": "AI",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
        },
        {
            "name": "q3_ok",
            "enabled": True,
            "sites": ["linkedin"],
            "search_term": "Data Scientist",
            "location": "Toronto",
            "is_remote": False,
            "results_wanted": 10,
        },
    ]
    sources_path = _write_sources_yaml(
        tmp_path / "sources.yaml",
        delay_between_queries_sec=7.5,
        queries=queries,
    )
    db_path = tmp_path / "jobs.db"

    valid_df = pd.DataFrame(
        [
            {
                "id": "li-333",
                "site": "linkedin",
                "title": "Data Scientist",
                "company": "Delta",
                "location": "Toronto, ON",
                "job_url": "https://www.linkedin.com/jobs/view/333",
                "job_url_direct": "",
                "description": LONG_DESC,
            }
        ]
    )

    with (
        patch(
            "resume_agent.discovery.discover_jobspy.scrape_jobs",
            side_effect=[RuntimeError("HTTP 429 Too Many Requests"), {"bad": "type"}, valid_df],
        ),
        patch("resume_agent.discovery.discover_jobspy.time.sleep") as mock_sleep,
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts == {
        "fetched": 1,
        "inserted": 1,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 2,
    }
    # Slept between q1->q2 and q2->q3 (2 times, not after q3)
    assert mock_sleep.call_count == 2
    mock_sleep.assert_called_with(7.5)


def test_disabled_jobspy_and_case_insensitive_query_filter(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml", jobspy_enabled=False)
    db_path = tmp_path / "jobs.db"

    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs") as mock_scrape:
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )
    assert counts == {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }
    mock_scrape.assert_not_called()
    assert not db_path.exists()

    df = pd.DataFrame(
        [
            {
                "id": "in-55",
                "site": "indeed",
                "title": "AI Researcher",
                "company": "Epsilon",
                "location": "Toronto, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=55",
                "job_url_direct": "https://jobs.lever.co/epsilon/55",
                "description": LONG_DESC,
            }
        ]
    )
    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df):
        counts_filtered = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
            query_filter="CANADA_ML_AI",
            resolve_redirects_override=False,
        )
    assert counts_filtered["inserted"] == 1
    assert db.fetch_all_jobs(db_path)[0]["ats_type"] == "lever"


def test_cli_dry_run_does_not_create_db_or_write_rows(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml")
    db_path = tmp_path / "nonexistent_dir" / "jobs.db"

    df = pd.DataFrame(
        [
            {
                "id": "in-77",
                "site": "indeed",
                "title": "ML Engineer",
                "company": "Zeta",
                "location": "Waterloo, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=77",
                "job_url_direct": "https://jobs.ashbyhq.com/zeta/77",
                "description": LONG_DESC,
            },
            {
                "id": "in-77-dup",
                "site": "indeed",
                "title": "ML Engineer",
                "company": "Zeta",
                "location": "Waterloo, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=77",
                "job_url_direct": "https://jobs.ashbyhq.com/zeta/77?utm_source=indeed",
                "description": LONG_DESC,
            },
        ]
    )

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch("resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url") as mock_resolve,
    ):
        counts = discover_jobspy.main(
            [
                "--dry-run",
                "--no-resolve-redirects",
                "--sources-path",
                str(sources_path),
                "--db-path",
                str(db_path),
            ]
        )

    assert counts == {
        "fetched": 2,
        "inserted": 1,
        "duplicates": 1,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }
    assert not db_path.exists()
    assert not db_path.parent.exists()
    mock_resolve.assert_not_called()


def test_cross_board_soft_dedupe_backfills_blank_fields_without_overwriting_tailored(tmp_path: Path):
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml")
    db_path = tmp_path / "jobs.db"

    # Existing tailored job discovered via Greenhouse ATS with blank apply_url and location
    existing_id, inserted = db.upsert_job(
        raw_text="Company: Cohere\nRole: Machine Learning Engineer\n\n" + LONG_DESC,
        canonical_url="https://jobs.ashbyhq.com/cohere/abc-123",
        company="Cohere",
        role="Machine Learning Engineer",
        ats_type="ashby",
        source="ats_poller:cohere",
        status="DISCOVERED",
        apply_url=None,
        location=None,
        db_path=db_path,
    )
    assert inserted is True
    db.update_tailoring_result(
        existing_id,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong PyTorch & LLM match",
        tailored_tex_path="tailored_resumes/cohere_ml.tex",
        tailored_pdf_path="tailored_resumes/cohere_ml.pdf",
        db_path=db_path,
    )

    # JobSpy finds the same role on Indeed with a different URL + corporate suffix + location + apply_url
    df = pd.DataFrame(
        [
            {
                "id": "in-cohere-999",
                "site": "indeed",
                "title": "Machine Learning Engineer",
                "company": "Cohere Inc.",
                "location": "Toronto, ON",
                "job_url": "https://ca.indeed.com/viewjob?jk=cohere999",
                "job_url_direct": "https://jobs.ashbyhq.com/cohere/abc-123-indeed",
                "description": LONG_DESC,
            }
        ]
    )

    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
            resolve_redirects_override=False,
        )

    assert counts == {
        "fetched": 1,
        "inserted": 0,
        "duplicates": 1,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }

    all_jobs = db.fetch_all_jobs(db_path)
    assert len(all_jobs) == 1
    row = all_jobs[0]
    assert row["id"] == existing_id
    assert row["status"] == "TAILORED"
    assert row["fit_score"] == 9
    assert row["tailored_pdf_path"] == "tailored_resumes/cohere_ml.pdf"
    assert row["apply_url"] == "https://jobs.ashbyhq.com/cohere/abc-123-indeed"
    assert row["location"] == "Toronto, ON"
    assert row["last_seen_at"] is not None


def test_google_search_term_forwarded_and_omitted_when_blank(tmp_path: Path):
    queries = [
        {
            "name": "canada_ml_google",
            "enabled": True,
            "sites": ["google"],
            "search_term": "Machine Learning Engineer",
            "google_search_term": "  Machine Learning Engineer jobs Canada since last 3 days  ",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 15,
        },
        {
            "name": "indeed_only",
            "enabled": True,
            "sites": ["indeed"],
            "search_term": "AI Engineer",
            "google_search_term": None,
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
        },
    ]
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml", queries=queries)
    db_path = tmp_path / "jobs.db"

    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=pd.DataFrame()) as mock_scrape:
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts["errors"] == 0
    assert mock_scrape.call_count == 2

    first_kwargs = mock_scrape.call_args_list[0].kwargs
    assert first_kwargs["site_name"] == ["google"]
    assert first_kwargs["google_search_term"] == "Machine Learning Engineer jobs Canada since last 3 days"

    second_kwargs = mock_scrape.call_args_list[1].kwargs
    assert second_kwargs["site_name"] == ["indeed"]
    assert "google_search_term" not in second_kwargs

    blank_kwargs = discover_jobspy._build_scrape_kwargs(
        {
            "sites": ["google"],
            "search_term": "ML",
            "google_search_term": "   ",
            "is_remote": False,
            "results_wanted": 5,
        }
    )
    assert "google_search_term" not in blank_kwargs


def test_google_jobs_rows_resolve_direct_ats_and_custom_career_urls(tmp_path: Path):
    queries = [
        {
            "name": "canada_ml_google",
            "enabled": True,
            "sites": ["google"],
            "search_term": "Machine Learning Engineer",
            "google_search_term": "Machine Learning Engineer jobs Canada since last 3 days",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 20,
        }
    ]
    sources_path = _write_sources_yaml(tmp_path / "sources.yaml", queries=queries)
    db_path = tmp_path / "jobs.db"

    df = pd.DataFrame(
        [
            {
                "id": "gg-1",
                "site": "google",
                "title": "Machine Learning Engineer",
                "company": "CoolAI",
                "location": "Toronto, ON",
                "job_url": "https://www.google.com/search?ibp=htl;jobs#fpstate=tldetail",
                "job_url_direct": "https://jobs.ashbyhq.com/coolai/123?utm_source=google_jobs_apply",
                "is_remote": False,
                "description": LONG_DESC,
            },
            {
                "id": "gg-2",
                "site": "google",
                "title": "Applied ML Engineer",
                "company": "SmallCo",
                "location": "Montreal, QC",
                "job_url": "https://careers.smallco.ai/ml?trk=google",
                "job_url_direct": np.nan,
                "is_remote": False,
                "description": LONG_DESC + " Redirects to Greenhouse.",
            },
            {
                "id": "gg-3",
                "site": "google",
                "title": "AI Platform Engineer",
                "company": "DirectCo",
                "location": "Vancouver, BC",
                "job_url": "https://careers.directco.com/jobs/42?utm_medium=organic",
                "job_url_direct": "",
                "is_remote": True,
                "description": LONG_DESC + " Direct custom career site.",
            },
        ]
    )

    def _fake_resolve(url: str, timeout: int = 10) -> str:
        if "smallco.ai" in url:
            return "https://boards.greenhouse.io/smallco/jobs/789"
        return discover_jobspy.ats_classifier.normalize_url(url)

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch(
            "resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url",
            side_effect=_fake_resolve,
        ) as mock_resolve,
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts == {
        "fetched": 3,
        "inserted": 3,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }
    assert mock_resolve.call_count == 3

    jobs_by_id = {j["job_id"]: j for j in db.fetch_all_jobs(db_path)}
    assert jobs_by_id["gg-1"]["ats_type"] == "ashby"
    assert jobs_by_id["gg-1"]["canonical_url"] == "https://jobs.ashbyhq.com/coolai/123"
    assert jobs_by_id["gg-1"]["apply_url"] == "https://jobs.ashbyhq.com/coolai/123"
    assert jobs_by_id["gg-1"]["requires_login"] == 0

    assert jobs_by_id["gg-2"]["ats_type"] == "greenhouse"
    assert jobs_by_id["gg-2"]["canonical_url"] == "https://boards.greenhouse.io/smallco/jobs/789"
    assert jobs_by_id["gg-2"]["apply_url"] == "https://boards.greenhouse.io/smallco/jobs/789"
    assert jobs_by_id["gg-2"]["requires_login"] == 0

    assert jobs_by_id["gg-3"]["ats_type"] == "custom"
    assert jobs_by_id["gg-3"]["canonical_url"] == "https://careers.directco.com/jobs/42"
    assert jobs_by_id["gg-3"]["apply_url"] is None
    assert jobs_by_id["gg-3"]["workplace_type"] == "remote"


def test_concurrent_redirect_resolution_across_multi_site_query(tmp_path: Path):
    import threading

    sources_path = _write_sources_yaml(
        tmp_path / "sources.yaml",
        queries=[
            {
                "name": "multi_engine",
                "enabled": True,
                "sites": ["indeed", "google", "zip_recruiter", "glassdoor", "linkedin"],
                "search_term": "ML Engineer",
                "location": "Remote",
                "country_indeed": "USA",
                "is_remote": True,
                "hours_old": 72,
                "results_wanted": 20,
                "linkedin_fetch_description": False,
            }
        ],
    )
    db_path = tmp_path / "jobs.db"

    df = pd.DataFrame(
        [
            {
                "id": "m-1",
                "site": "indeed",
                "title": "ML Engineer",
                "company": "Alpha",
                "location": "Remote",
                "job_url": "https://www.indeed.com/rc/clk?jk=1",
                "job_url_direct": "",
                "description": LONG_DESC,
            },
            {
                "id": "m-2",
                "site": "zip_recruiter",
                "title": "AI Engineer",
                "company": "Beta",
                "location": "Remote",
                "job_url": "https://www.ziprecruiter.com/c/Beta/Job/2",
                "job_url_direct": "",
                "description": LONG_DESC,
            },
            {
                "id": "m-3",
                "site": "glassdoor",
                "title": "Data Scientist",
                "company": "Gamma",
                "location": "Remote",
                "job_url": "https://www.glassdoor.com/job-listing/3",
                "job_url_direct": "",
                "description": LONG_DESC,
            },
        ]
    )

    seen_threads: set[int] = set()

    def fake_resolve(url: str, timeout: int = 10) -> str:
        seen_threads.add(threading.get_ident())
        if "indeed.com" in url:
            return "https://apply.workable.com/alpha/j/W1/"
        if "ziprecruiter.com" in url:
            return "https://gamma.recruitee.com/o/ai-eng"
        return "https://ats.rippling.com/gamma/jobs/3"

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch(
            "resume_agent.discovery.discover_jobspy.ats_classifier.resolve_canonical_url",
            side_effect=fake_resolve,
        ) as mock_resolve,
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
            resolve_redirects_override=True,
        )

    assert counts["inserted"] == 3
    assert mock_resolve.call_count == 3
    by_id = {j["job_id"]: j for j in db.fetch_all_jobs(db_path)}
    assert by_id["m-1"]["ats_type"] == "workable"
    assert by_id["m-2"]["ats_type"] == "recruitee"
    assert by_id["m-3"]["ats_type"] == "rippling"


def test_proxies_passthrough_top_level_per_query_and_omitted_when_empty(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    sources_payload = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": False,
            "max_job_age_days": 30,
        },
        "ats_boards": [],
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 0.0,
            "proxies": ["http://top-proxy:8080"],
            "queries": [
                {
                    "name": "q_top_proxy",
                    "enabled": True,
                    "sites": ["indeed"],
                    "search_term": "ML Engineer",
                    "location": "Canada",
                    "is_remote": False,
                    "results_wanted": 5,
                },
                {
                    "name": "q_override_proxy",
                    "enabled": True,
                    "sites": ["indeed"],
                    "search_term": "AI Engineer",
                    "location": "Canada",
                    "is_remote": False,
                    "results_wanted": 5,
                    "proxies": ["http://query-proxy:9090"],
                },
            ],
        },
    }

    with (
        patch(
            "resume_agent.discovery.discover_jobspy.config_loader.load_sources",
            return_value=sources_payload,
        ),
        patch(
            "resume_agent.discovery.discover_jobspy.scrape_jobs",
            return_value=pd.DataFrame(),
        ) as mock_scrape,
    ):
        counts = discover_jobspy.run_jobspy_discovery(db_path=db_path)

    assert counts["errors"] == 0
    assert mock_scrape.call_count == 2
    assert mock_scrape.call_args_list[0].kwargs["proxies"] == ["http://top-proxy:8080"]
    assert mock_scrape.call_args_list[1].kwargs["proxies"] == ["http://query-proxy:9090"]

    # When proxies are empty/None, "proxies" must be omitted from scrape_jobs kwargs
    no_proxy_kwargs = discover_jobspy._build_scrape_kwargs(
        {
            "sites": ["indeed"],
            "search_term": "ML",
            "is_remote": False,
            "results_wanted": 5,
        },
        proxies=discover_jobspy._resolve_effective_proxies({}, {"proxies": []}),
    )
    assert "proxies" not in no_proxy_kwargs


def test_linkedin_429_log_suppression_circuit_breaker_and_ddgs_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    import logging

    db_path = tmp_path / "jobs.db"
    queries = [
        {
            "name": "q1",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "ML Engineer",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
            "linkedin_fetch_description": True,
        },
        {
            "name": "q2",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "AI Engineer",
            "location": "Toronto",
            "is_remote": False,
            "results_wanted": 10,
            "linkedin_fetch_description": True,
        },
        {
            "name": "q3",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "Data Scientist",
            "location": "Remote",
            "is_remote": True,
            "results_wanted": 10,
            "linkedin_fetch_description": True,
        },
    ]
    sources_payload = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": False,
            "max_job_age_days": 30,
        },
        "ats_boards": [],
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 0.0,
            "linkedin_delay_sec": 45.0,
            "linkedin_jitter_sec": 10.0,
            "linkedin_circuit_breaker": True,
            "linkedin_search_fallback": True,
            "queries": queries,
        },
    }

    def fake_scrape(**kwargs):
        sites = kwargs["site_name"]
        term = kwargs["search_term"]
        if "linkedin" in sites:
            # Simulate jobspy.linkedin emitting raw 429 error log
            logging.getLogger("jobspy.linkedin").error(
                "response status code 429 (blocked: use a proxy)"
            )
            # Indeed still returns a row for q1, LinkedIn returns nothing
            return pd.DataFrame(
                [
                    {
                        "id": f"in-{term}",
                        "site": "indeed",
                        "title": term,
                        "company": "IndeedCo",
                        "location": "Toronto, ON",
                        "job_url": f"https://ca.indeed.com/viewjob?jk={term.replace(' ', '')}",
                        "job_url_direct": "",
                        "description": LONG_DESC,
                    }
                ]
            )
        return pd.DataFrame(
            [
                {
                    "id": f"in-{term}",
                    "site": "indeed",
                    "title": term,
                    "company": "IndeedCo",
                    "location": "Toronto, ON",
                    "job_url": f"https://ca.indeed.com/viewjob?jk={term.replace(' ', '')}",
                    "job_url_direct": "",
                    "description": LONG_DESC,
                }
            ]
        )

    def fake_ddgs(**kwargs):
        term = kwargs["search_term"]
        slug = term.lower().replace(" ", "-")
        return [
            {
                "id": f"ddgs-{slug}",
                "site": "linkedin",
                "title": term,
                "company": "LinkedInFallbackCo",
                "location": kwargs["location"] or "Canada",
                "job_url": f"https://www.linkedin.com/jobs/view/{slug}",
                "job_url_direct": "",
                "is_remote": kwargs["is_remote"],
                "description": "Short DDGS snippet.",
                "_from_ddgs_fallback": True,
            }
        ]

    with (
        caplog.at_level(logging.WARNING),
        patch(
            "resume_agent.discovery.discover_jobspy.config_loader.load_sources",
            return_value=sources_payload,
        ),
        patch(
            "resume_agent.discovery.discover_jobspy.scrape_jobs",
            side_effect=fake_scrape,
        ) as mock_scrape,
        patch.object(
            discover_jobspy,
            "_call_ddgs_linkedin_fallback",
            side_effect=fake_ddgs,
        ) as mock_ddgs,
    ):
        counts = discover_jobspy.run_jobspy_discovery(db_path=db_path)

    # Raw jobspy.linkedin 429 error must be suppressed; discover_jobspy warning must appear
    assert not any("blocked: use a proxy" in rec.getMessage() for rec in caplog.records)
    assert any(
        rec.name == discover_jobspy.logger.name and "429" in rec.getMessage()
        for rec in caplog.records
    )

    # Q1 called combined ["indeed", "linkedin"]; Q2 & Q3 called ["indeed"] only
    assert mock_scrape.call_count == 3
    assert mock_scrape.call_args_list[0].kwargs["site_name"] == ["indeed", "linkedin"]
    assert mock_scrape.call_args_list[1].kwargs["site_name"] == ["indeed"]
    assert mock_scrape.call_args_list[2].kwargs["site_name"] == ["indeed"]

    # DDGS fallback ran for all 3 queries and short-snippet LinkedIn rows were NOT dropped
    assert mock_ddgs.call_count == 3
    assert counts["skipped_short"] == 0
    assert counts["inserted"] == 6
    assert counts["errors"] == 0

    jobs = db.fetch_all_jobs(db_path)
    assert len(jobs) == 6
    li_jobs = [j for j in jobs if j["company"] == "LinkedInFallbackCo"]
    assert len(li_jobs) == 3


def test_linkedin_pacing_splits_subsequent_queries_and_sleeps(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    queries = [
        {
            "name": "q1",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "ML Engineer",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
        },
        {
            "name": "q2",
            "enabled": True,
            "sites": ["indeed", "linkedin"],
            "search_term": "AI Engineer",
            "location": "Canada",
            "is_remote": False,
            "results_wanted": 10,
        },
    ]
    sources_payload = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": False,
            "max_job_age_days": 30,
        },
        "ats_boards": [],
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 0.0,
            "linkedin_delay_sec": 45.0,
            "linkedin_jitter_sec": 10.0,
            "linkedin_circuit_breaker": True,
            "linkedin_search_fallback": True,
            "queries": queries,
        },
    }

    sleep_calls: list[float] = []
    # Monotonic returns 100.0 after Q1 LinkedIn call, then 100.0 before Q2 LinkedIn sleep,
    # so elapsed=0.0 and remaining is full [45.0, 55.0].
    mono_values = iter([100.0, 100.0, 150.0])

    with (
        patch(
            "resume_agent.discovery.discover_jobspy.config_loader.load_sources",
            return_value=sources_payload,
        ),
        patch(
            "resume_agent.discovery.discover_jobspy.scrape_jobs",
            return_value=pd.DataFrame(),
        ) as mock_scrape,
        patch(
            "resume_agent.discovery.discover_jobspy.time.sleep",
            side_effect=lambda s: sleep_calls.append(s),
        ),
        patch(
            "resume_agent.discovery.discover_jobspy.time.monotonic",
            side_effect=lambda: next(mono_values),
        ),
    ):
        counts = discover_jobspy.run_jobspy_discovery(db_path=db_path)

    assert counts["errors"] == 0
    # Q1: combined ["indeed", "linkedin"]; Q2: ["indeed"] immediately, sleep [45, 55], then ["linkedin"]
    assert mock_scrape.call_count == 3
    assert mock_scrape.call_args_list[0].kwargs["site_name"] == ["indeed", "linkedin"]
    assert mock_scrape.call_args_list[1].kwargs["site_name"] == ["indeed"]
    assert mock_scrape.call_args_list[2].kwargs["site_name"] == ["linkedin"]

    assert len(sleep_calls) == 1
    assert 45.0 <= sleep_calls[0] <= 55.0


def test_end_to_end_real_sources_yaml_and_real_ddgs_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    import logging
    from resume_agent.discovery import linkedin_search_fallback as lsf

    db_path = tmp_path / "jobs.db"
    sources_path = tmp_path / "sources.yaml"
    sources_payload = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": 0.1,
            "resolve_aggregator_redirects": False,
            "max_job_age_days": 30,
        },
        "ats_boards": [
            {
                "company": "Example",
                "ats": "greenhouse",
                "slug": "example",
                "enabled": False,
            }
        ],
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 0.0,
            "proxies": ["127.0.0.1:8080"],
            "linkedin_delay_sec": 45,
            "linkedin_jitter_sec": 10,
            "linkedin_circuit_breaker": True,
            "linkedin_search_fallback": True,
            "linkedin_fallback_backends": ["yahoo", "bing"],
            "queries": [
                {
                    "name": "q1_ml",
                    "enabled": True,
                    "sites": ["indeed", "linkedin"],
                    "search_term": "ML Engineer",
                    "location": "Toronto, ON",
                    "is_remote": False,
                    "results_wanted": 5,
                    "linkedin_fetch_description": True,
                },
                {
                    "name": "q2_ai",
                    "enabled": True,
                    "sites": ["indeed", "linkedin"],
                    "search_term": "AI Engineer",
                    "location": "Remote",
                    "is_remote": True,
                    "results_wanted": 5,
                    "linkedin_fetch_description": True,
                    "linkedin_search_fallback": None,
                },
            ],
        },
    }
    sources_path.write_text(yaml.safe_dump(sources_payload, sort_keys=False), encoding="utf-8")

    ddgs_inits: list[dict] = []
    ddgs_calls: list[tuple[str, str | None]] = []

    class _FakeDDGS:
        def __init__(self, **kwargs):
            ddgs_inits.append(kwargs)

        def text(self, query: str, **kwargs):
            backend = kwargs.get("backend")
            ddgs_calls.append((query, backend))
            if "ML Engineer" in query:
                return [
                    {
                        "href": "https://ca.linkedin.com/jobs/view/ml-engineer-4100000001?trk=1",
                        "title": "Acme AI hiring ML Engineer in Toronto, ON | LinkedIn",
                        "body": "Short snippet.",
                    }
                ]
            return [
                {
                    "href": "https://www.linkedin.com/jobs/view/4100000002",
                    "title": "Beta Labs hiring AI Engineer | LinkedIn",
                    "body": "Remote role.",
                }
            ]

    def fake_scrape(**kwargs):
        term = kwargs["search_term"]
        if "linkedin" in kwargs["site_name"]:
            logging.getLogger("jobspy.linkedin").error(
                "response status code 429 (blocked: use a proxy)"
            )
        return pd.DataFrame(
            [
                {
                    "id": f"in-{term}",
                    "site": "indeed",
                    "title": term,
                    "company": "IndeedCo",
                    "location": "Toronto, ON",
                    "job_url": f"https://ca.indeed.com/viewjob?jk={term.replace(' ', '')}",
                    "job_url_direct": "",
                    "description": LONG_DESC,
                }
            ]
        )

    with (
        caplog.at_level(logging.WARNING),
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", side_effect=fake_scrape) as mock_scrape,
        patch.object(lsf, "DDGS", _FakeDDGS),
    ):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert not any("blocked: use a proxy" in rec.getMessage() for rec in caplog.records)
    assert any(
        rec.name == discover_jobspy.logger.name and "429" in rec.getMessage()
        for rec in caplog.records
    )

    assert mock_scrape.call_count == 2
    assert mock_scrape.call_args_list[0].kwargs["site_name"] == ["indeed", "linkedin"]
    assert mock_scrape.call_args_list[0].kwargs["proxies"] == ["127.0.0.1:8080"]
    assert mock_scrape.call_args_list[1].kwargs["site_name"] == ["indeed"]
    assert mock_scrape.call_args_list[1].kwargs["proxies"] == ["127.0.0.1:8080"]

    assert len(ddgs_inits) == 2
    assert all(init == {"proxy": "http://127.0.0.1:8080", "timeout": 15} for init in ddgs_inits)
    assert len(ddgs_calls) == 2
    assert all(backend == "yahoo" for _, backend in ddgs_calls)

    assert counts["errors"] == 0
    assert counts["skipped_short"] == 0
    assert counts["inserted"] == 4

    jobs = db.fetch_all_jobs(db_path)
    urls = {j["canonical_url"] for j in jobs}
    assert "https://www.linkedin.com/jobs/view/4100000001" in urls
    assert "https://www.linkedin.com/jobs/view/4100000002" in urls


def test_linkedin_unknown_company_recovered_from_snippet_and_url_slug(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    rows = [
        {
            "site": "linkedin",
            "title": "Senior ML...",
            "company": "Unknown",
            "location": "Toronto, ON",
            "job_url": "https://www.linkedin.com/jobs/view/900111222",
            "job_url_direct": "",
            "description": "Apply for Senior ML Engineer at Horizon AI in Toronto, ON. Build ML systems at scale with Python and PyTorch.",
            "id": "900111222",
        },
        {
            "site": "linkedin",
            "title": "Staff AI Engineer",
            "company": "",
            "location": "Remote",
            "job_url": "https://www.linkedin.com/jobs/view/staff-ai-engineer-at-neural-forge-900333444",
            "job_url_direct": "",
            "description": "Short desc",
            "id": "900333444",
        },
    ]

    sources_path = tmp_path / "sources.yaml"
    sources_path.write_text(
        yaml.safe_dump(
            {
                "settings": {
                    "request_timeout_sec": 10,
                    "ats_delay_sec": 0,
                    "resolve_aggregator_redirects": False,
                    "max_job_age_days": 30,
                },
                "ats_boards": [
                    {
                        "company": "Dummy",
                        "ats": "greenhouse",
                        "slug": "dummy",
                        "enabled": False,
                    }
                ],
                "jobspy_searches": {
                    "enabled": True,
                    "delay_between_queries_sec": 0,
                    "queries": [
                        {
                            "name": "li",
                            "enabled": True,
                            "sites": ["linkedin"],
                            "search_term": "AI",
                            "location": "Toronto, ON",
                            "is_remote": False,
                            "results_wanted": 10,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    with patch.object(discover_jobspy, "scrape_jobs", return_value=pd.DataFrame(rows)):
        counts = discover_jobspy.run_jobspy_discovery(
            sources_path=sources_path,
            db_path=db_path,
        )

    assert counts["inserted"] == 2
    jobs = {j["job_id"]: j for j in db.fetch_all_jobs(db_path)}
    assert jobs["900111222"]["company"] == "Horizon AI"
    assert jobs["900111222"]["role"] == "Senior ML Engineer"
    assert "Company: Horizon AI" in jobs["900111222"]["raw_text"]
    assert jobs["900333444"]["company"] == "Neural Forge"
    assert "Company: Neural Forge" in jobs["900333444"]["raw_text"]
