"""Automated tests for Phase 5 daily_pipeline.py, discover.py override merge, and setup_scheduler.py."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from resume_agent.core import config_loader
from resume_agent.ops import daily_pipeline
from resume_agent.core import db
from resume_agent.discovery import discover
from resume_agent.core import ops_utils
from resume_agent.discovery import prep_queue
from resume_agent.ops import setup_scheduler


def _write_filters(
    path: Path,
    *,
    blocked_companies: list[str] | None = None,
    preferred_companies: list[str] | None = None,
) -> Path:
    blocked = blocked_companies if blocked_companies is not None else []
    preferred = preferred_companies if preferred_companies is not None else ["PrefYamlCo"]
    path.write_text(
        f"""
active_profile: "default"
profiles:
  default:
    target_role_summary: "Early-career ML Engineer roles."
    title_include: ["ml engineer", "ai engineer"]
    title_exclude: ["director"]
    keywords_any: ["python", "pytorch"]
    min_keyword_matches: 1
    keywords_exclude: []
    max_years_experience: 5
    allowed_locations: ["Toronto", "Remote"]
    blocked_companies: {blocked!r}
    preferred_companies: {preferred!r}
    min_llm_fit_score: 7
    custom_llm_notes: "Prioritize Python."
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_sources(path: Path) -> Path:
    path.write_text(
        """
settings:
  request_timeout_sec: 10
  ats_delay_sec: 0
  resolve_aggregator_redirects: false
  max_job_age_days: 30

ats_boards:
  - company: "BlockedCo"
    ats: "greenhouse"
    slug: "blockedco"
    enabled: true
  - company: "AllowedCo"
    ats: "greenhouse"
    slug: "allowedco"
    enabled: true

jobspy_searches:
  enabled: false
  delay_between_queries_sec: 0
  queries: []
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_operations(
    path: Path,
    tmp_path: Path,
    *,
    max_tailor: int = 2,
    answer_drafting_enabled: bool = True,
) -> Path:
    lock_path = (tmp_path / "pipeline.lock").as_posix()
    digest_dir = (tmp_path / "digests").as_posix()
    backup_dir = (tmp_path / "backups").as_posix()
    log_dir = (tmp_path / "logs").as_posix()
    enabled_str = "true" if answer_drafting_enabled else "false"
    path.write_text(
        f"""
pipeline:
  max_tailor_per_run: {max_tailor}
  tailor_timeout_sec: 120
  run_stale_check_before_tailor: true
  run_answer_drafting: true
  lockfile_path: "{lock_path}"
  digest_dir: "{digest_dir}"

answer_drafting:
  enabled: {enabled_str}

lifecycle:
  stale_review_days: 7
  followup_after_days: 10
  ghosted_after_days: 30

maintenance:
  backup_dir: "{backup_dir}"
  backup_keep_count: 5
  log_dir: "{log_dir}"
  log_max_bytes: 1048576
  log_backup_count: 2
  screenshot_retention_days: 30
  link_check_timeout_sec: 5
  link_check_max_workers: 2

scheduler:
  task_name: "ResumeAgentDailyPipelineTest"
  run_time: "07:45"
  default_args: "--trigger scheduled"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return path


def _write_apply_and_profile(tmp_path: Path) -> tuple[Path, Path]:
    apply_path = tmp_path / "apply.yaml"
    apply_path.write_text("{}\n", encoding="utf-8")
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        """
personal:
  full_name: "Test User"
  email: "test@example.com"
  phone: "555-0100"
  city: "Toronto"
  province_state: "ON"
  country: "Canada"
  postal_code: "90210"
links:
  github: ""
  linkedin: ""
  portfolio_url: ""
education:
  - institution: "Test University"
    degree: "BSc"
    field: "CS"
    graduation_date: "2024-05"
    location: "Toronto"
work_authorization:
  authorized_countries: ["Canada"]
  requires_sponsorship_by_country:
    Canada: false
  willing_to_relocate: true
  preferred_work_modes: ["Remote"]
preferences:
  target_salary_min: 100000
  earliest_start_date: "Immediately"
  notice_period: "2 weeks"
eeo_defaults:
  gender: "Decline"
  race_ethnicity: "Decline"
  veteran_status: "Decline"
  disability_status: "Decline"
standard_answers:
  work_authorization: "Authorized to work in Canada."
never_auto_fill: ["salary"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return apply_path, profile_path


def _insert_job(
    db_path: Path,
    *,
    company: str,
    role: str,
    url_suffix: str,
    status: str = "PREFILTER_PASSED",
    posted_at: str | None = None,
    location: str = "Toronto, ON",
    ats_type: str = "greenhouse",
) -> int:
    jid, _ = db.upsert_job(
        raw_text=f"Company: {company}\nRole: {role}\nPython PyTorch\n{location}",
        canonical_url=f"https://boards.greenhouse.io/{company.lower()}/jobs/{url_suffix}",
        company=company,
        role=role,
        ats_type=ats_type,
        source=f"ats:greenhouse:{company.lower()}",
        status=status,
        location=location,
        posted_at=posted_at,
        db_path=db_path,
    )
    return jid


def test_lock_contention_exits_nonzero_and_releases_on_completion(tmp_path: Path, capsys):
    db_path = tmp_path / "jobs.db"
    filters_path = _write_filters(tmp_path / "filters.yaml")
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)

    lock_file = tmp_path / "pipeline.lock"
    lock_file.write_text(
        json.dumps({"pid": os.getpid(), "started_at": "2026-11-26T00:00:00+00:00"}),
        encoding="utf-8",
    )

    rc = daily_pipeline.main(
        [
            "--db-path",
            str(db_path),
            "--operations-path",
            str(ops_path),
            "--sources-path",
            str(sources_path),
            "--filters-path",
            str(filters_path),
            "--apply-config-path",
            str(apply_path),
            "--profile-path",
            str(profile_path),
            "--dry-run",
        ]
    )
    assert rc != 0
    captured = capsys.readouterr()
    assert "already running" in captured.err.lower()
    assert lock_file.exists()

    # Remove active lock and verify a real dry-run acquires and cleanly releases it
    lock_file.unlink()
    with (
        patch.object(discover, "run_discovery", return_value={"inserted": 0, "prefilter_passed": 0}),
        patch("resume_agent.ops.maintenance.check_stale_open_jobs", return_value={"checked": 0, "closed": 0, "closed_ids": []}),
    ):
        rc2 = daily_pipeline.main(
            [
                "--db-path",
                str(db_path),
                "--operations-path",
                str(ops_path),
                "--sources-path",
                str(sources_path),
                "--filters-path",
                str(filters_path),
                "--apply-config-path",
                str(apply_path),
                "--profile-path",
                str(profile_path),
                "--dry-run",
            ]
        )
    assert rc2 == 0
    assert not lock_file.exists()


def test_daily_pipeline_end_to_end_cap_ordering_backup_and_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("RESUME_AGENT_USER_DIR", str(tmp_path))
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    filters_path = _write_filters(
        tmp_path / "filters.yaml",
        preferred_companies=["PrefYamlCo", "PrefDbCo"],
    )
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path, max_tailor=2)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    queue_dir = tmp_path / "queue"
    csv_path = tmp_path / "batch_summary.csv"

    # Preferred company via SQLite company_overrides (not in filters.yaml)
    db.upsert_company_override("PrefDbCo", "preferred", reason="Top choice", db_path=db_path)

    # Create 4 AI_FILTER_PASSED jobs with different preference and recency
    id_nonpref_new = _insert_job(
        db_path,
        company="RegularNewCo",
        role="ML Engineer",
        url_suffix="1",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-25T12:00:00+00:00",
    )
    id_pref_yaml_older = _insert_job(
        db_path,
        company="PrefYamlCo",
        role="AI Engineer",
        url_suffix="2",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-20T12:00:00+00:00",
    )
    id_pref_db_newer = _insert_job(
        db_path,
        company="PrefDbCo",
        role="ML Engineer",
        url_suffix="3",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-22T12:00:00+00:00",
    )
    _id_nonpref_old = _insert_job(
        db_path,
        company="RegularOldCo",
        role="ML Engineer",
        url_suffix="4",
        status="AI_FILTER_PASSED",
        posted_at="2026-11-18T12:00:00+00:00",
    )

    # Attention items: 1 expiring tailored job (>7 days old) and 1 due follow-up
    old_ts = (datetime.now(timezone.utc) - timedelta(days=12)).replace(microsecond=0).isoformat()
    expiring_id = _insert_job(
        db_path,
        company="ExpiringCo",
        role="ML Engineer",
        url_suffix="5",
        status="TAILORED",
    )
    followup_id = _insert_job(
        db_path,
        company="FollowupCo",
        role="AI Engineer",
        url_suffix="6",
        status="SUBMITTED",
    )
    conn = db.get_connection(db_path)
    with conn:
        conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?", (old_ts, expiring_id))
        conn.execute(
            "UPDATE jobs SET follow_up_at = '2026-11-01', applied_at = ? WHERE id = ?",
            (old_ts, followup_id),
        )
    conn.close()

    # Unanswered question for answer pre-drafting
    db.upsert_application_answer(expiring_id, "Why do you want to work here?", "", source="llm_draft", db_path=db_path)

    staged_job_ids_seen: list[list[int]] = []
    real_stage = prep_queue.stage_jobs_by_ids

    def _spy_stage(job_ids, *args, **kwargs):
        staged_job_ids_seen.append(list(job_ids or []))
        return real_stage(job_ids, *args, **kwargs)

    subproc_cmds: list[list[str]] = []

    def _fake_runner(cmd, **kwargs):
        subproc_cmds.append(list(cmd))
        # Simulate run_agent.py tailoring the staged jobs
        for jid in staged_job_ids_seen[-1]:
            db.update_tailoring_result(
                jid,
                status="TAILORED",
                fit_score=9,
                fit_reason="Strong Python/PyTorch fit",
                db_path=db_path,
            )
        return SimpleNamespace(returncode=0)

    with (
        patch.object(discover, "run_discovery", return_value={"inserted": 3, "prefilter_passed": 2}) as mock_disc,
        patch("resume_agent.ops.maintenance.check_stale_open_jobs", return_value={"checked": 4, "closed": 1, "closed_ids": [999]}),
        patch.object(daily_pipeline.fit_scorer, "run_ai_filter", return_value={"selected_count": 0, "passed": 0, "rejected": 0}),
        patch.object(prep_queue, "stage_jobs_by_ids", side_effect=_spy_stage),
        patch.object(
            daily_pipeline.answer_drafter,
            "draft_for_job",
            return_value={"job_db_id": expiring_id, "results": [], "counts": {"drafted": 1, "reused": 1, "failed": 0}},
        ) as mock_draft,
        patch.object(
            daily_pipeline.question_harvester,
            "harvest_questions_for_jobs",
            return_value={"jobs_checked": 0, "jobs_harvested": 0, "questions_found": 0, "questions_inserted": 0, "questions_skipped_mapped": 0, "questions_skipped_existing": 0, "errors": 0},
        ),
    ):
        result = daily_pipeline.run_daily_pipeline(
            trigger="scheduled",
            db_path=db_path,
            operations_path=ops_path,
            sources_path=sources_path,
            filters_path=filters_path,
            apply_config_path=apply_path,
            profile_path=profile_path,
            queue_dir=queue_dir,
            csv_path=csv_path,
            subprocess_runner=_fake_runner,
        )

    assert mock_disc.call_args.kwargs["no_stage"] is True
    assert mock_draft.call_count == 1
    assert result["status"] == "completed"
    assert result["tailored_count"] == 2
    assert result["drafted_count"] == 2
    assert result["stale_closed_count"] == 1
    assert result["error_count"] == 0

    # Preferred companies ordered newest first, capped at max_tailor=2 (excludes RegularNewCo)
    assert staged_job_ids_seen == [[id_pref_db_newer, id_pref_yaml_older]]
    assert id_nonpref_new not in staged_job_ids_seen[0]

    # Invoked python -m resume_agent.tailoring.run_agent (never run_agent.bat)
    assert len(subproc_cmds) == 1
    assert subproc_cmds[0][0] == sys.executable
    assert subproc_cmds[0][1:] == [
        "-m",
        "resume_agent.tailoring.run_agent",
        "--skip-fit-prepass",
        "--queue-dir",
        str(queue_dir),
        "--db-path",
        str(db_path),
        "--operations-path",
        str(ops_path),
        "--tailor-model",
        "gemini-4-hydrogen-low",
        "--tailor-fallback-model",
        "gemini-4-hydrogen-medium",
    ]

    # Backup created
    backups = list((tmp_path / "backups").glob("jobs_*.db"))
    assert len(backups) == 1

    # CSV exported and lock released
    assert csv_path.exists()
    assert not (tmp_path / "pipeline.lock").exists()

    # pipeline_runs row persisted
    runs = db.list_pipeline_runs(limit=5, db_path=db_path)
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    assert runs[0]["trigger"] == "scheduled"
    assert runs[0]["discovered_count"] == 3
    assert runs[0]["prefilter_passed_count"] == 2
    assert runs[0]["tailored_count"] == 2
    assert runs[0]["drafted_count"] == 2
    assert runs[0]["stale_closed_count"] == 1

    # Markdown digest written with metrics, tailored jobs, and attention items
    digest_path = Path(result["digest_path"])
    assert digest_path.exists()
    digest_text = digest_path.read_text(encoding="utf-8")
    assert "PrefDbCo" in digest_text
    assert "PrefYamlCo" in digest_text
    assert "ExpiringCo" in digest_text
    assert "FollowupCo" in digest_text
    assert "| Tailored | 2 |" in digest_text


def test_daily_pipeline_partial_failure_isolation(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    filters_path = _write_filters(
        tmp_path / "filters.yaml",
        preferred_companies=["PrefYamlCo", "PrefDbCo"],
    )
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path, max_tailor=2)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    queue_dir = tmp_path / "queue"
    csv_path = tmp_path / "batch_summary.csv"

    with (
        patch.object(discover, "run_discovery", return_value={"inserted": 1, "prefilter_passed": 0}),
        patch("resume_agent.ops.maintenance.check_stale_open_jobs", side_effect=RuntimeError("network boom")),
    ):
        result = daily_pipeline.run_daily_pipeline(
            db_path=db_path,
            operations_path=ops_path,
            sources_path=sources_path,
            filters_path=filters_path,
            apply_config_path=apply_path,
            profile_path=profile_path,
            queue_dir=queue_dir,
            csv_path=csv_path,
            subprocess_runner=lambda *a, **k: pytest.fail("run_agent.py must not run when 0 jobs selected"),
        )

    assert result["status"] == "partial"
    assert result["error_count"] == 1
    assert csv_path.exists()
    assert Path(result["digest_path"]).exists()
    assert not (tmp_path / "pipeline.lock").exists()

    runs = db.list_pipeline_runs(limit=5, db_path=db_path)
    assert len(runs) == 1
    assert runs[0]["status"] == "partial"
    assert runs[0]["error_count"] == 1
    assert "stale_check" in (runs[0]["notes"] or "")


def test_daily_pipeline_dry_run_makes_zero_writes(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    filters_path = _write_filters(tmp_path / "filters.yaml")
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path, max_tailor=2)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    queue_dir = tmp_path / "queue"
    csv_path = tmp_path / "batch_summary.csv"

    with (
        patch.object(discover, "run_discovery", return_value={"inserted": 4, "prefilter_passed": 2}) as mock_disc,
        patch("resume_agent.ops.maintenance.check_stale_open_jobs", return_value={"checked": 0, "closed": 0, "closed_ids": []}),
        patch.object(prep_queue, "stage_passed_jobs", side_effect=AssertionError("must not stage on dry-run")),
        patch.object(daily_pipeline.answer_drafter, "draft_for_job", side_effect=AssertionError("must not draft on dry-run")),
    ):
        result = daily_pipeline.run_daily_pipeline(
            dry_run=True,
            db_path=db_path,
            operations_path=ops_path,
            sources_path=sources_path,
            filters_path=filters_path,
            apply_config_path=apply_path,
            profile_path=profile_path,
            queue_dir=queue_dir,
            csv_path=csv_path,
            subprocess_runner=lambda *a, **k: pytest.fail("must not run subprocess on dry-run"),
        )

    assert mock_disc.call_args.kwargs["dry_run"] is True
    assert result["dry_run"] is True
    assert result["run_id"] is None
    assert result["digest_path"] is None
    assert not db_path.exists()
    assert not csv_path.exists()
    assert not (tmp_path / "backups").exists()
    assert not (tmp_path / "digests").exists()
    assert not (tmp_path / "pipeline.lock").exists()


def test_discover_merges_sqlite_blocked_company_override(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    db.upsert_company_override("BlockedCo", "blocked", reason="Not interested", db_path=db_path)
    filters_path = _write_filters(tmp_path / "filters.yaml", blocked_companies=["BlockedCo"])
    sources_path = _write_sources(tmp_path / "sources.yaml")

    captured_blocked: list[str] = []

    def _fake_ats(**kwargs):
        captured_blocked.extend(kwargs.get("blocked_companies") or [])
        return {"fetched": 0, "inserted": 0, "duplicates": 0, "skipped_stale": 0, "errors": 0}

    with patch("resume_agent.discovery.discover_ats.run_ats_discovery", side_effect=_fake_ats):
        discover.run_discovery(
            sources_path=sources_path,
            filters_path=filters_path,
            db_path=db_path,
            queue_dir=tmp_path / "queue",
            csv_path=tmp_path / "summary.csv",
            ats_only=True,
            no_harvest=True,
            no_stage=True,
        )

    assert any("blockedco" in b.lower() for b in captured_blocked)


def test_setup_scheduler_commands_and_mocked_actions(tmp_path: Path, capsys):
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path)

    with patch("subprocess.run", side_effect=AssertionError("print-command must not execute subprocess")):
        rc = setup_scheduler.main(["--print-command", "--time", "06:30", "--operations-path", str(ops_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "schtasks.exe" in out
    assert "/Create" in out
    assert "/SC DAILY" in out
    assert "/ST 06:30" in out
    assert "ResumeAgentDailyPipelineTest" in out
    assert "run_pipeline.bat" in out
    assert "/Delete" in out
    assert "/RL HIGHEST" not in out

    # Invalid HH:MM returns non-zero without executing subprocess
    rc_bad = setup_scheduler.main(["--print-command", "--time", "25:99", "--operations-path", str(ops_path)])
    assert rc_bad != 0

    # Mocked runner tests for --status, --install, --uninstall
    recorded_cmds: list[list[str]] = []

    def _fake_runner(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="OK", stderr="")

    res_status = setup_scheduler.run_scheduler_action(action="status", operations_path=ops_path, runner=_fake_runner)
    res_install = setup_scheduler.run_scheduler_action(
        action="install", time_override="09:15", operations_path=ops_path, runner=_fake_runner
    )
    res_uninstall = setup_scheduler.run_scheduler_action(action="uninstall", operations_path=ops_path, runner=_fake_runner)

    assert res_status["returncode"] == 0
    assert recorded_cmds[0][:4] == ["schtasks.exe", "/Query", "/TN", "ResumeAgentDailyPipelineTest"]

    assert res_install["returncode"] == 0
    assert "/Create" in recorded_cmds[1]
    assert "/ST" in recorded_cmds[1] and "09:15" in recorded_cmds[1]
    assert recorded_cmds[2][0] == "powershell.exe"
    assert "-StartWhenAvailable" in recorded_cmds[2][-1]
    assert "ResumeAgentDailyPipelineTest" in recorded_cmds[2][-1]

    assert res_uninstall["returncode"] == 0
    assert recorded_cmds[3] == ["schtasks.exe", "/Delete", "/TN", "ResumeAgentDailyPipelineTest", "/F"]


def test_daily_pipeline_reverts_failed_queued_jobs_and_appends_same_day_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "jobs.db"
    ops_path = tmp_path / "operations.yaml"
    sources_path = tmp_path / "sources.yaml"
    filters_path = tmp_path / "filters.yaml"
    apply_path = tmp_path / "apply.yaml"
    profile_path = tmp_path / "profile.yaml"
    queue_dir = tmp_path / "queue"
    digest_dir = tmp_path / "digests"
    csv_path = tmp_path / "batch_summary.csv"

    ops_path.write_text(
        f"pipeline:\n"
        f"  max_tailor_per_run: 5\n"
        f"  tailor_timeout_sec: 10\n"
        f"  run_stale_check_before_tailor: false\n"
        f"  run_answer_drafting: false\n"
        f"  lockfile_path: {(tmp_path / 'pipeline.lock').as_posix()}\n"
        f"  digest_dir: {digest_dir.as_posix()}\n"
        f"maintenance:\n"
        f"  backup_dir: {(tmp_path / 'backups').as_posix()}\n"
        f"  log_dir: {(tmp_path / 'logs').as_posix()}\n",
        encoding="utf-8",
    )
    sources_path.write_text("sources: {}\n", encoding="utf-8")
    filters_path.write_text("profiles: {default: {preferred_companies: []}}\n", encoding="utf-8")
    apply_path.write_text("safety: {never_auto_submit: true}\n", encoding="utf-8")
    profile_path.write_text("personal: {full_name: Test}\n", encoding="utf-8")

    jid, _ = db.upsert_job(
        raw_text="ML Engineer",
        canonical_url="https://jobs.lever.co/test/1",
        company="TestCo",
        role="ML Engineer",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_path,
    )
    db.update_job_status(jid, "PREFILTER_PASSED", fit_score=9, db_path=db_path)

    monkeypatch.setattr(
        daily_pipeline.discover,
        "run_discovery",
        lambda **kw: {"fetched_count": 0, "inserted_count": 0, "duplicate_count": 0, "error_count": 0},
    )
    monkeypatch.setattr(
        daily_pipeline.maintenance,
        "check_stale_open_jobs",
        lambda **kw: {"checked": 0, "closed": 0},
    )
    monkeypatch.setattr(
        daily_pipeline.prefilter,
        "load_effective_filter_profile",
        lambda *a, **kw: ("default", {"preferred_companies": []}),
    )

    def _stage_stub(**kwargs):
        queue_dir.mkdir(parents=True, exist_ok=True)
        for target_id in kwargs.get("job_ids") or []:
            (queue_dir / f"job_{target_id}.txt").write_text(f"DB_ID: {target_id}\n", encoding="utf-8")
        return len(kwargs.get("job_ids") or [])

    monkeypatch.setattr(daily_pipeline.prep_queue, "stage_passed_jobs", _stage_stub)

    def _timeout_runner(*args, **kwargs):
        import subprocess as _subproc

        db.update_job_status(jid, "FAILED", note="OVERFLOW", db_path=db_path)
        raise _subproc.TimeoutExpired(cmd="run_agent", timeout=10)

    res1 = daily_pipeline.run_daily_pipeline(
        db_path=db_path,
        operations_path=ops_path,
        sources_path=sources_path,
        filters_path=filters_path,
        apply_config_path=apply_path,
        profile_path=profile_path,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
        subprocess_runner=_timeout_runner,
    )
    assert res1["error_count"] >= 1
    assert db.get_job(jid, db_path=db_path)["status"] == "PREFILTER_PASSED"

    # Second run on same day with --discover-only still calls stage_passed_jobs and appends digest
    stage_calls: list[dict] = []
    monkeypatch.setattr(
        daily_pipeline.prep_queue,
        "stage_passed_jobs",
        lambda **kw: stage_calls.append(kw) or 0,
    )
    res2 = daily_pipeline.run_daily_pipeline(
        discover_only=True,
        db_path=db_path,
        operations_path=ops_path,
        sources_path=sources_path,
        filters_path=filters_path,
        apply_config_path=apply_path,
        profile_path=profile_path,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
    )
    assert len(stage_calls) == 1
    digest_text = Path(res2["digest_path"]).read_text(encoding="utf-8")
    assert "\n---\n\n" in digest_text


def test_daily_pipeline_harvests_questions_before_step4_drafting(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    filters_path = _write_filters(
        tmp_path / "filters.yaml",
        preferred_companies=["PrefYamlCo", "PrefDbCo"],
    )
    sources_path = _write_sources(tmp_path / "sources.yaml")
    ops_path = _write_operations(tmp_path / "operations.yaml", tmp_path, max_tailor=2)
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    queue_dir = tmp_path / "queue"
    csv_path = tmp_path / "batch_summary.csv"
    digest_dir = tmp_path / "digests"

    # Existing TAILORED job with 0 recorded answers
    existing_tailored_id = _insert_job(
        db_path,
        company="ExistingTailoredCo",
        role="ML Engineer",
        url_suffix="101",
        status="TAILORED",
    )
    # AI_FILTER_PASSED job that gets tailored in Step 3
    new_passed_id = _insert_job(
        db_path,
        company="NewlyTailoredCo",
        role="AI Engineer",
        url_suffix="102",
        status="AI_FILTER_PASSED",
    )

    monkeypatch.setattr(discover, "run_discovery", lambda **kw: {"inserted": 0, "prefilter_passed": 0})
    monkeypatch.setattr("resume_agent.ops.maintenance.check_stale_open_jobs", lambda **kw: {"checked": 0, "closed": 0, "closed_ids": []})
    monkeypatch.setattr(daily_pipeline.fit_scorer, "run_ai_filter", lambda **kw: {"selected_count": 0, "passed": 0, "rejected": 0})

    def _fake_runner(cmd, **kwargs):
        db.update_tailoring_result(
            new_passed_id,
            status="TAILORED",
            fit_score=9,
            fit_reason="Strong fit",
            db_path=db_path,
        )
        return SimpleNamespace(returncode=0)

    harvested_job_ids: list[int] = []
    drafted_job_ids: list[int] = []

    def _fake_harvest(jobs, *, profile, db_path, timeout_sec=15.0):
        for j in jobs:
            jid = int(j["id"])
            harvested_job_ids.append(jid)
            db.upsert_application_answer(jid, f"Why company #{jid}?", None, source=None, db_path=db_path)
        return {"jobs_checked": len(jobs), "jobs_harvested": len(jobs), "questions_found": len(jobs), "questions_inserted": len(jobs), "questions_skipped_mapped": 0, "questions_skipped_existing": 0, "errors": 0}

    def _fake_draft(jid, **kwargs):
        drafted_job_ids.append(int(jid))
        return {"job_db_id": jid, "results": [], "counts": {"drafted": 1, "reused": 0, "failed": 0}}

    monkeypatch.setattr(daily_pipeline.question_harvester, "harvest_questions_for_jobs", _fake_harvest)
    monkeypatch.setattr(daily_pipeline.answer_drafter, "draft_for_job", _fake_draft)

    res = daily_pipeline.run_daily_pipeline(
        db_path=db_path,
        operations_path=ops_path,
        sources_path=sources_path,
        filters_path=filters_path,
        apply_config_path=apply_path,
        profile_path=profile_path,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
        subprocess_runner=_fake_runner,
    )

    assert set(harvested_job_ids) == {existing_tailored_id, new_passed_id}
    assert set(drafted_job_ids) == {existing_tailored_id, new_passed_id}
    assert res["drafted_count"] == 2


def test_daily_pipeline_step4_respects_answer_drafting_enabled_toggle(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    filters_path = _write_filters(tmp_path / "filters.yaml")
    sources_path = _write_sources(tmp_path / "sources.yaml")
    apply_path, profile_path = _write_apply_and_profile(tmp_path)
    queue_dir = tmp_path / "queue"
    csv_path = tmp_path / "batch_summary.csv"
    digest_dir = tmp_path / "digests"

    ops_disabled = _write_operations(
        tmp_path / "ops_disabled.yaml",
        tmp_path,
        max_tailor=0,
        answer_drafting_enabled=False,
    )
    ops_enabled = _write_operations(
        tmp_path / "ops_enabled.yaml",
        tmp_path,
        max_tailor=0,
        answer_drafting_enabled=True,
    )

    jid = _insert_job(
        db_path,
        company="ToggleCo",
        role="ML Engineer",
        url_suffix="toggle-1",
        status="TAILORED",
    )
    db.upsert_application_answer(jid, "Why ToggleCo?", None, source=None, db_path=db_path)

    monkeypatch.setattr(discover, "run_discovery", lambda **kw: {"inserted": 0, "prefilter_passed": 0})
    monkeypatch.setattr("resume_agent.ops.maintenance.check_stale_open_jobs", lambda **kw: {"checked": 0, "closed": 0, "closed_ids": []})
    monkeypatch.setattr(daily_pipeline.prep_queue, "stage_passed_jobs", lambda **kw: 0)

    harvest_calls: list[int] = []
    draft_calls: list[int] = []

    def _fake_harvest(jobs, **_kw):
        harvest_calls.extend(int(j["id"]) for j in jobs)
        return {"jobs_checked": 0, "jobs_harvested": 0, "questions_found": 0, "questions_inserted": 0, "questions_skipped_mapped": 0, "questions_skipped_existing": 0, "errors": 0}

    def _fake_draft(target_jid, **_kw):
        draft_calls.append(int(target_jid))
        return {"job_db_id": target_jid, "results": [], "counts": {"drafted": 1, "reused": 0, "failed": 0}}

    monkeypatch.setattr(daily_pipeline.question_harvester, "harvest_questions_for_jobs", _fake_harvest)
    monkeypatch.setattr(daily_pipeline.answer_drafter, "draft_for_job", _fake_draft)

    # 1. answer_drafting.enabled = false -> Step 4 skipped even though run_answer_drafting=true
    res_off = daily_pipeline.run_daily_pipeline(
        db_path=db_path,
        operations_path=ops_disabled,
        sources_path=sources_path,
        filters_path=filters_path,
        apply_config_path=apply_path,
        profile_path=profile_path,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
    )
    assert res_off["drafted_count"] == 0
    assert harvest_calls == []
    assert draft_calls == []

    # 2. answer_drafting.enabled = true -> Step 4 drafts unanswered jobs
    res_on = daily_pipeline.run_daily_pipeline(
        db_path=db_path,
        operations_path=ops_enabled,
        sources_path=sources_path,
        filters_path=filters_path,
        apply_config_path=apply_path,
        profile_path=profile_path,
        queue_dir=queue_dir,
        csv_path=csv_path,
        digest_dir=digest_dir,
    )
    assert res_on["drafted_count"] == 1
    assert draft_calls == [jid]

