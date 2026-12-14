from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import shutil
import sqlite3
import types
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import db
from resume_agent.ops import dashboard, notifications, quota_tracker
from resume_agent.ops.task_runner import TaskRunner


def _setup_workspace(tmp_path: Path) -> dict[str, Path]:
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

    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    for name in ("profile", "filters", "sources", "settings"):
        shutil.copy2(
            PROJECT_ROOT / "templates" / "config" / f"{name}.example.yaml",
            cfg_dir / f"{name}.yaml",
        )
    (user_dir / "jobs.txt").write_text("", encoding="utf-8")

    settings_data = yaml.safe_load((cfg_dir / "settings.yaml").read_text(encoding="utf-8"))
    settings_data["pipeline"]["lockfile_path"] = str(tmp_path / "data" / "pipeline.lock")
    settings_data["pipeline"]["digest_dir"] = str(digest_dir)
    settings_data["maintenance"]["backup_dir"] = str(backup_dir)
    (cfg_dir / "settings.yaml").write_text(
        yaml.safe_dump(settings_data, sort_keys=False),
        encoding="utf-8",
    )

    db.init_db(db_path)
    return {
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "queue_dir": queue_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "prompts_dir": prompts_dir,
        "user_dir": user_dir,
        "settings_path": cfg_dir / "settings.yaml",
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "bank_dir": bank_dir,
    }


def _make_client(ws: dict[str, Path]) -> TestClient:
    app = dashboard.create_app(
        db_path=ws["db_path"],
        settings_path=ws["settings_path"],
        profile_path=ws["profile_path"],
        filters_path=ws["filters_path"],
        sources_path=ws["sources_path"],
        resume_bank_dir=ws["bank_dir"],
        tailored_dir=ws["tailored_dir"],
        queue_dir=ws["queue_dir"],
        csv_path=ws["csv_path"],
        digest_dir=ws["digest_dir"],
        backup_dir=ws["backup_dir"],
        prompts_dir=ws["prompts_dir"],
        jobs_file=ws["user_dir"] / "jobs.txt",
        project_root=ws["db_path"].parent.parent,
    )
    return TestClient(app)


def test_notifications_lifecycle_and_snooze(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "jobs.db"
    prompts_dir = tmp_path / "data" / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)

    # Lazy table creation on fresh DB (without calling db.init_db)
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # Non-allowlisted or empty override files do not trigger custom_ai_instructions
    (prompts_dir / "fit_scoring.txt").write_text("   \n", encoding="utf-8")
    (prompts_dir / "unknown_key.txt").write_text("custom", encoding="utf-8")
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []

    # Valid non-empty override activates yellow notification
    (prompts_dir / "fit_scoring.txt").write_text("Score strictly.", encoding="utf-8")
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert len(active) == 1
    assert active[0]["key"] == "custom_ai_instructions"
    assert active[0]["urgency"] == "yellow"
    assert active[0]["dismissible"] is True
    assert active[0]["target_tab"] == "settings"
    assert active[0]["target_subtab"] == "ai-prompts"

    # Raise red profile_outdated notification -> ordered before yellow
    notifications.raise_profile_outdated_notification(db_path)
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [item["key"] for item in active] == ["profile_outdated", "custom_ai_instructions"]
    assert active[0]["urgency"] == "red"
    assert active[0]["dismissible"] is False
    assert active[0]["target_tab"] == "jobs"

    # Cannot dismiss non-dismissible notification
    with pytest.raises(ValueError):
        notifications.dismiss_notification(db_path, "profile_outdated")

    # Unknown notification raises KeyError
    with pytest.raises(KeyError):
        notifications.dismiss_notification(db_path, "does_not_exist")

    # Dismissing yellow notification snoozes it for 30 days
    dismissed = notifications.dismiss_notification(db_path, "custom_ai_instructions")
    assert dismissed["active"] is False
    assert dismissed["dismissed_at"] is not None
    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [item["key"] for item in active] == ["profile_outdated"]

    # Backdate dismissed_at to 31 days ago -> monthly re-notify activates it again
    old_ts = (datetime.now(timezone.utc) - timedelta(days=31)).replace(microsecond=0).isoformat()
    conn = db.get_connection(db_path)
    try:
        conn.execute(
            "UPDATE notifications SET dismissed_at = ? WHERE key = ?",
            (old_ts, "custom_ai_instructions"),
        )
        conn.commit()
    finally:
        conn.close()

    active = notifications.get_active_notifications(db_path, prompts_dir=prompts_dir)
    assert [item["key"] for item in active] == ["profile_outdated", "custom_ai_instructions"]

    # Clearing profile_outdated & removing override file clears both
    assert notifications.clear_notification(db_path, "profile_outdated") is True
    (prompts_dir / "fit_scoring.txt").unlink()
    assert notifications.get_active_notifications(db_path, prompts_dir=prompts_dir) == []


def test_quota_tracker_filtering_json_and_text_fallback(tmp_path: Path) -> None:
    quota_tracker.clear_cache()
    ws = _setup_workspace(tmp_path)

    # Default settings.yaml only configures Gemini models
    assert quota_tracker.get_configured_model_families(ws["settings_path"]) == ["gemini"]

    sample_json = {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "window": "weekly",
                                "name": "Weekly Limit Remaining",
                                "remaining_fraction": 0.13,
                                "reset_time": "2026-12-13T02:09:26Z",
                            },
                            {
                                "window": "5h",
                                "name": "Five Hour Limit Remaining",
                                "remaining_fraction": 0.95,
                                "reset_time": "2026-12-10T03:48:54Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "window": "weekly",
                                "name": "Weekly Limit Remaining",
                                "remaining_fraction": 0.74,
                                "reset_time": "2026-12-12T17:36:08Z",
                            },
                            {
                                "window": "5h",
                                "name": "Five Hour Limit Remaining",
                                "remaining_fraction": 1,
                            },
                        ],
                    },
                ]
            },
        },
    }

    calls: list[list[str]] = []

    def fake_json_runner(cmd: list[str]) -> Any:
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(sample_json), stderr="")

    res = quota_tracker.get_quota(
        force_refresh=True,
        settings_path=ws["settings_path"],
        runner=fake_json_runner,
    )
    assert res["ok"] is True
    assert res["configured_families"] == ["gemini"]
    assert len(res["groups"]) == 1
    assert res["groups"][0] == {
        "family": "gemini",
        "label": "Gemini Models",
        "weekly_pct": 13,
        "weekly_resets": "2026-12-13T02:09:26Z",
        "five_hour_pct": 95,
        "five_hour_resets": "2026-12-10T03:48:54Z",
    }
    assert len(calls) == 1

    # Subsequent get_quota without force_refresh uses cache
    cached = quota_tracker.get_quota(settings_path=ws["settings_path"], runner=fake_json_runner)
    assert cached["groups"] == res["groups"]
    assert len(calls) == 1

    # Adding tailor_fallback_model alone does not change tracked family (only llm.default_model is tracked)
    settings_data = yaml.safe_load(ws["settings_path"].read_text(encoding="utf-8"))
    settings_data["llm"]["tailor_fallback_model"] = "claude-opus-4-5"
    ws["settings_path"].write_text(yaml.safe_dump(settings_data, sort_keys=False), encoding="utf-8")
    assert quota_tracker.get_configured_model_families(ws["settings_path"]) == ["gemini"]

    # Switching llm.default_model to Claude -> claude_gpt family returned via text fallback
    settings_data["llm"]["default_model"] = "claude-opus-4-5"
    ws["settings_path"].write_text(yaml.safe_dump(settings_data, sort_keys=False), encoding="utf-8")

    text_output = (
        "Gemini Models\tWeekly Limit Remaining\t13%\t2026-12-13T02:09:26Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t95%\t2026-12-10T03:48:54Z\n"
        "Claude and GPT models\tWeekly Limit Remaining\t74%\t2026-12-12T17:36:08Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t100%\t\n"
    )

    def fake_text_runner(cmd: list[str]) -> Any:
        return types.SimpleNamespace(returncode=0, stdout=text_output, stderr="")

    res2 = quota_tracker.refresh_quota(settings_path=ws["settings_path"], runner=fake_text_runner)
    assert res2["ok"] is True
    assert res2["default_model"] == "claude-opus-4-5"
    assert res2["configured_families"] == ["claude_gpt"]
    assert len(res2["groups"]) == 1
    assert res2["groups"][0]["family"] == "claude_gpt"
    assert res2["groups"][0]["weekly_pct"] == 74
    assert res2["groups"][0]["five_hour_pct"] == 100
    assert res2["groups"][0]["five_hour_resets"] is None


def test_task_runner_triggers_quota_refresh_on_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    triggered: list[bool] = []
    monkeypatch.setattr(
        quota_tracker,
        "refresh_quota_async",
        lambda *args, **kwargs: triggered.append(True),
    )

    class FakeProc:
        pid = 99999

        def __init__(self) -> None:
            self.stdout = io.BytesIO(b"hello\n")

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    runner = TaskRunner(popen_fn=lambda *args, **kwargs: FakeProc())
    runner.start("run-agent", ["python", "-V"])
    status = runner.wait(timeout_sec=5.0)
    assert status["status"] == "completed"
    assert triggered == [True]


def test_routes_notifications_quota_and_backup_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quota_tracker.clear_cache()
    ws = _setup_workspace(tmp_path)
    client = _make_client(ws)

    # Notifications endpoints
    notifications.raise_profile_outdated_notification(ws["db_path"])
    (ws["prompts_dir"] / "cover_letter.txt").write_text("Custom cover letter", encoding="utf-8")

    resp = client.get("/api/notifications")
    assert resp.status_code == 200
    items = resp.json()["notifications"]
    assert [item["key"] for item in items] == ["profile_outdated", "custom_ai_instructions"]

    # Non-dismissible -> 400
    r_bad = client.post("/api/notifications/profile_outdated/dismiss")
    assert r_bad.status_code == 400

    # Unknown -> 404
    r_missing = client.post("/api/notifications/nonexistent/dismiss")
    assert r_missing.status_code == 404

    # Dismissible -> 200
    r_ok = client.post("/api/notifications/custom_ai_instructions/dismiss")
    assert r_ok.status_code == 200
    assert r_ok.json() == {"ok": True}

    # Quota endpoints
    sample_quota = {
        "ok": True,
        "updated_at": "2026-12-10T00:00:00+00:00",
        "configured_families": ["gemini"],
        "groups": [
            {
                "family": "gemini",
                "label": "Gemini Models",
                "weekly_pct": 12,
                "weekly_resets": "2026-12-13T02:09:26Z",
                "five_hour_pct": 95,
                "five_hour_resets": "2026-12-10T03:48:54Z",
            }
        ],
        "error": None,
    }
    monkeypatch.setattr(quota_tracker, "get_quota", lambda **kwargs: dict(sample_quota, forced=kwargs.get("force_refresh")))
    monkeypatch.setattr(quota_tracker, "refresh_quota", lambda **kwargs: dict(sample_quota, refreshed=True))

    q1 = client.get("/api/ops/quota")
    assert q1.status_code == 200
    assert q1.json()["forced"] is False

    q2 = client.get("/api/ops/quota?refresh=1")
    assert q2.status_code == 200
    assert q2.json()["forced"] is True

    q3 = client.post("/api/ops/quota/refresh")
    assert q3.status_code == 200
    assert q3.json()["refreshed"] is True

    # Backup deletion endpoints
    valid_backup = ws["backup_dir"] / "jobs_20261210_000000.db"
    conn = sqlite3.connect(str(valid_backup))
    conn.execute("CREATE TABLE t (x INT)")
    conn.close()

    # Path traversal / invalid extension / subdir -> 400
    assert client.delete("/api/ops/backups/%2E%2E%5Cevil.db").status_code == 400
    assert client.delete("/api/ops/backups/sub%2Fa.db").status_code == 400
    assert client.delete("/api/ops/backups/notes.txt").status_code == 400

    # Missing file -> 404
    assert client.delete("/api/ops/backups/missing.db").status_code == 404

    # Valid delete -> 200 and file removed
    del_resp = client.delete(f"/api/ops/backups/{valid_backup.name}")
    assert del_resp.status_code == 200
    assert del_resp.json() == {"ok": True, "deleted": valid_backup.name}
    assert not valid_backup.exists()
