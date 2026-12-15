from __future__ import annotations

import copy
import csv
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader
from resume_agent.ops import dashboard
from resume_agent.core import db


def _write_test_apply_config(path: Path, *, custom_ai_enabled: bool = True, host: str = "127.0.0.1") -> Path:
    cfg = copy.deepcopy(config_loader.load_apply_config())
    cfg["answer_drafting"] = {
        "enabled": True,
        "model": "gemini-4-hydrogen-high",
        "cli_command": "agy",
        "timeout_sec": 90,
        "max_words_default": 120,
        "similarity_reuse_threshold": 0.88,
        "forbid_em_dashes": True,
    }
    cfg["custom_site_assist"] = {
        "enabled": custom_ai_enabled,
        "model": "gemini-4-hydrogen-high",
        "cli_command": "agy",
        "timeout_sec": 90,
        "allowed_ats_types": ["custom", "smartrecruiters"],
        "max_llm_turns": 3,
        "max_actions_per_job": 15,
    }
    cfg["dashboard"] = {
        "host": host,
        "port": 8765,
        "auto_open_browser": False,
    }
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path


def _seed_dashboard_fixture(tmp_path: Path) -> dict[str, Any]:
    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)

    valid_pdf = tailored_dir / "acme_swe.pdf"
    valid_pdf.write_bytes(b"%PDF-1.4\n%test\n%%EOF\n")

    valid_tex = tailored_dir / "acme_swe.tex"
    valid_tex.write_text(
        r"\section{Experience} Built distributed Python services.",
        encoding="utf-8",
    )

    outside_pdf = outside_dir / "secret.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4\n%outside\n%%EOF\n")

    apply_cfg_path = _write_test_apply_config(tmp_path / "apply.yaml")
    profile_cfg_path = tmp_path / "profile.yaml"
    profile_tpl = Path("templates/config/profile.example.yaml")
    if profile_tpl.is_file():
        profile_cfg_path.write_text(profile_tpl.read_text(encoding="utf-8"), encoding="utf-8")

    db.init_db(db_path)

    job1_id, _ = db.upsert_job(
        raw_text="Acme Corp Backend Python Engineer role in Waterloo.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        apply_url="https://boards.greenhouse.io/acme/jobs/101#app",
        company="Acme Corp",
        role="Backend Python Engineer",
        job_id="101",
        ats_type="greenhouse",
        source="ats:greenhouse:acme",
        status="DISCOVERED",
        location="Waterloo, ON",
        workplace_type="hybrid",
        requires_login=0,
        db_path=db_path,
    )
    db.update_tailoring_result(
        job1_id,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong Python and SQLite backend alignment.",
        tailored_tex_path="tailored_resumes/acme_swe.tex",
        tailored_pdf_path="tailored_resumes/acme_swe.pdf",
        note="Tailored resume compiled",
        db_path=db_path,
    )

    job2_id, _ = db.upsert_job(
        raw_text="Beta AI Custom Site ML Engineer role.",
        canonical_url="https://careers.beta-ai.example/jobs/202",
        apply_url="https://careers.beta-ai.example/jobs/202/apply",
        company="Beta AI",
        role="ML Engineer",
        job_id="202",
        ats_type="custom",
        source="jobspy:indeed",
        status="DISCOVERED",
        location="Remote",
        workplace_type="remote",
        requires_login=0,
        db_path=db_path,
    )
    db.update_tailoring_result(
        job2_id,
        status="READY_FOR_REVIEW",
        fit_score=7,
        fit_reason="Good ML systems overlap.",
        tailored_pdf_path="../outside/secret.pdf",
        db_path=db_path,
    )

    job3_id, _ = db.upsert_job(
        raw_text="Gamma Corp Workday Data Engineer role.",
        canonical_url="https://gamma.wd1.myworkdayjobs.com/en-US/jobs/303",
        company="Gamma Corp",
        role="Data Engineer",
        job_id="303",
        ats_type="workday",
        source="jobspy:linkedin",
        status="PREFILTER_PASSED",
        location="Toronto, ON",
        requires_login=1,
        db_path=db_path,
    )
    db.update_job_status(
        job3_id,
        "PREFILTER_PASSED",
        fit_score=6,
        fit_reason="Requires Workday login.",
        db_path=db_path,
    )

    job4_id, _ = db.upsert_job(
        raw_text="Delta Systems missing PDF path traversal.",
        canonical_url="https://careers.delta.example/jobs/404",
        company="Delta Systems",
        role="Platform Engineer",
        job_id="404",
        ats_type="smartrecruiters",
        source="manual",
        status="TAILORED",
        requires_login=0,
        db_path=db_path,
    )
    db.update_tailoring_result(
        job4_id,
        status="TAILORED",
        fit_score=8,
        fit_reason="SmartRecruiters eligible for custom AI.",
        tailored_pdf_path=str(outside_pdf),
        db_path=db_path,
    )

    ans1_id = db.upsert_application_answer(
        job1_id,
        "Why do you want to work at Acme Corp?",
        None,
        source="human",
        db_path=db_path,
    )
    ans2_id = db.upsert_application_answer(
        job1_id,
        "What is your favorite programming language?",
        "Python",
        source="llm_draft",
        db_path=db_path,
    )

    db.sync_manual_boards(
        [
            {"company": "Acme Corp", "ats": "greenhouse", "slug": "acme", "enabled": True},
            {"company": "Disabled Co", "ats": "lever", "slug": "disabledco", "enabled": False},
        ],
        db_path=db_path,
    )
    run_id = db.start_discovery_run("ats_poller", notes="Test run", db_path=db_path)
    db.finish_discovery_run(
        run_id,
        fetched_count=12,
        inserted_count=4,
        duplicate_count=8,
        error_count=0,
        db_path=db_path,
    )

    return {
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "outside_pdf": outside_pdf,
        "valid_pdf": valid_pdf,
        "apply_cfg_path": apply_cfg_path,
        "profile_cfg_path": profile_cfg_path,
        "job1_id": job1_id,
        "job2_id": job2_id,
        "job3_id": job3_id,
        "job4_id": job4_id,
        "ans1_id": ans1_id,
        "ans2_id": ans2_id,
    }


def test_validate_loopback_host_and_config_rejection():
    assert dashboard.validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert dashboard.validate_loopback_host("localhost") == "localhost"

    for bad_host in ("0.0.0.0", "192.168.1.10", "::1", "example.com", ""):
        with pytest.raises(config_loader.ConfigValidationError):
            dashboard.validate_loopback_host(bad_host)

    base_cfg = copy.deepcopy(
        config_loader.load_apply_config(
            config_loader.PROJECT_ROOT / "templates" / "config" / "settings.example.yaml"
        )
    )
    base_cfg["dashboard"] = {"host": "0.0.0.0", "port": 8765, "auto_open_browser": True}
    with pytest.raises(config_loader.ConfigValidationError, match="dashboard.host"):
        config_loader.validate_apply_data(base_cfg)


def test_dashboard_static_and_summary_and_jobs_filtering(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Root HTML and static assets
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "Pause-Resume" in r_index.text
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200

    # Summary endpoint
    r_sum = client.get("/api/summary")
    assert r_sum.status_code == 200
    summary = r_sum.json()
    assert summary["total_jobs"] == 4
    assert summary["status_counts"]["TAILORED"] == 2
    assert summary["status_counts"]["READY_FOR_REVIEW"] == 1
    assert summary["status_counts"]["PREFILTER_PASSED"] == 1
    assert summary["board_counts"]["active"] == 1
    assert summary["board_counts"]["disabled"] == 1
    assert summary["jobs_with_unanswered_count"] == 1
    assert summary["unanswered_questions_count"] == 1
    assert summary["answer_pool_counts"] == {"total": 0, "human": 0, "auto": 0}
    assert len(summary["recent_discovery_runs"]) == 1

    # Jobs list default sort (fit_desc) + has_pdf enrichment
    r_jobs = client.get("/api/jobs")
    assert r_jobs.status_code == 200
    data = r_jobs.json()
    assert data["total"] == 4
    items = data["items"]
    assert [it["id"] for it in items] == [
        fx["job1_id"],
        fx["job4_id"],
        fx["job2_id"],
        fx["job3_id"],
    ]
    assert items[0]["has_pdf"] is True
    assert items[1]["has_pdf"] is False  # outside tailored_dir
    assert items[2]["has_pdf"] is False  # traversal outside tailored_dir

    # Filters: status, ats_type, min_fit, requires_login, q, sort=fit_asc
    assert client.get("/api/jobs?status=TAILORED").json()["total"] == 2
    assert client.get("/api/jobs?ats_type=custom").json()["total"] == 1
    assert client.get("/api/jobs?min_fit=8").json()["total"] == 2
    assert client.get("/api/jobs?requires_login=true").json()["total"] == 1
    assert client.get("/api/jobs?requires_login=false").json()["total"] == 3
    q_res = client.get("/api/jobs?q=Waterloo").json()
    assert q_res["total"] == 1
    assert q_res["items"][0]["id"] == fx["job1_id"]

    asc_res = client.get("/api/jobs?sort=fit_asc").json()
    assert [it["id"] for it in asc_res["items"]] == [
        fx["job3_id"],
        fx["job2_id"],
        fx["job4_id"],
        fx["job1_id"],
    ]


def test_dashboard_job_detail_status_update_and_csv_refresh(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    assert client.get("/api/jobs/99999").status_code == 404

    detail_resp = client.get(f"/api/jobs/{fx['job1_id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["has_pdf"] is True
    assert len(detail["answers"]) == 2
    assert len(detail["events"]) >= 2

    # Invalid status rejected
    bad_status = client.post(
        f"/api/jobs/{fx['job1_id']}/status",
        json={"status": "DISCOVERED"},
    )
    assert bad_status.status_code == 422

    # Missing job returns 404
    missing_status = client.post(
        "/api/jobs/99999/status",
        json={"status": "SUBMITTED"},
    )
    assert missing_status.status_code == 404

    # Valid status update logs event & writes batch_summary.csv
    ok_status = client.post(
        f"/api/jobs/{fx['job1_id']}/status",
        json={"status": "SUBMITTED", "note": "Reviewed and submitted in dashboard"},
    )
    assert ok_status.status_code == 200
    updated = ok_status.json()
    assert updated["status"] == "SUBMITTED"
    assert updated["applied_at"] is not None
    assert updated["events"][-1]["new_status"] == "SUBMITTED"
    assert updated["events"][-1]["note"] == "Reviewed and submitted in dashboard"

    assert fx["csv_path"].is_file()
    with fx["csv_path"].open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    acme_row = next(r for r in rows if int(r["DB_ID"]) == fx["job1_id"])
    assert acme_row["Status"] == "SUBMITTED"


def test_dashboard_pdf_path_jailing(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Valid PDF inside tailored_resumes/
    r_ok = client.get(f"/api/jobs/{fx['job1_id']}/pdf")
    assert r_ok.status_code == 200
    assert r_ok.headers["content-type"].startswith("application/pdf")
    assert "inline" in r_ok.headers.get("content-disposition", "").lower()
    assert r_ok.content.startswith(b"%PDF-1.4")

    # Relative path traversal outside tailored_resumes/ -> MUST be 403
    r_trav = client.get(f"/api/jobs/{fx['job2_id']}/pdf")
    assert r_trav.status_code == 403

    # Absolute path outside tailored_resumes/ -> MUST be 403
    r_abs = client.get(f"/api/jobs/{fx['job4_id']}/pdf")
    assert r_abs.status_code == 403

    # Job with no tailored_pdf_path -> 404
    r_none = client.get(f"/api/jobs/{fx['job3_id']}/pdf")
    assert r_none.status_code == 404

    # Job inside tailored_resumes/ whose file was deleted -> 404
    fx["valid_pdf"].unlink()
    r_missing = client.get(f"/api/jobs/{fx['job1_id']}/pdf")
    assert r_missing.status_code == 404


def test_dashboard_retired_per_job_answer_endpoints_return_404(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        profile_path=fx["profile_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_put = client.put(
        f"/api/answers/{fx['ans2_id']}",
        json={"answer_text": "Python and SQL"},
    )
    assert r_put.status_code == 404

    r_draft = client.post(
        f"/api/jobs/{fx['job1_id']}/draft-answers",
        json={"force": False},
    )
    assert r_draft.status_code == 404

    # Job detail still exposes historical application_answers rows read-only
    detail = client.get(f"/api/jobs/{fx['job1_id']}").json()
    assert len(detail["answers"]) == 2


def test_dashboard_boards_toggle_and_launch_apply(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    spawned_calls: list[dict[str, Any]] = []

    def fake_popen(argv, cwd=None, creationflags=0):
        spawned_calls.append(
            {"argv": argv, "cwd": cwd, "creationflags": creationflags}
        )
        return None

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
        popen_fn=fake_popen,
    )
    client = TestClient(app)

    # Boards list & toggle
    r_boards = client.get("/api/boards")
    assert r_boards.status_code == 200
    boards_data = r_boards.json()
    assert boards_data["counts"]["total"] == 2
    acme_board = next(b for b in boards_data["items"] if b["slug"] == "acme")
    assert acme_board["enabled"] == 1

    r_toggle = client.post(f"/api/boards/{acme_board['id']}/toggle")
    assert r_toggle.status_code == 200
    assert r_toggle.json()["enabled"] == 0

    r_toggle_on = client.post(
        f"/api/boards/{acme_board['id']}/toggle",
        json={"enabled": True},
    )
    assert r_toggle_on.status_code == 200
    assert r_toggle_on.json()["enabled"] == 1

    assert client.post("/api/boards/99999/toggle").status_code == 404

    # Launch apply: spawn=False does not invoke popen_fn
    r_no_spawn = client.post(
        f"/api/jobs/{fx['job2_id']}/launch-apply",
        json={"spawn": False},
    )
    assert r_no_spawn.status_code == 200
    ns_data = r_no_spawn.json()
    assert ns_data["job_id"] == fx["job2_id"]
    assert ns_data["spawned"] is False
    assert "--job-id" in ns_data["command"]
    assert "--enable-custom-ai" in ns_data["command"]
    assert len(spawned_calls) == 0

    # Launch apply: spawn=True calls popen_fn with safe argv list and no custom AI for greenhouse
    r_spawn = client.post(
        f"/api/jobs/{fx['job1_id']}/launch-apply",
        json={"spawn": True},
    )
    assert r_spawn.status_code == 200
    sp_data = r_spawn.json()
    assert sp_data["spawned"] is True
    assert "--enable-custom-ai" not in sp_data["command"]
    assert len(spawned_calls) == 1
    argv = spawned_calls[0]["argv"]
    assert argv[:3] == ["cmd.exe", "/k", "call"]
    assert argv[3] == str((tmp_path / "05_apply.bat").resolve())
    assert argv[4:] == ["--job-id", str(fx["job1_id"])]
    assert spawned_calls[0]["cwd"] == str(tmp_path.resolve())
    assert spawned_calls[0]["creationflags"] == getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


def test_dashboard_cli_check_mode(tmp_path: Path, capsys):
    fx = _seed_dashboard_fixture(tmp_path)
    exit_code = dashboard.main(
        [
            "--check",
            "--db-path",
            str(fx["db_path"]),
            "--apply-config-path",
            str(fx["apply_cfg_path"]),
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "Dashboard check OK" in out

    missing_db = tmp_path / "clean_check_missing.db"
    assert not missing_db.exists()
    exit_code_missing = dashboard.main(
        [
            "--check",
            "--db-path",
            str(missing_db),
            "--apply-config-path",
            str(fx["apply_cfg_path"]),
        ]
    )
    assert exit_code_missing == 0
    assert "Dashboard check OK" in capsys.readouterr().out
    assert not missing_db.exists()

    with pytest.raises(config_loader.ConfigValidationError):
        dashboard.main(
            [
                "--check",
                "--host",
                "0.0.0.0",
                "--db-path",
                str(fx["db_path"]),
                "--apply-config-path",
                str(fx["apply_cfg_path"]),
            ]
        )


def test_dashboard_localhost_csrf_guard_blocks_cross_origin_and_rebinding(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Invalid Host header (DNS rebinding) rejected on state-mutating methods
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        resp = client.request(
            method,
            f"/api/jobs/{fx['job1_id']}/status",
            headers={"Host": "evil.rebind.test:8765"},
            json={"status": "SUBMITTED"},
        )
        assert resp.status_code == 403

    # Cross-origin Origin header (including Origin: null) rejected on state-mutating methods
    for bad_origin in ("https://evil.example", "null", "http://127.0.0.1.evil.example:8765"):
        resp = client.post(
            f"/api/jobs/{fx['job1_id']}/status",
            headers={"Host": "127.0.0.1:8765", "Origin": bad_origin},
            json={"status": "SUBMITTED"},
        )
        assert resp.status_code == 403

    # Sec-Fetch-Site: cross-site rejected on state-mutating methods
    resp_sfs = client.post(
        f"/api/jobs/{fx['job1_id']}/status",
        headers={"Host": "localhost:8765", "Sec-Fetch-Site": "cross-site"},
        json={"status": "SUBMITTED"},
    )
    assert resp_sfs.status_code == 403

    # Same-origin loopback requests succeed
    resp_ok = client.post(
        f"/api/jobs/{fx['job1_id']}/status",
        headers={
            "Host": "127.0.0.1:8765",
            "Origin": "http://127.0.0.1:8765",
            "Sec-Fetch-Site": "same-origin",
            "X-Resume-Agent-CSRF": "1",
        },
        json={"status": "SUBMITTED"},
    )
    assert resp_ok.status_code == 200
    assert resp_ok.json()["status"] == "SUBMITTED"

    # Frontend apiFetch attaches X-Resume-Agent-CSRF header
    common_js = (
        Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static" / "common.js"
    ).read_text(encoding="utf-8")
    assert '"X-Resume-Agent-CSRF": "1"' in common_js


def test_dashboard_settings_endpoints_and_dynamic_reload(tmp_path: Path, capsys):
    fx = _seed_dashboard_fixture(tmp_path)
    settings_path = tmp_path / "settings.yaml"
    initial_settings = config_loader.validate_settings_data({}, str(settings_path))
    settings_path.write_text(yaml.safe_dump(initial_settings, sort_keys=False), encoding="utf-8")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        settings_path=settings_path,
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    data = r_get.json()
    assert data["locked_safety"]["browser.headless"] is False
    assert data["locked_safety"]["safety.never_auto_submit"] is True
    assert data["locked_safety"]["safety.block_linkedin_automation"] is True
    assert "dashboard" in data["notices"]

    # Reject block_linkedin_automation: false and invalid host
    bad_safety = copy.deepcopy(data["settings"])
    bad_safety["safety"]["block_linkedin_automation"] = False
    assert client.put("/api/settings", json=bad_safety).status_code == 422

    bad_host = copy.deepcopy(data["settings"])
    bad_host["dashboard"]["host"] = "0.0.0.0"
    assert client.put("/api/settings", json=bad_host).status_code == 422

    # Update digest_dir & backup_dir dynamically via PUT /api/settings
    updated = copy.deepcopy(data["settings"])
    updated["pipeline"]["digest_dir"] = "live_digests"
    updated["maintenance"]["backup_dir"] = "live_backups"
    r_put = client.put("/api/settings", json=updated)
    assert r_put.status_code == 200
    assert r_put.json()["settings"]["pipeline"]["digest_dir"] == "live_digests"

    # Subsequent digest & backup calls immediately use the new directories
    live_digest_dir = tmp_path / "live_digests"
    live_digest_dir.mkdir(parents=True, exist_ok=True)
    (live_digest_dir / "2026-04-01.md").write_text("# Live Digest", encoding="utf-8")
    r_dig = client.get("/api/ops/digest/latest")
    assert r_dig.status_code == 200
    assert r_dig.json()["filename"] == "2026-04-01.md"

    r_bak = client.post("/api/ops/backup")
    assert r_bak.status_code == 200
    assert (tmp_path / "live_backups" / r_bak.json()["filename"]).is_file()

    # CLI --check --settings-path
    rc = dashboard.main(["--check", "--db-path", str(fx["db_path"]), "--settings-path", str(settings_path)])
    assert rc == 0
    assert "Dashboard check OK" in capsys.readouterr().out


def test_dashboard_tailor_single_job_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from resume_agent.tailoring import run_agent

    fx = _seed_dashboard_fixture(tmp_path)
    submitted_id, _ = db.upsert_job(
        raw_text="Submitted Co SWE role.",
        canonical_url="https://boards.greenhouse.io/subco/jobs/999",
        company="Submitted Co",
        role="SWE",
        job_id="999",
        ats_type="greenhouse",
        source="manual",
        status="SUBMITTED",
        db_path=fx["db_path"],
    )

    calls: list[dict[str, Any]] = []

    def fake_tailor_single_job(job_id: int, **kwargs: Any) -> dict[str, Any]:
        calls.append({"job_id": job_id, **kwargs})
        if job_id == 99999:
            raise KeyError("missing")
        if job_id == fx["job2_id"]:
            raise ValueError("bad job input")
        db.update_tailoring_result(
            job_id,
            status="TAILORED",
            fit_score=9,
            fit_reason="Tailored via endpoint",
            tailored_pdf_path="tailored_resumes/acme_swe.pdf",
            db_path=kwargs["db_path"],
        )
        return {"job_id": job_id, "status": "TAILORED"}

    monkeypatch.setattr(run_agent, "tailor_single_job", fake_tailor_single_job, raising=False)

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    assert client.post("/api/jobs/99999/tailor").status_code == 404

    # Submitted job requires confirmation
    r_conflict = client.post(f"/api/jobs/{submitted_id}/tailor")
    assert r_conflict.status_code == 409
    assert r_conflict.json()["detail"]["requires_confirmation"] is True
    assert len(calls) == 0

    # Confirming regenerates and returns refreshed detail
    r_ok = client.post(f"/api/jobs/{submitted_id}/tailor", json={"confirm_submitted": True})
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "TAILORED"
    assert r_ok.json()["has_pdf"] is True
    assert len(calls) == 1

    # ValueError maps to 422
    assert client.post(f"/api/jobs/{fx['job2_id']}/tailor").status_code == 422


def test_dashboard_profile_endpoints(tmp_path: Path):
    import shutil

    fx = _seed_dashboard_fixture(tmp_path)
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(Path("templates/resume_bank"), bank_dir)
    bank_data = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "Jordan Lee"
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        profile_path=fx["profile_cfg_path"],
        resume_bank_dir=bank_dir,
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_get = client.get("/api/profile")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["inherited"]["personal"]["full_name"] == "Jordan Lee"
    assert body["resume_baseline"]["personal"]["full_name"] == "Jordan Lee"
    assert body["effective"]["personal"]["full_name"] == "Jordan Lee"

    # PUT strips legacy preferences, persists education override, and does NOT reset jobs
    payload = copy.deepcopy(body["profile"])
    payload["personal"]["full_name"] = "Jordan Override"
    payload["links"]["github"] = "https://github.com/jordan-override"
    payload["education"] = [
        {
            "institution": "Override University",
            "degree": "M.S.",
            "field": "AI",
            "graduation_date": "2025",
            "location": "Toronto, ON",
        }
    ]
    payload["work_authorization"]["authorized_us"] = True
    payload["preferences"] = {"legacy_key": True}
    r_put = client.put("/api/profile", json=payload)
    assert r_put.status_code == 200
    put_body = r_put.json()
    assert put_body["profile"]["work_authorization"]["authorized_us"] is True
    assert put_body["effective"]["personal"]["full_name"] == "Jordan Override"
    assert put_body["effective"]["education"][0]["institution"] == "Override University"
    assert put_body["resume_baseline"]["personal"]["full_name"] == "Jordan Lee"
    assert "preferences" not in put_body["profile"]
    assert db.get_job(fx["job1_id"], db_path=fx["db_path"])["status"] == "TAILORED"

    # POST /api/profile/reset-defaults clears manual overrides and re-pulls from resume
    r_reset = client.post("/api/profile/reset-defaults")
    assert r_reset.status_code == 200
    reset_body = r_reset.json()
    assert reset_body["profile"]["personal"]["full_name"] == ""
    assert reset_body["profile"]["links"]["github"] == ""
    assert reset_body["profile"]["education"] == []
    assert reset_body["profile"]["personal"]["country"] == body["profile"]["personal"]["country"]
    assert reset_body["effective"]["personal"]["full_name"] == "Jordan Lee"

    # Invalid payload -> 422
    assert client.put("/api/profile", json={"email": 12345}).status_code == 422


def test_dashboard_filters_and_refilter_endpoints(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    filters_path = tmp_path / "filters.yaml"
    filters_tpl = Path("templates/config/filters.example.yaml")
    filters_path.write_text(filters_tpl.read_text(encoding="utf-8"), encoding="utf-8")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        profile_path=fx["profile_cfg_path"],
        filters_path=filters_path,
        tailored_dir=fx["tailored_dir"],
        queue_dir=tmp_path / "queue",
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_get = client.get("/api/filters")
    assert r_get.status_code == 200
    fdata = r_get.json()
    assert fdata["active_profile"] in fdata["profiles"]
    assert isinstance(fdata["default_resume_skills"], list)

    # PUT /api/filters validates and saves without running prefilter
    updated = {"active_profile": fdata["active_profile"], "profiles": fdata["profiles"]}
    updated["profiles"][fdata["active_profile"]]["blocked_companies"] = ["BlockedTestCo"]
    r_put = client.put("/api/filters", json=updated)
    assert r_put.status_code == 200
    assert "BlockedTestCo" in r_put.json()["profiles"][fdata["active_profile"]]["blocked_companies"]

    # Invalid filters -> 422
    assert client.put("/api/filters", json={"active_profile": "missing", "profiles": {}}).status_code == 422

    # POST /api/jobs/refilter
    r_refilter = client.post("/api/jobs/refilter", json={})
    assert r_refilter.status_code == 200
    ref_data = r_refilter.json()
    for key in ("evaluated", "passed", "rejected", "unchanged", "staged"):
        assert key in ref_data


def test_dashboard_sources_and_unified_boards_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx = _seed_dashboard_fixture(tmp_path)
    sources_path = tmp_path / "sources.yaml"
    sources_tpl = Path("templates/config/sources.example.yaml")
    sources_path.write_text(sources_tpl.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("ADZUNA_APP_ID", "dummy_secret_value_never_returned")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        sources_path=sources_path,
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_get = client.get("/api/sources")
    assert r_get.status_code == 200
    sdata = r_get.json()
    assert "allowed_ats" in sdata
    assert sdata["env_status"].get("ADZUNA_APP_ID") is True
    assert "dummy_secret_value_never_returned" not in r_get.text

    # Reject literal secret key and invalid *_env var name
    bad_secret = {
        "ats_boards": sdata["ats_boards"],
        "api_aggregators": {"usajobs_api_key": "literal"},
    }
    assert client.put("/api/sources", json=bad_secret).status_code == 422

    bad_env = copy.deepcopy(sdata)
    bad_env.pop("allowed_ats", None)
    bad_env.pop("env_status", None)
    bad_env["api_aggregators"]["adzuna_app_id_env"] = "BAD-ENV-NAME!"
    assert client.put("/api/sources", json=bad_env).status_code == 422

    # Create a new manual board via POST /api/boards (default pinned=True)
    r_create = client.post(
        "/api/boards",
        json={"company": "NewBoard Co", "ats": "greenhouse", "slug": "newboardco", "region": "global", "enabled": True},
    )
    assert r_create.status_code == 200
    created_board = r_create.json()
    assert created_board["slug"] == "newboardco"
    assert created_board["source"] == "manual"
    assert created_board["pinned"] == 1

    # Create an unpinned manual board via POST /api/boards (pinned=False)
    r_unpinned = client.post(
        "/api/boards",
        json={"company": "Unpinned Co", "ats": "lever", "slug": "unpinnedco", "region": "global", "enabled": True, "pinned": False},
    )
    assert r_unpinned.status_code == 200
    unpinned_board = r_unpinned.json()
    assert unpinned_board["slug"] == "unpinnedco"
    assert unpinned_board["source"] == "manual"
    assert unpinned_board["pinned"] == 0

    saved_after_create = config_loader.load_sources(sources_path)
    pinned_map = {b["slug"]: b.get("pinned") for b in saved_after_create["ats_boards"]}
    assert pinned_map["newboardco"] is True
    assert pinned_map["unpinnedco"] is False

    # Toggle manual board -> updates both SQLite and sources.yaml
    r_tog = client.post(f"/api/boards/{created_board['id']}/toggle", json={"enabled": False})
    assert r_tog.status_code == 200
    assert r_tog.json()["enabled"] == 0
    saved_sources = config_loader.load_sources(sources_path)
    matched = [b for b in saved_sources["ats_boards"] if b["slug"] == "newboardco"]
    assert matched and matched[0]["enabled"] is False

    # Block & unblock board
    r_blk = client.post(f"/api/boards/{created_board['id']}/block")
    assert r_blk.status_code == 200
    assert r_blk.json()["blocked"] is True
    assert all(b["id"] != created_board["id"] for b in db.fetch_all_boards(include_disabled=True, db_path=fx["db_path"]))

    r_unblk = client.post("/api/boards/unblock", json={"ats": "greenhouse", "slug": "newboardco", "region": "global"})
    assert r_unblk.status_code == 200
    assert r_unblk.json()["unblocked"] is True

    # Create & delete manual board
    r_create2 = client.post(
        "/api/boards",
        json={"company": "Temp Co", "ats": "lever", "slug": "tempco", "region": "global", "enabled": True},
    )
    assert r_create2.status_code == 200
    b2_id = r_create2.json()["id"]
    r_del = client.delete(f"/api/boards/{b2_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    saved_after_del = config_loader.load_sources(sources_path)
    assert all(b["slug"] != "tempco" for b in saved_after_del["ats_boards"])


def test_dashboard_home_markdown_and_maintenance_prunes_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from resume_agent.ops import maintenance

    fx = _seed_dashboard_fixture(tmp_path)
    ops_cfg_path = tmp_path / "operations.yaml"
    ops_cfg_path.write_text(
        yaml.safe_dump(
            {
                "maintenance": {
                    "backup_dir": str(tmp_path / "backups"),
                    "backup_keep_count": 3,
                    "digest_dir": str(tmp_path / "digests"),
                    "log_dir": str(tmp_path / "logs"),
                },
                "lifecycle": {"ghosted_after_days": 30},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=ops_cfg_path,
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Fallback when docs/dashboard_home.md is missing under project_root
    r_missing = client.get("/api/home")
    assert r_missing.status_code == 200
    assert "content" in r_missing.json()
    assert r_missing.json()["content"].strip() != ""

    # Returns markdown file content when present
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "dashboard_home.md").write_text("# Home\n\n- [ ] Check jobs\n", encoding="utf-8")
    r_home = client.get("/api/home")
    assert r_home.status_code == 200
    assert r_home.json() == {"content": "# Home\n\n- [ ] Check jobs\n"}

    # Repo placeholder docs/dashboard_home.md exists and has no em-dashes or stale labels
    repo_home = Path(__file__).resolve().parents[2] / "docs" / "dashboard_home.md"
    assert repo_home.is_file()
    repo_home_text = repo_home.read_text(encoding="utf-8")
    assert repo_home_text.strip() != ""
    assert "\u2014" not in repo_home_text
    assert "quick actions" not in repo_home_text.lower()
    assert "llm" not in repo_home_text.lower()
    for marker in (
        "slim 2-row header",
        "action buttons bar",
        "Settings",
        "Profile",
        "Form Responses",
        "Application Profile",
        "Answer Pool",
        "Sources",
        "Filters",
        "Jobs",
        "Analytics",
        "Operations",
    ):
        assert marker in repo_home_text, f"docs/dashboard_home.md missing workflow marker: {marker}"

    # Seed rejected jobs alongside active jobs
    rej_rules_id, _ = db.upsert_job(
        raw_text="Rejected by rules posting body.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/901",
        apply_url="https://boards.greenhouse.io/acme/jobs/901#app",
        company="Acme Corp",
        role="Junior Role",
        ats_type="greenhouse",
        status="REJECTED_RULES",
        db_path=fx["db_path"],
    )
    rej_llm_id, _ = db.upsert_job(
        raw_text="Rejected by LLM posting body.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/902",
        apply_url="https://boards.greenhouse.io/acme/jobs/902#app",
        company="Acme Corp",
        role="Mismatched Role",
        ats_type="greenhouse",
        status="REJECTED_LLM",
        db_path=fx["db_path"],
    )

    monkeypatch.setattr(
        maintenance,
        "check_stale_open_jobs",
        lambda **_kwargs: {"checked": 0, "closed": 0, "closed_ids": []},
    )

    r_maint = client.post("/api/ops/maintenance")
    assert r_maint.status_code == 200
    mdata = r_maint.json()
    assert mdata["pruned_rejected_text"] == 2
    assert mdata["summary"]["pruned_rejected_text"] == 2
    assert db.get_job(rej_rules_id, db_path=fx["db_path"])["raw_text"] == ""
    assert db.get_job(rej_llm_id, db_path=fx["db_path"])["raw_text"] == ""
    assert db.get_job(fx["job1_id"], db_path=fx["db_path"])["raw_text"] != ""


def test_dashboard_answer_pool_crud_and_aliases(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Create Human entry via /api/answer-pool and Auto entry via /api/answer-vault alias
    r_human = client.post(
        "/api/answer-pool",
        json={
            "question_text": "Are you legally authorized to work in Canada?",
            "answer_text": "Yes, permanent resident.",
            "tag": "Human",
        },
    )
    assert r_human.status_code == 200
    human_entry = r_human.json()
    assert human_entry["tag"] == "Human"
    assert human_entry["question_normalized"] == db.normalize_question_text(
        "Are you legally authorized to work in Canada?"
    )

    r_auto = client.post(
        "/api/answer-vault",
        json={
            "question_text": "Why do you want to join our team?",
            "answer_text": "Drafted reason based on resume bank.",
            "tag": "Auto",
        },
    )
    assert r_auto.status_code == 200
    auto_entry = r_auto.json()
    assert auto_entry["tag"] == "Auto"

    # Reject empty / sentinel / invalid tag on POST
    for bad_payload in (
        {"question_text": "", "answer_text": "Valid"},
        {"question_text": "***", "answer_text": "Valid"},
        {"question_text": "Valid question", "answer_text": "   "},
        {"question_text": "Valid question", "answer_text": "FILL_ME"},
        {"question_text": "Valid question", "answer_text": "PAUSE_FOR_HUMAN"},
        {"question_text": "Valid question", "answer_text": "Valid", "tag": "Bogus"},
    ):
        assert client.post("/api/answer-pool", json=bad_payload).status_code == 422

    # GET returns items, total, counts; Auto ordered before Human; q/search/tag filters work
    r_all = client.get("/api/answer-pool")
    assert r_all.status_code == 200
    all_data = r_all.json()
    assert all_data["total"] == 2
    assert all_data["counts"] == {"total": 2, "human": 1, "auto": 1}
    assert [it["id"] for it in all_data["items"]] == [auto_entry["id"], human_entry["id"]]

    r_alias_q = client.get("/api/answer-vault?q=Canada")
    assert r_alias_q.status_code == 200
    assert r_alias_q.json()["total"] == 1
    assert r_alias_q.json()["items"][0]["id"] == human_entry["id"]

    r_search = client.get("/api/answer-pool?search=Drafted")
    assert r_search.status_code == 200
    assert r_search.json()["total"] == 1
    assert r_search.json()["items"][0]["id"] == auto_entry["id"]

    r_tag_human = client.get("/api/answer-pool?tag=Human")
    assert r_tag_human.status_code == 200
    assert [it["id"] for it in r_tag_human.json()["items"]] == [human_entry["id"]]
    assert r_tag_human.json()["counts"] == {"total": 2, "human": 1, "auto": 1}

    r_tag_auto = client.get("/api/answer-pool?tag=Auto")
    assert r_tag_auto.status_code == 200
    assert [it["id"] for it in r_tag_auto.json()["items"]] == [auto_entry["id"]]

    assert client.get("/api/answer-pool?tag=InvalidTag").status_code == 422

    # PUT promotes Auto -> Human and updates question_text + answer_text
    r_put = client.put(
        f"/api/answer-pool/{auto_entry['id']}",
        json={
            "question_text": "Why do you want to join our engineering team?",
            "answer_text": "Edited human answer.",
        },
    )
    assert r_put.status_code == 200
    promoted = r_put.json()
    assert promoted["tag"] == "Human"
    assert promoted["question_text"] == "Why do you want to join our engineering team?"
    assert promoted["answer_text"] == "Edited human answer."

    # Missing ID -> 404; duplicate normalized question collision -> 422; sentinel/empty -> 422
    assert (
        client.put("/api/answer-pool/99999", json={"answer_text": "Valid"}).status_code
        == 404
    )
    assert (
        client.put(
            f"/api/answer-pool/{promoted['id']}",
            json={
                "question_text": "  are you legally authorized   to work in canada? * ",
                "answer_text": "Colliding question.",
            },
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/answer-pool/{promoted['id']}",
            json={"answer_text": "FILL_ME"},
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/answer-vault/{promoted['id']}",
            json={"answer_text": "PAUSE_FOR_HUMAN"},
        ).status_code
        == 422
    )

    # DELETE via /api/answer-vault alias & /api/answer-pool; missing ID -> 404
    r_del = client.delete(f"/api/answer-vault/{promoted['id']}")
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "id": promoted["id"]}
    assert client.delete(f"/api/answer-pool/{promoted['id']}").status_code == 404
    assert client.get("/api/answer-pool").json()["counts"] == {"total": 1, "human": 1, "auto": 0}


def test_dashboard_settings_syncs_answer_drafting_toggles(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    settings_path = tmp_path / "settings.yaml"
    tpl_settings = Path("templates/config/settings.example.yaml")
    settings_path.write_text(tpl_settings.read_text(encoding="utf-8"), encoding="utf-8")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        settings_path=settings_path,
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Template has enabled: false, auto_draft_on_apply: true; GET syncs auto_draft_on_apply -> false
    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    settings_body = r_get.json()["settings"]
    assert settings_body["answer_drafting"]["enabled"] is False
    assert settings_body["answer_drafting"]["auto_draft_on_apply"] is False

    # PUT with enabled=True forces auto_draft_on_apply=True and persists on disk
    enable_payload = copy.deepcopy(settings_body)
    enable_payload["answer_drafting"]["enabled"] = True
    enable_payload["answer_drafting"]["auto_draft_on_apply"] = False
    r_enable = client.put("/api/settings", json=enable_payload)
    assert r_enable.status_code == 200
    assert r_enable.json()["settings"]["answer_drafting"]["enabled"] is True
    assert r_enable.json()["settings"]["answer_drafting"]["auto_draft_on_apply"] is True

    persisted_on = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert persisted_on["answer_drafting"]["enabled"] is True
    assert persisted_on["answer_drafting"]["auto_draft_on_apply"] is True

    # PUT with enabled=False forces auto_draft_on_apply=False and persists on disk
    disable_payload = copy.deepcopy(r_enable.json()["settings"])
    disable_payload["answer_drafting"]["enabled"] = False
    disable_payload["answer_drafting"]["auto_draft_on_apply"] = True
    r_disable = client.put("/api/settings", json=disable_payload)
    assert r_disable.status_code == 200
    assert r_disable.json()["settings"]["answer_drafting"]["enabled"] is False
    assert r_disable.json()["settings"]["answer_drafting"]["auto_draft_on_apply"] is False

    persisted_off = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert persisted_off["answer_drafting"]["enabled"] is False
    assert persisted_off["answer_drafting"]["auto_draft_on_apply"] is False


def test_dashboard_destructive_reset_endpoints(tmp_path: Path):
    import json
    import os
    import shutil

    from resume_agent.core import ops_utils

    repo_root = Path(__file__).resolve().parents[2]

    def _build_isolated_workspace(ws_root: Path, *, with_templates: bool = False) -> dict[str, Any]:
        if with_templates:
            shutil.copytree(repo_root / "templates", ws_root / "templates")

        user_dir = ws_root / "user_data"
        (user_dir / "config").mkdir(parents=True, exist_ok=True)
        (user_dir / "resume_bank").mkdir(parents=True, exist_ok=True)
        (user_dir / "jobs.txt").write_text("Custom job URL\n", encoding="utf-8")
        (user_dir / "custom_note.txt").write_text("Keep me unless user-data reset\n", encoding="utf-8")
        shutil.copyfile(repo_root / "templates" / "config" / "profile.example.yaml", user_dir / "config" / "profile.yaml")
        prof_data = yaml.safe_load((user_dir / "config" / "profile.yaml").read_text(encoding="utf-8"))
        prof_data["personal"]["full_name"] = "Custom Test Candidate"
        (user_dir / "config" / "profile.yaml").write_text(
            yaml.safe_dump(prof_data, sort_keys=False), encoding="utf-8"
        )
        shutil.copyfile(repo_root / "templates" / "config" / "settings.example.yaml", user_dir / "config" / "settings.yaml")
        shutil.copyfile(repo_root / "templates" / "resume_bank" / "bank.yaml", user_dir / "resume_bank" / "bank.yaml")

        data_dir = ws_root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = data_dir / "jobs.db"
        tailored_dir = ws_root / "tailored_resumes"
        queue_dir = ws_root / "queue"
        sandbox_dir = ws_root / "sandbox"
        digest_dir = data_dir / "digests"
        backup_dir = data_dir / "backups"
        log_dir = data_dir / "logs"
        screenshot_dir = data_dir / "apply_screenshots"
        browser_dir = data_dir / "browser_profile"
        for d in (tailored_dir, queue_dir, sandbox_dir, digest_dir, backup_dir, log_dir, screenshot_dir, browser_dir):
            d.mkdir(parents=True, exist_ok=True)

        (tailored_dir / "resume.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (queue_dir / "job_1.txt").write_text("queued", encoding="utf-8")
        (sandbox_dir / "draft.tex").write_text("tex", encoding="utf-8")
        (digest_dir / "2026-12-01.md").write_text("# Digest", encoding="utf-8")
        (backup_dir / "jobs_bak.db").write_text("bak", encoding="utf-8")
        (log_dir / "pipeline.log").write_text("log", encoding="utf-8")
        (screenshot_dir / "err.png").write_bytes(b"png")
        (browser_dir / "Cookies").write_text("session-cookie", encoding="utf-8")

        db.init_db(db_path)
        job_id, _ = db.upsert_job(
            raw_text="Isolated test SWE posting",
            canonical_url="https://boards.greenhouse.io/isolated/jobs/1",
            company="Isolated Co",
            role="SWE",
            job_id="1",
            ats_type="greenhouse",
            source="manual",
            status="TAILORED",
            db_path=db_path,
        )
        db.update_job_status(job_id, "READY_FOR_REVIEW", note="seeded event", db_path=db_path)
        db.sync_manual_boards(
            [{"company": "Isolated Co", "ats": "greenhouse", "slug": "isolated", "enabled": True}],
            db_path=db_path,
        )
        d_run = db.start_discovery_run("ats_poller", db_path=db_path)
        db.finish_discovery_run(d_run, fetched_count=1, inserted_count=1, db_path=db_path)
        p_run = db.start_pipeline_run("manual", db_path=db_path)
        db.finish_pipeline_run(p_run, status="completed", db_path=db_path)
        db.record_failed_board_candidate("greenhouse", "badslug", db_path=db_path)
        db.upsert_company_override("Isolated Co", "preferred", db_path=db_path)
        db.upsert_pool_answer("Authorized to work?", "Yes", tag="Human", db_path=db_path)
        db.upsert_pool_answer("Why Isolated Co?", "Great engineering", tag="Auto", db_path=db_path)

        app = dashboard.create_app(
            db_path=db_path,
            settings_path=user_dir / "config" / "settings.yaml",
            profile_path=user_dir / "config" / "profile.yaml",
            tailored_dir=tailored_dir,
            queue_dir=queue_dir,
            digest_dir=digest_dir,
            backup_dir=backup_dir,
            project_root=ws_root,
        )
        return {
            "ws_root": ws_root,
            "user_dir": user_dir,
            "db_path": db_path,
            "tailored_dir": tailored_dir,
            "queue_dir": queue_dir,
            "sandbox_dir": sandbox_dir,
            "digest_dir": digest_dir,
            "backup_dir": backup_dir,
            "log_dir": log_dir,
            "screenshot_dir": screenshot_dir,
            "browser_cookie": browser_dir / "Cookies",
            "lock_path": data_dir / "pipeline.lock",
            "job_id": job_id,
            "client": TestClient(app),
        }

    # 1. All 4 endpoints reject unconfirmed requests (omitted body & confirm=false) with 400 and no side effects
    ws1 = _build_isolated_workspace(tmp_path / "ws_guards")
    c1 = ws1["client"]
    reset_endpoints = (
        "/api/ops/reset/pipeline-data",
        "/api/ops/reset/pipeline-metadata",
        "/api/ops/reset/user-data",
        "/api/ops/reset/answer-pool",
    )
    for ep in reset_endpoints:
        assert c1.post(ep).status_code == 400
        assert c1.post(ep, json={"confirm": False}).status_code == 400

    assert ws1["db_path"].is_file()
    assert db.get_job(ws1["job_id"], db_path=ws1["db_path"]) is not None
    assert db.get_answer_pool_counts(db_path=ws1["db_path"])["total"] == 2
    assert (ws1["user_dir"] / "custom_note.txt").is_file()

    # 2. All 4 endpoints reject with 409 when an active pipeline lock exists (with no side effects)
    ws1["lock_path"].write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    try:
        for ep in reset_endpoints:
            r_locked = c1.post(ep, json={"confirm": True})
            assert r_locked.status_code == 409
    finally:
        ws1["lock_path"].unlink(missing_ok=True)

    assert ws1["db_path"].is_file()
    assert db.get_answer_pool_counts(db_path=ws1["db_path"])["total"] == 2
    assert len(db.fetch_all_boards(include_disabled=True, db_path=ws1["db_path"])) == 1
    assert (ws1["user_dir"] / "custom_note.txt").is_file()

    # 3. Mode 1: POST /api/ops/reset/pipeline-data
    r_pd = c1.post("/api/ops/reset/pipeline-data", json={"confirm": True})
    assert r_pd.status_code == 200
    assert r_pd.json()["reset"] == "pipeline_data"
    assert not ws1["db_path"].exists()
    assert not ws1["tailored_dir"].exists()
    assert not ws1["queue_dir"].exists()
    assert not ws1["sandbox_dir"].exists()
    assert not ws1["digest_dir"].exists()
    assert not ws1["backup_dir"].exists()
    assert not ws1["log_dir"].exists()
    assert not ws1["screenshot_dir"].exists()
    assert ws1["browser_cookie"].read_text(encoding="utf-8") == "session-cookie"
    assert (ws1["user_dir"] / "custom_note.txt").read_text(encoding="utf-8") == "Keep me unless user-data reset\n"

    # 4. Mode 2: POST /api/ops/reset/pipeline-metadata
    ws2 = _build_isolated_workspace(tmp_path / "ws_meta")
    r_pm = ws2["client"].post("/api/ops/reset/pipeline-metadata", json={"confirm": True})
    assert r_pm.status_code == 200
    pm_data = r_pm.json()
    assert pm_data["reset"] == "pipeline_metadata"
    assert pm_data["total_deleted"] > 0
    import sqlite3

    conn = sqlite3.connect(str(ws2["db_path"]))
    try:
        meta_counts = {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in db._PIPELINE_METADATA_TABLES
        }
    finally:
        conn.close()
    assert meta_counts == {t: 0 for t in db._PIPELINE_METADATA_TABLES}
    assert db.get_job(ws2["job_id"], db_path=ws2["db_path"]) is not None
    assert db.get_answer_pool_counts(db_path=ws2["db_path"])["total"] == 2
    assert (ws2["user_dir"] / "custom_note.txt").is_file()

    # 5. Mode 3: POST /api/ops/reset/answer-pool
    r_ap = ws2["client"].post("/api/ops/reset/answer-pool", json={"confirm": True})
    assert r_ap.status_code == 200
    assert r_ap.json() == {"reset": "answer_pool", "deleted_count": 2}
    assert db.get_answer_pool_counts(db_path=ws2["db_path"]) == {"total": 0, "human": 0, "auto": 0}
    assert db.get_job(ws2["job_id"], db_path=ws2["db_path"]) is not None
    assert (ws2["user_dir"] / "custom_note.txt").is_file()

    # 6. Mode 4: POST /api/ops/reset/user-data restores blank template files in tmp_path without touching repo user_data/
    ws3 = _build_isolated_workspace(tmp_path / "ws_userdata", with_templates=True)
    r_ud = ws3["client"].post("/api/ops/reset/user-data", json={"confirm": True})
    assert r_ud.status_code == 200
    ud_data = r_ud.json()
    assert ud_data["reset"] == "user_data"
    assert ud_data["errors"] == []
    assert len(ud_data["restored_files"]) > 0
    assert all(
        Path(p).resolve().is_relative_to(ws3["user_dir"].resolve())
        for p in ud_data["restored_files"]
    )
    assert not ws3["db_path"].exists()
    assert not ws3["tailored_dir"].exists()
    assert not (ws3["user_dir"] / "custom_note.txt").exists()
    assert ws3["browser_cookie"].is_file()

    # Restored files match templates/
    assert (ws3["user_dir"] / "jobs.txt").read_text(encoding="utf-8") == (
        repo_root / "templates" / "jobs.example.txt"
    ).read_text(encoding="utf-8")
    assert (ws3["user_dir"] / "config" / "profile.yaml").read_text(encoding="utf-8") == (
        repo_root / "templates" / "config" / "profile.example.yaml"
    ).read_text(encoding="utf-8")
    assert (ws3["user_dir"] / "resume_bank" / "bank.yaml").read_text(encoding="utf-8") == (
        repo_root / "templates" / "resume_bank" / "bank.yaml"
    ).read_text(encoding="utf-8")
    _ = ops_utils  # referenced via lock test semantics

