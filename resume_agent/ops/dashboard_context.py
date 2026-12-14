"""Shared DashboardContext dataclass and centralized CSRF/path-jail helpers."""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import logging
from pathlib import Path
import subprocess
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import yaml

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, ops_utils, resume_bank, resume_health
from resume_agent.ops import quota_tracker as ops_quota_tracker
from resume_agent.ops import session_logs as ops_session_logs
from resume_agent.ops import task_runner as ops_task_runner

logger = logging.getLogger(__name__)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
ALLOWED_REQUEST_HOSTS = frozenset({"127.0.0.1", "localhost", "testserver"})
STATE_MUTATING_METHODS = frozenset({"POST", "PUT", "DELETE", "PATCH"})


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


def extract_host_header_hostname(raw_host: str) -> Optional[str]:
    """Extracts the hostname portion from an HTTP Host header."""
    candidate = (raw_host or "").strip()
    if not candidate or "/" in candidate or "@" in candidate or any(ch.isspace() for ch in candidate):
        return None
    try:
        return urlsplit(f"//{candidate}").hostname
    except ValueError:
        return None


def extract_origin_hostname(raw_origin: str) -> Optional[str]:
    """Extracts the hostname portion from an HTTP Origin header."""
    candidate = (raw_origin or "").strip()
    if not candidate:
        return None
    try:
        return urlsplit(candidate).hostname
    except ValueError:
        return None


def check_csrf_request(request: Request) -> Optional[JSONResponse]:
    """Validates Host, Origin, and Sec-Fetch-Site headers for mutating requests."""
    if request.method.upper() not in STATE_MUTATING_METHODS:
        return None

    host_name = extract_host_header_hostname(request.headers.get("host", ""))
    if host_name not in ALLOWED_REQUEST_HOSTS:
        return JSONResponse(status_code=403, content={"detail": "Forbidden host header."})

    origin_header = request.headers.get("origin")
    if origin_header is not None:
        origin_host = extract_origin_hostname(origin_header)
        if origin_host not in LOOPBACK_HOSTS:
            return JSONResponse(status_code=403, content={"detail": "Forbidden cross-origin request."})

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        return JSONResponse(status_code=403, content={"detail": "Forbidden cross-site request."})

    return None


def resolve_dir_against_root(raw_dir: Path | str, project_root: Path) -> Path:
    """Resolves a directory path relative to project_root unless already absolute."""
    p = Path(raw_dir)
    return (project_root / p).resolve() if not p.is_absolute() else p.resolve()


def resolve_job_pdf_path(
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


def has_valid_pdf(
    job: dict[str, Any],
    project_root: Path,
    tailored_dir_resolved: Path,
) -> bool:
    """Returns True if the job has an existing tailored PDF inside the tailored_dir jail."""
    _, in_jail, exists = resolve_job_pdf_path(job, project_root, tailored_dir_resolved)
    return bool(in_jail and exists)


def read_jailed_digest(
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


@dataclass
class DashboardContext:
    """Centralized application context attached to app.state.ctx."""

    db_path: Path
    settings_path: Optional[Path]
    resolved_settings_cfg: Path
    apply_config_path: Optional[Path]
    resolved_apply_cfg: Path
    operations_path: Optional[Path]
    profile_path: Optional[Path]
    resolved_profile: Path
    resolved_filters_cfg: Path
    resolved_sources_cfg: Path
    resolved_bank_dir: Path
    resolved_tailored_dir: Path
    resolved_queue_dir: Path
    resolved_csv_path: Path
    csv_path_override: Optional[Path | str]
    resolved_user_dir: Path
    resolved_jobs_file: Path
    resolved_prompts_dir: Path
    resolved_digest_dir_override: Optional[Path]
    resolved_backup_dir_override: Optional[Path]
    project_root: Path
    task_runner: ops_task_runner.TaskRunner
    session_logs: ops_session_logs.SessionLogStore
    load_live_settings_fn: Callable[[], dict[str, Any]]
    quota_tracker: Any = ops_quota_tracker
    llm_client: Any = None
    pdflatex_exe: Optional[str] = None
    popen_fn: Any = subprocess.Popen
    scheduler_runner: Any = None

    def load_live_settings(self) -> dict[str, Any]:
        """Loads live merged settings via the configured loader."""
        return self.load_live_settings_fn()

    def get_digest_dir(self) -> Path:
        """Returns the resolved digest directory (override or from live settings)."""
        if self.resolved_digest_dir_override is not None:
            return self.resolved_digest_dir_override
        live_cfg = self.load_live_settings()
        return resolve_dir_against_root(live_cfg["pipeline"]["digest_dir"], self.project_root)

    def get_backup_dir(self) -> Path:
        """Returns the resolved backup directory (override or from live settings)."""
        if self.resolved_backup_dir_override is not None:
            return self.resolved_backup_dir_override
        live_cfg = self.load_live_settings()
        return resolve_dir_against_root(live_cfg["maintenance"]["backup_dir"], self.project_root)

    def get_lock_path(self) -> Path:
        """Returns the resolved pipeline lockfile path from live settings."""
        live_cfg = self.load_live_settings()
        return resolve_dir_against_root(live_cfg["pipeline"]["lockfile_path"], self.project_root)

    def ensure_idle_and_unlocked(self, action: Optional[str] = None) -> Path:
        """Verifies no conflicting task is running and the pipeline lockfile is free."""
        if action is not None:
            try:
                self.task_runner.check_conflict(action)
            except ops_task_runner.TaskAlreadyRunningError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif self.task_runner.is_running():
            raise HTTPException(
                status_code=409,
                detail="An operations background task is already running.",
            )
        lock_path = self.get_lock_path()
        if not self.task_runner.is_running():
            lock = ops_utils.PipelineLock(lock_path)
            try:
                lock.acquire()
            except ops_utils.PipelineAlreadyRunningError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            finally:
                lock.release()
        return lock_path

    def get_settings_write_target(self) -> Path:
        """Returns the target path for writing settings."""
        if self.settings_path is not None:
            return self.resolved_settings_cfg
        return self.resolved_settings_cfg

    def get_apply_write_target(self) -> Path:
        """Returns the target path for writing apply settings."""
        if self.apply_config_path is not None:
            return self.resolved_apply_cfg
        if self.settings_path is not None:
            return self.resolved_settings_cfg
        return self.resolved_settings_cfg

    def resolve_effective_max_pages(self) -> int:
        """Resolves effective max_resume_pages from settings."""
        try:
            settings = config_loader.load_settings(self.resolved_settings_cfg, missing_ok=True)
        except (FileNotFoundError, config_loader.ConfigValidationError, OSError):
            return 1
        return config_loader.get_effective_max_resume_pages(settings)

    def resolve_job_pdf_path(self, job: dict[str, Any]) -> tuple[Optional[Path], bool, bool]:
        """Resolves a job's PDF path within the tailored_dir jail."""
        return resolve_job_pdf_path(job, self.project_root, self.resolved_tailored_dir)

    def has_valid_pdf(self, job: dict[str, Any]) -> bool:
        """Checks whether a job has a valid jailed PDF on disk."""
        return has_valid_pdf(job, self.project_root, self.resolved_tailored_dir)

    def read_jailed_digest(self, requested_file: Optional[str] = None) -> dict[str, Any]:
        """Reads a digest file strictly inside the digest directory jail."""
        return read_jailed_digest(self.get_digest_dir(), requested_file=requested_file)

    def check_csrf(self, request: Request) -> Optional[JSONResponse]:
        """Checks CSRF headers on a FastAPI request."""
        return check_csrf_request(request)

    def load_filters_or_default(self) -> dict[str, Any]:
        """Loads filters.yaml or falls back to template/default filters."""
        if self.resolved_filters_cfg.is_file():
            return config_loader.load_filters(self.resolved_filters_cfg)
        tpl_filters = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
        if tpl_filters.is_file():
            return config_loader.load_filters(tpl_filters)
        return config_loader.validate_filters_data(
            {"active_profile": "default", "profiles": {"default": {}}},
            str(self.resolved_filters_cfg),
        )

    def load_sources_or_default(self) -> dict[str, Any]:
        """Loads sources.yaml or falls back to template/default sources."""
        if self.resolved_sources_cfg.is_file():
            return config_loader.load_sources(self.resolved_sources_cfg)
        tpl_sources = PROJECT_ROOT / "templates" / "config" / "sources.example.yaml"
        if tpl_sources.is_file():
            return config_loader.load_sources(tpl_sources)
        return config_loader.validate_sources_data({}, str(self.resolved_sources_cfg))

    def notify_profile_outdated(self, note: str = "") -> dict[str, Any]:
        """Raises a profile_outdated notification if notifications module is available."""
        del note
        try:
            notif_mod = importlib.import_module("resume_agent.ops.notifications")
            notif_mod.raise_profile_outdated_notification(self.db_path)
        except ImportError:
            pass
        return {"profile_outdated_notified": True}

    def run_and_sync_layout_check(self) -> dict[str, Any]:
        """Evaluates resume layout and syncs overflow notification state."""
        max_pages = self.resolve_effective_max_pages()
        result = resume_health.evaluate_resume_layout(
            self.resolved_bank_dir,
            max_pages=max_pages,
        )
        try:
            notif_mod = importlib.import_module("resume_agent.ops.notifications")
            if result["ok"]:
                clear_fn = getattr(notif_mod, "clear_notification", None)
                key = getattr(notif_mod, "RESUME_LAYOUT_OVERFLOW_KEY", "resume_layout_overflow")
                if callable(clear_fn):
                    clear_fn(self.db_path, key)
            else:
                raise_fn = getattr(notif_mod, "raise_resume_layout_notification", None)
                if callable(raise_fn):
                    raise_fn(
                        self.db_path,
                        offending_subtab=result.get("offending_subtab") or "header",
                        summary=result.get("summary") or "Resume layout issue detected.",
                    )
        except ImportError:
            pass
        return result

    def sync_profile_from_resume_bank(self, bank: resume_bank.ResumeBank) -> bool:
        """Safely syncs derived fields from Resume Bank into profile.yaml without clobbering EEO/work auth."""
        if (
            self.profile_path is None
            and not self.resolved_profile.resolve().is_relative_to(self.resolved_user_dir.resolve())
        ):
            return False
        if not self.resolved_profile.is_file():
            return False
        try:
            from resume_agent.ops import init_workspace

            parsed = resume_bank.bank_to_profile_sync_dict(bank)
            return bool(
                init_workspace._sync_profile_from_parsed(
                    self.resolved_profile,
                    parsed,
                    overwrite_existing=True,
                )
            )
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.warning("Failed to sync profile from resume bank: %s", exc)
            return False
