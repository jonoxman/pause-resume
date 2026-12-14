"""Unit tests for ARCH-14 typed domain models, boundary annotations, and ARCH-10 LaTeX delegation."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Optional, get_type_hints

import pytest

from resume_agent.core import latex_text, models
from resume_agent.core.db import analytics_repo, jobs_repo
from resume_agent.core.models import (
    DashboardSummaryPayload,
    FilterResult,
    JobEventRecord,
    JobRecord,
    PrefilterDecision,
    TaskStatusPayload,
    TasksCurrentPayload,
)
from resume_agent.discovery import prefilter, resume_parser
from resume_agent.filtering import fit_recalculator
from resume_agent.ops import task_runner
from resume_agent.tailoring import fit_scorer


def test_core_models_exports_and_prefilter_decision_immutability():
    expected_exports = {
        "DashboardSummaryPayload",
        "FilterResult",
        "JobEventRecord",
        "JobRecord",
        "PrefilterDecision",
        "TaskStatusPayload",
        "TasksCurrentPayload",
    }
    assert expected_exports.issubset(set(models.__all__))
    for name in expected_exports:
        assert hasattr(models, name)

    assert dataclasses.is_dataclass(PrefilterDecision)
    passed = PrefilterDecision(status="PREFILTER_PASSED", reason="matched")
    rejected = PrefilterDecision(status="PREFILTER_REJECTED", reason="knockout")
    assert passed.passed is True
    assert rejected.passed is False

    with pytest.raises(dataclasses.FrozenInstanceError):
        passed.status = "PREFILTER_REJECTED"  # type: ignore[misc]


def test_typed_dict_models_support_partial_dict_construction():
    job: JobRecord = {"id": 1, "status": "DISCOVERED", "ats_type": "greenhouse"}
    event: JobEventRecord = {"job_db_id": 1, "new_status": "PREFILTER_PASSED"}
    flt: FilterResult = {"evaluated": 3, "passed": 2, "rejected": 1}
    task_status: TaskStatusPayload = {"running": False, "status": "idle", "active_tasks": {}}
    tasks_current: TasksCurrentPayload = {
        "running": False,
        "status": "idle",
        "task_conflicts": {"discover": ["prefilter"]},
        "backend_to_tile_action": {"discover": "discover"},
    }
    summary: DashboardSummaryPayload = {"total_jobs": 5, "status_counts": {"DISCOVERED": 5}}

    for payload in (job, event, flt, task_status, tasks_current, summary):
        assert isinstance(payload, dict)

    assert "id" in get_type_hints(JobRecord)
    assert "job_db_id" in get_type_hints(JobEventRecord)
    assert "evaluated" in get_type_hints(FilterResult)
    assert "active_tasks" in get_type_hints(TaskStatusPayload)
    assert "task_conflicts" in get_type_hints(TasksCurrentPayload)
    assert "total_jobs" in get_type_hints(DashboardSummaryPayload)


def test_boundary_functions_carry_expected_annotations():
    assert get_type_hints(jobs_repo.get_job)["return"] == Optional[JobRecord]
    assert get_type_hints(jobs_repo.get_job_by_dedupe_key)["return"] == Optional[JobRecord]
    assert get_type_hints(jobs_repo.fetch_jobs_by_status)["return"] == list[JobRecord]
    assert get_type_hints(jobs_repo.fetch_job_events)["return"] == list[JobEventRecord]

    assert get_type_hints(analytics_repo.get_dashboard_summary)["return"] is DashboardSummaryPayload

    assert get_type_hints(task_runner.TaskRunner.get_status)["return"] is TaskStatusPayload
    assert get_type_hints(task_runner.TaskRunner.wait)["return"] is TaskStatusPayload

    assert get_type_hints(fit_scorer.score_staged_queue)["return"] is FilterResult
    assert get_type_hints(fit_scorer.run_ai_filter)["return"] is FilterResult

    eval_hints = get_type_hints(prefilter.evaluate_job)
    assert eval_hints["job"] is JobRecord
    assert get_type_hints(prefilter.run_prefilter)["return"] is FilterResult

    assert get_type_hints(fit_recalculator.recalculate_deterministic_fit)["return"] is FilterResult
    assert get_type_hints(fit_recalculator.recalculate_llm_fit)["return"] is FilterResult


def test_boundary_functions_remain_compatible_with_dict_payloads(tmp_path: Path):
    db_path = tmp_path / "arch_types.db"
    job_id, inserted = jobs_repo.upsert_job(
        dedupe_key="acme-swe-1",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="Software Engineer",
        job_id="1",
        ats_type="greenhouse",
        source="greenhouse",
        raw_text="Build Python and SQL backend services.",
        db_path=db_path,
    )
    assert inserted is True

    fetched = jobs_repo.get_job(job_id, db_path=db_path)
    assert isinstance(fetched, dict)
    assert fetched["id"] == job_id
    assert fetched["company"] == "Acme"
    assert fetched["status"] == "DISCOVERED"

    events = jobs_repo.fetch_job_events(job_id, db_path=db_path)
    assert isinstance(events, list)
    assert len(events) >= 1
    assert isinstance(events[0], dict)
    assert events[0]["job_db_id"] == job_id

    summary = analytics_repo.get_dashboard_summary(db_path=db_path)
    assert isinstance(summary, dict)
    assert summary["total_jobs"] == 1
    assert summary["status_counts"]["DISCOVERED"] == 1

    runner = task_runner.TaskRunner(db_path=db_path)
    status_payload = runner.get_status()
    assert isinstance(status_payload, dict)
    assert status_payload["running"] is False
    assert status_payload["status"] == "idle"
    assert status_payload["active_tasks"] == {}

    decision_status, reason = prefilter.evaluate_job(
        {
            "company": "Acme",
            "role": "Software Engineer",
            "raw_text": "Python backend engineer role.",
            "ats_type": "greenhouse",
        },
        profile={},
    )
    assert isinstance(decision_status, str)
    assert isinstance(reason, str)

    filter_res = fit_scorer.run_ai_filter(
        db_path=db_path,
        queue_dir=tmp_path / "queue",
        output_dir=tmp_path / "tailored_resumes",
        resume_bank_dir=tmp_path / "bank",
        project_root=tmp_path,
    )
    assert isinstance(filter_res, dict)
    assert filter_res["total"] == 0
    assert filter_res["scored"] == 0


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "Plain ASCII text",
        r"R\&D 100\% \_score \#1 \$99~USD \{braces\}",
        r"Email~me at user\_name",
    ],
)
def test_resume_parser_unescape_latex_delegates_to_core_latex_text(raw: str):
    assert resume_parser._unescape_latex(raw) == latex_text.unescape_latex(raw, include_tilde=True)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   \n\t  ",
        r"\textbf{Senior Engineer} at \href{https://example.com}{Acme Corp}",
        r"\item Built Python \& SQL pipelines\\[-2pt] with 99\% uptime~SLA",
        r"\section{Experience} \textsc{Lead} & \emph{Backend}",
    ],
)
def test_resume_parser_clean_latex_inline_delegates_to_core_latex_text(raw: str):
    assert resume_parser._clean_latex_inline(raw) == latex_text.clean_latex_inline(raw)


def test_resume_parser_latex_helpers_call_core_functions(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, str]] = []

    def fake_unescape(text: str, *, include_tilde: bool = False) -> str:
        calls.append(("unescape", f"{text}:{include_tilde}"))
        return "unescaped"

    def fake_clean(text: str) -> str:
        calls.append(("clean", text))
        return "cleaned"

    monkeypatch.setattr(resume_parser, "_core_unescape_latex", fake_unescape)
    monkeypatch.setattr(resume_parser, "_core_clean_latex_inline", fake_clean)

    assert resume_parser._unescape_latex("a~b") == "unescaped"
    assert resume_parser._clean_latex_inline(r"\textbf{x}") == "cleaned"
    assert calls == [("unescape", "a~b:True"), ("clean", r"\textbf{x}")]
