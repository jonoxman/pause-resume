"""Resume layout feasibility, page-overflow, and single-line overflow diagnostics."""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any, Callable, Optional

from resume_agent.core import resume_bank
from resume_agent.tailoring import build_resume

VALID_SUBTABS = (
    "header",
    "experience",
    "education",
    "publications",
    "skills",
    "projects",
    "template",
)

# Visual character budgets calibrated for ~10pt single-column letter resume (~7.3in textwidth)
_MAX_FULL_NAME_CHARS = 45
_MAX_CONTACT_LINE_CHARS = 110
_MAX_HEADER_PAIR_CHARS = 96
_MAX_BULLET_CHARS = 475
_MAX_PUB_TITLE_CHARS = 105
_MAX_PUB_VENUE_CHARS = 75
_MAX_SKILL_ROW_CHARS = 100
_ESTIMATED_CHARS_PER_LINE = 92
_HEURISTIC_LINES_PER_PAGE = 52
_OVERFULL_HBOX_PT_THRESHOLD = 10.0

_OVERFULL_HBOX_RE = re.compile(
    r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\)([^\n]*)"
)
_AT_LINE_RE = re.compile(r"at lines? (\d+)(?:--(\d+))?")


def _visual_len(text: str) -> int:
    """Estimates printed visual character length after stripping LaTeX formatting markup."""
    if not text:
        return 0
    return len(resume_bank.clean_latex_inline(text))


def _select_required_bullets(bullets: tuple[resume_bank.BulletItem, ...]) -> list[str]:
    """Selects required bullets (respecting exclusive_group), or shortest bullet to keep itemize valid."""
    if not bullets:
        return []
    chosen: list[str] = []
    seen_groups: set[str] = set()
    for b in bullets:
        if not b.required:
            continue
        if b.exclusive_group:
            if b.exclusive_group in seen_groups:
                continue
            seen_groups.add(b.exclusive_group)
        chosen.append(b.id)
    if not chosen:
        shortest = min(bullets, key=lambda b: _visual_len(b.text))
        chosen.append(shortest.id)
    return chosen


def _build_minimal_selection(bank: resume_bank.ResumeBank) -> tuple[resume_bank.ResolvedSelection, dict[str, int]]:
    """
    Constructs the minimal required selection from `bank` (only `pinned_sections` and
    pinned/required items, or shortest fallback so a pinned section is not empty).
    Also returns estimated line-weight per pinned section for overflow attribution.
    """
    pinned_set = set(bank.pinned_sections)
    section_weights: dict[str, int] = {}

    experience_ids: list[str] = []
    education_ids: list[str] = []
    project_ids: list[str] = []
    publication_ids: list[str] = []
    selected_bullets: dict[str, list[str]] = {}
    selected_skills_by_cat: dict[str, list[str]] = {}

    if "experience" in pinned_set and bank.experiences:
        pinned_exps = [e for e in bank.experiences if e.pinned]
        chosen_exps = pinned_exps or [
            min(
                bank.experiences,
                key=lambda e: _visual_len(e.company) + _visual_len(e.title) + sum(_visual_len(b.text) for b in e.bullets),
            )
        ]
        weight = 2
        for entry in chosen_exps:
            experience_ids.append(entry.id)
            bids = _select_required_bullets(entry.bullets)
            selected_bullets[entry.id] = bids
            bid_set = set(bids)
            weight += 2 + sum(
                max(1, math.ceil(_visual_len(b.text) / _ESTIMATED_CHARS_PER_LINE))
                for b in entry.bullets
                if b.id in bid_set
            )
        section_weights["experience"] = weight

    if "education" in pinned_set and bank.educations:
        pinned_edus = [e for e in bank.educations if e.pinned]
        chosen_edus = pinned_edus or [
            min(
                bank.educations,
                key=lambda e: _visual_len(e.institution) + _visual_len(e.degree) + _visual_len(e.field) + sum(_visual_len(n) for n in e.notes),
            )
        ]
        weight = 2
        for entry in chosen_edus:
            education_ids.append(entry.id)
            weight += 2 + len(entry.notes)
        section_weights["education"] = weight

    if "publications" in pinned_set and bank.publications:
        pinned_pubs = [p for p in bank.publications if p.pinned]
        chosen_pubs = pinned_pubs or [
            min(
                bank.publications,
                key=lambda p: _visual_len(p.title) + _visual_len(p.authors) + _visual_len(p.venue),
            )
        ]
        weight = 2
        for entry in chosen_pubs:
            publication_ids.append(entry.id)
            weight += 3
        section_weights["publications"] = weight

    if "projects" in pinned_set and bank.projects:
        pinned_projs = [p for p in bank.projects if p.pinned]
        chosen_projs = pinned_projs or [
            min(
                bank.projects,
                key=lambda p: _visual_len(p.name) + sum(_visual_len(b.text) for b in p.bullets),
            )
        ]
        weight = 2
        for entry in chosen_projs:
            project_ids.append(entry.id)
            bids = _select_required_bullets(entry.bullets)
            selected_bullets[entry.id] = bids
            bid_set = set(bids)
            weight += 2 + sum(
                max(1, math.ceil(_visual_len(b.text) / _ESTIMATED_CHARS_PER_LINE))
                for b in entry.bullets
                if b.id in bid_set
            )
        section_weights["projects"] = weight

    if "skills" in pinned_set and bank.skills:
        weight = 2
        any_always = False
        for cat in bank.skill_categories:
            sids = [s.id for s in bank.skills if s.category == cat.id and s.always_include]
            if sids:
                any_always = True
                selected_skills_by_cat[cat.id] = sids
                names = [s.name for s in bank.skills if s.id in set(sids)]
                row_len = _visual_len(cat.label) + 2 + sum(_visual_len(n) + 2 for n in names)
                weight += max(1, math.ceil(row_len / _ESTIMATED_CHARS_PER_LINE))
        if not any_always:
            shortest_skill = min(bank.skills, key=lambda s: _visual_len(s.name))
            selected_skills_by_cat[shortest_skill.category] = [shortest_skill.id]
            weight += 1
        section_weights["skills"] = weight

    selection = resume_bank.ResolvedSelection(
        experience_ids=experience_ids,
        education_ids=education_ids,
        project_ids=project_ids,
        selected_bullets=selected_bullets,
        selected_coursework={},
        selected_skills_by_cat=selected_skills_by_cat,
        publication_ids=publication_ids,
    )
    return selection, section_weights


def _heuristic_minimal_pages(section_weights: dict[str, int]) -> int:
    """Fallback page count estimation when pdflatex is unavailable."""
    total_lines = 3 + sum(section_weights.values())
    return max(1, math.ceil(total_lines / _HEURISTIC_LINES_PER_PAGE))


def _is_pdflatex_missing_error(error_text: str) -> bool:
    lower = (error_text or "").lower()
    return "pdflatex executable not found" in lower or "no such file or directory" in lower


def _map_tex_line_to_subtab(tex_source: str, line_no: Optional[int], bank: resume_bank.ResumeBank) -> str:
    """Maps a 1-based line number in rendered TeX to the most likely Profile subtab."""
    if not line_no or line_no <= 0:
        return "template"
    title_to_sec = {v.strip().lower(): k for k, v in bank.section_titles.items() if v}
    current = "header"
    for idx, raw_line in enumerate(tex_source.splitlines(), start=1):
        if idx > line_no:
            break
        m = re.search(r"\\header\{([^}]*)\}", raw_line)
        if m:
            sec_title = m.group(1).strip().lower()
            if sec_title in title_to_sec:
                current = title_to_sec[sec_title]
            else:
                for sec in resume_bank.ALLOWED_SECTIONS:
                    if sec in sec_title:
                        current = sec
                        break
    return current if current in VALID_SUBTABS else "template"


def _check_single_line_overflows(bank: resume_bank.ResumeBank) -> list[dict[str, Any]]:
    """Checks all bank items (pinned or unpinned) for single-line width overflow."""
    issues: list[dict[str, Any]] = []

    def add(
        subtab: str,
        detail: str,
        *,
        entry_id: Optional[str] = None,
        field: Optional[str] = None,
        bullet_id: Optional[str] = None,
    ) -> None:
        item: dict[str, Any] = {
            "subtab": subtab,
            "kind": "line_overflow",
            "detail": detail,
            "entry_id": entry_id,
            "field": field,
        }
        if bullet_id is not None:
            item["bullet_id"] = bullet_id
        issues.append(item)

    # Header
    name_len = _visual_len(bank.header.full_name)
    if name_len > _MAX_FULL_NAME_CHARS:
        add(
            "header",
            f"Full name ({name_len} chars) may wrap past 1 line.",
            field="full_name",
        )

    contact_parts = [_visual_len(c) for c in bank.header.contact_items] + [
        _visual_len(ln.label) for ln in bank.header.links
    ]
    if contact_parts:
        contact_line_len = sum(contact_parts) + 3 * max(0, len(contact_parts) - 1)
        if contact_line_len > _MAX_CONTACT_LINE_CHARS:
            add(
                "header",
                f"Combined contact/links line ({contact_line_len} chars) exceeds 1-line budget ({_MAX_CONTACT_LINE_CHARS}).",
                field="contact_items",
            )

    # Experience
    for entry in bank.experiences:
        comp_len = _visual_len(entry.company)
        loc_len = _visual_len(entry.location)
        top_len = comp_len + loc_len + 4
        if top_len > _MAX_HEADER_PAIR_CHARS:
            add(
                "experience",
                f"Experience '{entry.id}' company + location ({top_len} chars) exceeds 1 line.",
                entry_id=entry.id,
                field="company" if comp_len >= loc_len else "location",
            )
        title_len = _visual_len(entry.title)
        dates_len = _visual_len(entry.dates)
        sub_len = title_len + dates_len + 4
        if sub_len > _MAX_HEADER_PAIR_CHARS:
            add(
                "experience",
                f"Experience '{entry.id}' title + dates ({sub_len} chars) exceeds 1 line.",
                entry_id=entry.id,
                field="title" if title_len >= dates_len else "dates",
            )
        for bullet in entry.bullets:
            blen = _visual_len(bullet.text)
            if blen > _MAX_BULLET_CHARS:
                add(
                    "experience",
                    f"Experience '{entry.id}' bullet '{bullet.id}' ({blen} chars) exceeds 5 lines.",
                    entry_id=entry.id,
                    field="bullets",
                    bullet_id=bullet.id,
                )

    # Education
    for entry in bank.educations:
        inst_len = _visual_len(entry.institution)
        dates_len = _visual_len(entry.dates)
        top_len = inst_len + dates_len + 4
        if top_len > _MAX_HEADER_PAIR_CHARS:
            add(
                "education",
                f"Education '{entry.id}' institution + dates ({top_len} chars) exceeds 1 line.",
                entry_id=entry.id,
                field="institution" if inst_len >= dates_len else "dates",
            )
        deg_text = f"{entry.degree} in {entry.field}".strip() if entry.field else entry.degree
        deg_len = _visual_len(deg_text)
        loc_len = _visual_len(entry.location)
        sub_len = deg_len + loc_len + 4
        if sub_len > _MAX_HEADER_PAIR_CHARS:
            add(
                "education",
                f"Education '{entry.id}' degree + location ({sub_len} chars) exceeds 1 line.",
                entry_id=entry.id,
                field="degree" if deg_len >= loc_len else "location",
            )

    # Publications
    for pub in bank.publications:
        fmt_extra = (_visual_len(pub.format) + 3) if pub.format else 0
        title_len = _visual_len(pub.title) + fmt_extra
        if title_len > _MAX_PUB_TITLE_CHARS:
            add(
                "publications",
                f"Publication '{pub.id}' title/format ({title_len} chars) exceeds 1 line.",
                entry_id=pub.id,
                field="title",
            )
        venue_len = _visual_len(pub.venue) + fmt_extra
        if venue_len > _MAX_PUB_VENUE_CHARS:
            add(
                "publications",
                f"Publication '{pub.id}' venue ({venue_len} chars) may wrap/collide on the venue line.",
                entry_id=pub.id,
                field="venue",
            )

    # Skills (always_include per category)
    for cat in bank.skill_categories:
        always_names = [
            s.name for s in bank.skills if s.category == cat.id and s.always_include
        ]
        if always_names:
            row_len = _visual_len(cat.label) + 2 + sum(_visual_len(n) + 2 for n in always_names)
            if row_len > _MAX_SKILL_ROW_CHARS:
                add(
                    "skills",
                    f"Skills category '{cat.label}' always-include row ({row_len} chars) exceeds 1 line.",
                    entry_id=cat.id,
                    field="skills",
                )

    # Projects
    for proj in bank.projects:
        name_len = _visual_len(proj.name)
        dates_len = _visual_len(proj.dates or "")
        proj_len = name_len + (dates_len + 4 if proj.dates else 0)
        if proj_len > _MAX_HEADER_PAIR_CHARS:
            add(
                "projects",
                f"Project '{proj.id}' name + dates ({proj_len} chars) exceeds 1 line.",
                entry_id=proj.id,
                field="name" if name_len >= dates_len else "dates",
            )

    return issues


def _pick_offending_subtab(issues: list[dict[str, str]]) -> Optional[str]:
    if not issues:
        return None
    for kind in ("compile_error", "page_overflow", "line_overflow"):
        for issue in issues:
            if issue.get("kind") == kind and issue.get("subtab") in VALID_SUBTABS:
                return issue["subtab"]
    return issues[0].get("subtab")


def evaluate_resume_layout(
    bank_dir: Path,
    *,
    max_pages: int = 1,
    compile_fn: Optional[Callable[[str], Any]] = None,
) -> dict[str, Any]:
    """
    Evaluates minimal pinned resume feasibility and per-item single-line overflow across the bank.
    Gracefully falls back to heuristic line-density estimation when pdflatex is unavailable.
    """
    resolved_max_pages = max(1, int(max_pages))
    resolved_dir = Path(bank_dir)
    issues: list[dict[str, Any]] = []
    minimal_pages: Optional[int] = None

    try:
        bank = resume_bank.load_resume_bank(resolved_dir, validate_latex=True)
    except (resume_bank.ResumeBankValidationError, FileNotFoundError, OSError) as exc:
        msg = str(exc)
        subtab = "template" if "template" in msg.lower() else "header"
        issues.append(
            {
                "subtab": subtab,
                "kind": "compile_error",
                "detail": msg,
                "entry_id": None,
                "field": "content" if subtab == "template" else None,
            }
        )
        return {
            "ok": False,
            "max_pages": resolved_max_pages,
            "minimal_pages": None,
            "offending_subtab": subtab,
            "summary": msg,
            "issues": issues,
        }

    minimal_selection, section_weights = _build_minimal_selection(bank)

    try:
        tex_source = resume_bank.render_resume_tex(bank, minimal_selection)
    except Exception as exc:
        msg = f"Failed to render resume LaTeX: {exc}"
        issues.append(
            {
                "subtab": "template",
                "kind": "compile_error",
                "detail": msg,
                "entry_id": None,
                "field": "content",
            }
        )
        return {
            "ok": False,
            "max_pages": resolved_max_pages,
            "minimal_pages": None,
            "offending_subtab": "template",
            "summary": msg,
            "issues": issues,
        }

    runner = compile_fn if compile_fn is not None else (lambda src: build_resume.compile_tex_source(src, measure_fill=False))
    compile_res = runner(tex_source)

    if isinstance(compile_res, dict):
        c_ok = bool(compile_res.get("ok", False))
        c_pages = int(compile_res.get("pages", 0) or 0)
        c_error = str(compile_res.get("error", "") or "")
        c_log = str(compile_res.get("log_text", "") or "")
    else:
        c_ok = bool(getattr(compile_res, "ok", False))
        c_pages = int(getattr(compile_res, "pages", 0) or 0)
        c_error = str(getattr(compile_res, "error", "") or "")
        c_log = str(getattr(compile_res, "log_text", "") or "")

    if not c_ok:
        if compile_fn is None and _is_pdflatex_missing_error(c_error):
            minimal_pages = _heuristic_minimal_pages(section_weights)
        else:
            issues.append(
                {
                    "subtab": "template",
                    "kind": "compile_error",
                    "detail": c_error or "LaTeX compilation failed for minimal pinned resume.",
                    "entry_id": None,
                    "field": "content",
                }
            )
    else:
        minimal_pages = max(1, c_pages)

    if minimal_pages is not None and minimal_pages > resolved_max_pages:
        top_section = (
            max(section_weights.items(), key=lambda kv: kv[1])[0]
            if section_weights
            else "header"
        )
        issues.append(
            {
                "subtab": top_section,
                "kind": "page_overflow",
                "detail": (
                    f"Minimal pinned resume takes {minimal_pages} page(s), exceeding "
                    f"the {resolved_max_pages}-page limit (heaviest pinned section: {top_section})."
                ),
                "entry_id": None,
                "field": "pinned_sections",
            }
        )

    if c_log:
        for match in _OVERFULL_HBOX_RE.finditer(c_log):
            pts = float(match.group(1))
            if pts > _OVERFULL_HBOX_PT_THRESHOLD:
                line_match = _AT_LINE_RE.search(match.group(2) or "")
                line_no = int(line_match.group(1)) if line_match else None
                subtab = _map_tex_line_to_subtab(tex_source, line_no, bank)
                issues.append(
                    {
                        "subtab": subtab,
                        "kind": "line_overflow",
                        "detail": f"LaTeX Overfull \\hbox ({pts:.1f}pt too wide) in {subtab}.",
                        "entry_id": None,
                        "field": "content" if subtab == "template" else None,
                    }
                )

    issues.extend(_check_single_line_overflows(bank))

    ok = len(issues) == 0
    offending_subtab = _pick_offending_subtab(issues)
    if ok:
        page_label = "1 page" if resolved_max_pages == 1 else f"{resolved_max_pages} pages"
        summary = f"Resume layout fits within {page_label} with no line-overflow issues."
    else:
        extra = f" (+{len(issues) - 1} more issue(s))" if len(issues) > 1 else ""
        summary = f"{issues[0]['detail']}{extra}"

    return {
        "ok": ok,
        "max_pages": resolved_max_pages,
        "minimal_pages": minimal_pages,
        "offending_subtab": offending_subtab,
        "summary": summary,
        "issues": issues,
    }
