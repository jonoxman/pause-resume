"""Validation for settings.yaml, legacy apply.yaml, and legacy operations.yaml."""

from __future__ import annotations

import copy
import re
from typing import Any, Mapping, Optional

from . import (
    ConfigValidationError,
    _is_int_not_bool,
    _is_number_not_bool,
    _require_bool,
    _require_dict,
    _require_nonneg_int,
    _require_pos_int,
    _require_pos_number,
    _require_str,
    _require_str_list,
    _validate_optional_pos_int,
    _validate_optional_pos_number,
    _validate_optional_str,
    _validate_section_fields,
)

_RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DISALLOWED_CUSTOM_AI_ATS = (
    "linkedin_easy_apply",
    "linkedin_external",
    "linkedin",
)
ALLOWED_DASHBOARD_HOSTS = ("127.0.0.1", "localhost")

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
