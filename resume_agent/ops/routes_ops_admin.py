"""FastAPI router for Operations admin, reset, backup, digest, health-check, and scheduler endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
import yaml

from resume_agent.core import config_loader, db, ops_utils, resume_bank
from resume_agent.core.db.connection import get_connection
from resume_agent.ops import init_workspace, reset_data, setup_scheduler
from resume_agent.ops.dashboard_context import DashboardContext, resolve_dir_against_root
from resume_agent.ops.dashboard_schemas import (
    DestructiveResetRequest,
    QuickSettingsRequest,
    RestoreBackupRequest,
    SchedulerInstallRequest,
)


def _mtime_iso(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).replace(microsecond=0).isoformat()


def _verify_sqlite_integrity(db_file: Path) -> None:
    try:
        conn = get_connection(db_file)
    except sqlite3.Error as exc:
        raise HTTPException(status_code=422, detail=f"Invalid SQLite backup file: {exc}") from exc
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


def create_ops_admin_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/ops/* admin, backup, digest, reset, and scheduler endpoints."""
    router = APIRouter(tags=["operations"])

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
                project_root=ctx.project_root,
                db_path=ctx.db_path,
                dry_run=False,
                settings_path=ctx.resolved_settings_cfg if ctx.settings_path is not None else None,
                operations_path=ctx.operations_path,
                apply_config_path=ctx.resolved_apply_cfg if ctx.apply_config_path is not None else None,
                **extra_kwargs,
            )
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/ops/runs")
    def list_ops_runs(limit: int = Query(default=20, ge=1, le=200)) -> dict[str, Any]:
        items = db.list_pipeline_runs(limit=limit, db_path=ctx.db_path)
        return {"items": items, "total": len(items)}

    @router.get("/api/ops/digest/latest")
    def get_latest_digest(file: Optional[str] = None) -> dict[str, Any]:
        return ctx.read_jailed_digest(requested_file=file)

    @router.get("/api/ops/digest/{filename:path}")
    def get_named_digest(filename: str) -> dict[str, Any]:
        return ctx.read_jailed_digest(requested_file=filename)

    @router.post("/api/ops/backup")
    def run_ops_backup() -> dict[str, Any]:
        live_cfg = ctx.load_live_settings()
        target_backup_dir = ctx.get_backup_dir()
        keep_count = int(live_cfg["maintenance"]["backup_keep_count"])
        try:
            backup_path = ops_utils.backup_database(
                ctx.db_path,
                target_backup_dir,
                keep_count=keep_count,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "filename": backup_path.name,
            "timestamp": db.utc_now_iso(),
        }

    @router.post("/api/ops/run-daily")
    def run_ops_daily() -> dict[str, Any]:
        live_cfg = ctx.load_live_settings()
        target_lock_path = resolve_dir_against_root(
            live_cfg["pipeline"]["lockfile_path"],
            ctx.project_root,
        )
        lock = ops_utils.PipelineLock(target_lock_path)
        try:
            lock.acquire()
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            lock.release()

        bat_path = ctx.project_root / "run_pipeline.bat"
        argv = ["cmd.exe", "/k", "call", str(bat_path), "--trigger", "dashboard"]
        proc = ctx.popen_fn(
            argv,
            cwd=str(ctx.project_root),
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        return {
            "spawned": True,
            "trigger": "dashboard",
            "command": subprocess.list2cmdline(argv),
            "pid": getattr(proc, "pid", None),
        }

    @router.post("/api/ops/reset/pipeline-data")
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

    @router.post("/api/ops/reset/pipeline-metadata")
    def reset_pipeline_metadata_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(body, reset_data.clear_pipeline_metadata)
        return {
            "reset": "pipeline_metadata",
            "deleted_counts": dict(result.get("deleted_counts") or {}),
            "total_deleted": int(result.get("total_deleted", 0)),
        }

    @router.post("/api/ops/reset/user-data")
    def reset_user_data_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(
            body,
            reset_data.reset_all_including_user_data,
            user_dir=ctx.resolved_user_dir,
            include_browser_profile=bool(body.include_browser_profile) if body else False,
        )
        return {
            "reset": "user_data",
            "removed_dirs": [str(p) for p in (result.get("removed_dirs") or [])],
            "removed_files": [str(p) for p in (result.get("removed_files") or [])],
            "restored_files": [str(p) for p in (result.get("restored_files") or [])],
            "errors": list(result.get("errors") or []),
        }

    @router.post("/api/ops/reset/answer-pool")
    def reset_answer_pool_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        result = _run_destructive_reset(body, reset_data.reset_answer_pool)
        return {
            "reset": "answer_pool",
            "deleted_count": int(result.get("deleted_count", 0)),
        }

    @router.post("/api/ops/reset/job-history")
    def reset_job_history_endpoint(
        body: Optional[DestructiveResetRequest] = Body(default=None),
    ) -> dict[str, Any]:
        """Clears scraped jobs, pipeline/discovery runs, and logs while preserving user_data/ and answer_pool."""
        if body is None or body.confirm is not True:
            raise HTTPException(
                status_code=400,
                detail="Confirmation required: pass {'confirm': true}.",
            )
        import shutil

        root_res = ctx.project_root.resolve()
        settings_arg = ctx.resolved_settings_cfg if ctx.settings_path is not None else None
        apply_arg = ctx.resolved_apply_cfg if ctx.apply_config_path is not None else None
        include_browser = bool(body.include_browser_profile) if body else False

        targets = reset_data.collect_reset_targets(
            root_res,
            db_path=ctx.db_path,
            include_browser_profile=include_browser,
            settings_path=settings_arg,
            operations_path=ctx.operations_path,
            apply_config_path=apply_arg,
        )
        try:
            reset_data._assert_no_active_pipeline(targets["lock_candidates"], dry_run=False)
        except ops_utils.PipelineAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        resolved_db = reset_data._resolve_safe_db_path(root_res, ctx.db_path).resolve()
        db_keep_paths = {
            resolved_db,
            Path(f"{resolved_db}-wal"),
            Path(f"{resolved_db}-shm"),
            Path(f"{resolved_db}-journal"),
        }

        removed_dirs: list[str] = []
        removed_files: list[str] = []
        errors: list[str] = []

        for f_path in targets["files"]:
            try:
                if f_path.resolve() in db_keep_paths:
                    continue
                f_path.unlink(missing_ok=True)
                removed_files.append(str(f_path))
            except OSError as exc:
                errors.append(f"{f_path}: {exc}")

        for d_path in targets["dirs"]:
            try:
                shutil.rmtree(d_path)
                removed_dirs.append(str(d_path))
            except OSError as exc:
                errors.append(f"{d_path}: {exc}")

        deleted_rows = 0
        if resolved_db.is_file():
            def _clear_history_tx(conn: sqlite3.Connection) -> int:
                rows = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' AND name != 'answer_pool'"
                ).fetchall()
                total = 0
                for row in rows:
                    tbl = str(row[0])
                    cnt = int(conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
                    conn.execute(f'DELETE FROM "{tbl}"')
                    total += cnt
                return total

            deleted_rows = int(db._run_write_transaction(resolved_db, _clear_history_tx))

        return {
            "reset": "job_history",
            "removed_dirs": removed_dirs,
            "removed_files": removed_files,
            "deleted_rows": deleted_rows,
            "preserved": ["user_data", "answer_pool"],
            "errors": errors,
        }

    @router.patch("/api/ops/quick-settings")
    def quick_settings_endpoint(
        body: QuickSettingsRequest,
    ) -> dict[str, Any]:
        settings_updated = False
        filters_updated = False

        settings_data = ctx.load_live_settings()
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
                    str(ctx.resolved_settings_cfg),
                )
            except config_loader.ConfigValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            ctx.resolved_settings_cfg.parent.mkdir(parents=True, exist_ok=True)
            resume_bank._atomic_write_text(
                ctx.resolved_settings_cfg,
                yaml.safe_dump(validated_settings, sort_keys=False, allow_unicode=True),
            )
            settings_data = validated_settings
            settings_updated = True

        tpl_filters = ctx.project_root / "templates" / "config" / "filters.example.yaml"
        filters_source = (
            ctx.resolved_filters_cfg
            if ctx.resolved_filters_cfg.is_file()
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
                profiles[active_name]["min_resume_match_score"] = int(eff_min_resume)
            if eff_min_llm is not None:
                profiles[active_name]["min_llm_fit_score"] = int(eff_min_llm)
            try:
                validated_filters = config_loader.validate_filters_data(
                    filters_data,
                    str(ctx.resolved_filters_cfg),
                )
            except config_loader.ConfigValidationError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            ctx.resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
            resume_bank._atomic_write_text(
                ctx.resolved_filters_cfg,
                yaml.safe_dump(validated_filters, sort_keys=False, allow_unicode=True),
            )
            filters_data = validated_filters
            filters_updated = True

        pipe_cfg = settings_data.get("pipeline") or {}
        workspace_ok = (
            ctx.resolved_profile.is_file()
            and ctx.resolved_filters_cfg.is_file()
            and ctx.resolved_sources_cfg.is_file()
            and ctx.resolved_settings_cfg.is_file()
        )
        summary = db.get_dashboard_summary(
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
        return {
            "ok": True,
            "settings_updated": settings_updated,
            "filters_updated": filters_updated,
            "settings": settings_data,
            "filters": filters_data,
            "summary": summary,
        }

    @router.get("/api/ops/backups")
    def list_backups_endpoint() -> dict[str, Any]:
        target_backup_dir = ctx.get_backup_dir()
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

    @router.delete("/api/ops/backups")
    def delete_all_backups_endpoint() -> dict[str, Any]:
        target_backup_dir = ctx.get_backup_dir()
        if not target_backup_dir.is_dir():
            return {"ok": True, "deleted": [], "deleted_count": 0}

        backup_root = target_backup_dir.resolve()
        active_db_resolved = ctx.db_path.resolve()
        deleted: list[str] = []

        for candidate in sorted(target_backup_dir.glob("*.db"), key=lambda p: p.name):
            try:
                if candidate.parent.resolve() != backup_root:
                    continue
                if candidate.name in (".", "..") or Path(candidate.name).name != candidate.name:
                    continue
                if not candidate.name.lower().endswith(".db"):
                    continue
                resolved = candidate.resolve()
                if not resolved.is_relative_to(backup_root) or resolved == backup_root:
                    continue
                if resolved == active_db_resolved:
                    continue
                if not resolved.is_file():
                    continue
                candidate.unlink()
                deleted.append(candidate.name)
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to delete backup '{candidate.name}': {exc}",
                ) from exc

        return {
            "ok": True,
            "deleted": deleted,
            "deleted_count": len(deleted),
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

        target_backup_dir = ctx.get_backup_dir()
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

        ctx.ensure_idle_and_unlocked()
        _verify_sqlite_integrity(candidate)

        safety_backup_name = ""
        if ctx.db_path.exists():
            live_cfg = ctx.load_live_settings()
            configured_keep = int(live_cfg["maintenance"]["backup_keep_count"])
            existing_db_count = (
                sum(1 for p in target_backup_dir.glob("*.db") if p.is_file())
                if target_backup_dir.is_dir()
                else 0
            )
            safety_path = ops_utils.backup_database(
                ctx.db_path,
                target_backup_dir,
                keep_count=max(configured_keep + 1, existing_db_count + 2),
            )
            safety_backup_name = safety_path.name

        ctx.db_path.parent.mkdir(parents=True, exist_ok=True)
        src_conn = get_connection(candidate)
        dst_conn = get_connection(ctx.db_path)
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
        target_digest_dir = ctx.get_digest_dir()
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
            project_root=ctx.project_root,
            user_dir=ctx.resolved_user_dir,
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
            "batch_path": ctx.project_root / "run_pipeline.bat",
        }
        if ctx.settings_path is not None:
            kwargs["settings_path"] = ctx.resolved_settings_cfg
        elif ctx.operations_path is not None:
            kwargs["operations_path"] = ctx.operations_path
        if ctx.scheduler_runner is not None:
            kwargs["runner"] = ctx.scheduler_runner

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
