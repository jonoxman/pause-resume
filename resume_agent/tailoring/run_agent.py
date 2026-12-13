"""Parallel JSON-ID resume tailoring and deterministic 1-page LaTeX compilation runner."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from resume_agent import PROJECT_ROOT
from resume_agent.apply.llm_client import LLMClient, LLMClientError, invoke_llm
from resume_agent.core import config_loader, db, resume_bank
from resume_agent.core.progress import ProgressReporter
from resume_agent.tailoring import build_resume, fit_scorer

DEFAULT_FIT_MODEL = "gemini-4-hydrogen-low"
DEFAULT_AGENT_MODEL = os.environ.get("RESUME_AGENT_MODEL", "gemini-4-hydrogen-low")
DEFAULT_TAILOR_FALLBACK_MODEL = os.environ.get(
    "RESUME_AGENT_FALLBACK_MODEL",
    "gemini-4-hydrogen-medium",
)
DEFAULT_TAILOR_WORKERS = 3
DEFAULT_TAILOR_BATCH_SIZE = 3
DEFAULT_TAILOR_TIMEOUT_SEC = 120

SUBMITTED_STATUSES = frozenset(
    {"SUBMITTED", "SCREENING", "INTERVIEWING", "OFFER", "REJECTED", "GHOSTED"}
)


class SubmittedJobConfirmationError(RuntimeError):
    """Raised when regenerating a resume for an already-submitted job without confirmation."""

    def __init__(self, job_id: int, current_status: str) -> None:
        self.job_id = int(job_id)
        self.current_status = str(current_status or "SUBMITTED")
        super().__init__(
            f"Job #{self.job_id} is already marked as {self.current_status}. "
            "Pass confirm_submitted=True (or --yes) to regenerate and reset status to TAILORED."
        )

_RATE_LIMIT_RE = re.compile(
    r"(?:\b429\b|rate[\s_-]*limit|too\s+many\s+requests|resource[_\s-]*exhausted)",
    re.IGNORECASE,
)


def _is_rate_limit_output(text: Any) -> bool:
    return bool(text and _RATE_LIMIT_RE.search(str(text)))


class _WorkerRateCooldown:
    """Shared cooldown coordinator preventing worker stampedes on HTTP 429."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until_mono = 0.0

    def wait_if_needed(self) -> None:
        while True:
            with self._lock:
                remaining = self._until_mono - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 1.0))

    def trigger(self, delay_sec: float) -> None:
        with self._lock:
            target = time.monotonic() + max(0.0, float(delay_sec))
            if target > self._until_mono:
                self._until_mono = target


def _parse_job_headers(raw_text: str) -> dict[str, Any]:
    """Extracts pre-populated metadata headers from queue/job_<id>.txt if present."""
    headers: dict[str, Any] = {}
    for line in (raw_text or "").splitlines()[:20]:
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().upper()
        v = val.strip()
        if k in ("COMPANY", "ROLE", "JOB_ID", "FIT_REASON"):
            headers[k.lower()] = v
        elif k == "FIT_SCORE":
            try:
                headers["fit_score"] = int(v)
            except ValueError:
                pass
        elif k == "DB_ID":
            try:
                headers["db_id"] = int(v)
            except ValueError:
                pass
    return headers


def _build_resume_catalog(bank: resume_bank.ResumeBank) -> dict[str, Any]:
    """Builds the compact JSON-serializable resume bank catalog."""
    return {
        "pinned_sections": list(bank.pinned_sections),
        "selection_limits": {
            "max_experience_entries": bank.selection_limits.max_experience_entries,
            "max_bullets_per_experience": bank.selection_limits.max_bullets_per_experience,
            "max_projects": bank.selection_limits.max_projects,
            "max_bullets_per_project": bank.selection_limits.max_bullets_per_project,
            "max_publications": bank.selection_limits.max_publications,
            "max_skills_per_category": bank.selection_limits.max_skills_per_category,
        },
        "experiences": [
            {
                "id": e.id,
                "company": e.company,
                "title": e.title,
                "pinned": e.pinned,
                "bullets": [
                    {
                        "id": b.id,
                        "required": b.required,
                        "exclusive_group": b.exclusive_group,
                        "skills": list(b.skills),
                        "tags": list(b.tags),
                        "text": resume_bank.clean_latex_inline(b.text),
                    }
                    for b in e.bullets
                ],
            }
            for e in bank.experiences
        ],
        "educations": [
            {
                "id": ed.id,
                "institution": ed.institution,
                "degree": f"{ed.degree} in {ed.field}".strip() if ed.field else ed.degree,
                "pinned": ed.pinned,
                "coursework": [
                    {"id": cw.id, "name": cw.name, "tags": list(cw.tags)}
                    for cw in ed.coursework
                ],
            }
            for ed in bank.educations
        ],
        "projects": [
            {
                "id": p.id,
                "name": p.name,
                "pinned": p.pinned,
                "tags": list(p.tags),
                "skills": list(p.skills),
                "bullets": [
                    {
                        "id": b.id,
                        "required": b.required,
                        "exclusive_group": b.exclusive_group,
                        "skills": list(b.skills),
                        "tags": list(b.tags),
                        "text": resume_bank.clean_latex_inline(b.text),
                    }
                    for b in p.bullets
                ],
            }
            for p in bank.projects
        ],
        "publications": [
            {
                "id": p.id,
                "title": resume_bank.clean_latex_inline(p.title),
                "authors": resume_bank.clean_latex_inline(p.authors),
                "venue": resume_bank.clean_latex_inline(p.venue),
                "format": resume_bank.clean_latex_inline(p.format),
                "notes": resume_bank.clean_latex_inline(p.notes),
                "tags": list(p.tags),
                "pinned": p.pinned,
            }
            for p in bank.publications
        ],
        "skills": [
            {
                "id": s.id,
                "name": s.name,
                "category": s.category,
                "tier": s.tier,
                "always_include": s.always_include,
                "aliases": list(s.aliases),
            }
            for s in bank.skills
        ],
    }


def _format_filter_context_header(filter_ctx: Mapping[str, Any]) -> str:
    residence = filter_ctx.get("residence_country") or "Unspecified"
    auth_str = ", ".join(filter_ctx.get("authorized_countries") or []) or "Unspecified"
    allowed_str = ", ".join(filter_ctx.get("allowed_locations") or []) or "Any"
    disallowed_str = ", ".join(filter_ctx.get("disallowed_locations") or []) or "None"
    return (
        f"MIN_LLM_FIT_SCORE: {filter_ctx.get('min_llm_fit_score', 6)}\n"
        f"TARGET_ROLE_SUMMARY: {filter_ctx.get('target_role_summary', '')}\n"
        f"CUSTOM_LLM_NOTES: {filter_ctx.get('custom_llm_notes', '')}\n"
        f"CANDIDATE_RESIDENCE_COUNTRY: {residence}\n"
        f"AUTHORIZED_COUNTRIES: {auth_str}\n"
        f"ALLOWED_LOCATIONS: {allowed_str}\n"
        f"DISALLOWED_LOCATIONS: {disallowed_str}\n\n"
        "HARD GEO-RESIDENCY RULE:\n"
        "- If the posting restricts residency or remote location outside ALLOWED_LOCATIONS and "
        "AUTHORIZED_COUNTRIES/CANDIDATE_RESIDENCE_COUNTRY, or matches DISALLOWED_LOCATIONS, cap score <= 2.\n\n"
    )


def build_selection_prompt(
    bank: resume_bank.ResumeBank,
    job_text: str,
    filter_ctx: Mapping[str, Any],
) -> str:
    """Builds a compact JSON-only ID selection prompt from the modular resume bank."""
    catalog = _build_resume_catalog(bank)
    truncated_jd = fit_scorer.smart_truncate_job_text(job_text, max_chars=4000)

    return (
        "You are a strict technical resume selector.\n"
        "Select ONLY existing IDs from the CANDIDATE RESUME BANK JSON below to best match the job.\n"
        "NEVER invent IDs, never write prose bullets, and never fabricate facts.\n\n"
        + _format_filter_context_header(filter_ctx)
        + "CANDIDATE RESUME BANK (JSON):\n"
        f"{json.dumps(catalog, ensure_ascii=False)}\n\n"
        "TARGET JOB POSTING:\n"
        f"{truncated_jd}\n\n"
        "OUTPUT FORMAT:\n"
        "Return ONLY a single valid JSON object (no markdown fences, no commentary) with priority-ordered ID lists:\n"
        "{\n"
        '  "company": str,\n'
        '  "role": str,\n'
        '  "job_id": str,\n'
        '  "score": int,\n'
        '  "reason": str,\n'
        '  "experience_ids": [str],\n'
        '  "education_ids": [str],\n'
        '  "project_ids": [str],\n'
        '  "selected_publication_ids": [str],\n'
        '  "bullet_ids": [str],\n'
        '  "coursework_ids": [str],\n'
        '  "skill_ids": [str]\n'
        "}\n"
        "Sections in pinned_sections must include >= 1 item when available; unpinned sections may return [] if none fit. "
        'Order each ID list from highest priority to lowest priority. Use "NoID" for job_id if absent.'
    )


def build_batch_selection_prompt(
    bank: resume_bank.ResumeBank,
    batch_jobs: list[tuple[str, Path, str]],
    filter_ctx: Mapping[str, Any],
) -> str:
    """Builds a batched JSON-only ID selection prompt sharing one resume bank catalog."""
    catalog = _build_resume_catalog(bank)
    job_blocks = []
    for key, _job_path, raw_job_text in batch_jobs:
        truncated_jd = fit_scorer.smart_truncate_job_text(raw_job_text, max_chars=4000)
        job_blocks.append(f"=== JOB key={key} ===\n{truncated_jd}")
    jobs_section = "\n\n".join(job_blocks)

    return (
        "You are a strict technical resume selector.\n"
        "For EACH job below, select ONLY existing IDs from the CANDIDATE RESUME BANK JSON below.\n"
        "NEVER invent IDs, never write prose bullets, and never fabricate facts.\n\n"
        + _format_filter_context_header(filter_ctx)
        + "CANDIDATE RESUME BANK (JSON):\n"
        f"{json.dumps(catalog, ensure_ascii=False)}\n\n"
        "TARGET JOB POSTINGS:\n"
        f"{jobs_section}\n\n"
        "OUTPUT FORMAT:\n"
        "Return ONLY a valid JSON array of objects (no markdown fences, no commentary), one per job key:\n"
        "[\n"
        "  {\n"
        '    "key": str,\n'
        '    "company": str,\n'
        '    "role": str,\n'
        '    "job_id": str,\n'
        '    "score": int,\n'
        '    "reason": str,\n'
        '    "experience_ids": [str],\n'
        '    "education_ids": [str],\n'
        '    "project_ids": [str],\n'
        '    "selected_publication_ids": [str],\n'
        '    "bullet_ids": [str],\n'
        '    "coursework_ids": [str],\n'
        '    "skill_ids": [str]\n'
        "  }\n"
        "]\n"
        "Sections in pinned_sections must include >= 1 item when available; unpinned sections may return [] if none fit. "
        'Order each ID list from highest priority to lowest priority. Use "NoID" for job_id if absent.'
    )


def _parse_selection_json(raw_text: str) -> dict[str, Any]:
    """Parses a JSON object from LLM selection output, stripping optional markdown fences."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from tailoring selector, got {type(parsed).__name__}.")
    return parsed


def _parse_batch_selection_json(raw_text: str) -> list[dict[str, Any]]:
    """Parses a JSON array of selection objects from batched LLM output."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("[")
        end = cleaned.rfind("]")
        if start != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise
    if not isinstance(parsed, list):
        raise ValueError(f"Expected JSON array from batched tailoring selector, got {type(parsed).__name__}.")
    return [item for item in parsed if isinstance(item, dict)]


def _has_usable_selection_ids(bank: resume_bank.ResumeBank, raw_selection: dict[str, Any]) -> bool:
    valid_ids = (
        set(bank.experience_by_id())
        | set(bank.project_by_id())
        | set(bank.publication_by_id())
        | set(bank.skill_by_id())
        | {b.id for e in (*bank.experiences, *bank.projects) for b in e.bullets}
    )
    for key in (
        "experience_ids",
        "project_ids",
        "selected_publication_ids",
        "publication_ids",
        "bullet_ids",
        "skill_ids",
    ):
        raw_list = raw_selection.get(key)
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, str) and item.strip() in valid_ids:
                    return True
    return False


def _invoke_parsed_with_backoff(
    client: Any,
    prompt: str,
    parser: Callable[[str], Any],
    *,
    cooldown: _WorkerRateCooldown,
    max_retries: int = 2,
    retry_base_delay_sec: float = 2.0,
) -> Any:
    for attempt in range(max_retries + 1):
        cooldown.wait_if_needed()
        try:
            raw_resp = invoke_llm(client, prompt)
            return parser(raw_resp)
        except LLMClientError as exc:
            if _is_rate_limit_output(exc) and attempt < max_retries:
                delay = max(0.0, float(retry_base_delay_sec)) * (2**attempt) + random.uniform(0.0, 0.5)
                cooldown.trigger(delay)
                if delay > 0:
                    time.sleep(delay)
                continue
            raise
    raise LLMClientError("Selection LLM exhausted retries.")


def _invoke_selection_with_backoff(
    client: Any,
    prompt: str,
    *,
    cooldown: _WorkerRateCooldown,
    max_retries: int = 2,
    retry_base_delay_sec: float = 2.0,
) -> dict[str, Any]:
    return _invoke_parsed_with_backoff(
        client,
        prompt,
        _parse_selection_json,
        cooldown=cooldown,
        max_retries=max_retries,
        retry_base_delay_sec=retry_base_delay_sec,
    )


def _invoke_batch_selection_with_backoff(
    client: Any,
    prompt: str,
    *,
    cooldown: _WorkerRateCooldown,
    max_retries: int = 2,
    retry_base_delay_sec: float = 2.0,
) -> list[dict[str, Any]]:
    return _invoke_parsed_with_backoff(
        client,
        prompt,
        _parse_batch_selection_json,
        cooldown=cooldown,
        max_retries=max_retries,
        retry_base_delay_sec=retry_base_delay_sec,
    )


def _remove_bullet_from_selection(
    sel: resume_bank.ResolvedSelection,
    entry_id: str,
    bullet_id: str,
) -> bool:
    bullets = sel.selected_bullets.get(entry_id)
    if not bullets or bullet_id not in bullets or len(bullets) <= 1:
        return False
    bullets.remove(bullet_id)
    return True


def fit_and_compile_selection(
    bank: resume_bank.ResumeBank,
    initial_selection: resume_bank.ResolvedSelection,
    *,
    compile_fn: Callable[[str], build_resume.CompileResult] = build_resume.compile_tex_source,
    max_pages: Optional[int] = None,
) -> tuple[str, build_resume.CompileResult, resume_bank.ResolvedSelection]:
    """
    Renders and compiles `initial_selection`, deterministically trimming lowest-priority
    optional content when `pages > effective_max_pages` and promoting backup bullets /
    `generic_fill` skills when `pages == effective_max_pages` and
    `fill_ratio < bank.selection_limits.min_page_fill_ratio`.
    """
    if max_pages is None:
        try:
            settings_cfg = config_loader.load_settings(missing_ok=True)
            effective_max_pages = config_loader.get_effective_max_resume_pages(settings_cfg)
        except Exception:
            effective_max_pages = 1
    else:
        effective_max_pages = max(1, int(max_pages))

    sel = initial_selection.copy()
    tex = resume_bank.render_resume_tex(bank, sel)
    res = compile_fn(tex)
    if not res.ok:
        return tex, res, sel

    # 1. Deterministic overflow trimming (pages > effective_max_pages)
    if res.pages > effective_max_pages:
        # 1a. Drop lowest-priority optional bullets first (never required bullets, keep >= 1 per entry)
        for _kind, entry_id, bullet_id in sel.optional_bullet_priority:
            if res.pages <= effective_max_pages:
                break
            if _remove_bullet_from_selection(sel, entry_id, bullet_id):
                cand_tex = resume_bank.render_resume_tex(bank, sel)
                cand_res = compile_fn(cand_tex)
                tex, res = cand_tex, cand_res
                if not res.ok:
                    return tex, res, sel

        # 1b. Drop lowest-priority optional coursework
        for edu_id, cw_id in sel.optional_coursework_priority:
            if res.pages <= effective_max_pages:
                break
            cws = sel.selected_coursework.get(edu_id)
            if cws and cw_id in cws:
                cws.remove(cw_id)
                cand_tex = resume_bank.render_resume_tex(bank, sel)
                cand_res = compile_fn(cand_tex)
                tex, res = cand_tex, cand_res
                if not res.ok:
                    return tex, res, sel

        # 1c. Drop lowest-priority optional non-always_include skills
        skill_map = bank.skill_by_id()
        for sid in sel.optional_skill_priority:
            if res.pages <= effective_max_pages:
                break
            sk = skill_map.get(sid)
            if sk and sid in sel.selected_skills_by_cat.get(sk.category, []):
                sel.selected_skills_by_cat[sk.category].remove(sid)
                cand_tex = resume_bank.render_resume_tex(bank, sel)
                cand_res = compile_fn(cand_tex)
                tex, res = cand_tex, cand_res
                if not res.ok:
                    return tex, res, sel

        # 1d. Drop lowest-priority non-pinned project (keep >= 1 if section is pinned)
        proj_sec_pinned = "projects" in bank.pinned_sections
        for pid in sel.optional_project_priority:
            if res.pages <= effective_max_pages:
                break
            if proj_sec_pinned and len(sel.project_ids) <= 1:
                break
            if pid in sel.project_ids:
                sel.project_ids.remove(pid)
                cand_tex = resume_bank.render_resume_tex(bank, sel)
                cand_res = compile_fn(cand_tex)
                tex, res = cand_tex, cand_res
                if not res.ok:
                    return tex, res, sel

        # 1e. Drop lowest-priority non-pinned publication (keep >= 1 if section is pinned)
        pub_sec_pinned = "publications" in bank.pinned_sections
        for pid in sel.optional_publication_priority:
            if res.pages <= effective_max_pages:
                break
            if pub_sec_pinned and len(sel.publication_ids) <= 1:
                break
            if pid in sel.publication_ids:
                sel.publication_ids.remove(pid)
                cand_tex = resume_bank.render_resume_tex(bank, sel)
                cand_res = compile_fn(cand_tex)
                tex, res = cand_tex, cand_res
                if not res.ok:
                    return tex, res, sel

        return tex, res, sel

    # 2. Deterministic underfill promotion (pages == effective_max_pages and fill_ratio < threshold)
    min_fill = bank.selection_limits.min_page_fill_ratio
    if res.pages == effective_max_pages and res.fill_ratio is not None and res.fill_ratio < min_fill:
        exp_map = bank.experience_by_id()
        proj_map = bank.project_by_id()

        # 2a. Promote backup bullets (respecting exclusive_group and max_bullets_per_*)
        for kind, entry_id, bullet_id in sel.backup_bullets:
            if res.fill_ratio is not None and res.fill_ratio >= min_fill:
                break
            entry = exp_map.get(entry_id) if kind == "experience" else proj_map.get(entry_id)
            if entry is None:
                continue
            current_ids = sel.selected_bullets.get(entry_id, [])
            max_b = (
                bank.selection_limits.max_bullets_per_experience
                if kind == "experience"
                else bank.selection_limits.max_bullets_per_project
            )
            if len(current_ids) >= max_b:
                continue
            cand_bullet = next((b for b in entry.bullets if b.id == bullet_id), None)
            if cand_bullet is None or bullet_id in current_ids:
                continue
            if cand_bullet.exclusive_group:
                active_groups = {
                    b.exclusive_group
                    for b in entry.bullets
                    if b.id in current_ids and b.exclusive_group
                }
                if cand_bullet.exclusive_group in active_groups:
                    continue

            trial_sel = sel.copy()
            trial_ids = set(current_ids) | {bullet_id}
            trial_sel.selected_bullets[entry_id] = [b.id for b in entry.bullets if b.id in trial_ids]
            trial_tex = resume_bank.render_resume_tex(bank, trial_sel)
            trial_res = compile_fn(trial_tex)
            if trial_res.ok and 1 <= trial_res.pages <= effective_max_pages:
                sel, tex, res = trial_sel, trial_tex, trial_res

        # 2b. Promote backup generic_fill skills (respecting max_tier3_total and max_skills_per_category)
        skill_map = bank.skill_by_id()
        for sid in sel.backup_generic_skills:
            if res.fill_ratio is not None and res.fill_ratio >= min_fill:
                break
            sk = skill_map.get(sid)
            if sk is None:
                continue
            cat_list = sel.selected_skills_by_cat.get(sk.category, [])
            if sid in cat_list or len(cat_list) >= bank.selection_limits.max_skills_per_category:
                continue
            if sk.tier == 3:
                cur_tier3 = sum(
                    1
                    for sids in sel.selected_skills_by_cat.values()
                    for existing_id in sids
                    if existing_id in skill_map and skill_map[existing_id].tier == 3
                )
                if cur_tier3 >= bank.skills_rules.max_tier3_total:
                    continue

            trial_sel = sel.copy()
            trial_sel.selected_skills_by_cat.setdefault(sk.category, []).append(sid)
            trial_tex = resume_bank.render_resume_tex(bank, trial_sel)
            trial_res = compile_fn(trial_tex)
            if trial_res.ok and 1 <= trial_res.pages <= effective_max_pages:
                sel, tex, res = trial_sel, trial_tex, trial_res

    return tex, res, sel


def _load_pipeline_runtime_defaults(
    settings_path: Optional[Path | str] = None,
    *,
    operations_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Loads optional concurrency/batch/model defaults from settings.yaml without failing if missing."""
    defaults: dict[str, Any] = {
        "tailor_max_workers": DEFAULT_TAILOR_WORKERS,
        "tailor_batch_size": 3,
        "tailor_timeout_sec": DEFAULT_TAILOR_TIMEOUT_SEC,
        "fit_batch_size": fit_scorer.DEFAULT_BATCH_SIZE,
        "fit_max_workers": fit_scorer.DEFAULT_FIT_MAX_WORKERS,
        "fit_model": DEFAULT_FIT_MODEL,
        "tailor_model": DEFAULT_AGENT_MODEL,
        "tailor_fallback_model": DEFAULT_TAILOR_FALLBACK_MODEL,
        "cli_command": "agy",
        "max_resume_pages": 1,
    }
    try:
        resolved_cfg = settings_path if settings_path is not None else operations_path
        settings_cfg = config_loader.load_settings(resolved_cfg, missing_ok=True)
        pipe = settings_cfg.get("pipeline") or {}
        llm_cfg = settings_cfg.get("llm") or {}
        defaults["tailor_max_workers"] = int(pipe.get("tailor_max_workers", DEFAULT_TAILOR_WORKERS))
        defaults["tailor_batch_size"] = int(pipe.get("tailor_batch_size", 3))
        defaults["tailor_timeout_sec"] = float(pipe.get("tailor_timeout_sec", DEFAULT_TAILOR_TIMEOUT_SEC))
        defaults["fit_batch_size"] = int(pipe.get("fit_batch_size", fit_scorer.DEFAULT_BATCH_SIZE))
        defaults["fit_max_workers"] = int(pipe.get("fit_max_workers", fit_scorer.DEFAULT_FIT_MAX_WORKERS))
        defaults["fit_model"] = str(pipe.get("fit_model") or DEFAULT_FIT_MODEL)
        defaults["tailor_model"] = str(pipe.get("tailor_model") or DEFAULT_AGENT_MODEL)
        defaults["tailor_fallback_model"] = str(
            pipe.get("tailor_fallback_model") or DEFAULT_TAILOR_FALLBACK_MODEL
        )
        defaults["cli_command"] = str(llm_cfg.get("cli_command") or "agy")
        defaults["max_resume_pages"] = config_loader.get_effective_max_resume_pages(settings_cfg)
    except Exception:
        pass
    return defaults


def _clean_str(val: Any, default: str, max_len: int = 120) -> str:
    txt = re.sub(r"\s+", " ", str(val if val is not None else "")).strip()
    return txt[:max_len] if txt else default


def run_headless_agent(
    *,
    model: Optional[str] = None,
    tailor_model: Optional[str] = None,
    tailor_fallback_model: Optional[str] = None,
    fit_model: Optional[str] = None,
    skip_fit_prepass: bool = True,
    run_fit_prepass: bool = False,
    resume_bank_dir: Optional[Path | str] = None,
    queue_dir: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
    workers: Optional[int] = None,
    batch_size: Optional[int] = None,
    fit_batch_size: Optional[int] = None,
    fit_max_workers: Optional[int] = None,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    retry_base_delay_sec: float = 2.0,
    timeout_sec: Optional[int | float] = None,
    fit_llm_client: Optional[Any] = None,
    tailor_llm_client: Optional[Any] = None,
    fallback_llm_client: Optional[Any] = None,
    compile_fn: Optional[Callable[[str], build_resume.CompileResult]] = None,
    max_pages: Optional[int] = None,
) -> int:
    if workers is not None and (isinstance(workers, bool) or int(workers) < 1):
        raise ValueError(f"--workers must be an integer >= 1, got {workers!r}.")
    if batch_size is not None and (isinstance(batch_size, bool) or int(batch_size) < 1):
        raise ValueError(f"--batch-size must be an integer >= 1, got {batch_size!r}.")

    resolved_queue_dir = (
        Path(queue_dir).resolve() if queue_dir is not None else (PROJECT_ROOT / "queue")
    )
    resolved_db_path = (
        Path(db_path).resolve() if db_path is not None else (PROJECT_ROOT / "data" / "jobs.db")
    )
    resolved_output_dir = (
        Path(output_dir).resolve()
        if output_dir is not None
        else (PROJECT_ROOT / "tailored_resumes")
    )
    resolved_bank_dir = fit_scorer._resolve_resume_bank_dir(
        project_root=PROJECT_ROOT,
        resume_bank_dir=resume_bank_dir,
    )
    effective_settings_path = settings_path if settings_path is not None else operations_path
    runtime_defaults = _load_pipeline_runtime_defaults(effective_settings_path)
    effective_max_pages = (
        max(1, int(max_pages))
        if max_pages is not None
        else int(runtime_defaults["max_resume_pages"])
    )
    primary_model = (tailor_model or model or runtime_defaults["tailor_model"]).strip()
    effective_fallback_model = (
        tailor_fallback_model
        if tailor_fallback_model is not None
        else runtime_defaults["tailor_fallback_model"]
    )
    effective_fit_model = (
        fit_model if fit_model is not None else runtime_defaults["fit_model"]
    ).strip()
    effective_cli = str(runtime_defaults["cli_command"])
    effective_workers = max(
        1,
        int(workers) if workers is not None else int(runtime_defaults["tailor_max_workers"]),
    )
    effective_batch_size = max(
        1,
        int(batch_size) if batch_size is not None else int(runtime_defaults["tailor_batch_size"]),
    )
    effective_fit_batch = max(
        1,
        int(fit_batch_size) if fit_batch_size is not None else int(runtime_defaults["fit_batch_size"]),
    )
    effective_fit_workers = max(
        1,
        int(fit_max_workers) if fit_max_workers is not None else int(runtime_defaults["fit_max_workers"]),
    )

    effective_timeout = (
        float(timeout_sec)
        if timeout_sec is not None
        else float(runtime_defaults["tailor_timeout_sec"])
    )

    bank = resume_bank.load_resume_bank(resolved_bank_dir)

    if run_fit_prepass or (not skip_fit_prepass):
        fit_scorer.score_staged_queue(
            queue_dir=resolved_queue_dir,
            db_path=resolved_db_path,
            output_dir=resolved_output_dir,
            resume_bank_dir=resolved_bank_dir,
            fit_model=effective_fit_model,
            batch_size=effective_fit_batch,
            max_workers=effective_fit_workers,
            llm_client=fit_llm_client,
            project_root=PROJECT_ROOT,
            settings_path=effective_settings_path,
            cli_command=effective_cli,
            retry_base_delay_sec=retry_base_delay_sec,
        )

    surviving_jobs = (
        sorted(resolved_queue_dir.glob("job_*.txt"))
        if resolved_queue_dir.exists()
        else []
    )
    if not surviving_jobs:
        print("No staged jobs found in 'queue\\job_*.txt'. Run prep_batch.bat first.", flush=True)
        return 0

    filter_ctx = fit_scorer.parse_filter_context(
        resolved_queue_dir,
        project_root=PROJECT_ROOT,
    )
    min_score = int(filter_ctx.get("min_llm_fit_score", 6))

    primary_client = tailor_llm_client if tailor_llm_client is not None else LLMClient(
        cli_command=effective_cli,
        model=primary_model,
        timeout_sec=effective_timeout,
    )
    fb_client = None
    if effective_fallback_model and effective_fallback_model.strip() and effective_fallback_model.strip() != primary_model:
        fb_client = fallback_llm_client if fallback_llm_client is not None else LLMClient(
            cli_command=effective_cli,
            model=effective_fallback_model.strip(),
            timeout_sec=effective_timeout,
        )

    active_compile_fn = compile_fn or (
        lambda tex: build_resume.compile_tex_source(tex, work_dir_parent=resolved_output_dir)
    )

    total = len(surviving_jobs)
    pool_workers = min(effective_workers, total)
    reporter = ProgressReporter("Tailor", total)
    reporter.start(f"workers={pool_workers}, model={primary_model}")

    cooldown = _WorkerRateCooldown()
    db_sync_lock = threading.Lock()
    overall_rc = 0
    rc_lock = threading.Lock()

    def _process_one_job(
        job_path: Path,
        preselected: Optional[dict[str, Any]] = None,
    ) -> int:
        if not job_path.is_file():
            reporter.advance(1, detail=f"{job_path.name} -> skipped (missing)")
            return 0

        raw_job_text = job_path.read_text(encoding="utf-8", errors="replace")
        headers = _parse_job_headers(raw_job_text)
        db_id = headers.get("db_id") or build_resume._infer_db_id(None, str(job_path))

        company = _clean_str(headers.get("company"), "Unknown", 120)
        role = _clean_str(headers.get("role"), "Unknown", 120)
        job_id = _clean_str(headers.get("job_id"), "NoID", 80)
        score = headers.get("fit_score")
        reason = fit_scorer._clean_fit_reason(headers.get("fit_reason"), "Selected via resume bank.", 1200)

        raw_selection: Optional[dict[str, Any]] = preselected
        last_err: Optional[Exception] = None

        if raw_selection is None:
            prompt = build_selection_prompt(bank, raw_job_text, filter_ctx)
            try:
                cand = _invoke_selection_with_backoff(
                    primary_client,
                    prompt,
                    cooldown=cooldown,
                    retry_base_delay_sec=retry_base_delay_sec,
                )
                if _has_usable_selection_ids(bank, cand) or (
                    score is None and cand.get("score") is not None and int(cand["score"]) < min_score
                ):
                    raw_selection = cand
                else:
                    last_err = ValueError("Selection JSON contained zero valid bank IDs.")
            except (LLMClientError, ValueError, json.JSONDecodeError, TypeError) as exc:
                last_err = exc

            if raw_selection is None and fb_client is not None:
                try:
                    cand = _invoke_selection_with_backoff(
                        fb_client,
                        prompt,
                        cooldown=cooldown,
                        retry_base_delay_sec=retry_base_delay_sec,
                    )
                    if _has_usable_selection_ids(bank, cand) or (
                        score is None and cand.get("score") is not None and int(cand["score"]) < min_score
                    ):
                        raw_selection = cand
                        last_err = None
                    else:
                        last_err = ValueError("Fallback selection JSON contained zero valid bank IDs.")
                except (LLMClientError, ValueError, json.JSONDecodeError, TypeError) as exc:
                    last_err = exc

        if raw_selection is None:
            err_msg = f"SELECTION_ERROR: {last_err}"
            with db_sync_lock:
                build_resume.mark_tailoring_failed(
                    db_id=db_id,
                    job_file=job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=int(score) if score is not None else 0,
                    reason=err_msg[:180],
                    note=err_msg[:240],
                    db_path=resolved_db_path,
                    output_dir=resolved_output_dir,
                    skip_csv=True,
                )
            reporter.advance(1, detail=f"{job_path.name} -> FAILED ({str(last_err)[:50]})")
            return 1

        if headers.get("company") is None and raw_selection.get("company"):
            company = _clean_str(raw_selection.get("company"), company, 120)
        if headers.get("role") is None and raw_selection.get("role"):
            role = _clean_str(raw_selection.get("role"), role, 120)
        if headers.get("job_id") is None and raw_selection.get("job_id"):
            job_id = _clean_str(raw_selection.get("job_id"), job_id, 80)
        if headers.get("fit_reason") is None and raw_selection.get("reason"):
            reason = fit_scorer._clean_fit_reason(raw_selection.get("reason"), reason, 1200)
        if score is None:
            try:
                score = max(1, min(10, int(raw_selection.get("score", min_score))))
            except (TypeError, ValueError):
                score = min_score

        if int(score) < min_score:
            with db_sync_lock:
                build_resume.mark_job_skipped(
                    db_id=db_id,
                    job_file=job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=int(score),
                    reason=reason,
                    db_path=resolved_db_path,
                    output_dir=resolved_output_dir,
                    skip_csv=True,
                )
            reporter.advance(1, detail=f"{job_path.name} -> REJECTED_LLM fit={score}")
            return 0

        resolved = resume_bank.resolve_selection(bank, raw_selection)
        final_tex, compile_res, _final_sel = fit_and_compile_selection(
            bank,
            resolved,
            compile_fn=active_compile_fn,
            max_pages=effective_max_pages,
        )

        if not compile_res.ok or compile_res.pdf_bytes is None:
            err_reason = compile_res.error or "LATEX_ERROR: compilation failed"
            with db_sync_lock:
                build_resume.mark_tailoring_failed(
                    db_id=db_id,
                    job_file=job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=int(score),
                    reason=err_reason[:180],
                    note=err_reason[:240],
                    db_path=resolved_db_path,
                    output_dir=resolved_output_dir,
                    skip_csv=True,
                )
            reporter.advance(1, detail=f"{job_path.name} -> FAILED ({err_reason[:50]})")
            return 1

        if compile_res.pages < 1 or compile_res.pages > effective_max_pages:
            ov_reason = (
                f"OVERFLOW: Compiled PDF is {compile_res.pages} pages "
                f"(limit {effective_max_pages}) after trimming optional items"
            )
            with db_sync_lock:
                build_resume.mark_tailoring_failed(
                    db_id=db_id,
                    job_file=job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=int(score),
                    reason=ov_reason,
                    note=ov_reason,
                    db_path=resolved_db_path,
                    output_dir=resolved_output_dir,
                    skip_csv=True,
                )
            reporter.advance(1, detail=f"{job_path.name} -> FAILED (overflow {compile_res.pages}p)")
            return 1

        with db_sync_lock:
            build_resume.save_compiled_resume(
                tex_source=final_tex,
                pdf_bytes=compile_res.pdf_bytes,
                db_id=db_id,
                job_file=job_path,
                company=company,
                role=role,
                job_id=job_id,
                score=int(score),
                reason=reason,
                db_path=resolved_db_path,
                output_dir=resolved_output_dir,
                skip_csv=True,
            )
        reporter.advance(1, detail=f"{job_path.name} -> TAILORED fit={score}")
        return 0

    def _process_batch(batch_paths: list[Path]) -> int:
        if len(batch_paths) <= 1:
            return _process_one_job(batch_paths[0])

        batch_jobs: list[tuple[str, Path, str]] = []
        for jp in batch_paths:
            if not jp.is_file():
                continue
            raw_txt = jp.read_text(encoding="utf-8", errors="replace")
            hdrs = _parse_job_headers(raw_txt)
            key = str(hdrs.get("db_id") or build_resume._infer_db_id(None, str(jp)) or jp.stem)
            batch_jobs.append((key, jp, raw_txt))

        if len(batch_jobs) <= 1:
            rc = 0
            for jp in batch_paths:
                rc = max(rc, _process_one_job(jp))
            return rc

        by_key: dict[str, dict[str, Any]] = {}
        try:
            batch_prompt = build_batch_selection_prompt(bank, batch_jobs, filter_ctx)
            items = _invoke_batch_selection_with_backoff(
                primary_client,
                batch_prompt,
                cooldown=cooldown,
                retry_base_delay_sec=retry_base_delay_sec,
            )
            for item in items:
                k = str(item.get("key") or "").strip()
                if k:
                    by_key[k] = item
        except (LLMClientError, ValueError, json.JSONDecodeError, TypeError):
            by_key = {}

        batch_rc = 0
        for key, jp, _ in batch_jobs:
            cand = by_key.get(key)
            if cand is not None and _has_usable_selection_ids(bank, cand):
                job_rc = _process_one_job(jp, preselected=cand)
            else:
                job_rc = _process_one_job(jp)
            if job_rc != 0:
                batch_rc = job_rc
        return batch_rc

    batches = [
        surviving_jobs[i : i + effective_batch_size]
        for i in range(0, len(surviving_jobs), effective_batch_size)
    ]
    batch_pool_workers = min(effective_workers, len(batches))
    if batch_pool_workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=batch_pool_workers) as executor:
            futures = [executor.submit(_process_batch, b) for b in batches]
            for fut in concurrent.futures.as_completed(futures):
                rc = fut.result()
                if rc != 0:
                    with rc_lock:
                        overall_rc = rc
    else:
        for b in batches:
            rc = _process_batch(b)
            if rc != 0:
                overall_rc = rc

    if resolved_db_path.exists():
        db.export_summary_csv(
            csv_path=resolved_output_dir / "batch_summary.csv",
            db_path=resolved_db_path,
        )

    reporter.finish(f"rc={overall_rc}")
    return overall_rc


def tailor_single_job(
    job_id: int,
    *,
    db_path: Optional[Path | str] = None,
    resume_bank_dir: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    model: Optional[str] = None,
    tailor_fallback_model: Optional[str] = None,
    confirm_submitted: bool = False,
    tailor_llm_client: Optional[Any] = None,
    fallback_llm_client: Optional[Any] = None,
    compile_fn: Optional[Callable[[str], build_resume.CompileResult]] = None,
    max_pages: Optional[int] = None,
) -> dict[str, Any]:
    """Tailors and compiles a resume within the configured page limit for a single DB job ID."""
    resolved_db = Path(db_path).resolve() if db_path is not None else (PROJECT_ROOT / "data" / "jobs.db")
    resolved_output = (
        Path(output_dir).resolve() if output_dir is not None else (PROJECT_ROOT / "tailored_resumes")
    )
    resolved_bank_dir = fit_scorer._resolve_resume_bank_dir(
        project_root=PROJECT_ROOT,
        resume_bank_dir=resume_bank_dir,
    )

    job = db.get_job(job_id, db_path=resolved_db)
    if job is None:
        raise KeyError(f"Job {job_id} not found.")

    current_status = str(job.get("status") or "").strip().upper()
    has_applied_at = bool((job.get("applied_at") or "").strip())
    if not confirm_submitted and (has_applied_at or current_status in SUBMITTED_STATUSES):
        raise SubmittedJobConfirmationError(job_id=job_id, current_status=current_status or "SUBMITTED")

    runtime_defaults = _load_pipeline_runtime_defaults(settings_path)
    effective_max_pages = (
        max(1, int(max_pages))
        if max_pages is not None
        else int(runtime_defaults["max_resume_pages"])
    )
    primary_model = (model or runtime_defaults["tailor_model"]).strip()
    effective_fallback = (
        tailor_fallback_model
        if tailor_fallback_model is not None
        else runtime_defaults["tailor_fallback_model"]
    )
    effective_cli = str(runtime_defaults["cli_command"])

    bank = resume_bank.load_resume_bank(resolved_bank_dir)
    filter_ctx = fit_scorer.parse_filter_context(
        PROJECT_ROOT / "queue",
        project_root=PROJECT_ROOT,
        filters_path=filters_path,
        profile_path=profile_path,
    )

    raw_text = str(job.get("raw_text") or "").strip()
    if not raw_text:
        raw_text = (
            f"Company: {job.get('company') or 'Unknown'}\n"
            f"Role: {job.get('role') or 'Unknown'}\n"
            f"Location: {job.get('location') or 'Unknown'}\n"
        )

    effective_timeout = float(runtime_defaults["tailor_timeout_sec"])
    primary_client = tailor_llm_client if tailor_llm_client is not None else LLMClient(
        cli_command=effective_cli,
        model=primary_model,
        timeout_sec=effective_timeout,
    )
    fb_client = None
    if effective_fallback and effective_fallback.strip() and effective_fallback.strip() != primary_model:
        fb_client = fallback_llm_client if fallback_llm_client is not None else LLMClient(
            cli_command=effective_cli,
            model=effective_fallback.strip(),
            timeout_sec=effective_timeout,
        )

    cooldown = _WorkerRateCooldown()
    prompt = build_selection_prompt(bank, raw_text, filter_ctx)
    raw_selection: Optional[dict[str, Any]] = None
    last_err: Optional[Exception] = None

    try:
        cand = _invoke_selection_with_backoff(primary_client, prompt, cooldown=cooldown)
        if _has_usable_selection_ids(bank, cand):
            raw_selection = cand
        else:
            last_err = ValueError("Selection JSON contained zero valid bank IDs.")
    except (LLMClientError, ValueError, json.JSONDecodeError, TypeError) as exc:
        last_err = exc

    if raw_selection is None and fb_client is not None:
        try:
            cand = _invoke_selection_with_backoff(fb_client, prompt, cooldown=cooldown)
            if _has_usable_selection_ids(bank, cand):
                raw_selection = cand
                last_err = None
            else:
                last_err = ValueError("Fallback selection JSON contained zero valid bank IDs.")
        except (LLMClientError, ValueError, json.JSONDecodeError, TypeError) as exc:
            last_err = exc

    if raw_selection is None:
        raise RuntimeError(f"SELECTION_ERROR: {last_err}")

    company = _clean_str(job.get("company") or raw_selection.get("company"), "Unknown", 120)
    role = _clean_str(job.get("role") or raw_selection.get("role"), "Unknown", 120)
    external_job_id = _clean_str(job.get("external_job_id") or raw_selection.get("job_id"), "NoID", 80)
    reason = fit_scorer._clean_fit_reason(
        raw_selection.get("reason") or job.get("fit_reason"),
        "Selected via resume bank.",
        1200,
    )
    try:
        score = max(1, min(10, int(raw_selection.get("score") or job.get("fit_score") or 6)))
    except (TypeError, ValueError):
        score = 6

    active_compile_fn = compile_fn or (
        lambda tex: build_resume.compile_tex_source(tex, work_dir_parent=resolved_output)
    )
    resolved_sel = resume_bank.resolve_selection(bank, raw_selection)
    rendered_tex, compile_res, _fit_note = fit_and_compile_selection(
        bank,
        resolved_sel,
        compile_fn=active_compile_fn,
        max_pages=effective_max_pages,
    )
    if (
        not compile_res.ok
        or not (1 <= compile_res.pages <= effective_max_pages)
        or not compile_res.pdf_bytes
    ):
        err_detail = compile_res.error or (
            f"Compiled PDF is {compile_res.pages} pages (limit {effective_max_pages})"
            if compile_res.ok
            else "compile failed"
        )
        raise RuntimeError(f"LATEX_COMPILE_ERROR: {err_detail}")

    build_resume.save_compiled_resume(
        tex_source=rendered_tex,
        pdf_bytes=compile_res.pdf_bytes,
        db_id=job_id,
        job_file=None,
        company=company,
        role=role,
        job_id=external_job_id,
        score=score,
        reason=reason,
        db_path=resolved_db,
        output_dir=resolved_output,
        skip_csv=False,
    )
    return db.get_job_detail(job_id, db_path=resolved_db) or {}


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="JSON-Selection Resume Bank Tailoring & Fitting Runner")
    parser.add_argument("--model", default=None, help="Alias/override for --tailor-model")
    parser.add_argument(
        "--tailor-model",
        default=None,
        help=f"Primary model for JSON ID selection (default: {DEFAULT_AGENT_MODEL})",
    )
    parser.add_argument(
        "--tailor-fallback-model",
        default=None,
        help=f"Fallback model on invalid JSON selection (default: settings.yaml or {DEFAULT_TAILOR_FALLBACK_MODEL})",
    )
    parser.add_argument(
        "--fit-model",
        default=None,
        help=f"Model for batched JSON fit-scoring pre-pass (default: settings.yaml or {DEFAULT_FIT_MODEL})",
    )
    parser.add_argument(
        "--run-fit-prepass",
        action="store_true",
        help="Run the batched LLM fit-scoring pre-pass before tailoring (disabled by default)",
    )
    parser.add_argument(
        "--skip-fit-prepass",
        action="store_true",
        help="Accepted no-op for backwards compatibility; tailoring-only is the default",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help=f"Max parallel tailoring workers (default: settings.yaml tailor_max_workers or {DEFAULT_TAILOR_WORKERS})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help=f"Jobs per batched tailoring LLM call (default: settings.yaml tailor_batch_size or {DEFAULT_TAILOR_BATCH_SIZE})",
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml",
    )
    parser.add_argument(
        "--operations-path",
        default=None,
        help="Deprecated alias for --settings-path",
    )
    parser.add_argument(
        "--resume-bank-dir",
        default=None,
        help="Path to resume_bank/ directory (default: user_data/resume_bank/)",
    )
    parser.add_argument(
        "--queue-dir",
        default=None,
        help="Path to queue directory containing staged job_*.txt files",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite jobs database",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Path to tailored_resumes output directory",
    )
    parser.add_argument(
        "--job-id",
        type=int,
        action="append",
        default=None,
        help="Tailor a specific DB job ID directly (repeatable; bypasses queue/ and min_llm_fit_score)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm regenerating already-submitted jobs without interactive prompt",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.job_id:
        for target_id in args.job_id:
            try:
                tailor_single_job(
                    target_id,
                    db_path=args.db_path,
                    resume_bank_dir=args.resume_bank_dir,
                    output_dir=args.output_dir,
                    settings_path=args.settings_path or args.operations_path,
                    model=args.tailor_model or args.model,
                    tailor_fallback_model=args.tailor_fallback_model,
                    confirm_submitted=args.yes,
                )
            except SubmittedJobConfirmationError as exc:
                ans = input(
                    f"Job #{exc.job_id} is already marked as {exc.current_status}. "
                    "Regenerate anyway and reset status to TAILORED? [y/N]: "
                ).strip().lower()
                if ans in {"y", "yes"}:
                    tailor_single_job(
                        target_id,
                        db_path=args.db_path,
                        resume_bank_dir=args.resume_bank_dir,
                        output_dir=args.output_dir,
                        settings_path=args.settings_path or args.operations_path,
                        model=args.tailor_model or args.model,
                        tailor_fallback_model=args.tailor_fallback_model,
                        confirm_submitted=True,
                    )
                else:
                    print(f"Skipped Job #{exc.job_id}.", flush=True)
        return 0

    return run_headless_agent(
        model=args.model,
        tailor_model=args.tailor_model,
        tailor_fallback_model=args.tailor_fallback_model,
        fit_model=args.fit_model,
        skip_fit_prepass=not args.run_fit_prepass,
        run_fit_prepass=args.run_fit_prepass,
        workers=args.workers,
        batch_size=args.batch_size,
        resume_bank_dir=args.resume_bank_dir,
        queue_dir=args.queue_dir,
        db_path=args.db_path,
        output_dir=args.output_dir,
        settings_path=args.settings_path,
        operations_path=args.operations_path,
    )


if __name__ == "__main__":
    raise SystemExit(main())
