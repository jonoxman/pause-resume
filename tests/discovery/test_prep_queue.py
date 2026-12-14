from pathlib import Path
from unittest.mock import patch

from resume_agent.discovery import ats_classifier
from resume_agent.core import db
from resume_agent.discovery import prep_queue


def test_classify_ats_all_categories():
    assert prep_queue.classify_ats is ats_classifier.classify_ats
    assert prep_queue.normalize_url is ats_classifier.normalize_url
    assert prep_queue.resolve_canonical_url is ats_classifier.resolve_canonical_url

    assert prep_queue.classify_ats("https://boards.greenhouse.io/anthropic/jobs/4001") == ("greenhouse", False)
    assert prep_queue.classify_ats("https://acme.com/careers/job?gh_jid=98765") == ("greenhouse", False)
    assert prep_queue.classify_ats("https://jobs.lever.co/cohere/abc-def-123") == ("lever", False)
    assert prep_queue.classify_ats("https://jobs.ashbyhq.com/linear/1234-5678") == ("ashby", False)
    assert prep_queue.classify_ats("https://jobs.smartrecruiters.com/Visa/743999") == ("smartrecruiters", False)
    assert prep_queue.classify_ats("https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123") == ("workday", True)
    assert prep_queue.classify_ats("https://careers-acme.icims.com/jobs/1234/ml-engineer/job") == ("icims", True)
    assert prep_queue.classify_ats("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=123") == ("taleo", True)
    assert prep_queue.classify_ats("https://www.linkedin.com/jobs/view/3999111222/", is_easy_apply=True) == (
        "linkedin_easy_apply",
        True,
    )
    assert prep_queue.classify_ats("https://www.linkedin.com/jobs/view/3999111222/") == (
        "linkedin_external",
        True,
    )
    assert prep_queue.classify_ats("https://careers.stripe.com/positions/ml-engineer") == ("custom", False)
    assert prep_queue.classify_ats("https://ca.indeed.com/viewjob?jk=abcdef") == ("custom", False)
    assert prep_queue.classify_ats(None) == ("unknown", False)
    assert prep_queue.classify_ats("") == ("unknown", False)


def test_bot_wall_and_empty_scrape_detection():
    cf_html = "<html><head><title>Just a moment...</title></head><body>Checking if the site connection is secure</body></html>"
    title, body = prep_queue.html_to_clean_markdown(cf_html)
    assert prep_queue.detect_bot_wall_or_empty(cf_html, title, body) is not None

    empty_spa = "<html><head><title>Careers</title></head><body><div id='root'></div></body></html>"
    t2, b2 = prep_queue.html_to_clean_markdown(empty_spa)
    assert prep_queue.detect_bot_wall_or_empty(empty_spa, t2, b2) is not None

    valid_html = (
        "<html><head><title>Machine Learning Engineer - Acme</title></head><body>"
        "<h1>Machine Learning Engineer</h1>"
        "<p>Join Acme in Toronto to build production Python, PyTorch, and SQL machine learning pipelines "
        "processing terabytes of structured time-series data alongside applied researchers.</p>"
        "</body></html>"
    )
    t3, b3 = prep_queue.html_to_clean_markdown(valid_html)
    assert prep_queue.detect_bot_wall_or_empty(valid_html, t3, b3) is None


class _FakeResponse:
    def __init__(self, url: str, text: str, status_code: int = 200):
        self.url = url
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _write_test_filters(path: Path) -> Path:
    path.write_text(
        """
active_profile: "default"
profiles:
  default:
    target_role_summary: "Early-career AI Engineer or Machine Learning Engineer."
    title_include: ["ai engineer", "machine learning engineer", "software engineer"]
    title_exclude: ["director", "principal", "staff"]
    keywords_any: ["python", "pytorch", "sql", "llm"]
    min_keyword_matches: 2
    keywords_exclude: ["security clearance"]
    max_years_experience: 5
    allowed_locations: ["Toronto", "Canada", "Remote"]
    blocked_companies: []
    preferred_companies: []
    min_llm_fit_score: 6
    custom_llm_notes: "Focus on early-career Python and PyTorch roles."
  alt_quant:
    target_role_summary: "Quantitative Developer using Python and SQL."
    title_include: ["quantitative", "ai engineer"]
    title_exclude: ["director"]
    keywords_any: ["python", "sql"]
    min_keyword_matches: 1
    keywords_exclude: []
    max_years_experience: 4
    allowed_locations: []
    blocked_companies: []
    preferred_companies: []
    min_llm_fit_score: 8
    custom_llm_notes: "Highlight time-series work."
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def test_run_prep_queue_redirect_dedupe_and_staging(tmp_path: Path):
    jobs_txt = tmp_path / "jobs.txt"
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"
    filters_file = _write_test_filters(tmp_path / "filters.yaml")

    jobs_txt.write_text(
        "https://ca.indeed.com/pagead/clk?jk=redirect1\n"
        "===JOB===\n"
        "https://ca.indeed.com/pagead/clk?jk=cloudflare_blocked\n"
        "===JOB===\n"
        "Director of Engineering\nAcme Corp\nRequires 10+ years of experience managing teams with Python and SQL.\n",
        encoding="utf-8",
    )

    good_html = (
        "<html><head><title>AI Engineer - ExampleCo</title></head><body>"
        "<h2>AI Engineer</h2><p>ExampleCo - Toronto, ON. Build LLM and PyTorch pipelines in Python and SQL "
        "for early-career 1-3 years of software engineering experience.</p></body></html>"
    )
    cf_html = "<html><head><title>Attention Required! | Cloudflare</title></head><body>cf-browser-verification</body></html>"

    def fake_get(url, **kwargs):
        if "redirect1" in url:
            return _FakeResponse(
                url="https://boards.greenhouse.io/exampleco/jobs/555/?utm_source=indeed&gh_src=xyz",
                text=good_html,
            )
        return _FakeResponse(url=url, text=cf_html)

    with patch("resume_agent.discovery.prep_queue.requests.get", side_effect=fake_get):
        stats1 = prep_queue.run_prep_queue(
            jobs_file=jobs_txt,
            db_path=db_file,
            queue_dir=queue_dir,
            filters_path=filters_file,
            csv_path=csv_file,
        )

    assert stats1["inserted"] == 2  # 1 valid URL + 1 pasted text (Cloudflare URL rejected before DB)
    assert stats1["fetch_failed"] == 1
    assert stats1["staged"] == 1  # Director pasted job rejected by prefilter

    # Verify canonical redirect normalization & ATS classification in DB
    all_jobs = db.fetch_all_jobs(db_file)
    assert len(all_jobs) == 2
    passed_job = [j for j in all_jobs if j["status"] == "PREFILTER_PASSED"][0]
    rejected_job = [j for j in all_jobs if j["status"] == "REJECTED_RULES"][0]

    assert passed_job["canonical_url"] == "https://boards.greenhouse.io/exampleco/jobs/555"
    assert passed_job["ats_type"] == "greenhouse"
    assert passed_job["requires_login"] == 0
    assert "director" in (rejected_job["deterministic_fit_reason"] or rejected_job["fit_reason"] or "").lower()

    # Verify staged files in queue/
    staged_file = queue_dir / f"job_{passed_job['id']}.txt"
    assert staged_file.exists()
    staged_lines = staged_file.read_text(encoding="utf-8").splitlines()
    assert staged_lines[0] == f"DB_ID: {passed_job['id']}"
    assert staged_lines[1] == "ATS_TYPE: greenhouse"
    assert staged_lines[2] == "REQUIRES_LOGIN: 0"
    assert staged_lines[3] == "LOCATION: "
    assert staged_lines[4] == "APPLY_URL: https://boards.greenhouse.io/exampleco/jobs/555"
    assert staged_lines[5] == ""

    ctx_file = queue_dir / "filter_context.txt"
    assert ctx_file.exists()
    ctx_text = ctx_file.read_text(encoding="utf-8")
    assert "MIN_LLM_FIT_SCORE: 6" in ctx_text
    assert "TARGET_ROLE_SUMMARY:" in ctx_text
    assert "CUSTOM_LLM_NOTES:" in ctx_text

    # Re-running with same jobs.txt must deduplicate cleanly
    with patch("resume_agent.discovery.prep_queue.requests.get", side_effect=fake_get):
        stats2 = prep_queue.run_prep_queue(
            jobs_file=jobs_txt,
            db_path=db_file,
            queue_dir=queue_dir,
            filters_path=filters_file,
            csv_path=csv_file,
        )
    assert stats2["inserted"] == 0
    assert stats2["duplicates"] == 2


def test_stage_passed_jobs_metadata_and_filter_profile(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    filters_file = _write_test_filters(tmp_path / "filters.yaml")

    job_id, _ = db.upsert_job(
        raw_text="Company: BigBank\nRole: ML Engineer\nPython and SQL role in Toronto.",
        canonical_url="https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123",
        apply_url="https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123/apply",
        location="Toronto, ON",
        ats_type="workday",
        requires_login=1,
        status="PREFILTER_PASSED",
        db_path=db_file,
    )

    staged = prep_queue.stage_passed_jobs(
        db_path=db_file,
        queue_dir=queue_dir,
        filters_path=filters_file,
        filter_profile="alt_quant",
    )
    assert staged == 1

    staged_lines = (queue_dir / f"job_{job_id}.txt").read_text(encoding="utf-8").splitlines()
    assert staged_lines[0] == f"DB_ID: {job_id}"
    assert staged_lines[1] == "ATS_TYPE: workday"
    assert staged_lines[2] == "REQUIRES_LOGIN: 1"
    assert staged_lines[3] == "LOCATION: Toronto, ON"
    assert staged_lines[4] == "APPLY_URL: https://rbc.wd3.myworkdayjobs.com/en-US/RBC/job/Toronto/123/apply"

    ctx_text = (queue_dir / "filter_context.txt").read_text(encoding="utf-8")
    assert "ACTIVE_PROFILE: alt_quant" in ctx_text
    assert "MIN_LLM_FIT_SCORE: 8" in ctx_text


def test_prep_queue_strips_comments_preserves_header_h1_and_uses_ats_api_for_ashby(tmp_path: Path):
    # 1. html_to_clean_markdown preserves <h1>/<h2> inside <header>
    html = (
        "<html><head><title>Senior ML Engineer</title></head>"
        "<body><header><nav>Menu</nav><h1>Senior ML Engineer</h1></header>"
        "<main><p>Build Python and SQL pipelines.</p></main></body></html>"
    )
    title, body = prep_queue.html_to_clean_markdown(html)
    assert title == "Senior ML Engineer"
    assert "Senior ML Engineer" in body
    assert "Menu" not in body

    # 2. run_prep_queue skips comment-only ===JOB=== chunks and uses verify_ats_board for Ashby URLs
    jobs_txt = tmp_path / "jobs.txt"
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    csv_file = tmp_path / "batch_summary.csv"
    filters_file = _write_test_filters(tmp_path / "filters.yaml")

    jobs_txt.write_text(
        "# Leading instructions comment\n"
        "# Another comment line\n"
        "===JOB===\n"
        "https://jobs.ashbyhq.com/acme/ashby-uuid-42\n",
        encoding="utf-8",
    )

    fake_verify = {
        "ok": True,
        "status_code": 200,
        "company_hint": "Acme AI",
        "job_count": 1,
        "sample_jobs": [
            {
                "company": "Acme AI",
                "role": "ML Engineer",
                "job_id": "ashby-uuid-42",
                "location": "Toronto, ON",
                "canonical_url": "https://jobs.ashbyhq.com/acme/ashby-uuid-42",
                "raw_text": (
                    "Company: Acme AI\nRole: ML Engineer\nJob ID: ashby-uuid-42\n"
                    "Location: Toronto, ON\n\nBuild Python and SQL systems for 1-3 years experience."
                ),
            }
        ],
        "error": None,
    }

    with patch("resume_agent.discovery.prep_queue.ats_classifier.verify_ats_board", return_value=fake_verify):
        stats = prep_queue.run_prep_queue(
            jobs_file=jobs_txt,
            db_path=db_file,
            queue_dir=queue_dir,
            filters_path=filters_file,
            csv_path=csv_file,
        )

    assert stats["inserted"] == 1
    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 1
    assert jobs[0]["company"] == "Acme AI"
    assert jobs[0]["role"] == "ML Engineer"
    assert jobs[0]["job_id"] == "ashby-uuid-42"
    assert jobs[0]["location"] == "Toronto, ON"


def test_prep_queue_preserves_long_job_description_over_7000_chars(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    jobs_file = tmp_path / "jobs.txt"
    filters_file = _write_test_filters(tmp_path / "filters.yaml")
    csv_file = tmp_path / "jobs.csv"

    long_desc = "Python PyTorch Machine Learning Engineer. " + ("Detail " * 1400)  # > 9,800 chars
    jobs_file.write_text(f"===JOB===\n{long_desc}\n", encoding="utf-8")

    stats = prep_queue.run_prep_queue(
        jobs_file=jobs_file,
        db_path=db_file,
        queue_dir=queue_dir,
        filters_path=filters_file,
        csv_path=csv_file,
    )
    assert stats["inserted"] == 1
    jobs = db.fetch_all_jobs(db_file)
    assert len(jobs) == 1
    assert len(jobs[0]["raw_text"]) > 7000
    assert jobs[0]["raw_text"] == long_desc.strip()

