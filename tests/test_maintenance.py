from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Optional

import pytest
import yaml

from resume_agent.core import db
from resume_agent.ops import maintenance


class _DummyResponse:
    def __init__(
        self,
        status_code: int = 200,
        *,
        url: str = "",
        text: str = "",
        json_data: Any = None,
    ) -> None:
        self.status_code = status_code
        self.url = url
        self.text = text
        self._json_data = json_data

    def json(self) -> Any:
        if self._json_data is None:
            raise ValueError("No JSON payload")
        return self._json_data


def _write_apply_config(path: Path, screenshot_dir: Path) -> Path:
    cfg = {
        "browser": {
            "channel": "chrome",
            "headless": False,
            "user_data_dir": "data/browser_profile",
            "no_viewport": True,
            "navigation_timeout_ms": 30000,
            "action_timeout_ms": 10000,
        },
        "pacing": {
            "typing_delay_min_ms": 25,
            "typing_delay_max_ms": 85,
            "field_pause_min_ms": 150,
            "field_pause_max_ms": 450,
        },
        "safety": {
            "never_auto_submit": True,
            "block_linkedin_automation": True,
            "screenshot_on_error": True,
            "screenshot_dir": str(screenshot_dir),
        },
        "eligibility_guard": {
            "detect_closed_phrases": [
                "no longer open",
                "position has been filled",
                "no longer accepting applications",
                "this job is closed",
                "job not found",
            ],
            "flag_knockout_phrases": [
                "unable to sponsor",
            ],
        },
    }
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _write_operations_config(
    path: Path,
    *,
    backup_dir: Path,
    digest_dir: Path,
    log_dir: Path,
    ghosted_after_days: int = 30,
    screenshot_retention_days: int = 30,
    digest_retention_days: Optional[int] = None,
) -> Path:
    cfg: dict[str, Any] = {
        "pipeline": {
            "max_tailor_per_run": 12,
            "tailor_timeout_sec": 900,
            "run_stale_check_before_tailor": True,
            "run_answer_drafting": True,
            "lockfile_path": str(path.parent / "pipeline.lock"),
            "digest_dir": str(digest_dir),
        },
        "lifecycle": {
            "stale_review_days": 7,
            "followup_after_days": 10,
            "ghosted_after_days": ghosted_after_days,
        },
        "maintenance": {
            "backup_dir": str(backup_dir),
            "backup_keep_count": 3,
            "log_dir": str(log_dir),
            "log_max_bytes": 2097152,
            "log_backup_count": 5,
            "screenshot_retention_days": screenshot_retention_days,
            "link_check_timeout_sec": 5,
            "link_check_max_workers": 4,
        },
        "scheduler": {
            "task_name": "ResumeAgentDailyPipeline",
            "run_time": "08:00",
            "default_args": "--trigger scheduled",
        },
    }
    if digest_retention_days is not None:
        cfg["maintenance"]["digest_retention_days"] = digest_retention_days
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _insert_job(
    db_file: Path,
    *,
    url: str,
    ats_type: str,
    status: str,
    company: str = "Acme",
    role: str = "Software Engineer",
) -> int:
    jid, _ = db.upsert_job(
        raw_text=f"Company: {company}\nRole: {role}\nURL: {url}",
        canonical_url=url,
        company=company,
        role=role,
        ats_type=ats_type,
        source=f"ats:{ats_type}:acme",
        status=status,
        db_path=db_file,
    )
    return jid


def test_check_stale_open_jobs_closure_and_transient_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "jobs.db"
    apply_cfg = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    ops_cfg = _write_operations_config(
        tmp_path / "operations.yaml",
        backup_dir=tmp_path / "backups",
        digest_dir=tmp_path / "digests",
        log_dir=tmp_path / "logs",
    )

    id_404 = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/404",
        ats_type="greenhouse",
        status="PREFILTER_PASSED",
    )
    id_410 = _insert_job(
        db_file,
        url="https://jobs.lever.co/acme/410-gone",
        ats_type="lever",
        status="TAILORED",
    )
    id_banner = _insert_job(
        db_file,
        url="https://jobs.lever.co/acme/closed-banner",
        ats_type="lever",
        status="READY_FOR_REVIEW",
    )
    id_json_unlisted = _insert_job(
        db_file,
        url="https://api.ashbyhq.com/posting-api/job-board/acme/posting/unlisted",
        ats_type="ashby",
        status="PREFILTER_PASSED",
    )
    id_json_error = _insert_job(
        db_file,
        url="https://boards-api.greenhouse.io/v1/boards/acme/jobs/missing",
        ats_type="greenhouse",
        status="TAILORED",
    )
    id_gh_redirect = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/redirected",
        ats_type="greenhouse",
        status="PREFILTER_PASSED",
    )
    id_429 = _insert_job(
        db_file,
        url="https://jobs.ashbyhq.com/beta/rate-limited",
        ats_type="ashby",
        status="TAILORED",
    )
    id_503 = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/server-err",
        ats_type="greenhouse",
        status="READY_FOR_REVIEW",
    )
    id_timeout = _insert_job(
        db_file,
        url="https://jobs.lever.co/acme/timeout",
        ats_type="lever",
        status="PREFILTER_PASSED",
    )
    id_active = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/active-200",
        ats_type="greenhouse",
        status="READY_FOR_REVIEW",
    )
    id_linkedin = _insert_job(
        db_file,
        url="https://www.linkedin.com/jobs/view/12345",
        ats_type="linkedin_easy_apply",
        status="PREFILTER_PASSED",
    )
    id_workday = _insert_job(
        db_file,
        url="https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/999",
        ats_type="workday",
        status="TAILORED",
    )
    id_custom = _insert_job(
        db_file,
        url="https://careers.acme.example/jobs/1",
        ats_type="custom",
        status="PREFILTER_PASSED",
    )
    # Non-open statuses must not be checked at all.
    _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/submitted-ignore",
        ats_type="greenhouse",
        status="SUBMITTED",
    )

    called_urls: list[str] = []
    call_lock = threading.Lock()

    def fake_get(url: str, **kwargs: Any) -> _DummyResponse:
        assert kwargs.get("impersonate") == "chrome"
        assert kwargs.get("allow_redirects") is True
        with call_lock:
            called_urls.append(url)
        if url.endswith("/404"):
            return _DummyResponse(404, url=url, text="Not Found")
        if url.endswith("/410-gone"):
            return _DummyResponse(410, url=url, text="Gone")
        if url.endswith("/closed-banner"):
            return _DummyResponse(
                200,
                url=url,
                text="<html><body><div class='banner'>Sorry, This Job Is Closed.</div></body></html>",
            )
        if url.endswith("/unlisted"):
            return _DummyResponse(
                200,
                url=url,
                text='{"isListed": false}',
                json_data={"id": "unlisted", "isListed": False},
            )
        if url.endswith("/missing"):
            return _DummyResponse(
                200,
                url=url,
                text='{"status": 404, "error": "Job not found"}',
                json_data={"status": 404, "error": "Job not found"},
            )
        if url.endswith("/redirected"):
            return _DummyResponse(
                200,
                url="https://boards.greenhouse.io/acme?error=true",
                text="<html><body>Greenhouse Board</body></html>",
            )
        if url.endswith("/rate-limited"):
            return _DummyResponse(429, url=url, text="Too Many Requests")
        if url.endswith("/server-err"):
            return _DummyResponse(503, url=url, text="Service Unavailable")
        if url.endswith("/timeout"):
            raise TimeoutError("Read timed out")
        if url.endswith("/active-200"):
            return _DummyResponse(
                200,
                url=url,
                text="<html><body><h1>Software Engineer</h1><script>var msg='job not found';</script><button>Apply</button></body></html>",
            )
        raise AssertionError(f"Unexpected URL checked: {url}")

    def fake_verify_ashby(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        assert ats_type == "ashby"
        if slug == "acme":
            return {
                "ok": True,
                "status_code": 200,
                "company_hint": "Acme",
                "job_count": 1,
                "sample_jobs": [
                    {
                        "job_id": "other-active",
                        "canonical_url": "https://jobs.ashbyhq.com/acme/other-active",
                    }
                ],
                "error": None,
            }
        return {
            "ok": False,
            "status_code": 429,
            "company_hint": None,
            "job_count": 0,
            "sample_jobs": [],
            "error": "HTTP 429",
        }

    monkeypatch.setattr(maintenance.requests, "get", fake_get)
    monkeypatch.setattr(maintenance.ats_classifier, "verify_ats_board", fake_verify_ashby)

    summary = maintenance.check_stale_open_jobs(
        db_path=db_file,
        operations_path=ops_cfg,
        apply_config_path=apply_cfg,
    )

    expected_closed = [id_404, id_410, id_banner, id_json_unlisted, id_json_error, id_gh_redirect]
    assert summary["checked"] == 10
    assert summary["closed"] == len(expected_closed)
    assert summary["closed_ids"] == expected_closed
    assert summary["active"] == 1
    assert summary["inconclusive"] == 3
    assert summary["skipped_unsupported"] == 3

    # Verify LinkedIn, Workday, Custom, and SUBMITTED jobs triggered zero HTTP requests.
    assert not any("linkedin.com" in u for u in called_urls)
    assert not any("myworkdayjobs.com" in u for u in called_urls)
    assert not any("careers.acme.example" in u for u in called_urls)
    assert not any("submitted-ignore" in u for u in called_urls)

    # Verify DB statuses and job_events audit rows.
    for jid in expected_closed:
        job = db.get_job(jid, db_path=db_file)
        assert job is not None
        assert job["status"] == "CLOSED_OR_SKIPPED"
        events = db.fetch_job_events(jid, db_path=db_file)
        assert events[-1]["new_status"] == "CLOSED_OR_SKIPPED"
        assert events[-1]["note"] == "auto_stale_check"

    assert db.get_job(id_429, db_path=db_file)["status"] == "TAILORED"
    assert db.get_job(id_503, db_path=db_file)["status"] == "READY_FOR_REVIEW"
    assert db.get_job(id_timeout, db_path=db_file)["status"] == "PREFILTER_PASSED"
    assert db.get_job(id_active, db_path=db_file)["status"] == "READY_FOR_REVIEW"
    assert db.get_job(id_linkedin, db_path=db_file)["status"] == "PREFILTER_PASSED"
    assert db.get_job(id_workday, db_path=db_file)["status"] == "TAILORED"
    assert db.get_job(id_custom, db_path=db_file)["status"] == "PREFILTER_PASSED"


def test_load_closed_phrases_none_resolves_default_apply_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_settings = tmp_path / "missing_settings.yaml"
    missing_apply = tmp_path / "missing_apply.yaml"
    monkeypatch.setattr(maintenance.config_loader, "get_default_settings_path", lambda: missing_settings)
    monkeypatch.setattr(maintenance.config_loader, "get_default_apply_path", lambda: missing_apply)
    phrases_default = maintenance._load_closed_phrases(None)
    assert phrases_default == [p.lower() for p in maintenance._DEFAULT_CLOSED_PHRASES]

    custom_apply = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    monkeypatch.setattr(maintenance.config_loader, "get_default_apply_path", lambda: custom_apply)
    phrases_cfg = maintenance._load_closed_phrases(None)
    assert "no longer open" in phrases_cfg


def test_dry_run_safety_missing_and_existing_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing_db = tmp_path / "does_not_exist.db"
    apply_cfg = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    ops_cfg = _write_operations_config(
        tmp_path / "operations.yaml",
        backup_dir=tmp_path / "backups",
        digest_dir=tmp_path / "digests",
        log_dir=tmp_path / "logs",
    )

    exit_code = maintenance.main(
        [
            "--dry-run",
            "--db-path",
            str(missing_db),
            "--operations-path",
            str(ops_cfg),
            "--apply-config-path",
            str(apply_cfg),
        ]
    )
    assert exit_code == 0
    assert not missing_db.exists()
    assert not (tmp_path / "backups").exists()
    assert not (tmp_path / "logs").exists()
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["dry_run"] is True
    assert parsed["links"]["checked"] == 0
    assert parsed["ghosted"]["count"] == 0
    assert parsed["backup"]["db_exists"] is False

    # Existing DB with a 404 job and a stale screenshot must remain completely unmutated in dry-run.
    existing_db = tmp_path / "existing.db"
    jid = _insert_job(
        existing_db,
        url="https://boards.greenhouse.io/acme/jobs/dead",
        ats_type="greenhouse",
        status="PREFILTER_PASSED",
    )
    ss_dir = tmp_path / "screenshots"
    ss_dir.mkdir(parents=True, exist_ok=True)
    old_png = ss_dir / "old_err.png"
    old_png.write_bytes(b"png")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).timestamp()
    os.utime(old_png, (old_ts, old_ts))

    monkeypatch.setattr(
        maintenance.requests,
        "get",
        lambda url, **kwargs: _DummyResponse(404, url=url, text="Not found"),
    )

    exit_code2 = maintenance.main(
        [
            "--dry-run",
            "--db-path",
            str(existing_db),
            "--operations-path",
            str(ops_cfg),
            "--apply-config-path",
            str(apply_cfg),
        ]
    )
    assert exit_code2 == 0
    parsed2 = json.loads(capsys.readouterr().out)
    assert parsed2["links"]["closed_ids"] == [jid]
    assert parsed2["cleanup"]["screenshots_removed"] == 1
    assert parsed2["backup"]["backup_path"] is None
    assert parsed2["backup"]["integrity_ok"] is True

    # Confirm DB row, backup dir, and old screenshot were NOT mutated.
    assert db.get_job(jid, db_path=existing_db)["status"] == "PREFILTER_PASSED"
    events_after = db.fetch_job_events(jid, db_path=existing_db)
    assert len(events_after) == 1
    assert all(ev["note"] != "auto_stale_check" for ev in events_after)
    assert old_png.exists()
    assert not (tmp_path / "backups").exists()


def test_auto_ghosting_and_backup_integrity(tmp_path: Path) -> None:
    db_file = tmp_path / "jobs.db"
    apply_cfg = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    backup_dir = tmp_path / "backups"
    ops_cfg = _write_operations_config(
        tmp_path / "operations.yaml",
        backup_dir=backup_dir,
        digest_dir=tmp_path / "digests",
        log_dir=tmp_path / "logs",
        ghosted_after_days=30,
    )

    stale_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        status="SUBMITTED",
    )
    fresh_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/2",
        ats_type="greenhouse",
        status="SUBMITTED",
    )

    old_iso = (datetime.now(timezone.utc) - timedelta(days=45)).replace(microsecond=0).isoformat()
    recent_iso = (datetime.now(timezone.utc) - timedelta(days=5)).replace(microsecond=0).isoformat()
    conn = sqlite3.connect(str(db_file))
    try:
        with conn:
            conn.execute(
                "UPDATE jobs SET applied_at = ?, updated_at = ?, created_at = ? WHERE id = ?",
                (old_iso, old_iso, old_iso, stale_id),
            )
            conn.execute(
                "UPDATE job_events SET created_at = ? WHERE job_db_id = ?",
                (old_iso, stale_id),
            )
            conn.execute(
                "UPDATE jobs SET applied_at = ?, updated_at = ?, created_at = ? WHERE id = ?",
                (recent_iso, recent_iso, recent_iso, fresh_id),
            )
    finally:
        conn.close()

    res = maintenance.run_maintenance(
        mark_ghosted=True,
        backup=True,
        db_path=db_file,
        operations_path=ops_cfg,
        apply_config_path=apply_cfg,
    )

    assert res["ghosted"]["count"] == 1
    assert res["ghosted"]["job_ids"] == [stale_id]
    assert db.get_job(stale_id, db_path=db_file)["status"] == "GHOSTED"
    assert db.get_job(fresh_id, db_path=db_file)["status"] == "SUBMITTED"

    assert res["backup"]["db_exists"] is True
    assert res["backup"]["integrity_ok"] is True
    backup_path = Path(res["backup"]["backup_path"])
    assert backup_path.exists()

    b_conn = sqlite3.connect(str(backup_path))
    try:
        row = b_conn.execute("SELECT status FROM jobs WHERE id = ?", (stale_id,)).fetchone()
        assert row is not None and row[0] == "GHOSTED"
    finally:
        b_conn.close()


def test_cleanup_artifacts_retention(tmp_path: Path) -> None:
    ss_dir = tmp_path / "screenshots"
    ss_dir.mkdir(parents=True)
    digest_dir = tmp_path / "digests"
    digest_dir.mkdir(parents=True)

    old_png = ss_dir / "old_fail.png"
    new_png = ss_dir / "new_fail.png"
    keep_txt = ss_dir / "notes.txt"
    old_png.write_bytes(b"old")
    new_png.write_bytes(b"new")
    keep_txt.write_text("keep", encoding="utf-8")

    old_md = digest_dir / "2026-01-01.md"
    new_md = digest_dir / "2026-11-25.md"
    old_md.write_text("# old", encoding="utf-8")
    new_md.write_text("# new", encoding="utf-8")

    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(days=40)).timestamp()
    recent_ts = (now - timedelta(days=3)).timestamp()
    os.utime(old_png, (old_ts, old_ts))
    os.utime(keep_txt, (old_ts, old_ts))
    os.utime(new_png, (recent_ts, recent_ts))
    os.utime(old_md, (old_ts, old_ts))
    os.utime(new_md, (recent_ts, recent_ts))

    # Without digest_retention_days, digests are preserved.
    res_no_digest = maintenance.cleanup_artifacts(
        screenshot_dir=ss_dir,
        screenshot_retention_days=30,
        digest_dir=digest_dir,
        digest_retention_days=None,
        dry_run=False,
    )
    assert res_no_digest["screenshots_checked"] == 2
    assert res_no_digest["screenshots_removed"] == 1
    assert not old_png.exists()
    assert new_png.exists()
    assert keep_txt.exists()
    assert old_md.exists()
    assert new_md.exists()

    # With digest_retention_days configured, expired digests are removed.
    res_with_digest = maintenance.cleanup_artifacts(
        screenshot_dir=ss_dir,
        screenshot_retention_days=30,
        digest_dir=digest_dir,
        digest_retention_days=14,
        dry_run=False,
    )
    assert res_with_digest["digests_checked"] == 2
    assert res_with_digest["digests_removed"] == 1
    assert not old_md.exists()
    assert new_md.exists()


def test_ashby_stale_check_batches_per_slug_and_form_prevents_false_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from resume_agent.apply import browser

    db_file = tmp_path / "ashby_batch.db"
    apply_cfg = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    ops_cfg = _write_operations_config(
        tmp_path / "operations.yaml",
        backup_dir=tmp_path / "backups",
        digest_dir=tmp_path / "digests",
        log_dir=tmp_path / "logs",
    )

    # Insert 4+ Ashby jobs on same board slug "acme"
    active_ids = []
    for idx in range(1, 6):
        jid, _ = db.upsert_job(
            raw_text=f"Ashby job {idx}",
            canonical_url=f"https://jobs.ashbyhq.com/acme/job-{idx}",
            ats_type="ashby",
            job_id=f"job-{idx}",
            status="PREFILTER_PASSED",
            db_path=db_file,
        )
        active_ids.append(jid)
    closed_jid, _ = db.upsert_job(
        raw_text="Ashby closed job",
        canonical_url="https://jobs.ashbyhq.com/acme/job-gone",
        ats_type="ashby",
        job_id="job-gone",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )

    verify_calls: list[tuple[str, str, str]] = []

    def fake_verify(ats_type: str, slug: str, region: str = "global", timeout: int = 15):
        verify_calls.append((ats_type, slug, region))
        return {
            "ok": True,
            "status_code": 200,
            "company_hint": "Acme",
            "job_count": 5,
            "sample_jobs": [
                {"job_id": f"job-{i}", "canonical_url": f"https://jobs.ashbyhq.com/acme/job-{i}"}
                for i in range(1, 6)
            ],
            "error": None,
        }

    monkeypatch.setattr(maintenance.ats_classifier, "verify_ats_board", fake_verify)
    summary = maintenance.check_stale_open_jobs(
        db_path=db_file,
        operations_path=ops_cfg,
        apply_config_path=apply_cfg,
    )
    assert len(verify_calls) == 1
    assert summary["active"] == 5
    assert summary["closed"] == 1
    assert summary["closed_ids"] == [closed_jid]

    # _classify_response must NOT mark HTTP 200 HTML with <form><input> as closed on phrase match
    resp_with_form = _DummyResponse(
        200,
        url="https://jobs.lever.co/acme/123",
        text="<html><body><p>Note: this job is closed soon.</p><form><input name='email'/></form></body></html>",
    )
    assert maintenance._classify_response("lever", resp_with_form, ["this job is closed"]) == "active"

    # browser.detect_page_signals must NOT mark is_closed=True when form input is present
    class _FakeLocator:
        def inner_text(self) -> str:
            return "Sorry, this job is closed."

    class _FakePage:
        def locator(self, _sel: str) -> _FakeLocator:
            return _FakeLocator()

        def evaluate(self, _js: str) -> bool:
            return True

    signals = browser.detect_page_signals(_FakePage(), {"detect_closed_phrases": ["this job is closed"]})
    assert signals["is_closed"] is False
    assert signals["closed_matches"] == []


def test_prune_rejected_raw_text_dry_run_and_live(tmp_path: Path) -> None:
    missing_db = tmp_path / "missing.db"
    assert db.prune_rejected_raw_text(db_path=missing_db, dry_run=True) == 0
    assert not missing_db.exists()

    db_file = tmp_path / "jobs.db"
    apply_cfg = _write_apply_config(tmp_path / "apply.yaml", tmp_path / "screenshots")
    ops_cfg = _write_operations_config(
        tmp_path / "operations.yaml",
        backup_dir=tmp_path / "backups",
        digest_dir=tmp_path / "digests",
        log_dir=tmp_path / "logs",
    )

    rej_rules_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/rej1",
        ats_type="greenhouse",
        status="REJECTED_RULES",
    )
    future_rej_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/rej2",
        ats_type="greenhouse",
        status="PREFILTER_PASSED",
    )
    # Transitioning via update_job_status must NOT auto-delete raw_text.
    db.update_job_status(future_rej_id, "REJECTED_LLM", db_path=db_file)
    assert db.get_job(future_rej_id, db_path=db_file)["raw_text"] != ""

    already_empty_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/rej3",
        ats_type="greenhouse",
        status="REJECTED_RULES",
    )
    conn = sqlite3.connect(str(db_file))
    try:
        with conn:
            conn.execute("UPDATE jobs SET raw_text = '' WHERE id = ?", (already_empty_id,))
    finally:
        conn.close()

    active_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/active1",
        ats_type="greenhouse",
        status="TAILORED",
    )
    submitted_id = _insert_job(
        db_file,
        url="https://boards.greenhouse.io/acme/jobs/sub1",
        ats_type="greenhouse",
        status="SUBMITTED",
    )

    dry_summary = maintenance.run_maintenance(
        cleanup=True,
        dry_run=True,
        db_path=db_file,
        operations_path=ops_cfg,
        apply_config_path=apply_cfg,
    )
    assert dry_summary["pruned_rejected_text"] == 2
    assert db.get_job(rej_rules_id, db_path=db_file)["raw_text"] != ""
    assert db.get_job(future_rej_id, db_path=db_file)["raw_text"] != ""

    live_summary = maintenance.run_maintenance(
        cleanup=True,
        dry_run=False,
        db_path=db_file,
        operations_path=ops_cfg,
        apply_config_path=apply_cfg,
    )
    assert live_summary["pruned_rejected_text"] == 2
    assert db.get_job(rej_rules_id, db_path=db_file)["raw_text"] == ""
    assert db.get_job(future_rej_id, db_path=db_file)["raw_text"] == ""
    assert db.get_job(already_empty_id, db_path=db_file)["raw_text"] == ""
    assert db.get_job(active_id, db_path=db_file)["raw_text"] != ""
    assert db.get_job(submitted_id, db_path=db_file)["raw_text"] != ""

    assert db.prune_rejected_raw_text(db_path=db_file, dry_run=False) == 0
