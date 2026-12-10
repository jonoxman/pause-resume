import html
import json
import re
import xml.etree.ElementTree as ET
from typing import Any, Optional, Tuple
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from curl_cffi import requests
from markdownify import markdownify as md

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

DIRECT_ATS_TYPES = frozenset(
    {
        "greenhouse",
        "lever",
        "ashby",
        "smartrecruiters",
        "workable",
        "recruitee",
        "rippling",
        "workday",
        "pinpoint",
        "breezy",
        "personio",
        "teamtailor",
    }
)

RESERVED_ATS_SLUGS = frozenset(
    {"embed", "api", "jobs", "search", "login", "apply", "v0", "v1", "static", "assets"}
)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_MAX_DESCRIPTION_CHARS = 200_000


def _host_matches(hostname: str, domain: str) -> bool:
    """Returns True when hostname equals domain or is a subdomain of domain."""
    return hostname == domain or hostname.endswith(f".{domain}")


def _is_valid_http_url(url: Optional[str]) -> bool:
    """Returns True if url is a non-empty string with http/https scheme and netloc."""
    if not url or not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def normalize_url(url: Optional[str]) -> str:
    """
    Normalizes a URL for canonical deduplication:
    - Lowercases scheme (defaulting to 'https' when missing and a host exists) and host.
    - Strips default ports (:80 for http, :443 for https) and #fragments.
    - Collapses repeated slashes in path and strips trailing slashes.
    - Strips tracking/noise query parameters and conditionally strips ashby_jid.
    - Sorts remaining query parameters deterministically.
    """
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
    is_ashby_host = _host_matches(hostname, "ashbyhq.com")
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


def classify_ats(url: Optional[str], is_easy_apply: bool = False) -> Tuple[str, bool]:
    """
    Classifies a job URL into (ats_type, requires_login).

    Supported ats_type values:
    greenhouse, lever, ashby, smartrecruiters, workable, recruitee, rippling,
    workday, pinpoint, breezy, personio, teamtailor, icims, taleo,
    linkedin_easy_apply, linkedin_external, custom, unknown.
    """
    if not _is_valid_http_url(url):
        return ("unknown", False)

    parts = urlsplit(url.strip())  # type: ignore[union-attr]
    hostname = (parts.hostname or "").lower()
    if not hostname:
        return ("unknown", False)

    query_params = {k.lower(): v for k, v in parse_qs(parts.query).items()}

    if _host_matches(hostname, "greenhouse.io") or "gh_jid" in query_params:
        return ("greenhouse", False)
    if _host_matches(hostname, "lever.co"):
        return ("lever", False)
    if _host_matches(hostname, "ashbyhq.com") or "ashby_jid" in query_params:
        return ("ashby", False)
    if _host_matches(hostname, "smartrecruiters.com"):
        return ("smartrecruiters", False)
    if _host_matches(hostname, "workable.com"):
        return ("workable", False)
    if _host_matches(hostname, "recruitee.com"):
        return ("recruitee", False)
    if _host_matches(hostname, "ats.rippling.com"):
        return ("rippling", False)
    if _host_matches(hostname, "pinpointhq.com"):
        return ("pinpoint", False)
    if _host_matches(hostname, "breezy.hr"):
        return ("breezy", False)
    if _host_matches(hostname, "jobs.personio.de") or _host_matches(hostname, "jobs.personio.com"):
        return ("personio", False)
    if _host_matches(hostname, "teamtailor.com"):
        return ("teamtailor", False)
    if _host_matches(hostname, "myworkdayjobs.com") or _host_matches(hostname, "myworkdaysite.com"):
        return ("workday", True)
    if _host_matches(hostname, "icims.com"):
        return ("icims", True)
    if _host_matches(hostname, "taleo.net"):
        return ("taleo", True)
    if _host_matches(hostname, "linkedin.com"):
        if is_easy_apply:
            return ("linkedin_easy_apply", True)
        return ("linkedin_external", True)

    return ("custom", False)


def resolve_canonical_url(url: str, timeout: int = 10, max_redirects: int = 5) -> str:
    """
    Follows HTTP redirects for aggregator/shortened URLs to resolve the underlying
    canonical URL, skipping network calls for already-recognized direct ATS URLs.
    Returns the original url unchanged on invalid input or HTTP/network errors.
    """
    if not _is_valid_http_url(url):
        return url

    ats_type, _ = classify_ats(url)
    if ats_type in DIRECT_ATS_TYPES:
        return normalize_url(url)

    try:
        resp = requests.get(
            url.strip(),
            impersonate="chrome",
            timeout=timeout,
            allow_redirects=True,
            max_redirects=max_redirects,
        )
    except Exception:
        return url

    status_code = getattr(resp, "status_code", None)
    if status_code is None or status_code >= 400:
        return url

    resolved = str(getattr(resp, "url", "") or "").strip()
    if not _is_valid_http_url(resolved):
        return url

    return normalize_url(resolved)


_GREENHOUSE_GLOBAL_HOSTS = frozenset({"boards.greenhouse.io", "job-boards.greenhouse.io"})
_GREENHOUSE_EU_HOSTS = frozenset({"boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"})
_LEVER_GLOBAL_HOSTS = frozenset({"jobs.lever.co"})
_LEVER_EU_HOSTS = frozenset({"jobs.eu.lever.co"})
_ASHBY_GLOBAL_HOSTS = frozenset({"jobs.ashbyhq.com", "you.ashbyhq.com"})
_SMARTRECRUITERS_HOSTS = frozenset({"jobs.smartrecruiters.com", "careers.smartrecruiters.com"})
_WORKABLE_HOSTS = frozenset({"apply.workable.com", "jobs.workable.com"})
_WORKDAY_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[a-zA-Z]{2,4})?$")
_WORKDAY_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_WORKDAY_RESERVED_SEGMENTS = frozenset({"job", "details", "search", "wday", "cxs"})


def _normalize_slug(candidate: Optional[str]) -> Optional[str]:
    """Validates and lowercases an ATS board slug, rejecting empty, invalid, or reserved values."""
    if not candidate or not isinstance(candidate, str):
        return None
    slug = candidate.lower()
    if not _SLUG_RE.fullmatch(slug) or slug in RESERVED_ATS_SLUGS:
        return None
    return slug


def _parse_workday_slug(candidate: Optional[str]) -> Optional[tuple[str, str, str]]:
    """Parses and validates a Workday composite slug '{tenant}|{instance}|{site}'."""
    if not candidate or not isinstance(candidate, str):
        return None
    parts = candidate.strip().split("|")
    if len(parts) != 3:
        return None
    tenant = _normalize_slug(parts[0].strip())
    instance = _normalize_slug(parts[1].strip())
    site = parts[2].strip()
    if not tenant or not instance or not site:
        return None
    if not _WORKDAY_SITE_RE.fullmatch(site) or site.lower() in RESERVED_ATS_SLUGS:
        return None
    return (tenant, instance, site)


def extract_ats_board(url: Optional[str]) -> Optional[dict[str, str]]:
    """
    Extracts {'ats_type', 'slug', 'region'} from a supported ATS board/job/API URL,
    or returns None when unsupported or invalid.
    """
    if not _is_valid_http_url(url):
        return None

    parts = urlsplit(url.strip())  # type: ignore[union-attr]
    hostname = (parts.hostname or "").lower()
    if not hostname:
        return None

    path_segments = [seg for seg in (parts.path or "").split("/") if seg]
    query_params = {k.lower(): v for k, v in parse_qs(parts.query, keep_blank_values=True).items()}

    # Greenhouse embedded board/app URLs: *.greenhouse.io/embed/job_board|job_app?for={slug}
    if (
        _host_matches(hostname, "greenhouse.io")
        and len(path_segments) >= 2
        and path_segments[0].lower() == "embed"
        and path_segments[1].lower() in ("job_board", "job_app")
    ):
        for_values = query_params.get("for") or []
        slug = _normalize_slug(for_values[0]) if for_values else None
        if not slug:
            return None
        region = "eu" if _host_matches(hostname, "eu.greenhouse.io") else "global"
        return {"ats_type": "greenhouse", "slug": slug, "region": region}

    # Greenhouse hosted & API boards
    if hostname in _GREENHOUSE_GLOBAL_HOSTS or hostname in _GREENHOUSE_EU_HOSTS:
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        region = "eu" if hostname in _GREENHOUSE_EU_HOSTS else "global"
        return {"ats_type": "greenhouse", "slug": slug, "region": region}

    if hostname in ("boards-api.greenhouse.io", "boards-api.eu.greenhouse.io"):
        if (
            len(path_segments) >= 3
            and path_segments[0].lower() == "v1"
            and path_segments[1].lower() == "boards"
        ):
            slug = _normalize_slug(path_segments[2])
            if slug:
                region = "eu" if hostname == "boards-api.eu.greenhouse.io" else "global"
                return {"ats_type": "greenhouse", "slug": slug, "region": region}
        return None

    # Lever hosted & API boards
    if hostname in _LEVER_GLOBAL_HOSTS or hostname in _LEVER_EU_HOSTS:
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        region = "eu" if hostname in _LEVER_EU_HOSTS else "global"
        return {"ats_type": "lever", "slug": slug, "region": region}

    if hostname in ("api.lever.co", "api.eu.lever.co"):
        if (
            len(path_segments) >= 3
            and path_segments[0].lower() == "v0"
            and path_segments[1].lower() == "postings"
        ):
            slug = _normalize_slug(path_segments[2])
            if slug:
                region = "eu" if hostname == "api.eu.lever.co" else "global"
                return {"ats_type": "lever", "slug": slug, "region": region}
        return None

    # Ashby hosted & API boards
    if hostname in _ASHBY_GLOBAL_HOSTS:
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        return {"ats_type": "ashby", "slug": slug, "region": "global"}

    if hostname == "api.ashbyhq.com":
        if (
            len(path_segments) >= 3
            and path_segments[0].lower() == "posting-api"
            and path_segments[1].lower() == "job-board"
        ):
            slug = _normalize_slug(path_segments[2])
            if slug:
                return {"ats_type": "ashby", "slug": slug, "region": "global"}
        return None

    # SmartRecruiters hosted & API boards
    if hostname in _SMARTRECRUITERS_HOSTS:
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        return {"ats_type": "smartrecruiters", "slug": slug, "region": "global"}

    if hostname == "api.smartrecruiters.com":
        if (
            len(path_segments) >= 3
            and path_segments[0].lower() == "v1"
            and path_segments[1].lower() == "companies"
        ):
            slug = _normalize_slug(path_segments[2])
            if slug:
                return {"ats_type": "smartrecruiters", "slug": slug, "region": "global"}
        return None

    # Workable hosted & API boards
    if hostname in _WORKABLE_HOSTS:
        if (
            len(path_segments) >= 4
            and path_segments[0].lower() == "api"
            and path_segments[1].lower() == "v3"
            and path_segments[2].lower() == "accounts"
        ):
            slug = _normalize_slug(path_segments[3])
            if slug:
                return {"ats_type": "workable", "slug": slug, "region": "global"}
            return None
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        return {"ats_type": "workable", "slug": slug, "region": "global"}

    # Recruitee hosted & API boards: {slug}.recruitee.com
    if hostname.endswith(".recruitee.com"):
        sub = hostname[: -len(".recruitee.com")]
        if "." not in sub and sub not in {"www", "app", "careers"}:
            slug = _normalize_slug(sub)
            if slug:
                return {"ats_type": "recruitee", "slug": slug, "region": "global"}
        return None

    # Rippling hosted & API boards: ats.rippling.com/{slug} or ats.rippling.com/api/board/{slug}/jobs
    if hostname == "ats.rippling.com":
        if (
            len(path_segments) >= 3
            and path_segments[0].lower() == "api"
            and path_segments[1].lower() == "board"
        ):
            slug = _normalize_slug(path_segments[2])
            if slug:
                return {"ats_type": "rippling", "slug": slug, "region": "global"}
            return None
        slug = _normalize_slug(path_segments[0]) if path_segments else None
        if not slug:
            return None
        return {"ats_type": "rippling", "slug": slug, "region": "global"}

    # Pinpoint hosted & JSON boards: {slug}.pinpointhq.com
    if hostname.endswith(".pinpointhq.com"):
        sub = hostname[: -len(".pinpointhq.com")]
        if "." not in sub and sub not in {"www", "app", "api"}:
            slug = _normalize_slug(sub)
            if slug:
                return {"ats_type": "pinpoint", "slug": slug, "region": "global"}
        return None

    # Breezy HR hosted & JSON boards: {slug}.breezy.hr
    if hostname.endswith(".breezy.hr"):
        sub = hostname[: -len(".breezy.hr")]
        if "." not in sub and sub not in {"www", "app", "api"}:
            slug = _normalize_slug(sub)
            if slug:
                return {"ats_type": "breezy", "slug": slug, "region": "global"}
        return None

    # Personio XML boards: {slug}.jobs.personio.de (eu) or {slug}.jobs.personio.com (global)
    for suffix, region in ((".jobs.personio.de", "eu"), (".jobs.personio.com", "global")):
        if hostname.endswith(suffix):
            sub = hostname[: -len(suffix)]
            if "." not in sub and sub not in {"www", "app", "api"}:
                slug = _normalize_slug(sub)
                if slug:
                    return {"ats_type": "personio", "slug": slug, "region": region}
            return None

    # Teamtailor RSS/hosted boards: {slug}.teamtailor.com
    if hostname.endswith(".teamtailor.com"):
        sub = hostname[: -len(".teamtailor.com")]
        if "." not in sub and sub not in {"www", "app", "api", "career"}:
            slug = _normalize_slug(sub)
            if slug:
                return {"ats_type": "teamtailor", "slug": slug, "region": "global"}
        return None

    # Workday hosted & CXS API boards: {tenant}.{instance}.myworkdayjobs.com
    if hostname.endswith(".myworkdayjobs.com"):
        prefix = hostname[: -len(".myworkdayjobs.com")]
        host_parts = prefix.split(".")
        if len(host_parts) == 2 and path_segments:
            tenant = _normalize_slug(host_parts[0])
            instance = _normalize_slug(host_parts[1])
            if not tenant or not instance:
                return None
            if (
                len(path_segments) >= 4
                and path_segments[0].lower() == "wday"
                and path_segments[1].lower() == "cxs"
            ):
                site = path_segments[3]
            elif len(path_segments) >= 2 and _WORKDAY_LOCALE_RE.fullmatch(path_segments[0]):
                site = path_segments[1]
            else:
                site = path_segments[0]
            if (
                not site
                or not _WORKDAY_SITE_RE.fullmatch(site)
                or site.lower() in RESERVED_ATS_SLUGS
                or site.lower() in _WORKDAY_RESERVED_SEGMENTS
            ):
                return None
            return {
                "ats_type": "workday",
                "slug": f"{tenant}|{instance}|{site}",
                "region": "global",
            }
        return None

    return None


def _html_to_clean_text(raw_html: Optional[str]) -> str:
    """Unescapes HTML entities, removes script/style tags, and converts to clean Markdown text."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    unescaped = html.unescape(raw_html)
    soup = BeautifulSoup(unescaped, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    markdown_text = md(str(soup), strip=["a", "img"], heading_style="ATX")
    return re.sub(r"\n{3,}", "\n\n", markdown_text).strip()


def _clean_plain_text(text: Optional[str]) -> str:
    """Normalizes excessive blank lines in plain-text job descriptions."""
    if not text or not isinstance(text, str):
        return ""
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _format_sample_raw_text(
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
    capped_desc = (description or "").strip()[:_MAX_DESCRIPTION_CHARS]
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


def _extract_workplace_label(raw_value: Any = None, is_remote: Any = None) -> str:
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


def _build_verify_url(ats_type: str, slug: str, region: str) -> str:
    """Builds the public JSON verification endpoint URL for an ATS board."""
    if ats_type == "greenhouse":
        host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
        return f"https://{host}/v1/boards/{slug}/jobs?content=true"
    if ats_type == "lever":
        host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
        return f"https://{host}/v0/postings/{slug}?mode=json"
    if ats_type == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    if ats_type == "smartrecruiters":
        return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    if ats_type == "workable":
        return f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"
    if ats_type == "recruitee":
        return f"https://{slug}.recruitee.com/api/offers/"
    if ats_type == "rippling":
        return f"https://ats.rippling.com/api/board/{slug}/jobs"
    if ats_type == "workday":
        parsed = _parse_workday_slug(slug)
        if not parsed:
            raise ValueError(f"Invalid Workday composite slug: {slug!r}")
        tenant, instance, site = parsed
        return f"https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    if ats_type == "pinpoint":
        return f"https://{slug}.pinpointhq.com/postings.json"
    if ats_type == "breezy":
        return f"https://{slug}.breezy.hr/json"
    if ats_type == "personio":
        tld = "de" if region == "eu" else "com"
        return f"https://{slug}.jobs.personio.{tld}/xml"
    if ats_type == "teamtailor":
        return f"https://{slug}.teamtailor.com/jobs.rss"
    raise ValueError(f"Unsupported ats_type: {ats_type!r}")


def _parse_greenhouse_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Unexpected Greenhouse payload shape: expected dict with 'jobs' list")

    raw_name = payload.get("name")
    company_hint = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
    company = company_hint or slug

    jobs: list[dict[str, str]] = []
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

        description = _html_to_clean_text(item.get("content"))
        workplace = _extract_workplace_label(item.get("workplace_type"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _parse_lever_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, list):
        raise ValueError("Unexpected Lever payload shape: expected list")

    company = slug
    jobs: list[dict[str, str]] = []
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

        desc_parts: list[str] = []
        intro = _clean_plain_text(item.get("descriptionPlain")) or _html_to_clean_text(
            item.get("description")
        )
        if intro:
            desc_parts.append(intro)
        if isinstance(item.get("lists"), list):
            for section in item["lists"]:
                if not isinstance(section, dict):
                    continue
                sec_title = str(section.get("text") or "").strip()
                sec_body = _html_to_clean_text(section.get("content"))
                if sec_title and sec_body:
                    desc_parts.append(f"{sec_title}\n{sec_body}")
                elif sec_title or sec_body:
                    desc_parts.append(sec_title or sec_body)
        additional = _clean_plain_text(item.get("additionalPlain")) or _html_to_clean_text(
            item.get("additional")
        )
        if additional:
            desc_parts.append(additional)
        description = re.sub(r"\n{3,}", "\n\n", "\n\n".join(desc_parts)).strip()

        workplace = _extract_workplace_label(item.get("workplaceType"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (None, jobs)


def _parse_ashby_board_payload(payload: Any, slug: str) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("Unexpected Ashby payload shape: expected dict with 'jobs' list")

    raw_org = payload.get("organizationName")
    company_hint = raw_org.strip() if isinstance(raw_org, str) and raw_org.strip() else None
    company = company_hint or slug

    jobs: list[dict[str, str]] = []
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

        description = _clean_plain_text(item.get("descriptionPlain")) or _html_to_clean_text(
            item.get("descriptionHtml")
        )
        workplace = _extract_workplace_label(item.get("workplaceType"), is_remote=item.get("isRemote"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _parse_smartrecruiters_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
        raise ValueError("Unexpected SmartRecruiters payload shape: expected dict with 'content' list")

    company_hint: Optional[str] = None
    for item in payload["content"]:
        if isinstance(item, dict) and isinstance(item.get("company"), dict):
            raw_name = str(item["company"].get("name") or "").strip()
            if raw_name:
                company_hint = raw_name
                break
    company = company_hint or slug

    jobs: list[dict[str, str]] = []
    for item in payload["content"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("name") or item.get("title") or "").strip()
        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            loc_parts = [
                str(loc_obj.get("city") or "").strip(),
                str(loc_obj.get("region") or "").strip(),
                str(loc_obj.get("country") or "").strip(),
            ]
            location = str(loc_obj.get("fullLocation") or "").strip() or ", ".join(
                p for p in loc_parts if p
            )
            workplace = _extract_workplace_label(
                "hybrid" if loc_obj.get("hybrid") else None,
                is_remote=loc_obj.get("remote"),
            )
        else:
            location = str(loc_obj or "").strip()
            workplace = ""

        raw_url = str(item.get("postingUrl") or "").strip() or (
            f"https://jobs.smartrecruiters.com/{slug}/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        desc_parts: list[str] = []
        job_ad = item.get("jobAd")
        if isinstance(job_ad, dict) and isinstance(job_ad.get("sections"), dict):
            for sec in job_ad["sections"].values():
                if isinstance(sec, dict):
                    sec_text = _html_to_clean_text(sec.get("text"))
                    if sec_text:
                        desc_parts.append(sec_text)
        description = "\n\n".join(desc_parts).strip()

        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _parse_workable_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Unexpected Workable payload shape: expected dict with 'results' list")

    company = slug
    jobs: list[dict[str, str]] = []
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

        description = _html_to_clean_text(item.get("description"))
        workplace = _extract_workplace_label(item.get("workplace"), is_remote=item.get("remote"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (None, jobs)


def _parse_recruitee_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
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

    jobs: list[dict[str, str]] = []
    for item in payload["offers"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or item.get("slug") or "").strip()
        title = str(item.get("title") or "").strip()
        location = str(item.get("location") or "").strip()
        if not location:
            loc_parts = [str(item.get("city") or "").strip(), str(item.get("country") or "").strip()]
            location = ", ".join(p for p in loc_parts if p)

        item_slug = str(item.get("slug") or "").strip()
        raw_url = str(item.get("careers_url") or item.get("url") or "").strip() or (
            f"https://{slug}.recruitee.com/o/{item_slug}" if item_slug else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        desc_parts = [
            _html_to_clean_text(item.get("description")),
            _html_to_clean_text(item.get("requirements")),
        ]
        description = "\n\n".join(p for p in desc_parts if p).strip()
        workplace = _extract_workplace_label(
            "hybrid" if item.get("hybrid") else ("onsite" if item.get("on_site") else None),
            is_remote=item.get("remote"),
        )
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _parse_rippling_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
        items = payload["jobs"]
    elif isinstance(payload, dict) and isinstance(payload.get("items"), list):
        items = payload["items"]
    else:
        raise ValueError("Unexpected Rippling payload shape: expected list or dict with 'jobs'/'items'")

    company = slug
    jobs: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("uuid") or item.get("id") or "").strip()
        title = str(item.get("name") or item.get("title") or "").strip()
        loc_obj = item.get("workLocation") or item.get("location")
        if isinstance(loc_obj, dict):
            location = str(loc_obj.get("label") or "").strip() or ", ".join(
                p
                for p in (
                    str(loc_obj.get("city") or "").strip(),
                    str(loc_obj.get("state") or "").strip(),
                    str(loc_obj.get("country") or "").strip(),
                )
                if p
            )
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or "").strip() or (
            f"https://ats.rippling.com/{slug}/jobs/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        raw_desc = item.get("description")
        if isinstance(raw_desc, dict):
            desc_parts = [
                _html_to_clean_text(raw_desc.get("role")),
                _html_to_clean_text(raw_desc.get("company")),
                _html_to_clean_text(raw_desc.get("requirements")),
            ]
            description = "\n\n".join(p for p in desc_parts if p).strip()
        else:
            description = _html_to_clean_text(raw_desc) or _html_to_clean_text(
                item.get("descriptionHtml")
            )
        workplace = _extract_workplace_label(item.get("workplaceType"), is_remote=item.get("isRemote"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (None, jobs)


def _parse_workday_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobPostings"), list):
        raise ValueError("Unexpected Workday payload shape: expected dict with 'jobPostings' list")

    parsed_slug = _parse_workday_slug(slug)
    if not parsed_slug:
        raise ValueError(f"Invalid Workday composite slug: {slug!r}")
    tenant, instance, site = parsed_slug
    company = tenant

    jobs: list[dict[str, str]] = []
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

        description = _html_to_clean_text(item.get("jobDescription"))
        workplace = _extract_workplace_label(item.get("remoteType") or location)
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (None, jobs)


def _xml_local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _xml_child_text(elem: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in elem:
        if _xml_local_tag(child.tag) in wanted:
            return (child.text or "").strip()
    return ""


def _extract_breezy_workplace_label(item: dict[str, Any], loc_obj: Any) -> str:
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
        if any(tok in low for tok in ("not remote", "non-remote", "onsite", "on-site", "in-office", "in-person")) or low in ("no", "none", "false"):
            return "onsite" if any(tok in low for tok in ("onsite", "on-site", "in-office", "in-person")) else ""
        if "remote" in low:
            return "remote"

    is_remote = (
        loc_obj.get("is_remote")
        if isinstance(loc_obj, dict) and "is_remote" in loc_obj
        else item.get("is_remote")
    )
    return "remote" if is_remote is True else ""


def _parse_pinpoint_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Unexpected Pinpoint payload shape: expected dict with 'data' list")

    company = slug
    jobs: list[dict[str, str]] = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        loc_obj = item.get("location")
        if isinstance(loc_obj, dict):
            city = str(loc_obj.get("city") or "").strip()
            province = str(loc_obj.get("province") or loc_obj.get("state") or "").strip()
            country = str(loc_obj.get("country_name") or loc_obj.get("country") or "").strip()
            if city or province:
                location = ", ".join(p for p in (city, province, country) if p)
            else:
                location = str(loc_obj.get("name") or country or "").strip()
        else:
            location = str(loc_obj or "").strip()

        raw_url = str(item.get("url") or item.get("application_url") or "").strip() or (
            f"https://{slug}.pinpointhq.com/en/postings/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        desc_parts = [
            _html_to_clean_text(item.get("description")),
            _html_to_clean_text(item.get("key_responsibilities")),
            _html_to_clean_text(item.get("skills_knowledge_expertise")),
            _html_to_clean_text(item.get("benefits")),
        ]
        description = "\n\n".join(p for p in desc_parts if p).strip()
        workplace = _extract_workplace_label(
            item.get("workplace_type_text") or item.get("workplace_type") or location
        )
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (None, jobs)


def _parse_breezy_board_payload(
    payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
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

    jobs: list[dict[str, str]] = []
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

        workplace = _extract_breezy_workplace_label(item, loc_obj)
        description = _html_to_clean_text(item.get("description"))
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _parse_personio_board_payload(
    xml_text: Any, slug: str, *, tld: str = "com"
) -> tuple[Optional[str], list[dict[str, str]]]:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("Unexpected Personio payload: expected non-empty XML string")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Personio XML: {exc}") from exc

    positions = root.findall(".//position")
    company_hint: Optional[str] = None
    for pos in positions:
        sub = _xml_child_text(pos, "subcompany")
        if sub:
            company_hint = sub
            break
    company = company_hint or slug

    jobs: list[dict[str, str]] = []
    for pos in positions:
        job_id = _xml_child_text(pos, "id")
        title = _xml_child_text(pos, "name")
        office = _xml_child_text(pos, "office")
        extra_offices = [
            (el.text or "").strip()
            for el in pos.findall("./additionalOffices/office")
            if (el.text or "").strip()
        ]
        locs: list[str] = []
        for loc in [office, *extra_offices]:
            if loc and loc not in locs:
                locs.append(loc)
        location = ", ".join(locs)

        raw_url = _xml_child_text(pos, "url") or (
            f"https://{slug}.jobs.personio.{tld}/job/{job_id}" if job_id else ""
        )
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        desc_parts: list[str] = []
        for jd in pos.findall("./jobDescriptions/jobDescription"):
            sec_name = _xml_child_text(jd, "name")
            sec_body = _html_to_clean_text(_xml_child_text(jd, "value"))
            if sec_name and sec_body:
                desc_parts.append(f"{sec_name}\n{sec_body}")
            elif sec_body:
                desc_parts.append(sec_body)
        description = "\n\n".join(desc_parts).strip()

        workplace = _extract_workplace_label(f"{title} {location}")
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


def _extract_teamtailor_xml_location(item: ET.Element) -> str:
    direct = _xml_child_text(item, "location")
    if direct:
        return direct
    loc_parts: list[str] = []
    for elem in item.iter():
        if _xml_local_tag(elem.tag) == "location":
            city = _xml_child_text(elem, "city", "name")
            country = _xml_child_text(elem, "country")
            text = ", ".join(p for p in (city, country) if p) or (elem.text or "").strip()
            if text and text not in loc_parts:
                loc_parts.append(text)
    if loc_parts:
        return "; ".join(loc_parts)
    return _xml_child_text(item, "category")


def _parse_teamtailor_board_payload(
    raw_payload: Any, slug: str
) -> tuple[Optional[str], list[dict[str, str]]]:
    if isinstance(raw_payload, (dict, list)):
        items = (
            raw_payload
            if isinstance(raw_payload, list)
            else (raw_payload.get("data") or raw_payload.get("jobs") or [])
        )
        if not isinstance(items, list):
            raise ValueError("Unexpected Teamtailor JSON payload shape")
        jobs: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
            job_id = str(item.get("id") or attrs.get("id") or "").strip()
            title = str(attrs.get("title") or "").strip()
            links = item.get("links") if isinstance(item.get("links"), dict) else {}
            raw_url = str(
                links.get("careersite-job-url") or attrs.get("url") or attrs.get("link") or ""
            ).strip()
            canonical_url = normalize_url(raw_url)
            if not canonical_url and not title:
                continue
            location = str(attrs.get("location") or "").strip()
            description = _html_to_clean_text(attrs.get("body") or attrs.get("description"))
            workplace = _extract_workplace_label(attrs.get("remote-status") or attrs.get("remoteStatus") or location)
            raw_text = _format_sample_raw_text(
                company=slug,
                title=title,
                job_id=job_id,
                location=location,
                canonical_url=canonical_url,
                description=description,
                workplace=workplace,
            )
            jobs.append(
                {
                    "company": slug,
                    "role": title,
                    "job_id": job_id,
                    "location": location,
                    "canonical_url": canonical_url,
                    "raw_text": raw_text,
                }
            )
        return (None, jobs)

    if not isinstance(raw_payload, str) or not raw_payload.strip():
        raise ValueError("Unexpected Teamtailor payload: expected non-empty RSS/XML string")

    try:
        root = ET.fromstring(raw_payload)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Teamtailor RSS/XML: {exc}") from exc

    channel_title = ""
    channel_el = root.find("./channel")
    if channel_el is not None:
        channel_title = _xml_child_text(channel_el, "title")
    company_hint: Optional[str] = None
    if channel_title:
        cleaned_hint = re.sub(r"\s*[-–|]\s*jobs\s*$", "", channel_title, flags=re.IGNORECASE).strip()
        cleaned_hint = re.sub(r"\s+jobs\s*$", "", cleaned_hint, flags=re.IGNORECASE).strip()
        if cleaned_hint:
            company_hint = cleaned_hint
    company = company_hint or slug

    jobs = []
    for item in root.findall(".//item"):
        title = _xml_child_text(item, "title")
        link = _xml_child_text(item, "link")
        guid = _xml_child_text(item, "guid")
        raw_url = link or guid
        canonical_url = normalize_url(raw_url)
        if not canonical_url and not title:
            continue

        job_id = ""
        m = re.search(r"/jobs/([^/?#]+)", canonical_url or guid)
        if m:
            job_id = m.group(1).strip()
        elif guid:
            job_id = guid

        location = _extract_teamtailor_xml_location(item)
        raw_desc = _xml_child_text(item, "encoded", "description")
        description = _html_to_clean_text(raw_desc)
        remote_hint = _xml_child_text(item, "remoteStatus", "remote", "workplace")
        workplace = _extract_workplace_label(remote_hint or location)
        raw_text = _format_sample_raw_text(
            company=company,
            title=title,
            job_id=job_id,
            location=location,
            canonical_url=canonical_url,
            description=description,
            workplace=workplace,
        )
        jobs.append(
            {
                "company": company,
                "role": title,
                "job_id": job_id,
                "location": location,
                "canonical_url": canonical_url,
                "raw_text": raw_text,
            }
        )
    return (company_hint, jobs)


_BOARD_PAYLOAD_PARSERS = {
    "greenhouse": _parse_greenhouse_board_payload,
    "lever": _parse_lever_board_payload,
    "ashby": _parse_ashby_board_payload,
    "smartrecruiters": _parse_smartrecruiters_board_payload,
    "workable": _parse_workable_board_payload,
    "recruitee": _parse_recruitee_board_payload,
    "rippling": _parse_rippling_board_payload,
    "workday": _parse_workday_board_payload,
    "pinpoint": _parse_pinpoint_board_payload,
    "breezy": _parse_breezy_board_payload,
    "personio": _parse_personio_board_payload,
    "teamtailor": _parse_teamtailor_board_payload,
}


def verify_ats_board(
    ats_type: str,
    slug: str,
    region: str = "global",
    timeout: int = 15,
) -> dict[str, Any]:
    """
    Verifies a supported ATS board by calling its public JSON/XML/RSS endpoint
    and parsing all currently open listed jobs. Never raises unhandled exceptions.
    """
    def _fail(error: str, status_code: Optional[int] = None) -> dict[str, Any]:
        return {
            "ok": False,
            "status_code": status_code,
            "company_hint": None,
            "job_count": 0,
            "sample_jobs": [],
            "error": error,
        }

    ats_norm = ats_type.strip().lower() if isinstance(ats_type, str) else ""
    if ats_norm not in _BOARD_PAYLOAD_PARSERS:
        return _fail(f"Unsupported ats_type: {ats_type!r}")

    if ats_norm == "workday":
        parsed_wd = _parse_workday_slug(slug if isinstance(slug, str) else None)
        if not parsed_wd:
            return _fail(f"Invalid ATS board slug: {slug!r}")
        slug_norm = f"{parsed_wd[0]}|{parsed_wd[1]}|{parsed_wd[2]}"
    else:
        slug_norm = _normalize_slug(slug.strip() if isinstance(slug, str) else None)
        if not slug_norm:
            return _fail(f"Invalid ATS board slug: {slug!r}")

    region_norm = "eu" if isinstance(region, str) and region.strip().lower() == "eu" else "global"
    url = _build_verify_url(ats_norm, slug_norm, region_norm)

    if ats_norm == "personio":
        primary_tld = "de" if region_norm == "eu" else "com"
        alt_tld = "com" if primary_tld == "de" else "de"
        candidates = [
            (primary_tld, f"https://{slug_norm}.jobs.personio.{primary_tld}/xml"),
            (alt_tld, f"https://{slug_norm}.jobs.personio.{alt_tld}/xml"),
        ]
        last_err = "Request failed"
        last_status: Optional[int] = None
        for tld, cand_url in candidates:
            try:
                resp = requests.get(cand_url, impersonate="chrome", timeout=timeout)
            except Exception as exc:
                last_err = f"Request error: {exc}"
                continue
            status_code = getattr(resp, "status_code", None)
            last_status = status_code
            if status_code != 200:
                last_err = f"HTTP {status_code} from {cand_url}"
                continue
            xml_text = getattr(resp, "text", None)
            if not isinstance(xml_text, str):
                last_err = f"Invalid XML from {cand_url}"
                continue
            try:
                company_hint, sample_jobs = _parse_personio_board_payload(
                    xml_text, slug_norm, tld=tld
                )
            except Exception as exc:
                last_err = str(exc)
                continue
            return {
                "ok": True,
                "status_code": status_code,
                "company_hint": company_hint,
                "job_count": len(sample_jobs),
                "sample_jobs": sample_jobs,
                "error": None,
            }
        return _fail(last_err, status_code=last_status)

    try:
        if ats_norm == "workable":
            resp = requests.post(url, json={}, impersonate="chrome", timeout=timeout)
        elif ats_norm == "workday":
            resp = requests.post(
                url,
                json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""},
                impersonate="chrome",
                timeout=timeout,
            )
        else:
            resp = requests.get(url, impersonate="chrome", timeout=timeout)
    except Exception as exc:
        return _fail(f"Request error: {exc}")

    status_code = getattr(resp, "status_code", None)
    if status_code != 200:
        return _fail(f"HTTP {status_code} from {url}", status_code=status_code)

    if ats_norm == "teamtailor":
        raw_text = getattr(resp, "text", None)
        payload: Any = None
        if isinstance(raw_text, str) and raw_text.lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(raw_text)
            except Exception:
                payload = raw_text
        elif isinstance(raw_text, str) and raw_text.strip():
            payload = raw_text
        else:
            try:
                payload = resp.json()
            except Exception as exc:
                return _fail(f"Invalid RSS/JSON from {url}: {exc}", status_code=status_code)
    else:
        try:
            payload = resp.json()
        except Exception as exc:
            return _fail(f"Invalid JSON from {url}: {exc}", status_code=status_code)

    try:
        parser_fn = _BOARD_PAYLOAD_PARSERS[ats_norm]
        company_hint, sample_jobs = parser_fn(payload, slug_norm)
    except Exception as exc:
        return _fail(str(exc), status_code=status_code)

    return {
        "ok": True,
        "status_code": status_code,
        "company_hint": company_hint,
        "job_count": len(sample_jobs),
        "sample_jobs": sample_jobs,
        "error": None,
    }
