from unittest.mock import patch

import pytest

from resume_agent.discovery import ats_classifier


class _FakeResponse:
    def __init__(self, url: str, status_code: int = 200):
        self.url = url
        self.status_code = status_code


def test_normalize_url_empty_and_whitespace():
    assert ats_classifier.normalize_url("") == ""
    assert ats_classifier.normalize_url("   \t\n  ") == ""
    assert ats_classifier.normalize_url(None) == ""


def test_normalize_url_scheme_ports_slashes_fragment_and_sorting():
    raw = "HTTPS://Boards.Greenhouse.IO:443/Acme//jobs/12345/?utm_source=linkedin&gh_src=abc&ref=xyz&b=2&a=1#apply"
    expected = "https://boards.greenhouse.io/Acme/jobs/12345?a=1&b=2"
    assert ats_classifier.normalize_url(raw) == expected

    assert (
        ats_classifier.normalize_url("HTTP://Example.COM:80/careers/")
        == "http://example.com/careers"
    )
    assert (
        ats_classifier.normalize_url("https://example.com:8443/careers/")
        == "https://example.com:8443/careers"
    )
    assert (
        ats_classifier.normalize_url("//Boards.Greenhouse.IO/acme/jobs/1/")
        == "https://boards.greenhouse.io/acme/jobs/1"
    )
    assert ats_classifier.normalize_url("/relative//path/") == "/relative/path"


def test_normalize_url_strips_all_tracking_params_case_insensitive():
    raw = (
        "https://jobs.lever.co/cohere/abc-123/?"
        "UTM_MEDIUM=social&utm_campaign=ml&GH_SRC=board&Ref=li&source=indeed&"
        "trk=1&trkInfo=2&fbclid=3&gclid=4&lever-origin=applied&lever-source=Indeed&"
        "mc_cid=5&mc_eid=6&igshid=7&refid=8&trackingid=9&xkcb=10&camk=11&from=12&tk=13&mtk=14&"
        "keep=yes"
    )
    assert ats_classifier.normalize_url(raw) == "https://jobs.lever.co/cohere/abc-123?keep=yes"


def test_normalize_url_ashby_jid_strip_vs_keep():
    # Strip ashby_jid on ashbyhq.com when >= 2 path segments identify posting
    assert (
        ats_classifier.normalize_url("https://jobs.ashbyhq.com/cohere/1234?ashby_jid=1234&utm_source=li")
        == "https://jobs.ashbyhq.com/cohere/1234"
    )
    assert (
        ats_classifier.normalize_url("https://eu.ashbyhq.com/cohere/1234/?ASHBY_JID=1234")
        == "https://eu.ashbyhq.com/cohere/1234"
    )

    # Keep ashby_jid when path lacks posting ID (< 2 segments) on ashbyhq.com
    assert (
        ats_classifier.normalize_url("https://jobs.ashbyhq.com/cohere?ashby_jid=1234&utm_source=li")
        == "https://jobs.ashbyhq.com/cohere?ashby_jid=1234"
    )
    assert (
        ats_classifier.normalize_url("https://jobs.ashbyhq.com/?ashby_jid=1234")
        == "https://jobs.ashbyhq.com?ashby_jid=1234"
    )

    # Keep ashby_jid on custom hosts even with >= 2 path segments
    assert (
        ats_classifier.normalize_url("https://acme.com/careers/ml?ashby_jid=1234&ref=x")
        == "https://acme.com/careers/ml?ashby_jid=1234"
    )


@pytest.mark.parametrize(
    ("url", "is_easy_apply", "expected"),
    [
        # Invalid / unknown
        (None, False, ("unknown", False)),
        ("", False, ("unknown", False)),
        ("   ", False, ("unknown", False)),
        (12345, False, ("unknown", False)),  # type: ignore[arg-type]
        ("ftp://boards.greenhouse.io/acme/jobs/1", False, ("unknown", False)),
        ("/relative/path", False, ("unknown", False)),
        ("not a url", False, ("unknown", False)),
        # Greenhouse
        ("https://boards.greenhouse.io/anthropic/jobs/4001", False, ("greenhouse", False)),
        ("https://job-boards.greenhouse.io/anthropic/jobs/4001", False, ("greenhouse", False)),
        ("https://boards.eu.greenhouse.io/acme/jobs/123", False, ("greenhouse", False)),
        ("https://custom.greenhouse.io/role", False, ("greenhouse", False)),
        ("https://acme.com/careers?gh_jid=98765", False, ("greenhouse", False)),
        # Lever
        ("https://jobs.lever.co/cohere/abc-def-123", False, ("lever", False)),
        ("https://jobs.eu.lever.co/mistral/abc-def-123", False, ("lever", False)),
        ("https://api.lever.co/v0/postings/cohere", False, ("lever", False)),
        # Ashby
        ("https://jobs.ashbyhq.com/linear/1234-5678", False, ("ashby", False)),
        ("https://custom.ashbyhq.com/linear/1234", False, ("ashby", False)),
        ("https://acme.com/careers?ashby_jid=1234", False, ("ashby", False)),
        # SmartRecruiters
        ("https://jobs.smartrecruiters.com/Visa/743999", False, ("smartrecruiters", False)),
        ("https://careers.smartrecruiters.com/Acme/123", False, ("smartrecruiters", False)),
        # Workable
        ("https://apply.workable.com/acme/j/ABC123/", False, ("workable", False)),
        # Recruitee
        ("https://acme.recruitee.com/o/ml-engineer", False, ("recruitee", False)),
        # Rippling
        ("https://ats.rippling.com/acme/jobs/123", False, ("rippling", False)),
        # Pinpoint
        ("https://acme.pinpointhq.com/en/postings/123", False, ("pinpoint", False)),
        # Breezy HR
        ("https://acme.breezy.hr/p/abc-ml-engineer", False, ("breezy", False)),
        # Personio
        ("https://acme.jobs.personio.de/job/123", False, ("personio", False)),
        ("https://acme.jobs.personio.com/job/456", False, ("personio", False)),
        # Teamtailor
        ("https://acme.teamtailor.com/jobs/789-ml-engineer", False, ("teamtailor", False)),
        # Workday
        ("https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123", False, ("workday", True)),
        ("https://acme.myworkdaysite.com/recruiting/acme/careers", False, ("workday", True)),
        ("https://myworkdayjobs.com/job/123", False, ("workday", True)),
        # iCIMS
        ("https://careers-acme.icims.com/jobs/1234/ml-engineer/job", False, ("icims", True)),
        ("https://icims.com/jobs/1234", False, ("icims", True)),
        # Taleo
        ("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=123", False, ("taleo", True)),
        ("https://taleo.net/job/123", False, ("taleo", True)),
        # LinkedIn
        ("https://www.linkedin.com/jobs/view/3999111222/", True, ("linkedin_easy_apply", True)),
        ("https://ca.linkedin.com/jobs/view/3999111222/", False, ("linkedin_external", True)),
        # Custom (including non-LinkedIn aggregators and company sites)
        ("https://careers.stripe.com/positions/ml-engineer", False, ("custom", False)),
        ("https://ca.indeed.com/viewjob?jk=abcdef", False, ("custom", False)),
        # Domain-boundary check (should NOT false-match substring lookalikes)
        ("https://notgreenhouse.io/jobs/1", False, ("custom", False)),
        ("https://fake-lever.co/jobs/1", False, ("custom", False)),
        ("https://myicims.com/jobs/1", False, ("custom", False)),
    ],
)
def test_classify_ats_all_categories(url, is_easy_apply, expected):
    assert ats_classifier.classify_ats(url, is_easy_apply=is_easy_apply) == expected


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        (
            "HTTPS://Boards.Greenhouse.IO/anthropic/jobs/4001/?utm_source=indeed&gh_src=1",
            "https://boards.greenhouse.io/anthropic/jobs/4001",
        ),
        (
            "https://jobs.lever.co/cohere/abc/?lever-source=li",
            "https://jobs.lever.co/cohere/abc",
        ),
        (
            "https://jobs.ashbyhq.com/cohere/1234/?ashby_jid=1234",
            "https://jobs.ashbyhq.com/cohere/1234",
        ),
        (
            "https://rbc.wd3.myworkdayjobs.com/RBC/job/123/?source=linkedin",
            "https://rbc.wd3.myworkdayjobs.com/RBC/job/123",
        ),
    ],
)
def test_resolve_canonical_url_skips_network_for_direct_ats(raw_url, expected):
    with patch("resume_agent.discovery.ats_classifier.requests.get") as mock_get:
        result = ats_classifier.resolve_canonical_url(raw_url)
    assert result == expected
    mock_get.assert_not_called()


def test_resolve_canonical_url_invalid_or_blank_returns_as_is():
    with patch("resume_agent.discovery.ats_classifier.requests.get") as mock_get:
        assert ats_classifier.resolve_canonical_url("") == ""
        assert ats_classifier.resolve_canonical_url("   ") == "   "
        assert ats_classifier.resolve_canonical_url("ftp://example.com/job") == "ftp://example.com/job"
        assert ats_classifier.resolve_canonical_url("not-a-url") == "not-a-url"
    mock_get.assert_not_called()


def test_resolve_canonical_url_follows_redirects_and_normalizes():
    outbound = "https://ca.indeed.com/rc/clk?jk=abc123"
    landed = "HTTPS://Job-Boards.Greenhouse.IO/acme/jobs/777/?utm_medium=cpc&gh_src=indeed#apply"

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeResponse(url=landed, status_code=200),
    ) as mock_get:
        result = ats_classifier.resolve_canonical_url(outbound, timeout=7, max_redirects=3)

    assert result == "https://job-boards.greenhouse.io/acme/jobs/777"
    mock_get.assert_called_once_with(
        outbound,
        impersonate="chrome",
        timeout=7,
        allow_redirects=True,
        max_redirects=3,
    )


def test_resolve_canonical_url_error_and_http_failure_fallback():
    outbound = "https://www.linkedin.com/jobs/view/12345/?trk=abc"

    # HTTP >= 400 fallback
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeResponse(url="https://www.linkedin.com/authwall", status_code=403),
    ):
        assert ats_classifier.resolve_canonical_url(outbound) == outbound

    # Network / timeout exception fallback
    with patch("resume_agent.discovery.ats_classifier.requests.get", side_effect=TimeoutError("timed out")):
        assert ats_classifier.resolve_canonical_url(outbound) == outbound

    # Non-http resolved URL fallback
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeResponse(url="mailto:jobs@acme.com", status_code=200),
    ):
        assert ats_classifier.resolve_canonical_url(outbound) == outbound


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://acme.pinpointhq.com/en/postings/abc-1",
            {"ats_type": "pinpoint", "slug": "acme", "region": "global"},
        ),
        (
            "https://acme-ai.breezy.hr/p/123-ml",
            {"ats_type": "breezy", "slug": "acme-ai", "region": "global"},
        ),
        (
            "https://bio-de.jobs.personio.de/job/555",
            {"ats_type": "personio", "slug": "bio-de", "region": "eu"},
        ),
        (
            "https://bio-com.jobs.personio.com/job/777",
            {"ats_type": "personio", "slug": "bio-com", "region": "global"},
        ),
        (
            "https://nordic.teamtailor.com/jobs/999-ml-engineer",
            {"ats_type": "teamtailor", "slug": "nordic", "region": "global"},
        ),
        ("https://www.breezy.hr/features", None),
        ("https://www.teamtailor.com/pricing", None),
    ],
)
def test_extract_ats_board_new_providers(url, expected):
    assert ats_classifier.extract_ats_board(url) == expected


def test_verify_ats_board_pinpoint_breezy_personio_and_teamtailor():
    class _VerifyResp:
        def __init__(self, *, status_code=200, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload
            self.text = text

        def json(self):
            return self._payload

    # Pinpoint
    pin_payload = {
        "data": [
            {
                "id": "p1",
                "title": "ML Engineer",
                "url": "https://pinco.pinpointhq.com/en/postings/p1",
                "location": {"name": "Office", "city": "Toronto", "province": "ON", "country_name": "Canada"},
                "description": "<p>Python</p>",
            }
        ]
    }
    with patch("resume_agent.discovery.ats_classifier.requests.get", return_value=_VerifyResp(payload=pin_payload)):
        res_pin = ats_classifier.verify_ats_board("pinpoint", "pinco")
    assert res_pin["ok"] is True
    assert res_pin["job_count"] == 1
    assert "Toronto, ON, Canada" in res_pin["sample_jobs"][0]["location"]

    # Breezy (remote_details.value == Hybrid overrides is_remote == True)
    breezy_payload = [
        {
            "id": "b1",
            "friendly_id": "b1-swe",
            "name": "Software Engineer",
            "url": "https://breezyco.breezy.hr/p/b1-swe",
            "company": {"name": "BreezyCo"},
            "location": {
                "name": "Toronto, Canada",
                "is_remote": True,
                "remote_details": {"value": "Hybrid"},
            },
        }
    ]
    with patch("resume_agent.discovery.ats_classifier.requests.get", return_value=_VerifyResp(payload=breezy_payload)):
        res_bz = ats_classifier.verify_ats_board("breezy", "breezyco")
    assert res_bz["ok"] is True
    assert res_bz["company_hint"] == "BreezyCo"
    assert "Workplace: hybrid" in res_bz["sample_jobs"][0]["raw_text"]

    # Personio: global (.com) 404s -> falls back cleanly to .de
    personio_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <workzag-jobs>
      <position>
        <id>42</id>
        <subcompany>BioLab GmbH</subcompany>
        <name>Data Scientist</name>
        <office>Berlin</office>
        <jobDescriptions><jobDescription><name>Role</name><value>&lt;p&gt;PyTorch&lt;/p&gt;</value></jobDescription></jobDescriptions>
      </position>
    </workzag-jobs>"""

    def fake_personio_get(url, **kwargs):
        if url.endswith(".personio.com/xml"):
            return _VerifyResp(status_code=404)
        if url.endswith(".personio.de/xml"):
            return _VerifyResp(status_code=200, text=personio_xml)
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("resume_agent.discovery.ats_classifier.requests.get", side_effect=fake_personio_get):
        res_per = ats_classifier.verify_ats_board("personio", "biolab", region="global")
    assert res_per["ok"] is True
    assert res_per["company_hint"] == "BioLab GmbH"
    assert res_per["sample_jobs"][0]["canonical_url"] == "https://biolab.jobs.personio.de/job/42"

    # Teamtailor RSS/XML
    tt_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:tt="https://teamtailor.com/locations">
      <channel>
        <title>Nordic AI - Jobs</title>
        <item>
          <title>ML Engineer</title>
          <link>https://nordic.teamtailor.com/jobs/101-ml-engineer</link>
          <description>&lt;p&gt;Build Python models&lt;/p&gt;</description>
          <tt:location>Stockholm, Sweden</tt:location>
        </item>
      </channel>
    </rss>"""
    with patch("resume_agent.discovery.ats_classifier.requests.get", return_value=_VerifyResp(text=tt_rss)):
        res_tt = ats_classifier.verify_ats_board("teamtailor", "nordic")
    assert res_tt["ok"] is True
    assert res_tt["company_hint"] == "Nordic AI"
    assert res_tt["sample_jobs"][0]["location"] == "Stockholm, Sweden"
