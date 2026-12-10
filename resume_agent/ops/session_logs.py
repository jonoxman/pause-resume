"""Thread-safe in-memory per-action session log store for the dashboard server."""

from __future__ import annotations

from collections import OrderedDict, deque
from datetime import datetime, timezone
import re
import threading
from typing import Any, Optional, Sequence
import uuid


_VALID_STATUSES = frozenset({"running", "completed", "failed", "cancelled"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class SessionLogStore:
    """In-memory, thread-safe store for per-action session logs (newest first)."""

    def __init__(self, *, max_entries: int = 200, max_lines_per_entry: int = 1000) -> None:
        if isinstance(max_entries, bool) or int(max_entries) < 1:
            raise ValueError(f"max_entries must be >= 1, got {max_entries!r}.")
        if isinstance(max_lines_per_entry, bool) or int(max_lines_per_entry) < 1:
            raise ValueError(
                f"max_lines_per_entry must be >= 1, got {max_lines_per_entry!r}."
            )
        self._max_entries = int(max_entries)
        self._max_lines_per_entry = int(max_lines_per_entry)
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def create_entry(
        self,
        name: str,
        label: Optional[str] = None,
        *,
        method: str = "",
        path: str = "",
        status: str = "running",
        lines: Optional[Sequence[str]] = None,
    ) -> str:
        """Creates a new session log entry and returns its short ID."""
        clean_status = str(status or "running").lower()
        if clean_status not in _VALID_STATUSES:
            clean_status = "running"

        entry_id = uuid.uuid4().hex[:12]
        line_buf: deque[str] = deque(maxlen=self._max_lines_per_entry)
        if lines:
            for item in lines:
                line_buf.append(str(item))

        now_iso = _utc_now_iso()
        entry: dict[str, Any] = {
            "id": entry_id,
            "name": str(name),
            "label": str(label or name),
            "method": str(method or "").upper(),
            "path": str(path or ""),
            "status": clean_status,
            "started_at": now_iso,
            "finished_at": now_iso if clean_status != "running" else None,
            "exit_code": None,
            "lines": line_buf,
        }

        with self._lock:
            self._entries[entry_id] = entry
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

        return entry_id

    def append_line(self, entry_id: str, line: str) -> bool:
        """Appends a single output line to an existing log entry."""
        if not entry_id:
            return False
        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None:
                return False
            entry["lines"].append(str(line))
            return True

    def finish_entry(
        self,
        entry_id: str,
        status: str,
        exit_code: Optional[int] = None,
        summary_lines: Optional[Sequence[str]] = None,
    ) -> bool:
        """Marks an entry finished with status, optional exit code, and summary lines."""
        if not entry_id:
            return False
        clean_status = str(status or "completed").lower()
        if clean_status not in _VALID_STATUSES:
            clean_status = "completed"

        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None:
                return False
            if summary_lines:
                for line in summary_lines:
                    entry["lines"].append(str(line))
            entry["status"] = clean_status
            if exit_code is not None and not isinstance(exit_code, bool):
                entry["exit_code"] = int(exit_code)
            if entry["finished_at"] is None or clean_status != "running":
                entry["finished_at"] = _utc_now_iso()
            return True

    def list_entries(self) -> list[dict[str, Any]]:
        """Returns metadata for all session log entries, newest first."""
        with self._lock:
            items = list(self._entries.values())
        items.reverse()
        return [
            {
                "id": e["id"],
                "name": e["name"],
                "label": e["label"],
                "method": e["method"],
                "path": e["path"],
                "status": e["status"],
                "started_at": e["started_at"],
                "finished_at": e["finished_at"],
                "exit_code": e["exit_code"],
                "line_count": len(e["lines"]),
            }
            for e in items
        ]

    def get_entry(self, entry_id: str) -> Optional[dict[str, Any]]:
        """Returns a single entry including full output lines, or None if missing."""
        if not entry_id:
            return None
        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None:
                return None
            return {
                "id": entry["id"],
                "name": entry["name"],
                "label": entry["label"],
                "method": entry["method"],
                "path": entry["path"],
                "status": entry["status"],
                "started_at": entry["started_at"],
                "finished_at": entry["finished_at"],
                "exit_code": entry["exit_code"],
                "line_count": len(entry["lines"]),
                "lines": list(entry["lines"]),
            }


_STATIC_ACTION_LABELS: dict[tuple[str, str], str] = {
    ("POST", "/api/jobs/refilter"): "Refilter Jobs",
    ("POST", "/api/jobs/intake"): "Add Job",
    ("POST", "/api/jobs/bulk-action"): "Bulk Job Action",
    ("PUT", "/api/profile"): "Save Profile",
    ("PUT", "/api/filters"): "Save Filters",
    ("POST", "/api/filters/company-rule"): "Save Company Rule",
    ("PUT", "/api/sources"): "Save Sources",
    ("PUT", "/api/sources/manual-jobs"): "Save Manual Jobs",
    ("POST", "/api/sources/manual-jobs/import"): "Import Manual Jobs",
    ("POST", "/api/sources/boards/bulk"): "Bulk Import Boards",
    ("POST", "/api/boards"): "Add Board",
    ("POST", "/api/boards/unblock"): "Unblock Board",
    ("PUT", "/api/settings"): "Save Settings",
    ("POST", "/api/answer-pool"): "Add Answer Pool Entry",
    ("POST", "/api/answer-vault"): "Add Answer Pool Entry",
    ("PUT", "/api/resume-bank/bank"): "Save Resume Bank",
    ("POST", "/api/resume-bank/restore-defaults"): "Restore Default Resume Bank",
    ("PUT", "/api/resume-bank/experience"): "Save Resume Experience",
    ("PUT", "/api/resume-bank/education"): "Save Resume Education",
    ("PUT", "/api/resume-bank/skills"): "Save Resume Skills",
    ("PUT", "/api/resume-bank/publications"): "Save Resume Publications",
    ("POST", "/api/resume-bank/projects"): "Add Resume Project",
    ("PUT", "/api/resume-bank/template"): "Save Resume Template",
    ("DELETE", "/api/resume-bank/template"): "Reset Resume Template",
    ("POST", "/api/resume-bank/import-tex"): "Import Resume LaTeX",
    ("POST", "/api/ops/backup"): "Create Backup",
    ("POST", "/api/ops/backups/restore"): "Restore Backup",
    ("POST", "/api/ops/run-daily"): "Run Daily Pipeline (Sync)",
    ("POST", "/api/ops/maintenance"): "Run Maintenance (Sync)",
    ("POST", "/api/ops/reset/pipeline-data"): "Reset Pipeline Data",
    ("POST", "/api/ops/reset/pipeline-metadata"): "Clear Pipeline Metadata",
    ("POST", "/api/ops/reset/user-data"): "Reset All & User Data",
    ("POST", "/api/ops/reset/answer-pool"): "Reset Answer Pool",
    ("POST", "/api/ops/scheduler/install"): "Install Scheduler",
    ("POST", "/api/ops/scheduler/uninstall"): "Uninstall Scheduler",
}

_PATTERN_ACTION_LABELS: list[tuple[str, re.Pattern[str], Any]] = [
    ("POST", re.compile(r"^/api/jobs/([^/]+)/status$"), lambda m: f"Update Job #{m.group(1)} Status"),
    ("POST", re.compile(r"^/api/jobs/([^/]+)/lifecycle$"), lambda m: f"Update Job #{m.group(1)} Lifecycle"),
    ("PATCH", re.compile(r"^/api/jobs/([^/]+)/notes$"), lambda m: f"Save Job #{m.group(1)} Notes"),
    ("POST", re.compile(r"^/api/jobs/([^/]+)/fit/deterministic$"), lambda m: f"Recalculate Deterministic Fit #{m.group(1)}"),
    ("POST", re.compile(r"^/api/jobs/([^/]+)/fit/llm$"), lambda m: f"Recalculate AI Fit #{m.group(1)}"),
    ("POST", re.compile(r"^/api/jobs/([^/]+)/tailor$"), lambda m: f"Tailor Job #{m.group(1)}"),
    ("POST", re.compile(r"^/api/jobs/([^/]+)/launch-apply$"), lambda m: f"Launch Apply #{m.group(1)}"),
    ("POST", re.compile(r"^/api/boards/([^/]+)/toggle$"), lambda m: f"Toggle Board #{m.group(1)}"),
    ("POST", re.compile(r"^/api/boards/([^/]+)/block$"), lambda m: f"Block Board #{m.group(1)}"),
    ("DELETE", re.compile(r"^/api/boards/([^/]+)$"), lambda m: f"Delete Board #{m.group(1)}"),
    ("PUT", re.compile(r"^/api/settings/prompts/([^/]+)$"), lambda m: f"Save Prompt ({m.group(1)})"),
    ("POST", re.compile(r"^/api/settings/prompts/([^/]+)/reset$"), lambda m: f"Reset Prompt ({m.group(1)})"),
    ("PUT", re.compile(r"^/api/answer-(?:pool|vault)/([^/]+)$"), lambda m: f"Update Answer Pool #{m.group(1)}"),
    ("DELETE", re.compile(r"^/api/answer-(?:pool|vault)/([^/]+)$"), lambda m: f"Delete Answer Pool #{m.group(1)}"),
    ("PUT", re.compile(r"^/api/resume-bank/projects/(.+)$"), lambda m: f"Save Resume Project ({m.group(1)})"),
    ("DELETE", re.compile(r"^/api/resume-bank/projects/(.+)$"), lambda m: f"Delete Resume Project ({m.group(1)})"),
    ("DELETE", re.compile(r"^/api/ops/backups/(.+)$"), lambda m: f"Delete Backup ({m.group(1)})"),
    ("POST", re.compile(r"^/api/notifications/([^/]+)/dismiss$"), lambda m: f"Dismiss Notification ({m.group(1)})"),
]


def describe_mutating_action(
    method: str,
    path: str,
    req_data: Optional[dict[str, Any]] = None,
) -> tuple[str, str]:
    """Returns `(action_name, human_label)` for a state-mutating HTTP request."""
    m_upper = (method or "POST").upper()
    clean_path = (path or "/").rstrip("/") or "/"
    name = f"{m_upper.lower()}:{clean_path}"

    if clean_path == "/api/jobs/bulk-action" and isinstance(req_data, dict):
        act = str(req_data.get("action") or "").strip()
        if act:
            return name, f"Bulk Action ({act})"

    static_label = _STATIC_ACTION_LABELS.get((m_upper, clean_path))
    if static_label:
        return name, static_label

    for pat_method, regex, formatter in _PATTERN_ACTION_LABELS:
        if pat_method == m_upper:
            match = regex.match(clean_path)
            if match:
                return name, formatter(match)

    return name, f"{m_upper} {clean_path}"
