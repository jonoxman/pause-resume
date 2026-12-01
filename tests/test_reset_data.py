"""Unit and integration tests for reset_data.bat and resume_agent.ops.reset_data."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from resume_agent.core import db
from resume_agent.ops import reset_data

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _populate_mock_workspace(root: Path) -> dict[Path, str]:
    """Creates a realistic workspace containing pipeline code, user_data/, browser profile, and generated data."""
    preserved: dict[Path, str] = {}

    code_files = {
        root / "resume_agent" / "__init__.py": "# package init\n",
        root / "resume_agent" / "ops" / "reset_data.py": "# reset module\n",
        root / "docs" / "ARCHITECTURE.md": "# Architecture\n",
        root / "templates" / "resume_bank" / "bank.yaml": "schema_version: 1\n",
        root / "tests" / "test_dummy.py": "def test_ok(): pass\n",
        root / ".githooks" / "pre-commit": "#!/bin/sh\n",
        root / "run_daily.bat": "@echo off\n",
        root / "README.md": "# Readme\n",
    }
    user_files = {
        root / "user_data" / "resume_bank" / "bank.yaml": "schema_version: 1\n",
        root / "user_data" / "resume_bank" / "experience.yaml": "experiences: []\n",
        root / "user_data" / "jobs.txt": "https://boards.greenhouse.io/acme/jobs/1\n",
        root / "user_data" / "config" / "profile.yaml": "personal:\n  full_name: Custom User\n",
        root / "user_data" / "config" / "filters.yaml": "active_profile: default\n",
        root / "user_data" / "config" / "sources.yaml": "ats_boards: []\n",
        root / "user_data" / "config" / "apply.yaml": "browser:\n  user_data_dir: data/browser_profile\n",
        root / "user_data" / "config" / "operations.yaml": (
            "pipeline:\n  lockfile_path: data/pipeline.lock\n  digest_dir: data/digests\n"
            "maintenance:\n  backup_dir: data/backups\n  log_dir: data/logs\n"
        ),
    }
    browser_files = {
        root / "data" / "browser_profile" / "Cookies": "session-cookie-data",
    }

    for path, content in {**code_files, **user_files, **browser_files}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        preserved[path] = content

    # Create real SQLite DB + WAL/SHM sidecars + generated runtime artifacts
    db_file = root / "data" / "jobs.db"
    db.upsert_job(
        raw_text="Python ML Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="ML Engineer",
        db_path=db_file,
    )
    (root / "data" / "jobs.db-wal").write_bytes(b"wal-bytes")
    (root / "data" / "jobs.db-shm").write_bytes(b"shm-bytes")
    (root / "data" / "pipeline.lock").write_text(
        json.dumps({"pid": 99999999, "started_at": "2026-11-30T00:00:00Z"}),
        encoding="utf-8",
    )

    generated_files = [
        root / "data" / "backups" / "jobs_2026-11-30.db",
        root / "data" / "digests" / "2026-11-30.md",
        root / "data" / "logs" / "daily_pipeline.log",
        root / "data" / "apply_screenshots" / "err.png",
        root / "queue" / "job_1.txt",
        root / "queue" / "filter_context.txt",
        root / "sandbox" / "job_1" / "draft_resume.tex",
        root / "tailored_resumes" / "Acme_ML_Engineer_1.pdf",
        root / "tailored_resumes" / "batch_summary.csv",
        root / "draft_resume.tex",
        root / "base_resume.pdf",
        root / "temp.aux",
        root / "temp.log",
    ]
    for gf in generated_files:
        gf.parent.mkdir(parents=True, exist_ok=True)
        gf.write_text("generated artifact", encoding="utf-8")

    return preserved


def test_reset_removes_generated_data_and_preserves_code_user_data_and_browser_profile(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)

    # 1. Dry-run leaves everything untouched
    rc_dry = reset_data.main(["--project-root", str(tmp_path), "--dry-run"])
    assert rc_dry == 0
    assert (tmp_path / "data" / "jobs.db").is_file()
    assert (tmp_path / "tailored_resumes" / "Acme_ML_Engineer_1.pdf").is_file()

    # 2. Full reset with --yes removes all generated artifacts
    rc = reset_data.main(["--project-root", str(tmp_path), "--yes"])
    assert rc == 0

    for rel in (
        "data/jobs.db",
        "data/jobs.db-wal",
        "data/jobs.db-shm",
        "data/pipeline.lock",
        "data/backups",
        "data/digests",
        "data/logs",
        "data/apply_screenshots",
        "queue",
        "sandbox",
        "tailored_resumes",
        "draft_resume.tex",
        "base_resume.pdf",
        "temp.aux",
        "temp.log",
    ):
        assert not (tmp_path / rel).exists(), f"Expected removed: {rel}"

    # All code, user_data/, and data/browser_profile/ remain intact with identical contents
    for path, expected_content in preserved.items():
        assert path.is_file(), f"Protected path was deleted: {path}"
        assert path.read_text(encoding="utf-8") == expected_content


def test_reset_include_browser_profile_clears_browser_session_and_empty_data_dir(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    rc = reset_data.main(["--project-root", str(tmp_path), "--include-browser-profile", "--yes"])
    assert rc == 0
    assert not (tmp_path / "data").exists()

    for path, expected_content in preserved.items():
        if "browser_profile" in path.parts:
            assert not path.exists()
        else:
            assert path.is_file()
            assert path.read_text(encoding="utf-8") == expected_content


def test_reset_confirmation_prompt_cancel_and_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _populate_mock_workspace(tmp_path)

    monkeypatch.setattr("builtins.input", lambda _prompt="": "no")
    rc_cancel = reset_data.main(["--project-root", str(tmp_path)])
    assert rc_cancel == 0
    assert "cancelled" in capsys.readouterr().out.lower()
    assert (tmp_path / "data" / "jobs.db").is_file()

    monkeypatch.setattr("builtins.input", lambda _prompt="": "RESET")
    rc_ok = reset_data.main(["--project-root", str(tmp_path)])
    assert rc_ok == 0
    assert not (tmp_path / "data" / "jobs.db").exists()


def test_reset_refuses_when_active_pipeline_lock_exists(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    _populate_mock_workspace(tmp_path)
    (tmp_path / "data" / "pipeline.lock").write_text(
        json.dumps({"pid": os.getpid(), "started_at": "2026-11-30T00:00:00Z"}),
        encoding="utf-8",
    )

    rc = reset_data.main(["--project-root", str(tmp_path), "--yes"])
    assert rc == 1
    assert "active pipeline process" in capsys.readouterr().err.lower()
    assert (tmp_path / "data" / "jobs.db").is_file()


def test_reset_path_jailing_never_deletes_protected_dirs_from_misconfigured_yaml(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    ops_path = tmp_path / "user_data" / "config" / "operations.yaml"
    ops_path.write_text(
        "pipeline:\n"
        "  lockfile_path: user_data/jobs.txt\n"
        "  digest_dir: user_data\n"
        "maintenance:\n"
        "  backup_dir: resume_agent\n"
        "  log_dir: ..\n",
        encoding="utf-8",
    )
    apply_path = tmp_path / "user_data" / "config" / "apply.yaml"
    apply_path.write_text(
        "browser:\n  user_data_dir: data/browser_profile\n"
        "safety:\n  screenshot_dir: data\n",
        encoding="utf-8",
    )

    rc = reset_data.main(["--project-root", str(tmp_path), "--yes"])
    assert rc == 0
    assert (tmp_path / "user_data" / "jobs.txt").is_file()
    assert (tmp_path / "resume_agent" / "__init__.py").is_file()
    # data/browser_profile is preserved even when safety.screenshot_dir was misconfigured to 'data'
    assert (tmp_path / "data" / "browser_profile" / "Cookies").is_file()
    for path, content in preserved.items():
        if path in (
            tmp_path / "user_data" / "resume_bank" / "bank.yaml",
            tmp_path / "user_data" / "jobs.txt",
            tmp_path / "resume_agent" / "__init__.py",
            tmp_path / "data" / "browser_profile" / "Cookies",
        ):
            assert path.read_text(encoding="utf-8") == content


def test_reset_data_bat_end_to_end(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    env = dict(os.environ)
    env["RESUME_AGENT_NO_PAUSE"] = "1"
    proc = subprocess.run(
        ["cmd.exe", "/c", str(PROJECT_ROOT / "reset_data.bat"), "--project-root", str(tmp_path), "--yes"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "Reset complete" in proc.stdout
    assert not (tmp_path / "data" / "jobs.db").exists()
    assert not (tmp_path / "tailored_resumes").exists()
    assert (tmp_path / "user_data" / "resume_bank" / "bank.yaml").read_text(encoding="utf-8") == preserved[
        tmp_path / "user_data" / "resume_bank" / "bank.yaml"
    ]
