"""Comprehensive unit and edge-case tests for AI fit reason preservation,
refilter separation, LinkedIn localized extraction + guest fetch fallback,
and compensation/pay extraction + persistence.
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
import requests

from resume_agent.core import db
from resume_agent.discovery import linkedin_search_fallback as lsf
from resume_agent.discovery import pay_extractor, prefilter
from resume_agent.filtering import fit_recalculator
from resume_agent.ops import dashboard
from resume_agent.tailoring import fit_scorer


def _copy_sample_resume_bank(dest_dir: Path) -> None:
    src = Path("templates/resume_bank")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(src, dest_dir)


def _write_filter_context(queue_dir: Path, *, min_score: int = 7) -> None:
    queue_dir.mkdir(parents=True, exist_ok=True)
    (queue_dir / "_filter_context.json").write_text(
        json.dumps(
            {
                "min_llm_fit_score": min_score,
                "target_role_summary": "ML / Backend Engineer",
                "custom_llm_notes": "",
                "allowed_locations": ["Toronto", "Canada", "Remote"],
                "disallowed_locations": [],
                "residence_country": "Canada",
                "authorized_countries": ["Canada"],
            }
        ),
        encoding="utf-8",
    )


def _write_filters_yaml(filters_path: Path) -> None:
    filters_path.parent.mkdir(parents=True, exist_ok=True)
    filters_path.write_text(
        "\n".join(
            [
                "active_profile: default",
                "profiles:",
                "  default:",
                "    target_role_summary: ML and Backend Engineer",
                "    title_include: []",
                "    title_exclude: []",
                "    keywords_any: []",
                "    min_keyword_matches: 0",
                "    keywords_exclude:\n      - security clearance required",
                "    max_years_experience: 10",
                "    allowed_locations:",
                "      - Toronto",
                "      - Canada",
                "      - Remote",
                "    disallowed_locations: []",
                "    blocked_companies: []",
                "    preferred_companies: []",
                "    min_resume_match_score: null",
                "    min_llm_fit_score: 7",
                "    custom_llm_notes: ''",
                "    knockout_phrases:",
                "      - security clearance required",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 1. AI fit truncation fix (fit_scorer.py & fit_recalculator.py)
# ---------------------------------------------------------------------------


def test_clean_fit_reason_preserves_long_multi_sentence_and_clips_at_boundary():
    long_reason = (
        "Strong overlap with your Python, FastAPI, and PyTorch production services experience. "
        "The role explicitly emphasizes distributed ETL pipelines, model evaluation harnesses, "
        "and containerized deployment in Toronto, matching your Civic Data Lab and Example Corp work. "
        "Compensation and hybrid expectations align cleanly with your profile."
    )
    assert len(long_reason) > 250

    cleaned = fit_scorer._clean_fit_reason(long_reason, "Default reason.", 1200)
    assert cleaned == long_reason

    # Collapses irregular whitespace/newlines without truncating
    multiline = "Sentence one.\n\n   Sentence two   with   extra spaces.   Sentence three."
    assert (
        fit_scorer._clean_fit_reason(multiline, "Default reason.", 1200)
        == "Sentence one. Sentence two with extra spaces. Sentence three."
    )

    # Empty / None falls back to default
    assert fit_scorer._clean_fit_reason("   \n  ", "Fallback.", 1200) == "Fallback."
    assert fit_scorer._clean_fit_reason(None, "Fallback.", 1200) == "Fallback."

    # Over max_len clips cleanly at a sentence boundary when available in upper half
    overlong = (
        ("First detailed sentence about Python and PyTorch systems. " * 24)
        + "Second sentence that crosses the 1200 character ceiling and should be omitted cleanly."
    )
    assert len(overlong) > 1200
    clipped = fit_scorer._clean_fit_reason(overlong, "Fallback.", 1200)
    assert len(clipped) <= 1200
    assert clipped.endswith(".")
    assert "should be omitted" not in clipped


def test_run_agent_preserves_long_fit_reason_without_180_char_clipping(tmp_path: Path):
    import shutil
    from resume_agent.core import config_loader, resume_bank
    from resume_agent.tailoring import run_agent

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    _write_filter_context(queue_dir, min_score=7)

    long_reason = (
        "Strong overlap with your Python, FastAPI, and PyTorch production services experience. "
        "The role explicitly emphasizes distributed ETL pipelines, model evaluation harnesses, "
        "and containerized deployment in Toronto, matching your Civic Data Lab and Example Corp work."
    )
    assert len(long_reason) > 220

    jid, _ = db.upsert_job(
        raw_text="We build distributed ML platforms in Python and PyTorch.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/9001",
        company="Acme AI",
        role="ML Platform Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )

    job_file = queue_dir / f"job_{jid}.txt"
    job_file.write_text(
        "\n".join(
            [
                "COMPANY: Acme AI",
                "ROLE: ML Platform Engineer",
                "JOB_ID: 9001",
                "FIT_SCORE: 9",
                f"FIT_REASON: {long_reason}",
                f"DB_ID: {jid}",
                "URL: https://boards.greenhouse.io/acme/jobs/9001",
                "",
                "We build distributed ML platforms in Python and PyTorch.",
            ]
        ),
        encoding="utf-8",
    )

    bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
    all_sel = resume_bank.build_all_selection(bank)
    preselected_payload = {
        "company": "Acme AI",
        "role": "ML Platform Engineer",
        "job_id": "9001",
        "score": 9,
        "reason": long_reason,
        "selected_experience_ids": list(all_sel.experience_ids),
        "selected_bullets": {k: list(v) for k, v in all_sel.selected_bullets.items()},
        "selected_education_ids": list(all_sel.education_ids),
        "selected_project_ids": list(all_sel.project_ids),
        "selected_publication_ids": list(all_sel.publication_ids),
        "selected_skill_ids": [sid for sids in all_sel.selected_skills_by_cat.values() for sid in sids],
    }

    class _FakeCompileResult:
        ok = True
        pages = 1
        fill_ratio = 0.85
        pdf_bytes = b"%PDF-1.4\n%fake\n"
        error = None
        diagnostics = ""

    class _FakeLLMClient:
        def generate(self, _prompt: str, **_kwargs: Any) -> str:
            return json.dumps({**preselected_payload, "job_file": job_file.name})

    rc = run_agent.run_headless_agent(
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        skip_fit_prepass=True,
        tailor_llm_client=_FakeLLMClient(),
        compile_fn=lambda _tex: _FakeCompileResult(),
    )
    assert rc == 0
    row = db.get_job(jid, db_path=db_path)
    assert row is not None
    assert row["fit_reason"] == long_reason


def test_fit_scorer_and_recalculator_preserve_long_multi_sentence_reason(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=7)

    long_reason_1 = (
        "Candidate demonstrates deep Python, FastAPI, SQL, and PyTorch engineering experience "
        "across production ETL and model evaluation systems. "
        "All core technical requirements and Toronto hybrid location constraints are satisfied "
        "with zero sponsorship blockers. "
        "Recommended for immediate tailoring."
    )
    long_reason_2 = (
        "Recalculated assessment confirms strong alignment across distributed ML inference, "
        "benchmarking harnesses, and backend APIs. "
        "The team's Python and Docker stack maps directly to recent project deliverables, "
        "and compensation is within target range for Toronto."
    )
    assert len(long_reason_1) > 250
    assert len(long_reason_2) > 250

    jid1, _ = db.upsert_job(
        raw_text="Senior ML Engineer in Toronto. Python, PyTorch, FastAPI.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme AI",
        role="Senior ML Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    q_file = queue_dir / f"job_{jid1}.txt"
    q_file.write_text(f"DB_ID: {jid1}\n\nSenior ML Engineer in Toronto.\n", encoding="utf-8")

    # Also test prepend_job_metadata directly
    direct_file = tmp_path / "direct_job.txt"
    direct_file.write_text("Raw body line.\n", encoding="utf-8")
    fit_scorer.prepend_job_metadata(
        direct_file,
        company="Acme AI",
        role="Senior ML Engineer",
        job_id="101",
        score=9,
        reason=long_reason_1,
    )
    direct_text = direct_file.read_text(encoding="utf-8")
    assert f"FIT_REASON: {long_reason_1}" in direct_text

    class _ScorerClient:
        def complete(self, prompt: str) -> str:
            return json.dumps(
                [
                    {
                        "db_id": jid1,
                        "company": "Acme AI",
                        "role": "Senior ML Engineer",
                        "job_id": "101",
                        "score": 9,
                        "reason": long_reason_1,
                        "pay": "120000-150000 CAD/year",
                    }
                ]
            )

    summary = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=_ScorerClient(),
        project_root=tmp_path,
    )
    assert summary["kept"] == 1

    assert f"FIT_REASON: {long_reason_1}" in q_file.read_text(encoding="utf-8")

    class _RecalcClient:
        def complete(self, prompt: str) -> str:
            return json.dumps(
                {
                    "db_id": jid1,
                    "company": "Acme AI",
                    "role": "Senior ML Engineer",
                    "job_id": "101",
                    "score": 8,
                    "reason": long_reason_2,
                    "pay": "",
                }
            )

    recalc_res = fit_recalculator.recalculate_llm_fit(
        db_path,
        jid1,
        config={"resume_bank_dir": bank_dir, "llm_client": _RecalcClient()},
    )
    assert recalc_res["fit_score"] == 8
    assert recalc_res["fit_reason"] == long_reason_2
    assert recalc_res["job"]["fit_reason"] == long_reason_2


# ---------------------------------------------------------------------------
# 2. Refilter separation (prefilter.py & POST /api/jobs/refilter)
# ---------------------------------------------------------------------------


def test_prefilter_populates_deterministic_fit_without_overwriting_llm_fit(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    filters_path = tmp_path / "config" / "filters.yaml"
    _write_filters_yaml(filters_path)

    llm_reason_keep = "LLM evaluation: strong backend architecture fit and Python depth."
    llm_reason_reject = "LLM evaluation: borderline domain fit, worth keeping on record."

    jid_pass, _ = db.upsert_job(
        raw_text="Python FastAPI PyTorch ML Engineer in Toronto, Canada.",
        canonical_url="https://example.com/jobs/pass-1",
        company="NorthStar",
        role="ML Engineer",
        location="Toronto, ON",
        status="DISCOVERED",
        db_path=db_path,
    )
    db.update_llm_fit(jid_pass, 9, llm_reason_keep, db_path=db_path)

    jid_reject, _ = db.upsert_job(
        raw_text="Python Backend Engineer. Security clearance required for all applicants.",
        canonical_url="https://example.com/jobs/reject-1",
        company="GovTech",
        role="Backend Engineer",
        location="Toronto, ON",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    db.update_llm_fit(jid_reject, 8, llm_reason_reject, fit_threshold=9, db_path=db_path)

    summary = prefilter.run_prefilter(
        db_path=db_path,
        filters_path=filters_path,
        recheck=True,
        resume_bank_dir=bank_dir,
    )
    assert summary["evaluated"] == 2
    assert summary["passed"] == 1
    assert summary["rejected"] == 1

    job_pass = db.get_job(jid_pass, db_path=db_path)
    job_reject = db.get_job(jid_reject, db_path=db_path)
    assert job_pass is not None and job_reject is not None

    # Statuses updated by deterministic prefilter
    assert job_pass["status"] == "PREFILTER_PASSED"
    assert job_reject["status"] == "REJECTED_RULES"

    # Deterministic fields populated
    assert job_pass["resume_match_score"] is not None and job_pass["resume_match_score"] > 0.0
    assert job_pass["deterministic_fit_reason"]
    assert job_reject["resume_match_score"] is not None
    assert "security clearance required" in (job_reject["deterministic_fit_reason"] or "").lower()

    # Existing LLM fit_score and fit_reason NEVER overwritten
    assert job_pass["fit_score"] == 9
    assert job_pass["fit_reason"] == llm_reason_keep
    assert job_reject["fit_score"] == 8
    assert job_reject["fit_reason"] == llm_reason_reject


def test_api_jobs_refilter_preserves_llm_fit_and_updates_deterministic_fields(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    filters_path = tmp_path / "config" / "filters.yaml"
    _write_filters_yaml(filters_path)
    settings_path = tmp_path / "config" / "settings.yaml"
    settings_path.write_text("{}\n", encoding="utf-8")
    profile_path = tmp_path / "config" / "profile.yaml"
    profile_path.write_text("personal:\n  country: Canada\n", encoding="utf-8")
    sources_path = tmp_path / "config" / "sources.yaml"
    sources_path.write_text("boards: []\n", encoding="utf-8")
    csv_path = tmp_path / "summary.csv"

    existing_llm_reason = "Preserved multi-sentence LLM rationale. Should remain untouched after refilter."
    jid, _ = db.upsert_job(
        raw_text="ML Engineer working with Python, PyTorch, SQL, and Docker in Toronto.",
        canonical_url="https://example.com/jobs/api-refilter",
        company="Maple AI",
        role="ML Engineer",
        location="Toronto, ON",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    db.update_llm_fit(jid, 9, existing_llm_reason, fit_threshold=10, db_path=db_path)

    app = dashboard.create_app(
        db_path=db_path,
        settings_path=settings_path,
        profile_path=profile_path,
        filters_path=filters_path,
        sources_path=sources_path,
        resume_bank_dir=bank_dir,
        tailored_dir=tmp_path / "tailored",
        queue_dir=tmp_path / "queue",
        csv_path=csv_path,
        project_root=tmp_path,
        jobs_file=tmp_path / "manual_jobs.txt",
        prompts_dir=tmp_path / "prompts",
    )
    client = TestClient(app)

    resp = client.post("/api/jobs/refilter", json={})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["evaluated"] == 1

    updated = db.get_job(jid, db_path=db_path)
    assert updated is not None
    assert updated["fit_score"] == 9
    assert updated["fit_reason"] == existing_llm_reason
    assert updated["resume_match_score"] is not None and updated["resume_match_score"] > 0.0
    assert updated["deterministic_fit_reason"]
    assert csv_path.exists()


# ---------------------------------------------------------------------------
# 3. LinkedIn extraction (localized suffixes, placeholder rejection, guest_fetcher)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "suffix",
    ["LinkedIn Perú", "LinkedIn Peru", "LinkedIn Canada", "LinkedIn Brasil"],
)
def test_linkedin_strips_localized_suffixes_and_rejects_placeholder_company(suffix: str):
    for sep in ("|", "-", "–", "—"):
        role, company, loc = lsf._parse_serp_title(f"Senior Python Engineer {sep} {suffix}")
        assert role == "Senior Python Engineer"
        assert company == "Unknown"
        assert loc == ""

    assert lsf.is_linkedin_placeholder_company(suffix) is True
    assert lsf.is_linkedin_placeholder_company("Andean Systems") is False

    # Placeholder company in middle segment or "<Company> hiring <Role>" is rejected
    r_mid, c_mid, l_mid = lsf._parse_serp_title(f"Data Engineer - {suffix} - Lima")
    assert r_mid == "Data Engineer"
    assert c_mid == "Unknown"
    assert l_mid == "Lima"

    r_hire, c_hire, l_hire = lsf._parse_serp_title(f"{suffix} hiring Data Engineer in Lima")
    assert r_hire == "Data Engineer"
    assert c_hire == "Unknown"
    assert l_hire == "Lima"


def test_linkedin_guest_fetcher_enriches_and_falls_back_cleanly_without_linkedin_prefix():
    fake_items = [
        {
            "title": "ML Engineer | LinkedIn Perú",
            "href": "https://pe.linkedin.com/jobs/view/ml-engineer-111222333",
            "body": "2026-12-01 · Short SERP snippet.",
        },
        {
            "title": "Backend Engineer | LinkedIn Canada",
            "href": "https://ca.linkedin.com/jobs/view/444555666",
            "body": "Date: 2026-12-02 · Build distributed APIs.",
        },
        {
            "title": "Platform Engineer - LinkedIn Brasil - São Paulo",
            "href": "https://br.linkedin.com/jobs/view/777888999",
            "body": "Posted 3 days ago · Kubernetes and Go.",
        },
    ]

    def _guest_fetcher(job_id: str):
        if job_id == "111222333":
            return {
                "role": "Senior ML Engineer",
                "company": "Inca Labs",
                "location": "Lima, Peru",
                "description": "Full guest description: Build NLP models and FastAPI services.",
            }
        # Simulate guest fetch failure / rate-limit for remaining items
        return None

    with patch.object(lsf.harvest_boards, "_search_query_with_fallback", return_value=fake_items):
        rows = lsf.search_linkedin_jobs_via_ddgs(
            search_term="Engineer",
            ddgs_client=object(),
            guest_fetcher=_guest_fetcher,
        )

    assert len(rows) == 3

    # Item 1: enriched via guest_fetcher
    assert rows[0]["title"] == "Senior ML Engineer"
    assert rows[0]["company"] == "Inca Labs"
    assert rows[0]["location"] == "Lima, Peru"
    assert rows[0]["description"] == "Full guest description: Build NLP models and FastAPI services."

    # Item 2 & 3: guest fetch failed -> company is Unknown (not "LinkedIn ..."),
    # and description does not prepend "Title at LinkedIn ... . Date"
    assert rows[1]["company"] == "Unknown"
    assert "LinkedIn" not in rows[1]["description"]
    assert "Date: 2026-12-02 · Build distributed APIs." in rows[1]["description"]

    assert rows[2]["company"] == "Unknown"
    assert rows[2]["location"] == "São Paulo"
    assert "LinkedIn" not in rows[2]["description"]
    assert "Posted 3 days ago · Kubernetes and Go." in rows[2]["description"]


def test_fetch_linkedin_guest_posting_edge_cases():
    with patch.object(lsf.requests, "get") as mock_get:
        assert lsf.fetch_linkedin_guest_posting("") is None
        mock_get.assert_not_called()

    with patch.object(lsf.requests, "get", side_effect=requests.Timeout("timed out")):
        assert lsf.fetch_linkedin_guest_posting("1234567") is None

    alt_html = """
    <html><body>
      <h1 class="top-card-layout__title">Staff Platform Engineer</h1>
      <div class="top-card-layout__second-subline">
        <span class="topcard__flavor">LinkedIn Perú</span>
      </div>
      <div class="description__text"><p>Design resilient cloud systems.</p></div>
    </body></html>
    """

    class _Resp:
        status_code = 200
        text = alt_html

    with patch.object(lsf.requests, "get", return_value=_Resp()):
        parsed = lsf.fetch_linkedin_guest_posting("1234567")
    assert parsed is not None
    assert parsed["role"] == "Staff Platform Engineer"
    # Placeholder company inside guest HTML is also rejected
    assert parsed["company"] == ""
    assert parsed["description"] == "Design resilient cloud systems."


# ---------------------------------------------------------------------------
# 4. pay_extractor.py + prefilter + DB/CSV + LLM confirmation
# ---------------------------------------------------------------------------


def test_pay_extractor_single_ranges_benefits_stripping_and_location_currency():
    # Single value
    r_single = pay_extractor.extract_compensation("Base pay: 60000 USD/year + 401k + dental")
    assert r_single == {
        "pay_display": "60000 USD/year",
        "pay_min": 60000.0,
        "pay_max": 60000.0,
        "pay_currency": "USD",
        "pay_period": "year",
    }

    # Hourly range
    r_hourly = pay_extractor.extract_compensation("Contract rate: 50-80 CAD/hour, no benefits")
    assert r_hourly == {
        "pay_display": "50-80 CAD/hour",
        "pay_min": 50.0,
        "pay_max": 80.0,
        "pay_currency": "CAD",
        "pay_period": "hour",
    }

    # Annual range with explicit CAD/year
    r_annual = pay_extractor.extract_compensation("Salary range 80000-120000 CAD/year + equity")
    assert r_annual == {
        "pay_display": "80000-120000 CAD/year",
        "pay_min": 80000.0,
        "pay_max": 120000.0,
        "pay_currency": "CAD",
        "pay_period": "year",
    }

    # Compact k-range with benefits/equity text stripped
    r_k = pay_extractor.extract_compensation("$120k-$150k + equity + RSUs + full medical benefits")
    assert r_k == {
        "pay_display": "120000-150000 USD/year",
        "pay_min": 120000.0,
        "pay_max": 150000.0,
        "pay_currency": "USD",
        "pay_period": "year",
    }

    # Location currency inference: Toronto -> CAD, NYC -> USD, London -> GBP, Berlin -> EUR, Lima -> PEN
    assert pay_extractor.extract_compensation("$95k-$115k", location="Toronto, ON")["pay_currency"] == "CAD"
    assert pay_extractor.extract_compensation("$130k-$160k", location="NYC")["pay_currency"] == "USD"
    assert pay_extractor.extract_compensation("£60,000-£75,000/year", location="London, UK")["pay_currency"] == "GBP"
    assert pay_extractor.extract_compensation("€70,000-€85,000/year", location="Berlin, Germany")["pay_currency"] == "EUR"
    assert pay_extractor.extract_compensation("S/ 9,000 - S/ 12,000/month", location="Lima, Perú")["pay_currency"] == "PEN"


def test_prefilter_extracts_pay_and_persists_db_and_csv(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    filters_path = tmp_path / "config" / "filters.yaml"
    _write_filters_yaml(filters_path)

    jid, _ = db.upsert_job(
        raw_text=(
            "ML Engineer in Toronto, Canada. Python, PyTorch, FastAPI.\n"
            "Compensation: $90k-$120k + equity + health benefits."
        ),
        canonical_url="https://example.com/jobs/pay-prefilter",
        company="Ontario AI",
        role="ML Engineer",
        location="Toronto, ON",
        status="DISCOVERED",
        db_path=db_path,
    )

    prefilter.run_prefilter(
        db_path=db_path,
        filters_path=filters_path,
        resume_bank_dir=bank_dir,
    )

    job = db.get_job(jid, db_path=db_path)
    assert job is not None
    assert job["pay_display"] == "90000-120000 CAD/year"
    assert job["pay_min"] == 90000.0
    assert job["pay_max"] == 120000.0
    assert job["pay_currency"] == "CAD"
    assert job["pay_period"] == "year"

    csv_path = db.export_summary_csv(csv_path=tmp_path / "summary.csv", db_path=db_path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["Pay"] == "90000-120000 CAD/year"


def test_llm_confirmation_updates_pay_in_fit_scorer_and_fit_recalculator(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=7)

    jid, _ = db.upsert_job(
        raw_text="Senior Python Engineer in Toronto, ON.",
        canonical_url="https://boards.greenhouse.io/c/jobs/900",
        company="Maple Systems",
        role="Senior Python Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    (queue_dir / f"job_{jid}.txt").write_text(
        f"DB_ID: {jid}\n\nSenior Python Engineer in Toronto, ON.\n",
        encoding="utf-8",
    )

    class _ScorerPayClient:
        def complete(self, prompt: str) -> str:
            return json.dumps(
                [
                    {
                        "db_id": jid,
                        "company": "Maple Systems",
                        "role": "Senior Python Engineer",
                        "job_id": "900",
                        "score": 8,
                        "reason": "Strong Python and FastAPI fit.",
                        "pay": "50-80 CAD/hour",
                    }
                ]
            )

    fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=_ScorerPayClient(),
        project_root=tmp_path,
    )
    after_scorer = db.get_job(jid, db_path=db_path)
    assert after_scorer is not None
    assert after_scorer["pay_display"] == "50-80 CAD/hour"
    assert after_scorer["pay_min"] == 50.0
    assert after_scorer["pay_max"] == 80.0
    assert after_scorer["pay_currency"] == "CAD"
    assert after_scorer["pay_period"] == "hour"

    class _RecalcPayClient:
        def complete(self, prompt: str) -> str:
            return json.dumps(
                {
                    "db_id": jid,
                    "company": "Maple Systems",
                    "role": "Senior Python Engineer",
                    "job_id": "900",
                    "score": 9,
                    "reason": "Updated LLM confirmation with full-time salary band.",
                    "pay": "$120k-$150k",
                }
            )

    recalc = fit_recalculator.recalculate_llm_fit(
        db_path,
        jid,
        config={"resume_bank_dir": bank_dir, "llm_client": _RecalcPayClient()},
    )
    assert recalc["job"]["pay_display"] == "120000-150000 CAD/year"
    assert recalc["job"]["pay_min"] == 120000.0
    assert recalc["job"]["pay_max"] == 150000.0
    assert recalc["job"]["pay_currency"] == "CAD"
    assert recalc["job"]["pay_period"] == "year"
