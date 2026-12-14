from __future__ import annotations

import functools
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import pytest

from resume_agent.apply.adapters import (
    AshbyAdapter,
    BaseATSAdapter,
    GreenhouseAdapter,
    LeverAdapter,
    ManualAssistAdapter,
    PrefillReport,
    capture_filled_custom_answers,
    is_linkedin_job,
    resolve_adapter_name,
)
from resume_agent.apply.browser import StealthBrowserSession, detect_page_signals

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture(scope="module")
def fixture_base_url() -> Iterator[str]:
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def synthetic_profile() -> dict:
    return {
        "personal": {
            "full_name": "Jane Doe",
            "email": "jane.doe@example.com",
            "phone": "555-123-4567",
            "city": "Toronto",
            "province_state": "ON",
            "country": "Canada",
            "postal_code": "90210",
        },
        "links": {
            "github": "https://github.com/janedoe",
            "linkedin": "https://linkedin.com/in/janedoe",
            "portfolio_url": "https://janedoe.dev",
        },
        "education": [
            {
                "institution": "Example University",
                "degree": "Master of Science",
                "field": "Computer Science",
                "graduation_date": "2026-05",
                "location": "Toronto, ON",
            }
        ],
        "work_authorization": {
            "authorized_countries": ["Canada"],
            "requires_sponsorship_by_country": {"Canada": False},
            "willing_to_relocate": True,
            "preferred_work_modes": ["Hybrid", "Remote"],
        },
        "eeo_defaults": {
            "gender": "Decline to answer",
            "race_ethnicity": "Decline to answer",
            "veteran_status": "PAUSE_FOR_HUMAN",
            "disability_status": "Decline to answer",
        },
        "standard_answers": {
            "how_did_you_hear": "Online Job Board",
            "additional_information": "PAUSE_FOR_HUMAN",
        },
        "never_auto_fill": [
            "ssn",
            "clearance",
            "security clearance",
            "sponsorship",
            "visa",
        ],
    }


@pytest.fixture
def test_apply_config(tmp_path: Path) -> dict:
    return {
        "browser": {
            "channel": "chrome",
            "headless": False,
            "user_data_dir": str(tmp_path / "browser_profile"),
            "no_viewport": True,
            "navigation_timeout_ms": 15000,
            "action_timeout_ms": 5000,
        },
        "pacing": {
            "typing_delay_min_ms": 1,
            "typing_delay_max_ms": 4,
            "field_pause_min_ms": 1,
            "field_pause_max_ms": 4,
            "lever_parse_wait_ms": 80,
        },
        "safety": {
            "never_auto_submit": True,
            "block_linkedin_automation": True,
            "screenshot_on_error": True,
            "screenshot_dir": str(tmp_path / "screenshots"),
        },
        "eligibility_guard": {
            "detect_closed_phrases": [
                "no longer open",
                "position has been filled",
                "no longer accepting applications",
                "this job is closed",
                "job not found",
            ],
            "flag_knockout_phrases": [
                "unable to sponsor",
                "cannot sponsor",
                "will not sponsor",
                "no visa sponsorship",
                "without sponsorship",
                "citizens only",
                "active security clearance",
            ],
        },
    }


@pytest.fixture
def dummy_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "Jane_Doe_Resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n% Dummy test resume PDF\n%%EOF\n")
    return pdf_path


def test_greenhouse_adapter_local_html(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    adapter = GreenhouseAdapter(synthetic_profile, test_apply_config)
    job = {
        "id": 101,
        "ats_type": "greenhouse",
        "canonical_url": f"{fixture_base_url}/greenhouse_form.html",
        "location": "Toronto, ON",
    }

    with StealthBrowserSession(
        test_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "gh_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert isinstance(report, PrefillReport)
        assert report.page_status == "ready"
        assert report.resume_uploaded is True

        # Resume input has filename, cover letter remains strictly empty
        assert dummy_pdf.name in page.locator("#resume").input_value()
        assert page.locator("#cover_letter").input_value() == ""

        # Mapped fields populated in DOM
        assert page.locator("#first_name").input_value() == "Jane"
        assert page.locator("#last_name").input_value() == "Doe"
        assert page.locator("#email").input_value() == "jane.doe@example.com"
        assert page.locator("#phone").input_value() == "555-123-4567"
        assert page.locator("#linkedin_url").input_value() == "https://linkedin.com/in/janedoe"
        assert page.locator("#github_url").input_value() == "https://github.com/janedoe"
        assert page.locator("#portfolio_url").input_value() == "https://janedoe.dev"
        assert page.locator("#school_name").input_value() == "Example University"
        assert page.locator("#degree_name").input_value() == "Master of Science"
        assert page.locator("#discipline_name").input_value() == "Computer Science"
        assert page.locator("#grad_year").input_value() == "2026"

        # Native select, ARIA combobox, and radio group populated
        assert page.locator("#gender_select").input_value() == "decline"
        assert page.locator("#race_combobox").get_attribute("data-selected-value") == "decline"
        assert page.locator("input[name='willing_to_relocate'][value='yes']").is_checked()

        # never_auto_fill fields stay strictly empty
        assert page.locator("#ssn_field").input_value() == ""
        assert page.locator("#clearance_field").input_value() == ""
        assert page.locator("#sponsorship_field").input_value() == ""
        assert len(report.paused_fields) >= 3

        # Unanswered custom question detected & captured if user fills it manually
        assert any("distributed systems" in q["label"].lower() for q in report.unanswered_questions)
        assert page.locator("#custom_project").input_value() == ""

        page.locator("#custom_project").fill("Built a Raft-based KV store.")
        captured = capture_filled_custom_answers(page, report.unanswered_questions)
        assert any("distributed systems" in k.lower() and v == "Built a Raft-based KV store." for k, v in captured.items())
        assert BaseATSAdapter.capture_filled_custom_answers(page, report.unanswered_questions) == captured

        # Submit never clicked
        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_greenhouse_embedded_iframe(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    wrapper_path = FIXTURES_DIR / "_tmp_iframe_wrapper.html"
    wrapper_path.write_text(
        f'<!DOCTYPE html><html><body><iframe id="grnhse_iframe" src="{fixture_base_url}/greenhouse_form.html"></iframe></body></html>',
        encoding="utf-8",
    )
    try:
        adapter = GreenhouseAdapter(synthetic_profile, test_apply_config)
        job = {
            "id": 102,
            "ats_type": "greenhouse",
            "canonical_url": f"{fixture_base_url}/{wrapper_path.name}",
        }
        with StealthBrowserSession(
            test_apply_config,
            headless_override=True,
            user_data_dir_override=tmp_path / "gh_iframe_profile",
        ) as session:
            page = session.new_page()
            report = adapter.prefill(job, dummy_pdf, page=page)
            assert report.page_status == "ready"
            assert report.resume_uploaded is True
            frame = page.frame_locator("#grnhse_iframe")
            assert frame.locator("#first_name").input_value() == "Jane"
            assert frame.locator("#ssn_field").input_value() == ""
            assert frame.locator("html").get_attribute("data-submitted") == "false"
            page.close()
    finally:
        wrapper_path.unlink(missing_ok=True)


def test_lever_adapter_upload_first_and_overwrite(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    adapter = LeverAdapter(synthetic_profile, test_apply_config)
    job = {
        "id": 201,
        "ats_type": "lever",
        "canonical_url": f"{fixture_base_url}/lever_form.html",
        "location": "Toronto, ON",
    }

    with StealthBrowserSession(
        test_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "lever_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert report.page_status == "ready"
        assert report.resume_uploaded is True
        assert dummy_pdf.name in page.locator("#resume_input").input_value()
        assert page.locator("#resume_status").inner_text() == "Parsed"

        # Garbled parser values were cleanly overwritten by canonical profile fields
        assert page.locator("#lever_name").input_value() == "Jane Doe"
        assert page.locator("#lever_email").input_value() == "jane.doe@example.com"
        assert page.locator("#lever_phone").input_value() == "555-123-4567"
        assert page.locator("#lever_linkedin").input_value() == "https://linkedin.com/in/janedoe"
        assert page.locator("#lever_github").input_value() == "https://github.com/janedoe"
        assert page.locator("#lever_portfolio").input_value() == "https://janedoe.dev"
        assert page.locator("#lever_gender").input_value() == "decline"

        # never_auto_fill fields remain strictly empty
        assert page.locator("#lever_clearance").input_value() == ""
        assert page.locator("#lever_ssn").input_value() == ""

        # Custom unanswered question reported
        assert any("join our team" in q["label"].lower() for q in report.unanswered_questions)
        assert page.locator("#lever_why").input_value() == ""
        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_ashby_adapter_overview_tab_and_button_group(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    adapter = AshbyAdapter(synthetic_profile, test_apply_config)
    job = {
        "id": 301,
        "ats_type": "ashby",
        "canonical_url": f"{fixture_base_url}/ashby_form.html",
        "location": "Toronto, ON",
    }

    with StealthBrowserSession(
        test_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "ashby_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert report.page_status == "ready"
        assert report.resume_uploaded is True
        assert dummy_pdf.name in page.locator("#_systemfield_resume").input_value()
        assert page.locator("#_systemfield_name").input_value() == "Jane Doe"
        assert page.locator("#_systemfield_email").input_value() == "jane.doe@example.com"
        assert page.locator("#ashby_linkedin").input_value() == "https://linkedin.com/in/janedoe"
        assert page.locator("#ashby_github").input_value() == "https://github.com/janedoe"

        # Ashby Yes/No button group clicked "Yes"
        assert (
            page.locator("#relocate_group button[data-val='Yes']").get_attribute("aria-pressed")
            == "true"
        )

        # never_auto_fill fields remain strictly empty
        assert page.locator("#ashby_clearance").input_value() == ""
        assert page.locator("#ashby_sponsorship").input_value() == ""

        assert any("excites you" in q["label"].lower() for q in report.unanswered_questions)
        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_closed_job_and_knockout_signals(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    adapter = GreenhouseAdapter(synthetic_profile, test_apply_config)
    job = {
        "id": 401,
        "ats_type": "greenhouse",
        "canonical_url": f"{fixture_base_url}/closed_job.html",
    }

    with StealthBrowserSession(
        test_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "closed_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert report.page_status == "closed"
        assert report.resume_uploaded is False
        assert "unable to sponsor" in report.knockout_warnings
        assert "active security clearance" in report.knockout_warnings

        signals = detect_page_signals(page, test_apply_config["eligibility_guard"])
        assert signals["is_closed"] is True
        assert "no longer accepting applications" in signals["closed_matches"]
        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_linkedin_and_manual_assist_routing(
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_linkedin_job({"ats_type": "linkedin_easy_apply", "canonical_url": "https://example.com"})
    assert is_linkedin_job({"ats_type": "custom", "canonical_url": "https://www.linkedin.com/jobs/view/123"})
    assert not is_linkedin_job({"ats_type": "greenhouse", "canonical_url": "https://boards.greenhouse.io/x/jobs/1"})

    assert resolve_adapter_name({"ats_type": "linkedin_easy_apply"}) == "manual_assist"
    assert resolve_adapter_name({"ats_type": "greenhouse", "canonical_url": "https://www.linkedin.com/jobs/1"}) == "manual_assist"
    assert resolve_adapter_name({"ats_type": "greenhouse"}) == "greenhouse"
    assert resolve_adapter_name({"ats_type": "lever"}) == "lever"
    assert resolve_adapter_name({"ats_type": "ashby"}) == "ashby"
    assert resolve_adapter_name({"ats_type": "workday"}) == "manual_assist"

    opened_urls: list[str] = []
    monkeypatch.setattr("resume_agent.apply.adapters.manual_assist.webbrowser.open", lambda u: opened_urls.append(u) or True)
    printed: list[str] = []

    # LinkedIn job without prompt_fn stays non-blocking and never opens Patchright
    adapter = ManualAssistAdapter(
        synthetic_profile,
        test_apply_config,
        open_browser=True,
        prompt_fn=None,
        print_fn=printed.append,
    )
    li_report = adapter.prefill(
        {"id": 501, "ats_type": "linkedin_easy_apply", "canonical_url": "https://www.linkedin.com/jobs/view/999"},
        dummy_pdf,
        page=None,
    )
    assert li_report.page_status == "manual_assist"
    assert li_report.resume_uploaded is False
    assert opened_urls == []
    assert any("Jane Doe" in line for line in printed)

    # Non-LinkedIn manual assist opens OS browser and prints cheat sheet
    wd_report = adapter.prefill(
        {"id": 502, "ats_type": "workday", "canonical_url": "https://company.myworkdayjobs.com/job/1"},
        dummy_pdf,
        page=None,
    )
    assert wd_report.page_status == "manual_assist"
    assert opened_urls == ["https://company.myworkdayjobs.com/job/1"]


def test_greenhouse_adapter_pool_auto_highlight_and_auto_draft_noop(
    fixture_base_url: str,
    synthetic_profile: dict,
    test_apply_config: dict,
    dummy_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import copy
    from resume_agent.apply import answer_drafter

    cfg = copy.deepcopy(test_apply_config)
    cfg["answer_drafting"] = {"enabled": True, "auto_draft_on_apply": True}

    monkeypatch.setattr(
        answer_drafter,
        "draft_for_job",
        lambda *_a, **_kw: pytest.fail("_auto_draft_and_inject must remain a no-op"),
    )

    def _lookup(label: str) -> tuple[str | None, str | None]:
        if "distributed systems" in label.lower():
            return ("Built a Raft-backed KV store.", "Auto")
        return (None, None)

    adapter = GreenhouseAdapter(
        synthetic_profile,
        cfg,
        reusable_answer_lookup=_lookup,
    )
    job = {
        "id": 109,
        "ats_type": "greenhouse",
        "canonical_url": f"{fixture_base_url}/greenhouse_form.html",
        "location": "Toronto, ON",
    }

    with StealthBrowserSession(
        cfg,
        headless_override=True,
        user_data_dir_override=tmp_path / "gh_pool_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert report.page_status == "ready"
        assert page.locator("#custom_project").input_value() == "Built a Raft-backed KV store."
        custom_entry = next(
            f for f in report.filled_fields if "distributed systems" in str(f.get("label") or "").lower()
        )
        assert custom_entry["highlight_for_review"] is True
        page.close()
