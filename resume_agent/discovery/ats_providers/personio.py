"""Personio ATS board adapter."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Optional

from .common import (
    build_sample_job,
    extract_workplace_label,
    html_to_clean_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
    xml_child_text,
)

PROVIDER_NAME = "personio"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Personio XML job feed URL."""
    tld = "de" if region == "eu" else "com"
    return f"https://{slug}.jobs.personio.{tld}/xml"


def _iter_items(
    xml_text: Any,
    company: str,
    slug: str,
    *,
    host_tld: str = "com",
    location_sep: str = "; ",
) -> tuple[list[ET.Element], list[tuple[dict[str, Any], str]]]:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("Expected non-empty XML string from Personio feed")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Personio XML payload: {exc}") from exc

    positions = root.findall(".//position")
    records: list[tuple[dict[str, Any], str]] = []
    for pos in positions:
        job_id = xml_child_text(pos, "id")
        title = xml_child_text(pos, "name")
        office = xml_child_text(pos, "office")
        extra_offices = [
            (el.text or "").strip()
            for el in pos.findall("./additionalOffices/office")
            if (el.text or "").strip()
        ]
        locs: list[str] = []
        for loc in [office, *extra_offices]:
            if loc and loc not in locs:
                locs.append(loc)
        location = location_sep.join(locs)

        raw_url = xml_child_text(pos, "url") or (
            f"https://{slug}.jobs.personio.{host_tld}/job/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(xml_child_text(pos, "createdAt"))
        workplace_type = normalize_workplace_type(None, location=location, title=title)
        workplace_label = extract_workplace_label(f"{title} {location}")

        desc_parts: list[str] = []
        for jd in pos.findall("./jobDescriptions/jobDescription"):
            sec_name = xml_child_text(jd, "name")
            sec_body = html_to_clean_text(xml_child_text(jd, "value"))
            if sec_name and sec_body:
                desc_parts.append(f"{sec_name}\n{sec_body}")
            elif sec_body:
                desc_parts.append(sec_body)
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
                    "apply_url": None,
                    "posted_at": posted_at,
                    "posted_dt": posted_dt,
                    "description": description,
                },
                workplace_label,
            )
        )
    return (positions, records)


def parse_jobs(
    xml_text: Any, board: dict[str, Any], *, host_tld: str = "com"
) -> list[dict[str, Any]]:
    """Parses Personio XML job feed via stdlib xml.etree.ElementTree."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    _, items = _iter_items(xml_text, company, slug, host_tld=host_tld, location_sep="; ")
    return [job for job, _ in items]


def parse_board_payload(
    xml_text: Any, slug: str, *, tld: str = "com"
) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Personio XML job feed for board verification."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("Unexpected Personio payload: expected non-empty XML string")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Personio XML: {exc}") from exc

    positions = root.findall(".//position")
    company_hint: Optional[str] = None
    for pos in positions:
        sub = xml_child_text(pos, "subcompany")
        if sub:
            company_hint = sub
            break
    company = company_hint or slug
    _, items = _iter_items(xml_text, company, slug, host_tld=tld, location_sep=", ")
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
        for job, workplace_label in items
    ]
    return (company_hint, sample_jobs)
