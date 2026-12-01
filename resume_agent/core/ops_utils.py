"""Operational hardening utilities: PID lockfile, atomic SQLite backup, and rotating logging."""

from __future__ import annotations

import ctypes
import errno
import json
import logging
import logging.handlers
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from resume_agent import PROJECT_ROOT

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_LOCK_RETRY_LIMIT = 5


class PipelineAlreadyRunningError(RuntimeError):
    """Raised when another active pipeline run already holds the lockfile."""

    def __init__(
        self,
        message: Optional[str] = None,
        *,
        pid: Optional[int] = None,
        started_at: Optional[str] = None,
        lock_path: Optional[Path | str] = None,
    ) -> None:
        self.pid = pid
        self.started_at = started_at
        self.lock_path = Path(lock_path) if lock_path is not None else None
        if message is None:
            message = (
                f"Pipeline is already running (pid={pid}, started_at={started_at}, "
                f"lock_path={self.lock_path})."
            )
        super().__init__(message)


def _get_win32_kernel32():
    """Returns kernel32 WinDLL configured with 64-bit-safe argtypes/restype and use_last_error."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def is_pid_alive(pid: int) -> bool:
    """Checks whether a process ID is currently alive in a Windows- and POSIX-safe way."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid > 0xFFFFFFFF:
        return False

    if sys.platform == "win32" or os.name == "nt":
        from ctypes import wintypes

        kernel32 = _get_win32_kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            exit_code = wintypes.DWORD(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            return exit_code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        if exc.errno == errno.EPERM:
            return True
        return False
    return True


class PipelineLock:
    """Single-instance lockfile using atomic creation and stale-PID recovery."""

    def __init__(self, lock_path: Path | str) -> None:
        self.lock_path = Path(lock_path)
        self._acquired = False
        self._owner_pid: Optional[int] = None
        self._owner_started_at: Optional[str] = None

    def acquire(self) -> "PipelineLock":
        """Acquires the lockfile, recovering from stale/corrupt locks or raising if active."""
        if self._acquired:
            return self

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(_LOCK_RETRY_LIMIT):
            payload = {
                "pid": os.getpid(),
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                self._handle_existing_lock()
                continue

            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)
            except Exception:
                self.lock_path.unlink(missing_ok=True)
                raise

            self._acquired = True
            self._owner_pid = payload["pid"]
            self._owner_started_at = payload["started_at"]
            return self

        raise PipelineAlreadyRunningError(
            f"Unable to acquire lockfile after {_LOCK_RETRY_LIMIT} attempts: {self.lock_path}",
            lock_path=self.lock_path,
        )

    def _handle_existing_lock(self) -> None:
        """Inspects an existing lockfile; raises if live, unlinks if stale or corrupt."""
        try:
            raw_text = self.lock_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            self.lock_path.unlink(missing_ok=True)
            return

        try:
            data: Any = json.loads(raw_text)
        except (json.JSONDecodeError, ValueError):
            self.lock_path.unlink(missing_ok=True)
            return

        if not isinstance(data, dict):
            self.lock_path.unlink(missing_ok=True)
            return

        pid = data.get("pid")
        started_at = data.get("started_at")
        if isinstance(pid, int) and not isinstance(pid, bool) and is_pid_alive(pid):
            raise PipelineAlreadyRunningError(
                pid=pid,
                started_at=started_at if isinstance(started_at, str) else None,
                lock_path=self.lock_path,
            )

        self.lock_path.unlink(missing_ok=True)

    def release(self) -> None:
        """Removes the lockfile if it is still owned by this lock instance."""
        if not self._acquired:
            return
        try:
            if self.lock_path.exists():
                try:
                    data = json.loads(self.lock_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError, ValueError):
                    data = None
                if (
                    isinstance(data, dict)
                    and data.get("pid") == self._owner_pid
                    and data.get("started_at") == self._owner_started_at
                ):
                    self.lock_path.unlink(missing_ok=True)
        finally:
            self._acquired = False
            self._owner_pid = None
            self._owner_started_at = None

    def __enter__(self) -> "PipelineLock":
        return self.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


def backup_database(
    db_path: Path | str,
    backup_dir: Path | str,
    keep_count: int = 14,
) -> Path:
    """Performs an online atomic SQLite backup and prunes oldest backups beyond keep_count."""
    if isinstance(keep_count, bool) or not isinstance(keep_count, int) or keep_count < 1:
        raise ValueError(f"keep_count must be an integer >= 1, got {keep_count!r}.")

    src_path = Path(db_path)
    if not src_path.exists():
        raise FileNotFoundError(f"Database file not found: {src_path}")

    dest_dir = Path(backup_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = dest_dir / f"jobs_{stamp}.db"
    suffix = 1
    while candidate.exists():
        candidate = dest_dir / f"jobs_{stamp}_{suffix:02d}.db"
        suffix += 1

    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(candidate))
    try:
        src_conn.backup(dst_conn)
    except Exception:
        dst_conn.close()
        src_conn.close()
        candidate.unlink(missing_ok=True)
        raise
    else:
        dst_conn.close()
        src_conn.close()

    backups = sorted(
        (p for p in dest_dir.glob("jobs_*.db") if p.is_file()),
        key=lambda p: (p.stat().st_mtime, p.name),
    )
    excess = len(backups) - keep_count
    for old_backup in backups[: max(0, excess)]:
        old_backup.unlink(missing_ok=True)

    return candidate


def get_pipeline_logger(
    name: str = "pipeline",
    log_dir: Path | str = PROJECT_ROOT / "data" / "logs",
    max_bytes: int = 2097152,
    backup_count: int = 5,
) -> logging.Logger:
    """Configures a UTF-8 rotating file logger plus console output without duplicate handlers."""
    resolved_dir = Path(log_dir)
    resolved_dir.mkdir(parents=True, exist_ok=True)
    target_log_file = (resolved_dir / "pipeline.log").resolve()

    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    has_matching_file_handler = False
    has_console_handler = False

    for handler in list(logger.handlers):
        if isinstance(handler, logging.handlers.RotatingFileHandler):
            existing_path = Path(handler.baseFilename).resolve()
            if (
                existing_path == target_log_file
                and handler.maxBytes == max_bytes
                and handler.backupCount == backup_count
            ):
                has_matching_file_handler = True
            else:
                logger.removeHandler(handler)
                handler.flush()
                handler.close()
        elif isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            has_console_handler = True

    if not has_matching_file_handler:
        file_handler = logging.handlers.RotatingFileHandler(
            str(target_log_file),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    if not has_console_handler:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    return logger


def find_agy_executable(cli_command: str = "agy") -> Optional[str]:
    """Finds the agy CLI executable on PATH or in Windows %LOCALAPPDATA%\\agy\\bin."""
    on_path = shutil.which(cli_command)
    if on_path:
        return on_path

    if sys.platform != "win32" and os.name != "nt":
        return None

    if Path(cli_command).stem.lower() != "agy":
        return None

    local_app_data = (os.environ.get("LOCALAPPDATA") or "").strip()
    if not local_app_data:
        return None

    bin_dir = Path(local_app_data) / "agy" / "bin"
    for name in ("agy.exe", "agy.cmd"):
        candidate = bin_dir / name
        if candidate.is_file():
            return str(candidate)
    return None
