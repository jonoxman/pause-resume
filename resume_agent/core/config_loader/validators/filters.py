"""Validation for filters.yaml configuration."""

from __future__ import annotations

from typing import Any, Optional

from . import (
    ConfigValidationError,
    _is_int_not_bool,
    _is_number_not_bool,
    _require_bool,
    _require_dict,
    _require_str,
    _require_str_list,
)

def _validate_single_filter_profile(profile: Any, path_label: str) -> dict[str, Any]:
    prof = _require_dict(profile, path_label)
    required_keys = (
        "target_role_summary",
        "title_include",
        "title_exclude",
        "keywords_any",
        "min_keyword_matches",
        "keywords_exclude",
        "max_years_experience",
        "allowed_locations",
        "blocked_companies",
        "preferred_companies",
        "min_llm_fit_score",
        "custom_llm_notes",
    )
    for key in required_keys:
        if key not in prof:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    _require_str(prof["target_role_summary"], f"{path_label}.target_role_summary")
    _require_str_list(prof["title_include"], f"{path_label}.title_include")
    _require_str_list(prof["title_exclude"], f"{path_label}.title_exclude")
    _require_str_list(prof["keywords_any"], f"{path_label}.keywords_any", allow_empty_list=True)

    min_kw = prof["min_keyword_matches"]
    if not _is_int_not_bool(min_kw) or min_kw < 0:
        raise ConfigValidationError(
            f"{path_label}.min_keyword_matches: expected integer >= 0, got {min_kw!r}."
        )

    _require_str_list(prof["keywords_exclude"], f"{path_label}.keywords_exclude")

    max_yrs = prof["max_years_experience"]
    if max_yrs is not None and (not _is_int_not_bool(max_yrs) or max_yrs < 0):
        raise ConfigValidationError(
            f"{path_label}.max_years_experience: expected integer >= 0 or null, got {max_yrs!r}."
        )

    _require_str_list(prof["allowed_locations"], f"{path_label}.allowed_locations")
    _require_str_list(prof["blocked_companies"], f"{path_label}.blocked_companies")
    _require_str_list(prof["preferred_companies"], f"{path_label}.preferred_companies")

    min_score = prof["min_llm_fit_score"]
    if not _is_int_not_bool(min_score) or not (1 <= min_score <= 10):
        raise ConfigValidationError(
            f"{path_label}.min_llm_fit_score: expected integer between 1 and 10, got {min_score!r}."
        )

    _require_str(prof["custom_llm_notes"], f"{path_label}.custom_llm_notes", allow_empty=True)

    optional_specs = {
        "min_resume_match_score": (None, _validate_optional_score_1_to_10),
        "enforce_degree_match": (True, _require_bool),
        "disallowed_locations": ([], lambda v, lbl: _require_str_list(v, lbl, allow_empty_list=True)),
    }
    for key, (default_val, validator) in optional_specs.items():
        if key in prof:
            prof[key] = validator(prof[key], f"{path_label}.{key}")
        else:
            prof[key] = default_val
    return prof


def _validate_optional_score_1_to_10(val: Any, path_label: str) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool):
        raise ConfigValidationError(
            f"{path_label}: expected integer between 1 and 10 or null, got {val!r}."
        )
    if isinstance(val, float) and 0.0 < val < 1.0:
        return max(1, min(10, round(val * 10)))
    if not _is_int_not_bool(val) or not (1 <= int(val) <= 10):
        raise ConfigValidationError(
            f"{path_label}: expected integer between 1 and 10 or null, got {val!r}."
        )
    return int(val)


# Backward-compatible alias for config_loader.__init__ / validators.__init__ re-exports.
_validate_optional_unit_float = _validate_optional_score_1_to_10


def validate_filters_data(data: Any, source_label: str = "filters.yaml") -> dict[str, Any]:
    """Validates filters.yaml structure and every named preset inside `profiles`."""
    root = _require_dict(data, source_label)
    if "active_profile" not in root:
        raise ConfigValidationError(f"{source_label}: missing required key 'active_profile'.")
    if "profiles" not in root:
        raise ConfigValidationError(f"{source_label}: missing required key 'profiles'.")

    active = _require_str(root["active_profile"], f"{source_label}.active_profile")
    profiles = _require_dict(root["profiles"], f"{source_label}.profiles")
    if not profiles:
        raise ConfigValidationError(f"{source_label}.profiles: must contain at least one preset.")

    for name, preset in profiles.items():
        _require_str(name, f"{source_label}.profiles.<key>")
        _validate_single_filter_profile(preset, f"{source_label}.profiles.{name}")

    if active not in profiles:
        raise ConfigValidationError(
            f"{source_label}: active_profile '{active}' not found in profiles ({list(profiles.keys())})."
        )
    return root
