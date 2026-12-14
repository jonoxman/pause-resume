"""Config file loading, resume_bank inheritance, and legacy config compatibility shims."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Optional

from .paths import (
    get_default_apply_path,
    get_default_filters_path,
    get_default_operations_path,
    get_default_profile_path,
    get_default_resume_bank_dir,
    get_default_settings_path,
    get_default_sources_path,
)
from .validators import (
    ConfigValidationError,
    _is_profile_placeholder,
    _load_yaml_file,
    _looks_like_settings_dict,
    _missing_config_message,
    validate_apply_data,
    validate_filters_data,
    validate_operations_data,
    validate_profile_data,
    validate_settings_data,
    validate_sources_data,
)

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
