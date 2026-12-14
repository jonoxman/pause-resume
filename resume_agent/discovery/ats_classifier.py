import json
import re
from typing import Any, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from curl_cffi import requests

from resume_agent.core import http_client
from resume_agent.discovery import ats_providers
from resume_agent.discovery.ats_providers import (
    ashby as _ashby_provider,
    breezy as _breezy_provider,
    common as _provider_common,
    greenhouse as _greenhouse_provider,
    lever as _lever_provider,
    personio as _personio_provider,
    pinpoint as _pinpoint_provider,
    recruitee as _recruitee_provider,
    rippling as _rippling_provider,
    smartrecruiters as _smartrecruiters_provider,
    teamtailor as _teamtailor_provider,
    workable as _workable_provider,
    workday as _workday_provider,
)

STRIP_QUERY_PARAMS = _provider_common.STRIP_QUERY_PARAMS
normalize_url = _provider_common.normalize_url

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


_host_matches = _provider_common.host_matches


def _is_valid_http_url(url: Optional[str]) -> bool:
    """Returns True if url is a non-empty string with http/https scheme and netloc."""
    if not url or not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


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
        resp = http_client.http_get(
            url.strip(),
            requests_mod=requests,
            impersonate="chrome",
            timeout=timeout,
            max_retries=1,
            raise_for_status=False,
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


_html_to_clean_text = _provider_common.html_to_clean_text
_clean_plain_text = _provider_common.clean_plain_text
_format_sample_raw_text = _provider_common.format_sample_raw_text
_extract_workplace_label = _provider_common.extract_workplace_label
_xml_local_tag = _provider_common.xml_local_tag
_xml_child_text = _provider_common.xml_child_text
_extract_breezy_workplace_label = _breezy_provider.extract_breezy_workplace_label
_extract_teamtailor_xml_location = _teamtailor_provider.extract_teamtailor_xml_location


def _build_verify_url(ats_type: str, slug: str, region: str) -> str:
    """Builds the public JSON verification endpoint URL for an ATS board."""
    return ats_providers.build_board_url(ats_type, slug, region=region)


_parse_greenhouse_board_payload = _greenhouse_provider.parse_board_payload
_parse_lever_board_payload = _lever_provider.parse_board_payload
_parse_ashby_board_payload = _ashby_provider.parse_board_payload
_parse_smartrecruiters_board_payload = _smartrecruiters_provider.parse_board_payload
_parse_workable_board_payload = _workable_provider.parse_board_payload
_parse_recruitee_board_payload = _recruitee_provider.parse_board_payload
_parse_rippling_board_payload = _rippling_provider.parse_board_payload
_parse_workday_board_payload = _workday_provider.parse_board_payload
_parse_pinpoint_board_payload = _pinpoint_provider.parse_board_payload
_parse_breezy_board_payload = _breezy_provider.parse_board_payload
_parse_personio_board_payload = _personio_provider.parse_board_payload
_parse_teamtailor_board_payload = _teamtailor_provider.parse_board_payload
_BOARD_PAYLOAD_PARSERS = ats_providers.BOARD_PAYLOAD_PARSERS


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
                resp = http_client.http_get(
                    cand_url,
                    requests_mod=requests,
                    impersonate="chrome",
                    timeout=timeout,
                    max_retries=0,
                    raise_for_status=False,
                )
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
            resp = http_client.http_post(
                url,
                requests_mod=requests,
                json={},
                impersonate="chrome",
                timeout=timeout,
                max_retries=0,
                raise_for_status=False,
            )
        elif ats_norm == "workday":
            resp = http_client.http_post(
                url,
                requests_mod=requests,
                json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""},
                impersonate="chrome",
                timeout=timeout,
                max_retries=0,
                raise_for_status=False,
            )
        else:
            resp = http_client.http_get(
                url,
                requests_mod=requests,
                impersonate="chrome",
                timeout=timeout,
                max_retries=0,
                raise_for_status=False,
            )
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
