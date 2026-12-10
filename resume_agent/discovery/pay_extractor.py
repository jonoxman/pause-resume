"""Deterministic compensation / pay extractor and formatter."""

from __future__ import annotations

import re
from typing import Any, Optional

_EMPTY_RESULT: dict[str, Any] = {
    "pay_display": None,
    "pay_min": None,
    "pay_max": None,
    "pay_currency": None,
    "pay_period": None,
}

_CURRENCY_PREFIX_MAP: dict[str, str] = {
    "ca$": "CAD",
    "cad$": "CAD",
    "c$": "CAD",
    "cad": "CAD",
    "us$": "USD",
    "usd$": "USD",
    "usd": "USD",
    "au$": "AUD",
    "aud$": "AUD",
    "a$": "AUD",
    "aud": "AUD",
    "nz$": "NZD",
    "nzd": "NZD",
    "s$": "SGD",
    "sgd": "SGD",
    "gbp": "GBP",
    "£": "GBP",
    "eur": "EUR",
    "€": "EUR",
    "pen": "PEN",
    "s/": "PEN",
    "chf": "CHF",
    "inr": "INR",
    "₹": "INR",
    "jpy": "JPY",
    "¥": "JPY",
    "mxn": "MXN",
    "brl": "BRL",
    "r$": "BRL",
    "$": "$",  # resolved via location or trailing code, defaulting to USD
}

_CURRENCY_CODES = (
    "CAD",
    "USD",
    "GBP",
    "EUR",
    "AUD",
    "PEN",
    "NZD",
    "CHF",
    "INR",
    "JPY",
    "SGD",
    "MXN",
    "BRL",
)

_LOCATION_CURRENCY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:canada|toronto|vancouver|montreal|montr[eé]al|ottawa|calgary|edmonton|"
            r"waterloo|winnipeg|halifax|victoria|ontario|quebec|qu[eé]bec|british\s+columbia|"
            r"alberta|manitoba|saskatchewan|nova\s+scotia|ca-on|ca-bc|ca-qc|ca-ab)\b"
            r"|,\s*(?:ON|BC|QC|AB|MB|SK|NS|NB|NL|PE)\b",
            re.IGNORECASE,
        ),
        "CAD",
    ),
    (
        re.compile(
            r"\b(?:united\s+kingdom|u\.?k\.?|england|scotland|wales|london|manchester|"
            r"birmingham|edinburgh|bristol|cambridge,\s*uk|oxford,\s*uk)\b",
            re.IGNORECASE,
        ),
        "GBP",
    ),
    (
        re.compile(
            r"\b(?:germany|berlin|munich|m[uü]nchen|frankfurt|hamburg|france|paris|lyon|"
            r"spain|madrid|barcelona|netherlands|amsterdam|rotterdam|ireland|dublin|"
            r"italy|milan|rome|portugal|lisbon|belgium|brussels|austria|vienna|"
            r"finland|helsinki|estonia|eurozone|european\s+union)\b",
            re.IGNORECASE,
        ),
        "EUR",
    ),
    (
        re.compile(r"\b(?:peru|per[uú]|lima|arequipa)\b", re.IGNORECASE),
        "PEN",
    ),
    (
        re.compile(
            r"\b(?:australia|sydney|melbourne|brisbane|perth|adelaide|canberra)\b",
            re.IGNORECASE,
        ),
        "AUD",
    ),
    (
        re.compile(
            r"\b(?:united\s+states|u\.?s\.?a\.?|u\.s\.|new\s+york|san\s+francisco|"
            r"seattle|austin|boston|chicago|los\s+angeles|denver|atlanta|miami|"
            r"silicon\s+valley|bay\s+area|washington,?\s*d\.?c\.?)\b"
            r"|,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|"
            r"MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|"
            r"UT|VT|VA|WA|WV|WI|WY|DC)\b",
            re.IGNORECASE,
        ),
        "USD",
    ),
)

_NUM_PART = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d{1,2})?)\s*([kK])?"
_PREFIX_SYM = (
    r"(?:CA\$|CAD\$|C\$|US\$|USD\$|AU\$|AUD\$|A\$|NZ\$|S\$|R\$|S/|[$£€₹¥]|"
    r"(?:" + "|".join(_CURRENCY_CODES) + r")\b)"
)
_SUFFIX_CODE = r"(?:" + "|".join(_CURRENCY_CODES) + r")\b"
_PERIOD_UNIT = (
    r"(?:"
    r"hours?|hrs?|hr|hourly|"
    r"months?|mos?|mo|monthly|"
    r"years?|yrs?|yr|yearly|annually|annual|annum|p\.?a\.?"
    r")"
)

# Pattern 1: Prefix currency symbol/code + amount (optional range) + optional trailing currency + optional period
_COMP_PREFIX_RE = re.compile(
    rf"(?P<cur1>{_PREFIX_SYM})\s*{_NUM_PART}"
    rf"(?:\s*(?:-|–|—|to)\s*(?P<cur2>{_PREFIX_SYM})?\s*{_NUM_PART})?"
    rf"(?:\s*(?P<cur3>{_SUFFIX_CODE}))?"
    rf"(?:\s*(?:/|per\s+|a\s+|an\s+)?(?P<period>{_PERIOD_UNIT}))?",
    re.IGNORECASE,
)

# Pattern 2: Number (optional range) + explicit currency code + optional period (e.g. "60000 USD/year", "80000-120000 CAD/year")
_COMP_CODE_SUFFIX_RE = re.compile(
    rf"\b{_NUM_PART}"
    rf"(?:\s*(?:-|–|—|to)\s*{_NUM_PART})?"
    rf"\s*(?P<cur3>{_SUFFIX_CODE})"
    rf"(?:\s*(?:/|per\s+|a\s+|an\s+)?(?P<period>{_PERIOD_UNIT}))?",
    re.IGNORECASE,
)


def _infer_currency_from_location(location: str) -> Optional[str]:
    loc = str(location or "").strip()
    if not loc:
        return None
    for pat, code in _LOCATION_CURRENCY_RULES:
        if pat.search(loc):
            return code
    return None


def _normalize_currency(raw_cur: Optional[str], location: str) -> Optional[str]:
    cleaned = re.sub(r"\s+", "", str(raw_cur or "")).lower()
    if cleaned in _CURRENCY_PREFIX_MAP:
        mapped = _CURRENCY_PREFIX_MAP[cleaned]
        if mapped != "$":
            return mapped
        return _infer_currency_from_location(location) or "USD"
    return _infer_currency_from_location(location)


def _normalize_period(raw_period: Optional[str]) -> Optional[str]:
    p = str(raw_period or "").strip().lower().rstrip(".")
    if not p:
        return None
    if p.startswith(("hr", "hour")):
        return "hour"
    if p.startswith(("mo", "month")):
        return "month"
    if p.startswith(("yr", "year", "annu", "p.a", "pa")):
        return "year"
    return None


def _parse_amount(num_str: str, k_suffix: Optional[str]) -> float:
    val = float(num_str.replace(",", ""))
    if k_suffix and k_suffix.lower() == "k":
        val *= 1000.0
    return val


def _format_num(val: float) -> str:
    if val == int(val):
        return str(int(val))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _format_pay_display(
    pay_min: float,
    pay_max: float,
    currency: Optional[str],
    period: Optional[str],
) -> str:
    if pay_min == pay_max:
        amount_str = _format_num(pay_min)
    else:
        amount_str = f"{_format_num(pay_min)}-{_format_num(pay_max)}"

    suffix_parts: list[str] = []
    if currency:
        suffix_parts.append(currency)
    if period:
        if suffix_parts:
            return f"{amount_str} {currency}/{period}"
        return f"{amount_str}/{period}"
    if currency:
        return f"{amount_str} {currency}"
    return amount_str


def _is_plausible_compensation(
    pay_min: float,
    pay_max: float,
    period: Optional[str],
    has_k: bool,
    has_explicit_currency: bool,
) -> bool:
    if pay_min <= 0 or pay_max <= 0 or pay_min > pay_max:
        return False
    if period == "hour":
        return 5.0 <= pay_min <= 1000.0 and pay_max <= 1500.0
    if period == "month":
        return 500.0 <= pay_min <= 100000.0 and pay_max <= 150000.0
    if period == "year":
        return 10000.0 <= pay_min <= 2000000.0 and pay_max <= 3000000.0
    # No explicit period: require k-suffix or large annual-like figure with explicit currency
    if has_k:
        return 10000.0 <= pay_min <= 2000000.0 and pay_max <= 3000000.0
    if has_explicit_currency and pay_min >= 20000.0 and pay_max <= 2000000.0:
        return True
    return False


def _score_candidate(
    *,
    has_period: bool,
    has_range: bool,
    has_explicit_currency: bool,
    period: Optional[str],
) -> tuple[int, int, int, int]:
    return (
        1 if has_period else 0,
        1 if has_range else 0,
        1 if has_explicit_currency else 0,
        1 if period == "year" else 0,
    )


def extract_compensation(text: str, location: str = "") -> dict[str, Any]:
    """
    Extracts numeric pay amount/range, currency, and period from `text` (using `location`
    for currency fallback when only '$' or ambiguous symbol is present).

    Returns:
        {
            "pay_display": str | None,
            "pay_min": float | None,
            "pay_max": float | None,
            "pay_currency": str | None,
            "pay_period": "hour" | "month" | "year" | None,
        }
    """
    raw_text = str(text or "").strip()
    if not raw_text:
        return dict(_EMPTY_RESULT)

    best_score: Optional[tuple[int, int, int, int]] = None
    best_result: Optional[dict[str, Any]] = None

    def _consider(match: re.Match[str], has_prefix: bool) -> None:
        nonlocal best_score, best_result
        groups = match.groups()
        if has_prefix:
            cur1, n1, k1, cur2, n2, k2, cur3, raw_period = groups
            raw_cur = cur3 or cur1 or cur2
        else:
            n1, k1, n2, k2, cur3, raw_period = groups
            raw_cur = cur3

        has_k = bool(k1 or k2)
        val1 = _parse_amount(n1, k1)
        if n2 is not None:
            val2 = _parse_amount(n2, k2)
            # Handle "$80-120k" where first number omits 'k'
            if k2 and not k1 and val1 < 1000 and val2 >= 10000:
                val1 *= 1000.0
        else:
            val2 = val1

        pay_min = min(val1, val2)
        pay_max = max(val1, val2)
        period = _normalize_period(raw_period)

        has_explicit_currency = bool(raw_cur)
        if not _is_plausible_compensation(pay_min, pay_max, period, has_k, has_explicit_currency):
            return

        if period is None and (has_k or pay_min >= 20000.0):
            period = "year"

        currency = _normalize_currency(raw_cur, location)
        display = _format_pay_display(pay_min, pay_max, currency, period)
        score = _score_candidate(
            has_period=period is not None,
            has_range=n2 is not None,
            has_explicit_currency=has_explicit_currency,
            period=period,
        )
        if best_score is None or score > best_score:
            best_score = score
            best_result = {
                "pay_display": display,
                "pay_min": float(pay_min),
                "pay_max": float(pay_max),
                "pay_currency": currency,
                "pay_period": period,
            }

    for m in _COMP_PREFIX_RE.finditer(raw_text):
        _consider(m, has_prefix=True)
    for m in _COMP_CODE_SUFFIX_RE.finditer(raw_text):
        _consider(m, has_prefix=False)

    return best_result if best_result is not None else dict(_EMPTY_RESULT)
