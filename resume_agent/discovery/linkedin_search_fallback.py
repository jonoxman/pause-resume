"""Search-engine fallback for LinkedIn job discovery via ddgs."""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from ddgs import DDGS

from resume_agent.core import config_loader
from resume_agent.discovery import ats_classifier
from resume_agent.discovery import harvest_boards

logger = logging.getLogger(__name__)

_LINKEDIN_JOB_PATH_RE = re.compile(r"^/jobs/view/([^/?#]+)", re.IGNORECASE)
_LINKEDIN_DIRECT_ID_RE = re.compile(r"^/jobs/view/(\d+)(?:[/?#]|$)", re.IGNORECASE)
_LINKEDIN_TRAILING_ID_RE = re.compile(r"-(\d{6,})(?:[/?#]|$)")
_TRAILING_LINKEDIN_RE = re.compile(r"\s*[|\-]\s*LinkedIn\s*$", re.IGNORECASE)
_HIRING_IN_RE = re.compile(r"^(.+?)\s+hiring\s+(.+)\s+in\s+(.+)$", re.IGNORECASE)
_HIRING_RE = re.compile(r"^(.+?)\s+hiring\s+(.+)$", re.IGNORECASE)
_ROLE_AT_COMPANY_RE = re.compile(r"^(.+?)\s+at\s+(.+)$", re.IGNORECASE)


def _normalize_whitespace(value: Any) -> str:
    return " ".join(str(value or "").split())


def _build_linkedin_query(
    *,
    search_term: str,
    location: str = "",
    is_remote: bool = False,
) -> str:
    parts = ["site:linkedin.com/jobs/view"]
    term = _normalize_whitespace(search_term)
    if term:
        parts.append(term)
    loc = _normalize_whitespace(location)
    if loc and loc.lower() != "remote":
        parts.append(f'"{loc}"')
    query_so_far = " ".join(parts)
    if is_remote and "remote" not in query_so_far.lower():
        parts.append('"Remote"')
    return " ".join(parts)


def _format_proxy_url(proxies: Optional[Sequence[str]]) -> Optional[str]:
    if not proxies:
        return None
    first = str(proxies[0] or "").strip()
    if not first or first.lower() == "localhost":
        return None
    if "://" not in first:
        return f"http://{first}"
    return first


def _create_ddgs_client(*, timeout: int, proxies: Optional[Sequence[str]] = None) -> Any:
    proxy_url = _format_proxy_url(proxies)
    attempts: list[dict[str, Any]] = []
    if proxy_url:
        attempts.append({"proxy": proxy_url, "timeout": timeout})
        attempts.append({"proxy": proxy_url})
    attempts.append({"timeout": timeout})
    attempts.append({})

    for kwargs in attempts:
        try:
            return DDGS(**kwargs)
        except TypeError:
            continue
    return DDGS()


def _hours_to_timelimit(hours_old: Optional[int]) -> Optional[str]:
    if hours_old is None or hours_old <= 0:
        return None
    if hours_old <= 24:
        return "d"
    if hours_old <= 168:
        return "w"
    if hours_old <= 744:
        return "m"
    return None


def _parse_linkedin_job_url(raw_url: str) -> Optional[tuple[str, str]]:
    """Validates a LinkedIn job view URL and returns (job_id, canonical_url)."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        return None
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return None

    if parts.scheme.lower() not in ("http", "https"):
        return None
    hostname = (parts.hostname or "").lower()
    if not (hostname == "linkedin.com" or hostname.endswith(".linkedin.com")):
        return None

    path = parts.path or ""
    if not _LINKEDIN_JOB_PATH_RE.match(path):
        return None

    job_id = ""
    direct_match = _LINKEDIN_DIRECT_ID_RE.match(path)
    if direct_match:
        job_id = direct_match.group(1)
    else:
        trailing_match = _LINKEDIN_TRAILING_ID_RE.search(path)
        if trailing_match:
            job_id = trailing_match.group(1)

    if job_id:
        canonical_url = f"https://www.linkedin.com/jobs/view/{job_id}"
    else:
        canonical_url = ats_classifier.normalize_url(cleaned)
        if not canonical_url:
            return None

    return job_id, canonical_url


def _parse_serp_title(raw_title: str) -> tuple[str, str, str]:
    """Parses a LinkedIn SERP title into (role, company, parsed_location)."""
    cleaned = _TRAILING_LINKEDIN_RE.sub("", _normalize_whitespace(raw_title)).strip()
    if not cleaned:
        return ("", "Unknown", "")

    match_hiring_in = _HIRING_IN_RE.match(cleaned)
    if match_hiring_in:
        company = match_hiring_in.group(1).strip()
        role = match_hiring_in.group(2).strip()
        parsed_location = match_hiring_in.group(3).strip()
        return (role, company, parsed_location)

    match_hiring = _HIRING_RE.match(cleaned)
    if match_hiring:
        company = match_hiring.group(1).strip()
        role = match_hiring.group(2).strip()
        return (role, company, "")

    dash_parts = [part.strip() for part in cleaned.split(" - ") if part.strip()]
    if len(dash_parts) >= 3:
        return (dash_parts[0], dash_parts[1], " - ".join(dash_parts[2:]))
    if len(dash_parts) == 2:
        return (dash_parts[0], dash_parts[1], "")

    match_at = _ROLE_AT_COMPANY_RE.match(cleaned)
    if match_at:
        role = match_at.group(1).strip()
        company = match_at.group(2).strip()
        return (role, company, "")

    return (cleaned, "Unknown", "")


def search_linkedin_jobs_via_ddgs(
    *,
    search_term: str,
    location: str = "",
    is_remote: bool = False,
    hours_old: Optional[int] = None,
    results_wanted: int = 20,
    search_backends: Sequence[str] = config_loader.DEFAULT_SEARCH_BACKENDS,
    proxies: Optional[Sequence[str]] = None,
    timeout: int = 20,
    ddgs_client: Any = None,
) -> list[dict[str, Any]]:
    """Searches web search backends via ddgs for LinkedIn job postings."""
    try:
        limit = max(1, int(results_wanted))
        query = _build_linkedin_query(
            search_term=search_term,
            location=location,
            is_remote=is_remote,
        )
        _ = _hours_to_timelimit(hours_old)
        client = ddgs_client if ddgs_client is not None else _create_ddgs_client(
            timeout=timeout,
            proxies=proxies,
        )
        raw_items = harvest_boards._search_query_with_fallback(
            client,
            query,
            max_results_per_query=limit,
            search_backends=search_backends,
            timeout=timeout,
        )

        rows: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        fallback_location = _normalize_whitespace(location)

        for item in raw_items or ():
            if not isinstance(item, Mapping):
                continue
            raw_url = str(item.get("href") or item.get("url") or item.get("link") or "").strip()
            parsed_url = _parse_linkedin_job_url(raw_url)
            if parsed_url is None:
                continue

            job_id, canonical_linkedin_url = parsed_url
            dedup_key = job_id or canonical_linkedin_url
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            role, company, parsed_location = _parse_serp_title(str(item.get("title") or ""))
            resolved_location = parsed_location or fallback_location or ("Remote" if is_remote else "")
            snippet = _normalize_whitespace(item.get("body") or item.get("snippet") or "")

            if snippet:
                description = f"{role} at {company} ({resolved_location}). {snippet}"
            else:
                description = f"{role} at {company} ({resolved_location})"

            row_is_remote = bool(
                is_remote or "remote" in f"{resolved_location} {snippet}".lower()
            )
            wfh_type = "Remote" if (is_remote or "remote" in resolved_location.lower()) else ""

            rows.append(
                {
                    "id": job_id,
                    "site": "linkedin",
                    "title": role,
                    "company": company,
                    "location": resolved_location,
                    "job_url": canonical_linkedin_url,
                    "job_url_direct": "",
                    "description": description,
                    "date_posted": None,
                    "is_remote": row_is_remote,
                    "is_easy_apply": False,
                    "work_from_home_type": wfh_type,
                    "_from_ddgs_fallback": True,
                }
            )
            if len(rows) >= limit:
                break

        return rows
    except Exception as exc:
        logger.warning("LinkedIn ddgs search fallback failed: %s", exc)
        return []
