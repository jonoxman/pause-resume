import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from resume_agent.core import db
from resume_agent.discovery import discover_ats


class _FakeResponse:
    def __init__(
        self,
        payload=None,
        status_code: int = 200,
        *,
        json_error: Exception | None = None,
        text: str = "",
    ):
        self._payload = payload
        self.status_code = status_code
        self._json_error = json_error
        self.text = text

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _write_sources(
    path: Path,
    *,
    boards: list[dict],
    request_timeout_sec: float = 15,
    ats_delay_sec: float = 0,
    max_job_age_days: int | None = 30,
) -> Path:
    data = {
        "settings": {
            "request_timeout_sec": request_timeout_sec,
            "ats_delay_sec": ats_delay_sec,
            "resolve_aggregator_redirects": True,
            "max_job_age_days": max_job_age_days,
        },
        "ats_boards": boards,
        "jobspy_searches": {
            "enabled": False,
            "delay_between_queries_sec": 1,
            "queries": [],
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _recent_iso(days_ago: int = 2) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return dt.replace(microsecond=0).isoformat()


def _recent_epoch_ms(days_ago: int = 2) -> int:
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return int(dt.timestamp() * 1000)


def test_greenhouse_html_unescape_script_style_removal_and_formatting(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    long_tail = "X" * 7500
    escaped_html = (
        "&lt;style&gt;.hidden { display: none; }&lt;/style&gt;"
        "&lt;script&gt;window.secretTracker = 'bad_js';&lt;/script&gt;"
        "&lt;h2&gt;Role &amp;amp; Mission&lt;/h2&gt;"
        "&lt;p&gt;Build &lt;strong&gt;Python &amp;amp; PyTorch&lt;/strong&gt; systems.&lt;/p&gt;"
        f"&lt;p&gt;{long_tail}&lt;/p&gt;"
    )
    payload = {
        "jobs": [
            {
                "id": 400123,
                "title": "ML Engineer",
                "location": {"name": "Toronto, ON (Hybrid)"},
                "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/400123/?utm_source=x&gh_src=y",
                "updated_at": _recent_iso(1),
                "content": escaped_html,
            }
        ]
    }

    captured_calls = []

    def fake_get(url, **kwargs):
        captured_calls.append((url, kwargs))
        return _FakeResponse(payload)

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats == {"fetched": 1, "inserted": 1, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    assert len(captured_calls) == 1
    assert captured_calls[0][0] == "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs?content=true"
    assert captured_calls[0][1]["impersonate"] == "chrome"
    assert captured_calls[0][1]["timeout"] == 60.0

    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 1
    job = jobs[0]
    assert job["company"] == "Anthropic"
    assert job["role"] == "ML Engineer"
    assert job["job_id"] == "400123"
    assert job["location"] == "Toronto, ON (Hybrid)"
    assert job["workplace_type"] == "hybrid"
    assert job["ats_type"] == "greenhouse"
    assert job["requires_login"] == 0
    assert job["source"] == "ats:greenhouse:anthropic"
    assert job["canonical_url"] == "https://boards.greenhouse.io/anthropic/jobs/400123"
    assert job["apply_url"] is None

    raw = job["raw_text"]
    assert raw.startswith(
        "Company: Anthropic\n"
        "Role: ML Engineer\n"
        "Job ID: 400123\n"
        "Location: Toronto, ON (Hybrid)\n"
        "Workplace: hybrid\n"
        "Source URL: https://boards.greenhouse.io/anthropic/jobs/400123\n\n"
    )
    assert "secretTracker" not in raw
    assert "display: none" not in raw
    assert "Role & Mission" in raw
    assert "Python & PyTorch" in raw

    body_after_header = raw.split("\n\n", 1)[1]
    assert len(body_after_header) > 7000
    assert long_tail in body_after_header
    assert len(body_after_header) <= discover_ats.MAX_DESCRIPTION_CHARS

    runs = db.fetch_recent_discovery_runs(limit=5, db_path=db_file)
    assert len(runs) == 1
    assert runs[0]["source"] == "ats_poller"
    assert runs[0]["fetched_count"] == 1
    assert runs[0]["inserted_count"] == 1
    assert runs[0]["finished_at"] is not None


def test_lever_global_and_eu_endpoints_and_field_mapping(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Waabi", "ats": "lever", "slug": "waabi", "enabled": True},
            {"company": "Mistral", "ats": "lever", "slug": "mistral", "region": "eu", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    created_ms = _recent_epoch_ms(3)
    global_payload = [
        {
            "id": "lev-1",
            "text": "Research Engineer",
            "categories": {"location": "Toronto, ON"},
            "workplaceType": "on-site",
            "hostedUrl": "https://jobs.lever.co/waabi/lev-1/?lever-source=board",
            "applyUrl": "https://jobs.lever.co/waabi/lev-1/apply?utm_source=x",
            "createdAt": created_ms,
            "descriptionPlain": "Join Waabi autonomous driving research.",
            "lists": [
                {"text": "Qualifications", "content": "<li>Python</li><li>PyTorch</li>"},
            ],
            "additionalPlain": "Competitive benefits.",
        }
    ]
    eu_payload = [
        {
            "id": "lev-eu-1",
            "text": "Applied Scientist",
            "categories": {"location": "Paris, France"},
            "workplaceType": "remote",
            "hostedUrl": "https://jobs.eu.lever.co/mistral/lev-eu-1",
            "applyUrl": "https://jobs.eu.lever.co/mistral/lev-eu-1/",
            "createdAt": created_ms,
            "description": "<p>HTML fallback description</p><script>bad()</script>",
            "lists": [],
            "additional": "<p>Additional HTML details</p>",
        }
    ]

    requested_urls = []

    def fake_get(url, **kwargs):
        requested_urls.append(url)
        if "api.eu.lever.co" in url:
            return _FakeResponse(eu_payload)
        return _FakeResponse(global_payload)

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert sorted(requested_urls) == sorted(
        [
            "https://api.lever.co/v0/postings/waabi?mode=json",
            "https://api.eu.lever.co/v0/postings/mistral?mode=json",
        ]
    )
    assert stats == {"fetched": 2, "inserted": 2, "duplicates": 0, "skipped_stale": 0, "errors": 0}

    jobs = db.fetch_all_jobs(db_file)
    by_slug = {j["source"]: j for j in jobs}

    waabi = by_slug["ats:lever:waabi"]
    assert waabi["workplace_type"] == "onsite"
    assert waabi["canonical_url"] == "https://jobs.lever.co/waabi/lev-1"
    assert waabi["apply_url"] == "https://jobs.lever.co/waabi/lev-1/apply"
    assert waabi["posted_at"] is not None and waabi["posted_at"].endswith("+00:00")
    assert "Join Waabi autonomous driving research." in waabi["raw_text"]
    assert "Qualifications" in waabi["raw_text"]
    assert "Python" in waabi["raw_text"]
    assert "Competitive benefits." in waabi["raw_text"]

    mistral = by_slug["ats:lever:mistral"]
    assert mistral["workplace_type"] == "remote"
    assert mistral["canonical_url"] == "https://jobs.eu.lever.co/mistral/lev-eu-1"
    assert mistral["apply_url"] is None  # same as canonical after normalization
    assert "HTML fallback description" in mistral["raw_text"]
    assert "Additional HTML details" in mistral["raw_text"]
    assert "bad()" not in mistral["raw_text"]


def test_ashby_filters_unlisted_and_uses_html_fallback(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Cohere", "ats": "ashby", "slug": "cohere", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    payload = {
        "jobs": [
            {
                "id": "ash-hidden",
                "title": "Internal Stealth Role",
                "isListed": False,
                "location": "Toronto",
                "workplaceType": "Hybrid",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/ash-hidden",
                "publishedAt": _recent_iso(1),
                "descriptionPlain": "Should never be ingested",
            },
            {
                "id": "ash-live",
                "title": "AI Platform Engineer",
                "isListed": True,
                "location": "Toronto, Canada",
                "workplaceType": "Hybrid",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/ash-live?ashby_jid=ash-live",
                "applyUrl": "https://jobs.ashbyhq.com/cohere/ash-live/application",
                "publishedAt": _recent_iso(2),
                "descriptionPlain": "",
                "descriptionHtml": "<style>p{}</style><p>Build Cohere inference &amp; tooling.</p>",
            },
        ]
    }

    def fake_get(url, **kwargs):
        assert url == "https://api.ashbyhq.com/posting-api/job-board/cohere?includeCompensation=true"
        return _FakeResponse(payload)

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats == {"fetched": 1, "inserted": 1, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 1
    job = jobs[0]
    assert job["job_id"] == "ash-live"
    assert job["ats_type"] == "ashby"
    assert job["workplace_type"] == "hybrid"
    assert job["canonical_url"] == "https://jobs.ashbyhq.com/cohere/ash-live"
    assert job["apply_url"] == "https://jobs.ashbyhq.com/cohere/ash-live/application"
    assert "Build Cohere inference & tooling." in job["raw_text"]
    assert "p{}" not in job["raw_text"]


def test_max_job_age_days_skips_stale_jobs(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Cohere", "ats": "ashby", "slug": "cohere", "enabled": True},
        ],
        max_job_age_days=30,
    )
    db_file = tmp_path / "jobs.db"

    payload = {
        "jobs": [
            {
                "id": "stale-1",
                "title": "Old ML Role",
                "isListed": True,
                "location": "Remote",
                "workplaceType": "Remote",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/stale-1",
                "publishedAt": _recent_iso(45),
                "descriptionPlain": "Too old.",
            },
            {
                "id": "fresh-1",
                "title": "Fresh ML Role",
                "isListed": True,
                "location": "Toronto",
                "workplaceType": "Hybrid",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/fresh-1",
                "publishedAt": _recent_iso(5),
                "descriptionPlain": "Fresh role.",
            },
            {
                "id": "nodate-1",
                "title": "Undated ML Role",
                "isListed": True,
                "location": "Toronto",
                "workplaceType": "Onsite",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/nodate-1",
                "publishedAt": None,
                "descriptionPlain": "No date provided, should still insert.",
            },
        ]
    }

    with patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeResponse(payload)):
        stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats == {"fetched": 3, "inserted": 2, "duplicates": 0, "skipped_stale": 1, "errors": 0}
    jobs = db.fetch_all_jobs(db_file)
    assert [j["job_id"] for j in jobs] == ["fresh-1", "nodate-1"]


def test_per_board_error_isolation_and_rate_delay(tmp_path: Path, caplog):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "MissingCo", "ats": "greenhouse", "slug": "missing", "enabled": True},
            {"company": "ThrottledCo", "ats": "lever", "slug": "throttled", "enabled": True},
            {"company": "TimeoutCo", "ats": "ashby", "slug": "timeoutco", "enabled": True},
            {"company": "BadJsonCo", "ats": "greenhouse", "slug": "badjson", "enabled": True},
            {"company": "GoodCo", "ats": "ashby", "slug": "goodco", "enabled": True},
        ],
        ats_delay_sec=0.5,
    )
    db_file = tmp_path / "jobs.db"

    def fake_get(url, **kwargs):
        if "missing" in url:
            return _FakeResponse({}, status_code=404)
        if "throttled" in url:
            return _FakeResponse({}, status_code=429)
        if "timeoutco" in url:
            raise TimeoutError("Read timed out")
        if "badjson" in url:
            return _FakeResponse(None, status_code=200, json_error=json.JSONDecodeError("bad", "x", 0))
        return _FakeResponse(
            {
                "jobs": [
                    {
                        "id": "good-1",
                        "title": "ML Engineer",
                        "location": "Remote",
                        "workplaceType": "Remote",
                        "jobUrl": "https://jobs.ashbyhq.com/goodco/good-1",
                        "publishedAt": _recent_iso(1),
                        "descriptionPlain": "Healthy board.",
                    }
                ]
            }
        )

    with caplog.at_level(logging.WARNING, logger="discover_ats"):
        with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
            with patch("resume_agent.discovery.discover_ats.time.sleep") as mock_sleep:
                stats = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert stats == {"fetched": 1, "inserted": 1, "duplicates": 0, "skipped_stale": 0, "errors": 4}
    assert mock_sleep.call_count == 6
    assert all(0 < c.args[0] <= 1.0 for c in mock_sleep.call_args_list)
    assert len(caplog.records) == 4
    assert len(db.fetch_all_jobs(db_file)) == 1


def test_filters_and_disabled_boards(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Scale AI", "ats": "greenhouse", "slug": "scaleai", "enabled": True},
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": False},
            {"company": "Cohere", "ats": "ashby", "slug": "cohere", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    called_urls = []

    def fake_get(url, **kwargs):
        called_urls.append(url)
        if "greenhouse" in url:
            return _FakeResponse(
                {
                    "jobs": [
                        {
                            "id": "s1",
                            "title": "AI Engineer",
                            "location": {"name": "Remote"},
                            "absolute_url": "https://boards.greenhouse.io/scaleai/jobs/s1",
                            "updated_at": _recent_iso(1),
                            "content": "<p>Scale</p>",
                        }
                    ]
                }
            )
        return _FakeResponse({"jobs": []})

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats_comp = discover_ats.run_ats_discovery(
            sources_path=sources,
            db_path=db_file,
            company_filter="SCALEAI",
            record_run=False,
        )
    assert stats_comp["fetched"] == 1
    assert called_urls == ["https://boards-api.greenhouse.io/v1/boards/scaleai/jobs?content=true"]

    called_urls.clear()
    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        discover_ats.run_ats_discovery(
            sources_path=sources,
            db_path=db_file,
            ats_filter="greenhouse",
            record_run=False,
        )
    # Disabled Anthropic board must remain skipped
    assert called_urls == ["https://boards-api.greenhouse.io/v1/boards/scaleai/jobs?content=true"]


def test_cli_dry_run_leaves_db_untouched(tmp_path: Path, capsys):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Cohere", "ats": "ashby", "slug": "cohere", "enabled": True},
        ],
    )
    missing_db = tmp_path / "never_created.db"

    payload = {
        "jobs": [
            {
                "id": "dry-1",
                "title": "ML Engineer",
                "location": "Toronto",
                "workplaceType": "Hybrid",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/dry-1",
                "publishedAt": _recent_iso(1),
                "descriptionPlain": "Dry run job.",
            }
        ]
    }

    with patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeResponse(payload)):
        discover_ats.main(
            [
                "--sources-path",
                str(sources),
                "--db-path",
                str(missing_db),
                "--ats",
                "ashby",
                "--company",
                "cohere",
                "--dry-run",
            ]
        )

    assert not missing_db.exists()
    out = capsys.readouterr().out
    assert "[DRY RUN]" in out
    assert "Fetched: 1" in out
    assert "Inserted: 0" in out


def test_repeat_run_dedupe_preserves_tailored_row_and_updates_last_seen_at(tmp_path: Path):
    sources = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    payload = {
        "jobs": [
            {
                "id": "9001",
                "title": "Applied ML Engineer",
                "location": {"name": "San Francisco, CA"},
                "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/9001",
                "updated_at": _recent_iso(2),
                "content": "<p>Build safe AI systems.</p>",
            }
        ]
    }

    with patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeResponse(payload)):
        first = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)
    assert first == {"fetched": 1, "inserted": 1, "duplicates": 0, "skipped_stale": 0, "errors": 0}

    row_id = db.fetch_all_jobs(db_file)[0]["id"]
    db.update_tailoring_result(
        row_id,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong match",
        tailored_tex_path="tailored_resumes/anthropic.tex",
        tailored_pdf_path="tailored_resumes/anthropic.pdf",
        db_path=db_file,
    )

    old_seen = "2020-01-01T00:00:00+00:00"
    conn = sqlite3.connect(str(db_file))
    try:
        with conn:
            conn.execute("UPDATE jobs SET last_seen_at = ? WHERE id = ?", (old_seen, row_id))
    finally:
        conn.close()

    with patch("resume_agent.discovery.discover_ats.requests.get", return_value=_FakeResponse(payload)):
        second = discover_ats.run_ats_discovery(sources_path=sources, db_path=db_file)

    assert second == {"fetched": 1, "inserted": 0, "duplicates": 1, "skipped_stale": 0, "errors": 0}

    refreshed = db.get_job(row_id, db_path=db_file)
    assert refreshed is not None
    assert refreshed["status"] == "TAILORED"
    assert refreshed["fit_score"] == 9
    assert refreshed["fit_reason"] == "Strong match"
    assert refreshed["tailored_tex_path"] == "tailored_resumes/anthropic.tex"
    assert refreshed["tailored_pdf_path"] == "tailored_resumes/anthropic.pdf"
    assert refreshed["last_seen_at"] != old_seen


def test_greenhouse_eu_board_url_and_cli_enforces_company_overrides(tmp_path: Path):
    assert (
        discover_ats._build_board_url({"ats": "greenhouse", "slug": "euroco", "region": "eu"})
        == "https://boards-api.eu.greenhouse.io/v1/boards/euroco/jobs?content=true"
    )
    assert (
        discover_ats._build_board_url({"ats": "greenhouse", "slug": "usco", "region": "global"})
        == "https://boards-api.greenhouse.io/v1/boards/usco/jobs?content=true"
    )

    db_file = tmp_path / "ats_cli.db"
    sources_file = tmp_path / "sources.yaml"
    filters_file = tmp_path / "filters.yaml"
    sources_file.write_text(
        "settings:\n"
        "  request_timeout_sec: 10\n"
        "  ats_delay_sec: 0\n"
        "  ats_max_workers: 2\n"
        "  resolve_aggregator_redirects: true\n"
        "  max_job_age_days: 30\n"
        "ats_boards:\n"
        "  - ats: greenhouse\n"
        "    slug: blockedco\n"
        "    company: BlockedCo\n"
        "    region: eu\n"
        "jobspy_searches:\n"
        "  enabled: false\n"
        "  delay_between_queries_sec: 0\n"
        "  queries: []\n",
        encoding="utf-8",
    )
    filters_file.write_text(
        "active_profile: default\n"
        "profiles:\n"
        "  default:\n"
        "    target_role_summary: 'Software Engineer'\n"
        "    title_include: ['Engineer']\n"
        "    title_exclude: []\n"
        "    keywords_any: ['Python']\n"
        "    min_keyword_matches: 1\n"
        "    keywords_exclude: []\n"
        "    max_years_experience: 5\n"
        "    allowed_locations: []\n"
        "    blocked_companies: ['BlockedCo']\n"
        "    preferred_companies: []\n"
        "    min_llm_fit_score: 6\n"
        "    custom_llm_notes: 'test'\n",
        encoding="utf-8",
    )
    db.upsert_company_override("BlockedCo", "blocked", reason="test", db_path=db_file)

    with patch("resume_agent.discovery.discover_ats.requests.get") as mock_get:
        discover_ats.main(
            [
                "--sources-path",
                str(sources_file),
                "--filters-path",
                str(filters_file),
                "--db-path",
                str(db_file),
            ]
        )
    mock_get.assert_not_called()


def test_poll_new_ats_providers_and_detail_enrichment(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "Visa", "ats": "smartrecruiters", "slug": "visa", "enabled": True},
            {"company": "WorkCo", "ats": "workable", "slug": "workco", "enabled": True},
            {"company": "RecCo", "ats": "recruitee", "slug": "recco", "enabled": True},
            {"company": "RipCo", "ats": "rippling", "slug": "ripco", "enabled": True},
            {
                "company": "Nvidia",
                "ats": "workday",
                "slug": "nvidia|wd5|NVIDIAExternalCareerSite",
                "enabled": True,
            },
        ],
    )

    def fake_get(url, **kwargs):
        if url == "https://api.smartrecruiters.com/v1/companies/visa/postings":
            return _FakeResponse(
                {
                    "content": [
                        {
                            "id": "sr-100",
                            "name": "ML Engineer",
                            "releasedDate": _recent_iso(1),
                            "location": {"city": "Austin", "region": "TX", "country": "US", "remote": False},
                        }
                    ]
                }
            )
        if url == "https://api.smartrecruiters.com/v1/companies/visa/postings/sr-100":
            return _FakeResponse(
                {"jobAd": {"sections": {"jobDescription": {"title": "Role", "text": "<p>Python and PyTorch</p>"}}}}
            )
        if url == "https://apply.workable.com/api/v3/accounts/workco/jobs/WK1":
            return _FakeResponse({"description": "<p>Build distributed systems.</p>"})
        if url == "https://recco.recruitee.com/api/offers/":
            return _FakeResponse(
                {
                    "offers": [
                        {
                            "id": 99,
                            "slug": "ai-eng",
                            "title": "AI Engineer",
                            "location": "Remote",
                            "remote": True,
                            "published_at": _recent_iso(1),
                            "description": "<p>LLM systems</p>",
                        }
                    ]
                }
            )
        if url == "https://ats.rippling.com/api/board/ripco/jobs":
            return _FakeResponse(
                [
                    {
                        "uuid": "rip-9",
                        "name": "Data Engineer",
                        "workLocation": {"label": "Toronto, ON"},
                        "createdOn": _recent_iso(1),
                        "description": {"role": "<p>SQL pipelines</p>"},
                    }
                ]
            )
        if (
            url
            == "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/job/Santa-Clara/AI_JR1"
        ):
            return _FakeResponse(
                {
                    "jobPostingInfo": {
                        "jobReqId": "JR1",
                        "jobDescription": "<p>CUDA and Deep Learning</p>",
                        "location": "Santa Clara, CA",
                        "startDate": _recent_iso(1),
                    }
                }
            )
        raise AssertionError(f"Unexpected GET URL: {url}")

    def fake_post(url, **kwargs):
        if url == "https://apply.workable.com/api/v3/accounts/workco/jobs":
            return _FakeResponse(
                {
                    "results": [
                        {
                            "shortcode": "WK1",
                            "title": "Backend Engineer",
                            "remote": True,
                            "published": _recent_iso(1),
                            "location": {"city": "Remote", "country": "US"},
                        }
                    ]
                }
            )
        if url == "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs":
            return _FakeResponse(
                {
                    "jobPostings": [
                        {
                            "title": "AI Researcher",
                            "externalPath": "/job/Santa-Clara/AI_JR1",
                            "locationsText": "US, CA, Santa Clara",
                            "bulletFields": ["JR1"],
                        }
                    ]
                }
            )
        raise AssertionError(f"Unexpected POST URL: {url}")

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get),
        patch("resume_agent.discovery.discover_ats.requests.post", side_effect=fake_post),
    ):
        stats = discover_ats.run_ats_discovery(
            sources_path=sources_file,
            db_path=db_file,
            record_run=False,
        )

    assert stats["fetched"] == 5
    assert stats["inserted"] == 5
    assert stats["errors"] == 0

    by_ats = {j["ats_type"]: j for j in db.fetch_all_jobs(db_file)}
    assert set(by_ats.keys()) == {"smartrecruiters", "workable", "recruitee", "rippling", "workday"}
    assert "Python and PyTorch" in by_ats["smartrecruiters"]["raw_text"]
    assert "Build distributed systems." in by_ats["workable"]["raw_text"]
    assert "LLM systems" in by_ats["recruitee"]["raw_text"]
    assert "SQL pipelines" in by_ats["rippling"]["raw_text"]
    assert "CUDA and Deep Learning" in by_ats["workday"]["raw_text"]
    assert by_ats["workday"]["requires_login"] == 1
    assert by_ats["workable"]["requires_login"] == 0


def test_poll_pinpoint_breezy_personio_and_teamtailor_boards(tmp_path: Path):
    sources_file = _write_sources(
        tmp_path / "sources.yaml",
        boards=[
            {"company": "PinCo", "ats": "pinpoint", "slug": "pinco", "enabled": True},
            {"company": "BreezyCo", "ats": "breezy", "slug": "breezyco", "enabled": True},
            {"company": "PersonioCo", "ats": "personio", "slug": "personioco", "region": "eu", "enabled": True},
            {"company": "TeamCo", "ats": "teamtailor", "slug": "teamco", "enabled": True},
        ],
    )
    db_file = tmp_path / "jobs.db"

    recent_iso = _recent_iso(2)
    recent_rfc = "Tue, 01 Dec 2026 12:00:00 +0000"

    pinpoint_payload = {
        "data": [
            {
                "id": "pin-1",
                "title": "ML Engineer",
                "url": "https://pinco.pinpointhq.com/en/postings/pin-1",
                "location": {
                    "name": "Main Office",
                    "city": "Waterloo",
                    "province": "ON",
                    "country_name": "Canada",
                },
                "workplace_type": "hybrid",
                "description": "<p>Build ML systems.</p>",
                "posted_at": None,
            }
        ]
    }
    breezy_payload = [
        {
            "id": "raw-999",
            "friendly_id": "bz-ai-1",
            "name": "AI Engineer",
            "url": "https://breezyco.breezy.hr/p/bz-ai-1",
            "published_date": recent_iso,
            "location": {
                "name": "Toronto, Canada",
                "is_remote": True,
                "remote_details": {"value": "Hybrid"},
            },
        }
    ]
    breezy_detail_html = (
        "<html><body><nav>Menu</nav>"
        "<div class='description'><p>Train PyTorch models at BreezyCo.</p></div>"
        "</body></html>"
    )
    personio_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <workzag-jobs>
      <position>
        <id>per-10</id>
        <name>Applied Scientist</name>
        <office>Munich</office>
        <additionalOffices><office>Remote</office></additionalOffices>
        <createdAt>{recent_iso}</createdAt>
        <jobDescriptions>
          <jobDescription>
            <name>About</name>
            <value>&lt;p&gt;Computational biology pipelines.&lt;/p&gt;</value>
          </jobDescription>
        </jobDescriptions>
      </position>
    </workzag-jobs>"""
    teamtailor_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:tt="https://teamtailor.com/locations">
      <channel>
        <title>TeamCo - Jobs</title>
        <item>
          <title>Platform Engineer</title>
          <link>https://teamco.teamtailor.com/jobs/444-platform-engineer</link>
          <pubDate>{recent_rfc}</pubDate>
          <tt:locations><tt:location><tt:city>Ottawa</tt:city><tt:country>Canada</tt:country></tt:location></tt:locations>
          <tt:remoteStatus>remote</tt:remoteStatus>
          <content:encoded>&lt;p&gt;Kubernetes and Python.&lt;/p&gt;</content:encoded>
        </item>
      </channel>
    </rss>"""

    def fake_get(url, **kwargs):
        if url == "https://pinco.pinpointhq.com/postings.json":
            return _FakeResponse(pinpoint_payload)
        if url == "https://breezyco.breezy.hr/json":
            return _FakeResponse(breezy_payload)
        if url == "https://breezyco.breezy.hr/p/bz-ai-1":
            assert kwargs.get("impersonate") == "chrome"
            return _FakeResponse(text=breezy_detail_html)
        if url == "https://personioco.jobs.personio.de/xml":
            return _FakeResponse(text=personio_xml)
        if url == "https://teamco.teamtailor.com/jobs.rss":
            return _FakeResponse(text=teamtailor_rss)
        raise AssertionError(f"Unexpected GET URL: {url}")

    with patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get):
        stats = discover_ats.run_ats_discovery(
            sources_path=sources_file,
            db_path=db_file,
            record_run=False,
        )

    assert stats == {"fetched": 4, "inserted": 4, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    by_ats = {j["ats_type"]: j for j in db.fetch_all_jobs(db_file)}
    assert set(by_ats.keys()) == {"pinpoint", "breezy", "personio", "teamtailor"}

    assert by_ats["pinpoint"]["location"] == "Waterloo, ON, Canada"
    assert by_ats["pinpoint"]["posted_at"] is None
    assert "Build ML systems." in by_ats["pinpoint"]["raw_text"]

    assert by_ats["breezy"]["workplace_type"] == "hybrid"
    assert by_ats["breezy"]["job_id"] == "breezyco:bz-ai-1"
    assert "Train PyTorch models at BreezyCo." in by_ats["breezy"]["raw_text"]
    assert "Menu" not in by_ats["breezy"]["raw_text"]

    assert by_ats["personio"]["location"] == "Munich; Remote"
    assert by_ats["personio"]["canonical_url"] == "https://personioco.jobs.personio.de/job/per-10"
    assert "Computational biology pipelines." in by_ats["personio"]["raw_text"]

    assert by_ats["teamtailor"]["location"] == "Ottawa, Canada"
    assert by_ats["teamtailor"]["workplace_type"] == "remote"
    assert by_ats["teamtailor"]["job_id"] == "444-platform-engineer"
    assert by_ats["teamtailor"]["posted_at"] == "2026-12-01T12:00:00+00:00"
    assert "Kubernetes and Python." in by_ats["teamtailor"]["raw_text"]


def test_workday_bounded_pagination_stops_at_cap_and_total(tmp_path: Path):
    sources_path = tmp_path / "sources.yaml"
    data = {
        "settings": {
            "request_timeout_sec": 10,
            "ats_delay_sec": 0,
            "resolve_aggregator_redirects": True,
            "max_job_age_days": 30,
            "workday_max_jobs": 25,
        },
        "ats_boards": [
            {
                "company": "BigCorp",
                "ats": "workday",
                "slug": "bigcorp|wd5|External",
                "enabled": True,
            }
        ],
        "jobspy_searches": {"enabled": False, "delay_between_queries_sec": 1, "queries": []},
    }
    sources_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    db_file = tmp_path / "jobs.db"

    offsets_seen: list[int] = []

    def fake_post(url, json=None, **kwargs):
        offset = int((json or {}).get("offset", 0))
        offsets_seen.append(offset)
        page_items = [
            {
                "title": f"Engineer {offset + i}",
                "externalPath": f"/job/City/Eng_{offset + i}",
                "locationsText": "Toronto, Canada",
                "bulletFields": [f"REQ-{offset + i}"],
                "jobDescription": "<p>Python role</p>",
            }
            for i in range(20)
        ]
        return _FakeResponse({"total": 55, "jobPostings": page_items})

    with patch("resume_agent.discovery.discover_ats.requests.post", side_effect=fake_post):
        stats = discover_ats.run_ats_discovery(
            sources_path=sources_path,
            db_path=db_file,
            record_run=False,
        )

    assert offsets_seen == [0, 20]
    assert stats["fetched"] == 25
    assert stats["inserted"] == 25

    # Verify stopping early when offset >= total
    offsets_seen.clear()
    db_file2 = tmp_path / "jobs2.db"

    def fake_post_small_total(url, json=None, **kwargs):
        offset = int((json or {}).get("offset", 0))
        offsets_seen.append(offset)
        count = 20 if offset == 0 else 3
        return _FakeResponse(
            {
                "total": 23,
                "jobPostings": [
                    {
                        "title": f"Role {offset + i}",
                        "externalPath": f"/job/City/Role_{offset + i}",
                        "locationsText": "Remote",
                        "bulletFields": [f"R-{offset + i}"],
                        "jobDescription": "<p>ML</p>",
                    }
                    for i in range(count)
                ],
            }
        )

    with patch("resume_agent.discovery.discover_ats.requests.post", side_effect=fake_post_small_total):
        stats2 = discover_ats.run_ats_discovery(
            sources_path=sources_path,
            db_path=db_file2,
            record_run=False,
        )

    assert offsets_seen == [0, 20]
    assert stats2["fetched"] == 23
    assert stats2["inserted"] == 23


def test_fetch_board_jobs_retries_transient_curl28_and_503_with_bulk_timeout():
    board = {"company": "Cloudflare", "ats": "greenhouse", "slug": "cloudflare", "enabled": True}
    attempts = {"count": 0}
    seen_timeouts: list[float] = []
    sleep_delays: list[float] = []

    def fake_get(url, **kwargs):
        attempts["count"] += 1
        seen_timeouts.append(kwargs["timeout"])
        if attempts["count"] == 1:
            raise RuntimeError(
                "curl: (28) Operation timed out after 20174 milliseconds with 1962447 bytes received"
            )
        if attempts["count"] == 2:
            return _FakeResponse({}, status_code=503)
        return _FakeResponse(
            {
                "jobs": [
                    {
                        "id": 101,
                        "title": "Systems Engineer",
                        "absolute_url": "https://boards.greenhouse.io/cloudflare/jobs/101",
                        "location": {"name": "Remote"},
                        "content": "<p>Systems</p>",
                    }
                ]
            }
        )

    with (
        patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get),
        patch("resume_agent.discovery.discover_ats.time.sleep", side_effect=sleep_delays.append),
    ):
        jobs = discover_ats._fetch_board_jobs(board, timeout_sec=20.0)

    assert attempts["count"] == 3
    assert seen_timeouts == [60.0, 60.0, 60.0]
    assert sleep_delays == [0.5, 1.0]
    assert len(jobs) == 1
    assert jobs[0]["role"] == "Systems Engineer"


def test_fetch_board_jobs_does_not_retry_404_422_and_preserves_sub_5s_timeout():
    board = {"company": "NoRetryCo", "ats": "lever", "slug": "noretryco", "enabled": True}
    for status in (404, 422):
        attempts = {"count": 0}
        seen_timeouts: list[float] = []

        def fake_get(url, **kwargs):
            attempts["count"] += 1
            seen_timeouts.append(kwargs["timeout"])
            return _FakeResponse({}, status_code=status)

        with (
            patch("resume_agent.discovery.discover_ats.requests.get", side_effect=fake_get),
            patch("resume_agent.discovery.discover_ats.time.sleep") as mock_sleep,
        ):
            try:
                discover_ats._fetch_board_jobs(board, timeout_sec=2.5)
                raise AssertionError(f"Expected RuntimeError for HTTP {status}")
            except RuntimeError as exc:
                assert f"HTTP {status}" in str(exc)

        assert attempts["count"] == 1
        assert seen_timeouts == [2.5]
        mock_sleep.assert_not_called()
