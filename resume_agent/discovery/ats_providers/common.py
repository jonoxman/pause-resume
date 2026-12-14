"""Shared text, URL, XML, timestamp, and workplace helpers for ATS provider adapters."""

from __future__ import annotations

import email.utils
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from markdownify import markdownify as md

MAX_DESCRIPTION_CHARS = 200_000

STRIP_QUERY_PARAMS = frozenset(
    {
        "gh_src",
        "ref",
        "source",
        "trk",
        "trkinfo",
        "fbclid",
        "gclid",
        "lever-origin",
        "lever-source",
        "mc_cid",
        "mc_eid",
        "igshid",
        "refid",
        "trackingid",
        "xkcb",
        "camk",
        "from",
        "tk",
        "mtk",
    }
)

_WORKDAY_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def host_matches(hostname: str, domain: str) -> bool:
    """Returns True when hostname equals domain or is a subdomain of domain."""
    return hostname == domain or hostname.endswith(f".{domain}")


def normalize_url(url: Optional[str]) -> str:
    """Normalizes a URL for canonical deduplication."""
    if not url or not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""

    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""

    netloc = parts.netloc.lower()
    if parts.scheme:
        scheme = parts.scheme.lower()
    elif netloc:
        scheme = "https"
    else:
        scheme = ""

    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    path = re.sub(r"/{2,}", "/", parts.path or "")
    if path.endswith("/"):
        path = path.rstrip("/")

    hostname = (parts.hostname or "").lower()
    is_ashby_host = host_matches(hostname, "ashbyhq.com")
    path_segments = [seg for seg in path.split("/") if seg]
    strip_ashby_jid = is_ashby_host and len(path_segments) >= 2

    filtered_query = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        k_low = k.lower()
        if k_low.startswith("utm_") or k_low in STRIP_QUERY_PARAMS:
            continue
        if k_low == "ashby_jid" and strip_ashby_jid:
            continue
        filtered_query.append((k, v))

    filtered_query.sort(key=lambda kv: (kv[0], kv[1]))
    query_str = urlencode(filtered_query, doseq=True)

    return urlunsplit((scheme, netloc, path, query_str, ""))


def parse_workday_slug(candidate: Optional[str]) -> Optional[tuple[str, str, str]]:
    """Parses composite Workday slug '<tenant>|<wd_instance>|<site>' into 3 validated parts."""
    if not candidate or not isinstance(candidate, str):
        return None
    parts = [p.strip() for p in candidate.strip().split("|")]
    if len(parts) != 3:
        return None
    tenant, instance, site = parts[0].lower(), parts[1].lower(), parts[2]
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", tenant):
        return None
    if not re.match(r"^wd[0-9]+$", instance):
        return None
    if not _WORKDAY_SITE_RE.match(site):
        return None
    return (tenant, instance, site)


def html_to_clean_text(raw_html: Optional[str]) -> str:
    """Unescapes HTML entities, removes script/style tags, and converts to clean Markdown text."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    unescaped = html.unescape(raw_html)
    soup = BeautifulSoup(unescaped, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    markdown_text = md(str(soup), strip=["a", "img"], heading_style="ATX")
    return re.sub(r"\n{3,}", "\n\n", markdown_text).strip()


def clean_plain_text(text: Optional[str]) -> str:
    """Normalizes excessive blank lines in plain-text job descriptions."""
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_timestamp(value: Any) -> tuple[Optional[str], Optional[datetime]]:
    """Parses an ISO-8601 string or epoch timestamp (s/ms) into (utc_iso_str, utc_datetime)."""
    if value is None or isinstance(value, bool):
        return (None, None)

    if isinstance(value, (int, float)):
        try:
            seconds = float(value) / 1000.0 if abs(float(value)) > 1e11 else float(value)
            dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=0)
            return (dt.isoformat(), dt)
        except (ValueError, OverflowError, OSError):
            return (None, None)

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return (None, None)
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            try:
                dt = email.utils.parsedate_to_datetime(value.strip())
            except (TypeError, ValueError, IndexError):
                return (None, None)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        dt = dt.replace(microsecond=0)
        return (dt.isoformat(), dt)

    return (None, None)


def match_workplace_text(text: str) -> Optional[str]:
    """Matches workplace keywords inside a short label/location/title string."""
    if not text:
        return None
    low = text.strip().lower()
    compact = re.sub(r"[\s_\-]+", "", low)
    if compact == "remote":
        return "remote"
    if compact == "hybrid":
        return "hybrid"
    if compact in ("onsite", "inperson", "inoffice", "office"):
        return "onsite"

    if re.search(r"\bhybrid\b", low):
        return "hybrid"
    if re.search(r"\b(?:on[\s-]?site|in[\s-]?office|in[\s-]?person)\b", low):
        return "onsite"
    if re.search(r"(?<!not\s)(?<!non-)\bremote\b", low):
        return "remote"
    return None


def normalize_workplace_type(
    raw_value: Any = None,
    *,
    location: str = "",
    title: str = "",
    is_remote: Any = None,
    metadata: Any = None,
) -> str:
    """Normalizes or infers workplace_type into ('remote', 'hybrid', 'onsite', 'unknown')."""
    if isinstance(raw_value, str) and raw_value.strip():
        matched = match_workplace_text(raw_value)
        if matched:
            return matched

    if is_remote is True:
        return "remote"

    if isinstance(metadata, list):
        for item in metadata:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").lower()
            if any(k in name for k in ("workplace", "work type", "work model", "remote")):
                val = item.get("value")
                if isinstance(val, str):
                    matched = match_workplace_text(val)
                    if matched:
                        return matched
                elif isinstance(val, list):
                    for sub in val:
                        matched = match_workplace_text(str(sub))
                        if matched:
                            return matched

    for hint in (location, title):
        matched = match_workplace_text(hint)
        if matched:
            return matched

    return "unknown"


def extract_workplace_label(raw_value: Any = None, is_remote: Any = None) -> str:
    """Extracts a short workplace label ('remote', 'hybrid', 'onsite', or '') if present."""
    if isinstance(raw_value, str) and raw_value.strip():
        low = raw_value.strip().lower()
        if "remote" in low:
            return "remote"
        if "hybrid" in low:
            return "hybrid"
        if any(tok in low for tok in ("onsite", "on-site", "in-office", "in-person")):
            return "onsite"
    if is_remote is True:
        return "remote"
    return ""


def format_raw_text(
    *,
    company: str,
    title: str,
    job_id: str,
    location: str,
    workplace_type: str,
    canonical_url: str,
    description: str,
) -> str:
    """Formats a discovered job posting with the standard Phase 2 metadata header."""
    capped_desc = (description or "").strip()[:MAX_DESCRIPTION_CHARS]
    lines = [
        f"Company: {company}",
        f"Role: {title}",
        f"Job ID: {job_id}",
        f"Location: {location or 'Unknown'}",
        f"Workplace: {workplace_type}",
        f"Source URL: {canonical_url}",
    ]
    if capped_desc:
        return "\n".join(lines) + "\n\n" + capped_desc
    return "\n".join(lines)


def format_sample_raw_text(
    *,
    company: str,
    title: str,
    job_id: str,
    location: str,
    canonical_url: str,
    description: str,
    workplace: str = "",
) -> str:
    """Formats a verified board job posting into prefilter-compatible raw_text."""
    capped_desc = (description or "").strip()[:MAX_DESCRIPTION_CHARS]
    lines = [
        f"Company: {company}",
        f"Role: {title}",
        f"Job ID: {job_id}",
        f"Location: {location or 'Unknown'}",
    ]
    if workplace:
        lines.append(f"Workplace: {workplace}")
    lines.append(f"Source URL: {canonical_url}")
    if capped_desc:
        return "\n".join(lines) + "\n\n" + capped_desc
    return "\n".join(lines)


def build_sample_job(
    *,
    company: str,
    title: str,
    job_id: str,
    location: str,
    canonical_url: str,
    description: str,
    workplace: str = "",
) -> dict[str, str]:
    """Builds a normalized sample job dict for board verification responses."""
    raw_text = format_sample_raw_text(
        company=company,
        title=title,
        job_id=job_id,
        location=location,
        canonical_url=canonical_url,
        description=description,
        workplace=workplace,
    )
    return {
        "company": company,
        "role": title,
        "job_id": job_id,
        "location": location,
        "canonical_url": canonical_url,
        "raw_text": raw_text,
    }


def distinct_apply_url(raw_apply_url: Any, canonical_url: str) -> Optional[str]:
    """Returns normalized apply_url only when non-empty and distinct from canonical_url."""
    if not isinstance(raw_apply_url, str) or not raw_apply_url.strip():
        return None
    normalized_apply = normalize_url(raw_apply_url)
    if not normalized_apply or normalized_apply == canonical_url:
        return None
    return normalized_apply


def xml_local_tag(tag: str) -> str:
    """Returns the lowercased local tag name stripped of any XML namespace."""
    return tag.split("}", 1)[-1].lower() if isinstance(tag, str) else ""


def xml_child_text(elem: ET.Element, *names: str) -> str:
    """Returns stripped text of the first direct child matching any local tag name."""
    wanted = {n.lower() for n in names}
    for child in elem:
        if xml_local_tag(child.tag) in wanted:
            return (child.text or "").strip()
    return ""
