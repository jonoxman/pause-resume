"""FastAPI router for Operations background task launching, status, cancellation, and history."""

from __future__ import annotations

from pathlib import Path
import logging
import sqlite3
import sys
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException

from resume_agent import PROJECT_ROOT
from resume_agent.core import db
from resume_agent.core.models import TasksCurrentPayload
from resume_agent.discovery import prefilter, prep_queue
from resume_agent.ops import daily_pipeline
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import (
    AiFilterRequest,
    BatchApplyRequest,
    DiscoverRequest,
    InitWorkspaceRequest,
    MaintenanceRequest,
    RunAgentRequest,
    RunPipelineRequest,
)
from resume_agent.ops.task_runner import (
    TASK_CONFLICTS,
    TaskAlreadyRunningError,
    normalize_action,
)

logger = logging.getLogger(__name__)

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

BACKEND_TO_TILE_ACTION: dict[str, str] = {
    "initialize": "initialize",
    "init-workspace": "initialize",
    "discover": "discover",
    "prefilter": "refilter",
    "refilter": "refilter",
    "ai-filter": "ai-filter",
    "ai_filter": "ai-filter",
    "run-agent": "tailor",
    "tailor": "tailor",
    "batch-apply": "batch-apply",
    "maintenance": "maintenance",
    "run-pipeline": "run-pipeline",
    "run-whole-pipeline": "run-pipeline",
}


def _parse_max_jobs(raw_value: Any) -> Optional[int]:
    if raw_value is None:
        return None
    if isinstance(raw_value, bool):
        raise HTTPException(
            status_code=422,
            detail="max_jobs must be a positive integer or 'all', not bool.",
        )
    if isinstance(raw_value, int):
        if raw_value < 1:
            raise HTTPException(status_code=422, detail="max_jobs must be >= 1.")
        return raw_value
    if isinstance(raw_value, str):
        cleaned = raw_value.strip().lower()
        if cleaned == "all":
            return None
        try:
            parsed = int(cleaned)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid max_jobs value {raw_value!r}: expected positive integer or 'all'.",
            ) from exc
        if parsed < 1:
            raise HTTPException(status_code=422, detail="max_jobs must be >= 1.")
        return parsed
    raise HTTPException(status_code=422, detail="max_jobs must be a positive integer or 'all'.")


def create_ops_tasks_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/ops/* task execution, status, cancellation, and history."""
    router = APIRouter(tags=["operations"])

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
        if ctx.resolved_user_dir != (PROJECT_ROOT / "user_data"):
            env_overrides["RESUME_AGENT_USER_DIR"] = str(ctx.resolved_user_dir)
        try:
            return ctx.task_runner.start(
                name,
                cmd,
                action=action,
                cwd=ctx.project_root,
                env=env_overrides or None,
                lock_path=lock_path,
                label=label or name,
                method="POST",
                path=path,
            )
        except TaskAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _append_pipeline_path_args(cmd: list[str]) -> None:
        cmd.extend(["--db-path", str(ctx.db_path)])
        cmd.extend(["--queue-dir", str(ctx.resolved_queue_dir)])
        cmd.extend(["--csv-path", str(ctx.resolved_csv_path)])
        if ctx.settings_path is not None:
            cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
        elif ctx.operations_path is not None:
            cmd.extend(["--operations-path", str(ctx.operations_path)])
        elif ctx.apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(ctx.resolved_apply_cfg)])
        if ctx.resolved_sources_cfg.is_file():
            cmd.extend(["--sources-path", str(ctx.resolved_sources_cfg)])
        if ctx.resolved_filters_cfg.is_file():
            cmd.extend(["--filters-path", str(ctx.resolved_filters_cfg)])
        if ctx.resolved_profile.is_file():
            cmd.extend(["--profile-path", str(ctx.resolved_profile)])
        if ctx.resolved_digest_dir_override is not None:
            cmd.extend(["--digest-dir", str(ctx.resolved_digest_dir_override)])

    @router.post("/api/ops/ai-filter")
    def ai_filter_endpoint(
        body: Optional[AiFilterRequest] = Body(default=None),
    ) -> dict[str, Any]:
        req = body if body is not None else AiFilterRequest()
        cap = _parse_max_jobs(req.max_jobs)
        dry_run = bool(req.dry_run)

        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        effective_filters: Optional[Path] = (
            ctx.resolved_filters_cfg
            if ctx.resolved_filters_cfg.is_file()
            else (tpl_filters if tpl_filters.is_file() else None)
        )
        preferred_companies: list[str] = []
        if effective_filters is not None:
            _, effective_profile = prefilter.load_effective_filter_profile(
                effective_filters,
                db_path=ctx.db_path,
            )
            preferred_companies = list(effective_profile.get("preferred_companies") or [])

        passed_jobs = (
            db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=ctx.db_path)
            if ctx.db_path.exists()
            else []
        )
        effective_cap = len(passed_jobs) if cap is None else cap
        selected_jobs = daily_pipeline.select_jobs_for_tailoring(
            passed_jobs,
            preferred_companies,
            effective_cap,
            resume_bank_dir=ctx.resolved_bank_dir,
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

        lock_path = ctx.ensure_idle_and_unlocked(action="ai-filter")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.tailoring.fit_scorer",
            "--max-jobs",
            str(cap if cap is not None else 0),
            "--db-path",
            str(ctx.db_path),
            "--queue-dir",
            str(ctx.resolved_queue_dir),
            "--output-dir",
            str(ctx.resolved_tailored_dir),
            "--resume-bank-dir",
            str(ctx.resolved_bank_dir),
        ]
        if ctx.settings_path is not None:
            cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
        elif ctx.operations_path is not None:
            cmd.extend(["--operations-path", str(ctx.operations_path)])
        if effective_filters is not None:
            cmd.extend(["--filters-path", str(effective_filters)])
        if ctx.resolved_profile.is_file():
            cmd.extend(["--profile-path", str(ctx.resolved_profile)])

        live_cfg = ctx.load_live_settings()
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
        live_cfg = ctx.load_live_settings()
        pipe_cfg = live_cfg.get("pipeline") or {}
        include_unfiltered = (
            bool(pipe_cfg.get("allow_tailor_without_ai_filter", False))
            if req.include_unfiltered is None
            else bool(req.include_unfiltered)
        )

        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        effective_filters: Optional[Path] = (
            ctx.resolved_filters_cfg
            if ctx.resolved_filters_cfg.is_file()
            else (tpl_filters if tpl_filters.is_file() else None)
        )
        preferred_companies: list[str] = []
        if effective_filters is not None:
            _, effective_profile = prefilter.load_effective_filter_profile(
                effective_filters,
                db_path=ctx.db_path,
            )
            preferred_companies = list(effective_profile.get("preferred_companies") or [])

        eligible_jobs: list[dict[str, Any]] = []
        if ctx.db_path.exists():
            eligible_jobs.extend(db.fetch_jobs_by_status("AI_FILTER_PASSED", db_path=ctx.db_path))
            if include_unfiltered:
                eligible_jobs.extend(db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=ctx.db_path))

        effective_cap = len(eligible_jobs) if cap is None else cap
        selected_jobs = daily_pipeline.select_jobs_for_tailoring(
            eligible_jobs,
            preferred_companies,
            effective_cap,
            resume_bank_dir=ctx.resolved_bank_dir,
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

        lock_path = ctx.ensure_idle_and_unlocked(action="tailor")
        filters_for_stage = effective_filters if effective_filters is not None else ctx.resolved_filters_cfg
        queued_count = prep_queue.stage_jobs_by_ids(
            selected_ids,
            db_path=ctx.db_path,
            queue_dir=ctx.resolved_queue_dir,
            filters_path=filters_for_stage,
            profile_path=ctx.resolved_profile if ctx.resolved_profile.is_file() else None,
        )

        cmd = [
            sys.executable,
            "-m",
            "resume_agent.tailoring.run_agent",
            "--skip-fit-prepass",
            "--queue-dir",
            str(ctx.resolved_queue_dir),
            "--db-path",
            str(ctx.db_path),
            "--output-dir",
            str(ctx.resolved_tailored_dir),
            "--resume-bank-dir",
            str(ctx.resolved_bank_dir),
        ]
        if ctx.settings_path is not None:
            cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
        elif ctx.operations_path is not None:
            cmd.extend(["--operations-path", str(ctx.operations_path)])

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

        lock_path = ctx.ensure_idle_and_unlocked(action="discover")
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
        lock_path = ctx.ensure_idle_and_unlocked(action="run-pipeline")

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
        lock_path = ctx.ensure_idle_and_unlocked(action="initialize")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.init_workspace",
            "--project-root",
            str(ctx.project_root),
            "--user-dir",
            str(ctx.resolved_user_dir),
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
                db_path=ctx.db_path,
                settings_path=ctx.resolved_settings_cfg if ctx.settings_path is not None else None,
                operations_path=ctx.operations_path,
                apply_config_path=ctx.resolved_apply_cfg if ctx.apply_config_path is not None else None,
            )
            try:
                db.record_action_run("maintenance", "completed", db_path=ctx.db_path)
            except sqlite3.Error as exc:
                logger.warning("Failed to record maintenance action run: %s", exc)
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
            lock_path = ctx.ensure_idle_and_unlocked(action="maintenance")
            maint_flags = [
                _MAINTENANCE_MULTI_TASK_FLAGS[t]
                for t in cleaned_tasks
                if t in _MAINTENANCE_MULTI_TASK_FLAGS
            ]
            if maint_flags:
                cmd = [
                    sys.executable,
                    "-m",
                    "resume_agent.ops.maintenance",
                    *maint_flags,
                    "--db-path",
                    str(ctx.db_path),
                ]
                if body.dry_run:
                    cmd.append("--dry-run")
                if ctx.settings_path is not None:
                    cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
                elif ctx.operations_path is not None:
                    cmd.extend(["--operations-path", str(ctx.operations_path)])
                elif ctx.apply_config_path is not None:
                    cmd.extend(["--apply-config-path", str(ctx.resolved_apply_cfg)])
            else:
                cmd = [
                    sys.executable,
                    "-m",
                    "resume_agent.ops.init_workspace",
                    "--check",
                    "--project-root",
                    str(ctx.project_root),
                    "--user-dir",
                    str(ctx.resolved_user_dir),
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

        lock_path = ctx.ensure_idle_and_unlocked(action="maintenance")
        cmd = [
            sys.executable,
            "-m",
            "resume_agent.ops.maintenance",
            flag,
            "--db-path",
            str(ctx.db_path),
        ]
        if body.dry_run:
            cmd.append("--dry-run")
        if ctx.settings_path is not None:
            cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
        elif ctx.operations_path is not None:
            cmd.extend(["--operations-path", str(ctx.operations_path)])
        elif ctx.apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(ctx.resolved_apply_cfg)])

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
        lock_path = ctx.ensure_idle_and_unlocked(action="batch-apply")

        cmd = [
            sys.executable,
            "-m",
            "resume_agent.apply.apply_jobs",
            "--limit",
            str(req.limit),
            "--parallel-tabs",
            str(req.parallel_tabs),
            "--db-path",
            str(ctx.db_path),
            "--csv-path",
            str(ctx.resolved_csv_path),
        ]
        if req.dry_run:
            cmd.append("--dry-run")
        if ctx.resolved_profile.is_file():
            cmd.extend(["--profile-path", str(ctx.resolved_profile)])
        if ctx.settings_path is not None:
            cmd.extend(["--settings-path", str(ctx.resolved_settings_cfg)])
        elif ctx.apply_config_path is not None:
            cmd.extend(["--apply-config-path", str(ctx.resolved_apply_cfg)])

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
    def get_current_task_endpoint() -> TasksCurrentPayload:
        status = ctx.task_runner.get_status()
        if "log_id" not in status:
            status["log_id"] = getattr(ctx.task_runner, "_log_id", None)
        status["task_conflicts"] = {k: sorted(v) for k, v in TASK_CONFLICTS.items()}
        status["backend_to_tile_action"] = dict(BACKEND_TO_TILE_ACTION)
        return status

    @router.post("/api/ops/tasks/cancel")
    def cancel_current_task_endpoint() -> dict[str, Any]:
        cancelled = ctx.task_runner.cancel()
        return {
            "ok": True,
            "cancelled": cancelled,
            "message": "Active task cancelled." if cancelled else "No active task running.",
        }

    @router.post("/api/ops/tasks/{action}/cancel")
    def cancel_action_task_endpoint(action: str) -> dict[str, Any]:
        canonical = normalize_action(action)
        cancelled = ctx.task_runner.cancel(canonical)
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

    @router.get("/api/ops/tasks/history")
    def list_task_history_endpoint() -> dict[str, Any]:
        return {"logs": ctx.session_logs.list_entries()}

    @router.get("/api/ops/tasks/history/{log_id}")
    def get_task_history_entry_endpoint(log_id: str) -> dict[str, Any]:
        entry = ctx.session_logs.get_entry(log_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Session log '{log_id}' not found.")
        return entry

    return router
