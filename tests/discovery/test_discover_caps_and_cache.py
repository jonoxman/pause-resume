from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import textwrap
from unittest.mock import patch

import pandas as pd
import pytest

from resume_agent.core import config_loader, db
from resume_agent.discovery import discover, discover_ats, discover_feeds, discover_jobspy
from resume_agent.discovery.ingested_cache import DiscoveryBudget, IngestedJobsCache
from resume_agent.ops import maintenance, reset_data


def _write_yaml(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


def test_settings_pipeline_caps_and_cache_ttl_validation(tmp_path: Path):
    base = config_loader.validate_settings_data({})
    assert base["pipeline"]["discover_max_new_jobs"] is None
    assert base["pipeline"]["discover_max_runtime_sec"] is None
    assert base["pipeline"]["ingested_cache_ttl_days"] == 14

    custom = config_loader.validate_settings_data(
        {
            "pipeline": {
                "discover_max_new_jobs": 25,
                "discover_max_runtime_sec": 120.5,
                "ingested_cache_ttl_days": 0,
            }
        }
    )
    assert custom["pipeline"]["discover_max_new_jobs"] == 25
    assert custom["pipeline"]["discover_max_runtime_sec"] == 120.5
    assert custom["pipeline"]["ingested_cache_ttl_days"] == 0

    for bad_pipe in (
        {"discover_max_new_jobs": 0},
        {"discover_max_new_jobs": True},
        {"discover_max_runtime_sec": 0},
        {"discover_max_runtime_sec": -5},
        {"ingested_cache_ttl_days": -1},
        {"ingested_cache_ttl_days": True},
    ):
        with pytest.raises(config_loader.ConfigValidationError):
            config_loader.validate_settings_data({"pipeline": bad_pipe})


def test_ingested_cache_ttl_atomic_save_clear_and_seed(tmp_path: Path):
    cache_file = tmp_path / "ingested_jobs_cache.json"
    db_file = tmp_path / "jobs.db"
    db.init_db(db_file)
    db.upsert_job(
        raw_text="Seeded job",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="SWE",
        source="ats:greenhouse:acme",
        db_path=db_file,
    )

    # Seed from DB when cache file does not exist yet
    cache = IngestedJobsCache(cache_file, ttl_days=14)
    seeded = cache.seed_from_db(db_file)
    assert seeded == 1
    assert cache_file.exists()
    assert cache.contains("https://boards.greenhouse.io/acme/jobs/1/?utm_source=test")

    # Seeding again when cache file already exists is a no-op
    db.upsert_job(
        raw_text="Second job",
        canonical_url="https://boards.greenhouse.io/acme/jobs/2",
        company="Acme",
        role="MLE",
        source="ats:greenhouse:acme",
        db_path=db_file,
    )
    assert cache.seed_from_db(db_file) == 0

    # Expired entries are pruned on load
    old_ts = (datetime.now(timezone.utc) - timedelta(days=20)).replace(microsecond=0).isoformat()
    fresh_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    cache_file.write_text(
        json.dumps(
            {
                "https://boards.greenhouse.io/acme/jobs/old": old_ts,
                "https://boards.greenhouse.io/acme/jobs/fresh": fresh_ts,
            }
        ),
        encoding="utf-8",
    )
    reloaded = IngestedJobsCache(cache_file, ttl_days=14)
    assert reloaded.last_pruned_count == 1
    assert not reloaded.contains("https://boards.greenhouse.io/acme/jobs/old")
    assert reloaded.contains("https://boards.greenhouse.io/acme/jobs/fresh")

    reloaded.clear()
    assert not cache_file.exists()
    assert len(reloaded) == 0

    # Disabled cache (ttl_days <= 0) is a no-op
    disabled = IngestedJobsCache(cache_file, ttl_days=0)
    assert not disabled.enabled
    disabled.add("https://boards.greenhouse.io/acme/jobs/3")
    disabled.save()
    assert not disabled.contains("https://boards.greenhouse.io/acme/jobs/3")
    assert not cache_file.exists()


def test_discovery_budget_ignores_duplicates_and_tracks_runtime():
    budget = DiscoveryBudget(max_new_jobs=2, max_runtime_sec=60.0)
    assert not budget.should_stop()
    assert not budget.record_inserted(1)
    assert budget.new_jobs_count == 1
    assert not budget.should_stop()
    assert budget.record_inserted(1)
    assert budget.stopped_reason == "max_new_jobs"
    assert budget.should_stop()

    rt_budget = DiscoveryBudget(max_new_jobs=None, max_runtime_sec=0.01)
    import time

    time.sleep(0.05)
    assert rt_budget.should_stop()
    assert rt_budget.stopped_reason == "max_runtime_sec"


def test_discover_ats_skips_cached_detail_fetch_and_caps_only_new_jobs(tmp_path: Path):
    sources = _write_yaml(
        tmp_path / "sources.yaml",
        """
        settings:
          request_timeout_sec: 5
          ats_delay_sec: 0
          ats_max_workers: 1
          resolve_aggregator_redirects: false
          max_job_age_days: 30
          workday_max_jobs: 20
        ats_boards:
          - company: "BreezyCo"
            ats: "breezy"
            slug: "breezyco"
            enabled: true
        jobspy_searches:
          enabled: false
          delay_between_queries_sec: 0
          queries: []
        """,
    )
    db_file = tmp_path / "jobs.db"
    db.init_db(db_file)
    # Pre-seed job 1 in DB AND cache
    db.upsert_job(
        raw_text="Existing job 1",
        canonical_url="https://breezyco.breezy.hr/p/job-1",
        company="BreezyCo",
        role="Old Role",
        source="ats:breezy:breezyco",
        db_path=db_file,
    )
    cache_file = tmp_path / "ingested_jobs_cache.json"
    cache = IngestedJobsCache(cache_file, ttl_days=14)
    cache.add("https://breezyco.breezy.hr/p/job-1")
    cache.save()

    breezy_list = [
        {"id": "job-1", "name": "Cached Role", "location": {"name": "Remote", "is_remote": True}},
        {"id": "job-2", "name": "New Role 2", "location": {"name": "Remote", "is_remote": True}},
        {"id": "job-3", "name": "New Role 3", "location": {"name": "Remote", "is_remote": True}},
    ]
    detail_urls_fetched: list[str] = []

    class _FakeResp:
        def __init__(self, json_data=None, text=""):
            self._json = json_data
            self.text = text
            self.status_code = 200

        def json(self):
            return self._json

    def fake_get(url, **kwargs):
        if url.endswith("/json"):
            return _FakeResp(json_data=breezy_list)
        detail_urls_fetched.append(url)
        return _FakeResp(text="<html><body><div class='description'>Build ML systems at scale.</div></body></html>")

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(
            sources_path=sources,
            db_path=db_file,
            max_new_jobs=1,
            cache_path=cache_file,
        )

    # job-1 was in cache -> skipped detail fetch and counted as duplicate (did NOT count toward max_new_jobs=1!)
    assert "https://breezyco.breezy.hr/p/job-1" not in detail_urls_fetched
    assert stats["duplicates"] == 1
    assert stats["inserted"] == 1
    assert stats["stopped_reason"] == "max_new_jobs"
    # job-2 should now be cached
    reloaded = IngestedJobsCache(cache_file, ttl_days=14)
    assert reloaded.contains("https://breezyco.breezy.hr/p/job-2")


def test_discover_feeds_and_jobspy_cache_skip_and_cap(tmp_path: Path):
    sources = _write_yaml(
        tmp_path / "sources.yaml",
        """
        settings:
          request_timeout_sec: 5
          ats_delay_sec: 0
          resolve_aggregator_redirects: true
          max_job_age_days: 30
        ats_boards:
          - company: "PlaceholderCo"
            ats: "greenhouse"
            slug: "placeholderco"
            enabled: false
        public_feeds:
          enabled: true
          delay_between_requests_sec: 0
          remotive:
            enabled: true
        jobspy_searches:
          enabled: true
          delay_between_queries_sec: 0
          queries:
            - name: "ml_test"
              enabled: true
              search_term: "ml engineer"
              sites: ["indeed"]
              location: "Remote"
              is_remote: true
              results_wanted: 5
        """,
    )
    db_file = tmp_path / "jobs.db"
    db.init_db(db_file)
    cache_file = tmp_path / "ingested_jobs_cache.json"
    cache = IngestedJobsCache(cache_file, ttl_days=14)
    cache.add("https://remotive.com/jobs/1")
    cache.add("https://indeed.com/viewjob?jk=cached1")
    cache.save()

    remotive_payload = {
        "jobs": [
            {
                "id": 1,
                "url": "https://remotive.com/jobs/1",
                "title": "Cached Feed Job",
                "company_name": "FeedCo",
                "description": "Description 1 " * 20,
            },
            {
                "id": 2,
                "url": "https://remotive.com/jobs/2",
                "title": "New Feed Job 2",
                "company_name": "FeedCo",
                "description": "Description 2 " * 20,
            },
            {
                "id": 3,
                "url": "https://remotive.com/jobs/3",
                "title": "New Feed Job 3",
                "company_name": "FeedCo",
                "description": "Description 3 " * 20,
            },
        ]
    }

    class _FakeResp:
        status_code = 200

        def json(self):
            return remotive_payload

    resolved_urls: list[str] = []

    def fake_resolve(url, timeout=5):
        resolved_urls.append(url)
        return url

    with (
        patch("resume_agent.discovery.discover_feeds.requests.get", return_value=_FakeResp()),
        patch("resume_agent.discovery.ats_classifier.resolve_canonical_url", side_effect=fake_resolve),
    ):
        feed_stats = discover_feeds.run_feeds_discovery(
            sources_path=sources,
            db_path=db_file,
            run_feeds=True,
            run_apis=False,
            max_new_jobs=1,
            cache_path=cache_file,
        )

    assert "https://remotive.com/jobs/1" not in resolved_urls
    assert feed_stats["duplicates"] == 1
    assert feed_stats["inserted"] == 1
    assert feed_stats["stopped_reason"] == "max_new_jobs"

    # JobSpy test
    df = pd.DataFrame(
        [
            {
                "site": "indeed",
                "id": "cached1",
                "title": "Cached JS Job",
                "company": "JSCo",
                "location": "Remote",
                "job_url": "https://indeed.com/viewjob?jk=cached1",
                "job_url_direct": "",
                "description": "Long description " * 20,
            },
            {
                "site": "indeed",
                "id": "new1",
                "title": "New JS Job 1",
                "company": "JSCo",
                "location": "Remote",
                "job_url": "https://indeed.com/viewjob?jk=new1",
                "job_url_direct": "",
                "description": "Long description " * 20,
            },
            {
                "site": "indeed",
                "id": "new2",
                "title": "New JS Job 2",
                "company": "JSCo",
                "location": "Remote",
                "job_url": "https://indeed.com/viewjob?jk=new2",
                "job_url_direct": "",
                "description": "Long description " * 20,
            },
        ]
    )
    js_resolved: list[str] = []

    def fake_js_resolve(url, timeout=5):
        js_resolved.append(url)
        return url

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch("resume_agent.discovery.ats_classifier.resolve_canonical_url", side_effect=fake_js_resolve),
    ):
        js_stats = discover_jobspy.run_jobspy_discovery(
            sources_path=sources,
            db_path=db_file,
            max_new_jobs=1,
            cache_path=cache_file,
        )

    assert "https://indeed.com/viewjob?jk=cached1" not in js_resolved
    assert js_stats["duplicates"] == 1
    assert js_stats["inserted"] == 1
    assert js_stats["stopped_reason"] == "max_new_jobs"


def test_discover_orchestrator_shared_budget_and_maintenance_reset(tmp_path: Path):
    filters_path = _write_yaml(
        tmp_path / "filters.yaml",
        """
        active_profile: "default"
        profiles:
          default:
            target_role_summary: "ML Engineer"
            title_include: ["engineer"]
            title_exclude: []
            keywords_any: []
            min_keyword_matches: 0
            keywords_exclude: []
            max_years_experience: 10
            allowed_locations: []
            disallowed_locations: []
            blocked_companies: []
            preferred_companies: []
            min_llm_fit_score: 5
            custom_llm_notes: ""
            min_resume_match_score: null
            enforce_degree_match: false
        """,
    )
    sources_path = _write_yaml(
        tmp_path / "sources.yaml",
        """
        settings:
          request_timeout_sec: 5
          ats_delay_sec: 0
          ats_max_workers: 1
          resolve_aggregator_redirects: false
          max_job_age_days: 30
        ats_boards:
          - company: "AshbyCo"
            ats: "ashby"
            slug: "ashbyco"
            enabled: true
        jobspy_searches:
          enabled: false
          delay_between_queries_sec: 0
          queries: []
        """,
    )
    db_file = tmp_path / "jobs.db"
    cache_file = tmp_path / "ingested_jobs_cache.json"

    ashby_payload = {
        "jobs": [
            {"id": "a1", "title": "ML Engineer 1", "jobUrl": "https://jobs.ashbyhq.com/ashbyco/a1"},
            {"id": "a2", "title": "ML Engineer 2", "jobUrl": "https://jobs.ashbyhq.com/ashbyco/a2"},
        ]
    }

    class _FakeResp:
        status_code = 200

        def json(self):
            return ashby_payload

    with patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeResp()):
        summary = discover.run_discovery(
            sources_path=sources_path,
            filters_path=filters_path,
            db_path=db_file,
            queue_dir=tmp_path / "queue",
            csv_path=tmp_path / "summary.csv",
            ats_only=True,
            no_harvest=True,
            no_stage=True,
            max_new_jobs=1,
            cache_path=cache_file,
        )

    assert summary["inserted"] == 1
    assert summary["stopped_reason"] == "max_new_jobs"
    assert cache_file.exists()

    # Maintenance prunes expired entries
    old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()
    cache_file.write_text(json.dumps({"https://example.com/expired": old_ts}), encoding="utf-8")
    cleanup_res = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
    )
    assert cleanup_res["ingested_cache_pruned"] == 1

    # Reset removes data/ingested_jobs_cache.json
    proj_root = tmp_path / "proj"
    (proj_root / "data").mkdir(parents=True)
    proj_cache = proj_root / "data" / "ingested_jobs_cache.json"
    proj_cache.write_text("{}", encoding="utf-8")
    reset_res = reset_data.reset_pipeline_data(project_root=proj_root)
    assert proj_cache in reset_res["removed_files"]
    assert not proj_cache.exists()
