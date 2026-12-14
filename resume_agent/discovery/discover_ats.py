import argparse
import concurrent.futures
import email.utils
import html
import json
import logging
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from bs4 import BeautifulSoup
from curl_cffi import requests
from markdownify import markdownify as md

from resume_agent.discovery import ats_classifier, ingested_cache as ingested_cache_mod, prefilter
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.progress import ProgressReporter

logger = logging.getLogger(__name__)

MAX_DESCRIPTION_CHARS = 200_000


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
            try:
                dt = email.utils.parsedate_to_datetime(value.strip())
            except (TypeError, ValueError, IndexError):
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
    if ats == "pinpoint":
        return f"https://{slug}.pinpointhq.com/postings.json"
    if ats == "breezy":
        return f"https://{slug}.breezy.hr/json"
    if ats == "personio":
        region = str(board.get("region") or "global").strip().lower()
        tld = "de" if region == "eu" else "com"
        return f"https://{slug}.jobs.personio.{tld}/xml"
    if ats == "teamtailor":
        return f"https://{slug}.teamtailor.com/jobs.rss"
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


def _parse_pinpoint_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Pinpoint postings.json into normalized job records."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Expected JSON object with 'data' list from Pinpoint API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()

        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            city = str(loc_obj.get("city") or "").strip()
            province = str(loc_obj.get("province") or loc_obj.get("state") or "").strip()
            country = str(loc_obj.get("country_name") or loc_obj.get("country") or "").strip()
            if city or province:
                location = ", ".join(p for p in (city, province, country) if p)
            else:
                location = str(loc_obj.get("name") or country or "").strip()
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://{slug}.pinpointhq.com/en/postings/{job_id}" if job_id else ""
        )
        raw_apply = str(item.get("application_url") or "").strip()
        canonical_url = ats_classifier.normalize_url(raw_url or raw_apply)
        if not canonical_url and not title:
            continue
        apply_url = _distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = _parse_timestamp(
            item.get("posted_at") or item.get("published_at") or item.get("created_at")
        )
        workplace_type = _normalize_workplace_type(
            item.get("workplace_type_text") or item.get("workplace_type"),
            location=location,
            title=title,
        )
        desc_parts = [
            _html_to_clean_text(item.get("description")),
            _html_to_clean_text(item.get("key_responsibilities")),
            _html_to_clean_text(item.get("skills_knowledge_expertise")),
            _html_to_clean_text(item.get("benefits")),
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


def _normalize_breezy_workplace(item: dict[str, Any], loc_obj: Any, *, location: str, title: str) -> str:
    """Checks remote_details.value before is_remote so hybrid is preserved cleanly."""
    remote_details = (
        loc_obj.get("remote_details")
        if isinstance(loc_obj, dict) and loc_obj.get("remote_details") is not None
        else item.get("remote_details")
    )
    remote_val: Any = None
    if isinstance(remote_details, dict):
        remote_val = remote_details.get("value") or remote_details.get("id")
    elif isinstance(remote_details, str):
        remote_val = remote_details

    explicit_not_remote = False
    if isinstance(remote_val, str) and remote_val.strip():
        low = remote_val.strip().lower()
        if "hybrid" in low:
            return "hybrid"
        if any(
            tok in low
            for tok in ("not remote", "non-remote", "onsite", "on-site", "in-office", "in-person")
        ) or low in ("no", "none", "false"):
            explicit_not_remote = True
            matched = _match_workplace_text(remote_val)
            if matched:
                return matched
        else:
            matched = _match_workplace_text(remote_val)
            if matched:
                return matched

    is_remote = (
        loc_obj.get("is_remote")
        if isinstance(loc_obj, dict) and "is_remote" in loc_obj
        else item.get("is_remote")
    )
    if explicit_not_remote:
        is_remote = False

    return _normalize_workplace_type(
        None,
        location=location,
        title=title,
        is_remote=is_remote,
    )


def _parse_breezy_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Breezy HR JSON list into normalized job records."""
    if not isinstance(payload, list):
        raise ValueError("Expected JSON list from Breezy API")

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("friendly_id") or item.get("id") or "").strip()
        job_id = f"{slug}:{raw_id}" if raw_id else ""
        title = str(item.get("name") or item.get("title") or "").strip()

        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            location = str(loc_obj.get("name") or "").strip()
            if not location:
                city = str(loc_obj.get("city") or "").strip()
                state_raw = loc_obj.get("state")
                state = (
                    str(state_raw.get("name") or state_raw.get("id") or "").strip()
                    if isinstance(state_raw, dict)
                    else str(state_raw or "").strip()
                )
                country_raw = loc_obj.get("country")
                country = (
                    str(country_raw.get("name") or country_raw.get("id") or "").strip()
                    if isinstance(country_raw, dict)
                    else str(country_raw or "").strip()
                )
                location = ", ".join(p for p in (city, state, country) if p)
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://{slug}.breezy.hr/p/{raw_id}" if raw_id else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(
            item.get("published_date") or item.get("creation_date") or item.get("updated_date")
        )
        workplace_type = _normalize_breezy_workplace(
            item,
            loc_obj,
            location=location,
            title=title,
        )
        description = _html_to_clean_text(item.get("description"))
        detail_url = canonical_url if not description and canonical_url else ""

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


def _parse_personio_jobs(
    xml_text: Any, board: dict[str, Any], *, host_tld: str = "com"
) -> list[dict[str, Any]]:
    """Parses Personio XML job feed via stdlib xml.etree.ElementTree."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("Expected non-empty XML string from Personio feed")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Personio XML payload: {exc}") from exc

    company = board["company"].strip()
    slug = board["slug"].strip()
    parsed: list[dict[str, Any]] = []
    for pos in root.findall(".//position"):
        job_id = ats_classifier._xml_child_text(pos, "id")
        title = ats_classifier._xml_child_text(pos, "name")
        office = ats_classifier._xml_child_text(pos, "office")
        extra_offices = [
            (el.text or "").strip()
            for el in pos.findall("./additionalOffices/office")
            if (el.text or "").strip()
        ]
        locs: list[str] = []
        for loc in [office, *extra_offices]:
            if loc and loc not in locs:
                locs.append(loc)
        location = "; ".join(locs)

        raw_url = ats_classifier._xml_child_text(pos, "url") or (
            f"https://{slug}.jobs.personio.{host_tld}/job/{job_id}" if job_id else ""
        )
        canonical_url = ats_classifier.normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = _parse_timestamp(ats_classifier._xml_child_text(pos, "createdAt"))
        workplace_type = _normalize_workplace_type(None, location=location, title=title)

        desc_parts: list[str] = []
        for jd in pos.findall("./jobDescriptions/jobDescription"):
            sec_name = ats_classifier._xml_child_text(jd, "name")
            sec_body = _html_to_clean_text(ats_classifier._xml_child_text(jd, "value"))
            if sec_name and sec_body:
                desc_parts.append(f"{sec_name}\n{sec_body}")
            elif sec_body:
                desc_parts.append(sec_body)
        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(desc_parts)).strip()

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


def _parse_teamtailor_jobs(raw_payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Teamtailor RSS/XML feed (or JSON payload) into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()

    if isinstance(raw_payload, (dict, list)):
        items = (
            raw_payload
            if isinstance(raw_payload, list)
            else (raw_payload.get("data") or raw_payload.get("jobs") or [])
        )
        if not isinstance(items, list):
            raise ValueError("Expected list or dict with 'data'/'jobs' from Teamtailor JSON")
        parsed: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
            job_id = str(item.get("id") or attrs.get("id") or "").strip()
            title = str(attrs.get("title") or "").strip()
            links = item.get("links") if isinstance(item.get("links"), dict) else {}
            raw_url = str(
                links.get("careersite-job-url") or attrs.get("url") or attrs.get("link") or ""
            ).strip() or (f"https://{slug}.teamtailor.com/jobs/{job_id}" if job_id else "")
            canonical_url = ats_classifier.normalize_url(raw_url)
            if not canonical_url and not title:
                continue
            location = str(attrs.get("location") or "").strip()
            posted_at, posted_dt = _parse_timestamp(
                attrs.get("created-at") or attrs.get("created_at") or attrs.get("pubDate")
            )
            workplace_type = _normalize_workplace_type(
                attrs.get("remote-status") or attrs.get("remoteStatus"),
                location=location,
                title=title,
            )
            description = _html_to_clean_text(attrs.get("body") or attrs.get("description"))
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

    if not isinstance(raw_payload, str) or not raw_payload.strip():
        raise ValueError("Expected non-empty RSS/XML string from Teamtailor feed")
    try:
        root = ET.fromstring(raw_payload)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Teamtailor RSS/XML payload: {exc}") from exc

    parsed = []
    for item in root.findall(".//item"):
        title = ats_classifier._xml_child_text(item, "title")
        link = ats_classifier._xml_child_text(item, "link")
        guid = ats_classifier._xml_child_text(item, "guid")
        canonical_url = ats_classifier.normalize_url(link or guid)
        if not canonical_url and not title:
            continue

        job_id = ""
        m = re.search(r"/jobs/([^/?#]+)", canonical_url or guid)
        if m:
            job_id = m.group(1).strip()
        elif guid:
            job_id = guid

        location = ats_classifier._extract_teamtailor_xml_location(item)
        posted_at, posted_dt = _parse_timestamp(
            ats_classifier._xml_child_text(item, "pubDate", "published", "updated")
        )
        remote_hint = ats_classifier._xml_child_text(item, "remoteStatus", "remote", "workplace")
        workplace_type = _normalize_workplace_type(
            remote_hint or None,
            location=location,
            title=title,
        )
        raw_desc = ats_classifier._xml_child_text(item, "encoded", "description")
        description = _html_to_clean_text(raw_desc)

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


_PARSERS = {
    "greenhouse": _parse_greenhouse_jobs,
    "lever": _parse_lever_jobs,
    "ashby": _parse_ashby_jobs,
    "smartrecruiters": _parse_smartrecruiters_jobs,
    "workable": _parse_workable_jobs,
    "recruitee": _parse_recruitee_jobs,
    "rippling": _parse_rippling_jobs,
    "workday": _parse_workday_jobs,
    "pinpoint": _parse_pinpoint_jobs,
    "breezy": _parse_breezy_jobs,
    "personio": _parse_personio_jobs,
    "teamtailor": _parse_teamtailor_jobs,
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
            resp = requests.get(detail_url, impersonate="chrome", timeout=timeout_sec)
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


def _check_http_response(resp: Any, url: str) -> None:
    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} from {url}")
    if status_code is None and hasattr(resp, "raise_for_status"):
        resp.raise_for_status()


def _bulk_transfer_timeout(timeout_sec: float) -> float:
    """Scales transfer timeout for large bulk board feeds when timeout_sec >= 5.0."""
    t = float(timeout_sec)
    if t >= 5.0:
        return max(t * 3.0, 60.0)
    return t


_RETRYABLE_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def _is_retryable_fetch_error(exc: Exception) -> bool:
    """Returns True for transient network/timeout errors and retryable HTTP status codes."""
    if isinstance(exc, ValueError):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if type(exc).__name__ in {"Timeout", "ConnectTimeout", "ReadTimeout", "ConnectionError"}:
        return True

    msg = str(exc)
    if msg.startswith("HTTP "):
        parts = msg.split(None, 2)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1]) in _RETRYABLE_HTTP_STATUS_CODES
        return False

    resp_status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(resp_status, int):
        return resp_status in _RETRYABLE_HTTP_STATUS_CODES

    msg_lower = msg.lower()
    return "timed out" in msg_lower or "curl: (28)" in msg_lower or "connection" in msg_lower


def _request_with_retry(
    request_fn: Any,
    url: str,
    *,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
) -> Any:
    """Executes an HTTP request with bounded exponential-backoff retry on transient failures."""
    for attempt in range(max_retries + 1):
        try:
            resp = request_fn()
            _check_http_response(resp, url)
            return resp
        except Exception as exc:
            if attempt < max_retries and _is_retryable_fetch_error(exc):
                time.sleep(base_delay_sec * (2**attempt))
                continue
            raise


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
            resp = _request_with_retry(
                lambda off=offset: requests.post(
                    url,
                    json={"appliedFacets": {}, "limit": page_size, "offset": off, "searchText": ""},
                    impersonate="chrome",
                    timeout=bulk_timeout,
                ),
                url,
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
                resp = _request_with_retry(
                    lambda cu=cand_url: requests.get(cu, impersonate="chrome", timeout=bulk_timeout),
                    cand_url,
                )
                xml_text = getattr(resp, "text", None)
                if not isinstance(xml_text, str):
                    raise ValueError(f"Expected XML text from {cand_url}")
                return _parse_personio_jobs(xml_text, board, host_tld=tld)
            except Exception as exc:
                last_exc = exc
        raise last_exc or RuntimeError(f"Personio fetch failed for {slug}")

    if ats == "workable":
        resp = _request_with_retry(
            lambda: requests.post(url, json={}, impersonate="chrome", timeout=bulk_timeout),
            url,
        )
    else:
        resp = _request_with_retry(
            lambda: requests.get(url, impersonate="chrome", timeout=bulk_timeout),
            url,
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
