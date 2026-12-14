"""Shared Pydantic request/response schemas for dashboard and ops routers."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class StatusUpdateRequest(BaseModel):
    status: str
    note: Optional[str] = None


class LifecycleUpdateRequest(BaseModel):
    status: Optional[str] = None
    follow_up_at: Optional[str] = None
    interview_stage: Optional[str] = None
    outcome_notes: Optional[str] = None
    note: Optional[str] = None


class DestructiveResetRequest(BaseModel):
    confirm: bool = False
    include_browser_profile: bool = False


class AnswerPoolCreateRequest(BaseModel):
    question_text: str
    answer_text: str
    tag: str = "Human"


class AnswerPoolUpdateRequest(BaseModel):
    answer_text: str
    question_text: Optional[str] = None


class TailorJobRequest(BaseModel):
    confirm_submitted: bool = False


class FilterCompanyRuleRequest(BaseModel):
    company: str
    rule: str


class RefilterJobsRequest(BaseModel):
    profile: Optional[str] = None
    max_jobs: Optional[int] = Field(default=None, ge=0)

    @field_validator("max_jobs", mode="before")
    @classmethod
    def _reject_bool_max_jobs(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_jobs must be an integer >= 0, not bool.")
        return value


class LaunchApplyRequest(BaseModel):
    spawn: bool = False


class BoardToggleRequest(BaseModel):
    enabled: Optional[bool] = None


class BoardCreateRequest(BaseModel):
    company: str
    ats: str
    slug: str
    region: str = "global"
    enabled: bool = True
    pinned: bool = True


class BoardUnblockRequest(BaseModel):
    ats: str
    slug: str
    region: Optional[str] = "global"


class JobIntakeRequest(BaseModel):
    input_text: str
    profile: Optional[str] = None


class ResumeBankConfigUpdateRequest(BaseModel):
    schema_version: int = 1
    text_format: str = "latex"
    header: dict[str, Any]
    section_order: list[str]
    pinned_sections: Optional[list[str] | dict[str, Any]] = None
    section_titles: dict[str, str] = Field(default_factory=dict)
    selection_limits: dict[str, Any] = Field(default_factory=dict)


class ResumeBankExperienceUpdateRequest(BaseModel):
    experiences: list[dict[str, Any]]


class ResumeBankEducationUpdateRequest(BaseModel):
    educations: list[dict[str, Any]]


class ResumeBankSkillsUpdateRequest(BaseModel):
    rules: dict[str, Any] = Field(default_factory=dict)
    categories: list[dict[str, Any]]
    skills: list[dict[str, Any]]


class ResumeBankPublicationsUpdateRequest(BaseModel):
    publications: list[dict[str, Any]]


class ResumeBankProjectRequest(BaseModel):
    id: str
    name: str
    url: Optional[str] = None
    dates: Optional[str] = None
    pinned: bool = False
    tags: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    bullets: list[dict[str, Any]]


class ResumeBankTemplateUpdateRequest(BaseModel):
    content: str


class ResumeBankImportTexRequest(BaseModel):
    tex_content: str
    smart_import: bool = False


class ResumeBankPreviewRequest(BaseModel):
    template_tex: Optional[str] = None
    mode: str = "default"
    bank: Optional[dict[str, Any]] = None
    experiences: Optional[list[dict[str, Any]]] = None
    educations: Optional[list[dict[str, Any]]] = None
    skills: Optional[dict[str, Any]] = None
    publications: Optional[list[dict[str, Any]]] = None
    project: Optional[dict[str, Any]] = None
    project_target_id: Optional[str] = None


class ResumeBankAllUpdateRequest(BaseModel):
    bank: Optional[dict[str, Any]] = None
    experiences: Optional[list[dict[str, Any]] | dict[str, Any]] = None
    educations: Optional[list[dict[str, Any]] | dict[str, Any]] = None
    publications: Optional[list[dict[str, Any]] | dict[str, Any]] = None
    skills: Optional[dict[str, Any]] = None
    projects: Optional[list[dict[str, Any]]] = None
    template: Optional[dict[str, Any] | str] = None


class RunAgentRequest(BaseModel):
    max_jobs: Optional[int | str] = None
    dry_run: bool = False
    include_unfiltered: Optional[bool] = None

    @field_validator("max_jobs", mode="before")
    @classmethod
    def _reject_bool_max_jobs(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_jobs must be a positive integer or 'all', not bool.")
        return value


class AiFilterRequest(BaseModel):
    max_jobs: Optional[int | str] = None
    dry_run: bool = False

    @field_validator("max_jobs", mode="before")
    @classmethod
    def _reject_bool_max_jobs(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_jobs must be a positive integer or 'all', not bool.")
        return value


class DiscoverRequest(BaseModel):
    source_mode: str = "all"
    dry_run: bool = False
    max_new_jobs: Optional[int] = Field(default=None, ge=1)
    max_runtime_sec: Optional[int] = Field(default=None, ge=1)

    @field_validator("max_new_jobs", "max_runtime_sec", mode="before")
    @classmethod
    def _reject_bool_ints(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Expected integer, got bool.")
        return value


class RunPipelineRequest(BaseModel):
    dry_run: bool = False
    profile: Optional[str] = None
    max_ai_filter: Optional[int] = Field(default=None, ge=0)
    max_tailor: Optional[int] = Field(default=None, ge=0)
    no_ai_filter: bool = False
    no_tailor: bool = False
    no_draft: bool = False

    @field_validator("max_ai_filter", "max_tailor", mode="before")
    @classmethod
    def _reject_bool_caps(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Expected integer, got bool.")
        return value


class MaintenanceRequest(BaseModel):
    task: str = "all"
    tasks: Optional[list[str]] = None
    dry_run: bool = False


class InitWorkspaceRequest(BaseModel):
    force: bool = False
    sync_from_resume: bool = False
    no_git_hooks: bool = False
    dry_run: bool = False


class QuickSettingsRequest(BaseModel):
    pipeline: Optional[dict[str, Any]] = None
    apply: Optional[dict[str, Any]] = None
    answer_drafting: Optional[dict[str, Any]] = None
    filters: Optional[dict[str, Any]] = None
    active_profile: Optional[str] = None
    min_resume_match_score: Optional[int] = Field(default=None, ge=1, le=10)
    min_llm_fit_score: Optional[int] = None

    @field_validator("min_llm_fit_score", mode="before")
    @classmethod
    def _reject_bool_llm_score(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("min_llm_fit_score must be an integer, not bool.")
        return value

    @field_validator("min_resume_match_score", mode="before")
    @classmethod
    def _reject_bool_resume_score(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("min_resume_match_score must be an integer, not bool.")
        return value


class BatchApplyRequest(BaseModel):
    limit: int = Field(default=5, ge=1, le=500)
    parallel_tabs: int = Field(default=3, ge=1, le=20)
    dry_run: bool = False

    @field_validator("limit", "parallel_tabs", mode="before")
    @classmethod
    def _reject_bool_ints(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Expected integer, got bool.")
        return value


class RestoreBackupRequest(BaseModel):
    filename: str


class SchedulerInstallRequest(BaseModel):
    time: Optional[str] = None
