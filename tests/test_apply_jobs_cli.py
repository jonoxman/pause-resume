import csv
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from resume_agent.apply import apply_jobs
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.apply.adapters import PrefillReport


def _make_apply_config(tmp_path: Path, *, never_auto_submit: bool = True, screenshot_on_error: bool = True) -> dict[str, Any]:
    return {
        "browser": {
            "channel": "chrome",
            "headless": False,
            "user_data_dir": str(tmp_path / "browser_profile"),
            "no_viewport": True,
            "navigation_timeout_ms": 30000,
            "action_timeout_ms": 10000,
        },
        "pacing": {
            "typing_delay_min_ms": 1,
            "typing_delay_max_ms": 5,
            "field_pause_min_ms": 1,
            "field_pause_max_ms": 5,
        },
        "safety": {
            "never_auto_submit": never_auto_submit,
            "block_linkedin_automation": True,
            "screenshot_on_error": screenshot_on_error,
            "screenshot_dir": str(tmp_path / "apply_screenshots"),
        },
        "eligibility_guard": {
            "detect_closed_phrases": ["no longer open", "this job is closed"],
            "flag_knockout_phrases": ["unable to sponsor", "citizens only"],
        },
    }


def _make_profile() -> dict[str, Any]:
    return {
        "personal": {
            "full_name": "Alex Candidate",
            "email": "alex@example.com",
            "phone": "555-0100",
            "city": "Toronto",
            "province_state": "ON",
            "country": "Canada",
            "postal_code": "90210",
        },
        "links": {
            "github": "https://github.com/alex",
            "linkedin": "https://linkedin.com/in/alex",
            "portfolio_url": "https://alex.dev",
        },
        "education": [
            {
                "institution": "Example University",
                "degree": "Bachelor of Science",
                "field": "Computer Science",
                "graduation_date": "2024-05",
                "location": "Anytown, US",
            }
        ],
        "work_authorization": {
            "authorized_countries": ["Canada"],
            "requires_sponsorship_by_country": {"Canada": False},
            "willing_to_relocate": True,
            "preferred_work_modes": ["remote", "hybrid"],
        },
        "preferences": {
            "target_salary_min": 100000,
            "earliest_start_date": "Immediate",
            "notice_period": "2 weeks",
        },
        "eeo_defaults": {
            "gender": "Decline to answer",
            "race_ethnicity": "Decline to answer",
            "veteran_status": "Decline to answer",
            "disability_status": "Decline to answer",
        },
        "standard_answers": {
            "how_did_you_hear": "Company career page",
        },
        "never_auto_fill": ["sin", "ssn", "clearance", "sponsorship"],
    }


def _seed_job(
    db_path: Path,
    *,
    company: str,
    role: str,
    ats_type: str,
    canonical_url: str,
    apply_url: str | None = None,
    status: str = "TAILORED",
    fit_score: int = 9,
    requires_login: int = 0,
    pdf_path: Path | None = None,
) -> int:
    job_db_id, _ = db.upsert_job(
        raw_text=f"Company: {company}\nRole: {role}\nDescription: Build distributed Python systems.",
        canonical_url=canonical_url,
        apply_url=apply_url,
        company=company,
        role=role,
        ats_type=ats_type,
        requires_login=requires_login,
        db_path=db_path,
    )
    db.update_tailoring_result(
        job_db_id,
        status=status,
        company=company,
        role=role,
        fit_score=fit_score,
        fit_reason="Strong match",
        tailored_pdf_path=str(pdf_path) if pdf_path is not None else None,
        db_path=db_path,
    )
    return job_db_id


class _FakePage:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeSession:
    instances: list["_FakeSession"] = []

    def __init__(self, apply_config: dict[str, Any]) -> None:
        self.apply_config = apply_config
        self.started = False
        self.closed = False
        self.pages: list[_FakePage] = []
        _FakeSession.instances.append(self)

    def start(self) -> None:
        self.started = True

    def new_page(self) -> _FakePage:
        p = _FakePage()
        self.pages.append(p)
        return p

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_fake_session():
    _FakeSession.instances.clear()
    yield
    _FakeSession.instances.clear()


def test_dry_run_lists_jobs_without_browser_profile_or_db_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "jobs.db"
    existing_pdf = tmp_path / "good.pdf"
    existing_pdf.write_bytes(b"%PDF-1.4\n")
    missing_pdf = tmp_path / "missing.pdf"

    gh_id = _seed_job(
        db_path,
        company="Acme",
        role="Backend Engineer",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        fit_score=9,
        pdf_path=existing_pdf,
    )
    li_id = _seed_job(
        db_path,
        company="LinkedCorp",
        role="Platform Engineer",
        ats_type="linkedin_easy_apply",
        canonical_url="https://www.linkedin.com/jobs/view/999",
        requires_login=1,
        fit_score=8,
        pdf_path=missing_pdf,
    )
    wd_id = _seed_job(
        db_path,
        company="WorkCorp",
        role="SRE",
        ats_type="workday",
        canonical_url="https://workcorp.wd5.myworkdayjobs.com/en-US/jobs/123",
        requires_login=1,
        fit_score=7,
        pdf_path=existing_pdf,
    )

    def _forbid_session(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("StealthBrowserSession must not be instantiated during --dry-run")

    def _forbid_profile(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("profile.yaml must not be loaded during --dry-run")

    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _forbid_session)
    monkeypatch.setattr(config_loader, "load_profile", _forbid_profile)

    before_events = {
        gh_id: len(db.fetch_job_events(gh_id, db_path=db_path)),
        li_id: len(db.fetch_job_events(li_id, db_path=db_path)),
        wd_id: len(db.fetch_job_events(wd_id, db_path=db_path)),
    }

    rc = apply_jobs.main(
        [
            "--dry-run",
            "--ats",
            "all",
            "--include-login-required",
            "--db-path",
            str(db_path),
            "--profile-path",
            str(tmp_path / "nonexistent_profile.yaml"),
            "--apply-config-path",
            str(tmp_path / "nonexistent_apply.yaml"),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert f"[DB #{gh_id}]" in out
    assert "Adapter: greenhouse" in out
    assert "PDF: OK" in out
    assert f"[DB #{li_id}]" in out
    assert "Adapter: manual_assist" in out
    assert "PDF: MISSING" in out
    assert f"[DB #{wd_id}]" in out

    # Confirm SQLite was not modified
    assert db.get_job(gh_id, db_path=db_path)["status"] == "TAILORED"
    assert db.get_job(li_id, db_path=db_path)["status"] == "TAILORED"
    assert db.get_job(wd_id, db_path=db_path)["status"] == "TAILORED"
    for jid, cnt in before_events.items():
        assert len(db.fetch_job_events(jid, db_path=db_path)) == cnt


def test_missing_pdf_skips_without_launching_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    missing_pdf = tmp_path / "missing_resume.pdf"
    job_id = _seed_job(
        db_path,
        company="Acme",
        role="Backend Engineer",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        pdf_path=missing_pdf,
    )

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: _make_apply_config(tmp_path))
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _FakeSession)

    rc = apply_jobs.run_apply_jobs(
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: pytest.fail("input_fn should not be called when PDF is missing"),
    )
    assert rc == 0
    assert _FakeSession.instances == []
    assert db.get_job(job_id, db_path=db_path)["status"] == "TAILORED"
    out = capsys.readouterr().out
    assert "[SKIP]" in out
    assert "missing on disk" in out


@pytest.mark.parametrize(
    "ats_type,url",
    [
        ("linkedin_easy_apply", "https://www.linkedin.com/jobs/view/12345"),
        ("linkedin_external", "https://www.linkedin.com/jobs/view/67890"),
        ("custom", "https://ca.linkedin.com/jobs/view/55555"),
    ],
)
def test_linkedin_jobs_never_launch_patchright_and_route_to_manual_assist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ats_type: str,
    url: str,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    job_id = _seed_job(
        db_path,
        company="LinkedInCo",
        role="SWE",
        ats_type=ats_type,
        canonical_url=url,
        requires_login=1,
        pdf_path=pdf_path,
    )

    seen_calls: list[dict[str, Any]] = []

    class _MockManualAdapter:
        def __init__(
            self,
            profile: dict[str, Any],
            apply_config: dict[str, Any],
            reusable_answer_lookup: Any = None,
            **kwargs: Any,
        ) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            seen_calls.append({"job_id": job["id"], "page": page, "pdf": pdf})
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job.get("apply_url") or job.get("canonical_url") or "",
                page_status="manual_assist",
                resume_uploaded=False,
                filled_fields=[],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message=None,
            )

    def _forbid_session(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Patchright StealthBrowserSession must NEVER launch for LinkedIn jobs")

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: _make_apply_config(tmp_path))
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _forbid_session)
    monkeypatch.setattr(apply_jobs, "ManualAssistAdapter", _MockManualAdapter)

    rc = apply_jobs.run_apply_jobs(
        job_id=job_id,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc == 0
    assert len(seen_calls) == 1
    assert seen_calls[0]["page"] is None
    assert db.get_job(job_id, db_path=db_path)["status"] == "READY_FOR_REVIEW"


def test_manual_assist_fallback_without_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    job_id = _seed_job(
        db_path,
        company="WorkdayCo",
        role="Backend Dev",
        ats_type="workday",
        canonical_url="https://workdayco.wd1.myworkdayjobs.com/careers/job/1",
        requires_login=1,
        pdf_path=pdf_path,
    )

    called: list[Any] = []

    class _MockManualAdapter:
        def __init__(
            self,
            profile: dict[str, Any],
            apply_config: dict[str, Any],
            reusable_answer_lookup: Any = None,
            **kwargs: Any,
        ) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            called.append(page)
            return PrefillReport(
                job_db_id=job["id"],
                ats_type="workday",
                url=job["canonical_url"],
                page_status="manual_assist",
                resume_uploaded=False,
                filled_fields=[],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message=None,
            )

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: _make_apply_config(tmp_path))
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _FakeSession)
    monkeypatch.setattr(apply_jobs, "ManualAssistAdapter", _MockManualAdapter)

    rc = apply_jobs.run_apply_jobs(
        ats="manual",
        include_login_required=True,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "s",
    )
    assert rc == 0
    assert called == [None]
    assert _FakeSession.instances == []
    row = db.get_job(job_id, db_path=db_path)
    assert row["status"] == "SUBMITTED"
    assert row["applied_at"] is not None


def test_safety_gate_rejects_never_auto_submit_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    monkeypatch.setattr(
        config_loader,
        "load_apply_config",
        lambda p=None: _make_apply_config(tmp_path, never_auto_submit=False),
    )
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())

    with pytest.raises(config_loader.ConfigValidationError, match="never_auto_submit"):
        apply_jobs.run_apply_jobs(db_path=db_path)


def test_hitl_outcomes_s_c_r_x_f_q_and_review_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "tailored.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    j_capture_submit = _seed_job(
        db_path,
        company="AlphaAI",
        role="ML Engineer",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/alpha/jobs/1",
        fit_score=10,
        pdf_path=pdf_path,
    )
    j_defer = _seed_job(
        db_path,
        company="BetaSystems",
        role="Backend Engineer",
        ats_type="lever",
        canonical_url="https://jobs.lever.co/beta/2",
        fit_score=9,
        pdf_path=pdf_path,
    )
    j_skip = _seed_job(
        db_path,
        company="GammaCorp",
        role="Platform Engineer",
        ats_type="ashby",
        canonical_url="https://jobs.ashbyhq.com/gamma/3",
        fit_score=8,
        pdf_path=pdf_path,
    )
    j_fail = _seed_job(
        db_path,
        company="DeltaData",
        role="Data Engineer",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/delta/4",
        fit_score=7,
        pdf_path=pdf_path,
    )
    j_quit = _seed_job(
        db_path,
        company="EpsilonLabs",
        role="SWE",
        ats_type="lever",
        canonical_url="https://jobs.lever.co/epsilon/5",
        fit_score=6,
        pdf_path=pdf_path,
    )

    class _MockAutoAdapter:
        def __init__(self, profile: dict[str, Any], apply_config: dict[str, Any], reusable_answer_lookup: Any = None) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            jid = job["id"]
            if jid == j_capture_submit:
                return PrefillReport(
                    job_db_id=jid,
                    ats_type=job["ats_type"],
                    url=job["canonical_url"],
                    page_status="ready",
                    resume_uploaded=True,
                    filled_fields=[
                        {"label": "Full Name", "value": "Alex Candidate", "highlight_for_review": False},
                        {"label": "Authorized in Canada?", "value": "Yes", "highlight_for_review": True},
                    ],
                    paused_fields=[{"label": "SIN Number", "reason": "Blocked by never_auto_fill: sin"}],
                    unanswered_questions=[{"label": "Why AlphaAI?", "required": True}],
                    knockout_warnings=["unable to sponsor"],
                    screenshot_path=None,
                    error_message=None,
                )
            if jid == j_skip:
                return PrefillReport(
                    job_db_id=jid,
                    ats_type=job["ats_type"],
                    url=job["canonical_url"],
                    page_status="closed",
                    resume_uploaded=False,
                    filled_fields=[],
                    paused_fields=[],
                    unanswered_questions=[],
                    knockout_warnings=[],
                    screenshot_path=None,
                    error_message=None,
                )
            return PrefillReport(
                job_db_id=jid,
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="ready",
                resume_uploaded=True,
                filled_fields=[],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message="Selector timeout" if jid == j_fail else None,
            )

    screenshot_calls: list[tuple[int, str]] = []

    def _mock_screenshot(page: Any, job_db_id: int, screenshot_dir: Any, tag: str = "error") -> str:
        screenshot_calls.append((job_db_id, tag))
        return str(Path(screenshot_dir) / f"job_{job_db_id}_{tag}.png")

    def _mock_capture(page: Any, unanswered: list[dict[str, Any]]) -> dict[str, str]:
        return {"Why AlphaAI?": "Love distributed ML systems."}

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: _make_apply_config(tmp_path))
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _FakeSession)
    monkeypatch.setattr(apply_jobs, "GreenhouseAdapter", _MockAutoAdapter)
    monkeypatch.setattr(apply_jobs, "LeverAdapter", _MockAutoAdapter)
    monkeypatch.setattr(apply_jobs, "AshbyAdapter", _MockAutoAdapter)
    monkeypatch.setattr(apply_jobs, "capture_filled_custom_answers", _mock_capture)
    monkeypatch.setattr(apply_jobs, "save_error_screenshot", _mock_screenshot)

    # Sequence of user inputs across the 5 jobs:
    # Job 1: 'c' (capture), then 's' (submit)
    # Job 2: 'r' (defer)
    # Job 3: 'x' + custom note (closed/skip)
    # Job 4: 'f' + custom failure note (failed)
    # Job 5: 'q' (quit without altering status)
    answers = iter(["c", "s", "r", "x", "Posting closed on site", "f", "Form crashed", "q"])

    rc = apply_jobs.run_apply_jobs(
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: next(answers),
    )
    assert rc == 0

    out = capsys.readouterr().out
    assert "[REVIEW] Authorized in Canada?: Yes" in out
    assert "SIN Number" in out
    assert "Why AlphaAI? [required]" in out
    assert "WARNING:" in out
    assert "unable to sponsor" in out
    assert "Page status is CLOSED" in out
    assert "Captured 1 custom answer(s)" in out

    # Verify DB statuses and timestamps
    r1 = db.get_job(j_capture_submit, db_path=db_path)
    assert r1["status"] == "SUBMITTED"
    assert r1["applied_at"] is not None

    r2 = db.get_job(j_defer, db_path=db_path)
    assert r2["status"] == "READY_FOR_REVIEW"

    r3 = db.get_job(j_skip, db_path=db_path)
    assert r3["status"] == "CLOSED_OR_SKIPPED"
    assert db.fetch_job_events(j_skip, db_path=db_path)[-1]["note"] == "Posting closed on site"

    r4 = db.get_job(j_fail, db_path=db_path)
    assert r4["status"] == "FAILED"
    assert r4["attempt_error"] == "Form crashed"
    assert screenshot_calls == [(j_fail, "failed")]

    r5 = db.get_job(j_quit, db_path=db_path)
    assert r5["status"] == "TAILORED"

    # Verify captured custom answer persisted in centralized answer_pool as Human (no per-job rows)
    pool_rows = db.list_answer_pool(db_path=db_path)
    assert len(pool_rows) == 1
    assert pool_rows[0]["question_text"] == "Why AlphaAI?"
    assert pool_rows[0]["answer_text"] == "Love distributed ML systems."
    assert pool_rows[0]["tag"] == "Human"
    assert db.list_answers_for_job(j_capture_submit, db_path=db_path) == []

    # Verify CSV was refreshed with Applied_At column
    assert csv_path.exists()
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    submitted_row = next(r for r in rows if int(r["DB_ID"]) == j_capture_submit)
    assert submitted_row["Status"] == "SUBMITTED"
    assert submitted_row["Applied_At"] != ""

    # Verify single persistent browser session started, each job's page closed, and session closed
    assert len(_FakeSession.instances) == 1
    sess = _FakeSession.instances[0]
    assert sess.started is True
    assert sess.closed is True
    assert len(sess.pages) == 5
    assert all(p.closed for p in sess.pages)


def test_job_id_bypasses_ats_filter_and_include_manual_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    gh_id = _seed_job(
        db_path,
        company="GreenCo",
        role="SWE",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/greenco/jobs/1",
        fit_score=8,
        pdf_path=pdf_path,
    )
    custom_id = _seed_job(
        db_path,
        company="CustomCo",
        role="Platform Dev",
        ats_type="custom",
        canonical_url="https://careers.customco.com/jobs/2",
        fit_score=7,
        pdf_path=pdf_path,
    )

    seen: list[tuple[int, Any]] = []

    class _MockGH:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            seen.append((job["id"], page))
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="ready",
                resume_uploaded=True,
                filled_fields=[],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message=None,
            )

    class _MockManual:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            seen.append((job["id"], page))
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="manual_assist",
                resume_uploaded=False,
                filled_fields=[],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message=None,
            )

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: _make_apply_config(tmp_path))
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _FakeSession)
    monkeypatch.setattr(apply_jobs, "GreenhouseAdapter", _MockGH)
    monkeypatch.setattr(apply_jobs, "ManualAssistAdapter", _MockManual)

    # --job-id targeting custom_id bypasses default --ats="greenhouse,lever,ashby"
    rc = apply_jobs.run_apply_jobs(
        job_id=custom_id,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc == 0
    assert seen == [(custom_id, None)]
    assert _FakeSession.instances == []

    seen.clear()
    # --include-manual processes both greenhouse (with browser) and custom (without browser)
    rc2 = apply_jobs.run_apply_jobs(
        include_manual=True,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "s",
    )
    assert rc2 == 0
    assert [jid for jid, _ in seen] == [gh_id, custom_id]
    assert seen[0][1] is not None
    assert seen[1][1] is None
    assert len(_FakeSession.instances) == 1
    assert _FakeSession.instances[0].closed is True


def test_field_mapper_llm_draft_highlight_and_review_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from resume_agent import PROJECT_ROOT
    from resume_agent.apply.field_mapper import FieldSpec, map_field

    profile = config_loader.load_profile(PROJECT_ROOT / "templates" / "config" / "profile.example.yaml")

    # (None, None) -> UNANSWERED_CUSTOM
    dec_none = map_field(
        FieldSpec(label="Why do you want to work here?", required=True),
        profile,
        reusable_answer_lookup=lambda _q: (None, None),
    )
    assert dec_none.action == "UNANSWERED_CUSTOM"
    assert dec_none.highlight_for_review is False

    # (ans, "Auto") and (ans, "llm_draft") -> FILL with highlight_for_review=True
    for draft_tag in ("Auto", "llm_draft"):
        dec_draft = map_field(
            FieldSpec(label="Preferred work model?", input_type="select", options=["Remote", "Hybrid"]),
            profile,
            reusable_answer_lookup=lambda _q, t=draft_tag: ("Hybrid", t),
        )
        assert dec_draft.action == "FILL"
        assert dec_draft.value == "Hybrid"
        assert dec_draft.highlight_for_review is True

    # (ans, "Human") and (ans, "vault") -> FILL with highlight_for_review=False
    for human_tag in ("Human", "vault"):
        dec_vault = map_field(
            FieldSpec(label="Why do you want to work here?"),
            profile,
            reusable_answer_lookup=lambda _q, t=human_tag: ("Great team", t),
        )
        assert dec_vault.action == "FILL"
        assert dec_vault.value == "Great team"
        assert dec_vault.highlight_for_review is False

    # End-to-end run_apply_jobs wires answer_matcher to answer_pool and prints [REVIEW]
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    job_id = _seed_job(
        db_path,
        company="DraftCo",
        role="ML Eng",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/draftco/jobs/1",
        pdf_path=pdf_path,
    )
    db.upsert_pool_answer(
        "Why DraftCo?",
        "Drafted enthusiasm for DraftCo.",
        tag="Auto",
        db_path=db_path,
    )

    class _MockSession:
        def __init__(self, _cfg: Any) -> None:
            pass

        def start(self) -> None:
            pass

        def new_page(self) -> Any:
            return type("_P", (), {"close": lambda self: None})()

        def close(self) -> None:
            pass

    class _MockGH:
        def __init__(self, _profile: Any, _cfg: Any, reusable_answer_lookup: Any = None) -> None:
            self.lookup = reusable_answer_lookup

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            dec = map_field(
                FieldSpec(label="Why DraftCo?"),
                profile,
                reusable_answer_lookup=self.lookup,
            )
            return PrefillReport(
                job_db_id=job["id"],
                ats_type="greenhouse",
                url=job["canonical_url"],
                page_status="ready",
                resume_uploaded=True,
                filled_fields=[
                    {
                        "label": "Why DraftCo?",
                        "value": dec.value,
                        "highlight_for_review": dec.highlight_for_review,
                    }
                ],
                paused_fields=[],
                unanswered_questions=[],
                knockout_warnings=[],
                screenshot_path=None,
                error_message=None,
            )

    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _MockSession)
    monkeypatch.setattr(apply_jobs, "_get_adapter_class", lambda _name: _MockGH)

    printed: list[str] = []
    rc = apply_jobs.run_apply_jobs(
        db_path=db_path,
        profile_path=PROJECT_ROOT / "templates" / "config" / "profile.example.yaml",
        apply_config_path=PROJECT_ROOT / "templates" / "config" / "settings.example.yaml",
        csv_path=csv_path,
        input_fn=lambda _p: "q",
        print_fn=printed.append,
    )
    assert rc == 0
    card = "\n".join(printed)
    assert "[REVIEW] Why DraftCo?: Drafted enthusiasm for DraftCo." in card
    assert db.list_answers_for_job(job_id, db_path=db_path) == []


def test_hitl_d_drafts_into_answer_pool_without_per_job_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    job_id = _seed_job(
        db_path,
        company="PoolCo",
        role="Backend Engineer",
        ats_type="greenhouse",
        canonical_url="https://boards.greenhouse.io/poolco/jobs/1",
        pdf_path=pdf_path,
    )

    draft_calls: list[str] = []

    def _fake_draft_pool_answer(question_text: str, **_kwargs: Any) -> str:
        draft_calls.append(question_text)
        return "I enjoy scaling reliable Python APIs."

    monkeypatch.setattr(
        "resume_agent.apply.answer_drafter.draft_pool_answer",
        _fake_draft_pool_answer,
    )

    report = PrefillReport(
        job_db_id=job_id,
        ats_type="greenhouse",
        url="https://boards.greenhouse.io/poolco/jobs/1",
        page_status="ready",
        resume_uploaded=True,
        filled_fields=[],
        paused_fields=[],
        unanswered_questions=[
            {"label": "Why PoolCo?", "required": True},
            {"label": "Security Clearance Level", "required": False},
        ],
        knockout_warnings=[],
        screenshot_path=None,
        error_message=None,
    )

    printed: list[str] = []
    inputs = iter(["d", "q"])
    should_quit = apply_jobs._prompt_hitl_action(
        job_db_id=job_id,
        report=report,
        page=None,
        apply_config=_make_apply_config(tmp_path),
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: next(inputs),
        print_fn=printed.append,
        profile=_make_profile(),
    )

    assert should_quit is True
    assert draft_calls == ["Why PoolCo?"]
    assert any("[DRAFT BLOCKED_NEVER_AUTO_FILL]" in ln for ln in printed)
    assert any("[LLM DRAFT - REVIEW BEFORE SUBMIT] (Auto) Q: Why PoolCo?" in ln for ln in printed)

    pool_row = db.find_exact_pool_answer("Why PoolCo?", db_path=db_path)
    assert pool_row is not None
    assert pool_row["answer_text"] == "I enjoy scaling reliable Python APIs."
    assert pool_row["tag"] == "Auto"
    assert db.list_answers_for_job(job_id, db_path=db_path) == []


def test_job_id_and_dry_run_custom_ai_routing_and_linkedin_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml
    from resume_agent.apply.adapters import manual_assist

    db_path = tmp_path / "jobs.db"
    apply_cfg_path = tmp_path / "apply.yaml"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    cfg = _make_apply_config(tmp_path)
    cfg["custom_site_assist"] = {"enabled": True, "allowed_ats_types": ["custom", "smartrecruiters"]}
    apply_cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    custom_id = _seed_job(
        db_path,
        company="CustomCo",
        role="ML",
        ats_type="custom",
        canonical_url="https://customco.example.com/jobs/1",
        fit_score=9,
        pdf_path=pdf_path,
    )
    li_id = _seed_job(
        db_path,
        company="LinkedInCo",
        role="SWE",
        ats_type="linkedin_easy_apply",
        canonical_url="https://www.linkedin.com/jobs/view/999",
        requires_login=1,
        pdf_path=pdf_path,
    )

    assert (
        apply_jobs.resolve_effective_adapter(
            {"ats_type": "custom", "canonical_url": "https://customco.example.com/jobs/1"},
            ats_arg="greenhouse,lever,ashby",
            apply_config=cfg,
            bypass_ats_arg=True,
        )
        == "custom_ai"
    )

    dry_lines: list[str] = []
    rc = apply_jobs.run_apply_jobs(
        job_id=custom_id,
        dry_run=True,
        db_path=db_path,
        apply_config_path=apply_cfg_path,
        print_fn=dry_lines.append,
    )
    assert rc == 0
    assert any("Adapter: custom_ai" in ln for ln in dry_lines)

    copied_paths: list[str] = []
    monkeypatch.setattr(manual_assist, "_copy_to_clipboard", lambda p: copied_paths.append(p) or True)
    prompts: list[str] = []
    adapter = manual_assist.ManualAssistAdapter(
        _make_profile(),
        cfg,
        open_browser=False,
        prompt_fn=lambda q: prompts.append(q) or "n",
        print_fn=lambda _: None,
    )
    li_job = db.get_job(li_id, db_path=db_path)
    assert li_job is not None
    report = adapter.prefill(li_job, pdf_path)
    assert report.page_status == "manual_assist"
    assert copied_paths == [str(pdf_path.resolve())]
    assert len(prompts) == 1


def test_parallel_tabs_and_default_custom_ai_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    j1 = _seed_job(
        db_path,
        company="CustomOne",
        role="SWE",
        ats_type="custom",
        canonical_url="https://custom1.example.com/1",
        pdf_path=pdf_path,
    )
    j2 = _seed_job(
        db_path,
        company="SmartTwo",
        role="ML",
        ats_type="smartrecruiters",
        canonical_url="https://jobs.smartrecruiters.com/SmartTwo/2",
        pdf_path=pdf_path,
    )

    cfg = _make_apply_config(tmp_path)
    cfg["custom_site_assist"] = {
        "enabled": True,
        "allow_authenticated_portals": False,
        "allowed_ats_types": ["custom", "smartrecruiters"],
        "max_llm_turns": 2,
        "max_actions_per_job": 10,
        "max_wizard_steps": 5,
    }

    events: list[str] = []

    class _FakePage:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        def bring_to_front(self) -> None:
            events.append(f"front:{self.idx}")

        def close(self) -> None:
            events.append(f"close:{self.idx}")

    class _TabSession:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.count = 0

        def start(self) -> None:
            return None

        def new_page(self) -> _FakePage:
            self.count += 1
            return _FakePage(self.count)

        def close(self) -> None:
            events.append("session_close")

    class _MockCustom:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            events.append(f"prefill:{job['id']}")
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="ready",
            )

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: cfg)
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: _make_profile())
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _TabSession)
    monkeypatch.setattr(apply_jobs, "CustomAIAdapter", _MockCustom)

    rc = apply_jobs.run_apply_jobs(
        parallel_tabs=2,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc == 0
    # Both tabs prefilled before bringing first tab to front for HITL review
    assert events.index(f"prefill:{j1}") < events.index("front:1")
    assert events.index(f"prefill:{j2}") < events.index("front:1")
    assert "front:2" in events
    assert "session_close" in events
