import csv
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from resume_agent.core import db
from resume_agent.discovery import discover


class _FakeJsonResponse:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def _write_sources(path: Path) -> Path:
    path.write_text(
        """
settings:
  request_timeout_sec: 10
  ats_delay_sec: 0
  resolve_aggregator_redirects: false
  max_job_age_days: 30

ats_boards:
  - company: "AcmeAI"
    ats: "greenhouse"
    slug: "acmeai"
    enabled: true
  - company: "VectorLabs"
    ats: "ashby"
    slug: "vectorlabs"
    enabled: true

jobspy_searches:
  enabled: true
  delay_between_queries_sec: 0
  queries:
    - name: "canada_ml"
      enabled: true
      sites: ["indeed", "linkedin"]
      search_term: "Machine Learning Engineer"
      location: "Toronto, Canada"
      country_indeed: "Canada"
      is_remote: false
      hours_old: 72
      results_wanted: 10
      linkedin_fetch_description: true
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_filters(path: Path) -> Path:
    path.write_text(
        """
active_profile: "default"
profiles:
  default:
    target_role_summary: "Early-career ML Engineer and AI Engineer roles."
    title_include: ["ml engineer", "ai engineer", "machine learning engineer"]
    title_exclude: ["director", "principal", "staff"]
    keywords_any: ["python", "pytorch", "sql"]
    min_keyword_matches: 2
    keywords_exclude: ["security clearance"]
    max_years_experience: 5
    allowed_locations: ["Toronto", "Canada", "Remote"]
    blocked_companies: []
    preferred_companies: []
    min_llm_fit_score: 7
    custom_llm_notes: "Prioritize Python and PyTorch."
  alt:
    target_role_summary: "Quantitative and ML Engineer preset."
    title_include: ["ml engineer", "ai engineer"]
    title_exclude: ["director"]
    keywords_any: ["python", "pytorch"]
    min_keyword_matches: 1
    keywords_exclude: []
    max_years_experience: 5
    allowed_locations: []
    blocked_companies: []
    preferred_companies: []
    min_llm_fit_score: 8
    custom_llm_notes: "Alt preset note."
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def test_discover_end_to_end_pipeline(tmp_path: Path, capsys):
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    greenhouse_payload = {
        "jobs": [
            {
                "id": 1001,
                "title": "AI Engineer",
                "location": {"name": "Toronto, Canada"},
                "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/1001?utm_source=gh",
                "updated_at": now_iso,
                "content": "<p>Build Python and PyTorch LLM pipelines in Toronto with 1-3 years of experience.</p>",
            },
            {
                "id": 1002,
                "title": "Director of Engineering",
                "location": {"name": "Toronto, Canada"},
                "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/1002",
                "updated_at": now_iso,
                "content": "<p>Lead Python and PyTorch teams with 10+ years of experience.</p>",
            },
        ]
    }
    ashby_payload = {
        "jobs": [
            {
                "id": "ash-55",
                "title": "ML Engineer",
                "isListed": True,
                "location": "Remote, Canada",
                "workplaceType": "Remote",
                "jobUrl": "https://jobs.ashbyhq.com/vectorlabs/ash-55",
                "applyUrl": "https://jobs.ashbyhq.com/vectorlabs/ash-55/application",
                "publishedAt": now_iso,
                "descriptionPlain": "Develop Python, PyTorch, and SQL training jobs remotely.",
            }
        ]
    }

    def fake_ats_get(url, **kwargs):
        if "greenhouse.io" in url:
            return _FakeJsonResponse(greenhouse_payload)
        if "ashbyhq.com" in url:
            return _FakeJsonResponse(ashby_payload)
        raise AssertionError(f"Unexpected URL: {url}")

    jobspy_df = pd.DataFrame(
        [
            # Soft-duplicate of Greenhouse AI Engineer (same company/role/location)
            {
                "site": "indeed",
                "id": "ind-1",
                "title": "AI Engineer",
                "company": "AcmeAI",
                "location": "Toronto, Canada",
                "job_url": "https://ca.indeed.com/viewjob?jk=dup123",
                "job_url_direct": "",
                "date_posted": now_iso,
                "is_remote": False,
                "work_from_home_type": "onsite",
                "description": "Build Python and PyTorch LLM pipelines in Toronto with 1-3 years of experience. " * 2,
            },
            # New LinkedIn Easy Apply job
            {
                "site": "linkedin",
                "id": "li-999",
                "title": "Machine Learning Engineer",
                "company": "MapleML",
                "location": "Remote, Canada",
                "job_url": "https://www.linkedin.com/jobs/view/999/?trk=public",
                "job_url_direct": None,
                "date_posted": now_iso,
                "is_remote": True,
                "is_easy_apply": True,
                "work_from_home_type": "remote",
                "description": (
                    "Train Python and PyTorch deep learning systems with SQL data pipelines "
                    "for early-career 1-2 years experience building production ML services."
                ),
            },
        ]
    )

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_ats_get),
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=jobspy_df),
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
            ]
        )

    out = capsys.readouterr().out
    assert "fetched" in out
    assert "inserted" in out
    assert "duplicates" in out
    assert "rule-rejected" in out
    assert "prefilter-passed" in out
    assert "staged" in out
    assert "errors" in out

    # Verify DB rows
    all_jobs = db.fetch_all_jobs(db_file)
    assert len(all_jobs) == 4
    passed = [j for j in all_jobs if j["status"] == "PREFILTER_PASSED"]
    rejected = [j for j in all_jobs if j["status"] == "REJECTED_RULES"]
    assert len(passed) == 3
    assert len(rejected) == 1
    assert rejected[0]["role"] == "Director of Engineering"

    # Verify queue/ staging + 5-line header + filter_context.txt
    assert (queue_dir / "filter_context.txt").exists()
    ctx_text = (queue_dir / "filter_context.txt").read_text(encoding="utf-8")
    assert "ACTIVE_PROFILE: default" in ctx_text
    assert "MIN_LLM_FIT_SCORE: 7" in ctx_text

    staged_files = sorted(queue_dir.glob("job_*.txt"))
    assert len(staged_files) == 3

    by_company = {j["company"]: j for j in passed}
    ashby_job = by_company["VectorLabs"]
    ashby_lines = (queue_dir / f"job_{ashby_job['id']}.txt").read_text(encoding="utf-8").splitlines()
    assert ashby_lines[0] == f"DB_ID: {ashby_job['id']}"
    assert ashby_lines[1] == "ATS_TYPE: ashby"
    assert ashby_lines[2] == "REQUIRES_LOGIN: 0"
    assert ashby_lines[3] == "LOCATION: Remote, Canada"
    assert ashby_lines[4] == "APPLY_URL: https://jobs.ashbyhq.com/vectorlabs/ash-55/application"

    li_job = by_company["MapleML"]
    li_lines = (queue_dir / f"job_{li_job['id']}.txt").read_text(encoding="utf-8").splitlines()
    assert li_lines[0] == f"DB_ID: {li_job['id']}"
    assert li_lines[1] == "ATS_TYPE: linkedin_easy_apply"
    assert li_lines[2] == "REQUIRES_LOGIN: 1"
    assert li_lines[3] == "LOCATION: Remote, Canada"
    assert li_lines[4] == "APPLY_URL: https://www.linkedin.com/jobs/view/999"

    # Verify discovery_runs table
    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    run = runs[0]
    assert run["source"] == "all"
    assert run["finished_at"] is not None
    assert run["fetched_count"] == 5
    assert run["inserted_count"] == 4
    assert run["duplicate_count"] == 1
    assert run["error_count"] == 0

    # Verify batch_summary.csv
    assert csv_file.exists()
    with open(csv_file, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 4
    assert {"ATS_Type", "Location", "Requires_Login", "Apply_URL"}.issubset(rows[0].keys())


def test_discover_dry_run_makes_no_disk_or_db_changes(tmp_path: Path):
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    sentinel = queue_dir / "existing.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    csv_file = tmp_path / "batch_summary.csv"

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    gh_payload = {
        "jobs": [
            {
                "id": 2001,
                "title": "AI Engineer",
                "location": {"name": "Toronto, Canada"},
                "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/2001",
                "updated_at": now_iso,
                "content": "<p>Python PyTorch ML role in Toronto.</p>",
            }
        ]
    }
    ashby_payload = {
        "jobs": [
            {
                "id": "ash-dry",
                "title": "ML Engineer",
                "isListed": True,
                "location": "Remote",
                "workplaceType": "Remote",
                "jobUrl": "https://jobs.ashbyhq.com/vectorlabs/ash-dry",
                "publishedAt": now_iso,
                "descriptionPlain": "Python and PyTorch ML role.",
            }
        ]
    }

    def fake_ats_get(url, **kwargs):
        if "greenhouse.io" in url:
            return _FakeJsonResponse(gh_payload)
        return _FakeJsonResponse(ashby_payload)

    jobspy_df = pd.DataFrame(
        [
            {
                "site": "indeed",
                "id": "ind-dry",
                "title": "AI Engineer",
                "company": "DryCo",
                "location": "Remote",
                "job_url": "https://ca.indeed.com/viewjob?jk=dry1",
                "job_url_direct": "",
                "date_posted": now_iso,
                "is_remote": True,
                "work_from_home_type": "remote",
                "description": "Python and PyTorch ML engineering position working on NLP models. " * 2,
            }
        ]
    )

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_ats_get),
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=jobspy_df),
    ):
        summary = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            dry_run=True,
        )

    assert summary["dry_run"] is True
    assert summary["fetched"] == 3
    assert summary["staged"] == 0
    assert not db_file.exists()
    assert not csv_file.exists()
    assert sentinel.exists()
    assert sentinel.read_text(encoding="utf-8") == "keep me"
    assert not (queue_dir / "filter_context.txt").exists()
    assert list(queue_dir.glob("job_*.txt")) == []


def test_discover_no_stage_and_profile_override(tmp_path: Path):
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    sentinel = queue_dir / "existing.txt"
    sentinel.write_text("untouched", encoding="utf-8")
    csv_file = tmp_path / "batch_summary.csv"

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    gh_payload = {
        "jobs": [
            {
                "id": 3001,
                "title": "AI Engineer",
                "location": {"name": "London, UK"},
                "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/3001",
                "updated_at": now_iso,
                "content": "<p>Python and PyTorch role (allowed in alt profile with empty allowed_locations).</p>",
            }
        ]
    }

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeJsonResponse(gh_payload)) as mock_get,
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs") as mock_scrape,
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--company",
                "AcmeAI",
                "--profile",
                "alt",
                "--no-stage",
            ]
        )

    assert mock_get.call_count == 1
    mock_scrape.assert_not_called()

    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 1
    assert jobs[0]["status"] == "PREFILTER_PASSED"

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    assert runs[0]["source"] == "ats_poller"
    assert "profile=alt" in (runs[0]["notes"] or "")
    assert "company=AcmeAI" in (runs[0]["notes"] or "")
    assert "no_stage=true" in (runs[0]["notes"] or "")

    assert csv_file.exists()
    assert sentinel.exists()
    assert not (queue_dir / "filter_context.txt").exists()
    assert list(queue_dir.glob("job_*.txt")) == []


def test_discover_targeting_flags_and_mutual_exclusion(tmp_path: Path):
    sources_file = _write_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"

    with pytest.raises(ValueError, match="Cannot specify both"):
        discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            ats_only=True,
            jobspy_only=True,
        )

    # --jobspy-only skips ATS
    with (
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats,
        patch(
            "resume_agent.discovery.discover_jobspy.run_jobspy_discovery",
            return_value={
                "fetched": 0,
                "inserted": 0,
                "duplicates": 0,
                "skipped_short": 0,
                "skipped_stale": 0,
                "errors": 0,
            },
        ) as mock_js,
    ):
        res_js = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            jobspy_only=True,
        )
    mock_ats.assert_not_called()
    mock_js.assert_called_once()
    assert res_js["source"] == "jobspy"

    # --query without --company targets JobSpy only
    with (
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats2,
        patch(
            "resume_agent.discovery.discover_jobspy.run_jobspy_discovery",
            return_value={
                "fetched": 0,
                "inserted": 0,
                "duplicates": 0,
                "skipped_short": 0,
                "skipped_stale": 0,
                "errors": 0,
            },
        ) as mock_js2,
    ):
        res_q = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            query="canada_ml",
        )
    mock_ats2.assert_not_called()
    mock_js2.assert_called_once()
    assert res_q["source"] == "jobspy"


def _write_phase25_sources(
    path: Path,
    *,
    harvest_enabled: bool = True,
    harvest_from_db: bool = True,
    harvest_from_search: bool = False,
) -> Path:
    path.write_text(
        f"""
settings:
  request_timeout_sec: 10
  ats_delay_sec: 0
  resolve_aggregator_redirects: false
  max_job_age_days: 30
  ats_max_workers: 4
  prune_max_consecutive_errors: 2
  prune_stale_days: 60

blocked_boards: []

board_harvesting:
  enabled: {str(harvest_enabled).lower()}
  harvest_from_db: {str(harvest_from_db).lower()}
  harvest_from_search: {str(harvest_from_search).lower()}
  require_prefilter_match_on_search: true
  search_delay_sec: 0
  max_results_per_query: 10
  max_new_boards_per_run: 10
  search_queries:
    - 'site:jobs.ashbyhq.com "AI Engineer"'

ats_boards:
  - company: "AcmeAI"
    ats: "greenhouse"
    slug: "acmeai"
    enabled: true

jobspy_searches:
  enabled: true
  delay_between_queries_sec: 0
  queries:
    - name: "canada_ml"
      enabled: true
      sites: ["indeed"]
      search_term: "Machine Learning Engineer"
      location: "Toronto, Canada"
      country_indeed: "Canada"
      is_remote: false
      hours_old: 72
      results_wanted: 10
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def test_discover_phase25_jobspy_harvest_poll_match_prune_stage(tmp_path: Path, capsys):
    sources_file = _write_phase25_sources(tmp_path / "sources.yaml")
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"

    db.init_db(db_file)
    # Seed a board with 1 prior error so 1 more failure triggers error pruning in Step 5
    _, dead_id = db.upsert_discovered_board(
        "lever",
        "deadco",
        "DeadCo",
        source="jobspy_harvest",
        db_path=db_file,
    )
    db.record_board_poll_result(dead_id, ok=False, error_msg="HTTP 404", db_path=db_file)

    # Seed an old board & old PREFILTER_PASSED job from before run_started_at; its last_match_at must stay NULL
    db.upsert_discovered_board(
        "lever",
        "oldco",
        "OldCo",
        source="jobspy_harvest",
        db_path=db_file,
    )
    old_job_id, _ = db.upsert_job(
        raw_text="OldCo AI Engineer Python PyTorch",
        canonical_url="https://jobs.lever.co/oldco/old-1",
        company="OldCo",
        role="AI Engineer",
        ats_type="lever",
        source="ats:lever:oldco",
        status="PREFILTER_PASSED",
        apply_url="https://jobs.lever.co/oldco/old-1",
        location="Toronto, Canada",
        db_path=db_file,
    )
    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute(
                "UPDATE jobs SET updated_at = ?, last_seen_at = ? WHERE id = ?",
                ("2020-01-01T00:00:00+00:00", "2020-01-01T00:00:00+00:00", old_job_id),
            )
    finally:
        conn.close()

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    # JobSpy finds a direct Ashby job URL whose board ('newharvest') is not in ats_boards yet
    jobspy_df = pd.DataFrame(
        [
            {
                "site": "indeed",
                "id": "ind-nh-1",
                "title": "AI Engineer",
                "company": "NewHarvest",
                "location": "Toronto, Canada",
                "job_url": "https://ca.indeed.com/viewjob?jk=nh1",
                "job_url_direct": "https://jobs.ashbyhq.com/newharvest/nh-job-1",
                "date_posted": now_iso,
                "is_remote": False,
                "work_from_home_type": "onsite",
                "description": (
                    "Build Python and PyTorch AI systems in Toronto with SQL pipelines "
                    "and 1-2 years experience. " * 2
                ),
            }
        ]
    )

    gh_payload = {
        "jobs": [
            {
                "id": 4001,
                "title": "AI Engineer",
                "location": {"name": "Toronto, Canada"},
                "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/4001",
                "updated_at": now_iso,
                "content": "<p>Python and PyTorch ML engineering in Toronto with 1-2 years experience.</p>",
            }
        ]
    }
    ashby_newharvest_payload = {
        "jobs": [
            {
                "id": "nh-job-1",
                "title": "AI Engineer",
                "isListed": True,
                "location": "Toronto, Canada",
                "workplaceType": "OnSite",
                "jobUrl": "https://jobs.ashbyhq.com/newharvest/nh-job-1",
                "applyUrl": "https://jobs.ashbyhq.com/newharvest/nh-job-1/application",
                "publishedAt": now_iso,
                "descriptionPlain": "Build Python and PyTorch AI systems in Toronto with SQL pipelines and 1-2 years experience.",
            },
            {
                "id": "nh-job-2",
                "title": "Machine Learning Engineer",
                "isListed": True,
                "location": "Remote, Canada",
                "workplaceType": "Remote",
                "jobUrl": "https://jobs.ashbyhq.com/newharvest/nh-job-2",
                "applyUrl": "https://jobs.ashbyhq.com/newharvest/nh-job-2/application",
                "publishedAt": now_iso,
                "descriptionPlain": "Train Python and PyTorch models with SQL data pipelines remotely.",
            },
        ]
    }

    def fake_verify(ats_type, slug, region="global", timeout=15):
        if ats_type == "ashby" and slug == "newharvest":
            return {
                "ok": True,
                "status_code": 200,
                "company_hint": "NewHarvest",
                "job_count": 2,
                "sample_jobs": [],
                "error": None,
            }
        return {"ok": False, "status_code": 404, "company_hint": None, "job_count": 0, "sample_jobs": [], "error": "404"}

    def fake_ats_get(url, **kwargs):
        if "greenhouse.io/v1/boards/acmeai" in url:
            return _FakeJsonResponse(gh_payload)
        if "api.ashbyhq.com/posting-api/job-board/newharvest" in url:
            return _FakeJsonResponse(ashby_newharvest_payload)
        if "api.lever.co/v0/postings/deadco" in url:
            return _FakeJsonResponse({"error": "Not found"}, status_code=404)
        if "api.lever.co/v0/postings/oldco" in url:
            return _FakeJsonResponse([])
        raise AssertionError(f"Unexpected ATS URL: {url}")

    with (
        patch("resume_agent.discovery.discover_jobspy.scrape_jobs", return_value=jobspy_df),
        patch("resume_agent.discovery.ats_classifier.verify_ats_board", side_effect=fake_verify),
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_ats_get),
    ):
        summary = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
        )

    out = capsys.readouterr().out
    assert "boards-harvested" in out
    assert "boards-pruned" in out

    assert summary["boards_harvested"] == 1
    assert summary["boards_pruned"] == 1
    assert summary["errors"] == 1  # deadco 404

    # Harvested board ('newharvest') was polled in Step 4 and yielded nh-job-2 + upgraded nh-job-1
    newharvest_board = db.get_board_by_key("ashby", "newharvest", db_path=db_file)
    assert newharvest_board is not None
    assert newharvest_board["source"] == "jobspy_harvest"
    assert newharvest_board["enabled"] == 1
    assert newharvest_board["last_match_at"] is not None

    acme_board = db.get_board_by_key("greenhouse", "acmeai", db_path=db_file)
    assert acme_board is not None
    assert acme_board["last_match_at"] is not None

    # Old board had no jobs touched in this run -> last_match_at stays None
    old_board = db.get_board_by_key("lever", "oldco", db_path=db_file)
    assert old_board is not None
    assert old_board["last_match_at"] is None

    # DeadCo reached 2 consecutive errors -> pruned in Step 5
    dead_board = db.get_board_by_key("lever", "deadco", db_path=db_file)
    assert dead_board is not None
    assert dead_board["enabled"] == 0
    assert dead_board["consecutive_errors"] == 2

    # nh-job-2 from newly harvested board was staged into queue/
    all_jobs = db.fetch_all_jobs(db_file)
    roles = {j["role"] for j in all_jobs}
    assert "Machine Learning Engineer" in roles
    staged_files = list(queue_dir.glob("job_*.txt"))
    assert len(staged_files) == 4  # oldco + acmeai + nh-job-1 + nh-job-2

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    notes = runs[0]["notes"] or ""
    assert "profile=default" in notes
    assert "harvested=1" in notes
    assert "pruned=1" in notes


def test_discover_harvest_flags_max_workers_and_exclusions(tmp_path: Path):
    sources_file = _write_phase25_sources(tmp_path / "sources.yaml", harvest_enabled=True, harvest_from_search=False)
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"

    # Mutual exclusions via Python API
    with pytest.raises(ValueError, match="Cannot specify both"):
        discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            ats_only=True,
            harvest_only=True,
        )
    with pytest.raises(ValueError, match="--no-harvest and --harvest-only"):
        discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            no_harvest=True,
            harvest_only=True,
        )
    with pytest.raises(ValueError, match="--no-harvest and --harvest-search"):
        discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            no_harvest=True,
            harvest_search=True,
        )

    # CLI mode_group mutual exclusion
    with pytest.raises(SystemExit):
        discover.main(["--ats-only", "--harvest-only"])

    # --harvest-only --dry-run runs Method C dry_run only and writes nothing to disk/DB
    with (
        patch("resume_agent.discovery.harvest_boards.run_harvest", return_value={"inserted": 2}) as mock_harvest_dry,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js_dry,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats_dry,
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--harvest-only",
                "--dry-run",
            ]
        )
    mock_harvest_dry.assert_called_once()
    assert mock_harvest_dry.call_args.kwargs["from_db"] is False
    assert mock_harvest_dry.call_args.kwargs["from_search"] is True
    assert mock_harvest_dry.call_args.kwargs["dry_run"] is True
    mock_js_dry.assert_not_called()
    mock_ats_dry.assert_not_called()
    assert not db_file.exists()

    # --harvest-only (non-dry-run) runs both Method A & C, skips polling/prefilter/prune/stage/csv, logs run
    with (
        patch("resume_agent.discovery.harvest_boards.run_harvest", return_value={"inserted": 3}) as mock_harvest_only,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js_skip,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats_skip,
        patch("resume_agent.discovery.prefilter.run_prefilter") as mock_pf_skip,
        patch("resume_agent.discovery.prep_queue.stage_passed_jobs") as mock_stage_skip,
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--harvest-only",
            ]
        )
    mock_harvest_only.assert_called_once()
    assert mock_harvest_only.call_args.kwargs["from_db"] is True
    assert mock_harvest_only.call_args.kwargs["from_search"] is True
    mock_js_skip.assert_not_called()
    mock_ats_skip.assert_not_called()
    mock_pf_skip.assert_not_called()
    mock_stage_skip.assert_not_called()
    assert not csv_file.exists()

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    assert runs[0]["source"] == "board_harvester"
    assert "harvested=3" in (runs[0]["notes"] or "")
    assert "pruned=0" in (runs[0]["notes"] or "")

    # --ats-only --harvest-search --max-workers 3
    zero_ats = {"fetched": 0, "inserted": 0, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    with (
        patch("resume_agent.discovery.harvest_boards.run_harvest", return_value={"inserted": 1}) as mock_hs,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery", return_value=zero_ats) as mock_ats_mw,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js_none,
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--ats-only",
                "--harvest-search",
                "--max-workers",
                "3",
                "--no-stage",
            ]
        )
    mock_hs.assert_called_once()
    assert mock_hs.call_args.kwargs["from_db"] is True
    assert mock_hs.call_args.kwargs["from_search"] is True
    mock_ats_mw.assert_called_once()
    assert mock_ats_mw.call_args.kwargs["max_workers"] == 3
    assert mock_ats_mw.call_args.kwargs["sync_yaml"] is False
    mock_js_none.assert_not_called()

    # --no-harvest skips harvesting even when board_harvesting.enabled is true
    with (
        patch("resume_agent.discovery.harvest_boards.run_harvest") as mock_no_harvest,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery", return_value=zero_ats) as mock_ats_nh,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js_nh,
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--ats-only",
                "--no-harvest",
                "--no-stage",
            ]
        )
    mock_no_harvest.assert_not_called()
    mock_ats_nh.assert_called_once()
    mock_js_nh.assert_not_called()


def test_discover_feeds_and_apis_cli_flags_and_daily_pipeline_passthrough(tmp_path: Path):
    from resume_agent.ops import daily_pipeline

    sources_file = _write_phase25_sources(
        tmp_path / "sources.yaml",
        harvest_enabled=True,
        harvest_from_search=False,
    )
    filters_file = _write_filters(tmp_path / "filters.yaml")
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"

    # Mutual exclusions
    for bad_args in (
        ["--feeds-only", "--no-feeds"],
        ["--apis-only", "--no-apis"],
        ["--feeds-only", "--ats-only"],
    ):
        with pytest.raises((SystemExit, ValueError)):
            discover.main(
                [
                    "--sources-path",
                    str(sources_file),
                    "--filters-path",
                    str(filters_file),
                    "--db-path",
                    str(db_file),
                    *bad_args,
                ]
            )

    zero_feeds = {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_stale": 0,
        "skipped_blocked": 0,
        "errors": 0,
    }
    zero_ats = {"fetched": 0, "inserted": 0, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    zero_js = {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }

    # --feeds-only runs feeds only (skips ATS, JobSpy, and APIs)
    with (
        patch("resume_agent.discovery.discover_feeds.run_feeds_discovery", return_value=zero_feeds) as mock_feeds,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js,
    ):
        res_f = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            feeds_only=True,
            no_harvest=True,
            no_stage=True,
        )
    assert res_f["source"] == "public_feeds"
    assert mock_feeds.call_args.kwargs["run_feeds"] is True
    assert mock_feeds.call_args.kwargs["run_apis"] is False
    mock_ats.assert_not_called()
    mock_js.assert_not_called()

    # --apis-only runs APIs only
    with (
        patch("resume_agent.discovery.discover_feeds.run_feeds_discovery", return_value=zero_feeds) as mock_apis,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery") as mock_ats2,
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery") as mock_js2,
    ):
        res_a = discover.run_discovery(
            sources_path=sources_file,
            filters_path=filters_file,
            db_path=db_file,
            queue_dir=queue_dir,
            csv_path=csv_file,
            apis_only=True,
            no_harvest=True,
            no_stage=True,
        )
    assert res_a["source"] == "api_aggregators"
    assert mock_apis.call_args.kwargs["run_feeds"] is False
    assert mock_apis.call_args.kwargs["run_apis"] is True
    mock_ats2.assert_not_called()
    mock_js2.assert_not_called()

    # --no-feeds and --no-apis skip discover_feeds entirely when both disabled
    with (
        patch("resume_agent.discovery.discover_feeds.run_feeds_discovery") as mock_skip_feeds,
        patch("resume_agent.discovery.discover_ats.run_ats_discovery", return_value=zero_ats),
        patch("resume_agent.discovery.discover_jobspy.run_jobspy_discovery", return_value=zero_js),
    ):
        discover.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
                "--queue-dir",
                str(queue_dir),
                "--csv-path",
                str(csv_file),
                "--no-feeds",
                "--no-apis",
                "--no-harvest",
                "--no-stage",
            ]
        )
    mock_skip_feeds.assert_not_called()

    # daily_pipeline CLI pass-through for --feeds-only and --no-apis
    with patch.object(
        daily_pipeline,
        "run_daily_pipeline",
        return_value={
            "status": "completed",
            "discovered_count": 0,
            "prefilter_passed_count": 0,
            "stale_closed_count": 0,
            "tailored_count": 0,
            "drafted_count": 0,
            "ghosted_count": 0,
            "error_count": 0,
        },
    ) as mock_daily:
        rc = daily_pipeline.main(["--feeds-only", "--no-apis", "--discover-only", "--dry-run"])
    assert rc == 0
    assert mock_daily.call_args.kwargs["feeds_only"] is True
    assert mock_daily.call_args.kwargs["no_apis"] is True
