from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import db, ops_utils
from resume_agent.ops import dashboard, notifications, quota_tracker
from resume_agent.ops.task_runner import TaskRunner


def _make_isolated_app_client(tmp_path: Path) -> tuple[TestClient, dict[str, Path]]:
    db_path = tmp_path / "data" / "jobs.db"
    csv_path = tmp_path / "tailored_resumes" / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    queue_dir = tmp_path / "queue"
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"
    prompts_dir = tmp_path / "data" / "prompts"
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    bank_dir = user_dir / "resume_bank"

    tailored_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "jobs.txt").write_text("", encoding="utf-8")

    # Minimal valid templates without touching repo user_data/
    (cfg_dir / "profile.yaml").write_text("name: Test User\n", encoding="utf-8")
    (cfg_dir / "filters.yaml").write_text("active_profile: default\nprofiles:\n  default: {}\n", encoding="utf-8")
    (cfg_dir / "sources.yaml").write_text("boards: []\n", encoding="utf-8")
    settings_data = {
        "llm": {"default_model": "gemini-4-hydrogen-low"},
        "pipeline": {
            "lockfile_path": str(tmp_path / "data" / "pipeline.lock"),
            "digest_dir": str(digest_dir),
        },
        "maintenance": {"backup_dir": str(backup_dir)},
    }
    (cfg_dir / "settings.yaml").write_text(
        yaml.safe_dump(settings_data, sort_keys=False),
        encoding="utf-8",
    )
    bank_dir.mkdir(parents=True, exist_ok=True)

    db.init_db(db_path)

    app = dashboard.create_app(
        db_path=db_path,
        settings_path=cfg_dir / "settings.yaml",
        profile_path=cfg_dir / "profile.yaml",
        filters_path=cfg_dir / "filters.yaml",
        sources_path=cfg_dir / "sources.yaml",
        resume_bank_dir=bank_dir,
        tailored_dir=tailored_dir,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
        backup_dir=backup_dir,
        prompts_dir=prompts_dir,
        jobs_file=user_dir / "jobs.txt",
        project_root=tmp_path,
    )
    paths = {
        "db_path": db_path,
        "backup_dir": backup_dir,
        "prompts_dir": prompts_dir,
        "settings_path": cfg_dir / "settings.yaml",
    }
    return TestClient(app), paths


# ---------------------------------------------------------------------------
# 1. notifications.py unit & edge-case tests
# ---------------------------------------------------------------------------


def test_notifications_lazy_table_creation_and_empty_clear(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh" / "jobs.db"
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()

    # Table is created lazily without calling db.init_db
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    conn = db.get_connection(db_path)
    try:
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='notifications'"
        ).fetchone()
        assert tbl is not None
    finally:
        conn.close()

    # Empty / whitespace / nonexistent keys return False safely
    assert notifications.clear_notification(db_path, "") is False
    assert notifications.clear_notification(db_path, "   ") is False
    assert notifications.clear_notification(db_path, "nonexistent") is False


def test_profile_outdated_red_non_dismissible_and_clear(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()

    row = notifications.raise_profile_outdated_notification(db_path)
    assert row["key"] == "profile_outdated"
    assert row["urgency"] == "red"
    assert row["dismissible"] is False
    assert row["active"] is True
    assert row["dismissed_at"] is None
    assert row["target_tab"] == "jobs"
    assert "keyword filter" in row["message"].lower()

    # Cannot dismiss manually
    with pytest.raises(ValueError):
        notifications.dismiss_notification(db_path, "profile_outdated")

    # Still active after failed dismiss
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [n["key"] for n in active] == ["profile_outdated"]

    # Cleared via clear_notification (without setting dismissed_at)
    assert notifications.clear_notification(db_path, "profile_outdated") is True
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # Re-raising reactivates it cleanly
    re_raised = notifications.raise_profile_outdated_notification(db_path)
    assert re_raised["active"] is True


def test_custom_ai_instructions_override_snooze_and_autoclear(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()

    # Non-allowlisted or whitespace-only files do not activate
    (prompts_dir / "other.txt").write_text("ignored", encoding="utf-8")
    (prompts_dir / "resume_tailoring.txt").write_text("   \n\t ", encoding="utf-8")
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # Allowlisted non-empty override activates yellow dismissible notification
    override_file = prompts_dir / "answer_drafting.txt"
    override_file.write_text("Be concise.", encoding="utf-8")
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert len(active) == 1
    assert active[0]["key"] == "custom_ai_instructions"
    assert active[0]["urgency"] == "yellow"
    assert active[0]["dismissible"] is True
    assert active[0]["target_tab"] == "settings"
    assert active[0]["target_subtab"] == "ai-prompts"

    # Dismissing suppresses for 30 days
    dismissed = notifications.dismiss_notification(db_path, "custom_ai_instructions")
    assert dismissed["active"] is False
    assert dismissed["dismissed_at"] is not None
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # At 29 days, 23 hours ago -> still suppressed
    almost_30d = (
        datetime.now(timezone.utc) - timedelta(days=29, hours=23)
    ).replace(microsecond=0).isoformat()
    conn = db.get_connection(db_path)
    try:
        conn.execute(
            "UPDATE notifications SET dismissed_at = ? WHERE key = ?",
            (almost_30d, "custom_ai_instructions"),
        )
        conn.commit()
    finally:
        conn.close()
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # At >30 days ago (30 days + 1 minute) -> re-activates
    past_30d = (
        datetime.now(timezone.utc) - timedelta(days=30, minutes=1)
    ).replace(microsecond=0).isoformat()
    conn = db.get_connection(db_path)
    try:
        conn.execute(
            "UPDATE notifications SET dismissed_at = ? WHERE key = ?",
            (past_30d, "custom_ai_instructions"),
        )
        conn.commit()
    finally:
        conn.close()
    reactivated = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [n["key"] for n in reactivated] == ["custom_ai_instructions"]
    assert reactivated[0]["dismissed_at"] is None

    # Removing override auto-clears notification
    override_file.unlink()
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []


def test_notifications_urgency_ordering_red_before_yellow(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()

    # Activate yellow first, then red, and ensure red is always first
    (prompts_dir / "cover_letter.txt").write_text("Custom cover letter prompt", encoding="utf-8")
    notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    notifications.raise_profile_outdated_notification(db_path)

    # Even if yellow is updated later than red, red must still come first
    conn = db.get_connection(db_path)
    try:
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(microsecond=0).isoformat()
        conn.execute(
            "UPDATE notifications SET updated_at = ? WHERE key = ?",
            (future_iso, "custom_ai_instructions"),
        )
        conn.commit()
    finally:
        conn.close()

    # Call sync + query directly; red must still precede yellow
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [n["urgency"] for n in active] == ["red", "yellow"]
    assert [n["key"] for n in active] == ["profile_outdated", "custom_ai_instructions"]


def test_notifications_routes_400_on_red_dismiss_and_404_on_unknown(tmp_path: Path) -> None:
    client, paths = _make_isolated_app_client(tmp_path)
    notifications.raise_profile_outdated_notification(paths["db_path"])
    (paths["prompts_dir"] / "fit_scoring.txt").write_text("Strict fit.", encoding="utf-8")

    r_list = client.get("/api/notifications")
    assert r_list.status_code == 200
    assert [n["key"] for n in r_list.json()["notifications"]] == [
        "profile_outdated",
        "custom_ai_instructions",
    ]

    r_red = client.post("/api/notifications/profile_outdated/dismiss")
    assert r_red.status_code == 400

    r_missing = client.post("/api/notifications/does_not_exist/dismiss")
    assert r_missing.status_code == 404

    r_yellow = client.post("/api/notifications/custom_ai_instructions/dismiss")
    assert r_yellow.status_code == 200
    assert r_yellow.json() == {"ok": True}

    r_after = client.get("/api/notifications")
    assert [n["key"] for n in r_after.json()["notifications"]] == ["profile_outdated"]


# ---------------------------------------------------------------------------
# 2. quota_tracker.py & TaskRunner hook unit & edge-case tests
# ---------------------------------------------------------------------------


def test_quota_tracker_configured_model_families_filtering(tmp_path: Path) -> None:
    settings_path = tmp_path / "settings.yaml"

    # Missing file -> defaults to ["gemini"]
    assert quota_tracker.get_configured_model_families(settings_path) == ["gemini"]

    # Only Claude/GPT configured across all default-merged model keys -> ["claude_gpt"]
    settings_path.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "default_model": "gpt-5.2",
                    "fit_model": "claude-sonnet-4-5",
                    "tailor_model": "claude-sonnet-4-5",
                    "tailor_fallback_model": "gpt-5.2",
                    "answer_drafting_model": "claude-sonnet-4-5",
                    "custom_site_assist_model": "gpt-5.2",
                },
                "pipeline": {
                    "fit_model": "claude-sonnet-4-5",
                    "tailor_model": "claude-sonnet-4-5",
                    "tailor_fallback_model": "gpt-5.2",
                },
                "answer_drafting": {"model": "claude-sonnet-4-5"},
                "custom_site_assist": {"model": "gpt-5.2"},
            }
        ),
        encoding="utf-8",
    )
    assert quota_tracker.get_configured_model_families(settings_path) == ["claude_gpt"]

    # Only llm.default_model is tracked even when other model keys default to Gemini
    settings_path.write_text(
        yaml.safe_dump({"llm": {"default_model": "claude-opus-4-5"}}),
        encoding="utf-8",
    )
    assert quota_tracker.get_configured_default_model(settings_path) == "claude-opus-4-5"
    assert quota_tracker.get_configured_model_families(settings_path) == ["claude_gpt"]

    # Unknown model only -> falls back to ["gemini"]
    settings_path.write_text(
        yaml.safe_dump({"llm": {"default_model": "custom-local-llama"}}),
        encoding="utf-8",
    )
    assert quota_tracker.get_configured_model_families(settings_path) == ["gemini"]


def test_quota_tracker_json_and_text_fallback_parsing_and_filtering(tmp_path: Path) -> None:
    quota_tracker.clear_cache()
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "default_model": "claude-sonnet-4-5",
                    "fit_model": "claude-sonnet-4-5",
                    "tailor_model": "claude-sonnet-4-5",
                    "tailor_fallback_model": "claude-sonnet-4-5",
                    "answer_drafting_model": "claude-sonnet-4-5",
                    "custom_site_assist_model": "claude-sonnet-4-5",
                },
                "pipeline": {
                    "fit_model": "claude-sonnet-4-5",
                    "tailor_model": "claude-sonnet-4-5",
                    "tailor_fallback_model": "claude-sonnet-4-5",
                },
                "answer_drafting": {"model": "claude-sonnet-4-5"},
                "custom_site_assist": {"model": "claude-sonnet-4-5"},
            }
        ),
        encoding="utf-8",
    )

    # JSON format with both families -> filtered to ONLY claude_gpt
    json_payload = {
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "weekly", "remaining_fraction": 0.4, "reset_time": "2026-12-13T00:00:00Z"},
                        {"window": "5h", "remaining_fraction": 0.9, "reset_time": "2026-12-10T05:00:00Z"},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {"window": "weekly", "remaining_fraction": 1.25, "reset_time": "2026-12-12T00:00:00Z"},
                        {"window": "five_hour", "remaining_fraction": -0.1, "reset_time": None},
                    ],
                },
            ]
        }
    }
    res_json = quota_tracker.refresh_quota(
        settings_path=settings_path,
        runner=lambda cmd: types.SimpleNamespace(returncode=0, stdout=json.dumps(json_payload), stderr=""),
    )
    assert res_json["ok"] is True
    assert res_json["configured_families"] == ["claude_gpt"]
    assert len(res_json["groups"]) == 1
    assert res_json["groups"][0] == {
        "family": "claude_gpt",
        "label": "Claude and GPT models",
        "weekly_pct": 100,
        "weekly_resets": "2026-12-12T00:00:00Z",
        "five_hour_pct": 0,
        "five_hour_resets": None,
    }

    # Tab-separated text inside JSON "response" fallback
    wrapped_text_payload = {
        "response": (
            "Gemini Models\tWeekly Limit Remaining\t50%\t2026-12-13T01:00:00Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t62%\t2026-12-12T01:00:00Z\n"
            "Claude and GPT models\t5-Hour Limit Remaining\t88%\t2026-12-10T04:00:00Z\n"
        )
    }
    res_wrapped = quota_tracker.refresh_quota(
        settings_path=settings_path,
        runner=lambda cmd: types.SimpleNamespace(returncode=0, stdout=json.dumps(wrapped_text_payload), stderr=""),
    )
    assert res_wrapped["ok"] is True
    assert len(res_wrapped["groups"]) == 1
    assert res_wrapped["groups"][0]["weekly_pct"] == 62
    assert res_wrapped["groups"][0]["five_hour_pct"] == 88

    # Raw tab-separated text fallback
    raw_text = (
        "Claude and GPT models\tWeekly Limit Remaining\t41%\t2026-12-12T02:00:00Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t99%\t\n"
    )
    res_raw = quota_tracker.refresh_quota(
        settings_path=settings_path,
        runner=lambda cmd: raw_text,
    )
    assert res_raw["ok"] is True
    assert res_raw["groups"][0]["weekly_pct"] == 41
    assert res_raw["groups"][0]["five_hour_pct"] == 99
    assert res_raw["groups"][0]["five_hour_resets"] is None


def test_quota_tracker_handles_missing_and_failing_agy_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quota_tracker.clear_cache()
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump({"llm": {"default_model": "gemini-4-hydrogen-low"}}), encoding="utf-8")

    # Missing agy executable
    monkeypatch.setattr(ops_utils, "find_agy_executable", lambda: None)
    missing_res = quota_tracker.refresh_quota(settings_path=settings_path)
    assert missing_res["ok"] is False
    assert missing_res["groups"] == []
    assert "not found" in missing_res["error"].lower()

    # Runner raises exception
    def raising_runner(cmd: list[str]) -> Any:
        raise OSError("spawn failed")

    exc_res = quota_tracker.refresh_quota(settings_path=settings_path, runner=raising_runner)
    assert exc_res["ok"] is False
    assert exc_res["groups"] == []
    assert "spawn failed" in exc_res["error"]

    # Non-zero exit code with empty stdout
    fail_res = quota_tracker.refresh_quota(
        settings_path=settings_path,
        runner=lambda cmd: types.SimpleNamespace(returncode=2, stdout="", stderr="auth expired"),
    )
    assert fail_res["ok"] is False
    assert fail_res["error"] == "auth expired"

    # Unparseable output
    bad_out_res = quota_tracker.refresh_quota(
        settings_path=settings_path,
        runner=lambda cmd: types.SimpleNamespace(returncode=0, stdout="not json or tsv", stderr=""),
    )
    assert bad_out_res["ok"] is False
    assert bad_out_res["groups"] == []
    assert bad_out_res["error"]


def test_quota_cache_and_post_refresh_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quota_tracker.clear_cache()
    client, paths = _make_isolated_app_client(tmp_path)

    call_count = 0

    def fake_run(cmd: list[str]) -> Any:
        nonlocal call_count
        call_count += 1
        payload = {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "weekly", "remaining_fraction": 0.5 / call_count, "reset_time": "2026-12-13T00:00:00Z"},
                        {"window": "5h", "remaining_fraction": 0.8, "reset_time": "2026-12-10T05:00:00Z"},
                    ],
                }
            ]
        }
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(ops_utils, "find_agy_executable", lambda: "agy")
    monkeypatch.setattr(quota_tracker, "_default_runner", fake_run)

    # First GET populates cache
    r1 = client.get("/api/ops/quota")
    assert r1.status_code == 200
    assert r1.json()["ok"] is True
    assert r1.json()["groups"][0]["weekly_pct"] == 50
    assert call_count == 1

    # Second GET uses cache (call_count stays 1)
    r2 = client.get("/api/ops/quota")
    assert r2.status_code == 200
    assert r2.json()["groups"][0]["weekly_pct"] == 50
    assert call_count == 1

    # POST /api/ops/quota/refresh forces refresh (call_count becomes 2)
    r3 = client.post("/api/ops/quota/refresh")
    assert r3.status_code == 200
    assert r3.json()["groups"][0]["weekly_pct"] == 25
    assert call_count == 2


def test_task_runner_post_completion_refreshes_quota_and_swallows_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_async_refresh(*args: Any, **kwargs: Any) -> None:
        calls.append("refreshed")
        raise RuntimeError("simulated refresh error")

    monkeypatch.setattr(quota_tracker, "refresh_quota_async", fake_async_refresh)

    class FakeProc:
        pid = 12345

        def __init__(self, rc: int = 0) -> None:
            self.stdout = io.BytesIO(b"output\n")
            self._rc = rc

        def wait(self, timeout: float | None = None) -> int:
            return self._rc

        def poll(self) -> int:
            return self._rc

    runner = TaskRunner(popen_fn=lambda *args, **kwargs: FakeProc(0))
    runner.start("tailor-resumes", ["python", "-c", "pass"])
    status = runner.wait(timeout_sec=5.0)
    assert status["status"] == "completed"
    assert calls == ["refreshed"]


def test_quota_refresh_async_deduplicates_inflight(tmp_path: Path) -> None:
    quota_tracker.clear_cache()
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump({"llm": {"default_model": "gemini-4-hydrogen-low"}}), encoding="utf-8")

    started = threading.Event()
    release = threading.Event()
    runs: list[int] = []

    def slow_runner(cmd: list[str]) -> Any:
        runs.append(1)
        started.set()
        release.wait(timeout=5.0)
        return types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"groups": [{"name": "Gemini Models", "buckets": []}]}),
            stderr="",
        )

    t1 = quota_tracker.refresh_quota_async(settings_path=settings_path, runner=slow_runner)
    assert started.wait(timeout=2.0)
    t2 = quota_tracker.refresh_quota_async(settings_path=settings_path, runner=slow_runner)
    assert t2 is t1
    release.set()
    t1.join(timeout=5.0)
    assert len(runs) == 1


# ---------------------------------------------------------------------------
# 3. DELETE /api/ops/backups/{filename} unit & edge-case tests
# ---------------------------------------------------------------------------


def test_delete_backup_valid_traversal_and_missing(tmp_path: Path) -> None:
    client, paths = _make_isolated_app_client(tmp_path)
    backup_dir = paths["backup_dir"]

    # Create valid .db backup and a sibling file outside backups/
    valid_db = backup_dir / "jobs_20261210_010203.db"
    conn = sqlite3.connect(str(valid_db))
    conn.execute("CREATE TABLE t (id INT)")
    conn.close()

    outside_db = tmp_path / "data" / "jobs.db"
    assert outside_db.is_file()

    # Reject path traversal, subdirs, absolute paths, and non-.db
    bad_targets = [
        "%2E%2E%2Fjobs.db",
        "%2E%2E%5Cjobs.db",
        "subdir%2Fnested.db",
        "%2Fetc%2Fpasswd.db",
        "C%3A%5Ctemp%5Cevil.db",
        "not_a_db.txt",
        "backup.sqlite",
        "%2E",
        "%2E%2E",
        "%20%20%20",
    ]
    for target in bad_targets:
        resp = client.delete(f"/api/ops/backups/{target}")
        assert resp.status_code == 400, f"Expected 400 for {target!r}, got {resp.status_code}"

    # Outside DB must still exist
    assert outside_db.is_file()

    # Missing .db inside backups/ -> 404
    assert client.delete("/api/ops/backups/nonexistent.db").status_code == 404

    # Directory ending in .db -> 404 (not a file)
    (backup_dir / "folder.db").mkdir()
    assert client.delete("/api/ops/backups/folder.db").status_code == 404

    # Valid .db -> 200 and unlinked
    ok_resp = client.delete(f"/api/ops/backups/{valid_db.name}")
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"ok": True, "deleted": valid_db.name}
    assert not valid_db.exists()


def test_delete_all_backups_jailed_and_empty_state(tmp_path: Path) -> None:
    client, paths = _make_isolated_app_client(tmp_path)
    backup_dir = paths["backup_dir"]
    outside_db = tmp_path / "data" / "jobs.db"
    assert outside_db.is_file()

    # Empty state when backup directory has no snapshots yet
    empty_resp = client.delete("/api/ops/backups")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"ok": True, "deleted": [], "deleted_count": 0}

    # Create multiple .db snapshots plus non-.db file and .db directory
    b1 = backup_dir / "jobs_20261210_010000.db"
    b2 = backup_dir / "jobs_20261210_020000.db"
    for b in (b1, b2):
        conn = sqlite3.connect(str(b))
        conn.execute("CREATE TABLE t (id INT)")
        conn.close()

    keep_txt = backup_dir / "notes.txt"
    keep_txt.write_text("keep me", encoding="utf-8")
    keep_dir = backup_dir / "folder.db"
    keep_dir.mkdir()
    nested_dir = backup_dir / "nested"
    nested_dir.mkdir()
    nested_db = nested_dir / "inside.db"
    nested_db.write_bytes(b"sqlite")

    resp = client.delete("/api/ops/backups")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    assert payload["deleted_count"] == 2
    assert sorted(payload["deleted"]) == ["jobs_20261210_010000.db", "jobs_20261210_020000.db"]

    assert not b1.exists()
    assert not b2.exists()
    assert outside_db.is_file()
    assert keep_txt.is_file()
    assert keep_dir.is_dir()
    assert nested_db.is_file()
    assert client.get("/api/ops/backups").json() == {"backups": []}


def test_failed_jobs_notification_singleton_dismiss_reappear_and_autoclear(
    tmp_path: Path,
) -> None:
    client, paths = _make_isolated_app_client(tmp_path)
    db_path = paths["db_path"]

    # Initially zero FAILED jobs -> no notification
    assert client.get("/api/notifications").json()["notifications"] == []

    # Create jobs across normal statuses
    j1, _ = db.upsert_job(
        raw_text="Backend Engineer at Alpha",
        canonical_url="https://boards.greenhouse.io/alpha/jobs/1",
        company="Alpha",
        role="Backend Engineer",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    j2, _ = db.upsert_job(
        raw_text="Platform Engineer at Beta",
        canonical_url="https://boards.greenhouse.io/beta/jobs/2",
        company="Beta",
        role="Platform Engineer",
        status="TAILORED",
        db_path=db_path,
    )
    j3, _ = db.upsert_job(
        raw_text="Data Engineer at Gamma",
        canonical_url="https://boards.greenhouse.io/gamma/jobs/3",
        company="Gamma",
        role="Data Engineer",
        status="READY_FOR_REVIEW",
        db_path=db_path,
    )

    # Automated/pipeline path assigns FAILED -> creates singleton notification
    db.update_job_status(j1, "FAILED", note="compile error", db_path=db_path)
    items = client.get("/api/notifications").json()["notifications"]
    assert len(items) == 1
    assert items[0]["key"] == notifications.FAILED_JOBS_KEY
    assert items[0]["title"] == "1 Failed Job"
    assert items[0]["urgency"] == "red"
    assert items[0]["dismissible"] is True
    assert items[0]["target_tab"] == "jobs"
    assert items[0]["target_filter_status"] == "FAILED"
    assert items[0]["hint"] == "Click to view failed jobs"

    # Additional failures via tailoring + apply paths remain a single notification
    db.update_tailoring_result(j2, status="FAILED", fit_reason="overflow", db_path=db_path)
    db.record_apply_outcome(j3, "FAILED", attempt_error="form timeout", db_path=db_path)
    items = client.get("/api/notifications").json()["notifications"]
    assert len(items) == 1
    assert items[0]["key"] == notifications.FAILED_JOBS_KEY
    assert items[0]["title"] == "3 Failed Jobs"

    # Dismissing hides the notification and passive polls do NOT resurrect it
    dismiss_resp = client.post("/api/notifications/failed_jobs/dismiss")
    assert dismiss_resp.status_code == 200
    assert client.get("/api/notifications").json()["notifications"] == []

    # Updating notes/stage on an already-FAILED job without setting status does NOT resurrect it
    db.update_job_lifecycle(j1, outcome_notes="investigating", db_path=db_path)
    assert client.get("/api/notifications").json()["notifications"] == []

    # Later assigning FAILED to another job (via upsert or manual lifecycle) makes it appear again
    j4, _ = db.upsert_job(
        raw_text="Systems Engineer at Delta",
        canonical_url="https://boards.greenhouse.io/delta/jobs/4",
        company="Delta",
        role="Systems Engineer",
        status="FAILED",
        db_path=db_path,
    )
    items = client.get("/api/notifications").json()["notifications"]
    assert len(items) == 1
    assert items[0]["title"] == "4 Failed Jobs"

    # Fixing/deleting some FAILED jobs keeps alert active while >= 1 remain
    db.update_job_lifecycle(j1, status="SUBMITTED", db_path=db_path)
    db.bulk_update_job_status([j2], "READY_FOR_REVIEW", db_path=db_path)
    db.bulk_delete_jobs([j3], db_path=db_path)
    items = client.get("/api/notifications").json()["notifications"]
    assert len(items) == 1
    assert items[0]["title"] == "1 Failed Job"

    # Fixing the final FAILED job auto-clears the notification
    db.update_job_lifecycle(j4, status="CLOSED_OR_SKIPPED", db_path=db_path)
    assert client.get("/api/notifications").json()["notifications"] == []

    # Edge case: dismiss while active, then clear last FAILED job via bulk/reset -> next FAILED reappears
    db.bulk_update_job_status([j2], "FAILED", db_path=db_path)
    assert len(client.get("/api/notifications").json()["notifications"]) == 1
    assert client.post("/api/notifications/failed_jobs/dismiss").status_code == 200
    assert client.get("/api/notifications").json()["notifications"] == []
    db.reset_unsubmitted_jobs_for_reprocessing(
        db_path=db_path,
        queue_dir=tmp_path / "queue",
        tailored_dir=tmp_path / "tailored_resumes",
        project_root=tmp_path,
        csv_path=tmp_path / "tailored_resumes" / "batch_summary.csv",
    )
    assert client.get("/api/notifications").json()["notifications"] == []
    resp_manual = client.post(f"/api/jobs/{j2}/lifecycle", json={"status": "FAILED"})
    assert resp_manual.status_code == 200
    items_final = client.get("/api/notifications").json()["notifications"]
    assert len(items_final) == 1
    assert items_final[0]["key"] == notifications.FAILED_JOBS_KEY
