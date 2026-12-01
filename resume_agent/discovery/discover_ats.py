import argparse
import concurrent.futures
import html
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from bs4 import BeautifulSoup
from curl_cffi import requests
from markdownify import markdownify as md

from resume_agent.discovery import ats_classifier, prefilter
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.progress import ProgressReporter

logger = logging.getLogger(__name__)

MAX_DESCRIPTION_CHARS = 7000


def _html_to_clean_text(raw_html: Optional[str]) -> str:
    """Unescapes HTML entities, removes script/style tags, and converts to clean Markdown text."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    unescaped = html.unescape(raw_html)
    soup = BeautifulSoup(unescaped, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    markdown_text = md(str(soup), strip=["a", "img"], heading_style="ATX")
    return re.sub(r"\n{3,}", "\n\n", markdown_text).strip()


def _clean_plain_text(text: Optional[str]) -> str:
    """Normalizes excessive blank lines in plain-text job descriptions."""
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_timestamp(value: Any) -> tuple[Optional[str], Optional[datetime]]:
    """Parses an ISO-8601 string or epoch timestamp (s/ms) into (utc_iso_str, utc_datetime)."""
    if value is None or isinstance(value, bool):
        return (None, None)

    if isinstance(value, (int, float)):
        try:
            seconds = float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
            dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=0)
            return (dt.isoformat(), dt)
        except (ValueError, OverflowError, OSError):
            return (None, None)

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return (None, None)
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return (None, None)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        dt = dt.replace(microsecond=0)
        return (dt.isoformat(), dt)

    return (None, None)


def _match_workplace_text(text: str) -> Optional[str]:
    """Matches workplace keywords inside a short label/location/title string."""
    if not text:
        return None
    low = text.strip().lower()
    compact = re.sub(r"[\s_\-]+", "", low)
    if compact == "remote":
        return "remote"
    if compact == "hybrid":
        return "hybrid"
    if compact in ("onsite", "inperson", "inoffice", "office"):
        return "onsite"

    if re.search(r"\bhybrid\b", low):
        return "hybrid"
    if re.search(r"\b(?:on[\s-]?site|in[\s-]?office|in[\s-]?person)\b", low):
        return "onsite"
    if re.search(r"(?<!not\s)(?<!non-)\bremote\b", low):
        return "remote"
    return None


def _normalize_workplace_type(
    raw_value: Any = None,
    *,
    location: str = "",
    title: str = "",
    is_remote: Any = None,
    metadata: Any = None,
) -> str:
    """Normalizes or infers workplace_type into ('remote', 'hybrid', 'onsite', 'unknown')."""
    if isinstance(raw_value, str) and raw_value.strip():
        matched = _match_workplace_text(raw_value)
        if matched:
            return matched

    if is_remote is True:
        return "remote"

    if isinstance(metadata, list):
        for item in metadata:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").lower()
            if any(k in name for k in ("workplace", "work type", "work model", "remote")):
                val = item.get("value")
                if isinstance(val, str):
                    matched = _match_workplace_text(val)
                    if matched:
                        return matched
                elif isinstance(val, list):
                    for sub in val:
                        matched = _match_workplace_text(str(sub))
                        if matched:
                            return matched

    for hint in (location, title):
        matched = _match_workplace_text(hint)
        if matched:
            return matched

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
    """Formats a discovered job posting with the standard Phase 2 metadata header."""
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


def _distinct_apply_url(raw_apply_url: Any, canonical_url: str) -> Optional[str]:
    """Returns normalized apply_url only when non-empty and distinct from canonical_url."""
    if not isinstance(raw_apply_url, str) or not raw_apply_url.strip():
        return None
    normalized_apply = ats_classifier.normalize_url(raw_apply_url)
    if not normalized_apply or normalized_apply == canonical_url:
        return None
    return normalized_apply


def _build_board_url(board: dict[str, Any]) -> str:
    """Builds the public JSON feed URL for a configured ATS board."""
    ats = board["ats"].lower()
    slug = board["slug"].strip()
    if ats == "greenhouse":
        region = str(board.get("region") or "global").strip().lower()
        host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
        return f"https://{host}/v1/boards/{slug}/jobs?content=true"
    if ats == "lever":
        region = str(board.get("region") or "global").strip().lower()
        host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
        return f"https://{host}/v0/postings/{slug}?mode=json"
    if ats == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    if ats == "smartrecruiters":
        return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    if ats == "workable":
        return f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"
    if ats == "recruitee":
        return f"https://{slug}.recruitee.com/api/offers/"
    if ats == "rippling":
        return f"https://ats.rippling.com/api/board/{slug}/jobs"
    if ats == "workday":
        parsed = ats_classifier._parse_workday_slug(slug)
        if not parsed:
            raise ValueError(f"Invalid Workday composite slug '{slug}'")
        tenant, instance, site = parsed
        return f"https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    raise ValueError(f"Unsupported ATS provider '{ats}'")


def _parse_greenhouse_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Greenhouse board JSON into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Greenhouse API")

    company = board["company"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            location = str(loc_obj.get("name") or "").strip()
        elif isinstance(loc_obj, str):
            location = loc_obj.strip()
        else:
            location = ""

        raw_url = str(item.get("absolute_url") or "").strip()
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(item.get("updated_at"))
        workplace_type = _normalize_workplace_type(
            item.get("workplace_type"),
            location=location,
            title=title,
            metadata=item.get("metadata"),
        )
        description = _html_to_clean_text(item.get("content"))

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": None,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
            }
        )
    return parsed


def _parse_lever_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Lever postings JSON list into normalized job records."""
    if not isinstance(payload, list):
        raise ValueError("Expected JSON list from Lever API")

    company = board["company"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("text") or "").strip()

        categories = item.get("categories")
        location = (
            str(categories.get("location") or "").strip()
            if isinstance(categories, dict)
            else ""
        )

        raw_hosted = str(item.get("hostedUrl") or "").strip()
        raw_apply = str(item.get("applyUrl") or "").strip()
        canonical_url = ats_classifier.normalize_url(raw_hosted or raw_apply)
        if not canonical_url and not title:
            continue
        apply_url = _distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = _parse_timestamp(item.get("createdAt"))
        workplace_type = _normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
        )

        desc_parts: list[str] = []
        intro = _clean_plain_text(item.get("descriptionPlain")) or _html_to_clean_text(
            item.get("description")
        )
        if intro:
            desc_parts.append(intro)

        if isinstance(item.get("lists"), list):
            for section in item["lists"]:
                if not isinstance(section, dict):
                    continue
                sec_title = str(section.get("text") or "").strip()
                sec_body = _html_to_clean_text(section.get("content"))
                if sec_title and sec_body:
                    desc_parts.append(f"{sec_title}\n{sec_body}")
                elif sec_title or sec_body:
                    desc_parts.append(sec_title or sec_body)

        additional = _clean_plain_text(item.get("additionalPlain")) or _html_to_clean_text(
            item.get("additional")
        )
        if additional:
            desc_parts.append(additional)

        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(desc_parts)).strip()

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": apply_url,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
            }
        )
    return parsed


def _parse_ashby_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Ashby job-board JSON into normalized job records, skipping unlisted postings."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Ashby API")

    company = board["company"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        if item.get("isListed") is False:
            continue

        job_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        loc_raw = item.get("location")
        if isinstance(loc_raw, dict):
            location = str(loc_raw.get("name") or "").strip()
        else:
            location = str(loc_raw or "").strip()

        raw_job_url = str(item.get("jobUrl") or "").strip()
        raw_apply_url = str(item.get("applyUrl") or "").strip()
        canonical_url = ats_classifier.normalize_url(raw_job_url or raw_apply_url)
        if not canonical_url and not title:
            continue
        apply_url = _distinct_apply_url(raw_apply_url, canonical_url)

        posted_at, posted_dt = _parse_timestamp(item.get("publishedAt"))
        workplace_type = _normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
            is_remote=item.get("isRemote"),
        )
        description = _clean_plain_text(item.get("descriptionPlain")) or _html_to_clean_text(
            item.get("descriptionHtml")
        )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": apply_url,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
            }
        )
    return parsed


def _parse_smartrecruiters_description(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    job_ad = payload.get("jobAd")
    if not isinstance(job_ad, dict) or not isinstance(job_ad.get("sections"), dict):
        return ""
    parts: list[str] = []
    for sec in job_ad["sections"].values():
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title") or "").strip()
        body = _html_to_clean_text(sec.get("text"))
        if title and body:
            parts.append(f"{title}\n{body}")
        elif body:
            parts.append(body)
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()


def _parse_smartrecruiters_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses SmartRecruiters postings JSON into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise ValueError("Expected JSON object with 'content' list from SmartRecruiters API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["content"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("name") or item.get("title") or "").strip()

        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            loc_parts = [
                str(loc_obj.get("city") or "").strip(),
                str(loc_obj.get("region") or "").strip(),
                str(loc_obj.get("country") or "").strip(),
            ]
            location = str(loc_obj.get("fullLocation") or "").strip() or ", ".join(
                p for p in loc_parts if p
            )
            workplace_type = _normalize_workplace_type(
                "hybrid" if loc_obj.get("hybrid") else None,
                location=location,
                title=title,
                is_remote=loc_obj.get("remote"),
            )
        else:
            location = str(loc_obj or "").strip()
            workplace_type = _normalize_workplace_type(None, location=location, title=title)

        raw_url = str(item.get("postingUrl") or "").strip() or (
            f"https://jobs.smartrecruiters.com/{slug}/{job_id}" if job_id else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(item.get("releasedDate"))
        description = _parse_smartrecruiters_description(item)
        detail_url = (
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job_id}"
            if not description and job_id
            else ""
        )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": None,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "_detail_url": detail_url,
            }
        )
    return parsed


def _parse_workable_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Workable v3 jobs JSON into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Expected JSON object with 'results' list from Workable API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["results"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("shortcode") or item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()

        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            loc_parts = [
                str(loc_obj.get("city") or "").strip(),
                str(loc_obj.get("region") or "").strip(),
                str(loc_obj.get("country") or "").strip(),
            ]
            location = ", ".join(p for p in loc_parts if p)
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://apply.workable.com/{slug}/j/{job_id}/" if job_id else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(item.get("published"))
        workplace_type = _normalize_workplace_type(
            item.get("workplace"),
            location=location,
            title=title,
            is_remote=item.get("remote"),
        )
        desc_parts = [
            _html_to_clean_text(item.get("description")),
            _html_to_clean_text(item.get("requirements")),
            _html_to_clean_text(item.get("benefits")),
        ]
        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)).strip()
        detail_url = (
            f"https://apply.workable.com/api/v3/accounts/{slug}/jobs/{job_id}"
            if not description and job_id
            else ""
        )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": None,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "_detail_url": detail_url,
            }
        )
    return parsed


def _parse_recruitee_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Recruitee offers JSON into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise ValueError("Expected JSON object with 'offers' list from Recruitee API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["offers"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or item.get("slug") or "").strip()
        title = str(item.get("title") or "").strip()
        location = str(item.get("location") or "").strip()
        if not location:
            loc_parts = [str(item.get("city") or "").strip(), str(item.get("country") or "").strip()]
            location = ", ".join(p for p in loc_parts if p)

        item_slug = str(item.get("slug") or "").strip()
        raw_url = str(item.get("careers_url") or item.get("url") or "").strip() or (
            f"https://{slug}.recruitee.com/o/{item_slug}" if item_slug else ""
        )
        raw_apply = str(item.get("careers_apply_url") or "").strip()
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue
        apply_url = _distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = _parse_timestamp(item.get("published_at") or item.get("created_at"))
        workplace_type = _normalize_workplace_type(
            "hybrid" if item.get("hybrid") else ("onsite" if item.get("on_site") else None),
            location=location,
            title=title,
            is_remote=item.get("remote"),
        )
        desc_parts = [
            _html_to_clean_text(item.get("description")),
            _html_to_clean_text(item.get("requirements")),
        ]
        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)).strip()

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": apply_url,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
            }
        )
    return parsed


def _parse_rippling_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Rippling ATS board JSON into normalized job records."""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
        items = payload["jobs"]
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = payload["items"]
    else:
        raise ValueError("Expected JSON list or dict with 'jobs'/'items' from Rippling API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("uuid") or item.get("id") or "").strip()
        title = str(item.get("name") or item.get("title") or "").strip()

        loc_obj = item.get("workLocation") or item.get("location")
        if isinstance(loc_obj, dict):
            location = str(loc_obj.get("label") or "").strip() or ", ".join(
                p
                for p in (
                    str(loc_obj.get("city") or "").strip(),
                    str(loc_obj.get("state") or "").strip(),
                    str(loc_obj.get("country") or "").strip(),
                )
                if p
            )
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://ats.rippling.com/{slug}/jobs/{job_id}" if job_id else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(
            item.get("createdOn") or item.get("publishedAt") or item.get("created_at")
        )
        workplace_type = _normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
            is_remote=item.get("isRemote"),
        )
        raw_desc = item.get("description")
        if isinstance(raw_desc, dict):
            desc_parts = [
                _html_to_clean_text(raw_desc.get("role")),
                _html_to_clean_text(raw_desc.get("company")),
                _html_to_clean_text(raw_desc.get("requirements")),
            ]
            description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)).strip()
        else:
            description = _html_to_clean_text(raw_desc) or _html_to_clean_text(
                item.get("descriptionHtml")
            )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": None,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
            }
        )
    return parsed


def _parse_workday_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Workday CXS JSON jobPostings into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobPostings"), list):
        raise ValueError("Expected JSON object with 'jobPostings' list from Workday CXS API")

    parsed_slug = ats_classifier._parse_workday_slug(board["slug"])
    if not parsed_slug:
        raise ValueError(f"Invalid Workday composite slug '{board['slug']}'")
    tenant, instance, site = parsed_slug

    company = board["company"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["jobPostings"]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        ext_path = str(item.get("externalPath") or "").strip()
        bullets = item.get("bulletFields")
        job_id = str(bullets[0]).strip() if isinstance(bullets, list) and bullets else ""
        location = str(item.get("locationsText") or "").strip()

        raw_url = (
            f"https://{tenant}.{instance}.myworkdayjobs.com/en-US/{site}{ext_path}"
            if ext_path
            else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(item.get("startDate") or item.get("postedOn"))
        workplace_type = _normalize_workplace_type(
            item.get("remoteType"),
            location=location,
            title=title,
        )
        description = _html_to_clean_text(item.get("jobDescription"))
        detail_url = (
            f"https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{ext_path}"
            if not description and ext_path
            else ""
        )

        parsed.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "workplace_type": workplace_type,
                "canonical_url": canonical_url,
                "apply_url": None,
                "posted_at": posted_at,
                "posted_dt": posted_dt,
                "description": description,
                "_detail_url": detail_url,
            }
        )
    return parsed


_PARSERS = {
    "greenhouse": _parse_greenhouse_jobs,
    "lever": _parse_lever_jobs,
    "ashby": _parse_ashby_jobs,
    "smartrecruiters": _parse_smartrecruiters_jobs,
    "workable": _parse_workable_jobs,
    "recruitee": _parse_recruitee_jobs,
    "rippling": _parse_rippling_jobs,
    "workday": _parse_workday_jobs,
}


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
        uri = f"{db_file.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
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


def _enrich_job_details(
    ats: str,
    jobs: list[dict[str, Any]],
    *,
    timeout_sec: float,
) -> None:
    """Fetches per-posting detail JSON for ATS feeds whose list endpoint omits descriptions."""
    for job in jobs:
        detail_url = job.pop("_detail_url", "")
        if not detail_url or job.get("description"):
            continue
        try:
            resp = requests.get(detail_url, impersonate="chrome", timeout=timeout_sec)
            if getattr(resp, "status_code", 200) >= 400:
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


def _fetch_board_jobs(board: dict[str, Any], *, timeout_sec: float) -> list[dict[str, Any]]:
    """Fetches and parses one ATS board's public JSON endpoint."""
    ats = board["ats"].lower()
    url = _build_board_url(board)
    if ats == "workable":
        resp = requests.post(url, json={}, impersonate="chrome", timeout=timeout_sec)
    elif ats == "workday":
        resp = requests.post(
            url,
            json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""},
            impersonate="chrome",
            timeout=timeout_sec,
        )
    else:
        resp = requests.get(url, impersonate="chrome", timeout=timeout_sec)

    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} from {url}")
    if status_code is None and hasattr(resp, "raise_for_status"):
        resp.raise_for_status()

    payload = resp.json()
    parser_fn = _PARSERS[ats]
    jobs = parser_fn(payload, board)
    _enrich_job_details(ats, jobs, timeout_sec=timeout_sec)
    return jobs


def _poll_board_worker(
    board: dict[str, Any],
    *,
    timeout_sec: float,
    rate_limiter: _ProviderRateLimiter,
) -> tuple[dict[str, Any], list[dict[str, Any]], Optional[str]]:
    """Worker thread entry point: applies per-provider pacing and fetches/parses one board without touching SQLite."""
    ats = str(board["ats"]).strip().lower()
    rate_limiter.wait(ats)
    try:
        jobs = _fetch_board_jobs(board, timeout_sec=timeout_sec)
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
) -> dict[str, int]:
    """
    Syncs manual YAML boards (unless dry_run=True or sync_yaml=False), loads active ATS boards,
    polls them concurrently with per-provider pacing, and upserts discovered jobs sequentially on the main thread.
    """
    sources = config_loader.load_sources(sources_path)
    settings = sources["settings"]
    timeout_sec = float(settings["request_timeout_sec"])
    delay_sec = float(settings["ats_delay_sec"])
    max_age_days = settings["max_job_age_days"]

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

    try:
        completed_results: list[tuple[dict[str, Any], list[dict[str, Any]], Optional[str]]] = []
        if boards:
            reporter = ProgressReporter("ATS Poll", len(boards))
            reporter.start(f"workers={workers}")
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(
                        _poll_board_worker,
                        board,
                        timeout_sec=timeout_sec,
                        rate_limiter=rate_limiter,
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
                continue

            if not dry_run and board_id is not None:
                db.record_board_poll_result(int(board_id), ok=True, db_path=db_path)

            for job in jobs:
                stats["fetched"] += 1
                posted_dt = job.get("posted_dt")
                if cutoff_dt is not None and posted_dt is not None and posted_dt < cutoff_dt:
                    stats["skipped_stale"] += 1
                    continue

                if dry_run:
                    continue

                canonical_url = job["canonical_url"] or None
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
                if inserted_new:
                    stats["inserted"] += 1
                else:
                    stats["duplicates"] += 1
    finally:
        if run_id is not None:
            finish_notes = f"boards={len(boards)} skipped_stale={stats['skipped_stale']}"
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
    )
    mode_label = " [DRY RUN]" if args.dry_run else ""
    print(
        f"ATS discovery{mode_label} | Fetched: {stats['fetched']} | "
        f"Inserted: {stats['inserted']} | Duplicates: {stats['duplicates']} | "
        f"Skipped stale: {stats['skipped_stale']} | Errors: {stats['errors']}"
    )


if __name__ == "__main__":
    main()
