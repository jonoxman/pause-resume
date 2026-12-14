"""Deterministic LaTeX rendering and publication author formatting for the resume bank."""

from __future__ import annotations

import re
from typing import Any, Optional

from resume_agent.core.resume_bank.loader import clean_latex_inline
from resume_agent.core.resume_bank.models import (
    ALLOWED_SECTIONS,
    EducationEntry,
    ExperienceEntry,
    ProjectEntry,
    PublicationItem,
    ResolvedSelection,
    ResumeBank,
    ResumeBankValidationError,
    SkillItem,
)


def _split_latex_comma_list(text: str) -> list[str]:
    """Splits a comma-separated LaTeX string without breaking {...} groups."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
            buf.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            item = "".join(buf).strip()
            if item:
                items.append(item)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _split_outer_latex_wrapper(text: str) -> Optional[tuple[str, str, str]]:
    """If `text` is wrapped in a single `\\cmd{...}` or `{...}` group, returns (prefix, inner, suffix)."""
    s = text.strip()
    if not s.endswith("}"):
        return None
    m = re.match(r"^(\\[a-zA-Z]+\*?\{|\{)", s)
    if not m:
        return None
    open_end = m.end()
    depth = 1
    i = open_end
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                if i == n - 1:
                    return s[:open_end], s[open_end:i], "}"
                return None
        i += 1
    return None


def _first_initial_token(token: str) -> str:
    """Shortens a first-name token (possibly wrapped in LaTeX) to a single initial like `J.`."""
    wrapped = _split_outer_latex_wrapper(token)
    if wrapped is not None:
        prefix, inner, suffix = wrapped
        return f"{prefix}{_first_initial_token(inner)}{suffix}"
    plain = clean_latex_inline(token)
    for ch in plain:
        if ch.isalnum():
            return f"{ch.upper()}."
    return token


def _shorten_author_to_initial(author: str) -> str:
    """Shortens an author's given name(s) to a single initial while preserving outer LaTeX wrappers."""
    s = (author or "").strip()
    if not s:
        return s
    wrapped = _split_outer_latex_wrapper(s)
    if wrapped is not None:
        prefix, inner, suffix = wrapped
        return f"{prefix}{_shorten_author_to_initial(inner)}{suffix}"

    plain_lower = clean_latex_inline(s).lower().rstrip(".")
    if plain_lower in ("et al", "and others"):
        return s

    if "," in s:
        last_part, first_part = s.split(",", 1)
        first_tokens = first_part.strip().split()
        if first_tokens:
            return f"{last_part.strip()}, {_first_initial_token(first_tokens[0])}"
        return s

    tokens = s.split()
    if len(tokens) < 2:
        return s
    return f"{_first_initial_token(tokens[0])} {tokens[-1]}"


def _extract_name_parts(plain_name: str) -> tuple[str, str]:
    """Extracts (first_name, last_name) from a plain-text author or user name."""
    cleaned = re.sub(r"[*†‡§]+$", "", (plain_name or "").strip()).strip()
    if not cleaned:
        return "", ""
    if "," in cleaned:
        last_part, first_part = cleaned.split(",", 1)
        first_tokens = first_part.strip().split()
        last_tokens = last_part.strip().split()
        return (first_tokens[0] if first_tokens else ""), (last_tokens[-1] if last_tokens else "")
    tokens = cleaned.split()
    if len(tokens) == 1:
        return "", tokens[0]
    return tokens[0], tokens[-1]


def _is_initial_token(token: str) -> bool:
    stripped = token.rstrip(".")
    return len(stripped) == 1 and stripped.isalpha()


def _is_user_author(author: str, user_full_name: str) -> bool:
    """Returns True if `author` matches `user_full_name` (full or initial+last, case-insensitive)."""
    user_plain = clean_latex_inline(user_full_name)
    auth_plain = clean_latex_inline(author)
    if not user_plain or not auth_plain:
        return False
    if auth_plain.lower() == user_plain.lower():
        return True
    u_first, u_last = _extract_name_parts(user_plain)
    a_first, a_last = _extract_name_parts(auth_plain)
    if not u_last or not a_last or u_last.lower() != a_last.lower():
        return False
    if not u_first or not a_first:
        return False
    if a_first.lower() == u_first.lower():
        return True
    if _is_initial_token(a_first) and a_first[0].lower() == u_first[0].lower():
        return True
    if _is_initial_token(u_first) and u_first[0].lower() == a_first[0].lower():
        return True
    return False


def _render_kept_authors(authors: list[str], kept_indices: list[int]) -> str:
    """Renders kept author indices in order, placing `\\textit{et al.}` at the end when any author is omitted."""
    parts = [authors[idx] for idx in kept_indices]
    if len(kept_indices) < len(authors):
        parts.append(r"\textit{et al.}")
    return ", ".join(parts)


def format_publication_authors_for_line(
    authors: str,
    venue: str = "",
    format_label: str = "",
    user_full_name: str = "",
    max_line_units: float = 95.0,
) -> str:
    """
    Formats comma-separated publication authors to fit on a single line alongside the venue:
    1. If all full author names + venue fit, display all full names.
    2. Otherwise shorten all author first/given names to a single initial (preserving LaTeX wrappers);
       if all shortened names + venue fit, display all shortened names.
    3. Otherwise always keep first author (0), user's name (if present), and last author (N-1),
       adding as many adjacent authors as fit and collapsing omitted gaps with `\\textit{et al.}`.
    """
    raw_authors = (authors or "").strip()
    if not raw_authors:
        return ""
    parsed = _split_latex_comma_list(raw_authors)
    if not parsed:
        return raw_authors

    venue_clean = (venue or "").strip()
    fmt_clean = (format_label or "").strip()
    if venue_clean and fmt_clean:
        venue_text = f"{venue_clean} ({fmt_clean})"
    else:
        venue_text = venue_clean or fmt_clean

    venue_units = float(len(clean_latex_inline(venue_text)))
    gap_units = 4.0 if venue_units > 0 else 0.0
    available_units = max_line_units - venue_units - gap_units

    # Step 1: all full names fit
    full_candidate = ", ".join(parsed)
    if float(len(clean_latex_inline(full_candidate))) <= available_units:
        return full_candidate

    # Step 2: shorten all given names to a single initial
    shortened = [_shorten_author_to_initial(a) for a in parsed]
    short_candidate = ", ".join(shortened)
    if float(len(clean_latex_inline(short_candidate))) <= available_units:
        return short_candidate

    # Step 3: always keep first, user (if present), and last; fill adjacent authors as space allows
    n = len(shortened)
    mandatory: set[int] = {0, n - 1}
    if user_full_name:
        for idx, raw_author in enumerate(parsed):
            if _is_user_author(raw_author, user_full_name):
                mandatory.add(idx)
                break

    kept_set = set(mandatory)
    while len(kept_set) < n:
        adj = [
            i
            for i in range(n)
            if i not in kept_set and ((i - 1) in kept_set or (i + 1) in kept_set)
        ]
        if not adj:
            break
        adj.sort(key=lambda i: (0 if ((i - 1) in kept_set and (i + 1) in kept_set) else 1, i))
        added = False
        for cand_idx in adj:
            trial_kept = sorted(kept_set | {cand_idx})
            trial_str = _render_kept_authors(shortened, trial_kept)
            if float(len(clean_latex_inline(trial_str))) <= available_units:
                kept_set.add(cand_idx)
                added = True
                break
        if not added:
            break

    return _render_kept_authors(shortened, sorted(kept_set))


def render_resume_tex(bank: ResumeBank, selection: ResolvedSelection) -> str:
    """
    Renders a pixel-faithful LaTeX resume from `bank` and `selection` using `bank.template_path`,
    strictly preserving original YAML bullet order within every entry.
    """
    template_text = bank.template_path.read_text(encoding="utf-8")
    uses_custom_macros = r"\newcommand{\resumeHeader}" in template_text
    uses_pub_macro = r"\newcommand{\resumePubItem}" in template_text

    # Header
    contact_parts = list(bank.header.contact_items)
    for link in bank.header.links:
        contact_parts.append(rf"\href{{{link.url}}}{{{link.label}}}")
    contact_line = r" $\cdot$ ".join(contact_parts)

    if uses_custom_macros:
        header_tex = rf"\resumeHeader{{{bank.header.full_name}}}{{{contact_line}}}"
    else:
        header_tex = (
            "\\begin{center}\n"
            f"    {{\\Huge \\scshape {{{bank.header.full_name}}}}}\\\\[2pt]\n"
            f"    {contact_line}\n"
            "\\end{center}\n"
            "\\vspace{-3mm}"
        )

    exp_map = bank.experience_by_id()
    edu_map = bank.education_by_id()
    proj_map = bank.project_by_id()
    pub_map = bank.publication_by_id()
    skill_map = bank.skill_by_id()

    section_blocks: list[str] = []
    for sec in bank.section_order:
        title = bank.section_titles.get(sec, sec.title())

        if sec == "experience":
            selected_exps = [exp_map[eid] for eid in selection.experience_ids if eid in exp_map]
            if not selected_exps:
                continue
            lines = [rf"\header{{{title}}}"]
            for entry in selected_exps:
                chosen_ids = set(selection.selected_bullets.get(entry.id, ()))
                # Always preserve original YAML bullet order
                bullets = [b for b in entry.bullets if b.id in chosen_ids]
                if uses_custom_macros:
                    lines.append(
                        rf"\resumeExpHeader{{{entry.company}}}{{{entry.location}}}{{{entry.title}}}{{{entry.dates}}}"
                    )
                else:
                    lines.append(rf"\textbf{{{entry.company}}} \hfill {entry.location}\\")
                    lines.append(rf"\textit{{{entry.title}}} \hfill {entry.dates}\\")
                lines.append(r"\begin{itemize}")
                for b in bullets:
                    lines.append(f"    \\item {b.text}")
                lines.append(r"\end{itemize}")
                lines.append(r"\vspace{1.5mm}")
            section_blocks.append("\n".join(lines))

        elif sec == "education":
            selected_edus = [edu_map[eid] for eid in selection.education_ids if eid in edu_map]
            if not selected_edus:
                continue
            lines = [rf"\header{{{title}}}"]
            for entry in selected_edus:
                deg_line = f"{entry.degree} in {entry.field}".strip() if entry.field else entry.degree
                if uses_custom_macros:
                    lines.append(
                        rf"\resumeEduHeader{{{entry.institution}}}{{{entry.dates}}}{{{deg_line}}}{{{entry.location}}}"
                    )
                else:
                    lines.append(rf"\textbf{{{entry.institution}}} \hfill {entry.dates}\\")
                    lines.append(rf"{deg_line} \hfill {entry.location}\\")
                for note in entry.notes:
                    lines.append(f"{note}\\\\")
                chosen_cws = set(selection.selected_coursework.get(entry.id, ()))
                cw_names = [cw.name for cw in entry.coursework if cw.id in chosen_cws]
                if cw_names:
                    lines.append(rf"\textit{{Relevant Coursework:}} {', '.join(cw_names)}\\")
                lines.append(r"\vspace{1.5mm}")
            section_blocks.append("\n".join(lines))

        elif sec == "skills":
            rows: list[str] = []
            for cat in bank.skill_categories:
                sids = selection.selected_skills_by_cat.get(cat.id, [])
                names = [skill_map[sid].name for sid in sids if sid in skill_map]
                if not names:
                    continue
                joined = ", ".join(names)
                if uses_custom_macros:
                    rows.append(rf"    \resumeSkillRow{{{cat.label}}}{{{joined}}}")
                else:
                    rows.append(rf"    \textbf{{{cat.label}:}} & {joined}\\")
            if not rows:
                continue
            lines = [
                rf"\header{{{title}}}",
                r"\begin{tabular}{@{}ll@{}}",
                *rows,
                r"\end{tabular}",
                r"\vspace{1.5mm}",
            ]
            section_blocks.append("\n".join(lines))

        elif sec == "projects":
            selected_projs = [proj_map[pid] for pid in selection.project_ids if pid in proj_map]
            if not selected_projs:
                continue
            lines = [rf"\header{{{title}}}"]
            for idx, entry in enumerate(selected_projs):
                if idx > 0:
                    lines.append(r"\vspace{1.5mm}")
                chosen_ids = set(selection.selected_bullets.get(entry.id, ()))
                bullets = [b for b in entry.bullets if b.id in chosen_ids]
                if uses_custom_macros:
                    if entry.url:
                        lines.append(rf"\resumeProjHeaderLinked{{{entry.url}}}{{{entry.name}}}")
                    else:
                        lines.append(rf"\resumeProjHeader{{{entry.name}}}")
                else:
                    if entry.url:
                        lines.append(rf"\href{{{entry.url}}}{{\textbf{{{entry.name}}}}}\\")
                    else:
                        lines.append(rf"\textbf{{{entry.name}}}\\")
                lines.append(r"\begin{itemize}")
                for b in bullets:
                    lines.append(f"    \\item {b.text}")
                lines.append(r"\end{itemize}")
            section_blocks.append("\n".join(lines))

        elif sec == "publications":
            selected_pubs = [pub_map[pid] for pid in selection.publication_ids if pid in pub_map]
            if not selected_pubs:
                continue
            lines = [rf"\header{{{title}}}"]
            for idx, entry in enumerate(selected_pubs):
                if idx > 0:
                    lines.append(r"\vspace{1.0mm}")
                title_tex = (
                    rf"\href{{{entry.url}}}{{\textbf{{{entry.title}}}}}"
                    if entry.url
                    else rf"\textbf{{{entry.title}}}"
                )
                venue_tex = (
                    f"{entry.venue} ({entry.format})"
                    if (entry.venue and entry.format)
                    else (entry.venue or entry.format)
                )
                authors_tex = format_publication_authors_for_line(
                    entry.authors,
                    venue=entry.venue,
                    format_label=entry.format,
                    user_full_name=bank.header.full_name,
                )
                if uses_pub_macro:
                    lines.append(
                        rf"\resumePubItem{{{title_tex}}}{{{authors_tex}}}{{{venue_tex}}}{{{entry.notes}}}"
                    )
                else:
                    lines.append(rf"{title_tex}\\")
                    lines.append(rf"{authors_tex} \hfill \textit{{{venue_tex}}}\\")
                    if entry.notes:
                        lines.append(rf"{entry.notes}\\")
            lines.append(r"\vspace{1.5mm}")
            section_blocks.append("\n".join(lines))

    sections_tex = "\n\n".join(section_blocks)
    rendered = template_text.replace("%%HEADER%%", header_tex).replace("%%SECTIONS%%", sections_tex)
    return rendered
