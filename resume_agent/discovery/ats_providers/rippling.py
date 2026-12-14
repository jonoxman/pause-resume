"""Rippling ATS board adapter."""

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

PROVIDER_NAME = "rippling"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Rippling ATS board JSON URL."""
    return f"https://ats.rippling.com/api/board/{slug}/jobs"


def _iter_items(
    payload: Any, company: str, slug: str
) -> list[tuple[dict[str, Any], str]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
        items = payload["jobs"]
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = payload["items"]
    else:
        raise ValueError("Expected JSON list or dict with 'jobs'/'items' from Rippling API")

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(
            item.get("createdOn") or item.get("publishedAt") or item.get("created_at")
        )
        workplace_type = normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
            is_remote=item.get("isRemote"),
        )
        workplace_label = extract_workplace_label(
            item.get("workplaceType"), is_remote=item.get("isRemote")
        )
        raw_desc = item.get("description")
        if isinstance(raw_desc, dict):
            desc_parts = [
                html_to_clean_text(raw_desc.get("role")),
                html_to_clean_text(raw_desc.get("company")),
                html_to_clean_text(raw_desc.get("requirements")),
            ]
            description = re.sub(
                r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)
            ).strip()
        else:
            description = html_to_clean_text(raw_desc) or html_to_clean_text(
                item.get("descriptionHtml")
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
                },
                workplace_label,
            )
        )
    return records


def parse_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Rippling ATS board JSON into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Rippling ATS board JSON for board verification."""
    try:
        items = _iter_items(payload, slug, slug)
    except ValueError as exc:
        raise ValueError(
            "Unexpected Rippling payload shape: expected list or dict with 'jobs'/'items'"
        ) from exc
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
        for job, workplace_label in items
    ]
    return (None, sample_jobs)
