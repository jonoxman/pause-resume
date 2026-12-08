"""Deterministic profile-to-form field mapper and safety guardrails."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable, Optional, Sequence

SENTINEL_VALUES = {"PAUSE_FOR_HUMAN", "FILL_ME"}
SKIPPED_INPUT_TYPES = {"submit", "button", "reset", "image", "hidden", "file"}

_PLACEHOLDER_OPTIONS = {
    "",
    "select",
    "select one",
    "select an option",
    "please select",
    "choose",
    "choose one",
    "none",
    "none selected",
    "-",
    "--",
    "---",
}

_DECLINE_SYNONYMS = {
    "decline to answer",
    "decline to self identify",
    "decline to state",
    "decline",
    "i decline",
    "prefer not to say",
    "prefer not to answer",
    "prefer not to disclose",
    "prefer not to respond",
    "prefer not to state",
    "i don t wish to answer",
    "i dont wish to answer",
    "i do not wish to answer",
    "i don t wish to disclose",
    "i dont wish to disclose",
    "i do not wish to disclose",
    "i don t wish to self identify",
    "i dont wish to self identify",
    "i do not wish to self identify",
    "do not wish to answer",
    "do not wish to disclose",
    "do not wish to self identify",
    "choose not to disclose",
    "choose not to answer",
    "choose not to self identify",
    "choose not to state",
    "rather not say",
    "i prefer not to say",
    "not disclosed",
}

_EEO_SYNONYM_GROUPS: list[set[str]] = [
    _DECLINE_SYNONYMS,
    {"male", "man"},
    {"female", "woman"},
    {"non binary", "nonbinary", "non conforming", "genderqueer"},
    {
        "no",
        "not a veteran",
        "not a protected veteran",
        "i am not a veteran",
        "i am not a protected veteran",
        "no i am not a protected veteran",
    },
    {
        "no",
        "no i do not have a disability",
        "no i don t have a disability",
        "no i dont have a disability",
        "i do not have a disability",
        "i don t have a disability",
        "no disability",
    },
    {
        "yes",
        "yes i have a disability",
        "i have a disability",
    },
]

_BOOLEAN_SYNONYM_GROUPS: list[set[str]] = [
    {"yes", "true", "y", "1"},
    {"no", "false", "n", "0"},
]

_DEGREE_SYNONYM_GROUPS: list[set[str]] = [
    {"bachelor", "bachelors", "bachelor s", "bachelor degree", "bachelors degree", "bachelor of science", "bachelor of arts", "bs", "b s", "ba", "b a", "bsc", "b sc", "b eng", "beng", "undergraduate"},
    {"master", "masters", "master s", "master degree", "masters degree", "master of science", "master of arts", "master of engineering", "ms", "m s", "ma", "m a", "msc", "m sc", "m eng", "meng", "graduate"},
    {"phd", "ph d", "doctorate", "doctoral", "doctor of philosophy", "dphil"},
    {"associate", "associates", "associate s", "associate degree", "associates degree", "as", "aa"},
    {"mba", "m b a", "master of business administration"},
    {"high school", "high school diploma", "ged", "secondary"},
]

_MONTH_NAMES: dict[int, tuple[str, str]] = {
    1: ("january", "jan"),
    2: ("february", "feb"),
    3: ("march", "mar"),
    4: ("april", "apr"),
    5: ("may", "may"),
    6: ("june", "jun"),
    7: ("july", "jul"),
    8: ("august", "aug"),
    9: ("september", "sep"),
    10: ("october", "oct"),
    11: ("november", "nov"),
    12: ("december", "dec"),
}

_COUNTRY_ALIASES: dict[str, str] = {
    "canada": "Canada",
    "can": "Canada",
    "united states": "United States",
    "united states of america": "United States",
    "us": "United States",
    "u s": "United States",
    "usa": "United States",
    "u s a": "United States",
    "united kingdom": "United Kingdom",
    "uk": "United Kingdom",
    "u k": "United Kingdom",
    "great britain": "United Kingdom",
    "britain": "United Kingdom",
    "england": "United Kingdom",
    "israel": "Israel",
    "germany": "Germany",
    "france": "France",
    "india": "India",
    "australia": "Australia",
    "ireland": "Ireland",
    "netherlands": "Netherlands",
    "singapore": "Singapore",
    "mexico": "Mexico",
    "brazil": "Brazil",
    "spain": "Spain",
    "italy": "Italy",
    "poland": "Poland",
    "japan": "Japan",
    "sweden": "Sweden",
    "switzerland": "Switzerland",
}

_COUNTRY_SEARCH_PATTERNS: list[tuple[str, str]] = [
    (r"\bunited states of america\b", "United States"),
    (r"\bunited states\b", "United States"),
    (r"\bu\.?\s*s\.?\s*a\.?\b", "United States"),
    (r"\bu\.?\s*s\.?\b", "United States"),
    (r"\bcanada\b", "Canada"),
    (r"\bunited kingdom\b", "United Kingdom"),
    (r"\bgreat britain\b", "United Kingdom"),
    (r"\bu\.?\s*k\.?\b", "United Kingdom"),
    (r"\bengland\b", "United Kingdom"),
    (r"\bisrael\b", "Israel"),
    (r"\bgermany\b", "Germany"),
    (r"\bfrance\b", "France"),
    (r"\bindia\b", "India"),
    (r"\baustralia\b", "Australia"),
    (r"\bireland\b", "Ireland"),
    (r"\bnetherlands\b", "Netherlands"),
    (r"\bsingapore\b", "Singapore"),
    (r"\bmexico\b", "Mexico"),
    (r"\bbrazil\b", "Brazil"),
    (r"\bspain\b", "Spain"),
    (r"\bitaly\b", "Italy"),
    (r"\bpoland\b", "Poland"),
    (r"\bjapan\b", "Japan"),
    (r"\bsweden\b", "Sweden"),
    (r"\bswitzerland\b", "Switzerland"),
]

_CA_PROVINCES = {
    "ab": "alberta",
    "bc": "british columbia",
    "mb": "manitoba",
    "nb": "new brunswick",
    "nl": "newfoundland and labrador",
    "ns": "nova scotia",
    "nt": "northwest territories",
    "nu": "nunavut",
    "on": "ontario",
    "pe": "prince edward island",
    "qc": "quebec",
    "sk": "saskatchewan",
    "yt": "yukon",
}

_US_STATES = {
    "al": "alabama",
    "ak": "alaska",
    "az": "arizona",
    "ar": "arkansas",
    "ca": "california",
    "co": "colorado",
    "ct": "connecticut",
    "de": "delaware",
    "dc": "district of columbia",
    "fl": "florida",
    "ga": "georgia",
    "hi": "hawaii",
    "id": "idaho",
    "il": "illinois",
    "in": "indiana",
    "ia": "iowa",
    "ks": "kansas",
    "ky": "kentucky",
    "la": "louisiana",
    "me": "maine",
    "md": "maryland",
    "ma": "massachusetts",
    "mi": "michigan",
    "mn": "minnesota",
    "ms": "mississippi",
    "mo": "missouri",
    "mt": "montana",
    "ne": "nebraska",
    "nv": "nevada",
    "nh": "new hampshire",
    "nj": "new jersey",
    "nm": "new mexico",
    "ny": "new york",
    "nc": "north carolina",
    "nd": "north dakota",
    "oh": "ohio",
    "ok": "oklahoma",
    "or": "oregon",
    "pa": "pennsylvania",
    "ri": "rhode island",
    "sc": "south carolina",
    "sd": "south dakota",
    "tn": "tennessee",
    "tx": "texas",
    "ut": "utah",
    "vt": "vermont",
    "va": "virginia",
    "wa": "washington",
    "wv": "west virginia",
    "wi": "wisconsin",
    "wy": "wyoming",
}

_CA_CITY_HINTS = {"toronto", "vancouver", "montreal", "ottawa", "waterloo", "calgary", "edmonton"}
_US_CITY_HINTS = {"san francisco", "new york", "nyc", "seattle", "austin", "boston", "chicago", "los angeles"}


@dataclass
class FieldSpec:
    """Normalized metadata for a single form control on an ATS page."""

    label: str = ""
    name: str = ""
    field_id: str = ""
    placeholder: str = ""
    input_type: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)


@dataclass
class FieldDecision:
    """Mapping outcome telling an ATS adapter whether to fill, pause, skip, or log."""

    action: str  # "FILL" | "PAUSE_FOR_HUMAN" | "UNANSWERED_CUSTOM" | "SKIP"
    value: Optional[str] = None
    reason: str = ""
    highlight_for_review: bool = False


def _normalize_text(text: str) -> str:
    """Lowercase text and collapse non-alphanumeric separators to single spaces."""
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _normalize_camel_text(text: str) -> str:
    """Split camelCase boundaries before normalizing separators to spaces."""
    if not text:
        return ""
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return _normalize_text(split)


def _has_phrase(haystack: str, phrase: str) -> bool:
    """Return True if normalized phrase appears on word boundaries in haystack."""
    norm_phrase = _normalize_text(phrase)
    if not haystack or not norm_phrase:
        return False
    return re.search(rf"\b{re.escape(norm_phrase)}\b", haystack) is not None


def _any_phrase(haystacks: list[str], phrases: tuple[str, ...]) -> bool:
    return any(_has_phrase(h, p) for h in haystacks for p in phrases)


def _is_sentinel(value: Any) -> Optional[str]:
    """Return uppercased sentinel token if value is PAUSE_FOR_HUMAN or FILL_ME."""
    if not isinstance(value, str):
        return None
    stripped = value.strip().upper()
    if stripped in SENTINEL_VALUES:
        return stripped
    return None


def _check_never_auto_fill(field_spec: FieldSpec, profile: dict[str, Any]) -> Optional[str]:
    """Return the matching never_auto_fill rule term if any attribute matches."""
    terms = profile.get("never_auto_fill") or []
    parts = [
        _normalize_text(field_spec.label),
        _normalize_text(field_spec.name),
        _normalize_text(field_spec.placeholder),
    ]
    haystacks = [p for p in parts if p]
    if not haystacks:
        return None
    for term in terms:
        if not isinstance(term, str):
            continue
        if any(_has_phrase(h, term) for h in haystacks):
            return term
    return None


def _canonical_country(name: str) -> Optional[str]:
    norm = _normalize_text(name)
    if not norm:
        return None
    if norm in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[norm]
    return name.strip()


def _extract_countries_from_text(text: str, *, allow_region_codes: bool = False) -> list[str]:
    """Extract ordered unique canonical country names found in text."""
    if not text:
        return []
    lowered = text.lower()
    found: list[str] = []

    for pattern, canonical in _COUNTRY_SEARCH_PATTERNS:
        if re.search(pattern, lowered) and canonical not in found:
            found.append(canonical)

    if found or not allow_region_codes:
        return found

    # Fall back to explicit city or province/state suffixes (e.g. "Toronto, ON", "Austin, TX")
    norm = _normalize_text(text)
    if any(_has_phrase(norm, city) for city in _CA_CITY_HINTS):
        found.append("Canada")
    if any(_has_phrase(norm, city) for city in _US_CITY_HINTS):
        if "United States" not in found:
            found.append("United States")

    if not found:
        tokens = [t.strip().lower() for t in re.split(r"[,;/|\-]+", text) if t.strip()]
        for tok in tokens:
            if tok in _CA_PROVINCES or tok in _CA_PROVINCES.values():
                if "Canada" not in found:
                    found.append("Canada")
            if tok in _US_STATES or tok in _US_STATES.values():
                if "United States" not in found:
                    found.append("United States")

    return found


def _resolve_target_country(
    field_spec: FieldSpec,
    job_location: Optional[str],
) -> tuple[Optional[str], bool]:
    """Resolve target country from label first, then job_location.

    Returns (country_name, is_ambiguous).
    """
    label_countries = _extract_countries_from_text(field_spec.label, allow_region_codes=False)
    if len(label_countries) > 1:
        return None, True
    if len(label_countries) == 1:
        return label_countries[0], False

    if job_location:
        loc_countries = _extract_countries_from_text(job_location, allow_region_codes=True)
        if len(loc_countries) > 1:
            return None, True
        if len(loc_countries) == 1:
            return loc_countries[0], False

    return None, False


def _parse_yes_no_value(raw: Any) -> Optional[str]:
    """Convert bool or Yes/No string to 'Yes'/'No'; preserve sentinels."""
    sentinel = _is_sentinel(raw)
    if sentinel:
        return sentinel
    if isinstance(raw, bool):
        return "Yes" if raw else "No"
    if isinstance(raw, str):
        norm = _normalize_text(raw)
        if norm in {"yes", "true", "y"}:
            return "Yes"
        if norm in {"no", "false", "n"}:
            return "No"
    return None


def match_option_index(
    target_text: str,
    candidate_labels: Sequence[str],
    candidate_values: Sequence[str] | None = None,
) -> Optional[int]:
    """Return the best matching option index for target_text, or None."""
    target_norm = _normalize_text(str(target_text or ""))
    if not target_norm:
        return None

    values = list(candidate_values) if candidate_values is not None else [""] * len(candidate_labels)

    # 1. Exact normalized match on label or value
    usable: list[tuple[int, str, str]] = []
    for idx, label in enumerate(candidate_labels):
        label_norm = _normalize_text(str(label or ""))
        val_norm = _normalize_text(str(values[idx] if idx < len(values) else ""))
        if label_norm == target_norm or (val_norm and val_norm == target_norm):
            return idx
        if label_norm not in _PLACEHOLDER_OPTIONS:
            usable.append((idx, label_norm, val_norm))

    if not usable:
        return None

    # 2. Country alias equivalence
    cand_country = _COUNTRY_ALIASES.get(target_norm)
    if cand_country:
        cand_country_norm = _normalize_text(cand_country)
        for idx, label_norm, val_norm in usable:
            opt_country = _COUNTRY_ALIASES.get(label_norm)
            if opt_country and _normalize_text(opt_country) == cand_country_norm:
                return idx
            if label_norm == cand_country_norm:
                return idx
            if val_norm:
                val_country = _COUNTRY_ALIASES.get(val_norm)
                if (val_country and _normalize_text(val_country) == cand_country_norm) or val_norm == cand_country_norm:
                    return idx

    # 3. Province / US State abbreviation equivalence
    state_full = _CA_PROVINCES.get(target_norm) or _US_STATES.get(target_norm)
    if state_full:
        for idx, label_norm, val_norm in usable:
            if (
                label_norm == state_full
                or label_norm == target_norm
                or val_norm == state_full
                or val_norm == target_norm
            ):
                return idx
    for abbr, full in {**_CA_PROVINCES, **_US_STATES}.items():
        if target_norm == full:
            for idx, label_norm, val_norm in usable:
                if label_norm == abbr or val_norm == abbr:
                    return idx

    # 4. Boolean / EEO / Degree synonym group matching
    for group in _BOOLEAN_SYNONYM_GROUPS + _EEO_SYNONYM_GROUPS + _DEGREE_SYNONYM_GROUPS:
        if target_norm in group:
            for idx, label_norm, val_norm in usable:
                if label_norm in group or (val_norm and val_norm in group):
                    return idx

    # 5. Yes / No option prefixes (e.g. "Yes, I am authorized...")
    if target_norm in {"yes", "no"}:
        for idx, label_norm, _val_norm in usable:
            if re.match(rf"^{target_norm}\b", label_norm):
                return idx

    # 6. Word-boundary inclusion for multi-character candidates (>= 3 chars; avoid "male" matching "female")
    if len(target_norm) >= 3:
        for idx, label_norm, _val_norm in usable:
            if _has_phrase(label_norm, target_norm) or (
                len(label_norm) >= 3 and _has_phrase(target_norm, label_norm)
            ):
                return idx

    return None


def _match_option(candidate: str, options: list[str]) -> Optional[str]:
    """Match candidate value to the best exact option string, or None."""
    idx = match_option_index(candidate, options)
    return options[idx] if idx is not None else None


def _finalize_decision(
    raw_value: Any,
    field_spec: FieldSpec,
    reason: str,
    *,
    highlight_for_review: bool = False,
    pause_on_unmatched_option: bool = False,
) -> FieldDecision:
    """Apply Rule 2 sentinel refusal, empty checks, and option alignment."""
    sentinel = _is_sentinel(raw_value)
    if sentinel:
        return FieldDecision(
            action="PAUSE_FOR_HUMAN",
            value=None,
            reason=f"Blocked sentinel value '{sentinel}' for {reason}",
        )

    if raw_value is None:
        if field_spec.required:
            return FieldDecision(
                action="UNANSWERED_CUSTOM",
                value=None,
                reason=f"Missing value for required field ({reason})",
            )
        return FieldDecision(
            action="SKIP",
            value=None,
            reason=f"Empty optional field ({reason})",
        )

    text_val = str(raw_value).strip()
    if not text_val:
        if field_spec.required:
            return FieldDecision(
                action="UNANSWERED_CUSTOM",
                value=None,
                reason=f"Empty value for required field ({reason})",
            )
        return FieldDecision(
            action="SKIP",
            value=None,
            reason=f"Empty optional field ({reason})",
        )

    if field_spec.options:
        matched = _match_option(text_val, field_spec.options)
        if matched is None:
            if pause_on_unmatched_option:
                return FieldDecision(
                    action="PAUSE_FOR_HUMAN",
                    value=None,
                    reason=f"No matching option for '{text_val}' ({reason})",
                )
            return FieldDecision(
                action="UNANSWERED_CUSTOM",
                value=None,
                reason=f"No matching option for '{text_val}' ({reason})",
            )
        text_val = matched

    return FieldDecision(
        action="FILL",
        value=text_val,
        reason=reason,
        highlight_for_review=highlight_for_review,
    )


def _split_full_name(full_name: Any) -> tuple[Any, Any]:
    """Split personal.full_name into (first_name, last_name) while preserving sentinels."""
    sentinel = _is_sentinel(full_name)
    if sentinel:
        return sentinel, sentinel
    if not isinstance(full_name, str) or not full_name.strip():
        return "", ""
    parts = full_name.strip().split()
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _parse_graduation_date(raw_date: Any) -> tuple[Any, Optional[int], Any]:
    """Return (year_str, month_int, full_str) or sentinel."""
    sentinel = _is_sentinel(raw_date)
    if sentinel:
        return sentinel, None, sentinel
    if not isinstance(raw_date, str) or not raw_date.strip():
        return "", None, ""
    cleaned = raw_date.strip()
    match = re.match(r"^(\d{4})(?:[-/](\d{1,2}))?", cleaned)
    if not match:
        return "", None, cleaned
    year_str = match.group(1)
    month_int = int(match.group(2)) if match.group(2) else None
    if month_int is not None and not (1 <= month_int <= 12):
        month_int = None
    return year_str, month_int, cleaned


def _resolve_graduation_month(month_int: Optional[int], field_spec: FieldSpec) -> FieldDecision:
    if month_int is None:
        return _finalize_decision(None, field_spec, "education.graduation_month")

    full_name, abbr = _MONTH_NAMES[month_int]
    candidates = [
        f"{month_int:02d}",
        str(month_int),
        full_name.capitalize(),
        abbr.capitalize(),
    ]
    if field_spec.options:
        for cand in candidates:
            matched = _match_option(cand, field_spec.options)
            if matched is not None:
                return FieldDecision(
                    action="FILL",
                    value=matched,
                    reason="Mapped from education[0].graduation_date month",
                )
        return FieldDecision(
            action="UNANSWERED_CUSTOM",
            value=None,
            reason="No matching graduation month option",
        )
    return FieldDecision(
        action="FILL",
        value=f"{month_int:02d}",
        reason="Mapped from education[0].graduation_date month",
    )


def _split_authorized_countries(raw_list: Any) -> tuple[list[str], bool]:
    """Split comma-separated country entries and report if any sentinel is present."""
    if not isinstance(raw_list, list):
        return [], False
    countries: list[str] = []
    has_sentinel = False
    for item in raw_list:
        if not isinstance(item, str):
            continue
        if _is_sentinel(item):
            has_sentinel = True
            continue
        for part in item.split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            if _is_sentinel(cleaned):
                has_sentinel = True
                continue
            canonical = _canonical_country(cleaned)
            if canonical and canonical not in countries:
                countries.append(canonical)
    return countries, has_sentinel


def _map_work_authorization(
    haystacks: list[str],
    field_spec: FieldSpec,
    profile: dict[str, Any],
    job_location: Optional[str],
) -> Optional[FieldDecision]:
    """Attempt deterministic mapping for work_authorization fields."""
    work_auth = profile.get("work_authorization") or {}

    if _any_phrase(haystacks, ("relocate", "relocation", "willing to relocate", "open to relocation")):
        raw_relocate = work_auth.get("willing_to_relocate")
        sentinel = _is_sentinel(raw_relocate)
        if sentinel:
            return FieldDecision("PAUSE_FOR_HUMAN", None, reason=f"Blocked sentinel '{sentinel}' for willing_to_relocate")
        yn = _parse_yes_no_value(raw_relocate)
        if yn is None:
            return FieldDecision("PAUSE_FOR_HUMAN", None, reason="Missing or invalid willing_to_relocate value")
        return _finalize_decision(
            yn,
            field_spec,
            "Mapped from work_authorization.willing_to_relocate",
            highlight_for_review=True,
            pause_on_unmatched_option=True,
        )

    if _any_phrase(
        haystacks,
        (
            "work mode",
            "preferred work mode",
            "work arrangement",
            "work setting",
            "workplace type",
            "work environment",
            "remote hybrid",
            "hybrid remote",
            "work preference",
        ),
    ):
        modes = work_auth.get("preferred_work_modes") or []
        for mode in modes:
            if _is_sentinel(mode):
                return FieldDecision("PAUSE_FOR_HUMAN", None, reason="Blocked sentinel in preferred_work_modes")
        cleaned_modes = [str(m).strip() for m in modes if isinstance(m, str) and m.strip()]
        if not cleaned_modes:
            return _finalize_decision(None, field_spec, "work_authorization.preferred_work_modes")
        if field_spec.options:
            for mode in cleaned_modes:
                matched = _match_option(mode, field_spec.options)
                if matched is not None:
                    return FieldDecision(
                        action="FILL",
                        value=matched,
                        reason="Mapped from work_authorization.preferred_work_modes",
                        highlight_for_review=True,
                    )
            return FieldDecision(
                action="PAUSE_FOR_HUMAN",
                value=None,
                reason=f"No matching work mode option for {cleaned_modes}",
            )
        return FieldDecision(
            action="FILL",
            value=", ".join(cleaned_modes),
            reason="Mapped from work_authorization.preferred_work_modes",
            highlight_for_review=True,
        )

    asks_sponsorship = _any_phrase(
        haystacks,
        ("sponsorship", "sponsor", "visa sponsorship", "require sponsorship", "work visa", "immigration sponsorship"),
    )
    asks_auth = _any_phrase(
        haystacks,
        (
            "authorized to work",
            "authorised to work",
            "work authorization",
            "work authorisation",
            "eligible to work",
            "eligibility to work",
            "legally authorized",
            "legally authorised",
            "legal right to work",
            "permitted to work",
            "work eligibility",
            "right to work",
        ),
    )

    if not asks_sponsorship and not asks_auth:
        return None

    target_country, is_ambiguous = _resolve_target_country(field_spec, job_location)
    if is_ambiguous or not target_country:
        return FieldDecision(
            action="PAUSE_FOR_HUMAN",
            value=None,
            reason="Target country for work authorization question is missing or ambiguous",
        )

    sponsorship_val: Optional[str] = None
    if asks_sponsorship:
        sponsorship_map = work_auth.get("requires_sponsorship_by_country") or {}
        matched_entry = None
        for key, val in sponsorship_map.items():
            if _canonical_country(str(key)) == target_country:
                matched_entry = val
                break
        if matched_entry is None:
            return FieldDecision(
                action="PAUSE_FOR_HUMAN",
                value=None,
                reason=f"Country '{target_country}' absent from requires_sponsorship_by_country",
            )
        parsed = _parse_yes_no_value(matched_entry)
        if parsed in SENTINEL_VALUES or parsed is None:
            return FieldDecision(
                action="PAUSE_FOR_HUMAN",
                value=None,
                reason=f"requires_sponsorship_by_country['{target_country}'] requires human review",
            )
        sponsorship_val = parsed

    auth_val: Optional[str] = None
    if asks_auth:
        auth_countries, has_sentinel = _split_authorized_countries(work_auth.get("authorized_countries"))
        if target_country in auth_countries:
            auth_val = "Yes"
        elif has_sentinel or not auth_countries:
            return FieldDecision(
                action="PAUSE_FOR_HUMAN",
                value=None,
                reason=f"authorized_countries requires human review for '{target_country}'",
            )
        else:
            auth_val = "No"

    if asks_auth and asks_sponsorship:
        # e.g. "Are you authorized to work without sponsorship?"
        if _any_phrase(haystacks, ("without sponsorship", "without visa sponsorship")):
            combined = "Yes" if (auth_val == "Yes" and sponsorship_val == "No") else "No"
            return _finalize_decision(
                combined,
                field_spec,
                f"Mapped work authorization without sponsorship for {target_country}",
                highlight_for_review=True,
                pause_on_unmatched_option=True,
            )
        return FieldDecision(
            action="PAUSE_FOR_HUMAN",
            value=None,
            reason="Combined authorization and sponsorship question requires human review",
        )

    if asks_sponsorship:
        return _finalize_decision(
            sponsorship_val,
            field_spec,
            f"Mapped requires_sponsorship_by_country for {target_country}",
            highlight_for_review=True,
            pause_on_unmatched_option=True,
        )

    return _finalize_decision(
        auth_val,
        field_spec,
        f"Mapped authorized_countries for {target_country}",
        highlight_for_review=True,
        pause_on_unmatched_option=True,
    )


def map_field(
    field_spec: FieldSpec,
    profile: dict[str, Any],
    reusable_answer_lookup: Optional[
        Callable[[str], Optional[str] | tuple[Optional[str], Optional[str]]]
    ] = None,
    job_location: Optional[str] = None,
) -> FieldDecision:
    """Map an ATS form field deterministically against candidate profile and safety guardrails."""
    # Rule 1: never_auto_fill check FIRST
    blocked_term = _check_never_auto_fill(field_spec, profile)
    if blocked_term is not None:
        return FieldDecision(
            action="PAUSE_FOR_HUMAN",
            value=None,
            reason=f"Blocked by never_auto_fill: {blocked_term}",
        )

    # Non-applicable control types
    input_type = (field_spec.input_type or "text").strip().lower()
    if input_type in SKIPPED_INPUT_TYPES:
        return FieldDecision(
            action="SKIP",
            value=None,
            reason=f"Skipped non-fillable input_type '{input_type}'",
        )

    raw_attrs = [field_spec.label, field_spec.name, field_spec.field_id, field_spec.placeholder]
    haystacks = []
    for attr in raw_attrs:
        norm = _normalize_text(attr)
        camel = _normalize_camel_text(attr)
        if norm:
            haystacks.append(norm)
        if camel and camel != norm:
            haystacks.append(camel)

    personal = profile.get("personal") or {}
    links = profile.get("links") or {}
    edu_list = profile.get("education") or []
    edu = edu_list[0] if edu_list and isinstance(edu_list[0], dict) else {}
    eeo = profile.get("eeo_defaults") or {}
    std_answers = profile.get("standard_answers") or {}

    # Work Authorization (only reached if NOT blocked by never_auto_fill)
    work_auth_decision = _map_work_authorization(haystacks, field_spec, profile, job_location)
    if work_auth_decision is not None:
        return work_auth_decision

    # Links (check before generic name/url patterns)
    if _any_phrase(haystacks, ("github", "github url", "github profile")):
        return _finalize_decision(links.get("github"), field_spec, "Mapped from links.github")

    if _any_phrase(haystacks, ("linkedin", "linkedin url", "linkedin profile")):
        return _finalize_decision(links.get("linkedin"), field_spec, "Mapped from links.linkedin")

    if _any_phrase(haystacks, ("portfolio", "portfolio url", "website", "personal website", "personal site")):
        portfolio_val = links.get("portfolio_url")
        if portfolio_val is None:
            portfolio_val = links.get("portfolio")
        return _finalize_decision(portfolio_val, field_spec, "Mapped from links.portfolio_url")

    # Education (check before generic name/location patterns)
    if _any_phrase(haystacks, ("school", "university", "college", "institution", "alma mater")):
        school_val = edu.get("institution") if "institution" in edu else edu.get("school")
        return _finalize_decision(school_val, field_spec, "Mapped from education[0].institution")

    if _any_phrase(haystacks, ("degree", "education level", "highest degree")):
        return _finalize_decision(edu.get("degree"), field_spec, "Mapped from education[0].degree")

    if _any_phrase(haystacks, ("discipline", "major", "field of study", "area of study", "concentration", "specialization")) or (
        _normalize_text(field_spec.label) == "field"
    ):
        return _finalize_decision(edu.get("field"), field_spec, "Mapped from education[0].field")

    if _any_phrase(haystacks, ("graduation month", "grad month", "end month")):
        _, month_int, raw_grad = _parse_graduation_date(edu.get("graduation_date"))
        sentinel = _is_sentinel(raw_grad)
        if sentinel:
            return FieldDecision("PAUSE_FOR_HUMAN", None, reason=f"Blocked sentinel '{sentinel}' for graduation_month")
        return _resolve_graduation_month(month_int, field_spec)

    if _any_phrase(haystacks, ("graduation year", "grad year", "year of graduation", "end year")):
        year_str, _, _ = _parse_graduation_date(edu.get("graduation_date"))
        return _finalize_decision(year_str, field_spec, "Mapped from education[0].graduation_date year")

    if _any_phrase(haystacks, ("graduation date", "expected graduation", "completion date")):
        _, _, full_grad = _parse_graduation_date(edu.get("graduation_date"))
        return _finalize_decision(full_grad, field_spec, "Mapped from education[0].graduation_date")

    # Personal fields
    first_name, last_name = _split_full_name(personal.get("full_name"))
    if _any_phrase(haystacks, ("first name", "firstname", "given name", "forename", "fname")):
        val = personal.get("first_name", first_name)
        return _finalize_decision(val, field_spec, "Mapped first_name from personal.full_name")

    if _any_phrase(haystacks, ("last name", "lastname", "family name", "surname", "lname")):
        val = personal.get("last_name", last_name)
        return _finalize_decision(val, field_spec, "Mapped last_name from personal.full_name")

    # Guard against "company name", "business name", "middle name", "reference name", etc.
    is_non_candidate_name = _any_phrase(
        haystacks,
        ("company", "business", "employer", "middle", "preferred", "manager", "supervisor", "reference", "emergency", "contact"),
    )
    if not is_non_candidate_name and (
        _any_phrase(haystacks, ("full name", "fullname", "your name", "candidate name", "applicant name", "legal name", "systemfield name"))
        or _normalize_text(field_spec.label) == "name"
        or _normalize_text(field_spec.name) in {"name", "full name", "fullname", "systemfield name"}
    ):
        return _finalize_decision(personal.get("full_name"), field_spec, "Mapped from personal.full_name")

    is_other_person_contact = _any_phrase(haystacks, ("manager", "supervisor", "reference", "emergency"))
    if not is_other_person_contact and _any_phrase(haystacks, ("email", "e mail", "email address", "systemfield email")):
        return _finalize_decision(personal.get("email"), field_spec, "Mapped from personal.email")

    if not is_other_person_contact and _any_phrase(haystacks, ("phone", "phone number", "telephone", "mobile", "cell")):
        return _finalize_decision(personal.get("phone"), field_spec, "Mapped from personal.phone")

    if _any_phrase(haystacks, ("postal code", "postal", "zip code", "zip", "postcode")):
        return _finalize_decision(personal.get("postal_code"), field_spec, "Mapped from personal.postal_code")

    if _any_phrase(haystacks, ("province", "state", "province state", "state province")):
        return _finalize_decision(personal.get("province_state"), field_spec, "Mapped from personal.province_state")

    if _any_phrase(haystacks, ("country", "country of residence")):
        return _finalize_decision(personal.get("country"), field_spec, "Mapped from personal.country")

    if _any_phrase(haystacks, ("city", "town", "municipality", "current city")):
        return _finalize_decision(personal.get("city"), field_spec, "Mapped from personal.city")

    if _any_phrase(haystacks, ("location", "current location", "where are you located")):
        city = personal.get("city", "")
        prov = personal.get("province_state", "")
        country = personal.get("country", "")
        for val in (city, prov):
            sentinel = _is_sentinel(val)
            if sentinel:
                return FieldDecision("PAUSE_FOR_HUMAN", None, reason=f"Blocked sentinel '{sentinel}' for personal.location")
        city_s = str(city).strip() if city is not None else ""
        prov_s = str(prov).strip() if prov is not None else ""
        country_s = str(country).strip() if country is not None else ""
        if not city_s:
            return _finalize_decision(None, field_spec, "personal.location")
        formatted = f"{city_s}, {prov_s}" if prov_s else city_s
        if field_spec.options:
            for cand in (formatted, f"{city_s}, {prov_s}, {country_s}".strip(", "), city_s):
                if cand and _match_option(cand, field_spec.options) is not None:
                    return _finalize_decision(cand, field_spec, "Mapped location from personal")
        return _finalize_decision(formatted, field_spec, "Mapped location from personal")

    # EEO Defaults
    if not _any_phrase(haystacks, ("sexual orientation",)) and _any_phrase(haystacks, ("gender", "gender identity", "sex")):
        return _finalize_decision(eeo.get("gender"), field_spec, "Mapped from eeo_defaults.gender")

    if _any_phrase(haystacks, ("race", "ethnicity", "race ethnicity", "ethnic", "racial", "hispanic", "latino")):
        return _finalize_decision(eeo.get("race_ethnicity"), field_spec, "Mapped from eeo_defaults.race_ethnicity")

    if _any_phrase(haystacks, ("veteran", "veteran status", "protected veteran")):
        return _finalize_decision(eeo.get("veteran_status"), field_spec, "Mapped from eeo_defaults.veteran_status")

    if _any_phrase(haystacks, ("disability", "disability status", "disabled", "handicap")):
        return _finalize_decision(eeo.get("disability_status"), field_spec, "Mapped from eeo_defaults.disability_status")

    # Standard answers
    if _any_phrase(haystacks, ("how did you hear", "referral source", "where did you hear", "how you heard")):
        return _finalize_decision(
            std_answers.get("how_did_you_hear"),
            field_spec,
            "Mapped from standard_answers.how_did_you_hear",
        )

    if _any_phrase(haystacks, ("additional information", "additional comments", "additional details", "anything else", "other information")):
        return _finalize_decision(
            std_answers.get("additional_information"),
            field_spec,
            "Mapped from standard_answers.additional_information",
        )

    # Reusable answer lookup from application_answers
    if reusable_answer_lookup is not None and field_spec.label.strip():
        raw_reusable = reusable_answer_lookup(field_spec.label)
        reusable_source: Optional[str] = None
        if isinstance(raw_reusable, tuple):
            reusable = raw_reusable[0] if len(raw_reusable) >= 1 else None
            reusable_source = raw_reusable[1] if len(raw_reusable) >= 2 else None
        else:
            reusable = raw_reusable

        if reusable is not None:
            sentinel = _is_sentinel(reusable)
            if sentinel:
                return FieldDecision(
                    action="PAUSE_FOR_HUMAN",
                    value=None,
                    reason=f"Blocked sentinel '{sentinel}' from reusable answer lookup",
                )
            if isinstance(reusable, str) and reusable.strip():
                highlight = reusable_source in ("Auto", "llm_draft")
                reason = (
                    f"Mapped from {reusable_source} answer (review before submit)"
                    if highlight
                    else "Mapped from reusable_answer_lookup"
                )
                return _finalize_decision(
                    reusable,
                    field_spec,
                    reason,
                    highlight_for_review=highlight,
                )

    return FieldDecision(
        action="UNANSWERED_CUSTOM",
        value=None,
        reason="Unrecognized custom question",
    )
