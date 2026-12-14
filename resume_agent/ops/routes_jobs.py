"""FastAPI router for Home, Summary, Analytics, and Jobs endpoints."""

from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse

from resume_agent.core import config_loader, db
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import (
    JobIntakeRequest,
    LaunchApplyRequest,
    LifecycleUpdateRequest,
    RefilterJobsRequest,
    StatusUpdateRequest,
    TailorJobRequest,
)
from resume_agent.tailoring import build_resume

ALLOWED_DASHBOARD_STATUSES = frozenset(
    {
        "READY_FOR_REVIEW",
        "SUBMITTED",
        "CLOSED_OR_SKIPPED",
        "FAILED",
    }
)
ALLOWED_LIFECYCLE_STATUSES = frozenset(
    {
        "TAILORED",
        "READY_FOR_REVIEW",
        "SUBMITTED",
        "SCREENING",
        "INTERVIEWING",
        "OFFER",
        "REJECTED",
        "GHOSTED",
        "CLOSED_OR_SKIPPED",
        "FAILED",
    }
)


def format_launch_command(job_id: int, enable_custom_ai: bool) -> str:
    """Formats the display command for launching 05_apply.bat for a job."""
    cmd = f"05_apply.bat --job-id {job_id}"
    if enable_custom_ai:
        cmd += " --enable-custom-ai"
    return cmd


def _should_enable_custom_ai(job: dict[str, Any], apply_config: dict[str, Any]) -> bool:
    custom_cfg = apply_config.get("custom_site_assist")
    if not isinstance(custom_cfg, dict) or custom_cfg.get("enabled") is not True:
        return False
    if job.get("requires_login"):
        return False
    allowed = {
        str(a).strip().lower()
        for a in (custom_cfg.get("allowed_ats_types") or [])
        if str(a).strip()
    }
    job_ats = str(job.get("ats_type") or "").strip().lower()
    return job_ats in allowed


def create_jobs_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/home, /api/summary, /api/analytics, and /api/jobs/*."""
    router = APIRouter()

    @router.get("/api/home")
    def get_home_markdown() -> dict[str, str]:
        home_path = ctx.project_root / "docs" / "dashboard_home.md"
        if not home_path.is_file():
            return {
                "content": (
                    "# Welcome to Resume Agent\n\n"
                    "No homepage guide was found at `docs/dashboard_home.md`."
                )
            }
        return {"content": home_path.read_text(encoding="utf-8")}

    @router.get("/api/summary")
    def get_summary() -> dict[str, Any]:
        live_cfg = ctx.load_live_settings()
        pipe_cfg = live_cfg.get("pipeline") or {}
        workspace_ok = (
            ctx.resolved_profile.is_file()
            and ctx.resolved_filters_cfg.is_file()
            and ctx.resolved_sources_cfg.is_file()
            and ctx.resolved_settings_cfg.is_file()
        )
        return db.get_dashboard_summary(
            db_path=ctx.db_path,
            status_stale_days=int(pipe_cfg.get("status_stale_days", 3)),
            status_many_candidates_threshold=int(
                pipe_cfg.get("status_many_candidates_threshold", 20)
            ),
            allow_tailor_without_ai_filter=bool(
                pipe_cfg.get("allow_tailor_without_ai_filter", False)
            ),
            workspace_initialized=workspace_ok,
        )

    @router.get("/api/jobs")
    def list_jobs(
        status: Optional[str] = None,
        ats_type: Optional[str] = None,
        min_fit: Optional[int] = Query(default=None),
        requires_login: Optional[bool] = Query(default=None),
        q: Optional[str] = None,
        sort: str = "fit_desc",
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        clean_status = status.strip() if status and status.strip() else None
        clean_ats = ats_type.strip() if ats_type and ats_type.strip() else None
        clean_search = q.strip() if q and q.strip() else None
        try:
            result = db.query_jobs(
                status=clean_status,
                ats_type=clean_ats,
                min_fit=min_fit,
                requires_login=requires_login,
                search=clean_search,
                sort_by=sort,
                limit=limit,
                offset=offset,
                db_path=ctx.db_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        for item in result.get("items", []):
            item["has_pdf"] = ctx.has_valid_pdf(item)
        return result

    @router.get("/api/jobs/{job_id}")
    def get_job_detail(job_id: int) -> dict[str, Any]:
        detail = db.get_job_detail(job_id, db_path=ctx.db_path)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = ctx.has_valid_pdf(detail)
        return detail

    @router.post("/api/jobs/{job_id}/status")
    def update_job_status_endpoint(job_id: int, body: StatusUpdateRequest) -> dict[str, Any]:
        target_status = (body.status or "").strip()
        if target_status not in ALLOWED_DASHBOARD_STATUSES:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Invalid status '{target_status}'. "
                    f"Allowed: {sorted(ALLOWED_DASHBOARD_STATUSES)}"
                ),
            )
        try:
            db.record_apply_outcome(
                job_id,
                target_status,
                note=body.note,
                db_path=ctx.db_path,
                csv_path=ctx.csv_path_override,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        detail = db.get_job_detail(job_id, db_path=ctx.db_path)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = ctx.has_valid_pdf(detail)
        return detail

    @router.post("/api/jobs/{job_id}/lifecycle")
    def update_job_lifecycle_endpoint(job_id: int, body: LifecycleUpdateRequest) -> dict[str, Any]:
        target_status: Optional[str] = None
        if body.status is not None:
            target_status = body.status.strip()
            if target_status not in ALLOWED_LIFECYCLE_STATUSES:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Invalid lifecycle status '{target_status}'. "
                        f"Allowed: {sorted(ALLOWED_LIFECYCLE_STATUSES)}"
                    ),
                )
        try:
            detail = db.update_job_lifecycle(
                job_id,
                status=target_status,
                follow_up_at=body.follow_up_at,
                interview_stage=body.interview_stage,
                outcome_notes=body.outcome_notes,
                note=body.note,
                db_path=ctx.db_path,
                csv_path=ctx.csv_path_override,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        detail["has_pdf"] = ctx.has_valid_pdf(detail)
        return detail

    @router.get("/api/analytics")
    def get_analytics_endpoint() -> dict[str, Any]:
        return db.get_funnel_analytics(db_path=ctx.db_path)

    @router.post("/api/jobs/refilter")
    def refilter_jobs_endpoint(
        body: Optional[RefilterJobsRequest] = Body(default=None),
    ) -> dict[str, Any]:
        from resume_agent.discovery import prefilter, prep_queue

        profile_override = (
            body.profile.strip() if body and body.profile and body.profile.strip() else None
        )
        max_jobs_override = (
            body.max_jobs
            if body is not None and body.max_jobs is not None
            else int(ctx.load_live_settings()["pipeline"].get("prefilter_batch_size", 0))
        )
        try:
            stats = prefilter.run_prefilter(
                db_path=ctx.db_path,
                filters_path=ctx.resolved_filters_cfg,
                profile_override=profile_override,
                recheck=True,
                max_jobs=max_jobs_override,
                resume_bank_dir=ctx.resolved_bank_dir,
                profile_path=ctx.resolved_profile,
                settings_path=ctx.resolved_settings_cfg if ctx.settings_path is not None else None,
            )
            staged = prep_queue.stage_passed_jobs(
                db_path=ctx.db_path,
                queue_dir=ctx.resolved_queue_dir,
                filters_path=ctx.resolved_filters_cfg,
                profile_override=profile_override,
            )
            db.export_summary_csv(csv_path=ctx.resolved_csv_path, db_path=ctx.db_path)
            try:
                from resume_agent.ops.notifications import clear_notification

                clear_notification(ctx.db_path, "profile_outdated")
            except ImportError:
                pass
        except (config_loader.ConfigValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {
            "evaluated": int(stats.get("evaluated", 0)),
            "passed": int(stats.get("passed", 0)),
            "rejected": int(stats.get("rejected", 0)),
            "unchanged": int(stats.get("unchanged", 0)),
            "staged": int(staged),
        }

    @router.post("/api/jobs/intake")
    def intake_jobs(body: JobIntakeRequest) -> dict[str, Any]:
        raw_input = (body.input_text or "").strip()
        if not raw_input:
            raise HTTPException(status_code=422, detail="input_text must be non-empty.")

        from resume_agent.discovery import prep_queue

        profile_override = body.profile.strip() if body.profile and body.profile.strip() else None
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_jobs_file = Path(tmp_dir) / "jobs.txt"
                tmp_jobs_file.write_text(raw_input, encoding="utf-8")
                stats = prep_queue.run_prep_queue(
                    jobs_file=tmp_jobs_file,
                    db_path=ctx.db_path,
                    queue_dir=ctx.resolved_queue_dir,
                    filters_path=ctx.resolved_filters_cfg,
                    csv_path=ctx.resolved_csv_path,
                    profile_override=profile_override,
                )
        except (config_loader.ConfigValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {
            "ingested": int(stats.get("inserted", 0)),
            "inserted": int(stats.get("inserted", 0)),
            "passed": int(stats.get("passed", 0)),
            "rejected": int(stats.get("rejected", 0)),
            "duplicates": int(stats.get("duplicates", 0)),
            "fetch_failed": int(stats.get("fetch_failed", 0)),
            "staged": int(stats.get("staged", 0)),
        }

    @router.get("/api/jobs/{job_id}/pdf")
    def get_job_pdf(job_id: int) -> FileResponse:
        job = db.get_job(job_id, db_path=ctx.db_path)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        raw = (job.get("tailored_pdf_path") or "").strip()
        if not raw:
            raise HTTPException(status_code=404, detail="No tailored PDF recorded for this job.")

        resolved, in_jail, exists = ctx.resolve_job_pdf_path(job)
        if not in_jail:
            raise HTTPException(
                status_code=403,
                detail="Access denied: tailored PDF path resolves outside tailored_resumes/.",
            )
        if not exists or resolved is None:
            raise HTTPException(status_code=404, detail="Tailored PDF file not found on disk.")

        return FileResponse(
            path=resolved,
            media_type="application/pdf",
            content_disposition_type="inline",
            filename=resolved.name,
        )

    @router.post("/api/jobs/{job_id}/tailor")
    def tailor_single_job_endpoint(
        job_id: int,
        body: Optional[TailorJobRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=ctx.db_path)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        confirm_submitted = bool(body.confirm_submitted) if body is not None else False
        submitted_statuses = {
            "SUBMITTED",
            "SCREENING",
            "INTERVIEWING",
            "OFFER",
            "REJECTED",
            "GHOSTED",
        }
        if not confirm_submitted and (
            bool((job.get("applied_at") or "").strip())
            or str(job.get("status") or "").upper() in submitted_statuses
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        f"Job #{job_id} is already marked as {job.get('status')}. "
                        "Confirm regeneration to reset status to TAILORED."
                    ),
                    "requires_confirmation": True,
                    "current_status": job.get("status"),
                },
            )

        from resume_agent.core.llm_client import LLMClientError
        from resume_agent.tailoring import run_agent

        compile_fn = (
            (
                lambda tex: build_resume.compile_tex_source(
                    tex,
                    work_dir_parent=ctx.resolved_tailored_dir,
                    pdflatex_exe=ctx.pdflatex_exe,
                )
            )
            if ctx.pdflatex_exe is not None
            else None
        )
        submitted_exc_cls = getattr(run_agent, "SubmittedJobConfirmationError", None)
        try:
            run_agent.tailor_single_job(
                job_id,
                db_path=ctx.db_path,
                resume_bank_dir=ctx.resolved_bank_dir,
                output_dir=ctx.resolved_tailored_dir,
                settings_path=ctx.resolved_settings_cfg if ctx.settings_path is not None else None,
                filters_path=ctx.resolved_filters_cfg,
                profile_path=ctx.resolved_profile,
                confirm_submitted=True,
                tailor_llm_client=ctx.llm_client,
                compile_fn=compile_fn,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            if submitted_exc_cls is not None and isinstance(exc, submitted_exc_cls):
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if isinstance(exc, (LLMClientError, ValueError, RuntimeError)):
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise

        detail = db.get_job_detail(job_id, db_path=ctx.db_path)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = ctx.has_valid_pdf(detail)
        return detail

    @router.post("/api/jobs/{job_id}/launch-apply")
    def launch_apply_for_job(
        job_id: int,
        body: Optional[LaunchApplyRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=ctx.db_path)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        jid = int(job["id"])
        apply_cfg = ctx.load_live_settings()
        enable_custom_ai = _should_enable_custom_ai(job, apply_cfg)

        bat_path = ctx.project_root / "05_apply.bat"
        argv = ["cmd.exe", "/k", "call", str(bat_path), "--job-id", str(jid)]
        if enable_custom_ai:
            argv.append("--enable-custom-ai")

        display_cmd = format_launch_command(jid, enable_custom_ai)
        spawn = bool(body.spawn) if body is not None else False

        if spawn:
            ctx.popen_fn(
                argv,
                cwd=str(ctx.project_root),
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )

        return {
            "job_id": jid,
            "command": display_cmd,
            "spawned": spawn,
        }

    return router
