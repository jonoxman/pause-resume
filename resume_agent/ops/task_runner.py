"""Thread-safe background subprocess manager for dashboard-launched operations."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
from typing import Any, Callable, Mapping, Optional, Sequence
import uuid

from resume_agent.core import db as core_db, ops_utils
from resume_agent.core.models import TaskStatusPayload
from resume_agent.ops.session_logs import SessionLogStore

logger = logging.getLogger(__name__)


class TaskAlreadyRunningError(RuntimeError):
    """Raised when attempting to start a background task while a conflicting task is running."""


KNOWN_ACTIONS: frozenset[str] = frozenset(
    {
        "initialize",
        "discover",
        "prefilter",
        "ai-filter",
        "tailor",
        "batch-apply",
        "maintenance",
        "run-pipeline",
    }
)

TASK_CONFLICTS: dict[str, frozenset[str]] = {
    "run-pipeline": KNOWN_ACTIONS,
    "maintenance": frozenset(
        {"initialize", "discover", "prefilter", "ai-filter", "tailor", "maintenance", "run-pipeline"}
    ),
    "initialize": frozenset({"initialize", "maintenance", "run-pipeline"}),
    "discover": frozenset({"discover", "maintenance", "run-pipeline"}),
    "prefilter": frozenset({"prefilter", "maintenance", "run-pipeline"}),
    "ai-filter": frozenset({"ai-filter", "maintenance", "run-pipeline"}),
    "tailor": frozenset({"tailor", "maintenance", "run-pipeline"}),
    "batch-apply": frozenset({"batch-apply", "run-pipeline"}),
}


def normalize_action(name: str) -> str:
    """Maps a task name (e.g. 'discover:ats', 'run-agent') to its canonical action key."""
    raw = str(name or "").strip().lower()
    if raw == "run-agent":
        return "tailor"
    if ":" in raw:
        prefix = raw.split(":", 1)[0]
        if prefix in KNOWN_ACTIONS:
            return prefix
    return raw


def tasks_conflict(action_a: str, action_b: str) -> bool:
    """Returns True if two canonical action keys cannot run concurrently."""
    a = normalize_action(action_a)
    b = normalize_action(action_b)
    if a == b:
        return True
    if a not in TASK_CONFLICTS or b not in TASK_CONFLICTS:
        return True
    return b in TASK_CONFLICTS[a] or a in TASK_CONFLICTS[b]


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


@dataclass
class _TaskEntry:
    task_id: str
    action: str
    name: str
    status: str = "running"
    started_at: str = field(default_factory=_utc_now_iso)
    exit_code: Optional[int] = None
    lines: deque[str] = field(default_factory=deque)
    proc: Any = None
    reader_thread: Optional[threading.Thread] = None
    cancel_requested: bool = False
    lock_path: Optional[Path] = None
    log_id: Optional[str] = None

    def to_dict(self, include_log_id: bool = False) -> TaskStatusPayload:
        payload: TaskStatusPayload = {
            "running": self.status == "running",
            "task_id": self.task_id,
            "action": self.action,
            "name": self.name,
            "status": self.status,
            "started_at": self.started_at,
            "exit_code": self.exit_code,
            "lines": list(self.lines),
        }
        if include_log_id:
            payload["log_id"] = self.log_id
        return payload


class TaskRunner:
    """Manages concurrent background subprocesses with conflict checks and rolling UTF-8 output."""

    def __init__(
        self,
        *,
        max_lines: int = 500,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        default_lock_path: Optional[Path | str] = None,
        session_logs: Optional[SessionLogStore] = None,
        db_path: Optional[Path | str] = None,
        on_finish: Optional[Callable[[str, str, Optional[int]], None]] = None,
    ) -> None:
        if isinstance(max_lines, bool) or int(max_lines) < 1:
            raise ValueError(f"max_lines must be >= 1, got {max_lines!r}.")
        self._max_lines = int(max_lines)
        self._popen_fn = popen_fn
        self._default_lock_path = Path(default_lock_path) if default_lock_path is not None else None
        self._session_logs = session_logs
        self._db_path = Path(db_path) if db_path is not None else None
        self._on_finish = on_finish
        self._lock = threading.Lock()
        self._tasks: dict[str, _TaskEntry] = {}
        self._primary_action: Optional[str] = None

    @property
    def _log_id(self) -> Optional[str]:
        with self._lock:
            entry = self._select_primary_entry_locked()
            return entry.log_id if entry is not None else None

    def _select_primary_entry_locked(self) -> Optional[_TaskEntry]:
        if self._primary_action and self._primary_action in self._tasks:
            primary = self._tasks[self._primary_action]
            if primary.status == "running":
                return primary
        for entry in reversed(list(self._tasks.values())):
            if entry.status == "running":
                return entry
        if self._primary_action and self._primary_action in self._tasks:
            return self._tasks[self._primary_action]
        return None

    def is_running(self, action: Optional[str] = None) -> bool:
        with self._lock:
            if action is not None:
                key = normalize_action(action)
                entry = self._tasks.get(key)
                return entry is not None and entry.status == "running"
            return any(e.status == "running" for e in self._tasks.values())

    def active_pids(self) -> set[int]:
        with self._lock:
            pids: set[int] = set()
            for entry in self._tasks.values():
                if entry.status == "running" and entry.proc is not None:
                    pid = getattr(entry.proc, "pid", None)
                    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                        pids.add(pid)
            return pids

    def check_conflict(self, action: str) -> None:
        key = normalize_action(action)
        with self._lock:
            self._check_conflict_locked(key)

    def _check_conflict_locked(self, action_key: str) -> None:
        for running_key, entry in self._tasks.items():
            if entry.status != "running":
                continue
            if running_key == action_key:
                raise TaskAlreadyRunningError(
                    f"Task '{entry.name}' ({entry.task_id}) is already running."
                )
            if tasks_conflict(action_key, running_key):
                raise TaskAlreadyRunningError(
                    f"Action '{action_key}' conflicts with running task '{entry.name}' ({entry.task_id})."
                )

    def get_status(self) -> TaskStatusPayload:
        with self._lock:
            include_log_id = self._session_logs is not None
            active_tasks: dict[str, TaskStatusPayload] = {
                key: entry.to_dict(include_log_id=include_log_id)
                for key, entry in self._tasks.items()
                if entry.status == "running"
            }
            primary = self._select_primary_entry_locked()
            if primary is None:
                payload: TaskStatusPayload = {
                    "running": False,
                    "task_id": None,
                    "name": None,
                    "status": "idle",
                    "started_at": None,
                    "exit_code": None,
                    "lines": [],
                    "active_tasks": active_tasks,
                }
                if include_log_id:
                    payload["log_id"] = None
                return payload

            any_running = bool(active_tasks)
            payload = {
                "running": any_running,
                "task_id": primary.task_id,
                "name": primary.name,
                "status": "running" if any_running else primary.status,
                "started_at": primary.started_at,
                "exit_code": None if any_running and primary.status != "running" else primary.exit_code,
                "lines": list(primary.lines),
                "active_tasks": active_tasks,
            }
            if include_log_id:
                payload["log_id"] = primary.log_id
            return payload

    def start(
        self,
        name: str,
        cmd: Sequence[str],
        *,
        action: Optional[str] = None,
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
        action_key = normalize_action(action or name)

        with self._lock:
            self._check_conflict_locked(action_key)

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

            log_id = (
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
            entry = _TaskEntry(
                task_id=task_id,
                action=action_key,
                name=str(name),
                status="running",
                started_at=_utc_now_iso(),
                exit_code=None,
                lines=deque(maxlen=self._max_lines),
                proc=proc,
                cancel_requested=False,
                lock_path=Path(lock_path) if lock_path is not None else self._default_lock_path,
                log_id=log_id,
            )
            self._tasks[action_key] = entry
            self._primary_action = action_key

            reader = threading.Thread(
                target=self._read_output,
                args=(action_key, task_id, proc),
                name=f"ops-task-{task_id}",
                daemon=True,
            )
            entry.reader_thread = reader
            reader.start()
            return task_id

    def _record_finish(self, action_key: str, final_status: str, exit_code: Optional[int]) -> None:
        if self._db_path is not None and action_key in KNOWN_ACTIONS:
            try:
                core_db.record_action_run(
                    action_key,
                    final_status,
                    finished_at=_utc_now_iso(),
                    db_path=self._db_path,
                )
            except sqlite3.Error as exc:
                logger.warning("Failed to record action run '%s': %s", action_key, exc)
        if self._on_finish is not None:
            try:
                self._on_finish(action_key, final_status, exit_code)
            except Exception:
                pass

    def _read_output(self, action_key: str, task_id: str, proc: Any) -> None:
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
                        entry = self._tasks.get(action_key)
                        if entry is not None and entry.task_id == task_id:
                            entry.lines.append(line)
                            log_id = entry.log_id
                            session_logs = self._session_logs
                        else:
                            log_id = None
                            session_logs = None
                    if session_logs is not None and log_id is not None:
                        session_logs.append_line(log_id, line)
        except Exception as exc:
            err_line = f"[task_runner] output stream error: {exc}"
            with self._lock:
                entry = self._tasks.get(action_key)
                if entry is not None and entry.task_id == task_id:
                    entry.lines.append(err_line)
                    log_id = entry.log_id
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
                    except OSError as exc:
                        logger.debug("Failed to close task stdout stream for '%s': %s", action_key, exc)

        rc: Optional[int] = None
        wait_fn = getattr(proc, "wait", None)
        if callable(wait_fn):
            try:
                raw_rc = wait_fn()
                if isinstance(raw_rc, int) and not isinstance(raw_rc, bool):
                    rc = raw_rc
            except (OSError, ValueError) as exc:
                logger.debug("Failed waiting on task process '%s': %s", action_key, exc)
                rc = None

        with self._lock:
            entry = self._tasks.get(action_key)
            if entry is None or entry.task_id != task_id:
                return
            lock_path = entry.lock_path
            killed_pid = getattr(proc, "pid", None)
            was_cancelled = entry.cancel_requested or entry.status == "cancelled"

        if was_cancelled or (rc is not None and rc != 0):
            release_stale_lock_if_safe(lock_path, expected_pid=killed_pid)

        with self._lock:
            entry = self._tasks.get(action_key)
            if entry is None or entry.task_id != task_id:
                return
            entry.exit_code = rc
            if entry.cancel_requested or entry.status == "cancelled":
                entry.status = "cancelled"
            elif rc == 0 or rc is None:
                entry.status = "completed"
            else:
                entry.status = "failed"
            entry.proc = None
            final_status = entry.status
            log_id = entry.log_id
            session_logs = self._session_logs

        if session_logs is not None and log_id is not None:
            session_logs.finish_entry(log_id, final_status, exit_code=rc)

        self._record_finish(action_key, final_status, rc)

        try:
            from resume_agent.ops import quota_tracker

            quota_tracker.refresh_quota_async()
        except Exception:
            pass

    def _cancel_entry(self, action_key: str, *, timeout_sec: float = 5.0) -> bool:
        with self._lock:
            entry = self._tasks.get(action_key)
            if entry is None or entry.status != "running" or entry.proc is None:
                return False
            entry.cancel_requested = True
            proc = entry.proc
            task_id = entry.task_id
            reader = entry.reader_thread
            lock_path = entry.lock_path
            killed_pid = getattr(proc, "pid", None)

        _terminate_process_tree(proc)

        wait_fn = getattr(proc, "wait", None)
        if callable(wait_fn):
            try:
                wait_fn(timeout=timeout_sec)
            except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
                logger.debug("Timed out or failed waiting for cancelled task '%s': %s", action_key, exc)

        if reader is not None and reader.is_alive():
            reader.join(timeout=2.0)

        release_stale_lock_if_safe(lock_path, expected_pid=killed_pid)

        with self._lock:
            entry = self._tasks.get(action_key)
            if entry is not None and entry.task_id == task_id:
                entry.status = "cancelled"
                if entry.exit_code is None:
                    poll_fn = getattr(proc, "poll", None)
                    if callable(poll_fn):
                        polled = poll_fn()
                        if isinstance(polled, int) and not isinstance(polled, bool):
                            entry.exit_code = polled
                entry.proc = None
                log_id = entry.log_id
                exit_code = entry.exit_code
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

        self._record_finish(action_key, "cancelled", exit_code)
        return True

    def cancel(self, action: Optional[str] = None, *, timeout_sec: float = 5.0) -> bool:
        if action is not None:
            return self._cancel_entry(normalize_action(action), timeout_sec=timeout_sec)
        with self._lock:
            running_keys = [
                key for key, entry in self._tasks.items() if entry.status == "running"
            ]
        if not running_keys:
            return False
        any_cancelled = False
        for key in running_keys:
            if self._cancel_entry(key, timeout_sec=timeout_sec):
                any_cancelled = True
        return any_cancelled

    def wait(self, timeout_sec: Optional[float] = None, *, action: Optional[str] = None) -> TaskStatusPayload:
        """Waits for active reader thread(s) to finish (useful in tests)."""
        with self._lock:
            if action is not None:
                entry = self._tasks.get(normalize_action(action))
                readers = [entry.reader_thread] if entry and entry.reader_thread is not None else []
            else:
                readers = [
                    entry.reader_thread
                    for entry in self._tasks.values()
                    if entry.reader_thread is not None
                ]
        for reader in readers:
            if reader.is_alive():
                reader.join(timeout=timeout_sec)
        return self.get_status()
