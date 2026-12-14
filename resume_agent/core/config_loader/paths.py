"""Path resolution and dynamic default user_data path helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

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
