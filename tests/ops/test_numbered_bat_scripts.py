"""Unit tests for the numbered Windows .bat entrypoints and related references."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from resume_agent.ops import dashboard, setup_scheduler

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_ROOT_BATS = {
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
}

RETIRED_ROOT_BATS = {
    "launch_dashboard.bat",
    "discover_and_prep.bat",
    "run_daily.bat",
    "draft_answers.bat",
    "run_agent.bat",
    "apply_batch.bat",
    "run_maintenance.bat",
    "prep_batch.bat",
    "setup_scheduler.bat",
}

LATEX_BAT_WRAPPERS = ("04_tailor.bat", "05_apply.bat", "run_pipeline.bat")

ALL_BAT_RELPATHS = sorted(EXPECTED_ROOT_BATS) + ["scripts/setup_scheduler.bat"]

BAT_ENTRYPOINT_TARGETS = {
    "00_launch_dashboard.bat": "resume_agent.ops.dashboard",
    "01_find_jobs.bat": "resume_agent.discovery.discover --no-stage",
    "02_pre_filter.bat": "resume_agent.discovery.prefilter --recheck",
    "03_ai_filter.bat": "resume_agent.tailoring.fit_scorer",
    "04_tailor.bat": "resume_agent.tailoring.run_agent",
    "05_apply.bat": "resume_agent.apply.apply_jobs",
    "06_maintenance.bat": "resume_agent.ops.maintenance --all",
    "setup_init.bat": "resume_agent.ops.init_workspace",
    "run_pipeline.bat": "resume_agent.ops.daily_pipeline",
    "reset_data.bat": "resume_agent.ops.reset_data",
    "scripts/setup_scheduler.bat": "resume_agent.ops.setup_scheduler",
}


def _assert_no_retired_bat_refs(text: str, source_label: str) -> None:
    for retired in RETIRED_ROOT_BATS:
        pattern = re.compile(rf"(?<![0-9_/\\A-Za-z]){re.escape(retired)}")
        assert not pattern.search(text), f"{source_label} still references retired bat {retired}"


def test_root_bat_files_exact_set() -> None:
    actual_root_bats = {p.name for p in PROJECT_ROOT.glob("*.bat")}
    assert actual_root_bats == EXPECTED_ROOT_BATS
    for retired in RETIRED_ROOT_BATS:
        assert not (PROJECT_ROOT / retired).exists(), f"Retired root bat still exists: {retired}"


def test_scripts_setup_scheduler_bat_and_py() -> None:
    scheduler_bat = PROJECT_ROOT / "scripts" / "setup_scheduler.bat"
    assert scheduler_bat.is_file()
    content = scheduler_bat.read_text(encoding="utf-8")
    assert 'pushd "%~dp0.."' in content
    assert 'set "PYTHONPATH=%CD%;%PYTHONPATH%"' in content
    assert "resume_agent.ops.setup_scheduler" in content

    assert setup_scheduler.DEFAULT_BATCH_PATH == setup_scheduler.PROJECT_ROOT / "run_pipeline.bat"
    assert setup_scheduler.DEFAULT_BATCH_PATH.is_file()


@pytest.mark.parametrize("relpath", ALL_BAT_RELPATHS)
def test_all_bat_files_portable_hygiene_and_pause_guard(relpath: str) -> None:
    bat_path = PROJECT_ROOT / relpath
    assert bat_path.is_file(), f"Missing bat file: {relpath}"
    content = bat_path.read_text(encoding="utf-8")
    lines = [line.strip() for line in content.splitlines() if line.strip()]

    assert lines[0].lower() == "@echo off"
    assert "setlocal" in lines
    assert "popd" in lines
    assert lines[-1].lower().startswith("endlocal & exit /b")

    if relpath.startswith("scripts/"):
        assert 'pushd "%~dp0.."' in content
        assert 'set "PYTHONPATH=%CD%;%PYTHONPATH%"' in content
    else:
        assert 'pushd "%~dp0"' in content
        assert 'set "PYTHONPATH=%~dp0;%PYTHONPATH%"' in content

    assert "where python" in content

    for marker in (
        'set "SHOULD_PAUSE=0"',
        "CMDCMDLINE",
        "RESUME_AGENT_NO_PAUSE",
        "PYTEST_CURRENT_TEST",
        '"--trigger"',
        '"--check"',
        '"--dry-run"',
        '"--help"',
        '"-h"',
        'if "%SHOULD_PAUSE%"=="1" pause',
    ):
        assert marker in content, f"{relpath} missing pause-guard marker: {marker}"

    _assert_no_retired_bat_refs(content, relpath)


@pytest.mark.parametrize("relpath", LATEX_BAT_WRAPPERS)
def test_latex_bat_wrappers_include_miktex_fallback(relpath: str) -> None:
    content = (PROJECT_ROOT / relpath).read_text(encoding="utf-8")
    assert "where pdflatex" in content
    for miktex_dir in (
        r"%LOCALAPPDATA%\Programs\MiKTeX\miktex\bin\x64",
        r"%ProgramFiles%\MiKTeX\miktex\bin\x64",
        r"%ProgramFiles(x86)%\MiKTeX\miktex\bin\x64",
    ):
        assert miktex_dir in content, f"{relpath} missing MiKTeX fallback path: {miktex_dir}"


@pytest.mark.parametrize("relpath,target", sorted(BAT_ENTRYPOINT_TARGETS.items()))
def test_bat_wrappers_invoke_expected_python_modules(relpath: str, target: str) -> None:
    content = (PROJECT_ROOT / relpath).read_text(encoding="utf-8")
    assert target in content, f"{relpath} missing expected python module target: {target}"


def test_dashboard_and_routes_ops_reference_new_bat_names() -> None:
    assert dashboard._format_launch_command(42, False) == "05_apply.bat --job-id 42"
    assert dashboard._format_launch_command(42, True) == "05_apply.bat --job-id 42 --enable-custom-ai"

    ops_dir = PROJECT_ROOT / "resume_agent" / "ops"
    dashboard_src = (ops_dir / "dashboard.py").read_text(encoding="utf-8")
    routes_jobs_src = (ops_dir / "routes_jobs.py").read_text(encoding="utf-8")
    routes_config_src = (ops_dir / "routes_config.py").read_text(encoding="utf-8")
    routes_ops_src = (ops_dir / "routes_ops.py").read_text(encoding="utf-8")
    routes_ops_admin_src = (ops_dir / "routes_ops_admin.py").read_text(encoding="utf-8")
    routes_ops_tasks_src = (ops_dir / "routes_ops_tasks.py").read_text(encoding="utf-8")

    assert "05_apply.bat" in routes_jobs_src
    assert "run_pipeline.bat" in routes_ops_admin_src
    assert r"scripts\\setup_scheduler.bat" in routes_config_src

    _assert_no_retired_bat_refs(dashboard_src, "dashboard.py")
    _assert_no_retired_bat_refs(routes_jobs_src, "routes_jobs.py")
    _assert_no_retired_bat_refs(routes_config_src, "routes_config.py")
    _assert_no_retired_bat_refs(routes_ops_src, "routes_ops.py")
    _assert_no_retired_bat_refs(routes_ops_admin_src, "routes_ops_admin.py")
    _assert_no_retired_bat_refs(routes_ops_tasks_src, "routes_ops_tasks.py")


def test_architecture_doc_constraints_and_bat_filenames() -> None:
    arch_path = PROJECT_ROOT / "docs" / "ARCHITECTURE.md"
    content = arch_path.read_text(encoding="utf-8")
    lines = content.splitlines()

    assert len(lines) < 120, f"docs/ARCHITECTURE.md has {len(lines)} lines (must be < 120)"
    assert "\u2014" not in content, "docs/ARCHITECTURE.md must not contain em-dashes"

    for expected_stem in (
        "00_launch_dashboard",
        "01_find_jobs",
        "02_pre_filter",
        "03_ai_filter",
        "04_tailor",
        "05_apply",
        "06_maintenance",
        "setup_init",
        "run_pipeline",
        "reset_data",
        "scripts/setup_scheduler.bat",
    ):
        assert expected_stem in content, f"docs/ARCHITECTURE.md missing {expected_stem}"

    _assert_no_retired_bat_refs(content, "docs/ARCHITECTURE.md")
