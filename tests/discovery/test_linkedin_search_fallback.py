"""Unit tests for resume_agent.discovery.linkedin_search_fallback."""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest

from resume_agent.discovery import linkedin_search_fallback as lsf


class _StubDDGS:
    def __init__(self, items: list[dict[str, Any]], captured_queries: list[str] | None = None):
        self._items = items
        self._captured_queries = captured_queries

    def text(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        if self._captured_queries is not None:
            self._captured_queries.append(query)
        return list(self._items)


@pytest.mark.parametrize(
    ("search_term", "location", "is_remote", "expected"),
    [
        (
            "Machine Learning Engineer",
            "",
            False,
            "site:linkedin.com/jobs/view Machine Learning Engineer",
        ),
        (
            "Machine Learning Engineer",
            "Toronto, ON",
            False,
            'site:linkedin.com/jobs/view Machine Learning Engineer "Toronto, ON"',
        ),
        (
            "Machine Learning Engineer",
            "Toronto, ON",
            True,
            'site:linkedin.com/jobs/view Machine Learning Engineer "Toronto, ON" "Remote"',
        ),
        (
            "Machine Learning Engineer",
            "Remote",
            True,
            'site:linkedin.com/jobs/view Machine Learning Engineer "Remote"',
        ),
        (
            "Remote ML Engineer",
            "Canada",
            True,
            'site:linkedin.com/jobs/view Remote ML Engineer "Canada"',
        ),
    ],
)
def test_query_formatting(
    search_term: str,
    location: str,
    is_remote: bool,
    expected: str,
):
    captured: list[str] = []
    client = _StubDDGS([], captured_queries=captured)
    rows = lsf.search_linkedin_jobs_via_ddgs(
        search_term=search_term,
        location=location,
        is_remote=is_remote,
        ddgs_client=client,
    )
    assert rows == []
    assert captured
    assert captured[0] == expected


@pytest.mark.parametrize(
    ("raw_title", "expected_role", "expected_company", "expected_loc"),
    [
        (
            "Acme AI hiring Machine Learning Engineer in Toronto, ON | LinkedIn",
            "Machine Learning Engineer",
            "Acme AI",
            "Toronto, ON",
        ),
        (
            "Acme AI hiring VP in Engineering in Waterloo, ON | LinkedIn",
            "VP in Engineering",
            "Acme AI",
            "Waterloo, ON",
        ),
        (
            "Acme AI hiring Applied Scientist | LinkedIn",
            "Applied Scientist",
            "Acme AI",
            "",
        ),
        (
            "Senior Backend Engineer - Beta Corp - Vancouver, BC | LinkedIn",
            "Senior Backend Engineer",
            "Beta Corp",
            "Vancouver, BC",
        ),
        (
            "Data Scientist - Example Corp | LinkedIn",
            "Data Scientist",
            "Example Corp",
            "",
        ),
        (
            "Staff Engineer at Gamma Inc - LinkedIn",
            "Staff Engineer",
            "Gamma Inc",
            "",
        ),
        (
            "Platform Engineer | LinkedIn",
            "Platform Engineer",
            "Unknown",
            "",
        ),
    ],
)
def test_serp_title_patterns(
    raw_title: str,
    expected_role: str,
    expected_company: str,
    expected_loc: str,
):
    client = _StubDDGS(
        [
            {
                "href": "https://www.linkedin.com/jobs/view/4123456789",
                "title": raw_title,
                "body": "Build   distributed\n\nsystems.",
            }
        ]
    )
    rows = lsf.search_linkedin_jobs_via_ddgs(
        search_term="Engineer",
        location="",
        ddgs_client=client,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == expected_role
    assert row["company"] == expected_company
    assert row["location"] == expected_loc
    assert row["description"] == (
        f"{expected_role} at {expected_company} ({expected_loc}). Build distributed systems."
    )


def test_country_subdomain_canonicalization_and_slug_fallback():
    client = _StubDDGS(
        [
            {
                "href": "https://ca.linkedin.com/jobs/view/ml-engineer-at-acme-4123456789?trk=public_jobs_topcard-title",
                "title": "Acme hiring ML Engineer in Toronto, ON | LinkedIn",
                "snippet": "Great role.",
            },
            {
                "href": "https://uk.linkedin.com/jobs/view/9876543210/?refId=xyz",
                "title": "Data Engineer - London Co | LinkedIn",
                "body": "",
            },
            {
                "href": "https://www.linkedin.com/jobs/view/staff-ml-at-zeta?utm_source=bing",
                "title": "Staff ML at Zeta | LinkedIn",
                "body": "Remote friendly.",
            },
        ]
    )
    rows = lsf.search_linkedin_jobs_via_ddgs(
        search_term="ML Engineer",
        location="Canada",
        ddgs_client=client,
    )
    assert len(rows) == 3

    assert rows[0]["id"] == "4123456789"
    assert rows[0]["job_url"] == "https://www.linkedin.com/jobs/view/4123456789"
    assert rows[0]["site"] == "linkedin"
    assert rows[0]["job_url_direct"] == ""
    assert rows[0]["date_posted"] is None
    assert rows[0]["is_easy_apply"] is False
    assert rows[0]["_from_ddgs_fallback"] is True

    assert rows[1]["id"] == "9876543210"
    assert rows[1]["job_url"] == "https://www.linkedin.com/jobs/view/9876543210"
    assert rows[1]["location"] == "Canada"
    assert rows[1]["description"] == "Data Engineer at London Co (Canada)"

    assert rows[2]["id"] == ""
    assert rows[2]["job_url"] == "https://www.linkedin.com/jobs/view/staff-ml-at-zeta"
    assert rows[2]["is_remote"] is True


def test_filters_non_job_urls_and_deduplicates():
    client = _StubDDGS(
        [
            {"href": "https://www.linkedin.com/jobs/search?keywords=ml", "title": "Search"},
            {"href": "https://www.linkedin.com/company/acme", "title": "Acme"},
            {"href": "https://www.linkedin.com/in/johndoe", "title": "John Doe"},
            {"href": "https://www.linkedin.com/pulse/some-article", "title": "Article"},
            {"href": "https://www.linkedin.com/jobs/view/", "title": "Empty"},
            {"href": "https://example.com/jobs/view/1234567", "title": "Wrong domain"},
            {"href": "https://www.bing.com/aclick?ld=123", "title": "Ad"},
            {
                "href": "https://www.linkedin.com/jobs/view/4123456789?trk=1",
                "title": "Acme hiring ML Engineer | LinkedIn",
                "body": "First copy",
            },
            {
                "href": "https://ca.linkedin.com/jobs/view/ml-engineer-4123456789?trk=2",
                "title": "Acme hiring ML Engineer | LinkedIn",
                "body": "Duplicate ID",
            },
            {
                "href": "https://www.linkedin.com/jobs/view/5123456789",
                "title": "Beta hiring AI Engineer | LinkedIn",
                "body": "Second job",
            },
        ]
    )
    rows = lsf.search_linkedin_jobs_via_ddgs(
        search_term="ML",
        results_wanted=20,
        ddgs_client=client,
    )
    assert len(rows) == 2
    assert [r["id"] for r in rows] == ["4123456789", "5123456789"]


def test_caps_results_to_results_wanted():
    client = _StubDDGS(
        [
            {
                "href": "https://www.linkedin.com/jobs/view/4123456789",
                "title": "Acme hiring ML Engineer | LinkedIn",
                "body": "First",
            },
            {
                "href": "https://www.linkedin.com/jobs/view/5123456789",
                "title": "Beta hiring AI Engineer | LinkedIn",
                "body": "Second",
            },
            {
                "href": "https://www.linkedin.com/jobs/view/6123456789",
                "title": "Gamma hiring Data Engineer | LinkedIn",
                "body": "Third",
            },
        ]
    )
    rows = lsf.search_linkedin_jobs_via_ddgs(
        search_term="ML",
        results_wanted=2,
        ddgs_client=client,
    )
    assert len(rows) == 2
    assert [r["id"] for r in rows] == ["4123456789", "5123456789"]


def test_proxy_passthrough_and_typeerror_fallback():
    seen_kwargs: list[dict[str, Any]] = []

    class _FakeDDGS:
        def __init__(self, **kwargs: Any):
            seen_kwargs.append(kwargs)

        def text(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    with patch.object(lsf, "DDGS", _FakeDDGS):
        lsf.search_linkedin_jobs_via_ddgs(
            search_term="ML",
            proxies=["127.0.0.1:8080"],
            timeout=15,
        )
        lsf.search_linkedin_jobs_via_ddgs(
            search_term="ML",
            proxies=["socks5://127.0.0.1:1080"],
            timeout=15,
        )
        lsf.search_linkedin_jobs_via_ddgs(
            search_term="ML",
            proxies=["localhost"],
            timeout=15,
        )

    assert seen_kwargs == [
        {"proxy": "http://127.0.0.1:8080", "timeout": 15},
        {"proxy": "socks5://127.0.0.1:1080", "timeout": 15},
        {"timeout": 15},
    ]

    class _ZeroArgDDGS:
        def __init__(self):
            pass

        def text(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [
                {
                    "href": "https://www.linkedin.com/jobs/view/1234567",
                    "title": "Acme hiring Engineer | LinkedIn",
                    "body": "",
                }
            ]

    with patch.object(lsf, "DDGS", _ZeroArgDDGS):
        rows = lsf.search_linkedin_jobs_via_ddgs(
            search_term="Engineer",
            proxies=["127.0.0.1:8080"],
            timeout=10,
        )
    assert len(rows) == 1
    assert rows[0]["id"] == "1234567"


def test_fail_open_on_exception(caplog: pytest.LogCaptureFixture):
    class _BrokenDDGS:
        def text(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
            raise RuntimeError("boom")

    with (
        caplog.at_level(logging.WARNING),
        patch.object(
            lsf.harvest_boards,
            "_search_query_with_fallback",
            side_effect=RuntimeError("network down"),
        ),
    ):
        rows = lsf.search_linkedin_jobs_via_ddgs(
            search_term="ML",
            ddgs_client=_BrokenDDGS(),
        )
    assert rows == []
    assert any("LinkedIn ddgs search fallback failed" in rec.message for rec in caplog.records)


def test_parse_serp_title_splits_dashes_pipes_and_strips_ellipsis():
    role, company, loc = lsf._parse_serp_title("AI Engineer - BuzzClan — Toronto ...")
    assert role == "AI Engineer"
    assert company == "BuzzClan"
    assert loc == "Toronto"

    role2, company2, loc2 = lsf._parse_serp_title(
        "ML Engineer | Centraprise — Toronto, Ontario … | LinkedIn"
    )
    assert role2 == "ML Engineer"
    assert company2 == "Centraprise"
    assert loc2 == "Toronto, Ontario"


def test_recover_from_snippet_apply_for_and_is_seeking():
    role, company, loc = lsf.recover_from_snippet(
        "Apply for Senior Machine Learning Engineer at Acme AI in Toronto, ON. Full-time role.",
        current_role="Senior Machine Learning...",
        current_company="Unknown",
        current_location="",
        title_truncated=True,
    )
    assert role == "Senior Machine Learning Engineer"
    assert company == "Acme AI"
    assert loc == "Toronto, ON"

    role2, company2, _ = lsf.recover_from_snippet(
        "Job Description Vertex Labs is seeking a Staff Engineer to join our team.",
        current_role="Staff Engineer",
        current_company="Unknown",
        title_truncated=False,
    )
    assert role2 == "Staff Engineer"
    assert company2 == "Vertex Labs"


def test_extract_company_from_linkedin_url():
    assert (
        lsf.extract_company_from_linkedin_url(
            "https://www.linkedin.com/jobs/view/senior-ai-engineer-at-google-deepmind-4123456789"
        )
        == "Google Deepmind"
    )
    assert (
        lsf.extract_company_from_linkedin_url(
            "https://www.linkedin.com/jobs/view/4123456789"
        )
        == ""
    )


def test_ddgs_recovers_company_from_snippet_and_url_slug():
    fake_items = [
        {
            "title": "Senior AI...",
            "href": "https://www.linkedin.com/jobs/view/senior-ai-engineer-at-ignored-co-111222333",
            "body": "Apply for Senior AI Engineer at SnippetCorp in Remote. Great benefits.",
        },
        {
            "title": "Staff Data Scientist",
            "href": "https://www.linkedin.com/jobs/view/staff-data-scientist-at-cloud-nine-ai-444555666",
            "body": "Build cool models.",
        },
    ]
    with patch.object(lsf.harvest_boards, "_search_query_with_fallback", return_value=fake_items):
        rows = lsf.search_linkedin_jobs_via_ddgs(
            search_term="AI",
            ddgs_client=object(),
        )
    assert len(rows) == 2
    assert rows[0]["title"] == "Senior AI Engineer"
    assert rows[0]["company"] == "SnippetCorp"
    assert rows[1]["company"] == "Cloud Nine Ai"


def test_localized_linkedin_suffix_stripped_and_company_rejected():
    for suffix in (
        "LinkedIn Perú",
        "LinkedIn Peru",
        "LinkedIn Canada",
        "LinkedIn UK",
        "LinkedIn Brasil",
        "LinkedIn España",
        "LinkedIn Deutschland",
    ):
        role, company, loc = lsf._parse_serp_title(f"Senior Backend Engineer | {suffix}")
        assert role == "Senior Backend Engineer"
        assert company == "Unknown"
        assert loc == ""

    assert lsf.is_linkedin_placeholder_company("LinkedIn") is True
    assert lsf.is_linkedin_placeholder_company("LinkedIn Perú") is True
    assert lsf.is_linkedin_placeholder_company("Acme Corp") is False

    # Even if a localized LinkedIn string lands in the company slot, it is normalized to Unknown
    role2, company2, loc2 = lsf._parse_serp_title("ML Engineer - LinkedIn Perú - Lima")
    assert role2 == "ML Engineer"
    assert company2 == "Unknown"
    assert loc2 == "Lima"


def test_fetch_linkedin_guest_posting_parses_html_and_handles_429():
    html = """
    <html><body>
      <h2 class="top-card-layout__title">Senior ML Engineer</h2>
      <a class="topcard__org-name-link">Vertex AI Labs</a>
      <span class="topcard__flavor--bullet">Toronto, ON</span>
      <div class="show-more-less-html__markup">
        <p>Build production ML systems.</p>
        <ul><li>Python and PyTorch</li><li>Salary: $120,000 - $150,000 CAD/yr</li></ul>
      </div>
    </body></html>
    """

    class _OkResp:
        status_code = 200
        text = html

    with patch.object(lsf.requests, "get", return_value=_OkResp()):
        parsed = lsf.fetch_linkedin_guest_posting("4123456789")
    assert parsed is not None
    assert parsed["role"] == "Senior ML Engineer"
    assert parsed["company"] == "Vertex AI Labs"
    assert parsed["location"] == "Toronto, ON"
    assert "Build production ML systems." in parsed["description"]
    assert "Python and PyTorch" in parsed["description"]

    class _RateLimitResp:
        status_code = 429
        text = "Too Many Requests"

    with patch.object(lsf.requests, "get", return_value=_RateLimitResp()):
        assert lsf.fetch_linkedin_guest_posting("4123456789") is None


def test_ddgs_uses_guest_fetcher_and_falls_back_cleanly_without_linkedin_prefix():
    fake_items = [
        {
            "title": "ML Engineer | LinkedIn Perú",
            "href": "https://pe.linkedin.com/jobs/view/ml-engineer-at-andean-tech-987654321",
            "body": "2 days ago · Build NLP pipelines in Lima.",
        },
        {
            "title": "Data Scientist | LinkedIn Canada",
            "href": "https://ca.linkedin.com/jobs/view/123456789",
            "body": "3 days ago · Work on analytics.",
        },
    ]

    def _guest_fetcher(job_id: str):
        if job_id == "987654321":
            return {
                "role": "Machine Learning Engineer",
                "company": "Andean Tech",
                "location": "Lima, Peru",
                "description": "Full guest JD: Build NLP pipelines and deploy models.",
            }
        return None  # Simulate failure/rate-limit on second item

    with patch.object(lsf.harvest_boards, "_search_query_with_fallback", return_value=fake_items):
        rows = lsf.search_linkedin_jobs_via_ddgs(
            search_term="ML",
            ddgs_client=object(),
            guest_fetcher=_guest_fetcher,
        )

    assert len(rows) == 2
    assert rows[0]["title"] == "Machine Learning Engineer"
    assert rows[0]["company"] == "Andean Tech"
    assert rows[0]["location"] == "Lima, Peru"
    assert rows[0]["description"] == "Full guest JD: Build NLP pipelines and deploy models."

    # Second item fell back to cleaned SERP data without "LinkedIn" in company/description
    assert rows[1]["company"] == "Unknown"
    assert "3 days ago · Work on analytics." in rows[1]["description"]
    assert "LinkedIn" not in rows[1]["description"]
