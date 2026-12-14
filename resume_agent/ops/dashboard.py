from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

import yaml
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
import uvicorn

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core import ops_utils
from resume_agent.core import resume_bank
from resume_agent.core import resume_health
from resume_agent.ops import reset_data
from resume_agent.ops import routes_jobs_sources
from resume_agent.ops import routes_notifications_quota
from resume_agent.ops import routes_ops
from resume_agent.ops import session_logs as ops_session_logs
from resume_agent.ops import task_runner as ops_task_runner
from resume_agent.tailoring import build_resume

from resume_agent import PROJECT_ROOT
STATIC_DIR = Path(__file__).resolve().parent / "dashboard_static"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
_ALLOWED_REQUEST_HOSTS = frozenset({"127.0.0.1", "localhost", "testserver"})
_STATE_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


def _resolve_effective_max_pages(settings_path: Path) -> int:
    try:
        settings = config_loader.load_settings(settings_path, missing_ok=True)
    except (FileNotFoundError, config_loader.ConfigValidationError, OSError):
        return 1
    return config_loader.get_effective_max_resume_pages(settings)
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


def _compile_preview_pdf(
    tex_source: str,
    *,
    pdflatex_exe: Optional[str] = None,
) -> tuple[bytes, int, Optional[float]]:
    """
    Compiles `tex_source` in a temporary directory using `pdflatex -no-shell-escape`
    with `cwd=tmp_dir` and a bare relative filename (Windows 8.3 short-path safe),
    cleans LaTeX auxiliary files, and returns `(pdf_bytes, pages, fill_ratio)`.
    """
    exe = pdflatex_exe if pdflatex_exe is not None else build_resume.find_pdflatex()
    if exe is None:
        raise HTTPException(
            status_code=422,
            detail="LATEX_ERROR: pdflatex executable not found in PATH or MiKTeX install paths.",
        )

    probe_source = build_resume._inject_fill_measurement(tex_source)
    with tempfile.TemporaryDirectory(prefix="rb_preview_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        work_tex = tmp_dir / "preview.tex"
        work_pdf = tmp_dir / "preview.pdf"
        work_log = tmp_dir / "preview.log"
        work_tex.write_text(probe_source, encoding="utf-8")

        cmd = [
            exe,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error",
            work_tex.name,
        ]

        def _invoke() -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=build_resume.PDFLATEX_TIMEOUT_SECONDS,
                shell=False,
            )

        try:
            try:
                proc = _invoke()
            except FileNotFoundError as exc:
                raise HTTPException(
                    status_code=422,
                    detail="LATEX_ERROR: pdflatex executable not found in PATH.",
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: pdflatex timed out after {build_resume.PDFLATEX_TIMEOUT_SECONDS}s.",
                ) from exc

            stdout_raw = (
                proc.stdout
                if isinstance(proc.stdout, (bytes, bytearray))
                else (proc.stdout or "").encode("utf-8", errors="replace")
            )
            stderr_raw = (
                proc.stderr
                if isinstance(proc.stderr, (bytes, bytearray))
                else (proc.stderr or "").encode("utf-8", errors="replace")
            )
            stdout_text = stdout_raw.decode("utf-8", errors="replace")
            stderr_text = stderr_raw.decode("utf-8", errors="replace")
            log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else ""

            if build_resume._PDFLATEX_RERUN_RE.search(log_text):
                try:
                    proc = _invoke()
                    stdout_raw = (
                        proc.stdout
                        if isinstance(proc.stdout, (bytes, bytearray))
                        else (proc.stdout or "").encode("utf-8", errors="replace")
                    )
                    stderr_raw = (
                        proc.stderr
                        if isinstance(proc.stderr, (bytes, bytearray))
                        else (proc.stderr or "").encode("utf-8", errors="replace")
                    )
                    stdout_text = stdout_raw.decode("utf-8", errors="replace")
                    stderr_text = stderr_raw.decode("utf-8", errors="replace")
                    log_text = (
                        work_log.read_text(encoding="utf-8", errors="replace")
                        if work_log.exists()
                        else ""
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired):
                    pass

            if not work_log.exists() and not work_pdf.exists():
                snippet = build_resume._extract_latex_error_snippet(
                    "", stdout_text, stderr_text, proc.returncode
                )
                detail_msg = f" ({snippet[:200]})" if snippet else ""
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: pdflatex produced no log file{detail_msg}",
                )

            if proc.returncode != 0 or not work_pdf.exists():
                snippet = build_resume._extract_latex_error_snippet(
                    log_text, stdout_text, stderr_text, proc.returncode
                )
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: {snippet}",
                )

            pdf_bytes = work_pdf.read_bytes()
            pages = build_resume.count_pdf_pages(log_text, stdout_text, pdf_bytes)
            last_page_fill = build_resume._parse_fill_ratio(log_text, stdout_text)
            fill_ratio = build_resume.compute_total_fill_ratio(pages, last_page_fill)
            return pdf_bytes, pages, fill_ratio
        finally:
            build_resume.cleanup_latex_artifacts(tmp_dir, stem="preview")


def create_app(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    settings_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    sources_path: Optional[Path | str] = None,
    resume_bank_dir: Optional[Path | str] = None,
    tailored_dir: Path | str = PROJECT_ROOT / "tailored_resumes",
    queue_dir: Path | str | None = None,
    csv_path: Path | str | None = None,
    project_root: Path | str = PROJECT_ROOT,
    operations_path: Optional[Path | str] = None,
    digest_dir: Path | str | None = None,
    backup_dir: Path | str | None = None,
    jobs_file: Path | str | None = None,
    prompts_dir: Path | str | None = None,
    llm_client: Any = None,
    pdflatex_exe: Optional[str] = None,
    popen_fn: Any = subprocess.Popen,
    task_runner: Optional[ops_task_runner.TaskRunner] = None,
    scheduler_runner: Any = None,
    session_logs: Optional[ops_session_logs.SessionLogStore] = None,
) -> FastAPI:
    """Creates the FastAPI dashboard application bound to isolated paths/dependencies."""
    resolved_db = Path(db_path)
    resolved_settings_cfg = (
        Path(settings_path)
        if settings_path is not None
        else config_loader.get_default_settings_path()
    )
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
    resolved_sources_cfg = (
        Path(sources_path)
        if sources_path is not None
        else config_loader.get_default_sources_path()
    )
    resolved_bank_dir = (
        Path(resume_bank_dir).resolve()
        if resume_bank_dir is not None
        else config_loader.get_default_resume_bank_dir().resolve()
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
    if profile_path is not None:
        resolved_user_dir = resolved_profile.resolve().parent.parent
    elif resume_bank_dir is not None:
        resolved_user_dir = resolved_bank_dir.parent
    elif resolved_project_root != PROJECT_ROOT.resolve():
        resolved_user_dir = resolved_project_root / "user_data"
    else:
        resolved_user_dir = config_loader.get_user_data_dir()

    if jobs_file is not None:
        resolved_jobs_file = Path(jobs_file)
    elif (
        profile_path is not None
        or resume_bank_dir is not None
        or resolved_project_root != PROJECT_ROOT.resolve()
    ):
        resolved_jobs_file = resolved_user_dir / "jobs.txt"
    else:
        resolved_jobs_file = config_loader.get_default_jobs_file()

    resolved_prompts_dir = (
        _resolve_dir_against_root(prompts_dir, resolved_project_root)
        if prompts_dir is not None
        else (resolved_project_root / "data" / "prompts").resolve()
    )

    def _load_live_settings() -> dict[str, Any]:
        if settings_path is not None:
            return config_loader.load_settings(resolved_settings_cfg, missing_ok=True)
        if apply_config_path is not None or operations_path is not None:
            merged: dict[str, Any] = {}
            if apply_config_path is not None and Path(apply_config_path).exists():
                merged.update(config_loader._load_yaml_file(Path(apply_config_path)))
            if operations_path is not None and Path(operations_path).exists():
                merged.update(config_loader._load_yaml_file(Path(operations_path)))
            return config_loader.validate_settings_data(merged, str(resolved_settings_cfg))
        return config_loader.load_settings(None, missing_ok=True)

    resolved_digest_dir_override = (
        _resolve_dir_against_root(digest_dir, resolved_project_root)
        if digest_dir is not None
        else None
    )
    resolved_backup_dir_override = (
        _resolve_dir_against_root(backup_dir, resolved_project_root)
        if backup_dir is not None
        else None
    )

    app = FastAPI(title="Resume & Apply Review Dashboard")
    active_session_logs = (
        session_logs if session_logs is not None else ops_session_logs.SessionLogStore()
    )
    if task_runner is not None:
        active_task_runner = task_runner
        if getattr(active_task_runner, "_session_logs", None) is None:
            active_task_runner._session_logs = active_session_logs
        if getattr(active_task_runner, "_db_path", None) is None:
            active_task_runner._db_path = resolved_db
    else:
        active_task_runner = ops_task_runner.TaskRunner(
            session_logs=active_session_logs,
            db_path=resolved_db,
        )
    app.state.task_runner = active_task_runner
    app.state.session_logs = active_session_logs

    app.include_router(
        routes_ops.create_ops_router(
            task_runner=active_task_runner,
            db_path=resolved_db,
            project_root=resolved_project_root,
            user_dir=resolved_user_dir,
            settings_path=Path(settings_path) if settings_path is not None else None,
            resolved_settings_cfg=resolved_settings_cfg,
            apply_config_path=Path(apply_config_path) if apply_config_path is not None else None,
            resolved_apply_cfg=resolved_apply_cfg,
            operations_path=Path(operations_path) if operations_path is not None else None,
            resolved_profile=resolved_profile,
            resolved_filters_cfg=resolved_filters_cfg,
            resolved_sources_cfg=resolved_sources_cfg,
            resolved_bank_dir=resolved_bank_dir,
            resolved_tailored_dir=resolved_tailored_dir,
            resolved_queue_dir=resolved_queue_dir,
            resolved_csv_path=resolved_csv_path,
            resolved_digest_dir_override=resolved_digest_dir_override,
            resolved_backup_dir_override=resolved_backup_dir_override,
            load_live_settings_fn=_load_live_settings,
            scheduler_runner=scheduler_runner,
            session_logs=active_session_logs,
        )
    )
    app.include_router(
        routes_notifications_quota.create_notifications_quota_router(
            resolved_db=resolved_db,
            resolved_prompts_dir=resolved_prompts_dir,
            resolved_settings_cfg=resolved_settings_cfg,
            settings_path_provided=settings_path is not None,
            project_root=resolved_project_root,
            resolved_backup_dir_override=resolved_backup_dir_override,
            load_live_settings_fn=_load_live_settings,
        )
    )

    _SESSION_LOG_EXCLUDED_PATHS = frozenset(
        {
            "/api/ops/tasks/cancel",
            "/api/ops/quota/refresh",
            "/api/resume-bank/preview",
            "/api/ops/run-agent",
            "/api/ops/discover",
            "/api/ops/run-pipeline",
            "/api/ops/batch-apply",
        }
    )

    @app.middleware("http")
    async def session_action_logger(request: Request, call_next):
        method = request.method.upper()
        if method not in _STATE_MUTATING_METHODS:
            return await call_next(request)

        path = (request.url.path or "/").rstrip("/") or "/"
        if path in _SESSION_LOG_EXCLUDED_PATHS:
            return await call_next(request)

        req_data: Optional[dict[str, Any]] = None
        raw_body = b""
        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" in content_type or path == "/api/ops/maintenance":
            try:
                raw_body = await request.body()
                if raw_body.strip():
                    parsed = json.loads(raw_body.decode("utf-8"))
                    if isinstance(parsed, dict):
                        req_data = parsed
            except Exception:
                req_data = None

        if path == "/api/ops/maintenance" and raw_body.strip():
            return await call_next(request)

        action_name, label = ops_session_logs.describe_mutating_action(
            method, path, req_data=req_data
        )
        req_lines = [f"Request: {method} {path}"]
        if req_data:
            preview_keys = [
                k
                for k in ("status", "action", "filename", "company", "title", "url", "tag", "time")
                if k in req_data and req_data[k] is not None
            ]
            if preview_keys:
                summary = ", ".join(f"{k}={req_data[k]!r}" for k in preview_keys[:5])
                req_lines.append(f"Payload: {summary}")

        entry_id = active_session_logs.create_entry(
            name=action_name,
            label=label,
            method=method,
            path=path,
            status="running",
            lines=req_lines,
        )
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = int(round((time.perf_counter() - t0) * 1000))
            active_session_logs.finish_entry(
                entry_id,
                "failed",
                exit_code=1,
                summary_lines=[f"Error ({duration_ms} ms): {exc}"],
            )
            raise

        duration_ms = int(round((time.perf_counter() - t0) * 1000))
        resp_summary_lines = [f"Response: HTTP {response.status_code} ({duration_ms} ms)"]
        resp_ctype = (response.headers.get("content-type") or "").lower()
        if "application/json" in resp_ctype:
            body_chunks: list[bytes] = []
            async for chunk in response.body_iterator:
                body_chunks.append(chunk)
            resp_bytes = b"".join(body_chunks)
            try:
                resp_json = json.loads(resp_bytes.decode("utf-8"))
                if isinstance(resp_json, dict):
                    detail_parts = []
                    for key in (
                        "message",
                        "detail",
                        "status",
                        "filename",
                        "restored",
                        "deleted_count",
                        "updated",
                        "ok",
                    ):
                        if key in resp_json and resp_json[key] is not None:
                            detail_parts.append(f"{key}={resp_json[key]!r}")
                    if detail_parts:
                        resp_summary_lines.append(f"Result: {', '.join(detail_parts[:5])}")
            except Exception:
                pass
            resp_headers = {
                k: v for k, v in response.headers.items() if k.lower() != "content-length"
            }
            response = Response(
                content=resp_bytes,
                status_code=response.status_code,
                headers=resp_headers,
                media_type=response.media_type,
            )

        final_status = "completed" if 200 <= response.status_code < 400 else "failed"
        active_session_logs.finish_entry(
            entry_id,
            final_status,
            exit_code=0 if final_status == "completed" else 1,
            summary_lines=resp_summary_lines,
        )
        return response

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

    @app.get("/api/home")
    def get_home_markdown() -> dict[str, str]:
        home_path = resolved_project_root / "docs" / "dashboard_home.md"
        if not home_path.is_file():
            return {
                "content": (
                    "# Welcome to Resume Agent\n\n"
                    "No homepage guide was found at `docs/dashboard_home.md`."
                )
            }
        return {"content": home_path.read_text(encoding="utf-8")}

    @app.get("/api/summary")
    def get_summary() -> dict[str, Any]:
        live_cfg = _load_live_settings()
        pipe_cfg = live_cfg.get("pipeline") or {}
        workspace_ok = (
            resolved_profile.is_file()
            and resolved_filters_cfg.is_file()
            and resolved_sources_cfg.is_file()
            and resolved_settings_cfg.is_file()
        )
        return db.get_dashboard_summary(
            db_path=resolved_db,
            status_stale_days=int(pipe_cfg.get("status_stale_days", 3)),
            status_many_candidates_threshold=int(
                pipe_cfg.get("status_many_candidates_threshold", 20)
            ),
            allow_tailor_without_ai_filter=bool(
                pipe_cfg.get("allow_tailor_without_ai_filter", False)
            ),
            workspace_initialized=workspace_ok,
        )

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

    app.include_router(
        routes_jobs_sources.create_jobs_sources_router(
            resolved_db=resolved_db,
            resolved_settings_cfg=resolved_settings_cfg,
            settings_path_provided=settings_path is not None,
            resolved_profile=resolved_profile,
            resolved_filters_cfg=resolved_filters_cfg,
            resolved_sources_cfg=resolved_sources_cfg,
            sources_path_provided=sources_path is not None,
            resolved_bank_dir=resolved_bank_dir,
            resolved_tailored_dir=resolved_tailored_dir,
            resolved_queue_dir=resolved_queue_dir,
            resolved_csv_path=resolved_csv_path,
            resolved_project_root=resolved_project_root,
            resolved_jobs_file=resolved_jobs_file,
            resolved_prompts_dir=resolved_prompts_dir,
            llm_client=llm_client,
            popen_fn=popen_fn,
            has_valid_pdf_fn=lambda item: _has_valid_pdf(
                item, resolved_project_root, resolved_tailored_dir
            ),
        )
    )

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
        return db.get_funnel_analytics(db_path=resolved_db)

    @app.get("/api/answer-pool")
    @app.get("/api/answer-vault")
    def list_answer_pool_entries(
        q: Optional[str] = None,
        search: Optional[str] = None,
        tag: Optional[str] = None,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        effective_search = (
            q.strip()
            if q and q.strip()
            else (search.strip() if search and search.strip() else None)
        )
        clean_tag = tag.strip() if tag and tag.strip() else None
        if clean_tag is not None and clean_tag not in db.ALLOWED_POOL_TAGS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid tag '{tag}'. Allowed: {list(db.ALLOWED_POOL_TAGS)}.",
            )
        try:
            items = db.list_answer_pool(
                search=effective_search,
                tag=clean_tag,
                limit=limit,
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        counts = db.get_answer_pool_counts(db_path=resolved_db)
        return {"items": items, "total": len(items), "counts": counts}

    @app.post("/api/answer-pool")
    @app.post("/api/answer-vault")
    def create_answer_pool_entry(body: AnswerPoolCreateRequest) -> dict[str, Any]:
        clean_q = (body.question_text or "").strip()
        clean_ans = (body.answer_text or "").strip()
        if not clean_q or not db.normalize_question_text(clean_q):
            raise HTTPException(
                status_code=422,
                detail="question_text must be a non-empty string.",
            )
        if not clean_ans or clean_ans in _SENTINEL_ANSWERS:
            raise HTTPException(
                status_code=422,
                detail="answer_text must be a non-empty, non-sentinel string.",
            )
        clean_tag = (body.tag or "").strip()
        if clean_tag not in db.ALLOWED_POOL_TAGS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid tag '{body.tag}'. Allowed: {list(db.ALLOWED_POOL_TAGS)}.",
            )
        try:
            return db.upsert_pool_answer(
                body.question_text,
                body.answer_text,
                tag=clean_tag,
                db_path=resolved_db,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/answer-pool/{answer_id}")
    @app.put("/api/answer-vault/{answer_id}")
    def update_answer_pool_entry(answer_id: int, body: AnswerPoolUpdateRequest) -> dict[str, Any]:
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
        try:
            return db.update_pool_answer(
                answer_id,
                clean_ans,
                question_text=clean_q,
                tag="Human",
                db_path=resolved_db,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/answer-pool/{answer_id}")
    @app.delete("/api/answer-vault/{answer_id}")
    def delete_answer_pool_entry(answer_id: int) -> dict[str, Any]:
        deleted = db.delete_pool_answer(answer_id, db_path=resolved_db)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Answer {answer_id} not found.")
        return {"deleted": True, "id": answer_id}

    @app.get("/api/profile")
    def get_profile_endpoint() -> dict[str, Any]:
        inherited: dict[str, Any] = {}
        if (resolved_bank_dir / "bank.yaml").is_file():
            try:
                bank = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=False)
                inherited = resume_bank.bank_to_profile_sync_dict(bank)
            except (FileNotFoundError, OSError, resume_bank.ResumeBankValidationError):
                inherited = {}

        if resolved_profile.is_file():
            raw = config_loader.load_raw_profile(resolved_profile)
            effective = config_loader.load_profile(
                resolved_profile,
                resume_bank_dir=resolved_bank_dir,
            )
        else:
            tpl_profile = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
            raw = (
                config_loader.load_raw_profile(tpl_profile)
                if tpl_profile.is_file()
                else config_loader.validate_profile_data({}, str(resolved_profile))
            )
            effective = (
                config_loader._merge_profile_with_resume_bank(raw, inherited)
                if inherited
                else dict(raw)
            )
        return {
            "profile": raw,
            "inherited": inherited,
            "effective": effective,
        }

    @app.put("/api/profile")
    def update_profile_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        cleaned_payload = {k: v for k, v in payload.items() if k != "preferences"}
        try:
            validated = config_loader.validate_profile_data(
                cleaned_payload,
                str(resolved_profile),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_profile.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_profile,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        notify_info = _notify_profile_outdated("Profile updated via dashboard")
        return {**get_profile_endpoint(), **notify_info}

    def _load_filters_or_default() -> dict[str, Any]:
        if resolved_filters_cfg.is_file():
            return config_loader.load_filters(resolved_filters_cfg)
        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        if tpl_filters.is_file():
            return config_loader.load_filters(tpl_filters)
        return config_loader.validate_filters_data(
            {"active_profile": "default", "profiles": {"default": {}}},
            str(resolved_filters_cfg),
        )

    @app.get("/api/filters")
    def get_filters_endpoint() -> dict[str, Any]:
        filters_data = _load_filters_or_default()
        default_resume_skills: list[str] = []
        if (resolved_bank_dir / "bank.yaml").is_file():
            try:
                bank = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=False)
                default_resume_skills = list(
                    resume_bank.bank_to_profile_sync_dict(bank).get("skills") or []
                )
            except (FileNotFoundError, OSError, resume_bank.ResumeBankValidationError):
                default_resume_skills = []
        return {
            "active_profile": filters_data["active_profile"],
            "profiles": filters_data["profiles"],
            "default_resume_skills": default_resume_skills,
        }

    @app.put("/api/filters")
    def update_filters_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            validated = config_loader.validate_filters_data(
                payload,
                str(resolved_filters_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_filters_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        return get_filters_endpoint()

    @app.post("/api/filters/company-rule")
    def set_filter_company_rule_endpoint(body: FilterCompanyRuleRequest) -> dict[str, Any]:
        company = (body.company or "").strip()
        if not company:
            raise HTTPException(status_code=422, detail="company must be non-empty.")
        rule = (body.rule or "").strip().lower()
        if rule not in {"preferred", "blocked", "none"}:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid rule '{body.rule}'. Allowed: ['preferred', 'blocked', 'none'].",
            )

        filters_data = _load_filters_or_default()
        active = filters_data["active_profile"]
        prof = filters_data["profiles"][active]
        norm_target = company.casefold()
        preferred = [
            c
            for c in (prof.get("preferred_companies") or [])
            if str(c).strip().casefold() != norm_target
        ]
        blocked = [
            c
            for c in (prof.get("blocked_companies") or [])
            if str(c).strip().casefold() != norm_target
        ]
        if rule == "preferred":
            preferred.append(company)
        elif rule == "blocked":
            blocked.append(company)
        prof["preferred_companies"] = preferred
        prof["blocked_companies"] = blocked

        try:
            validated = config_loader.validate_filters_data(
                filters_data,
                str(resolved_filters_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_filters_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        updated_prof = validated["profiles"][active]
        return {
            "active_profile": active,
            "company": company,
            "rule": rule,
            "preferred_companies": updated_prof["preferred_companies"],
            "blocked_companies": updated_prof["blocked_companies"],
        }

    @app.post("/api/jobs/refilter")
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
            else int(_load_live_settings()["pipeline"].get("prefilter_batch_size", 0))
        )
        try:
            stats = prefilter.run_prefilter(
                db_path=resolved_db,
                filters_path=resolved_filters_cfg,
                profile_override=profile_override,
                recheck=True,
                max_jobs=max_jobs_override,
                resume_bank_dir=resolved_bank_dir,
                profile_path=resolved_profile,
                settings_path=resolved_settings_cfg if settings_path is not None else None,
            )
            staged = prep_queue.stage_passed_jobs(
                db_path=resolved_db,
                queue_dir=resolved_queue_dir,
                filters_path=resolved_filters_cfg,
                profile_override=profile_override,
            )
            db.export_summary_csv(csv_path=resolved_csv_path, db_path=resolved_db)
            try:
                from resume_agent.ops.notifications import clear_notification

                clear_notification(resolved_db, "profile_outdated")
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

    @app.get("/api/ops/runs")
    def list_ops_runs(limit: int = Query(default=20, ge=1, le=200)) -> dict[str, Any]:
        items = db.list_pipeline_runs(limit=limit, db_path=resolved_db)
        return {"items": items, "total": len(items)}

    @app.get("/api/ops/digest/latest")
    def get_latest_digest(file: Optional[str] = None) -> dict[str, Any]:
        target_digest_dir = (
            resolved_digest_dir_override
            if resolved_digest_dir_override is not None
            else _resolve_dir_against_root(
                _load_live_settings()["pipeline"]["digest_dir"],
                resolved_project_root,
            )
        )
        return _read_jailed_digest(target_digest_dir, requested_file=file)

    @app.get("/api/ops/digest/{filename:path}")
    def get_named_digest(filename: str) -> dict[str, Any]:
        target_digest_dir = (
            resolved_digest_dir_override
            if resolved_digest_dir_override is not None
            else _resolve_dir_against_root(
                _load_live_settings()["pipeline"]["digest_dir"],
                resolved_project_root,
            )
        )
        return _read_jailed_digest(target_digest_dir, requested_file=filename)

    @app.post("/api/ops/backup")
    def run_ops_backup() -> dict[str, Any]:
        live_cfg = _load_live_settings()
        target_backup_dir = (
            resolved_backup_dir_override
            if resolved_backup_dir_override is not None
            else _resolve_dir_against_root(
                live_cfg["maintenance"]["backup_dir"],
                resolved_project_root,
            )
        )
        keep_count = int(live_cfg["maintenance"]["backup_keep_count"])
        try:
            backup_path = ops_utils.backup_database(
                resolved_db,
                target_backup_dir,
                keep_count=keep_count,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "filename": backup_path.name,
            "timestamp": db.utc_now_iso(),
        }

    @app.post("/api/ops/run-daily")
    def run_ops_daily() -> dict[str, Any]:
        live_cfg = _load_live_settings()
        target_lock_path = _resolve_dir_against_root(
            live_cfg["pipeline"]["lockfile_path"],
            resolved_project_root,
        )
        lock = ops_utils.PipelineLock(target_lock_path)
        try:
            lock.acquire()
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            lock.release()

        bat_path = resolved_project_root / "run_pipeline.bat"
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

    def _run_destructive_reset(
        body: Optional[DestructiveResetRequest],
        reset_fn: Any,
        **extra_kwargs: Any,
    ) -> dict[str, Any]:
        if body is None or body.confirm is not True:
            raise HTTPException(
                status_code=400,
                detail="Confirmation required: pass {'confirm': true}.",
            )
        try:
            return reset_fn(
                project_root=resolved_project_root,
                db_path=resolved_db,
                dry_run=False,
                settings_path=resolved_settings_cfg if settings_path is not None else None,
                operations_path=operations_path,
                apply_config_path=resolved_apply_cfg if apply_config_path is not None else None,
                **extra_kwargs,
            )
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/ops/reset/pipeline-data")
    def reset_pipeline_data_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(
            body,
            reset_data.reset_pipeline_data,
            include_browser_profile=bool(body.include_browser_profile) if body else False,
        )
        return {
            "reset": "pipeline_data",
            "removed_dirs": [str(p) for p in (result.get("removed_dirs") or [])],
            "removed_files": [str(p) for p in (result.get("removed_files") or [])],
            "errors": list(result.get("errors") or []),
        }

    @app.post("/api/ops/reset/pipeline-metadata")
    def reset_pipeline_metadata_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(body, reset_data.clear_pipeline_metadata)
        return {
            "reset": "pipeline_metadata",
            "deleted_counts": dict(result.get("deleted_counts") or {}),
            "total_deleted": int(result.get("total_deleted", 0)),
        }

    @app.post("/api/ops/reset/user-data")
    def reset_user_data_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(
            body,
            reset_data.reset_all_including_user_data,
            user_dir=resolved_user_dir,
            include_browser_profile=bool(body.include_browser_profile) if body else False,
        )
        return {
            "reset": "user_data",
            "removed_dirs": [str(p) for p in (result.get("removed_dirs") or [])],
            "removed_files": [str(p) for p in (result.get("removed_files") or [])],
            "restored_files": [str(p) for p in (result.get("restored_files") or [])],
            "errors": list(result.get("errors") or []),
        }

    @app.post("/api/ops/reset/answer-pool")
    def reset_answer_pool_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(body, reset_data.reset_answer_pool)
        return {
            "reset": "answer_pool",
            "deleted_count": int(result.get("deleted_count", 0)),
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

    @app.post("/api/jobs/{job_id}/tailor")
    def tailor_single_job_endpoint(
        job_id: int,
        body: Optional[TailorJobRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=resolved_db)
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

        from resume_agent.apply.llm_client import LLMClientError
        from resume_agent.tailoring import run_agent

        compile_fn = (
            (
                lambda tex: build_resume.compile_tex_source(
                    tex,
                    work_dir_parent=resolved_tailored_dir,
                    pdflatex_exe=pdflatex_exe,
                )
            )
            if pdflatex_exe is not None
            else None
        )
        submitted_exc_cls = getattr(run_agent, "SubmittedJobConfirmationError", None)
        try:
            run_agent.tailor_single_job(
                job_id,
                db_path=resolved_db,
                resume_bank_dir=resolved_bank_dir,
                output_dir=resolved_tailored_dir,
                settings_path=resolved_settings_cfg if settings_path is not None else None,
                filters_path=resolved_filters_cfg,
                profile_path=resolved_profile,
                confirm_submitted=True,
                tailor_llm_client=llm_client,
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

        detail = db.get_job_detail(job_id, db_path=resolved_db)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
        detail["has_pdf"] = _has_valid_pdf(
            detail, resolved_project_root, resolved_tailored_dir
        )
        return detail

    @app.post("/api/jobs/{job_id}/launch-apply")
    def launch_apply_for_job(
        job_id: int,
        body: Optional[LaunchApplyRequest] = Body(default=None),
    ) -> dict[str, Any]:
        job = db.get_job(job_id, db_path=resolved_db)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")

        jid = int(job["id"])
        apply_cfg = _load_live_settings()
        enable_custom_ai = _should_enable_custom_ai(job, apply_cfg)

        bat_path = resolved_project_root / "05_apply.bat"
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

    def _load_sources_or_default() -> dict[str, Any]:
        if resolved_sources_cfg.is_file():
            return config_loader.load_sources(resolved_sources_cfg)
        tpl_sources = PROJECT_ROOT / "templates" / "config" / "sources.example.yaml"
        if tpl_sources.is_file():
            return config_loader.load_sources(tpl_sources)
        return config_loader.validate_sources_data({}, str(resolved_sources_cfg))

    def _collect_env_status(sources_data: dict[str, Any]) -> dict[str, bool]:
        env_vars: set[str] = set()

        def _scan(node: Any) -> None:
            if isinstance(node, dict):
                for key, val in node.items():
                    if isinstance(key, str) and key.endswith("_env") and isinstance(val, str):
                        cleaned = val.strip()
                        if cleaned:
                            env_vars.add(cleaned)
                    else:
                        _scan(val)
            elif isinstance(node, list):
                for item in node:
                    _scan(item)

        _scan(sources_data.get("public_feeds"))
        _scan(sources_data.get("api_aggregators"))
        return {var: bool((os.environ.get(var) or "").strip()) for var in sorted(env_vars)}

    def _validate_env_var_names(node: Any, path_label: str) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                child_path = f"{path_label}.{key}"
                if isinstance(key, str) and key.endswith("_env"):
                    if val is not None and not isinstance(val, str):
                        raise config_loader.ConfigValidationError(
                            f"{child_path} must be an environment variable name string."
                        )
                    if isinstance(val, str) and val.strip():
                        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", val.strip()):
                            raise config_loader.ConfigValidationError(
                                f"{child_path} must be a valid env var name matching ^[A-Za-z_][A-Za-z0-9_]*$, got {val!r}."
                            )
                else:
                    _validate_env_var_names(val, child_path)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _validate_env_var_names(item, f"{path_label}[{idx}]")

    @app.get("/api/sources")
    def get_sources_endpoint() -> dict[str, Any]:
        sources_data = _load_sources_or_default()
        if resolved_db.exists():
            db.sync_manual_boards(sources_data.get("ats_boards") or [], db_path=resolved_db)
        return {
            **sources_data,
            "allowed_ats": list(config_loader.ALLOWED_DISCOVERY_ATS),
            "env_status": _collect_env_status(sources_data),
        }

    @app.put("/api/sources")
    def update_sources_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            _validate_env_var_names(payload, str(resolved_sources_cfg))
            config_loader._reject_literal_secret_keys(payload, str(resolved_sources_cfg))
            validated = config_loader.validate_sources_data(
                payload,
                str(resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        blocked_boards = validated.get("blocked_boards") or []
        db.reconcile_manual_boards(
            validated.get("ats_boards") or [],
            blocked_boards=blocked_boards,
            db_path=resolved_db,
        )
        return {
            **get_sources_endpoint(),
            "boards": db.fetch_all_boards(include_disabled=True, db_path=resolved_db),
        }

    def _sync_answer_drafting_toggle(settings_data: dict[str, Any]) -> dict[str, Any]:
        ad_cfg = settings_data.get("answer_drafting")
        if isinstance(ad_cfg, dict):
            ad_cfg["auto_draft_on_apply"] = bool(ad_cfg.get("enabled", False))
        return settings_data

    @app.get("/api/settings")
    def get_settings_endpoint() -> dict[str, Any]:
        return {
            "settings": _sync_answer_drafting_toggle(_load_live_settings()),
            "locked_safety": {
                "browser.headless": False,
                "safety.never_auto_submit": True,
                "safety.block_linkedin_automation": True,
                "dashboard.allowed_hosts": list(config_loader.ALLOWED_DASHBOARD_HOSTS),
            },
            "notices": {
                "dashboard": "Host/port changes take effect on next dashboard restart.",
                "scheduler": "Run scripts\\setup_scheduler.bat --install after changing scheduler settings.",
            },
        }

    @app.put("/api/settings")
    def update_settings_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            validated = config_loader.validate_settings_data(
                payload,
                str(resolved_settings_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if validated.get("safety", {}).get("block_linkedin_automation") is not True:
            raise HTTPException(
                status_code=422,
                detail="safety.block_linkedin_automation must remain true.",
            )

        _sync_answer_drafting_toggle(validated)

        resolved_settings_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_settings_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        resp = get_settings_endpoint()
        if (resolved_bank_dir / "bank.yaml").is_file():
            resp["layout_check"] = _run_and_sync_layout_check()
        return resp

    @app.get("/api/boards")
    def list_boards() -> dict[str, Any]:
        return {
            "counts": db.get_board_counts(db_path=resolved_db),
            "items": db.fetch_all_boards(include_disabled=True, db_path=resolved_db),
        }

    @app.post("/api/boards")
    def create_board_endpoint(body: BoardCreateRequest) -> dict[str, Any]:
        sources_data = _load_sources_or_default()
        ats_norm = (body.ats or "").strip().lower()
        slug_raw = (body.slug or "").strip()
        region_norm = (body.region or "global").strip().lower() or "global"
        company_clean = (body.company or "").strip() or slug_raw
        new_entry = {
            "company": company_clean,
            "ats": ats_norm,
            "slug": slug_raw,
            "region": region_norm,
            "enabled": bool(body.enabled),
            "pinned": bool(body.pinned),
        }

        boards_list = list(sources_data.get("ats_boards") or [])
        replaced = False
        for idx, entry in enumerate(boards_list):
            e_ats = str(entry.get("ats") or "").strip().lower()
            e_slug = str(entry.get("slug") or "").strip().lower()
            e_reg = str(entry.get("region") or "global").strip().lower()
            if e_ats == ats_norm and e_slug == slug_raw.lower() and e_reg == region_norm:
                boards_list[idx] = new_entry
                replaced = True
                break
        if not replaced:
            boards_list.append(new_entry)
        sources_data["ats_boards"] = boards_list

        try:
            validated = config_loader.validate_sources_data(
                sources_data,
                str(resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        db.sync_manual_boards(validated.get("ats_boards") or [], db_path=resolved_db)
        norm_slug = db._normalize_board_slug(slug_raw, ats_type=ats_norm)
        created = db.get_board_by_key(ats_norm, norm_slug, region_norm, db_path=resolved_db)
        if created is None:
            raise HTTPException(status_code=500, detail="Board created in YAML but missing from DB.")
        return created

    @app.post("/api/boards/unblock")
    def unblock_board_endpoint(body: BoardUnblockRequest) -> dict[str, Any]:
        ats_norm = (body.ats or "").strip().lower()
        slug_raw = (body.slug or "").strip()
        if not ats_norm or not slug_raw:
            raise HTTPException(status_code=422, detail="ats and slug must be non-empty.")
        slug_norm = db._normalize_board_slug(slug_raw, ats_type=ats_norm)
        reg_norm = (body.region or "").strip().lower() if body.region and body.region.strip() else None

        sources_data = _load_sources_or_default()
        blocked_list = list(sources_data.get("blocked_boards") or [])
        filtered_blocked: list[dict[str, Any]] = []
        for item in blocked_list:
            b_ats = str(item.get("ats") or "").strip().lower()
            b_slug = db._normalize_board_slug(item.get("slug") or "", ats_type=b_ats)
            b_reg = str(item.get("region") or "").strip().lower() or None
            if b_ats == ats_norm and b_slug == slug_norm:
                if reg_norm is None or b_reg is None or b_reg == reg_norm:
                    continue
            filtered_blocked.append(item)
        sources_data["blocked_boards"] = filtered_blocked

        try:
            validated = config_loader.validate_sources_data(
                sources_data,
                str(resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        return {
            "unblocked": True,
            "ats": ats_norm,
            "slug": slug_norm,
            "region": reg_norm,
            "blocked_boards": validated.get("blocked_boards") or [],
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

        if existing.get("source") == "manual" and resolved_sources_cfg.is_file():
            sources_data = config_loader.load_sources(resolved_sources_cfg)
            ex_ats = str(existing.get("ats_type") or "").strip().lower()
            ex_slug = str(existing.get("slug") or "").strip().lower()
            ex_reg = str(existing.get("region") or "global").strip().lower()
            changed = False
            for entry in sources_data.get("ats_boards") or []:
                e_ats = str(entry.get("ats") or "").strip().lower()
                e_slug = db._normalize_board_slug(entry.get("slug") or "", ats_type=e_ats)
                e_reg = str(entry.get("region") or "global").strip().lower()
                if e_ats == ex_ats and e_slug == ex_slug and e_reg == ex_reg:
                    entry["enabled"] = target_enabled
                    changed = True
            if changed:
                validated = config_loader.validate_sources_data(
                    sources_data,
                    str(resolved_sources_cfg),
                )
                resume_bank._atomic_write_text(
                    resolved_sources_cfg,
                    yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
                )

        refreshed = db.fetch_all_boards(include_disabled=True, db_path=resolved_db)
        updated = next((b for b in refreshed if int(b["id"]) == board_id), None)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")
        return updated

    @app.delete("/api/boards/{board_id}")
    def delete_board_endpoint(board_id: int) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=resolved_db)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        if existing.get("source") == "manual" and resolved_sources_cfg.is_file():
            sources_data = config_loader.load_sources(resolved_sources_cfg)
            ex_ats = str(existing.get("ats_type") or "").strip().lower()
            ex_slug = str(existing.get("slug") or "").strip().lower()
            ex_reg = str(existing.get("region") or "global").strip().lower()
            sources_data["ats_boards"] = [
                entry
                for entry in (sources_data.get("ats_boards") or [])
                if not (
                    str(entry.get("ats") or "").strip().lower() == ex_ats
                    and db._normalize_board_slug(entry.get("slug") or "", ats_type=ex_ats) == ex_slug
                    and str(entry.get("region") or "global").strip().lower() == ex_reg
                )
            ]
            validated = config_loader.validate_sources_data(
                sources_data,
                str(resolved_sources_cfg),
            )
            resume_bank._atomic_write_text(
                resolved_sources_cfg,
                yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
            )

        db.delete_board(board_id, db_path=resolved_db)
        return {"deleted": True, "id": board_id}

    @app.post("/api/boards/{board_id}/block")
    def block_board_endpoint(board_id: int) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=resolved_db)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        ex_ats = str(existing.get("ats_type") or "").strip().lower()
        ex_slug = str(existing.get("slug") or "").strip().lower()
        ex_reg = str(existing.get("region") or "global").strip().lower()

        sources_data = _load_sources_or_default()
        sources_data["ats_boards"] = [
            entry
            for entry in (sources_data.get("ats_boards") or [])
            if not (
                str(entry.get("ats") or "").strip().lower() == ex_ats
                and db._normalize_board_slug(entry.get("slug") or "", ats_type=ex_ats) == ex_slug
                and str(entry.get("region") or "global").strip().lower() == ex_reg
            )
        ]
        blocked_list = list(sources_data.get("blocked_boards") or [])
        already_blocked = any(
            str(b.get("ats") or "").strip().lower() == ex_ats
            and db._normalize_board_slug(b.get("slug") or "", ats_type=ex_ats) == ex_slug
            and (str(b.get("region") or "").strip().lower() or ex_reg) == ex_reg
            for b in blocked_list
        )
        if not already_blocked:
            blocked_list.append(
                {
                    "ats": ex_ats,
                    "slug": ex_slug,
                    "region": ex_reg,
                }
            )
        sources_data["blocked_boards"] = blocked_list

        try:
            validated = config_loader.validate_sources_data(
                sources_data,
                str(resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        db.reconcile_manual_boards(
            validated.get("ats_boards") or [],
            blocked_boards=validated.get("blocked_boards") or [],
            db_path=resolved_db,
        )
        return {
            "blocked": True,
            "id": board_id,
            "ats": ex_ats,
            "slug": ex_slug,
            "region": ex_reg,
        }

    def _notify_profile_outdated(note: str = "") -> dict[str, Any]:
        del note
        try:
            import importlib

            notif_mod = importlib.import_module("resume_agent.ops.notifications")
            notif_mod.raise_profile_outdated_notification(resolved_db)
        except ImportError:
            pass
        return {"profile_outdated_notified": True}

    def _run_and_sync_layout_check() -> dict[str, Any]:
        max_pages = _resolve_effective_max_pages(resolved_settings_cfg)
        result = resume_health.evaluate_resume_layout(
            resolved_bank_dir,
            max_pages=max_pages,
        )
        try:
            import importlib

            notif_mod = importlib.import_module("resume_agent.ops.notifications")
            if result["ok"]:
                clear_fn = getattr(notif_mod, "clear_notification", None)
                key = getattr(notif_mod, "RESUME_LAYOUT_OVERFLOW_KEY", "resume_layout_overflow")
                if callable(clear_fn):
                    clear_fn(resolved_db, key)
            else:
                raise_fn = getattr(notif_mod, "raise_resume_layout_notification", None)
                if callable(raise_fn):
                    raise_fn(
                        resolved_db,
                        offending_subtab=result.get("offending_subtab") or "header",
                        summary=result.get("summary") or "Resume layout issue detected.",
                    )
        except ImportError:
            pass
        return result

    def _sync_profile_from_resume_bank(bank: resume_bank.ResumeBank) -> bool:
        """Safely syncs derived fields from Resume Bank into profile.yaml without clobbering EEO/work auth."""
        if profile_path is None and not resolved_profile.resolve().is_relative_to(resolved_user_dir.resolve()):
            return False
        if not resolved_profile.is_file():
            return False
        try:
            from resume_agent.ops import init_workspace

            parsed = resume_bank.bank_to_profile_sync_dict(bank)
            return bool(
                init_workspace._sync_profile_from_parsed(
                    resolved_profile,
                    parsed,
                    overwrite_existing=True,
                )
            )
        except Exception:
            return False

    @app.get("/api/resume-bank")
    def get_resume_bank_endpoint() -> dict[str, Any]:
        latex_warnings: list[str] = []
        try:
            bank = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=True)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            try:
                bank = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=False)
                latex_warnings.append(str(exc))
            except FileNotFoundError as fnf:
                raise HTTPException(status_code=404, detail=str(fnf)) from fnf
            except resume_bank.ResumeBankValidationError as inner:
                raise HTTPException(status_code=422, detail=str(inner)) from inner
        payload = resume_bank.serialize_bank_to_dict(bank)
        payload["latex_warnings"] = latex_warnings
        payload["layout_check"] = _run_and_sync_layout_check()
        return payload

    @app.put("/api/resume-bank/all")
    def update_resume_bank_all(body: ResumeBankAllUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_all_resume_bank(
                resolved_bank_dir,
                bank_payload=body.bank,
                experiences_payload=body.experiences,
                educations_payload=body.educations,
                publications_payload=body.publications,
                skills_payload=body.skills,
                projects_payload=body.projects,
                template_payload=body.template,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        profile_synced = _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
            "profile_synced": profile_synced,
        }

    @app.put("/api/resume-bank/bank")
    def update_resume_bank_config(body: ResumeBankConfigUpdateRequest) -> dict[str, Any]:
        try:
            payload = body.model_dump()
            if payload.get("pinned_sections") is None:
                payload.pop("pinned_sections", None)
            elif isinstance(payload.get("pinned_sections"), dict):
                payload["pinned_sections"] = [
                    str(k) for k, v in payload["pinned_sections"].items() if v
                ]
            bank = resume_bank.save_bank_yaml(resolved_bank_dir, payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank config (bank.yaml) updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @app.post("/api/resume-bank/restore-defaults")
    def restore_resume_bank_defaults() -> dict[str, Any]:
        try:
            existing = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=True)
            defaults = resume_bank.get_default_header_settings()
            payload = {
                "schema_version": existing.schema_version,
                "text_format": existing.text_format,
                "header": {
                    "full_name": existing.header.full_name,
                    "contact_items": list(existing.header.contact_items),
                    "links": [{"label": ln.label, "url": ln.url} for ln in existing.header.links],
                },
                "section_order": defaults["section_order"],
                "pinned_sections": defaults["pinned_sections"],
                "section_titles": dict(existing.section_titles),
                "selection_limits": defaults["selection_limits"],
            }
            bank = resume_bank.save_bank_yaml(resolved_bank_dir, payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank header settings restored to defaults")
        layout_check = _run_and_sync_layout_check()
        serialized = resume_bank.serialize_bank_to_dict(bank)
        return {
            "ok": True,
            "pinned_sections": list(bank.pinned_sections),
            "selection_limits": serialized["bank"]["selection_limits"],
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @app.put("/api/resume-bank/experience")
    def update_resume_bank_experience(body: ResumeBankExperienceUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_experience_yaml(resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank experience.yaml updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @app.put("/api/resume-bank/education")
    def update_resume_bank_education(body: ResumeBankEducationUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_education_yaml(resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank education.yaml updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @app.put("/api/resume-bank/skills")
    def update_resume_bank_skills(body: ResumeBankSkillsUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_skills_yaml(resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank skills.yaml updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @app.put("/api/resume-bank/publications")
    def update_resume_bank_publications(body: ResumeBankPublicationsUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_publications_yaml(resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank publications.yaml updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @app.post("/api/resume-bank/projects")
    def create_resume_bank_project(body: ResumeBankProjectRequest) -> dict[str, Any]:
        try:
            bank, created_path = resume_bank.create_project_yaml(resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated(
            f"Resume bank project '{created_path.name}' created via dashboard"
        )
        layout_check = _run_and_sync_layout_check()
        serialized = resume_bank.serialize_bank_to_dict(bank)
        created_proj = next(
            (p for p in serialized["projects"] if p["filename"] == created_path.name),
            None,
        )
        return {
            "project": created_proj,
            "filename": created_path.name,
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @app.put("/api/resume-bank/projects/{project_id:path}")
    def update_resume_bank_project(project_id: str, body: ResumeBankProjectRequest) -> dict[str, Any]:
        try:
            bank, updated_path = resume_bank.update_project_yaml(
                resolved_bank_dir,
                project_id,
                body.model_dump(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated(
            f"Resume bank project '{updated_path.name}' updated via dashboard"
        )
        layout_check = _run_and_sync_layout_check()
        serialized = resume_bank.serialize_bank_to_dict(bank)
        updated_proj = next(
            (p for p in serialized["projects"] if p["filename"] == updated_path.name),
            None,
        )
        return {
            "project": updated_proj,
            "filename": updated_path.name,
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @app.delete("/api/resume-bank/projects/{project_id:path}")
    def delete_resume_bank_project(project_id: str) -> dict[str, Any]:
        try:
            bank = resume_bank.delete_project_yaml(resolved_bank_dir, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated(
            f"Resume bank project '{project_id}' deleted via dashboard"
        )
        layout_check = _run_and_sync_layout_check()
        return {
            "deleted": True,
            "id": project_id,
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
        }

    @app.get("/api/resume-bank/template")
    def get_resume_bank_template() -> dict[str, Any]:
        user_tpl = resolved_bank_dir / "template.tex"
        is_custom = user_tpl.is_file()
        active_path = user_tpl if is_custom else resume_bank.DEFAULT_TEMPLATE_PATH
        if not active_path.is_file():
            raise HTTPException(status_code=404, detail=f"Template file not found: {active_path}")
        default_content = (
            resume_bank.DEFAULT_TEMPLATE_PATH.read_text(encoding="utf-8")
            if resume_bank.DEFAULT_TEMPLATE_PATH.is_file()
            else ""
        )
        return {
            "is_custom": is_custom,
            "content": active_path.read_text(encoding="utf-8"),
            "default_content": default_content,
        }

    @app.put("/api/resume-bank/template")
    def update_resume_bank_template(body: ResumeBankTemplateUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_template_tex(resolved_bank_dir, body.content)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank custom template.tex updated via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {
            "is_custom": True,
            "content": bank.template_path.read_text(encoding="utf-8"),
            **notify_info,
            "layout_check": layout_check,
        }

    @app.delete("/api/resume-bank/template")
    def delete_resume_bank_template() -> dict[str, Any]:
        try:
            bank = resume_bank.reset_template_tex(resolved_bank_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank template reset to default via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {
            "is_custom": False,
            "content": bank.template_path.read_text(encoding="utf-8"),
            **notify_info,
            "layout_check": layout_check,
        }

    @app.post("/api/resume-bank/import-tex")
    def import_resume_bank_tex(body: ResumeBankImportTexRequest) -> dict[str, Any]:
        tex_raw = (body.tex_content or "").strip()
        if not tex_raw:
            raise HTTPException(status_code=422, detail="tex_content must be non-empty.")

        from resume_agent.apply.llm_client import LLMClientError
        from resume_agent.ops import import_resume

        with tempfile.TemporaryDirectory(prefix="rb_import_") as tmp_str:
            tmp_root = Path(tmp_str)
            src_tex = tmp_root / "import_resume.tex"
            src_tex.write_text(body.tex_content, encoding="utf-8")
            staged_bank = tmp_root / "staged_bank"
            try:
                summary = import_resume.import_tex_to_resume_bank(
                    src_tex,
                    staged_bank,
                    smart=bool(body.smart_import),
                    force=True,
                    llm_client=llm_client,
                )
                tpl_text = (staged_bank / "template.tex").read_text(encoding="utf-8")
                resume_bank.validate_template_tex(tpl_text)
            except (
                resume_bank.ResumeBankValidationError,
                LLMClientError,
                ValueError,
                json.JSONDecodeError,
                FileNotFoundError,
                FileExistsError,
            ) as exc:
                raise HTTPException(status_code=422, detail=f"LaTeX import failed: {exc}") from exc

            resolved_bank_dir.mkdir(parents=True, exist_ok=True)
            projects_dir = (resolved_bank_dir / "projects").resolve()
            projects_dir.mkdir(parents=True, exist_ok=True)

            for fname in ("bank.yaml", "experience.yaml", "education.yaml", "skills.yaml", "template.tex"):
                resume_bank._atomic_write_text(
                    resolved_bank_dir / fname,
                    (staged_bank / fname).read_text(encoding="utf-8"),
                )

            staged_projects = staged_bank / "projects"
            new_project_names: set[str] = set()
            for pfile in sorted(staged_projects.glob("*.yaml")) + sorted(staged_projects.glob("*.yml")):
                new_project_names.add(pfile.name)
                resume_bank._atomic_write_text(
                    projects_dir / pfile.name,
                    pfile.read_text(encoding="utf-8"),
                )

            for old_p in list(projects_dir.glob("*.yaml")) + list(projects_dir.glob("*.yml")):
                if old_p.name not in new_project_names:
                    old_p.unlink()

        bank = resume_bank.load_resume_bank(resolved_bank_dir, validate_latex=True)
        _sync_profile_from_resume_bank(bank)
        notify_info = _notify_profile_outdated("Resume bank imported from pasted .tex via dashboard")
        layout_check = _run_and_sync_layout_check()
        return {
            "import_summary": summary,
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
        }

    @app.post("/api/resume-bank/preview")
    def preview_resume_bank(
        body: Optional[ResumeBankPreviewRequest] = Body(default=None),
    ) -> Response:
        req = body if body is not None else ResumeBankPreviewRequest()
        mode = (req.mode or "default").strip().lower()
        if mode not in ("default", "all"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid preview mode '{mode}'. Allowed: ['default', 'all'].",
            )

        effective_max_pages = (
            _resolve_effective_max_pages(resolved_settings_cfg)
            if mode == "default"
            else None
        )
        try:
            pdf_bytes, pages, fill_ratio = resume_bank.compile_staged_bank_preview(
                resolved_bank_dir,
                compile_fn=lambda tex_source: _compile_preview_pdf(
                    tex_source,
                    pdflatex_exe=pdflatex_exe,
                ),
                bank_payload=req.bank,
                experience_payload=req.experiences,
                education_payload=req.educations,
                skills_payload=req.skills,
                publications_payload=req.publications,
                project_payload=req.project,
                project_target_id=req.project_target_id,
                template_tex=req.template_tex,
                mode=mode,
                max_pages=effective_max_pages,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        headers = {
            "Content-Disposition": 'inline; filename="resume_preview.pdf"',
            "X-Resume-Preview-Pages": str(pages),
            "X-Resume-Preview-Mode": mode,
        }
        if fill_ratio is not None:
            headers["X-Resume-Preview-Fill-Ratio"] = str(fill_ratio)
        return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)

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
        "--settings-path",
        type=Path,
        default=None,
        help="Path to settings.yaml configuration file (default: user_data/config/settings.yaml).",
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

    if args.settings_path is not None:
        settings_cfg = config_loader.load_settings(args.settings_path, missing_ok=True)
    elif args.apply_config_path is not None:
        settings_cfg = config_loader.load_apply_config(args.apply_config_path)
    else:
        settings_cfg = config_loader.load_settings(None, missing_ok=True)
    dash_cfg = settings_cfg.get("dashboard") or {}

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
        settings_path=args.settings_path,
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
