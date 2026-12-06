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
    assert "Resume &amp; Apply Review Dashboard" in r_index.text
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


def test_dashboard_answers_edit_and_mocked_draft(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    llm_calls: list[str] = []

    def fake_llm(prompt: str) -> str:
        llm_calls.append(prompt)
        return "I enjoy building reliable Python services — and SQLite pipelines."

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        tailored_dir=fx["tailored_dir"],
        csv_path=fx["csv_path"],
        project_root=tmp_path,
        llm_client=fake_llm,
    )
    client = TestClient(app)

    # Update answer -> promotes to human
    r_put = client.put(
        f"/api/answers/{fx['ans2_id']}",
        json={"answer_text": "Python and SQL"},
    )
    assert r_put.status_code == 200
    ans2 = r_put.json()
    assert ans2["answer_text"] == "Python and SQL"
    assert ans2["source"] == "human"

    assert client.put("/api/answers/99999", json={"answer_text": "x"}).status_code == 404

    # Draft unanswered questions for job1 via mocked llm_client
    r_draft = client.post(
        f"/api/jobs/{fx['job1_id']}/draft-answers",
        json={"force": False},
    )
    assert r_draft.status_code == 200
    payload = r_draft.json()
    assert payload["job_id"] == fx["job1_id"]
    assert payload["draft_result"]["counts"]["drafted"] == 1
    assert payload["draft_result"]["counts"]["skipped"] == 1
    assert len(llm_calls) == 1

    answers_by_id = {a["id"]: a for a in payload["answers"]}
    assert answers_by_id[fx["ans1_id"]]["source"] == "llm_draft"
    assert "—" not in answers_by_id[fx["ans1_id"]]["answer_text"]
    # Existing human answer was preserved
    assert answers_by_id[fx["ans2_id"]]["answer_text"] == "Python and SQL"
    assert answers_by_id[fx["ans2_id"]]["source"] == "human"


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
    assert argv[3] == str((tmp_path / "apply_batch.bat").resolve())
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
    app_js = (Path(__file__).resolve().parent.parent / "resume_agent" / "ops" / "dashboard_static" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '"X-Resume-Agent-CSRF": "1"' in app_js
