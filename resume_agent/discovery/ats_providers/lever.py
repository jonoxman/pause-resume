"""Lever ATS board adapter."""

from __future__ import annotations

import re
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

PROVIDER_NAME = "lever"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Lever postings JSON URL."""
    host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
    return f"https://{host}/v0/postings/{slug}?mode=json"


def _iter_items(payload: Any, company: str) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, list):
        raise ValueError("Expected JSON list from Lever API")

    records: list[tuple[dict[str, Any], str]] = []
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
        canonical_url = normalize_url(raw_hosted or raw_apply)
        if not canonical_url and not title:
            continue
        apply_url = distinct_apply_url(raw_apply, canonical_url)

        posted_at, posted_dt = parse_timestamp(item.get("createdAt"))
        workplace_type = normalize_workplace_type(
            item.get("workplaceType"),
            location=location,
            title=title,
        )
        workplace_label = extract_workplace_label(item.get("workplaceType"))

        desc_parts: list[str] = []
        intro = clean_plain_text(item.get("descriptionPlain")) or html_to_clean_text(
            item.get("description")
        )
        if intro:
            desc_parts.append(intro)

        if isinstance(item.get("lists"), list):
            for section in item["lists"]:
                if not isinstance(section, dict):
                    continue
                sec_title = str(section.get("text") or "").strip()
                sec_body = html_to_clean_text(section.get("content"))
                if sec_title and sec_body:
                    desc_parts.append(f"{sec_title}\n{sec_body}")
                elif sec_title or sec_body:
                    desc_parts.append(sec_title or sec_body)

        additional = clean_plain_text(item.get("additionalPlain")) or html_to_clean_text(
            item.get("additional")
        )
        if additional:
            desc_parts.append(additional)

        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(desc_parts)).strip()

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
    """Parses Lever postings JSON list into normalized job records."""
    company = board["company"].strip()
    return [job for job, _ in _iter_items(payload, company)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Lever postings JSON list for board verification."""
    if not isinstance(payload, list):
        raise ValueError("Unexpected Lever payload shape: expected list")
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
        for job, workplace_label in _iter_items(payload, slug)
    ]
    return (None, sample_jobs)
