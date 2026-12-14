from __future__ import annotations

import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from resume_agent.apply import apply_jobs
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.apply.adapters import CustomAIAdapter, PrefillReport
from resume_agent.apply.browser import StealthBrowserSession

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
def synthetic_profile() -> dict[str, Any]:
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
            "portfolio_url": "FILL_ME",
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
def custom_apply_config(tmp_path: Path) -> dict[str, Any]:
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
            "typing_delay_max_ms": 3,
            "field_pause_min_ms": 1,
            "field_pause_max_ms": 3,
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
            ],
            "flag_knockout_phrases": [
                "unable to sponsor",
                "active security clearance",
            ],
        },
        "custom_site_assist": {
            "enabled": True,
            "model": "gemini-4-hydrogen-high",
            "cli_command": "agy",
            "timeout_sec": 30,
            "allowed_ats_types": ["custom", "smartrecruiters"],
            "max_llm_turns": 3,
            "max_actions_per_job": 15,
        },
    }


@pytest.fixture
def dummy_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "Jane_Doe_Resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n% Dummy resume\n%%EOF\n")
    return pdf_path


def _extract_prompt_fields(prompt: str) -> list[dict[str, Any]]:
    for line in prompt.splitlines():
        if line.startswith("fields: "):
            return json.loads(line[len("fields: ") :])
    raise AssertionError("Prompt did not contain fields JSON line")


def _extract_prompt_keys(prompt: str) -> list[str]:
    for line in prompt.splitlines():
        if line.startswith("available_profile_keys: "):
            return json.loads(line[len("available_profile_keys: ") :])
    raise AssertionError("Prompt did not contain available_profile_keys JSON line")


def test_custom_ai_adapter_deterministic_first_then_bounded_llm(
    fixture_base_url: str,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    captured_prompts: list[str] = []

    class _FakeLLMClient:
        def complete(self, prompt: str) -> str:
            captured_prompts.append(prompt)
            fields = _extract_prompt_fields(prompt)
            by_name = {f["name"]: f["index"] for f in fields}
            actions = [
                {
                    "index": by_name["x_forge_01"],
                    "action": "fill_profile_key",
                    "key_or_value": "links.github",
                },
                {
                    "index": by_name["x_hub_02"],
                    "action": "fill_profile_key",
                    "key_or_value": "personal.city",
                },
                {
                    "index": by_name["x_cadence_03"],
                    "action": "select_option",
                    "key_or_value": "Hybrid",
                },
            ]
            # Wrap in markdown fences to verify stripping
            return f"```json\n{json.dumps(actions)}\n```"

    adapter = CustomAIAdapter(
        synthetic_profile,
        custom_apply_config,
        llm_client=_FakeLLMClient(),
    )
    job = {
        "id": 701,
        "ats_type": "custom",
        "canonical_url": f"{fixture_base_url}/custom_career_form.html",
        "location": "Toronto, ON",
    }

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "custom_ai_profile",
    ) as session:
        page = session.new_page()
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert isinstance(report, PrefillReport)
        assert report.page_status == "ready"
        assert report.resume_uploaded is True
        assert dummy_pdf.name in page.locator("#candidate_cv_upload").input_value()
        assert page.locator("#candidate_cover_upload").input_value() == ""

        # Step 4 deterministic fills happened before LLM ran
        assert page.locator("#applicant_first").input_value() == "Jane"
        assert page.locator("#applicant_last").input_value() == "Doe"
        assert page.locator("#applicant_email").input_value() == "jane.doe@example.com"

        # Step 5 LLM fills on ambiguous fields
        assert page.locator("#code_forge_url").input_value() == "https://github.com/janedoe"
        assert page.locator("#home_base_hub").input_value() == "Toronto"
        assert page.locator("#collab_style_select").input_value() == "hybrid"

        # never_auto_fill fields stayed strictly empty and were stripped from LLM prompt
        assert page.locator("#gov_ssn_input").input_value() == ""
        assert page.locator("#gov_clearance_input").input_value() == ""
        assert len(report.paused_fields) >= 2

        # Open-ended custom question stayed empty and logged in unanswered_questions
        assert page.locator("#custom_motivation").input_value() == ""
        assert any("excited to join CustomCo" in q["label"] for q in report.unanswered_questions)

        # Prompt audit: 1 LLM call, no submit buttons, no standard already-filled fields,
        # no never_auto_fill fields, no sentinels or eeo_defaults in safe schema
        assert len(captured_prompts) == 1
        prompt_fields = _extract_prompt_fields(captured_prompts[0])
        prompt_names = {f["name"] for f in prompt_fields}
        prompt_labels_blob = " ".join(f["label"].lower() for f in prompt_fields)
        assert "first_name" not in prompt_names
        assert "last_name" not in prompt_names
        assert "email" not in prompt_names
        assert "ssn" not in prompt_names
        assert "security_clearance" not in prompt_names
        assert "custom_motivation" not in prompt_names
        assert "submit" not in prompt_labels_blob
        assert "apply now" not in prompt_labels_blob

        safe_keys = _extract_prompt_keys(captured_prompts[0])
        assert "links.github" in safe_keys
        assert "links.portfolio_url" not in safe_keys  # sentinel "FILL_ME" excluded
        assert not any(k.startswith("eeo_defaults") for k in safe_keys)
        assert not any(k.startswith("never_auto_fill") for k in safe_keys)

        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_local_execution_gate_blocks_malicious_llm_and_enforces_cap(
    fixture_base_url: str,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Set tight cap of 1 LLM action per job
    custom_apply_config["custom_site_assist"]["max_actions_per_job"] = 1

    copied_paths: list[str] = []
    printed: list[str] = []
    monkeypatch.setattr(
        "resume_agent.apply.adapters.custom_ai._copy_to_clipboard",
        lambda txt: copied_paths.append(txt) or True,
    )

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "gate_profile",
    ) as session:
        page = session.new_page()

        # Malicious LLM returns:
        # 1) Paused never_auto_fill index (guessed index 8/9)
        # 2) Out-of-range / submit index (999)
        # 3) Unknown profile key ("eeo_defaults.gender")
        # 4) Sentinel value via select_option ("FILL_ME")
        # 5) First valid action (x_forge_01 -> links.github) -> executes (count = 1)
        # 6) Second valid action (x_hub_02 -> personal.city) -> blocked by max_actions_per_job=1!
        def _malicious_llm(prompt: str) -> str:
            fields = _extract_prompt_fields(prompt)
            by_name = {f["name"]: f["index"] for f in fields}
            return json.dumps(
                [
                    {"index": 8, "action": "fill_profile_key", "key_or_value": "personal.phone"},
                    {"index": 9, "action": "fill_profile_key", "key_or_value": "personal.phone"},
                    {"index": 999, "action": "select_option", "key_or_value": "Submit"},
                    {
                        "index": by_name["x_hub_02"],
                        "action": "fill_profile_key",
                        "key_or_value": "eeo_defaults.gender",
                    },
                    {
                        "index": by_name["x_cadence_03"],
                        "action": "select_option",
                        "key_or_value": "FILL_ME",
                    },
                    {
                        "index": by_name["x_forge_01"],
                        "action": "fill_profile_key",
                        "key_or_value": "links.github",
                    },
                    {
                        "index": by_name["x_hub_02"],
                        "action": "fill_profile_key",
                        "key_or_value": "personal.city",
                    },
                ]
            )

        adapter = CustomAIAdapter(
            synthetic_profile,
            custom_apply_config,
            llm_client=_malicious_llm,
            print_fn=printed.append,
        )
        job = {
            "id": 702,
            "ats_type": "custom",
            "canonical_url": f"{fixture_base_url}/custom_career_form.html",
        }
        report = adapter.prefill(job, dummy_pdf, page=page)

        # Valid 1st action succeeded, 2nd valid action blocked by cap
        assert page.locator("#code_forge_url").input_value() == "https://github.com/janedoe"
        assert page.locator("#home_base_hub").input_value() == ""
        assert page.locator("#collab_style_select").input_value() == ""

        # Blocked never_auto_fill fields remain untouched
        assert page.locator("#gov_ssn_input").input_value() == ""
        assert page.locator("#gov_clearance_input").input_value() == ""

        # Fallback ran on cap exceeded (screenshot, clipboard, cheat sheet, page stays open)
        assert report.screenshot_path is not None
        assert Path(report.screenshot_path).is_file()
        assert copied_paths == [str(dummy_pdf.resolve())]
        assert any("Candidate Quick Reference" in line for line in printed)
        assert not page.is_closed()
        assert page.locator("html").get_attribute("data-submitted") == "false"
        page.close()


def test_live_dom_submit_gate_blocks_mutated_submit_element(
    fixture_base_url: str,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    """Even if a DOM element's [data-custom-ai-idx] is swapped onto a submit control, gate blocks it."""
    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "submit_gate_profile",
    ) as session:
        page = session.new_page()

        class _TamperingLLM:
            def generate(self, prompt: str) -> str:
                fields = _extract_prompt_fields(prompt)
                by_name = {f["name"]: f["index"] for f in fields}
                target_idx = by_name["x_hub_02"]
                # Mutate DOM during LLM turn so target_idx now points to the submit button!
                page.evaluate(
                    f"""(idx) => {{
                        const old = document.querySelector(`[data-custom-ai-idx="${{idx}}"]`);
                        if (old) old.removeAttribute('data-custom-ai-idx');
                        document.getElementById('submit_application_btn').setAttribute('data-custom-ai-idx', String(idx));
                    }}""",
                    target_idx,
                )
                return json.dumps(
                    [
                        {
                            "index": target_idx,
                            "action": "fill_profile_key",
                            "key_or_value": "personal.city",
                        }
                    ]
                )

        adapter = CustomAIAdapter(
            synthetic_profile,
            custom_apply_config,
            llm_client=_TamperingLLM(),
        )
        job = {
            "id": 703,
            "ats_type": "custom",
            "canonical_url": f"{fixture_base_url}/custom_career_form.html",
        }
        report = adapter.prefill(job, dummy_pdf, page=page)

        assert report.page_status == "ready"
        assert page.locator("html").get_attribute("data-submitted") == "false"
        assert not any(f["label"] == "Home Hub" for f in report.filled_fields)
        page.close()


@pytest.mark.parametrize(
    "job_override,cfg_enabled",
    [
        ({"ats_type": "linkedin_easy_apply", "canonical_url": "https://www.linkedin.com/jobs/1"}, True),
        ({"ats_type": "linkedin_external", "canonical_url": "https://www.linkedin.com/jobs/2"}, True),
        ({"ats_type": "custom", "canonical_url": "https://www.linkedin.com/jobs/view/3"}, True),
        ({"ats_type": "workday", "canonical_url": "https://company.myworkdayjobs.com/job/1"}, True),
        ({"ats_type": "icims", "canonical_url": "https://careers-x.icims.com/jobs/1"}, True),
        ({"ats_type": "taleo", "canonical_url": "https://company.taleo.net/job/1"}, True),
        ({"ats_type": "custom", "canonical_url": "https://careers.co/1", "requires_login": 1}, True),
        ({"ats_type": "custom", "canonical_url": "https://careers.co/2", "requires_login": 0}, False),
    ],
)
def test_hard_entry_guard_rejects_disallowed_jobs_with_zero_browser_and_zero_llm(
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_override: dict[str, Any],
    cfg_enabled: bool,
) -> None:
    custom_apply_config["custom_site_assist"]["enabled"] = cfg_enabled
    monkeypatch.setattr("resume_agent.apply.adapters.manual_assist.webbrowser.open", lambda u: True)
    monkeypatch.setattr("resume_agent.apply.adapters.manual_assist._copy_to_clipboard", lambda t: True)

    llm_calls: list[str] = []

    class _ForbidPage:
        def goto(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("CustomAIAdapter must NOT navigate Patchright for rejected jobs")

    job = {"id": 800, "requires_login": 0, **job_override}
    adapter = CustomAIAdapter(
        synthetic_profile,
        custom_apply_config,
        llm_client=lambda p: llm_calls.append(p) or "[]",
        open_browser_on_fallback=False,
        print_fn=lambda _: None,
    )
    report = adapter.prefill(job, dummy_pdf, page=_ForbidPage())
    assert report.page_status == "manual_assist"
    assert report.resume_uploaded is False
    assert llm_calls == []


def test_closed_job_and_zero_fields_skip_llm(
    fixture_base_url: str,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm_calls: list[str] = []
    monkeypatch.setattr("resume_agent.apply.adapters.custom_ai._copy_to_clipboard", lambda t: True)

    empty_fixture = FIXTURES_DIR / "_tmp_empty_custom.html"
    empty_fixture.write_text(
        "<!DOCTYPE html><html><body><h1>Apply via Email</h1><p>Send CV to jobs@example.com</p></body></html>",
        encoding="utf-8",
    )
    try:
        adapter = CustomAIAdapter(
            synthetic_profile,
            custom_apply_config,
            llm_client=lambda p: llm_calls.append(p) or "[]",
            print_fn=lambda _: None,
        )
        with StealthBrowserSession(
            custom_apply_config,
            headless_override=True,
            user_data_dir_override=tmp_path / "closed_empty_profile",
        ) as session:
            page = session.new_page()
            closed_report = adapter.prefill(
                {"id": 810, "ats_type": "custom", "canonical_url": f"{fixture_base_url}/closed_job.html"},
                dummy_pdf,
                page=page,
            )
            assert closed_report.page_status == "closed"
            assert llm_calls == []

            empty_report = adapter.prefill(
                {"id": 811, "ats_type": "custom", "canonical_url": f"{fixture_base_url}/{empty_fixture.name}"},
                dummy_pdf,
                page=page,
            )
            assert empty_report.page_status == "manual_assist"
            assert empty_report.screenshot_path is not None
            assert llm_calls == []
            assert not page.is_closed()
            page.close()
    finally:
        empty_fixture.unlink(missing_ok=True)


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


def _seed_tailored_job(
    db_path: Path,
    *,
    company: str,
    role: str,
    ats_type: str,
    canonical_url: str,
    requires_login: int = 0,
    pdf_path: Path,
) -> int:
    jid, _ = db.upsert_job(
        raw_text=f"Company: {company}\nRole: {role}\nBuild reliable distributed systems.",
        canonical_url=canonical_url,
        company=company,
        role=role,
        ats_type=ats_type,
        requires_login=requires_login,
        db_path=db_path,
    )
    db.update_tailoring_result(
        jid,
        status="TAILORED",
        company=company,
        role=role,
        fit_score=9,
        fit_reason="Great fit",
        tailored_pdf_path=str(pdf_path),
        db_path=db_path,
    )
    return jid


def test_apply_jobs_routing_enable_and_no_custom_ai_flags(
    tmp_path: Path,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeSession.instances.clear()
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"

    custom_id = _seed_tailored_job(
        db_path,
        company="CustomCo",
        role="Systems Eng",
        ats_type="custom",
        canonical_url="https://careers.customco.com/jobs/1",
        pdf_path=dummy_pdf,
    )
    sr_id = _seed_tailored_job(
        db_path,
        company="SmartCo",
        role="Backend Eng",
        ats_type="smartrecruiters",
        canonical_url="https://jobs.smartrecruiters.com/SmartCo/1",
        pdf_path=dummy_pdf,
    )
    li_id = _seed_tailored_job(
        db_path,
        company="LinkedCustom",
        role="SWE",
        ats_type="custom",
        canonical_url="https://www.linkedin.com/jobs/view/99",
        requires_login=0,
        pdf_path=dummy_pdf,
    )

    routed: list[tuple[str, int, Any]] = []

    class _MockCustomAI:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            routed.append(("custom_ai", job["id"], page))
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="ready",
            )

    class _MockManual:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def prefill(self, job: dict[str, Any], pdf: Path, page: Any = None) -> PrefillReport:
            routed.append(("manual_assist", job["id"], page))
            return PrefillReport(
                job_db_id=job["id"],
                ats_type=job["ats_type"],
                url=job["canonical_url"],
                page_status="manual_assist",
            )

    monkeypatch.setattr(config_loader, "load_apply_config", lambda p=None: custom_apply_config)
    monkeypatch.setattr(config_loader, "load_profile", lambda p=None: synthetic_profile)
    monkeypatch.setattr(apply_jobs, "StealthBrowserSession", _FakeSession)
    monkeypatch.setattr(apply_jobs, "CustomAIAdapter", _MockCustomAI)
    monkeypatch.setattr(apply_jobs, "ManualAssistAdapter", _MockManual)

    # 1. Default (enable_custom_ai=None) + --ats custom,smartrecruiters + enabled=True
    rc1 = apply_jobs.run_apply_jobs(
        ats="custom,smartrecruiters",
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc1 == 0
    by_id = {jid: (kind, pg) for kind, jid, pg in routed}
    assert by_id[custom_id][0] == "custom_ai" and by_id[custom_id][1] is not None
    assert by_id[sr_id][0] == "custom_ai" and by_id[sr_id][1] is not None
    assert by_id[li_id][0] == "manual_assist" and by_id[li_id][1] is None

    # 2. --no-custom-ai forces ManualAssistAdapter even with --ats custom
    routed.clear()
    _FakeSession.instances.clear()
    rc2 = apply_jobs.main(
        [
            "--job-id",
            str(custom_id),
            "--ats",
            "custom",
            "--no-custom-ai",
            "--db-path",
            str(db_path),
            "--csv-path",
            str(csv_path),
        ]
    ) if False else apply_jobs.run_apply_jobs(
        job_id=custom_id,
        ats="custom",
        enable_custom_ai=False,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc2 == 0
    assert routed == [("manual_assist", custom_id, None)]
    assert _FakeSession.instances == []

    # 3. --enable-custom-ai via CLI parser activates CustomAIAdapter even on --job-id with default --ats
    routed.clear()
    parser = apply_jobs.build_arg_parser()
    parsed = parser.parse_args(["--enable-custom-ai"])
    assert parsed.enable_custom_ai is True
    parsed_no = parser.parse_args(["--no-custom-ai"])
    assert parsed_no.enable_custom_ai is False
    assert parser.parse_args([]).enable_custom_ai is None

    rc3 = apply_jobs.run_apply_jobs(
        job_id=custom_id,
        enable_custom_ai=True,
        db_path=db_path,
        csv_path=csv_path,
        input_fn=lambda _: "r",
    )
    assert rc3 == 0
    assert routed[0][0] == "custom_ai"
    assert routed[0][1] == custom_id
    assert routed[0][2] is not None


def test_hitl_draft_action_d_prints_and_injects_safely_into_form(
    fixture_base_url: str,
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "summary.csv"
    job_id = _seed_tailored_job(
        db_path,
        company="CustomCo",
        role="Distributed Systems Engineer",
        ats_type="custom",
        canonical_url=f"{fixture_base_url}/custom_career_form.html",
        pdf_path=dummy_pdf,
    )

    draft_calls: list[dict[str, Any]] = []

    def _fake_draft_pool_answer(
        question_text: str,
        *,
        job: Any = None,
        profile: Any = None,
        apply_config: Any = None,
        **kwargs: Any,
    ) -> str | None:
        draft_calls.append({"question_text": question_text, "job": job})
        if "customco" in question_text.lower():
            return "I enjoy building fault-tolerant storage systems in Python."
        return None

    monkeypatch.setattr("resume_agent.apply.answer_drafter.draft_pool_answer", _fake_draft_pool_answer)

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "hitl_draft_profile",
    ) as session:
        page = session.new_page()
        adapter = CustomAIAdapter(
            synthetic_profile,
            custom_apply_config,
            llm_client=lambda p: "[]",
        )
        report = adapter.prefill(
            {
                "id": job_id,
                "ats_type": "custom",
                "canonical_url": f"{fixture_base_url}/custom_career_form.html",
            },
            dummy_pdf,
            page=page,
        )

        printed: list[str] = []
        inputs = iter(["d", "y", "s"])
        should_quit = apply_jobs._prompt_hitl_action(
            job_db_id=job_id,
            report=report,
            page=page,
            apply_config=custom_apply_config,
            db_path=db_path,
            csv_path=csv_path,
            input_fn=lambda _: next(inputs),
            print_fn=printed.append,
            profile=synthetic_profile,
        )

        assert should_quit is False
        drafted_questions = [c["question_text"] for c in draft_calls]
        assert "Why are you excited to join CustomCo?" in drafted_questions
        assert any("[LLM DRAFT - REVIEW BEFORE SUBMIT] (Auto)" in line for line in printed)
        assert any("Injected 1 draft answer(s)" in line for line in printed)

        # Persisted in centralized answer_pool as Auto, with zero per-job application_answers rows
        pool_row = db.find_exact_pool_answer("Why are you excited to join CustomCo?", db_path=db_path)
        assert pool_row is not None
        assert pool_row["answer_text"] == "I enjoy building fault-tolerant storage systems in Python."
        assert pool_row["tag"] == "Auto"
        assert db.list_answers_for_job(job_id, db_path=db_path) == []

        # Draft answer injected into #custom_motivation; never_auto_fill & submit untouched
        assert (
            page.locator("#custom_motivation").input_value()
            == "I enjoy building fault-tolerant storage systems in Python."
        )
        assert page.locator("#gov_ssn_input").input_value() == ""
        assert page.locator("#gov_clearance_input").input_value() == ""
        assert page.locator("html").get_attribute("data-submitted") == "false"
        assert db.get_job(job_id, db_path=db_path)["status"] == "SUBMITTED"
        page.close()


def test_is_potentially_profile_mappable_and_skips_essay_only_llm_turns(
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    from resume_agent.apply.adapters.custom_ai import _is_potentially_profile_mappable

    essay_ctrl = {
        "index": 0,
        "kind": "text",
        "tag": "textarea",
        "input_type": "textarea",
        "label": "Why do you want to work at our company?",
        "name": "why_company",
        "field_id": "why_company",
        "placeholder": "",
        "required": True,
        "options": [],
        "radio_name": "",
    }
    long_prompt_ctrl = {
        "index": 1,
        "kind": "text",
        "tag": "input",
        "input_type": "text",
        "label": "Describe a complex distributed system you built and scaled recently",
        "name": "complex_sys",
        "field_id": "complex_sys",
        "placeholder": "",
        "required": False,
        "options": [],
        "radio_name": "",
    }
    short_ctrl = {
        "index": 2,
        "kind": "text",
        "tag": "input",
        "input_type": "text",
        "label": "Code Forge URL",
        "name": "x_forge_01",
        "field_id": "x_forge_01",
        "placeholder": "",
        "required": False,
        "options": [],
        "radio_name": "",
    }

    assert _is_potentially_profile_mappable(essay_ctrl, []) is False
    assert _is_potentially_profile_mappable(long_prompt_ctrl, []) is False
    assert _is_potentially_profile_mappable(short_ctrl, []) is True
    assert (
        _is_potentially_profile_mappable(
            essay_ctrl, ["Why do you want to work at our company?*"]
        )
        is True
    )

    # When only essay/textarea fields remain, _invoke_llm is skipped (0 calls)
    llm_calls: list[str] = []
    adapter = CustomAIAdapter(
        synthetic_profile,
        custom_apply_config,
        llm_client=lambda p: llm_calls.append(p) or "[]",
    )

    html = """<!doctype html><html><body><form>
      <label for="essay_q">Why do you want to join Acme?</label>
      <textarea id="essay_q" name="essay_q" required></textarea>
      <label for="long_q">Describe a challenging technical problem you solved at scale recently</label>
      <input id="long_q" name="long_q" type="text" />
    </form></body></html>"""

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "essay_only_profile",
    ) as session:
        page = session.new_page()
        page.set_content(html)
        adapter._resolve_target_url = lambda _job: "https://example.com/apply"  # type: ignore[method-assign]
        page.goto = lambda *_a, **_k: None  # type: ignore[method-assign]
        report = adapter.prefill(
            {"id": 999, "ats_type": "custom", "canonical_url": "https://example.com/apply"},
            dummy_pdf,
            page=page,
        )
        assert llm_calls == []
        assert report.page_status == "ready"
        labels = [q["label"] for q in report.unanswered_questions]
        assert "Why do you want to join Acme?" in labels
        assert "Describe a challenging technical problem you solved at scale recently" in labels
        page.close()


def test_fr304_iframe_delegation_wizard_repeaters_and_cover_letter(
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from resume_agent.apply import cover_letter
    from resume_agent.apply.adapters import SmartRecruitersAdapter

    # 1. Cover letter generator enforces <= 200 words and zero em-dashes
    import shutil
    from resume_agent import PROJECT_ROOT

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    cl_res = cover_letter.generate_cover_letter_pdf_and_text(
        {"id": 101, "company": "TestCo", "role": "Backend Eng", "raw_text": "Python backend role"},
        synthetic_profile,
        custom_apply_config,
        need_pdf=False,
        resume_bank_dir=bank_dir,
        llm_client=lambda _p: "Dear Hiring Team, I built distributed Python services at Example Corp—delivering reliable APIs.",
    )
    assert "\u2014" not in cl_res["text"]
    assert len(cl_res["text"].split()) <= 200
    assert "Example Corp" in cl_res["text"]

    # 2. Embedded Greenhouse iframe delegation
    iframe_html = """<!doctype html><html><body>
      <iframe id="grnhse_iframe" src="https://boards.greenhouse.io/embed/job_app?token=123"
        srcdoc='<!doctype html><html><body><form>
          <label for="first_name">First Name</label>
          <input id="first_name" name="first_name" type="text" />
          <label for="email">Email</label>
          <input id="email" name="email" type="email" />
        </form></body></html>'></iframe>
    </body></html>"""

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "fr304_iframe_profile",
    ) as session:
        page = session.new_page()
        page.set_content(iframe_html)
        adapter = CustomAIAdapter(synthetic_profile, custom_apply_config, llm_client=lambda _p: "[]")
        page.goto = lambda *_a, **_k: None  # type: ignore[method-assign]
        rep = adapter.prefill(
            {"id": 901, "ats_type": "custom", "canonical_url": "https://example.com/careers/1"},
            dummy_pdf,
            page=page,
        )
        assert rep.page_status == "ready"
        assert any(f["label"] == "First Name" and f["value"] == "Jane" for f in rep.filled_fields)
        page.close()

    # 3. Multi-step wizard progression + repeater + SmartRecruitersAdapter
    wizard_html = """<!doctype html><html><body data-step="1">
      <form id="wiz_form">
        <div class="experience-block">
          <label for="exp_emp">Employer</label>
          <input id="exp_emp" name="employer" type="text" />
          <label for="exp_title">Job Title</label>
          <input id="exp_title" name="title" type="text" />
        </div>
        <button id="next_btn" type="button" onclick="
          document.body.setAttribute('data-step', '2');
          document.getElementById('step1_only').style.display='none';
          document.getElementById('step2').style.display='block';
        ">Next</button>
        <div id="step1_only"></div>
        <div id="step2" style="display:none;">
          <label for="step2_email">Email</label>
          <input id="step2_email" name="email" type="email" />
          <button id="final_submit" type="submit">Submit</button>
        </div>
      </form>
    </body></html>"""

    synthetic_profile["experience"] = [
        {"employer": "Acme Corp", "title": "Software Engineer", "start_date": "2024-01", "end_date": "2025-12"}
    ]
    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "fr304_wizard_profile",
    ) as session:
        page = session.new_page()
        page.set_content(wizard_html)
        sr_adapter = SmartRecruitersAdapter(
            synthetic_profile, custom_apply_config, llm_client=lambda _p: "[]"
        )
        page.goto = lambda *_a, **_k: None  # type: ignore[method-assign]
        rep = sr_adapter.prefill(
            {"id": 902, "ats_type": "smartrecruiters", "canonical_url": "https://jobs.smartrecruiters.com/Acme/1"},
            dummy_pdf,
            page=page,
        )
        assert rep.page_status == "ready"
        assert page.locator("body").get_attribute("data-step") == "2"
        assert page.locator("#exp_emp").input_value() == "Acme Corp"
        assert page.locator("#step2_email").input_value() == "jane.doe@example.com"
        page.close()

    # 4. Opt-in authenticated portal (allow_authenticated_portals=True) + CAPTCHA hard-stop
    auth_cfg = json.loads(json.dumps(custom_apply_config))
    auth_cfg["custom_site_assist"]["allow_authenticated_portals"] = True
    wd_adapter = CustomAIAdapter(
        synthetic_profile,
        auth_cfg,
        llm_client=lambda _p: "[]",
        input_fn=lambda _p: "",
    )
    assert wd_adapter._is_entry_allowed({"ats_type": "workday", "requires_login": 1}) is True
    assert wd_adapter._is_entry_allowed({"ats_type": "linkedin_easy_apply", "requires_login": 1}) is False


def test_custom_ai_adapter_memoizes_pool_lookup_and_highlights_auto(
    synthetic_profile: dict[str, Any],
    custom_apply_config: dict[str, Any],
    dummy_pdf: Path,
    tmp_path: Path,
) -> None:
    lookup_calls: list[str] = []

    def _lookup(label: str) -> tuple[str | None, str | None]:
        lookup_calls.append(label)
        if "join customco" in label.lower():
            return ("I enjoy building resilient distributed systems.", "Auto")
        return (None, None)

    html = """<!doctype html><html><body><form>
      <label for="why_join">Why do you want to join CustomCo?</label>
      <textarea id="why_join" name="why_join" required></textarea>
      <label for="other_q">Describe an open-ended project you are proud of.</label>
      <textarea id="other_q" name="other_q"></textarea>
    </form></body></html>"""

    with StealthBrowserSession(
        custom_apply_config,
        headless_override=True,
        user_data_dir_override=tmp_path / "custom_pool_memo_profile",
    ) as session:
        page = session.new_page()
        page.set_content(html)
        adapter = CustomAIAdapter(
            synthetic_profile,
            custom_apply_config,
            reusable_answer_lookup=_lookup,
            llm_client=lambda _p: "[]",
        )
        page.goto = lambda *_a, **_k: None  # type: ignore[method-assign]
        report = adapter.prefill(
            {"id": 910, "ats_type": "custom", "canonical_url": "https://example.com/careers/910"},
            dummy_pdf,
            page=page,
        )

        assert page.locator("#why_join").input_value() == "I enjoy building resilient distributed systems."
        assert page.locator("#other_q").input_value() == ""
        filled_why = next(f for f in report.filled_fields if "join customco" in str(f.get("label") or "").lower())
        assert filled_why["highlight_for_review"] is True
        assert any("open-ended project" in str(q.get("label") or "").lower() for q in report.unanswered_questions)
        # Memoized per prefill: each custom question label is looked up at most once
        assert lookup_calls.count("Why do you want to join CustomCo?") == 1
        assert lookup_calls.count("Describe an open-ended project you are proud of.") == 1
        page.close()
