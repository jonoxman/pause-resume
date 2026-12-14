import copy
import math
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
import yaml

from resume_agent import PROJECT_ROOT
USER_DATA_ENV_VAR = "RESUME_AGENT_USER_DIR"
TEMPLATES_DIR = PROJECT_ROOT / "templates"


def resolve_project_path(raw_path: Path | str, project_root: Path = PROJECT_ROOT) -> Path:
    """Resolves a relative path against project_root while preserving absolute paths."""
    candidate = Path(raw_path).expanduser()
    return candidate if candidate.is_absolute() else (Path(project_root) / candidate)


def get_user_data_dir() -> Path:
    """Returns the user data directory from RESUME_AGENT_USER_DIR or <repo>/user_data."""
    override = os.environ.get(USER_DATA_ENV_VAR, "").strip()
    if override:
        return resolve_project_path(override, PROJECT_ROOT)
    return PROJECT_ROOT / "user_data"


def get_user_config_dir() -> Path:
    """Returns the live user configuration directory inside user_data/."""
    return get_user_data_dir() / "config"


def get_default_resume_bank_dir() -> Path:
    return get_user_data_dir() / "resume_bank"


def get_default_jobs_file() -> Path:
    return get_user_data_dir() / "jobs.txt"


def get_default_profile_path() -> Path:
    return get_user_config_dir() / "profile.yaml"


def get_default_filters_path() -> Path:
    return get_user_config_dir() / "filters.yaml"


def get_default_sources_path() -> Path:
    return get_user_config_dir() / "sources.yaml"


def get_default_settings_path() -> Path:
    return get_user_config_dir() / "settings.yaml"


def get_default_apply_path() -> Path:
    return get_user_config_dir() / "apply.yaml"


def get_default_operations_path() -> Path:
    return get_user_config_dir() / "operations.yaml"


_DYNAMIC_DEFAULT_PATH_GETTERS: dict[str, Callable[[], Path]] = {
    "DEFAULT_USER_DATA_DIR": get_user_data_dir,
    "DEFAULT_RESUME_BANK_DIR": get_default_resume_bank_dir,
    "DEFAULT_JOBS_FILE": get_default_jobs_file,
    "DEFAULT_PROFILE_PATH": get_default_profile_path,
    "DEFAULT_FILTERS_PATH": get_default_filters_path,
    "DEFAULT_SOURCES_PATH": get_default_sources_path,
    "DEFAULT_SETTINGS_PATH": get_default_settings_path,
    "DEFAULT_APPLY_PATH": get_default_apply_path,
    "DEFAULT_OPERATIONS_PATH": get_default_operations_path,
}


def __getattr__(name: str) -> Any:
    getter = _DYNAMIC_DEFAULT_PATH_GETTERS.get(name)
    if getter is not None:
        return getter()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_DYNAMIC_DEFAULT_PATH_GETTERS))


_RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
ALLOWED_DISCOVERY_ATS = (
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
)
ALLOWED_BOARD_REGIONS = ("global", "eu")
DEFAULT_SEARCH_BACKENDS = ("yahoo", "duckduckgo", "brave", "startpage", "mojeek")
DISALLOWED_CUSTOM_AI_ATS = (
    "linkedin_easy_apply",
    "linkedin_external",
    "linkedin",
)
ALLOWED_DASHBOARD_HOSTS = ("127.0.0.1", "localhost")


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
        "min_resume_match_score": (None, _validate_optional_unit_float),
        "enforce_degree_match": (True, _require_bool),
        "disallowed_locations": ([], lambda v, lbl: _require_str_list(v, lbl, allow_empty_list=True)),
    }
    for key, (default_val, validator) in optional_specs.items():
        if key in prof:
            prof[key] = validator(prof[key], f"{path_label}.{key}")
        else:
            prof[key] = default_val
    return prof


def _validate_optional_unit_float(val: Any, path_label: str) -> Optional[float]:
    if val is None:
        return None
    if not _is_number_not_bool(val) or not (0.0 <= float(val) <= 1.0):
        raise ConfigValidationError(
            f"{path_label}: expected float between 0.0 and 1.0 or null, got {val!r}."
        )
    return float(val)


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


def _validate_sources_settings(settings_raw: Any, path_label: str) -> dict[str, Any]:
    settings = _require_dict(settings_raw, path_label)
    for key in ("request_timeout_sec", "ats_delay_sec", "resolve_aggregator_redirects", "max_job_age_days"):
        if key not in settings:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    timeout = settings["request_timeout_sec"]
    if not _is_number_not_bool(timeout) or timeout <= 0:
        raise ConfigValidationError(
            f"{path_label}.request_timeout_sec: expected positive number (> 0), got {timeout!r}."
        )

    delay = settings["ats_delay_sec"]
    if not _is_number_not_bool(delay) or delay < 0:
        raise ConfigValidationError(
            f"{path_label}.ats_delay_sec: expected non-negative number (>= 0), got {delay!r}."
        )

    _require_bool(settings["resolve_aggregator_redirects"], f"{path_label}.resolve_aggregator_redirects")

    max_age = settings["max_job_age_days"]
    if max_age is not None and (not _is_int_not_bool(max_age) or max_age <= 0):
        raise ConfigValidationError(
            f"{path_label}.max_job_age_days: expected positive integer (> 0) or null, got {max_age!r}."
        )

    if "ats_max_workers" in settings:
        workers = settings["ats_max_workers"]
        if not _is_int_not_bool(workers) or workers < 1:
            raise ConfigValidationError(
                f"{path_label}.ats_max_workers: expected positive integer (>= 1), got {workers!r}."
            )
    else:
        settings["ats_max_workers"] = 6

    if "prune_max_consecutive_errors" in settings:
        prune_errs = settings["prune_max_consecutive_errors"]
        if not _is_int_not_bool(prune_errs) or prune_errs < 1:
            raise ConfigValidationError(
                f"{path_label}.prune_max_consecutive_errors: expected positive integer (>= 1), got {prune_errs!r}."
            )
    else:
        settings["prune_max_consecutive_errors"] = 2

    if "prune_stale_days" in settings:
        stale_days = settings["prune_stale_days"]
        if stale_days is not None and (not _is_int_not_bool(stale_days) or stale_days < 1):
            raise ConfigValidationError(
                f"{path_label}.prune_stale_days: expected positive integer (>= 1) or null, got {stale_days!r}."
            )
    else:
        settings["prune_stale_days"] = 60

    if "workday_max_jobs" in settings:
        wd_max = settings["workday_max_jobs"]
        if not _is_int_not_bool(wd_max) or wd_max < 1:
            raise ConfigValidationError(
                f"{path_label}.workday_max_jobs: expected positive integer (>= 1), got {wd_max!r}."
            )
    else:
        settings["workday_max_jobs"] = 100

    return settings


def _validate_board_slug(slug: Any, ats: str, path_label: str) -> str:
    cleaned = _require_str(slug, f"{path_label}.slug")
    if ats == "workday":
        parts = cleaned.split("|")
        if len(parts) != 3 or any(not p.strip() or any(ch.isspace() for ch in p.strip()) for p in parts):
            raise ConfigValidationError(
                f"{path_label}.slug: Workday slug must be '{{tenant}}|{{instance}}|{{site}}', got {cleaned!r}."
            )
    return cleaned


def _validate_ats_board(entry: Any, path_label: str) -> dict[str, Any]:
    board = _require_dict(entry, path_label)
    for key in ("company", "ats", "slug"):
        if key not in board:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    _require_str(board["company"], f"{path_label}.company")
    ats = _require_str(board["ats"], f"{path_label}.ats")
    if ats not in ALLOWED_DISCOVERY_ATS:
        raise ConfigValidationError(
            f"{path_label}.ats: expected one of {ALLOWED_DISCOVERY_ATS}, got {ats!r}."
        )
    _validate_board_slug(board["slug"], ats, path_label)

    if "enabled" in board:
        _require_bool(board["enabled"], f"{path_label}.enabled")
    else:
        board["enabled"] = True

    if "pinned" in board:
        _require_bool(board["pinned"], f"{path_label}.pinned")
    else:
        board["pinned"] = True

    if "region" in board:
        region = _require_str(board["region"], f"{path_label}.region")
        if region not in ALLOWED_BOARD_REGIONS:
            raise ConfigValidationError(
                f"{path_label}.region: expected one of {ALLOWED_BOARD_REGIONS}, got {region!r}."
            )
    else:
        board["region"] = "global"

    return board


def _validate_proxies_list(raw_proxies: Any, path_label: str) -> list[str]:
    """Validates a proxy list of non-empty strings and strips surrounding whitespace."""
    items = _require_str_list(raw_proxies, path_label, allow_empty_list=True)
    return [item.strip() for item in items]


def _validate_jobspy_query(entry: Any, path_label: str) -> dict[str, Any]:
    query = _require_dict(entry, path_label)
    for key in ("name", "enabled", "sites", "search_term", "location", "is_remote", "results_wanted"):
        if key not in query:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    _require_str(query["name"], f"{path_label}.name")
    _require_bool(query["enabled"], f"{path_label}.enabled")
    _require_str_list(query["sites"], f"{path_label}.sites", allow_empty_list=False)
    _require_str(query["search_term"], f"{path_label}.search_term")
    _require_str(query["location"], f"{path_label}.location", allow_empty=True)

    if "country_indeed" in query and query["country_indeed"] is not None:
        _require_str(query["country_indeed"], f"{path_label}.country_indeed", allow_empty=True)

    _require_bool(query["is_remote"], f"{path_label}.is_remote")

    if "hours_old" in query and query["hours_old"] is not None:
        hours_old = query["hours_old"]
        if not _is_int_not_bool(hours_old) or hours_old <= 0:
            raise ConfigValidationError(
                f"{path_label}.hours_old: expected positive integer (> 0) or null, got {hours_old!r}."
            )

    results_wanted = query["results_wanted"]
    if not _is_int_not_bool(results_wanted) or results_wanted <= 0:
        raise ConfigValidationError(
            f"{path_label}.results_wanted: expected positive integer (> 0), got {results_wanted!r}."
        )

    if "linkedin_fetch_description" in query:
        _require_bool(query["linkedin_fetch_description"], f"{path_label}.linkedin_fetch_description")

    if "google_search_term" in query and query["google_search_term"] is not None:
        _require_str(query["google_search_term"], f"{path_label}.google_search_term")

    if "proxies" in query and query["proxies"] is not None:
        query["proxies"] = _validate_proxies_list(query["proxies"], f"{path_label}.proxies")

    if "linkedin_search_fallback" in query and query["linkedin_search_fallback"] is not None:
        _require_bool(query["linkedin_search_fallback"], f"{path_label}.linkedin_search_fallback")

    return query


def _validate_blocked_board(entry: Any, path_label: str) -> dict[str, Any]:
    """Validates a single blocked_boards entry with required ats/slug and optional region."""
    board = _require_dict(entry, path_label)
    for key in ("ats", "slug"):
        if key not in board:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    ats = _require_str(board["ats"], f"{path_label}.ats")
    if ats not in ALLOWED_DISCOVERY_ATS:
        raise ConfigValidationError(
            f"{path_label}.ats: expected one of {ALLOWED_DISCOVERY_ATS}, got {ats!r}."
        )
    _validate_board_slug(board["slug"], ats, path_label)

    if "region" in board:
        region = _require_str(board["region"], f"{path_label}.region")
        if region not in ALLOWED_BOARD_REGIONS:
            raise ConfigValidationError(
                f"{path_label}.region: expected one of {ALLOWED_BOARD_REGIONS}, got {region!r}."
            )

    return board


def _validate_board_harvesting(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates board_harvesting config and populates spec defaults for omitted sub-keys."""
    cfg = _require_dict(raw_cfg, path_label)

    bool_defaults = {
        "enabled": True,
        "harvest_from_db": True,
        "harvest_from_search": True,
        "require_prefilter_match_on_search": True,
    }
    for key, default_val in bool_defaults.items():
        if key in cfg:
            _require_bool(cfg[key], f"{path_label}.{key}")
        else:
            cfg[key] = default_val

    if "search_delay_sec" in cfg:
        delay = cfg["search_delay_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.search_delay_sec: expected non-negative number (>= 0), got {delay!r}."
            )
    else:
        cfg["search_delay_sec"] = 5

    for int_key, default_int in (("max_results_per_query", 25), ("max_new_boards_per_run", 40)):
        if int_key in cfg:
            val = cfg[int_key]
            if not _is_int_not_bool(val) or val <= 0:
                raise ConfigValidationError(
                    f"{path_label}.{int_key}: expected positive integer (> 0), got {val!r}."
                )
        else:
            cfg[int_key] = default_int

    if "search_backends" in cfg:
        raw_backends = _require_str_list(
            cfg["search_backends"],
            f"{path_label}.search_backends",
            allow_empty_list=False,
        )
        cfg["search_backends"] = [b.strip().lower() for b in raw_backends]
    else:
        cfg["search_backends"] = list(DEFAULT_SEARCH_BACKENDS)

    if "search_queries" in cfg:
        _require_str_list(cfg["search_queries"], f"{path_label}.search_queries", allow_empty_list=True)
    else:
        cfg["search_queries"] = []

    return cfg


_FORBIDDEN_SECRET_KEYS = (
    "api_key",
    "app_id",
    "app_key",
    "bearer_token",
    "token",
    "secret",
    "rapidapi_key",
)
_JSEARCH_DATE_POSTED = ("all", "today", "3days", "week", "month")


def _reject_literal_secret_keys(cfg: dict[str, Any], path_label: str) -> None:
    for bad_key in _FORBIDDEN_SECRET_KEYS:
        if bad_key in cfg and cfg[bad_key] not in (None, ""):
            raise ConfigValidationError(
                f"{path_label}.{bad_key}: literal credentials are prohibited in YAML; "
                "specify an environment variable name via the corresponding '*_env' key instead."
            )


def _default_public_feeds() -> dict[str, Any]:
    return {
        "enabled": False,
        "delay_between_requests_sec": 1.0,
        "himalayas": {
            "enabled": False,
            "queries": [],
            "country": "",
            "worldwide_only": False,
            "seniority": [],
            "limit": 50,
            "max_pages": 2,
            "api_key_env": "HIMALAYAS_API_KEY",
        },
        "remotive": {
            "enabled": False,
            "searches": [],
            "category": "",
            "limit": 100,
        },
        "jobicy": {
            "enabled": False,
            "tags": [],
            "geo": "",
            "industry": "",
            "count": 50,
        },
    }


def _validate_public_feeds(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates optional public_feeds section and populates defaults."""
    cfg = _require_dict(raw_cfg, path_label)
    defaults = _default_public_feeds()

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = True

    if "delay_between_requests_sec" in cfg:
        delay = cfg["delay_between_requests_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.delay_between_requests_sec: expected non-negative number (>= 0), got {delay!r}."
            )
        cfg["delay_between_requests_sec"] = float(delay)
    else:
        cfg["delay_between_requests_sec"] = defaults["delay_between_requests_sec"]

    # Himalayas
    if "himalayas" in cfg and cfg["himalayas"] is not None:
        h_cfg = _require_dict(cfg["himalayas"], f"{path_label}.himalayas")
        _reject_literal_secret_keys(h_cfg, f"{path_label}.himalayas")
        if "enabled" in h_cfg:
            _require_bool(h_cfg["enabled"], f"{path_label}.himalayas.enabled")
        else:
            h_cfg["enabled"] = True
        if "queries" in h_cfg and h_cfg["queries"] is not None:
            h_cfg["queries"] = [
                s.strip()
                for s in _require_str_list(h_cfg["queries"], f"{path_label}.himalayas.queries", allow_empty_list=True)
            ]
        else:
            h_cfg["queries"] = []
        if "country" in h_cfg and h_cfg["country"] is not None:
            h_cfg["country"] = _require_str(
                h_cfg["country"], f"{path_label}.himalayas.country", allow_empty=True
            ).strip()
        else:
            h_cfg["country"] = ""
        if "worldwide_only" in h_cfg:
            _require_bool(h_cfg["worldwide_only"], f"{path_label}.himalayas.worldwide_only")
        else:
            h_cfg["worldwide_only"] = False
        if "seniority" in h_cfg and h_cfg["seniority"] is not None:
            if isinstance(h_cfg["seniority"], str):
                cleaned_sen = h_cfg["seniority"].strip()
                h_cfg["seniority"] = [cleaned_sen] if cleaned_sen else []
            else:
                h_cfg["seniority"] = [
                    s.strip()
                    for s in _require_str_list(
                        h_cfg["seniority"], f"{path_label}.himalayas.seniority", allow_empty_list=True
                    )
                ]
        else:
            h_cfg["seniority"] = []
        if "limit" in h_cfg:
            lim = h_cfg["limit"]
            if not _is_int_not_bool(lim) or lim <= 0:
                raise ConfigValidationError(
                    f"{path_label}.himalayas.limit: expected positive integer (> 0), got {lim!r}."
                )
        else:
            h_cfg["limit"] = 50
        if "max_pages" in h_cfg:
            mp = h_cfg["max_pages"]
            if not _is_int_not_bool(mp) or mp < 1:
                raise ConfigValidationError(
                    f"{path_label}.himalayas.max_pages: expected integer >= 1, got {mp!r}."
                )
        else:
            h_cfg["max_pages"] = 2
        if "api_key_env" in h_cfg and h_cfg["api_key_env"] is not None:
            h_cfg["api_key_env"] = _require_str(
                h_cfg["api_key_env"], f"{path_label}.himalayas.api_key_env"
            ).strip()
        else:
            h_cfg["api_key_env"] = "HIMALAYAS_API_KEY"
        cfg["himalayas"] = h_cfg
    else:
        cfg["himalayas"] = defaults["himalayas"]

    # Remotive
    if "remotive" in cfg and cfg["remotive"] is not None:
        r_cfg = _require_dict(cfg["remotive"], f"{path_label}.remotive")
        if "enabled" in r_cfg:
            _require_bool(r_cfg["enabled"], f"{path_label}.remotive.enabled")
        else:
            r_cfg["enabled"] = True
        if "searches" in r_cfg and r_cfg["searches"] is not None:
            r_cfg["searches"] = [
                s.strip()
                for s in _require_str_list(r_cfg["searches"], f"{path_label}.remotive.searches", allow_empty_list=True)
            ]
        else:
            r_cfg["searches"] = []
        if "category" in r_cfg and r_cfg["category"] is not None:
            r_cfg["category"] = _require_str(
                r_cfg["category"], f"{path_label}.remotive.category", allow_empty=True
            ).strip()
        else:
            r_cfg["category"] = ""
        if "limit" in r_cfg and r_cfg["limit"] is not None:
            lim = r_cfg["limit"]
            if not _is_int_not_bool(lim) or lim <= 0:
                raise ConfigValidationError(
                    f"{path_label}.remotive.limit: expected positive integer (> 0) or null, got {lim!r}."
                )
        else:
            r_cfg["limit"] = 100
        cfg["remotive"] = r_cfg
    else:
        cfg["remotive"] = defaults["remotive"]

    # Jobicy
    if "jobicy" in cfg and cfg["jobicy"] is not None:
        j_cfg = _require_dict(cfg["jobicy"], f"{path_label}.jobicy")
        if "enabled" in j_cfg:
            _require_bool(j_cfg["enabled"], f"{path_label}.jobicy.enabled")
        else:
            j_cfg["enabled"] = True
        if "tags" in j_cfg and j_cfg["tags"] is not None:
            j_cfg["tags"] = [
                s.strip()
                for s in _require_str_list(j_cfg["tags"], f"{path_label}.jobicy.tags", allow_empty_list=True)
            ]
        else:
            j_cfg["tags"] = []
        if "geo" in j_cfg and j_cfg["geo"] is not None:
            j_cfg["geo"] = _require_str(j_cfg["geo"], f"{path_label}.jobicy.geo", allow_empty=True).strip()
        else:
            j_cfg["geo"] = ""
        if "industry" in j_cfg and j_cfg["industry"] is not None:
            j_cfg["industry"] = _require_str(
                j_cfg["industry"], f"{path_label}.jobicy.industry", allow_empty=True
            ).strip()
        else:
            j_cfg["industry"] = ""
        if "count" in j_cfg:
            cnt = j_cfg["count"]
            if not _is_int_not_bool(cnt) or not (1 <= cnt <= 100):
                raise ConfigValidationError(
                    f"{path_label}.jobicy.count: expected integer between 1 and 100, got {cnt!r}."
                )
        else:
            j_cfg["count"] = 50
        cfg["jobicy"] = j_cfg
    else:
        cfg["jobicy"] = defaults["jobicy"]

    return cfg


def _default_api_aggregators() -> dict[str, Any]:
    return {
        "enabled": False,
        "delay_between_requests_sec": 1.0,
        "adzuna": {
            "enabled": False,
            "app_id_env": "ADZUNA_APP_ID",
            "app_key_env": "ADZUNA_APP_KEY",
            "queries": [],
        },
        "jsearch": {
            "enabled": False,
            "api_key_env": "JSEARCH_API_KEY",
            "queries": [],
        },
    }


def _validate_adzuna_query(entry: Any, path_label: str) -> dict[str, Any]:
    q = _require_dict(entry, path_label)
    for req_key in ("name", "country", "what"):
        if req_key not in q:
            raise ConfigValidationError(f"{path_label}: missing required key '{req_key}'.")
    q["name"] = _require_str(q["name"], f"{path_label}.name").strip()
    q["country"] = _require_str(q["country"], f"{path_label}.country").strip().lower()
    q["what"] = _require_str(q["what"], f"{path_label}.what").strip()

    if "enabled" in q:
        _require_bool(q["enabled"], f"{path_label}.enabled")
    else:
        q["enabled"] = True

    if "where" in q and q["where"] is not None:
        q["where"] = _require_str(q["where"], f"{path_label}.where", allow_empty=True).strip()
    else:
        q["where"] = ""

    if "max_days_old" in q and q["max_days_old"] is not None:
        mdo = q["max_days_old"]
        if not _is_int_not_bool(mdo) or mdo <= 0:
            raise ConfigValidationError(
                f"{path_label}.max_days_old: expected positive integer (> 0) or null, got {mdo!r}."
            )
    else:
        q["max_days_old"] = None

    if "results_per_page" in q:
        rpp = q["results_per_page"]
        if not _is_int_not_bool(rpp) or not (1 <= rpp <= 50):
            raise ConfigValidationError(
                f"{path_label}.results_per_page: expected integer between 1 and 50, got {rpp!r}."
            )
    else:
        q["results_per_page"] = 50

    if "max_pages" in q:
        mp = q["max_pages"]
        if not _is_int_not_bool(mp) or mp < 1:
            raise ConfigValidationError(
                f"{path_label}.max_pages: expected integer >= 1, got {mp!r}."
            )
    else:
        q["max_pages"] = 1

    return q


def _validate_jsearch_query(entry: Any, path_label: str) -> dict[str, Any]:
    q = _require_dict(entry, path_label)
    for req_key in ("name", "query"):
        if req_key not in q:
            raise ConfigValidationError(f"{path_label}: missing required key '{req_key}'.")
    q["name"] = _require_str(q["name"], f"{path_label}.name").strip()
    q["query"] = _require_str(q["query"], f"{path_label}.query").strip()

    if "enabled" in q:
        _require_bool(q["enabled"], f"{path_label}.enabled")
    else:
        q["enabled"] = True

    if "date_posted" in q and q["date_posted"] is not None:
        dp = _require_str(q["date_posted"], f"{path_label}.date_posted").strip().lower()
        if dp not in _JSEARCH_DATE_POSTED:
            raise ConfigValidationError(
                f"{path_label}.date_posted: expected one of {_JSEARCH_DATE_POSTED}, got {dp!r}."
            )
        q["date_posted"] = dp
    else:
        q["date_posted"] = "week"

    if "remote_jobs_only" in q:
        _require_bool(q["remote_jobs_only"], f"{path_label}.remote_jobs_only")
    else:
        q["remote_jobs_only"] = False

    if "num_pages" in q:
        np = q["num_pages"]
        if not _is_int_not_bool(np) or np < 1:
            raise ConfigValidationError(
                f"{path_label}.num_pages: expected integer >= 1, got {np!r}."
            )
    else:
        q["num_pages"] = 1

    return q


def _validate_api_aggregators(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates optional api_aggregators section; credentials must be env var names only."""
    cfg = _require_dict(raw_cfg, path_label)
    defaults = _default_api_aggregators()

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = False

    if "delay_between_requests_sec" in cfg:
        delay = cfg["delay_between_requests_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.delay_between_requests_sec: expected non-negative number (>= 0), got {delay!r}."
            )
        cfg["delay_between_requests_sec"] = float(delay)
    else:
        cfg["delay_between_requests_sec"] = defaults["delay_between_requests_sec"]

    if "adzuna" in cfg and cfg["adzuna"] is not None:
        az = _require_dict(cfg["adzuna"], f"{path_label}.adzuna")
        _reject_literal_secret_keys(az, f"{path_label}.adzuna")
        if "enabled" in az:
            _require_bool(az["enabled"], f"{path_label}.adzuna.enabled")
        else:
            az["enabled"] = False
        if "app_id_env" in az and az["app_id_env"] is not None:
            az["app_id_env"] = _require_str(az["app_id_env"], f"{path_label}.adzuna.app_id_env").strip()
        else:
            az["app_id_env"] = "ADZUNA_APP_ID"
        if "app_key_env" in az and az["app_key_env"] is not None:
            az["app_key_env"] = _require_str(az["app_key_env"], f"{path_label}.adzuna.app_key_env").strip()
        else:
            az["app_key_env"] = "ADZUNA_APP_KEY"
        if "queries" in az and az["queries"] is not None:
            if not isinstance(az["queries"], list):
                raise ConfigValidationError(
                    f"{path_label}.adzuna.queries: expected list, got {type(az['queries']).__name__}."
                )
            az["queries"] = [
                _validate_adzuna_query(item, f"{path_label}.adzuna.queries[{idx}]")
                for idx, item in enumerate(az["queries"])
            ]
        else:
            az["queries"] = []
        cfg["adzuna"] = az
    else:
        cfg["adzuna"] = defaults["adzuna"]

    if "jsearch" in cfg and cfg["jsearch"] is not None:
        js = _require_dict(cfg["jsearch"], f"{path_label}.jsearch")
        _reject_literal_secret_keys(js, f"{path_label}.jsearch")
        if "enabled" in js:
            _require_bool(js["enabled"], f"{path_label}.jsearch.enabled")
        else:
            js["enabled"] = False
        if "api_key_env" in js and js["api_key_env"] is not None:
            js["api_key_env"] = _require_str(js["api_key_env"], f"{path_label}.jsearch.api_key_env").strip()
        else:
            js["api_key_env"] = "JSEARCH_API_KEY"
        if "queries" in js and js["queries"] is not None:
            if not isinstance(js["queries"], list):
                raise ConfigValidationError(
                    f"{path_label}.jsearch.queries: expected list, got {type(js['queries']).__name__}."
                )
            js["queries"] = [
                _validate_jsearch_query(item, f"{path_label}.jsearch.queries[{idx}]")
                for idx, item in enumerate(js["queries"])
            ]
        else:
            js["queries"] = []
        cfg["jsearch"] = js
    else:
        cfg["jsearch"] = defaults["jsearch"]

    return cfg


def validate_sources_data(data: Any, source_label: str = "sources.yaml") -> dict[str, Any]:
    """Validates sources.yaml structure, ATS board entries, and JobSpy query definitions."""
    root = _require_dict(data, source_label)
    for sec in ("settings", "ats_boards", "jobspy_searches"):
        if sec not in root:
            raise ConfigValidationError(f"{source_label}: missing required section '{sec}'.")

    _validate_sources_settings(root["settings"], f"{source_label}.settings")

    boards = root["ats_boards"]
    if not isinstance(boards, list) or len(boards) == 0:
        raise ConfigValidationError(f"{source_label}.ats_boards: expected non-empty list of board mappings.")
    for idx, board in enumerate(boards):
        _validate_ats_board(board, f"{source_label}.ats_boards[{idx}]")

    if "blocked_boards" in root:
        blocked = root["blocked_boards"]
        if not isinstance(blocked, list):
            raise ConfigValidationError(
                f"{source_label}.blocked_boards: expected list, got {type(blocked).__name__}."
            )
        for idx, entry in enumerate(blocked):
            _validate_blocked_board(entry, f"{source_label}.blocked_boards[{idx}]")
    else:
        root["blocked_boards"] = []

    if "board_harvesting" in root:
        _validate_board_harvesting(root["board_harvesting"], f"{source_label}.board_harvesting")
    else:
        root["board_harvesting"] = {
            "enabled": False,
            "harvest_from_db": True,
            "harvest_from_search": False,
            "require_prefilter_match_on_search": True,
            "search_delay_sec": 5,
            "max_results_per_query": 25,
            "max_new_boards_per_run": 40,
            "search_backends": list(DEFAULT_SEARCH_BACKENDS),
            "search_queries": [],
        }

    jobspy = _require_dict(root["jobspy_searches"], f"{source_label}.jobspy_searches")
    for key in ("enabled", "delay_between_queries_sec", "queries"):
        if key not in jobspy:
            raise ConfigValidationError(f"{source_label}.jobspy_searches: missing required key '{key}'.")
    _require_bool(jobspy["enabled"], f"{source_label}.jobspy_searches.enabled")

    j_delay = jobspy["delay_between_queries_sec"]
    if not _is_number_not_bool(j_delay) or j_delay < 0:
        raise ConfigValidationError(
            f"{source_label}.jobspy_searches.delay_between_queries_sec: "
            f"expected non-negative number (>= 0), got {j_delay!r}."
        )

    if "proxies" not in jobspy or jobspy["proxies"] is None:
        jobspy["proxies"] = []
    else:
        jobspy["proxies"] = _validate_proxies_list(
            jobspy["proxies"], f"{source_label}.jobspy_searches.proxies"
        )

    for delay_key, default_delay in (("linkedin_delay_sec", 45.0), ("linkedin_jitter_sec", 20.0)):
        if delay_key in jobspy:
            val = jobspy[delay_key]
            if not _is_number_not_bool(val) or val < 0:
                raise ConfigValidationError(
                    f"{source_label}.jobspy_searches.{delay_key}: "
                    f"expected non-negative number (>= 0), got {val!r}."
                )
        else:
            jobspy[delay_key] = default_delay

    for bool_key, default_bool in (
        ("linkedin_circuit_breaker", True),
        ("linkedin_search_fallback", True),
    ):
        if bool_key in jobspy:
            _require_bool(jobspy[bool_key], f"{source_label}.jobspy_searches.{bool_key}")
        else:
            jobspy[bool_key] = default_bool

    if "linkedin_fallback_backends" in jobspy:
        raw_backends = _require_str_list(
            jobspy["linkedin_fallback_backends"],
            f"{source_label}.jobspy_searches.linkedin_fallback_backends",
            allow_empty_list=False,
        )
        jobspy["linkedin_fallback_backends"] = [b.strip().lower() for b in raw_backends]
    else:
        jobspy["linkedin_fallback_backends"] = list(DEFAULT_SEARCH_BACKENDS)

    queries = jobspy["queries"]
    if not isinstance(queries, list):
        raise ConfigValidationError(
            f"{source_label}.jobspy_searches.queries: expected list, got {type(queries).__name__}."
        )
    for idx, q in enumerate(queries):
        _validate_jobspy_query(q, f"{source_label}.jobspy_searches.queries[{idx}]")

    if "public_feeds" in root and root["public_feeds"] is not None:
        root["public_feeds"] = _validate_public_feeds(
            root["public_feeds"], f"{source_label}.public_feeds"
        )
    else:
        root["public_feeds"] = _default_public_feeds()

    if "api_aggregators" in root and root["api_aggregators"] is not None:
        root["api_aggregators"] = _validate_api_aggregators(
            root["api_aggregators"], f"{source_label}.api_aggregators"
        )
    else:
        root["api_aggregators"] = _default_api_aggregators()

    return root


def load_raw_profile(path: Optional[Path | str] = None) -> dict[str, Any]:
    """Loads and validates user_data/config/profile.yaml without resume_bank/ runtime merge."""
    target = Path(path) if path is not None else get_default_profile_path()
    raw = _load_yaml_file(target, template_rel="config/profile.example.yaml")
    return validate_profile_data(raw, str(target))


def _resolve_profile_bank_dir(
    profile_path: Optional[Path | str],
    resume_bank_dir: Optional[Path | str],
) -> Path:
    if resume_bank_dir is not None:
        return Path(resume_bank_dir)
    if profile_path is None:
        return get_default_resume_bank_dir()
    resolved = Path(profile_path).resolve()
    base = resolved.parent.parent if resolved.parent.name == "config" else resolved.parent
    return base / "resume_bank"


def _merge_profile_with_resume_bank(profile: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    """Fills omitted, blank, or template-placeholder profile fields from resume_bank data."""
    merged = copy.deepcopy(profile)
    personal = merged.setdefault("personal", {})
    parsed_personal = parsed.get("personal") or {}
    city_was_placeholder = _is_profile_placeholder(personal.get("city"))
    for key in ("full_name", "email", "phone", "city", "province_state"):
        bank_val = str(parsed_personal.get(key) or "").strip()
        if not bank_val:
            continue
        allow_state_with_city = key == "province_state" and city_was_placeholder
        if _is_profile_placeholder(personal.get(key)) or allow_state_with_city:
            personal[key] = bank_val

    links = merged.setdefault("links", {})
    parsed_links = parsed.get("links") or {}
    for key in ("github", "linkedin", "portfolio_url"):
        bank_val = str(parsed_links.get(key) or "").strip()
        if not bank_val:
            continue
        if _is_profile_placeholder(links.get(key)):
            links[key] = bank_val

    parsed_edu = parsed.get("education") or []
    if parsed_edu:
        existing_edu = merged.get("education") or []
        first_existing = existing_edu[0] if existing_edu and isinstance(existing_edu[0], dict) else {}
        edu_is_placeholder = not existing_edu or _is_profile_placeholder(first_existing.get("institution"))
        if edu_is_placeholder:
            normalized_edu: list[dict[str, str]] = []
            for entry in parsed_edu:
                normalized_edu.append(
                    {
                        "institution": entry.get("institution") or str(first_existing.get("institution") or "Unknown"),
                        "degree": entry.get("degree") or str(first_existing.get("degree") or "Degree"),
                        "field": entry.get("field") or str(first_existing.get("field") or ""),
                        "graduation_date": entry.get("graduation_date")
                        or str(first_existing.get("graduation_date") or ""),
                        "location": entry.get("location") or str(first_existing.get("location") or ""),
                    }
                )
            merged["education"] = normalized_edu

    return merged


def load_profile(
    path: Optional[Path | str] = None,
    *,
    resume_bank_dir: Optional[Path | str] = None,
) -> dict[str, Any]:
    """
    Loads and validates profile.yaml and automatically inherits omitted/blank/placeholder
    personal contact details, links, and education from resume_bank/ at runtime.
    """
    profile = load_raw_profile(path)
    bank_dir = _resolve_profile_bank_dir(path, resume_bank_dir)
    if (bank_dir / "bank.yaml").is_file():
        try:
            from resume_agent.core import resume_bank

            bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
            parsed = resume_bank.bank_to_profile_sync_dict(bank)
            profile = _merge_profile_with_resume_bank(profile, parsed)
        except (FileNotFoundError, OSError, ConfigValidationError):
            pass
    return profile


def load_filters(path: Optional[Path | str] = None) -> dict[str, Any]:
    """Loads and validates user_data/config/filters.yaml."""
    target = Path(path) if path is not None else get_default_filters_path()
    raw = _load_yaml_file(target, template_rel="config/filters.example.yaml")
    return validate_filters_data(raw, str(target))


def load_sources(path: Optional[Path | str] = None) -> dict[str, Any]:
    """Loads and validates user_data/config/sources.yaml."""
    target = Path(path) if path is not None else get_default_sources_path()
    raw = _load_yaml_file(target, template_rel="config/sources.example.yaml")
    return validate_sources_data(raw, str(target))


_DEFAULT_DETECT_CLOSED_PHRASES: tuple[str, ...] = (
    "no longer open",
    "position has been filled",
    "no longer accepting applications",
    "this job is closed",
    "job not found",
    "this position is no longer available",
    "job posting has expired",
    "job has expired",
    "position is closed",
    "application deadline has passed",
)

_DEFAULT_FLAG_KNOCKOUT_PHRASES: tuple[str, ...] = (
    "unable to sponsor",
    "cannot sponsor",
    "will not sponsor",
    "no visa sponsorship",
    "without sponsorship",
    "not eligible for sponsorship",
    "cannot provide sponsorship",
    "must not require sponsorship",
    "citizens only",
    "active security clearance",
    "ts/sci",
    "top secret clearance",
    "polygraph",
)


def _validate_optional_str(val: Any, path_label: str) -> Optional[str]:
    if val is None:
        return None
    return _require_str(val, path_label).strip()


def _validate_browser_section(
    raw_cfg: Any,
    path_label: str,
    *,
    require_all_keys: bool,
) -> dict[str, Any]:
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))
    defaults: dict[str, Any] = {
        "channel": "chrome",
        "headless": False,
        "user_data_dir": "data/browser_profile",
        "no_viewport": True,
        "navigation_timeout_ms": 30000,
        "action_timeout_ms": 10000,
    }
    for key, default_val in defaults.items():
        if key not in cfg:
            if require_all_keys:
                raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")
            cfg[key] = default_val

    _require_str(cfg["channel"], f"{path_label}.channel")
    headless = _require_bool(cfg["headless"], f"{path_label}.headless")
    if headless is not False:
        raise ConfigValidationError(f"{path_label}.headless: must be false for HITL review.")
    _require_str(cfg["user_data_dir"], f"{path_label}.user_data_dir")
    _require_bool(cfg["no_viewport"], f"{path_label}.no_viewport")

    for timeout_key in ("navigation_timeout_ms", "action_timeout_ms"):
        val = cfg[timeout_key]
        if not _is_int_not_bool(val) or val <= 0:
            raise ConfigValidationError(
                f"{path_label}.{timeout_key}: expected positive integer (> 0), got {val!r}."
            )
    return cfg


def _validate_pacing_section(
    raw_cfg: Any,
    path_label: str,
    *,
    require_all_keys: bool,
) -> dict[str, Any]:
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))
    defaults = {
        "typing_delay_min_ms": 25,
        "typing_delay_max_ms": 85,
        "field_pause_min_ms": 150,
        "field_pause_max_ms": 450,
    }
    for key, default_val in defaults.items():
        if key not in cfg:
            if require_all_keys:
                raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")
            cfg[key] = default_val
        val = cfg[key]
        if not _is_int_not_bool(val) or val < 0:
            raise ConfigValidationError(
                f"{path_label}.{key}: expected non-negative integer (>= 0), got {val!r}."
            )

    if cfg["typing_delay_min_ms"] > cfg["typing_delay_max_ms"]:
        raise ConfigValidationError(
            f"{path_label}: typing_delay_min_ms ({cfg['typing_delay_min_ms']}) "
            f"must be <= typing_delay_max_ms ({cfg['typing_delay_max_ms']})."
        )
    if cfg["field_pause_min_ms"] > cfg["field_pause_max_ms"]:
        raise ConfigValidationError(
            f"{path_label}: field_pause_min_ms ({cfg['field_pause_min_ms']}) "
            f"must be <= field_pause_max_ms ({cfg['field_pause_max_ms']})."
        )
    return cfg


def _validate_safety_section(
    raw_cfg: Any,
    path_label: str,
    *,
    require_all_keys: bool,
) -> dict[str, Any]:
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))
    defaults: dict[str, Any] = {
        "never_auto_submit": True,
        "block_linkedin_automation": True,
        "screenshot_on_error": True,
        "screenshot_dir": "data/apply_screenshots",
    }
    for key, default_val in defaults.items():
        if key not in cfg:
            if require_all_keys:
                raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")
            cfg[key] = default_val

    never_auto_submit = _require_bool(cfg["never_auto_submit"], f"{path_label}.never_auto_submit")
    if never_auto_submit is not True:
        raise ConfigValidationError(
            f"{path_label}.never_auto_submit: must be true; auto-submit is prohibited."
        )
    _require_bool(cfg["block_linkedin_automation"], f"{path_label}.block_linkedin_automation")
    _require_bool(cfg["screenshot_on_error"], f"{path_label}.screenshot_on_error")
    _require_str(cfg["screenshot_dir"], f"{path_label}.screenshot_dir")
    return cfg


def _validate_eligibility_guard_section(
    raw_cfg: Any,
    path_label: str,
    *,
    require_all_keys: bool,
) -> dict[str, Any]:
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))
    defaults = {
        "detect_closed_phrases": list(_DEFAULT_DETECT_CLOSED_PHRASES),
        "flag_knockout_phrases": list(_DEFAULT_FLAG_KNOCKOUT_PHRASES),
    }
    for key, default_val in defaults.items():
        if key not in cfg:
            if require_all_keys:
                raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")
            cfg[key] = default_val
        _require_str_list(cfg[key], f"{path_label}.{key}", allow_empty_list=True)
    return cfg


def validate_apply_data(data: Any, source_label: str = "apply.yaml") -> dict[str, Any]:
    """Validates apply.yaml structure, types, positive timeouts, pacing ranges, and safety flags."""
    root = _require_dict(data, source_label)
    for sec in ("browser", "pacing", "safety", "eligibility_guard"):
        if sec not in root:
            raise ConfigValidationError(f"{source_label}: missing required section '{sec}'.")

    root["browser"] = _validate_browser_section(root["browser"], f"{source_label}.browser", require_all_keys=True)
    root["pacing"] = _validate_pacing_section(root["pacing"], f"{source_label}.pacing", require_all_keys=True)
    root["safety"] = _validate_safety_section(root["safety"], f"{source_label}.safety", require_all_keys=True)
    root["eligibility_guard"] = _validate_eligibility_guard_section(
        root["eligibility_guard"], f"{source_label}.eligibility_guard", require_all_keys=True
    )

    if "answer_drafting" in root:
        root["answer_drafting"] = _validate_answer_drafting(
            root["answer_drafting"], f"{source_label}.answer_drafting"
        )
    else:
        root["answer_drafting"] = {
            "enabled": True,
            "auto_draft_on_apply": False,
            "model": "gemini-4-hydrogen-low",
            "cli_command": "agy",
            "timeout_sec": 90,
            "max_words_default": 120,
            "similarity_reuse_threshold": 0.88,
            "forbid_em_dashes": True,
        }

    if "custom_site_assist" in root:
        root["custom_site_assist"] = _validate_custom_site_assist(
            root["custom_site_assist"], f"{source_label}.custom_site_assist"
        )
    else:
        root["custom_site_assist"] = {
            "enabled": False,
            "allow_authenticated_portals": False,
            "model": "gemini-4-hydrogen-low",
            "cli_command": "agy",
            "timeout_sec": 90,
            "allowed_ats_types": ["custom", "smartrecruiters"],
            "max_llm_turns": 3,
            "max_actions_per_job": 15,
            "max_wizard_steps": 5,
        }

    if "dashboard" in root:
        root["dashboard"] = _validate_dashboard(root["dashboard"], f"{source_label}.dashboard")
    else:
        root["dashboard"] = {
            "host": "127.0.0.1",
            "port": 8765,
            "auto_open_browser": True,
        }

    return root


def _validate_answer_drafting(
    raw_cfg: Any,
    path_label: str,
    *,
    default_enabled: bool = True,
    default_auto_draft: bool = False,
    default_model: str = "gemini-4-hydrogen-low",
    default_cli_command: str = "agy",
) -> dict[str, Any]:
    """Validates optional answer_drafting config and populates defaults for omitted keys."""
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = default_enabled

    if "auto_draft_on_apply" in cfg:
        _require_bool(cfg["auto_draft_on_apply"], f"{path_label}.auto_draft_on_apply")
    else:
        cfg["auto_draft_on_apply"] = default_auto_draft

    for key, default_val in (("model", default_model), ("cli_command", default_cli_command)):
        if key in cfg and cfg[key] is not None:
            _require_str(cfg[key], f"{path_label}.{key}")
        else:
            cfg[key] = default_val

    if "timeout_sec" in cfg:
        timeout = cfg["timeout_sec"]
        if not _is_number_not_bool(timeout) or timeout <= 0:
            raise ConfigValidationError(
                f"{path_label}.timeout_sec: expected positive number (> 0), got {timeout!r}."
            )
    else:
        cfg["timeout_sec"] = 90

    if "max_words_default" in cfg:
        max_words = cfg["max_words_default"]
        if not _is_int_not_bool(max_words) or max_words < 1:
            raise ConfigValidationError(
                f"{path_label}.max_words_default: expected positive integer (>= 1), got {max_words!r}."
            )
    else:
        cfg["max_words_default"] = 120

    if "similarity_reuse_threshold" in cfg:
        thresh = cfg["similarity_reuse_threshold"]
        if not _is_number_not_bool(thresh) or not (0.0 < float(thresh) <= 1.0):
            raise ConfigValidationError(
                f"{path_label}.similarity_reuse_threshold: expected number in (0.0, 1.0], got {thresh!r}."
            )
    else:
        cfg["similarity_reuse_threshold"] = 0.88

    if "forbid_em_dashes" in cfg:
        _require_bool(cfg["forbid_em_dashes"], f"{path_label}.forbid_em_dashes")
    else:
        cfg["forbid_em_dashes"] = True

    return cfg


def _validate_custom_site_assist(
    raw_cfg: Any,
    path_label: str,
    *,
    default_model: str = "gemini-4-hydrogen-low",
    default_cli_command: str = "agy",
) -> dict[str, Any]:
    """Validates optional custom_site_assist config and enforces ATS safety allowlist."""
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = True

    if "allow_authenticated_portals" in cfg:
        _require_bool(cfg["allow_authenticated_portals"], f"{path_label}.allow_authenticated_portals")
    else:
        cfg["allow_authenticated_portals"] = False

    for key, default_val in (("model", default_model), ("cli_command", default_cli_command)):
        if key in cfg and cfg[key] is not None:
            _require_str(cfg[key], f"{path_label}.{key}")
        else:
            cfg[key] = default_val

    if "timeout_sec" in cfg:
        timeout = cfg["timeout_sec"]
        if not _is_number_not_bool(timeout) or timeout <= 0:
            raise ConfigValidationError(
                f"{path_label}.timeout_sec: expected positive number (> 0), got {timeout!r}."
            )
    else:
        cfg["timeout_sec"] = 90

    if "allowed_ats_types" in cfg:
        ats_list = _require_str_list(
            cfg["allowed_ats_types"],
            f"{path_label}.allowed_ats_types",
            allow_empty_list=True,
        )
        for idx, ats_name in enumerate(ats_list):
            if ats_name.strip().lower() in DISALLOWED_CUSTOM_AI_ATS:
                raise ConfigValidationError(
                    f"{path_label}.allowed_ats_types[{idx}]: disallowed ATS '{ats_name}' "
                    f"(prohibited: {DISALLOWED_CUSTOM_AI_ATS})."
                )
    else:
        cfg["allowed_ats_types"] = ["custom", "smartrecruiters"]

    for int_key, default_int in (
        ("max_llm_turns", 3),
        ("max_actions_per_job", 15),
        ("max_wizard_steps", 5),
    ):
        if int_key in cfg:
            val = cfg[int_key]
            if not _is_int_not_bool(val) or val < 1:
                raise ConfigValidationError(
                    f"{path_label}.{int_key}: expected positive integer (>= 1), got {val!r}."
                )
        else:
            cfg[int_key] = default_int

    return cfg


def _validate_dashboard(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates optional dashboard config and enforces loopback-only host binding."""
    cfg = copy.deepcopy(_require_dict(raw_cfg, path_label))

    if "host" in cfg:
        host = _require_str(cfg["host"], f"{path_label}.host")
        if host.strip().lower() not in ALLOWED_DASHBOARD_HOSTS:
            raise ConfigValidationError(
                f"{path_label}.host: must be one of {ALLOWED_DASHBOARD_HOSTS}, got {host!r}."
            )
    else:
        cfg["host"] = "127.0.0.1"

    if "port" in cfg:
        port = cfg["port"]
        if not _is_int_not_bool(port) or not (1 <= port <= 65535):
            raise ConfigValidationError(
                f"{path_label}.port: expected integer in 1..65535, got {port!r}."
            )
    else:
        cfg["port"] = 8765

    if "auto_open_browser" in cfg:
        _require_bool(cfg["auto_open_browser"], f"{path_label}.auto_open_browser")
    else:
        cfg["auto_open_browser"] = True

    return cfg


def _looks_like_settings_dict(raw: dict[str, Any]) -> bool:
    return any(k in raw for k in ("llm", "pipeline", "lifecycle", "maintenance", "scheduler"))


def load_apply_config(path: Optional[Path | str] = None) -> dict[str, Any]:
    """
    Compatibility shim for apply.yaml: reads settings.yaml when path is None (or points to
    missing default apply.yaml while settings.yaml exists), or validates an explicit file.
    """
    if path is None:
        settings_path = get_default_settings_path()
        apply_path = get_default_apply_path()
        if settings_path.exists() or not apply_path.exists():
            return load_settings(missing_ok=True)
        raw = _load_yaml_file(apply_path, template_rel="config/settings.example.yaml")
        return validate_apply_data(raw, str(apply_path))

    target = Path(path)
    if not target.exists():
        if target == get_default_apply_path() and get_default_settings_path().exists():
            return load_settings(get_default_settings_path())
        raise ConfigValidationError(
            _missing_config_message(target, template_rel="config/settings.example.yaml")
        )
    raw = _load_yaml_file(target, template_rel="config/settings.example.yaml")
    if target.name in ("settings.yaml", "settings.example.yaml") or _looks_like_settings_dict(raw):
        return validate_settings_data(raw, str(target))
    return validate_apply_data(raw, str(target))


load_apply = load_apply_config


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


def _validate_run_time(val: Any, path_label: str) -> str:
    text = _require_str(val, path_label)
    if not _RUN_TIME_RE.fullmatch(text):
        raise ConfigValidationError(
            f"{path_label}: expected 24h HH:MM time (00:00..23:59), got {val!r}."
        )
    return text


_OPERATIONS_SECTION_SPECS: dict[str, dict[str, tuple[Any, Any]]] = {
    "pipeline": {
        "max_tailor_per_run": (12, _require_nonneg_int),
        "tailor_timeout_sec": (900, _require_pos_number),
        "tailor_max_workers": (3, _require_pos_int),
        "fit_batch_size": (10, _require_pos_int),
        "fit_max_workers": (2, _require_pos_int),
        "fit_model": ("gemini-4-hydrogen-low", _require_str),
        "tailor_model": ("gemini-4-hydrogen-low", _require_str),
        "tailor_fallback_model": ("gemini-4-hydrogen-medium", _require_str),
        "run_stale_check_before_tailor": (True, _require_bool),
        "run_answer_drafting": (True, _require_bool),
        "lockfile_path": ("data/pipeline.lock", _require_str),
        "digest_dir": ("data/digests", _require_str),
    },
    "lifecycle": {
        "stale_review_days": (7, _require_pos_int),
        "followup_after_days": (10, _require_pos_int),
        "ghosted_after_days": (30, _require_pos_int),
    },
    "maintenance": {
        "backup_dir": ("data/backups", _require_str),
        "backup_keep_count": (14, _require_pos_int),
        "log_dir": ("data/logs", _require_str),
        "log_max_bytes": (2097152, _require_pos_int),
        "log_backup_count": (5, _require_nonneg_int),
        "screenshot_retention_days": (30, _require_pos_int),
        "digest_retention_days": (None, _validate_optional_pos_int),
        "link_check_timeout_sec": (12, _require_pos_number),
        "link_check_max_workers": (6, _require_pos_int),
    },
    "scheduler": {
        "task_name": ("ResumeAgentDailyPipeline", _require_str),
        "run_time": ("08:00", _validate_run_time),
        "default_args": (
            "--trigger scheduled",
            lambda v, lbl: _require_str(v, lbl, allow_empty=True),
        ),
    },
}


def validate_operations_data(data: Any, source_label: str = "operations.yaml") -> dict[str, Any]:
    """Validates operations.yaml structure and populates backward-compatible defaults."""
    root = _require_dict(data, source_label)
    for section, specs in _OPERATIONS_SECTION_SPECS.items():
        raw_section = root[section] if section in root else {}
        root[section] = _validate_section_fields(
            raw_section,
            f"{source_label}.{section}",
            specs,
        )
    return root


def load_operations_config(
    path: Optional[Path | str] = None,
    *,
    missing_ok: bool = False,
) -> dict[str, Any]:
    """
    Compatibility shim for operations.yaml: reads settings.yaml when path is None (or points to
    missing default operations.yaml while settings.yaml exists), or validates an explicit file.
    """
    if path is None:
        settings_path = get_default_settings_path()
        ops_path = get_default_operations_path()
        if settings_path.exists() or not ops_path.exists():
            return load_settings(missing_ok=missing_ok)
        raw = _load_yaml_file(ops_path, template_rel="config/settings.example.yaml")
        return validate_operations_data(raw, str(ops_path))

    resolved = Path(path)
    if not resolved.exists():
        if resolved == get_default_operations_path() and get_default_settings_path().exists():
            return load_settings(get_default_settings_path(), missing_ok=missing_ok)
        if missing_ok:
            return validate_settings_data({}, str(resolved))
        raise ConfigValidationError(
            _missing_config_message(resolved, template_rel="config/settings.example.yaml")
        )
    raw = _load_yaml_file(resolved, template_rel="config/settings.example.yaml")
    if resolved.name in ("settings.yaml", "settings.example.yaml") or any(
        k in raw for k in ("llm", "browser", "pacing", "safety", "eligibility_guard", "answer_drafting", "custom_site_assist", "dashboard")
    ):
        return validate_settings_data(raw, str(resolved))
    return validate_operations_data(raw, str(resolved))


load_operations = load_operations_config


_SETTINGS_LLM_SPECS: dict[str, tuple[Any, Any]] = {
    "cli_command": ("agy", _require_str),
    "default_model": ("gemini-4-hydrogen-low", _require_str),
    "fit_model": (None, _validate_optional_str),
    "tailor_model": (None, _validate_optional_str),
    "tailor_fallback_model": ("gemini-4-hydrogen-medium", _validate_optional_str),
    "answer_drafting_model": (None, _validate_optional_str),
    "custom_site_assist_model": (None, _validate_optional_str),
}

def _validate_max_resume_pages(val: Any, path_label: str) -> int:
    if not _is_int_not_bool(val) or not (2 <= val <= 5):
        raise ConfigValidationError(
            f"{path_label}: expected integer between 2 and 5 inclusive, got {val!r}."
        )
    return val


def get_effective_max_resume_pages(settings_cfg: Optional[Mapping[str, Any]]) -> int:
    """Returns effective max resume pages: max_resume_pages (2..5) when multi-page is enabled, else 1."""
    if not isinstance(settings_cfg, Mapping):
        return 1
    pipe = settings_cfg.get("pipeline")
    if not isinstance(pipe, Mapping):
        return 1
    if not bool(pipe.get("allow_multi_page_resume", False)):
        return 1
    raw_max = pipe.get("max_resume_pages", 2)
    try:
        if isinstance(raw_max, bool):
            return 2
        val = int(raw_max)
    except (TypeError, ValueError):
        return 2
    return max(2, min(5, val))


_SETTINGS_PIPELINE_SPECS: dict[str, tuple[Any, Any]] = {
    "discover_max_new_jobs": (None, _validate_optional_pos_int),
    "discover_max_runtime_sec": (None, _validate_optional_pos_number),
    "ingested_cache_ttl_days": (14, _require_nonneg_int),
    "prefilter_batch_size": (0, _require_nonneg_int),
    "ai_filter_max_jobs": (20, _require_nonneg_int),
    "fit_model": ("gemini-4-hydrogen-low", _require_str),
    "fit_batch_size": (10, _require_pos_int),
    "fit_max_workers": (2, _require_pos_int),
    "fit_timeout_sec": (120, _require_pos_number),
    "allow_tailor_without_ai_filter": (False, _require_bool),
    "max_tailor_per_run": (5, _require_nonneg_int),
    "tailor_model": ("gemini-4-hydrogen-low", _require_str),
    "tailor_fallback_model": ("gemini-4-hydrogen-medium", _require_str),
    "tailor_batch_size": (3, _require_pos_int),
    "tailor_timeout_sec": (900, _require_pos_number),
    "tailor_max_workers": (3, _require_pos_int),
    "allow_multi_page_resume": (False, _require_bool),
    "max_resume_pages": (2, _validate_max_resume_pages),
    "run_stale_check_before_tailor": (True, _require_bool),
    "run_answer_drafting": (True, _require_bool),
    "status_stale_days": (3, _require_pos_int),
    "status_many_candidates_threshold": (20, _require_pos_int),
    "maintenance_tasks": (["check_links", "mark_ghosted", "cleanup", "backup"], _require_str_list),
    "lockfile_path": ("data/pipeline.lock", _require_str),
    "digest_dir": ("data/digests", _require_str),
}


def validate_settings_data(data: Any, source_label: str = "settings.yaml") -> dict[str, Any]:
    """
    Validates unified settings.yaml structure, populates defaults for all omitted sections/keys,
    and resolves per-stage LLM model and cli_command overrides.
    """
    root = copy.deepcopy(_require_dict(data, source_label))

    raw_llm = {} if root.get("llm") is None else root["llm"]
    llm_cfg = _validate_section_fields(raw_llm, f"{source_label}.llm", _SETTINGS_LLM_SPECS)
    root["llm"] = llm_cfg

    raw_pipe = {} if root.get("pipeline") is None else root["pipeline"]
    pipe_raw_dict = _require_dict(raw_pipe, f"{source_label}.pipeline")
    pipe_cfg = _validate_section_fields(pipe_raw_dict, f"{source_label}.pipeline", _SETTINGS_PIPELINE_SPECS)

    # Resolve effective pipeline models (legacy pipeline.* override -> llm.* -> llm.default_model)
    for stage_key, llm_key in (
        ("fit_model", "fit_model"),
        ("tailor_model", "tailor_model"),
        ("tailor_fallback_model", "tailor_fallback_model"),
    ):
        override = _validate_optional_str(pipe_raw_dict.get(stage_key), f"{source_label}.pipeline.{stage_key}")
        pipe_cfg[stage_key] = override or llm_cfg.get(llm_key) or llm_cfg["default_model"]
    root["pipeline"] = pipe_cfg

    raw_browser = {} if root.get("browser") is None else root["browser"]
    root["browser"] = _validate_browser_section(
        raw_browser, f"{source_label}.browser", require_all_keys=False
    )

    raw_pacing = {} if root.get("pacing") is None else root["pacing"]
    root["pacing"] = _validate_pacing_section(
        raw_pacing, f"{source_label}.pacing", require_all_keys=False
    )

    raw_safety = {} if root.get("safety") is None else root["safety"]
    root["safety"] = _validate_safety_section(
        raw_safety, f"{source_label}.safety", require_all_keys=False
    )

    raw_guard = {} if root.get("eligibility_guard") is None else root["eligibility_guard"]
    root["eligibility_guard"] = _validate_eligibility_guard_section(
        raw_guard, f"{source_label}.eligibility_guard", require_all_keys=False
    )

    raw_drafting = {} if root.get("answer_drafting") is None else root["answer_drafting"]
    root["answer_drafting"] = _validate_answer_drafting(
        raw_drafting,
        f"{source_label}.answer_drafting",
        default_enabled=False,
        default_auto_draft=False,
        default_model=llm_cfg.get("answer_drafting_model") or llm_cfg["default_model"],
        default_cli_command=llm_cfg["cli_command"],
    )

    raw_csa = {} if root.get("custom_site_assist") is None else root["custom_site_assist"]
    root["custom_site_assist"] = _validate_custom_site_assist(
        raw_csa,
        f"{source_label}.custom_site_assist",
        default_model=llm_cfg.get("custom_site_assist_model") or llm_cfg["default_model"],
        default_cli_command=llm_cfg["cli_command"],
    )

    raw_dash = {} if root.get("dashboard") is None else root["dashboard"]
    root["dashboard"] = _validate_dashboard(raw_dash, f"{source_label}.dashboard")

    raw_life = {} if root.get("lifecycle") is None else root["lifecycle"]
    root["lifecycle"] = _validate_section_fields(
        raw_life,
        f"{source_label}.lifecycle",
        _OPERATIONS_SECTION_SPECS["lifecycle"],
    )

    maint_specs = dict(_OPERATIONS_SECTION_SPECS["maintenance"])
    maint_specs["digest_retention_days"] = (60, _validate_optional_pos_int)
    raw_maint = {} if root.get("maintenance") is None else root["maintenance"]
    root["maintenance"] = _validate_section_fields(
        raw_maint,
        f"{source_label}.maintenance",
        maint_specs,
    )

    raw_sched = {} if root.get("scheduler") is None else root["scheduler"]
    root["scheduler"] = _validate_section_fields(
        raw_sched,
        f"{source_label}.scheduler",
        _OPERATIONS_SECTION_SPECS["scheduler"],
    )

    return root


def _merge_legacy_apply_and_operations(apply_path: Path, ops_path: Path) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if apply_path.exists():
        apply_raw = _load_yaml_file(apply_path, template_rel="config/settings.example.yaml")
        merged.update(apply_raw)
    if ops_path.exists():
        ops_raw = _load_yaml_file(ops_path, template_rel="config/settings.example.yaml")
        merged.update(ops_raw)
    return merged


def load_settings(
    path: Optional[Path | str] = None,
    *,
    missing_ok: bool = True,
) -> dict[str, Any]:
    """
    Loads and validates user_data/config/settings.yaml.
    When path is None and settings.yaml is missing, merges legacy apply.yaml + operations.yaml
    in the same directory if present, or returns built-in defaults when missing_ok=True.
    """
    if path is None:
        resolved = get_default_settings_path()
        if resolved.exists():
            raw = _load_yaml_file(resolved, template_rel="config/settings.example.yaml")
            return validate_settings_data(raw, str(resolved))
        legacy_apply = resolved.parent / "apply.yaml"
        legacy_ops = resolved.parent / "operations.yaml"
        if legacy_apply.exists() or legacy_ops.exists():
            merged = _merge_legacy_apply_and_operations(legacy_apply, legacy_ops)
            return validate_settings_data(merged, str(resolved))
        if missing_ok:
            return validate_settings_data({}, str(resolved))
        raise ConfigValidationError(
            _missing_config_message(resolved, template_rel="config/settings.example.yaml")
        )

    resolved = Path(path)
    if not resolved.exists():
        if missing_ok:
            return validate_settings_data({}, str(resolved))
        raise ConfigValidationError(
            _missing_config_message(resolved, template_rel="config/settings.example.yaml")
        )
    raw = _load_yaml_file(resolved, template_rel="config/settings.example.yaml")
    return validate_settings_data(raw, str(resolved))


def get_active_filter_profile(
    path: Optional[Path | str] = None,
    profile_override: Optional[str] = None,
) -> tuple[str, dict[str, Any]]:
    """Returns (profile_name, profile_dict) for either profile_override or active_profile."""
    target = Path(path) if path is not None else get_default_filters_path()
    filters_data = load_filters(target)
    profiles = filters_data["profiles"]
    chosen = profile_override.strip() if profile_override and profile_override.strip() else filters_data["active_profile"]
    if chosen not in profiles:
        raise ConfigValidationError(
            f"Requested filter profile '{chosen}' not found in {target} (available: {list(profiles.keys())})."
        )
    return chosen, profiles[chosen]