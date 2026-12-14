from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

from resume_agent.core import db
from resume_agent.core.db.schema import _migrate_application_answers_to_pool


EXPECTED_SUBMODULES = (
    "connection",
    "schema",
    "jobs_repo",
    "boards_repo",
    "answer_pool_repo",
    "analytics_repo",
    "runs_repo",
    "cli",
)

EXPECTED_PUBLIC_SYMBOLS = (
    "get_connection",
    "init_db",
    "utc_now_iso",
    "local_today_iso",
    "upsert_job",
    "list_answer_pool",
    "get_dashboard_summary",
    "export_summary_csv",
    "list_active_boards",
    "start_pipeline_run",
)


def test_db_is_package_with_expected_submodules() -> None:
    assert hasattr(db, "__path__"), "resume_agent.core.db must be a package"
    for name in EXPECTED_SUBMODULES:
        mod = importlib.import_module(f"resume_agent.core.db.{name}")
        assert mod is not None


def test_public_symbols_importable_and_monkeypatch_seams_propagate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for sym in EXPECTED_PUBLIC_SYMBOLS:
        assert hasattr(db, sym), f"Missing re-exported symbol: {sym}"

    db_file = tmp_path / "seam.db"
    db.init_db(db_file)

    calls: list[Path | str] = []
    real_get_connection = db.get_connection

    def tracked_get_connection(db_path: Path | str = db.DEFAULT_DB_PATH):
        calls.append(db_path)
        return real_get_connection(db_path)

    monkeypatch.setattr(db, "get_connection", tracked_get_connection)

    assert db.list_answer_pool(db_path=db_file) == []
    summary = db.get_dashboard_summary(db_path=db_file)
    assert isinstance(summary, dict)
    assert len(calls) >= 2
    assert all(Path(c) == db_file for c in calls)


def test_db_module_cli_help_and_status(tmp_path: Path) -> None:
    help_proc = subprocess.run(
        [sys.executable, "-m", "resume_agent.core.db", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr
    assert "status" in help_proc.stdout

    db_file = tmp_path / "cli_status.db"
    status_proc = subprocess.run(
        [sys.executable, "-m", "resume_agent.core.db", "--db-path", str(db_file), "status"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert status_proc.returncode == 0, status_proc.stderr
    assert "Total jobs: 0" in status_proc.stdout
    assert db_file.is_file()


def test_reset_data_has_no_direct_sqlite3_connect() -> None:
    reset_data_path = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "reset_data.py"
    source = reset_data_path.read_text(encoding="utf-8")
    assert "sqlite3.connect(" not in source
    assert "core.db" in source


def test_migrate_application_answers_to_pool_is_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "migrate_pool.db"
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO application_answers (
                    job_db_id, question_text, answer_text, source, updated_at
                ) VALUES
                    (NULL, 'Are you authorized to work?', 'No, LLM guess', 'llm_draft', '2026-01-02T00:00:00+00:00'),
                    (NULL, 'Are you authorized to work?', 'Yes, US Citizen', 'human', '2026-01-01T00:00:00+00:00'),
                    (NULL, 'Preferred location?', 'Remote', 'llm_draft', '2026-01-01T00:00:00+00:00'),
                    (NULL, 'Empty answer?', '   ', 'human', '2026-01-01T00:00:00+00:00'),
                    (NULL, 'Sentinel answer?', 'FILL_ME', 'human', '2026-01-01T00:00:00+00:00')
                """
            )

        migrated_first = _migrate_application_answers_to_pool(conn)
        conn.commit()
        assert migrated_first == 2

        rows = conn.execute(
            "SELECT question_text, answer_text, tag FROM answer_pool ORDER BY id ASC"
        ).fetchall()
        by_q = {r["question_text"]: (r["answer_text"], r["tag"]) for r in rows}
        assert by_q["Are you authorized to work?"] == ("Yes, US Citizen", "Human")
        assert by_q["Preferred location?"] == ("Remote", "Auto")

        migrated_second = _migrate_application_answers_to_pool(conn)
        conn.commit()
        assert migrated_second == 0
        count_after = conn.execute("SELECT COUNT(*) FROM answer_pool").fetchone()[0]
        assert count_after == 2
    finally:
        conn.close()
