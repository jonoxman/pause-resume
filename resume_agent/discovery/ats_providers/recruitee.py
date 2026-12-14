"""Recruitee ATS board adapter."""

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

PROVIDER_NAME = "recruitee"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Recruitee offers JSON URL."""
    return f"https://{slug}.recruitee.com/api/offers/"


def _iter_items(
    payload: Any, company: str, slug: str
) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise ValueError("Expected JSON object with 'offers' list from Recruitee API")

    records: list[tuple[dict[str, Any], str]] = []
    for item in payload["offers"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or item.get("slug") or "").strip()
        title = str(item.get("title") or "").strip()
        location = str(item.get("location") or "").strip()
        if not location:
            loc_parts = [
                str(item.get("city") or "").strip(),
                str(item.get("country") or "").strip(),
            ]
            location = ", ".join(p for p in loc_parts if p)

        item_slug = str(item.get("slug") or "").strip()
        raw_url = str(item.get("careers_url") or item.get("url") or "").strip() or (
            f"https://{slug}.recruitee.com/o/{item_slug}" if item_slug else ""
        )
        raw_apply = str(item.get("careers_apply_url") or "").strip()
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue
        apply_url = distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = parse_timestamp(
            item.get("published_at") or item.get("created_at")
        )
        raw_wp = "hybrid" if item.get("hybrid") else ("onsite" if item.get("on_site") else None)
        workplace_type = normalize_workplace_type(
            raw_wp,
            location=location,
            title=title,
            is_remote=item.get("remote"),
        )
        workplace_label = extract_workplace_label(raw_wp, is_remote=item.get("remote"))
        desc_parts = [
            html_to_clean_text(item.get("description")),
            html_to_clean_text(item.get("requirements")),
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
    """Parses Recruitee offers JSON into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Recruitee offers JSON for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise ValueError("Unexpected Recruitee payload shape: expected dict with 'offers' list")
    company_hint: Optional[str] = None
    for item in payload["offers"]:
        if isinstance(item, dict):
            raw_comp = str(item.get("company_name") or "").strip()
            if raw_comp:
                company_hint = raw_comp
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
        for job, workplace_label in _iter_items(payload, company, slug)
    ]
    return (company_hint, sample_jobs)
