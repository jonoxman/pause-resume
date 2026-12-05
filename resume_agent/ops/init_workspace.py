"""Deterministic workspace bootstrapper, resume bank importer dispatch, and environment checker."""

from __future__ import annotations

import argparse
import copy
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, ops_utils, resume_bank
from resume_agent.ops import import_resume
from resume_agent.tailoring import build_resume

_TEMPLATE_PLACEHOLDER_VALUES = {
    "Jane Doe",
    "jane.doe@example.com",
    "(555) 000-0000",
    "Anytown",
    "https://github.com/username",
    "Example University",
    "FILL_ME",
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
    bank_tpl_dir = templates_dir / "resume_bank"
    if bank_tpl_dir.is_dir():
        for src in sorted(bank_tpl_dir.rglob("*")):
            if src.is_file():
                rel = src.relative_to(bank_tpl_dir)
                pairs.append((src, user_dir / "resume_bank" / rel))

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


def _prune_disabled_sources_sections(loaded: Any) -> Any:
    """Returns a copy of sources.yaml with disabled sections and items removed before FILL_ME checks."""
    if not isinstance(loaded, dict):
        return loaded
    data = copy.deepcopy(loaded)

    if isinstance(data.get("ats_boards"), list):
        data["ats_boards"] = [
            entry
            for entry in data["ats_boards"]
            if not (isinstance(entry, dict) and entry.get("enabled") is False)
        ]

    bh = data.get("board_harvesting")
    if isinstance(bh, dict):
        if bh.get("enabled") is False:
            data.pop("board_harvesting", None)
        elif bh.get("harvest_from_search") is False:
            bh.pop("search_queries", None)

    pf = data.get("public_feeds")
    if isinstance(pf, dict):
        if pf.get("enabled") is False:
            data.pop("public_feeds", None)
        else:
            for sub_key in list(pf.keys()):
                sub_val = pf[sub_key]
                if isinstance(sub_val, dict) and sub_val.get("enabled") is False:
                    pf.pop(sub_key, None)

    aa = data.get("api_aggregators")
    if isinstance(aa, dict):
        if aa.get("enabled") is False:
            data.pop("api_aggregators", None)
        else:
            for prov_key in list(aa.keys()):
                prov_val = aa[prov_key]
                if isinstance(prov_val, dict):
                    if prov_val.get("enabled") is False:
                        aa.pop(prov_key, None)
                    elif isinstance(prov_val.get("queries"), list):
                        prov_val["queries"] = [
                            q
                            for q in prov_val["queries"]
                            if not (isinstance(q, dict) and q.get("enabled") is False)
                        ]

    js = data.get("jobspy_searches")
    if isinstance(js, dict):
        if js.get("enabled") is False:
            data.pop("jobspy_searches", None)
        elif isinstance(js.get("queries"), list):
            js["queries"] = [
                q
                for q in js["queries"]
                if not (isinstance(q, dict) and q.get("enabled") is False)
            ]

    return data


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
    """Read-only verification of runtime dependencies, resume_bank/, and remaining FILL_ME fields."""
    _root, templates_dir, resolved_user_dir = _resolve_workspace_paths(project_root, user_dir)

    python_ok = sys.version_info >= (3, 10)
    pdflatex_path = build_resume.find_pdflatex()
    agy_path = ops_utils.find_agy_executable()
    patchright_ok = importlib.util.find_spec("patchright") is not None

    missing_files: list[str] = []
    fill_me_fields: list[str] = []

    bank_dir = resolved_user_dir / "resume_bank"
    required_bank_files = (
        bank_dir / "bank.yaml",
        bank_dir / "experience.yaml",
        bank_dir / "education.yaml",
        bank_dir / "skills.yaml",
    )
    for target in required_bank_files:
        if not target.is_file():
            missing_files.append(str(target))
    projects_dir = bank_dir / "projects"
    if not projects_dir.is_dir() or not (
        list(projects_dir.glob("*.yaml")) or list(projects_dir.glob("*.yml"))
    ):
        missing_files.append(str(projects_dir / "*.yaml"))

    jobs_target = resolved_user_dir / "jobs.txt"
    if not jobs_target.is_file():
        missing_files.append(str(jobs_target))

    config_tpl_dir = templates_dir / "config"
    if config_tpl_dir.is_dir():
        for src in sorted(config_tpl_dir.glob("*.example.yaml")):
            cfg_target = resolved_user_dir / "config" / src.name.replace(".example.yaml", ".yaml")
            if not cfg_target.is_file():
                missing_files.append(str(cfg_target))

    bank_error: Optional[str] = None
    if not any("resume_bank" in m for m in missing_files):
        try:
            resume_bank.load_resume_bank(bank_dir)
        except Exception as exc:
            bank_error = str(exc)

    config_dir = resolved_user_dir / "config"
    if config_dir.is_dir():
        for yaml_file in sorted(config_dir.glob("*.yaml")):
            try:
                loaded = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                fill_me_fields.append(f"{yaml_file.name}: <YAML parse error: {exc}>")
                continue
            target_obj = (
                _prune_disabled_sources_sections(loaded)
                if yaml_file.name == "sources.yaml"
                else loaded
            )
            for field_path in _find_fill_me_fields(target_obj):
                fill_me_fields.append(f"{yaml_file.name}: {field_path}")

    ok = (
        python_ok
        and bool(pdflatex_path)
        and bool(agy_path)
        and patchright_ok
        and not missing_files
        and bank_error is None
    )
    return {
        "ok": ok,
        "user_dir": str(resolved_user_dir),
        "python_ok": python_ok,
        "python_version": sys.version.split()[0],
        "pdflatex_path": pdflatex_path,
        "agy_path": agy_path,
        "patchright_ok": patchright_ok,
        "missing_files": missing_files,
        "bank_error": bank_error,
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
    """Idempotently initializes user_data/ from the 4 config templates and resume_bank/ templates."""
    _ = sync_from_resume  # Accepted as a harmless no-op; runtime inheritance replaces file-writing sync.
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

    return {
        "user_dir": str(resolved_user_dir),
        "copied": copied,
        "skipped": skipped,
        "git_hooks_configured": git_hooks_configured,
        "profile_synced": False,
        "filters_synced": False,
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
    if report.get("bank_error"):
        print(f"  Resume bank error: {report['bank_error']}")
    if report["fill_me_fields"]:
        print("  Remaining FILL_ME fields:")
        for item in report["fill_me_fields"]:
            print(f"    - {item}")
    else:
        print("  Remaining FILL_ME fields: none")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Initialize user_data/ from templates and import .tex resumes into resume_bank/.",
    )
    parser.add_argument("--project-root", type=Path, default=None, help="Override repository root.")
    parser.add_argument("--user-dir", type=Path, default=None, help="Override user_data directory.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing user_data files from templates.")
    parser.add_argument(
        "--sync-from-resume",
        action="store_true",
        help="Deprecated no-op (profile.yaml and filters.yaml now inherit from resume_bank/ at runtime).",
    )
    parser.add_argument(
        "--import-resume",
        type=Path,
        default=None,
        metavar="TEX_PATH",
        help="Convert a single-column .tex resume verbatim into resume_bank/ YAML files.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Destination directory for --import-resume (default: <user_dir>/resume_bank/).",
    )
    parser.add_argument(
        "--smart",
        action="store_true",
        help="With --import-resume, use a single LLM pass to parse custom single-column layouts verbatim.",
    )
    parser.add_argument("--no-git-hooks", action="store_true", help="Skip setting git core.hooksPath .githooks.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Read-only check of Python, MiKTeX, agy, Patchright, resume_bank/, and remaining FILL_ME fields.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.check:
        report = run_check(project_root=args.project_root, user_dir=args.user_dir)
        _print_check_report(report)
        return 0 if report["ok"] else 1

    if args.import_resume is not None:
        _root, _tpl, resolved_user_dir = _resolve_workspace_paths(args.project_root, args.user_dir)
        out_dir = args.output if args.output is not None else (resolved_user_dir / "resume_bank")
        summary = import_resume.import_tex_to_resume_bank(
            args.import_resume,
            out_dir,
            smart=args.smart,
            force=args.force,
        )
        print(
            f"Imported resume bank -> {summary['output_dir']} | "
            f"experiences={summary['experiences']} educations={summary['educations']} "
            f"skills={summary['skills']} projects={summary['projects']}"
        )
        return 0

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
