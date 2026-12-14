"""Shared configuration validation primitives and schema validators."""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any, Optional

import yaml

from ..paths import TEMPLATES_DIR, USER_DATA_ENV_VAR


class ConfigValidationError(ValueError):
    """Raised when a YAML configuration file is missing required keys or has invalid types."""


def _is_int_not_bool(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_number_not_bool(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _require_bool(obj: Any, path_label: str) -> bool:
    if not isinstance(obj, bool):
        raise ConfigValidationError(f"{path_label}: expected bool, got {type(obj).__name__}.")
    return obj


def _require_dict(obj: Any, path_label: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ConfigValidationError(f"{path_label}: expected mapping/dict, got {type(obj).__name__}.")
    return obj


def _require_str(obj: Any, path_label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(obj, str):
        raise ConfigValidationError(f"{path_label}: expected string, got {type(obj).__name__}.")
    if not allow_empty and not obj.strip():
        raise ConfigValidationError(f"{path_label}: string must not be empty.")
    return obj


def _require_str_list(obj: Any, path_label: str, *, allow_empty_list: bool = True) -> list[str]:
    if not isinstance(obj, list):
        raise ConfigValidationError(f"{path_label}: expected list of strings, got {type(obj).__name__}.")
    if not allow_empty_list and len(obj) == 0:
        raise ConfigValidationError(f"{path_label}: list must contain at least one item.")
    for idx, item in enumerate(obj):
        if not isinstance(item, str) or not item.strip():
            raise ConfigValidationError(f"{path_label}[{idx}]: expected non-empty string, got {item!r}.")
    return obj


def _missing_config_message(resolved: Path, template_rel: Optional[str] = None) -> str:
    hint = ""
    if template_rel:
        template_path = TEMPLATES_DIR / template_rel
        hint = (
            f" Copy '{template_path}' to '{resolved}' (or set {USER_DATA_ENV_VAR} "
            "to your personal data folder) and customize it before running."
        )
    return f"Configuration file not found: {resolved}.{hint}"


def _load_yaml_file(path: Path | str, *, template_rel: Optional[str] = None) -> dict[str, Any]:
    resolved = Path(path)
    if not resolved.exists():
        raise ConfigValidationError(_missing_config_message(resolved, template_rel=template_rel))
    try:
        raw_text = resolved.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigValidationError(f"Invalid YAML syntax in {resolved}: {exc}") from exc
    return _require_dict(data, str(resolved))

def _validate_optional_str(val: Any, path_label: str) -> Optional[str]:
    if val is None:
        return None
    return _require_str(val, path_label).strip()

def _require_pos_int(val: Any, path_label: str) -> int:
    if not _is_int_not_bool(val) or val < 1:
        raise ConfigValidationError(
            f"{path_label}: expected positive integer (>= 1), got {val!r}."
        )
    return val


def _validate_optional_pos_int(val: Any, path_label: str) -> Optional[int]:
    if val is None:
        return None
    return _require_pos_int(val, path_label)


def _require_nonneg_int(val: Any, path_label: str) -> int:
    if not _is_int_not_bool(val) or val < 0:
        raise ConfigValidationError(
            f"{path_label}: expected non-negative integer (>= 0), got {val!r}."
        )
    return val


def _require_pos_number(val: Any, path_label: str) -> int | float:
    if not _is_number_not_bool(val) or val <= 0:
        raise ConfigValidationError(
            f"{path_label}: expected positive number (> 0), got {val!r}."
        )
    return val


def _validate_optional_pos_number(val: Any, path_label: str) -> Optional[int | float]:
    if val is None:
        return None
    return _require_pos_number(val, path_label)


def _validate_section_fields(
    raw_cfg: Any,
    path_label: str,
    specs: dict[str, tuple[Any, Any]],
) -> dict[str, Any]:
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))
    for key, (default_val, validator) in specs.items():
        if key in cfg:
            cfg[key] = validator(cfg[key], f"{path_label}.{key}")
        else:
            cfg[key] = copy.deepcopy(default_val)
    return cfg


from .filters import _validate_optional_unit_float, _validate_single_filter_profile, validate_filters_data
from .profile import _TEMPLATE_PROFILE_PLACEHOLDERS, _is_profile_placeholder, validate_profile_data
from .settings import (
    ALLOWED_DASHBOARD_HOSTS,
    DISALLOWED_CUSTOM_AI_ATS,
    _DEFAULT_DETECT_CLOSED_PHRASES,
    _DEFAULT_FLAG_KNOCKOUT_PHRASES,
    _OPERATIONS_SECTION_SPECS,
    _RUN_TIME_RE,
    _SETTINGS_LLM_SPECS,
    _SETTINGS_PIPELINE_SPECS,
    _looks_like_settings_dict,
    _validate_answer_drafting,
    _validate_browser_section,
    _validate_custom_site_assist,
    _validate_dashboard,
    _validate_eligibility_guard_section,
    _validate_max_resume_pages,
    _validate_pacing_section,
    _validate_run_time,
    _validate_safety_section,
    get_effective_max_resume_pages,
    validate_apply_data,
    validate_operations_data,
    validate_settings_data,
)
from .sources import (
    ALLOWED_BOARD_REGIONS,
    ALLOWED_DISCOVERY_ATS,
    DEFAULT_SEARCH_BACKENDS,
    _FORBIDDEN_SECRET_KEYS,
    _JSEARCH_DATE_POSTED,
    _default_api_aggregators,
    _default_public_feeds,
    _reject_literal_secret_keys,
    _validate_adzuna_query,
    _validate_api_aggregators,
    _validate_ats_board,
    _validate_blocked_board,
    _validate_board_harvesting,
    _validate_board_slug,
    _validate_jobspy_query,
    _validate_jsearch_query,
    _validate_proxies_list,
    _validate_public_feeds,
    _validate_sources_settings,
    validate_sources_data,
)
