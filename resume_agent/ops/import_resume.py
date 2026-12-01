"""Permanent LaTeX-to-resume_bank verbatim importer utility."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Optional, Sequence
import yaml

from resume_agent.apply.llm_client import LLMClient, invoke_llm
from resume_agent.core import config_loader, resume_bank

_DECORATIVE_COMMENT_RE = re.compile(r"^\s*%+\s*={2,}.*={2,}\s*%*\s*$")
_HREF_RE = re.compile(r"\\href\{([^{}]*)\}\{([^{}]*)\}")
_HREF_BOLD_RE = re.compile(r"\\href\{([^{}]*)\}\{\\textbf\{([^{}]*)\}\}")
_TEXTBF_RE = re.compile(r"\\textbf\{([^{}]*)\}")
_TEXTIT_RE = re.compile(r"\\textit\{([^{}]*)\}")
_SECTION_CMD_RE = re.compile(
    r"\\(?:header|section\*?)\{([^{}]+)\}",
    re.IGNORECASE,
)
_DATE_HINT_RE = re.compile(
    r"(?:\b(?:19|20)\d{2}\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\b|\bPresent\b|\bCurrent\b|\bExpected\b|\bGraduated\b)",
    re.IGNORECASE,
)
_MONTH_MAP = {
    "jan": "01", "january": "01",
    "feb": "02", "february": "02",
    "mar": "03", "march": "03",
    "apr": "04", "april": "04",
    "may": "05",
    "jun": "06", "june": "06",
    "jul": "07", "july": "07",
    "aug": "08", "august": "08",
    "sep": "09", "sept": "09", "september": "09",
    "oct": "10", "october": "10",
    "nov": "11", "november": "11",
    "dec": "12", "december": "12",
}
_MONTH_YEAR_RE = re.compile(r"\b([A-Za-z]{3,9})\s+(\d{4})\b", re.IGNORECASE)


def _slugify(text: str, default: str = "item") -> str:
    plain = resume_bank.clean_latex_inline(text).lower()
    slug = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")
    return slug[:36] or default


def _unique_id(base: str, seen: set[str]) -> str:
    cand = base
    idx = 2
    while cand in seen:
        cand = f"{base}_{idx}"
        idx += 1
    seen.add(cand)
    return cand


def _split_preamble_and_body(tex_text: str) -> tuple[str, str]:
    normalized = tex_text.replace("\r\n", "\n").replace("\r", "\n")
    begin_match = re.search(r"\\begin\{document\}", normalized)
    end_match = re.search(r"\\end\{document\}", normalized)
    if begin_match:
        preamble = normalized[: begin_match.start()].rstrip()
        body_end = end_match.start() if end_match else len(normalized)
        body = normalized[begin_match.end() : body_end]
    else:
        preamble = ""
        body = normalized[: end_match.start()] if end_match else normalized
    return preamble, body


def _build_template_tex(preamble: str) -> str:
    """Builds template.tex preserving the user's exact preamble and adding %%HEADER%%/%%SECTIONS%% slots."""
    base_preamble = preamble.strip()
    if not base_preamble:
        return resume_bank.DEFAULT_TEMPLATE_PATH.read_text(encoding="utf-8")

    # Ensure \header macro exists if the user's template used \section* instead
    if r"\newcommand{\header}" not in base_preamble and r"\def\header" not in base_preamble:
        base_preamble += "\n\\providecommand{\\header}[1]{\\section*{#1}}"

    return (
        f"{base_preamble}\n\n"
        "\\begin{document}\n\n"
        "%%HEADER%%\n\n"
        "%%SECTIONS%%\n\n"
        "\\end{document}\n"
    )


def _strip_trailing_inline_comment(line: str) -> str:
    m = re.search(r"(?<!\\)(?:\\\\)*%", line)
    return line[: m.start()].rstrip() if m else line


def _extract_commented_project_lines(body: str) -> tuple[str, str]:
    """
    Separates active LaTeX lines from `%`-commented project pool lines
    (preserving decorative banners' exclusion).
    """
    active_lines: list[str] = []
    commented_lines: list[str] = []
    in_projects_region = False

    for line in body.splitlines():
        if _DECORATIVE_COMMENT_RE.match(line):
            if "project" in line.lower() or "commented" in line.lower() or "swap" in line.lower():
                in_projects_region = True
            continue

        stripped = line.lstrip()
        if stripped.startswith("%"):
            uncommented = re.sub(r"^\s*%+\s?", "", line)
            if in_projects_region or re.search(
                r"\\(?:textbf|href|begin\{itemize\}|end\{itemize\}|item|vspace)\b",
                uncommented,
            ):
                commented_lines.append(uncommented)
            continue

        sec_m = _SECTION_CMD_RE.search(line)
        if sec_m:
            in_projects_region = "project" in sec_m.group(1).lower()

        cleaned = _strip_trailing_inline_comment(line)
        active_lines.append(cleaned)

    return "\n".join(active_lines), "\n".join(commented_lines)


def _extract_header(pre_section_block: str) -> dict[str, Any]:
    center_m = re.search(r"\\begin\{center\}(.*?)\\end\{center\}", pre_section_block, re.DOTALL)
    hdr_block = center_m.group(1) if center_m else pre_section_block
    raw_lines = [ln.strip() for ln in hdr_block.splitlines() if ln.strip()]
    lines = [ln for ln in raw_lines if not ln.startswith(("\\begin", "\\end", "\\vspace"))]

    full_name = "Candidate Name"
    remaining_lines: list[str] = []
    for ln in lines:
        plain = resume_bank.clean_latex_inline(ln)
        if (
            full_name == "Candidate Name"
            and plain
            and "@" not in plain
            and "http" not in plain.lower()
            and not re.search(r"\d{3}.*\d{4}", plain)
        ):
            full_name = plain
        else:
            remaining_lines.append(ln)

    links: list[dict[str, str]] = []
    contact_items: list[str] = []
    seen_contacts: set[str] = set()

    blob = "\n".join(remaining_lines)
    for m in _HREF_RE.finditer(blob):
        url = m.group(1).strip()
        label = resume_bank.clean_latex_inline(m.group(2)) or url
        if url.lower().startswith("mailto:"):
            addr = url.split(":", 1)[1].strip()
            if addr and addr not in seen_contacts:
                seen_contacts.add(addr)
                contact_items.append(addr)
        else:
            links.append({"label": label, "url": url})

    blob_no_href = _HREF_RE.sub("", blob)
    blob_no_href = re.sub(r"\$\\cdot\$|\\cdot|\\textbar|\\bullet", "|", blob_no_href)
    blob_no_href = re.sub(r"\\\\(?:\[[^\]]*\])?", "|", blob_no_href)
    for raw_piece in re.split(r"[|\n]+", blob_no_href):
        piece = raw_piece.strip(" \t,;")
        plain_piece = resume_bank.clean_latex_inline(piece)
        if not plain_piece or plain_piece == full_name:
            continue
        if plain_piece not in seen_contacts:
            seen_contacts.add(plain_piece)
            contact_items.append(piece)

    return {
        "full_name": full_name,
        "contact_items": contact_items,
        "links": links,
    }


def _canonical_section_key(title: str) -> Optional[str]:
    low = resume_bank.clean_latex_inline(title).lower()
    if any(k in low for k in ("experience", "employment", "work history")):
        return "experience"
    if "education" in low:
        return "education"
    if "skill" in low or "technical" in low:
        return "skills"
    if "project" in low:
        return "projects"
    return None


def _split_sections(active_body: str) -> tuple[str, list[tuple[str, str, str]]]:
    matches = list(_SECTION_CMD_RE.finditer(active_body))
    if not matches:
        return active_body, []
    pre_block = active_body[: matches[0].start()]
    sections: list[tuple[str, str, str]] = []
    for idx, m in enumerate(matches):
        title = m.group(1).strip()
        canon = _canonical_section_key(title) or _slugify(title, "section")
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(active_body)
        sections.append((canon, title, active_body[start:end]))
    return pre_block, sections


def _extract_itemize_bullets(itemize_body: str) -> list[str]:
    """Extracts verbatim \\item texts from an itemize environment body."""
    cleaned = re.sub(r"\\end\{itemize\}.*$", "", itemize_body, flags=re.DOTALL)
    raw_items = re.split(r"(?:^|\s)\\item\b(?:\s*\[[^\]]*\])?\s*", "\n" + cleaned)[1:]
    bullets: list[str] = []
    for raw in raw_items:
        joined = re.sub(r"\s*\n\s*", " ", raw).strip()
        if joined:
            bullets.append(joined)
    return bullets


def _parse_dates_pair(dates_str: str) -> tuple[str, str]:
    parts = re.split(r"\s*(?:--|—|–|to)\s*", resume_bank.clean_latex_inline(dates_str), maxsplit=1)
    def _norm(val: str) -> str:
        m = _MONTH_YEAR_RE.search(val)
        if m:
            mm = _MONTH_MAP.get(m.group(1).lower())
            if mm:
                return f"{m.group(2)}-{mm}"
        return val.strip()

    if len(parts) == 2:
        return _norm(parts[0]), _norm(parts[1])
    return _norm(parts[0]) if parts else "", ""


def _split_hfill(line: str) -> tuple[str, str]:
    clean_ln = re.sub(r"\\\\(?:\[[^\]]*\])?\s*$", "", line).strip()
    if r"\hfill" in clean_ln:
        left, right = clean_ln.split(r"\hfill", 1)
        return left.strip(), right.strip()
    return clean_ln, ""


def _parse_experiences(exp_raw: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen_exp_ids: set[str] = set()
    seen_bullet_ids: set[str] = set()

    blocks = re.split(r"\\end\{itemize\}", exp_raw)
    for blk in blocks:
        if not blk.strip():
            continue
        item_split = re.split(r"\\begin\{itemize\}(?:\[[^\]]*\])?", blk, maxsplit=1)
        hdr_part = item_split[0]
        bullets_raw = item_split[1] if len(item_split) > 1 else ""
        bullets_txt = _extract_itemize_bullets(bullets_raw) if bullets_raw else []
        if not bullets_txt and not _TEXTBF_RE.search(hdr_part):
            continue

        hdr_lines = [
            ln.strip()
            for ln in hdr_part.splitlines()
            if ln.strip() and not ln.strip().startswith(("\\vspace", "\\noindent"))
        ]
        company = "Organization"
        title = "Role"
        location = ""
        dates = ""

        if hdr_lines:
            l1, r1 = _split_hfill(hdr_lines[0])
            bf1 = _TEXTBF_RE.search(l1)
            company = bf1.group(1).strip() if bf1 else resume_bank.clean_latex_inline(l1)
            if len(hdr_lines) >= 2:
                l2, r2 = _split_hfill(hdr_lines[1])
                it2 = _TEXTIT_RE.search(l2)
                bf2 = _TEXTBF_RE.search(l2)
                title = (
                    it2.group(1).strip()
                    if it2
                    else (bf2.group(1).strip() if bf2 else resume_bank.clean_latex_inline(l2))
                )
                if _DATE_HINT_RE.search(r1) and not _DATE_HINT_RE.search(r2):
                    dates, location = r1, r2
                else:
                    location, dates = r1, r2
            else:
                if _DATE_HINT_RE.search(r1):
                    dates = r1
                else:
                    location = r1

        eid = _unique_id(f"exp_{_slugify(company, 'role')}", seen_exp_ids)
        start_date, end_date = _parse_dates_pair(dates)
        bullet_dicts: list[dict[str, Any]] = []
        for idx, btext in enumerate(bullets_txt, start=1):
            bid = _unique_id(f"{eid}_b{idx}", seen_bullet_ids)
            bullet_dicts.append(
                {
                    "id": bid,
                    "text": btext,
                    "required": idx == 1,
                    "exclusive_group": None,
                    "skills": [],
                    "tags": [],
                }
            )
        if not bullet_dicts:
            continue

        entries.append(
            {
                "id": eid,
                "company": company,
                "title": title,
                "location": location,
                "start_date": start_date,
                "end_date": end_date,
                "dates": dates,
                "pinned": True,
                "bullets": bullet_dicts,
            }
        )
    return entries


def _parse_educations(edu_raw: str) -> list[dict[str, Any]]:
    lines = [
        ln.strip()
        for ln in edu_raw.splitlines()
        if ln.strip() and not ln.strip().startswith(("\\vspace", "\\begin", "\\end"))
    ]
    entries: list[dict[str, Any]] = []
    seen_edu_ids: set[str] = set()
    seen_cw_ids: set[str] = set()

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        bf_m = _TEXTBF_RE.search(line)
        if not bf_m:
            idx += 1
            continue

        l1, r1 = _split_hfill(line)
        inst = bf_m.group(1).strip()
        dates = r1
        degree = ""
        field = ""
        location = ""
        notes: list[str] = []
        coursework: list[dict[str, Any]] = []

        if idx + 1 < len(lines) and not _TEXTBF_RE.search(lines[idx + 1]):
            l2, r2 = _split_hfill(lines[idx + 1])
            location = r2
            l2_clean = resume_bank.clean_latex_inline(l2)
            parts = re.split(r"\s+in\s+", l2_clean, maxsplit=1, flags=re.IGNORECASE)
            if len(parts) == 2:
                degree, field = parts[0].strip(), parts[1].strip()
            else:
                degree = l2_clean
            idx += 2
        else:
            idx += 1

        while idx < len(lines) and not _TEXTBF_RE.search(lines[idx]):
            extra_raw = re.sub(r"\\\\(?:\[[^\]]*\])?\s*$", "", lines[idx]).strip()
            extra_clean = resume_bank.clean_latex_inline(extra_raw)
            if re.match(r"^(?:relevant\s+)?coursework\s*:", extra_clean, re.IGNORECASE):
                cw_body = extra_clean.split(":", 1)[1]
                for cw_item in [c.strip() for c in cw_body.split(",") if c.strip()]:
                    cid = _unique_id(f"cw_{_slugify(cw_item, 'course')}", seen_cw_ids)
                    coursework.append({"id": cid, "name": cw_item, "tags": []})
            elif extra_raw:
                notes.append(extra_raw)
            idx += 1

        ed_id = _unique_id(f"edu_{_slugify(inst, 'school')}", seen_edu_ids)
        _, grad_end = _parse_dates_pair(dates)
        entries.append(
            {
                "id": ed_id,
                "institution": inst,
                "degree": degree or "Degree",
                "field": field,
                "graduation_date": grad_end or resume_bank.clean_latex_inline(dates),
                "dates": dates,
                "location": location,
                "pinned": len(entries) == 0,
                "notes": notes,
                "coursework": coursework,
            }
        )
    return entries


def _parse_skills(skills_raw: str) -> dict[str, Any]:
    categories: list[dict[str, str]] = []
    skills: list[dict[str, Any]] = []
    seen_cats: set[str] = set()
    seen_skills: set[str] = set()

    cleaned = re.sub(
        r"\\begin\{tabular\}(?:\[[^\]]*\])?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\\end\{tabular\}",
        "",
        skills_raw,
    )
    cleaned = re.sub(r"\\begin\{itemize\}(?:\[[^\]]*\])?|\\end\{itemize\}", "", cleaned)
    rows = re.split(r"\\\\(?:\[[^\]]*\])?|\n", cleaned)

    for raw_row in rows:
        row = raw_row.strip()
        if not row or row.startswith(("\\vspace", "\\hline")):
            continue
        row = re.sub(r"^\\item\b\s*", "", row)
        cat_label = ""
        items_str = ""
        amp_parts = re.split(r"(?<!\\)(?:\\\\)*&", row, maxsplit=1)
        if len(amp_parts) == 2:
            left, right = amp_parts
            cat_label = re.sub(r":\s*$", "", _TEXTBF_RE.sub(r"\1", left).strip()).strip()
            items_str = right.strip()
        else:
            bf_m = _TEXTBF_RE.search(row)
            if bf_m:
                cat_label = re.sub(r":\s*$", "", bf_m.group(1)).strip()
                items_str = row[bf_m.end() :].lstrip(": ").strip()
            elif ":" in row:
                left, right = row.split(":", 1)
                cat_label = left.strip()
                items_str = right.strip()
            else:
                cat_label = "Skills"
                items_str = row

        if not items_str:
            continue
        cid = _unique_id(_slugify(cat_label, "general"), seen_cats)
        categories.append({"id": cid, "label": cat_label})
        for raw_item in re.split(r"[,;]+", items_str):
            sname = raw_item.strip()
            if not sname:
                continue
            sid = _unique_id(_slugify(sname, "skill"), seen_skills)
            skills.append(
                {
                    "id": sid,
                    "name": sname,
                    "category": cid,
                    "tier": 2,
                    "always_include": False,
                    "generic_fill": False,
                    "aliases": [],
                }
            )

    if not categories:
        categories.append({"id": "general", "label": "Skills"})
    return {
        "rules": {"max_tier3_total": 2, "prefer_substantiated": True},
        "categories": categories,
        "skills": skills,
    }


def _parse_projects(projects_raw: str, *, seen_proj_ids: set[str], seen_bullet_ids: set[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    blocks = re.split(r"\\end\{itemize\}", projects_raw)
    for blk in blocks:
        if not blk.strip():
            continue
        item_split = re.split(r"\\begin\{itemize\}(?:\[[^\]]*\])?", blk, maxsplit=1)
        hdr_part = item_split[0]
        bullets_raw = item_split[1] if len(item_split) > 1 else ""
        bullets_txt = _extract_itemize_bullets(bullets_raw) if bullets_raw else []
        if not bullets_txt:
            continue

        hdr_lines = [
            ln.strip()
            for ln in hdr_part.splitlines()
            if ln.strip() and not ln.strip().startswith(("\\vspace", "\\noindent"))
        ]
        name = "Project"
        url: Optional[str] = None
        dates: Optional[str] = None
        if hdr_lines:
            l1, r1 = _split_hfill(hdr_lines[-1])
            hb = _HREF_BOLD_RE.search(l1)
            if hb:
                url = hb.group(1).strip()
                name = hb.group(2).strip()
            else:
                hm = _HREF_RE.search(l1)
                bf = _TEXTBF_RE.search(l1)
                if hm:
                    url = hm.group(1).strip()
                    name = resume_bank.clean_latex_inline(hm.group(2))
                elif bf:
                    name = bf.group(1).strip()
                else:
                    name = resume_bank.clean_latex_inline(l1)
            if r1:
                dates = r1

        pid = _unique_id(f"proj_{_slugify(name, 'project')}", seen_proj_ids)
        bullet_dicts: list[dict[str, Any]] = []
        for idx, btext in enumerate(bullets_txt, start=1):
            bid = _unique_id(f"{pid}_b{idx}", seen_bullet_ids)
            bullet_dicts.append(
                {
                    "id": bid,
                    "text": btext,
                    "required": idx == 1,
                    "exclusive_group": None,
                    "skills": [],
                    "tags": [],
                }
            )

        entries.append(
            {
                "id": pid,
                "name": name,
                "url": url,
                "dates": dates,
                "pinned": False,
                "tags": [],
                "skills": [],
                "bullets": bullet_dicts,
            }
        )
    return entries


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _verify_bullets_verbatim(source_tex: str, parsed_json: dict[str, Any]) -> None:
    """Ensures every bullet from `--smart` LLM extraction exists verbatim in the source .tex."""
    unwrapped = "\n".join(re.sub(r"^\s*%+\s?", "", ln) for ln in source_tex.splitlines())
    norm_source = _normalize_ws(unwrapped)
    for group_key in ("experiences", "projects"):
        for entry in parsed_json.get(group_key) or []:
            if not isinstance(entry, dict):
                continue
            for bullet in entry.get("bullets") or []:
                btext = bullet.get("text") if isinstance(bullet, dict) else str(bullet)
                norm_b = _normalize_ws(btext)
                if norm_b and norm_b not in norm_source:
                    raise ValueError(
                        f"Smart importer altered bullet text outside source .tex: {btext!r}"
                    )


def _smart_extract_structure(tex_text: str, *, llm_client: Any, model: str) -> dict[str, Any]:
    client = llm_client if llm_client is not None else LLMClient(model=model, timeout_sec=120)
    prompt = (
        "Extract the structured resume data from the single-column LaTeX resume below.\n"
        "STRICT VERBATIM RULE: Copy every bullet text string 100% VERBATIM from the LaTeX source "
        "(preserve LaTeX escapes like \\%, \\&, \\textit{} and every word/number exactly).\n"
        "Include both active and %-commented projects.\n"
        "Return ONLY valid JSON with keys:\n"
        '{"header": {"full_name": str, "contact_items": [str], "links": [{"label": str, "url": str}]}, '
        '"section_order": ["experience"|"education"|"skills"|"projects"], '
        '"section_titles": {"experience": str, "education": str, "skills": str, "projects": str}, '
        '"experiences": [{"id": str, "company": str, "title": str, "location": str, "dates": str, "bullets": [{"id": str, "text": str}]}], '
        '"educations": [{"id": str, "institution": str, "degree": str, "field": str, "dates": str, "location": str, "notes": [str], "coursework": [{"id": str, "name": str}]}], '
        '"skills": {"categories": [{"id": str, "label": str}], "skills": [{"id": str, "name": str, "category": str}]}, '
        '"projects": [{"id": str, "name": str, "url": str|null, "dates": str|null, "bullets": [{"id": str, "text": str}]}]}\n\n'
        f"LATEX SOURCE:\n{tex_text}"
    )
    raw = invoke_llm(client, prompt)
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Smart importer expected JSON object.")
    _verify_bullets_verbatim(tex_text, data)
    return data


def _dump_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False),
        encoding="utf-8",
    )


def import_tex_to_resume_bank(
    tex_path: Path | str,
    output_dir: Optional[Path | str] = None,
    *,
    smart: bool = False,
    force: bool = False,
    llm_client: Any = None,
    model: str = "gemini-4-hydrogen-low",
) -> dict[str, Any]:
    """
    Converts a single-column `.tex` resume (including `%`-commented project pools) into a
    modular `resume_bank/` directory (`bank.yaml`, `template.tex`, `experience.yaml`,
    `education.yaml`, `skills.yaml`, `projects/*.yaml`) without rewriting any bullet prose.
    """
    src_tex = Path(tex_path)
    if not src_tex.is_file():
        raise FileNotFoundError(f"Source LaTeX resume not found: {src_tex}")

    out_dir = Path(output_dir) if output_dir is not None else config_loader.get_default_resume_bank_dir()
    if (out_dir / "bank.yaml").exists() and not force:
        raise FileExistsError(
            f"Destination resume bank already exists: {out_dir}. Pass --force to overwrite."
        )

    tex_text = src_tex.read_text(encoding="utf-8", errors="replace")
    preamble, body = _split_preamble_and_body(tex_text)
    template_tex = _build_template_tex(preamble)

    if smart:
        extracted = _smart_extract_structure(tex_text, llm_client=llm_client, model=model)
        header = extracted.get("header") or {}
        section_order = extracted.get("section_order") or ["experience", "education", "skills", "projects"]
        section_titles = extracted.get("section_titles") or {
            "experience": "Experience",
            "education": "Education",
            "skills": "Skills",
            "projects": "Projects",
        }
        experiences = extracted.get("experiences") or []
        educations = extracted.get("educations") or []
        skills_data = extracted.get("skills") or {"categories": [], "skills": []}
        if "rules" not in skills_data:
            skills_data["rules"] = {"max_tier3_total": 2, "prefer_substantiated": True}
        for sk in skills_data.get("skills") or []:
            sk.setdefault("tier", 2)
            sk.setdefault("always_include", False)
            sk.setdefault("generic_fill", False)
            sk.setdefault("aliases", [])
        projects = extracted.get("projects") or []
        active_project_count = max(1, min(2, len(projects)))
    else:
        active_body, commented_proj_raw = _extract_commented_project_lines(body)
        pre_block, sections = _split_sections(active_body)
        header = _extract_header(pre_block)

        section_order: list[str] = []
        section_titles: dict[str, str] = {
            "experience": "Experience",
            "education": "Education",
            "skills": "Skills",
            "projects": "Projects",
        }
        experiences: list[dict[str, Any]] = []
        educations: list[dict[str, Any]] = []
        skills_data: dict[str, Any] = {
            "rules": {"max_tier3_total": 2, "prefer_substantiated": True},
            "categories": [{"id": "general", "label": "Skills"}],
            "skills": [],
        }
        projects: list[dict[str, Any]] = []
        seen_proj_ids: set[str] = set()
        seen_proj_bullet_ids: set[str] = set()
        active_project_count = 0

        for canon, title, content in sections:
            if canon in resume_bank.ALLOWED_SECTIONS and canon not in section_order:
                section_order.append(canon)
                section_titles[canon] = title
            if canon == "experience":
                experiences.extend(_parse_experiences(content))
            elif canon == "education":
                educations.extend(_parse_educations(content))
            elif canon == "skills":
                skills_data = _parse_skills(content)
            elif canon == "projects":
                parsed_active = _parse_projects(
                    content,
                    seen_proj_ids=seen_proj_ids,
                    seen_bullet_ids=seen_proj_bullet_ids,
                )
                active_project_count += len(parsed_active)
                projects.extend(parsed_active)

        if commented_proj_raw.strip():
            if "projects" not in section_order:
                section_order.append("projects")
            projects.extend(
                _parse_projects(
                    commented_proj_raw,
                    seen_proj_ids=seen_proj_ids,
                    seen_bullet_ids=seen_proj_bullet_ids,
                )
            )

        if not section_order:
            section_order = ["experience", "education", "skills", "projects"]

    bank_yaml = {
        "schema_version": 1,
        "text_format": "latex",
        "header": {
            "full_name": header.get("full_name") or "Candidate Name",
            "contact_items": list(header.get("contact_items") or []),
            "links": list(header.get("links") or []),
        },
        "section_order": section_order,
        "section_titles": section_titles,
        "selection_limits": {
            "max_experience_entries": max(1, len(experiences)),
            "max_bullets_per_experience": max(
                [3, *(len(e.get("bullets") or []) for e in experiences)]
            ),
            "max_projects": max(1, active_project_count) if projects else 0,
            "max_bullets_per_project": max(
                [3, *(len(p.get("bullets") or []) for p in projects)]
            ),
            "max_skills_per_category": 12,
            "min_page_fill_ratio": 0.9,
        },
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    projects_dir = out_dir / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    if force:
        for old_p in list(projects_dir.glob("*.yaml")) + list(projects_dir.glob("*.yml")):
            old_p.unlink()

    (out_dir / "template.tex").write_text(template_tex, encoding="utf-8")
    _dump_yaml(out_dir / "bank.yaml", bank_yaml)
    _dump_yaml(out_dir / "experience.yaml", {"experiences": experiences})
    _dump_yaml(out_dir / "education.yaml", {"educations": educations})
    _dump_yaml(out_dir / "skills.yaml", skills_data)

    written_projects: list[Path] = []
    seen_pfiles: set[str] = set()
    for proj in projects:
        stem = _unique_id(_slugify(proj.get("id") or proj.get("name") or "project"), seen_pfiles)
        pfile = projects_dir / f"{stem}.yaml"
        _dump_yaml(pfile, proj)
        written_projects.append(pfile)

    # Validate the generated resume bank immediately
    validated_bank = resume_bank.load_resume_bank(out_dir)

    return {
        "output_dir": str(out_dir),
        "experiences": len(validated_bank.experiences),
        "educations": len(validated_bank.educations),
        "skills": len(validated_bank.skills),
        "projects": len(validated_bank.projects),
        "project_files": [str(p) for p in written_projects],
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import a single-column LaTeX resume into modular resume_bank/ YAML files.",
    )
    parser.add_argument("tex_path", type=Path, help="Path to source .tex resume")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Destination resume_bank/ directory (default: user_data/resume_bank/)",
    )
    parser.add_argument(
        "--smart",
        action="store_true",
        help="Use a single LLM structural pass for unfamiliar custom single-column templates (bullets remain verbatim).",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite existing destination resume_bank/.")
    parser.add_argument("--model", default="gemini-4-hydrogen-low", help="Model for --smart extraction.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = import_tex_to_resume_bank(
        args.tex_path,
        args.output,
        smart=args.smart,
        force=args.force,
        model=args.model,
    )
    print(
        f"Imported resume bank -> {summary['output_dir']} | "
        f"experiences={summary['experiences']} educations={summary['educations']} "
        f"skills={summary['skills']} projects={summary['projects']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
