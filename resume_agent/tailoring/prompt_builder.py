"""Selection prompt builders for JSON-ID resume tailoring."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from resume_agent.core import resume_bank
from resume_agent.tailoring import fit_scorer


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
