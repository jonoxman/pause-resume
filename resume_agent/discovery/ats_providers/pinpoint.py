"""Pinpoint ATS board adapter."""

from __future__ import annotations

import re
from typing import Any, Optional

from .common import (
    build_sample_job,
    distinct_apply_url,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
)

PROVIDER_NAME = "pinpoint"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Pinpoint postings JSON URL."""
    return f"https://{slug}.pinpointhq.com/postings.json"


def _iter_items(
    payload: Any, company: str, slug: str
) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Expected JSON object with 'data' list from Pinpoint API")

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_url or raw_apply)
        if not canonical_url and not title:
            continue
        apply_url = distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = parse_timestamp(
            item.get("posted_at") or item.get("published_at") or item.get("created_at")
        )
        workplace_type = normalize_workplace_type(
            item.get("workplace_type_text") or item.get("workplace_type"),
            location=location,
            title=title,
        )
        workplace_label = extract_workplace_label(
            item.get("workplace_type_text") or item.get("workplace_type") or location
        )
        desc_parts = [
            html_to_clean_text(item.get("description")),
            html_to_clean_text(item.get("key_responsibilities")),
            html_to_clean_text(item.get("skills_knowledge_expertise")),
            html_to_clean_text(item.get("benefits")),
        ]
        description = re.sub(
            r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)
        ).strip()

        records.append(
            (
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
                },
                workplace_label,
            )
        )
    return records


def parse_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Pinpoint postings.json into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Pinpoint postings.json for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Unexpected Pinpoint payload shape: expected dict with 'data' list")
    sample_jobs = [
        build_sample_job(
            company=slug,
            title=job["role"],
            job_id=job["job_id"],
            location=job["location"],
            canonical_url=job["canonical_url"],
            description=job["description"],
            workplace=workplace_label,
        )
        for job, workplace_label in _iter_items(payload, slug, slug)
    ]
    return (None, sample_jobs)
