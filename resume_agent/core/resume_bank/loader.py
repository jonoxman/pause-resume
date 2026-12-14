"""YAML loading, schema validation, and LaTeX validation helpers for the resume bank."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable, Optional
import yaml

from resume_agent.core import config_loader
from resume_agent.core.resume_bank.models import (
    ALLOWED_SECTIONS,
    BulletItem,
    CourseworkItem,
    DEFAULT_PINNED_SECTIONS,
    DEFAULT_TEMPLATE_PATH,
    EducationEntry,
    ExperienceEntry,
    HeaderLink,
    ProjectEntry,
    PublicationItem,
    ResumeBank,
    ResumeBankValidationError,
    ResumeHeader,
    SelectionLimits,
    SkillCategory,
    SkillItem,
    SkillsRules,
    get_default_header_settings,
)


_HREF_WITH_URL_RE = re.compile(r"\\href\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}\{")
_INLINE_MATH_RE = re.compile(r"(?<!\\)(?:\\\\)*\$[^$\n]+\$")
_PAREN_MATH_RE = re.compile(r"\\\(.*?\\\)", re.DOTALL)
_HAZARD_CHAR_RE = re.compile(r"(?<!\\)(?:\\\\)*([%&_#])")
_UNESCAPED_DOLLAR_RE = re.compile(r"(?<!\\)(?:\\\\)*\$")
_UNESCAPED_BRACE_RE = re.compile(r"(?<!\\)(?:\\\\)*([{}])")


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
