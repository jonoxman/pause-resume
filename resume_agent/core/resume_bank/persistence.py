"""Atomic YAML/template persistence, staging, and preview compilation for the resume bank."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence
import yaml

from resume_agent.core import config_loader
from resume_agent.core.resume_bank.loader import load_resume_bank
from resume_agent.core.resume_bank.models import (
    ALLOWED_SECTIONS,
    DEFAULT_PINNED_SECTIONS,
    DEFAULT_TEMPLATE_PATH,
    ResumeBank,
    ResumeBankValidationError,
    get_default_header_settings,
)
from resume_agent.core.resume_bank.renderer import render_resume_tex
from resume_agent.core.resume_bank.selection import (
    build_all_selection,
    fit_selection_to_max_pages,
    resolve_selection,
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
