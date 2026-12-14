"""Ashby ATS board adapter."""

from __future__ import annotations

from typing import Any, Optional

from .common import (
    build_sample_job,
    clean_plain_text,
    distinct_apply_url,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
)

PROVIDER_NAME = "ashby"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Ashby job-board JSON URL."""
    return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


def _iter_items(payload: Any, company: str) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Expected JSON object with 'jobs' list from Ashby API")

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_job_url or raw_apply_url)
        if not canonical_url and not title:
            continue
        apply_url = distinct_apply_url(raw_apply_url, canonical_url)

        posted_at, posted_dt = parse_timestamp(item.get("publishedAt"))
        workplace_type = normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
            is_remote=item.get("isRemote"),
        )
        workplace_label = extract_workplace_label(
            item.get("workplaceType"), is_remote=item.get("isRemote")
        )
        description = clean_plain_text(item.get("descriptionPlain")) or html_to_clean_text(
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
    """Parses Ashby job-board JSON into normalized job records, skipping unlisted postings."""
    company = board["company"].strip()
    return [job for job, _ in _iter_items(payload, company)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Ashby job-board JSON for board verification."""
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Unexpected Ashby payload shape: expected dict with 'jobs' list")
    raw_org = payload.get("organizationName")
    company_hint = raw_org.strip() if isinstance(raw_org, str) and raw_org.strip() else None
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
