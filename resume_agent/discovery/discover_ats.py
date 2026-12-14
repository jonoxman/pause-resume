import argparse
import concurrent.futures
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from bs4 import BeautifulSoup
from curl_cffi import requests

from resume_agent.core import config_loader, db, http_client
from resume_agent.core.db.connection import get_connection
from resume_agent.core.progress import ProgressReporter
from resume_agent.discovery import ats_classifier, ats_providers, ingested_cache as ingested_cache_mod, prefilter
from resume_agent.discovery.ats_providers import (
    ashby as _ashby_provider,
    breezy as _breezy_provider,
    common as _provider_common,
    greenhouse as _greenhouse_provider,
    lever as _lever_provider,
    personio as _personio_provider,
    pinpoint as _pinpoint_provider,
    recruitee as _recruitee_provider,
    rippling as _rippling_provider,
    smartrecruiters as _smartrecruiters_provider,
    teamtailor as _teamtailor_provider,
    workable as _workable_provider,
    workday as _workday_provider,
)

logger = logging.getLogger(__name__)

MAX_DESCRIPTION_CHARS = _provider_common.MAX_DESCRIPTION_CHARS

_html_to_clean_text = _provider_common.html_to_clean_text
_clean_plain_text = _provider_common.clean_plain_text
_parse_timestamp = _provider_common.parse_timestamp
_match_workplace_text = _provider_common.match_workplace_text
_normalize_workplace_type = _provider_common.normalize_workplace_type
_format_raw_text = _provider_common.format_raw_text
_distinct_apply_url = _provider_common.distinct_apply_url


def _build_board_url(board: dict[str, Any]) -> str:
    """Builds the public JSON feed URL for a configured ATS board."""
    return ats_providers.build_board_url(
        board["ats"],
        board["slug"],
        region=str(board.get("region") or "global"),
    )


_parse_greenhouse_jobs = _greenhouse_provider.parse_jobs
_parse_lever_jobs = _lever_provider.parse_jobs
_parse_ashby_jobs = _ashby_provider.parse_jobs
_parse_smartrecruiters_description = _smartrecruiters_provider.parse_description
_parse_smartrecruiters_jobs = _smartrecruiters_provider.parse_jobs
_parse_workable_jobs = _workable_provider.parse_jobs
_parse_recruitee_jobs = _recruitee_provider.parse_jobs
_parse_rippling_jobs = _rippling_provider.parse_jobs
_parse_workday_jobs = _workday_provider.parse_jobs
_parse_pinpoint_jobs = _pinpoint_provider.parse_jobs
_normalize_breezy_workplace = _breezy_provider.normalize_breezy_workplace
_parse_breezy_jobs = _breezy_provider.parse_jobs
_parse_personio_jobs = _personio_provider.parse_jobs
_parse_teamtailor_jobs = _teamtailor_provider.parse_jobs
_PARSERS = ats_providers.BOARD_JOB_PARSERS


def _filter_boards(
    boards: Sequence[Mapping[str, Any]],
    *,
    company_filter: Optional[str] = None,
    ats_filter: Optional[str] = None,
    blocked_boards: Optional[Sequence[Mapping[str, Any]]] = None,
    blocked_companies: Optional[Sequence[str]] = None,
) -> list[dict[str, Any]]:
    """Selects enabled boards matching optional filters and excluding blocked boards/companies."""
    comp_norm = company_filter.strip().lower() if company_filter and company_filter.strip() else None
    ats_norm = ats_filter.strip().lower() if ats_filter and ats_filter.strip() else None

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
        norm = db._normalize_company_name(raw)
        if norm:
            blocked_comp_norm.add(norm)

    selected: list[dict[str, Any]] = []
    for board in boards:
        if not board.get("enabled", True):
            continue
        row_ats = str(board.get("ats") or board.get("ats_type") or "").strip().lower()
        row_slug = str(board.get("slug") or "").strip().lower()
        row_reg = str(board.get("region") or "global").strip().lower()
        row_comp_raw = str(board.get("company") or "").strip().lower()
        row_comp_norm = db._normalize_company_name(board.get("company"))

        if ats_norm and row_ats != ats_norm:
            continue
        if comp_norm and comp_norm not in (row_comp_raw, row_slug):
            continue
        if (row_ats, row_slug) in blocked_any_region or (row_ats, row_slug, row_reg) in blocked_with_region:
            continue
        if row_comp_raw in blocked_comp_raw or (row_comp_norm and row_comp_norm in blocked_comp_norm):
            continue

        board_copy = dict(board)
        board_copy["ats"] = row_ats
        selected.append(board_copy)
    return selected


def _load_dry_run_boards(
    *,
    yaml_boards: Sequence[Mapping[str, Any]],
    db_path: Path | str,
    company_filter: Optional[str] = None,
    ats_filter: Optional[str] = None,
    blocked_boards: Optional[Sequence[Mapping[str, Any]]] = None,
    blocked_companies: Optional[Sequence[str]] = None,
    sync_yaml: bool = True,
) -> list[dict[str, Any]]:
    """
    Builds the active board list in-memory for --dry-run without creating or writing to SQLite.
    """
    candidates: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    if sync_yaml:
        for entry in yaml_boards:
            raw_ats = entry.get("ats") if entry.get("ats") is not None else entry.get("ats_type")
            b_ats = str(raw_ats or "").strip().lower()
            b_slug = str(entry.get("slug") or "").strip().lower()
            b_reg = str(entry.get("region") or "global").strip().lower()
            key = (b_ats, b_slug, b_reg)
            seen_keys.add(key)
            if entry.get("enabled", True):
                item = dict(entry)
                item["ats"] = b_ats
                item["region"] = b_reg
                candidates.append(item)

    db_file = Path(db_path)
    if db_file.exists():
        conn = get_connection(db_file)
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ats_boards'"
            ).fetchone()
            if has_table is not None:
                rows = conn.execute(
                    "SELECT * FROM ats_boards WHERE enabled = 1 ORDER BY id ASC"
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    item["ats"] = item["ats_type"]
                    key = (
                        str(item["ats"]).strip().lower(),
                        str(item["slug"]).strip().lower(),
                        str(item.get("region") or "global").strip().lower(),
                    )
                    if key not in seen_keys:
                        candidates.append(item)
                        seen_keys.add(key)
        finally:
            conn.close()

    return _filter_boards(
        candidates,
        company_filter=company_filter,
        ats_filter=ats_filter,
        blocked_boards=blocked_boards,
        blocked_companies=blocked_companies,
    )


class _ProviderRateLimiter:
    """Thread-safe per-ATS-provider pacing lock using ats_delay_sec."""

    def __init__(self, delay_sec: float) -> None:
        self._delay_sec = float(delay_sec)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._last_call_ts: dict[str, Optional[float]] = {}

    def wait(self, provider: str) -> None:
        if self._delay_sec <= 0:
            return
        key = provider.strip().lower()
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
        with lock:
            last_ts = self._last_call_ts.get(key)
            if last_ts is not None:
                remaining = self._delay_sec - (time.monotonic() - last_ts)
                if remaining > 0:
                    time.sleep(remaining)
            self._last_call_ts[key] = time.monotonic()


def _extract_html_description(raw_html: str) -> str:
    """Extracts the primary job description section from a Breezy posting HTML page."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    container = (
        soup.select_one(".description")
        or soup.select_one('[class*="job-description"]')
        or soup.select_one('[class*="description"]')
        or soup.find("main")
        or soup.find("article")
        or soup.body
        or soup
    )
    return _html_to_clean_text(str(container))


def _enrich_job_details(
    ats: str,
    jobs: list[dict[str, Any]],
    *,
    timeout_sec: float,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> None:
    """Fetches per-posting detail JSON or HTML for ATS feeds whose list endpoint omits descriptions."""
    for job in jobs:
        if budget is not None and budget.should_stop():
            break
        detail_url = job.pop("_detail_url", "")
        if not detail_url or job.get("description"):
            continue
        canon_url = str(job.get("canonical_url") or "").strip()
        if ingested_cache is not None and canon_url and ingested_cache.contains(canon_url):
            continue
        try:
            resp = http_client.http_get(
                detail_url,
                requests_mod=requests,
                impersonate="chrome",
                timeout=timeout_sec,
                max_retries=1,
                raise_for_status=False,
                sleep_fn=time.sleep,
            )
            if getattr(resp, "status_code", 200) >= 400:
                continue
            if ats == "breezy":
                raw_html = getattr(resp, "text", "")
                if isinstance(raw_html, str) and raw_html.strip():
                    desc = _extract_html_description(raw_html)
                    if desc:
                        job["description"] = desc
                continue
            detail = resp.json()
        except Exception:
            continue
        if not isinstance(detail, dict):
            continue

        if ats == "smartrecruiters":
            desc = _parse_smartrecruiters_description(detail)
            if desc:
                job["description"] = desc
        elif ats == "workable":
            desc_parts = [
                _html_to_clean_text(detail.get("description")),
                _html_to_clean_text(detail.get("requirements")),
                _html_to_clean_text(detail.get("benefits")),
            ]
            desc = re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)).strip()
            if desc:
                job["description"] = desc
        elif ats == "workday":
            info = detail.get("jobPostingInfo")
            if isinstance(info, dict):
                desc = _html_to_clean_text(info.get("jobDescription"))
                if desc:
                    job["description"] = desc
                if not job.get("job_id") and info.get("jobReqId"):
                    job["job_id"] = str(info["jobReqId"]).strip()
                if not job.get("location") and info.get("location"):
                    job["location"] = str(info["location"]).strip()
                if info.get("startDate"):
                    posted_at, posted_dt = _parse_timestamp(info.get("startDate"))
                    if posted_at:
                        job["posted_at"] = posted_at
                        job["posted_dt"] = posted_dt
                if info.get("remoteType"):
                    job["workplace_type"] = _normalize_workplace_type(
                        info.get("remoteType"),
                        location=job.get("location", ""),
                        title=job.get("role", ""),
                    )


_check_http_response = http_client.check_response
_RETRYABLE_HTTP_STATUS_CODES = http_client.RETRYABLE_HTTP_STATUS_CODES
_is_retryable_fetch_error = http_client.is_retryable_error


def _bulk_transfer_timeout(timeout_sec: float) -> float:
    """Scales transfer timeout for large bulk board feeds when timeout_sec >= 5.0."""
    t = float(timeout_sec)
    if t >= 5.0:
        return max(t * 3.0, 60.0)
    return t


def _request_with_retry(
    request_fn: Any,
    url: str,
    *,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
) -> Any:
    """Executes an HTTP request with bounded exponential-backoff retry on transient failures."""
    return http_client.request_with_retry(
        request_fn,
        url,
        max_retries=max_retries,
        base_delay_sec=base_delay_sec,
        raise_for_status=True,
        sleep_fn=time.sleep,
    )


def _fetch_workday_paginated(
    url: str,
    board: dict[str, Any],
    *,
    timeout_sec: float,
    max_jobs: int = 100,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> list[dict[str, Any]]:
    """Polls Workday CXS in 20-job pages up to max_jobs, stopping at total or empty page."""
    cap = max(1, int(max_jobs))
    page_size = 20
    offset = 0
    all_jobs: list[dict[str, Any]] = []
    bulk_timeout = _bulk_transfer_timeout(timeout_sec)

    while len(all_jobs) < cap:
        if budget is not None and budget.should_stop():
            break
        try:
            resp = http_client.http_post(
                url,
                requests_mod=requests,
                json={"appliedFacets": {}, "limit": page_size, "offset": offset, "searchText": ""},
                impersonate="chrome",
                timeout=bulk_timeout,
                max_retries=2,
                base_delay_sec=0.5,
                raise_for_status=True,
                sleep_fn=time.sleep,
            )
            payload = resp.json()
        except Exception as exc:
            if offset == 0:
                raise
            logger.warning("Workday pagination stopped at offset %d for %s: %s", offset, url, exc)
            break

        page_jobs = _parse_workday_jobs(payload, board)
        if not page_jobs:
            break

        remaining = cap - len(all_jobs)
        all_jobs.extend(page_jobs[:remaining])
        offset += len(page_jobs)

        total = payload.get("total") if isinstance(payload, dict) else None
        if isinstance(total, int) and total >= 0 and offset >= total:
            break
        if len(page_jobs) < page_size:
            break

    _enrich_job_details(
        "workday",
        all_jobs,
        timeout_sec=timeout_sec,
        ingested_cache=ingested_cache,
        budget=budget,
    )
    return all_jobs


def _fetch_board_jobs(
    board: dict[str, Any],
    *,
    timeout_sec: float,
    workday_max_jobs: int = 100,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> list[dict[str, Any]]:
    """Fetches and parses one ATS board's public JSON/XML/RSS endpoint."""
    ats = board["ats"].lower()
    url = _build_board_url(board)
    bulk_timeout = _bulk_transfer_timeout(timeout_sec)

    if ats == "workday":
        return _fetch_workday_paginated(
            url,
            board,
            timeout_sec=timeout_sec,
            max_jobs=workday_max_jobs,
            ingested_cache=ingested_cache,
            budget=budget,
        )

    if ats == "personio":
        slug = board["slug"].strip()
        region = str(board.get("region") or "global").strip().lower()
        primary_tld = "de" if region == "eu" else "com"
        alt_tld = "com" if primary_tld == "de" else "de"
        last_exc: Optional[Exception] = None
        for tld in (primary_tld, alt_tld):
            cand_url = f"https://{slug}.jobs.personio.{tld}/xml"
            try:
                resp = http_client.http_get(
                    cand_url,
                    requests_mod=requests,
                    impersonate="chrome",
                    timeout=bulk_timeout,
                    max_retries=2,
                    base_delay_sec=0.5,
                    raise_for_status=True,
                    sleep_fn=time.sleep,
                )
                xml_text = getattr(resp, "text", None)
                if not isinstance(xml_text, str):
                    raise ValueError(f"Expected XML text from {cand_url}")
                return _parse_personio_jobs(xml_text, board, host_tld=tld)
            except Exception as exc:
                last_exc = exc
        raise last_exc or RuntimeError(f"Personio fetch failed for {slug}")

    if ats == "workable":
        resp = http_client.http_post(
            url,
            requests_mod=requests,
            json={},
            impersonate="chrome",
            timeout=bulk_timeout,
            max_retries=2,
            base_delay_sec=0.5,
            raise_for_status=True,
            sleep_fn=time.sleep,
        )
    else:
        resp = http_client.http_get(
            url,
            requests_mod=requests,
            impersonate="chrome",
            timeout=bulk_timeout,
            max_retries=2,
            base_delay_sec=0.5,
            raise_for_status=True,
            sleep_fn=time.sleep,
        )

    if ats == "teamtailor":
        raw_text = getattr(resp, "text", None)
        payload: Any = None
        if isinstance(raw_text, str) and raw_text.lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(raw_text)
            except Exception:
                payload = raw_text
        elif isinstance(raw_text, str) and raw_text.strip():
            payload = raw_text
        else:
            payload = resp.json()
        jobs = _parse_teamtailor_jobs(payload, board)
        _enrich_job_details(
            ats, jobs, timeout_sec=timeout_sec, ingested_cache=ingested_cache, budget=budget
        )
        return jobs

    payload = resp.json()
    parser_fn = _PARSERS[ats]
    jobs = parser_fn(payload, board)
    _enrich_job_details(
        ats, jobs, timeout_sec=timeout_sec, ingested_cache=ingested_cache, budget=budget
    )
    return jobs


def _poll_board_worker(
    board: dict[str, Any],
    *,
    timeout_sec: float,
    rate_limiter: _ProviderRateLimiter,
    workday_max_jobs: int = 100,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], Optional[str]]:
    """Worker thread entry point: applies per-provider pacing and fetches/parses one board without touching SQLite."""
    if budget is not None and budget.should_stop():
        return (board, [], None)
    ats = str(board["ats"]).strip().lower()
    rate_limiter.wait(ats)
    if budget is not None and budget.should_stop():
        return (board, [], None)
    try:
        jobs = _fetch_board_jobs(
            board,
            timeout_sec=timeout_sec,
            workday_max_jobs=workday_max_jobs,
            ingested_cache=ingested_cache,
            budget=budget,
        )
        return (board, jobs, None)
    except Exception as exc:
        return (board, [], str(exc))


def run_ats_discovery(
    *,
    sources_path: Optional[Path | str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    company_filter: Optional[str] = None,
    ats_filter: Optional[str] = None,
    dry_run: bool = False,
    record_run: bool = True,
    max_workers: Optional[int] = None,
    blocked_companies: Optional[Sequence[str]] = None,
    sync_yaml: bool = True,
    settings_path: Optional[Path | str] = None,
    max_new_jobs: Optional[int] = None,
    max_runtime_sec: Optional[float] = None,
    cache_path: Optional[Path | str] = None,
    cache_ttl_days: Optional[int] = None,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> dict[str, Any]:
    """
    Syncs manual YAML boards (unless dry_run=True or sync_yaml=False), loads active ATS boards,
    polls them concurrently with per-provider pacing, and upserts discovered jobs sequentially on the main thread.
    """
    sources = config_loader.load_sources(sources_path)
    pipe_settings = config_loader.load_settings(settings_path, missing_ok=True)["pipeline"]
    eff_max_new = max_new_jobs if max_new_jobs is not None else pipe_settings.get("discover_max_new_jobs")
    eff_max_runtime = (
        max_runtime_sec
        if max_runtime_sec is not None
        else pipe_settings.get("discover_max_runtime_sec")
    )
    eff_ttl_days = (
        int(cache_ttl_days)
        if cache_ttl_days is not None
        else int(pipe_settings.get("ingested_cache_ttl_days", 14))
    )
    active_budget = budget or ingested_cache_mod.DiscoveryBudget(
        max_new_jobs=eff_max_new,
        max_runtime_sec=eff_max_runtime,
    )
    owns_cache = ingested_cache is None
    if ingested_cache is not None:
        active_cache = ingested_cache
    else:
        resolved_cache_path = ingested_cache_mod.resolve_cache_path(cache_path, db_path)
        active_cache = ingested_cache_mod.IngestedJobsCache(resolved_cache_path, ttl_days=eff_ttl_days)
        if not dry_run and active_cache.enabled and not resolved_cache_path.exists():
            active_cache.seed_from_db(db_path)
    settings = sources["settings"]
    timeout_sec = float(settings["request_timeout_sec"])
    delay_sec = float(settings["ats_delay_sec"])
    max_age_days = settings["max_job_age_days"]
    workday_max_jobs = int(settings.get("workday_max_jobs", 100))

    raw_workers = max_workers if max_workers is not None else settings.get("ats_max_workers", 6)
    if isinstance(raw_workers, bool):
        raise ValueError("max_workers must be an integer >= 1")
    workers = int(raw_workers)
    if workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {workers}")

    blocked_boards = sources.get("blocked_boards")
    if dry_run:
        boards = _load_dry_run_boards(
            yaml_boards=sources["ats_boards"],
            db_path=db_path,
            company_filter=company_filter,
            ats_filter=ats_filter,
            blocked_boards=blocked_boards,
            blocked_companies=blocked_companies,
            sync_yaml=sync_yaml,
        )
    else:
        if sync_yaml:
            db.sync_manual_boards(sources["ats_boards"], db_path=db_path)
        boards = db.list_active_boards(
            ats_filter=ats_filter,
            company_filter=company_filter,
            blocked_boards=blocked_boards,
            blocked_companies=blocked_companies,
            db_path=db_path,
        )

    stats = {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_stale": 0,
        "errors": 0,
    }

    run_id: Optional[int] = None
    filter_notes: list[str] = []
    if company_filter and company_filter.strip():
        filter_notes.append(f"company={company_filter.strip()}")
    if ats_filter and ats_filter.strip():
        filter_notes.append(f"ats={ats_filter.strip().lower()}")

    if not dry_run and record_run:
        start_notes = f"boards={len(boards)}" + (
            f" ({', '.join(filter_notes)})" if filter_notes else ""
        )
        run_id = db.start_discovery_run("ats_poller", notes=start_notes, db_path=db_path)

    cutoff_dt: Optional[datetime] = None
    if max_age_days is not None:
        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=int(max_age_days))

    rate_limiter = _ProviderRateLimiter(delay_sec)
    cache_hit_keys: list[str] = []

    try:
        def _process_board_result(
            board: dict[str, Any], jobs: list[dict[str, Any]], error_str: Optional[str]
        ) -> None:
            ats = str(board["ats"]).strip().lower()
            slug = str(board["slug"]).strip()
            company = str(board["company"]).strip()
            source_tag = f"ats:{ats}:{slug}"
            board_id = board.get("id")

            if error_str is not None:
                stats["errors"] += 1
                logger.warning(
                    "ATS board fetch failed for %s (%s/%s): %s",
                    company,
                    ats,
                    slug,
                    error_str,
                )
                if not dry_run and board_id is not None:
                    db.record_board_poll_result(
                        int(board_id),
                        ok=False,
                        error_msg=error_str,
                        db_path=db_path,
                    )
                return

            if not dry_run and board_id is not None:
                db.record_board_poll_result(int(board_id), ok=True, db_path=db_path)

            for job in jobs:
                if active_budget.should_stop():
                    break
                stats["fetched"] += 1
                posted_dt = job.get("posted_dt")
                if cutoff_dt is not None and posted_dt is not None and posted_dt < cutoff_dt:
                    stats["skipped_stale"] += 1
                    continue

                if dry_run:
                    continue

                canonical_url = job["canonical_url"] or None
                if canonical_url and active_cache.contains(canonical_url):
                    stats["duplicates"] += 1
                    cache_hit_keys.append(canonical_url)
                    continue

                ats_type, requires_login = ats_classifier.classify_ats(canonical_url)
                raw_text = _format_raw_text(
                    company=job["company"],
                    title=job["role"],
                    job_id=job["job_id"],
                    location=job["location"],
                    workplace_type=job["workplace_type"],
                    canonical_url=canonical_url or "",
                    description=job["description"],
                )

                _, inserted_new = db.upsert_job(
                    raw_text=raw_text,
                    canonical_url=canonical_url,
                    company=job["company"] or None,
                    role=job["role"] or None,
                    job_id=job["job_id"] or None,
                    ats_type=ats_type,
                    source=source_tag,
                    status="DISCOVERED",
                    apply_url=job["apply_url"],
                    location=job["location"] or None,
                    workplace_type=job["workplace_type"],
                    posted_at=job["posted_at"],
                    requires_login=requires_login,
                    enable_soft_dedupe=True,
                    db_path=db_path,
                )
                active_cache.add(db.compute_dedupe_key(raw_text, canonical_url))
                if inserted_new:
                    stats["inserted"] += 1
                    if active_budget.record_inserted(1):
                        break
                else:
                    stats["duplicates"] += 1

        has_caps = (
            active_budget.max_new_jobs is not None or active_budget.max_runtime_sec is not None
        )
        if boards and not active_budget.should_stop():
            reporter = ProgressReporter("ATS Poll", len(boards))
            reporter.start(f"workers={workers}")
            if has_caps:
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                    board_iter = iter(boards)
                    in_flight: set[concurrent.futures.Future] = set()
                    while len(in_flight) < workers:
                        if active_budget.should_stop():
                            break
                        try:
                            b = next(board_iter)
                        except StopIteration:
                            break
                        in_flight.add(
                            executor.submit(
                                _poll_board_worker,
                                b,
                                timeout_sec=timeout_sec,
                                rate_limiter=rate_limiter,
                                workday_max_jobs=workday_max_jobs,
                                ingested_cache=active_cache,
                                budget=active_budget,
                            )
                        )
                    while in_flight:
                        done, in_flight = concurrent.futures.wait(
                            in_flight, return_when=concurrent.futures.FIRST_COMPLETED
                        )
                        for future in done:
                            board_item, jobs_list, err_str = future.result()
                            detail = f"{board_item.get('company', '')} ({board_item.get('ats', '')})"
                            detail += " err" if err_str else f" {len(jobs_list)}j"
                            reporter.advance(1, detail=detail)
                            _process_board_result(board_item, jobs_list, err_str)
                        if active_budget.should_stop():
                            for pending in in_flight:
                                pending.cancel()
                            break
                        while len(in_flight) < workers and not active_budget.should_stop():
                            try:
                                b = next(board_iter)
                            except StopIteration:
                                break
                            in_flight.add(
                                executor.submit(
                                    _poll_board_worker,
                                    b,
                                    timeout_sec=timeout_sec,
                                    rate_limiter=rate_limiter,
                                    workday_max_jobs=workday_max_jobs,
                                    ingested_cache=active_cache,
                                    budget=active_budget,
                                )
                            )
                reporter.finish(f"boards={len(boards)}")
            else:
                completed_results: list[tuple[dict[str, Any], list[dict[str, Any]], Optional[str]]] = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                    futures = [
                        executor.submit(
                            _poll_board_worker,
                            board,
                            timeout_sec=timeout_sec,
                            rate_limiter=rate_limiter,
                            workday_max_jobs=workday_max_jobs,
                            ingested_cache=active_cache,
                            budget=active_budget,
                        )
                        for board in boards
                    ]
                    for future in concurrent.futures.as_completed(futures):
                        res = future.result()
                        completed_results.append(res)
                        board_item, jobs_list, err_str = res
                        detail = f"{board_item.get('company', '')} ({board_item.get('ats', '')})"
                        if err_str:
                            detail += " err"
                        else:
                            detail += f" {len(jobs_list)}j"
                        reporter.advance(1, detail=detail)
                reporter.finish(f"boards={len(boards)}")
                for board, jobs, error_str in completed_results:
                    _process_board_result(board, jobs, error_str)
    finally:
        if not dry_run and cache_hit_keys:
            ingested_cache_mod.touch_last_seen(cache_hit_keys, db_path=db_path)
        if owns_cache and not dry_run:
            active_cache.save()
        if run_id is not None:
            finish_notes = f"boards={len(boards)} skipped_stale={stats['skipped_stale']}"
            if active_budget.stopped_reason is not None:
                finish_notes += f" stopped_reason={active_budget.stopped_reason}"
            if filter_notes:
                finish_notes += f" ({', '.join(filter_notes)})"
            db.finish_discovery_run(
                run_id,
                fetched_count=stats["fetched"],
                inserted_count=stats["inserted"],
                duplicate_count=stats["duplicates"],
                error_count=stats["errors"],
                notes=finish_notes,
                db_path=db_path,
            )

    if active_budget.stopped_reason is not None:
        stats["stopped_reason"] = active_budget.stopped_reason
    return stats


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Direct ATS Public JSON Board Poller")
    parser.add_argument("--company", default=None, help="Filter to a single company name or board slug")
    parser.add_argument(
        "--ats",
        choices=config_loader.ALLOWED_DISCOVERY_ATS,
        default=None,
        help="Filter to a single ATS provider",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and parse boards without modifying the SQLite database",
    )
    parser.add_argument(
        "--sources-path",
        default=None,
        help="Path to user_data/config/sources.yaml",
    )
    parser.add_argument(
        "--db-path",
        default=str(db.DEFAULT_DB_PATH),
        help="Path to SQLite jobs.db",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Maximum concurrent worker threads for ATS polling",
    )
    parser.add_argument(
        "--filters-path",
        default=None,
        help="Path to user_data/config/filters.yaml",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Filter profile name override",
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml",
    )
    parser.add_argument(
        "--max-new-jobs",
        type=int,
        default=None,
        help="Optional cap on newly inserted unique jobs",
    )
    parser.add_argument(
        "--max-runtime-sec",
        type=float,
        default=None,
        help="Optional runtime cap in seconds",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    blocked_companies: Optional[list[str]] = None
    try:
        _, effective_profile = prefilter.load_effective_filter_profile(
            filters_path=args.filters_path,
            profile_override=args.profile,
            db_path=args.db_path,
        )
        blocked_companies = [
            str(c) for c in (effective_profile.get("blocked_companies") or []) if str(c).strip()
        ]
    except (FileNotFoundError, config_loader.ConfigValidationError):
        if Path(args.db_path).exists():
            overrides = db.list_company_overrides(db_path=args.db_path)
            blocked_companies = [
                str(ov.get("company_display") or ov.get("company_normalized") or "")
                for ov in overrides
                if ov.get("rule") == "blocked"
            ] or None
        else:
            blocked_companies = None

    stats = run_ats_discovery(
        sources_path=args.sources_path,
        db_path=args.db_path,
        company_filter=args.company,
        ats_filter=args.ats,
        dry_run=args.dry_run,
        max_workers=args.max_workers,
        blocked_companies=blocked_companies,
        settings_path=args.settings_path,
        max_new_jobs=args.max_new_jobs,
        max_runtime_sec=args.max_runtime_sec,
    )
    mode_label = " [DRY RUN]" if args.dry_run else ""
    print(
        f"ATS discovery{mode_label} | Fetched: {stats['fetched']} | "
        f"Inserted: {stats['inserted']} | Duplicates: {stats['duplicates']} | "
        f"Skipped stale: {stats['skipped_stale']} | Errors: {stats['errors']}"
    )


if __name__ == "__main__":
    main()
