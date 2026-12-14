"""Constraint solver and page-budget selection trimming for the resume bank."""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Optional, Sequence

from resume_agent.core.resume_bank.loader import clean_latex_inline
from resume_agent.core.resume_bank.models import (
    ALLOWED_SECTIONS,
    BulletItem,
    ResolvedSelection,
    ResumeBank,
    ResumeBankValidationError,
    SkillItem,
)
from resume_agent.core.resume_bank.renderer import render_resume_tex


def _clean_id_list(raw_val: Any) -> list[str]:
    if not isinstance(raw_val, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_val:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
    return out


def _select_entry_bullets(
    entry_kind: str,
    entry_id: str,
    bullets: tuple[BulletItem, ...],
    bullet_rank: dict[str, int],
    max_bullets: int,
) -> tuple[list[str], list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """
    Selects bullets for one entry enforcing `required`, `exclusive_group`, and `max_bullets`.
    Returns:
      - selected_ids (in original YAML order)
      - optional_selected_low_to_high: [(entry_kind, entry_id, bullet_id), ...]
      - backup_bullets_high_to_low: [(entry_kind, entry_id, bullet_id), ...]
    """
    yaml_index = {b.id: idx for idx, b in enumerate(bullets)}

    # Group resolution: if any bullet in a group is required, keep required; otherwise keep highest priority
    group_winner: dict[str, str] = {}
    for b in bullets:
        if not b.exclusive_group:
            continue
        grp = b.exclusive_group
        if grp not in group_winner:
            group_winner[grp] = b.id
            continue
        cur = next(x for x in bullets if x.id == group_winner[grp])
        if b.required and not cur.required:
            group_winner[grp] = b.id
        elif b.required == cur.required:
            b_rank = bullet_rank.get(b.id, 10_000 + yaml_index[b.id])
            c_rank = bullet_rank.get(cur.id, 10_000 + yaml_index[cur.id])
            if b_rank < c_rank:
                group_winner[grp] = b.id

    eligible: list[BulletItem] = []
    for b in bullets:
        if b.exclusive_group and group_winner.get(b.exclusive_group) != b.id:
            continue
        eligible.append(b)

    required_ids = [b.id for b in eligible if b.required]
    optional_eligible = [b for b in eligible if not b.required]
    optional_sorted_high = sorted(
        optional_eligible,
        key=lambda b: (bullet_rank.get(b.id, 10_000 + yaml_index[b.id]), yaml_index[b.id]),
    )

    cap = max(len(required_ids), max_bullets)
    remaining_slots = max(0, cap - len(required_ids))

    # Prefer explicitly LLM-ranked optional bullets first; fill remaining slots up to cap in YAML order
    explicitly_chosen = [b for b in optional_sorted_high if b.id in bullet_rank][:remaining_slots]
    if not bullet_rank:
        explicitly_chosen = optional_sorted_high[:remaining_slots]
    chosen_opt_ids = {b.id for b in explicitly_chosen}

    selected_set = set(required_ids) | chosen_opt_ids
    # Guarantee at least 1 bullet if available
    if not selected_set and eligible:
        selected_set.add(optional_sorted_high[0].id if optional_sorted_high else eligible[0].id)

    selected_yaml_order = [b.id for b in bullets if b.id in selected_set]

    opt_selected_low = [
        (entry_kind, entry_id, b.id)
        for b in reversed(optional_sorted_high)
        if b.id in selected_set
    ]
    backup_high = [
        (entry_kind, entry_id, b.id)
        for b in optional_sorted_high
        if b.id not in selected_set
    ]
    return selected_yaml_order, opt_selected_low, backup_high


def _collect_substantiated_skills(
    bank: ResumeBank,
    exp_ids: Sequence[str],
    proj_ids: Sequence[str],
    selected_bullets: Mapping[str, Sequence[str]],
) -> set[str]:
    """Identifies skill IDs substantiated by selected experience/project entries or bullet text."""
    substantiated: set[str] = set()
    bullet_texts_lower: list[str] = []

    exp_map = bank.experience_by_id()
    for eid in exp_ids:
        entry = exp_map.get(eid)
        if not entry:
            continue
        chosen = set(selected_bullets.get(eid, ()))
        for b in entry.bullets:
            if b.id in chosen:
                substantiated.update(b.skills)
                bullet_texts_lower.append(clean_latex_inline(b.text).lower())

    proj_map = bank.project_by_id()
    for pid in proj_ids:
        entry = proj_map.get(pid)
        if not entry:
            continue
        substantiated.update(entry.skills)
        chosen = set(selected_bullets.get(pid, ()))
        for b in entry.bullets:
            if b.id in chosen:
                substantiated.update(b.skills)
                bullet_texts_lower.append(clean_latex_inline(b.text).lower())

    combined_text = "\n".join(bullet_texts_lower)
    for sk in bank.skills:
        if sk.id in substantiated:
            continue
        terms = [clean_latex_inline(sk.name).lower(), *(a.lower() for a in sk.aliases)]
        for term in terms:
            if not term:
                continue
            escaped = re.escape(term)
            prefix = r"(?<![a-z0-9])" if term[0].isalnum() else ""
            suffix = r"(?![a-z0-9])" if term[-1].isalnum() else ""
            if re.search(f"{prefix}{escaped}{suffix}", combined_text):
                substantiated.add(sk.id)
                break

    return substantiated


def resolve_selection(bank: ResumeBank, raw_selection: Mapping[str, Any]) -> ResolvedSelection:
    """
    Validates LLM-returned JSON IDs against `bank`, rejects hallucinated IDs, and enforces
    pinned/required/exclusive_group/always_include/max_tier3_total/prefer_substantiated/generic_fill rules.
    """
    exp_map = bank.experience_by_id()
    edu_map = bank.education_by_id()
    proj_map = bank.project_by_id()
    pub_map = bank.publication_by_id()
    skill_map = bank.skill_by_id()
    valid_bullet_ids = {
        b.id
        for entry in (*bank.experiences, *bank.projects)
        for b in entry.bullets
    }
    valid_cw_ids = {cw.id for ed in bank.educations for cw in ed.coursework}

    rejected_ids: list[str] = []

    def _filter_valid(raw_key: str, valid_set: Mapping[str, Any] | set[str]) -> list[str]:
        valid_out: list[str] = []
        for item in _clean_id_list(raw_selection.get(raw_key)):
            if item in valid_set:
                valid_out.append(item)
            else:
                rejected_ids.append(item)
        return valid_out

    req_exp_ids = _filter_valid("experience_ids", exp_map)
    req_edu_ids = _filter_valid("education_ids", edu_map)
    req_proj_ids = _filter_valid("project_ids", proj_map)
    raw_pub_key = "selected_publication_ids" if "selected_publication_ids" in raw_selection else "publication_ids"
    req_pub_ids = _filter_valid(raw_pub_key, pub_map)
    req_bullet_ids = _filter_valid("bullet_ids", valid_bullet_ids)
    req_skill_ids = _filter_valid("skill_ids", skill_map)
    req_cw_ids = _filter_valid("coursework_ids", valid_cw_ids)

    bullet_rank = {bid: idx for idx, bid in enumerate(req_bullet_ids)}

    exp_pinned_sec = "experience" in bank.pinned_sections
    edu_pinned_sec = "education" in bank.pinned_sections
    proj_pinned_sec = "projects" in bank.pinned_sections
    pub_pinned_sec = "publications" in bank.pinned_sections
    skills_pinned_sec = "skills" in bank.pinned_sections

    # Experience selection (pinned always included, keep YAML display order)
    pinned_exps = [e.id for e in bank.experiences if e.pinned]
    chosen_exp_set = set(pinned_exps)
    max_exps = max(len(pinned_exps), bank.selection_limits.max_experience_entries)
    for eid in req_exp_ids:
        if len(chosen_exp_set) >= max_exps:
            break
        chosen_exp_set.add(eid)
    if not req_exp_ids and (exp_pinned_sec or "experience_ids" not in raw_selection):
        for e in bank.experiences:
            if len(chosen_exp_set) >= max_exps:
                break
            chosen_exp_set.add(e.id)
    selected_exp_ids = [e.id for e in bank.experiences if e.id in chosen_exp_set]

    # Education selection (pinned always included; fallback to pinned or first when pinned/omitted)
    pinned_edus = [e.id for e in bank.educations if e.pinned]
    chosen_edu_set = set(pinned_edus) | set(req_edu_ids)
    if not chosen_edu_set and bank.educations and (edu_pinned_sec or "education_ids" not in raw_selection):
        chosen_edu_set.add(bank.educations[0].id)
    selected_edu_ids = [e.id for e in bank.educations if e.id in chosen_edu_set]

    # Coursework selection per selected education
    cw_rank = {cid: idx for idx, cid in enumerate(req_cw_ids)}
    selected_coursework: dict[str, list[str]] = {}
    optional_cw_priority: list[tuple[str, str]] = []
    for ed_id in selected_edu_ids:
        ed = edu_map[ed_id]
        chosen_cws = [cw.id for cw in ed.coursework if cw.id in cw_rank]
        selected_coursework[ed_id] = chosen_cws
        for cid in sorted(chosen_cws, key=lambda c: cw_rank[c], reverse=True):
            optional_cw_priority.append((ed_id, cid))

    # Project selection (pinned always included, plus highest-priority non-pinned up to max_projects)
    pinned_projs = [p.id for p in bank.projects if p.pinned]
    chosen_proj_order: list[str] = list(pinned_projs)
    max_projs = max(len(pinned_projs), bank.selection_limits.max_projects)
    for pid in req_proj_ids:
        if len(chosen_proj_order) >= max_projs:
            break
        if pid not in chosen_proj_order:
            chosen_proj_order.append(pid)
    if not req_proj_ids and (proj_pinned_sec or "project_ids" not in raw_selection):
        for p in bank.projects:
            if len(chosen_proj_order) >= max_projs:
                break
            if p.id not in chosen_proj_order:
                chosen_proj_order.append(p.id)
    # Preserve YAML order for pinned; selected optional projects follow in YAML or priority order
    chosen_proj_set = set(chosen_proj_order)
    selected_proj_ids = [p.id for p in bank.projects if p.id in chosen_proj_set]
    optional_proj_priority = [
        pid for pid in reversed(chosen_proj_order) if not proj_map[pid].pinned
    ]

    # Publication selection (pinned always included, plus highest-priority non-pinned up to max_publications)
    pinned_pubs = [p.id for p in bank.publications if p.pinned]
    chosen_pub_order: list[str] = list(pinned_pubs)
    max_pubs = max(len(pinned_pubs), bank.selection_limits.max_publications)
    for pid in req_pub_ids:
        if len(chosen_pub_order) >= max_pubs:
            break
        if pid not in chosen_pub_order:
            chosen_pub_order.append(pid)
    has_pub_key = "selected_publication_ids" in raw_selection or "publication_ids" in raw_selection
    if not req_pub_ids and (pub_pinned_sec or not has_pub_key):
        for p in bank.publications:
            if len(chosen_pub_order) >= max_pubs:
                break
            if p.id not in chosen_pub_order:
                chosen_pub_order.append(p.id)
    chosen_pub_set = set(chosen_pub_order)
    selected_pub_ids = [p.id for p in bank.publications if p.id in chosen_pub_set]
    optional_pub_priority = [
        pid for pid in reversed(chosen_pub_order) if not pub_map[pid].pinned
    ]

    # Bullets per selected experience & project
    selected_bullets: dict[str, list[str]] = {}
    all_opt_bullets_low: list[tuple[str, str, str]] = []
    all_backup_bullets_high: list[tuple[str, str, str]] = []

    for eid in selected_exp_ids:
        sel, opt_low, bkp_high = _select_entry_bullets(
            "experience",
            eid,
            exp_map[eid].bullets,
            bullet_rank,
            bank.selection_limits.max_bullets_per_experience,
        )
        selected_bullets[eid] = sel
        all_opt_bullets_low.extend(opt_low)
        all_backup_bullets_high.extend(bkp_high)

    for pid in selected_proj_ids:
        sel, opt_low, bkp_high = _select_entry_bullets(
            "project",
            pid,
            proj_map[pid].bullets,
            bullet_rank,
            bank.selection_limits.max_bullets_per_project,
        )
        selected_bullets[pid] = sel
        all_opt_bullets_low.extend(opt_low)
        all_backup_bullets_high.extend(bkp_high)

    # Global ordering of optional bullets (lowest priority across all entries first)
    all_opt_bullets_low.sort(
        key=lambda item: bullet_rank.get(item[2], 10_000),
        reverse=True,
    )
    all_backup_bullets_high.sort(
        key=lambda item: bullet_rank.get(item[2], 10_000),
    )

    # Skills selection with anti-stuffing rules
    substantiated = _collect_substantiated_skills(bank, selected_exp_ids, selected_proj_ids, selected_bullets)
    skill_rank = {sid: idx for idx, sid in enumerate(req_skill_ids)}

    def _skill_sort_key(sk: SkillItem) -> tuple[int, int, int, int, int, int]:
        # Higher priority first: always_include -> substantiated (when prefer_substantiated) -> lower tier -> LLM rank -> YAML order
        is_always = 0 if sk.always_include else 1
        is_sub = 0 if (bank.skills_rules.prefer_substantiated and sk.id in substantiated) else 1
        req_pos = skill_rank.get(sk.id, 10_000)
        in_llm = 0 if sk.id in skill_rank else 1
        yaml_pos = bank.skills.index(sk)
        return (is_always, is_sub, sk.tier, in_llm, req_pos, yaml_pos)

    ordered_candidates = sorted(bank.skills, key=_skill_sort_key)
    selected_skills_by_cat: dict[str, list[str]] = {c.id: [] for c in bank.skill_categories}
    selected_skill_set: set[str] = set()
    tier3_count = 0
    max_tier3 = bank.skills_rules.max_tier3_total
    max_per_cat = bank.selection_limits.max_skills_per_category

    # Pass 1: always_include skills
    for sk in ordered_candidates:
        if not sk.always_include:
            continue
        if len(selected_skills_by_cat[sk.category]) >= max_per_cat:
            continue
        selected_skills_by_cat[sk.category].append(sk.id)
        selected_skill_set.add(sk.id)
        if sk.tier == 3:
            tier3_count += 1

    # Pass 2: LLM-requested or substantiated skills (respecting tier3 cap & prefer_substantiated)
    for sk in ordered_candidates:
        if sk.id in selected_skill_set:
            continue
        # Only include if LLM requested OR substantiated (reserve generic_fill-only for underfill unless requested)
        is_requested = sk.id in skill_rank
        is_substantiated = sk.id in substantiated
        if not (is_requested or is_substantiated):
            continue
        # When prefer_substantiated is enabled, disallow unsubstantiated Tier 3 stuffing unless generic_fill is needed later
        if bank.skills_rules.prefer_substantiated and sk.tier == 3 and not is_substantiated:
            continue
        if sk.tier == 3 and tier3_count >= max_tier3:
            continue
        if len(selected_skills_by_cat[sk.category]) >= max_per_cat:
            continue
        selected_skills_by_cat[sk.category].append(sk.id)
        selected_skill_set.add(sk.id)
        if sk.tier == 3:
            tier3_count += 1

    # Pass 3: Backup generic_fill skills (available for sparse-page promotion)
    backup_generic_skills: list[str] = []
    for sk in ordered_candidates:
        if sk.id in selected_skill_set:
            continue
        if not sk.generic_fill:
            continue
        if sk.tier == 3 and tier3_count >= max_tier3:
            continue
        backup_generic_skills.append(sk.id)

    optional_skill_priority = [
        sk.id
        for sk in reversed(ordered_candidates)
        if sk.id in selected_skill_set and not sk.always_include
    ]

    if skills_pinned_sec and ordered_candidates and not any(selected_skills_by_cat.values()):
        fallback_sk = ordered_candidates[0]
        selected_skills_by_cat.setdefault(fallback_sk.category, []).append(fallback_sk.id)

    return ResolvedSelection(
        experience_ids=selected_exp_ids,
        education_ids=selected_edu_ids,
        project_ids=selected_proj_ids,
        publication_ids=selected_pub_ids,
        selected_bullets=selected_bullets,
        selected_coursework=selected_coursework,
        selected_skills_by_cat=selected_skills_by_cat,
        rejected_ids=rejected_ids,
        optional_bullet_priority=all_opt_bullets_low,
        backup_bullets=all_backup_bullets_high,
        backup_generic_skills=backup_generic_skills,
        optional_project_priority=optional_proj_priority,
        optional_publication_priority=optional_pub_priority,
        optional_coursework_priority=optional_cw_priority,
        optional_skill_priority=optional_skill_priority,
    )


def build_all_selection(bank: ResumeBank) -> ResolvedSelection:
    """Builds a selection containing every entry, bullet, coursework item, and skill in YAML order."""
    selected_bullets: dict[str, list[str]] = {}
    for exp in bank.experiences:
        selected_bullets[exp.id] = [b.id for b in exp.bullets]
    for proj in bank.projects:
        selected_bullets[proj.id] = [b.id for b in proj.bullets]

    selected_coursework: dict[str, list[str]] = {
        ed.id: [cw.id for cw in ed.coursework] for ed in bank.educations
    }

    selected_skills_by_cat: dict[str, list[str]] = {c.id: [] for c in bank.skill_categories}
    for sk in bank.skills:
        selected_skills_by_cat.setdefault(sk.category, []).append(sk.id)

    return ResolvedSelection(
        experience_ids=[e.id for e in bank.experiences],
        education_ids=[e.id for e in bank.educations],
        project_ids=[p.id for p in bank.projects],
        publication_ids=[p.id for p in bank.publications],
        selected_bullets=selected_bullets,
        selected_coursework=selected_coursework,
        selected_skills_by_cat=selected_skills_by_cat,
    )


def fit_selection_to_max_pages(
    bank: ResumeBank,
    initial_selection: ResolvedSelection,
    *,
    max_pages: int,
    compile_fn: Callable[[str], tuple[bytes, int, Optional[float]]],
) -> tuple[bytes, int, Optional[float], ResolvedSelection]:
    """
    Compiles `initial_selection` via `compile_fn` and, when `pages > max_pages`,
    deterministically drops non-pinned/optional content in priority order:
      1. Non-required optional bullets (keeping >= 1 bullet per entry)
      2. Unpinned/optional projects and publications (respecting pinned_sections)
      3. Optional non-pinned experience/education items and optional coursework
      4. Non-`always_include` skills
    until `pages <= max_pages` or no droppable optional items remain.
    """
    page_limit = max(1, int(max_pages))
    sel = initial_selection.copy()
    tex = render_resume_tex(bank, sel)
    pdf_bytes, pages, fill_ratio = compile_fn(tex)
    if pages <= page_limit:
        return pdf_bytes, pages, fill_ratio, sel

    def _recompile() -> None:
        nonlocal pdf_bytes, pages, fill_ratio
        cand_tex = render_resume_tex(bank, sel)
        pdf_bytes, pages, fill_ratio = compile_fn(cand_tex)

    # 1. Drop non-required optional bullets (never required bullets; keep >= 1 per entry)
    for _kind, entry_id, bullet_id in sel.optional_bullet_priority:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        bullets = sel.selected_bullets.get(entry_id)
        if bullets and bullet_id in bullets and len(bullets) > 1:
            bullets.remove(bullet_id)
            _recompile()

    # 2a. Drop unpinned/optional projects (keep >= 1 if section is pinned)
    proj_sec_pinned = "projects" in bank.pinned_sections
    for pid in sel.optional_project_priority:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        if proj_sec_pinned and len(sel.project_ids) <= 1:
            break
        if pid in sel.project_ids:
            sel.project_ids.remove(pid)
            sel.selected_bullets.pop(pid, None)
            _recompile()

    # 2b. Drop unpinned/optional publications (keep >= 1 if section is pinned)
    pub_sec_pinned = "publications" in bank.pinned_sections
    for pid in sel.optional_publication_priority:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        if pub_sec_pinned and len(sel.publication_ids) <= 1:
            break
        if pid in sel.publication_ids:
            sel.publication_ids.remove(pid)
            _recompile()

    # 3a. Drop optional non-pinned experience items (keep >= 1 if section is pinned)
    exp_map = bank.experience_by_id()
    exp_sec_pinned = "experience" in bank.pinned_sections
    for eid in [x for x in reversed(sel.experience_ids) if x in exp_map and not exp_map[x].pinned]:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        if exp_sec_pinned and len(sel.experience_ids) <= 1:
            break
        sel.experience_ids.remove(eid)
        sel.selected_bullets.pop(eid, None)
        _recompile()

    # 3b. Drop optional coursework, then optional non-pinned education items
    for edu_id, cw_id in sel.optional_coursework_priority:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        cws = sel.selected_coursework.get(edu_id)
        if cws and cw_id in cws:
            cws.remove(cw_id)
            _recompile()

    edu_map = bank.education_by_id()
    edu_sec_pinned = "education" in bank.pinned_sections
    for eid in [x for x in reversed(sel.education_ids) if x in edu_map and not edu_map[x].pinned]:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        if edu_sec_pinned and len(sel.education_ids) <= 1:
            break
        sel.education_ids.remove(eid)
        sel.selected_coursework.pop(eid, None)
        _recompile()

    # 4. Drop non-always_include skills (keep >= 1 if skills section is pinned)
    skill_map = bank.skill_by_id()
    skills_sec_pinned = "skills" in bank.pinned_sections
    for sid in sel.optional_skill_priority:
        if pages <= page_limit:
            return pdf_bytes, pages, fill_ratio, sel
        sk = skill_map.get(sid)
        if sk and sid in sel.selected_skills_by_cat.get(sk.category, []):
            if skills_sec_pinned and sum(len(v) for v in sel.selected_skills_by_cat.values()) <= 1:
                break
            sel.selected_skills_by_cat[sk.category].remove(sid)
            _recompile()

    return pdf_bytes, pages, fill_ratio, sel
