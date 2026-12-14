"""Validation for profile.yaml configuration."""

from __future__ import annotations

from typing import Any

from . import (
    ConfigValidationError,
    _require_bool,
    _require_dict,
    _require_str,
    _require_str_list,
)

_TEMPLATE_PROFILE_PLACEHOLDERS = frozenset(
    {
        "jane doe",
        "jane.doe@example.com",
        "(555) 000-0000",
        "anytown",
        "https://github.com/username",
        "example university",
        "fill_me",
    }
)


def _is_profile_placeholder(val: Any) -> bool:
    if val is None:
        return True
    if not isinstance(val, str):
        return False
    cleaned = val.strip()
    if not cleaned:
        return True
    low = cleaned.lower()
    return low in _TEMPLATE_PROFILE_PLACEHOLDERS or "fill_me" in low


def validate_profile_data(data: Any, source_label: str = "profile.yaml") -> dict[str, Any]:
    """Validates candidate profile dictionary structure and field types."""
    root = _require_dict(data, source_label)

    required_sections = (
        "personal",
        "work_authorization",
        "eeo_defaults",
        "standard_answers",
        "never_auto_fill",
    )
    for sec in required_sections:
        if sec not in root:
            raise ConfigValidationError(f"{source_label}: missing required section '{sec}'.")

    personal = _require_dict(root["personal"], f"{source_label}.personal")
    for key in ("country", "postal_code"):
        if key not in personal:
            raise ConfigValidationError(f"{source_label}.personal: missing required key '{key}'.")
        _require_str(personal[key], f"{source_label}.personal.{key}")
    for key in ("full_name", "email", "phone", "city", "province_state"):
        if key not in personal or personal[key] is None:
            personal[key] = ""
        else:
            _require_str(personal[key], f"{source_label}.personal.{key}", allow_empty=True)

    if "links" not in root or root["links"] is None:
        links: dict[str, Any] = {}
        root["links"] = links
    else:
        links = _require_dict(root["links"], f"{source_label}.links")
    for key in ("github", "linkedin", "portfolio_url"):
        if key not in links or links[key] is None:
            links[key] = ""
        else:
            _require_str(links[key], f"{source_label}.links.{key}", allow_empty=True)

    if "education" not in root or root["education"] is None:
        root["education"] = []
    edu_list = root["education"]
    if not isinstance(edu_list, list):
        raise ConfigValidationError(f"{source_label}.education: expected list, got {type(edu_list).__name__}.")
    for idx, entry in enumerate(edu_list):
        entry_dict = _require_dict(entry, f"{source_label}.education[{idx}]")
        for key in ("institution", "degree"):
            if key not in entry_dict:
                raise ConfigValidationError(f"{source_label}.education[{idx}]: missing required key '{key}'.")
            _require_str(entry_dict[key], f"{source_label}.education[{idx}].{key}")
        for key in ("field", "graduation_date", "location"):
            if key not in entry_dict or entry_dict[key] is None:
                entry_dict[key] = ""
            else:
                _require_str(entry_dict[key], f"{source_label}.education[{idx}].{key}", allow_empty=True)

    work_auth = _require_dict(root["work_authorization"], f"{source_label}.work_authorization")
    for key in ("authorized_countries", "requires_sponsorship_by_country", "willing_to_relocate", "preferred_work_modes"):
        if key not in work_auth:
            raise ConfigValidationError(f"{source_label}.work_authorization: missing required key '{key}'.")
    _require_str_list(work_auth["authorized_countries"], f"{source_label}.work_authorization.authorized_countries")
    sponsorship_map = _require_dict(
        work_auth["requires_sponsorship_by_country"],
        f"{source_label}.work_authorization.requires_sponsorship_by_country",
    )
    for country, val in sponsorship_map.items():
        _require_str(country, f"{source_label}.work_authorization.requires_sponsorship_by_country.<key>")
        if not isinstance(val, (bool, str)):
            raise ConfigValidationError(
                f"{source_label}.work_authorization.requires_sponsorship_by_country.{country}: "
                f"expected bool or string, got {type(val).__name__}."
            )
    if not isinstance(work_auth["willing_to_relocate"], (bool, str)):
        raise ConfigValidationError(
            f"{source_label}.work_authorization.willing_to_relocate: "
            f"expected bool or string, got {type(work_auth['willing_to_relocate']).__name__}."
        )
    _require_str_list(work_auth["preferred_work_modes"], f"{source_label}.work_authorization.preferred_work_modes")

    eeo = _require_dict(root["eeo_defaults"], f"{source_label}.eeo_defaults")
    for key in ("gender", "race_ethnicity", "veteran_status", "disability_status"):
        if key not in eeo:
            raise ConfigValidationError(f"{source_label}.eeo_defaults: missing required key '{key}'.")
        _require_str(eeo[key], f"{source_label}.eeo_defaults.{key}")

    std_ans = _require_dict(root["standard_answers"], f"{source_label}.standard_answers")
    if not std_ans:
        raise ConfigValidationError(f"{source_label}.standard_answers: expected at least one entry.")
    for k, v in std_ans.items():
        _require_str(k, f"{source_label}.standard_answers.<key>")
        _require_str(v, f"{source_label}.standard_answers.{k}", allow_empty=True)

    _require_str_list(root["never_auto_fill"], f"{source_label}.never_auto_fill", allow_empty_list=False)
    return root
