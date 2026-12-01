import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader
from resume_agent.ops import init_workspace


SAMPLE_TEX = r"""
\documentclass[letterpaper,10pt]{article}
\begin{document}
\begin{center}
    {\Huge \scshape {Alex Rivera}}\\[2pt]
    (415) 555-0199 $\cdot$ alex.rivera@example.org $\cdot$ Seattle, WA $\cdot$ \href{https://github.com/arivera}{GitHub} $\cdot$ \href{https://linkedin.com/in/arivera}{LinkedIn}
\end{center}

\header{Education}
\textbf{Pacific State University} \hfill Graduated May 2025\\
Bachelor of Science in Data Science \hfill Seattle, WA\\

\header{Skills}
\begin{tabular}{@{}ll@{}}
    \textbf{Languages:} & Python, SQL, Go\\
    \textbf{Tools:} & Docker, FastAPI, PostgreSQL\\
\end{tabular}
\end{document}
"""


def _copy_templates_to(root: Path) -> None:
    shutil.copytree(PROJECT_ROOT / "templates", root / "templates")


def test_init_workspace_idempotent_and_force(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"

    res1 = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert len(res1["copied"]) == 7
    assert (user_dir / "base_resume.tex").is_file()
    assert (user_dir / "jobs.txt").is_file()
    assert (user_dir / "config" / "profile.yaml").is_file()
    assert (user_dir / "config" / "filters.yaml").is_file()

    # Customize jobs.txt and ensure second run does not overwrite it
    jobs_file = user_dir / "jobs.txt"
    jobs_file.write_text("custom-user-jobs", encoding="utf-8")

    res2 = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert res2["copied"] == []
    assert len(res2["skipped"]) == 7
    assert jobs_file.read_text(encoding="utf-8") == "custom-user-jobs"

    # --force overwrites existing files
    res3 = init_workspace.init_workspace(
        project_root=tmp_path,
        user_dir=user_dir,
        force=True,
        no_git_hooks=True,
    )
    assert len(res3["copied"]) == 7
    assert jobs_file.read_text(encoding="utf-8") != "custom-user-jobs"


def test_init_workspace_syncs_from_base_resume_and_validates(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"
    user_dir.mkdir(parents=True)
    (user_dir / "base_resume.tex").write_text(SAMPLE_TEX, encoding="utf-8")

    res = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert res["profile_synced"] is True
    assert res["filters_synced"] is True

    profile_path = user_dir / "config" / "profile.yaml"
    filters_path = user_dir / "config" / "filters.yaml"

    profile = config_loader.load_profile(profile_path)
    filters = config_loader.load_filters(filters_path)

    assert profile["personal"]["full_name"] == "Alex Rivera"
    assert profile["personal"]["email"] == "alex.rivera@example.org"
    assert profile["personal"]["phone"] == "(415) 555-0199"
    assert profile["personal"]["city"] == "Seattle"
    assert profile["personal"]["province_state"] == "WA"
    assert profile["links"]["github"] == "https://github.com/arivera"
    assert profile["links"]["linkedin"] == "https://linkedin.com/in/arivera"
    assert profile["education"][0]["institution"] == "Pacific State University"
    assert profile["education"][0]["degree"] == "Bachelor of Science"
    assert profile["education"][0]["field"] == "Data Science"
    assert profile["education"][0]["graduation_date"] == "2025-05"
    assert profile["education"][0]["location"] == "Seattle, WA"

    assert filters["profiles"]["default"]["keywords_any"] == [
        "Python",
        "SQL",
        "Go",
        "Docker",
        "FastAPI",
        "PostgreSQL",
    ]


def test_init_workspace_sync_from_resume_flag(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"
    init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)

    # Update base_resume.tex after initial setup
    (user_dir / "base_resume.tex").write_text(SAMPLE_TEX, encoding="utf-8")
    # Customize profile name so placeholders are gone
    profile_path = user_dir / "config" / "profile.yaml"
    prof = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    prof["personal"]["full_name"] = "Custom Name"
    prof["personal"]["postal_code"] = "98101"
    prof["links"]["linkedin"] = "https://linkedin.com/in/custom"
    prof["links"]["portfolio_url"] = "https://custom.dev"
    profile_path.write_text(yaml.safe_dump(prof, sort_keys=False), encoding="utf-8")

    # Without --sync-from-resume, Custom Name is preserved
    init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert config_loader.load_profile(profile_path)["personal"]["full_name"] == "Custom Name"

    # With --sync-from-resume, base_resume.tex overwrites parsed fields
    init_workspace.init_workspace(
        project_root=tmp_path,
        user_dir=user_dir,
        sync_from_resume=True,
        no_git_hooks=True,
    )
    assert config_loader.load_profile(profile_path)["personal"]["full_name"] == "Alex Rivera"


def test_init_workspace_configures_git_hooks(tmp_path: Path):
    _copy_templates_to(tmp_path)
    (tmp_path / ".githooks").mkdir()
    (tmp_path / ".githooks" / "pre-commit").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)

    res = init_workspace.init_workspace(
        project_root=tmp_path,
        user_dir=tmp_path / "user_data",
        no_git_hooks=False,
    )
    assert res["git_hooks_configured"] is True
    hook_path = subprocess.run(
        ["git", "-C", str(tmp_path), "config", "--get", "core.hooksPath"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert hook_path == ".githooks"


def test_check_mode_is_strictly_read_only_and_lists_fill_me(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"

    monkeypatch.setattr(init_workspace.build_resume, "find_pdflatex", lambda: "C:\\MiKTeX\\pdflatex.exe")
    monkeypatch.setattr(init_workspace.ops_utils, "find_agy_executable", lambda: "C:\\agy\\agy.exe")
    monkeypatch.setattr(init_workspace.importlib.util, "find_spec", lambda name: object())

    # Before init: user_dir does not exist, --check must NOT create it
    report_missing = init_workspace.run_check(project_root=tmp_path, user_dir=user_dir)
    assert report_missing["ok"] is False
    assert not user_dir.exists()
    assert len(report_missing["missing_files"]) == 7

    # After init: --check passes and lists remaining FILL_ME fields
    init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    report_ready = init_workspace.run_check(project_root=tmp_path, user_dir=user_dir)
    assert report_ready["ok"] is True
    assert report_ready["missing_files"] == []
    assert any("profile.yaml: personal.postal_code" == item for item in report_ready["fill_me_fields"])


def test_all_bat_files_have_explorer_pause_guard_and_exit_cleanly(tmp_path: Path):
    bat_names = [
        "setup_init.bat",
        "run_daily.bat",
        "discover_and_prep.bat",
        "prep_batch.bat",
        "run_agent.bat",
        "draft_answers.bat",
        "apply_batch.bat",
        "launch_dashboard.bat",
        "run_maintenance.bat",
        "setup_scheduler.bat",
    ]
    required_tokens = (
        "CMDCMDLINE",
        "RESUME_AGENT_NO_PAUSE",
        "PYTEST_CURRENT_TEST",
        "--trigger",
        "--check",
        "--dry-run",
        "--help",
        "-h",
        'if "%SHOULD_PAUSE%"=="1" pause',
    )
    for name in bat_names:
        content = (PROJECT_ROOT / name).read_text(encoding="utf-8")
        for token in required_tokens:
            assert token in content, f"{name} missing pause guard token: {token}"

    # Verify setup_init.bat --help runs via cmd /c without hanging
    proc = subprocess.run(
        ["cmd.exe", "/c", str(PROJECT_ROOT / "setup_init.bat"), "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    assert "--sync-from-resume" in proc.stdout
