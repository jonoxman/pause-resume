"""Plain-text, profile-sync, and structured-entry projections of a ResumeBank."""

from __future__ import annotations

import re
from typing import Any

from resume_agent.core.resume_bank.loader import clean_latex_inline
from resume_agent.core.resume_bank.models import ResumeBank


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")
_CITY_STATE_RE = re.compile(r"^([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Za-z]{2,20})$")


def bank_to_plain_text(bank: ResumeBank) -> str:
    """Renders the ENTIRE resume bank (all experiences, education, skills, and projects) to plain text."""
    parts: list[str] = [clean_latex_inline(bank.header.full_name)]
    contact_bits = [clean_latex_inline(c) for c in bank.header.contact_items]
    link_bits = [f"{clean_latex_inline(l.label)} ({l.url})" for l in bank.header.links]
    if contact_bits or link_bits:
        parts.append(" | ".join([*contact_bits, *link_bits]))

    if bank.experiences:
        parts.append("\n=== Experience ===")
        for exp in bank.experiences:
            parts.append(
                f"{clean_latex_inline(exp.company)} | {clean_latex_inline(exp.title)} | "
                f"{clean_latex_inline(exp.dates)} | {clean_latex_inline(exp.location)}"
            )
            for b in exp.bullets:
                parts.append(f"- {clean_latex_inline(b.text)}")

    if bank.educations:
        parts.append("\n=== Education ===")
        for edu in bank.educations:
            deg = f"{edu.degree} in {edu.field}".strip() if edu.field else edu.degree
            parts.append(
                f"{clean_latex_inline(edu.institution)} | {clean_latex_inline(deg)} | "
                f"{clean_latex_inline(edu.dates)} | {clean_latex_inline(edu.location)}"
            )
            for note in edu.notes:
                parts.append(f"  {clean_latex_inline(note)}")
            if edu.coursework:
                parts.append("  Coursework: " + ", ".join(clean_latex_inline(cw.name) for cw in edu.coursework))

    if bank.skills:
        parts.append("\n=== Skills ===")
        by_cat: dict[str, list[str]] = {c.id: [] for c in bank.skill_categories}
        for sk in bank.skills:
            by_cat.setdefault(sk.category, []).append(clean_latex_inline(sk.name))
        for cat in bank.skill_categories:
            vals = by_cat.get(cat.id) or []
            if vals:
                parts.append(f"{clean_latex_inline(cat.label)}: {', '.join(vals)}")

    if bank.projects:
        parts.append("\n=== Projects ===")
        for proj in bank.projects:
            url_hint = f" ({proj.url})" if proj.url else ""
            parts.append(f"{clean_latex_inline(proj.name)}{url_hint}")
            for b in proj.bullets:
                parts.append(f"- {clean_latex_inline(b.text)}")

    if bank.publications:
        parts.append("\n=== Publications ===")
        for pub in bank.publications:
            url_hint = f" ({pub.url})" if pub.url else ""
            fmt_hint = f" [{clean_latex_inline(pub.format)}]" if pub.format else ""
            pub_line = (
                f"{clean_latex_inline(pub.title)}{url_hint} | "
                f"{clean_latex_inline(pub.authors)} | "
                f"{clean_latex_inline(pub.venue)}{fmt_hint}"
            )
            if pub.notes:
                pub_line += f" | {clean_latex_inline(pub.notes)}"
            parts.append(pub_line)

    return "\n".join(parts).strip()


def bank_to_profile_sync_dict(bank: ResumeBank) -> dict[str, Any]:
    """Extracts candidate personal, links, education, and skill terms for init_workspace sync."""
    email = ""
    phone = ""
    city = ""
    province_state = ""

    for item in bank.header.contact_items:
        cleaned = clean_latex_inline(item)
        if not email:
            m_email = _EMAIL_RE.search(cleaned)
            if m_email:
                email = m_email.group(0).strip()
                continue
        if not phone:
            m_phone = _PHONE_RE.search(cleaned)
            if m_phone:
                phone = re.sub(r"\s+", " ", m_phone.group(0)).strip()
                continue
        if not city:
            m_loc = _CITY_STATE_RE.match(cleaned)
            if m_loc:
                city = m_loc.group(1).strip()
                province_state = m_loc.group(2).strip()

    github = ""
    linkedin = ""
    portfolio_url = ""
    for link in bank.header.links:
        u = link.url.strip()
        low = u.lower()
        if "github.com" in low and not github:
            github = u
        elif "linkedin.com" in low and not linkedin:
            linkedin = u
        elif low.startswith(("http://", "https://")) and not portfolio_url:
            portfolio_url = u

    edus = [
        {
            "institution": clean_latex_inline(ed.institution),
            "degree": clean_latex_inline(ed.degree),
            "field": clean_latex_inline(ed.field),
            "graduation_date": clean_latex_inline(ed.graduation_date or ed.dates),
            "location": clean_latex_inline(ed.location),
        }
        for ed in bank.educations
    ]

    skills: list[str] = []
    seen_sk: set[str] = set()
    for sk in bank.skills:
        name = clean_latex_inline(sk.name)
        if name and name.lower() not in seen_sk:
            seen_sk.add(name.lower())
            skills.append(name)

    return {
        "personal": {
            "full_name": clean_latex_inline(bank.header.full_name),
            "email": email,
            "phone": phone,
            "city": city,
            "province_state": province_state,
        },
        "links": {
            "github": github,
            "linkedin": linkedin,
            "portfolio_url": portfolio_url,
        },
        "education": edus,
        "skills": skills,
    }


def bank_to_structured_experience_and_education(bank: ResumeBank) -> dict[str, list[dict[str, str]]]:
    """Converts `ResumeBank` entries into structured dicts for Work/Education form repeaters."""
    experiences = [
        {
            "employer": clean_latex_inline(exp.company),
            "title": clean_latex_inline(exp.title),
            "start_date": clean_latex_inline(exp.start_date),
            "end_date": clean_latex_inline(exp.end_date),
            "location": clean_latex_inline(exp.location),
            "description": " ".join(clean_latex_inline(b.text) for b in exp.bullets if b.text),
        }
        for exp in bank.experiences
    ]
    educations = [
        {
            "school": clean_latex_inline(ed.institution),
            "degree": clean_latex_inline(ed.degree),
            "field": clean_latex_inline(ed.field),
            "graduation_date": clean_latex_inline(ed.graduation_date or ed.dates),
            "location": clean_latex_inline(ed.location),
        }
        for ed in bank.educations
    ]
    return {"experience": experiences, "education": educations}
