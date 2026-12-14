import argparse
import logging
import math
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

import pandas as pd
from jobspy import scrape_jobs

from resume_agent.discovery import ats_classifier
from resume_agent.discovery import ingested_cache as ingested_cache_mod
from resume_agent.discovery import linkedin_search_fallback
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.progress import ProgressReporter

logger = logging.getLogger(__name__)

MAX_DESCRIPTION_CHARS = 200_000
MIN_DESCRIPTION_CHARS = 100


def _zero_counts() -> dict[str, int]:
    return {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }


def _is_missing(val: Any) -> bool:
    """Returns True for None, NaN, pd.NA, pd.NaT, and empty containers."""
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    if isinstance(val, (list, dict, tuple, set)):
        return len(val) == 0
    try:
        res = pd.isna(val)
        if isinstance(res, bool):
            return res
        if hasattr(res, "item"):
            return bool(res.item())
        return bool(res)
    except Exception:
        return False


def _clean_str(row: Mapping[str, Any], key: str) -> str:
    val = row.get(key)
    if _is_missing(val):
        return ""
    return str(val).strip()


def _parse_bool_flag(val: Any) -> Optional[bool]:
    if _is_missing(val):
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return bool(val)
    text = str(val).strip().lower()
    if text in ("true", "1", "yes", "y"):
        return True
    if text in ("false", "0", "no", "n"):
        return False
    return None


def _clean_description(raw_desc: Any) -> str:
    if _is_missing(raw_desc):
        return ""
    text = str(raw_desc).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    normalized = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return normalized


def _parse_posted_at(val: Any) -> Optional[datetime]:
    """Parses JobSpy date_posted values (date, datetime, Timestamp, or ISO string) as UTC datetime."""
    if _is_missing(val):
        return None

    dt: Optional[datetime] = None
    if isinstance(val, pd.Timestamp):
        dt = val.to_pydatetime()
    elif isinstance(val, datetime):
        dt = val
    elif isinstance(val, date):
        dt = datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    else:
        raw = str(val).strip()
        if not raw:
            return None
        iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            dt = datetime.fromisoformat(iso_candidate)
        except ValueError:
            parsed = pd.to_datetime(raw, utc=True, errors="coerce")
            if _is_missing(parsed):
                return None
            dt = parsed.to_pydatetime()

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _determine_workplace_type(row: Mapping[str, Any]) -> str:
    """Maps JobSpy workplace fields to db.ALLOWED_WORKPLACE_TYPES."""
    wfh = _clean_str(row, "work_from_home_type").lower()
    if wfh:
        if any(tok in wfh for tok in ("remote", "wfh", "work from home")):
            return "remote"
        if "hybrid" in wfh:
            return "hybrid"
        if any(tok in wfh for tok in ("onsite", "on-site", "on site", "in-person", "in person")):
            return "onsite"

    is_remote = _parse_bool_flag(row.get("is_remote"))
    if is_remote is True:
        return "remote"

    location = _clean_str(row, "location").lower()
    if "hybrid" in location:
        return "hybrid"
    if re.search(r"\bremote\b", location):
        return "remote"

    return "unknown"


def _format_raw_text(
    *,
    company: str,
    title: str,
    job_id: str,
    location: str,
    workplace_type: str,
    canonical_url: str,
    description: str,
) -> str:
    header = "\n".join(
        [
            f"Company: {company}",
            f"Role: {title}",
            f"Job ID: {job_id}",
            f"Location: {location}",
            f"Workplace: {workplace_type}",
            f"Source URL: {canonical_url}",
        ]
    )
    return f"{header}\n\n{description[:MAX_DESCRIPTION_CHARS]}"


def _candidate_raw_url(row: Mapping[str, Any]) -> str:
    """Returns the un-redirected candidate URL for early cache checks."""
    job_url = _clean_str(row, "job_url")
    job_url_direct = _clean_str(row, "job_url_direct")
    site = _clean_str(row, "site").lower()
    is_linkedin = site == "linkedin" or "linkedin.com" in job_url.lower()
    has_external_direct = bool(job_url_direct) and not (
        is_linkedin and "linkedin.com" in job_url_direct.lower()
    )
    if is_linkedin and not has_external_direct:
        return job_url
    return job_url_direct or job_url


def _resolve_urls_and_ats(
    *,
    row: Mapping[str, Any],
    resolve_redirects: bool,
    request_timeout_sec: int,
) -> tuple[str, Optional[str], str, int]:
    """
    Selects canonical URL, resolves redirects when appropriate, classifies ATS,
    and returns (canonical_url, apply_url, ats_type, requires_login).
    """
    job_url = _clean_str(row, "job_url")
    job_url_direct = _clean_str(row, "job_url_direct")
    site = _clean_str(row, "site").lower()

    is_linkedin = site == "linkedin" or "linkedin.com" in job_url.lower()
    has_external_direct = bool(job_url_direct) and not (
        is_linkedin and "linkedin.com" in job_url_direct.lower()
    )

    if is_linkedin and not has_external_direct:
        canonical_url = ats_classifier.normalize_url(job_url) if job_url else ""
        is_easy = bool(_parse_bool_flag(row.get("is_easy_apply")))
        ats_type, req_login = ats_classifier.classify_ats(
            canonical_url or job_url,
            is_easy_apply=is_easy,
        )
        return canonical_url, None, ats_type, 1 if req_login else 0

    chosen_url = job_url_direct or job_url
    if not chosen_url:
        return "", None, "unknown", 0

    resolved_url = (
        ats_classifier.resolve_canonical_url(chosen_url, timeout=request_timeout_sec)
        if resolve_redirects
        else chosen_url
    )
    canonical_url = (
        ats_classifier.normalize_url(resolved_url)
        or ats_classifier.normalize_url(chosen_url)
    )
    ats_type, req_login = ats_classifier.classify_ats(canonical_url or resolved_url)

    norm_job_url = ats_classifier.normalize_url(job_url) if job_url else ""
    norm_direct = ats_classifier.normalize_url(job_url_direct) if job_url_direct else ""

    apply_url: Optional[str] = None
    if canonical_url and canonical_url != norm_job_url and (norm_job_url or norm_direct):
        apply_url = canonical_url
    elif norm_direct and norm_direct != norm_job_url:
        apply_url = norm_direct

    return canonical_url, apply_url, ats_type, 1 if req_login else 0


def _resolve_effective_proxies(
    query: Mapping[str, Any],
    jobspy_cfg: Mapping[str, Any],
) -> Optional[list[str]]:
    """Resolves per-query proxies, falling back to top-level jobspy_cfg proxies."""
    for candidate in (query.get("proxies"), jobspy_cfg.get("proxies")):
        if isinstance(candidate, list) and len(candidate) > 0:
            cleaned = [str(p).strip() for p in candidate if str(p).strip()]
            if cleaned:
                return cleaned
    return None


def _build_scrape_kwargs(
    query: Mapping[str, Any],
    *,
    sites_override: Optional[list[str]] = None,
    proxies: Optional[list[str]] = None,
) -> dict[str, Any]:
    sites = list(sites_override) if sites_override is not None else list(query["sites"])
    kwargs: dict[str, Any] = {
        "site_name": sites,
        "search_term": query["search_term"],
        "is_remote": bool(query["is_remote"]),
        "results_wanted": int(query["results_wanted"]),
        "verbose": 0,
    }
    if query.get("location"):
        kwargs["location"] = query["location"]
    if query.get("country_indeed"):
        kwargs["country_indeed"] = query["country_indeed"]
    if query.get("hours_old") is not None:
        kwargs["hours_old"] = int(query["hours_old"])
    if "linkedin_fetch_description" in query:
        kwargs["linkedin_fetch_description"] = bool(query["linkedin_fetch_description"])
    google_term = query.get("google_search_term")
    if isinstance(google_term, str) and google_term.strip():
        kwargs["google_search_term"] = google_term.strip()
    if proxies:
        kwargs["proxies"] = list(proxies)
    return kwargs


class _RateLimitState:
    def __init__(self) -> None:
        self.rate_limited: bool = False


class _LinkedInRateLimitFilter(logging.Filter):
    """Detects and suppresses noisy JobSpy LinkedIn 429 log records."""

    def __init__(self, state: _RateLimitState) -> None:
        super().__init__()
        self.state = state

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        lowered = msg.lower()
        if "429" in lowered or "blocked: use a proxy" in lowered:
            self.state.rate_limited = True
            return False
        return True


@contextmanager
def _intercept_linkedin_rate_limit() -> Iterator[_RateLimitState]:
    """Attaches a temporary logging.Filter to JobSpy LinkedIn loggers and their handlers."""
    state = _RateLimitState()
    rate_filter = _LinkedInRateLimitFilter(state)

    target_logger_names: set[str] = {
        "jobspy",
        "jobspy.linkedin",
        "JobSpy",
        "JobSpy:linkedin",
        "JobSpy.linkedin",
    }
    for name, obj in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(obj, logging.Logger) and "jobspy" in name.lower():
            target_logger_names.add(name)

    attached_loggers: list[logging.Logger] = []
    attached_handlers: list[logging.Handler] = []
    seen_handlers: set[int] = set()

    for name in target_logger_names:
        lgr = logging.getLogger(name)
        lgr.addFilter(rate_filter)
        attached_loggers.append(lgr)
        for handler in lgr.handlers:
            if id(handler) not in seen_handlers:
                handler.addFilter(rate_filter)
                attached_handlers.append(handler)
                seen_handlers.add(id(handler))

    try:
        import jobspy.util as _jobspy_util

        util_handler = getattr(_jobspy_util, "log_handler", None)
        if isinstance(util_handler, logging.Handler) and id(util_handler) not in seen_handlers:
            util_handler.addFilter(rate_filter)
            attached_handlers.append(util_handler)
            seen_handlers.add(id(util_handler))
    except Exception:
        pass

    try:
        yield state
    finally:
        for handler in attached_handlers:
            handler.removeFilter(rate_filter)
        for lgr in attached_loggers:
            lgr.removeFilter(rate_filter)


def _call_ddgs_linkedin_fallback(
    *,
    search_term: str,
    location: str,
    is_remote: bool,
    hours_old: Optional[int],
    results_wanted: int,
    search_backends: list[str],
    proxies: Optional[list[str]],
    timeout: int,
) -> list[dict[str, Any]]:
    try:
        from resume_agent.discovery import linkedin_search_fallback
    except ImportError:
        logger.debug("linkedin_search_fallback module not available; skipping DDGS LinkedIn fallback.")
        return []
    return list(
        linkedin_search_fallback.search_linkedin_jobs_via_ddgs(
            search_term=search_term,
            location=location,
            is_remote=is_remote,
            hours_old=hours_old,
            results_wanted=results_wanted,
            search_backends=search_backends,
            proxies=proxies,
            timeout=timeout,
        )
    )


def _fetch_linkedin_ddgs_fallback(
    query: Mapping[str, Any],
    *,
    proxies: Optional[list[str]],
    backends: list[str],
    timeout: int,
) -> list[dict[str, Any]]:
    """Fetches LinkedIn job rows via DDGS fallback when JobSpy LinkedIn is rate-limited."""
    return _call_ddgs_linkedin_fallback(
        search_term=str(query["search_term"]),
        location=str(query.get("location") or ""),
        is_remote=bool(query.get("is_remote", False)),
        hours_old=int(query["hours_old"]) if query.get("hours_old") is not None else None,
        results_wanted=int(query["results_wanted"]),
        search_backends=list(backends),
        proxies=proxies,
        timeout=timeout,
    )


def _select_queries(
    queries: Iterable[Mapping[str, Any]],
    query_filter: Optional[str],
) -> list[Mapping[str, Any]]:
    if query_filter is not None and query_filter.strip():
        target = query_filter.strip().lower()
        return [q for q in queries if str(q.get("name", "")).strip().lower() == target]
    return [q for q in queries if q.get("enabled", True)]


def run_jobspy_discovery(
    *,
    sources_path: Optional[Path | str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    query_filter: Optional[str] = None,
    dry_run: bool = False,
    resolve_redirects_override: Optional[bool] = None,
    record_run: bool = True,
    settings_path: Optional[Path | str] = None,
    max_new_jobs: Optional[int] = None,
    max_runtime_sec: Optional[float] = None,
    cache_path: Optional[Path | str] = None,
    cache_ttl_days: Optional[int] = None,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
) -> dict[str, Any]:
    """
    Runs enabled JobSpy search queries from user_data/config/sources.yaml, normalizes & classifies
    discovered listings, and upserts valid rows into SQLite (unless dry_run=True).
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
    jobspy_cfg = sources["jobspy_searches"]

    normalized_filter = query_filter.strip() if query_filter and query_filter.strip() else None
    if not jobspy_cfg["enabled"] and normalized_filter is None:
        logger.info("JobSpy discovery is disabled in config; skipping.")
        return _zero_counts()

    selected_queries = _select_queries(jobspy_cfg["queries"], normalized_filter)
    if normalized_filter is not None and not selected_queries:
        logger.warning("No JobSpy query matched --query '%s'.", normalized_filter)
        return _zero_counts()

    counts = _zero_counts()
    resolve_redirects = (
        bool(resolve_redirects_override)
        if resolve_redirects_override is not None
        else bool(settings["resolve_aggregator_redirects"])
    )
    request_timeout_sec = int(settings["request_timeout_sec"])
    max_job_age_days = settings.get("max_job_age_days")
    delay_sec = float(jobspy_cfg["delay_between_queries_sec"])

    linkedin_delay_sec = float(jobspy_cfg.get("linkedin_delay_sec", 45.0))
    linkedin_jitter_sec = float(jobspy_cfg.get("linkedin_jitter_sec", 20.0))
    linkedin_circuit_breaker = bool(jobspy_cfg.get("linkedin_circuit_breaker", True))
    default_search_fallback = bool(jobspy_cfg.get("linkedin_search_fallback", True))
    fallback_backends = list(
        jobspy_cfg.get("linkedin_fallback_backends") or config_loader.DEFAULT_SEARCH_BACKENDS
    )

    run_id: Optional[int] = None
    if not dry_run and record_run:
        run_id = db.start_discovery_run(
            source="jobspy",
            notes=f"queries={len(selected_queries)}",
            db_path=db_path,
        )

    dry_run_seen_keys: set[str] = set()
    cache_hit_keys: list[str] = []
    now_utc = datetime.now(timezone.utc)
    linkedin_calls_made = 0
    last_linkedin_call_mono: Optional[float] = None
    linkedin_circuit_open = False
    query_reporter = ProgressReporter("JobSpy", len(selected_queries))
    if selected_queries:
        query_reporter.start()

    def _run_scrape(
        scrape_kwargs: dict[str, Any],
        query_name: str,
        *,
        rl_state: Optional[_RateLimitState] = None,
    ) -> Optional[list[dict[str, Any]]]:
        try:
            df = scrape_jobs(**scrape_kwargs)
            if df is None:
                return []
            if not isinstance(df, pd.DataFrame):
                raise TypeError(
                    f"scrape_jobs returned {type(df).__name__}, expected pandas.DataFrame or None."
                )
            if df.empty:
                return []
            return df.to_dict(orient="records")
        except Exception as exc:
            if rl_state is not None and "429" in str(exc):
                rl_state.rate_limited = True
            logger.warning("JobSpy query '%s' failed: %s", query_name, exc)
            counts["errors"] += 1
            return None

    try:
        for idx, query in enumerate(selected_queries):
            if active_budget.should_stop():
                break
            if idx > 0 and delay_sec > 0:
                time.sleep(delay_sec)

            query_name = str(query["name"])
            query_sites = [str(s) for s in query["sites"]]
            has_linkedin = any(s.lower() == "linkedin" for s in query_sites)
            non_linkedin_sites = [s for s in query_sites if s.lower() != "linkedin"]
            effective_proxies = _resolve_effective_proxies(query, jobspy_cfg)
            query_fallback = query.get("linkedin_search_fallback")
            use_search_fallback = bool(
                default_search_fallback if query_fallback is None else query_fallback
            )

            records: list[dict[str, Any]] = []
            if not has_linkedin:
                res = _run_scrape(
                    _build_scrape_kwargs(query, proxies=effective_proxies),
                    query_name,
                )
                if res is None:
                    query_reporter.advance(1, detail=f"{query_name} (error)")
                    continue
                records.extend(res)
            elif linkedin_circuit_open:
                if non_linkedin_sites:
                    res = _run_scrape(
                        _build_scrape_kwargs(
                            query,
                            sites_override=non_linkedin_sites,
                            proxies=effective_proxies,
                        ),
                        query_name,
                    )
                    if res:
                        records.extend(res)
                if use_search_fallback:
                    records.extend(
                        _fetch_linkedin_ddgs_fallback(
                            query,
                            proxies=effective_proxies,
                            backends=fallback_backends,
                            timeout=request_timeout_sec,
                        )
                    )
            else:
                if linkedin_calls_made == 0 or linkedin_delay_sec <= 0:
                    scrape_kwargs = _build_scrape_kwargs(query, proxies=effective_proxies)
                    with _intercept_linkedin_rate_limit() as rl:
                        res = _run_scrape(scrape_kwargs, query_name, rl_state=rl)
                    linkedin_calls_made += 1
                    last_linkedin_call_mono = time.monotonic()
                    if res:
                        records.extend(res)
                else:
                    if non_linkedin_sites:
                        res = _run_scrape(
                            _build_scrape_kwargs(
                                query,
                                sites_override=non_linkedin_sites,
                                proxies=effective_proxies,
                            ),
                            query_name,
                        )
                        if res:
                            records.extend(res)

                    jitter = (
                        random.uniform(0.0, linkedin_jitter_sec)
                        if linkedin_jitter_sec > 0
                        else 0.0
                    )
                    target_wait = linkedin_delay_sec + jitter
                    if last_linkedin_call_mono is not None:
                        elapsed = time.monotonic() - last_linkedin_call_mono
                        remaining = target_wait - elapsed
                        if remaining > 0:
                            query_reporter.log(
                                f"[JobSpy] Pacing LinkedIn cooldown ({remaining:.0f}s) before '{query_name}'..."
                            )
                            time.sleep(remaining)

                    li_kwargs = _build_scrape_kwargs(
                        query,
                        sites_override=["linkedin"],
                        proxies=effective_proxies,
                    )
                    with _intercept_linkedin_rate_limit() as rl:
                        li_res = _run_scrape(li_kwargs, query_name, rl_state=rl)
                    linkedin_calls_made += 1
                    last_linkedin_call_mono = time.monotonic()
                    if li_res:
                        records.extend(li_res)

                if rl.rate_limited:
                    if linkedin_circuit_breaker:
                        linkedin_circuit_open = True
                    has_li_rows = any(
                        _clean_str(r, "site").lower() == "linkedin" for r in records
                    )
                    fallback_active = use_search_fallback and not has_li_rows
                    logger.warning(
                        "LinkedIn returned HTTP 429 on query '%s' (circuit_breaker=%s, ddgs_fallback=%s).",
                        query_name,
                        "tripped" if linkedin_circuit_breaker else "disabled",
                        "running" if fallback_active else "skipped",
                    )
                    if fallback_active:
                        records.extend(
                            _fetch_linkedin_ddgs_fallback(
                                query,
                                proxies=effective_proxies,
                                backends=fallback_backends,
                                timeout=request_timeout_sec,
                            )
                        )

            if not records:
                query_reporter.advance(1, detail=f"{query_name} (0 rows)")
                continue

            surviving: list[tuple[Mapping[str, Any], str, str, str, str, str, Optional[datetime], str]] = []
            for row in records:
                counts["fetched"] += 1

                site = _clean_str(row, "site").lower()
                title = _clean_str(row, "title")
                company = _clean_str(row, "company")
                location = _clean_str(row, "location")

                clean_desc = _clean_description(row.get("description"))
                if site == "linkedin" and linkedin_search_fallback._is_unknown_or_empty(company):
                    title_truncated = not title or title.endswith(("...", "…"))
                    recovered_role, recovered_company, recovered_loc = (
                        linkedin_search_fallback.recover_from_snippet(
                            clean_desc,
                            current_role=title,
                            current_company="Unknown",
                            current_location=location,
                            title_truncated=title_truncated,
                        )
                    )
                    if recovered_company and not linkedin_search_fallback._is_unknown_or_empty(recovered_company):
                        company = recovered_company
                    if recovered_role and title_truncated:
                        title = recovered_role
                    if recovered_loc and not location:
                        location = recovered_loc
                    if linkedin_search_fallback._is_unknown_or_empty(company):
                        raw_job_url = _clean_str(row, "job_url") or _clean_str(row, "job_url_direct")
                        url_company = linkedin_search_fallback.extract_company_from_linkedin_url(
                            raw_job_url
                        )
                        if url_company and not linkedin_search_fallback._is_unknown_or_empty(url_company):
                            company = url_company
                    if linkedin_search_fallback._is_unknown_or_empty(company):
                        company = "Unknown"

                if (
                    site == "linkedin"
                    and (
                        not bool(query.get("linkedin_fetch_description", False))
                        or bool(row.get("_from_ddgs_fallback"))
                    )
                    and len(clean_desc) < MIN_DESCRIPTION_CHARS
                ):
                    if clean_desc:
                        clean_desc = clean_desc
                    elif not linkedin_search_fallback._is_unknown_or_empty(company):
                        clean_desc = f"{title} at {company} ({location})"
                    else:
                        clean_desc = f"{title} ({location})"
                elif len(clean_desc) < MIN_DESCRIPTION_CHARS:
                    counts["skipped_short"] += 1
                    continue

                posted_dt = _parse_posted_at(row.get("date_posted"))
                if max_job_age_days is not None and posted_dt is not None:
                    cutoff = now_utc - timedelta(days=int(max_job_age_days))
                    if posted_dt < cutoff:
                        counts["skipped_stale"] += 1
                        continue

                cand_url = _candidate_raw_url(row)
                if not dry_run and cand_url and active_cache.contains(cand_url):
                    counts["duplicates"] += 1
                    cache_hit_keys.append(cand_url)
                    continue

                job_id = _clean_str(row, "id")
                workplace_type = _determine_workplace_type(row)
                surviving.append(
                    (row, title, company, location, clean_desc, job_id, posted_dt, workplace_type)
                )

            if resolve_redirects and len(surviving) > 1:
                redir_reporter = ProgressReporter("Redirects", len(surviving))
                redir_reporter.start(query_name)
                resolved_list: list[tuple[str, Optional[str], str, int]] = [
                    ("", None, "unknown", 0) for _ in surviving
                ]
                with ThreadPoolExecutor(max_workers=6) as executor:
                    future_to_idx = {
                        executor.submit(
                            _resolve_urls_and_ats,
                            row=item[0],
                            resolve_redirects=resolve_redirects,
                            request_timeout_sec=request_timeout_sec,
                        ): r_idx
                        for r_idx, item in enumerate(surviving)
                    }
                    for fut in as_completed(future_to_idx):
                        r_idx = future_to_idx[fut]
                        resolved_list[r_idx] = fut.result()
                        redir_reporter.advance(1)
                redir_reporter.finish(query_name)
            else:
                resolved_list = [
                    _resolve_urls_and_ats(
                        row=item[0],
                        resolve_redirects=resolve_redirects,
                        request_timeout_sec=request_timeout_sec,
                    )
                    for item in surviving
                ]

            for (row, title, company, location, clean_desc, job_id, posted_dt, workplace_type), (
                canonical_url,
                apply_url,
                ats_type,
                requires_login,
            ) in zip(surviving, resolved_list):
                if active_budget.should_stop():
                    break
                if not dry_run and canonical_url and active_cache.contains(canonical_url):
                    counts["duplicates"] += 1
                    cache_hit_keys.append(canonical_url)
                    continue

                raw_text = _format_raw_text(
                    company=company,
                    title=title,
                    job_id=job_id,
                    location=location,
                    workplace_type=workplace_type,
                    canonical_url=canonical_url,
                    description=clean_desc,
                )

                if dry_run:
                    dedupe_key = db.compute_dedupe_key(raw_text, canonical_url or None)
                    if dedupe_key in dry_run_seen_keys:
                        counts["duplicates"] += 1
                    else:
                        dry_run_seen_keys.add(dedupe_key)
                        counts["inserted"] += 1
                        if active_budget.record_inserted(1):
                            break
                    continue

                posted_at_iso = (
                    posted_dt.replace(microsecond=0).isoformat()
                    if posted_dt is not None
                    else None
                )
                _, inserted_new = db.upsert_job(
                    raw_text=raw_text,
                    canonical_url=canonical_url or None,
                    company=company or None,
                    role=title or None,
                    job_id=job_id or None,
                    ats_type=ats_type,
                    source=f"jobspy:{query_name}",
                    status="DISCOVERED",
                    apply_url=apply_url,
                    location=location or None,
                    workplace_type=workplace_type,
                    posted_at=posted_at_iso,
                    requires_login=requires_login,
                    enable_soft_dedupe=True,
                    db_path=db_path,
                )
                active_cache.add(db.compute_dedupe_key(raw_text, canonical_url or None))
                if inserted_new:
                    counts["inserted"] += 1
                    if active_budget.record_inserted(1):
                        break
                else:
                    counts["duplicates"] += 1
            query_reporter.advance(1, detail=f"{query_name} ({len(records)} rows)")
        if selected_queries:
            query_reporter.finish(f"fetched={counts['fetched']} inserted={counts['inserted']}")
    finally:
        if not dry_run and cache_hit_keys:
            ingested_cache_mod.touch_last_seen(cache_hit_keys, db_path=db_path)
        if owns_cache and not dry_run:
            active_cache.save()
        if run_id is not None:
            run_notes = (
                f"queries={len(selected_queries)} "
                f"skipped_short={counts['skipped_short']} "
                f"skipped_stale={counts['skipped_stale']}"
            )
            if active_budget.stopped_reason is not None:
                run_notes += f" stopped_reason={active_budget.stopped_reason}"
            db.finish_discovery_run(
                run_id,
                fetched_count=counts["fetched"],
                inserted_count=counts["inserted"],
                duplicate_count=counts["duplicates"],
                error_count=counts["errors"],
                notes=run_notes,
                db_path=db_path,
            )

    logger.info(
        "JobSpy discovery complete: fetched=%d inserted=%d duplicates=%d "
        "skipped_short=%d skipped_stale=%d errors=%d",
        counts["fetched"],
        counts["inserted"],
        counts["duplicates"],
        counts["skipped_short"],
        counts["skipped_stale"],
        counts["errors"],
    )
    if active_budget.stopped_reason is not None:
        counts["stopped_reason"] = active_budget.stopped_reason
    return counts


def main(argv: Optional[Iterable[str]] = None) -> dict[str, int]:
    parser = argparse.ArgumentParser(description="Run JobSpy board discovery into SQLite.")
    parser.add_argument("--query", default=None, help="Run only the named query (case-insensitive).")
    parser.add_argument("--dry-run", action="store_true", help="Fetch without modifying the database.")
    parser.add_argument(
        "--no-resolve-redirects",
        action="store_true",
        help="Disable HTTP redirect resolution for aggregator URLs.",
    )
    parser.add_argument(
        "--sources-path",
        default=None,
        help="Path to user_data/config/sources.yaml.",
    )
    parser.add_argument(
        "--db-path",
        default=str(db.DEFAULT_DB_PATH),
        help="Path to SQLite jobs.db.",
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml.",
    )
    parser.add_argument(
        "--max-new-jobs",
        type=int,
        default=None,
        help="Optional cap on newly inserted unique jobs.",
    )
    parser.add_argument(
        "--max-runtime-sec",
        type=float,
        default=None,
        help="Optional runtime cap in seconds.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    resolve_override: Optional[bool] = False if args.no_resolve_redirects else None
    counts = run_jobspy_discovery(
        sources_path=args.sources_path,
        db_path=args.db_path,
        query_filter=args.query,
        dry_run=args.dry_run,
        resolve_redirects_override=resolve_override,
        record_run=True,
        settings_path=args.settings_path,
        max_new_jobs=args.max_new_jobs,
        max_runtime_sec=args.max_runtime_sec,
    )
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(
        f"{prefix}JobSpy discovery: fetched={counts['fetched']} inserted={counts['inserted']} "
        f"duplicates={counts['duplicates']} skipped_short={counts['skipped_short']} "
        f"skipped_stale={counts['skipped_stale']} errors={counts['errors']}"
    )
    return counts


if __name__ == "__main__":
    main()
