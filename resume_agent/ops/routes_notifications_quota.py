"""FastAPI router for persistent notifications, AI quota tracking, and backup deletion."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, HTTPException, Query

from resume_agent.ops import notifications, quota_tracker


def _resolve_dir_against_root(raw_dir: Path | str, project_root: Path) -> Path:
    p = Path(raw_dir)
    return (project_root / p).resolve() if not p.is_absolute() else p.resolve()


def create_notifications_quota_router(
    *,
    resolved_db: Path,
    resolved_prompts_dir: Path,
    resolved_settings_cfg: Path,
    settings_path_provided: bool,
    project_root: Path,
    resolved_backup_dir_override: Optional[Path],
    load_live_settings_fn: Callable[[], dict[str, Any]],
) -> APIRouter:
    """Builds the APIRouter for notifications, AI quota, and backup deletion endpoints."""
    router = APIRouter()

    def _effective_settings_path() -> Optional[Path]:
        if settings_path_provided or resolved_settings_cfg.is_file():
            return resolved_settings_cfg
        return None

    def _get_backup_dir() -> Path:
        if resolved_backup_dir_override is not None:
            return resolved_backup_dir_override
        live_cfg = load_live_settings_fn()
        return _resolve_dir_against_root(live_cfg["maintenance"]["backup_dir"], project_root)

    @router.get("/api/notifications")
    def get_notifications_endpoint() -> dict[str, Any]:
        cached_quota = quota_tracker.get_cached_quota(settings_path=_effective_settings_path())
        if cached_quota is not None:
            notifications.sync_quota_exhausted_notification(
                db_path=resolved_db,
                quota_data=cached_quota,
            )
        items = notifications.get_active_notifications(
            db_path=resolved_db,
            prompts_dir=resolved_prompts_dir,
        )
        return {"notifications": items}

    @router.post("/api/notifications/{key}/dismiss")
    def dismiss_notification_endpoint(key: str) -> dict[str, Any]:
        try:
            notifications.dismiss_notification(db_path=resolved_db, key=key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/api/ops/quota")
    def get_quota_endpoint(refresh: bool = Query(default=False)) -> dict[str, Any]:
        quota = quota_tracker.get_quota(
            force_refresh=bool(refresh),
            settings_path=_effective_settings_path(),
        )
        notifications.sync_quota_exhausted_notification(
            db_path=resolved_db,
            quota_data=quota,
        )
        return quota

    @router.post("/api/ops/quota/refresh")
    def refresh_quota_endpoint() -> dict[str, Any]:
        quota = quota_tracker.refresh_quota(
            settings_path=_effective_settings_path(),
        )
        notifications.sync_quota_exhausted_notification(
            db_path=resolved_db,
            quota_data=quota,
        )
        return quota

    @router.delete("/api/ops/backups/{filename:path}")
    def delete_backup_endpoint(filename: str) -> dict[str, Any]:
        raw_name = (filename or "").strip()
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
                status_code=400,
                detail="Invalid backup path: resolves outside backups directory.",
            )
        if not candidate.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Backup file '{raw_name}' not found.",
            )

        candidate.unlink()
        return {"ok": True, "deleted": candidate.name}

    return router
