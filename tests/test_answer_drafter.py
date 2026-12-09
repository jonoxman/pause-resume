"""Unit tests for apply_engine.llm_client, apply_engine.answer_drafter, and draft_answers CLI."""

from __future__ import annotations

import copy
from pathlib import Path
import subprocess
from typing import Any

import pytest

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.apply import draft_answers
from resume_agent.apply.answer_drafter import (
    clean_latex_resume,
    draft_answer_for_question,
    draft_for_job,
    draft_pool_answer,
    sanitize_draft_text,
)
from resume_agent.apply.llm_client import (
    LLMClient,
    LLMClientError,
    LLMTimeoutError,
    invoke_llm,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _sample_profile() -> dict[str, Any]:
    return {
        "personal": {
            "full_name": "Jane Candidate",
            "email": "jane@example.com",
            "phone": "555-0199-SECRET-PHONE",
            "city": "Toronto",
            "province_state": "ON",
            "country": "Canada",
            "postal_code": "90210-SECRET-POSTAL",
        },
        "links": {
            "github": "https://github.com/janecandidate",
            "linkedin": "https://linkedin.com/in/janecandidate",
            "portfolio_url": "",
        },
        "education": [
            {
                "institution": "Example University",
                "degree": "Master of Science",
                "field": "Computer Science",
                "graduation_date": "2026-05",
                "location": "Anytown, US",
            }
        ],
        "work_authorization": {
            "authorized_countries": ["Canada"],
            "requires_sponsorship_by_country": {"Canada": "No"},
            "willing_to_relocate": "Yes",
            "preferred_work_modes": ["Remote"],
        },
        "preferences": {
            "target_salary_min": None,
            "earliest_start_date": "",
            "notice_period": "",
        },
        "eeo_defaults": {
            "gender": "SECRET_EEO_GENDER",
            "race_ethnicity": "SECRET_EEO_RACE",
            "veteran_status": "Decline to answer",
            "disability_status": "Decline to answer",
        },
        "standard_answers": {
            "how_did_you_hear": "Job Board",
            "additional_information": "FILL_ME",
            "optional_note": "PAUSE_FOR_HUMAN",
            "blank_note": "",
        },
        "never_auto_fill": [
            "clearance",
            "security clearance",
            "ssn",
            "citizenship",
        ],
    }


def _sample_apply_config() -> dict[str, Any]:
    return {
        "browser": {
            "channel": "chrome",
            "headless": False,
            "user_data_dir": "data/browser_profile",
            "no_viewport": True,
            "navigation_timeout_ms": 30000,
            "action_timeout_ms": 10000,
        },
        "pacing": {
            "typing_delay_min_ms": 10,
            "typing_delay_max_ms": 20,
            "field_pause_min_ms": 50,
            "field_pause_max_ms": 100,
        },
        "safety": {
            "never_auto_submit": True,
            "block_linkedin_automation": True,
            "screenshot_on_error": True,
            "screenshot_dir": "data/apply_screenshots",
        },
        "eligibility_guard": {
            "detect_closed_phrases": ["no longer open"],
            "flag_knockout_phrases": ["unable to sponsor"],
        },
        "answer_drafting": {
            "enabled": True,
            "model": "gemini-4-hydrogen-high",
            "cli_command": "agy",
            "timeout_sec": 90,
            "max_words_default": 120,
            "similarity_reuse_threshold": 0.88,
            "forbid_em_dashes": True,
        },
    }


def _create_job(
    db_path: Path,
    *,
    company: str = "Acme AI",
    role: str = "ML Engineer",
    raw_text: str = "Build ML evaluation pipelines in PyTorch and Python.",
    tailored_tex_path: str | None = None,
    url_suffix: str = "1",
) -> int:
    job_id, _ = db.upsert_job(
        raw_text=raw_text,
        canonical_url=f"https://boards.greenhouse.io/acme/jobs/{url_suffix}",
        company=company,
        role=role,
        ats_type="greenhouse",
        status="TAILORED",
        db_path=db_path,
    )
    if tailored_tex_path is not None:
        db.update_tailoring_result(
            job_id,
            status="TAILORED",
            tailored_tex_path=tailored_tex_path,
            db_path=db_path,
        )
    return job_id


def test_llm_client_subprocess_args_and_isolated_cwd(monkeypatch, tmp_path: Path):
    captured: dict[str, Any] = {}
    fake_cli = str(tmp_path / "tools" / "agy.cmd")

    def fake_which(cmd: str) -> str:
        assert cmd == "agy"
        return fake_cli

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        cwd = Path(kwargs["cwd"])
        assert cwd.exists()
        assert list(cwd.iterdir()) == []
        assert cwd != PROJECT_ROOT
        ndjson_stdout = (
            '{"event":"init","conversation_id":"conv-1","init":{"model":"gemini-4-hydrogen-high"}}\n'
            '{"event":"step_update","step_index":1,"state":"DONE"}\n'
            '{"event":"result","result":{"status":"SUCCESS","response":"  Concise grounded answer.  \\n"}}\n'
        )
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=ndjson_stdout,
            stderr="",
        )

    monkeypatch.setattr("resume_agent.core.ops_utils.shutil.which", fake_which)
    monkeypatch.setattr("resume_agent.apply.llm_client.subprocess.run", fake_run)

    client = LLMClient(cli_command="agy", model="gemini-4-hydrogen-high", timeout_sec=45)
    out = client.generate("Write a short summary.")
    assert out == "Concise grounded answer."
    assert captured["cmd"] == [
        fake_cli,
        "--model",
        "gemini-4-hydrogen-high",
        "--sandbox",
        "--disable-slash-commands",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--print-timeout=45s",
    ]
    assert captured["kwargs"]["input"] == (
        '{"event": "user", "message": {"content": "Write a short summary."}}\n'
    )
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["text"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["timeout"] == 45
    assert captured["kwargs"]["shell"] is False


def test_llm_client_errors_and_invoke_variants(monkeypatch):
    monkeypatch.setattr("resume_agent.core.ops_utils.shutil.which", lambda _: "agy")

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="agy", timeout=5)

    monkeypatch.setattr("resume_agent.apply.llm_client.subprocess.run", raise_timeout)
    client = LLMClient(timeout_sec=5)
    with pytest.raises(LLMTimeoutError):
        client.complete("hello")

    def raise_missing(*args, **kwargs):
        raise FileNotFoundError("no agy")

    monkeypatch.setattr("resume_agent.apply.llm_client.subprocess.run", raise_missing)
    with pytest.raises(LLMClientError, match="not found"):
        client.complete("hello")

    monkeypatch.setattr(
        "resume_agent.apply.llm_client.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(args=[], returncode=2, stdout="", stderr="bad flag"),
    )
    with pytest.raises(LLMClientError, match="exited with code 2"):
        client.complete("hello")

    monkeypatch.setattr(
        "resume_agent.apply.llm_client.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(args=[], returncode=0, stdout="   \n", stderr=""),
    )
    with pytest.raises(LLMClientError, match="empty response"):
        client.complete("hello")

    # Empty response with stderr surfaces diagnostic reason
    monkeypatch.setattr(
        "resume_agent.apply.llm_client.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"event":"result","result":{"status":"SUCCESS","response":""}}\n',
            stderr="permission auto-denied",
        ),
    )
    with pytest.raises(LLMClientError, match="permission auto-denied"):
        client.complete("hello")

    # Structured ERROR status in stream-json result event raises LLMClientError
    monkeypatch.setattr(
        "resume_agent.apply.llm_client.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"event":"result","result":{"status":"ERROR","response":"","error":"quota exceeded"}}\n',
            stderr="",
        ),
    )
    with pytest.raises(LLMClientError, match="quota exceeded"):
        client.complete("hello")

    # invoke_llm supports LLMClient(runner=...), .complete, .generate, and callables
    assert invoke_llm(LLMClient(runner=lambda p: f"runner:{p}"), "hi") == "runner:hi"

    class HasComplete:
        def complete(self, prompt: str) -> str:
            return f"complete:{prompt}"

    class HasGenerate:
        def generate(self, prompt: str) -> str:
            return f"generate:{prompt}"

    assert invoke_llm(HasComplete(), "q") == "complete:q"
    assert invoke_llm(HasGenerate(), "q") == "generate:q"
    assert invoke_llm(lambda p: f"fn:{p}", "q") == "fn:q"

    with pytest.raises(LLMClientError):
        invoke_llm(object(), "q")
    with pytest.raises(LLMClientError):
        LLMClient(runner=lambda p: p).complete("   ")


def test_find_agy_executable_windows_localappdata_fallback(tmp_path: Path, monkeypatch):
    from resume_agent.core import ops_utils

    fake_local = tmp_path / "LocalAppData"
    agy_cmd = fake_local / "agy" / "bin" / "agy.cmd"
    agy_cmd.parent.mkdir(parents=True, exist_ok=True)
    agy_cmd.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setattr("resume_agent.core.ops_utils.shutil.which", lambda _name: None)
    monkeypatch.setattr("resume_agent.core.ops_utils.sys.platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))

    assert ops_utils.find_agy_executable("agy") == str(agy_cmd)
    assert ops_utils.find_agy_executable("other-cli") is None

    agy_exe = fake_local / "agy" / "bin" / "agy.exe"
    agy_exe.write_bytes(b"")
    assert ops_utils.find_agy_executable("agy") == str(agy_exe)


def test_clean_latex_resume_and_sanitize_draft_text():
    tex = r"""
\documentclass{article}
\begin{document}
\header{Experience}
\textbf{Example University} \hfill Anytown, US\\
\begin{itemize}
    \item Built PyTorch suites achieving 100\% coverage ($p < 0.0001$).
\end{itemize}
% \textbf{Commented Out Project}
% \item Should not appear in cleaned resume text
\href{https://github.com/janecandidate/proj}{\textbf{Project Link}}
\end{document}
"""
    cleaned = clean_latex_resume(tex)
    assert "Example University" in cleaned
    assert "100% coverage" in cleaned
    assert "Project Link (https://github.com/janecandidate/proj)" in cleaned
    assert "Commented Out Project" not in cleaned
    assert "Should not appear" not in cleaned
    assert r"\documentclass" not in cleaned

    raw_llm = "```markdown\nI built PyTorch suites — scaling throughput -- across 2024–2026.\n```"
    sanitized = sanitize_draft_text(raw_llm, forbid_em_dashes=True)
    assert "```" not in sanitized
    assert "\u2014" not in sanitized
    assert "\u2013" not in sanitized
    assert "--" not in sanitized
    assert "I built PyTorch suites, scaling throughput, across 2024-2026." == sanitized


def test_never_auto_fill_refusal_uses_zero_llm_calls(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    job_id = _create_job(db_path)
    calls: list[str] = []

    def fail_if_called(prompt: str) -> str:
        calls.append(prompt)
        return "SHOULD NOT RUN"

    outcome = draft_for_job(
        job_id,
        questions=["Do you hold an active security clearance?", "What is your SSN?"],
        llm_client=fail_if_called,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert calls == []
    assert outcome["counts"]["blocked"] == 2
    assert outcome["counts"]["drafted"] == 0
    assert [r["status"] for r in outcome["results"]] == [
        "blocked_never_auto_fill",
        "blocked_never_auto_fill",
    ]
    assert db.list_answers_for_job(job_id, db_path=db_path) == []


def test_exact_human_reuse_uses_zero_llm_calls(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    job1 = _create_job(db_path, url_suffix="1")
    job2 = _create_job(db_path, url_suffix="2")

    db.upsert_application_answer(
        job1,
        "Why are you interested in this role?",
        "I want to build reliable ML evaluation systems.",
        source="human",
        db_path=db_path,
    )

    calls: list[str] = []
    outcome = draft_for_job(
        job2,
        questions=["Why are you interested in this role?*"],
        llm_client=lambda p: calls.append(p) or "NO",
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert calls == []
    assert outcome["counts"]["reused"] == 1
    assert outcome["results"][0]["status"] == "reused_human"
    assert outcome["results"][0]["source"] == "vault"
    assert outcome["results"][0]["answer_text"] == "I want to build reliable ML evaluation systems."

    saved = db.list_answers_for_job(job2, db_path=db_path)
    assert len(saved) == 1
    assert saved[0]["source"] == "vault"
    assert saved[0]["answer_text"] == "I want to build reliable ML evaluation systems."


def test_fuzzy_similarity_reuse_vs_reference_examples(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    job1 = _create_job(db_path, url_suffix="1")
    job2 = _create_job(db_path, url_suffix="2")

    # Near-identical question (>= 0.88)
    db.upsert_application_answer(
        job1,
        "Why do you want to work at our engineering team?",
        "I enjoy shipping well-tested backend and ML tooling.",
        source="human",
        db_path=db_path,
    )
    # Moderately similar question (in [0.75, 0.88))
    db.upsert_application_answer(
        job1,
        "Describe your favorite technical project you built recently",
        "I built a streaming log parser handling 5M+ records.",
        source="human",
        db_path=db_path,
    )

    prompts_seen: list[str] = []

    def fake_llm(prompt: str) -> str:
        prompts_seen.append(prompt)
        return "I built a streaming log parser with 25+ pytest integration checks."

    # 1) >= 0.88 similarity -> direct reuse, 0 LLM calls
    high_sim_outcome = draft_for_job(
        job2,
        questions=["Why do you want to work on our engineering team?"],
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert prompts_seen == []
    assert high_sim_outcome["counts"]["reused"] == 1
    assert high_sim_outcome["results"][0]["status"] == "reused_human"

    # 2) [0.75, 0.88) similarity -> passed as reference example to LLM prompt
    # Ratio between "Describe your favorite technical project you built recently" and
    # "Describe your recent technical project and what you built" is ~0.77.
    mid_sim_outcome = draft_for_job(
        job2,
        questions=["Describe a challenging technical project you built recently"],
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert len(prompts_seen) == 1
    assert "PRIOR HUMAN REFERENCE ANSWERS" in prompts_seen[0]
    assert "I built a streaming log parser handling 5M+ records." in prompts_seen[0]
    assert mid_sim_outcome["counts"]["drafted"] == 1
    assert mid_sim_outcome["results"][0]["status"] == "drafted"


def test_grounded_llm_drafting_em_dash_removal_and_human_protection(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    tex_path = tmp_path / "tailored_resumes" / "acme.tex"
    tex_path.parent.mkdir(parents=True, exist_ok=True)
    tex_path.write_text(
        r"""
\begin{document}
\textbf{Jane Candidate}
\begin{itemize}
\item Engineered streaming log parser handling 5M+ records.
\end{itemize}
\end{document}
""",
        encoding="utf-8",
    )

    long_jd = "Python ML systems role. " + ("X" * 7000)
    job_id = _create_job(
        db_path,
        company="Example Labs",
        role="Research Engineer",
        raw_text=long_jd,
        tailored_tex_path="tailored_resumes/acme.tex",
    )

    # Seed one unanswered question (answer_text=None, source='human' as apply_jobs.py does)
    # and one existing non-empty human answer.
    db.upsert_application_answer(job_id, "Describe a Python project you built", None, source="human", db_path=db_path)
    db.upsert_application_answer(
        job_id,
        "What is your notice period?",
        "Two weeks notice.",
        source="human",
        db_path=db_path,
    )

    seen_prompts: list[str] = []

    def fake_llm(prompt: str) -> str:
        seen_prompts.append(prompt)
        return "```text\nI engineered a streaming log parser — handling 5M+ records -- in Python.\n```"

    outcome = draft_for_job(
        job_id,
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )

    assert outcome["counts"]["drafted"] == 1
    assert outcome["counts"]["skipped"] == 1
    assert len(seen_prompts) == 1
    prompt = seen_prompts[0]
    assert "Example Labs" in prompt
    assert "Research Engineer" in prompt
    assert "Engineered streaming log parser" in prompt
    assert "Example University" in prompt
    assert "https://github.com/janecandidate" in prompt
    assert "Job Board" in prompt
    # Sensitive / sentinel fields MUST NEVER leak into LLM prompt
    assert "SECRET_EEO_GENDER" not in prompt
    assert "SECRET_EEO_RACE" not in prompt
    assert "555-0199-SECRET-PHONE" not in prompt
    assert "90210-SECRET-POSTAL" not in prompt
    assert "FILL_ME" not in prompt
    assert "PAUSE_FOR_HUMAN" not in prompt
    assert "willing_to_relocate" not in prompt
    assert "X" * 6500 not in prompt

    rows = {r["question_text"]: r for r in db.list_answers_for_job(job_id, db_path=db_path)}
    draft_row = rows["Describe a Python project you built"]
    assert draft_row["source"] == "llm_draft"
    assert "\u2014" not in draft_row["answer_text"]
    assert "--" not in draft_row["answer_text"]
    assert draft_row["answer_text"] == "I engineered a streaming log parser, handling 5M+ records, in Python."

    # Human answer remained untouched
    assert rows["What is your notice period?"]["answer_text"] == "Two weeks notice."
    assert rows["What is your notice period?"]["source"] == "human"

    # force=True overwrites existing human answer
    forced = draft_for_job(
        job_id,
        questions=["What is your notice period?"],
        force=True,
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert forced["counts"]["drafted"] == 1
    rows_after = {r["question_text"]: r for r in db.list_answers_for_job(job_id, db_path=db_path)}
    assert rows_after["What is your notice period?"]["source"] == "llm_draft"


def test_resume_bank_fallback_and_dry_run_no_writes(tmp_path: Path):
    import shutil

    db_path = tmp_path / "jobs.db"
    bank_dir = tmp_path / "user_data" / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    job_id = _create_job(db_path, tailored_tex_path="tailored_resumes/missing.tex")

    dry = draft_answer_for_question(
        job_id,
        "Why do you want to join?",
        dry_run=True,
        llm_client=lambda p: pytest.fail("LLM must not be called during dry_run"),
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert dry["status"] == "would_draft"
    assert db.list_answers_for_job(job_id, db_path=db_path) == []

    seen: list[str] = []
    live_mock = draft_answer_for_question(
        job_id,
        "Why do you want to join?",
        dry_run=False,
        llm_client=lambda p: seen.append(p) or "Because my background fits the role.",
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert live_mock["status"] == "drafted"
    assert "Distributed Log Analyzer" in seen[0]


def test_draft_answers_cli_dry_run(tmp_path: Path, capsys):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    profile_tpl = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
    apply_cfg = tmp_path / "settings.yaml"
    apply_cfg.write_text(
        "safety: {never_auto_submit: true}\nanswer_drafting:\n  enabled: true\n",
        encoding="utf-8",
    )

    # Empty DB exits 0 cleanly
    rc_empty = draft_answers.main(
        [
            "--dry-run",
            "--db-path", str(db_path),
            "--profile-path", str(profile_tpl),
            "--apply-config-path", str(apply_cfg),
        ]
    )
    assert rc_empty == 0
    assert "No jobs with unanswered custom questions found." in capsys.readouterr().out

    # Add a pending unanswered question and a blocked question
    job_id = _create_job(db_path)
    db.upsert_application_answer(job_id, "Tell us about your PyTorch experience.", None, source="human", db_path=db_path)
    db.upsert_application_answer(job_id, "Do you have security clearance?", None, source="human", db_path=db_path)

    rc_pending = draft_answers.main(
        [
            "--dry-run",
            "--db-path", str(db_path),
            "--profile-path", str(profile_tpl),
            "--apply-config-path", str(apply_cfg),
        ]
    )
    out = capsys.readouterr().out
    assert rc_pending == 0
    assert "DRY-RUN Summary" in out
    assert "would_draft=1" in out
    assert "blocked=1" in out

    # Missing --job-id returns exit code 1
    rc_missing = draft_answers.main(
        [
            "--job-id", "99999",
            "--dry-run",
            "--db-path", str(db_path),
            "--profile-path", str(profile_tpl),
            "--apply-config-path", str(apply_cfg),
        ]
    )
    assert rc_missing == 1


def test_drafter_preserves_vault_and_llm_draft_without_force_and_cli_force_redrafts_open_jobs(
    tmp_path: Path,
    capsys,
):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    profile_tpl = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
    apply_cfg = tmp_path / "settings.yaml"
    apply_cfg.write_text(
        "safety: {never_auto_submit: true}\nanswer_drafting:\n  enabled: true\n",
        encoding="utf-8",
    )

    job_open = _create_job(db_path, url_suffix="open")
    db.update_job_status(job_open, "TAILORED", db_path=db_path)
    job_closed = _create_job(db_path, url_suffix="closed")
    db.update_job_status(job_closed, "SUBMITTED", db_path=db_path)

    db.upsert_application_answer(job_open, "Vault Q?", "Vault answer", source="vault", db_path=db_path)
    db.upsert_application_answer(job_open, "Draft Q?", "Draft answer", source="llm_draft", db_path=db_path)
    db.upsert_application_answer(job_open, "Do you have security clearance?", None, source="human", db_path=db_path)
    db.upsert_application_answer(job_closed, "Closed Q?", "Old answer", source="llm_draft", db_path=db_path)

    llm_calls: list[str] = []
    # 1) draft_for_job with explicit questions and force=False preserves vault & llm_draft
    res_no_force = draft_for_job(
        job_open,
        questions=["Vault Q?", "Draft Q?"],
        force=False,
        llm_client=lambda p: llm_calls.append(p) or "SHOULD NOT RUN",
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert llm_calls == []
    assert res_no_force["counts"]["skipped"] == 2
    assert [r["status"] for r in res_no_force["results"]] == [
        "skipped_existing_vault",
        "skipped_existing_llm_draft",
    ]

    # 2) CLI --force --dry-run without --job-id fetches open answered jobs, skips SUBMITTED,
    # and blocked (never_auto_fill) does not cause exit code 1
    rc_force = draft_answers.main(
        [
            "--force",
            "--dry-run",
            "--db-path", str(db_path),
            "--profile-path", str(profile_tpl),
            "--apply-config-path", str(apply_cfg),
        ]
    )
    out = capsys.readouterr().out
    assert rc_force == 0
    assert "DRY-RUN Summary (1 job(s)):" in out
    assert "would_draft=2" in out
    assert "blocked=1" in out


def test_draft_for_job_batches_multiple_questions_and_falls_back_for_missing_index(tmp_path: Path):
    import json

    db_path = tmp_path / "jobs.db"
    job1 = _create_job(db_path, url_suffix="1")
    job2 = _create_job(db_path, url_suffix="2")

    # Seed exact vault match for one question
    db.upsert_application_answer(
        job1,
        "What is your notice period?",
        "Two weeks notice.",
        source="human",
        db_path=db_path,
    )

    prompts_seen: list[str] = []

    def fake_llm(prompt: str) -> str:
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            # Batched prompt: return only index "0", omit index "1" to exercise partial fallback
            return json.dumps({"0": "I built a streaming log parser in Python handling 5M+ events."})
        return "My ML evaluation work aligns with your PyTorch pipeline requirements."

    outcome = draft_for_job(
        job2,
        questions=[
            "Do you hold an active security clearance?",
            "What is your notice period?",
            "Describe a Python project you built",
            "Why do you want to join Acme AI?",
        ],
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )

    assert outcome["counts"]["blocked"] == 1
    assert outcome["counts"]["reused"] == 1
    assert outcome["counts"]["drafted"] == 2
    # 1 batched call + 1 single-question fallback for missing index "1"
    assert len(prompts_seen) == 2
    assert "QUESTIONS (JSON ARRAY):" in prompts_seen[0]
    assert "Describe a Python project you built" in prompts_seen[0]
    assert "Why do you want to join Acme AI?" in prompts_seen[0]
    assert "What is your notice period?" not in prompts_seen[0]
    assert "security clearance" not in prompts_seen[0]

    rows = {r["question_text"]: r for r in db.list_answers_for_job(job2, db_path=db_path)}
    assert rows["Describe a Python project you built"]["source"] == "llm_draft"
    assert rows["Why do you want to join Acme AI?"]["source"] == "llm_draft"


def test_question_budget_classification_and_cliche_retry(tmp_path: Path):
    from resume_agent.apply.answer_drafter import _classify_question_budget

    assert _classify_question_budget("What is your desired salary?", 120) == ("short_factual", 25)
    assert _classify_question_budget("Describe a technical challenge you solved", 120) == (
        "technical_behavioral",
        95,
    )
    assert _classify_question_budget("Why do you want to work here?", 120) == ("motivation", 75)

    db_path = tmp_path / "jobs.db"
    job_id = _create_job(db_path, url_suffix="retry")
    prompts_seen: list[str] = []

    def fake_llm(prompt: str) -> str:
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            return "I am thrilled to join and spearheaded a cutting-edge PyTorch pipeline."
        return "I built a PyTorch evaluation pipeline that matches your model testing needs."

    res = draft_answer_for_question(
        job_id,
        "Why do you want to work at Acme AI?",
        llm_client=fake_llm,
        db_path=db_path,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        project_root=tmp_path,
    )
    assert res["status"] == "drafted"
    assert len(prompts_seen) == 2
    assert "Banned cliche(s):" in prompts_seen[1]
    assert res["answer_text"] == "I built a PyTorch evaluation pipeline that matches your model testing needs."


def test_draft_pool_answer_respects_never_auto_fill_em_dashes_and_budget(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    job_id = _create_job(db_path, url_suffix="pool-draft")
    job = db.get_job(job_id, db_path=db_path)

    # 1. never_auto_fill blocks drafting with 0 LLM calls and 0 DB writes
    llm_calls: list[str] = []
    blocked = draft_pool_answer(
        "Do you hold an active security clearance?",
        job=job,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        llm_client=lambda p: llm_calls.append(p) or "Should not run",
        project_root=tmp_path,
    )
    assert blocked is None
    assert llm_calls == []
    assert db.list_answers_for_job(job_id, db_path=db_path) == []

    # 2. Enforces forbid_em_dashes and word budget/cliche retry without writing per-job rows
    prompts_seen: list[str] = []

    def fake_llm(prompt: str) -> str:
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            return "I am thrilled to apply — I spearheaded PyTorch evaluation pipelines."
        return "I built a PyTorch evaluation suite — reducing regressions across releases."

    drafted = draft_pool_answer(
        "Why do you want to work at Acme AI?",
        job=job,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        llm_client=fake_llm,
        project_root=tmp_path,
    )
    assert len(prompts_seen) == 2
    assert "Banned cliche(s):" in prompts_seen[1]
    assert drafted is not None
    assert "\u2014" not in drafted
    assert "--" not in drafted
    assert "reducing regressions" in drafted
    assert db.list_answers_for_job(job_id, db_path=db_path) == []
    assert db.list_answer_pool(db_path=db_path) == []

    # 3. Word-budget truncation/retry respected when over short_factual budget (25 words)
    budget_prompts: list[str] = []
    long_text = " ".join(["word"] * 40)

    def fake_budget_llm(prompt: str) -> str:
        budget_prompts.append(prompt)
        if len(budget_prompts) == 1:
            return long_text
        return "Two weeks notice from offer acceptance."

    short_ans = draft_pool_answer(
        "What is your notice period?",
        job=job,
        profile=_sample_profile(),
        apply_config=_sample_apply_config(),
        llm_client=fake_budget_llm,
        project_root=tmp_path,
    )
    assert len(budget_prompts) == 2
    assert "budget 25" in budget_prompts[1]
    assert short_ans == "Two weeks notice from offer acceptance."


def test_draft_answers_cli_skips_when_answer_drafting_disabled(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    profile_tpl = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "safety: {never_auto_submit: true}\nanswer_drafting:\n  enabled: false\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "resume_agent.apply.answer_drafter.draft_for_job",
        lambda *_a, **_kw: pytest.fail("draft_for_job must not run when answer_drafting.enabled is false"),
    )

    rc = draft_answers.main(
        [
            "--db-path", str(db_path),
            "--profile-path", str(profile_tpl),
            "--apply-config-path", str(settings_path),
        ]
    )
    assert rc == 0
    assert "disabled" in capsys.readouterr().out.lower()
