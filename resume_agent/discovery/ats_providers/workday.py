"""Workday CXS ATS board adapter."""

from __future__ import annotations

from typing import Any, Optional

from .common import (
    build_sample_job,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
    parse_workday_slug,
)

PROVIDER_NAME = "workday"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Workday CXS jobs JSON URL."""
    parsed = parse_workday_slug(slug)
    if not parsed:
        raise ValueError(f"Invalid Workday composite slug '{slug}'")
    tenant, instance, site = parsed
    return f"https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"


def _iter_items(
    payload: Any, company: str, slug: str
) -> tuple[str, list[tuple[dict[str, Any], str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobPostings"), list):
        raise ValueError("Expected JSON object with 'jobPostings' list from Workday CXS API")

    parsed_slug = parse_workday_slug(slug)
    if not parsed_slug:
        raise ValueError(f"Invalid Workday composite slug '{slug}'")
    tenant, instance, site = parsed_slug

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(item.get("startDate") or item.get("postedOn"))
        workplace_type = normalize_workplace_type(
            item.get("remoteType"),
            location=location,
            title=title,
        )
        workplace_label = extract_workplace_label(item.get("remoteType") or location)
        description = html_to_clean_text(item.get("jobDescription"))
        detail_url = (
            f"https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{ext_path}"
            if not description and ext_path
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
    return (tenant, records)


def parse_jobs(payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Workday CXS JSON jobPostings into normalized job records."""
    company = board["company"].strip()
    _, items = _iter_items(payload, company, board["slug"])
    return [job for job, _ in items]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Workday CXS JSON jobPostings for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobPostings"), list):
        raise ValueError(
            "Unexpected Workday payload shape: expected dict with 'jobPostings' list"
        )
    parsed_slug = parse_workday_slug(slug)
    if not parsed_slug:
        raise ValueError(f"Invalid Workday composite slug: {slug!r}")
    tenant = parsed_slug[0]
    _, items = _iter_items(payload, tenant, slug)
    sample_jobs = [
        build_sample_job(
            company=tenant,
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
