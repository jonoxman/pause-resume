"""Workable ATS board adapter."""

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

PROVIDER_NAME = "workable"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Workable v3 jobs JSON URL."""
    return f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"


def _iter_items(
    payload: Any,
    company: str,
    slug: str,
    *,
    full_description: bool = True,
) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Expected JSON object with 'results' list from Workable API")

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(item.get("published"))
        workplace_type = normalize_workplace_type(
            item.get("workplace"),
            location=location,
            title=title,
            is_remote=item.get("remote"),
        )
        workplace_label = extract_workplace_label(
            item.get("workplace"), is_remote=item.get("remote")
        )
        if full_description:
            desc_parts = [
                html_to_clean_text(item.get("description")),
                html_to_clean_text(item.get("requirements")),
                html_to_clean_text(item.get("benefits")),
            ]
            description = re.sub(
                r"\n{3,}", "\n\n", "\n\n".join(p for p in desc_parts if p)
            ).strip()
        else:
            description = html_to_clean_text(item.get("description"))

        detail_url = (
            f"https://apply.workable.com/api/v3/accounts/{slug}/jobs/{job_id}"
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
    """Parses Workable v3 jobs JSON into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug, full_description=True)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Workable v3 jobs JSON for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Unexpected Workable payload shape: expected dict with 'results' list")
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
        for job, workplace_label in _iter_items(payload, slug, slug, full_description=False)
    ]
    return (None, sample_jobs)
