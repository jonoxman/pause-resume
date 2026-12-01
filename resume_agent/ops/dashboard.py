from __future__ import annotations

import argparse
import subprocess
import tempfile
import threading
import webbrowser
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core import ops_utils

from resume_agent import PROJECT_ROOT
STATIC_DIR = Path(__file__).resolve().parent / "dashboard_static"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_ALLOWED_REQUEST_HOSTS = frozenset({"127.0.0.1", "localhost", "testserver"})
_STATE_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})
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
_SENTINEL_ANSWERS = frozenset({"FILL_ME", "PAUSE_FOR_HUMAN"})


class StatusUpdateRequest(BaseModel):
    status: str
    note: Optional[str] = None


class LifecycleUpdateRequest(BaseModel):
    status: Optional[str] = None
    follow_up_at: Optional[str] = None
    interview_stage: Optional[str] = None
    outcome_notes: Optional[str] = None
    note: Optional[str] = None


class AnswerUpdateRequest(BaseModel):
    answer_text: str


class AnswerVaultCreateRequest(BaseModel):
    question_text: str
    answer_text: str
    source: str = "human"


class AnswerVaultUpdateRequest(BaseModel):
    answer_text: str
    question_text: Optional[str] = None
    source: str = "human"


class CompanyOverrideRequest(BaseModel):
    company: str
    rule: str
    reason: Optional[str] = None


class DraftAnswersRequest(BaseModel):
    force: bool = False


class LaunchApplyRequest(BaseModel):
    spawn: bool = False


class BoardToggleRequest(BaseModel):
    enabled: Optional[bool] = None


class JobIntakeRequest(BaseModel):
    input_text: str
    profile: Optional[str] = None


def validate_loopback_host(host: str) -> str:
    """Validates that the dashboard binds strictly to 127.0.0.1 or localhost."""
    if not isinstance(host, str):
        raise config_loader.ConfigValidationError(
            f"Dashboard host must be '127.0.0.1' or 'localhost', got {host!r}."
        )
    cleaned = host.strip()
    if cleaned not in LOOPBACK_HOSTS:
        raise config_loader.ConfigValidationError(
            f"Dashboard host must be '127.0.0.1' or 'localhost', got {host!r}."
        )
    return cleaned


def _resolve_job_pdf_path(
    job: dict[str, Any],
    project_root: Path,
    tailored_dir_resolved: Path,
) -> tuple[Optional[Path], bool, bool]:
    """
    Resolves a job's tailored_pdf_path and returns (resolved_path, is_inside_jail, is_file).
    Always checks is_relative_to(tailored_dir_resolved) before checking disk presence.
    """
    raw = (job.get("tailored_pdf_path") or "").strip()
    if not raw:
        return None, False, False
    raw_path = Path(raw)
    resolved = (
        (project_root / raw_path).resolve()
        if not raw_path.is_absolute()
        else raw_path.resolve()
    )
    in_jail = resolved.is_relative_to(tailored_dir_resolved)
    if not in_jail:
        return resolved, False, False
    return resolved, True, resolved.is_file()


def _has_valid_pdf(
    job: dict[str, Any],
    project_root: Path,
    tailored_dir_resolved: Path,
) -> bool:
    _, in_jail, exists = _resolve_job_pdf_path(job, project_root, tailored_dir_resolved)
    return bool(in_jail and exists)


def _format_launch_command(job_id: int, enable_custom_ai: bool) -> str:
    cmd = f"apply_batch.bat --job-id {job_id}"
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


def _resolve_dir_against_root(raw_dir: Path | str, project_root: Path) -> Path:
    p = Path(raw_dir)
    return (project_root / p).resolve() if not p.is_absolute() else p.resolve()


def _read_jailed_digest(
    digest_dir_resolved: Path,
    requested_file: Optional[str] = None,
) -> dict[str, Any]:
    """
    Reads either a specifically requested Markdown digest or the newest *.md file
    inside digest_dir_resolved, enforcing strict path-jail containment (HTTP 403 on escape).
    """
    if requested_file is not None:
        raw = requested_file.strip()
        if not raw:
            raise HTTPException(status_code=400, detail="Digest filename must not be empty.")
        resolved_target = (digest_dir_resolved / raw).resolve()
        if not resolved_target.is_relative_to(digest_dir_resolved) or resolved_target == digest_dir_resolved:
            raise HTTPException(
                status_code=403,
                detail="Access denied: digest path resolves outside digests directory.",
            )
        if not resolved_target.is_file():
            raise HTTPException(status_code=404, detail=f"Digest file '{raw}' not found.")
        content = resolved_target.read_text(encoding="utf-8")
        return {
            "exists": True,
            "filename": resolved_target.name,
            "date": resolved_target.stem,
            "text": content,
            "content": content,
        }

    if not digest_dir_resolved.is_dir():
        return {"exists": False, "filename": None, "date": None, "text": "", "content": ""}

    candidates = [
        p for p in digest_dir_resolved.glob("*.md")
        if p.is_symlink() or p.is_file()
    ]
    if not candidates:
        return {"exists": False, "filename": None, "date": None, "text": "", "content": ""}

    newest = max(candidates, key=lambda p: (p.lstat().st_mtime, p.name))
    resolved_target = newest.resolve()
    if not resolved_target.is_relative_to(digest_dir_resolved) or resolved_target == digest_dir_resolved:
        raise HTTPException(
            status_code=403,
            detail="Access denied: digest path resolves outside digests directory.",
        )
    if not resolved_target.is_file():
        return {"exists": False, "filename": None, "date": None, "text": "", "content": ""}

    content = resolved_target.read_text(encoding="utf-8")
    return {
        "exists": True,
        "filename": resolved_target.name,
        "date": resolved_target.stem,
        "text": content,
        "content": content,
    }


def _extract_host_header_hostname(raw_host: str) -> Optional[str]:
    candidate = (raw_host or "").strip()
    if not candidate or "/" in candidate or "@" in candidate or any(ch.isspace() for ch in candidate):
        return None
    try:
        return urlsplit(f"//{candidate}").hostname
    except ValueError:
        return None


def _extract_origin_hostname(raw_origin: str) -> Optional[str]:
    candidate = (raw_origin or "").strip()
    if not candidate:
        return None
    try:
        return urlsplit(candidate).hostname
    except ValueError:
        return None


def create_app(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    apply_config_path: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    tailored_dir: Path | str = PROJECT_ROOT / "tailored_resumes",
    queue_dir: Path | str | None = None,
    csv_path: Path | str | None = None,
    project_root: Path | str = PROJECT_ROOT,
    operations_path: Optional[Path | str] = None,
    digest_dir: Path | str | None = None,
    backup_dir: Path | str | None = None,
    llm_client: Any = None,
    popen_fn: Any = subprocess.Popen,
) -> FastAPI:
    """Creates the FastAPI dashboard application bound to isolated paths/dependencies."""
    resolved_db = Path(db_path)
    resolved_apply_cfg = (
        Path(apply_config_path)
        if apply_config_path is not None
        else config_loader.get_default_apply_path()
    )
    resolved_profile = (
        Path(profile_path)
        if profile_path is not None
        else config_loader.get_default_profile_path()
    )
    resolved_filters_cfg = (
        Path(filters_path)
        if filters_path is not None
        else config_loader.get_default_filters_path()
    )
    resolved_tailored_dir = Path(tailored_dir).resolve()
    resolved_project_root = Path(project_root).resolve()
    resolved_queue_dir = _resolve_dir_against_root(
        queue_dir if queue_dir is not None else "queue",
        resolved_project_root,
    )
    resolved_csv_path = (
        Path(csv_path) if csv_path is not None else db._resolve_summary_csv_path(resolved_db)
    )

    ops_cfg = config_loader.load_operations_config(operations_path, missing_ok=True)
    resolved_digest_dir = _resolve_dir_against_root(
        digest_dir if digest_dir is not None else ops_cfg["pipeline"]["digest_dir"],
        resolved_project_root,
    )
    resolved_backup_dir = _resolve_dir_against_root(
        backup_dir if backup_dir is not None else ops_cfg["maintenance"]["backup_dir"],
        resolved_project_root,
    )
    resolved_lock_path = _resolve_dir_against_root(
        ops_cfg["pipeline"]["lockfile_path"],
        resolved_project_root,
    )
    stale_review_days = int(ops_cfg["lifecycle"]["stale_review_days"])
    followup_after_days = int(ops_cfg["lifecycle"]["followup_after_days"])
    backup_keep_count = int(ops_cfg["maintenance"]["backup_keep_count"])

    app = FastAPI(title="Resume & Apply Review Dashboard")

    @app.middleware("http")
    async def localhost_csrf_guard(request: Request, call_next):
        if request.method.upper() in _STATE_MUTATING_METHODS:
            host_name = _extract_host_header_hostname(request.headers.get("host", ""))
            if host_name not in _ALLOWED_REQUEST_HOSTS:
                return JSONResponse(status_code=403, content={"detail": "Forbidden host header."})

            origin_header = request.headers.get("origin")
            if origin_header is not None:
                origin_host = _extract_origin_hostname(origin_header)
                if origin_host not in LOOPBACK_HOSTS:
                    return JSONResponse(status_code=403, content={"detail": "Forbidden cross-origin request."})

            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Forbidden cross-site request."})

        return await call_next(request)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def get_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Dashboard index.html not found.")
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))

    @app.get("/api/summary")
    def get_summary() -> dict[str, Any]:
        return db.get_dashboard_summary(db_path=resolved_db)

    @app.get("/api/jobs")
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
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        for item in result.get("items", []):
            item["has_pdf"] = _has_valid_pdf(
                item, resolved_project_root, resolved_tailored_dir
            )
        return result

    @app.get("/api/jobs/{job_id}")
    def get_job_detail(job_id: int) -> dict[str, Any]:
        detail = db.get_job_detail(job_id, db_path=resolved_db)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = _has_valid_pdf(
            detail, resolved_project_root, resolved_tailored_dir
        )
        return detail

    @app.post("/api/jobs/{job_id}/status")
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
                db_path=resolved_db,
                csv_path=csv_path,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        detail = db.get_job_detail(job_id, db_path=resolved_db)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = _has_valid_pdf(
            detail, resolved_project_root, resolved_tailored_dir
        )
        return detail

    @app.post("/api/jobs/{job_id}/lifecycle")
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
                db_path=resolved_db,
                csv_path=csv_path,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        detail["has_pdf"] = _has_valid_pdf(
            detail, resolved_project_root, resolved_tailored_dir
        )
        return detail

    @app.get("/api/analytics")
    def get_analytics_endpoint() -> dict[str, Any]:
        analytics = db.get_funnel_analytics(db_path=resolved_db)
        attention = db.get_attention_items(
            stale_review_days=stale_review_days,
            followup_after_days=followup_after_days,
            db_path=resolved_db,
        )
        for bucket_key in ("expiring_tailored", "followups_due"):
            for item in attention.get(bucket_key, []):
                item["has_pdf"] = _has_valid_pdf(
                    item, resolved_project_root, resolved_tailored_dir
                )
        return {**analytics, "attention": attention}

    @app.get("/api/answer-vault")
    def list_answer_vault(
        q: Optional[str] = None,
        search: Optional[str] = None,
        source: Optional[str] = None,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        effective_search = q.strip() if q and q.strip() else (search.strip() if search and search.strip() else None)
        clean_source = source.strip() if source and source.strip() else None
        try:
            items = db.list_reusable_answers(
                search=effective_search,
                source=clean_source,
                limit=limit,
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"items": items, "total": len(items)}

    @app.post("/api/answer-vault")
    def create_answer_vault_entry(body: AnswerVaultCreateRequest) -> dict[str, Any]:
        clean_source = (body.source or "human").strip()
        try:
            return db.create_reusable_answer(
                body.question_text,
                body.answer_text,
                source=clean_source,
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/answer-vault/{answer_id}")
    def update_answer_vault_entry(answer_id: int, body: AnswerVaultUpdateRequest) -> dict[str, Any]:
        clean_ans = (body.answer_text or "").strip()
        if not clean_ans or clean_ans in _SENTINEL_ANSWERS:
            raise HTTPException(
                status_code=422,
                detail="answer_text must be a non-empty, non-sentinel string.",
            )
        clean_q: Optional[str] = None
        if body.question_text is not None:
            clean_q = body.question_text.strip()
            if not clean_q or not db.normalize_question_text(clean_q):
                raise HTTPException(
                    status_code=422,
                    detail="question_text must be a non-empty string.",
                )
        clean_source = (body.source or "human").strip()
        try:
            updated = db.update_answer_by_id(
                answer_id,
                clean_ans,
                source=clean_source,
                db_path=resolved_db,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if clean_q is not None:
            conn = db.get_connection(resolved_db)
            try:
                with conn:
                    conn.execute(
                        """
                        UPDATE application_answers
                           SET question_text = ?,
                               updated_at = ?
                         WHERE id = ?
                        """,
                        (clean_q, db.utc_now_iso(), int(answer_id)),
                    )
                    row = conn.execute(
                        "SELECT * FROM application_answers WHERE id = ?",
                        (int(answer_id),),
                    ).fetchone()
                    if row is not None:
                        updated = dict(row)
            finally:
                conn.close()
        return updated

    @app.delete("/api/answer-vault/{answer_id}")
    def delete_answer_vault_entry(answer_id: int) -> dict[str, Any]:
        deleted = db.delete_reusable_answer(answer_id, db_path=resolved_db)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Answer {answer_id} not found.")
        return {"deleted": True, "id": answer_id}

    @app.get("/api/company-overrides")
    def list_company_overrides_endpoint(rule: Optional[str] = None) -> dict[str, Any]:
        clean_rule = rule.strip().lower() if rule and rule.strip() else None
        try:
            items = db.list_company_overrides(rule=clean_rule, db_path=resolved_db)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"items": items, "total": len(items)}

    @app.post("/api/company-overrides")
    def upsert_company_override_endpoint(body: CompanyOverrideRequest) -> dict[str, Any]:
        try:
            return db.upsert_company_override(
                body.company,
                body.rule,
                reason=body.reason,
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/company-overrides/{company}")
    def delete_company_override_endpoint(company: str) -> dict[str, Any]:
        if not company or not company.strip():
            raise HTTPException(status_code=422, detail="Company name must not be empty.")
        deleted = db.delete_company_override(company, db_path=resolved_db)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Company override '{company}' not found.")
        return {"deleted": True, "company": company}

    @app.get("/api/ops/runs")
    def list_ops_runs(limit: int = Query(default=20, ge=1, le=200)) -> dict[str, Any]:
        items = db.list_pipeline_runs(limit=limit, db_path=resolved_db)
        return {"items": items, "total": len(items)}

    @app.get("/api/ops/digest/latest")
    def get_latest_digest(file: Optional[str] = None) -> dict[str, Any]:
        return _read_jailed_digest(resolved_digest_dir, requested_file=file)

    @app.get("/api/ops/digest/{filename:path}")
    def get_named_digest(filename: str) -> dict[str, Any]:
        return _read_jailed_digest(resolved_digest_dir, requested_file=filename)

    @app.post("/api/ops/backup")
    def run_ops_backup() -> dict[str, Any]:
        try:
            backup_path = ops_utils.backup_database(
                resolved_db,
                resolved_backup_dir,
                keep_count=backup_keep_count,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "filename": backup_path.name,
            "timestamp": db.utc_now_iso(),
        }

    @app.post("/api/ops/run-daily")
    def run_ops_daily() -> dict[str, Any]:
        lock = ops_utils.PipelineLock(resolved_lock_path)
        try:
            lock.acquire()
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            lock.release()

        bat_path = resolved_project_root / "run_daily.bat"
        argv = ["cmd.exe", "/k", "call", str(bat_path), "--trigger", "dashboard"]
        proc = popen_fn(
            argv,
            cwd=str(resolved_project_root),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        return {
            "spawned": True,
            "trigger": "dashboard",
            "command": subprocess.list2cmdline(argv),
            "pid": getattr(proc, "pid", None),
        }

    @app.post("/api/ops/maintenance")
    def run_ops_maintenance() -> dict[str, Any]:
        from resume_agent.ops import maintenance

        summary = maintenance.run_maintenance(
            db_path=resolved_db,
            operations_path=operations_path,
            apply_config_path=resolved_apply_cfg,
        )
        links = summary.get("links") or {}
        ghosted = summary.get("ghosted") or {}
        backup = summary.get("backup") or {}
        cleanup = summary.get("cleanup") or {}
        return {
            "timestamp": db.utc_now_iso(),
            "links_checked": int(links.get("checked", 0)),
            "links_closed": int(links.get("closed", 0)),
            "ghosted_count": int(ghosted.get("count", 0)),
            "backup_file": Path(backup["backup_path"]).name if backup.get("backup_path") else None,
            "cleanup": cleanup,
            "summary": summary,
        }

    @app.post("/api/jobs/intake")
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
                    db_path=resolved_db,
                    queue_dir=resolved_queue_dir,
                    filters_path=resolved_filters_cfg,
                    csv_path=resolved_csv_path,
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

    @app.get("/api/jobs/{job_id}/pdf")
    def get_job_pdf(job_id: int) -> FileResponse:
        job = db.get_job(job_id, db_path=resolved_db)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        raw = (job.get("tailored_pdf_path") or "").strip()
        if not raw:
            raise HTTPException(status_code=404, detail="No tailored PDF recorded for this job.")

        resolved, in_jail, exists = _resolve_job_pdf_path(
            job, resolved_project_root, resolved_tailored_dir
        )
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

    @app.put("/api/answers/{answer_id}")
    def update_answer(answer_id: int, body: AnswerUpdateRequest) -> dict[str, Any]:
        cleaned = (body.answer_text or "").strip()
        if not cleaned or cleaned in _SENTINEL_ANSWERS:
            raise HTTPException(
                status_code=422,
                detail="answer_text must be non-empty and cannot be a placeholder sentinel.",
            )
        try:
            return db.update_answer_by_id(
                answer_id,
                cleaned,
                source="human",
                db_path=resolved_db,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/draft-answers")
    def draft_job_answers(
        job_id: int,
        body: Optional[DraftAnswersRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=resolved_db)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        from resume_agent.apply import answer_drafter

        force = bool(body.force) if body is not None else False
        draft_result = answer_drafter.draft_for_job(
            job_id,
            force=force,
            llm_client=llm_client,
            db_path=resolved_db,
            profile_path=resolved_profile,
            apply_config_path=resolved_apply_cfg,
            project_root=resolved_project_root,
        )
        answers = db.list_answers_for_job(job_id, db_path=resolved_db)
        return {
            "job_id": job_id,
            "draft_result": draft_result,
            "answers": answers,
        }

    @app.post("/api/jobs/{job_id}/launch-apply")
    def launch_apply_for_job(
        job_id: int,
        body: Optional[LaunchApplyRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=resolved_db)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        jid = int(job["id"])
        apply_cfg = config_loader.load_apply_config(resolved_apply_cfg)
        enable_custom_ai = _should_enable_custom_ai(job, apply_cfg)

        bat_path = resolved_project_root / "apply_batch.bat"
        argv = ["cmd.exe", "/k", "call", str(bat_path), "--job-id", str(jid)]
        if enable_custom_ai:
            argv.append("--enable-custom-ai")

        display_cmd = _format_launch_command(jid, enable_custom_ai)
        spawn = bool(body.spawn) if body is not None else False

        if spawn:
            popen_fn(
                argv,
                cwd=str(resolved_project_root),
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )

        return {
            "job_id": jid,
            "command": display_cmd,
            "spawned": spawn,
        }

    @app.get("/api/boards")
    def list_boards() -> dict[str, Any]:
        return {
            "counts": db.get_board_counts(db_path=resolved_db),
            "items": db.fetch_all_boards(include_disabled=True, db_path=resolved_db),
        }

    @app.post("/api/boards/{board_id}/toggle")
    def toggle_board(
        board_id: int,
        body: Optional[BoardToggleRequest] = Body(default=None),
    ) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=resolved_db)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        if body is not None and body.enabled is not None:
            target_enabled = bool(body.enabled)
        else:
            target_enabled = not bool(existing["enabled"])

        ok = db.set_board_enabled(board_id, target_enabled, db_path=resolved_db)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        refreshed = db.fetch_all_boards(include_disabled=True, db_path=resolved_db)
        updated = next((b for b in refreshed if int(b["id"]) == board_id), None)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")
        return updated

    return app


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Localhost-only FastAPI review & operations dashboard."
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Loopback bind host ('127.0.0.1' or 'localhost'). Defaults to user_data/config/apply.yaml.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port (1-65535). Defaults to user_data/config/apply.yaml.",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the dashboard URL in the default browser.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=db.DEFAULT_DB_PATH,
        help="Path to SQLite jobs.db.",
    )
    parser.add_argument(
        "--apply-config-path",
        type=Path,
        default=None,
        help="Path to apply.yaml configuration file (default: user_data/config/apply.yaml).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration, DB, FastAPI app, and static assets, then exit 0.",
    )
    return parser


def _verify_static_assets() -> None:
    for filename in ("index.html", "styles.css", "app.js"):
        asset = STATIC_DIR / filename
        if not asset.is_file():
            raise FileNotFoundError(f"Required dashboard static asset missing: {asset}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    apply_cfg = config_loader.load_apply_config(args.apply_config_path)
    dash_cfg = apply_cfg.get("dashboard") or {}

    raw_host = args.host if args.host is not None else dash_cfg.get("host", "127.0.0.1")
    host = validate_loopback_host(raw_host)

    raw_port = args.port if args.port is not None else dash_cfg.get("port", 8765)
    if isinstance(raw_port, bool) or not isinstance(raw_port, int) or not (1 <= raw_port <= 65535):
        raise config_loader.ConfigValidationError(
            f"Dashboard port must be an integer between 1 and 65535, got {raw_port!r}."
        )
    port = int(raw_port)

    if not (args.check and not Path(args.db_path).exists()):
        db.init_db(args.db_path)
    _verify_static_assets()
    app = create_app(
        db_path=args.db_path,
        apply_config_path=args.apply_config_path,
    )

    if args.check:
        print("Dashboard check OK")
        return 0

    auto_open = bool(dash_cfg.get("auto_open_browser", True)) and not args.no_browser
    if auto_open:
        url = f"http://{host}:{port}/"
        timer = threading.Timer(0.8, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()

    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
