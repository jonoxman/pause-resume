from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from unittest.mock import patch

import pandas as pd
import pytest
import yaml

from resume_agent.core import db
from resume_agent.discovery import discover_ats
from resume_agent.discovery import discover_jobspy
from resume_agent.discovery import prefilter


class _FakeResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _recent_iso(days_ago: int = 1) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return dt.replace(microsecond=0).isoformat()


def _write_sources(
    path: Path,
    *,
    boards: list[dict],
    ats_delay_sec: float = 0.0,
    ats_max_workers: int = 6,
    blocked_boards: list[dict] | None = None,
    jobspy_enabled: bool = False,
    jobspy_queries: list[dict] | None = None,
) -> Path:
    data = {
        "settings": {
            "request_timeout_sec": 15,
            "ats_delay_sec": ats_delay_sec,
            "ats_max_workers": ats_max_workers,
            "resolve_aggregator_redirects": True,
            "max_job_age_days": 30,
        },
        "ats_boards": boards,
        "blocked_boards": blocked_boards or [],
        "jobspy_searches": {
            "enabled": jobspy_enabled,
            "delay_between_queries_sec": 0,
            "queries": jobspy_queries or [],
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _greenhouse_payload(slug: str, job_id: str, title: str = "ML Engineer") -> dict:
    return {
        "jobs": [
            {
                "id": job_id,
                "title": title,
                "location": {"name": "Toronto, ON"},
                "absolute_url": f"https://boards.greenhouse.io/{slug}/jobs/{job_id}",
                "updated_at": _recent_iso(1),
                "content": "<p>Build ML systems in Python and PyTorch.</p>",
            }
        ]
    }


def _lever_payload(slug: str, job_id: str, title: str = "AI Engineer") -> list[dict]:
    return [
        {
            "id": job_id,
            "text": title,
            "categories": {"location": "Remote, Canada"},
            "workplaceType": "remote",
            "hostedUrl": f"https://jobs.lever.co/{slug}/{job_id}",
            "createdAt": _recent_iso(1),
            "descriptionPlain": "Design and deploy machine learning models with Python.",
        }
    ]


def _ashby_payload(
    slug: str,
    job_id: str,
    title: str = "Applied Scientist",
    *,
    location: str = "Toronto, ON",
    description: str = "Train and evaluate PyTorch and LLM systems in Python.",
) -> dict:
    return {
        "jobs": [
            {
                "id": job_id,
                "title": title,
                "isListed": True,
                "location": location,
                "workplaceType": "Hybrid",
                "jobUrl": f"https://jobs.ashbyhq.com/{slug}/{job_id}",
                "publishedAt": _recent_iso(1),
                "descriptionPlain": description,
            }
        ]
    }


def test_concurrent_polling_fetches_on_workers_and_writes_sqlite_on_main_thread(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Alpha", "ats": "greenhouse", "slug": "alpha", "enabled": True},
            {"company": "Beta", "ats": "greenhouse", "slug": "beta", "enabled": True},
            {"company": "Gamma", "ats": "lever", "slug": "gamma", "enabled": True},
            {"company": "Delta", "ats": "ashby", "slug": "delta", "enabled": True},
        ],
        ats_max_workers=4,
    )
    db_file = tmp_path / "jobs.db"

    main_thread = threading.main_thread()
    fetch_threads: list[threading.Thread] = []
    upsert_threads: list[threading.Thread] = []
    poll_result_threads: list[threading.Thread] = []
    thread_lock = threading.Lock()

    def fake_get(url, **kwargs):
        with thread_lock:
            fetch_threads.append(threading.current_thread())
        if "alpha" in url:
            return _FakeResponse(_greenhouse_payload("alpha", "gh-1"))
        if "beta" in url:
            return _FakeResponse(_greenhouse_payload("beta", "gh-2"))
        if "gamma" in url:
            return _FakeResponse(_lever_payload("gamma", "lv-1"))
        return _FakeResponse(_ashby_payload("delta", "as-1"))

    real_upsert = db.upsert_job
    real_record_poll = db.record_board_poll_result

    def tracked_upsert(*args, **kwargs):
        upsert_threads.append(threading.current_thread())
        return real_upsert(*args, **kwargs)

    def tracked_record_poll(*args, **kwargs):
        poll_result_threads.append(threading.current_thread())
        return real_record_poll(*args, **kwargs)

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get),
        patch("resume_agent.discovery.discover_ats.db.upsert_job", side_effect=tracked_upsert),
        patch("resume_agent.discovery.discover_ats.db.record_board_poll_result", side_effect=tracked_record_poll),
    ):
        stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats == {"fetched": 4, "inserted": 4, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    assert len(fetch_threads) == 4
    assert all(t is not main_thread for t in fetch_threads)

    assert len(poll_result_threads) == 4
    assert all(t is main_thread for t in poll_result_threads)

    assert len(upsert_threads) == 4
    assert all(t is main_thread for t in upsert_threads)

    assert len(db.fetch_all_jobs(db_file)) == 4
    boards = db.fetch_all_boards(db_path=db_file)
    assert len(boards) == 4
    assert all(b["consecutive_errors"] == 0 and b["last_polled_at"] is not None for b in boards)


def test_per_provider_pacing_parallel_across_providers_and_paced_within_provider(tmp_path: Path):
    # 1) Cross-provider parallelism: 3 providers reach Barrier(3) simultaneously without blocking each other
    cross_sources = _write_sources(
        tmp_path / "cross.yaml",
        boards=[
            {"company": "GhCo", "ats": "greenhouse", "slug": "ghco", "enabled": True},
            {"company": "LvCo", "ats": "lever", "slug": "lvco", "enabled": True},
            {"company": "AsCo", "ats": "ashby", "slug": "asco", "enabled": True},
        ],
        ats_delay_sec=0.5,
        ats_max_workers=3,
    )
    cross_db = tmp_path / "cross.db"
    barrier = threading.Barrier(3, timeout=2.0)

    def fake_cross_get(url, **kwargs):
        barrier.wait()
        if "greenhouse" in url:
            return _FakeResponse(_greenhouse_payload("ghco", "1"))
        if "lever" in url:
            return _FakeResponse(_lever_payload("lvco", "2"))
        return _FakeResponse(_ashby_payload("asco", "3"))

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_cross_get),
        patch("resume_agent.discovery.discover_ats.time.sleep") as mock_sleep,
    ):
        cross_stats = discover_ats.run_ats_discovery(sources_path=cross_sources, db_path=cross_db)

    assert cross_stats == {"fetched": 3, "inserted": 3, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    assert mock_sleep.call_count == 0

    # 2) Same-provider pacing: 3 boards on greenhouse trigger 2 sleeps bounded by ats_delay_sec
    same_sources = _write_sources(
        tmp_path / "same.yaml",
        boards=[
            {"company": "Gh1", "ats": "greenhouse", "slug": "gh1", "enabled": True},
            {"company": "Gh2", "ats": "greenhouse", "slug": "gh2", "enabled": True},
            {"company": "Gh3", "ats": "greenhouse", "slug": "gh3", "enabled": True},
        ],
        ats_delay_sec=0.4,
        ats_max_workers=3,
    )
    same_db = tmp_path / "same.db"

    def fake_same_get(url, **kwargs):
        slug = url.split("/boards/")[1].split("/")[0]
        return _FakeResponse(_greenhouse_payload(slug, f"id-{slug}"))

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_same_get),
        patch("resume_agent.discovery.discover_ats.time.sleep") as mock_same_sleep,
    ):
        same_stats = discover_ats.run_ats_discovery(sources_path=same_sources, db_path=same_db)

    assert same_stats == {"fetched": 3, "inserted": 3, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    assert mock_same_sleep.call_count == 2
    assert all(0 < c.args[0] <= 0.4 for c in mock_same_sleep.call_args_list)


def test_cli_max_workers_override_and_validation(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": f"Co{i}", "ats": "greenhouse", "slug": f"co{i}", "enabled": True}
            for i in range(5)
        ],
        ats_delay_sec=0.0,
        ats_max_workers=6,
    )
    db_file = tmp_path / "workers.db"

    lock = threading.Lock()
    active = 0
    peak_active = 0

    def fake_get(url, **kwargs):
        nonlocal active, peak_active
        with lock:
            active += 1
            if active > peak_active:
                peak_active = active
        time.sleep(0.05)
        with lock:
            active -= 1
        slug = url.split("/boards/")[1].split("/")[0]
        return _FakeResponse(_greenhouse_payload(slug, f"job-{slug}"))

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        discover_ats.main(
            [
                "--sources-path",
                str(sources),
                "--db-path",
                str(db_file),
                "--max-workers",
                "2",
            ]
        )

    assert peak_active == 2
    assert len(db.fetch_all_jobs(db_file)) == 5

    with pytest.raises(ValueError, match="max_workers"):
        discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file, max_workers=0)


def test_per_board_error_isolation_updates_consecutive_errors_and_resets_healthy(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "BadCo", "ats": "greenhouse", "slug": "badco", "enabled": True},
            {"company": "RecoverCo", "ats": "lever", "slug": "recoverco", "enabled": True},
            {"company": "GoodCo", "ats": "ashby", "slug": "goodco", "enabled": True},
        ],
        ats_max_workers=3,
    )
    db_file = tmp_path / "errors.db"

    # Pre-seed boards and give RecoverCo 1 prior consecutive error
    db.sync_manual_boards(yaml.safe_load(sources.read_text(encoding="utf-8"))["ats_boards"], db_path=db_file)
    recover_board = db.get_board_by_key("lever", "recoverco", db_path=db_file)
    assert recover_board is not None
    db.record_board_poll_result(recover_board["id"], ok=False, error_msg="prior transient 502", db_path=db_file)

    def fake_run1(url, **kwargs):
        if "badco" in url:
            return _FakeResponse({}, status_code=500)
        if "recoverco" in url:
            return _FakeResponse(_lever_payload("recoverco", "rec-1"))
        return _FakeResponse(_ashby_payload("goodco", "good-1"))

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_run1):
        stats1 = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats1 == {"fetched": 2, "inserted": 2, "duplicates": 0, "skipped_stale": 0, "errors": 1}

    bad_row = db.get_board_by_key("greenhouse", "badco", db_path=db_file)
    rec_row = db.get_board_by_key("lever", "recoverco", db_path=db_file)
    good_row = db.get_board_by_key("ashby", "goodco", db_path=db_file)
    assert bad_row is not None and bad_row["consecutive_errors"] == 1
    assert bad_row["last_error"] is not None and "500" in bad_row["last_error"]
    assert bad_row["last_polled_at"] is not None
    assert rec_row is not None and rec_row["consecutive_errors"] == 0 and rec_row["last_error"] is None
    assert good_row is not None and good_row["consecutive_errors"] == 0 and good_row["last_error"] is None

    # Second run: BadCo fails with TimeoutError -> consecutive_errors increments to 2
    def fake_run2(url, **kwargs):
        if "badco" in url:
            raise TimeoutError("Read timed out")
        if "recoverco" in url:
            return _FakeResponse(_lever_payload("recoverco", "rec-1"))
        return _FakeResponse(_ashby_payload("goodco", "good-1"))

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_run2):
        stats2 = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats2 == {"fetched": 2, "inserted": 0, "duplicates": 2, "skipped_stale": 0, "errors": 1}
    bad_row2 = db.get_board_by_key("greenhouse", "badco", db_path=db_file)
    assert bad_row2 is not None and bad_row2["consecutive_errors"] == 2
    assert bad_row2["last_error"] is not None and "timed out" in bad_row2["last_error"]


def test_dry_run_merges_existing_db_boards_read_only_and_live_soft_dedupes_jobspy(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": True},
            {"company": "BlockedInYaml", "ats": "lever", "slug": "blockedco", "enabled": True},
        ],
        blocked_boards=[{"ats": "lever", "slug": "blockedco"}],
    )
    db_file = tmp_path / "merged.db"

    # Seed an existing JobSpy job and a harvested board not in YAML
    jobspy_id, inserted = db.upsert_job(
        raw_text="Company: Acme AI\nRole: Applied Scientist\nLocation: Toronto, ON\n\nJobSpy stub.",
        canonical_url="https://ca.indeed.com/viewjob?jk=999",
        company="Acme AI",
        role="Applied Scientist",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        db_path=db_file,
    )
    assert inserted is True
    db.upsert_discovered_board("ashby", "acmeai", "Acme AI", "search_harvest", db_path=db_file)

    polled_urls: list[str] = []

    def fake_get(url, **kwargs):
        polled_urls.append(url)
        if "anthropic" in url:
            return _FakeResponse(_greenhouse_payload("anthropic", "anth-1"))
        return _FakeResponse(_ashby_payload("acmeai", "ash-99", title="Applied Scientist"))

    # dry_run=True merges harvested DB board in-memory without writing to SQLite
    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        dry_stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file, dry_run=True)

    assert dry_stats == {"fetched": 2, "inserted": 0, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    assert sorted(polled_urls) == [
        "https://api.ashbyhq.com/posting-api/job-board/acmeai?includeCompensation=true",
        "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs?content=true",
    ]
    harvested = db.get_board_by_key("ashby", "acmeai", db_path=db_file)
    assert harvested is not None and harvested["last_polled_at"] is None
    assert len(db.fetch_all_jobs(db_file)) == 1
    assert db.fetch_recent_discovery_runs(limit=5, db_path=db_file) == []

    # Live run with enable_soft_dedupe=True upgrades the prior JobSpy row in-place
    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        live_stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file, dry_run=False)

    assert live_stats == {"fetched": 2, "inserted": 1, "duplicates": 1, "skipped_stale": 0, "errors": 0}
    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 2
    upgraded = db.get_job(jobspy_id, db_path=db_file)
    assert upgraded is not None
    assert upgraded["ats_type"] == "ashby"
    assert upgraded["canonical_url"] == "https://jobs.ashbyhq.com/acmeai/ash-99"


def test_mark_board_matched_and_google_search_term_passthrough(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "GoodCo", "ats": "ashby", "slug": "goodco", "enabled": True},
        ],
    )
    filters_file = tmp_path / "filters.yaml"
    filters_file.write_text(
        yaml.safe_dump(
            {
                "active_profile": "ml",
                "profiles": {
                    "ml": {
                        "target_role_summary": "ML and Applied Scientist roles",
                        "title_include": ["Machine Learning Engineer", "Applied Scientist"],
                        "title_exclude": ["Coordinator"],
                        "keywords_any": ["Python", "PyTorch"],
                        "min_keyword_matches": 1,
                        "keywords_exclude": [],
                        "max_years_experience": 8,
                        "allowed_locations": ["Toronto", "Canada", "Remote"],
                        "blocked_companies": [],
                        "preferred_companies": [],
                        "min_llm_fit_score": 7,
                        "custom_llm_notes": "",
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    db_file = tmp_path / "matched.db"

    old_dt = datetime.now(timezone.utc) - timedelta(days=90)
    monkeypatch.setattr(db, "utc_now_iso", lambda: old_dt.replace(microsecond=0).isoformat())
    db.upsert_discovered_board("ashby", "harvested_match", "HarvestedMatch", "search_harvest", db_path=db_file)
    db.upsert_discovered_board("ashby", "harvested_stale", "HarvestedStale", "search_harvest", db_path=db_file)

    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    monkeypatch.setattr(db, "utc_now_iso", lambda: now_dt.isoformat())

    def fake_get(url, **kwargs):
        if "harvested_match" in url:
            return _FakeResponse(_ashby_payload("harvested_match", "m-1", title="Machine Learning Engineer"))
        if "harvested_stale" in url:
            return _FakeResponse(
                _ashby_payload(
                    "harvested_stale",
                    "s-1",
                    title="Office Coordinator",
                    description="Manage office supplies and calendar scheduling.",
                )
            )
        return _FakeResponse(_ashby_payload("goodco", "g-1", title="Applied Scientist"))

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    pf_stats = prefilter.run_prefilter(db_path=db_file, filters_path=filters_file)
    assert pf_stats["passed"] == 2

    passed_jobs = db.fetch_jobs_by_status(["PREFILTER_PASSED"], db_path=db_file)
    for job in passed_jobs:
        src = job.get("source") or ""
        if src.startswith("ats:"):
            _, ats_type, slug = src.split(":", 2)
            assert db.mark_board_matched(ats_type, slug, db_path=db_file) is True

    matched_board = db.get_board_by_key("ashby", "harvested_match", db_path=db_file)
    stale_board = db.get_board_by_key("ashby", "harvested_stale", db_path=db_file)
    assert matched_board is not None and matched_board["last_match_at"] == now_dt.isoformat()
    assert stale_board is not None and stale_board["last_match_at"] is None

    prune_stats = db.prune_boards(max_stale_days=60, db_path=db_file)
    assert prune_stats["stale_pruned"] == 1
    assert db.get_board_by_key("ashby", "harvested_match", db_path=db_file)["enabled"] == 1
    assert db.get_board_by_key("ashby", "harvested_stale", db_path=db_file)["enabled"] == 0

    # Verify discover_jobspy google_search_term pass-through
    jobspy_sources = _write_sources(
        tmp_path / "jobspy_sources.yaml",
        boards=[{"company": "GoodCo", "ats": "ashby", "slug": "goodco", "enabled": True}],
        jobspy_enabled=True,
        jobspy_queries=[
            {
                "name": "canada_ml_google",
                "enabled": True,
                "sites": ["google"],
                "search_term": "Machine Learning Engineer",
                "google_search_term": "Machine Learning Engineer jobs Canada since last 3 days",
                "location": "Canada",
                "is_remote": False,
                "results_wanted": 10,
            }
        ],
    )
    empty_df = pd.DataFrame([])
    with patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=empty_df) as mock_scrape:
        discover_jobspy.run_jobspy_discovery(sources_path=jobspy_sources, db_path=db_file)

    mock_scrape.assert_called_once()
    assert (
        mock_scrape.call_args.kwargs["google_search_term"]
        == "Machine Learning Engineer jobs Canada since last 3 days"
    )
