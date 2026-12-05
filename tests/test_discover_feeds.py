import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from resume_agent.core import db
from resume_agent.discovery import discover_feeds, prefilter


class _FakeResponse:
    def __init__(self, payload=None, *, status_code: int = 200, url: str = ""):
        self._payload = payload
        self.status_code = status_code
        self.url = url

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _recent_iso(days_ago: int = 1) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(microsecond=0).isoformat()


def _write_sources(
    path: Path,
    *,
    public_feeds: dict | None = None,
    api_aggregators: dict | None = None,
    resolve_redirects: bool = False,
    max_job_age_days: int | None = 30,
) -> Path:
    data: dict = {
        "settings": {
            "request_timeout_sec": 10,
            "ats_delay_sec": 0,
            "resolve_aggregator_redirects": resolve_redirects,
            "max_job_age_days": max_job_age_days,
        },
        "ats_boards": [
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": True}
        ],
        "jobspy_searches": {
            "enabled": False,
            "delay_between_queries_sec": 0,
            "queries": [],
        },
    }
    if public_feeds is not None:
        data["public_feeds"] = public_feeds
    if api_aggregators is not None:
        data["api_aggregators"] = api_aggregators
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def test_public_feeds_himalayas_remotive_jobicy_and_geo_locked_remote(tmp_path: Path, monkeypatch):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        public_feeds={
            "enabled": True,
            "delay_between_requests_sec": 0,
            "himalayas": {
                "enabled": True,
                "queries": ["machine learning"],
                "country": "CA",
                "worldwide_only": False,
                "seniority": ["Mid-level"],
                "limit": 20,
                "max_pages": 1,
                "api_key_env": "TEST_HIMALAYAS_TOKEN",
            },
            "remotive": {
                "enabled": True,
                "searches": ["python"],
                "category": "software-dev",
                "limit": 20,
            },
            "jobicy": {
                "enabled": True,
                "tags": ["pytorch"],
                "geo": "canada",
                "industry": "engineering",
                "count": 10,
            },
        },
    )
    db_file = tmp_path / "jobs.db"
    monkeypatch.setenv("TEST_HIMALAYAS_TOKEN", "secret-himalayas-token-value")

    recent = _recent_iso(2)
    stale = _recent_iso(45)
    calls: list[tuple[str, dict]] = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.startswith("https://himalayas.app/jobs/api/search"):
            assert kwargs["headers"]["Authorization"] == "Bearer secret-himalayas-token-value"
            return _FakeResponse(
                {
                    "jobs": [
                        {
                            "id": "him-1",
                            "title": "ML Engineer",
                            "companyName": "GeoLockedCo",
                            "guid": "https://himalayas.app/jobs/him-1",
                            "applicationLink": "https://boards.greenhouse.io/geolocked/jobs/555?gh_src=him",
                            "locationRestrictions": ["United States"],
                            "pubDate": recent,
                            "description": "<p>Python and PyTorch ML role.</p>",
                        },
                        {
                            "id": "him-2",
                            "title": "AI Engineer",
                            "companyName": "BlockedFirm",
                            "guid": "https://himalayas.app/jobs/him-2",
                            "locationRestrictions": [],
                            "pubDate": recent,
                            "description": "<p>Should be blocked.</p>",
                        },
                        {
                            "id": "him-3",
                            "title": "Old ML Role",
                            "companyName": "AncientCo",
                            "guid": "https://himalayas.app/jobs/him-3",
                            "locationRestrictions": [],
                            "pubDate": stale,
                            "description": "<p>Too old.</p>",
                        },
                    ]
                }
            )
        if url.startswith("https://remotive.com/api/remote-jobs"):
            return _FakeResponse(
                {
                    "jobs": [
                        {
                            "id": 201,
                            "title": "Python Backend Engineer",
                            "company_name": "RemCo",
                            "candidate_required_location": "Canada, USA",
                            "url": "https://jobs.lever.co/remco/201",
                            "publication_date": recent,
                            "description": "<p>Build distributed Python services.</p>",
                        }
                    ]
                }
            )
        if url.startswith("https://jobicy.com/api/v2/remote-jobs"):
            return _FakeResponse(
                {
                    "jobs": [
                        {
                            "id": 301,
                            "jobTitle": "PyTorch &amp; Research Engineer",
                            "companyName": "JobicyLabs",
                            "jobGeo": "Canada",
                            "url": "https://jobicy.com/jobs/301",
                            "pubDate": recent,
                            "jobDescription": "<p>Train models with PyTorch.</p>",
                        }
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("resume_agent.discovery.discover_feeds.requests.get", side_effect=fake_get):
        stats = discover_feeds.run_feeds_discovery(
            sources_path=sources,
            db_path=db_file,
            run_feeds=True,
            run_apis=False,
            blocked_companies=["BlockedFirm"],
        )

    assert stats == {
        "fetched": 5,
        "inserted": 3,
        "duplicates": 0,
        "skipped_stale": 1,
        "skipped_blocked": 1,
        "errors": 0,
    }

    jobs = {j["company"]: j for j in db.fetch_all_jobs(db_file)}
    assert set(jobs.keys()) == {"GeoLockedCo", "RemCo", "JobicyLabs"}

    # Himalayas job preserved Greenhouse ATS URL & locationRestrictions for prefilter geo-lock checks
    geo_job = jobs["GeoLockedCo"]
    assert geo_job["ats_type"] == "greenhouse"
    assert geo_job["canonical_url"] == "https://boards.greenhouse.io/geolocked/jobs/555"
    assert geo_job["workplace_type"] == "remote"
    assert geo_job["location"] == "United States"
    assert geo_job["source"] == "feed:himalayas"

    # Confirm prefilter rejects US-only geo-locked remote job when candidate is Canada-only
    ca_profile = {
        "title_include": ["ml engineer"],
        "title_exclude": [],
        "keywords_any": ["python", "pytorch"],
        "min_keyword_matches": 1,
        "keywords_exclude": [],
        "max_years_experience": 5,
        "allowed_locations": ["Canada", "Remote"],
        "disallowed_locations": [],
        "blocked_companies": [],
        "preferred_companies": [],
        "enforce_degree_match": False,
        "min_resume_match_score": None,
    }
    status, reason = prefilter.evaluate_job(geo_job, ca_profile)
    assert status == "REJECTED_RULES"
    assert "geo-locked remote" in reason.lower()

    assert jobs["RemCo"]["ats_type"] == "lever"
    assert jobs["RemCo"]["source"] == "feed:remotive"
    assert jobs["JobicyLabs"]["role"] == "PyTorch & Research Engineer"
    assert jobs["JobicyLabs"]["source"] == "feed:jobicy"

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    assert runs[0]["source"] == "public_feeds"
    assert runs[0]["inserted_count"] == 3


def test_api_aggregators_missing_credentials_skip_gracefully_and_never_log_secrets(
    tmp_path: Path, monkeypatch, caplog
):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        api_aggregators={
            "enabled": True,
            "delay_between_requests_sec": 0,
            "adzuna": {
                "enabled": True,
                "app_id_env": "TEST_MISSING_ADZUNA_ID",
                "app_key_env": "TEST_MISSING_ADZUNA_KEY",
                "queries": [{"name": "ca_ml", "country": "ca", "what": "ml engineer"}],
            },
            "jsearch": {
                "enabled": True,
                "api_key_env": "TEST_MISSING_JSEARCH_KEY",
                "queries": [{"name": "js_ml", "query": "ML Engineer Canada"}],
            },
        },
    )
    db_file = tmp_path / "jobs.db"
    monkeypatch.delenv("TEST_MISSING_ADZUNA_ID", raising=False)
    monkeypatch.delenv("TEST_MISSING_ADZUNA_KEY", raising=False)
    monkeypatch.delenv("TEST_MISSING_JSEARCH_KEY", raising=False)

    with (
        caplog.at_level(logging.WARNING),
        patch("resume_agent.discovery.discover_feeds.requests.get") as mock_get,
    ):
        stats = discover_feeds.run_feeds_discovery(
            sources_path=sources,
            db_path=db_file,
            run_feeds=False,
            run_apis=True,
        )

    mock_get.assert_not_called()
    assert stats["errors"] == 0
    assert stats["fetched"] == 0
    assert "TEST_MISSING_ADZUNA_ID" in caplog.text
    assert "TEST_MISSING_JSEARCH_KEY" in caplog.text


def test_api_aggregators_adzuna_jsearch_redirects_soft_dedupe_and_dry_run(
    tmp_path: Path, monkeypatch, caplog
):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        resolve_redirects=True,
        api_aggregators={
            "enabled": True,
            "delay_between_requests_sec": 0,
            "adzuna": {
                "enabled": True,
                "app_id_env": "TEST_ADZUNA_ID",
                "app_key_env": "TEST_ADZUNA_KEY",
                "queries": [
                    {
                        "name": "ca_ml",
                        "country": "ca",
                        "what": "machine learning",
                        "max_days_old": 14,
                    },
                    {
                        "name": "us_ml",
                        "country": "us",
                        "what": "machine learning",
                        "max_days_old": 14,
                    },
                ],
            },
            "jsearch": {
                "enabled": True,
                "api_key_env": "TEST_JSEARCH_KEY",
                "queries": [{"name": "na_ml", "query": "ML Engineer", "remote_jobs_only": True}],
            },
        },
    )
    db_file = tmp_path / "jobs.db"
    monkeypatch.setenv("TEST_ADZUNA_ID", "super-secret-id-999")
    monkeypatch.setenv("TEST_ADZUNA_KEY", "super-secret-key-888")
    monkeypatch.setenv("TEST_JSEARCH_KEY", "super-secret-rapid-777")

    recent = _recent_iso(1)

    def fake_get(url, **kwargs):
        if "/jobs/ca/search/1" in url:
            assert kwargs["params"]["max_days_old"] == 14
            return _FakeResponse(
                {
                    "results": [
                        {
                            "id": "az-ca-1",
                            "title": "ML Engineer",
                            "company": {"display_name": "MapleLabs"},
                            "location": {"display_name": "Toronto, Ontario"},
                            "redirect_url": "https://www.adzuna.ca/land/ad/111",
                            "created": recent,
                            "description": "<p>Python PyTorch pipelines.</p>",
                        }
                    ]
                }
            )
        if "/jobs/us/search/1" in url:
            return _FakeResponse({"results": []})
        if url == "https://jsearch.p.rapidapi.com/search":
            assert kwargs["headers"]["X-RapidAPI-Key"] == "super-secret-rapid-777"
            return _FakeResponse(
                {
                    "data": [
                        {
                            # Same company/role/location as Adzuna -> soft dedupe merges it!
                            "job_id": "js-1",
                            "job_title": "ML Engineer",
                            "employer_name": "MapleLabs",
                            "job_city": "Toronto",
                            "job_state": "Ontario",
                            "job_country": "CA",
                            "job_is_remote": False,
                            "job_apply_link": "https://jobs.ashbyhq.com/maplelabs/ml-eng",
                            "job_posted_at_datetime_utc": recent,
                            "job_description": "Python PyTorch pipelines.",
                        },
                        {
                            "job_id": "js-2",
                            "job_title": "AI Researcher",
                            "employer_name": "PinpointAI",
                            "job_city": "Montreal",
                            "job_state": "QC",
                            "job_country": "Canada",
                            "job_is_remote": True,
                            "job_apply_link": "https://pinpointai.pinpointhq.com/en/postings/42",
                            "job_posted_at_datetime_utc": recent,
                            "job_description": "Remote AI research.",
                        },
                    ]
                }
            )
        if "adzuna.ca/land/ad/111" in url:
            return _FakeResponse(
                url="https://jobs.ashbyhq.com/maplelabs/ml-eng?utm_source=adzuna",
                status_code=200,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        caplog.at_level(logging.INFO),
        patch("resume_agent.discovery.discover_feeds.requests.get", side_effect=fake_get),
    ):
        dry_stats = discover_feeds.run_feeds_discovery(
            sources_path=sources,
            db_path=db_file,
            run_feeds=False,
            run_apis=True,
            dry_run=True,
        )
        assert not db_file.exists()
        assert dry_stats["fetched"] == 3
        assert dry_stats["inserted"] == 2  # same canonical_url deduped in dry-run

        live_stats = discover_feeds.run_feeds_discovery(
            sources_path=sources,
            db_path=db_file,
            run_feeds=False,
            run_apis=True,
            dry_run=False,
        )

    assert live_stats["fetched"] == 3
    assert live_stats["inserted"] == 2
    assert live_stats["duplicates"] == 1
    assert live_stats["errors"] == 0

    all_jobs = {j["company"]: j for j in db.fetch_all_jobs(db_file)}
    assert all_jobs["MapleLabs"]["ats_type"] == "ashby"
    assert all_jobs["MapleLabs"]["source"] == "api:adzuna:ca_ml"
    assert all_jobs["PinpointAI"]["ats_type"] == "pinpoint"
    assert all_jobs["PinpointAI"]["source"] == "api:jsearch:na_ml"
    assert all_jobs["PinpointAI"]["workplace_type"] == "remote"

    # Secrets must never appear in logs
    assert "super-secret-id-999" not in caplog.text
    assert "super-secret-key-888" not in caplog.text
    assert "super-secret-rapid-777" not in caplog.text


def test_extract_himalayas_location_joins_multiple_restrictions_with_semicolon():
    item = {
        "locationRestrictions": [
            "United States",
            {"name": "Canada"},
            {"countryName": "United Kingdom"},
            "United States",
        ]
    }
    assert discover_feeds._extract_himalayas_location(item) == "United States; Canada; United Kingdom"
