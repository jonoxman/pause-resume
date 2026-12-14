"""Typed domain models for pipeline boundary payloads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, TypedDict


class JobRecord(TypedDict, total=False):
    """Typed representation of a row in the ``jobs`` table."""

    id: int
    dedupe_key: str
    canonical_url: Optional[str]
    company: Optional[str]
    role: Optional[str]
    job_id: Optional[str]
    ats_type: str
    source: Optional[str]
    raw_text: str
    status: str
    fit_score: Optional[int]
    fit_reason: Optional[str]
    resume_match_score: Optional[float]
    deterministic_fit_reason: Optional[str]
    tailored_tex_path: Optional[str]
    tailored_pdf_path: Optional[str]
    apply_url: Optional[str]
    location: Optional[str]
    workplace_type: Optional[str]
    posted_at: Optional[str]
    requires_login: int
    last_seen_at: Optional[str]
    applied_at: Optional[str]
    last_attempt_at: Optional[str]
    attempt_error: Optional[str]
    follow_up_at: Optional[str]
    interview_stage: Optional[str]
    outcome_notes: Optional[str]
    user_notes: Optional[str]
    follow_up_date: Optional[str]
    pay_display: Optional[str]
    pay_min: Optional[float]
    pay_max: Optional[float]
    pay_currency: Optional[str]
    pay_period: Optional[str]
    created_at: str
    updated_at: str


class JobEventRecord(TypedDict, total=False):
    """Typed representation of a row in the ``job_events`` table."""

    id: int
    job_db_id: int
    old_status: Optional[str]
    new_status: str
    note: Optional[str]
    created_at: str


@dataclass(frozen=True)
class PrefilterDecision:
    """Immutable deterministic prefilter evaluation outcome for a single job."""

    status: str
    reason: str

    @property
    def passed(self) -> bool:
        return self.status == "PREFILTER_PASSED"


class FilterResult(TypedDict, total=False):
    """Typed payload returned by deterministic/LLM filtering and fit recalculation."""

    evaluated: int
    passed: int
    rejected: int
    unchanged: int
    total: int
    scored: int
    kept: int
    failed_open_batches: int
    kept_files: list[Any]
    rejected_ids: list[int]
    dry_run: bool
    selected_count: int
    selected_ids: list[int]
    resume_match_score: float
    deterministic_fit_reason: str
    fit_score: int
    fit_reason: str
    status_upgraded: bool
    job: JobRecord


class TaskStatusPayload(TypedDict, total=False):
    """Typed payload for single-task and aggregate task-runner status."""

    running: bool
    task_id: Optional[str]
    action: str
    name: Optional[str]
    status: str
    started_at: Optional[str]
    exit_code: Optional[int]
    lines: list[str]
    active_tasks: dict[str, TaskStatusPayload]
    log_id: Optional[str]


class TasksCurrentPayload(TaskStatusPayload, total=False):
    """Typed payload returned by ``GET /api/ops/tasks/current``."""

    task_conflicts: dict[str, list[str]]
    backend_to_tile_action: dict[str, str]


class DashboardSummaryPayload(TypedDict, total=False):
    """Typed payload returned by ``get_dashboard_summary``."""

    total_jobs: int
    status_counts: dict[str, int]
    eligible_counts: dict[str, int]
    action_statuses: dict[str, Any]
    ats_counts: dict[str, int]
    board_counts: dict[str, int]
    recent_discovery_runs: list[dict[str, Any]]
    jobs_with_unanswered_count: int
    unanswered_questions_count: int
    answer_pool_counts: dict[str, int]


__all__ = [
    "DashboardSummaryPayload",
    "FilterResult",
    "JobEventRecord",
    "JobRecord",
    "PrefilterDecision",
    "TaskStatusPayload",
    "TasksCurrentPayload",
]
