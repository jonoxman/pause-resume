"""Breezy HR ATS board adapter."""

from __future__ import annotations

from typing import Any, Optional

from .common import (
    build_sample_job,
    html_to_clean_text,
    match_workplace_text,
    normalize_url,
    normalize_workplace_type,
    parse_timestamp,
)

PROVIDER_NAME = "breezy"


def build_board_url(slug: str, region: str = "global") -> str:
    """Builds the public Breezy HR JSON URL."""
    return f"https://{slug}.breezy.hr/json"


def extract_breezy_workplace_label(item: dict[str, Any], loc_obj: Any) -> str:
    """Checks remote_details.value before is_remote so hybrid is never misclassified as remote."""
    remote_details = (
        loc_obj.get("remote_details")
        if isinstance(loc_obj, dict) and loc_obj.get("remote_details") is not None
        else item.get("remote_details")
    )
    remote_val: Any = None
    if isinstance(remote_details, dict):
        remote_val = remote_details.get("value") or remote_details.get("id")
    elif isinstance(remote_details, str):
        remote_val = remote_details

    if isinstance(remote_val, str) and remote_val.strip():
        low = remote_val.strip().lower()
        if "hybrid" in low:
            return "hybrid"
        if any(
            tok in low
            for tok in ("not remote", "non-remote", "onsite", "on-site", "in-office", "in-person")
        ) or low in ("no", "none", "false"):
            return (
                "onsite"
                if any(tok in low for tok in ("onsite", "on-site", "in-office", "in-person"))
                else ""
            )
        if "remote" in low:
            return "remote"

    is_remote = (
        loc_obj.get("is_remote")
        if isinstance(loc_obj, dict) and "is_remote" in loc_obj
        else item.get("is_remote")
    )
    return "remote" if is_remote is True else ""


def normalize_breezy_workplace(
    item: dict[str, Any], loc_obj: Any, *, location: str, title: str
) -> str:
    """Checks remote_details.value before is_remote so hybrid is preserved cleanly."""
    remote_details = (
        loc_obj.get("remote_details")
        if isinstance(loc_obj, dict) and loc_obj.get("remote_details") is not None
        else item.get("remote_details")
    )
    remote_val: Any = None
    if isinstance(remote_details, dict):
        remote_val = remote_details.get("value") or remote_details.get("id")
    elif isinstance(remote_details, str):
        remote_val = remote_details

    explicit_not_remote = False
    if isinstance(remote_val, str) and remote_val.strip():
        low = remote_val.strip().lower()
        if "hybrid" in low:
            return "hybrid"
        if any(
            tok in low
            for tok in ("not remote", "non-remote", "onsite", "on-site", "in-office", "in-person")
        ) or low in ("no", "none", "false"):
            explicit_not_remote = True
            matched = match_workplace_text(remote_val)
            if matched:
                return matched
        else:
            matched = match_workplace_text(remote_val)
            if matched:
                return matched

    is_remote = (
        loc_obj.get("is_remote")
        if isinstance(loc_obj, dict) and "is_remote" in loc_obj
        else item.get("is_remote")
    )
    if explicit_not_remote:
        is_remote = False

    return normalize_workplace_type(
        None,
        location=location,
        title=title,
        is_remote=is_remote,
    )


def _iter_items(
    payload: Any, company: str, slug: str
) -> list[tuple[dict[str, Any], str]]:
    if not isinstance(payload, list):
        raise ValueError("Expected JSON list from Breezy API")

    records: list[tuple[dict[str, Any], str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("friendly_id") or item.get("id") or "").strip()
        job_id = f"{slug}:{raw_id}" if raw_id else ""
        title = str(item.get("name") or item.get("title") or "").strip()

        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            location = str(loc_obj.get("name") or "").strip()
            if not location:
                city = str(loc_obj.get("city") or "").strip()
                state_raw = loc_obj.get("state")
                state = (
                    str(state_raw.get("name") or state_raw.get("id") or "").strip()
                    if isinstance(state_raw, dict)
                    else str(state_raw or "").strip()
                )
                country_raw = loc_obj.get("country")
                country = (
                    str(country_raw.get("name") or country_raw.get("id") or "").strip()
                    if isinstance(country_raw, dict)
                    else str(country_raw or "").strip()
                )
                location = ", ".join(p for p in (city, state, country) if p)
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://{slug}.breezy.hr/p/{raw_id}" if raw_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        posted_at, posted_dt = parse_timestamp(
            item.get("published_date") or item.get("creation_date") or item.get("updated_date")
        )
        workplace_type = normalize_breezy_workplace(
            item,
            loc_obj,
            location=location,
            title=title,
        )
        workplace_label = extract_breezy_workplace_label(item, loc_obj)
        description = html_to_clean_text(item.get("description"))
        detail_url = canonical_url if not description and canonical_url else ""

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
    """Parses Breezy HR JSON list into normalized job records."""
    company = board["company"].strip()
    slug = board["slug"].strip()
    return [job for job, _ in _iter_items(payload, company, slug)]


def parse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    """Parses Breezy HR JSON list for board verification."""
    if not isinstance(payload, list):
        raise ValueError("Unexpected Breezy payload shape: expected list")
    company_hint: Optional[str] = None
    for item in payload:
        if isinstance(item, dict) and isinstance(item.get("company"), dict):
            raw_comp = str(item["company"].get("name") or "").strip()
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
