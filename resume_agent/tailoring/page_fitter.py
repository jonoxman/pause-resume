"""Deterministic page-fitting and compilation loop for tailored resumes."""

from __future__ import annotations

import logging
from typing import Callable, Optional

import yaml

from resume_agent.core import config_loader, resume_bank
from resume_agent.tailoring import build_resume

logger = logging.getLogger(__name__)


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
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional max_resume_pages load skipped: %s", exc)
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
