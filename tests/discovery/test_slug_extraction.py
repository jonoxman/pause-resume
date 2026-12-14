from unittest.mock import patch

import pytest

from resume_agent.discovery import ats_classifier
from resume_agent.discovery import prefilter


class _FakeVerifyResponse:
    def __init__(self, status_code: int = 200, payload=None, json_exc: Exception | None = None):
        self.status_code = status_code
        self._payload = payload
        self._json_exc = json_exc

    def json(self):
        if self._json_exc is not None:
            raise self._json_exc
        return self._payload


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # Greenhouse global
        (
            "https://boards.greenhouse.io/anthropic",
            {"ats_type": "greenhouse", "slug": "anthropic", "region": "global"},
        ),
        (
            "HTTPS://Boards.Greenhouse.IO/Anthropic/jobs/4001?gh_src=li",
            {"ats_type": "greenhouse", "slug": "anthropic", "region": "global"},
        ),
        (
            "https://job-boards.greenhouse.io/scaleai/jobs/12345",
            {"ats_type": "greenhouse", "slug": "scaleai", "region": "global"},
        ),
        (
            "https://boards-api.greenhouse.io/v1/boards/openai/jobs?content=true",
            {"ats_type": "greenhouse", "slug": "openai", "region": "global"},
        ),
        # Greenhouse EU
        (
            "https://boards.eu.greenhouse.io/mistral/jobs/999",
            {"ats_type": "greenhouse", "slug": "mistral", "region": "eu"},
        ),
        (
            "https://job-boards.eu.greenhouse.io/deepl",
            {"ats_type": "greenhouse", "slug": "deepl", "region": "eu"},
        ),
        # Greenhouse embedded ?for=
        (
            "https://boards.greenhouse.io/embed/job_board?for=Acme_AI",
            {"ats_type": "greenhouse", "slug": "acme_ai", "region": "global"},
        ),
        (
            "https://job-boards.greenhouse.io/embed/job_app?for=acme-labs&token=12345",
            {"ats_type": "greenhouse", "slug": "acme-labs", "region": "global"},
        ),
        (
            "https://boards.eu.greenhouse.io/embed/job_board?for=euroco",
            {"ats_type": "greenhouse", "slug": "euroco", "region": "eu"},
        ),
        # Lever global & EU
        (
            "https://jobs.lever.co/cohere/abc-def-123",
            {"ats_type": "lever", "slug": "cohere", "region": "global"},
        ),
        (
            "https://api.lever.co/v0/postings/cohere?mode=json",
            {"ats_type": "lever", "slug": "cohere", "region": "global"},
        ),
        (
            "https://jobs.eu.lever.co/AlephAlpha/1111-2222",
            {"ats_type": "lever", "slug": "alephalpha", "region": "eu"},
        ),
        (
            "https://api.eu.lever.co/v0/postings/alephalpha",
            {"ats_type": "lever", "slug": "alephalpha", "region": "eu"},
        ),
        # Ashby global
        (
            "https://jobs.ashbyhq.com/linear/1234-5678",
            {"ats_type": "ashby", "slug": "linear", "region": "global"},
        ),
        (
            "https://you.ashbyhq.com/openai/9d4d2727-27f3-4a63-857c-a96466130645",
            {"ats_type": "ashby", "slug": "openai", "region": "global"},
        ),
        (
            "https://you.ashbyhq.com/Nubank/",
            {"ats_type": "ashby", "slug": "nubank", "region": "global"},
        ),
        (
            "https://api.ashbyhq.com/posting-api/job-board/Cursor",
            {"ats_type": "ashby", "slug": "cursor", "region": "global"},
        ),
        # SmartRecruiters
        (
            "https://jobs.smartrecruiters.com/Visa/743999",
            {"ats_type": "smartrecruiters", "slug": "visa", "region": "global"},
        ),
        (
            "https://api.smartrecruiters.com/v1/companies/AcmeCo/postings",
            {"ats_type": "smartrecruiters", "slug": "acmeco", "region": "global"},
        ),
        # Workable
        (
            "https://apply.workable.com/acme-ai/j/ABC123/",
            {"ats_type": "workable", "slug": "acme-ai", "region": "global"},
        ),
        (
            "https://apply.workable.com/api/v3/accounts/Acme-AI/jobs",
            {"ats_type": "workable", "slug": "acme-ai", "region": "global"},
        ),
        # Recruitee
        (
            "https://acme.recruitee.com/o/ml-engineer",
            {"ats_type": "recruitee", "slug": "acme", "region": "global"},
        ),
        (
            "https://AcmeCo.recruitee.com/api/offers/",
            {"ats_type": "recruitee", "slug": "acmeco", "region": "global"},
        ),
        # Rippling
        (
            "https://ats.rippling.com/acme-corp/jobs/1234",
            {"ats_type": "rippling", "slug": "acme-corp", "region": "global"},
        ),
        (
            "https://ats.rippling.com/api/board/Acme-Corp/jobs",
            {"ats_type": "rippling", "slug": "acme-corp", "region": "global"},
        ),
        # Workday
        (
            "https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123",
            {"ats_type": "workday", "slug": "rbc|wd3|RBC", "region": "global"},
        ),
        (
            "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
            {"ats_type": "workday", "slug": "nvidia|wd5|NVIDIAExternalCareerSite", "region": "global"},
        ),
        (
            "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs",
            {"ats_type": "workday", "slug": "nvidia|wd5|NVIDIAExternalCareerSite", "region": "global"},
        ),
    ],
)
def test_extract_ats_board_supported_patterns(url, expected):
    assert ats_classifier.extract_ats_board(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        12345,  # type: ignore[arg-type]
        "ftp://boards.greenhouse.io/anthropic",
        "/anthropic/jobs/123",
        "not a url",
        # Empty board roots / incomplete API paths
        "https://boards.greenhouse.io/",
        "https://you.ashbyhq.com/",
        "https://boards-api.greenhouse.io/v1/boards/",
        "https://boards-api.greenhouse.io/anthropic",
        "https://api.lever.co/v0/postings/",
        "https://api.ashbyhq.com/posting-api/job-board",
        # Non-greenhouse custom domains with ?gh_jid= or ?for=
        "https://acme.com/careers?gh_jid=98765",
        "https://acme.com/embed/job_board?for=acme",
        "https://custom.greenhouse.io/role",
        # Missing ?for= on embed
        "https://boards.greenhouse.io/embed/job_board",
        "https://boards.greenhouse.io/embed/job_app?token=123",
        # Other ATS / non-ATS URLs
        "https://careers-acme.icims.com/jobs/1234/ml-engineer/job",
        "https://www.linkedin.com/jobs/view/3999111222/",
        "https://careers.stripe.com/positions/ml-engineer",
        # Invalid slug characters / whitespace
        "https://jobs.lever.co/acme%20corp/123",
        "https://jobs.ashbyhq.com/acme corp",
        "https://boards.greenhouse.io/embed/job_board?for=acme%20corp",
        "https://boards.greenhouse.io/..",
    ],
)
def test_extract_ats_board_rejects_invalid_and_unsupported_urls(url):
    assert ats_classifier.extract_ats_board(url) is None


@pytest.mark.parametrize("reserved", sorted(ats_classifier.RESERVED_ATS_SLUGS))
def test_extract_ats_board_rejects_reserved_slugs(reserved):
    assert ats_classifier.extract_ats_board(f"https://boards.greenhouse.io/{reserved}") is None
    assert ats_classifier.extract_ats_board(f"https://jobs.lever.co/{reserved}/123") is None
    assert ats_classifier.extract_ats_board(f"https://jobs.ashbyhq.com/{reserved}") is None
    assert ats_classifier.extract_ats_board(f"https://you.ashbyhq.com/{reserved}") is None
    assert (
        ats_classifier.extract_ats_board(
            f"https://boards.greenhouse.io/embed/job_board?for={reserved}"
        )
        is None
    )


def test_verify_ats_board_greenhouse_global_and_eu_cleans_html():
    payload = {
        "name": "Anthropic",
        "jobs": [
            {
                "id": 4001,
                "title": "ML Engineer",
                "location": {"name": "Toronto, Canada"},
                "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/4001?utm_source=x",
                "workplace_type": "hybrid",
                "content": (
                    "<p>Build <strong>Python</strong> and PyTorch systems.</p>"
                    "<script>alert('xss')</script><style>.x{color:red}</style>"
                ),
            }
        ],
    }

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload=payload),
    ) as mock_get:
        res = ats_classifier.verify_ats_board("greenhouse", "anthropic", region="eu", timeout=9)

    mock_get.assert_called_once_with(
        "https://boards-api.eu.greenhouse.io/v1/boards/anthropic/jobs?content=true",
        impersonate="chrome",
        timeout=9,
    )
    assert ats_classifier.extract_ats_board(
        "https://boards-api.eu.greenhouse.io/v1/boards/anthropic/jobs"
    ) == {"ats_type": "greenhouse", "slug": "anthropic", "region": "eu"}
    assert res["ok"] is True
    assert res["status_code"] == 200
    assert res["company_hint"] == "Anthropic"
    assert res["job_count"] == 1
    assert res["error"] is None

    job = res["sample_jobs"][0]
    assert job["company"] == "Anthropic"
    assert job["role"] == "ML Engineer"
    assert job["job_id"] == "4001"
    assert job["location"] == "Toronto, Canada"
    assert job["canonical_url"] == "https://boards.greenhouse.io/anthropic/jobs/4001"
    assert "Company: Anthropic" in job["raw_text"]
    assert "Role: ML Engineer" in job["raw_text"]
    assert "Location: Toronto, Canada" in job["raw_text"]
    assert "Python" in job["raw_text"]
    assert "alert('xss')" not in job["raw_text"]
    assert "color:red" not in job["raw_text"]


def test_verify_ats_board_lever_global_and_eu():
    payload = [
        {
            "id": "lev-1",
            "text": "AI Research Engineer",
            "categories": {"location": "Paris, France"},
            "hostedUrl": "https://jobs.eu.lever.co/mistral/lev-1?lever-source=li",
            "applyUrl": "https://jobs.eu.lever.co/mistral/lev-1/apply",
            "descriptionPlain": "Work on foundation models with Python and PyTorch.",
            "lists": [{"text": "Requirements", "content": "<ul><li>CUDA</li></ul>"}],
            "additional": "<p>Great benefits.</p>",
        }
    ]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload=payload),
    ) as mock_get:
        res_eu = ats_classifier.verify_ats_board("lever", "mistral", region="eu")

    mock_get.assert_called_once_with(
        "https://api.eu.lever.co/v0/postings/mistral?mode=json",
        impersonate="chrome",
        timeout=15,
    )
    assert res_eu["ok"] is True
    assert res_eu["company_hint"] is None
    assert res_eu["job_count"] == 1
    assert res_eu["sample_jobs"][0]["company"] == "mistral"
    assert res_eu["sample_jobs"][0]["canonical_url"] == "https://jobs.eu.lever.co/mistral/lev-1"
    assert "CUDA" in res_eu["sample_jobs"][0]["raw_text"]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload=[]),
    ) as mock_get_global:
        res_global = ats_classifier.verify_ats_board("lever", "cohere", region="global")

    mock_get_global.assert_called_once_with(
        "https://api.lever.co/v0/postings/cohere?mode=json",
        impersonate="chrome",
        timeout=15,
    )
    assert res_global["ok"] is True
    assert res_global["job_count"] == 0


def test_verify_ats_board_ashby_excludes_unlisted_jobs():
    payload = {
        "organizationName": "Linear",
        "jobs": [
            {
                "id": "ash-1",
                "title": "Machine Learning Engineer",
                "location": "Remote",
                "isListed": True,
                "isRemote": True,
                "jobUrl": "https://jobs.ashbyhq.com/linear/ash-1?ashby_jid=ash-1",
                "descriptionHtml": "<p>Build ML products using Python and PyTorch.</p>",
            },
            {
                "id": "ash-2",
                "title": "Hidden Role",
                "location": "San Francisco",
                "isListed": False,
                "jobUrl": "https://jobs.ashbyhq.com/linear/ash-2",
                "descriptionPlain": "Should be excluded.",
            },
            {
                "id": "ash-3",
                "title": "Backend Engineer",
                "location": {"name": "New York"},
                "jobUrl": "https://jobs.ashbyhq.com/linear/ash-3",
                "descriptionPlain": "Distributed systems in Python and SQL.",
            },
        ],
    }

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload=payload),
    ) as mock_get:
        res = ats_classifier.verify_ats_board("ashby", "linear")

    mock_get.assert_called_once_with(
        "https://api.ashbyhq.com/posting-api/job-board/linear?includeCompensation=true",
        impersonate="chrome",
        timeout=15,
    )
    assert res["ok"] is True
    assert res["company_hint"] == "Linear"
    assert res["job_count"] == 2
    assert [j["job_id"] for j in res["sample_jobs"]] == ["ash-1", "ash-3"]
    assert res["sample_jobs"][0]["canonical_url"] == "https://jobs.ashbyhq.com/linear/ash-1"


def test_verify_ats_board_handles_http_errors_timeouts_bad_json_and_schema():
    # 404
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=404, payload={"error": "Not found"}),
    ):
        r404 = ats_classifier.verify_ats_board("greenhouse", "missing-board")
    assert r404["ok"] is False
    assert r404["status_code"] == 404
    assert r404["job_count"] == 0
    assert r404["sample_jobs"] == []
    assert "404" in r404["error"]

    # Timeout / connection error
    with patch("resume_agent.discovery.ats_classifier.requests.get", side_effect=TimeoutError("timed out")):
        r_to = ats_classifier.verify_ats_board("lever", "cohere")
    assert r_to["ok"] is False
    assert r_to["status_code"] is None
    assert r_to["job_count"] == 0
    assert r_to["sample_jobs"] == []
    assert "timed out" in r_to["error"]

    # Bad JSON
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, json_exc=ValueError("Expecting value")),
    ):
        r_json = ats_classifier.verify_ats_board("ashby", "linear")
    assert r_json["ok"] is False
    assert r_json["status_code"] == 200
    assert "Invalid JSON" in r_json["error"]

    # Unexpected schema (e.g. dict instead of list for Lever)
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload={"unexpected": True}),
    ):
        r_schema = ats_classifier.verify_ats_board("lever", "cohere")
    assert r_schema["ok"] is False
    assert r_schema["status_code"] == 200
    assert "Unexpected Lever payload shape" in r_schema["error"]

    # Invalid ats_type or reserved slug never hits network
    with patch("resume_agent.discovery.ats_classifier.requests.get") as mock_get:
        r_bad_ats = ats_classifier.verify_ats_board("icims", "acme")
        r_bad_slug = ats_classifier.verify_ats_board("greenhouse", "embed")
    mock_get.assert_not_called()
    assert r_bad_ats["ok"] is False
    assert r_bad_slug["ok"] is False


def test_evaluate_job_dict_compatible_with_verify_ats_board_sample_jobs():
    payload = {
        "organizationName": "VectorLab",
        "jobs": [
            {
                "id": "job-pass",
                "title": "Machine Learning Engineer",
                "location": "Toronto, ON",
                "isListed": True,
                "jobUrl": "https://jobs.ashbyhq.com/vectorlab/job-pass",
                "descriptionHtml": "<p>Requires 2-3 years of experience with Python and PyTorch.</p>",
            },
            {
                "id": "job-fail-title",
                "title": "Director of Engineering",
                "location": "Toronto, ON",
                "isListed": True,
                "jobUrl": "https://jobs.ashbyhq.com/vectorlab/job-fail-title",
                "descriptionPlain": "Lead teams using Python and PyTorch.",
            },
            {
                "id": "job-fail-loc",
                "title": "AI Engineer",
                "location": "Austin, TX",
                "isListed": True,
                "jobUrl": "https://jobs.ashbyhq.com/vectorlab/job-fail-loc",
                "descriptionPlain": "Python and PyTorch systems.",
            },
        ],
    }
    profile = {
        "title_include": ["engineer", "scientist"],
        "title_exclude": ["director", "vp", "staff"],
        "keywords_any": ["python", "pytorch", "sql"],
        "min_keyword_matches": 2,
        "keywords_exclude": ["top secret clearance"],
        "max_years_experience": 4,
        "allowed_locations": ["Toronto", "Remote"],
        "blocked_companies": ["BadCorp"],
        "preferred_companies": [],
    }

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(status_code=200, payload=payload),
    ):
        board = ats_classifier.verify_ats_board("ashby", "vectorlab")

    assert board["ok"] is True
    assert board["job_count"] == 3

    results = [prefilter.evaluate_job_dict(job, profile) for job in board["sample_jobs"]]
    assert results[0][0] is True
    assert "matched 2 keyword" in results[0][1]

    assert results[1][0] is False
    assert "director" in results[1][1].lower()

    assert results[2][0] is False
    assert "allowed_locations" in results[2][1]


def test_verify_ats_board_new_providers():
    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(
            200,
            {
                "content": [
                    {
                        "id": "sr-1",
                        "name": "ML Engineer",
                        "company": {"name": "Visa"},
                        "location": {"city": "Austin", "region": "TX", "country": "US", "remote": False},
                    }
                ]
            },
        ),
    ) as mock_get:
        sr = ats_classifier.verify_ats_board("smartrecruiters", "Visa")
    assert sr["ok"] is True
    assert sr["company_hint"] == "Visa"
    assert sr["job_count"] == 1
    assert "api.smartrecruiters.com/v1/companies/visa/postings" in mock_get.call_args.args[0]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.post",
        return_value=_FakeVerifyResponse(
            200,
            {
                "results": [
                    {
                        "shortcode": "W123",
                        "title": "Backend Engineer",
                        "remote": True,
                        "location": {"city": "Remote", "country": "US"},
                    }
                ]
            },
        ),
    ) as mock_post:
        wk = ats_classifier.verify_ats_board("workable", "Acme-AI")
    assert wk["ok"] is True
    assert wk["job_count"] == 1
    assert "apply.workable.com/api/v3/accounts/acme-ai/jobs" in mock_post.call_args.args[0]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(
            200,
            {
                "offers": [
                    {
                        "id": 42,
                        "slug": "data-scientist",
                        "title": "Data Scientist",
                        "company_name": "RecruiteeCo",
                        "location": "Amsterdam",
                        "description": "<p>Python and SQL</p>",
                    }
                ]
            },
        ),
    ) as mock_get:
        rc = ats_classifier.verify_ats_board("recruitee", "recruiteeco")
    assert rc["ok"] is True
    assert rc["company_hint"] == "RecruiteeCo"
    assert rc["job_count"] == 1
    assert "recruiteeco.recruitee.com/api/offers/" in mock_get.call_args.args[0]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.get",
        return_value=_FakeVerifyResponse(
            200,
            [{"uuid": "rip-1", "name": "Platform Engineer", "workLocation": {"label": "Remote"}}],
        ),
    ) as mock_get:
        rp = ats_classifier.verify_ats_board("rippling", "acme")
    assert rp["ok"] is True
    assert rp["job_count"] == 1
    assert "ats.rippling.com/api/board/acme/jobs" in mock_get.call_args.args[0]

    with patch(
        "resume_agent.discovery.ats_classifier.requests.post",
        return_value=_FakeVerifyResponse(
            200,
            {
                "total": 1,
                "jobPostings": [
                    {
                        "title": "AI Researcher",
                        "externalPath": "/job/Santa-Clara/AI-Researcher_JR1",
                        "locationsText": "US, CA, Santa Clara",
                        "bulletFields": ["JR1"],
                    }
                ],
            },
        ),
    ) as mock_post:
        wd = ats_classifier.verify_ats_board("workday", "nvidia|wd5|NVIDIAExternalCareerSite")
    assert wd["ok"] is True
    assert wd["job_count"] == 1
    assert (
        "nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs"
        in mock_post.call_args.args[0]
    )
