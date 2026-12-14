"""ATS boards registry and failed board candidates repository."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .connection import (
    DEFAULT_DB_PATH,
    _get_connection,
    _init_db,
    _parse_iso_utc,
    _run_write_transaction,
    _utc_now_iso,
)
from .jobs_repo import _normalize_company_name
from .schema import (
    ALLOWED_BOARD_ATS_TYPES,
    ALLOWED_BOARD_REGIONS,
    ALLOWED_BOARD_SOURCES,
)

def _normalize_board_ats(ats_type: Any) -> str:
    if not isinstance(ats_type, str):
        raise ValueError(f"Invalid board ats_type '{ats_type}'. Allowed: {ALLOWED_BOARD_ATS_TYPES}")
    cleaned = ats_type.strip().lower()
    if cleaned not in ALLOWED_BOARD_ATS_TYPES:
        raise ValueError(f"Invalid board ats_type '{ats_type}'. Allowed: {ALLOWED_BOARD_ATS_TYPES}")
    return cleaned


def _normalize_board_slug(slug: Any, ats_type: Optional[str] = None) -> str:
    if not isinstance(slug, str) or not slug.strip():
        raise ValueError("Board slug must be a non-empty string.")
    cleaned = slug.strip()
    if ats_type == "workday" or (ats_type is None and "|" in cleaned):
        parts = cleaned.split("|")
        if len(parts) != 3 or any(not p.strip() for p in parts):
            raise ValueError(
                "Workday board slug must be '{tenant}|{instance}|{site}' with three non-empty parts."
            )
        return f"{parts[0].strip().lower()}|{parts[1].strip().lower()}|{parts[2].strip()}"
    return cleaned.lower()


def _normalize_board_region(region: Optional[Any]) -> str:
    if region is None:
        return "global"
    if not isinstance(region, str):
        raise ValueError(f"Invalid board region '{region}'. Allowed: {ALLOWED_BOARD_REGIONS}")
    cleaned = region.strip().lower()
    if not cleaned:
        return "global"
    if cleaned not in ALLOWED_BOARD_REGIONS:
        raise ValueError(f"Invalid board region '{region}'. Allowed: {ALLOWED_BOARD_REGIONS}")
    return cleaned


def _normalize_board_source(source: Any) -> str:
    if not isinstance(source, str):
        raise ValueError(f"Invalid board source '{source}'. Allowed: {ALLOWED_BOARD_SOURCES}")
    cleaned = source.strip().lower()
    if cleaned not in ALLOWED_BOARD_SOURCES:
        raise ValueError(f"Invalid board source '{source}'. Allowed: {ALLOWED_BOARD_SOURCES}")
    return cleaned


def _board_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["ats"] = d["ats_type"]
    return d



def sync_manual_boards(
    boards: Sequence[Mapping[str, Any]],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Upserts YAML manual board dicts into ats_boards with source='manual' and
    pinned derived from entry.get('pinned', True) (1 or 0).
    Previously pinned rows absent from `boards` are kept in history with pinned=0.
    """
    normalized_entries: dict[tuple[str, str, str], tuple[str, int, int]] = {}
    for entry in boards:
        raw_ats = entry.get("ats") if entry.get("ats") is not None else entry.get("ats_type")
        ats_type = _normalize_board_ats(raw_ats)
        slug = _normalize_board_slug(entry.get("slug"), ats_type=ats_type)
        region = _normalize_board_region(entry.get("region"))
        company = str(entry.get("company") or "").strip() or slug
        enabled = 1 if entry.get("enabled", True) else 0
        pinned = 1 if entry.get("pinned", True) else 0
        normalized_entries[(ats_type, slug, region)] = (company, enabled, pinned)

    _init_db(db_path)
    now = _utc_now_iso()
    inserted = 0
    updated = 0
    unpinned = 0

    conn = _get_connection(db_path)
    try:
        with conn:
            for (ats_type, slug, region), (company, enabled, pinned) in normalized_entries.items():
                existing = conn.execute(
                    "SELECT id, user_disabled FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
                    (ats_type, slug, region),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO ats_boards (
                            ats_type, slug, region, company, source,
                            enabled, pinned, consecutive_errors, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'manual', ?, ?, 0, ?, ?)
                        """,
                        (ats_type, slug, region, company, enabled, pinned, now, now),
                    )
                    inserted += 1
                else:
                    effective_enabled = (
                        0
                        if (int(existing["user_disabled"] or 0) == 1 and enabled == 1)
                        else enabled
                    )
                    conn.execute(
                        """
                        UPDATE ats_boards
                           SET company = ?,
                               source = 'manual',
                               enabled = ?,
                               pinned = ?,
                               updated_at = ?
                         WHERE id = ?
                        """,
                        (company, effective_enabled, pinned, now, int(existing["id"])),
                    )
                    updated += 1

            pinned_rows = conn.execute(
                "SELECT id, ats_type, slug, region FROM ats_boards WHERE pinned = 1"
            ).fetchall()
            to_unpin = [
                int(r["id"])
                for r in pinned_rows
                if (r["ats_type"], r["slug"], r["region"]) not in normalized_entries
            ]
            if to_unpin:
                placeholders = ", ".join("?" for _ in to_unpin)
                conn.execute(
                    f"UPDATE ats_boards SET pinned = 0, updated_at = ? WHERE id IN ({placeholders})",
                    (now, *to_unpin),
                )
                unpinned = len(to_unpin)
    finally:
        conn.close()

    return {"inserted": inserted, "updated": updated, "unpinned": unpinned}


def reconcile_manual_boards(
    boards: Sequence[Mapping[str, Any]],
    *,
    blocked_boards: Sequence[Mapping[str, Any]] = (),
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Syncs YAML manual boards into ats_boards, deletes removed source='manual' rows,
    and disables/removes any rows matching blocked_boards.
    """
    stats = sync_manual_boards(boards, db_path=db_path)

    normalized_keys: set[tuple[str, str, str]] = set()
    for entry in boards:
        raw_ats = entry.get("ats") if entry.get("ats") is not None else entry.get("ats_type")
        ats_type = _normalize_board_ats(raw_ats)
        slug = _normalize_board_slug(entry.get("slug"), ats_type=ats_type)
        region = _normalize_board_region(entry.get("region"))
        normalized_keys.add((ats_type, slug, region))

    blocked_any_region: set[tuple[str, str]] = set()
    blocked_with_region: set[tuple[str, str, str]] = set()
    for item in blocked_boards or ():
        raw_ats = item.get("ats") if item.get("ats") is not None else item.get("ats_type")
        raw_slug = item.get("slug")
        if not raw_ats or not raw_slug:
            continue
        b_ats = str(raw_ats).strip().lower()
        b_slug = _normalize_board_slug(raw_slug, ats_type=b_ats)
        raw_reg = item.get("region")
        if raw_reg is not None and str(raw_reg).strip():
            blocked_with_region.add((b_ats, b_slug, _normalize_board_region(raw_reg)))
        else:
            blocked_any_region.add((b_ats, b_slug))

    now = _utc_now_iso()
    deleted = 0
    blocked_disabled = 0

    conn = _get_connection(db_path)
    try:
        with conn:
            manual_rows = conn.execute(
                "SELECT id, ats_type, slug, region FROM ats_boards WHERE source = 'manual'"
            ).fetchall()
            to_delete = [
                int(r["id"])
                for r in manual_rows
                if (r["ats_type"], r["slug"], r["region"]) not in normalized_keys
            ]
            if to_delete:
                placeholders = ", ".join("?" for _ in to_delete)
                conn.execute(f"DELETE FROM ats_boards WHERE id IN ({placeholders})", to_delete)
                deleted = len(to_delete)

            if blocked_any_region or blocked_with_region:
                all_rows = conn.execute(
                    "SELECT id, ats_type, slug, region, source, enabled FROM ats_boards"
                ).fetchall()
                for row in all_rows:
                    r_ats = (row["ats_type"] or "").strip().lower()
                    r_slug = (row["slug"] or "").strip().lower()
                    r_reg = (row["region"] or "global").strip().lower()
                    is_blocked = (
                        (r_ats, r_slug) in blocked_any_region
                        or (r_ats, r_slug, r_reg) in blocked_with_region
                    )
                    if not is_blocked:
                        continue
                    if row["source"] == "manual":
                        conn.execute("DELETE FROM ats_boards WHERE id = ?", (int(row["id"]),))
                        deleted += 1
                    elif int(row["enabled"] or 0) == 1:
                        conn.execute(
                            """
                            UPDATE ats_boards
                               SET enabled = 0,
                                   user_disabled = 1,
                                   updated_at = ?
                             WHERE id = ?
                            """,
                            (now, int(row["id"])),
                        )
                        blocked_disabled += 1
    finally:
        conn.close()

    return {
        **stats,
        "deleted": deleted,
        "blocked_disabled": blocked_disabled,
    }


def delete_board(board_id: int, db_path: Path | str = DEFAULT_DB_PATH) -> bool:
    """Deletes an ats_boards row by id. Returns True if a row was deleted."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM ats_boards WHERE id = ?", (int(board_id),))
            return cur.rowcount > 0
    finally:
        conn.close()


def upsert_discovered_board(
    ats_type: str,
    slug: str,
    company: str,
    source: str,
    region: str = "global",
    pinned: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[bool, int]:
    """
    Inserts a newly discovered board if (ats_type, slug, region) does not exist.
    Never overwrites existing disabled/pinned/source/company state.
    Returns (inserted, board_id).
    """
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    norm_source = _normalize_board_source(source)
    norm_company = (company or "").strip() or norm_slug
    pinned_int = 1 if pinned else 0

    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            existing = conn.execute(
                "SELECT id FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
                (norm_ats, norm_slug, norm_region),
            ).fetchone()
            if existing is not None:
                return False, int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO ats_boards (
                    ats_type, slug, region, company, source,
                    enabled, pinned, consecutive_errors, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, 0, ?, ?)
                """,
                (norm_ats, norm_slug, norm_region, norm_company, norm_source, pinned_int, now, now),
            )
            return True, int(cur.lastrowid)
    finally:
        conn.close()


def get_board_by_key(
    ats_type: str,
    slug: str,
    region: str = "global",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Optional[dict]:
    """Fetches a single ats_boards row by normalized (ats_type, slug, region)."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM ats_boards WHERE ats_type = ? AND slug = ? AND region = ?",
            (norm_ats, norm_slug, norm_region),
        ).fetchone()
        return _board_row_to_dict(row) if row else None
    finally:
        conn.close()


def fetch_all_boards(
    include_disabled: bool = True,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """Returns ats_boards rows ordered by id ASC."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        query = "SELECT * FROM ats_boards"
        if not include_disabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"
        rows = conn.execute(query).fetchall()
        return [_board_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def list_active_boards(
    ats_filter: Optional[str] = None,
    company_filter: Optional[str] = None,
    blocked_boards: Optional[Sequence[Mapping[str, Any]]] = None,
    blocked_companies: Optional[Sequence[str]] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict]:
    """
    Returns enabled ats_boards rows ordered by id ASC, excluding blocked boards/companies
    and applying optional ats_filter and company_filter (company or slug).
    """
    ats_norm = ats_filter.strip().lower() if ats_filter and ats_filter.strip() else None
    comp_norm = company_filter.strip().lower() if company_filter and company_filter.strip() else None

    blocked_any_region: set[tuple[str, str]] = set()
    blocked_with_region: set[tuple[str, str, str]] = set()
    for item in blocked_boards or ():
        raw_ats = item.get("ats") if item.get("ats") is not None else item.get("ats_type")
        raw_slug = item.get("slug")
        if not raw_ats or not raw_slug:
            continue
        b_ats = str(raw_ats).strip().lower()
        b_slug = str(raw_slug).strip().lower()
        raw_reg = item.get("region")
        if raw_reg is not None and str(raw_reg).strip():
            blocked_with_region.add((b_ats, b_slug, str(raw_reg).strip().lower()))
        else:
            blocked_any_region.add((b_ats, b_slug))

    blocked_comp_raw: set[str] = set()
    blocked_comp_norm: set[str] = set()
    for comp in blocked_companies or ():
        raw = str(comp or "").strip().lower()
        if not raw:
            continue
        blocked_comp_raw.add(raw)
        norm = _normalize_company_name(raw)
        if norm:
            blocked_comp_norm.add(norm)

    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute("SELECT * FROM ats_boards WHERE enabled = 1 ORDER BY id ASC").fetchall()
    finally:
        conn.close()

    result: list[dict] = []
    for row in rows:
        row_ats = (row["ats_type"] or "").strip().lower()
        row_slug = (row["slug"] or "").strip().lower()
        row_reg = (row["region"] or "global").strip().lower()
        row_comp_raw = (row["company"] or "").strip().lower()
        row_comp_norm = _normalize_company_name(row["company"])

        if ats_norm and row_ats != ats_norm:
            continue
        if comp_norm and comp_norm not in (row_comp_raw, row_slug):
            continue
        if (row_ats, row_slug) in blocked_any_region or (row_ats, row_slug, row_reg) in blocked_with_region:
            continue
        if row_comp_raw in blocked_comp_raw or (row_comp_norm and row_comp_norm in blocked_comp_norm):
            continue

        result.append(_board_row_to_dict(row))
    return result


def record_board_poll_result(
    board_id: int,
    ok: bool,
    error_msg: Optional[str] = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Records poll success or failure for a board ID."""
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            if ok:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET consecutive_errors = 0,
                           last_error = NULL,
                           last_polled_at = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, now, int(board_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET consecutive_errors = consecutive_errors + 1,
                           last_error = ?,
                           last_polled_at = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (error_msg, now, now, int(board_id)),
                )
            if cur.rowcount == 0:
                raise KeyError(f"Board ID {board_id} does not exist in {db_path}")
    finally:
        conn.close()


def mark_board_matched(
    ats_type: str,
    slug: str,
    region: str = "global",
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Updates last_match_at for the matching board. Returns True if a row was updated."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)

    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE ats_boards
                   SET last_match_at = ?,
                       updated_at = ?
                 WHERE ats_type = ? AND slug = ? AND region = ?
                """,
                (now, now, norm_ats, norm_slug, norm_region),
            )
            return cur.rowcount > 0
    finally:
        conn.close()


def prune_boards(
    max_consecutive_errors: int = 2,
    max_stale_days: Optional[int] = 60,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """
    Disables boards with consecutive_errors >= max_consecutive_errors, and (when max_stale_days
    is not None) disables non-pinned boards whose COALESCE(last_match_at, created_at) is
    strictly older than now - max_stale_days.
    """
    _init_db(db_path)
    now = _utc_now_iso()
    now_dt = _parse_iso_utc(now) or datetime.now(timezone.utc).replace(microsecond=0)

    error_pruned = 0
    stale_pruned = 0
    conn = _get_connection(db_path)
    try:
        with conn:
            err_cur = conn.execute(
                """
                UPDATE ats_boards
                   SET enabled = 0,
                       updated_at = ?
                 WHERE enabled = 1
                   AND pinned = 0
                   AND consecutive_errors >= ?
                """,
                (now, int(max_consecutive_errors)),
            )
            error_pruned = int(err_cur.rowcount)

            if max_stale_days is not None:
                cutoff_dt = now_dt - timedelta(days=int(max_stale_days))
                candidates = conn.execute(
                    """
                    SELECT id, COALESCE(last_match_at, created_at) AS ref_ts
                      FROM ats_boards
                     WHERE enabled = 1
                       AND pinned = 0
                    """
                ).fetchall()
                stale_ids: list[int] = []
                for row in candidates:
                    ref_dt = _parse_iso_utc(row["ref_ts"])
                    if ref_dt is not None and ref_dt < cutoff_dt:
                        stale_ids.append(int(row["id"]))
                if stale_ids:
                    placeholders = ", ".join("?" for _ in stale_ids)
                    conn.execute(
                        f"UPDATE ats_boards SET enabled = 0, updated_at = ? WHERE id IN ({placeholders})",
                        (now, *stale_ids),
                    )
                    stale_pruned = len(stale_ids)
    finally:
        conn.close()

    return {
        "error_pruned": error_pruned,
        "stale_pruned": stale_pruned,
        "total_pruned": error_pruned + stale_pruned,
    }


def get_board_counts(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Returns aggregate counts for ats_boards grouped by status, ats_type, and source."""
    _init_db(db_path)
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT ats_type, source, enabled, pinned FROM ats_boards"
        ).fetchall()
    finally:
        conn.close()

    by_ats = {a: 0 for a in ALLOWED_BOARD_ATS_TYPES}
    by_source = {s: 0 for s in ALLOWED_BOARD_SOURCES}
    active = 0
    disabled = 0
    pinned = 0
    for r in rows:
        if r["enabled"]:
            active += 1
        else:
            disabled += 1
        if r["pinned"]:
            pinned += 1
        ats_k = r["ats_type"]
        if ats_k in by_ats:
            by_ats[ats_k] += 1
        src_k = r["source"]
        if src_k in by_source:
            by_source[src_k] += 1

    return {
        "total": len(rows),
        "active": active,
        "disabled": disabled,
        "pinned": pinned,
        "by_ats": by_ats,
        "by_source": by_source,
    }


def record_failed_board_candidate(
    ats_type: str,
    slug: str,
    region: str = "global",
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Records or refreshes a failed board candidate timestamp for negative-cache TTL skipping."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO failed_board_candidates (ats_type, slug, region, failed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ats_type, slug, region)
                DO UPDATE SET failed_at = excluded.failed_at
                """,
                (norm_ats, norm_slug, norm_region, now),
            )
    finally:
        conn.close()


def get_recent_failed_board_candidates(
    *,
    ttl_days: int = 14,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> set[tuple[str, str, str]]:
    """Returns (ats_type, slug, region) keys that failed verification within `ttl_days`."""
    _init_db(db_path)
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(ttl_days))
    conn = _get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT ats_type, slug, region, failed_at FROM failed_board_candidates"
        ).fetchall()
    finally:
        conn.close()

    recent: set[tuple[str, str, str]] = set()
    for row in rows:
        failed_dt = _parse_iso_utc(row["failed_at"])
        if failed_dt is not None and failed_dt >= cutoff:
            recent.add((row["ats_type"], row["slug"], row["region"]))
    return recent


def is_failed_board_candidate(
    ats_type: str,
    slug: str,
    region: str = "global",
    *,
    ttl_days: int = 14,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Returns True when (ats_type, slug, region) failed verification within `ttl_days`."""
    norm_ats = _normalize_board_ats(ats_type)
    norm_slug = _normalize_board_slug(slug, ats_type=norm_ats)
    norm_region = _normalize_board_region(region)
    return (norm_ats, norm_slug, norm_region) in get_recent_failed_board_candidates(
        ttl_days=ttl_days, db_path=db_path
    )



def set_board_enabled(
    board_id: int,
    enabled: bool,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Toggles enabled state on an ats_boards row. Returns True if row existed, else False."""
    _init_db(db_path)
    now = _utc_now_iso()
    conn = _get_connection(db_path)
    try:
        with conn:
            if enabled:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET enabled = 1,
                           user_disabled = 0,
                           consecutive_errors = 0,
                           last_error = NULL,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, int(board_id)),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE ats_boards
                       SET enabled = 0,
                           user_disabled = 1,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (now, int(board_id)),
                )
            return cur.rowcount > 0
    finally:
        conn.close()


