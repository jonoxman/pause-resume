"""Configuration loading, validation, and path resolution package."""

from __future__ import annotations

from typing import Any

from .inheritance import (
    _merge_legacy_apply_and_operations,
    _merge_profile_with_resume_bank,
    _resolve_profile_bank_dir,
    get_active_filter_profile,
    load_apply,
    load_apply_config,
    load_filters,
    load_operations,
    load_operations_config,
    load_profile,
    load_raw_profile,
    load_settings,
    load_sources,
)
from .paths import (
    PROJECT_ROOT,
    TEMPLATES_DIR,
    USER_DATA_ENV_VAR,
    _DYNAMIC_DEFAULT_PATH_GETTERS,
    get_default_apply_path,
    get_default_filters_path,
    get_default_jobs_file,
    get_default_operations_path,
    get_default_profile_path,
    get_default_resume_bank_dir,
    get_default_settings_path,
    get_default_sources_path,
    get_user_config_dir,
    get_user_data_dir,
    resolve_project_path,
)
from .validators import (
    ALLOWED_BOARD_REGIONS,
    ALLOWED_DASHBOARD_HOSTS,
    ALLOWED_DISCOVERY_ATS,
    DEFAULT_SEARCH_BACKENDS,
    DISALLOWED_CUSTOM_AI_ATS,
    ConfigValidationError,
    _DEFAULT_DETECT_CLOSED_PHRASES,
    _DEFAULT_FLAG_KNOCKOUT_PHRASES,
    _FORBIDDEN_SECRET_KEYS,
    _JSEARCH_DATE_POSTED,
    _OPERATIONS_SECTION_SPECS,
    _RUN_TIME_RE,
    _SETTINGS_LLM_SPECS,
    _SETTINGS_PIPELINE_SPECS,
    _TEMPLATE_PROFILE_PLACEHOLDERS,
    _default_api_aggregators,
    _default_public_feeds,
    _is_int_not_bool,
    _is_number_not_bool,
    _is_profile_placeholder,
    _load_yaml_file,
    _looks_like_settings_dict,
    _missing_config_message,
    _reject_literal_secret_keys,
    _require_bool,
    _require_dict,
    _require_nonneg_int,
    _require_pos_int,
    _require_pos_number,
    _require_str,
    _require_str_list,
    _validate_adzuna_query,
    _validate_answer_drafting,
    _validate_api_aggregators,
    _validate_ats_board,
    _validate_blocked_board,
    _validate_board_harvesting,
    _validate_board_slug,
    _validate_browser_section,
    _validate_custom_site_assist,
    _validate_dashboard,
    _validate_eligibility_guard_section,
    _validate_jobspy_query,
    _validate_jsearch_query,
    _validate_max_resume_pages,
    _validate_optional_pos_int,
    _validate_optional_pos_number,
    _validate_optional_str,
    _validate_optional_unit_float,
    _validate_pacing_section,
    _validate_proxies_list,
    _validate_public_feeds,
    _validate_run_time,
    _validate_safety_section,
    _validate_section_fields,
    _validate_single_filter_profile,
    _validate_sources_settings,
    get_effective_max_resume_pages,
    validate_apply_data,
    validate_filters_data,
    validate_operations_data,
    validate_profile_data,
    validate_settings_data,
    validate_sources_data,
)


def __getattr__(name: str) -> Any:
    getter = _DYNAMIC_DEFAULT_PATH_GETTERS.get(name)
    if getter is not None:
        return getter()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_DYNAMIC_DEFAULT_PATH_GETTERS))
