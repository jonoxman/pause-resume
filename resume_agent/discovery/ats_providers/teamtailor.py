"""Teamtailor ATS board adapter."""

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
    xml_local_tag,
)

PROVIDER_NAME = "teamtailor"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Teamtailor RSS feed URL."""
    return f"https://{slug}.teamtailor.com/jobs.rss"


def extract_teamtailor_xml_location(item: ET.Element) -> str:
    """Extracts location text from a Teamtailor RSS/XML <item> element."""
    direct = xml_child_text(item, "location")
    if direct:
        return direct
    loc_parts: list[str] = []
    for elem in item.iter():
        if xml_local_tag(elem.tag) == "location":
            city = xml_child_text(elem, "city", "name")
            country = xml_child_text(elem, "country")
            text = ", ".join(p for p in (city, country) if p) or (elem.text or "").strip()
            if text and text not in loc_parts:
                loc_parts.append(text)
    if loc_parts:
        return "; ".join(loc_parts)
    return xml_child_text(item, "category")


def _iter_items(
    raw_payload: Any, company: str, slug: str
) -> tuple[Optional[str], list[tuple[dict[str, Any], str]]]:
    if isinstance(raw_payload, (dict, list)):
        items = (
            raw_payload
            if isinstance(raw_payload, list)
            else (raw_payload.get("data") or raw_payload.get("jobs") or [])
        )
        if not isinstance(items, list):
            raise ValueError("Expected list or dict with 'data'/'jobs' from Teamtailor JSON")
        records: list[tuple[dict[str, Any], str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
            job_id = str(item.get("id") or attrs.get("id") or "").strip()
            title = str(attrs.get("title") or "").strip()
            links = item.get("links") if isinstance(item.get("links"), dict) else {}
            raw_url = str(
                links.get("careersite-job-url") or attrs.get("url") or attrs.get("link") or ""
            ).strip() or (f"https://{slug}.teamtailor.com/jobs/{job_id}" if job_id else "")
            canonical_url = normalize_url(raw_url)
            if not canonical_url and not title:
                continue
            location = str(attrs.get("location") or "").strip()
            posted_at, posted_dt = parse_timestamp(
                attrs.get("created-at") or attrs.get("created_at") or attrs.get("pubDate")
            )
            remote_raw = attrs.get("remote-status") or attrs.get("remoteStatus")
            workplace_type = normalize_workplace_type(
                remote_raw,
                location=location,
                title=title,
            )
            workplace_label = extract_workplace_label(remote_raw or location)
            description = html_to_clean_text(attrs.get("body") or attrs.get("description"))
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
        return (None, records)

    if not isinstance(raw_payload, str) or not raw_payload.strip():
        raise ValueError("Expected non-empty RSS/XML string from Teamtailor feed")
    try:
        root = ET.fromstring(raw_payload)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Teamtailor RSS/XML payload: {exc}") from exc

    channel_title = ""
    channel_el = root.find("./channel")
    if channel_el is not None:
        channel_title = xml_child_text(channel_el, "title")
    company_hint: Optional[str] = None
    if channel_title:
        cleaned_hint = re.sub(
            r"\s*[-–|]\s*jobs\s*$", "", channel_title, flags=re.IGNORECASE
        ).strip()
        cleaned_hint = re.sub(r"\s+jobs\s*$", "", cleaned_hint, flags=re.IGNORECASE).strip()
        if cleaned_hint:
            company_hint = cleaned_hint

    effective_company = company or company_hint or slug
    records = []
    for item in root.findall(".//item"):
        title = xml_child_text(item, "title")
        link = xml_child_text(item, "link")
        guid = xml_child_text(item, "guid")
        canonical_url = normalize_url(link or guid)
        if not canonical_url and not title:
            continue

        job_id = ""
        m = re.search(r"/jobs/([^/?#]+)", canonical_url or guid)
        if m:
            job_id = m.group(1).strip()
        elif guid:
            job_id = guid

        location = extract_teamtailor_xml_location(item)
        posted_at, posted_dt = parse_timestamp(
            xml_child_text(item, "pubDate", "published", "updated")
        )
        remote_hint = xml_child_text(item, "remoteStatus", "remote", "workplace")
        workplace_type = normalize_workplace_type(
            remote_hint or None,
            location=location,
            title=title,
        )
        workplace_label = extract_workplace_label(remote_hint or location)
        raw_desc = xml_child_text(item, "encoded", "description")
        description = html_to_clean_text(raw_desc)

        records.append(
            (
                {
                    "company": effective_company,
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
    return (company_hint, records)


def parse_jobs(raw_payload: Any, board: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses Teamtailor RSS/XML feed (or JSON payload) into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    _, items = _iter_items(raw_payload, company, slug)
    return [job for job, _ in items]


def parse_board_payload(
    raw_payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Teamtailor RSS/XML feed (or JSON payload) for board verification."""
    company_hint, items = _iter_items(raw_payload, "", slug)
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
        for job, workplace_label in items
    ]
    return (company_hint, sample_jobs)
