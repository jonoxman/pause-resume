from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any, Iterable, Optional

from resume_agent import PROJECT_ROOT
from resume_agent.core import db


DEFAULT_CACHE_PATH = PROJECT_ROOT / "data" / "ingested_jobs_cache.json"
DEFAULT_TTL_DAYS = 14


def resolve_cache_path(
    cache_path: Optional[Path | str],
    db_path: Path | str = db.DEFAULT_DB_PATH,
) -> Path:
    """Resolves the cache path, isolating non-default test DBs to a sibling cache file."""
    if cache_path is not None:
        return Path(cache_path)
    resolved_db = Path(db_path).resolve()
    if resolved_db == Path(db.DEFAULT_DB_PATH).resolve():
        return DEFAULT_CACHE_PATH
    return resolved_db.parent / "ingested_jobs_cache.json"


def normalize_cache_key(key: Optional[str]) -> str:
    """Normalizes a dedupe_key or canonical URL for consistent cache lookups."""
    raw = (key or "").strip()
    if not raw:
        return ""
    lower = raw.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return db.normalize_url(raw)
    return raw


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class IngestedJobsCache:
    """Disk-backed TTL cache of seen job dedupe keys / normalized canonical URLs."""

    def __init__(
        self,
        cache_path: Path | str = DEFAULT_CACHE_PATH,
        ttl_days: int = DEFAULT_TTL_DAYS,
    ) -> None:
        if isinstance(ttl_days, bool):
            raise ValueError(f"ttl_days must be an integer >= 0, got {ttl_days!r}.")
        self.cache_path = Path(cache_path)
        self.ttl_days = int(ttl_days)
        self._lock = threading.RLock()
        self._entries: dict[str, str] = {}
        self.last_pruned_count: int = 0
        if self.enabled:
            self.load()

    @property
    def enabled(self) -> bool:
        return self.ttl_days > 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def load(self) -> None:
        """Loads cache entries from disk and prunes expired entries."""
        with self._lock:
            self._entries.clear()
            if not self.enabled or not self.cache_path.exists():
                return
            try:
                raw_text = self.cache_path.read_text(encoding="utf-8")
                payload = json.loads(raw_text)
            except (OSError, json.JSONDecodeError):
                return

            raw_entries: Any = payload
            if isinstance(payload, dict) and isinstance(payload.get("entries"), dict) and len(payload) <= 2:
                raw_entries = payload["entries"]

            if not isinstance(raw_entries, dict):
                return

            for key, ts in raw_entries.items():
                if not isinstance(key, str) or not isinstance(ts, str):
                    continue
                norm = normalize_cache_key(key)
                if norm:
                    self._entries[norm] = ts
            self.last_pruned_count = self.prune_expired()

    def prune_expired(self) -> int:
        """Removes entries older than ttl_days. Returns the number of removed entries."""
        with self._lock:
            if not self.enabled:
                removed = len(self._entries)
                self._entries.clear()
                return removed
            cutoff = datetime.now(timezone.utc) - timedelta(days=self.ttl_days)
            expired = [
                k
                for k, ts in self._entries.items()
                if (parsed := _parse_iso_utc(ts)) is None or parsed < cutoff
            ]
            for k in expired:
                del self._entries[k]
            return len(expired)

    def contains(self, key: Optional[str]) -> bool:
        """Returns True if the normalized key is present in the active cache."""
        if not self.enabled:
            return False
        norm = normalize_cache_key(key)
        if not norm:
            return False
        with self._lock:
            return norm in self._entries

    def add(self, key: Optional[str], *, timestamp: Optional[str] = None) -> None:
        """Records a key with the current UTC ISO timestamp (or provided timestamp)."""
        if not self.enabled:
            return
        norm = normalize_cache_key(key)
        if not norm:
            return
        ts = timestamp or db.utc_now_iso()
        with self._lock:
            self._entries[norm] = ts

    def add_many(self, keys: Iterable[Optional[str]]) -> None:
        """Records multiple keys with the current UTC ISO timestamp."""
        if not self.enabled:
            return
        ts = db.utc_now_iso()
        with self._lock:
            for key in keys:
                norm = normalize_cache_key(key)
                if norm:
                    self._entries[norm] = ts

    def save(self) -> None:
        """Atomically writes the pruned cache to disk as UTF-8 JSON."""
        if not self.enabled:
            return
        with self._lock:
            self.prune_expired()
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Optional[Path] = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.cache_path.parent),
                    prefix=".ingested_cache_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    json.dump(self._entries, tmp_file, ensure_ascii=False, indent=2)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                os.replace(str(tmp_path), str(self.cache_path))
                tmp_path = None
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def clear(self) -> None:
        """Clears in-memory entries and deletes the cache file if present."""
        with self._lock:
            self._entries.clear()
            self.cache_path.unlink(missing_ok=True)

    def seed_from_db(self, db_path: Path | str = db.DEFAULT_DB_PATH) -> int:
        """Seeds cache from jobs.dedupe_key when the cache file does not exist yet."""
        if not self.enabled:
            return 0
        with self._lock:
            if self.cache_path.exists():
                return 0
            db_file = Path(db_path)
            if not db_file.exists():
                return 0
            keys: list[str] = []
            try:
                with db.get_connection(db_file) as conn:
                    rows = conn.execute(
                        "SELECT dedupe_key FROM jobs WHERE dedupe_key IS NOT NULL AND dedupe_key != ''"
                    ).fetchall()
                    keys = [str(row["dedupe_key"]) for row in rows if row["dedupe_key"]]
            except sqlite3.Error:
                return 0
            if not keys:
                return 0
            self.add_many(keys)
            self.save()
            return len(keys)


class DiscoveryBudget:
    """Thread-safe shared cap tracker for newly inserted jobs and discovery runtime."""

    def __init__(
        self,
        max_new_jobs: Optional[int] = None,
        max_runtime_sec: Optional[float] = None,
    ) -> None:
        if max_new_jobs is not None:
            if isinstance(max_new_jobs, bool) or int(max_new_jobs) < 1:
                raise ValueError(f"max_new_jobs must be an integer >= 1, got {max_new_jobs!r}.")
            max_new_jobs = int(max_new_jobs)
        if max_runtime_sec is not None:
            if isinstance(max_runtime_sec, bool) or float(max_runtime_sec) <= 0:
                raise ValueError(f"max_runtime_sec must be > 0, got {max_runtime_sec!r}.")
            max_runtime_sec = float(max_runtime_sec)

        self.max_new_jobs = max_new_jobs
        self.max_runtime_sec = max_runtime_sec
        self._start_monotonic = time.monotonic() if max_runtime_sec is not None else 0.0
        self._lock = threading.Lock()
        self._new_jobs = 0
        self._stopped_reason: Optional[str] = None

    @property
    def new_jobs_count(self) -> int:
        with self._lock:
            return self._new_jobs

    @property
    def elapsed_sec(self) -> float:
        return time.monotonic() - self._start_monotonic

    @property
    def stopped_reason(self) -> Optional[str]:
        with self._lock:
            return self._stopped_reason

    def check_exhausted(self) -> Optional[str]:
        """Checks whether either cap has been reached and returns the stopped_reason."""
        with self._lock:
            if self._stopped_reason is not None:
                return self._stopped_reason
            if self.max_new_jobs is not None and self._new_jobs >= self.max_new_jobs:
                self._stopped_reason = "max_new_jobs"
                return self._stopped_reason
            if (
                self.max_runtime_sec is not None
                and (time.monotonic() - self._start_monotonic) >= self.max_runtime_sec
            ):
                self._stopped_reason = "max_runtime_sec"
                return self._stopped_reason
            return None

    def should_stop(self) -> bool:
        return self.check_exhausted() is not None

    def record_inserted(self, count: int = 1) -> bool:
        """Records newly inserted unique jobs (duplicates must NOT call this). Returns True if exhausted."""
        with self._lock:
            self._new_jobs += int(count)
            if (
                self._stopped_reason is None
                and self.max_new_jobs is not None
                and self._new_jobs >= self.max_new_jobs
            ):
                self._stopped_reason = "max_new_jobs"
            elif (
                self._stopped_reason is None
                and self.max_runtime_sec is not None
                and (time.monotonic() - self._start_monotonic) >= self.max_runtime_sec
            ):
                self._stopped_reason = "max_runtime_sec"
            return self._stopped_reason is not None


def touch_last_seen(dedupe_keys: Iterable[str], *, db_path: Path | str = db.DEFAULT_DB_PATH) -> int:
    """Batch-updates jobs.last_seen_at for jobs skipped early via IngestedJobsCache."""
    keys = list({normalize_cache_key(k) for k in dedupe_keys if k and normalize_cache_key(k)})
    if not keys:
        return 0
    db_file = Path(db_path)
    if not db_file.exists():
        return 0
    now_iso = db.utc_now_iso()
    try:
        with db.get_connection(db_file) as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.executemany(
                "UPDATE jobs SET last_seen_at = ? WHERE dedupe_key = ?",
                [(now_iso, key) for key in keys],
            )
            conn.commit()
        return len(keys)
    except sqlite3.Error:
        return 0
