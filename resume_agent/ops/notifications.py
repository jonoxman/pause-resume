"""Persistent SQLite-backed dashboard notifications."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any, Optional

from resume_agent import PROJECT_ROOT
from resume_agent.core import db

PROFILE_OUTDATED_KEY = "profile_outdated"
CUSTOM_AI_INSTRUCTIONS_KEY = "custom_ai_instructions"
RESUME_LAYOUT_OVERFLOW_KEY = "resume_layout_overflow"
QUOTA_EXHAUSTED_KEY = "quota_exhausted"
FAILED_JOBS_KEY = "failed_jobs"
_CUSTOM_PROMPT_RENOTIFY_DAYS = 30
_ALLOWLISTED_PROMPT_KEYS = (
    "fit_scoring",
    "resume_tailoring",
    "answer_drafting",
    "cover_letter",
)

_CREATE_NOTIFICATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS notifications (
    key TEXT PRIMARY KEY,
    urgency TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    target_tab TEXT NOT NULL,
    target_subtab TEXT,
    dismissible INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    dismissed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


_NOTIFICATION_HINTS = {
    RESUME_LAYOUT_OVERFLOW_KEY: "Fix profile fields to clear",
    PROFILE_OUTDATED_KEY: "Run Keyword Filter to clear",
    CUSTOM_AI_INSTRUCTIONS_KEY: "Click to view",
    QUOTA_EXHAUSTED_KEY: "Wait for quota reset to clear",
    FAILED_JOBS_KEY: "Click to view failed jobs",
}


def _hint_for_notification(key: str, dismissible: bool) -> str:
    if key in _NOTIFICATION_HINTS:
        return _NOTIFICATION_HINTS[key]
    return "Click to view" if dismissible else "Resolve issue to clear"


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(_CREATE_NOTIFICATIONS_TABLE_SQL)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    key = str(row["key"])
    dismissible = bool(row["dismissible"])
    item: dict[str, Any] = {
        "key": key,
        "urgency": str(row["urgency"]),
        "title": str(row["title"]),
        "message": str(row["message"]),
        "target_tab": str(row["target_tab"]),
        "target_subtab": row["target_subtab"],
        "dismissible": dismissible,
        "hint": _hint_for_notification(key, dismissible),
        "active": bool(row["active"]),
        "dismissed_at": row["dismissed_at"],
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }
    if key == FAILED_JOBS_KEY:
        item["target_filter_status"] = "FAILED"
    return item


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _upsert_notification(
    conn: sqlite3.Connection,
    *,
    key: str,
    urgency: str,
    title: str,
    message: str,
    target_tab: str,
    target_subtab: Optional[str],
    dismissible: int,
    active: int,
    dismissed_at: Optional[str],
    now_iso: str,
) -> dict[str, Any]:
    _ensure_table(conn)
    conn.execute(
        """
        INSERT INTO notifications (
            key, urgency, title, message, target_tab, target_subtab,
            dismissible, active, dismissed_at, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            urgency = excluded.urgency,
            title = excluded.title,
            message = excluded.message,
            target_tab = excluded.target_tab,
            target_subtab = excluded.target_subtab,
            dismissible = excluded.dismissible,
            active = excluded.active,
            dismissed_at = excluded.dismissed_at,
            updated_at = excluded.updated_at
        """,
        (
            key,
            urgency,
            title,
            message,
            target_tab,
            target_subtab,
            int(dismissible),
            int(active),
            dismissed_at,
            now_iso,
            now_iso,
        ),
    )
    row = conn.execute("SELECT * FROM notifications WHERE key = ?", (key,)).fetchone()
    assert row is not None
    return _row_to_dict(row)


def raise_profile_outdated_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Activates the persistent red notification when the user's profile or resume bank changes."""
    now_iso = db.utc_now_iso()

    def _op(conn: sqlite3.Connection) -> dict[str, Any]:
        return _upsert_notification(
            conn,
            key=PROFILE_OUTDATED_KEY,
            urgency="red",
            title="Profile Updated",
            message=(
                "Your profile changed. Current filtering and tailored resumes may be outdated - "
                "run Keyword Filter (Refilter in Jobs) to update."
            ),
            target_tab="jobs",
            target_subtab=None,
            dismissible=0,
            active=1,
            dismissed_at=None,
            now_iso=now_iso,
        )

    return db._run_write_transaction(db_path, _op)


def raise_resume_layout_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    *,
    offending_subtab: str,
    summary: str,
) -> dict[str, Any]:
    """Activates the persistent red notification when resume layout overflows or fails checks."""
    now_iso = db.utc_now_iso()
    clean_subtab = (offending_subtab or "").strip() or "header"
    clean_summary = (summary or "").strip() or "Resume layout issue detected."

    def _op(conn: sqlite3.Connection) -> dict[str, Any]:
        return _upsert_notification(
            conn,
            key=RESUME_LAYOUT_OVERFLOW_KEY,
            urgency="red",
            title="Resume Layout Issue",
            message=clean_summary,
            target_tab="resume-bank",
            target_subtab=clean_subtab,
            dismissible=0,
            active=1,
            dismissed_at=None,
            now_iso=now_iso,
        )

    return db._run_write_transaction(db_path, _op)


def clear_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    key: str = "",
) -> bool:
    """Marks a notification inactive without recording a manual dismissal."""
    clean_key = (key or "").strip()
    if not clean_key:
        return False
    now_iso = db.utc_now_iso()

    def _op(conn: sqlite3.Connection) -> bool:
        _ensure_table(conn)
        cur = conn.execute(
            "UPDATE notifications SET active = 0, updated_at = ? WHERE key = ?",
            (now_iso, clean_key),
        )
        return cur.rowcount > 0

    return db._run_write_transaction(db_path, _op)


def _has_custom_prompt_overrides(prompts_dir: Path) -> bool:
    if not prompts_dir.is_dir():
        return False
    for key in _ALLOWLISTED_PROMPT_KEYS:
        override_path = prompts_dir / f"{key}.txt"
        if not override_path.is_file():
            continue
        try:
            if override_path.read_text(encoding="utf-8").strip():
                return True
        except OSError:
            continue
    return False


def sync_custom_ai_instructions_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    prompts_dir: Optional[Path | str] = None,
) -> bool:
    """
    Syncs the 'custom_ai_instructions' yellow notification with data/prompts/ overrides.
    Respects a 30-day snooze after manual dismissal. Returns True if active.
    """
    resolved_prompts_dir = (
        Path(prompts_dir) if prompts_dir is not None else (PROJECT_ROOT / "data" / "prompts")
    )
    has_overrides = _has_custom_prompt_overrides(resolved_prompts_dir)
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = now_dt.isoformat()

    def _op(conn: sqlite3.Connection) -> bool:
        _ensure_table(conn)
        existing = conn.execute(
            "SELECT * FROM notifications WHERE key = ?",
            (CUSTOM_AI_INSTRUCTIONS_KEY,),
        ).fetchone()

        if not has_overrides:
            if existing is not None and int(existing["active"]) != 0:
                conn.execute(
                    "UPDATE notifications SET active = 0, updated_at = ? WHERE key = ?",
                    (now_iso, CUSTOM_AI_INSTRUCTIONS_KEY),
                )
            return False

        if existing is not None:
            dismissed_dt = _parse_iso_utc(existing["dismissed_at"])
            if (
                dismissed_dt is not None
                and (now_dt - dismissed_dt) < timedelta(days=_CUSTOM_PROMPT_RENOTIFY_DAYS)
            ):
                if int(existing["active"]) != 0:
                    conn.execute(
                        "UPDATE notifications SET active = 0, updated_at = ? WHERE key = ?",
                        (now_iso, CUSTOM_AI_INSTRUCTIONS_KEY),
                    )
                return False

        _upsert_notification(
            conn,
            key=CUSTOM_AI_INSTRUCTIONS_KEY,
            urgency="yellow",
            title="Custom AI Instructions Active",
            message=(
                "You have modified AI instructions from their defaults. "
                "Review Settings -> AI Instructions if needed."
            ),
            target_tab="settings",
            target_subtab="ai-prompts",
            dismissible=1,
            active=1,
            dismissed_at=None,
            now_iso=now_iso,
        )
        return True

    return db._run_write_transaction(db_path, _op)


def sync_quota_exhausted_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    quota_data: Optional[dict[str, Any]] = None,
) -> bool:
    """
    Syncs the 'quota_exhausted' red notification with configured AI quota.
    Triggers whenever any configured 5-hour or weekly quota reaches 0% remaining,
    and auto-clears once quota recovers above 0%.
    """
    if not isinstance(quota_data, dict) or not quota_data.get("ok"):
        return False

    groups = quota_data.get("groups")
    if not isinstance(groups, list) or not groups:
        return False

    exhausted_windows: list[str] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        five_hr = group.get("five_hour_pct")
        weekly = group.get("weekly_pct")
        if not isinstance(five_hr, bool) and isinstance(five_hr, (int, float)) and five_hr <= 0:
            if "5-Hour" not in exhausted_windows:
                exhausted_windows.append("5-Hour")
        if not isinstance(weekly, bool) and isinstance(weekly, (int, float)) and weekly <= 0:
            if "Weekly" not in exhausted_windows:
                exhausted_windows.append("Weekly")

    if not exhausted_windows:
        clear_notification(db_path, QUOTA_EXHAUSTED_KEY)
        return False

    now_iso = db.utc_now_iso()
    windows_text = " / ".join(exhausted_windows)

    def _op(conn: sqlite3.Connection) -> dict[str, Any]:
        return _upsert_notification(
            conn,
            key=QUOTA_EXHAUSTED_KEY,
            urgency="red",
            title="AI Quota Exhausted",
            message=(
                f"Configured AI quota reached 0% remaining ({windows_text}). "
                "AI actions are paused until quota resets."
            ),
            target_tab="ops",
            target_subtab=None,
            dismissible=0,
            active=1,
            dismissed_at=None,
            now_iso=now_iso,
        )

    db._run_write_transaction(db_path, _op)
    return True


def sync_failed_jobs_on_conn(
    conn: sqlite3.Connection,
    *,
    now_iso: Optional[str] = None,
    reactivate: bool = False,
) -> bool:
    """
    Synchronizes the singleton 'failed_jobs' notification on an active DB connection.
    - Auto-clears once zero FAILED jobs remain.
    - Respects manual dismissal until a job is later assigned FAILED (reactivate=True).
    Returns True if the notification is active after syncing.
    """
    ts = now_iso or db.utc_now_iso()
    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        _ensure_table(conn)
        jobs_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
        ).fetchone()
        if jobs_tbl is None:
            failed_count = 0
        else:
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM jobs WHERE UPPER(status) = 'FAILED'"
            ).fetchone()
            failed_count = int(count_row["cnt"]) if count_row is not None else 0

        existing = conn.execute(
            "SELECT * FROM notifications WHERE key = ?",
            (FAILED_JOBS_KEY,),
        ).fetchone()

        if failed_count <= 0:
            if existing is not None and (
                int(existing["active"]) != 0 or existing["dismissed_at"] is not None
            ):
                conn.execute(
                    """
                    UPDATE notifications
                       SET active = 0,
                           dismissed_at = NULL,
                           updated_at = ?
                     WHERE key = ?
                    """,
                    (ts, FAILED_JOBS_KEY),
                )
            return False

        if (
            not reactivate
            and existing is not None
            and int(existing["active"]) == 0
            and existing["dismissed_at"] is not None
        ):
            return False

        title = "1 Failed Job" if failed_count == 1 else f"{failed_count} Failed Jobs"
        noun = "job has" if failed_count == 1 else "jobs have"
        message = f"{failed_count} {noun} Failed status. Click to view in Jobs."

        if (
            not reactivate
            and existing is not None
            and int(existing["active"]) == 1
            and existing["dismissed_at"] is None
            and str(existing["title"]) == title
            and str(existing["message"]) == message
            and str(existing["target_tab"]) == "jobs"
            and int(existing["dismissible"]) == 1
        ):
            return True

        _upsert_notification(
            conn,
            key=FAILED_JOBS_KEY,
            urgency="red",
            title=title,
            message=message,
            target_tab="jobs",
            target_subtab=None,
            dismissible=1,
            active=1,
            dismissed_at=None,
            now_iso=ts,
        )
        return True
    finally:
        conn.row_factory = prev_factory


def sync_failed_jobs_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    *,
    reactivate: bool = False,
) -> bool:
    """Synchronizes the singleton 'failed_jobs' notification against current FAILED jobs."""
    now_iso = db.utc_now_iso()

    def _op(conn: sqlite3.Connection) -> bool:
        return sync_failed_jobs_on_conn(conn, now_iso=now_iso, reactivate=reactivate)

    return db._run_write_transaction(db_path, _op)


def get_active_notifications(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    prompts_dir: Optional[Path | str] = None,
) -> list[dict[str, Any]]:
    """Syncs dynamic notifications and returns active rows ordered by urgency then updated_at DESC."""
    sync_custom_ai_instructions_notification(db_path, prompts_dir=prompts_dir)
    sync_failed_jobs_notification(db_path, reactivate=False)
    conn = db.get_connection(db_path)
    try:
        _ensure_table(conn)
        rows = conn.execute(
            """
            SELECT * FROM notifications
            WHERE active = 1
            ORDER BY
                CASE urgency
                    WHEN 'red' THEN 0
                    WHEN 'yellow' THEN 1
                    ELSE 2
                END ASC,
                updated_at DESC
            """
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def dismiss_notification(
    db_path: Path | str = db.DEFAULT_DB_PATH,
    key: str = "",
) -> dict[str, Any]:
    """Dismisses a dismissible notification; raises KeyError if missing or ValueError if non-dismissible."""
    clean_key = (key or "").strip()
    if not clean_key:
        raise KeyError("Notification key must not be empty.")
    now_iso = db.utc_now_iso()

    def _op(conn: sqlite3.Connection) -> dict[str, Any]:
        _ensure_table(conn)
        row = conn.execute(
            "SELECT * FROM notifications WHERE key = ?",
            (clean_key,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Notification '{clean_key}' not found.")
        if int(row["dismissible"]) == 0:
            raise ValueError(
                "This notification cannot be dismissed manually; resolve the underlying issue instead."
            )
        conn.execute(
            """
            UPDATE notifications
            SET active = 0, dismissed_at = ?, updated_at = ?
            WHERE key = ?
            """,
            (now_iso, now_iso, clean_key),
        )
        updated = conn.execute(
            "SELECT * FROM notifications WHERE key = ?",
            (clean_key,),
        ).fetchone()
        assert updated is not None
        return _row_to_dict(updated)

    return db._run_write_transaction(db_path, _op)
