import argparse
import copy
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.models import FilterResult, JobRecord
from resume_agent.core.progress import ProgressReporter
from resume_agent.discovery import pay_extractor, resume_parser

logger = logging.getLogger(__name__)

DEFAULT_KNOCKOUT_PHRASES: tuple[str, ...] = (
    "unable to sponsor",
    "cannot sponsor",
    "will not sponsor",
    "no visa sponsorship",
    "without sponsorship",
    "citizens only",
    "active security clearance",
)

_PLACEHOLDER_VALUES = frozenset({"", "pause_for_human", "fill_me"})

_COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "united states": ("united states", "u.s.a.", "u.s.", "usa", "us-remote", "remote - us", "remote (us)"),
    "canada": ("canada", "toronto", "vancouver", "montreal", "ottawa", "calgary", "waterloo", "ontario", "quebec"),
    "united kingdom": ("united kingdom", "u.k.", "uk", "london", "england", "scotland"),
}

_GENERIC_REMOTE_TOKENS = frozenset(
    {
        "remote",
        "fully remote",
        "100% remote",
        "anywhere",
        "global",
        "worldwide",
        "international",
        "distributed",
        "virtual",
        "wfh",
        "work from home",
        "home",
        "flexible",
        "hybrid",
        "onsite",
        "on-site",
        "in-person",
        "only",
        "unknown",
    }
)

_NON_GEO_CLAUSE_RE = re.compile(
    r"^(?:this\s+market|the\s+market|this\s+region|our\s+office|an?\s+office|the\s+office|"
    r"commuting\s+distance|a\s+quiet|an?\s+approved|the\s+same\s+time\s*zone|"
    r"a\s+time\s*zone|similar\s+time\s*zones?)\b",
    re.IGNORECASE,
)

# Targeted explicit residency/market-lock patterns (never match casual office mentions like "offices in Jakarta and Tokyo")
_CLAUSE_BODY = r"([^\n;!?]{2,140}?)"
_SENTENCE_BREAK_RE = re.compile(r"(?<!\bU\.S)(?<!\bU\.K)(?<!\bD\.C)\.(?:\s|$)")

_RESIDENCY_LOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\b(?:must|should|need\s+to|required\s+to|have\s+to|are\s+required\s+to)\s+"
        rf"(?:already\s+)?be\s+(?:based|located|residing|living)\s+(?:in|within)\s+{_CLAUSE_BODY}(?=$|[\n;!?]|\.\s|\.$)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:already\s+be\s+based|must\s+reside|must\s+live|must\s+work\s+from)\s+"
        rf"(?:in|within)\s+{_CLAUSE_BODY}(?=$|[\n;!?]|\.\s|\.$)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:candidates|applicants|employees)\s+(?:must\s+be\s+|should\s+be\s+|already\s+)?"
        rf"(?:based|located|residing)\s+(?:in|within)\s+{_CLAUSE_BODY}(?=$|[\n;!?]|\.\s|\.$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bhiring\s+(?:specifically|exclusively|only)\s+for\s+(?:the\s+)?([^\n.;!?]{2,80}?)\s+market\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bremote\s+(?:from|within|in)\s+([^\n.;!?]{2,80}?)\s+only\b",
        re.IGNORECASE,
    ),
)

_US_UPPER_RE = re.compile(r"(?<![A-Za-z0-9])U\.?S\.?A?(?![A-Za-z0-9])")
_NORTH_AMERICA_ALIAS_COUNTRIES = frozenset({"united states", "canada", "mexico"})

_PHD_REQUIRED_RE = re.compile(r"\b(?:phd|ph\.d\.|doctorate)\s+required\b", re.IGNORECASE)
_OR_EQUIV_RE = re.compile(r"\bor\s+(?:master(?:'s)?|m\.?s\.?|equivalent)\b", re.IGNORECASE)

METADATA_PREFIXES = ("SOURCE_URL:", "DB_ID:", "ATS_TYPE:")
BOILERPLATE_HEADER_LINES = {
    "search",
    "apply now",
    "apply on company site",
    "job details",
    "job details navigation",
    "full job description",
    "job",
    "skip to main content",
}


def _compile_term_pattern(term: str) -> re.Pattern[str]:
    """Compiles a case-insensitive boundary-aware regex for a filter keyword or phrase."""
    cleaned = term.strip()
    escaped = re.escape(cleaned)
    escaped = re.sub(r"(\\\s)+", r"\\s+", escaped)
    prefix = r"(?<![a-z0-9])" if cleaned and cleaned[0].isalnum() else ""
    suffix = r"(?![a-z0-9])" if cleaned and cleaned[-1].isalnum() else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def term_matches(term: str, text: str) -> bool:
    """Checks whether `term` appears in `text` respecting alphanumeric token boundaries."""
    if not term or not term.strip() or not text:
        return False
    return bool(_compile_term_pattern(term).search(text))


def _strip_metadata_header(raw_text: str) -> list[str]:
    lines = []
    for line in (raw_text or "").splitlines():
        stripped = line.strip()
        if any(stripped.startswith(p) for p in METADATA_PREFIXES):
            continue
        lines.append(stripped)
    return lines


def extract_title_header(job: dict[str, Any]) -> str:
    """
    Extracts candidate job title / header lines for title_include and title_exclude matching.
    Uses explicit job['role'] when available, plus top header/heading lines from raw_text.
    """
    parts: list[str] = []
    explicit_role = (job.get("role") or "").strip()
    if explicit_role:
        parts.append(explicit_role)

    lines = _strip_metadata_header(job.get("raw_text") or "")
    non_empty = [ln for ln in lines if ln]

    for ln in non_empty[:15]:
        m = re.match(r"^(?:role|job\s*title|title|position)\s*:\s*(.+)$", ln, re.IGNORECASE)
        if m:
            parts.append(m.group(1).strip())

    # Include first meaningful line (often page <title>) and first markdown heading
    meaningful_seen = 0
    heading_added = False
    for ln in non_empty[:15]:
        clean_heading = re.sub(r"^#+\s*", "", ln).strip()
        if not clean_heading or clean_heading.lower() in BOILERPLATE_HEADER_LINES:
            continue
        if ln.startswith("#") and not heading_added:
            parts.append(clean_heading)
            heading_added = True
        elif meaningful_seen < 2 and len(clean_heading) <= 140:
            parts.append(clean_heading)
            meaningful_seen += 1

    if not parts and non_empty:
        parts.extend(non_empty[:2])

    return "\n".join(parts)


def extract_company_header(job: dict[str, Any]) -> str:
    """Extracts company candidate text from job['company'] and top header lines of raw_text."""
    parts: list[str] = []
    explicit_company = (job.get("company") or "").strip()
    if explicit_company:
        parts.append(explicit_company)

    lines = [ln for ln in _strip_metadata_header(job.get("raw_text") or "") if ln]
    for ln in lines[:15]:
        m = re.match(r"^company\s*:\s*(.+)$", ln, re.IGNORECASE)
        if m:
            parts.append(m.group(1).strip())
    if not parts:
        parts.extend(lines[:3])
    return "\n".join(parts)


_EXP_CONTEXT = r"(?:experience|exp\.?|work|industry|professional|progressive|hands-on|relevant|engineering|development|software)"

_EXP_PATTERNS = [
    # Range: "3-5 years of experience" -> conservative lower bound (3)
    re.compile(
        rf"\b(\d{{1,2}})\s*(?:-|–|—|to)\s*\d{{1,2}}\+?\s+years?(?!\s+of\s+age)\b[^\n.;]{{0,70}}?\b{_EXP_CONTEXT}\b",
        re.IGNORECASE,
    ),
    # Explicit minimum: "minimum 6 years", "at least 5+ years of experience"
    re.compile(
        r"\b(?:minimum(?:\s+of)?|min\.?|at\s+least)\s+(\d{1,2})\+?\s+years?(?!\s+of\s+age|\s+old)\b",
        re.IGNORECASE,
    ),
    # Plus notation tied to experience: "5+ years of professional experience"
    re.compile(
        rf"(?<![\d\-–—])\b(\d{{1,2}})\s*\+\s*years?(?!\s+of\s+age)\b[^\n.;]{{0,75}}?\b{_EXP_CONTEXT}\b",
        re.IGNORECASE,
    ),
    # Verb requirement: "Requires 5 years of software engineering experience"
    re.compile(
        rf"\b(?:requires?|requiring|must\s+have|possess|bring)\s+(?:at\s+least\s+|a\s+minimum\s+of\s+)?(\d{{1,2}})\+?\s+years?(?!\s+of\s+age)\b[^\n.;]{{0,75}}?\b{_EXP_CONTEXT}\b",
        re.IGNORECASE,
    ),
    # Labelled field: "Experience: 5+ years"
    re.compile(
        r"\b(?:experience|exp)\s*[:\-–]\s*(\d{1,2})\+?\s+years?\b",
        re.IGNORECASE,
    ),
]


def extract_min_years_required(raw_text: str) -> Optional[int]:
    """
    Conservatively parses explicit minimum years-of-experience requirements from job text.
    Uses lower bounds on ranges (e.g., '3-5 years' -> 3) and ignores implausible tenure (>20)
    typically caused by company-history blurbs ('50+ years of industry experience').
    """
    if not raw_text:
        return None

    # Pre-mask ranges like "3-5 years" when checking single-number patterns so "5 years" isn't misread
    range_spans: list[tuple[int, int]] = []
    candidates: list[int] = []

    range_pat = _EXP_PATTERNS[0]
    for m in range_pat.finditer(raw_text):
        yrs = int(m.group(1))
        if 0 < yrs <= 20:
            candidates.append(yrs)
            range_spans.append(m.span())

    def _overlaps_range(span: tuple[int, int]) -> bool:
        return any(not (span[1] <= rs[0] or span[0] >= rs[1]) for rs in range_spans)

    # Also skip any "X-Y years" span even without trailing context from single-number extraction
    generic_range_spans = [
        m.span()
        for m in re.finditer(r"\b\d{1,2}\s*(?:-|–|—|to)\s*\d{1,2}\+?\s+years?\b", raw_text, re.IGNORECASE)
    ]

    for pat in _EXP_PATTERNS[1:]:
        for m in pat.finditer(raw_text):
            sp = m.span()
            if _overlaps_range(sp) or any(not (sp[1] <= gr[0] or sp[0] >= gr[1]) for gr in generic_range_spans):
                continue
            yrs = int(m.group(1))
            if 0 < yrs <= 20:
                candidates.append(yrs)

    return max(candidates) if candidates else None


def _is_placeholder(val: Any) -> bool:
    return str(val or "").strip().lower() in _PLACEHOLDER_VALUES


def _resolve_job_country(job: dict[str, Any], body_text: str, known_countries: Iterable[str]) -> Optional[str]:
    """Resolves the job's target country from location/region fields or text."""
    loc_parts = [
        str(job.get("location") or "").strip(),
        str(job.get("region") or "").strip(),
    ]
    loc_text = "\n".join(p for p in loc_parts if p and p.lower() != "unknown")
    search_texts = [loc_text] if loc_text else []
    if body_text:
        search_texts.append(body_text[:1500])

    candidates = [c.strip().lower() for c in known_countries if c and not _is_placeholder(c)]
    for haystack in search_texts:
        if not haystack:
            continue
        for country in candidates:
            if term_matches(country, haystack):
                return country
            for alias in _COUNTRY_ALIASES.get(country, ()):
                if term_matches(alias, haystack):
                    return country
        for canonical, aliases in _COUNTRY_ALIASES.items():
            if any(term_matches(alias, haystack) for alias in aliases):
                return canonical
    return None


def _check_eligibility_knockout(
    job: dict[str, Any],
    body_text: str,
    candidate_profile: Optional[dict[str, Any]],
    knockout_phrases: Optional[Sequence[str]],
) -> Optional[str]:
    """
    Checks whether candidate_profile work_authorization triggers an eligibility knockout
    for any matched knockout phrase in body_text. Returns the matched phrase or None.
    """
    if not candidate_profile or not body_text:
        return None
    work_auth = candidate_profile.get("work_authorization")
    if not isinstance(work_auth, dict):
        return None

    raw_sponsorship = work_auth.get("requires_sponsorship_by_country") or {}
    sponsorship_map: dict[str, bool] = {}
    if isinstance(raw_sponsorship, dict):
        for k, v in raw_sponsorship.items():
            if isinstance(v, bool) and not _is_placeholder(k):
                sponsorship_map[str(k).strip().lower()] = v

    raw_auth = work_auth.get("authorized_countries") or []
    authorized_countries = {
        str(c).strip().lower()
        for c in raw_auth
        if isinstance(c, str) and not _is_placeholder(c)
    }

    if not sponsorship_map and not authorized_countries:
        return None

    phrases = [str(p).strip() for p in (knockout_phrases or DEFAULT_KNOCKOUT_PHRASES) if str(p).strip()]
    matched_phrases = [p for p in phrases if term_matches(p, body_text)]
    if not matched_phrases:
        return None

    known_countries = set(sponsorship_map.keys()) | authorized_countries
    resolved_country = _resolve_job_country(job, body_text, known_countries)

    never_auto = {
        str(x).strip().lower()
        for x in (candidate_profile.get("never_auto_fill") or [])
        if str(x).strip()
    }

    requires_sponsorship = False
    lacks_country_auth = False
    if resolved_country is not None:
        if resolved_country in sponsorship_map:
            requires_sponsorship = sponsorship_map[resolved_country]
        if authorized_countries and resolved_country not in authorized_countries:
            lacks_country_auth = True
    elif sponsorship_map and all(sponsorship_map.values()):
        requires_sponsorship = True

    for phrase in matched_phrases:
        low = phrase.lower()
        is_clearance = "clearance" in low
        is_citizen = "citizen" in low
        if is_clearance and ("clearance" in never_auto or "security clearance" in never_auto):
            return phrase
        if is_citizen and (lacks_country_auth or requires_sponsorship):
            return phrase
        if requires_sponsorship or lacks_country_auth:
            return phrase

    return None


def _has_unexempted_phd_requirement(body_text: str) -> bool:
    """Returns True if body_text explicitly requires a PhD without 'or master'/'or equivalent'."""
    if not body_text:
        return False
    for match in _PHD_REQUIRED_RE.finditer(body_text):
        start = max(0, match.start() - 40)
        end = min(len(body_text), match.end() + 80)
        window = body_text[start:end]
        if not _OR_EQUIV_RE.search(window):
            return True
    return False


def _extract_allowed_geo_terms(
    allowed_locations: Sequence[str],
    candidate_profile: Optional[dict[str, Any]],
) -> tuple[list[str], bool]:
    """
    Collects non-generic geographic terms from allowed_locations; when allowed_locations
    contains only generic remote tokens (e.g., ['Remote']), falls back to profile.yaml
    personal.country and work_authorization.authorized_countries.
    Returns (expanded_terms, allow_uppercase_us).
    """
    raw_terms: list[str] = []
    for loc in allowed_locations or ():
        cleaned = str(loc or "").strip()
        if cleaned and cleaned.lower() not in _GENERIC_REMOTE_TOKENS:
            raw_terms.append(cleaned)

    if not raw_terms and isinstance(candidate_profile, dict):
        personal = candidate_profile.get("personal") or {}
        if isinstance(personal, dict):
            country = str(personal.get("country") or "").strip()
            if country and not _is_placeholder(country):
                raw_terms.append(country)
        work_auth = candidate_profile.get("work_authorization") or {}
        if isinstance(work_auth, dict):
            for c in work_auth.get("authorized_countries") or ():
                cs = str(c or "").strip()
                if cs and not _is_placeholder(cs):
                    raw_terms.append(cs)

    expanded: list[str] = []
    seen: set[str] = set()
    allow_us_upper = False

    def _add(term: str) -> None:
        key = term.strip().lower()
        if key and key not in seen:
            seen.add(key)
            expanded.append(term.strip())

    for term in raw_terms:
        _add(term)
        low = term.lower()
        if low in ("us", "u.s.", "u.s.a.", "usa", "united states", "united states of america"):
            allow_us_upper = True
            for alias in _COUNTRY_ALIASES["united states"]:
                _add(alias)
        for canonical, aliases in _COUNTRY_ALIASES.items():
            if low == canonical or low in aliases:
                _add(canonical)
                if canonical == "united states":
                    allow_us_upper = True
                for alias in aliases:
                    if not alias.startswith("remote"):
                        _add(alias)
                break
        if any(c in seen for c in _NORTH_AMERICA_ALIAS_COUNTRIES):
            _add("north america")
            _add("americas")

    return expanded, allow_us_upper


def _geo_term_matches(text: str, geo_terms: Sequence[str], allow_us_upper: bool) -> bool:
    """Checks whether any allowed geographic term matches `text` cleanly."""
    if not text:
        return False
    if allow_us_upper and _US_UPPER_RE.search(text):
        return True
    return any(term_matches(term, text) for term in geo_terms)


def _extract_remote_location_qualifier(raw_loc: str, raw_wp: str) -> Optional[str]:
    """
    Extracts the geographic qualifier from remote postings such as
    'Remote - Indonesia', 'Remote (Brazil)', 'Remote, EMEA', or
    workplace_type=='remote' with location='Jakarta, Indonesia'.
    Returns None when the location is generic/unrestricted remote or non-remote.
    """
    loc = str(raw_loc or "").strip()
    wp = str(raw_wp or "").strip().lower()
    if not loc:
        return None
    if wp in ("onsite", "hybrid"):
        return None

    is_remote = wp == "remote" or bool(re.search(r"\bremote\b", loc, re.IGNORECASE))
    if not is_remote:
        return None

    stripped = re.sub(
        r"\b(?:100%\s*remote|fully\s+remote|work\s+from\s+home|remote|wfh|anywhere|global|worldwide|international|distributed|virtual|only)\b",
        " ",
        loc,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(r"^[\s\-–—,:;|/()\[\]]+|[\s\-–—,:;|/()\[\]]+$", "", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if len(stripped) < 2:
        return None
    if stripped.lower() in _GENERIC_REMOTE_TOKENS:
        return None
    return stripped


def _extract_residency_lock_clauses(body_text: str) -> list[str]:
    """Extracts explicit residency/market-lock clauses from body_text while ignoring casual office mentions."""
    if not body_text:
        return []
    clauses: list[str] = []
    for pat in _RESIDENCY_LOCK_PATTERNS:
        for match in pat.finditer(body_text):
            raw_clause = (match.group(1) or "").strip()
            # Trim at first true sentence boundary (preserving abbreviations like U.S. / U.K.)
            brk = _SENTENCE_BREAK_RE.search(raw_clause)
            if brk:
                raw_clause = raw_clause[: brk.start()].strip()
            raw_clause = raw_clause.strip(" \t\r\n.,;:-–—()")
            if len(raw_clause) < 2:
                continue
            if _NON_GEO_CLAUSE_RE.match(raw_clause):
                continue
            clauses.append(raw_clause)
    return clauses


def _check_geo_locked_remote(
    job: dict[str, Any],
    body_text: str,
    profile: dict[str, Any],
    candidate_profile: Optional[dict[str, Any]],
) -> Optional[str]:
    """
    Hard eligibility check rejecting geo-qualified remote locations (e.g. 'Remote - Indonesia')
    and explicit residency-lock clauses outside allowed_locations/authorized_countries or
    matching disallowed_locations.
    """
    allowed_locs = profile.get("allowed_locations") or []
    disallowed_locs = [str(x).strip() for x in (profile.get("disallowed_locations") or []) if str(x).strip()]
    allowed_geo, allow_us_upper = _extract_allowed_geo_terms(allowed_locs, candidate_profile)

    raw_loc = str(job.get("location") or "").strip()
    raw_wp = str(job.get("workplace_type") or "").strip().lower()
    if raw_loc.lower() == "unknown":
        raw_loc = ""

    # 1. Explicit disallowed_locations check on structured location (unless an allowed geo also matches)
    if disallowed_locs and raw_loc:
        if any(term_matches(d, raw_loc) for d in disallowed_locs) and not _geo_term_matches(
            raw_loc, allowed_geo, allow_us_upper
        ):
            return f"Rule reject: location '{raw_loc}' matched disallowed_locations"

    # 2. Geo-qualified remote location check (e.g., 'Remote - Indonesia', 'Remote (Brazil)', 'Remote, EMEA')
    qualifier = _extract_remote_location_qualifier(raw_loc, raw_wp)
    if qualifier:
        if disallowed_locs and any(term_matches(d, qualifier) for d in disallowed_locs):
            if not _geo_term_matches(qualifier, allowed_geo, allow_us_upper):
                return f"Rule reject: geo-locked remote location '{qualifier}' matched disallowed_locations"
        if allowed_geo and not _geo_term_matches(qualifier, allowed_geo, allow_us_upper):
            return f"Rule reject: geo-locked remote location '{qualifier}' did not match allowed_locations"

    # 3. Targeted body-text residency-lock clauses
    if body_text and (allowed_geo or disallowed_locs):
        for clause in _extract_residency_lock_clauses(body_text):
            if _geo_term_matches(clause, allowed_geo, allow_us_upper):
                continue
            if disallowed_locs and any(term_matches(d, clause) for d in disallowed_locs):
                snippet = clause[:60]
                return f"Rule reject: residency-locked clause ('{snippet}') matched disallowed_locations"
            if allowed_geo:
                snippet = clause[:60]
                return f"Rule reject: residency-locked clause ('{snippet}') did not match allowed_locations"

    return None


def evaluate_job(
    job: JobRecord,
    profile: dict[str, Any],
    *,
    parsed_resume: Optional[resume_parser.ParsedResume] = None,
    candidate_profile: Optional[dict[str, Any]] = None,
    knockout_phrases: Optional[Sequence[str]] = None,
) -> tuple[str, str]:
    """
    Evaluates a job dict against a single filter profile dict.
    Returns (status, fit_reason) where status is 'PREFILTER_PASSED' or 'REJECTED_RULES'.
    """
    raw_text = job.get("raw_text") or ""
    body_text = "\n".join(_strip_metadata_header(raw_text))
    title_header = extract_title_header(job)
    company_header = extract_company_header(job)

    # 1. Blocked companies (instant reject)
    for blocked in profile.get("blocked_companies", []):
        if term_matches(blocked, company_header):
            return ("REJECTED_RULES", f"Rule reject: company matched blocked company '{blocked}'")

    # Check preferred company flag (exempts soft keyword/location/BM25 checks, still enforces hard exclusions)
    matched_preferred: Optional[str] = None
    for pref in profile.get("preferred_companies", []):
        if term_matches(pref, company_header):
            matched_preferred = pref
            break

    # 2. Title exclusions (instant reject)
    for excl_title in profile.get("title_exclude", []):
        if term_matches(excl_title, title_header):
            return ("REJECTED_RULES", f"Rule reject: title matched excluded term '{excl_title}'")

    # 3. Title inclusions (if non-empty, must match at least one unless preferred company)
    title_includes = profile.get("title_include", [])
    if title_includes and not matched_preferred:
        if not any(term_matches(inc, title_header) for inc in title_includes):
            return ("REJECTED_RULES", "Rule reject: title did not match any title_include terms")

    # 4. Full-text excluded phrases (instant reject)
    for excl_kw in profile.get("keywords_exclude", []):
        if term_matches(excl_kw, body_text):
            return ("REJECTED_RULES", f"Rule reject: text matched excluded phrase '{excl_kw}'")

    # 4b. Eligibility knockout gate (sponsorship / citizenship / clearance)
    knockout_hit = _check_eligibility_knockout(
        job,
        body_text,
        candidate_profile=candidate_profile,
        knockout_phrases=knockout_phrases,
    )
    if knockout_hit:
        return ("REJECTED_RULES", f"Rule reject: eligibility knockout ({knockout_hit})")

    # 4b2. Geo-locked remote & residency-lock gate (hard eligibility check, not exempted by preferred_companies)
    geo_lock_reason = _check_geo_locked_remote(
        job,
        body_text,
        profile,
        candidate_profile=candidate_profile,
    )
    if geo_lock_reason:
        return ("REJECTED_RULES", geo_lock_reason)

    # 4c. Degree gate (PhD required when candidate highest degree is bachelor/master)
    if (
        profile.get("enforce_degree_match", True)
        and parsed_resume is not None
        and parsed_resume.highest_degree in ("bachelor", "master")
        and _has_unexempted_phd_requirement(body_text)
    ):
        return (
            "REJECTED_RULES",
            f"Rule reject: PhD required (candidate degree={parsed_resume.highest_degree})",
        )

    # 5. Experience years cap
    max_years = profile.get("max_years_experience")
    if max_years is not None:
        req_years = extract_min_years_required(body_text)
        if req_years is not None and req_years > max_years:
            return (
                "REJECTED_RULES",
                f"Rule reject: requires {req_years}+ years experience (max_years_experience={max_years})",
            )

    # 6. Minimum domain/tech keyword hits (soft rule: exempted for preferred_companies)
    min_kw = profile.get("min_keyword_matches", 0)
    keywords_any = profile.get("keywords_any") or []
    if not keywords_any and parsed_resume is not None and parsed_resume.skills:
        keywords_any = sorted(parsed_resume.skills)
    matched_kws = [kw for kw in keywords_any if term_matches(kw, body_text)]
    if min_kw > 0 and not matched_preferred:
        if len(matched_kws) < min_kw:
            return (
                "REJECTED_RULES",
                f"Rule reject: matched {len(matched_kws)}/{min_kw} required keywords_any terms",
            )

    # 7. Allowed locations (soft rule: empty = allow all; exempted for preferred_companies)
    allowed_locs = profile.get("allowed_locations", [])
    if allowed_locs and not matched_preferred:
        raw_loc = str(job.get("location") or "").strip()
        raw_wp = str(job.get("workplace_type") or "").strip().lower()
        has_loc = bool(raw_loc) and raw_loc.lower() != "unknown"
        has_wp = bool(raw_wp) and raw_wp != "unknown"
        if has_loc or has_wp:
            loc_haystack = f"{raw_loc if has_loc else ''}\n{raw_wp if has_wp else ''}"
            matched_loc = any(
                term_matches(loc, loc_haystack)
                for loc in allowed_locs
                if not (raw_wp == "onsite" and "remote" in str(loc).strip().lower())
            )
        else:
            matched_loc = any(term_matches(loc, body_text) for loc in allowed_locs)
        if not matched_loc:
            return ("REJECTED_RULES", "Rule reject: location did not match any allowed_locations")

    # 8. Resume-grounded BM25 + skill overlap gate (soft rule: exempted for preferred_companies)
    min_resume_score = profile.get("min_resume_match_score")
    resume_score: Optional[int] = None
    if parsed_resume is not None:
        resume_score = int(
            resume_parser.compute_resume_match_score(
                f"{title_header}\n{body_text}",
                parsed_resume,
            )
        )
        if (
            min_resume_score is not None
            and not matched_preferred
            and resume_score < int(min_resume_score)
        ):
            return (
                "REJECTED_RULES",
                f"Rule reject: resume match score {resume_score}/10 < {int(min_resume_score)}/10",
            )

    if matched_preferred:
        return (
            "PREFILTER_PASSED",
            f"Rule pass: preferred company '{matched_preferred}' ({len(matched_kws)} keyword hits)",
        )
    if resume_score is not None:
        return (
            "PREFILTER_PASSED",
            f"Rule pass: matched {len(matched_kws)} keyword(s), Resume match {resume_score}/10",
        )
    return ("PREFILTER_PASSED", f"Rule pass: matched {len(matched_kws)} keyword(s)")


def evaluate_job_dict(job_dict: dict[str, Any], profile_cfg: dict[str, Any]) -> tuple[bool, str]:
    """
    In-memory prefilter helper for job dicts (such as verify_ats_board sample_jobs).
    Returns (passed, reason) where passed is True iff evaluate_job returns 'PREFILTER_PASSED'.
    """
    status, reason = evaluate_job(job_dict, profile_cfg)
    return (status == "PREFILTER_PASSED", reason)


def merge_company_overrides(
    profile: dict[str, Any],
    overrides: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """
    Returns an in-memory copy of `profile` with SQLite company_overrides applied.
    SQLite overrides take precedence over filters.yaml on conflict without mutating filters.yaml.
    """
    merged = copy.deepcopy(profile)
    blocked = list(merged.get("blocked_companies") or [])
    preferred = list(merged.get("preferred_companies") or [])

    def _norm(name: Optional[str]) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        return db._normalize_company_name(raw) or raw.lower()

    for ov in overrides or ():
        rule = str(ov.get("rule") or "").strip().lower()
        if rule not in ("blocked", "preferred"):
            continue
        display = str(ov.get("company_display") or ov.get("company_normalized") or "").strip()
        norm_ov = str(ov.get("company_normalized") or "").strip().lower() or _norm(display)
        if not display or not norm_ov:
            continue

        if rule == "blocked":
            preferred = [c for c in preferred if _norm(c) != norm_ov]
            if not any(_norm(c) == norm_ov for c in blocked):
                blocked.append(display)
            if norm_ov != display.lower() and len(norm_ov) >= 2 and norm_ov not in {c.lower() for c in blocked}:
                blocked.append(norm_ov)
        else:
            blocked = [c for c in blocked if _norm(c) != norm_ov]
            if not any(_norm(c) == norm_ov for c in preferred):
                preferred.append(display)
            if norm_ov != display.lower() and len(norm_ov) >= 2 and norm_ov not in {c.lower() for c in preferred}:
                preferred.append(norm_ov)

    merged["blocked_companies"] = blocked
    merged["preferred_companies"] = preferred
    return merged


def load_effective_filter_profile(
    filters_path: Optional[Path | str] = None,
    *,
    profile_override: Optional[str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    include_db_overrides: bool = False,
) -> tuple[str, dict[str, Any]]:
    """
    Loads the active filter profile from filters.yaml (the single source of truth).
    SQLite company_overrides are ignored by default unless include_db_overrides=True.
    """
    profile_name, profile = config_loader.get_active_filter_profile(
        filters_path,
        profile_override=profile_override,
    )
    if include_db_overrides:
        resolved_db = Path(db_path)
        if resolved_db.exists():
            overrides = db.list_company_overrides(db_path=resolved_db)
            return profile_name, merge_company_overrides(profile, overrides)
    return profile_name, copy.deepcopy(profile)


def _load_optional_prefilter_context(
    *,
    resume_bank_dir: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
) -> tuple[Optional[resume_parser.ParsedResume], Optional[dict[str, Any]], Sequence[str]]:
    """Loads optional resume_bank/, profile.yaml, and settings.yaml knockout phrases."""
    resolved_bank = (
        Path(resume_bank_dir) if resume_bank_dir is not None else config_loader.get_default_resume_bank_dir()
    )
    parsed_resume: Optional[resume_parser.ParsedResume] = None
    if resolved_bank.is_dir():
        try:
            parsed_resume = resume_parser.parse_resume_bank(resolved_bank)
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional resume bank parse skipped: %s", exc)
            parsed_resume = None

    resolved_profile = (
        Path(profile_path) if profile_path is not None else config_loader.get_default_profile_path()
    )
    candidate_profile: Optional[dict[str, Any]] = None
    if resolved_profile.exists():
        try:
            candidate_profile = config_loader.load_profile(
                resolved_profile,
                resume_bank_dir=resolved_bank,
            )
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional candidate profile load skipped: %s", exc)
            candidate_profile = None

    resolved_settings = settings_path if settings_path is not None else apply_config_path
    knockout_phrases: Sequence[str] = DEFAULT_KNOCKOUT_PHRASES
    try:
        settings_cfg = config_loader.load_settings(resolved_settings, missing_ok=True)
        guard = settings_cfg.get("eligibility_guard") or {}
        phrases = [str(p).strip() for p in (guard.get("flag_knockout_phrases") or []) if str(p).strip()]
        if phrases:
            knockout_phrases = phrases
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        logger.debug("Optional settings knockout load skipped: %s", exc)

    return parsed_resume, candidate_profile, knockout_phrases


def run_prefilter(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    filters_path: Optional[Path | str] = None,
    profile_override: Optional[str] = None,
    recheck: bool = False,
    max_jobs: Optional[int] = None,
    include_db_overrides: bool = False,
    resume_bank_dir: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
) -> FilterResult:
    """
    Evaluates jobs in SQLite against the selected filter profile.
    Normal mode evaluates DISCOVERED jobs.
    --recheck mode re-evaluates DISCOVERED, REJECTED_RULES, and PREFILTER_PASSED jobs.
    """
    if max_jobs is not None:
        if isinstance(max_jobs, bool) or int(max_jobs) < 0:
            raise ValueError(f"max_jobs must be >= 0, got {max_jobs!r}.")
        max_jobs = int(max_jobs)

    profile_name, profile = load_effective_filter_profile(
        filters_path,
        profile_override=profile_override,
        db_path=db_path,
        include_db_overrides=include_db_overrides,
    )
    parsed_resume, candidate_profile, knockout_phrases = _load_optional_prefilter_context(
        resume_bank_dir=resume_bank_dir,
        profile_path=profile_path,
        apply_config_path=apply_config_path,
        settings_path=settings_path,
    )

    target_statuses = (
        ["DISCOVERED", "REJECTED_RULES", "PREFILTER_PASSED"] if recheck else ["DISCOVERED"]
    )
    jobs = db.fetch_jobs_by_status(target_statuses, db_path=db_path)
    if max_jobs is not None and max_jobs > 0:
        jobs = jobs[:max_jobs]

    summary = {
        "evaluated": 0,
        "passed": 0,
        "rejected": 0,
        "unchanged": 0,
    }

    reporter = ProgressReporter("Prefilter", len(jobs))
    if jobs:
        reporter.start(f"profile={profile_name}")

    for job in jobs:
        summary["evaluated"] += 1
        new_status, reason = evaluate_job(
            job,
            profile,
            parsed_resume=parsed_resume,
            candidate_profile=candidate_profile,
            knockout_phrases=knockout_phrases,
        )
        if new_status == "PREFILTER_PASSED":
            summary["passed"] += 1
        else:
            summary["rejected"] += 1

        raw_text = job.get("raw_text") or ""
        body_text = "\n".join(_strip_metadata_header(raw_text))
        title_header = extract_title_header(job)
        job_text = f"{title_header}\n{body_text}".strip()

        if parsed_resume is not None:
            resume_score = int(resume_parser.compute_resume_match_score(job_text, parsed_resume))
        else:
            resume_score = 1

        status_changed = job["status"] != new_status
        det_changed = (
            (job.get("deterministic_fit_reason") or "") != reason
            or job.get("resume_match_score") != resume_score
        )

        if status_changed:
            # Never overwrite LLM fit_reason/fit_score during deterministic prefilter/refilter.
            db.update_job_status(
                job["id"],
                new_status,
                note=f"[{profile_name}] {reason}",
                db_path=db_path,
            )
        if det_changed:
            db.update_deterministic_fit(
                job["id"],
                resume_score,
                reason,
                db_path=db_path,
            )

        pay_info = pay_extractor.extract_compensation(
            job_text,
            location=str(job.get("location") or ""),
        )
        if pay_info.get("pay_display") and pay_info.get("pay_display") != job.get("pay_display"):
            db.update_job_pay(job["id"], pay_info, db_path=db_path)

        if not status_changed and not det_changed:
            summary["unchanged"] += 1

        reporter.advance(
            1,
            detail=f"passed={summary['passed']} rejected={summary['rejected']}",
        )

    if jobs:
        reporter.finish(f"passed={summary['passed']} rejected={summary['rejected']}")
    try:
        db.record_action_run("prefilter", "completed", db_path=db_path)
    except sqlite3.Error as exc:
        logger.warning("Failed to record prefilter action run: %s", exc)
    return summary


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Deterministic Zero-Token Job Prefilter")
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    parser.add_argument("--filters-path", default=None, help="Path to user_data/config/filters.yaml")
    parser.add_argument("--settings-path", default=None, help="Path to user_data/config/settings.yaml")
    parser.add_argument(
        "--apply-config-path",
        default=None,
        help="Deprecated alias for --settings-path.",
    )
    parser.add_argument("--profile", default=None, help="Override active_profile in filters.yaml")
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="Re-evaluate DISCOVERED, REJECTED_RULES, and PREFILTER_PASSED jobs against current rules",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    stats = run_prefilter(
        db_path=args.db_path,
        filters_path=args.filters_path,
        profile_override=args.profile,
        recheck=args.recheck,
        settings_path=args.settings_path,
        apply_config_path=args.apply_config_path,
    )
    print(
        f"Prefilter complete | Evaluated: {stats['evaluated']} | "
        f"Passed: {stats['passed']} | Rejected: {stats['rejected']}"
    )


if __name__ == "__main__":
    main()
