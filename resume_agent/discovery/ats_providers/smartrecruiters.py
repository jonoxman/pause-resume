"""SmartRecruiters ATS board adapter."""

from __future__ import annotations

import re
from typing import Any, Optional

from .common import (
    build_sample_job,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
)

PROVIDER_NAME = "smartrecruiters"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public SmartRecruiters postings JSON URL."""
    return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"


def parse_description(payload: Any, *, include_section_titles: bool = True) -> str:
    """Extracts clean description text from a SmartRecruiters posting or detail payload."""
    if not isinstance(payload, dict):
        return ""
    job_ad = payload.get("jobAd")
    if not isinstance(job_ad, dict) or not isinstance(job_ad.get("sections"), dict):
        return ""
    parts: list[str] = []
    for sec in job_ad["sections"].values():
        if not isinstance(sec, dict):
            continue
        title = str(sec.get("title") or "").strip() if include_section_titles else ""
        body = html_to_clean_text(sec.get("text"))
        if title and body:
            parts.append(f"{title}\n{body}")
        elif body:
            parts.append(body)
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()


def _iter_items(
    payload: Any,
    company: str,
    slug: str,
    *,
    include_section_titles: bool = True,
) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise ValueError("Expected JSON object with 'content' list from SmartRecruiters API")

    records: list[tuple[dict[str, Any], str]] = []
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
            workplace_type = normalize_workplace_type(
                "hybrid" if loc_obj.get("hybrid") else None,
                location=location,
                title=title,
                is_remote=loc_obj.get("remote"),
            )
            workplace_label = extract_workplace_label(
                "hybrid" if loc_obj.get("hybrid") else None,
                is_remote=loc_obj.get("remote"),
            )
        else:
            location = str(loc_obj or "").strip()
            workplace_type = normalize_workplace_type(None, location=location, title=title)
            workplace_label = ""

        raw_url = str(item.get("postingUrl") or "").strip() or (
            f"https://jobs.smartrecruiters.com/{slug}/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(item.get("releasedDate"))
        description = parse_description(item, include_section_titles=include_section_titles)
        detail_url = (
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job_id}"
            if not description and job_id
            else ""
        )

        records.append(
            (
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
                },
                workplace_label,
            )
        )
    return records


def parse_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses SmartRecruiters postings JSON into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug, include_section_titles=True)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses SmartRecruiters postings JSON for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise ValueError(
            "Unexpected SmartRecruiters payload shape: expected dict with 'content' list"
        )
    company_hint: Optional[str] = None
    for item in payload["content"]:
        if isinstance(item, dict) and isinstance(item.get("company"), dict):
            raw_name = str(item["company"].get("name") or "").strip()
            if raw_name:
                company_hint = raw_name
                break
    company = company_hint or slug
    sample_jobs = [
        build_sample_job(
            company=company,
            title=job["role"],
            job_id=job["job_id"],
            location=job["location"],
            canonical_url=job["canonical_url"],
            description=job["description"],
            workplace=workplace_label,
        )
        for job, workplace_label in _iter_items(
            payload, company, slug, include_section_titles=False
        )
    ]
    return (company_hint, sample_jobs)
