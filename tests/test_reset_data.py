"""Unit and integration tests for reset_data.bat and resume_agent.ops.reset_data."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from resume_agent.core import db, ops_utils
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
        root / "run_pipeline.bat": "@echo off\n",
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


def _seed_db_with_pool_and_all_metadata(db_file: Path) -> None:
    """Seeds `jobs`, `answer_pool`, and all 6 pipeline metadata tables."""
    db.init_db(db_file)
    jid, _ = db.upsert_job(
        raw_text="Senior Backend Engineer JD",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme",
        role="Backend Engineer",
        ats_type="greenhouse",
        db_path=db_file,
    )
    db.update_job_status(jid, "PREFILTER_PASSED", note="rule match", db_path=db_file)
    db.upsert_pool_answer("Work authorization?", "Yes", tag="Human", db_path=db_file)
    db.upsert_pool_answer("Why Acme?", "Great mission", tag="Auto", db_path=db_file)

    run_id = db.start_discovery_run("ats_poller", db_path=db_file)
    db.finish_discovery_run(run_id, fetched_count=3, inserted_count=1, duplicate_count=2, db_path=db_file)
    pr_id = db.start_pipeline_run(trigger="manual", profile_name="default", db_path=db_file)
    db.finish_pipeline_run(pr_id, status="completed", discovered_count=1, db_path=db_file)
    db.record_failed_board_candidate("workable", "deadco", db_path=db_file)
    db.upsert_discovered_board("greenhouse", "acme", "Acme", "manual", db_path=db_file)
    db.upsert_company_override("SpamCo", "blocked", reason="noise", db_path=db_file)


def _write_active_lock(root: Path) -> None:
    lock_path = root / "data" / "pipeline.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": os.getpid(), "started_at": "2026-12-01T00:00:00Z"}),
        encoding="utf-8",
    )


def test_reset_pipeline_data_custom_db_sidecars_dry_run_and_lock(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    _seed_db_with_pool_and_all_metadata(tmp_path / "data" / "jobs.db")

    custom_db = tmp_path / "custom_state" / "custom_jobs.db"
    _seed_db_with_pool_and_all_metadata(custom_db)
    for sfx in ("-wal", "-shm", "-journal"):
        custom_db.with_name(custom_db.name + sfx).write_bytes(b"sidecar")

    # Also verify a custom db inside user_data/ is never deleted by path-jailing
    protected_db = tmp_path / "user_data" / "keep.db"
    protected_db.write_text("do-not-delete", encoding="utf-8")

    # Dry-run succeeds even with active lock and leaves everything intact
    _write_active_lock(tmp_path)
    dry_summary = reset_data.reset_pipeline_data(
        project_root=tmp_path,
        db_path=custom_db,
        dry_run=True,
    )
    assert dry_summary["dry_run"] is True
    assert dry_summary["active_pid"] == os.getpid()
    assert custom_db.resolve() in dry_summary["files"]
    for sfx in ("-wal", "-shm", "-journal"):
        assert custom_db.with_name(custom_db.name + sfx).resolve() in dry_summary["files"]
    assert custom_db.is_file()
    assert (tmp_path / "data" / "jobs.db").is_file()

    # Non-dry-run refuses while active lock exists
    with pytest.raises(ops_utils.PipelineAlreadyRunningError):
        reset_data.reset_pipeline_data(project_root=tmp_path, db_path=custom_db, dry_run=False)
    assert custom_db.is_file()

    # Remove active lock -> executes reset
    (tmp_path / "data" / "pipeline.lock").unlink()
    result = reset_data.reset_pipeline_data(project_root=tmp_path, db_path=custom_db, dry_run=False)
    assert result["dry_run"] is False
    assert result["errors"] == []
    assert not custom_db.exists()
    for sfx in ("-wal", "-shm", "-journal"):
        assert not custom_db.with_name(custom_db.name + sfx).exists()
    assert not (tmp_path / "data" / "jobs.db").exists()
    assert not (tmp_path / "queue").exists()
    assert not (tmp_path / "tailored_resumes").exists()
    assert not (tmp_path / "data" / "backups").exists()
    assert not (tmp_path / "data" / "digests").exists()
    assert not (tmp_path / "data" / "logs").exists()

    # Protected user_data/ and browser_profile/ remain intact
    for path, content in preserved.items():
        assert path.read_text(encoding="utf-8") == content

    # Path-jailed protected DB was untouched even if passed as db_path
    reset_data.reset_pipeline_data(project_root=tmp_path, db_path=protected_db, dry_run=False)
    assert protected_db.read_text(encoding="utf-8") == "do-not-delete"


def test_clear_pipeline_metadata_mode_preserves_jobs_pool_and_user_data(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    db_file = tmp_path / "data" / "jobs.db"
    _seed_db_with_pool_and_all_metadata(db_file)

    # Dry-run reports exact counts without modifying DB (even with active lock)
    _write_active_lock(tmp_path)
    dry_res = reset_data.clear_pipeline_metadata(project_root=tmp_path, dry_run=True)
    assert dry_res["dry_run"] is True
    assert dry_res["active_pid"] == os.getpid()
    assert dry_res["deleted_counts"] == {
        "discovery_runs": 1,
        "pipeline_runs": 1,
        "failed_board_candidates": 1,
        "job_events": 3,
        "ats_boards": 1,
        "company_overrides": 1,
    }
    assert dry_res["total_deleted"] == 8

    # Active lock blocks live metadata reset
    with pytest.raises(ops_utils.PipelineAlreadyRunningError):
        reset_data.clear_pipeline_metadata(project_root=tmp_path, dry_run=False)

    # Remove lock -> clears all 6 metadata tables, preserves jobs, answer_pool, user_data/, tailored_resumes/
    (tmp_path / "data" / "pipeline.lock").unlink()
    live_res = reset_data.clear_pipeline_metadata(project_root=tmp_path, dry_run=False)
    assert live_res["dry_run"] is False
    assert live_res["total_deleted"] == 8
    assert live_res["deleted_counts"]["ats_boards"] == 1

    conn = db.get_connection(db_file)
    try:
        for table in (
            "discovery_runs",
            "pipeline_runs",
            "failed_board_candidates",
            "job_events",
            "ats_boards",
            "company_overrides",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM answer_pool").fetchone()[0] == 2
    finally:
        conn.close()

    assert (tmp_path / "tailored_resumes" / "Acme_ML_Engineer_1.pdf").is_file()
    for path, content in preserved.items():
        assert path.read_text(encoding="utf-8") == content

    # Missing DB file returns zero counts cleanly
    missing_res = reset_data.clear_pipeline_metadata(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "missing.db",
        dry_run=False,
    )
    assert missing_res["total_deleted"] == 0


def test_reset_all_including_user_data_restores_templates_and_protects_code_git(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    _seed_db_with_pool_and_all_metadata(tmp_path / "data" / "jobs.db")

    # Copy real templates into tmp_path/templates and add .git marker to verify neither is modified
    shutil.copytree(PROJECT_ROOT / "templates", tmp_path / "templates", dirs_exist_ok=True)
    git_head = tmp_path / ".git" / "HEAD"
    git_head.parent.mkdir(parents=True, exist_ok=True)
    git_head.write_text("ref: refs/heads/test/db-reset-pool\n", encoding="utf-8")

    # Custom user files that must be wiped on full reset
    extra_user_file = tmp_path / "user_data" / "custom_notes.txt"
    extra_user_file.write_text("personal notes", encoding="utf-8")
    extra_user_dir = tmp_path / "user_data" / "extra_dir"
    extra_user_dir.mkdir(parents=True, exist_ok=True)
    (extra_user_dir / "secret.txt").write_text("secret", encoding="utf-8")

    # Dry-run preserves everything, even with active lock
    _write_active_lock(tmp_path)
    dry_res = reset_data.reset_all_including_user_data(project_root=tmp_path, dry_run=True)
    assert dry_res["dry_run"] is True
    assert dry_res["active_pid"] == os.getpid()
    assert extra_user_file.is_file()
    assert (tmp_path / "data" / "jobs.db").is_file()

    # Active lock refuses live reset
    with pytest.raises(ops_utils.PipelineAlreadyRunningError):
        reset_data.reset_all_including_user_data(project_root=tmp_path, dry_run=False)

    # Clear lock and perform full reset
    (tmp_path / "data" / "pipeline.lock").unlink()
    live_res = reset_data.reset_all_including_user_data(project_root=tmp_path, dry_run=False)
    assert live_res["dry_run"] is False
    assert live_res["errors"] == []
    assert len(live_res["restored_files"]) > 0

    # Pipeline artifacts and custom user_data files are gone
    assert not (tmp_path / "data" / "jobs.db").exists()
    assert not (tmp_path / "tailored_resumes").exists()
    assert not extra_user_file.exists()
    assert not extra_user_dir.exists()

    # Blank templates were restored into user_data/
    assert (tmp_path / "user_data" / "jobs.txt").read_text(encoding="utf-8") == (
        tmp_path / "templates" / "jobs.example.txt"
    ).read_text(encoding="utf-8")
    assert (tmp_path / "user_data" / "config" / "profile.yaml").read_text(encoding="utf-8") == (
        tmp_path / "templates" / "config" / "profile.example.yaml"
    ).read_text(encoding="utf-8")
    assert (tmp_path / "user_data" / "resume_bank" / "experience.yaml").read_text(encoding="utf-8") == (
        tmp_path / "templates" / "resume_bank" / "experience.yaml"
    ).read_text(encoding="utf-8")

    # Code, templates/, .git/, and browser_profile/ remain untouched
    assert git_head.read_text(encoding="utf-8") == "ref: refs/heads/test/db-reset-pool\n"
    assert (tmp_path / "resume_agent" / "ops" / "reset_data.py").read_text(encoding="utf-8") == preserved[
        tmp_path / "resume_agent" / "ops" / "reset_data.py"
    ]
    assert (tmp_path / "data" / "browser_profile" / "Cookies").read_text(encoding="utf-8") == preserved[
        tmp_path / "data" / "browser_profile" / "Cookies"
    ]


def test_reset_answer_pool_mode_preserves_jobs_metadata_and_user_data(tmp_path: Path):
    preserved = _populate_mock_workspace(tmp_path)
    db_file = tmp_path / "data" / "jobs.db"
    _seed_db_with_pool_and_all_metadata(db_file)

    # Dry-run reports deleted_count without deleting rows (even with active lock)
    _write_active_lock(tmp_path)
    dry_res = reset_data.reset_answer_pool(project_root=tmp_path, dry_run=True)
    assert dry_res["dry_run"] is True
    assert dry_res["deleted_count"] == 2
    assert dry_res["active_pid"] == os.getpid()
    assert db.get_answer_pool_counts(db_path=db_file)["total"] == 2

    # Active lock refuses live pool reset
    with pytest.raises(ops_utils.PipelineAlreadyRunningError):
        reset_data.reset_answer_pool(project_root=tmp_path, dry_run=False)
    assert db.get_answer_pool_counts(db_path=db_file)["total"] == 2

    # Remove lock -> clears only answer_pool
    (tmp_path / "data" / "pipeline.lock").unlink()
    live_res = reset_data.reset_answer_pool(project_root=tmp_path, dry_run=False)
    assert live_res["dry_run"] is False
    assert live_res["deleted_count"] == 2
    assert db.get_answer_pool_counts(db_path=db_file) == {"total": 0, "human": 0, "auto": 0}

    # Jobs, all 6 metadata tables, and user_data/ remain intact
    conn = db.get_connection(db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM pipeline_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM failed_board_candidates").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM job_events").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM ats_boards").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM company_overrides").fetchone()[0] == 1
    finally:
        conn.close()

    for path, content in preserved.items():
        assert path.read_text(encoding="utf-8") == content

    # Missing DB file returns deleted_count=0 cleanly
    missing_res = reset_data.reset_answer_pool(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "missing.db",
        dry_run=False,
    )
    assert missing_res["deleted_count"] == 0

