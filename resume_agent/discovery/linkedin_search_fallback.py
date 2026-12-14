"""Search-engine fallback for LinkedIn job discovery via ddgs."""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from ddgs import DDGS
import requests

from resume_agent.core import config_loader, http_client
from resume_agent.discovery import ats_classifier
from resume_agent.discovery import harvest_boards

logger = logging.getLogger(__name__)

_LINKEDIN_JOB_PATH_RE = re.compile(r"^/jobs/view/([^/?#]+)", re.IGNORECASE)
_LINKEDIN_DIRECT_ID_RE = re.compile(r"^/jobs/view/(\d+)(?:[/?#]|$)", re.IGNORECASE)
_LINKEDIN_TRAILING_ID_RE = re.compile(r"-(\d{6,})(?:[/?#]|$)")
_TRAILING_LINKEDIN_RE = re.compile(
    r"\s*[|\-–—]\s*LinkedIn(?:\s+[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s.]{0,25})?\s*$",
    re.IGNORECASE,
)
_LINKEDIN_COMPANY_PLACEHOLDER_RE = re.compile(
    r"^LinkedIn(?:\s+[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s.]{0,25})?$",
    re.IGNORECASE,
)
_SERP_SEGMENT_SPLIT_RE = re.compile(r"\s+[-–—|]\s+")
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:\.{3}|…)+\s*$")
_HIRING_IN_RE = re.compile(r"^(.+?)\s+hiring\s+(.+)\s+in\s+(.+)$", re.IGNORECASE)
_HIRING_RE = re.compile(r"^(.+?)\s+hiring\s+(.+)$", re.IGNORECASE)
_ROLE_AT_COMPANY_RE = re.compile(r"^(.+?)\s+at\s+(.+)$", re.IGNORECASE)
_SNIPPET_APPLY_FOR_RE = re.compile(
    r"Apply for (?P<role>.+?) at (?P<company>.+?) in (?P<loc>[^.]+)\.",
    re.IGNORECASE,
)
_SNIPPET_IS_SEEKING_RE = re.compile(
    r"(?:\bJob Description\s+|^)(?P<company>[A-Z][A-Za-z0-9&.,'() -]{1,60}?)\s+is\s+seeking\b"
)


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


def _strip_trailing_ellipsis(value: str) -> str:
    return _TRAILING_ELLIPSIS_RE.sub("", value).strip()


def is_linkedin_placeholder_company(value: Optional[str]) -> bool:
    cleaned = _normalize_whitespace(value)
    return bool(cleaned and _LINKEDIN_COMPANY_PLACEHOLDER_RE.match(cleaned))


def _is_unknown_or_empty(value: Optional[str]) -> bool:
    cleaned = str(value or "").strip()
    return not cleaned or cleaned.lower() == "unknown" or is_linkedin_placeholder_company(cleaned)


def _sanitize_company(value: Optional[str]) -> str:
    cleaned = _normalize_whitespace(value)
    if _is_unknown_or_empty(cleaned):
        return "Unknown"
    return cleaned


def extract_company_from_linkedin_url(raw_url: str) -> str:
    """Extracts a fallback company name from /jobs/view/<role-slug>-at-<company-slug>-<job_id>."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        return ""
    try:
        path = urlsplit(cleaned).path or ""
    except ValueError:
        return ""
    path_match = _LINKEDIN_JOB_PATH_RE.match(path)
    if not path_match:
        return ""
    slug = path_match.group(1)
    slug = _LINKEDIN_TRAILING_ID_RE.sub("", slug)
    at_idx = slug.rfind("-at-")
    if at_idx == -1:
        return ""
    company_slug = slug[at_idx + 4 :].strip("-")
    if not company_slug:
        return ""
    return _normalize_whitespace(company_slug.replace("-", " ")).title()


def recover_from_snippet(
    snippet: str,
    *,
    current_role: str = "",
    current_company: str = "Unknown",
    current_location: str = "",
    title_truncated: bool = False,
) -> tuple[str, str, str]:
    """Recovers company, un-truncated role, and location from a SERP snippet."""
    role = current_role
    company = current_company
    location = current_location
    clean_snippet = _normalize_whitespace(snippet)
    if not clean_snippet:
        return (role, company, location)

    apply_match = _SNIPPET_APPLY_FOR_RE.search(clean_snippet)
    if apply_match:
        if _is_unknown_or_empty(company):
            company = apply_match.group("company").strip()
        if not role or title_truncated:
            role = apply_match.group("role").strip()
        if not location:
            location = apply_match.group("loc").strip()

    if _is_unknown_or_empty(company):
        seeking_match = _SNIPPET_IS_SEEKING_RE.search(clean_snippet)
        if seeking_match:
            company = seeking_match.group("company").strip()

    return (role, company, location)


def _parse_serp_title(raw_title: str) -> tuple[str, str, str]:
    """Parses a LinkedIn SERP title into (role, company, parsed_location)."""
    cleaned = _TRAILING_LINKEDIN_RE.sub("", _normalize_whitespace(raw_title)).strip()
    if not cleaned:
        return ("", "Unknown", "")

    match_hiring_in = _HIRING_IN_RE.match(cleaned)
    if match_hiring_in:
        company = _sanitize_company(_strip_trailing_ellipsis(match_hiring_in.group(1).strip()))
        role = _strip_trailing_ellipsis(match_hiring_in.group(2).strip())
        parsed_location = _strip_trailing_ellipsis(match_hiring_in.group(3).strip())
        return (role, company, parsed_location)

    match_hiring = _HIRING_RE.match(cleaned)
    if match_hiring:
        company = _sanitize_company(_strip_trailing_ellipsis(match_hiring.group(1).strip()))
        role = _strip_trailing_ellipsis(match_hiring.group(2).strip())
        return (role, company, "")

    dash_parts = [
        _strip_trailing_ellipsis(part.strip())
        for part in _SERP_SEGMENT_SPLIT_RE.split(cleaned)
        if _strip_trailing_ellipsis(part.strip())
    ]
    if len(dash_parts) >= 3:
        return (dash_parts[0], _sanitize_company(dash_parts[1]), " - ".join(dash_parts[2:]))
    if len(dash_parts) == 2:
        return (dash_parts[0], _sanitize_company(dash_parts[1]), "")

    match_at = _ROLE_AT_COMPANY_RE.match(cleaned)
    if match_at:
        role = _strip_trailing_ellipsis(match_at.group(1).strip())
        company = _sanitize_company(_strip_trailing_ellipsis(match_at.group(2).strip()))
        return (role, company, "")

    return (_strip_trailing_ellipsis(cleaned), "Unknown", "")


def _html_to_clean_text(node: Any) -> str:
    if node is None:
        return ""
    raw = node.get_text(separator="\n")
    lines = [_normalize_whitespace(line) for line in raw.splitlines()]
    cleaned_lines: list[str] = []
    prev_empty = False
    for line in lines:
        if not line:
            if not prev_empty and cleaned_lines:
                cleaned_lines.append("")
            prev_empty = True
        else:
            cleaned_lines.append(line)
            prev_empty = False
    return "\n".join(cleaned_lines).strip()


def fetch_linkedin_guest_posting(
    job_id: str,
    timeout: int = 15,
    proxies: Optional[Sequence[str]] = None,
) -> Optional[dict[str, Any]]:
    """
    Fetches LinkedIn's public guest job posting endpoint for `job_id` and extracts
    `role`, `company`, `location`, and `description`. Returns None on failure or rate-limit.
    """
    cleaned_id = str(job_id or "").strip()
    if not cleaned_id:
        return None
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{cleaned_id}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    proxy_url = _format_proxy_url(proxies)
    req_proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        resp = http_client.http_get(
            url,
            requests_mod=requests,
            impersonate=None,
            headers=headers,
            timeout=max(1, int(timeout)),
            proxies=req_proxies,
            max_retries=0,
            raise_for_status=False,
        )
        if resp.status_code != 200 or not (resp.text or "").strip():
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        role_el = soup.select_one(
            "h2.top-card-layout__title, h1.top-card-layout__title, h2.topcard__title, h1"
        )
        company_el = soup.select_one(
            "a.topcard__org-name-link, "
            "a[data-tracking-control-name='public_jobs_topcard-org-name'], "
            ".top-card-layout__second-subline .topcard__flavor"
        )
        loc_el = soup.select_one("span.topcard__flavor--bullet, .topcard__flavor--bullet")
        desc_el = soup.select_one(
            ".show-more-less-html__markup, .description__text, section.description"
        )

        role = _normalize_whitespace(role_el.get_text(" ")) if role_el else ""
        company_raw = _normalize_whitespace(company_el.get_text(" ")) if company_el else ""
        company = "" if _is_unknown_or_empty(company_raw) else company_raw
        location = _normalize_whitespace(loc_el.get_text(" ")) if loc_el else ""
        description = _html_to_clean_text(desc_el)

        if not any((role, company, location, description)):
            return None
        return {
            "role": role,
            "company": company,
            "location": location,
            "description": description,
        }
    except Exception as exc:
        logger.debug("LinkedIn guest posting fetch failed for job_id=%s: %s", cleaned_id, exc)
        return None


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
    fetch_guest_details: bool = True,
    guest_fetcher: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None,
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

            raw_title = str(item.get("title") or "")
            cleaned_title = _TRAILING_LINKEDIN_RE.sub("", _normalize_whitespace(raw_title)).strip()
            title_truncated = not cleaned_title or cleaned_title.endswith(("...", "…"))
            role, company, parsed_location = _parse_serp_title(raw_title)
            snippet = _normalize_whitespace(item.get("body") or item.get("snippet") or "")
            role, company, parsed_location = recover_from_snippet(
                snippet,
                current_role=role,
                current_company=company,
                current_location=parsed_location,
                title_truncated=title_truncated,
            )
            if _is_unknown_or_empty(company):
                url_company = extract_company_from_linkedin_url(raw_url)
                if url_company and not _is_unknown_or_empty(url_company):
                    company = url_company

            guest_description = ""
            if fetch_guest_details and job_id:
                guest_data = (
                    guest_fetcher(job_id)
                    if guest_fetcher is not None
                    else fetch_linkedin_guest_posting(
                        job_id,
                        timeout=min(max(1, int(timeout)), 15),
                        proxies=proxies,
                    )
                )
                if isinstance(guest_data, Mapping):
                    g_role = _normalize_whitespace(guest_data.get("role"))
                    g_company = _normalize_whitespace(guest_data.get("company"))
                    g_loc = _normalize_whitespace(guest_data.get("location"))
                    g_desc = str(guest_data.get("description") or "").strip()
                    if g_role:
                        role = g_role
                    if g_company and not _is_unknown_or_empty(g_company):
                        company = g_company
                    if g_loc:
                        parsed_location = g_loc
                    if g_desc:
                        guest_description = g_desc

            company = _sanitize_company(company)
            resolved_location = parsed_location or fallback_location or ("Remote" if is_remote else "")

            if guest_description:
                description = guest_description
            elif snippet:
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
