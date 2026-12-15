"""AI-assisted auto-population helpers for Filters and Sources dashboard configurations."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Optional

from resume_agent.core import config_loader, resume_bank
from resume_agent.core.config_loader.validators import filters as filters_validator
from resume_agent.core.llm_client import LLMClient, LLMClientError, invoke_llm, strip_json_fences
from resume_agent.ops.dashboard_context import DashboardContext


def _clean_str_list(raw: Any, fallback: Optional[list[str]] = None) -> list[str]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(item).strip() for item in raw if str(item or "").strip()]
    else:
        items = []

    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            deduped.append(item)

    if not deduped and fallback:
        return list(fallback)
    return deduped


def _coerce_bool(raw: Any, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in {"true", "yes", "1"}:
            return True
        if low in {"false", "no", "0"}:
            return False
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    return default


def _coerce_opt_int(
    raw: Any,
    *,
    default: Optional[int],
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> Optional[int]:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return default
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return default
    if min_val is not None and val < min_val:
        val = min_val
    if max_val is not None and val > max_val:
        val = max_val
    return val


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = strip_json_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise ValueError("AI response did not contain valid JSON.")
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError(f"AI response contained invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("AI response JSON must be an object.")
    return parsed


def _build_llm_client(ctx: DashboardContext, llm_client: Any = None) -> Any:
    if llm_client is not None:
        return llm_client
    settings_cfg = ctx.load_live_settings()
    llm_cfg = settings_cfg.get("llm") or {}
    model = str(llm_cfg.get("default_model") or "gemini-4-hydrogen-low").strip() or "gemini-4-hydrogen-low"
    cli_command = str(llm_cfg.get("cli_command") or "agy").strip() or "agy"
    return LLMClient(cli_command=cli_command, model=model, timeout_sec=120)


def _refresh_quota_quietly(ctx: DashboardContext) -> None:
    try:
        if ctx.quota_tracker is not None and hasattr(ctx.quota_tracker, "refresh_quota_async"):
            ctx.quota_tracker.refresh_quota_async()
    except Exception:
        pass


def _load_candidate_context(ctx: DashboardContext) -> dict[str, Any]:
    """Loads non-PII candidate profile context from resume_bank and profile.yaml."""
    context: dict[str, Any] = {
        "has_data": False,
        "location": {},
        "work_authorization": {},
        "skills": [],
        "experiences": [],
        "educations": [],
        "projects": [],
        "publications": [],
    }

    if (ctx.resolved_bank_dir / "bank.yaml").is_file():
        try:
            bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=False)
            sync_dict = resume_bank.bank_to_profile_sync_dict(bank)
            personal = sync_dict.get("personal") or {}
            context["location"] = {
                "city": str(personal.get("city") or "").strip(),
                "province_state": str(personal.get("province_state") or "").strip(),
            }
            context["skills"] = list(sync_dict.get("skills") or [])
            context["experiences"] = [
                {
                    "company": resume_bank.clean_latex_inline(exp.company),
                    "title": resume_bank.clean_latex_inline(exp.title),
                    "dates": resume_bank.clean_latex_inline(exp.dates),
                    "location": resume_bank.clean_latex_inline(exp.location),
                    "highlights": [resume_bank.clean_latex_inline(b.text) for b in exp.bullets[:4]],
                }
                for exp in bank.experiences
            ]
            context["educations"] = [
                {
                    "institution": resume_bank.clean_latex_inline(ed.institution),
                    "degree": resume_bank.clean_latex_inline(ed.degree),
                    "field": resume_bank.clean_latex_inline(ed.field),
                    "dates": resume_bank.clean_latex_inline(ed.graduation_date or ed.dates),
                    "location": resume_bank.clean_latex_inline(ed.location),
                }
                for ed in bank.educations
            ]
            context["projects"] = [
                {
                    "name": resume_bank.clean_latex_inline(proj.name),
                    "highlights": [resume_bank.clean_latex_inline(b.text) for b in proj.bullets[:3]],
                }
                for proj in bank.projects
            ]
            context["publications"] = [
                {
                    "title": resume_bank.clean_latex_inline(pub.title),
                    "venue": resume_bank.clean_latex_inline(pub.venue),
                    "format": resume_bank.clean_latex_inline(pub.format),
                }
                for pub in bank.publications
            ]
            if any(
                (
                    context["skills"],
                    context["experiences"],
                    context["educations"],
                    context["projects"],
                    context["publications"],
                )
            ):
                context["has_data"] = True
        except (FileNotFoundError, OSError, resume_bank.ResumeBankValidationError):
            pass

    if ctx.resolved_profile.is_file():
        try:
            raw_prof = config_loader.load_raw_profile(ctx.resolved_profile)
            personal = raw_prof.get("personal") or {}
            loc = dict(context["location"])
            for k in ("country", "city", "province_state"):
                val = str(personal.get(k) or "").strip()
                if val and not val.startswith("FILL_ME"):
                    loc[k] = val
            context["location"] = {k: v for k, v in loc.items() if v}

            work_auth = raw_prof.get("work_authorization") or {}
            context["work_authorization"] = {
                "authorized_countries": [
                    c
                    for c in (work_auth.get("authorized_countries") or [])
                    if isinstance(c, str) and c.strip() and c.strip() != "PAUSE_FOR_HUMAN"
                ],
                "preferred_work_modes": [
                    m
                    for m in (work_auth.get("preferred_work_modes") or [])
                    if isinstance(m, str) and m.strip()
                ],
                "willing_to_relocate": work_auth.get("willing_to_relocate"),
            }
            if not context["educations"] and isinstance(raw_prof.get("education"), list):
                context["educations"] = raw_prof["education"]
            if context["location"] or context["work_authorization"]["authorized_countries"]:
                context["has_data"] = True
        except (FileNotFoundError, OSError, config_loader.ConfigValidationError):
            pass

    return context


def _build_filters_prompt(
    *,
    candidate_ctx: dict[str, Any],
    target_role_summary: str,
    current_filters: dict[str, Any],
) -> str:
    payload = {
        "target_role_summary": target_role_summary,
        "candidate_profile": {
            "location": candidate_ctx.get("location") or {},
            "work_authorization": candidate_ctx.get("work_authorization") or {},
            "skills": candidate_ctx.get("skills") or [],
            "experiences": candidate_ctx.get("experiences") or [],
            "educations": candidate_ctx.get("educations") or [],
            "projects": candidate_ctx.get("projects") or [],
            "publications": candidate_ctx.get("publications") or [],
        },
        "existing_filter_hints": {
            "allowed_locations": current_filters.get("allowed_locations") or [],
            "blocked_companies": current_filters.get("blocked_companies") or [],
            "preferred_companies": current_filters.get("preferred_companies") or [],
        },
    }
    return (
        "You are configuring job filtering rules for a candidate based on their resume profile and target role summary.\n"
        "Return ONLY a single valid JSON object (no markdown fences, no commentary) with these exact keys:\n"
        "{\n"
        '  "target_role_summary": string,\n'
        '  "title_include": string[] (non-empty list of job title keywords/phrases),\n'
        '  "title_exclude": string[] (irrelevant seniority or non-target job titles),\n'
        '  "keywords_any": string[] (optional core technical keywords; [] to use all resume skills),\n'
        '  "min_keyword_matches": integer (>= 0),\n'
        '  "keywords_exclude": string[] (hard body-text exclusions),\n'
        '  "allowed_locations": string[] (non-empty list of cities/countries/"Remote" matching candidate location & work auth),\n'
        '  "disallowed_locations": string[],\n'
        '  "preferred_companies": string[],\n'
        '  "blocked_companies": string[],\n'
        '  "max_years_experience": integer >= 0 or null,\n'
        '  "enforce_degree_match": boolean,\n'
        '  "min_resume_match_score": integer 1..10 or null,\n'
        '  "min_llm_fit_score": integer 1..10,\n'
        '  "custom_llm_notes": string (concise evaluation guidance grounded in the candidate profile)\n'
        "}\n"
        "Ground every suggestion strictly in the candidate profile and target role summary below.\n\n"
        f"INPUT_JSON:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def populate_filters_with_ai(
    ctx: DashboardContext,
    *,
    target_role_summary: str = "",
    current_filters: Optional[dict[str, Any]] = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Generates validated Filters tab suggestions from resume_bank + target_role_summary."""
    candidate_ctx = _load_candidate_context(ctx)
    summary_clean = (target_role_summary or "").strip()
    if summary_clean.startswith("FILL_ME"):
        summary_clean = ""

    if not candidate_ctx["has_data"] and not summary_clean:
        raise ValueError(
            "Please add a Target Role Summary or complete your Profile before running AI auto-populate."
        )

    base_filters = dict(current_filters or {})
    if not base_filters:
        filters_data = ctx.load_filters_or_default()
        active_name = filters_data.get("active_profile") or "default"
        base_filters = dict((filters_data.get("profiles") or {}).get(active_name) or {})

    prompt = _build_filters_prompt(
        candidate_ctx=candidate_ctx,
        target_role_summary=summary_clean,
        current_filters=base_filters,
    )
    client = _build_llm_client(ctx, llm_client=llm_client)
    raw = invoke_llm(client, prompt)
    _refresh_quota_quietly(ctx)
    parsed = _parse_json_object(raw)

    effective_summary = summary_clean or str(parsed.get("target_role_summary") or "").strip()
    if not effective_summary:
        effective_summary = str(base_filters.get("target_role_summary") or "").strip() or "Target engineering roles"

    candidate_profile = {
        "target_role_summary": effective_summary,
        "title_include": _clean_str_list(
            parsed.get("title_include"),
            fallback=_clean_str_list(base_filters.get("title_include"), ["Software Engineer"]),
        ),
        "title_exclude": _clean_str_list(parsed.get("title_exclude")),
        "keywords_any": _clean_str_list(parsed.get("keywords_any")),
        "min_keyword_matches": _coerce_opt_int(
            parsed.get("min_keyword_matches"),
            default=1,
            min_val=0,
        ),
        "keywords_exclude": _clean_str_list(parsed.get("keywords_exclude")),
        "allowed_locations": _clean_str_list(
            parsed.get("allowed_locations"),
            fallback=_clean_str_list(base_filters.get("allowed_locations"), ["Remote"]),
        ),
        "disallowed_locations": _clean_str_list(parsed.get("disallowed_locations")),
        "preferred_companies": _clean_str_list(parsed.get("preferred_companies")),
        "blocked_companies": _clean_str_list(parsed.get("blocked_companies")),
        "max_years_experience": _coerce_opt_int(
            parsed.get("max_years_experience"),
            default=None,
            min_val=0,
        ),
        "enforce_degree_match": _coerce_bool(parsed.get("enforce_degree_match"), True),
        "min_resume_match_score": _coerce_opt_int(
            parsed.get("min_resume_match_score"),
            default=None,
            min_val=1,
            max_val=10,
        ),
        "min_llm_fit_score": _coerce_opt_int(
            parsed.get("min_llm_fit_score"),
            default=7,
            min_val=1,
            max_val=10,
        ),
        "custom_llm_notes": str(parsed.get("custom_llm_notes") or "").strip(),
    }

    try:
        validated = filters_validator._validate_single_filter_profile(
            candidate_profile,
            "ai_populated_filters",
        )
    except config_loader.ConfigValidationError as exc:
        raise ValueError(f"AI filter output failed validation: {exc}") from exc

    return validated


def _build_sources_prompt(
    *,
    candidate_ctx: dict[str, Any],
    active_filter_name: str,
    active_filters: dict[str, Any],
) -> str:
    payload = {
        "candidate_profile": {
            "location": candidate_ctx.get("location") or {},
            "work_authorization": candidate_ctx.get("work_authorization") or {},
            "skills": candidate_ctx.get("skills") or [],
            "experiences": candidate_ctx.get("experiences") or [],
            "educations": candidate_ctx.get("educations") or [],
            "projects": candidate_ctx.get("projects") or [],
        },
        "active_filter_profile": active_filter_name,
        "filters": {
            "target_role_summary": active_filters.get("target_role_summary") or "",
            "title_include": active_filters.get("title_include") or [],
            "title_exclude": active_filters.get("title_exclude") or [],
            "keywords_any": active_filters.get("keywords_any") or [],
            "allowed_locations": active_filters.get("allowed_locations") or [],
            "max_years_experience": active_filters.get("max_years_experience"),
        },
    }
    return (
        "You are configuring free job discovery sources for a candidate based on their profile and active job filters.\n"
        "Populate ONLY free public feeds (Himalayas, Remotive, Jobicy), JobSpy search queries, and Discovery settings.\n"
        "NEVER include API-key-gated aggregators (Adzuna, JSearch) or any API keys / env var names.\n"
        "Return ONLY a single valid JSON object (no markdown fences, no commentary) with these exact keys:\n"
        "{\n"
        '  "public_feeds": {\n'
        '    "enabled": boolean,\n'
        '    "himalayas": {"enabled": boolean, "queries": string[], "country": string, "worldwide_only": boolean, "seniority": string[], "limit": int(1..100), "max_pages": int(1..10)},\n'
        '    "remotive": {"enabled": boolean, "searches": string[], "category": string, "limit": int(1..200) or null},\n'
        '    "jobicy": {"enabled": boolean, "tags": string[], "geo": string, "industry": string, "count": int(1..100)}\n'
        "  },\n"
        '  "jobspy_searches": {\n'
        '    "enabled": boolean,\n'
        '    "queries": [\n'
        '      {"name": string, "enabled": boolean, "sites": string[] (e.g. ["indeed", "glassdoor", "linkedin"]), "search_term": string, "location": string, "country_indeed": string or null, "is_remote": boolean, "hours_old": int > 0 or null, "results_wanted": int > 0}\n'
        "    ]\n"
        "  },\n"
        '  "board_harvesting": {\n'
        '    "enabled": boolean,\n'
        '    "search_queries": string[] (e.g. \'site:job-boards.greenhouse.io "Software Engineer"\')\n'
        "  },\n"
        '  "settings": {\n'
        '    "max_job_age_days": int(1..90) or null\n'
        "  }\n"
        "}\n\n"
        f"INPUT_JSON:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def populate_sources_with_ai(
    ctx: DashboardContext,
    *,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Generates validated Sources suggestions for free public feeds, JobSpy, and Discovery only."""
    candidate_ctx = _load_candidate_context(ctx)
    filters_data = ctx.load_filters_or_default()
    active_name = str(filters_data.get("active_profile") or "default")
    active_filters = dict((filters_data.get("profiles") or {}).get(active_name) or {})

    has_filter_context = bool(
        str(active_filters.get("target_role_summary") or "").strip()
        or active_filters.get("title_include")
        or active_filters.get("keywords_any")
    )
    if not candidate_ctx["has_data"] and not has_filter_context:
        raise ValueError(
            "Please complete your Profile or Filters before running Sources AI auto-populate."
        )

    current_sources = ctx.load_sources_or_default()
    prompt = _build_sources_prompt(
        candidate_ctx=candidate_ctx,
        active_filter_name=active_name,
        active_filters=active_filters,
    )
    client = _build_llm_client(ctx, llm_client=llm_client)
    raw = invoke_llm(client, prompt)
    _refresh_quota_quietly(ctx)
    parsed = _parse_json_object(raw)

    raw_pf = parsed.get("public_feeds") if isinstance(parsed.get("public_feeds"), dict) else {}
    raw_him = raw_pf.get("himalayas") if isinstance(raw_pf.get("himalayas"), dict) else {}
    raw_rem = raw_pf.get("remotive") if isinstance(raw_pf.get("remotive"), dict) else {}
    raw_job = raw_pf.get("jobicy") if isinstance(raw_pf.get("jobicy"), dict) else {}

    existing_pf = current_sources.get("public_feeds") or {}
    existing_him = existing_pf.get("himalayas") or {}
    existing_rem = existing_pf.get("remotive") or {}
    existing_job = existing_pf.get("jobicy") or {}

    public_feeds_suggestions = {
        "enabled": _coerce_bool(raw_pf.get("enabled"), True),
        "himalayas": {
            "enabled": _coerce_bool(raw_him.get("enabled"), True),
            "queries": _clean_str_list(raw_him.get("queries")),
            "country": str(raw_him.get("country") or "").strip(),
            "worldwide_only": _coerce_bool(raw_him.get("worldwide_only"), False),
            "seniority": _clean_str_list(raw_him.get("seniority")),
            "limit": _coerce_opt_int(
                raw_him.get("limit"),
                default=int(existing_him.get("limit") or 50),
                min_val=1,
                max_val=100,
            ),
            "max_pages": _coerce_opt_int(
                raw_him.get("max_pages"),
                default=int(existing_him.get("max_pages") or 2),
                min_val=1,
                max_val=10,
            ),
        },
        "remotive": {
            "enabled": _coerce_bool(raw_rem.get("enabled"), True),
            "searches": _clean_str_list(raw_rem.get("searches")),
            "category": str(raw_rem.get("category") or "").strip(),
            "limit": _coerce_opt_int(
                raw_rem.get("limit"),
                default=existing_rem.get("limit", 100),
                min_val=1,
            ),
        },
        "jobicy": {
            "enabled": _coerce_bool(raw_job.get("enabled"), True),
            "tags": _clean_str_list(raw_job.get("tags")),
            "geo": str(raw_job.get("geo") or "").strip(),
            "industry": str(raw_job.get("industry") or "").strip(),
            "count": _coerce_opt_int(
                raw_job.get("count"),
                default=int(existing_job.get("count") or 50),
                min_val=1,
                max_val=100,
            ),
        },
    }

    raw_js = parsed.get("jobspy_searches") if isinstance(parsed.get("jobspy_searches"), dict) else {}
    raw_queries = raw_js.get("queries") if isinstance(raw_js.get("queries"), list) else []
    normalized_queries: list[dict[str, Any]] = []
    for idx, q in enumerate(raw_queries):
        if not isinstance(q, dict):
            continue
        search_term = str(q.get("search_term") or "").strip()
        if not search_term:
            continue
        name = str(q.get("name") or "").strip() or f"ai_query_{idx + 1}"
        sites = _clean_str_list(q.get("sites"), fallback=["indeed", "glassdoor", "linkedin"])
        country_raw = q.get("country_indeed")
        country_val = str(country_raw).strip() if country_raw is not None and str(country_raw).strip() else None
        normalized_queries.append(
            {
                "name": name,
                "enabled": _coerce_bool(q.get("enabled"), True),
                "sites": sites,
                "search_term": search_term,
                "location": str(q.get("location") or "").strip(),
                "country_indeed": country_val,
                "is_remote": _coerce_bool(q.get("is_remote"), False),
                "hours_old": _coerce_opt_int(q.get("hours_old"), default=168, min_val=1),
                "results_wanted": _coerce_opt_int(q.get("results_wanted"), default=50, min_val=1),
            }
        )

    jobspy_suggestions = {
        "enabled": _coerce_bool(raw_js.get("enabled"), bool(normalized_queries)),
        "queries": normalized_queries,
    }

    raw_bh = parsed.get("board_harvesting") if isinstance(parsed.get("board_harvesting"), dict) else {}
    board_harvesting_suggestions = {
        "enabled": _coerce_bool(raw_bh.get("enabled"), True),
        "search_queries": _clean_str_list(raw_bh.get("search_queries")),
    }

    raw_settings = parsed.get("settings") if isinstance(parsed.get("settings"), dict) else {}
    existing_settings = current_sources.get("settings") or {}
    settings_suggestions = {
        "max_job_age_days": _coerce_opt_int(
            raw_settings.get("max_job_age_days"),
            default=existing_settings.get("max_job_age_days", 30),
            min_val=1,
            max_val=365,
        ),
    }

    # Validate merged payload against sources.yaml schema without modifying disk or touching api_aggregators.
    candidate_sources = copy.deepcopy(current_sources)
    candidate_pf = dict(candidate_sources.get("public_feeds") or {})
    candidate_pf["enabled"] = public_feeds_suggestions["enabled"]
    candidate_pf["himalayas"] = {
        **(candidate_pf.get("himalayas") or {}),
        **public_feeds_suggestions["himalayas"],
    }
    candidate_pf["remotive"] = {
        **(candidate_pf.get("remotive") or {}),
        **public_feeds_suggestions["remotive"],
    }
    candidate_pf["jobicy"] = {
        **(candidate_pf.get("jobicy") or {}),
        **public_feeds_suggestions["jobicy"],
    }
    candidate_sources["public_feeds"] = candidate_pf
    candidate_sources["jobspy_searches"] = {
        **(candidate_sources.get("jobspy_searches") or {}),
        **jobspy_suggestions,
    }
    candidate_sources["board_harvesting"] = {
        **(candidate_sources.get("board_harvesting") or {}),
        **board_harvesting_suggestions,
    }
    candidate_sources["settings"] = {
        **(candidate_sources.get("settings") or {}),
        **settings_suggestions,
    }

    try:
        config_loader.validate_sources_data(candidate_sources, "ai_populated_sources")
    except config_loader.ConfigValidationError as exc:
        raise ValueError(f"AI sources output failed validation: {exc}") from exc

    return {
        "public_feeds": public_feeds_suggestions,
        "jobspy_searches": jobspy_suggestions,
        "board_harvesting": board_harvesting_suggestions,
        "settings": settings_suggestions,
    }
