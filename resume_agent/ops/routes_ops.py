"""FastAPI router for background Operations tasks, backups, digests, health checks, and scheduler."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable, Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field, field_validator
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db, ops_utils, resume_bank
from resume_agent.discovery import prefilter, prep_queue
from resume_agent.ops import daily_pipeline, init_workspace, setup_scheduler
from resume_agent.ops.session_logs import SessionLogStore
from resume_agent.ops.task_runner import (
    TaskAlreadyRunningError,
    TaskRunner,
    normalize_action,
)

_ALLOWED_SOURCE_MODES = frozenset({"all", "ats", "jobspy", "feeds", "aggregators"})
_MAINTENANCE_TASK_FLAGS = {
    "all": "--all",
    "check_links": "--check-links",
    "mark_ghosted": "--mark-ghosted",
    "cleanup": "--cleanup",
}
_MAINTENANCE_MULTI_TASK_FLAGS = {
    **_MAINTENANCE_TASK_FLAGS,
    "backup": "--backup",
}
_ALLOWED_MAINTENANCE_TASKS = frozenset(
    {"check_links", "mark_ghosted", "cleanup", "backup", "health_check"}
)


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
    min_resume_match_score: Optional[float] = None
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
            raise ValueError("min_resume_match_score must be a number, not bool.")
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


def _resolve_dir_against_root(raw_dir: Path | str, project_root: Path) -> Path:
    p = Path(raw_dir)
    return (project_root / p).resolve() if not p.is_absolute() else p.resolve()


def _mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).replace(microsecond=0).isoformat()


def _parse_max_jobs(raw: Optional[int | str]) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise HTTPException(status_code=422, detail="max_jobs must be a positive integer or 'all'.")
    if isinstance(raw, int):
        if raw < 1:
            raise HTTPException(status_code=422, detail="max_jobs must be >= 1.")
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in ("", "all"):
            return None
        try:
            parsed = int(cleaned)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid max_jobs {raw!r}; expected positive integer or 'all'.",
            ) from exc
        if parsed < 1:
            raise HTTPException(status_code=422, detail="max_jobs must be >= 1.")
        return parsed
    raise HTTPException(status_code=422, detail="max_jobs must be a positive integer or 'all'.")


def _verify_sqlite_integrity(db_file: Path) -> None:
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        raise HTTPException(status_code=422, detail=f"Invalid SQLite backup file: {exc}") from exc
    finally:
        conn.close()
    messages = [str(row[0]) for row in rows]
    if not messages or not all(msg.lower() == "ok" for msg in messages):
        raise HTTPException(
            status_code=422,
            detail=f"Backup integrity check failed: {'; '.join(messages) or 'unknown error'}",
        )


def create_ops_router(
    *,
    task_runner: TaskRunner,
    db_path: Path,
    project_root: Path,
    user_dir: Path,
    settings_path: Optional[Path],
    resolved_settings_cfg: Path,
    apply_config_path: Optional[Path],
    resolved_apply_cfg: Path,
    operations_path: Optional[Path],
    resolved_profile: Path,
    resolved_filters_cfg: Path,
    resolved_sources_cfg: Path,
    resolved_bank_dir: Path,
    resolved_tailored_dir: Path,
    resolved_queue_dir: Path,
    resolved_csv_path: Path,
    resolved_digest_dir_override: Optional[Path],
    resolved_backup_dir_override: Optional[Path],
    load_live_settings_fn: Callable[[], dict[str, Any]],
    scheduler_runner: Optional[Callable[..., Any]] = None,
    session_logs: Optional[SessionLogStore] = None,
) -> APIRouter:
    """Builds the Operations APIRouter wired to the dashboard's isolated paths and TaskRunner."""
    router = APIRouter(tags=["operations"])
    active_session_logs = session_logs if session_logs is not None else SessionLogStore()

    def _get_lock_path() -> Path:
        live_cfg = load_live_settings_fn()
        return _resolve_dir_against_root(live_cfg["pipeline"]["lockfile_path"], project_root)

    def _get_backup_dir() -> Path:
        if resolved_backup_dir_override is not None:
            return resolved_backup_dir_override
        live_cfg = load_live_settings_fn()
        return _resolve_dir_against_root(live_cfg["maintenance"]["backup_dir"], project_root)

    def _get_digest_dir() -> Path:
        if resolved_digest_dir_override is not None:
            return resolved_digest_dir_override
        live_cfg = load_live_settings_fn()
        return _resolve_dir_against_root(live_cfg["pipeline"]["digest_dir"], project_root)

    def _ensure_idle_and_unlocked(action: Optional[str] = None) -> Path:
        if action is not None:
            try:
                task_runner.check_conflict(action)
            except TaskAlreadyRunningError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif task_runner.is_running():
            raise HTTPException(
                status_code=409,
                detail="An operations background task is already running.",
            )
        lock_path = _get_lock_path()
        if not task_runner.is_running():
            lock = ops_utils.PipelineLock(lock_path)
            try:
                lock.acquire()
            except ops_utils.PipelineAlreadyRunningError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            finally:
                lock.release()
        return lock_path

    def _start_task(
        name: str,
        cmd: list[str],
        *,
        action: Optional[str] = None,
        lock_path: Path,
        label: Optional[str] = None,
        path: str = "",
    ) -> str:
        env_overrides: dict[str, str] = {}
        if user_dir != (PROJECT_ROOT / "user_data"):
            env_overrides["RESUME_AGENT_USER_DIR"] = str(user_dir)
        try:
            return task_runner.start(
                name,
                cmd,
                action=action,
                cwd=project_root,
                env=env_overrides or None,
                lock_path=lock_path,
                label=label or name,
                method="POST",
                path=path,
            )
        except TaskAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _append_pipeline_path_args(cmd: list[str]) -> None:
        cmd.extend(["--db-path", str(db_path)])
        cmd.extend(["--queue-dir", str(resolved_queue_dir)])
        cmd.extend(["--csv-path", str(resolved_csv_path)])
        if settings_path is not None:
            cmd.extend(["--settings-path", str(resolved_settings_cfg)])
        elif operations_path is not None:
            cmd.extend(["--operations-path", str(operations_path)])
        elif apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(resolved_apply_cfg)])
        if resolved_sources_cfg.is_file():
            cmd.extend(["--sources-path", str(resolved_sources_cfg)])
        if resolved_filters_cfg.is_file():
            cmd.extend(["--filters-path", str(resolved_filters_cfg)])
        if resolved_profile.is_file():
            cmd.extend(["--profile-path", str(resolved_profile)])
        if resolved_digest_dir_override is not None:
            cmd.extend(["--digest-dir", str(resolved_digest_dir_override)])

    @router.post("/api/ops/ai-filter")
    def ai_filter_endpoint(
        body: Optional[AiFilterRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else AiFilterRequest()
        cap = _parse_max_jobs(req.max_jobs)
        dry_run = bool(req.dry_run)

        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        effective_filters: Optional[Path] = (
            resolved_filters_cfg
            if resolved_filters_cfg.is_file()
            else (tpl_filters if tpl_filters.is_file() else None)
        )
        preferred_companies: list[str] = []
        if effective_filters is not None:
            _, effective_profile = prefilter.load_effective_filter_profile(
                effective_filters,
                db_path=db_path,
            )
            preferred_companies = list(effective_profile.get("preferred_companies") or [])

        passed_jobs = (
            db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=db_path)
            if db_path.exists()
            else []
        )
        effective_cap = len(passed_jobs) if cap is None else cap
        selected_jobs = daily_pipeline.select_jobs_for_tailoring(
            passed_jobs,
            preferred_companies,
            effective_cap,
            resume_bank_dir=resolved_bank_dir,
        )
        selected_ids = [int(job["id"]) for job in selected_jobs]

        if dry_run:
            return {
                "ok": True,
                "task_id": None,
                "queued_count": len(selected_ids),
                "dry_run": True,
                "message": f"Dry run: would AI-filter {len(selected_ids)} job(s).",
            }

        if not selected_ids:
            return {
                "ok": True,
                "task_id": None,
                "queued_count": 0,
                "dry_run": False,
                "message": "No PREFILTER_PASSED jobs available for AI filtering.",
            }

        lock_path = _ensure_idle_and_unlocked(action="ai-filter")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.tailoring.fit_scorer",
            "--max-jobs",
            str(cap if cap is not None else 0),
            "--db-path",
            str(db_path),
            "--queue-dir",
            str(resolved_queue_dir),
            "--output-dir",
            str(resolved_tailored_dir),
            "--resume-bank-dir",
            str(resolved_bank_dir),
        ]
        if settings_path is not None:
            cmd.extend(["--settings-path", str(resolved_settings_cfg)])
        elif operations_path is not None:
            cmd.extend(["--operations-path", str(operations_path)])
        if effective_filters is not None:
            cmd.extend(["--filters-path", str(effective_filters)])
        if resolved_profile.is_file():
            cmd.extend(["--profile-path", str(resolved_profile)])

        live_cfg = load_live_settings_fn()
        pipe_cfg = live_cfg.get("pipeline") or {}
        if pipe_cfg.get("fit_model"):
            cmd.extend(["--fit-model", str(pipe_cfg["fit_model"])])

        cap_label = str(cap) if cap is not None else "All"
        task_id = _start_task(
            "ai-filter",
            cmd,
            action="ai-filter",
            lock_path=lock_path,
            label=f"AI Filter ({cap_label})",
            path="/api/ops/ai-filter",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "queued_count": len(selected_ids),
            "dry_run": False,
            "message": f"Started AI filtering {len(selected_ids)} job(s).",
        }

    @router.post("/api/ops/run-agent")
    def run_agent_endpoint(
        body: Optional[RunAgentRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else RunAgentRequest()
        cap = _parse_max_jobs(req.max_jobs)
        dry_run = bool(req.dry_run)
        live_cfg = load_live_settings_fn()
        pipe_cfg = live_cfg.get("pipeline") or {}
        include_unfiltered = (
            bool(pipe_cfg.get("allow_tailor_without_ai_filter", False))
            if req.include_unfiltered is None
            else bool(req.include_unfiltered)
        )

        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        effective_filters: Optional[Path] = (
            resolved_filters_cfg
            if resolved_filters_cfg.is_file()
            else (tpl_filters if tpl_filters.is_file() else None)
        )
        preferred_companies: list[str] = []
        if effective_filters is not None:
            _, effective_profile = prefilter.load_effective_filter_profile(
                effective_filters,
                db_path=db_path,
            )
            preferred_companies = list(effective_profile.get("preferred_companies") or [])

        eligible_jobs: list[dict[str, Any]] = []
        if db_path.exists():
            eligible_jobs.extend(db.fetch_jobs_by_status("AI_FILTER_PASSED", db_path=db_path))
            if include_unfiltered:
                eligible_jobs.extend(db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=db_path))

        effective_cap = len(eligible_jobs) if cap is None else cap
        selected_jobs = daily_pipeline.select_jobs_for_tailoring(
            eligible_jobs,
            preferred_companies,
            effective_cap,
            resume_bank_dir=resolved_bank_dir,
        )
        selected_ids = [int(job["id"]) for job in selected_jobs]

        if dry_run:
            return {
                "ok": True,
                "task_id": None,
                "queued_count": len(selected_ids),
                "dry_run": True,
                "message": f"Dry run: would stage and tailor {len(selected_ids)} job(s).",
            }

        if not selected_ids:
            empty_msg = (
                "No AI_FILTER_PASSED or PREFILTER_PASSED jobs available for tailoring."
                if include_unfiltered
                else "No AI_FILTER_PASSED jobs available for tailoring."
            )
            return {
                "ok": True,
                "task_id": None,
                "queued_count": 0,
                "dry_run": False,
                "message": empty_msg,
            }

        lock_path = _ensure_idle_and_unlocked(action="tailor")
        filters_for_stage = effective_filters if effective_filters is not None else resolved_filters_cfg
        queued_count = prep_queue.stage_jobs_by_ids(
            selected_ids,
            db_path=db_path,
            queue_dir=resolved_queue_dir,
            filters_path=filters_for_stage,
            profile_path=resolved_profile if resolved_profile.is_file() else None,
        )

        cmd = [
            sys.executable,
            "-m",
            "resume_agent.tailoring.run_agent",
            "--skip-fit-prepass",
            "--queue-dir",
            str(resolved_queue_dir),
            "--db-path",
            str(db_path),
            "--output-dir",
            str(resolved_tailored_dir),
            "--resume-bank-dir",
            str(resolved_bank_dir),
        ]
        if settings_path is not None:
            cmd.extend(["--settings-path", str(resolved_settings_cfg)])
        elif operations_path is not None:
            cmd.extend(["--operations-path", str(operations_path)])

        if pipe_cfg.get("tailor_model"):
            cmd.extend(["--tailor-model", str(pipe_cfg["tailor_model"])])
        if pipe_cfg.get("tailor_fallback_model"):
            cmd.extend(["--tailor-fallback-model", str(pipe_cfg["tailor_fallback_model"])])

        cap_label = str(cap) if cap is not None else "All"
        task_id = _start_task(
            "run-agent",
            cmd,
            lock_path=lock_path,
            label=f"Batch Tailor ({cap_label})",
            path="/api/ops/run-agent",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "queued_count": queued_count,
            "dry_run": False,
            "message": f"Started tailoring {queued_count} job(s).",
        }

    @router.post("/api/ops/discover")
    def discover_endpoint(
        body: Optional[DiscoverRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else DiscoverRequest()
        mode = (req.source_mode or "all").strip().lower()
        if mode not in _ALLOWED_SOURCE_MODES:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid source_mode {req.source_mode!r}. Allowed: {sorted(_ALLOWED_SOURCE_MODES)}",
            )

        lock_path = _ensure_idle_and_unlocked(action="discover")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.daily_pipeline",
            "--discover-only",
            "--trigger",
            "dashboard",
        ]
        if mode == "ats":
            cmd.append("--ats-only")
        elif mode == "jobspy":
            cmd.append("--jobspy-only")
        elif mode == "feeds":
            cmd.append("--feeds-only")
        elif mode == "aggregators":
            cmd.append("--apis-only")
        if req.dry_run:
            cmd.append("--dry-run")
        if req.max_new_jobs is not None:
            cmd.extend(["--max-new-jobs", str(req.max_new_jobs)])
        if req.max_runtime_sec is not None:
            cmd.extend(["--max-runtime-sec", str(req.max_runtime_sec)])
        _append_pipeline_path_args(cmd)

        suffix = " (dry run)" if req.dry_run else ""
        task_id = _start_task(
            f"discover:{mode}",
            cmd,
            action="discover",
            lock_path=lock_path,
            label=f"Discover ({mode}){suffix}",
            path="/api/ops/discover",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "message": f"Started discovery ({mode}){suffix}.",
        }

    def _start_whole_pipeline(req: RunPipelineRequest, endpoint_path: str) -> dict[str, Any]:
        lock_path = _ensure_idle_and_unlocked(action="run-pipeline")

        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.daily_pipeline",
            "--trigger",
            "dashboard",
        ]
        if req.dry_run:
            cmd.append("--dry-run")
        if req.profile and req.profile.strip():
            cmd.extend(["--profile", req.profile.strip()])
        if req.max_ai_filter is not None:
            cmd.extend(["--max-ai-filter", str(req.max_ai_filter)])
        if req.max_tailor is not None:
            cmd.extend(["--max-tailor", str(req.max_tailor)])
        if req.no_ai_filter:
            cmd.append("--no-ai-filter")
        if req.no_tailor:
            cmd.append("--no-tailor")
        if req.no_draft:
            cmd.append("--no-draft")
        _append_pipeline_path_args(cmd)

        suffix = " (dry run)" if req.dry_run else ""
        task_id = _start_task(
            "run-pipeline",
            cmd,
            action="run-pipeline",
            lock_path=lock_path,
            label=f"Daily Pipeline{suffix}",
            path=endpoint_path,
        )
        return {
            "ok": True,
            "task_id": task_id,
            "message": f"Started daily pipeline{suffix}.",
        }

    @router.post("/api/ops/run-pipeline")
    def run_pipeline_endpoint(
        body: Optional[RunPipelineRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else RunPipelineRequest()
        return _start_whole_pipeline(req, "/api/ops/run-pipeline")

    @router.post("/api/ops/run-whole-pipeline")
    def run_whole_pipeline_endpoint(
        body: Optional[RunPipelineRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else RunPipelineRequest()
        return _start_whole_pipeline(req, "/api/ops/run-whole-pipeline")

    @router.post("/api/ops/init-workspace")
    def init_workspace_endpoint(
        body: Optional[InitWorkspaceRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else InitWorkspaceRequest()
        if req.dry_run:
            return {
                "ok": True,
                "task_id": None,
                "dry_run": True,
                "message": "Dry run: would initialize workspace.",
            }
        lock_path = _ensure_idle_and_unlocked(action="initialize")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.init_workspace",
            "--project-root",
            str(project_root),
            "--user-dir",
            str(user_dir),
        ]
        if req.force:
            cmd.append("--force")
        if req.sync_from_resume:
            cmd.append("--sync-from-resume")
        if req.no_git_hooks:
            cmd.append("--no-git-hooks")
        task_id = _start_task(
            "initialize",
            cmd,
            action="initialize",
            lock_path=lock_path,
            label="Initialize Workspace",
            path="/api/ops/init-workspace",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "message": "Started workspace initialization.",
        }

    @router.post("/api/ops/maintenance")
    def run_maintenance_endpoint(
        body: Optional[MaintenanceRequest] = Body(default=None),
    ) -> dict[str, Any]:
        if body is None:
            from resume_agent.ops import maintenance

            summary = maintenance.run_maintenance(
                db_path=db_path,
                settings_path=resolved_settings_cfg if settings_path is not None else None,
                operations_path=operations_path,
                apply_config_path=resolved_apply_cfg if apply_config_path is not None else None,
            )
            try:
                db.record_action_run("maintenance", "completed", db_path=db_path)
            except Exception:
                pass
            links = summary.get("links") or {}
            ghosted = summary.get("ghosted") or {}
            backup = summary.get("backup") or {}
            cleanup = summary.get("cleanup") or {}
            return {
                "ok": True,
                "timestamp": db.utc_now_iso(),
                "links_checked": int(links.get("checked", 0)),
                "links_closed": int(links.get("closed", 0)),
                "ghosted_count": int(ghosted.get("count", 0)),
                "pruned_rejected_text": int(summary.get("pruned_rejected_text", 0)),
                "backup_file": Path(backup["backup_path"]).name if backup.get("backup_path") else None,
                "cleanup": cleanup,
                "summary": summary,
            }

        if body.tasks is not None:
            cleaned_tasks = [str(t).strip().lower() for t in body.tasks if str(t).strip()]
            if not cleaned_tasks:
                raise HTTPException(status_code=422, detail="tasks list must not be empty.")
            invalid = [t for t in cleaned_tasks if t not in _ALLOWED_MAINTENANCE_TASKS]
            if invalid:
                raise HTTPException(
                    status_code=422,
                    detail=f"Invalid maintenance task(s) {invalid!r}. Allowed: {sorted(_ALLOWED_MAINTENANCE_TASKS)}",
                )
            lock_path = _ensure_idle_and_unlocked(action="maintenance")
            maint_flags = [_MAINTENANCE_MULTI_TASK_FLAGS[t] for t in cleaned_tasks if t in _MAINTENANCE_MULTI_TASK_FLAGS]
            if maint_flags:
                cmd = [
                    sys.executable,
                    "-m",
                    "resume_agent.ops.maintenance",
                    *maint_flags,
                    "--db-path",
                    str(db_path),
                ]
                if body.dry_run:
                    cmd.append("--dry-run")
                if settings_path is not None:
                    cmd.extend(["--settings-path", str(resolved_settings_cfg)])
                elif operations_path is not None:
                    cmd.extend(["--operations-path", str(operations_path)])
                elif apply_config_path is not None:
                    cmd.extend(["--apply-config-path", str(resolved_apply_cfg)])
            else:
                cmd = [
                    sys.executable,
                    "-m",
                    "resume_agent.ops.init_workspace",
                    "--check",
                    "--project-root",
                    str(project_root),
                    "--user-dir",
                    str(user_dir),
                ]
            task_label = ",".join(cleaned_tasks)
            suffix = " (dry run)" if body.dry_run else ""
            task_id = _start_task(
                f"maintenance:{task_label}",
                cmd,
                action="maintenance",
                lock_path=lock_path,
                label=f"Maintenance ({task_label}){suffix}",
                path="/api/ops/maintenance",
            )
            return {
                "ok": True,
                "task_id": task_id,
                "tasks": cleaned_tasks,
                "message": f"Started maintenance ({task_label}){suffix}.",
            }

        task_key = (body.task or "all").strip().lower()
        flag = _MAINTENANCE_TASK_FLAGS.get(task_key)
        if flag is None:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid maintenance task {body.task!r}. Allowed: {sorted(_MAINTENANCE_TASK_FLAGS)}",
            )

        lock_path = _ensure_idle_and_unlocked(action="maintenance")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.maintenance",
            flag,
            "--db-path",
            str(db_path),
        ]
        if body.dry_run:
            cmd.append("--dry-run")
        if settings_path is not None:
            cmd.extend(["--settings-path", str(resolved_settings_cfg)])
        elif operations_path is not None:
            cmd.extend(["--operations-path", str(operations_path)])
        elif apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(resolved_apply_cfg)])

        suffix = " (dry run)" if body.dry_run else ""
        task_id = _start_task(
            f"maintenance:{task_key}",
            cmd,
            action="maintenance",
            lock_path=lock_path,
            label=f"Maintenance ({task_key}){suffix}",
            path="/api/ops/maintenance",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "message": f"Started maintenance ({task_key}){suffix}.",
        }

    @router.post("/api/ops/batch-apply")
    def batch_apply_endpoint(
        body: Optional[BatchApplyRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else BatchApplyRequest()
        lock_path = _ensure_idle_and_unlocked(action="batch-apply")

        cmd = [
            sys.executable,
            "-m",
            "resume_agent.apply.apply_jobs",
            "--limit",
            str(req.limit),
            "--parallel-tabs",
            str(req.parallel_tabs),
            "--db-path",
            str(db_path),
            "--csv-path",
            str(resolved_csv_path),
        ]
        if req.dry_run:
            cmd.append("--dry-run")
        if resolved_profile.is_file():
            cmd.extend(["--profile-path", str(resolved_profile)])
        if settings_path is not None:
            cmd.extend(["--settings-path", str(resolved_settings_cfg)])
        elif apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(resolved_apply_cfg)])

        suffix = " (dry run)" if req.dry_run else ""
        task_id = _start_task(
            "batch-apply",
            cmd,
            action="batch-apply",
            lock_path=lock_path,
            label=f"Batch Apply ({req.limit}){suffix}",
            path="/api/ops/batch-apply",
        )
        return {
            "ok": True,
            "task_id": task_id,
            "message": f"Started batch apply (limit={req.limit}, parallel_tabs={req.parallel_tabs}){suffix}.",
        }

    @router.get("/api/ops/tasks/current")
    def get_current_task_endpoint() -> dict[str, Any]:
        status = task_runner.get_status()
        if "log_id" not in status:
            status["log_id"] = getattr(task_runner, "_log_id", None)
        return status

    @router.post("/api/ops/tasks/cancel")
    def cancel_current_task_endpoint() -> dict[str, Any]:
        cancelled = task_runner.cancel()
        return {
            "ok": True,
            "cancelled": cancelled,
            "message": "Active task cancelled." if cancelled else "No active task running.",
        }

    @router.post("/api/ops/tasks/{action}/cancel")
    def cancel_action_task_endpoint(action: str) -> dict[str, Any]:
        canonical = normalize_action(action)
        cancelled = task_runner.cancel(canonical)
        return {
            "ok": True,
            "cancelled": cancelled,
            "action": canonical,
            "message": (
                f"Task '{canonical}' cancelled."
                if cancelled
                else f"No active task running for '{canonical}'."
            ),
        }

    @router.patch("/api/ops/quick-settings")
    def quick_settings_endpoint(
        body: QuickSettingsRequest,
    ) -> dict[str, Any]:
        settings_updated = False
        filters_updated = False

        settings_data = load_live_settings_fn()
        if (
            body.pipeline is not None
            or body.apply is not None
            or body.answer_drafting is not None
        ):
            if body.pipeline is not None:
                pipe_dict = dict(settings_data.get("pipeline") or {})
                pipe_dict.update(body.pipeline)
                settings_data["pipeline"] = pipe_dict
            if body.apply is not None:
                apply_dict = dict(settings_data.get("apply") or {})
                apply_dict.update(body.apply)
                settings_data["apply"] = apply_dict
            if body.answer_drafting is not None:
                draft_dict = dict(settings_data.get("answer_drafting") or {})
                draft_dict.update(body.answer_drafting)
                settings_data["answer_drafting"] = draft_dict
            try:
                validated_settings = config_loader.validate_settings_data(
                    settings_data,
                    str(resolved_settings_cfg),
                )
            except config_loader.ConfigValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            resolved_settings_cfg.parent.mkdir(parents=True, exist_ok=True)
            resume_bank._atomic_write_text(
                resolved_settings_cfg,
                yaml.safe_dump(validated_settings, sort_keys=False, allow_unicode=True),
            )
            settings_data = validated_settings
            settings_updated = True

        tpl_filters = project_root / "templates" / "config" / "filters.example.yaml"
        filters_source = (
            resolved_filters_cfg
            if resolved_filters_cfg.is_file()
            else (tpl_filters if tpl_filters.is_file() else None)
        )
        filters_data: dict[str, Any] = (
            config_loader.load_filters(filters_source)
            if filters_source is not None
            else {"active_profile": "default", "profiles": {}}
        )
        filters_patch = body.filters if isinstance(body.filters, dict) else {}
        eff_active_profile = (
            body.active_profile
            if body.active_profile is not None
            else filters_patch.get("active_profile")
        )
        eff_min_resume = (
            body.min_resume_match_score
            if body.min_resume_match_score is not None
            else filters_patch.get("min_resume_match_score")
        )
        eff_min_llm = (
            body.min_llm_fit_score
            if body.min_llm_fit_score is not None
            else filters_patch.get("min_llm_fit_score")
        )
        if isinstance(eff_min_resume, bool):
            raise HTTPException(
                status_code=422,
                detail="min_resume_match_score must be a number, not bool.",
            )
        if isinstance(eff_min_llm, bool):
            raise HTTPException(
                status_code=422,
                detail="min_llm_fit_score must be an integer, not bool.",
            )
        if (
            eff_active_profile is not None
            or eff_min_resume is not None
            or eff_min_llm is not None
        ):
            if eff_active_profile is not None:
                filters_data["active_profile"] = str(eff_active_profile).strip()
            active_name = str(filters_data.get("active_profile") or "")
            profiles = filters_data.get("profiles") or {}
            if active_name not in profiles:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown filter profile '{active_name}'.",
                )
            if eff_min_resume is not None:
                profiles[active_name]["min_resume_match_score"] = float(eff_min_resume)
            if eff_min_llm is not None:
                profiles[active_name]["min_llm_fit_score"] = int(eff_min_llm)
            try:
                validated_filters = config_loader.validate_filters_data(
                    filters_data,
                    str(resolved_filters_cfg),
                )
            except config_loader.ConfigValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
            resume_bank._atomic_write_text(
                resolved_filters_cfg,
                yaml.safe_dump(validated_filters, sort_keys=False, allow_unicode=True),
            )
            filters_data = validated_filters
            filters_updated = True

        pipe_cfg = settings_data.get("pipeline") or {}
        workspace_ok = (
            resolved_profile.is_file()
            and resolved_filters_cfg.is_file()
            and resolved_sources_cfg.is_file()
            and resolved_settings_cfg.is_file()
        )
        summary = db.get_dashboard_summary(
            db_path=db_path,
            status_stale_days=int(pipe_cfg.get("status_stale_days", 3)),
            status_many_candidates_threshold=int(
                pipe_cfg.get("status_many_candidates_threshold", 20)
            ),
            allow_tailor_without_ai_filter=bool(
                pipe_cfg.get("allow_tailor_without_ai_filter", False)
            ),
            workspace_initialized=workspace_ok,
        )
        return {
            "ok": True,
            "settings_updated": settings_updated,
            "filters_updated": filters_updated,
            "settings": settings_data,
            "filters": filters_data,
            "summary": summary,
        }

    @router.get("/api/ops/tasks/history")
    def list_task_history_endpoint() -> dict[str, Any]:
        return {"logs": active_session_logs.list_entries()}

    @router.get("/api/ops/tasks/history/{log_id}")
    def get_task_history_entry_endpoint(log_id: str) -> dict[str, Any]:
        entry = active_session_logs.get_entry(log_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Session log '{log_id}' not found.")
        return entry

    @router.get("/api/ops/backups")
    def list_backups_endpoint() -> dict[str, Any]:
        target_backup_dir = _get_backup_dir()
        if not target_backup_dir.is_dir():
            return {"backups": []}

        backup_root = target_backup_dir.resolve()
        entries: list[tuple[Path, os.stat_result]] = []
        for candidate in target_backup_dir.glob("*.db"):
            try:
                resolved = candidate.resolve()
                if not resolved.is_relative_to(backup_root) or resolved == backup_root:
                    continue
                if not resolved.is_file():
                    continue
                st = resolved.stat()
            except OSError:
                continue
            entries.append((candidate, st))

        entries.sort(key=lambda item: (item[1].st_mtime, item[0].name), reverse=True)
        return {
            "backups": [
                {
                    "filename": p.name,
                    "size_bytes": int(st.st_size),
                    "modified_at": _mtime_iso(st.st_mtime),
                }
                for p, st in entries
            ]
        }

    @router.post("/api/ops/backups/restore")
    def restore_backup_endpoint(body: RestoreBackupRequest) -> dict[str, Any]:
        raw_name = (body.filename or "").strip()
        if not raw_name:
            raise HTTPException(status_code=400, detail="Backup filename must not be empty.")
        if (
            "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or raw_name in (".", "..")
            or Path(raw_name).name != raw_name
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid backup filename: must be a plain basename inside data/backups/.",
            )
        if not raw_name.lower().endswith(".db"):
            raise HTTPException(
                status_code=400,
                detail="Invalid backup filename: must end with '.db'.",
            )

        target_backup_dir = _get_backup_dir()
        backup_root = target_backup_dir.resolve()
        candidate = (backup_root / raw_name).resolve()
        if not candidate.is_relative_to(backup_root) or candidate == backup_root:
            raise HTTPException(
                status_code=403,
                detail="Access denied: backup path resolves outside backups directory.",
            )
        if not candidate.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Backup file '{raw_name}' not found.",
            )

        _ensure_idle_and_unlocked()
        _verify_sqlite_integrity(candidate)

        safety_backup_name = ""
        if db_path.exists():
            live_cfg = load_live_settings_fn()
            configured_keep = int(live_cfg["maintenance"]["backup_keep_count"])
            existing_db_count = (
                sum(1 for p in target_backup_dir.glob("*.db") if p.is_file())
                if target_backup_dir.is_dir()
                else 0
            )
            safety_path = ops_utils.backup_database(
                db_path,
                target_backup_dir,
                keep_count=max(configured_keep + 1, existing_db_count + 2),
            )
            safety_backup_name = safety_path.name

        db_path.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(f"file:{candidate}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(str(db_path))
        try:
            src_conn.backup(dst_conn)
            try:
                dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        finally:
            dst_conn.close()
            src_conn.close()

        return {
            "ok": True,
            "restored": candidate.name,
            "safety_backup": safety_backup_name,
        }

    @router.get("/api/ops/digests")
    def list_digests_endpoint() -> dict[str, Any]:
        target_digest_dir = _get_digest_dir()
        if not target_digest_dir.is_dir():
            return {"digests": []}

        digest_root = target_digest_dir.resolve()
        candidates: list[tuple[Path, float]] = []
        for item in target_digest_dir.glob("*.md"):
            try:
                resolved = item.resolve()
                if not resolved.is_relative_to(digest_root) or resolved == digest_root:
                    continue
                if not resolved.is_file():
                    continue
                mtime = item.lstat().st_mtime
            except OSError:
                continue
            candidates.append((item, mtime))

        candidates.sort(key=lambda entry: (entry[1], entry[0].name), reverse=True)
        return {
            "digests": [
                {"filename": p.name, "date": p.stem}
                for p, _ in candidates
            ]
        }

    @router.get("/api/ops/health-check")
    def health_check_endpoint() -> dict[str, Any]:
        report = init_workspace.run_check(
            project_root=project_root,
            user_dir=user_dir,
        )
        missing = list(report.get("missing_files") or [])
        bank_error = report.get("bank_error")
        if missing:
            files_status = "error"
            files_detail = f"Missing {len(missing)} required file(s): {', '.join(Path(m).name for m in missing[:5])}"
        elif bank_error:
            files_status = "error"
            files_detail = f"Resume bank error: {bank_error}"
        else:
            files_status = "ok"
            files_detail = f"All required files present in {report['user_dir']}"

        fill_me = list(report.get("fill_me_fields") or [])
        if fill_me:
            placeholder_status = "warn"
            placeholder_detail = f"{len(fill_me)} FILL_ME field(s): {', '.join(fill_me[:5])}"
        else:
            placeholder_status = "ok"
            placeholder_detail = "No FILL_ME placeholders remaining"

        checks = [
            {
                "name": "python",
                "status": "ok" if report.get("python_ok") else "error",
                "detail": f"Python {report.get('python_version')} ({sys.executable})",
            },
            {
                "name": "pdflatex",
                "status": "ok" if report.get("pdflatex_path") else "error",
                "detail": report.get("pdflatex_path") or "pdflatex not found in PATH or MiKTeX",
            },
            {
                "name": "agy_cli",
                "status": "ok" if report.get("agy_path") else "error",
                "detail": report.get("agy_path") or "agy CLI executable not found",
            },
            {
                "name": "patchright",
                "status": "ok" if report.get("patchright_ok") else "error",
                "detail": "Patchright installed" if report.get("patchright_ok") else "Patchright package not installed",
            },
            {
                "name": "key_files",
                "status": files_status,
                "detail": files_detail,
            },
            {
                "name": "placeholders",
                "status": placeholder_status,
                "detail": placeholder_detail,
            },
        ]
        return {
            "ok": bool(report.get("ok")),
            "checks": checks,
        }

    def _run_scheduler(action: str, time_override: Optional[str] = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "action": action,
            "time_override": time_override,
            "batch_path": project_root / "run_pipeline.bat",
        }
        if settings_path is not None:
            kwargs["settings_path"] = resolved_settings_cfg
        elif operations_path is not None:
            kwargs["operations_path"] = operations_path
        if scheduler_runner is not None:
            kwargs["runner"] = scheduler_runner

        try:
            res = setup_scheduler.run_scheduler_action(**kwargs)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (FileNotFoundError, OSError) as exc:
            return {
                "ok": False,
                "installed": False,
                "action": action,
                "returncode": 1,
                "stdout": "",
                "stderr": str(exc),
                "message": f"Scheduler command unavailable: {exc}",
            }

        rc = int(res.get("returncode", 1))
        return {
            "ok": rc == 0,
            "installed": (rc == 0) if action in ("status", "install") else False,
            "action": action,
            "task_name": res.get("task_name"),
            "run_time": res.get("run_time"),
            "command_str": res.get("command_str"),
            "returncode": rc,
            "stdout": res.get("stdout", ""),
            "stderr": res.get("stderr", ""),
        }

    @router.get("/api/ops/scheduler/status")
    def scheduler_status_endpoint() -> dict[str, Any]:
        res = _run_scheduler("status")
        # For status checks, the endpoint succeeded even if the task is not yet installed.
        res["ok"] = True
        return res

    @router.post("/api/ops/scheduler/install")
    def scheduler_install_endpoint(
        body: Optional[SchedulerInstallRequest] = Body(default=None),
    ) -> dict[str, Any]:
        time_override = body.time if body is not None else None
        return _run_scheduler("install", time_override=time_override)

    @router.post("/api/ops/scheduler/uninstall")
    def scheduler_uninstall_endpoint() -> dict[str, Any]:
        return _run_scheduler("uninstall")

    return router
