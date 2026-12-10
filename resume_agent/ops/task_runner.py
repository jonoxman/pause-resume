"""Thread-safe background subprocess manager for dashboard-launched operations."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
from typing import Any, Callable, Mapping, Optional, Sequence
import uuid

from resume_agent.core import ops_utils
from resume_agent.ops.session_logs import SessionLogStore


class TaskAlreadyRunningError(RuntimeError):
    """Raised when attempting to start a background task while one is already running."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _is_windows() -> bool:
    return sys.platform == "win32" or os.name == "nt"


def _terminate_process_tree(proc: Any) -> None:
    """Terminates a subprocess and its child process tree safely without shell invocation."""
    pid = getattr(proc, "pid", None)
    if _is_windows():
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and isinstance(proc, subprocess.Popen):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                shell=False,
            )
            return
        terminate = getattr(proc, "terminate", None)
        if callable(terminate):
            try:
                terminate()
            except OSError:
                pass
        kill = getattr(proc, "kill", None)
        if callable(kill):
            poll = getattr(proc, "poll", None)
            if not callable(poll) or poll() is None:
                try:
                    kill()
                except OSError:
                    pass
        return

    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and isinstance(proc, subprocess.Popen):
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=2.0)
                return
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
                return
        except OSError:
            pass

    terminate = getattr(proc, "terminate", None)
    if callable(terminate):
        try:
            terminate()
        except OSError:
            pass


def release_stale_lock_if_safe(
    lock_path: Optional[Path | str],
    *,
    expected_pid: Optional[int] = None,
) -> bool:
    """
    Removes `lock_path` only when it is missing a live owner PID (corrupt, dead PID,
    or matching an already-terminated `expected_pid`). Returns True if unlinked.
    """
    if lock_path is None:
        return False
    target = Path(lock_path)
    if not target.exists():
        return False

    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError:
        target.unlink(missing_ok=True)
        return True

    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        target.unlink(missing_ok=True)
        return True

    if not isinstance(data, dict):
        target.unlink(missing_ok=True)
        return True

    pid = data.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        target.unlink(missing_ok=True)
        return True

    if not ops_utils.is_pid_alive(pid):
        target.unlink(missing_ok=True)
        return True

    if expected_pid is not None and pid == expected_pid and not ops_utils.is_pid_alive(pid):
        target.unlink(missing_ok=True)
        return True

    return False


class TaskRunner:
    """Manages a single active background subprocess with rolling UTF-8 output capture."""

    def __init__(
        self,
        *,
        max_lines: int = 500,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        default_lock_path: Optional[Path | str] = None,
        session_logs: Optional[SessionLogStore] = None,
    ) -> None:
        if isinstance(max_lines, bool) or int(max_lines) < 1:
            raise ValueError(f"max_lines must be >= 1, got {max_lines!r}.")
        self._max_lines = int(max_lines)
        self._popen_fn = popen_fn
        self._default_lock_path = Path(default_lock_path) if default_lock_path is not None else None
        self._session_logs = session_logs
        self._lock = threading.Lock()
        self._task_id: Optional[str] = None
        self._log_id: Optional[str] = None
        self._name: Optional[str] = None
        self._status: str = "idle"
        self._started_at: Optional[str] = None
        self._exit_code: Optional[int] = None
        self._lines: deque[str] = deque(maxlen=self._max_lines)
        self._proc: Any = None
        self._reader_thread: Optional[threading.Thread] = None
        self._cancel_requested: bool = False
        self._current_lock_path: Optional[Path] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._status == "running"

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            payload: dict[str, Any] = {
                "running": self._status == "running",
                "task_id": self._task_id,
                "name": self._name,
                "status": self._status,
                "started_at": self._started_at,
                "exit_code": self._exit_code,
                "lines": list(self._lines),
            }
            if self._session_logs is not None:
                payload["log_id"] = self._log_id
            return payload

    def start(
        self,
        name: str,
        cmd: Sequence[str],
        *,
        cwd: Optional[Path | str] = None,
        env: Optional[Mapping[str, str]] = None,
        lock_path: Optional[Path | str] = None,
        label: Optional[str] = None,
        method: str = "POST",
        path: str = "",
    ) -> str:
        argv = [str(part) for part in cmd]
        if not argv:
            raise ValueError("cmd must not be empty.")

        with self._lock:
            if self._status == "running":
                raise TaskAlreadyRunningError(
                    f"Task '{self._name}' ({self._task_id}) is already running."
                )

            task_id = uuid.uuid4().hex[:12]
            child_env = os.environ.copy()
            child_env.setdefault("PYTHONUNBUFFERED", "1")
            child_env.setdefault("PYTHONIOENCODING", "utf-8")
            if env:
                for key, val in env.items():
                    child_env[str(key)] = str(val)

            popen_kwargs: dict[str, Any] = {
                "cwd": str(cwd) if cwd is not None else None,
                "env": child_env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "stdin": subprocess.DEVNULL,
                "shell": False,
            }
            if _is_windows():
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                popen_kwargs["start_new_session"] = True

            try:
                proc = self._popen_fn(argv, **popen_kwargs)
            except TypeError:
                popen_kwargs.pop("creationflags", None)
                popen_kwargs.pop("start_new_session", None)
                proc = self._popen_fn(argv, **popen_kwargs)

            self._task_id = task_id
            self._name = str(name)
            self._status = "running"
            self._started_at = _utc_now_iso()
            self._exit_code = None
            self._lines = deque(maxlen=self._max_lines)
            self._proc = proc
            self._cancel_requested = False
            self._current_lock_path = (
                Path(lock_path) if lock_path is not None else self._default_lock_path
            )
            self._log_id = (
                self._session_logs.create_entry(
                    name=str(name),
                    label=str(label or name),
                    method=method,
                    path=path,
                    status="running",
                )
                if self._session_logs is not None
                else None
            )

            reader = threading.Thread(
                target=self._read_output,
                args=(task_id, proc),
                name=f"ops-task-{task_id}",
                daemon=True,
            )
            self._reader_thread = reader
            reader.start()
            return task_id

    def _read_output(self, task_id: str, proc: Any) -> None:
        stream = getattr(proc, "stdout", None)
        try:
            if stream is not None:
                while True:
                    raw_line = stream.readline()
                    if not raw_line:
                        break
                    if isinstance(raw_line, (bytes, bytearray)):
                        line = bytes(raw_line).decode("utf-8", errors="replace").rstrip("\r\n")
                    else:
                        line = str(raw_line).rstrip("\r\n")
                    with self._lock:
                        if self._task_id == task_id:
                            self._lines.append(line)
                            log_id = self._log_id
                            session_logs = self._session_logs
                        else:
                            log_id = None
                            session_logs = None
                    if session_logs is not None and log_id is not None:
                        session_logs.append_line(log_id, line)
        except Exception as exc:
            err_line = f"[task_runner] output stream error: {exc}"
            with self._lock:
                if self._task_id == task_id:
                    self._lines.append(err_line)
                    log_id = self._log_id
                    session_logs = self._session_logs
                else:
                    log_id = None
                    session_logs = None
            if session_logs is not None and log_id is not None:
                session_logs.append_line(log_id, err_line)
        finally:
            if stream is not None:
                close_fn = getattr(stream, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

        rc: Optional[int] = None
        wait_fn = getattr(proc, "wait", None)
        if callable(wait_fn):
            try:
                raw_rc = wait_fn()
                if isinstance(raw_rc, int) and not isinstance(raw_rc, bool):
                    rc = raw_rc
            except Exception:
                rc = None

        with self._lock:
            if self._task_id != task_id:
                return
            lock_path = self._current_lock_path
            killed_pid = getattr(proc, "pid", None)
            was_cancelled = self._cancel_requested or self._status == "cancelled"

        if was_cancelled or (rc is not None and rc != 0):
            release_stale_lock_if_safe(lock_path, expected_pid=killed_pid)

        with self._lock:
            if self._task_id != task_id:
                return
            self._exit_code = rc
            if self._cancel_requested or self._status == "cancelled":
                self._status = "cancelled"
            elif rc == 0 or rc is None:
                self._status = "completed"
            else:
                self._status = "failed"
            self._proc = None
            final_status = self._status
            log_id = self._log_id
            session_logs = self._session_logs

        if session_logs is not None and log_id is not None:
            session_logs.finish_entry(log_id, final_status, exit_code=rc)

        try:
            from resume_agent.ops import quota_tracker

            quota_tracker.refresh_quota_async()
        except Exception:
            pass

    def cancel(self, *, timeout_sec: float = 5.0) -> bool:
        with self._lock:
            if self._status != "running" or self._proc is None:
                return False
            self._cancel_requested = True
            proc = self._proc
            task_id = self._task_id
            reader = self._reader_thread
            lock_path = self._current_lock_path
            killed_pid = getattr(proc, "pid", None)

        _terminate_process_tree(proc)

        wait_fn = getattr(proc, "wait", None)
        if callable(wait_fn):
            try:
                wait_fn(timeout=timeout_sec)
            except Exception:
                pass

        if reader is not None and reader.is_alive():
            reader.join(timeout=2.0)

        release_stale_lock_if_safe(lock_path, expected_pid=killed_pid)

        with self._lock:
            if self._task_id == task_id:
                self._status = "cancelled"
                if self._exit_code is None:
                    poll_fn = getattr(proc, "poll", None)
                    if callable(poll_fn):
                        polled = poll_fn()
                        if isinstance(polled, int) and not isinstance(polled, bool):
                            self._exit_code = polled
                self._proc = None
                log_id = self._log_id
                exit_code = self._exit_code
                session_logs = self._session_logs
            else:
                log_id = None
                exit_code = None
                session_logs = None

        if session_logs is not None and log_id is not None:
            session_logs.finish_entry(
                log_id,
                "cancelled",
                exit_code=exit_code,
                summary_lines=["[task_runner] Task cancelled by user."],
            )

        return True

    def wait(self, timeout_sec: Optional[float] = None) -> dict[str, Any]:
        """Waits for the current reader thread to finish (useful in tests)."""
        with self._lock:
            reader = self._reader_thread
        if reader is not None and reader.is_alive():
            reader.join(timeout=timeout_sec)
        return self.get_status()
