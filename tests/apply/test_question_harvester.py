"""Tests for lazy ATS API custom-question harvesting before answer drafting."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from resume_agent.apply import draft_answers, question_harvester
from resume_agent.core import db


def _sample_profile() -> dict:
    return {
        "personal": {
            "full_name": "Alex Candidate",
            "first_name": "Alex",
            "last_name": "Candidate",
            "email": "alex@example.com",
            "phone": "555-0100",
            "location": "Toronto, ON, Canada",
            "city": "Toronto",
            "state": "ON",
            "country": "Canada",
        },
        "links": {
            "linkedin": "https://linkedin.com/in/alex-candidate",
            "github": "https://github.com/alex-candidate",
            "portfolio": "https://alex.dev",
        },
        "education": [
            {
                "school": "University of Toronto",
                "degree": "B.Sc.",
                "field_of_study": "Computer Science",
                "graduation_year": "2024",
            }
        ],
        "work_authorization": {
            "authorized_countries": ["Canada"],
            "requires_sponsorship_by_country": {"Canada": False},
            "willing_to_relocate": True,
            "preferred_work_modes": ["Remote"],
        },
        "preferences": {
            "target_salary_min": 100000,
            "earliest_start_date": "Immediately",
            "notice_period": "2 weeks",
        },
        "eeo_defaults": {
            "gender": "Decline",
            "race_ethnicity": "Decline",
            "veteran_status": "Decline",
            "disability_status": "Decline",
        },
        "standard_answers": {
            "work_authorization": "Authorized to work in Canada.",
        },
        "never_auto_fill": ["salary", "desired compensation"],
    }


def _fake_response(payload: object, status_code: int = 200) -> SimpleNamespace:
    return SimpleNamespace(status_code=status_code, json=lambda: payload)


def test_greenhouse_global_and_eu_harvest_and_field_filtering(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    gh_global_id, _ = db.upsert_job(
        raw_text="ML Engineer at Acme",
        canonical_url="https://boards.greenhouse.io/acme/jobs/12345",
        company="Acme",
        role="ML Engineer",
        job_id="12345",
        ats_type="greenhouse",
        status="TAILORED",
        db_path=db_path,
    )
    gh_eu_id, _ = db.upsert_job(
        raw_text="AI Engineer at EuroCo",
        canonical_url="https://boards.eu.greenhouse.io/euroco/jobs/67890",
        company="EuroCo",
        role="AI Engineer",
        job_id="67890",
        ats_type="greenhouse",
        status="READY_FOR_REVIEW",
        db_path=db_path,
    )
    # Non-tailored job and unsupported ATS must be ignored
    db.upsert_job(
        raw_text="Ignored Discovered",
        canonical_url="https://boards.greenhouse.io/acme/jobs/99999",
        company="Acme",
        role="Ignored",
        job_id="99999",
        ats_type="greenhouse",
        status="DISCOVERED",
        db_path=db_path,
    )
    db.upsert_job(
        raw_text="Ignored Workday",
        canonical_url="https://acme.wd5.myworkdayjobs.com/en-US/jobs/1",
        company="Acme",
        role="Workday Role",
        ats_type="workday",
        status="TAILORED",
        db_path=db_path,
    )

    requested_urls: list[str] = []

    def _mock_get(url: str, **kwargs):
        requested_urls.append(url)
        if "boards-api.greenhouse.io/v1/boards/acme/jobs/12345?questions=true" in url:
            return _fake_response(
                {
                    "questions": [
                        {"label": "First Name", "required": True, "fields": [{"type": "input_text"}]},
                        {"label": "LinkedIn Profile", "required": False, "fields": [{"type": "input_text"}]},
                        {"label": "Resume/CV", "required": True, "fields": [{"type": "input_file"}]},
                        {"label": "What is your desired salary?", "required": False, "fields": [{"type": "input_text"}]},
                        {"label": "Why do you want to join Acme?", "required": True, "fields": [{"type": "textarea"}]},
                    ]
                }
            )
        if "boards-api.eu.greenhouse.io/v1/boards/euroco/jobs/67890?questions=true" in url:
            return _fake_response(
                {
                    "questions": [
                        {"label": "Describe a distributed system you built.", "required": True, "fields": [{"type": "textarea"}]},
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    all_jobs = db.fetch_all_jobs(db_path=db_path)
    with patch("resume_agent.apply.question_harvester.requests.get", side_effect=_mock_get):
        stats = question_harvester.harvest_questions_for_jobs(
            all_jobs,
            profile=_sample_profile(),
            db_path=db_path,
        )

    assert len(requested_urls) == 2
    assert stats["jobs_checked"] == 2
    assert stats["jobs_harvested"] == 2
    assert stats["questions_inserted"] == 2
    assert stats["errors"] == 0

    acme_answers = db.list_answers_for_job(gh_global_id, db_path=db_path)
    assert [a["question_text"] for a in acme_answers] == ["Why do you want to join Acme?"]
    assert acme_answers[0]["answer_text"] is None
    assert acme_answers[0]["source"] is None

    euro_answers = db.list_answers_for_job(gh_eu_id, db_path=db_path)
    assert [a["question_text"] for a in euro_answers] == ["Describe a distributed system you built."]


def test_lever_and_ashby_harvest_with_board_caching(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    lever_id, _ = db.upsert_job(
        raw_text="Lever Role",
        canonical_url="https://jobs.eu.lever.co/leverco/uuid-111",
        company="LeverCo",
        role="Backend Engineer",
        ats_type="lever",
        status="TAILORED",
        db_path=db_path,
    )
    ashby_id_1, _ = db.upsert_job(
        raw_text="Ashby Role 1",
        canonical_url="https://jobs.ashbyhq.com/ashbyco/job-aaa",
        company="AshbyCo",
        role="ML Engineer",
        job_id="job-aaa",
        ats_type="ashby",
        status="TAILORED",
        db_path=db_path,
    )
    ashby_id_2, _ = db.upsert_job(
        raw_text="Ashby Role 2",
        canonical_url="https://jobs.ashbyhq.com/ashbyco/job-bbb",
        company="AshbyCo",
        role="AI Engineer",
        job_id="job-bbb",
        ats_type="ashby",
        status="READY_FOR_REVIEW",
        db_path=db_path,
    )

    requested_urls: list[str] = []

    def _mock_get(url: str, **kwargs):
        requested_urls.append(url)
        if url == "https://api.eu.lever.co/v0/postings/leverco/uuid-111":
            return _fake_response(
                {
                    "customQuestions": [
                        {
                            "fields": [
                                {"text": "Email", "type": "text", "required": True},
                                {"text": "What excites you about LeverCo?", "type": "textarea", "required": True},
                            ]
                        }
                    ]
                }
            )
        if url == "https://api.ashbyhq.com/posting-api/job-board/ashbyco":
            return _fake_response(
                {
                    "jobs": [
                        {
                            "id": "job-aaa",
                            "jobUrl": "https://jobs.ashbyhq.com/ashbyco/job-aaa",
                            "applicationFormDefinition": {
                                "sections": [
                                    {
                                        "fieldEntries": [
                                            {"isRequired": True, "field": {"path": "_systemfield_name", "title": "Name", "type": "String"}},
                                            {"isRequired": True, "field": {"path": "custom_1", "title": "Tell us about a recent ML project.", "type": "LongText"}},
                                        ]
                                    }
                                ]
                            },
                        },
                        {
                            "id": "job-bbb",
                            "jobUrl": "https://jobs.ashbyhq.com/ashbyco/job-bbb",
                            "applicationFormDefinition": {
                                "sections": [
                                    {
                                        "fieldEntries": [
                                            {"isRequired": False, "field": {"path": "custom_2", "title": "LinkedIn URL", "type": "String"}},
                                            {"isRequired": True, "field": {"path": "custom_3", "title": "Why AshbyCo?", "type": "LongText"}},
                                        ]
                                    }
                                ]
                            },
                        },
                    ]
                }
            )
        raise AssertionError(f"Unexpected URL: {url}")

    jobs = db.fetch_all_jobs(db_path=db_path)
    with patch("resume_agent.apply.question_harvester.requests.get", side_effect=_mock_get):
        stats = question_harvester.harvest_questions_for_jobs(
            jobs,
            profile=_sample_profile(),
            db_path=db_path,
        )

    # Ashby board endpoint must be fetched only ONCE for both jobs on ashbyco
    assert requested_urls.count("https://api.ashbyhq.com/posting-api/job-board/ashbyco") == 1
    assert len(requested_urls) == 2
    assert stats["jobs_harvested"] == 3
    assert stats["questions_inserted"] == 3
    assert stats["errors"] == 0

    assert [a["question_text"] for a in db.list_answers_for_job(lever_id, db_path=db_path)] == [
        "What excites you about LeverCo?"
    ]
    assert [a["question_text"] for a in db.list_answers_for_job(ashby_id_1, db_path=db_path)] == [
        "Tell us about a recent ML project."
    ]
    assert [a["question_text"] for a in db.list_answers_for_job(ashby_id_2, db_path=db_path)] == [
        "Why AshbyCo?"
    ]


def test_never_overwrites_existing_answers_and_fail_open_errors(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    job_ok_id, _ = db.upsert_job(
        raw_text="Ok Job",
        canonical_url="https://boards.greenhouse.io/okco/jobs/111",
        company="OkCo",
        role="ML Engineer",
        job_id="111",
        ats_type="greenhouse",
        status="TAILORED",
        db_path=db_path,
    )
    _job_fail_id, _ = db.upsert_job(
        raw_text="Fail Job",
        canonical_url="https://boards.greenhouse.io/failco/jobs/404",
        company="FailCo",
        role="ML Engineer",
        job_id="404",
        ats_type="greenhouse",
        status="TAILORED",
        db_path=db_path,
    )

    # Pre-existing human answer (with trailing asterisk normalization test)
    db.upsert_application_answer(
        job_ok_id,
        "Why OkCo?",
        "Because OkCo builds great systems.",
        source="human",
        db_path=db_path,
    )

    def _mock_get(url: str, **kwargs):
        if "failco" in url:
            return _fake_response({}, status_code=404)
        return _fake_response(
            {
                "questions": [
                    {"label": "Why OkCo? *", "required": True, "fields": [{"type": "textarea"}]},
                    {"label": "Describe your PyTorch experience.", "required": False, "fields": [{"type": "textarea"}]},
                ]
            }
        )

    jobs = db.fetch_all_jobs(db_path=db_path)
    with patch("resume_agent.apply.question_harvester.requests.get", side_effect=_mock_get):
        stats = question_harvester.harvest_questions_for_jobs(
            jobs,
            profile=_sample_profile(),
            db_path=db_path,
        )

    assert stats["jobs_checked"] == 2
    assert stats["jobs_harvested"] == 1
    assert stats["errors"] == 1
    assert stats["questions_skipped_existing"] == 1
    assert stats["questions_inserted"] == 1

    answers = db.list_answers_for_job(job_ok_id, db_path=db_path)
    by_q = {a["question_text"]: a for a in answers}
    assert by_q["Why OkCo?"]["answer_text"] == "Because OkCo builds great systems."
    assert by_q["Why OkCo?"]["source"] == "human"
    assert by_q["Describe your PyTorch experience."]["answer_text"] is None


def test_draft_answers_cli_harvests_before_drafting_unless_disabled(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    import yaml
    from resume_agent import PROJECT_ROOT

    apply_cfg = yaml.safe_load(
        (PROJECT_ROOT / "templates" / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    )
    apply_cfg.setdefault("answer_drafting", {})["enabled"] = True
    apply_path = tmp_path / "apply.yaml"
    apply_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        (PROJECT_ROOT / "templates" / "config" / "profile.example.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    job_id, _ = db.upsert_job(
        raw_text="ML Engineer at HarvestCo",
        canonical_url="https://boards.greenhouse.io/harvestco/jobs/555",
        company="HarvestCo",
        role="ML Engineer",
        job_id="555",
        ats_type="greenhouse",
        status="TAILORED",
        db_path=db_path,
    )

    def _mock_get(url: str, **kwargs):
        return _fake_response(
            {
                "questions": [
                    {"label": "Why HarvestCo?", "required": True, "fields": [{"type": "textarea"}]},
                ]
            }
        )

    # First run with --no-harvest-questions: finds 0 unanswered jobs
    with patch("resume_agent.apply.question_harvester.requests.get", side_effect=_mock_get) as mock_get:
        rc_skip = draft_answers.main(
            [
                "--all-pending",
                "--no-harvest-questions",
                "--db-path", str(db_path),
                "--profile-path", str(profile_path),
                "--apply-config-path", str(apply_path),
            ]
        )
    assert rc_skip == 0
    assert mock_get.call_count == 0
    assert db.list_answers_for_job(job_id, db_path=db_path) == []

    # Second run without --no-harvest-questions: harvests first, then calls draft_for_job
    with (
        patch("resume_agent.apply.question_harvester.requests.get", side_effect=_mock_get) as mock_get2,
        patch(
            "resume_agent.apply.draft_answers.draft_for_job",
            return_value={
                "job_db_id": job_id,
                "results": [],
                "counts": {"reused": 0, "drafted": 1, "would_draft": 0, "blocked": 0, "skipped": 0, "failed": 0},
            },
        ) as mock_draft,
    ):
        rc_run = draft_answers.main(
            [
                "--all-pending",
                "--db-path", str(db_path),
                "--profile-path", str(profile_path),
                "--apply-config-path", str(apply_path),
            ]
        )

    assert rc_run == 0
    assert mock_get2.call_count == 1
    assert mock_draft.call_count == 1
    answers = db.list_answers_for_job(job_id, db_path=db_path)
    assert [a["question_text"] for a in answers] == ["Why HarvestCo?"]
