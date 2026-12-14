import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader
from resume_agent.ops import init_workspace


SAMPLE_BANK_OVERRIDE = {
    "full_name": "Alex Rivera",
    "contact_items": ["(415) 555-0199", "alex.rivera@example.org", "Seattle, WA"],
    "links": [
        {"label": "GitHub", "url": "https://github.com/arivera"},
        {"label": "LinkedIn", "url": "https://linkedin.com/in/arivera"},
    ],
    "education": [
        {
            "id": "edu_psu",
            "institution": "Pacific State University",
            "degree": "Bachelor of Science",
            "field": "Data Science",
            "graduation_date": "2025-05",
            "dates": "Graduated May 2025",
            "location": "Seattle, WA",
            "pinned": True,
            "notes": [],
            "coursework": [],
        }
    ],
    "skills": {
        "rules": {"max_tier3_total": 2, "prefer_substantiated": True},
        "categories": [
            {"id": "languages", "label": "Languages"},
            {"id": "tools", "label": "Tools"},
        ],
        "skills": [
            {"id": "python", "name": "Python", "category": "languages", "tier": 1, "always_include": True},
            {"id": "sql", "name": "SQL", "category": "languages", "tier": 1, "always_include": True},
            {"id": "go", "name": "Go", "category": "languages", "tier": 2},
            {"id": "docker", "name": "Docker", "category": "tools", "tier": 2},
            {"id": "fastapi", "name": "FastAPI", "category": "tools", "tier": 1},
            {"id": "postgresql", "name": "PostgreSQL", "category": "tools", "tier": 1},
        ],
    },
}


def _copy_templates_to(root: Path) -> None:
    shutil.copytree(PROJECT_ROOT / "templates", root / "templates")


def _write_custom_bank(bank_dir: Path) -> None:
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir, dirs_exist_ok=True)
    bank_data = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"] = {
        "full_name": SAMPLE_BANK_OVERRIDE["full_name"],
        "contact_items": SAMPLE_BANK_OVERRIDE["contact_items"],
        "links": SAMPLE_BANK_OVERRIDE["links"],
    }
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")
    (bank_dir / "education.yaml").write_text(
        yaml.safe_dump({"educations": SAMPLE_BANK_OVERRIDE["education"]}, sort_keys=False),
        encoding="utf-8",
    )
    (bank_dir / "skills.yaml").write_text(
        yaml.safe_dump(SAMPLE_BANK_OVERRIDE["skills"], sort_keys=False),
        encoding="utf-8",
    )


def test_init_workspace_idempotent_and_force(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"

    res1 = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    expected_count = len(list((PROJECT_ROOT / "templates" / "resume_bank").rglob("*")))
    expected_files = sum(1 for p in (PROJECT_ROOT / "templates" / "resume_bank").rglob("*") if p.is_file()) + 5
    assert expected_count >= expected_files - 5
    assert len(res1["copied"]) == expected_files
    assert (user_dir / "resume_bank" / "bank.yaml").is_file()
    assert (user_dir / "resume_bank" / "template.tex").is_file()
    assert (user_dir / "resume_bank" / "projects" / "distributed_log_analyzer.yaml").is_file()
    assert (user_dir / "jobs.txt").is_file()
    assert (user_dir / "config" / "profile.yaml").is_file()
    assert (user_dir / "config" / "filters.yaml").is_file()

    # Customize jobs.txt and ensure second run does not overwrite it
    jobs_file = user_dir / "jobs.txt"
    jobs_file.write_text("custom-user-jobs", encoding="utf-8")

    res2 = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert res2["copied"] == []
    assert len(res2["skipped"]) == expected_files
    assert jobs_file.read_text(encoding="utf-8") == "custom-user-jobs"

    # --force overwrites existing files
    res3 = init_workspace.init_workspace(
        project_root=tmp_path,
        user_dir=user_dir,
        force=True,
        no_git_hooks=True,
    )
    assert len(res3["copied"]) == expected_files
    assert jobs_file.read_text(encoding="utf-8") != "custom-user-jobs"


def test_init_workspace_syncs_from_resume_bank_and_validates(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"
    _write_custom_bank(user_dir / "resume_bank")

    res = init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    assert res["profile_synced"] is False
    assert res["filters_synced"] is False

    profile_path = user_dir / "config" / "profile.yaml"
    filters_path = user_dir / "config" / "filters.yaml"

    profile = config_loader.load_profile(profile_path, resume_bank_dir=user_dir / "resume_bank")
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

    assert filters["profiles"]["default"]["keywords_any"] == []


def test_init_workspace_sync_from_resume_flag_is_harmless_noop(tmp_path: Path):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"
    init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)

    # Update resume_bank after initial setup
    _write_custom_bank(user_dir / "resume_bank")
    profile_path = user_dir / "config" / "profile.yaml"
    prof = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    prof["personal"]["full_name"] = "Custom Name"
    prof["personal"]["postal_code"] = "98101"
    prof["links"]["linkedin"] = "https://linkedin.com/in/custom"
    prof["links"]["portfolio_url"] = "https://custom.dev"
    profile_path.write_text(yaml.safe_dump(prof, sort_keys=False), encoding="utf-8")

    # Even with --sync-from-resume (legacy no-op), explicit overrides in profile.yaml are preserved
    init_workspace.init_workspace(
        project_root=tmp_path,
        user_dir=user_dir,
        sync_from_resume=True,
        no_git_hooks=True,
    )
    loaded = config_loader.load_profile(profile_path, resume_bank_dir=user_dir / "resume_bank")
    assert loaded["personal"]["full_name"] == "Custom Name"
    assert loaded["personal"]["email"] == "alex.rivera@example.org"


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


def test_check_mode_is_strictly_read_only_and_allows_omitted_template_tex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _copy_templates_to(tmp_path)
    user_dir = tmp_path / "user_data"

    monkeypatch.setattr(init_workspace.build_resume, "find_pdflatex", lambda: "C:\\MiKTeX\\pdflatex.exe")
    monkeypatch.setattr(init_workspace.ops_utils, "find_agy_executable", lambda: "C:\\agy\\agy.exe")
    monkeypatch.setattr(init_workspace.importlib.util, "find_spec", lambda name: object())

    # Before init: user_dir does not exist, --check must NOT create it
    report_missing = init_workspace.run_check(project_root=tmp_path, user_dir=user_dir)
    assert report_missing["ok"] is False
    assert not user_dir.exists()
    assert len(report_missing["missing_files"]) == 10

    # After init: removing user_data/resume_bank/template.tex still passes because default fallback works
    init_workspace.init_workspace(project_root=tmp_path, user_dir=user_dir, no_git_hooks=True)
    (user_dir / "resume_bank" / "template.tex").unlink()
    report_ready = init_workspace.run_check(project_root=tmp_path, user_dir=user_dir)
    assert report_ready["ok"] is True
    assert report_ready["missing_files"] == []
    assert report_ready["bank_error"] is None
    assert any("profile.yaml: personal.postal_code" == item for item in report_ready["fill_me_fields"])
    assert not any(item.startswith("sources.yaml:") for item in report_ready["fill_me_fields"])

    # Enabled sources section with FILL_ME IS reported
    sources_path = user_dir / "config" / "sources.yaml"
    sources_data = yaml.safe_load(sources_path.read_text(encoding="utf-8"))
    sources_data["ats_boards"].append({"ats": "greenhouse", "slug": "FILL_ME", "enabled": True})
    sources_path.write_text(yaml.safe_dump(sources_data, sort_keys=False), encoding="utf-8")
    report_enabled_fill_me = init_workspace.run_check(project_root=tmp_path, user_dir=user_dir)
    assert any(item.startswith("sources.yaml: ats_boards") for item in report_enabled_fill_me["fill_me_fields"])


def test_all_bat_files_have_explorer_pause_guard_and_exit_cleanly(tmp_path: Path):
    bat_names = [
        "00_launch_dashboard.bat",
        "01_find_jobs.bat",
        "02_pre_filter.bat",
        "03_ai_filter.bat",
        "04_tailor.bat",
        "05_apply.bat",
        "06_maintenance.bat",
        "setup_init.bat",
        "run_pipeline.bat",
        "reset_data.bat",
        "scripts/setup_scheduler.bat",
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

    # Verify exact root .bat set (no extraneous .bat files at repo root)
    root_bats = sorted(p.name for p in PROJECT_ROOT.glob("*.bat"))
    assert root_bats == [
        "00_launch_dashboard.bat",
        "01_find_jobs.bat",
        "02_pre_filter.bat",
        "03_ai_filter.bat",
        "04_tailor.bat",
        "05_apply.bat",
        "06_maintenance.bat",
        "reset_data.bat",
        "run_pipeline.bat",
        "setup_init.bat",
    ]

    # Verify setup_init.bat --help runs via cmd /c without hanging and exposes --import-resume
    proc = subprocess.run(
        ["cmd.exe", "/c", str(PROJECT_ROOT / "setup_init.bat"), "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"},
    )
    assert proc.returncode == 0
    assert "--import-resume" in proc.stdout
    assert "--check" in proc.stdout

    # Verify scripts/setup_scheduler.bat --help resolves project root cleanly from scripts/
    sched_proc = subprocess.run(
        ["cmd.exe", "/c", str(PROJECT_ROOT / "scripts" / "setup_scheduler.bat"), "--help"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"},
    )
    assert sched_proc.returncode == 0
    assert "--install" in sched_proc.stdout
