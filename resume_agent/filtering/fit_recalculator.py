"""Single-job deterministic and LLM fit recalculation helpers."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core.llm_client import LLMClient, LLMClientError, invoke_llm
from resume_agent.core.models import FilterResult, JobRecord
from resume_agent.core import config_loader, db
from resume_agent.discovery import pay_extractor, prefilter, resume_parser
from resume_agent.tailoring import fit_scorer

DEFAULT_FIT_THRESHOLD = 7
logger = logging.getLogger(__name__)


def _load_job_target(
    conn_or_path: sqlite3.Connection | Path | str | None,
    job_id: int,
) -> tuple[Optional[sqlite3.Connection], Path | str, JobRecord]:
    jid = int(job_id)
    if isinstance(conn_or_path, sqlite3.Connection):
        job = db._fetch_job_row_on_conn(conn_or_path, jid)
        return conn_or_path, db.DEFAULT_DB_PATH, job

    resolved_path: Path | str = db.DEFAULT_DB_PATH if conn_or_path is None else conn_or_path
    job_opt = db.get_job(jid, db_path=resolved_path)
    if job_opt is None:
        raise KeyError(f"Job ID {jid} does not exist in {resolved_path}")
    return None, resolved_path, job_opt


def _resolve_parsed_resume(cfg: Mapping[str, Any]) -> Optional[resume_parser.ParsedResume]:
    explicit_parsed = cfg.get("parsed_resume")
    if isinstance(explicit_parsed, resume_parser.ParsedResume):
        return explicit_parsed

    explicit_bank = cfg.get("resume_bank_dir")
    if explicit_bank is not None:
        bank_dir = Path(explicit_bank)
        if not bank_dir.is_dir():
            raise FileNotFoundError(f"Resume bank directory not found: {bank_dir}")
        return resume_parser.parse_resume_bank(bank_dir)

    default_bank = config_loader.get_default_resume_bank_dir()
    if default_bank.is_dir():
        return resume_parser.parse_resume_bank(default_bank)
    return None


def _load_optional_filter_and_profile(
    cfg: Mapping[str, Any],
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    filter_profile: Optional[dict[str, Any]] = None
    explicit_filters = cfg.get("filters_path")
    filters_file = (
        Path(explicit_filters)
        if explicit_filters is not None
        else config_loader.get_default_filters_path()
    )
    profile_override = cfg.get("profile")
    if filters_file.is_file():
        try:
            _, filter_profile = config_loader.get_active_filter_profile(
                filters_file,
                profile_override=str(profile_override) if profile_override else None,
            )
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional filter profile load skipped: %s", exc)
            filter_profile = None

    candidate_profile: Optional[dict[str, Any]] = None
    explicit_profile = cfg.get("profile_path")
    profile_file = (
        Path(explicit_profile)
        if explicit_profile is not None
        else config_loader.get_default_profile_path()
    )
    if profile_file.is_file():
        try:
            bank_dir = cfg.get("resume_bank_dir")
            candidate_profile = config_loader.load_profile(
                profile_file,
                resume_bank_dir=bank_dir,
            )
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional candidate profile load skipped: %s", exc)
            candidate_profile = None

    return filter_profile, candidate_profile


def _format_deterministic_reason(
    breakdown: Mapping[str, Any],
    *,
    rule_eval: Optional[tuple[str, str]] = None,
) -> str:
    score = float(breakdown["score"])
    bm25_norm = float(breakdown["bm25_norm"])
    skill_norm = float(breakdown["skill_norm"])
    matched_skills = list(breakdown["matched_skills"])
    skill_target = int(breakdown["skill_target"])

    if matched_skills:
        preview = ", ".join(matched_skills[:8])
        extra = f" +{len(matched_skills) - 8} more" if len(matched_skills) > 8 else ""
        skills_desc = f"{len(matched_skills)}/{skill_target} matched ({preview}{extra})"
    else:
        skills_desc = f"0/{skill_target} matched"

    reason = (
        f"Match score {score:.2f} "
        f"(BM25={bm25_norm:.2f} [65%], Skills={skill_norm:.2f} [35%]: {skills_desc})"
    )
    if rule_eval is not None:
        r_status, r_reason = rule_eval
        reason += f"; Prefilter {r_status}: {r_reason}"
    return reason


def recalculate_deterministic_fit(
    conn: sqlite3.Connection | Path | str | None,
    job_id: int,
    config: Optional[Mapping[str, Any]] = None,
) -> FilterResult:
    """
    Computes deterministic BM25 + skill-overlap resume match score and human-readable
    breakdown reason for `job_id`, persists `resume_match_score` and
    `deterministic_fit_reason` on `jobs` without overwriting LLM `fit_score` / `fit_reason`,
    and returns `{"resume_match_score", "deterministic_fit_reason", "job"}`.
    """
    cfg = dict(config) if config is not None else {}
    active_conn, db_path, job = _load_job_target(conn, job_id)
    parsed_resume = _resolve_parsed_resume(cfg)

    if parsed_resume is None:
        score = 0.0
        reason = "Resume bank not found; deterministic score 0.00 (BM25=0.00, Skills=0.00)."
    else:
        raw_text = job.get("raw_text") or ""
        body_text = "\n".join(prefilter._strip_metadata_header(raw_text))
        title_header = prefilter.extract_title_header(job)
        job_text = f"{title_header}\n{body_text}".strip()
        breakdown = resume_parser.compute_resume_match_breakdown(job_text, parsed_resume)
        score = float(breakdown["score"])

        rule_eval: Optional[tuple[str, str]] = None
        filter_profile, candidate_profile = _load_optional_filter_and_profile(cfg)
        if filter_profile is not None:
            rule_eval = prefilter.evaluate_job(
                job,
                filter_profile,
                parsed_resume=parsed_resume,
                candidate_profile=candidate_profile,
            )
        reason = _format_deterministic_reason(breakdown, rule_eval=rule_eval)

    updated_job = db.update_deterministic_fit(
        int(job_id),
        score,
        reason,
        db_path=db_path,
        conn=active_conn,
    )
    return {
        "resume_match_score": float(score),
        "deterministic_fit_reason": reason,
        "job": updated_job,
    }


def _parse_single_fit_response(raw_text: str, target_job_id: int) -> dict[str, Any]:
    """Parses either a JSON array or a single JSON object from an LLM fit-scorer response."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        entries = fit_scorer._extract_json_array(cleaned)
    except (json.JSONDecodeError, ValueError):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"Expected JSON fit score response, got: {cleaned[:120]!r}")
        parsed = json.loads(cleaned[start : end + 1])
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object or array from fit scorer.")
        entries = [parsed]

    for entry in entries:
        try:
            if int(entry.get("db_id", -1)) == int(target_job_id):
                return entry
        except (TypeError, ValueError):
            continue
    if len(entries) == 1:
        return entries[0]
    raise ValueError(f"LLM fit scorer response did not include db_id={target_job_id}.")


def _build_single_job_raw_text(job: JobRecord | Mapping[str, Any]) -> str:
    raw = str(job.get("raw_text") or "").strip()
    header_parts: list[str] = []
    if job.get("company"):
        header_parts.append(f"Company: {job['company']}")
    if job.get("role"):
        header_parts.append(f"Role: {job['role']}")
    if job.get("location"):
        header_parts.append(f"Location: {job['location']}")
    if job.get("canonical_url"):
        header_parts.append(f"URL: {job['canonical_url']}")
    prefix = "\n".join(header_parts)
    if prefix and raw:
        return f"{prefix}\n\n{raw}"
    return raw or prefix or "No job description provided."


def _read_fit_prompt_override(cfg: Mapping[str, Any]) -> Optional[str]:
    prompts_dir = cfg.get("prompts_dir")
    if prompts_dir is not None:
        candidate = Path(prompts_dir) / "fit_scoring.txt"
    else:
        project_root = Path(cfg.get("project_root") or PROJECT_ROOT)
        candidate = project_root / "data" / "prompts" / "fit_scoring.txt"
    if candidate.is_file():
        content = candidate.read_text(encoding="utf-8").strip()
        if content:
            return content
    return None


def recalculate_llm_fit(
    conn: sqlite3.Connection | Path | str | None,
    job_id: int,
    config: Optional[Mapping[str, Any]] = None,
) -> FilterResult:
    """
    Invokes the LLM fit scorer for `job_id`, updates `fit_score` and `fit_reason`,
    and promotes `status` to `AI_FILTER_PASSED` ONLY if previously rejected or
    `PREFILTER_PASSED` and the new score meets/exceeds `fit_threshold` (default 7).
    Never downgrades existing status.
    Returns `{"fit_score", "fit_reason", "status_upgraded", "job"}`.
    """
    cfg = dict(config) if config is not None else {}
    active_conn, db_path, job = _load_job_target(conn, job_id)
    jid = int(job_id)

    explicit_resume_text = cfg.get("resume_text")
    if isinstance(explicit_resume_text, str) and explicit_resume_text.strip():
        resume_text = explicit_resume_text.strip()
    else:
        project_root = Path(cfg.get("project_root") or PROJECT_ROOT)
        resume_text = fit_scorer.load_resume_bank_text(
            resume_bank_dir=cfg.get("resume_bank_dir"),
            project_root=project_root,
        )

    filter_profile, candidate_profile = _load_optional_filter_and_profile(cfg)
    raw_threshold = cfg.get("fit_threshold")
    if raw_threshold is None:
        raw_threshold = cfg.get("min_llm_fit_score")
    if raw_threshold is None and filter_profile is not None:
        raw_threshold = filter_profile.get("min_llm_fit_score")
    fit_threshold = int(raw_threshold) if raw_threshold is not None else DEFAULT_FIT_THRESHOLD

    residence = ""
    auth_countries: list[str] = []
    if isinstance(candidate_profile, dict):
        personal = candidate_profile.get("personal") or {}
        if isinstance(personal, dict):
            c = str(personal.get("country") or "").strip()
            if c.lower() not in {"", "fill_me", "pause_for_human"}:
                residence = c
        work_auth = candidate_profile.get("work_authorization") or {}
        if isinstance(work_auth, dict):
            auth_countries = [
                str(x).strip()
                for x in (work_auth.get("authorized_countries") or ())
                if str(x).strip() and str(x).strip().lower() not in {"", "fill_me", "pause_for_human"}
            ]

    filter_ctx: dict[str, Any] = {
        "min_llm_fit_score": fit_threshold,
        "target_role_summary": (filter_profile or {}).get("target_role_summary", ""),
        "custom_llm_notes": (filter_profile or {}).get("custom_llm_notes", ""),
        "allowed_locations": list((filter_profile or {}).get("allowed_locations") or []),
        "disallowed_locations": list((filter_profile or {}).get("disallowed_locations") or []),
        "residence_country": residence,
        "authorized_countries": auth_countries,
    }

    prompt = fit_scorer._build_batch_prompt(
        resume_text=resume_text,
        filter_ctx=filter_ctx,
        batch_items=[(jid, Path(f"job_{jid}.txt"), _build_single_job_raw_text(job))],
        instructions_override=_read_fit_prompt_override(cfg),
    )

    llm_client = cfg.get("llm_client")
    if llm_client is None:
        settings_path = cfg.get("settings_path")
        settings_cfg = config_loader.load_settings(settings_path, missing_ok=True)
        llm_cfg = settings_cfg.get("llm") or {}
        pipe_cfg = settings_cfg.get("pipeline") or {}
        fit_model = str(
            cfg.get("fit_model")
            or cfg.get("model")
            or pipe_cfg.get("fit_model")
            or llm_cfg.get("fit_model")
            or llm_cfg.get("default_model")
            or fit_scorer.DEFAULT_FIT_MODEL
        )
        cli_command = str(cfg.get("cli_command") or llm_cfg.get("cli_command") or "agy")
        timeout_sec = float(
            cfg.get("timeout_sec")
            or pipe_cfg.get("fit_timeout_sec")
            or fit_scorer.DEFAULT_TIMEOUT_SEC
        )
        llm_client = LLMClient(
            cli_command=cli_command,
            model=fit_model,
            timeout_sec=timeout_sec,
        )

    raw_response = invoke_llm(llm_client, prompt)
    entry = _parse_single_fit_response(raw_response, jid)
    try:
        raw_score = int(entry["score"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid score returned by LLM fit scorer: {entry!r}") from exc

    score = max(1, min(10, raw_score))
    reason = fit_scorer._clean_fit_reason(
        entry.get("reason"),
        "Evaluated by fit scorer.",
        1200,
    )

    raw_pay = str(entry.get("pay") or "").strip()
    if raw_pay:
        pay_info = pay_extractor.extract_compensation(
            raw_pay,
            location=str(job.get("location") or ""),
        )
        if pay_info.get("pay_display"):
            db.update_job_pay(jid, pay_info, db_path=db_path, conn=active_conn)

    updated_job, status_upgraded = db.update_llm_fit(
        jid,
        score,
        reason,
        fit_threshold=fit_threshold,
        db_path=db_path,
        conn=active_conn,
    )
    return {
        "fit_score": int(score),
        "fit_reason": reason,
        "status_upgraded": bool(status_upgraded),
        "job": updated_job,
    }
