"""Deterministic workspace bootstrapper and environment checker (FR-204)."""

from __future__ import annotations

import argparse
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, ops_utils
from resume_agent.tailoring import build_resume

_MONTH_MAP = {
    "jan": "01",
    "january": "01",
    "feb": "02",
    "february": "02",
    "mar": "03",
    "march": "03",
    "apr": "04",
    "april": "04",
    "may": "05",
    "jun": "06",
    "june": "06",
    "jul": "07",
    "july": "07",
    "aug": "08",
    "august": "08",
    "sep": "09",
    "sept": "09",
    "september": "09",
    "oct": "10",
    "october": "10",
    "nov": "11",
    "november": "11",
    "dec": "12",
    "december": "12",
}

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")
_HREF_RE = re.compile(r"\\href\{([^}]+)\}\{([^}]*)\}")
_TEXTBF_RE = re.compile(r"\\textbf\{([^}]+)\}")
_CITY_STATE_RE = re.compile(r"^([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Za-z]{2,20})$")
_MONTH_YEAR_RE = re.compile(
    r"(?:Graduated|Expected|Anticipated)?\s*([A-Za-z]{3,9})\s+(\d{4})\b",
    re.IGNORECASE,
)

_TEMPLATE_PLACEHOLDER_VALUES = {
    "Jane Doe",
    "jane.doe@example.com",
    "(555) 000-0000",
    "Anytown",
    "https://github.com/username",
    "Example University",
    "FILL_ME",
}


def _strip_latex_comments(text: str) -> str:
    cleaned_lines = [re.sub(r"(?<!\\)%.*$", "", line) for line in text.splitlines()]
    return "\n".join(cleaned_lines)


def _unescape_latex(text: str) -> str:
    replacements = (
        (r"\&", "&"),
        (r"\%", "%"),
        (r"\_", "_"),
        (r"\#", "#"),
        (r"\$", "$"),
        ("~", " "),
    )
    out = text
    for src, dst in replacements:
        out = out.replace(src, dst)
    return out


def _clean_latex_inline(text: str) -> str:
    out = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", text)
    out = _HREF_RE.sub(r"\2", out)
    out = re.sub(
        r"\\(?:Huge|LARGE|Large|large|huge|normalsize|small|scshape|textsc|bfseries|textbf|textit|emph|underline)\b",
        "",
        out,
    )
    out = out.replace("{", "").replace("}", "")
    out = _unescape_latex(out)
    return re.sub(r"\s+", " ", out).strip()


def _normalize_graduation_date(raw: str) -> str:
    cleaned = _clean_latex_inline(raw)
    match = _MONTH_YEAR_RE.search(cleaned)
    if match:
        month_num = _MONTH_MAP.get(match.group(1).lower())
        if month_num:
            return f"{match.group(2)}-{month_num}"
    return cleaned


def _extract_header_section(text: str, section_names: tuple[str, ...]) -> str:
    pattern = re.compile(
        r"\\header\{(" + "|".join(re.escape(n) for n in section_names) + r")\}",
        re.IGNORECASE,
    )
    match = pattern.search(text)
    if not match:
        return ""
    start = match.end()
    next_header = re.search(r"\\header\{|\\end\{document\}", text[start:], re.IGNORECASE)
    end = start + next_header.start() if next_header else len(text)
    return text[start:end]


def parse_base_resume(tex_text: str) -> dict[str, Any]:
    """Deterministically parses candidate facts, education, and skills from LaTeX."""
    stripped = _strip_latex_comments(tex_text)

    doc_match = re.search(r"\\begin\{document\}", stripped)
    body = stripped[doc_match.end():] if doc_match else stripped
    first_header = re.search(r"\\header\{", body)
    profile_block = body[: first_header.start()] if first_header else body

    center_match = re.search(
        r"\\begin\{center\}(.*?)\\end\{center\}",
        profile_block,
        re.DOTALL,
    )
    header_lines_source = center_match.group(1) if center_match else profile_block
    header_lines = [ln.strip() for ln in header_lines_source.splitlines() if ln.strip()]

    full_name = ""
    for ln in header_lines:
        if ln.startswith("\\begin") or ln.startswith("\\end"):
            continue
        candidate_name = _clean_latex_inline(ln)
        if (
            candidate_name
            and "@" not in candidate_name
            and "http" not in candidate_name.lower()
            and not _PHONE_RE.search(candidate_name)
        ):
            full_name = candidate_name
            break

    email = ""
    mailto_match = re.search(r"mailto:([^\s}]+)", profile_block, re.IGNORECASE)
    if mailto_match:
        email = mailto_match.group(1).strip()
    else:
        email_match = _EMAIL_RE.search(profile_block)
        if email_match:
            email = email_match.group(0).strip()

    phone = ""
    phone_match = _PHONE_RE.search(profile_block)
    if phone_match:
        phone = re.sub(r"\s+", " ", phone_match.group(0)).strip()

    github = ""
    linkedin = ""
    portfolio_url = ""
    for url, _label in _HREF_RE.findall(profile_block):
        url_clean = url.strip()
        lower_url = url_clean.lower()
        if lower_url.startswith("mailto:"):
            continue
        if "github.com" in lower_url and not github:
            github = url_clean
        elif "linkedin.com" in lower_url and not linkedin:
            linkedin = url_clean
        elif lower_url.startswith(("http://", "https://")) and not portfolio_url:
            portfolio_url = url_clean

    city = ""
    province_state = ""
    contact_blob = header_lines_source
    contact_blob = _HREF_RE.sub("", contact_blob)
    if email:
        contact_blob = contact_blob.replace(email, "")
    if phone:
        contact_blob = contact_blob.replace(phone, "")
    contact_blob = re.sub(r"\$\\cdot\$|\\cdot|\\textbar|\\bullet", "|", contact_blob)
    for raw_part in re.split(r"[|\n•\u2022]+", contact_blob):
        cleaned_part = _clean_latex_inline(raw_part)
        if not cleaned_part or cleaned_part == full_name:
            continue
        loc_match = _CITY_STATE_RE.match(cleaned_part)
        if loc_match:
            city = loc_match.group(1).strip()
            province_state = loc_match.group(2).strip()
            break

    # Education parsing
    edu_section = _extract_header_section(body, ("Education",))
    education: list[dict[str, str]] = []
    edu_lines = [ln.strip() for ln in edu_section.splitlines() if ln.strip()]
    idx = 0
    while idx < len(edu_lines):
        line = edu_lines[idx]
        if line.startswith(("\\vspace", "\\begin", "\\end")):
            idx += 1
            continue
        inst_match = _TEXTBF_RE.search(line)
        if inst_match:
            institution = _clean_latex_inline(inst_match.group(1))
            grad_date = ""
            if r"\hfill" in line:
                grad_date = _normalize_graduation_date(line.split(r"\hfill", 1)[1])

            degree = ""
            field = ""
            location = ""
            if idx + 1 < len(edu_lines) and not _TEXTBF_RE.search(edu_lines[idx + 1]):
                next_line = edu_lines[idx + 1]
                if r"\hfill" in next_line:
                    left_raw, right_raw = next_line.split(r"\hfill", 1)
                    location = _clean_latex_inline(right_raw)
                else:
                    left_raw = next_line
                left_clean = _clean_latex_inline(left_raw)
                in_match = re.split(r"\s+in\s+", left_clean, maxsplit=1, flags=re.IGNORECASE)
                if len(in_match) == 2:
                    degree = in_match[0].strip()
                    field = in_match[1].strip()
                else:
                    degree = left_clean
                idx += 2
            else:
                idx += 1

            if institution:
                education.append(
                    {
                        "institution": institution,
                        "degree": degree,
                        "field": field,
                        "graduation_date": grad_date,
                        "location": location,
                    }
                )
            continue
        idx += 1

    # Skills parsing
    skills_section = _extract_header_section(body, ("Skills", "Technical Skills"))
    skills: list[str] = []
    seen_skills: set[str] = set()
    for raw_line in skills_section.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("\\begin", "\\end", "\\vspace")):
            continue
        line = re.sub(r"\\textbf\{[^}]*\}\s*:?", "", line)
        line = line.replace(r"\item", "")
        line = line.replace("&", ",")
        line = re.sub(r"\\\\(?:\[[^\]]*\])?", "", line)
        line = _clean_latex_inline(line)
        for token in re.split(r"[,;]+", line):
            item = token.strip()
            if not item:
                continue
            key = item.lower()
            if key not in seen_skills:
                seen_skills.add(key)
                skills.append(item)

    return {
        "personal": {
            "full_name": full_name,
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
        "education": education,
        "skills": skills,
    }


def _resolve_workspace_paths(
    project_root: Optional[Path] = None,
    user_dir: Optional[Path | str] = None,
) -> tuple[Path, Path, Path]:
    root = Path(project_root) if project_root is not None else PROJECT_ROOT
    templates_dir = root / "templates"
    if user_dir is not None:
        resolved_user_dir = config_loader.resolve_project_path(user_dir, root)
    elif project_root is not None:
        resolved_user_dir = root / "user_data"
    else:
        resolved_user_dir = config_loader.get_user_data_dir()
    return root, templates_dir, resolved_user_dir


def _template_copy_pairs(templates_dir: Path, user_dir: Path) -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    base_tpl = templates_dir / "base_resume.example.tex"
    if base_tpl.is_file():
        pairs.append((base_tpl, user_dir / "base_resume.tex"))
    jobs_tpl = templates_dir / "jobs.example.txt"
    if jobs_tpl.is_file():
        pairs.append((jobs_tpl, user_dir / "jobs.txt"))

    config_tpl_dir = templates_dir / "config"
    if config_tpl_dir.is_dir():
        for src in sorted(config_tpl_dir.glob("*.example.yaml")):
            target_name = src.name.replace(".example.yaml", ".yaml")
            pairs.append((src, user_dir / "config" / target_name))
    return pairs


def _has_profile_placeholders(profile_data: dict[str, Any]) -> bool:
    personal = profile_data.get("personal") or {}
    links = profile_data.get("links") or {}
    education = profile_data.get("education") or []
    for val in (*personal.values(), *links.values()):
        if isinstance(val, str) and (val in _TEMPLATE_PLACEHOLDER_VALUES or "FILL_ME" in val):
            return True
    for entry in education:
        if isinstance(entry, dict):
            for val in entry.values():
                if isinstance(val, str) and (val in _TEMPLATE_PLACEHOLDER_VALUES or "FILL_ME" in val):
                    return True
    return False


def _has_filters_placeholders(filters_data: dict[str, Any]) -> bool:
    active = str(filters_data.get("active_profile") or "default")
    profiles = filters_data.get("profiles") or {}
    preset = profiles.get(active) or {}
    keywords = preset.get("keywords_any") or []
    return any(isinstance(item, str) and "FILL_ME" in item for item in keywords)


def _is_placeholder_value(val: Any) -> bool:
    return isinstance(val, str) and (
        not val.strip() or val in _TEMPLATE_PLACEHOLDER_VALUES or "FILL_ME" in val
    )


def _sync_profile_from_parsed(
    profile_path: Path,
    parsed: dict[str, Any],
    *,
    overwrite_existing: bool,
) -> bool:
    if not profile_path.is_file():
        return False
    data = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False

    should_sync = overwrite_existing or _has_profile_placeholders(data)
    if not should_sync:
        return False

    changed = False
    personal = data.setdefault("personal", {})
    city_was_placeholder = _is_placeholder_value(personal.get("city"))
    for key in ("full_name", "email", "phone", "city", "province_state"):
        new_val = (parsed.get("personal") or {}).get(key, "").strip()
        if not new_val:
            continue
        allow_state_with_city = key == "province_state" and city_was_placeholder
        if overwrite_existing or _is_placeholder_value(personal.get(key)) or allow_state_with_city:
            if personal.get(key) != new_val:
                personal[key] = new_val
                changed = True

    links = data.setdefault("links", {})
    for key in ("github", "linkedin", "portfolio_url"):
        new_val = (parsed.get("links") or {}).get(key, "").strip()
        if not new_val:
            continue
        if overwrite_existing or _is_placeholder_value(links.get(key)):
            if links.get(key) != new_val:
                links[key] = new_val
                changed = True

    parsed_edu = parsed.get("education") or []
    if parsed_edu:
        existing_edu = data.get("education") or []
        first_existing = existing_edu[0] if existing_edu and isinstance(existing_edu[0], dict) else {}
        edu_is_placeholder = not existing_edu or _is_placeholder_value(first_existing.get("institution"))
        if overwrite_existing or edu_is_placeholder:
            normalized_edu: list[dict[str, str]] = []
            for entry in parsed_edu:
                normalized_edu.append(
                    {
                        "institution": entry.get("institution") or str(first_existing.get("institution") or "Unknown"),
                        "degree": entry.get("degree") or str(first_existing.get("degree") or "Degree"),
                        "field": entry.get("field") or str(first_existing.get("field") or "General"),
                        "graduation_date": entry.get("graduation_date")
                        or str(first_existing.get("graduation_date") or "Unknown"),
                        "location": entry.get("location") or str(first_existing.get("location") or "Unknown"),
                    }
                )
            if data.get("education") != normalized_edu:
                data["education"] = normalized_edu
                changed = True

    if changed:
        config_loader.validate_profile_data(data, str(profile_path))
        profile_path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False),
            encoding="utf-8",
        )
    return changed


def _sync_filters_from_parsed(
    filters_path: Path,
    parsed: dict[str, Any],
    *,
    overwrite_existing: bool,
) -> bool:
    if not filters_path.is_file():
        return False
    skills = parsed.get("skills") or []
    if not skills:
        return False

    data = yaml.safe_load(filters_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return False

    should_sync = overwrite_existing or _has_filters_placeholders(data)
    if not should_sync:
        return False

    active = str(data.get("active_profile") or "default")
    profiles = data.get("profiles") or {}
    preset = profiles.get(active)
    if not isinstance(preset, dict):
        return False

    if preset.get("keywords_any") == skills:
        return False

    preset["keywords_any"] = list(skills)
    config_loader.validate_filters_data(data, str(filters_path))
    filters_path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False),
        encoding="utf-8",
    )
    return True


def _find_fill_me_fields(obj: Any, prefix: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            hits.extend(_find_fill_me_fields(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            path = f"{prefix}[{idx}]"
            hits.extend(_find_fill_me_fields(item, path))
    elif isinstance(obj, str) and "FILL_ME" in obj:
        hits.append(prefix)
    return hits


def run_check(
    *,
    project_root: Optional[Path] = None,
    user_dir: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Read-only verification of runtime dependencies and remaining FILL_ME fields."""
    _root, templates_dir, resolved_user_dir = _resolve_workspace_paths(project_root, user_dir)

    python_ok = sys.version_info >= (3, 10)
    pdflatex_path = build_resume.find_pdflatex()
    agy_path = ops_utils.find_agy_executable()
    patchright_ok = importlib.util.find_spec("patchright") is not None

    missing_files: list[str] = []
    fill_me_fields: list[str] = []
    expected_targets = [dst for _src, dst in _template_copy_pairs(templates_dir, resolved_user_dir)]
    for target in expected_targets:
        if not target.is_file():
            missing_files.append(str(target))

    config_dir = resolved_user_dir / "config"
    if config_dir.is_dir():
        for yaml_file in sorted(config_dir.glob("*.yaml")):
            try:
                loaded = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                fill_me_fields.append(f"{yaml_file.name}: <YAML parse error: {exc}>")
                continue
            for field_path in _find_fill_me_fields(loaded):
                fill_me_fields.append(f"{yaml_file.name}: {field_path}")

    ok = python_ok and bool(pdflatex_path) and bool(agy_path) and patchright_ok and not missing_files
    return {
        "ok": ok,
        "user_dir": str(resolved_user_dir),
        "python_ok": python_ok,
        "python_version": sys.version.split()[0],
        "pdflatex_path": pdflatex_path,
        "agy_path": agy_path,
        "patchright_ok": patchright_ok,
        "missing_files": missing_files,
        "fill_me_fields": fill_me_fields,
    }


def _configure_git_hooks(project_root: Path) -> bool:
    git_marker = project_root / ".git"
    pre_commit = project_root / ".githooks" / "pre-commit"
    if not (git_marker.exists() and pre_commit.is_file()):
        return False
    res = subprocess.run(
        ["git", "-C", str(project_root), "config", "core.hooksPath", ".githooks"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return res.returncode == 0


def init_workspace(
    *,
    project_root: Optional[Path] = None,
    user_dir: Optional[Path | str] = None,
    force: bool = False,
    sync_from_resume: bool = False,
    no_git_hooks: bool = False,
) -> dict[str, Any]:
    """Idempotently initializes user_data/ from templates and syncs base_resume.tex."""
    root, templates_dir, resolved_user_dir = _resolve_workspace_paths(project_root, user_dir)
    config_dir = resolved_user_dir / "config"
    resolved_user_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    skipped: list[str] = []
    for src, dst in _template_copy_pairs(templates_dir, resolved_user_dir):
        if dst.exists() and not force:
            skipped.append(str(dst))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied.append(str(dst))

    git_hooks_configured = False
    if not no_git_hooks:
        git_hooks_configured = _configure_git_hooks(root)

    profile_synced = False
    filters_synced = False
    base_resume_path = resolved_user_dir / "base_resume.tex"
    if base_resume_path.is_file():
        parsed = parse_base_resume(base_resume_path.read_text(encoding="utf-8"))
        profile_synced = _sync_profile_from_parsed(
            config_dir / "profile.yaml",
            parsed,
            overwrite_existing=sync_from_resume,
        )
        filters_synced = _sync_filters_from_parsed(
            config_dir / "filters.yaml",
            parsed,
            overwrite_existing=sync_from_resume,
        )

    return {
        "user_dir": str(resolved_user_dir),
        "copied": copied,
        "skipped": skipped,
        "git_hooks_configured": git_hooks_configured,
        "profile_synced": profile_synced,
        "filters_synced": filters_synced,
    }


def _print_check_report(report: dict[str, Any]) -> None:
    print(f"Workspace check for: {report['user_dir']}")
    print(f"  Python >= 3.10 : {'OK' if report['python_ok'] else 'MISSING'} ({report['python_version']})")
    print(f"  pdflatex       : {report['pdflatex_path'] or 'MISSING'}")
    print(f"  agy CLI        : {report['agy_path'] or 'MISSING'}")
    print(f"  patchright     : {'OK' if report['patchright_ok'] else 'MISSING'}")
    if report["missing_files"]:
        print("  Missing files:")
        for item in report["missing_files"]:
            print(f"    - {item}")
    if report["fill_me_fields"]:
        print("  Remaining FILL_ME fields:")
        for item in report["fill_me_fields"]:
            print(f"    - {item}")
    else:
        print("  Remaining FILL_ME fields: none")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Initialize user_data/ from templates and sync facts from base_resume.tex.",
    )
    parser.add_argument("--project-root", type=Path, default=None, help="Override repository root.")
    parser.add_argument("--user-dir", type=Path, default=None, help="Override user_data directory.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing user_data files from templates.")
    parser.add_argument(
        "--sync-from-resume",
        action="store_true",
        help="Force re-sync of profile.yaml and filters.yaml from user_data/base_resume.tex.",
    )
    parser.add_argument("--no-git-hooks", action="store_true", help="Skip setting git core.hooksPath .githooks.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read-only check of Python, MiKTeX, agy, Patchright, and remaining FILL_ME fields.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.check:
        report = run_check(project_root=args.project_root, user_dir=args.user_dir)
        _print_check_report(report)
        return 0 if report["ok"] else 1

    result = init_workspace(
        project_root=args.project_root,
        user_dir=args.user_dir,
        force=args.force,
        sync_from_resume=args.sync_from_resume,
        no_git_hooks=args.no_git_hooks,
    )
    print(f"Initialized workspace: {result['user_dir']}")
    print(f"  Copied templates : {len(result['copied'])}")
    print(f"  Skipped existing : {len(result['skipped'])}")
    print(f"  Git hooks set    : {'yes' if result['git_hooks_configured'] else 'no'}")
    print(f"  Profile synced   : {'yes' if result['profile_synced'] else 'no'}")
    print(f"  Filters synced   : {'yes' if result['filters_synced'] else 'no'}")

    report = run_check(project_root=args.project_root, user_dir=args.user_dir)
    if report["fill_me_fields"]:
        print("  Remaining FILL_ME fields (review before live runs):")
        for item in report["fill_me_fields"]:
            print(f"    - {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
