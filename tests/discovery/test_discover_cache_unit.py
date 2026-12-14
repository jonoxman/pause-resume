from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import textwrap
from unittest.mock import patch

import pandas as pd
import pytest

from resume_agent.core import config_loader, db
from resume_agent.discovery import (
    discover,
    discover_ats,
    discover_feeds,
    discover_jobspy,
    ingested_cache as ingested_cache_mod,
)
from resume_agent.discovery.ingested_cache import (
    DEFAULT_CACHE_PATH,
    DEFAULT_TTL_DAYS,
    DiscoveryBudget,
    IngestedJobsCache,
    normalize_cache_key,
    resolve_cache_path,
    touch_last_seen,
)
from resume_agent.ops import maintenance, reset_data


def _write_yaml(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# IngestedJobsCache: normalization, atomic save/load, TTL pruning, seeding
# ---------------------------------------------------------------------------


def test_normalize_cache_key_and_resolve_cache_path(tmp_path: Path):
    assert DEFAULT_TTL_DAYS == 14
    assert normalize_cache_key(None) == ""
    assert normalize_cache_key("   ") == ""
    assert normalize_cache_key("  sha256:abc123  ") == "sha256:abc123"
    assert (
        normalize_cache_key("https://boards.greenhouse.io/acme/jobs/1/?utm_source=x&gh_src=y")
        == db.normalize_url("https://boards.greenhouse.io/acme/jobs/1/?utm_source=x&gh_src=y")
    )

    explicit = tmp_path / "custom_cache.json"
    assert resolve_cache_path(explicit, tmp_path / "jobs.db") == explicit
    assert resolve_cache_path(None, db.DEFAULT_DB_PATH) == DEFAULT_CACHE_PATH
    isolated_db = tmp_path / "nested" / "jobs.db"
    assert resolve_cache_path(None, isolated_db) == isolated_db.parent / "ingested_jobs_cache.json"


def test_ingested_cache_atomic_save_and_corrupt_or_wrapped_load(tmp_path: Path):
    cache_dir = tmp_path / "nested" / "cache_dir"
    cache_file = cache_dir / "ingested_jobs_cache.json"

    cache = IngestedJobsCache(cache_file)
    assert cache.ttl_days == 14
    assert cache.enabled
    cache.add(None)
    cache.add("   ")
    cache.add("https://boards.greenhouse.io/acme/jobs/42?utm_medium=feed")
    cache.add_many(["dedupe-key-1", "", None, "dedupe-key-2"])
    assert len(cache) == 3
    cache.save()

    assert cache_file.exists()
    # Atomic save must clean up all temporary files
    assert list(cache_dir.glob("*.tmp")) == []

    # Reloaded cache normalizes lookup URLs
    reloaded = IngestedJobsCache(cache_file)
    assert reloaded.contains("https://boards.greenhouse.io/acme/jobs/42")
    assert reloaded.contains("dedupe-key-1")
    assert not reloaded.contains("")
    assert not reloaded.contains(None)

    # Wrapped {"entries": {...}} payload is supported
    fresh_ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    cache_file.write_text(
        json.dumps({"version": 1, "entries": {"https://example.com/jobs/1/": fresh_ts}}),
        encoding="utf-8",
    )
    wrapped = IngestedJobsCache(cache_file)
    assert wrapped.contains("https://example.com/jobs/1")

    # Corrupt JSON or non-dict JSON degrades gracefully without raising
    cache_file.write_text("{not valid json", encoding="utf-8")
    corrupt = IngestedJobsCache(cache_file)
    assert len(corrupt) == 0

    cache_file.write_text(json.dumps(["unexpected", "list"]), encoding="utf-8")
    non_dict = IngestedJobsCache(cache_file)
    assert len(non_dict) == 0


def test_ingested_cache_ttl_boundary_pruning_and_disabled_mode(tmp_path: Path):
    cache_file = tmp_path / "ingested_jobs_cache.json"
    now = datetime.now(timezone.utc)
    just_inside_ttl = (now - timedelta(days=13, hours=23)).isoformat()
    just_outside_ttl = (now - timedelta(days=14, minutes=5)).isoformat()
    naive_fresh = now.replace(tzinfo=None).isoformat()

    cache_file.write_text(
        json.dumps(
            {
                "https://example.com/inside": just_inside_ttl,
                "https://example.com/outside": just_outside_ttl,
                "https://example.com/naive": naive_fresh,
                "https://example.com/bad-ts": "not-a-date",
                "https://example.com/empty-ts": "",
                123: just_inside_ttl,  # ignored if non-str key, though JSON keys are str
                "https://example.com/non-str-ts": 99999,
            }
        ),
        encoding="utf-8",
    )

    cache = IngestedJobsCache(cache_file, ttl_days=14)
    assert cache.last_pruned_count == 3  # outside, bad-ts, empty-ts
    assert cache.contains("https://example.com/inside")
    assert cache.contains("https://example.com/naive")
    assert not cache.contains("https://example.com/outside")
    assert not cache.contains("https://example.com/bad-ts")
    assert not cache.contains("https://example.com/empty-ts")
    assert not cache.contains("https://example.com/non-str-ts")

    # save() also prunes entries that expired after load
    cache.add("https://example.com/manual-old", timestamp=just_outside_ttl)
    cache.save()
    saved_payload = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "https://example.com/manual-old" not in saved_payload
    assert "https://example.com/inside" in saved_payload

    # bool ttl_days is rejected
    with pytest.raises(ValueError):
        IngestedJobsCache(cache_file, ttl_days=True)

    # ttl_days=0 disables cache completely
    disabled = IngestedJobsCache(cache_file, ttl_days=0)
    assert not disabled.enabled
    assert len(disabled) == 0
    disabled.add("https://example.com/inside")
    disabled.add_many(["https://example.com/other"])
    assert not disabled.contains("https://example.com/inside")
    assert disabled.seed_from_db(tmp_path / "missing.db") == 0
    assert disabled.prune_expired() == 0


def test_ingested_cache_seed_from_db_edge_cases_and_touch_last_seen(tmp_path: Path):
    cache_file = tmp_path / "ingested_jobs_cache.json"
    missing_db = tmp_path / "does_not_exist.db"
    cache = IngestedJobsCache(cache_file)

    # Missing DB -> 0
    assert cache.seed_from_db(missing_db) == 0
    assert not cache_file.exists()

    # Empty DB -> 0 and does not write empty cache file
    db_file = tmp_path / "jobs.db"
    db.init_db(db_file)
    assert cache.seed_from_db(db_file) == 0
    assert not cache_file.exists()

    # DB with valid dedupe_keys -> seeds and persists
    db.upsert_job(
        raw_text="Job A",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme",
        role="SWE",
        source="ats:greenhouse:acme",
        db_path=db_file,
    )
    # Also insert a row with empty dedupe_key to verify NULL/empty filtering
    db.upsert_job(
        raw_text="Blank dedupe job",
        canonical_url="https://example.com/blank",
        company="BlankCo",
        role="Role",
        source="manual",
        db_path=db_file,
    )
    with db.get_connection(db_file) as conn:
        conn.execute("UPDATE jobs SET dedupe_key = '' WHERE canonical_url = 'https://example.com/blank'")
        conn.commit()

    seeded = cache.seed_from_db(db_file)
    assert seeded == 1
    assert cache_file.exists()
    assert cache.contains("https://boards.greenhouse.io/acme/jobs/101")

    # Set an old last_seen_at and verify touch_last_seen updates it
    with db.get_connection(db_file) as conn:
        conn.execute("UPDATE jobs SET last_seen_at = '2020-01-01T00:00:00Z'")
        conn.commit()

    assert touch_last_seen([], db_path=db_file) == 0
    assert touch_last_seen(["https://boards.greenhouse.io/acme/jobs/101"], db_path=missing_db) == 0
    touched = touch_last_seen(
        ["https://boards.greenhouse.io/acme/jobs/101/?utm_source=abc"],
        db_path=db_file,
    )
    assert touched == 1
    with db.get_connection(db_file) as conn:
        row = conn.execute(
            "SELECT last_seen_at FROM jobs WHERE canonical_url = ?",
            ("https://boards.greenhouse.io/acme/jobs/101",),
        ).fetchone()
        assert row["last_seen_at"] != "2020-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Early-skip & budget edge cases across ATS, Feeds, JobSpy
# ---------------------------------------------------------------------------


def test_discover_ats_duplicates_do_not_consume_budget_and_dry_run_ignores_cache(tmp_path: Path):
    sources = _write_yaml(
        tmp_path / "sources.yaml",
        """
        settings:
          request_timeout_sec: 5
          ats_delay_sec: 0
          ats_max_workers: 1
          resolve_aggregator_redirects: false
          max_job_age_days: 30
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
    # Pre-seed job-1 and job-2 in DB ONLY (NOT in cache) so DB dedupe returns inserted_new=False
    for jid in ("job-1", "job-2"):
        db.upsert_job(
            raw_text=f"Existing {jid}",
            canonical_url=f"https://breezyco.breezy.hr/p/{jid}",
            company="BreezyCo",
            role=f"Role {jid}",
            source="ats:breezy:breezyco",
            db_path=db_file,
        )

    cache_file = tmp_path / "ingested_jobs_cache.json"
    # Pre-seed empty cache file so seed_from_db does not auto-populate job-1/job-2
    cache_file.write_text("{}", encoding="utf-8")

    breezy_list = [
        {"id": "job-1", "name": "Role job-1", "location": {"name": "Remote", "is_remote": True}},
        {"id": "job-2", "name": "Role job-2", "location": {"name": "Remote", "is_remote": True}},
        {"id": "job-3", "name": "New Role 3", "location": {"name": "Remote", "is_remote": True}},
        {"id": "job-4", "name": "New Role 4", "location": {"name": "Remote", "is_remote": True}},
    ]

    class _FakeResp:
        def __init__(self, json_data=None, text=""):
            self._json = json_data
            self.text = text
            self.status_code = 200

        def json(self):
            return self._json

    detail_fetches: list[str] = []

    def fake_get(url, **kwargs):
        if url.endswith("/json"):
            return _FakeResp(json_data=breezy_list)
        detail_fetches.append(url)
        return _FakeResp(text="<html><body><div class='description'>ML Engineer role.</div></body></html>")

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(
            sources_path=sources,
            db_path=db_file,
            max_new_jobs=1,
            cache_path=cache_file,
        )

    # job-1 and job-2 were DB duplicates and must NOT consume max_new_jobs=1;
    # job-3 is inserted and hits max_new_jobs=1; job-4 is NOT inserted into DB.
    assert stats["duplicates"] == 2
    assert stats["inserted"] == 1
    assert stats["stopped_reason"] == "max_new_jobs"
    with db.get_connection(db_file) as conn:
        urls = {r["canonical_url"] for r in conn.execute("SELECT canonical_url FROM jobs").fetchall()}
    assert "https://breezyco.breezy.hr/p/job-3" in urls
    assert "https://breezyco.breezy.hr/p/job-4" not in urls

    # dry_run=True must NOT mutate the cache file (job-4 is fetched in dry_run, not saved to cache)
    detail_fetches.clear()
    before_cache = cache_file.read_text(encoding="utf-8")
    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        dry_stats = discover_ats.run_ats_discovery(
            sources_path=sources,
            db_path=db_file,
            dry_run=True,
            cache_path=cache_file,
        )
    assert dry_stats["fetched"] == 4
    assert "https://breezyco.breezy.hr/p/job-4" in detail_fetches
    assert cache_file.read_text(encoding="utf-8") == before_cache


def test_discover_feeds_and_jobspy_post_resolve_cache_skip_and_unlimited_mode(tmp_path: Path):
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
    # Cache only the RESOLVED canonical ATS URL, not the aggregator URL
    cache.add("https://boards.greenhouse.io/acme/jobs/777")
    cache.save()

    remotive_payload = {
        "jobs": [
            {
                "id": 10,
                "url": "https://remotive.com/redirect/10",
                "title": "ML Engineer",
                "company_name": "Acme",
                "description": "Long description " * 20,
            },
            {
                "id": 11,
                "url": "https://remotive.com/jobs/11",
                "title": "ML Engineer 2",
                "company_name": "Acme",
                "description": "Long description " * 20,
            },
        ]
    }

    class _FakeResp:
        status_code = 200

        def json(self):
            return remotive_payload

    def fake_resolve(url, timeout=5):
        if "redirect/10" in url or "jk=redir10" in url:
            return "https://boards.greenhouse.io/acme/jobs/777"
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
            max_new_jobs=None,
            max_runtime_sec=None,
            cache_path=cache_file,
        )

    assert feed_stats["duplicates"] == 1
    assert feed_stats["inserted"] == 1
    assert "stopped_reason" not in feed_stats

    # JobSpy post-resolve cache hit + unlimited mode
    df = pd.DataFrame(
        [
            {
                "site": "indeed",
                "id": "redir10",
                "title": "ML Engineer",
                "company": "Acme",
                "location": "Remote",
                "job_url": "https://indeed.com/viewjob?jk=redir10",
                "job_url_direct": "",
                "description": "Long description " * 20,
            },
            {
                "site": "indeed",
                "id": "fresh12",
                "title": "ML Engineer 3",
                "company": "Acme",
                "location": "Remote",
                "job_url": "https://indeed.com/viewjob?jk=fresh12",
                "job_url_direct": "",
                "description": "Long description " * 20,
            },
        ]
    )
    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=df),
        patch("resume_agent.discovery.ats_classifier.resolve_canonical_url", side_effect=fake_resolve),
    ):
        js_stats = discover_jobspy.run_jobspy_discovery(
            sources_path=sources,
            db_path=db_file,
            max_new_jobs=None,
            max_runtime_sec=None,
            cache_path=cache_file,
        )

    assert js_stats["duplicates"] == 1
    assert js_stats["inserted"] == 1
    assert "stopped_reason" not in js_stats


# ---------------------------------------------------------------------------
# DiscoveryBudget & config_loader.py
# ---------------------------------------------------------------------------


def test_config_loader_pipeline_defaults_and_strict_validation():
    defaults = config_loader.validate_settings_data({})["pipeline"]
    assert defaults["discover_max_new_jobs"] is None
    assert defaults["discover_max_runtime_sec"] is None
    assert defaults["ingested_cache_ttl_days"] == 14

    valid = config_loader.validate_settings_data(
        {
            "pipeline": {
                "discover_max_new_jobs": 1,
                "discover_max_runtime_sec": 0.25,
                "ingested_cache_ttl_days": 0,
            }
        }
    )["pipeline"]
    assert valid["discover_max_new_jobs"] == 1
    assert valid["discover_max_runtime_sec"] == 0.25
    assert valid["ingested_cache_ttl_days"] == 0

    invalid_cases = [
        {"discover_max_new_jobs": 0},
        {"discover_max_new_jobs": -3},
        {"discover_max_new_jobs": True},
        {"discover_max_new_jobs": False},
        {"discover_max_new_jobs": 1.5},
        {"discover_max_new_jobs": "5"},
        {"discover_max_runtime_sec": 0},
        {"discover_max_runtime_sec": 0.0},
        {"discover_max_runtime_sec": -1.5},
        {"discover_max_runtime_sec": True},
        {"discover_max_runtime_sec": False},
        {"discover_max_runtime_sec": "10"},
        {"ingested_cache_ttl_days": -1},
        {"ingested_cache_ttl_days": True},
        {"ingested_cache_ttl_days": False},
        {"ingested_cache_ttl_days": 2.5},
        {"ingested_cache_ttl_days": "14"},
    ]
    for bad_pipe in invalid_cases:
        with pytest.raises(config_loader.ConfigValidationError):
            config_loader.validate_settings_data({"pipeline": bad_pipe})


def test_discovery_budget_validation_unlimited_runtime_and_thread_safety():
    for bad_jobs in (0, -1, True, False):
        with pytest.raises(ValueError):
            DiscoveryBudget(max_new_jobs=bad_jobs)
    for bad_rt in (0, 0.0, -2.5, True, False):
        with pytest.raises(ValueError):
            DiscoveryBudget(max_runtime_sec=bad_rt)

    # Unlimited mode runs indefinitely
    unlimited = DiscoveryBudget(max_new_jobs=None, max_runtime_sec=None)
    for _ in range(50):
        assert not unlimited.record_inserted(1)
    assert unlimited.new_jobs_count == 50
    assert not unlimited.should_stop()
    assert unlimited.stopped_reason is None

    # First stopped_reason is sticky even if runtime later expires
    mono_values = iter([100.0, 100.5, 200.0])
    with patch("resume_agent.discovery.ingested_cache.time.monotonic", side_effect=lambda: next(mono_values)):
        budget = DiscoveryBudget(max_new_jobs=1, max_runtime_sec=5.0)
        assert budget.record_inserted(1)
        assert budget.stopped_reason == "max_new_jobs"
        assert budget.check_exhausted() == "max_new_jobs"

    # Runtime expiration sets stopped_reason cleanly
    rt_mono = iter([10.0, 12.5, 13.0])
    with patch("resume_agent.discovery.ingested_cache.time.monotonic", side_effect=lambda: next(rt_mono)):
        rt_budget = DiscoveryBudget(max_new_jobs=None, max_runtime_sec=2.0)
        assert rt_budget.should_stop()
        assert rt_budget.stopped_reason == "max_runtime_sec"
        assert rt_budget.elapsed_sec == pytest.approx(3.0)

    # Thread-safe concurrent record_inserted
    concurrent_budget = DiscoveryBudget(max_new_jobs=20)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: concurrent_budget.record_inserted(1), range(20)))
    assert concurrent_budget.new_jobs_count == 20
    assert concurrent_budget.should_stop()
    assert concurrent_budget.stopped_reason == "max_new_jobs"


def test_discover_orchestrator_max_runtime_sec_halts_cleanly(tmp_path: Path):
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

    # Simulate clock advancing past max_runtime_sec immediately after budget creation
    tick = {"t": 1000.0}

    def fake_monotonic() -> float:
        val = tick["t"]
        tick["t"] += 10.0
        return val

    with (
        patch("resume_agent.discovery.ingested_cache.time.monotonic", side_effect=fake_monotonic),
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats,
    ):
        summary = discover.run_discovery(
            sources_path=sources_path,
            filters_path=filters_path,
            db_path=db_file,
            queue_dir=tmp_path / "queue",
            csv_path=tmp_path / "summary.csv",
            ats_only=True,
            no_harvest=True,
            no_stage=True,
            max_runtime_sec=1.0,
            cache_path=cache_file,
        )

    mock_ats.assert_not_called()
    assert summary["stopped_reason"] == "max_runtime_sec"
    with db.get_connection(db_file) as conn:
        row = conn.execute("SELECT notes FROM discovery_runs ORDER BY id DESC LIMIT 1").fetchone()
        assert "stopped_reason=max_runtime_sec" in row["notes"]


# ---------------------------------------------------------------------------
# Maintenance & reset_data edge cases
# ---------------------------------------------------------------------------


def test_maintenance_pruning_dry_run_and_zero_ttl_unlink(tmp_path: Path):
    cache_file = tmp_path / "ingested_jobs_cache.json"
    old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    fresh_ts = datetime.now(timezone.utc).isoformat()

    # Missing cache file -> 0 pruned
    res_missing = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
    )
    assert res_missing["ingested_cache_pruned"] == 0

    # dry_run=True reports pruned count without mutating file
    cache_file.write_text(
        json.dumps({"https://example.com/old": old_ts, "https://example.com/fresh": fresh_ts}),
        encoding="utf-8",
    )
    res_dry = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
        dry_run=True,
    )
    assert res_dry["ingested_cache_pruned"] == 1
    assert "https://example.com/old" in json.loads(cache_file.read_text(encoding="utf-8"))

    # dry_run=False prunes expired entry and keeps fresh entry
    res_real = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
        dry_run=False,
    )
    assert res_real["ingested_cache_pruned"] == 1
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "https://example.com/old" not in saved
    assert "https://example.com/fresh" in saved

    # ttl=0 via settings.yaml unlinks cache file only when dry_run=False
    settings_file = _write_yaml(
        tmp_path / "settings.yaml",
        """
        pipeline:
          ingested_cache_ttl_days: 0
        """,
    )
    res_zero_dry = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
        settings_path=settings_file,
        dry_run=True,
    )
    assert res_zero_dry["ingested_cache_pruned"] == 1
    assert cache_file.exists()

    res_zero_real = maintenance.cleanup_artifacts(
        screenshot_dir=tmp_path / "ss",
        ingested_cache_path=cache_file,
        settings_path=settings_file,
        dry_run=False,
    )
    assert res_zero_real["ingested_cache_pruned"] == 1
    assert not cache_file.exists()


def test_reset_data_targets_and_deletes_ingested_cache(tmp_path: Path):
    proj_root = tmp_path / "proj"
    (proj_root / "data").mkdir(parents=True)
    cache_file = proj_root / "data" / "ingested_jobs_cache.json"
    cache_file.write_text('{"https://example.com/1": "2026-01-01T00:00:00Z"}', encoding="utf-8")

    dry_res = reset_data.reset_pipeline_data(project_root=proj_root, dry_run=True)
    assert cache_file.resolve() in dry_res["files"]
    assert dry_res["removed_files"] == []
    assert cache_file.exists()

    real_res = reset_data.reset_pipeline_data(project_root=proj_root, dry_run=False)
    assert cache_file.resolve() in real_res["removed_files"]
    assert not cache_file.exists()
