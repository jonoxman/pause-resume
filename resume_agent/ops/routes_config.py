"""FastAPI router for Profile, Filters, Sources, and Settings endpoints."""

from __future__ import annotations

import os
import re
from typing import Any

from fastapi import APIRouter, Body, HTTPException
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db, resume_bank
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import FilterCompanyRuleRequest


def _collect_env_status(sources_data: dict[str, Any]) -> dict[str, bool]:
    env_vars: set[str] = set()

    def _scan(node: Any) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                if isinstance(key, str) and key.endswith("_env") and isinstance(val, str):
                    cleaned = val.strip()
                    if cleaned:
                        env_vars.add(cleaned)
                else:
                    _scan(val)
        elif isinstance(node, list):
            for item in node:
                _scan(item)

    _scan(sources_data.get("public_feeds"))
    _scan(sources_data.get("api_aggregators"))
    return {var: bool((os.environ.get(var) or "").strip()) for var in sorted(env_vars)}


def _validate_env_var_names(node: Any, path_label: str) -> None:
    if isinstance(node, dict):
        for key, val in node.items():
            child_path = f"{path_label}.{key}"
            if isinstance(key, str) and key.endswith("_env"):
                if val is not None and not isinstance(val, str):
                    raise config_loader.ConfigValidationError(
                        f"{child_path} must be an environment variable name string."
                    )
                if isinstance(val, str) and val.strip():
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", val.strip()):
                        raise config_loader.ConfigValidationError(
                            f"{child_path} must be a valid env var name matching ^[A-Za-z_][A-Za-z0-9_]*$, got {val!r}."
                        )
            else:
                _validate_env_var_names(val, child_path)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _validate_env_var_names(item, f"{path_label}[{idx}]")


def _sync_answer_drafting_toggle(settings_data: dict[str, Any]) -> dict[str, Any]:
    ad_cfg = settings_data.get("answer_drafting")
    if isinstance(ad_cfg, dict):
        ad_cfg["auto_draft_on_apply"] = bool(ad_cfg.get("enabled", False))
    return settings_data


def create_config_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/profile, /api/filters, /api/sources, and /api/settings."""
    router = APIRouter()

    @router.get("/api/profile")
    def get_profile_endpoint() -> dict[str, Any]:
        inherited: dict[str, Any] = {}
        if (ctx.resolved_bank_dir / "bank.yaml").is_file():
            try:
                bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=False)
                inherited = resume_bank.bank_to_profile_sync_dict(bank)
            except (FileNotFoundError, OSError, resume_bank.ResumeBankValidationError):
                inherited = {}

        if ctx.resolved_profile.is_file():
            raw = config_loader.load_raw_profile(ctx.resolved_profile)
            effective = config_loader.load_profile(
                ctx.resolved_profile,
                resume_bank_dir=ctx.resolved_bank_dir,
            )
        else:
            tpl_profile = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
            raw = (
                config_loader.load_raw_profile(tpl_profile)
                if tpl_profile.is_file()
                else config_loader.validate_profile_data({}, str(ctx.resolved_profile))
            )
            effective = (
                config_loader._merge_profile_with_resume_bank(raw, inherited)
                if inherited
                else dict(raw)
            )
        return {
            "profile": raw,
            "inherited": inherited,
            "resume_baseline": inherited,
            "effective": effective,
        }

    @router.put("/api/profile")
    def update_profile_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        cleaned_payload = {k: v for k, v in payload.items() if k != "preferences"}
        try:
            validated = config_loader.validate_profile_data(
                cleaned_payload,
                str(ctx.resolved_profile),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_profile.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_profile,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        notify_info = ctx.notify_profile_outdated("Profile updated via dashboard")
        return {**get_profile_endpoint(), **notify_info}

    @router.post("/api/profile/reset-defaults")
    def reset_profile_defaults_endpoint() -> dict[str, Any]:
        if ctx.resolved_profile.is_file():
            current_raw = config_loader.load_raw_profile(ctx.resolved_profile)
        else:
            tpl_profile = PROJECT_ROOT / "templates" / "config" / "profile.example.yaml"
            current_raw = (
                config_loader.load_raw_profile(tpl_profile)
                if tpl_profile.is_file()
                else config_loader.validate_profile_data({}, str(ctx.resolved_profile))
            )

        reset_payload = dict(current_raw)
        personal = dict(current_raw.get("personal") or {})
        for key in ("full_name", "email", "phone", "city", "province_state"):
            personal[key] = ""
        reset_payload["personal"] = personal

        links = dict(current_raw.get("links") or {})
        for key in ("github", "linkedin", "portfolio_url"):
            links[key] = ""
        reset_payload["links"] = links

        reset_payload["education"] = []

        validated = config_loader.validate_profile_data(
            reset_payload,
            str(ctx.resolved_profile),
        )
        ctx.resolved_profile.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_profile,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        notify_info = ctx.notify_profile_outdated("Profile reset to resume defaults")
        return {**get_profile_endpoint(), **notify_info}

    @router.get("/api/filters")
    def get_filters_endpoint() -> dict[str, Any]:
        filters_data = ctx.load_filters_or_default()
        default_resume_skills: list[str] = []
        if (ctx.resolved_bank_dir / "bank.yaml").is_file():
            try:
                bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=False)
                default_resume_skills = list(
                    resume_bank.bank_to_profile_sync_dict(bank).get("skills") or []
                )
            except (FileNotFoundError, OSError, resume_bank.ResumeBankValidationError):
                default_resume_skills = []
        return {
            "active_profile": filters_data["active_profile"],
            "profiles": filters_data["profiles"],
            "default_resume_skills": default_resume_skills,
        }

    @router.put("/api/filters")
    def update_filters_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            validated = config_loader.validate_filters_data(
                payload,
                str(ctx.resolved_filters_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_filters_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        return get_filters_endpoint()

    @router.post("/api/filters/company-rule")
    def set_filter_company_rule_endpoint(body: FilterCompanyRuleRequest) -> dict[str, Any]:
        company = (body.company or "").strip()
        if not company:
            raise HTTPException(status_code=422, detail="company must be non-empty.")
        rule = (body.rule or "").strip().lower()
        if rule not in {"preferred", "blocked", "none"}:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid rule '{body.rule}'. Allowed: ['preferred', 'blocked', 'none'].",
            )

        filters_data = ctx.load_filters_or_default()
        active = filters_data["active_profile"]
        prof = filters_data["profiles"][active]
        norm_target = company.casefold()
        preferred = [
            c
            for c in (prof.get("preferred_companies") or [])
            if str(c).strip().casefold() != norm_target
        ]
        blocked = [
            c
            for c in (prof.get("blocked_companies") or [])
            if str(c).strip().casefold() != norm_target
        ]
        if rule == "preferred":
            preferred.append(company)
        elif rule == "blocked":
            blocked.append(company)
        prof["preferred_companies"] = preferred
        prof["blocked_companies"] = blocked

        try:
            validated = config_loader.validate_filters_data(
                filters_data,
                str(ctx.resolved_filters_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_filters_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_filters_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        updated_prof = validated["profiles"][active]
        return {
            "active_profile": active,
            "company": company,
            "rule": rule,
            "preferred_companies": updated_prof["preferred_companies"],
            "blocked_companies": updated_prof["blocked_companies"],
        }

    @router.get("/api/sources")
    def get_sources_endpoint() -> dict[str, Any]:
        sources_data = ctx.load_sources_or_default()
        if ctx.db_path.exists():
            db.sync_manual_boards(sources_data.get("ats_boards") or [], db_path=ctx.db_path)
        return {
            **sources_data,
            "allowed_ats": list(config_loader.ALLOWED_DISCOVERY_ATS),
            "env_status": _collect_env_status(sources_data),
        }

    @router.put("/api/sources")
    def update_sources_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            _validate_env_var_names(payload, str(ctx.resolved_sources_cfg))
            config_loader._reject_literal_secret_keys(payload, str(ctx.resolved_sources_cfg))
            validated = config_loader.validate_sources_data(
                payload,
                str(ctx.resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        blocked_boards = validated.get("blocked_boards") or []
        db.reconcile_manual_boards(
            validated.get("ats_boards") or [],
            blocked_boards=blocked_boards,
            db_path=ctx.db_path,
        )
        return {
            **get_sources_endpoint(),
            "boards": db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path),
        }

    @router.get("/api/settings")
    def get_settings_endpoint() -> dict[str, Any]:
        return {
            "settings": _sync_answer_drafting_toggle(ctx.load_live_settings()),
            "locked_safety": {
                "browser.headless": False,
                "safety.never_auto_submit": True,
                "safety.block_linkedin_automation": True,
                "dashboard.allowed_hosts": list(config_loader.ALLOWED_DASHBOARD_HOSTS),
            },
            "notices": {
                "dashboard": "Host/port changes take effect on next dashboard restart.",
            },
        }

    @router.put("/api/settings")
    def update_settings_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            validated = config_loader.validate_settings_data(
                payload,
                str(ctx.resolved_settings_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if validated.get("safety", {}).get("block_linkedin_automation") is not True:
            raise HTTPException(
                status_code=422,
                detail="safety.block_linkedin_automation must remain true.",
            )

        _sync_answer_drafting_toggle(validated)

        ctx.resolved_settings_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_settings_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        resp = get_settings_endpoint()
        if (ctx.resolved_bank_dir / "bank.yaml").is_file():
            resp["layout_check"] = ctx.run_and_sync_layout_check()
        return resp

    return router
