"""Database connection, locking, transaction, and URL/key helpers."""

from __future__ import annotations

import hashlib
import random
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from resume_agent import PROJECT_ROOT

_T = TypeVar("_T")
_WRITE_LOCK = threading.RLock()
_CSV_EXPORT_LOCK = threading.RLock()

DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"
DEFAULT_CSV_PATH = PROJECT_ROOT / "tailored_resumes" / "batch_summary.csv"

STRIP_QUERY_PARAMS = {
    "gh_src",
    "ref",
    "source",
    "fbclid",
    "gclid",
    "lever-origin",
    "lever-source",
    "mc_cid",
    "mc_eid",
    "igshid",
    "trk",
    "trkinfo",
    "refid",
    "trackingid",
    "xkcb",
    "camk",
    "from",
    "tk",
    "mtk",
}


def _pkg_attr(name: str, fallback: Any) -> Any:
    pkg = sys.modules.get(__package__)
    if pkg is not None and hasattr(pkg, name):
        return getattr(pkg, name)
    return fallback


def _get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    return _pkg_attr("get_connection", get_connection)(db_path)


def _utc_now_iso() -> str:
    return _pkg_attr("utc_now_iso", utc_now_iso)()


def _local_today_iso() -> str:
    return _pkg_attr("local_today_iso", local_today_iso)()


def _init_db(db_path: Path | str = DEFAULT_DB_PATH) -> None:
    fn = _pkg_attr("init_db", None)
    if fn is None:
        from .schema import init_db as fn
    fn(db_path)


def utc_now_iso() -> str:
    """Returns current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _fallback_normalize_url(url: str) -> str:
    """Built-in URL normalization used when ats_classifier is unavailable."""
    raw = (url or "").strip()
    if not raw:
        return ""

    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    filtered_query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        k_low = k.lower()
        if k_low.startswith("utm_") or k_low in STRIP_QUERY_PARAMS:
            continue
        filtered_query.append((k, v))
    filtered_query.sort(key=lambda kv: (kv[0], kv[1]))
    query_str = urlencode(filtered_query, doseq=True)

    path = re.sub(r"/{2,}", "/", parts.path or "")
    if path.endswith("/"):
        path = path.rstrip("/")

    return urlunsplit((scheme, netloc, path, query_str, ""))


def normalize_url(url: str) -> str:
    """Normalizes a URL for deduplication (delegates to ats_classifier when available)."""
    try:
        from resume_agent.discovery.ats_classifier import normalize_url as _norm
    except ImportError:
        return _fallback_normalize_url(url)
    return _norm(url)


def compute_text_dedupe_key(raw_text: str) -> str:
    """Computes a deterministic hash key from whitespace-collapsed, lowercased job text."""
    collapsed = re.sub(r"\s+", " ", (raw_text or "")).strip().lower()
    digest = hashlib.sha256(collapsed.encode("utf-8")).hexdigest()
    return f"text_sha256:{digest}"


def compute_dedupe_key(raw_text: str, canonical_url: Optional[str] = None) -> str:
    """Uses normalized canonical_url when available, otherwise hashes normalized raw_text."""
    if canonical_url and canonical_url.strip():
        return normalize_url(canonical_url)
    return compute_text_dedupe_key(raw_text)


def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Opens a SQLite connection with required WAL, FK, and busy_timeout pragmas."""
    resolved = Path(db_path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn



def local_today_iso() -> str:
    """Returns current local calendar date in YYYY-MM-DD format (derived from utc_now_iso)."""
    now_dt = _parse_iso_utc(_utc_now_iso()) or datetime.now(timezone.utc).replace(microsecond=0)
    return now_dt.astimezone().date().isoformat()



def _parse_iso_utc(value: Optional[str]) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def _run_write_transaction(
    db_path: Path | str,
    fn: Callable[[sqlite3.Connection], _T],
    *,
    max_retries: int = 6,
) -> _T:
    """
    Runs a serialized BEGIN IMMEDIATE SQLite write transaction with bounded retry
    on SQLITE_BUSY / locked errors across threads and processes.
    """
    with _WRITE_LOCK:
        _init_db(db_path)
        for attempt in range(max_retries):
            conn = _get_connection(db_path)
            conn.isolation_level = None
            try:
                conn.execute("BEGIN IMMEDIATE;")
                result = fn(conn)
                conn.execute("COMMIT;")
                return result
            except sqlite3.OperationalError as exc:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                msg = str(exc).lower()
                is_lock = "locked" in msg or "busy" in msg
                if is_lock and attempt < max_retries - 1:
                    time.sleep(0.05 * (2**attempt) + random.uniform(0.0, 0.05))
                    continue
                raise
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
        raise sqlite3.OperationalError("SQLite write transaction exhausted retries.")

