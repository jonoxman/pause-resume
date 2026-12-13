"""Modular YAML resume bank loader, validator, constraint solver, and deterministic LaTeX renderer."""

from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence
import yaml

from resume_agent.core import config_loader

ALLOWED_SECTIONS = ("experience", "education", "publications", "skills", "projects")
DEFAULT_PINNED_SECTIONS = ("experience", "education", "skills")
DEFAULT_TEMPLATE_PATH = config_loader.TEMPLATES_DIR / "resume_bank" / "template.tex"

_HREF_WITH_URL_RE = re.compile(r"\\href\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}\{")
_INLINE_MATH_RE = re.compile(r"(?<!\\)(?:\\\\)*\$[^$\n]+\$")
_PAREN_MATH_RE = re.compile(r"\\\(.*?\\\)", re.DOTALL)
_HAZARD_CHAR_RE = re.compile(r"(?<!\\)(?:\\\\)*([%&_#])")
_UNESCAPED_DOLLAR_RE = re.compile(r"(?<!\\)(?:\\\\)*\$")
_UNESCAPED_BRACE_RE = re.compile(r"(?<!\\)(?:\\\\)*([{}])")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")
_CITY_STATE_RE = re.compile(r"^([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Za-z]{2,20})$")


class ResumeBankValidationError(config_loader.ConfigValidationError):
    """Raised when resume_bank YAML files or LaTeX strings fail validation."""


@dataclass(frozen=True)
class BulletItem:
    id: str
    text: str
    required: bool = False
    exclusive_group: Optional[str] = None
    skills: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExperienceEntry:
    id: str
    company: str
    title: str
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    dates: str = ""
    pinned: bool = False
    bullets: tuple[BulletItem, ...] = ()


@dataclass(frozen=True)
class CourseworkItem:
    id: str
    name: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class EducationEntry:
    id: str
    institution: str
    degree: str
    field: str = ""
    graduation_date: str = ""
    dates: str = ""
    location: str = ""
    pinned: bool = False
    notes: tuple[str, ...] = ()
    coursework: tuple[CourseworkItem, ...] = ()


@dataclass(frozen=True)
class ProjectEntry:
    id: str
    name: str
    url: Optional[str] = None
    dates: Optional[str] = None
    pinned: bool = False
    tags: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    bullets: tuple[BulletItem, ...] = ()


@dataclass(frozen=True)
class PublicationItem:
    id: str
    title: str
    authors: str
    venue: str
    url: str = ""
    format: str = ""
    notes: str = ""
    tags: tuple[str, ...] = ()
    pinned: bool = False


@dataclass(frozen=True)
class SkillCategory:
    id: str
    label: str


@dataclass(frozen=True)
class SkillItem:
    id: str
    name: str
    category: str
    tier: int = 2
    always_include: bool = False
    generic_fill: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillsRules:
    max_tier3_total: int = 2
    prefer_substantiated: bool = True


@dataclass(frozen=True)
class SelectionLimits:
    max_experience_entries: int = 3
    max_bullets_per_experience: int = 4
    max_projects: int = 2
    max_bullets_per_project: int = 3
    max_publications: int = 3
    max_skills_per_category: int = 10
    min_page_fill_ratio: float = 0.9


def get_default_header_settings() -> dict[str, Any]:
    """Returns default non-personal header settings (pinned_sections, selection_limits, section_order)."""
    limits = SelectionLimits()
    return {
        "pinned_sections": list(DEFAULT_PINNED_SECTIONS),
        "section_order": list(ALLOWED_SECTIONS),
        "selection_limits": {
            "max_experience_entries": limits.max_experience_entries,
            "max_bullets_per_experience": limits.max_bullets_per_experience,
            "max_projects": limits.max_projects,
            "max_bullets_per_project": limits.max_bullets_per_project,
            "max_publications": limits.max_publications,
            "max_skills_per_category": limits.max_skills_per_category,
            "min_page_fill_ratio": limits.min_page_fill_ratio,
        },
    }


@dataclass(frozen=True)
class HeaderLink:
    label: str
    url: str


@dataclass(frozen=True)
class ResumeHeader:
    full_name: str
    contact_items: tuple[str, ...] = ()
    links: tuple[HeaderLink, ...] = ()


@dataclass(frozen=True)
class ResumeBank:
    bank_dir: Path
    template_path: Path
    schema_version: int
    text_format: str
    header: ResumeHeader
    section_order: tuple[str, ...]
    section_titles: dict[str, str]
    selection_limits: SelectionLimits
    experiences: tuple[ExperienceEntry, ...]
    educations: tuple[EducationEntry, ...]
    skills_rules: SkillsRules
    skill_categories: tuple[SkillCategory, ...]
    skills: tuple[SkillItem, ...]
    projects: tuple[ProjectEntry, ...]
    publications: tuple[PublicationItem, ...] = ()
    pinned_sections: tuple[str, ...] = DEFAULT_PINNED_SECTIONS

    def experience_by_id(self) -> dict[str, ExperienceEntry]:
        return {e.id: e for e in self.experiences}

    def education_by_id(self) -> dict[str, EducationEntry]:
        return {e.id: e for e in self.educations}

    def project_by_id(self) -> dict[str, ProjectEntry]:
        return {p.id: p for p in self.projects}

    def publication_by_id(self) -> dict[str, PublicationItem]:
        return {p.id: p for p in self.publications}

    def skill_by_id(self) -> dict[str, SkillItem]:
        return {s.id: s for s in self.skills}


@dataclass
class ResolvedSelection:
    """Validated, constraint-enforced selection ready for deterministic rendering & fitting."""

    experience_ids: list[str]
    education_ids: list[str]
    project_ids: list[str]
    selected_bullets: dict[str, list[str]]
    selected_coursework: dict[str, list[str]]
    selected_skills_by_cat: dict[str, list[str]]
    publication_ids: list[str] = field(default_factory=list)
    rejected_ids: list[str] = field(default_factory=list)
    optional_bullet_priority: list[tuple[str, str, str]] = field(default_factory=list)
    backup_bullets: list[tuple[str, str, str]] = field(default_factory=list)
    backup_generic_skills: list[str] = field(default_factory=list)
    optional_project_priority: list[str] = field(default_factory=list)
    optional_publication_priority: list[str] = field(default_factory=list)
    optional_coursework_priority: list[tuple[str, str]] = field(default_factory=list)
    optional_skill_priority: list[str] = field(default_factory=list)

    def copy(self) -> ResolvedSelection:
        return copy.deepcopy(self)


def _strip_href_urls(text: str) -> str:
    """Masks the URL argument of \\href{url}{label} so URL underscores/ampersands pass validation."""
    out: list[str] = []
    pos = 0
    for match in _HREF_WITH_URL_RE.finditer(text):
        out.append(text[pos : match.start(1)])
        out.append("URL")
        pos = match.end(1)
    out.append(text[pos:])
    return "".join(out)


def validate_latex_string(text: str, field_label: str) -> list[str]:
    """
    Checks a LaTeX fragment for common syntax hazards (unescaped %, &, _, #,
    unbalanced $ or braces) without rejecting valid math mode or macros like \\textit{}.
    """
    if not isinstance(text, str):
        return [f"{field_label}: expected string, got {type(text).__name__}."]
    if not text:
        return []

    errors: list[str] = []
    masked = _strip_href_urls(text)

    # Mask valid inline math ($...$ and \(...\)) before checking _, &, #
    masked = _PAREN_MATH_RE.sub(" MATH ", masked)
    masked = _INLINE_MATH_RE.sub(lambda m: m.group(0)[: m.group(0).find("$")] + " MATH ", masked)

    dollar_count = len(_UNESCAPED_DOLLAR_RE.findall(masked))
    if dollar_count % 2 != 0:
        errors.append(f"{field_label}: unbalanced unescaped '$' in {text!r}.")

    for match in _HAZARD_CHAR_RE.finditer(masked):
        ch = match.group(1)
        errors.append(f"{field_label}: unescaped LaTeX special character {ch!r} in {text!r}.")

    depth = 0
    for match in _UNESCAPED_BRACE_RE.finditer(masked):
        brace = match.group(1)
        if brace == "{":
            depth += 1
        else:
            depth -= 1
            if depth < 0:
                errors.append(f"{field_label}: unmatched closing '}}' in {text!r}.")
                break
    if depth > 0:
        errors.append(f"{field_label}: unclosed '{{' in {text!r}.")

    return errors


def clean_latex_inline(text: str) -> str:
    """Converts inline LaTeX markup to plain text for matching, BM25, and sync."""
    if not isinstance(text, str) or not text.strip():
        return ""
    out = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", text)
    out = re.sub(r"\\href\{([^{}]*)\}\{([^{}]*)\}", r"\2", out)
    for macro in ("textbf", "textit", "textsc", "emph", "underline", "text", "mathrm", "texttt"):
        pat = re.compile(rf"\\{macro}\{{([^{{}}]*)\}}")
        while pat.search(out):
            out = pat.sub(r"\1", out)
    for src, dst in (
        (r"\&", "&"),
        (r"\%", "%"),
        (r"\_", "_"),
        (r"\#", "#"),
        (r"\$", "$"),
        (r"$\cdot$", " | "),
        (r"\cdot", "|"),
        ("~", " "),
    ):
        out = out.replace(src, dst)
    out = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", out)
    out = re.sub(r"\\[a-zA-Z]+\*?", " ", out)
    out = out.replace("$", "").replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", out).strip()


def _load_yaml_dict(path: Path, hint_msg: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Resume bank file not found: {path}. {hint_msg}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ResumeBankValidationError(f"Invalid YAML syntax in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ResumeBankValidationError(f"{path}: expected YAML mapping/dict, got {type(raw).__name__}.")
    return raw


def _require_str(val: Any, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise ResumeBankValidationError(f"{label}: expected string, got {type(val).__name__}.")
    if not allow_empty and not val.strip():
        raise ResumeBankValidationError(f"{label}: string must not be empty.")
    return val


def _require_opt_str(val: Any, label: str, *, default: str = "") -> str:
    if val is None:
        return default
    return _require_str(val, label, allow_empty=True)


def _require_bool(val: Any, label: str, *, default: Optional[bool] = None) -> bool:
    if val is None and default is not None:
        return default
    if not isinstance(val, bool):
        raise ResumeBankValidationError(f"{label}: expected bool, got {type(val).__name__}.")
    return val


def _require_str_tuple(val: Any, label: str) -> tuple[str, ...]:
    if val is None:
        return ()
    if not isinstance(val, list):
        raise ResumeBankValidationError(f"{label}: expected list of strings, got {type(val).__name__}.")
    items: list[str] = []
    for idx, item in enumerate(val):
        if not isinstance(item, str) or not item.strip():
            raise ResumeBankValidationError(f"{label}[{idx}]: expected non-empty string, got {item!r}.")
        items.append(item.strip())
    return tuple(items)


def _require_pos_int(val: Any, label: str, default: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise ResumeBankValidationError(f"{label}: expected integer >= 1, got {val!r}.")
    return val


def _require_nonneg_int(val: Any, label: str, default: int) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ResumeBankValidationError(f"{label}: expected integer >= 0, got {val!r}.")
    return val


def _parse_bullets(
    raw_bullets: Any,
    label: str,
    seen_bullet_ids: set[str],
    latex_checks: list[tuple[str, str]],
) -> tuple[BulletItem, ...]:
    if not isinstance(raw_bullets, list) or not raw_bullets:
        raise ResumeBankValidationError(f"{label}: expected non-empty list of bullets.")
    bullets: list[BulletItem] = []
    for idx, raw in enumerate(raw_bullets):
        b_label = f"{label}[{idx}]"
        if not isinstance(raw, dict):
            raise ResumeBankValidationError(f"{b_label}: expected mapping.")
        bid = _require_str(raw.get("id"), f"{b_label}.id").strip()
        if bid in seen_bullet_ids:
            raise ResumeBankValidationError(f"{b_label}.id: duplicate bullet ID {bid!r}.")
        seen_bullet_ids.add(bid)
        text = _require_str(raw.get("text"), f"{b_label}.text").strip()
        latex_checks.append((text, f"{b_label}.text"))
        required = _require_bool(raw.get("required"), f"{b_label}.required", default=False)
        excl_raw = raw.get("exclusive_group")
        excl = _require_str(excl_raw, f"{b_label}.exclusive_group").strip() if excl_raw is not None else None
        skills = _require_str_tuple(raw.get("skills"), f"{b_label}.skills")
        tags = _require_str_tuple(raw.get("tags"), f"{b_label}.tags")
        bullets.append(
            BulletItem(
                id=bid,
                text=text,
                required=required,
                exclusive_group=excl,
                skills=skills,
                tags=tags,
            )
        )
    return tuple(bullets)


def load_resume_bank(
    bank_dir: Optional[Path | str] = None,
    *,
    validate_latex: bool = True,
) -> ResumeBank:
    """
    Loads and validates a modular YAML resume bank from `bank_dir`
    (defaulting to `user_data/resume_bank/` or `$RESUME_AGENT_USER_DIR/resume_bank/`).
    Falls back to `templates/resume_bank/template.tex` when `<bank_dir>/template.tex` is absent.
    """
    resolved_dir = Path(bank_dir) if bank_dir is not None else config_loader.get_default_resume_bank_dir()
    template_hint = config_loader.TEMPLATES_DIR / "resume_bank"
    hint = (
        f"Copy '{template_hint}' to '{resolved_dir}', run `setup_init.bat --import-resume <resume.tex>`, "
        f"or set {config_loader.USER_DATA_ENV_VAR}."
    )
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Resume bank directory not found: {resolved_dir}. {hint}")

    bank_raw = _load_yaml_dict(resolved_dir / "bank.yaml", hint)
    exp_raw = _load_yaml_dict(resolved_dir / "experience.yaml", hint)
    edu_raw = _load_yaml_dict(resolved_dir / "education.yaml", hint)
    skills_raw = _load_yaml_dict(resolved_dir / "skills.yaml", hint)
    pubs_path = resolved_dir / "publications.yaml"
    pubs_raw = _load_yaml_dict(pubs_path, hint) if pubs_path.is_file() else {"publications": []}

    projects_dir = resolved_dir / "projects"
    if not projects_dir.is_dir():
        raise FileNotFoundError(f"Resume bank projects directory not found: {projects_dir}. {hint}")
    project_files = sorted(projects_dir.glob("*.yaml")) + sorted(projects_dir.glob("*.yml"))

    latex_checks: list[tuple[str, str]] = []

    schema_version = bank_raw.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise ResumeBankValidationError(f"bank.yaml.schema_version: expected 1, got {schema_version!r}.")

    text_format = _require_str(bank_raw.get("text_format"), "bank.yaml.text_format").strip().lower()
    if text_format != "latex":
        raise ResumeBankValidationError(f"bank.yaml.text_format: expected 'latex', got {text_format!r}.")

    hdr_raw = bank_raw.get("header")
    if not isinstance(hdr_raw, dict):
        raise ResumeBankValidationError("bank.yaml.header: expected mapping.")
    full_name = _require_str(hdr_raw.get("full_name"), "bank.yaml.header.full_name").strip()
    latex_checks.append((full_name, "bank.yaml.header.full_name"))
    contact_items = _require_str_tuple(hdr_raw.get("contact_items"), "bank.yaml.header.contact_items")
    for idx, citem in enumerate(contact_items):
        latex_checks.append((citem, f"bank.yaml.header.contact_items[{idx}]"))

    raw_links = hdr_raw.get("links") or []
    if not isinstance(raw_links, list):
        raise ResumeBankValidationError("bank.yaml.header.links: expected list.")
    links: list[HeaderLink] = []
    for idx, item in enumerate(raw_links):
        if not isinstance(item, dict):
            raise ResumeBankValidationError(f"bank.yaml.header.links[{idx}]: expected mapping.")
        lbl = _require_str(item.get("label"), f"bank.yaml.header.links[{idx}].label").strip()
        url = _require_str(item.get("url"), f"bank.yaml.header.links[{idx}].url").strip()
        latex_checks.append((lbl, f"bank.yaml.header.links[{idx}].label"))
        links.append(HeaderLink(label=lbl, url=url))

    sec_order = _require_str_tuple(bank_raw.get("section_order"), "bank.yaml.section_order")
    if not sec_order:
        raise ResumeBankValidationError("bank.yaml.section_order: must not be empty.")
    seen_sec: set[str] = set()
    for sec in sec_order:
        if sec not in ALLOWED_SECTIONS:
            raise ResumeBankValidationError(
                f"bank.yaml.section_order: unknown section {sec!r} (allowed: {ALLOWED_SECTIONS})."
            )
        if sec in seen_sec:
            raise ResumeBankValidationError(f"bank.yaml.section_order: duplicate section {sec!r}.")
        seen_sec.add(sec)

    default_titles = {
        "experience": "Experience",
        "education": "Education",
        "publications": "Publications",
        "skills": "Skills",
        "projects": "Projects",
    }
    raw_pinned_secs = bank_raw.get("pinned_sections")
    if raw_pinned_secs is None:
        pinned_sections = DEFAULT_PINNED_SECTIONS
    else:
        pinned_sec_tuple = _require_str_tuple(raw_pinned_secs, "bank.yaml.pinned_sections")
        seen_pinned: set[str] = set()
        for sec in pinned_sec_tuple:
            if sec not in ALLOWED_SECTIONS:
                raise ResumeBankValidationError(
                    f"bank.yaml.pinned_sections: unknown section {sec!r} (allowed: {ALLOWED_SECTIONS})."
                )
            if sec in seen_pinned:
                raise ResumeBankValidationError(f"bank.yaml.pinned_sections: duplicate section {sec!r}.")
            seen_pinned.add(sec)
        pinned_sections = pinned_sec_tuple
    raw_titles = bank_raw.get("section_titles") or {}
    if not isinstance(raw_titles, dict):
        raise ResumeBankValidationError("bank.yaml.section_titles: expected mapping.")
    section_titles = dict(default_titles)
    for k, v in raw_titles.items():
        if k not in ALLOWED_SECTIONS:
            raise ResumeBankValidationError(f"bank.yaml.section_titles: unknown section {k!r}.")
        t_str = _require_str(v, f"bank.yaml.section_titles.{k}").strip()
        latex_checks.append((t_str, f"bank.yaml.section_titles.{k}"))
        section_titles[k] = t_str

    raw_limits = bank_raw.get("selection_limits") or {}
    if not isinstance(raw_limits, dict):
        raise ResumeBankValidationError("bank.yaml.selection_limits: expected mapping.")
    raw_fill = raw_limits.get("min_page_fill_ratio", 0.9)
    if isinstance(raw_fill, bool) or not isinstance(raw_fill, (int, float)) or not (0.0 < float(raw_fill) <= 1.0):
        raise ResumeBankValidationError(
            f"bank.yaml.selection_limits.min_page_fill_ratio: expected float in (0.0, 1.0], got {raw_fill!r}."
        )
    selection_limits = SelectionLimits(
        max_experience_entries=_require_pos_int(
            raw_limits.get("max_experience_entries"), "bank.yaml.selection_limits.max_experience_entries", 3
        ),
        max_bullets_per_experience=_require_pos_int(
            raw_limits.get("max_bullets_per_experience"), "bank.yaml.selection_limits.max_bullets_per_experience", 4
        ),
        max_projects=_require_nonneg_int(
            raw_limits.get("max_projects"), "bank.yaml.selection_limits.max_projects", 2
        ),
        max_bullets_per_project=_require_pos_int(
            raw_limits.get("max_bullets_per_project"), "bank.yaml.selection_limits.max_bullets_per_project", 3
        ),
        max_publications=_require_nonneg_int(
            raw_limits.get("max_publications"), "bank.yaml.selection_limits.max_publications", 3
        ),
        max_skills_per_category=_require_pos_int(
            raw_limits.get("max_skills_per_category"), "bank.yaml.selection_limits.max_skills_per_category", 10
        ),
        min_page_fill_ratio=float(raw_fill),
    )

    # Experience
    raw_exps = exp_raw.get("experiences")
    if not isinstance(raw_exps, list):
        raise ResumeBankValidationError("experience.yaml.experiences: expected list.")
    seen_exp_ids: set[str] = set()
    seen_bullet_ids: set[str] = set()
    experiences: list[ExperienceEntry] = []
    for idx, item in enumerate(raw_exps):
        e_lbl = f"experience.yaml.experiences[{idx}]"
        if not isinstance(item, dict):
            raise ResumeBankValidationError(f"{e_lbl}: expected mapping.")
        eid = _require_str(item.get("id"), f"{e_lbl}.id").strip()
        if eid in seen_exp_ids:
            raise ResumeBankValidationError(f"{e_lbl}.id: duplicate experience ID {eid!r}.")
        seen_exp_ids.add(eid)
        company = _require_str(item.get("company"), f"{e_lbl}.company").strip()
        title = _require_str(item.get("title"), f"{e_lbl}.title").strip()
        location = _require_opt_str(item.get("location"), f"{e_lbl}.location").strip()
        start_date = _require_opt_str(item.get("start_date"), f"{e_lbl}.start_date").strip()
        end_date = _require_opt_str(item.get("end_date"), f"{e_lbl}.end_date").strip()
        dates = _require_opt_str(item.get("dates"), f"{e_lbl}.dates").strip()
        if not dates and (start_date or end_date):
            dates = f"{start_date} -- {end_date}".strip(" -")
        pinned = _require_bool(item.get("pinned"), f"{e_lbl}.pinned", default=False)
        bullets = _parse_bullets(item.get("bullets"), f"{e_lbl}.bullets", seen_bullet_ids, latex_checks)
        for txt, lbl in (
            (company, f"{e_lbl}.company"),
            (title, f"{e_lbl}.title"),
            (location, f"{e_lbl}.location"),
            (dates, f"{e_lbl}.dates"),
        ):
            if txt:
                latex_checks.append((txt, lbl))
        experiences.append(
            ExperienceEntry(
                id=eid,
                company=company,
                title=title,
                location=location,
                start_date=start_date,
                end_date=end_date,
                dates=dates,
                pinned=pinned,
                bullets=bullets,
            )
        )

    # Education
    raw_edus = edu_raw.get("educations")
    if not isinstance(raw_edus, list):
        raise ResumeBankValidationError("education.yaml.educations: expected list.")
    seen_edu_ids: set[str] = set()
    seen_cw_ids: set[str] = set()
    educations: list[EducationEntry] = []
    for idx, item in enumerate(raw_edus):
        ed_lbl = f"education.yaml.educations[{idx}]"
        if not isinstance(item, dict):
            raise ResumeBankValidationError(f"{ed_lbl}: expected mapping.")
        ed_id = _require_str(item.get("id"), f"{ed_lbl}.id").strip()
        if ed_id in seen_edu_ids:
            raise ResumeBankValidationError(f"{ed_lbl}.id: duplicate education ID {ed_id!r}.")
        seen_edu_ids.add(ed_id)
        inst = _require_str(item.get("institution"), f"{ed_lbl}.institution").strip()
        deg = _require_str(item.get("degree"), f"{ed_lbl}.degree").strip()
        fld = _require_opt_str(item.get("field"), f"{ed_lbl}.field").strip()
        grad = _require_opt_str(item.get("graduation_date"), f"{ed_lbl}.graduation_date").strip()
        dates = _require_opt_str(item.get("dates"), f"{ed_lbl}.dates").strip() or grad
        loc = _require_opt_str(item.get("location"), f"{ed_lbl}.location").strip()
        pinned = _require_bool(item.get("pinned"), f"{ed_lbl}.pinned", default=False)
        notes = _require_str_tuple(item.get("notes"), f"{ed_lbl}.notes")
        for n_idx, note in enumerate(notes):
            latex_checks.append((note, f"{ed_lbl}.notes[{n_idx}]"))

        raw_cw = item.get("coursework") or []
        if not isinstance(raw_cw, list):
            raise ResumeBankValidationError(f"{ed_lbl}.coursework: expected list.")
        coursework: list[CourseworkItem] = []
        for c_idx, cw in enumerate(raw_cw):
            cw_lbl = f"{ed_lbl}.coursework[{c_idx}]"
            if not isinstance(cw, dict):
                raise ResumeBankValidationError(f"{cw_lbl}: expected mapping.")
            cid = _require_str(cw.get("id"), f"{cw_lbl}.id").strip()
            if cid in seen_cw_ids:
                raise ResumeBankValidationError(f"{cw_lbl}.id: duplicate coursework ID {cid!r}.")
            seen_cw_ids.add(cid)
            cname = _require_str(cw.get("name"), f"{cw_lbl}.name").strip()
            latex_checks.append((cname, f"{cw_lbl}.name"))
            ctags = _require_str_tuple(cw.get("tags"), f"{cw_lbl}.tags")
            coursework.append(CourseworkItem(id=cid, name=cname, tags=ctags))

        for txt, lbl in (
            (inst, f"{ed_lbl}.institution"),
            (deg, f"{ed_lbl}.degree"),
            (fld, f"{ed_lbl}.field"),
            (dates, f"{ed_lbl}.dates"),
            (loc, f"{ed_lbl}.location"),
        ):
            if txt:
                latex_checks.append((txt, lbl))

        educations.append(
            EducationEntry(
                id=ed_id,
                institution=inst,
                degree=deg,
                field=fld,
                graduation_date=grad,
                dates=dates,
                location=loc,
                pinned=pinned,
                notes=notes,
                coursework=tuple(coursework),
            )
        )

    # Skills
    raw_rules = skills_raw.get("rules") or {}
    if not isinstance(raw_rules, dict):
        raise ResumeBankValidationError("skills.yaml.rules: expected mapping.")
    skills_rules = SkillsRules(
        max_tier3_total=_require_nonneg_int(
            raw_rules.get("max_tier3_total"), "skills.yaml.rules.max_tier3_total", 2
        ),
        prefer_substantiated=_require_bool(
            raw_rules.get("prefer_substantiated"), "skills.yaml.rules.prefer_substantiated", default=True
        ),
    )

    raw_cats = skills_raw.get("categories")
    if not isinstance(raw_cats, list) or not raw_cats:
        raise ResumeBankValidationError("skills.yaml.categories: expected non-empty list.")
    seen_cat_ids: set[str] = set()
    skill_categories: list[SkillCategory] = []
    for idx, cat in enumerate(raw_cats):
        c_lbl = f"skills.yaml.categories[{idx}]"
        if not isinstance(cat, dict):
            raise ResumeBankValidationError(f"{c_lbl}: expected mapping.")
        cid = _require_str(cat.get("id"), f"{c_lbl}.id").strip()
        if cid in seen_cat_ids:
            raise ResumeBankValidationError(f"{c_lbl}.id: duplicate category ID {cid!r}.")
        seen_cat_ids.add(cid)
        clabel = _require_str(cat.get("label"), f"{c_lbl}.label").strip()
        latex_checks.append((clabel, f"{c_lbl}.label"))
        skill_categories.append(SkillCategory(id=cid, label=clabel))

    raw_skills = skills_raw.get("skills")
    if not isinstance(raw_skills, list):
        raise ResumeBankValidationError("skills.yaml.skills: expected list.")
    seen_skill_ids: set[str] = set()
    skills: list[SkillItem] = []
    for idx, sk in enumerate(raw_skills):
        s_lbl = f"skills.yaml.skills[{idx}]"
        if not isinstance(sk, dict):
            raise ResumeBankValidationError(f"{s_lbl}: expected mapping.")
        sid = _require_str(sk.get("id"), f"{s_lbl}.id").strip()
        if sid in seen_skill_ids:
            raise ResumeBankValidationError(f"{s_lbl}.id: duplicate skill ID {sid!r}.")
        seen_skill_ids.add(sid)
        sname = _require_str(sk.get("name"), f"{s_lbl}.name").strip()
        latex_checks.append((sname, f"{s_lbl}.name"))
        scat = _require_str(sk.get("category"), f"{s_lbl}.category").strip()
        if scat not in seen_cat_ids:
            raise ResumeBankValidationError(
                f"{s_lbl}.category: unknown category {scat!r} (defined: {sorted(seen_cat_ids)})."
            )
        tier = sk.get("tier", 2)
        if isinstance(tier, bool) or tier not in (1, 2, 3):
            raise ResumeBankValidationError(f"{s_lbl}.tier: expected 1, 2, or 3, got {tier!r}.")
        always_include = _require_bool(sk.get("always_include"), f"{s_lbl}.always_include", default=False)
        generic_fill = _require_bool(sk.get("generic_fill"), f"{s_lbl}.generic_fill", default=False)
        aliases = _require_str_tuple(sk.get("aliases"), f"{s_lbl}.aliases")
        skills.append(
            SkillItem(
                id=sid,
                name=sname,
                category=scat,
                tier=int(tier),
                always_include=always_include,
                generic_fill=generic_fill,
                aliases=aliases,
            )
        )

    # Projects (1 YAML file per project)
    seen_proj_ids: set[str] = set()
    projects: list[ProjectEntry] = []
    for pfile in project_files:
        praw = _load_yaml_dict(pfile, hint)
        p_lbl = f"projects/{pfile.name}"
        pid = _require_str(praw.get("id"), f"{p_lbl}.id").strip()
        if pid in seen_proj_ids:
            raise ResumeBankValidationError(f"{p_lbl}.id: duplicate project ID {pid!r}.")
        seen_proj_ids.add(pid)
        pname = _require_str(praw.get("name"), f"{p_lbl}.name").strip()
        latex_checks.append((pname, f"{p_lbl}.name"))
        purl_raw = praw.get("url")
        purl = _require_str(purl_raw, f"{p_lbl}.url").strip() if purl_raw is not None else None
        pdates_raw = praw.get("dates")
        pdates = _require_str(pdates_raw, f"{p_lbl}.dates").strip() if pdates_raw is not None else None
        if pdates:
            latex_checks.append((pdates, f"{p_lbl}.dates"))
        pinned = _require_bool(praw.get("pinned"), f"{p_lbl}.pinned", default=False)
        ptags = _require_str_tuple(praw.get("tags"), f"{p_lbl}.tags")
        pskills = _require_str_tuple(praw.get("skills"), f"{p_lbl}.skills")
        pbullets = _parse_bullets(praw.get("bullets"), f"{p_lbl}.bullets", seen_bullet_ids, latex_checks)
        projects.append(
            ProjectEntry(
                id=pid,
                name=pname,
                url=purl,
                dates=pdates,
                pinned=pinned,
                tags=ptags,
                skills=pskills,
                bullets=pbullets,
            )
        )

    # Publications (optional publications.yaml)
    raw_pubs = pubs_raw.get("publications")
    if raw_pubs is None:
        raw_pubs = []
    if not isinstance(raw_pubs, list):
        raise ResumeBankValidationError("publications.yaml.publications: expected list.")
    seen_pub_ids: set[str] = set()
    publications: list[PublicationItem] = []
    for idx, item in enumerate(raw_pubs):
        pub_lbl = f"publications.yaml.publications[{idx}]"
        if not isinstance(item, dict):
            raise ResumeBankValidationError(f"{pub_lbl}: expected mapping.")
        pub_id = _require_str(item.get("id"), f"{pub_lbl}.id").strip()
        if pub_id in seen_pub_ids:
            raise ResumeBankValidationError(f"{pub_lbl}.id: duplicate publication ID {pub_id!r}.")
        seen_pub_ids.add(pub_id)
        pub_title = _require_str(item.get("title"), f"{pub_lbl}.title").strip()
        pub_authors = _require_str(item.get("authors"), f"{pub_lbl}.authors").strip()
        pub_venue = _require_str(item.get("venue"), f"{pub_lbl}.venue").strip()
        pub_url = _require_opt_str(item.get("url"), f"{pub_lbl}.url").strip()
        pub_format = _require_opt_str(item.get("format"), f"{pub_lbl}.format").strip()
        pub_notes = _require_opt_str(item.get("notes"), f"{pub_lbl}.notes").strip()
        pub_tags = _require_str_tuple(item.get("tags"), f"{pub_lbl}.tags")
        pub_pinned = _require_bool(item.get("pinned"), f"{pub_lbl}.pinned", default=False)
        for txt, lbl in (
            (pub_title, f"{pub_lbl}.title"),
            (pub_authors, f"{pub_lbl}.authors"),
            (pub_venue, f"{pub_lbl}.venue"),
            (pub_format, f"{pub_lbl}.format"),
            (pub_notes, f"{pub_lbl}.notes"),
        ):
            if txt:
                latex_checks.append((txt, lbl))
        publications.append(
            PublicationItem(
                id=pub_id,
                title=pub_title,
                authors=pub_authors,
                venue=pub_venue,
                url=pub_url,
                format=pub_format,
                notes=pub_notes,
                tags=pub_tags,
                pinned=pub_pinned,
            )
        )

    # Template resolution with fallback to default template.tex
    user_template = resolved_dir / "template.tex"
    template_path = user_template if user_template.is_file() else DEFAULT_TEMPLATE_PATH
    if not template_path.is_file():
        raise FileNotFoundError(f"Resume template not found: {template_path}")

    if validate_latex:
        all_errors: list[str] = []
        for text_val, lbl in latex_checks:
            all_errors.extend(validate_latex_string(text_val, lbl))
        if all_errors:
            raise ResumeBankValidationError("LaTeX syntax hazard(s): " + "; ".join(all_errors[:5]))

    return ResumeBank(
        bank_dir=resolved_dir,
        template_path=template_path,
        schema_version=int(schema_version),
        text_format=text_format,
        header=ResumeHeader(
            full_name=full_name,
            contact_items=contact_items,
            links=tuple(links),
        ),
        section_order=sec_order,
        section_titles=section_titles,
        selection_limits=selection_limits,
        experiences=tuple(experiences),
        educations=tuple(educations),
        skills_rules=skills_rules,
        skill_categories=tuple(skill_categories),
        skills=tuple(skills),
        projects=tuple(projects),
        publications=tuple(publications),
        pinned_sections=pinned_sections,
    )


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


def validate_template_tex(template_text: str) -> None:
    """Validates that custom template.tex is non-empty and contains required render markers."""
    if not isinstance(template_text, str) or not template_text.strip():
        raise ResumeBankValidationError("template.tex must be a non-empty LaTeX template.")
    if "%%HEADER%%" not in template_text:
        raise ResumeBankValidationError("template.tex must contain the '%%HEADER%%' placeholder.")
    if "%%SECTIONS%%" not in template_text:
        raise ResumeBankValidationError("template.tex must contain the '%%SECTIONS%%' placeholder.")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        for attempt in range(6):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError:
                if attempt >= 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _dump_yaml_str(data: Any) -> str:
    return yaml.safe_dump(
        data,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def _clean_opt_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        return raw  # let load_resume_bank raise schema error
    return [str(item).strip() for item in raw if str(item).strip()]


def _normalize_bullets_payload(raw_bullets: Any) -> Any:
    if not isinstance(raw_bullets, list):
        return raw_bullets
    out: list[Any] = []
    for item in raw_bullets:
        if not isinstance(item, dict):
            out.append(item)
            continue
        excl = item.get("exclusive_group")
        if isinstance(excl, str) and not excl.strip():
            excl = None
        out.append(
            {
                "id": item.get("id"),
                "text": item.get("text"),
                "required": bool(item.get("required", False)) if isinstance(item.get("required", False), bool) else item.get("required"),
                "exclusive_group": excl,
                "skills": _clean_opt_str_list(item.get("skills")),
                "tags": _clean_opt_str_list(item.get("tags")),
            }
        )
    return out


def _normalize_bank_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_hdr = payload.get("header")
    if isinstance(raw_hdr, Mapping):
        raw_links = raw_hdr.get("links") or []
        norm_links = [
            {"label": ln.get("label"), "url": ln.get("url")} if isinstance(ln, Mapping) else ln
            for ln in raw_links
        ] if isinstance(raw_links, list) else raw_links
        header_out: Any = {
            "full_name": raw_hdr.get("full_name"),
            "contact_items": _clean_opt_str_list(raw_hdr.get("contact_items")),
            "links": norm_links,
        }
    else:
        header_out = raw_hdr

    out: dict[str, Any] = {
        "schema_version": payload.get("schema_version", 1),
        "text_format": payload.get("text_format", "latex"),
        "header": header_out,
        "section_order": payload.get("section_order"),
        "section_titles": payload.get("section_titles"),
        "selection_limits": payload.get("selection_limits"),
    }
    if "pinned_sections" in payload and payload.get("pinned_sections") is not None:
        out["pinned_sections"] = _clean_opt_str_list(payload.get("pinned_sections"))
    return out


def _normalize_experience_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_exps = payload.get("experiences")
    if not isinstance(raw_exps, list):
        return {"experiences": raw_exps}
    exps_out: list[Any] = []
    for item in raw_exps:
        if not isinstance(item, Mapping):
            exps_out.append(item)
            continue
        exps_out.append(
            {
                "id": item.get("id"),
                "company": item.get("company"),
                "title": item.get("title"),
                "location": item.get("location", "") or "",
                "start_date": item.get("start_date", "") or "",
                "end_date": item.get("end_date", "") or "",
                "dates": item.get("dates", "") or "",
                "pinned": item.get("pinned", False),
                "bullets": _normalize_bullets_payload(item.get("bullets")),
            }
        )
    return {"experiences": exps_out}


def _normalize_education_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_edus = payload.get("educations")
    if not isinstance(raw_edus, list):
        return {"educations": raw_edus}
    edus_out: list[Any] = []
    for item in raw_edus:
        if not isinstance(item, Mapping):
            edus_out.append(item)
            continue
        raw_cw = item.get("coursework") or []
        cw_out: Any
        if isinstance(raw_cw, list):
            cw_out = [
                {
                    "id": cw.get("id"),
                    "name": cw.get("name"),
                    "tags": _clean_opt_str_list(cw.get("tags")),
                }
                if isinstance(cw, Mapping)
                else cw
                for cw in raw_cw
            ]
        else:
            cw_out = raw_cw
        edus_out.append(
            {
                "id": item.get("id"),
                "institution": item.get("institution"),
                "degree": item.get("degree"),
                "field": item.get("field", "") or "",
                "graduation_date": item.get("graduation_date", "") or "",
                "dates": item.get("dates", "") or "",
                "location": item.get("location", "") or "",
                "pinned": item.get("pinned", False),
                "notes": _clean_opt_str_list(item.get("notes")),
                "coursework": cw_out,
            }
        )
    return {"educations": edus_out}


def _normalize_skills_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_rules = payload.get("rules")
    rules_out: Any = (
        {
            "max_tier3_total": raw_rules.get("max_tier3_total", 2),
            "prefer_substantiated": raw_rules.get("prefer_substantiated", True),
        }
        if isinstance(raw_rules, Mapping)
        else raw_rules
    )
    raw_cats = payload.get("categories")
    cats_out: Any = (
        [
            {"id": c.get("id"), "label": c.get("label")} if isinstance(c, Mapping) else c
            for c in raw_cats
        ]
        if isinstance(raw_cats, list)
        else raw_cats
    )
    raw_skills = payload.get("skills")
    skills_out: Any
    if isinstance(raw_skills, list):
        skills_out = [
            {
                "id": sk.get("id"),
                "name": sk.get("name"),
                "category": sk.get("category"),
                "tier": sk.get("tier", 2),
                "always_include": sk.get("always_include", False),
                "generic_fill": sk.get("generic_fill", False),
                "aliases": _clean_opt_str_list(sk.get("aliases")),
            }
            if isinstance(sk, Mapping)
            else sk
            for sk in raw_skills
        ]
    else:
        skills_out = raw_skills
    return {"rules": rules_out, "categories": cats_out, "skills": skills_out}


def _normalize_project_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    url_val = payload.get("url")
    if isinstance(url_val, str) and not url_val.strip():
        url_val = None
    dates_val = payload.get("dates")
    if isinstance(dates_val, str) and not dates_val.strip():
        dates_val = None
    return {
        "id": payload.get("id"),
        "name": payload.get("name"),
        "url": url_val,
        "dates": dates_val,
        "pinned": payload.get("pinned", False),
        "tags": _clean_opt_str_list(payload.get("tags")),
        "skills": _clean_opt_str_list(payload.get("skills")),
        "bullets": _normalize_bullets_payload(payload.get("bullets")),
    }


def _normalize_publications_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_pubs = payload.get("publications")
    if not isinstance(raw_pubs, list):
        return {"publications": raw_pubs}
    pubs_out: list[Any] = []
    for item in raw_pubs:
        if not isinstance(item, Mapping):
            pubs_out.append(item)
            continue
        pubs_out.append(
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "authors": item.get("authors"),
                "venue": item.get("venue"),
                "url": item.get("url", "") or "",
                "format": item.get("format", "") or "",
                "notes": item.get("notes", "") or "",
                "tags": _clean_opt_str_list(item.get("tags")),
                "pinned": item.get("pinned", False),
            }
        )
    return {"publications": pubs_out}


def sanitize_project_stem(raw_name: str) -> str:
    """Validates and converts a project ID/name into a safe YAML filename stem."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ResumeBankValidationError("Project ID/name must be a non-empty string.")
    cleaned = raw_name.strip()
    if any(tok in cleaned for tok in ("/", "\\", "..", "\x00")) or cleaned.startswith("."):
        raise ResumeBankValidationError(f"Invalid project identifier {raw_name!r}.")
    stem = re.sub(r"[^a-z0-9_-]+", "_", cleaned.lower()).strip("_-")[:64]
    if not stem:
        raise ResumeBankValidationError(f"Project identifier {raw_name!r} produces empty filename.")
    return stem


def _find_project_file(bank_dir: Path, project_id: str) -> Path:
    """Locates an existing project YAML inside `<bank_dir>/projects/` by ID or filename stem."""
    if not isinstance(project_id, str) or not project_id.strip():
        raise ResumeBankValidationError("Project identifier must not be empty.")
    cleaned = project_id.strip()
    if any(tok in cleaned for tok in ("/", "\\", "..", "\x00")) or cleaned.startswith("."):
        raise ResumeBankValidationError(f"Invalid project identifier {project_id!r}.")

    projects_dir = (bank_dir / "projects").resolve()
    if not projects_dir.is_dir():
        raise FileNotFoundError(f"Projects directory not found: {projects_dir}")

    project_files = sorted(projects_dir.glob("*.yaml")) + sorted(projects_dir.glob("*.yml"))
    for pfile in project_files:
        resolved = pfile.resolve()
        if not resolved.is_relative_to(projects_dir) or resolved == projects_dir:
            continue
        try:
            raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            raw = None
        if isinstance(raw, dict) and str(raw.get("id") or "").strip() == cleaned:
            return resolved
    for pfile in project_files:
        resolved = pfile.resolve()
        if not resolved.is_relative_to(projects_dir) or resolved == projects_dir:
            continue
        if resolved.stem == cleaned:
            return resolved
    raise FileNotFoundError(f"Project '{cleaned}' not found in {projects_dir}.")


def _stage_and_validate_bank(
    bank_dir: Path,
    *,
    overrides: Optional[Mapping[str, str]] = None,
    deletions: Iterable[str] = (),
) -> ResumeBank:
    """Copies `bank_dir` to a temporary directory, applies pending edits, and validates the whole bank."""
    resolved_bank = Path(bank_dir).resolve()
    with tempfile.TemporaryDirectory(prefix="rb_stage_") as tmp_str:
        stage_dir = Path(tmp_str) / "resume_bank"
        if resolved_bank.is_dir():
            shutil.copytree(resolved_bank, stage_dir)
        else:
            stage_dir.mkdir(parents=True, exist_ok=True)
        (stage_dir / "projects").mkdir(parents=True, exist_ok=True)
        stage_resolved = stage_dir.resolve()

        for rel_del in deletions:
            target = (stage_dir / rel_del).resolve()
            if not target.is_relative_to(stage_resolved) or target == stage_resolved:
                raise ResumeBankValidationError(f"Invalid staged deletion path: {rel_del!r}")
            if target.is_file():
                target.unlink()

        for rel_path, content in (overrides or {}).items():
            target = (stage_dir / rel_path).resolve()
            if not target.is_relative_to(stage_resolved) or target == stage_resolved:
                raise ResumeBankValidationError(f"Invalid staged override path: {rel_path!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        return load_resume_bank(stage_dir, validate_latex=True)


def serialize_bank_to_dict(bank: ResumeBank) -> dict[str, Any]:
    """Converts a loaded `ResumeBank` into a JSON-serializable dictionary for dashboard APIs."""
    projects_dir = bank.bank_dir / "projects"
    id_to_filename: dict[str, str] = {}
    if projects_dir.is_dir():
        for pfile in sorted(projects_dir.glob("*.yaml")) + sorted(projects_dir.glob("*.yml")):
            try:
                raw = yaml.safe_load(pfile.read_text(encoding="utf-8"))
            except yaml.YAMLError:
                raw = None
            if isinstance(raw, dict) and raw.get("id"):
                id_to_filename[str(raw["id"]).strip()] = pfile.name

    user_template = bank.bank_dir / "template.tex"
    is_custom_template = user_template.is_file()
    template_content = bank.template_path.read_text(encoding="utf-8") if bank.template_path.is_file() else ""

    return {
        "bank_dir": str(bank.bank_dir),
        "bank": {
            "schema_version": bank.schema_version,
            "text_format": bank.text_format,
            "header": {
                "full_name": bank.header.full_name,
                "contact_items": list(bank.header.contact_items),
                "links": [{"label": ln.label, "url": ln.url} for ln in bank.header.links],
            },
            "section_order": list(bank.section_order),
            "pinned_sections": list(bank.pinned_sections),
            "section_titles": dict(bank.section_titles),
            "selection_limits": {
                "max_experience_entries": bank.selection_limits.max_experience_entries,
                "max_bullets_per_experience": bank.selection_limits.max_bullets_per_experience,
                "max_projects": bank.selection_limits.max_projects,
                "max_bullets_per_project": bank.selection_limits.max_bullets_per_project,
                "max_publications": bank.selection_limits.max_publications,
                "max_skills_per_category": bank.selection_limits.max_skills_per_category,
                "min_page_fill_ratio": bank.selection_limits.min_page_fill_ratio,
            },
        },
        "experiences": [
            {
                "id": e.id,
                "company": e.company,
                "title": e.title,
                "location": e.location,
                "start_date": e.start_date,
                "end_date": e.end_date,
                "dates": e.dates,
                "pinned": e.pinned,
                "bullets": [
                    {
                        "id": b.id,
                        "text": b.text,
                        "required": b.required,
                        "exclusive_group": b.exclusive_group,
                        "skills": list(b.skills),
                        "tags": list(b.tags),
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
                "degree": ed.degree,
                "field": ed.field,
                "graduation_date": ed.graduation_date,
                "dates": ed.dates,
                "location": ed.location,
                "pinned": ed.pinned,
                "notes": list(ed.notes),
                "coursework": [
                    {"id": cw.id, "name": cw.name, "tags": list(cw.tags)}
                    for cw in ed.coursework
                ],
            }
            for ed in bank.educations
        ],
        "skills": {
            "rules": {
                "max_tier3_total": bank.skills_rules.max_tier3_total,
                "prefer_substantiated": bank.skills_rules.prefer_substantiated,
            },
            "categories": [
                {"id": cat.id, "label": cat.label} for cat in bank.skill_categories
            ],
            "skills": [
                {
                    "id": sk.id,
                    "name": sk.name,
                    "category": sk.category,
                    "tier": sk.tier,
                    "always_include": sk.always_include,
                    "generic_fill": sk.generic_fill,
                    "aliases": list(sk.aliases),
                }
                for sk in bank.skills
            ],
        },
        "projects": [
            {
                "id": p.id,
                "name": p.name,
                "url": p.url,
                "dates": p.dates,
                "pinned": p.pinned,
                "tags": list(p.tags),
                "skills": list(p.skills),
                "filename": id_to_filename.get(p.id, f"{p.id}.yaml"),
                "bullets": [
                    {
                        "id": b.id,
                        "text": b.text,
                        "required": b.required,
                        "exclusive_group": b.exclusive_group,
                        "skills": list(b.skills),
                        "tags": list(b.tags),
                    }
                    for b in p.bullets
                ],
            }
            for p in bank.projects
        ],
        "publications": [
            {
                "id": p.id,
                "title": p.title,
                "authors": p.authors,
                "venue": p.venue,
                "url": p.url,
                "format": p.format,
                "notes": p.notes,
                "tags": list(p.tags),
                "pinned": p.pinned,
            }
            for p in bank.publications
        ],
        "template": {
            "is_custom": is_custom_template,
            "content": template_content,
        },
    }


def save_bank_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> ResumeBank:
    yaml_text = _dump_yaml_str(_normalize_bank_payload(payload))
    _stage_and_validate_bank(bank_dir, overrides={"bank.yaml": yaml_text})
    _atomic_write_text(Path(bank_dir) / "bank.yaml", yaml_text)
    return load_resume_bank(bank_dir, validate_latex=True)


def save_experience_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> ResumeBank:
    yaml_text = _dump_yaml_str(_normalize_experience_payload(payload))
    _stage_and_validate_bank(bank_dir, overrides={"experience.yaml": yaml_text})
    _atomic_write_text(Path(bank_dir) / "experience.yaml", yaml_text)
    return load_resume_bank(bank_dir, validate_latex=True)


def save_education_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> ResumeBank:
    yaml_text = _dump_yaml_str(_normalize_education_payload(payload))
    _stage_and_validate_bank(bank_dir, overrides={"education.yaml": yaml_text})
    _atomic_write_text(Path(bank_dir) / "education.yaml", yaml_text)
    return load_resume_bank(bank_dir, validate_latex=True)


def save_skills_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> ResumeBank:
    yaml_text = _dump_yaml_str(_normalize_skills_payload(payload))
    _stage_and_validate_bank(bank_dir, overrides={"skills.yaml": yaml_text})
    _atomic_write_text(Path(bank_dir) / "skills.yaml", yaml_text)
    return load_resume_bank(bank_dir, validate_latex=True)


def save_publications_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> ResumeBank:
    yaml_text = _dump_yaml_str(_normalize_publications_payload(payload))
    _stage_and_validate_bank(bank_dir, overrides={"publications.yaml": yaml_text})
    _atomic_write_text(Path(bank_dir) / "publications.yaml", yaml_text)
    return load_resume_bank(bank_dir, validate_latex=True)


def create_project_yaml(bank_dir: Path, payload: Mapping[str, Any]) -> tuple[ResumeBank, Path]:
    resolved_bank = Path(bank_dir).resolve()
    projects_dir = (resolved_bank / "projects").resolve()
    projects_dir.mkdir(parents=True, exist_ok=True)

    norm = _normalize_project_payload(payload)
    raw_stem = str(norm.get("id") or norm.get("name") or "")
    stem = sanitize_project_stem(raw_stem)
    if stem.startswith("proj_") and len(stem) > 5:
        stem = stem[5:]
    candidate = (projects_dir / f"{stem}.yaml").resolve()
    idx = 2
    while candidate.exists():
        candidate = (projects_dir / f"{stem}_{idx}.yaml").resolve()
        idx += 1
    if not candidate.is_relative_to(projects_dir) or candidate == projects_dir:
        raise ResumeBankValidationError("Invalid project file destination.")

    yaml_text = _dump_yaml_str(norm)
    rel_path = f"projects/{candidate.name}"
    _stage_and_validate_bank(resolved_bank, overrides={rel_path: yaml_text})
    _atomic_write_text(candidate, yaml_text)
    return load_resume_bank(resolved_bank, validate_latex=True), candidate


def update_project_yaml(
    bank_dir: Path,
    project_id: str,
    payload: Mapping[str, Any],
) -> tuple[ResumeBank, Path]:
    resolved_bank = Path(bank_dir).resolve()
    existing_file = _find_project_file(resolved_bank, project_id)
    norm = _normalize_project_payload(payload)
    if not norm.get("id"):
        norm["id"] = project_id
    yaml_text = _dump_yaml_str(norm)
    rel_path = f"projects/{existing_file.name}"
    _stage_and_validate_bank(resolved_bank, overrides={rel_path: yaml_text})
    _atomic_write_text(existing_file, yaml_text)
    return load_resume_bank(resolved_bank, validate_latex=True), existing_file


def delete_project_yaml(bank_dir: Path, project_id: str) -> ResumeBank:
    resolved_bank = Path(bank_dir).resolve()
    existing_file = _find_project_file(resolved_bank, project_id)
    rel_path = f"projects/{existing_file.name}"
    _stage_and_validate_bank(resolved_bank, deletions=(rel_path,))
    existing_file.unlink()
    return load_resume_bank(resolved_bank, validate_latex=True)


def save_template_tex(bank_dir: Path, template_text: str) -> ResumeBank:
    validate_template_tex(template_text)
    resolved_bank = Path(bank_dir).resolve()
    _stage_and_validate_bank(resolved_bank, overrides={"template.tex": template_text})
    _atomic_write_text(resolved_bank / "template.tex", template_text)
    return load_resume_bank(resolved_bank, validate_latex=True)


def reset_template_tex(bank_dir: Path) -> ResumeBank:
    resolved_bank = Path(bank_dir).resolve()
    _stage_and_validate_bank(resolved_bank, deletions=("template.tex",))
    user_tpl = resolved_bank / "template.tex"
    if user_tpl.is_file():
        user_tpl.unlink()
    return load_resume_bank(resolved_bank, validate_latex=True)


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


def save_all_resume_bank(
    bank_dir: Path,
    *,
    bank_payload: Optional[Mapping[str, Any]] = None,
    experiences_payload: Optional[Sequence[Mapping[str, Any]] | Mapping[str, Any]] = None,
    educations_payload: Optional[Sequence[Mapping[str, Any]] | Mapping[str, Any]] = None,
    publications_payload: Optional[Sequence[Mapping[str, Any]] | Mapping[str, Any]] = None,
    skills_payload: Optional[Mapping[str, Any]] = None,
    projects_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    template_payload: Optional[Mapping[str, Any] | str] = None,
) -> ResumeBank:
    """Validates all supplied Resume Bank sections together in a staging directory and writes atomically."""
    resolved_bank = Path(bank_dir).resolve()
    if not resolved_bank.is_dir():
        raise FileNotFoundError(f"Resume bank directory not found: {resolved_bank}")

    overrides: dict[str, str] = {}
    deletions: list[str] = []

    if bank_payload is not None:
        norm_bank = dict(bank_payload)
        if isinstance(norm_bank.get("pinned_sections"), dict):
            norm_bank["pinned_sections"] = [
                str(k) for k, v in norm_bank["pinned_sections"].items() if v
            ]
        overrides["bank.yaml"] = _dump_yaml_str(_normalize_bank_payload(norm_bank))

    if experiences_payload is not None:
        exp_body = (
            experiences_payload
            if isinstance(experiences_payload, Mapping)
            else {"experiences": list(experiences_payload)}
        )
        overrides["experience.yaml"] = _dump_yaml_str(_normalize_experience_payload(exp_body))

    if educations_payload is not None:
        edu_body = (
            educations_payload
            if isinstance(educations_payload, Mapping)
            else {"educations": list(educations_payload)}
        )
        overrides["education.yaml"] = _dump_yaml_str(_normalize_education_payload(edu_body))

    if publications_payload is not None:
        pub_body = (
            publications_payload
            if isinstance(publications_payload, Mapping)
            else {"publications": list(publications_payload)}
        )
        overrides["publications.yaml"] = _dump_yaml_str(_normalize_publications_payload(pub_body))

    if skills_payload is not None:
        overrides["skills.yaml"] = _dump_yaml_str(_normalize_skills_payload(skills_payload))

    if projects_payload is not None:
        projects_dir = (resolved_bank / "projects").resolve()
        existing_files = (
            sorted(projects_dir.glob("*.yaml")) + sorted(projects_dir.glob("*.yml"))
            if projects_dir.is_dir()
            else []
        )
        id_to_file: dict[str, Path] = {}
        stem_to_file: dict[str, Path] = {}
        for pfile in existing_files:
            resolved_p = pfile.resolve()
            if not resolved_p.is_relative_to(projects_dir) or resolved_p == projects_dir:
                continue
            stem_to_file[resolved_p.stem] = resolved_p
            try:
                raw_p = yaml.safe_load(resolved_p.read_text(encoding="utf-8"))
            except yaml.YAMLError:
                raw_p = None
            if isinstance(raw_p, dict) and raw_p.get("id"):
                id_to_file[str(raw_p["id"]).strip()] = resolved_p

        used_names: set[str] = set()
        for proj_item in projects_payload:
            if not isinstance(proj_item, Mapping):
                raise ResumeBankValidationError("Each project entry must be a mapping.")
            norm_proj = _normalize_project_payload(proj_item)
            raw_target = str(proj_item.get("_savedId") or proj_item.get("id") or "").strip()
            matched_file: Optional[Path] = None
            if not proj_item.get("_isNew") and raw_target:
                cand = id_to_file.get(raw_target) or stem_to_file.get(raw_target)
                if cand is not None and cand.name not in used_names:
                    matched_file = cand
            if matched_file is not None:
                target_name = matched_file.name
            else:
                raw_stem = str(norm_proj.get("id") or norm_proj.get("name") or "")
                stem = sanitize_project_stem(raw_stem)
                if stem.startswith("proj_") and len(stem) > 5:
                    stem = stem[5:]
                target_name = f"{stem}.yaml"
                idx = 2
                while target_name in used_names or (projects_dir / target_name).exists():
                    if target_name not in used_names and target_name in {f.name for f in existing_files}:
                        break
                    target_name = f"{stem}_{idx}.yaml"
                    idx += 1
            used_names.add(target_name)
            overrides[f"projects/{target_name}"] = _dump_yaml_str(norm_proj)

        for pfile in existing_files:
            if pfile.name not in used_names:
                deletions.append(f"projects/{pfile.name}")

    if template_payload is not None:
        if isinstance(template_payload, str):
            tpl_content = template_payload
            is_custom = True
        else:
            tpl_content = str(template_payload.get("content") or "")
            is_custom = template_payload.get("is_custom")
        if tpl_content.strip():
            default_content = (
                DEFAULT_TEMPLATE_PATH.read_text(encoding="utf-8")
                if DEFAULT_TEMPLATE_PATH.is_file()
                else ""
            )
            if is_custom is False and tpl_content == default_content:
                if (resolved_bank / "template.tex").is_file():
                    deletions.append("template.tex")
            else:
                validate_template_tex(tpl_content)
                overrides["template.tex"] = tpl_content

    _stage_and_validate_bank(resolved_bank, overrides=overrides, deletions=deletions)

    for rel_del in deletions:
        target = (resolved_bank / rel_del).resolve()
        if target.is_relative_to(resolved_bank) and target != resolved_bank and target.is_file():
            target.unlink()

    for rel_path, content in overrides.items():
        target = (resolved_bank / rel_path).resolve()
        if not target.is_relative_to(resolved_bank) or target == resolved_bank:
            raise ResumeBankValidationError(f"Invalid destination path: {rel_path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(target, content)

    return load_resume_bank(resolved_bank, validate_latex=True)


@contextmanager
def _staged_bank_context(
    bank_dir: Path,
    *,
    bank_payload: Optional[Mapping[str, Any]] = None,
    experience_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    education_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    skills_payload: Optional[Mapping[str, Any]] = None,
    publications_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    project_payload: Optional[Mapping[str, Any]] = None,
    project_target_id: Optional[str] = None,
    template_tex: Optional[str] = None,
) -> Iterator[ResumeBank]:
    """
    Stages `bank_dir` in a temporary directory with optional unsaved overrides,
    validates schema and LaTeX syntax without mutating `bank_dir`, and yields the loaded `ResumeBank`.
    """
    resolved_bank = Path(bank_dir).resolve()
    if not resolved_bank.is_dir():
        raise FileNotFoundError(f"Resume bank directory not found: {resolved_bank}")

    with tempfile.TemporaryDirectory(prefix="rb_preview_stage_") as tmp_str:
        stage_dir = Path(tmp_str) / "resume_bank"
        shutil.copytree(resolved_bank, stage_dir)
        (stage_dir / "projects").mkdir(parents=True, exist_ok=True)

        if bank_payload is not None:
            (stage_dir / "bank.yaml").write_text(
                _dump_yaml_str(_normalize_bank_payload(bank_payload)),
                encoding="utf-8",
            )
        if experience_payload is not None:
            (stage_dir / "experience.yaml").write_text(
                _dump_yaml_str(_normalize_experience_payload({"experiences": list(experience_payload)})),
                encoding="utf-8",
            )
        if education_payload is not None:
            (stage_dir / "education.yaml").write_text(
                _dump_yaml_str(_normalize_education_payload({"educations": list(education_payload)})),
                encoding="utf-8",
            )
        if skills_payload is not None:
            (stage_dir / "skills.yaml").write_text(
                _dump_yaml_str(_normalize_skills_payload(skills_payload)),
                encoding="utf-8",
            )
        if publications_payload is not None:
            (stage_dir / "publications.yaml").write_text(
                _dump_yaml_str(_normalize_publications_payload({"publications": list(publications_payload)})),
                encoding="utf-8",
            )
        if project_payload is not None:
            norm_proj = _normalize_project_payload(project_payload)
            target_file: Optional[Path] = None
            if project_target_id and project_target_id.strip():
                try:
                    target_file = _find_project_file(stage_dir, project_target_id.strip())
                except FileNotFoundError:
                    target_file = None
            if target_file is None:
                raw_stem = str(norm_proj.get("id") or norm_proj.get("name") or "")
                stem = sanitize_project_stem(raw_stem)
                if stem.startswith("proj_") and len(stem) > 5:
                    stem = stem[5:]
                projects_dir = (stage_dir / "projects").resolve()
                target_file = (projects_dir / f"{stem}.yaml").resolve()
                idx = 2
                while target_file.exists():
                    target_file = (projects_dir / f"{stem}_{idx}.yaml").resolve()
                    idx += 1
            if not norm_proj.get("id") and project_target_id:
                norm_proj["id"] = project_target_id.strip()
            target_file.write_text(_dump_yaml_str(norm_proj), encoding="utf-8")

        if template_tex is not None:
            validate_template_tex(template_tex)
            (stage_dir / "template.tex").write_text(template_tex, encoding="utf-8")

        yield load_resume_bank(stage_dir, validate_latex=True)


def preview_staged_bank(
    bank_dir: Path,
    *,
    bank_payload: Optional[Mapping[str, Any]] = None,
    experience_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    education_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    skills_payload: Optional[Mapping[str, Any]] = None,
    publications_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    project_payload: Optional[Mapping[str, Any]] = None,
    project_target_id: Optional[str] = None,
    template_tex: Optional[str] = None,
    mode: str = "default",
) -> str:
    """
    Stages `bank_dir` in a temporary directory with optional unsaved overrides,
    validates schema and LaTeX syntax without mutating `bank_dir`, and returns
    rendered LaTeX source for the requested preview mode ('default' or 'all').
    """
    clean_mode = (mode or "default").strip().lower()
    if clean_mode not in ("default", "all"):
        raise ResumeBankValidationError(f"Invalid preview mode {mode!r}. Allowed: ('default', 'all').")

    with _staged_bank_context(
        bank_dir,
        bank_payload=bank_payload,
        experience_payload=experience_payload,
        education_payload=education_payload,
        skills_payload=skills_payload,
        publications_payload=publications_payload,
        project_payload=project_payload,
        project_target_id=project_target_id,
        template_tex=template_tex,
    ) as bank:
        selection = (
            build_all_selection(bank)
            if clean_mode == "all"
            else resolve_selection(bank, {})
        )
        return render_resume_tex(bank, selection)


def compile_staged_bank_preview(
    bank_dir: Path,
    *,
    compile_fn: Callable[[str], tuple[bytes, int, Optional[float]]],
    bank_payload: Optional[Mapping[str, Any]] = None,
    experience_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    education_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    skills_payload: Optional[Mapping[str, Any]] = None,
    publications_payload: Optional[Sequence[Mapping[str, Any]]] = None,
    project_payload: Optional[Mapping[str, Any]] = None,
    project_target_id: Optional[str] = None,
    template_tex: Optional[str] = None,
    mode: str = "default",
    max_pages: Optional[int] = None,
) -> tuple[bytes, int, Optional[float]]:
    """
    Stages `bank_dir`, compiles the preview via `compile_fn`, and for `mode='default'`
    with `max_pages` set, enforces `pages <= max_pages` by deterministically trimming
    non-pinned/optional content. `mode='all'` (Unrestricted Preview) skips page-limit trimming.
    """
    clean_mode = (mode or "default").strip().lower()
    if clean_mode not in ("default", "all"):
        raise ResumeBankValidationError(f"Invalid preview mode {mode!r}. Allowed: ('default', 'all').")

    with _staged_bank_context(
        bank_dir,
        bank_payload=bank_payload,
        experience_payload=experience_payload,
        education_payload=education_payload,
        skills_payload=skills_payload,
        publications_payload=publications_payload,
        project_payload=project_payload,
        project_target_id=project_target_id,
        template_tex=template_tex,
    ) as bank:
        if clean_mode == "all":
            selection = build_all_selection(bank)
            return compile_fn(render_resume_tex(bank, selection))

        selection = resolve_selection(bank, {})
        if max_pages is not None:
            pdf_bytes, pages, fill_ratio, _ = fit_selection_to_max_pages(
                bank,
                selection,
                max_pages=max_pages,
                compile_fn=compile_fn,
            )
            return pdf_bytes, pages, fill_ratio
        return compile_fn(render_resume_tex(bank, selection))
