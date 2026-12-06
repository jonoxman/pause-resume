"""Safely resets pipeline-generated runtime artifacts while preserving code and user_data."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db, ops_utils

_PROTECTED_DIR_NAMES = (
    "user_data",
    "resume_agent",
    "docs",
    "templates",
    "tests",
    ".git",
    ".githooks",
    ".agents",
    ".venv",
    "venv",
)

_ROOT_ARTIFACT_EXACT = ("draft_resume.tex", "base_resume.pdf")
_ROOT_ARTIFACT_SUFFIXES = (
    ".aux",
    ".log",
    ".out",
    ".toc",
    ".fdb_latexmk",
    ".fls",
    ".synctex.gz",
)
_DB_ARTIFACT_NAMES = (
    "jobs.db",
    "jobs.db-wal",
    "jobs.db-shm",
    "jobs.db-journal",
)


def _resolve_workspace_path(raw_path: Path | str, project_root: Path) -> Path:
    candidate = Path(raw_path).expanduser()
    return candidate if candidate.is_absolute() else (project_root / candidate)


def _load_optional_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _get_protected_dirs(project_root: Path) -> list[Path]:
    root_res = project_root.resolve()
    protected = [root_res / name for name in _PROTECTED_DIR_NAMES]
    if root_res == PROJECT_ROOT.resolve():
        user_dir = config_loader.get_user_data_dir().resolve()
        if user_dir not in protected:
            protected.append(user_dir)
    return protected


def _is_safe_reset_target(
    target: Path,
    project_root: Path,
    *,
    preserved_paths: Sequence[Path] = (),
) -> bool:
    """
    Returns True iff `target` resolves strictly inside `project_root` and neither overlaps
    nor contains any protected code, config, user_data, or preserved profile directory.
    """
    try:
        root_res = project_root.resolve()
        target_res = target.resolve()
    except OSError:
        return False

    if target_res == root_res:
        return False
    if not target_res.is_relative_to(root_res):
        return False

    protected_dirs = _get_protected_dirs(root_res)
    for prot in protected_dirs:
        try:
            prot_res = prot.resolve()
        except OSError:
            continue
        if target_res == prot_res:
            return False
        if target_res.is_relative_to(prot_res):
            return False
        if prot_res.is_relative_to(target_res):
            return False

    for pres in preserved_paths:
        try:
            pres_res = pres.resolve()
        except OSError:
            continue
        if target_res == pres_res or target_res.is_relative_to(pres_res) or pres_res.is_relative_to(target_res):
            return False

    return True


def _resolve_config_paths(
    project_root: Path,
    operations_path: Optional[Path | str],
    apply_config_path: Optional[Path | str],
    settings_path: Optional[Path | str] = None,
) -> tuple[Path, Path, Path]:
    root_res = project_root.resolve()
    is_default_root = root_res == PROJECT_ROOT.resolve()

    if settings_path is not None:
        settings_file = _resolve_workspace_path(settings_path, root_res)
    elif is_default_root:
        settings_file = config_loader.get_default_settings_path()
    else:
        settings_file = root_res / "user_data" / "config" / "settings.yaml"

    if operations_path is not None:
        ops_path = _resolve_workspace_path(operations_path, root_res)
    elif is_default_root:
        ops_path = config_loader.get_default_operations_path()
    else:
        ops_path = root_res / "user_data" / "config" / "operations.yaml"

    if apply_config_path is not None:
        apply_path = _resolve_workspace_path(apply_config_path, root_res)
    elif is_default_root:
        apply_path = config_loader.get_default_apply_path()
    else:
        apply_path = root_res / "user_data" / "config" / "apply.yaml"

    return settings_file, ops_path, apply_path


def _find_active_lock_pid(lock_paths: Sequence[Path]) -> Optional[int]:
    """Returns PID if any lockfile belongs to a live process, else None."""
    for lock_path in lock_paths:
        if not lock_path.is_file():
            continue
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        pid = payload.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and ops_utils.is_pid_alive(pid):
            return pid
    return None


def collect_reset_targets(
    project_root: Path = PROJECT_ROOT,
    *,
    include_browser_profile: bool = False,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
) -> dict[str, list[Path]]:
    """
    Collects existing pipeline-generated directories and files inside `project_root`
    while excluding all pipeline code, `user_data/`, and (by default) `data/browser_profile/`.
    """
    root_res = Path(project_root).resolve()
    settings_file, ops_path, apply_path = _resolve_config_paths(
        root_res, operations_path, apply_config_path, settings_path=settings_path
    )
    settings_data = _load_optional_yaml(settings_file)
    ops_data = _load_optional_yaml(ops_path)
    apply_data = _load_optional_yaml(apply_path)

    pipe_cfg = (
        settings_data.get("pipeline")
        if isinstance(settings_data.get("pipeline"), dict)
        else (ops_data.get("pipeline") if isinstance(ops_data.get("pipeline"), dict) else {})
    )
    maint_cfg = (
        settings_data.get("maintenance")
        if isinstance(settings_data.get("maintenance"), dict)
        else (ops_data.get("maintenance") if isinstance(ops_data.get("maintenance"), dict) else {})
    )
    browser_cfg = (
        settings_data.get("browser")
        if isinstance(settings_data.get("browser"), dict)
        else (apply_data.get("browser") if isinstance(apply_data.get("browser"), dict) else {})
    )
    safety_cfg = (
        settings_data.get("safety")
        if isinstance(settings_data.get("safety"), dict)
        else (apply_data.get("safety") if isinstance(apply_data.get("safety"), dict) else {})
    )

    browser_profile_candidates = [root_res / "data" / "browser_profile"]
    raw_browser_dir = browser_cfg.get("user_data_dir")
    if isinstance(raw_browser_dir, str) and raw_browser_dir.strip():
        browser_profile_candidates.append(_resolve_workspace_path(raw_browser_dir.strip(), root_res))

    preserved_paths: list[Path] = []
    if not include_browser_profile:
        preserved_paths.extend(browser_profile_candidates)

    dir_candidates: list[Path] = [
        root_res / "queue",
        root_res / "sandbox",
        root_res / "tailored_resumes",
        root_res / "data" / "backups",
        root_res / "data" / "digests",
        root_res / "data" / "logs",
        root_res / "data" / "apply_screenshots",
    ]
    for raw_dir in (
        maint_cfg.get("backup_dir"),
        pipe_cfg.get("digest_dir"),
        maint_cfg.get("log_dir"),
        safety_cfg.get("screenshot_dir"),
    ):
        if isinstance(raw_dir, str) and raw_dir.strip():
            dir_candidates.append(_resolve_workspace_path(raw_dir.strip(), root_res))

    if include_browser_profile:
        dir_candidates.extend(browser_profile_candidates)

    file_candidates: list[Path] = [
        *(root_res / "data" / name for name in _DB_ARTIFACT_NAMES),
        root_res / "data" / "pipeline.lock",
    ]
    raw_lock = pipe_cfg.get("lockfile_path")
    if isinstance(raw_lock, str) and raw_lock.strip():
        file_candidates.append(_resolve_workspace_path(raw_lock.strip(), root_res))

    for exact_name in _ROOT_ARTIFACT_EXACT:
        file_candidates.append(root_res / exact_name)
    if root_res.is_dir():
        for entry in root_res.iterdir():
            if entry.is_file() and any(entry.name.lower().endswith(sfx) for sfx in _ROOT_ARTIFACT_SUFFIXES):
                file_candidates.append(entry)

    # Deduplicate and enforce safety guard
    dirs: list[Path] = []
    seen_dirs: set[Path] = set()
    for d in dir_candidates:
        if not d.is_dir():
            continue
        if not _is_safe_reset_target(d, root_res, preserved_paths=preserved_paths):
            continue
        d_res = d.resolve()
        if d_res not in seen_dirs:
            seen_dirs.add(d_res)
            dirs.append(d_res)

    # Drop nested child directories if an ancestor directory is already scheduled for removal
    top_dirs: list[Path] = []
    for d_res in sorted(dirs, key=lambda p: len(p.parts)):
        if not any(d_res != parent and d_res.is_relative_to(parent) for parent in top_dirs):
            top_dirs.append(d_res)

    files: list[Path] = []
    seen_files: set[Path] = set()
    for f in file_candidates:
        if not f.is_file():
            continue
        if not _is_safe_reset_target(f, root_res, preserved_paths=preserved_paths):
            continue
        f_res = f.resolve()
        if any(f_res.is_relative_to(d_res) for d_res in top_dirs):
            continue
        if f_res not in seen_files:
            seen_files.add(f_res)
            files.append(f_res)

    lock_candidates = [root_res / "data" / "pipeline.lock"]
    if isinstance(raw_lock, str) and raw_lock.strip():
        lock_candidates.append(_resolve_workspace_path(raw_lock.strip(), root_res))

    return {
        "dirs": sorted(top_dirs, key=lambda p: p.as_posix().lower()),
        "files": sorted(files, key=lambda p: p.as_posix().lower()),
        "lock_candidates": lock_candidates,
    }


def reset_pipeline_data(
    *,
    project_root: Path | str = PROJECT_ROOT,
    dry_run: bool = False,
    include_browser_profile: bool = False,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """
    Removes pipeline-generated databases, queues, sandboxes, tailored resumes, backups,
    digests, logs, screenshots, lockfiles, and root LaTeX build artifacts.
    """
    root_res = Path(project_root).resolve()
    targets = collect_reset_targets(
        root_res,
        include_browser_profile=include_browser_profile,
        settings_path=settings_path,
        operations_path=operations_path,
        apply_config_path=apply_config_path,
    )
    active_pid = _find_active_lock_pid(targets["lock_candidates"])
    if active_pid is not None and not dry_run:
        raise ops_utils.PipelineAlreadyRunningError(
            f"Refusing to reset while pipeline process PID {active_pid} is running."
        )

    summary: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "include_browser_profile": bool(include_browser_profile),
        "dirs": targets["dirs"],
        "files": targets["files"],
        "removed_dirs": [],
        "removed_files": [],
        "errors": [],
        "active_pid": active_pid,
    }
    if dry_run:
        return summary

    for f_path in targets["files"]:
        try:
            f_path.unlink(missing_ok=True)
            summary["removed_files"].append(f_path)
        except OSError as exc:
            summary["errors"].append(f"{f_path}: {exc}")

    for d_path in targets["dirs"]:
        try:
            shutil.rmtree(d_path)
            summary["removed_dirs"].append(d_path)
        except OSError as exc:
            summary["errors"].append(f"{d_path}: {exc}")

    # Remove data/ only if empty (e.g. when --include-browser-profile was requested)
    data_dir = root_res / "data"
    if data_dir.is_dir():
        try:
            if not any(data_dir.iterdir()):
                data_dir.rmdir()
        except OSError:
            pass

    with db._WRITE_LOCK:
        db._INITIALIZED_DB_CACHE.clear()

    return summary


def _rel_display(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reset all pipeline-generated runtime data while preserving code and user_data/."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview files and folders that would be removed without modifying disk.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Skip interactive confirmation prompt.",
    )
    parser.add_argument(
        "--include-browser-profile",
        action="store_true",
        help="Also delete persistent Patchright login session in data/browser_profile/.",
    )
    parser.add_argument(
        "--project-root",
        default=str(PROJECT_ROOT),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--operations-path",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--apply-config-path",
        default=None,
        help=argparse.SUPPRESS,
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    root_res = Path(args.project_root).resolve()

    try:
        preview = reset_pipeline_data(
            project_root=root_res,
            dry_run=True,
            include_browser_profile=args.include_browser_profile,
            settings_path=args.settings_path,
            operations_path=args.operations_path,
            apply_config_path=args.apply_config_path,
        )
    except Exception as exc:
        print(f"[ERROR] Failed to inspect reset targets: {exc}", file=sys.stderr, flush=True)
        return 1

    if preview["active_pid"] is not None and not args.dry_run:
        print(
            f"[ERROR] Active pipeline process detected (PID {preview['active_pid']}). "
            "Wait for it to finish before resetting.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    dirs: list[Path] = preview["dirs"]
    files: list[Path] = preview["files"]
    if not dirs and not files:
        print("Nothing to reset; no pipeline-generated data found.", flush=True)
        return 0

    mode_tag = " [DRY-RUN]" if args.dry_run else ""
    print(f"Pipeline Data Reset{mode_tag}", flush=True)
    print(f"Workspace: {root_res}", flush=True)
    print("Preserved: pipeline code, user_data/ (resume, jobs.txt, config/*.yaml)", flush=True)
    if not args.include_browser_profile:
        print("Preserved: data/browser_profile/ (pass --include-browser-profile to reset)", flush=True)
    print("", flush=True)

    if dirs:
        print(f"Directories to remove ({len(dirs)}):", flush=True)
        for d in dirs:
            print(f"  [DIR]  {_rel_display(d, root_res)}/", flush=True)
    if files:
        print(f"Files to remove ({len(files)}):", flush=True)
        for f in files:
            print(f"  [FILE] {_rel_display(f, root_res)}", flush=True)

    if args.dry_run:
        print("\nDry-run complete. No files were modified.", flush=True)
        return 0

    if not args.yes:
        print("", flush=True)
        try:
            answer = input("Type RESET to confirm (anything else cancels): ").strip()
        except EOFError:
            answer = ""
        if answer != "RESET":
            print("Reset cancelled. No files were modified.", flush=True)
            return 0

    try:
        result = reset_pipeline_data(
            project_root=root_res,
            dry_run=False,
            include_browser_profile=args.include_browser_profile,
            settings_path=args.settings_path,
            operations_path=args.operations_path,
            apply_config_path=args.apply_config_path,
        )
    except ops_utils.PipelineAlreadyRunningError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
        return 1

    print(
        f"\nReset complete | Removed {len(result['removed_dirs'])} dir(s), "
        f"{len(result['removed_files'])} file(s).",
        flush=True,
    )
    if result["errors"]:
        print("Errors encountered:", file=sys.stderr, flush=True)
        for err in result["errors"]:
            print(f"  {err}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
