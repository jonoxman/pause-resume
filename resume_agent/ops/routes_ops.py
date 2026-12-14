"""Compatibility wrapper combining Operations tasks and admin routers."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter

from resume_agent.ops import routes_ops_admin, routes_ops_tasks
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.session_logs import SessionLogStore
from resume_agent.ops.task_runner import TaskRunner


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
    ctx: Optional[DashboardContext] = None,
) -> APIRouter:
    """Builds the Operations APIRouter (compatibility wrapper around tasks & admin routers)."""
    active_ctx = ctx
    if active_ctx is None:
        active_session_logs = session_logs if session_logs is not None else SessionLogStore()
        active_ctx = DashboardContext(
            db_path=db_path,
            settings_path=settings_path,
            resolved_settings_cfg=resolved_settings_cfg,
            apply_config_path=apply_config_path,
            resolved_apply_cfg=resolved_apply_cfg,
            operations_path=operations_path,
            profile_path=resolved_profile if resolved_profile.is_file() else None,
            resolved_profile=resolved_profile,
            resolved_filters_cfg=resolved_filters_cfg,
            resolved_sources_cfg=resolved_sources_cfg,
            resolved_bank_dir=resolved_bank_dir,
            resolved_tailored_dir=resolved_tailored_dir,
            resolved_queue_dir=resolved_queue_dir,
            resolved_csv_path=resolved_csv_path,
            csv_path_override=resolved_csv_path,
            resolved_user_dir=user_dir,
            resolved_jobs_file=user_dir / "jobs.txt",
            resolved_prompts_dir=(project_root / "data" / "prompts").resolve(),
            resolved_digest_dir_override=resolved_digest_dir_override,
            resolved_backup_dir_override=resolved_backup_dir_override,
            project_root=project_root,
            task_runner=task_runner,
            session_logs=active_session_logs,
            load_live_settings_fn=load_live_settings_fn,
            scheduler_runner=scheduler_runner,
        )

    router = APIRouter(tags=["operations"])
    router.include_router(routes_ops_tasks.create_ops_tasks_router(active_ctx))
    router.include_router(routes_ops_admin.create_ops_admin_router(active_ctx))
    return router
