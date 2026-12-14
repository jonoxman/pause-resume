"""Discovery runs, action runs, pipeline runs, and metadata reset repository."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Optional

from .connection import (
    DEFAULT_DB_PATH,
    _get_connection,
    _init_db,
    _run_write_transaction,
    _utc_now_iso,
)
from .schema import (
    ALLOWED_PIPELINE_RUN_STATUSES,
    ALLOWED_PIPELINE_TRIGGERS,
    _PIPELINE_METADATA_TABLES,
)

def start_discovery_run(
    source: str,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a new discovery_runs row and returns its integer ID."""
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (source, started_at, notes)
                VALUES (?, ?, ?)
                """,
                (source, now, notes),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def finish_discovery_run(
    run_id: int,
    *,
    fetched_count: int = 0,
    inserted_count: int = 0,
    duplicate_count: int = 0,
    error_count: int = 0,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Marks an existing discovery_runs row finished with final counts."""
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE discovery_runs
                   SET finished_at = ?,
                       fetched_count = ?,
                       inserted_count = ?,
                       duplicate_count = ?,
                       error_count = ?,
                       notes = COALESCE(?, notes)
                 WHERE id = ?
                """,
                (
                    now,
                    int(fetched_count),
                    int(inserted_count),
                    int(duplicate_count),
                    int(error_count),
                    notes,
                    run_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Discovery run ID {run_id} does not exist in {db_path}")
    finally:
        conn.close()


def record_discovery_run(
    *,
    source: str,
    started_at: str,
    finished_at: Optional[str] = None,
    fetched_count: int = 0,
    inserted_count: int = 0,
    duplicate_count: int = 0,
    error_count: int = 0,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a complete discovery_runs record and returns its integer ID."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (
                    source, started_at, finished_at,
                    fetched_count, inserted_count, duplicate_count, error_count, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    started_at,
                    finished_at,
                    int(fetched_count),
                    int(inserted_count),
                    int(duplicate_count),
                    int(error_count),
                    notes,
                ),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def fetch_recent_discovery_runs(
    limit: int = 5,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns up to `limit` most recent discovery_runs rows ordered newest first."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM discovery_runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()



def _ensure_action_runs_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_runs (
            action TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            finished_at TEXT NOT NULL
        )
        """
    )


def record_action_run(
    action: str,
    status: str,
    *,
    finished_at: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Persists the latest run status and completion timestamp for a dashboard action."""
    _init_db(db_path)
    ts = finished_at or _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            _ensure_action_runs_table(conn)
            conn.execute(
                """
                INSERT INTO action_runs (action, status, finished_at)
                VALUES (?, ?, ?)
                ON CONFLICT(action) DO UPDATE SET
                    status = excluded.status,
                    finished_at = excluded.finished_at
                """,
                (str(action), str(status), str(ts)),
            )
    finally:
        conn.close()


def fetch_action_runs(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, dict[str, Any]]:
    """Returns persisted latest run records keyed by action name."""
    if not Path(db_path).exists():
        return {}
    conn = _get_connection(db_path)
    try:
        _ensure_action_runs_table(conn)
        rows = conn.execute(
            "SELECT action, status, finished_at FROM action_runs"
        ).fetchall()
        return {
            str(row["action"]): {
                "action": str(row["action"]),
                "status": str(row["status"]),
                "finished_at": str(row["finished_at"]),
            }
            for row in rows
        }
    finally:
        conn.close()



def clear_pipeline_metadata(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, int]:
    """
    Clears all pipeline metadata tables (`discovery_runs`, `pipeline_runs`,
    `failed_board_candidates`, `job_events`, `ats_boards`, `company_overrides`)
    while preserving `jobs` and `answer_pool`.
    """
    def _tx(conn: sqlite3.Connection) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in _PIPELINE_METADATA_TABLES:
            cnt = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            conn.execute(f"DELETE FROM {table}")
            counts[table] = cnt
        counts["total_deleted"] = sum(counts.values())
        return counts

    return _run_write_transaction(db_path, _tx)


def start_pipeline_run(
    trigger: str = "manual",
    profile_name: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Inserts a new pipeline_runs row with status='running' and returns its integer ID."""
    if not isinstance(trigger, str) or trigger not in ALLOWED_PIPELINE_TRIGGERS:
        raise ValueError(f"Invalid trigger '{trigger}'. Allowed: {ALLOWED_PIPELINE_TRIGGERS}")
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO pipeline_runs (started_at, trigger, profile_name, status, notes)
                VALUES (?, ?, ?, 'running', ?)
                """,
                (now, trigger, profile_name, notes),
            )
            return int(cur.lastrowid)
    finally:
        conn.close()


def finish_pipeline_run(
    run_id: int,
    status: str = "completed",
    discovered_count: int = 0,
    prefilter_passed_count: int = 0,
    tailored_count: int = 0,
    drafted_count: int = 0,
    stale_closed_count: int = 0,
    error_count: int = 0,
    digest_path: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Marks a pipeline_runs row finished with counts and returns the updated row dict."""
    if not isinstance(status, str) or status not in ALLOWED_PIPELINE_RUN_STATUSES:
        raise ValueError(
            f"Invalid pipeline run status '{status}'. Allowed: {ALLOWED_PIPELINE_RUN_STATUSES}"
        )
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE pipeline_runs
                   SET finished_at = ?,
                       status = ?,
                       discovered_count = ?,
                       prefilter_passed_count = ?,
                       tailored_count = ?,
                       drafted_count = ?,
                       stale_closed_count = ?,
                       error_count = ?,
                       digest_path = ?,
                       notes = COALESCE(?, notes)
                 WHERE id = ?
                """,
                (
                    now,
                    status,
                    int(discovered_count),
                    int(prefilter_passed_count),
                    int(tailored_count),
                    int(drafted_count),
                    int(stale_closed_count),
                    int(error_count),
                    digest_path,
                    notes,
                    int(run_id),
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Pipeline run ID {run_id} does not exist in {db_path}")
            row = conn.execute(
                "SELECT * FROM pipeline_runs WHERE id = ?",
                (int(run_id),),
            ).fetchone()
            return dict(row)
    finally:
        conn.close()


def list_pipeline_runs(
    limit: int = 20,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Returns up to `limit` most recent pipeline_runs rows ordered newest first."""
    lim = int(limit)
    if lim <= 0:
        return []
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT ?",
            (lim,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


