"""Greenhouse ATS board adapter."""

from __future__ import annotations

from typing import Any, Optional

from .common import (
    build_sample_job,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
)

PROVIDER_NAME = "greenhouse"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Greenhouse board JSON URL."""
    host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
    return f"https://{host}/v1/boards/{slug}/jobs?content=true"


def _iter_items(payload: Any, company: str) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Greenhouse API")

    records: list[tuple[dict[str, Any], str]] = []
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

        canonical_url = normalize_url(str(item.get("absolute_url") or "").strip())
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(item.get("updated_at"))
        workplace_type = normalize_workplace_type(
            item.get("workplace_type"),
            location=location,
            title=title,
            metadata=item.get("metadata"),
        )
        description = html_to_clean_text(item.get("content"))
        workplace_label = extract_workplace_label(item.get("workplace_type"))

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
    """Parses Greenhouse board JSON into normalized job records."""
    company = board["company"].strip()
    return [job for job, _ in _iter_items(payload, company)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Greenhouse board JSON for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Unexpected Greenhouse payload shape: expected dict with 'jobs' list")
    raw_name = payload.get("name")
    company_hint = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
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
        for job, workplace_label in _iter_items(payload, company)
    ]
    return (company_hint, sample_jobs)
