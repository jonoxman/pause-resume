from pathlib import Path
import pytest
import yaml

from resume_agent.core import db
from resume_agent.discovery import prefilter


def _sample_profile(**overrides) -> dict:
    base = {
        "target_role_summary": "ML and Python SWE roles.",
        "title_include": ["engineer", "scientist", "developer", "ai"],
        "title_exclude": ["director", "vp", "staff", "principal", "manager"],
        "keywords_any": ["python", "pytorch", "sql", "c#", "machine learning"],
        "min_keyword_matches": 2,
        "keywords_exclude": ["top secret clearance", "active security clearance"],
        "max_years_experience": 4,
        "allowed_locations": [],
        "blocked_companies": ["BadCorp"],
        "preferred_companies": ["DreamLab"],
        "min_llm_fit_score": 6,
        "custom_llm_notes": "Focus on early-career roles.",
    }
    base.update(overrides)
    return base


def test_title_include_exclude_and_word_boundaries():
    prof = _sample_profile()

    # "Director" in title -> rejected
    status, reason = prefilter.evaluate_job(
        {"role": "Director of AI Engineering", "raw_text": "Python and PyTorch."},
        prof,
    )
    assert status == "REJECTED_RULES"
    assert "director" in reason.lower()

    # "MVP" in title must NOT trigger "vp" exclusion; "paid" must NOT trigger "ai" inclusion
    status_mvp, _ = prefilter.evaluate_job(
        {"role": "Software Engineer - MVP Platform", "raw_text": "Build MVP systems in Python and SQL."},
        prof,
    )
    assert status_mvp == "PREFILTER_PASSED"

    status_unmatched_title, reason_title = prefilter.evaluate_job(
        {"role": "Paid Account Executive", "raw_text": "Paid sales role using Python and SQL."},
        prof,
    )
    assert status_unmatched_title == "REJECTED_RULES"
    assert "title_include" in reason_title


def test_keywords_counts_csharp_and_exclusions():
    prof = _sample_profile()

    # C# + Python -> 2 matches -> pass
    status_ok, _ = prefilter.evaluate_job(
        {"role": "Software Developer", "raw_text": "Develop backend services in C# and Python."},
        prof,
    )
    assert status_ok == "PREFILTER_PASSED"

    # Only 1 keyword -> fail
    status_low, reason_low = prefilter.evaluate_job(
        {"role": "Software Developer", "raw_text": "Develop services in Python and Go."},
        prof,
    )
    assert status_low == "REJECTED_RULES"
    assert "1/2" in reason_low

    # Excluded phrase -> fail
    status_excl, reason_excl = prefilter.evaluate_job(
        {"role": "AI Engineer", "raw_text": "Python, PyTorch. Must hold an active security clearance."},
        prof,
    )
    assert status_excl == "REJECTED_RULES"
    assert "active security clearance" in reason_excl.lower()


def test_experience_years_cap_conservative_parsing():
    prof = _sample_profile(max_years_experience=4)

    # Explicit 5+ years -> reject
    s1, r1 = prefilter.evaluate_job(
        {"role": "AI Engineer", "raw_text": "Python, PyTorch. Requires 5+ years of professional software experience."},
        prof,
    )
    assert s1 == "REJECTED_RULES"
    assert "5+ years" in r1

    # Explicit minimum 6 years -> reject
    s2, r2 = prefilter.evaluate_job(
        {"role": "Data Scientist", "raw_text": "Python, SQL. Minimum of 6 years in data science."},
        prof,
    )
    assert s2 == "REJECTED_RULES"
    assert "6+ years" in r2

    # Range 3-5 years -> conservative lower bound is 3 <= 4 -> pass!
    s3, _ = prefilter.evaluate_job(
        {"role": "ML Engineer", "raw_text": "Python, PyTorch. 3-5 years of relevant engineering experience."},
        prof,
    )
    assert s3 == "PREFILTER_PASSED"

    # Company blurb "50+ years of industry experience" and "18+ years of age" -> ignored -> pass!
    s4, _ = prefilter.evaluate_job(
        {
            "role": "Software Engineer",
            "raw_text": "Acme has 50+ years of industry experience. Applicants must be 18+ years of age. Python, SQL.",
        },
        prof,
    )
    assert s4 == "PREFILTER_PASSED"


def test_blocked_preferred_companies_and_locations():
    prof = _sample_profile(allowed_locations=["Toronto", "Remote"])

    s_block, r_block = prefilter.evaluate_job(
        {"company": "BadCorp Inc.", "role": "AI Engineer", "raw_text": "Toronto. Python, PyTorch."},
        prof,
    )
    assert s_block == "REJECTED_RULES"
    assert "BadCorp" in r_block

    s_loc_fail, r_loc_fail = prefilter.evaluate_job(
        {"company": "OtherCo", "role": "AI Engineer", "raw_text": "Onsite in Austin, TX. Python, PyTorch."},
        prof,
    )
    assert s_loc_fail == "REJECTED_RULES"
    assert "allowed_locations" in r_loc_fail

    # Preferred company bypasses soft location & keyword count rules
    s_pref, r_pref = prefilter.evaluate_job(
        {"company": "DreamLab", "role": "Research Member", "raw_text": "Onsite in Zurich. Rust."},
        prof,
    )
    assert s_pref == "PREFILTER_PASSED"
    assert "DreamLab" in r_pref


def test_run_prefilter_and_recheck_workflow(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    filters_file = tmp_path / "filters.yaml"

    strict_cfg = {
        "active_profile": "default",
        "profiles": {"default": _sample_profile(max_years_experience=2)},
    }
    filters_file.write_text(yaml.safe_dump(strict_cfg), encoding="utf-8")

    jid_recheck, _ = db.upsert_job(
        raw_text="##### ML Engineer\nAcme\nRequires 4+ years of engineering experience with Python and PyTorch.",
        db_path=db_file,
    )
    jid_tailored, _ = db.upsert_job(
        raw_text="##### Staff ML Engineer\nAcme\nRequires 8+ years of experience with Python and PyTorch.",
        db_path=db_file,
    )
    db.update_tailoring_result(jid_tailored, status="TAILORED", fit_score=8, fit_reason="Done", db_path=db_file)

    stats1 = prefilter.run_prefilter(db_path=db_file, filters_path=filters_file, recheck=False)
    assert stats1["evaluated"] == 1
    assert stats1["rejected"] == 1
    assert db.get_job(jid_recheck, db_path=db_file)["status"] == "REJECTED_RULES"

    # Relax max_years_experience to 5 and run --recheck
    relaxed_cfg = {
        "active_profile": "default",
        "profiles": {"default": _sample_profile(max_years_experience=5)},
    }
    filters_file.write_text(yaml.safe_dump(relaxed_cfg), encoding="utf-8")

    stats2 = prefilter.run_prefilter(db_path=db_file, filters_path=filters_file, recheck=True)
    assert stats2["passed"] == 1
    assert db.get_job(jid_recheck, db_path=db_file)["status"] == "PREFILTER_PASSED"
    # Already-tailored jobs must never be overwritten by --recheck
    assert db.get_job(jid_tailored, db_path=db_file)["status"] == "TAILORED"


def test_company_header_does_not_leak_body_and_location_uses_structured_fields():
    profile = {
        "blocked_companies": ["Canonical"],
        "preferred_companies": [],
        "title_include": ["Software Engineer"],
        "title_exclude": [],
        "keywords_any": ["Python"],
        "min_keyword_matches": 1,
        "keywords_exclude": [],
        "allowed_locations": ["Toronto", "Remote"],
        "max_years_experience": 5,
    }
    # Company is "Acme" explicitly; body mentions "canonical architecture" -> must NOT be blocked
    job_ok = {
        "company": "Acme",
        "role": "Software Engineer",
        "location": "Toronto, ON",
        "workplace_type": "onsite",
        "raw_text": (
            "Company: Acme\n"
            "Role: Software Engineer\n\n"
            "We build canonical data pipelines in Python for enterprise teams."
        ),
    }
    status, _ = prefilter.evaluate_job(job_ok, profile)
    assert status == "PREFILTER_PASSED"

    # Onsite in Berlin with "Remote" mentioned in body -> must NOT match "Remote" in allowed_locations
    job_berlin_onsite = {
        "company": "Acme",
        "role": "Software Engineer",
        "location": "Berlin, Germany",
        "workplace_type": "onsite",
        "raw_text": (
            "Company: Acme\n"
            "Role: Software Engineer\n\n"
            "We collaborate with remote teams using Python."
        ),
    }
    status2, reason2 = prefilter.evaluate_job(job_berlin_onsite, profile)
    assert status2 == "REJECTED_RULES"
    assert "location" in reason2.lower()


def test_resume_parser_includes_all_projects_and_scores_bm25():
    from resume_agent.discovery import resume_parser

    template_bank = Path("templates/resume_bank")
    parsed = resume_parser.parse_resume_bank(template_bank)
    assert parsed.highest_degree == "bachelor"
    assert "python" in parsed.skills
    assert "pytorch" in parsed.skills
    # Alternate/unpinned project "Model Evaluation Harness" must be included
    assert "hyperparameter" in parsed.corpus_tokens
    assert "macro-f1" in parsed.corpus_tokens

    relevant_score = resume_parser.compute_resume_match_score(
        "ML Engineer: Build PyTorch sequence classifiers, hyperparameter sweeps, Python, FastAPI, Docker.",
        parsed,
    )
    unrelated_score = resume_parser.compute_resume_match_score(
        "Registered Nurse: Provide bedside clinical patient care in hospital ICU.",
        parsed,
    )
    assert isinstance(relevant_score, int)
    assert isinstance(unrelated_score, int)
    assert 1 <= relevant_score <= 10
    assert 1 <= unrelated_score <= 10
    assert relevant_score >= 3
    assert unrelated_score == 1
    assert relevant_score > unrelated_score


def test_eligibility_knockout_degree_gate_and_resume_score_gate(tmp_path: Path):
    from resume_agent.core import config_loader
    from resume_agent.discovery import resume_parser
    from resume_agent.ops import daily_pipeline

    parsed = resume_parser.parse_resume_bank(Path("templates/resume_bank"))
    prof = _sample_profile(min_resume_match_score=2, enforce_degree_match=True)

    candidate_profile = {
        "work_authorization": {
            "authorized_countries": ["Canada"],
            "requires_sponsorship_by_country": {"Canada": False, "United States": True},
        },
        "never_auto_fill": ["clearance"],
    }

    # US job requiring sponsorship -> rejected by eligibility knockout
    s_us, r_us = prefilter.evaluate_job(
        {
            "role": "Software Engineer",
            "location": "San Francisco, United States",
            "raw_text": "Python, PyTorch, SQL. We are unable to sponsor visas for this role.",
        },
        prof,
        parsed_resume=parsed,
        candidate_profile=candidate_profile,
    )
    assert s_us == "REJECTED_RULES"
    assert "eligibility knockout" in r_us.lower()

    # Canada job where candidate is authorized and needs no sponsorship -> passes
    s_ca, _ = prefilter.evaluate_job(
        {
            "role": "Software Engineer",
            "location": "Toronto, Canada",
            "raw_text": "Python, PyTorch, SQL, Docker, FastAPI. We are unable to sponsor visas for this role.",
        },
        prof,
        parsed_resume=parsed,
        candidate_profile=candidate_profile,
    )
    assert s_ca == "PREFILTER_PASSED"

    # PhD required (without "or master") -> rejected for bachelor candidate
    s_phd, r_phd = prefilter.evaluate_job(
        {
            "role": "AI Engineer",
            "raw_text": "Python, PyTorch, SQL. PhD required in Computer Science.",
        },
        prof,
        parsed_resume=parsed,
    )
    assert s_phd == "REJECTED_RULES"
    assert "phd required" in r_phd.lower()

    # PhD required or Master's -> passes degree gate
    s_phd_or_ms, _ = prefilter.evaluate_job(
        {
            "role": "AI Engineer",
            "raw_text": "Python, PyTorch, SQL, Docker. PhD required or Master's degree in CS.",
        },
        prof,
        parsed_resume=parsed,
    )
    assert s_phd_or_ms == "PREFILTER_PASSED"

    # Low resume match score -> rejected unless preferred company
    s_low_bm25, r_low_bm25 = prefilter.evaluate_job(
        {
            "role": "Software Engineer",
            "raw_text": "Python and SQL for mainframe COBOL payroll billing systems.",
        },
        _sample_profile(min_resume_match_score=5),
        parsed_resume=parsed,
    )
    assert s_low_bm25 == "REJECTED_RULES"
    assert "resume match score" in r_low_bm25.lower()

    # Daily pipeline tailoring selection prioritizes higher resume match score
    jobs = [
        {
            "id": 1,
            "company": "Alpha",
            "role": "Software Engineer",
            "raw_text": "Python and SQL.",
            "posted_at": "2026-11-29T00:00:00Z",
        },
        {
            "id": 2,
            "company": "Beta",
            "role": "ML Engineer",
            "raw_text": "PyTorch, Scikit-Learn, Python, FastAPI, Docker, PostgreSQL, hyperparameter sweeps.",
            "posted_at": "2026-11-28T00:00:00Z",
        },
    ]
    selected = daily_pipeline.select_jobs_for_tailoring(jobs, [], 1, parsed_resume=parsed)
    assert len(selected) == 1
    assert selected[0]["id"] == 2

    # filters.example.yaml validates cleanly with new schema fields
    loaded = config_loader.load_filters(Path("templates/config/filters.example.yaml"))
    assert loaded["profiles"]["default"]["min_resume_match_score"] == 2
    assert loaded["profiles"]["default"]["enforce_degree_match"] is True
    assert loaded["profiles"]["default"]["disallowed_locations"] == []


def test_geo_locked_remote_structured_and_body_residency_rules():
    prof_us_ca = _sample_profile(allowed_locations=["Toronto", "Canada", "United States", "Remote"])

    # 1. Geo-qualified remote locations outside allowed_locations -> rejected at zero tokens
    for loc_str in ("Remote - Indonesia", "Remote (Brazil)", "Remote, EMEA"):
        status, reason = prefilter.evaluate_job(
            {
                "role": "Software Engineer",
                "location": loc_str,
                "workplace_type": "remote",
                "raw_text": "Build Python and PyTorch services.",
            },
            prof_us_ca,
        )
        assert status == "REJECTED_RULES", f"Expected reject for {loc_str}"
        assert "geo-locked remote" in reason.lower()

    # workplace_type == remote + non-allowed city/country
    s_wp, r_wp = prefilter.evaluate_job(
        {
            "role": "Software Engineer",
            "location": "Jakarta, Indonesia",
            "workplace_type": "remote",
            "raw_text": "Build Python and PyTorch services.",
        },
        prof_us_ca,
    )
    assert s_wp == "REJECTED_RULES"
    assert "geo-locked remote" in r_wp.lower()

    # 2. Body-text explicit residency-lock clauses -> rejected when none of allowed_locations match
    indonesia_jd = (
        "This role is remote, but candidates must be based in Indonesia. "
        "We are hiring specifically for this market, so applicants should already be based in Indonesia. "
        "Stack: Python, PyTorch, SQL."
    )
    s_indo, r_indo = prefilter.evaluate_job(
        {"role": "ML Engineer", "location": "Remote", "workplace_type": "remote", "raw_text": indonesia_jd},
        prof_us_ca,
    )
    assert s_indo == "REJECTED_RULES"
    assert "residency-locked" in r_indo.lower()

    for clause_text in (
        "Applicants must reside in Germany to be considered. Python, PyTorch.",
        "Candidates must be located in India for payroll compliance. Python, PyTorch.",
        "We are hiring specifically for the Brazil market. Python, PyTorch.",
        "Candidates located in Poland will be prioritized. Python, PyTorch.",
        "This position is remote from Argentina only. Python, PyTorch.",
    ):
        s_c, r_c = prefilter.evaluate_job(
            {"role": "Software Engineer", "location": "Remote", "workplace_type": "remote", "raw_text": clause_text},
            prof_us_ca,
        )
        assert s_c == "REJECTED_RULES", f"Expected reject for: {clause_text}"
        assert "residency-locked" in r_c.lower()

    # 3. Multi-country allowlist containing US / Canada / UK -> passes
    s_multi, _ = prefilter.evaluate_job(
        {
            "role": "ML Engineer",
            "location": "Remote",
            "workplace_type": "remote",
            "raw_text": "Candidates must be based in the US, Canada, or UK. Python, PyTorch, SQL.",
        },
        prof_us_ca,
    )
    assert s_multi == "PREFILTER_PASSED"

    # 4. Innocent global office mentions -> NOT falsely rejected
    s_offices, _ = prefilter.evaluate_job(
        {
            "role": "ML Engineer",
            "location": "Remote - Canada",
            "workplace_type": "remote",
            "raw_text": "We have offices in Jakarta and Tokyo and build Python and PyTorch systems.",
        },
        prof_us_ca,
    )
    assert s_offices == "PREFILTER_PASSED"

    # 5. allowed_locations=["Remote"] falls back to profile.yaml personal.country / authorized_countries
    cand_prof = {
        "personal": {"country": "Canada"},
        "work_authorization": {"authorized_countries": ["Canada", "United States"]},
    }
    prof_remote_only = _sample_profile(allowed_locations=["Remote"])
    s_fb_reject, _ = prefilter.evaluate_job(
        {
            "role": "AI Engineer",
            "location": "Remote - Indonesia",
            "workplace_type": "remote",
            "raw_text": "Python and PyTorch.",
        },
        prof_remote_only,
        candidate_profile=cand_prof,
    )
    assert s_fb_reject == "REJECTED_RULES"

    s_fb_pass, _ = prefilter.evaluate_job(
        {
            "role": "AI Engineer",
            "location": "Remote - United States",
            "workplace_type": "remote",
            "raw_text": "Python and PyTorch.",
        },
        prof_remote_only,
        candidate_profile=cand_prof,
    )
    assert s_fb_pass == "PREFILTER_PASSED"

    # 6. Optional disallowed_locations rejects explicitly disallowed geo even if allowed_locations is empty
    prof_disallowed = _sample_profile(allowed_locations=[], disallowed_locations=["EMEA", "Indonesia"])
    s_dis, r_dis = prefilter.evaluate_job(
        {
            "role": "AI Engineer",
            "location": "Remote, EMEA",
            "workplace_type": "remote",
            "raw_text": "Python and PyTorch.",
        },
        prof_disallowed,
    )
    assert s_dis == "REJECTED_RULES"
    assert "disallowed_locations" in r_dis.lower()

    # 7. Hard gate applies even to preferred_companies, while on-site/hybrid in allowed_locations stays eligible
    s_pref_geo, _ = prefilter.evaluate_job(
        {
            "company": "DreamLab",
            "role": "AI Engineer",
            "location": "Remote - Indonesia",
            "workplace_type": "remote",
            "raw_text": "Python and PyTorch.",
        },
        prof_us_ca,
    )
    assert s_pref_geo == "REJECTED_RULES"

    s_hybrid_ok, _ = prefilter.evaluate_job(
        {
            "company": "LocalCo",
            "role": "ML Engineer",
            "location": "Toronto, ON",
            "workplace_type": "hybrid",
            "raw_text": "Hybrid in Toronto. Python and PyTorch.",
        },
        prof_us_ca,
    )
    assert s_hybrid_ok == "PREFILTER_PASSED"


def test_empty_keywords_any_falls_back_to_resume_bank_skills_and_settings_knockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import shutil

    from resume_agent.core import config_loader
    from resume_agent.discovery import resume_parser

    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True)
    bank_dir = user_dir / "resume_bank"
    shutil.copytree(config_loader.PROJECT_ROOT / "templates" / "resume_bank", bank_dir)

    filters_file = cfg_dir / "filters.yaml"
    prof = _sample_profile(keywords_any=[], min_keyword_matches=2)
    filters_file.write_text(
        yaml.safe_dump({"active_profile": "default", "profiles": {"default": prof}}),
        encoding="utf-8",
    )

    settings_file = cfg_dir / "settings.yaml"
    settings_file.write_text(
        "eligibility_guard:\n  flag_knockout_phrases:\n    - unable to sponsor custom\n",
        encoding="utf-8",
    )
    profile_file = cfg_dir / "profile.yaml"
    shutil.copy2(config_loader.PROJECT_ROOT / "templates" / "config" / "profile.example.yaml", profile_file)
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(user_dir))

    _, effective = prefilter.load_effective_filter_profile(filters_file)
    parsed, cand_profile, knockout_phrases = prefilter._load_optional_prefilter_context(
        resume_bank_dir=bank_dir,
        profile_path=profile_file,
        settings_path=settings_file,
    )
    assert "unable to sponsor custom" in knockout_phrases
    cand_profile["work_authorization"]["authorized_countries"] = ["Canada"]
    cand_profile["work_authorization"]["requires_sponsorship_by_country"] = {"United States": True}

    # Empty keywords_any falls back to resume_bank/skills.yaml in evaluate_job()
    pass_status, _ = prefilter.evaluate_job(
        {"role": "ML Engineer", "raw_text": "We use Python and PyTorch daily."},
        effective,
        parsed_resume=parsed,
    )
    assert pass_status == "PREFILTER_PASSED"

    miss_status, miss_reason = prefilter.evaluate_job(
        {
            "company": "OtherCo",
            "role": "Software Engineer",
            "raw_text": "We use Cobol and Mainframe daily.",
        },
        effective,
        parsed_resume=parsed,
    )
    assert miss_status == "REJECTED_RULES"
    assert "keywords_any" in miss_reason

    status, reason = prefilter.evaluate_job(
        {
            "role": "ML Engineer",
            "location": "New York, NY",
            "raw_text": "Python PyTorch. Note: unable to sponsor custom applies here.",
        },
        effective,
        parsed_resume=parsed,
        candidate_profile=cand_profile,
        knockout_phrases=knockout_phrases,
    )
    assert status == "REJECTED_RULES"
    assert "unable to sponsor custom" in reason.lower()


def test_run_prefilter_persists_deterministic_fit_and_pay_without_overwriting_llm_fit(
    tmp_path: Path,
):
    import shutil
    from resume_agent.core import config_loader

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    filters_file = tmp_path / "filters.yaml"
    filters_file.write_text(
        yaml.safe_dump({"active_profile": "default", "profiles": {"default": _sample_profile()}}),
        encoding="utf-8",
    )
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.PROJECT_ROOT / "templates" / "resume_bank", bank_dir)

    jid, _ = db.upsert_job(
        dedupe_key="refilter-preserve-llm",
        canonical_url="https://example.com/jobs/202",
        company="Acme",
        role="ML Engineer",
        job_id="202",
        ats_type="greenhouse",
        source="test",
        raw_text="ML Engineer building Python and PyTorch systems. Salary: $80,000 - $120,000/yr.",
        location="Toronto, ON",
        db_path=db_path,
    )
    # Pre-seed an AI fit assessment
    db.update_llm_fit(
        jid,
        9,
        "AI fit: Strong Python and PyTorch alignment with candidate projects.",
        db_path=db_path,
    )

    stats = prefilter.run_prefilter(
        db_path=db_path,
        filters_path=filters_file,
        recheck=True,
        resume_bank_dir=bank_dir,
    )
    assert stats["evaluated"] == 1
    assert stats["passed"] == 1

    job = db.get_job(jid, db_path=db_path)
    assert job["status"] == "PREFILTER_PASSED"
    assert job["fit_score"] == 9
    assert job["fit_reason"] == "AI fit: Strong Python and PyTorch alignment with candidate projects."
    assert isinstance(job["resume_match_score"], int)
    assert 1 <= job["resume_match_score"] <= 10
    assert (job["deterministic_fit_reason"] or "").startswith("Rule pass:")
    assert job["pay_display"] == "80000-120000 CAD/year"
