"""FastAPI dashboard application factory, middleware, static serving, and CLI entrypoint."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Optional, Sequence
import webbrowser

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
import uvicorn

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db
from resume_agent.ops import (
    quota_tracker as ops_quota_tracker,
    routes_ai_populate,
    routes_answer_pool,
    routes_boards,
    routes_config,
    routes_jobs,
    routes_jobs_sources,
    routes_notifications_quota,
    routes_ops_admin,
    routes_ops_tasks,
    routes_resume_bank,
    session_logs as ops_session_logs,
    task_runner as ops_task_runner,
)
from resume_agent.ops.dashboard_context import (
    DashboardContext,
    LOOPBACK_HOSTS,
    STATE_MUTATING_METHODS as _STATE_MUTATING_METHODS,
    check_csrf_request,
    resolve_dir_against_root as _resolve_dir_against_root,
    validate_loopback_host,
)
from resume_agent.ops.routes_jobs import format_launch_command as _format_launch_command

STATIC_DIR = Path(__file__).resolve().parent / "dashboard_static"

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

    ctx = DashboardContext(
        db_path=resolved_db,
        settings_path=Path(settings_path) if settings_path is not None else None,
        resolved_settings_cfg=resolved_settings_cfg,
        apply_config_path=Path(apply_config_path) if apply_config_path is not None else None,
        resolved_apply_cfg=resolved_apply_cfg,
        operations_path=Path(operations_path) if operations_path is not None else None,
        profile_path=Path(profile_path) if profile_path is not None else None,
        resolved_profile=resolved_profile,
        resolved_filters_cfg=resolved_filters_cfg,
        resolved_sources_cfg=resolved_sources_cfg,
        resolved_bank_dir=resolved_bank_dir,
        resolved_tailored_dir=resolved_tailored_dir,
        resolved_queue_dir=resolved_queue_dir,
        resolved_csv_path=resolved_csv_path,
        csv_path_override=csv_path,
        resolved_user_dir=resolved_user_dir,
        resolved_jobs_file=resolved_jobs_file,
        resolved_prompts_dir=resolved_prompts_dir,
        resolved_digest_dir_override=resolved_digest_dir_override,
        resolved_backup_dir_override=resolved_backup_dir_override,
        project_root=resolved_project_root,
        task_runner=active_task_runner,
        session_logs=active_session_logs,
        load_live_settings_fn=_load_live_settings,
        quota_tracker=ops_quota_tracker,
        llm_client=llm_client,
        pdflatex_exe=pdflatex_exe,
        popen_fn=popen_fn,
        scheduler_runner=scheduler_runner,
    )

    app = FastAPI(title="Resume & Apply Review Dashboard")
    app.state.ctx = ctx
    app.state.task_runner = active_task_runner
    app.state.session_logs = active_session_logs

    app.include_router(routes_ops_tasks.create_ops_tasks_router(ctx))
    app.include_router(routes_ops_admin.create_ops_admin_router(ctx))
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
        rejection = check_csrf_request(request)
        if rejection is not None:
            return rejection
        return await call_next(request)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def get_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Dashboard index.html not found.")
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))

    # Note: routes_jobs_sources is included before routes_jobs so static
    # /api/jobs/bulk and /api/jobs/export.csv routes resolve before /api/jobs/{job_id}.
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
            has_valid_pdf_fn=ctx.has_valid_pdf,
        )
    )
    app.include_router(routes_jobs.create_jobs_router(ctx))
    app.include_router(routes_answer_pool.create_answer_pool_router(ctx))
    app.include_router(routes_config.create_config_router(ctx))
    app.include_router(routes_ai_populate.create_ai_populate_router(ctx))
    app.include_router(routes_boards.create_boards_router(ctx))
    app.include_router(routes_resume_bank.create_resume_bank_router(ctx))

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
