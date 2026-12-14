"""Free structured remote JSON feeds and optional env-var-authenticated API aggregators."""

from __future__ import annotations

import argparse
import html
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from bs4 import BeautifulSoup
from curl_cffi import requests

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.progress import ProgressReporter
from resume_agent.discovery import ats_classifier
from resume_agent.discovery import discover_ats
from resume_agent.discovery import ingested_cache as ingested_cache_mod
from resume_agent.discovery import prefilter

logger = logging.getLogger(__name__)

MAX_DESCRIPTION_CHARS = 200_000

HIMALAYAS_API_URL = "https://himalayas.app/jobs/api"
HIMALAYAS_SEARCH_URL = "https://himalayas.app/jobs/api/search"
REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"
JOBICY_API_URL = "https://jobicy.com/api/v2/remote-jobs"
ADZUNA_API_URL_TEMPLATE = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
JSEARCH_API_URL = "https://jsearch.p.rapidapi.com/search"


def _zero_counts() -> dict[str, int]:
    return {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_stale": 0,
        "skipped_blocked": 0,
        "errors": 0,
    }


def _strip_inline_html(raw: Any) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    text = html.unescape(raw)
    if "<" in text and ">" in text:
        soup = BeautifulSoup(text, "html.parser")
        text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _build_blocked_company_sets(
    blocked_companies: Optional[Sequence[str]],
) -> tuple[set[str], set[str]]:
    raw_set: set[str] = set()
    norm_set: set[str] = set()
    for comp in blocked_companies or ():
        raw = str(comp or "").strip().lower()
        if not raw:
            continue
        raw_set.add(raw)
        norm = db._normalize_company_name(raw)
        if norm:
            norm_set.add(norm)
    return raw_set, norm_set


def _is_company_blocked(
    company: Optional[str],
    blocked_raw: set[str],
    blocked_norm: set[str],
) -> bool:
    if not company:
        return False
    raw = str(company).strip().lower()
    if not raw:
        return False
    if raw in blocked_raw:
        return True
    norm = db._normalize_company_name(raw)
    return bool(norm and norm in blocked_norm)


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
    capped_desc = (description or "").strip()[:MAX_DESCRIPTION_CHARS]
    lines = [
        f"Company: {company}",
        f"Role: {title}",
        f"Job ID: {job_id}",
        f"Location: {location or 'Unknown'}",
        f"Workplace: {workplace_type}",
        f"Source URL: {canonical_url}",
    ]
    if capped_desc:
        return "\n".join(lines) + "\n\n" + capped_desc
    return "\n".join(lines)


def _resolve_url_and_ats(
    *,
    raw_url: str,
    secondary_url: str = "",
    resolve_redirects: bool,
    timeout_sec: int,
) -> tuple[str, Optional[str], str, int]:
    """
    Resolves redirects when enabled, normalizes URLs, and classifies ATS type so
    downstream board harvesting can extract ATS boards from feed/API postings.
    """
    primary = (raw_url or "").strip() or (secondary_url or "").strip()
    if not primary:
        return ("", None, "unknown", 0)

    resolved = (
        ats_classifier.resolve_canonical_url(primary, timeout=timeout_sec)
        if resolve_redirects
        else primary
    )
    canonical_url = (
        ats_classifier.normalize_url(resolved)
        or ats_classifier.normalize_url(primary)
    )
    ats_type, req_login = ats_classifier.classify_ats(canonical_url or resolved)

    apply_url: Optional[str] = None
    norm_secondary = ats_classifier.normalize_url(secondary_url) if secondary_url else ""
    if norm_secondary and norm_secondary != canonical_url:
        sec_ats, _ = ats_classifier.classify_ats(norm_secondary)
        if ats_type not in ats_classifier.DIRECT_ATS_TYPES and sec_ats in ats_classifier.DIRECT_ATS_TYPES:
            apply_url = norm_secondary
            ats_type = sec_ats
        elif raw_url and canonical_url != ats_classifier.normalize_url(raw_url):
            apply_url = canonical_url

    return (canonical_url, apply_url, ats_type, 1 if req_login else 0)


def _get_json(
    url: str,
    *,
    params: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout_sec: float = 15.0,
) -> Any:
    kwargs: dict[str, Any] = {
        "impersonate": "chrome",
        "timeout": timeout_sec,
    }
    if params:
        kwargs["params"] = params
    if headers:
        kwargs["headers"] = headers
    resp = requests.get(url, **kwargs)
    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} from {url}")
    if status_code is None and hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    return resp.json()


def _extract_himalayas_location(item: Mapping[str, Any]) -> str:
    raw_restr = item.get("locationRestrictions")
    locs: list[str] = []
    if isinstance(raw_restr, list):
        for entry in raw_restr:
            if isinstance(entry, str):
                cleaned = entry.strip()
            elif isinstance(entry, Mapping):
                cleaned = str(
                    entry.get("name")
                    or entry.get("country")
                    or entry.get("countryName")
                    or entry.get("slug")
                    or ""
                ).strip()
            else:
                cleaned = ""
            if cleaned and cleaned not in locs:
                locs.append(cleaned)
    elif isinstance(raw_restr, str) and raw_restr.strip():
        locs.append(raw_restr.strip())

    if locs:
        return "; ".join(locs)
    return "Remote (Worldwide)"


def _parse_himalayas_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping):
        items = payload.get("jobs") if isinstance(payload.get("jobs"), list) else payload.get("data")
    else:
        items = None
    if not isinstance(items, list):
        raise ValueError("Expected list or dict with 'jobs'/'data' from Himalayas API")

    parsed: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        comp_obj = item.get("company")
        company = str(
            item.get("companyName")
            or (comp_obj.get("name") if isinstance(comp_obj, Mapping) else "")
            or ""
        ).strip()
        guid = str(item.get("guid") or item.get("url") or "").strip()
        app_link = str(item.get("applicationLink") or "").strip()
        raw_url = app_link or guid
        if not raw_url and not title:
            continue

        job_id = str(item.get("id") or guid or "").strip()
        location = _extract_himalayas_location(item)
        posted_at, posted_dt = discover_ats._parse_timestamp(
            item.get("pubDate") or item.get("publishedAt") or item.get("createdAt")
        )
        description = discover_ats._html_to_clean_text(item.get("description")) or discover_ats._clean_plain_text(
            item.get("excerpt")
        )
        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": "remote",
                "raw_url": raw_url,
                "secondary_url": guid if app_link and guid != app_link else "",
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "source": "feed:himalayas",
            }
        )
    return parsed


def _fetch_himalayas_jobs(cfg: Mapping[str, Any], *, timeout_sec: float, delay_sec: float) -> list[dict[str, Any]]:
    queries = [str(q).strip() for q in (cfg.get("queries") or ()) if str(q).strip()]
    country = str(cfg.get("country") or "").strip()
    worldwide_only = bool(cfg.get("worldwide_only", False))
    seniority = [str(s).strip() for s in (cfg.get("seniority") or ()) if str(s).strip()]
    limit = int(cfg.get("limit", 50))
    max_pages = int(cfg.get("max_pages", 2))

    api_key_env = str(cfg.get("api_key_env") or "HIMALAYAS_API_KEY").strip()
    token = os.environ.get(api_key_env, "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else None

    use_search = bool(queries or country or worldwide_only or seniority)
    endpoint = HIMALAYAS_SEARCH_URL if use_search else HIMALAYAS_API_URL
    search_terms: list[Optional[str]] = queries if queries else [None]

    collected: list[dict[str, Any]] = []
    req_count = 0
    for q in search_terms:
        offset = 0
        for _ in range(max_pages):
            if req_count > 0 and delay_sec > 0:
                time.sleep(delay_sec)
            params: dict[str, Any] = {"limit": limit, "offset": offset}
            if q:
                params["q"] = q
            if country:
                params["country"] = country
            if worldwide_only:
                params["worldwide"] = "true"
            if seniority:
                params["seniority"] = ",".join(seniority)

            payload = _get_json(endpoint, params=params, headers=headers, timeout_sec=timeout_sec)
            req_count += 1
            page_jobs = _parse_himalayas_payload(payload)
            if not page_jobs:
                break
            collected.extend(page_jobs)
            offset += len(page_jobs)
            total_count = payload.get("totalCount") or payload.get("total_count") if isinstance(payload, Mapping) else None
            if isinstance(total_count, int) and offset >= total_count:
                break
            if len(page_jobs) < limit:
                break
    return collected


def _parse_remotive_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Remotive API")

    parsed: list[dict[str, Any]] = []
    for item in payload["jobs"]:
        if not isinstance(item, Mapping):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        location = str(item.get("candidate_required_location") or "").strip() or "Remote (Worldwide)"
        raw_url = str(item.get("url") or "").strip()
        if not raw_url and not title:
            continue

        posted_at, posted_dt = discover_ats._parse_timestamp(item.get("publication_date"))
        description = discover_ats._html_to_clean_text(item.get("description"))
        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": "remote",
                "raw_url": raw_url,
                "secondary_url": "",
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "source": "feed:remotive",
            }
        )
    return parsed


def _fetch_remotive_jobs(cfg: Mapping[str, Any], *, timeout_sec: float, delay_sec: float) -> list[dict[str, Any]]:
    searches = [str(s).strip() for s in (cfg.get("searches") or ()) if str(s).strip()]
    category = str(cfg.get("category") or "").strip()
    limit = cfg.get("limit")

    search_terms: list[Optional[str]] = searches if searches else [None]
    collected: list[dict[str, Any]] = []
    for idx, term in enumerate(search_terms):
        if idx > 0 and delay_sec > 0:
            time.sleep(delay_sec)
        params: dict[str, Any] = {}
        if term:
            params["search"] = term
        if category:
            params["category"] = category
        if limit is not None:
            params["limit"] = int(limit)
        payload = _get_json(REMOTIVE_API_URL, params=params or None, timeout_sec=timeout_sec)
        collected.extend(_parse_remotive_payload(payload))
    return collected


def _parse_jobicy_payload(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Jobicy API")

    parsed: list[dict[str, Any]] = []
    for item in payload["jobs"]:
        if not isinstance(item, Mapping):
            continue
        job_id = str(item.get("id") or "").strip()
        title = _strip_inline_html(item.get("jobTitle"))
        company = _strip_inline_html(item.get("companyName"))
        location = str(item.get("jobGeo") or "").strip() or "Remote (Worldwide)"
        raw_url = str(item.get("url") or "").strip()
        if not raw_url and not title:
            continue

        posted_at, posted_dt = discover_ats._parse_timestamp(item.get("pubDate"))
        description = discover_ats._html_to_clean_text(
            item.get("jobDescription") or item.get("jobExcerpt")
        )
        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": "remote",
                "raw_url": raw_url,
                "secondary_url": "",
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "source": "feed:jobicy",
            }
        )
    return parsed


def _fetch_jobicy_jobs(cfg: Mapping[str, Any], *, timeout_sec: float, delay_sec: float) -> list[dict[str, Any]]:
    tags = [str(t).strip() for t in (cfg.get("tags") or ()) if str(t).strip()]
    geo = str(cfg.get("geo") or "").strip()
    industry = str(cfg.get("industry") or "").strip()
    count = int(cfg.get("count", 50))

    tag_list: list[Optional[str]] = tags if tags else [None]
    collected: list[dict[str, Any]] = []
    for idx, tag in enumerate(tag_list):
        if idx > 0 and delay_sec > 0:
            time.sleep(delay_sec)
        params: dict[str, Any] = {"count": count}
        if tag:
            params["tag"] = tag
        if geo:
            params["geo"] = geo
        if industry:
            params["industry"] = industry
        payload = _get_json(JOBICY_API_URL, params=params, timeout_sec=timeout_sec)
        collected.extend(_parse_jobicy_payload(payload))
    return collected


def _parse_adzuna_payload(payload: Any, *, query_name: str) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("results"), list):
        raise ValueError("Expected JSON object with 'results' list from Adzuna API")

    parsed: list[dict[str, Any]] = []
    for item in payload["results"]:
        if not isinstance(item, Mapping):
            continue
        job_id = str(item.get("id") or "").strip()
        title = _strip_inline_html(item.get("title"))
        comp_obj = item.get("company")
        company = (
            str(comp_obj.get("display_name") or "").strip()
            if isinstance(comp_obj, Mapping)
            else str(comp_obj or "").strip()
        )
        loc_obj = item.get("location")
        location = (
            str(loc_obj.get("display_name") or "").strip()
            if isinstance(loc_obj, Mapping)
            else str(loc_obj or "").strip()
        )
        raw_url = str(item.get("redirect_url") or "").strip()
        if not raw_url and not title:
            continue

        posted_at, posted_dt = discover_ats._parse_timestamp(item.get("created"))
        workplace_type = discover_ats._normalize_workplace_type(
            None,
            location=location,
            title=title,
        )
        description = discover_ats._html_to_clean_text(item.get("description"))
        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "raw_url": raw_url,
                "secondary_url": "",
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "source": f"api:adzuna:{query_name}",
            }
        )
    return parsed


def _fetch_adzuna_jobs(
    cfg: Mapping[str, Any],
    *,
    timeout_sec: float,
    delay_sec: float,
) -> tuple[list[dict[str, Any]], int]:
    app_id_env = str(cfg.get("app_id_env") or "ADZUNA_APP_ID").strip()
    app_key_env = str(cfg.get("app_key_env") or "ADZUNA_APP_KEY").strip()
    app_id = os.environ.get(app_id_env, "").strip()
    app_key = os.environ.get(app_key_env, "").strip()

    if not app_id or not app_key:
        logger.warning(
            "Skipping Adzuna API aggregator: missing environment variables %s and/or %s.",
            app_id_env,
            app_key_env,
        )
        return ([], 0)

    queries = [q for q in (cfg.get("queries") or ()) if isinstance(q, Mapping) and q.get("enabled", True)]
    if not queries:
        return ([], 0)

    collected: list[dict[str, Any]] = []
    errors = 0
    req_count = 0
    for q in queries:
        query_name = str(q["name"]).strip()
        country = str(q["country"]).strip().lower()
        what = str(q["what"]).strip()
        where = str(q.get("where") or "").strip()
        max_days_old = q.get("max_days_old")
        results_per_page = int(q.get("results_per_page", 50))
        max_pages = int(q.get("max_pages", 1))

        for page in range(1, max_pages + 1):
            if req_count > 0 and delay_sec > 0:
                time.sleep(delay_sec)
            url = ADZUNA_API_URL_TEMPLATE.format(country=country, page=page)
            params: dict[str, Any] = {
                "app_id": app_id,
                "app_key": app_key,
                "what": what,
                "results_per_page": results_per_page,
            }
            if where:
                params["where"] = where
            if max_days_old is not None:
                params["max_days_old"] = int(max_days_old)
            try:
                payload = _get_json(url, params=params, timeout_sec=timeout_sec)
                req_count += 1
                page_jobs = _parse_adzuna_payload(payload, query_name=query_name)
                if not page_jobs:
                    break
                collected.extend(page_jobs)
                if len(page_jobs) < results_per_page:
                    break
            except Exception as exc:
                errors += 1
                logger.warning("Adzuna query '%s' page %d failed: %s", query_name, page, exc)
                break
    return (collected, errors)


def _select_jsearch_urls(item: Mapping[str, Any]) -> tuple[str, str]:
    apply_link = str(item.get("job_apply_link") or "").strip()
    google_link = str(item.get("job_google_link") or "").strip()

    direct_ats_candidate = ""
    if apply_link:
        ats_t, _ = ats_classifier.classify_ats(apply_link)
        if ats_t in ats_classifier.DIRECT_ATS_TYPES:
            direct_ats_candidate = apply_link

    if not direct_ats_candidate and isinstance(item.get("apply_options"), list):
        for opt in item["apply_options"]:
            if not isinstance(opt, Mapping):
                continue
            cand = str(opt.get("apply_link") or "").strip()
            if not cand:
                continue
            ats_t, _ = ats_classifier.classify_ats(cand)
            if ats_t in ats_classifier.DIRECT_ATS_TYPES:
                direct_ats_candidate = cand
                break

    primary = direct_ats_candidate or apply_link or google_link
    secondary = apply_link if direct_ats_candidate and apply_link != direct_ats_candidate else google_link
    return (primary, secondary if secondary != primary else "")


def _parse_jsearch_payload(payload: Any, *, query_name: str) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
        raise ValueError("Expected JSON object with 'data' list from JSearch API")

    parsed: list[dict[str, Any]] = []
    for item in payload["data"]:
        if not isinstance(item, Mapping):
            continue
        job_id = str(item.get("job_id") or "").strip()
        title = str(item.get("job_title") or "").strip()
        company = str(item.get("employer_name") or "").strip()

        loc_parts = [
            str(item.get("job_city") or "").strip(),
            str(item.get("job_state") or "").strip(),
            str(item.get("job_country") or "").strip(),
        ]
        location = ", ".join(p for p in loc_parts if p) or str(item.get("job_location") or "").strip()

        raw_url, secondary_url = _select_jsearch_urls(item)
        if not raw_url and not title:
            continue

        posted_at, posted_dt = discover_ats._parse_timestamp(
            item.get("job_posted_at_datetime_utc") or item.get("job_posted_at_timestamp")
        )
        is_remote = item.get("job_is_remote")
        workplace_type = (
            "remote"
            if is_remote is True
            else discover_ats._normalize_workplace_type(None, location=location, title=title)
        )
        raw_desc = item.get("job_description")
        description = (
            discover_ats._html_to_clean_text(raw_desc)
            if isinstance(raw_desc, str) and "<" in raw_desc and ">" in raw_desc
            else discover_ats._clean_plain_text(raw_desc)
        )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "raw_url": raw_url,
                "secondary_url": secondary_url,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "source": f"api:jsearch:{query_name}",
            }
        )
    return parsed


def _fetch_jsearch_jobs(
    cfg: Mapping[str, Any],
    *,
    timeout_sec: float,
    delay_sec: float,
) -> tuple[list[dict[str, Any]], int]:
    api_key_env = str(cfg.get("api_key_env") or "JSEARCH_API_KEY").strip()
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        logger.warning(
            "Skipping JSearch API aggregator: missing environment variable %s.",
            api_key_env,
        )
        return ([], 0)

    queries = [q for q in (cfg.get("queries") or ()) if isinstance(q, Mapping) and q.get("enabled", True)]
    if not queries:
        return ([], 0)

    headers = {
        "X-RapidAPI-Key": api_key,
        "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
    }
    collected: list[dict[str, Any]] = []
    errors = 0
    for idx, q in enumerate(queries):
        if idx > 0 and delay_sec > 0:
            time.sleep(delay_sec)
        query_name = str(q["name"]).strip()
        params = {
            "query": str(q["query"]).strip(),
            "page": 1,
            "num_pages": int(q.get("num_pages", 1)),
            "date_posted": str(q.get("date_posted") or "week").strip(),
            "remote_jobs_only": "true" if q.get("remote_jobs_only", False) else "false",
        }
        try:
            payload = _get_json(JSEARCH_API_URL, params=params, headers=headers, timeout_sec=timeout_sec)
            collected.extend(_parse_jsearch_payload(payload, query_name=query_name))
        except Exception as exc:
            errors += 1
            logger.warning("JSearch query '%s' failed: %s", query_name, exc)
    return (collected, errors)


def _ingest_records(
    records: Iterable[Mapping[str, Any]],
    *,
    counts: dict[str, int],
    max_job_age_days: Optional[int],
    blocked_raw: set[str],
    blocked_norm: set[str],
    resolve_redirects: bool,
    timeout_sec: int,
    dry_run: bool,
    dry_run_seen_keys: set[str],
    db_path: Path | str,
    ingested_cache: Optional[ingested_cache_mod.IngestedJobsCache] = None,
    budget: Optional[ingested_cache_mod.DiscoveryBudget] = None,
    cache_hit_keys: Optional[list[str]] = None,
) -> None:
    now_utc = datetime.now(timezone.utc)
    cutoff_dt = (
        now_utc - timedelta(days=int(max_job_age_days))
        if max_job_age_days is not None
        else None
    )

    for rec in records:
        if budget is not None and budget.should_stop():
            break
        counts["fetched"] += 1
        company = str(rec.get("company") or "").strip()
        if _is_company_blocked(company, blocked_raw, blocked_norm):
            counts["skipped_blocked"] += 1
            continue

        posted_dt = rec.get("posted_dt")
        if cutoff_dt is not None and isinstance(posted_dt, datetime) and posted_dt < cutoff_dt:
            counts["skipped_stale"] += 1
            continue

        raw_url_str = str(rec.get("raw_url") or "").strip()
        if (
            not dry_run
            and ingested_cache is not None
            and raw_url_str
            and ingested_cache.contains(raw_url_str)
        ):
            counts["duplicates"] += 1
            if cache_hit_keys is not None:
                cache_hit_keys.append(raw_url_str)
            continue

        canonical_url, apply_url, ats_type, requires_login = _resolve_url_and_ats(
            raw_url=raw_url_str,
            secondary_url=str(rec.get("secondary_url") or ""),
            resolve_redirects=resolve_redirects,
            timeout_sec=timeout_sec,
        )
        if (
            not dry_run
            and ingested_cache is not None
            and canonical_url
            and ingested_cache.contains(canonical_url)
        ):
            counts["duplicates"] += 1
            if cache_hit_keys is not None:
                cache_hit_keys.append(canonical_url)
            continue

        title = str(rec.get("role") or "").strip()
        job_id = str(rec.get("job_id") or "").strip()
        location = str(rec.get("location") or "").strip()
        workplace_type = str(rec.get("workplace_type") or "unknown").strip()
        description = str(rec.get("description") or "").strip()

        raw_text = _format_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            workplace_type=workplace_type,
            canonical_url=canonical_url,
            description=description,
        )

        if dry_run:
            dedupe_key = db.compute_dedupe_key(raw_text, canonical_url or None)
            if dedupe_key in dry_run_seen_keys:
                counts["duplicates"] += 1
            else:
                dry_run_seen_keys.add(dedupe_key)
                counts["inserted"] += 1
                if budget is not None and budget.record_inserted(1):
                    break
            continue

        _, inserted_new = db.upsert_job(
            raw_text=raw_text,
            canonical_url=canonical_url or None,
            company=company or None,
            role=title or None,
            job_id=job_id or None,
            ats_type=ats_type,
            source=str(rec.get("source") or "feed:unknown"),
            status="DISCOVERED",
            apply_url=apply_url,
            location=location or None,
            workplace_type=workplace_type,
            posted_at=rec.get("posted_at"),
            requires_login=requires_login,
            enable_soft_dedupe=True,
            db_path=db_path,
        )
        if ingested_cache is not None:
            ingested_cache.add(db.compute_dedupe_key(raw_text, canonical_url or None))
        if inserted_new:
            counts["inserted"] += 1
            if budget is not None and budget.record_inserted(1):
                break
        else:
            counts["duplicates"] += 1


def run_feeds_discovery(
    *,
    sources_path: Optional[Path | str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    run_feeds: bool = True,
    run_apis: bool = True,
    dry_run: bool = False,
    resolve_redirects_override: Optional[bool] = None,
    blocked_companies: Optional[Sequence[str]] = None,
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
    Polls enabled free remote JSON feeds (Himalayas, Remotive, Jobicy) and/or optional
    env-var-authenticated aggregator APIs (Adzuna, JSearch), normalizes & classifies ATS URLs,
    and upserts into SQLite with soft deduplication (unless dry_run=True).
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
    timeout_sec = int(settings["request_timeout_sec"])
    max_job_age_days = settings.get("max_job_age_days")
    resolve_redirects = (
        bool(resolve_redirects_override)
        if resolve_redirects_override is not None
        else bool(settings["resolve_aggregator_redirects"])
    )

    feeds_cfg = sources.get("public_feeds") or {}
    apis_cfg = sources.get("api_aggregators") or {}

    active_feeds = bool(run_feeds and feeds_cfg.get("enabled", False))
    active_apis = bool(run_apis and apis_cfg.get("enabled", False))

    counts: dict[str, Any] = _zero_counts()
    if not active_feeds and not active_apis:
        if active_budget.stopped_reason is not None:
            counts["stopped_reason"] = active_budget.stopped_reason
        return counts

    if active_feeds and active_apis:
        run_source = "feeds_and_apis"
    elif active_feeds:
        run_source = "public_feeds"
    else:
        run_source = "api_aggregators"

    run_id: Optional[int] = None
    if not dry_run and record_run:
        run_id = db.start_discovery_run(
            source=run_source,
            notes=f"feeds={active_feeds}, apis={active_apis}",
            db_path=db_path,
        )

    blocked_raw, blocked_norm = _build_blocked_company_sets(blocked_companies)
    dry_run_seen_keys: set[str] = set()
    cache_hit_keys: list[str] = []

    try:
        if active_feeds:
            feed_delay = float(feeds_cfg.get("delay_between_requests_sec", 1.0))
            enabled_feed_providers = [
                name
                for name in ("himalayas", "remotive", "jobicy")
                if (feeds_cfg.get(name) or {}).get("enabled", False)
            ]
            if enabled_feed_providers:
                reporter = ProgressReporter("Public Feeds", len(enabled_feed_providers))
                reporter.start()
                for idx, provider in enumerate(enabled_feed_providers):
                    if active_budget.should_stop():
                        break
                    if idx > 0 and feed_delay > 0:
                        time.sleep(feed_delay)
                    sub_cfg = feeds_cfg.get(provider) or {}
                    try:
                        if provider == "himalayas":
                            recs = _fetch_himalayas_jobs(
                                sub_cfg, timeout_sec=timeout_sec, delay_sec=feed_delay
                            )
                        elif provider == "remotive":
                            recs = _fetch_remotive_jobs(
                                sub_cfg, timeout_sec=timeout_sec, delay_sec=feed_delay
                            )
                        else:
                            recs = _fetch_jobicy_jobs(
                                sub_cfg, timeout_sec=timeout_sec, delay_sec=feed_delay
                            )
                        _ingest_records(
                            recs,
                            counts=counts,
                            max_job_age_days=max_job_age_days,
                            blocked_raw=blocked_raw,
                            blocked_norm=blocked_norm,
                            resolve_redirects=resolve_redirects,
                            timeout_sec=timeout_sec,
                            dry_run=dry_run,
                            dry_run_seen_keys=dry_run_seen_keys,
                            db_path=db_path,
                            ingested_cache=active_cache,
                            budget=active_budget,
                            cache_hit_keys=cache_hit_keys,
                        )
                        reporter.advance(1, detail=f"{provider} ({len(recs)} rows)")
                    except Exception as exc:
                        counts["errors"] += 1
                        logger.warning("Public feed '%s' failed: %s", provider, exc)
                        reporter.advance(1, detail=f"{provider} (error)")
                reporter.finish(f"fetched={counts['fetched']} inserted={counts['inserted']}")

        if active_apis and not active_budget.should_stop():
            api_delay = float(apis_cfg.get("delay_between_requests_sec", 1.0))
            enabled_api_providers = [
                name
                for name in ("adzuna", "jsearch")
                if (apis_cfg.get(name) or {}).get("enabled", False)
            ]
            if enabled_api_providers:
                reporter = ProgressReporter("API Aggregators", len(enabled_api_providers))
                reporter.start()
                for idx, provider in enumerate(enabled_api_providers):
                    if active_budget.should_stop():
                        break
                    if idx > 0 and api_delay > 0:
                        time.sleep(api_delay)
                    sub_cfg = apis_cfg.get(provider) or {}
                    try:
                        if provider == "adzuna":
                            recs, sub_errs = _fetch_adzuna_jobs(
                                sub_cfg, timeout_sec=timeout_sec, delay_sec=api_delay
                            )
                        else:
                            recs, sub_errs = _fetch_jsearch_jobs(
                                sub_cfg, timeout_sec=timeout_sec, delay_sec=api_delay
                            )
                        counts["errors"] += sub_errs
                        _ingest_records(
                            recs,
                            counts=counts,
                            max_job_age_days=max_job_age_days,
                            blocked_raw=blocked_raw,
                            blocked_norm=blocked_norm,
                            resolve_redirects=resolve_redirects,
                            timeout_sec=timeout_sec,
                            dry_run=dry_run,
                            dry_run_seen_keys=dry_run_seen_keys,
                            db_path=db_path,
                            ingested_cache=active_cache,
                            budget=active_budget,
                            cache_hit_keys=cache_hit_keys,
                        )
                        reporter.advance(1, detail=f"{provider} ({len(recs)} rows)")
                    except Exception as exc:
                        counts["errors"] += 1
                        logger.warning("API aggregator '%s' failed: %s", provider, exc)
                        reporter.advance(1, detail=f"{provider} (error)")
                reporter.finish(f"fetched={counts['fetched']} inserted={counts['inserted']}")
    finally:
        if not dry_run and cache_hit_keys:
            ingested_cache_mod.touch_last_seen(cache_hit_keys, db_path=db_path)
        if owns_cache and not dry_run:
            active_cache.save()
        if run_id is not None:
            run_notes = (
                f"skipped_stale={counts['skipped_stale']} "
                f"skipped_blocked={counts['skipped_blocked']}"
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

    if active_budget.stopped_reason is not None:
        counts["stopped_reason"] = active_budget.stopped_reason
    return counts


def main(argv: Optional[Iterable[str]] = None) -> dict[str, int]:
    parser = argparse.ArgumentParser(
        description="Poll free structured remote feeds and optional API aggregators into SQLite."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--feeds-only", action="store_true", help="Run public remote JSON feeds only.")
    mode_group.add_argument("--apis-only", action="store_true", help="Run optional API aggregators only.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch without modifying SQLite.")
    parser.add_argument(
        "--no-resolve-redirects",
        action="store_true",
        help="Disable HTTP redirect resolution for aggregator links.",
    )
    parser.add_argument("--sources-path", default=None, help="Path to user_data/config/sources.yaml.")
    parser.add_argument("--filters-path", default=None, help="Path to user_data/config/filters.yaml.")
    parser.add_argument("--profile", default=None, help="Filter profile override.")
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db.")
    parser.add_argument("--settings-path", default=None, help="Path to user_data/config/settings.yaml.")
    parser.add_argument("--max-new-jobs", type=int, default=None, help="Optional cap on newly inserted unique jobs.")
    parser.add_argument("--max-runtime-sec", type=float, default=None, help="Optional runtime cap in seconds.")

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

    run_feeds = not args.apis_only
    run_apis = not args.feeds_only
    counts = run_feeds_discovery(
        sources_path=args.sources_path,
        db_path=args.db_path,
        run_feeds=run_feeds,
        run_apis=run_apis,
        dry_run=args.dry_run,
        resolve_redirects_override=False if args.no_resolve_redirects else None,
        blocked_companies=blocked_companies,
        record_run=True,
        settings_path=args.settings_path,
        max_new_jobs=args.max_new_jobs,
        max_runtime_sec=args.max_runtime_sec,
    )
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(
        f"{prefix}Feeds/API discovery: fetched={counts['fetched']} inserted={counts['inserted']} "
        f"duplicates={counts['duplicates']} skipped_stale={counts['skipped_stale']} "
        f"skipped_blocked={counts['skipped_blocked']} errors={counts['errors']}"
    )
    return counts


if __name__ == "__main__":
    main()
