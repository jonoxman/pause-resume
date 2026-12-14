from __future__ import annotations

import csv
import io
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient

from resume_agent import PROJECT_ROOT
from resume_agent.apply.llm_client import LLMClientError
from resume_agent.core import config_loader, db
from resume_agent.discovery import resume_parser
from resume_agent.filtering import fit_recalculator
from resume_agent.ops import dashboard, routes_jobs_sources


class _FakeLLM:
    def __init__(self, responses: list[str] | str | Exception) -> None:
        if isinstance(responses, Exception):
            self._error: Exception | None = responses
            self._responses: list[str] = []
        elif isinstance(responses, str):
            self._error = None
            self._responses = [responses]
        else:
            self._error = None
            self._responses = list(responses)
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


def _make_isolated_env(tmp_path: Path) -> dict[str, Path]:
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    bank_dir = user_dir / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    for name in ("profile", "filters", "sources", "settings"):
        shutil.copy2(
            PROJECT_ROOT / "templates" / "config" / f"{name}.example.yaml",
            cfg_dir / f"{name}.yaml",
        )
    return {
        "project_root": tmp_path,
        "user_dir": user_dir,
        "db_path": tmp_path / "data" / "jobs.db",
        "bank_dir": bank_dir,
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "settings_path": cfg_dir / "settings.yaml",
        "jobs_file": user_dir / "jobs.txt",
        "prompts_dir": tmp_path / "data" / "prompts",
        "queue_dir": tmp_path / "queue",
        "tailored_dir": tmp_path / "tailored_resumes",
        "csv_path": tmp_path / "batch_summary.csv",
    }


def _make_client(
    env: dict[str, Path],
    *,
    llm_client: Any = None,
    popen_fn: Any = None,
) -> tuple[TestClient, list[list[str]], list[dict[str, Any]]]:
    spawned_cmds: list[list[str]] = []
    spawned_kwargs: list[dict[str, Any]] = []

    def _default_popen(cmd, **kwargs):
        spawned_cmds.append(list(cmd))
        spawned_kwargs.append(dict(kwargs))
        return type("FakeProc", (), {"pid": 9876})()

    app = dashboard.create_app(
        db_path=env["db_path"],
        settings_path=env["settings_path"],
        profile_path=env["profile_path"],
        filters_path=env["filters_path"],
        sources_path=env["sources_path"],
        resume_bank_dir=env["bank_dir"],
        tailored_dir=env["tailored_dir"],
        queue_dir=env["queue_dir"],
        csv_path=env["csv_path"],
        project_root=env["project_root"],
        jobs_file=env["jobs_file"],
        prompts_dir=env["prompts_dir"],
        llm_client=llm_client,
        popen_fn=popen_fn if popen_fn is not None else _default_popen,
    )
    return TestClient(app), spawned_cmds, spawned_kwargs


def _create_legacy_db_missing_new_columns(db_file: Path, *, legacy_check_constraints: bool) -> None:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file))
    if legacy_check_constraints:
        status_check = "CHECK (status IN ('DISCOVERED', 'PREFILTER_PASSED', 'REJECTED_RULES', 'REJECTED_LLM', 'TAILORED'))"
        ats_check = "DEFAULT 'unknown' CHECK (ats_type IN ('greenhouse', 'lever', 'ashby', 'workday', 'custom', 'unknown'))"
    else:
        status_sql = ", ".join(f"'{s}'" for s in db.ALLOWED_STATUSES)
        ats_sql = ", ".join(f"'{a}'" for a in db.ALLOWED_ATS_TYPES)
        status_check = f"CHECK (status IN ({status_sql}))"
        ats_check = f"DEFAULT 'unknown' CHECK (ats_type IN ({ats_sql}))"

    conn.executescript(
        f"""
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY,
            dedupe_key TEXT UNIQUE NOT NULL,
            canonical_url TEXT,
            company TEXT,
            role TEXT,
            job_id TEXT,
            ats_type TEXT {ats_check},
            source TEXT,
            raw_text TEXT NOT NULL,
            status TEXT NOT NULL {status_check},
            fit_score INTEGER,
            fit_reason TEXT,
            tailored_tex_path TEXT,
            tailored_pdf_path TEXT,
            apply_url TEXT,
            location TEXT,
            workplace_type TEXT,
            requires_login INTEGER NOT NULL DEFAULT 0,
            last_checked_at TEXT,
            stale_reason TEXT,
            applied_at TEXT,
            follow_up_at TEXT,
            interview_stage TEXT,
            outcome_notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO jobs (
            id, dedupe_key, canonical_url, company, role, ats_type, raw_text,
            status, fit_score, fit_reason, created_at, updated_at
        ) VALUES (
            1, 'legacy-1', 'https://boards.greenhouse.io/acme/jobs/1', 'Acme', 'ML Engineer',
            'greenhouse', 'Python PyTorch FastAPI', 'REJECTED_LLM', 5, 'Legacy LLM reason',
            '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# 1. Idempotent DB Migrations (fresh & legacy DBs)
# ---------------------------------------------------------------------------


def test_init_db_idempotent_on_fresh_db(tmp_path: Path) -> None:
    db_file = tmp_path / "fresh.db"
    db.init_db(db_file)
    db.init_db(db_file)

    # Clear cache to ensure uncached re-execution against an already-migrated DB is also idempotent
    db._INITIALIZED_DB_CACHE.clear()
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        cols = {r["name"]: r["type"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    finally:
        conn.close()

    assert "resume_match_score" in cols
    assert "deterministic_fit_reason" in cols
    assert "user_notes" in cols
    assert "follow_up_date" in cols


@pytest.mark.parametrize("legacy_check_constraints", [False, True])
def test_init_db_idempotent_on_legacy_db_missing_four_columns(
    tmp_path: Path,
    legacy_check_constraints: bool,
) -> None:
    db_file = tmp_path / f"legacy_{legacy_check_constraints}.db"
    _create_legacy_db_missing_new_columns(db_file, legacy_check_constraints=legacy_check_constraints)

    # Confirm the 4 columns do NOT exist before migration
    pre_conn = sqlite3.connect(str(db_file))
    pre_cols = {r[1] for r in pre_conn.execute("PRAGMA table_info(jobs)").fetchall()}
    pre_conn.close()
    assert {"resume_match_score", "deterministic_fit_reason", "user_notes", "follow_up_date"}.isdisjoint(pre_cols)

    # Run init_db twice (plus once with cache cleared to exercise ALTER TABLE guard)
    db.init_db(db_file)
    db._INITIALIZED_DB_CACHE.clear()
    db.init_db(db_file)
    db.init_db(db_file)

    post_conn = db.get_connection(db_file)
    try:
        post_cols = {r["name"] for r in post_conn.execute("PRAGMA table_info(jobs)").fetchall()}
    finally:
        post_conn.close()

    assert {"resume_match_score", "deterministic_fit_reason", "user_notes", "follow_up_date"}.issubset(post_cols)

    preserved = db.get_job(1, db_path=db_file)
    assert preserved is not None
    assert preserved["company"] == "Acme"
    assert preserved["role"] == "ML Engineer"
    assert preserved["status"] == "REJECTED_LLM"
    assert preserved["fit_score"] == 5
    assert preserved["fit_reason"] == "Legacy LLM reason"
    assert preserved["resume_match_score"] is None
    assert preserved["deterministic_fit_reason"] is None
    assert preserved["user_notes"] is None
    assert preserved["follow_up_date"] is None


# ---------------------------------------------------------------------------
# 2. Deterministic Fit Recalculation
# ---------------------------------------------------------------------------


def test_recalculate_deterministic_fit_preserves_llm_score_and_reason(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    db_file = env["db_path"]

    jid, _ = db.upsert_job(
        raw_text="Build Python, PyTorch, FastAPI, Docker, and PostgreSQL evaluation harnesses.",
        company="EvalLab",
        role="ML Engineer",
        status="REJECTED_LLM",
        db_path=db_file,
    )
    db.update_job_status(jid, "REJECTED_LLM", fit_score=4, fit_reason="Original LLM reason", db_path=db_file)

    # Path-based call
    res = fit_recalculator.recalculate_deterministic_fit(
        db_file,
        jid,
        config={
            "resume_bank_dir": env["bank_dir"],
            "filters_path": env["filters_path"],
            "profile_path": env["profile_path"],
        },
    )
    assert 1 <= res["resume_match_score"] <= 10
    assert isinstance(res["resume_match_score"], int)
    assert "BM25=" in res["deterministic_fit_reason"]
    assert "Skills=" in res["deterministic_fit_reason"]
    assert res["job"]["fit_score"] == 4
    assert res["job"]["fit_reason"] == "Original LLM reason"
    assert res["job"]["status"] == "REJECTED_LLM"

    # Connection-based call also preserves LLM fields
    conn = db.get_connection(db_file)
    try:
        res_conn = fit_recalculator.recalculate_deterministic_fit(
            conn,
            jid,
            config={
                "resume_bank_dir": env["bank_dir"],
                "filters_path": env["filters_path"],
                "profile_path": env["profile_path"],
            },
        )
    finally:
        conn.close()
    assert res_conn["job"]["fit_score"] == 4
    assert res_conn["job"]["fit_reason"] == "Original LLM reason"


def test_recalculate_deterministic_fit_missing_bank_and_unknown_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _make_isolated_env(tmp_path)
    db_file = env["db_path"]

    jid, _ = db.upsert_job(
        raw_text="Python FastAPI backend developer.",
        company="NullBankCo",
        role="SWE",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    db.update_job_status(jid, "PREFILTER_PASSED", fit_score=8, fit_reason="Keep me", db_path=db_file)

    # Unknown job raises KeyError
    with pytest.raises(KeyError):
        fit_recalculator.recalculate_deterministic_fit(
            db_file,
            999999,
            config={"resume_bank_dir": env["bank_dir"]},
        )

    # Explicit non-existent resume_bank_dir raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        fit_recalculator.recalculate_deterministic_fit(
            db_file,
            jid,
            config={"resume_bank_dir": tmp_path / "does_not_exist"},
        )

    # When default bank is absent and no explicit dir given, gracefully falls back to 1 (minimum 1-10 scale)
    monkeypatch.setattr(
        config_loader,
        "get_default_resume_bank_dir",
        lambda: tmp_path / "missing_default_bank",
    )
    fallback = fit_recalculator.recalculate_deterministic_fit(db_file, jid, config={})
    assert fallback["resume_match_score"] == 1
    assert "Resume bank not found" in fallback["deterministic_fit_reason"]
    assert fallback["job"]["fit_score"] == 8
    assert fallback["job"]["fit_reason"] == "Keep me"


def test_format_deterministic_reason_truncates_extra_skills_and_zero_skills() -> None:
    many = fit_recalculator._format_deterministic_reason(
        {
            "score": 0.85,
            "bm25_norm": 0.8,
            "skill_norm": 1.0,
            "matched_skills": [f"skill{i}" for i in range(11)],
            "skill_target": 8,
        },
        rule_eval=("PREFILTER_PASSED", "Matched role rules"),
    )
    assert "+3 more" in many
    assert "Prefilter PREFILTER_PASSED: Matched role rules" in many

    zero = fit_recalculator._format_deterministic_reason(
        {
            "score": 0.1,
            "bm25_norm": 0.15,
            "skill_norm": 0.0,
            "matched_skills": [],
            "skill_target": 8,
        }
    )
    assert "0/8 matched" in zero
    assert "Prefilter" not in zero


def test_endpoint_deterministic_fit_404_and_preserves_llm(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Python PyTorch distributed systems.",
        company="DetCo",
        role="ML Eng",
        status="SUBMITTED",
        db_path=env["db_path"],
    )
    db.update_job_status(jid, "SUBMITTED", fit_score=9, fit_reason="Applied strong fit", db_path=env["db_path"])

    client, _, _ = _make_client(env)
    resp = client.post(f"/api/jobs/{jid}/fit/deterministic")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["resume_match_score"] > 0.0
    assert body["job"]["fit_score"] == 9
    assert body["job"]["fit_reason"] == "Applied strong fit"
    assert body["job"]["status"] == "SUBMITTED"

    assert client.post("/api/jobs/404404/fit/deterministic").status_code == 404


# ---------------------------------------------------------------------------
# 3. LLM Fit Recalculation & Status Upgrade/No-Downgrade Rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("initial_status", ["REJECTED_LLM", "REJECTED_RULES"])
@pytest.mark.parametrize("new_score", [7, 9])
def test_recalculate_llm_fit_upgrades_rejected_job_at_or_above_threshold(
    tmp_path: Path,
    initial_status: str,
    new_score: int,
) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Python ML Engineer role.",
        company="UpCo",
        role="ML Engineer",
        status=initial_status,
        db_path=env["db_path"],
    )
    db.update_job_status(jid, initial_status, fit_score=4, fit_reason="Old rejection", db_path=env["db_path"])

    fake_llm = _FakeLLM(json.dumps([{"db_id": jid, "score": new_score, "reason": "Upgraded fit"}]))
    client, _, _ = _make_client(env, llm_client=fake_llm)

    resp = client.post(f"/api/jobs/{jid}/fit/llm")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["fit_score"] == new_score
    assert data["fit_reason"] == "Upgraded fit"
    assert data["status_upgraded"] is True
    assert data["job"]["status"] == "AI_FILTER_PASSED"

    detail = db.get_job_detail(jid, db_path=env["db_path"])
    assert detail is not None
    assert any(ev["old_status"] == initial_status and ev["new_status"] == "AI_FILTER_PASSED" for ev in detail["events"])


@pytest.mark.parametrize("initial_status", ["REJECTED_LLM", "REJECTED_RULES"])
def test_recalculate_llm_fit_rejected_below_threshold_stays_rejected(
    tmp_path: Path,
    initial_status: str,
) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="PHP WordPress developer.",
        company="LowCo",
        role="Web Dev",
        status=initial_status,
        db_path=env["db_path"],
    )
    db.update_job_status(jid, initial_status, fit_score=2, fit_reason="Mismatch", db_path=env["db_path"])

    fake_llm = _FakeLLM(json.dumps([{"db_id": jid, "score": 6, "reason": "Still below threshold"}]))
    client, _, _ = _make_client(env, llm_client=fake_llm)

    resp = client.post(f"/api/jobs/{jid}/fit/llm")
    assert resp.status_code == 200
    data = resp.json()
    assert data["fit_score"] == 6
    assert data["fit_reason"] == "Still below threshold"
    assert data["status_upgraded"] is False
    assert data["job"]["status"] == initial_status


@pytest.mark.parametrize(
    "accepted_status",
    [
        "AI_FILTER_PASSED",
        "READY_FOR_REVIEW",
        "TAILORED",
        "SUBMITTED",
        "SCREENING",
        "INTERVIEWING",
        "OFFER",
    ],
)
def test_recalculate_llm_fit_never_downgrades_already_accepted_status(
    tmp_path: Path,
    accepted_status: str,
) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Distributed systems engineer.",
        company="KeepCo",
        role="Backend Eng",
        status=accepted_status,
        db_path=env["db_path"],
    )
    db.update_job_status(jid, accepted_status, fit_score=9, fit_reason="Originally great", db_path=env["db_path"])

    fake_llm = _FakeLLM(json.dumps({"db_id": jid, "score": 2, "reason": "Harsh rescore"}))
    client, _, _ = _make_client(env, llm_client=fake_llm)

    resp = client.post(f"/api/jobs/{jid}/fit/llm")
    assert resp.status_code == 200
    data = resp.json()
    assert data["fit_score"] == 2
    assert data["fit_reason"] == "Harsh rescore"
    assert data["status_upgraded"] is False
    assert data["job"]["status"] == accepted_status


def test_recalculate_llm_fit_parsing_clamping_and_error_paths(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="ML Engineer",
        company="ParseCo",
        role="ML",
        status="PREFILTER_PASSED",
        db_path=env["db_path"],
    )

    # Markdown code fence + score > 10 clamped to 10
    fenced = _FakeLLM(f"```json\n{{\"db_id\": {jid}, \"score\": 99, \"reason\": \"Over top\"}}\n```")
    res_high = fit_recalculator.recalculate_llm_fit(
        env["db_path"],
        jid,
        config={"resume_bank_dir": env["bank_dir"], "llm_client": fenced},
    )
    assert res_high["fit_score"] == 10
    assert res_high["status_upgraded"] is True
    assert res_high["job"]["status"] == "AI_FILTER_PASSED"

    # Score < 1 clamped to 1
    low_llm = _FakeLLM(json.dumps([{"db_id": jid, "score": -3, "reason": "Clamped low"}]))
    res_low = fit_recalculator.recalculate_llm_fit(
        env["db_path"],
        jid,
        config={"resume_bank_dir": env["bank_dir"], "llm_client": low_llm},
    )
    assert res_low["fit_score"] == 1

    # Unknown job ID -> 404 on endpoint
    client_ok, _, _ = _make_client(env, llm_client=low_llm)
    assert client_ok.post("/api/jobs/999999/fit/llm").status_code == 404

    # Invalid JSON from LLM -> 422 on endpoint
    bad_json_client, _, _ = _make_client(env, llm_client=_FakeLLM("not json at all"))
    assert bad_json_client.post(f"/api/jobs/{jid}/fit/llm").status_code == 422

    # LLMClientError -> 422 on endpoint
    err_client, _, _ = _make_client(env, llm_client=_FakeLLM(LLMClientError("CLI failed")))
    assert err_client.post(f"/api/jobs/{jid}/fit/llm").status_code == 422


# ---------------------------------------------------------------------------
# 4. PATCH /api/jobs/{id}/notes & persistence across GET /api/jobs/{id}
# ---------------------------------------------------------------------------


def test_patch_job_notes_save_partial_clear_persist_and_errors(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Backend role",
        company="NoteCo",
        role="SWE",
        status="PREFILTER_PASSED",
        db_path=env["db_path"],
    )
    client, _, _ = _make_client(env)

    # Save both fields
    r1 = client.patch(
        f"/api/jobs/{jid}/notes",
        json={"user_notes": "Follow up with Jane", "follow_up_date": "2026-12-30"},
    )
    assert r1.status_code == 200
    assert r1.json()["ok"] is True
    assert r1.json()["job"]["user_notes"] == "Follow up with Jane"
    assert r1.json()["job"]["follow_up_date"] == "2026-12-30"

    # Verify persistence across GET /api/jobs/{id}
    g1 = client.get(f"/api/jobs/{jid}")
    assert g1.status_code == 200
    assert g1.json()["user_notes"] == "Follow up with Jane"
    assert g1.json()["follow_up_date"] == "2026-12-30"

    # Partial update: only user_notes preserves follow_up_date
    r2 = client.patch(f"/api/jobs/{jid}/notes", json={"user_notes": "Updated note"})
    assert r2.status_code == 200
    assert r2.json()["job"]["user_notes"] == "Updated note"
    assert r2.json()["job"]["follow_up_date"] == "2026-12-30"

    # Partial update: only follow_up_date preserves user_notes
    r3 = client.patch(f"/api/jobs/{jid}/notes", json={"follow_up_date": "2027-01-05"})
    assert r3.status_code == 200
    assert r3.json()["job"]["user_notes"] == "Updated note"
    assert r3.json()["job"]["follow_up_date"] == "2027-01-05"

    # Clear both via empty / whitespace strings
    r4 = client.patch(
        f"/api/jobs/{jid}/notes",
        json={"user_notes": "   ", "follow_up_date": ""},
    )
    assert r4.status_code == 200
    assert r4.json()["job"]["user_notes"] is None
    assert r4.json()["job"]["follow_up_date"] is None

    g2 = client.get(f"/api/jobs/{jid}")
    assert g2.status_code == 200
    assert g2.json()["user_notes"] is None
    assert g2.json()["follow_up_date"] is None

    # Invalid follow_up_date -> 422
    assert client.patch(f"/api/jobs/{jid}/notes", json={"follow_up_date": "12/30/2026"}).status_code == 422
    assert client.patch(f"/api/jobs/{jid}/notes", json={"follow_up_date": "2026-02-30"}).status_code == 422

    # Missing job -> 404
    assert client.patch("/api/jobs/999999/notes", json={"user_notes": "hi"}).status_code == 404


# ---------------------------------------------------------------------------
# 5. POST /api/jobs/bulk-action
# ---------------------------------------------------------------------------


def test_bulk_job_action_skip_defer_delete_tailor_and_validation(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    j1, _ = db.upsert_job(raw_text="Role 1", company="C1", role="R1", status="DISCOVERED", db_path=env["db_path"])
    j2, _ = db.upsert_job(raw_text="Role 2", company="C2", role="R2", status="PREFILTER_PASSED", db_path=env["db_path"])
    j3, _ = db.upsert_job(raw_text="Role 3", company="C3", role="R3", status="DISCOVERED", db_path=env["db_path"])

    client, spawned_cmds, spawned_kwargs = _make_client(env)

    # Empty list -> 422
    assert client.post("/api/jobs/bulk-action", json={"job_ids": [], "action": "skip"}).status_code == 422
    # Invalid action -> 422
    assert client.post("/api/jobs/bulk-action", json={"job_ids": [j1], "action": "archive"}).status_code == 422
    assert client.post("/api/jobs/bulk-action", json={"job_ids": [j1], "action": ""}).status_code == 422

    # Tailor with duplicate IDs & nonexistent ID -> stages unique existing jobs and invokes popen_fn once
    r_tailor = client.post(
        "/api/jobs/bulk-action",
        json={"job_ids": [j1, j1, j2, 999999], "action": "tailor"},
    )
    assert r_tailor.status_code == 200
    assert r_tailor.json()["ok"] is True
    assert r_tailor.json()["affected"] == 2
    assert (env["queue_dir"] / f"job_{j1}.txt").is_file()
    assert (env["queue_dir"] / f"job_{j2}.txt").is_file()
    assert (env["queue_dir"] / "filter_context.txt").is_file()
    assert len(spawned_cmds) == 1
    assert "resume_agent.tailoring.run_agent" in spawned_cmds[0]
    assert "--settings-path" in spawned_cmds[0]
    assert spawned_kwargs[0]["cwd"] == str(env["project_root"].resolve())

    # Tailor when no jobs match -> affected=0 and popen_fn NOT called again
    r_tailor_none = client.post("/api/jobs/bulk-action", json={"job_ids": [888888], "action": "tailor"})
    assert r_tailor_none.status_code == 200
    assert r_tailor_none.json()["affected"] == 0
    assert len(spawned_cmds) == 1

    # Skip (case-insensitive + whitespace)
    r_skip = client.post("/api/jobs/bulk-action", json={"job_ids": [j1, j1, 999999], "action": " SKIP "})
    assert r_skip.status_code == 200
    assert r_skip.json()["affected"] == 1
    assert db.get_job(j1, db_path=env["db_path"])["status"] == "CLOSED_OR_SKIPPED"

    # Defer
    r_defer = client.post("/api/jobs/bulk-action", json={"job_ids": [j2, j3], "action": "defer"})
    assert r_defer.status_code == 200
    assert r_defer.json()["affected"] == 2
    assert db.get_job(j2, db_path=env["db_path"])["status"] == "READY_FOR_REVIEW"
    assert db.get_job(j3, db_path=env["db_path"])["status"] == "READY_FOR_REVIEW"

    # Delete
    r_del = client.post("/api/jobs/bulk-action", json={"job_ids": [j1, j3], "action": "delete"})
    assert r_del.status_code == 200
    assert r_del.json()["affected"] == 2
    assert db.get_job(j1, db_path=env["db_path"]) is None
    assert db.get_job(j3, db_path=env["db_path"]) is None
    assert db.get_job(j2, db_path=env["db_path"]) is not None


# ---------------------------------------------------------------------------
# 6. GET /api/jobs/export.csv
# ---------------------------------------------------------------------------


def test_export_jobs_csv_headers_quoting_and_filters(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)

    j1, _ = db.upsert_job(
        raw_text="Role one",
        canonical_url="https://boards.greenhouse.io/alpha/jobs/1",
        company="Alpha, Inc.",
        role='Senior "ML" Engineer,\nPlatform',
        location="Toronto, ON",
        status="PREFILTER_PASSED",
        db_path=env["db_path"],
    )
    db.update_job_status(j1, "PREFILTER_PASSED", fit_score=9, fit_reason="Great", db_path=env["db_path"])
    db.update_job_notes(j1, user_notes="Line 1,\nLine 2 \"quoted\"", follow_up_date="2026-12-25", db_path=env["db_path"])

    j2, _ = db.upsert_job(
        raw_text="Role two",
        canonical_url="https://jobs.lever.co/beta/2",
        company="=BetaCorp",
        role="Backend SWE",
        location="Remote",
        status="SUBMITTED",
        db_path=env["db_path"],
    )
    db.update_job_status(j2, "SUBMITTED", fit_score=6, fit_reason="Okay", db_path=env["db_path"])

    client, _, _ = _make_client(env)

    # Full export: check headers, BOM, quoting of commas/newlines/quotes, formula neutralization
    r_all = client.get("/api/jobs/export.csv")
    assert r_all.status_code == 200
    assert r_all.headers["content-type"].startswith("text/csv")
    assert r_all.headers["content-disposition"] == 'attachment; filename="jobs_export.csv"'
    assert r_all.content.startswith(b"\xef\xbb\xbf")

    rows = list(csv.DictReader(io.StringIO(r_all.content.decode("utf-8-sig"))))
    assert len(rows) == 2
    by_id = {r["id"]: r for r in rows}
    assert by_id[str(j1)]["company"] == "Alpha, Inc."
    assert by_id[str(j1)]["title"] == 'Senior "ML" Engineer,\nPlatform'
    assert by_id[str(j1)]["user_notes"] == 'Line 1,\nLine 2 "quoted"'
    assert by_id[str(j1)]["follow_up_date"] == "2026-12-25"
    assert by_id[str(j2)]["company"] == "'=BetaCorp"

    # Filter by status
    r_status = client.get("/api/jobs/export.csv", params={"status": "SUBMITTED"})
    status_rows = list(csv.DictReader(io.StringIO(r_status.content.decode("utf-8-sig"))))
    assert [r["id"] for r in status_rows] == [str(j2)]

    # Filter by min_fit
    r_fit = client.get("/api/jobs/export.csv", params={"min_fit": 8})
    fit_rows = list(csv.DictReader(io.StringIO(r_fit.content.decode("utf-8-sig"))))
    assert [r["id"] for r in fit_rows] == [str(j1)]

    # Filter by search (matching user_notes)
    r_search = client.get("/api/jobs/export.csv", params={"search": "Line 2"})
    search_rows = list(csv.DictReader(io.StringIO(r_search.content.decode("utf-8-sig"))))
    assert [r["id"] for r in search_rows] == [str(j1)]

    # Empty filter result still returns valid CSV header
    r_empty = client.get("/api/jobs/export.csv", params={"search": "NoSuchMatchXYZ"})
    assert r_empty.status_code == 200
    assert list(csv.DictReader(io.StringIO(r_empty.content.decode("utf-8-sig")))) == []


# ---------------------------------------------------------------------------
# 7. Manual Jobs GET / PUT / POST import (isolated to tmp_path)
# ---------------------------------------------------------------------------


def test_manual_jobs_missing_file_resilience_write_and_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _make_isolated_env(tmp_path)
    # Also guard default jobs_file lookup in case anything reaches it
    monkeypatch.setattr(config_loader, "get_default_jobs_file", lambda: env["jobs_file"])

    # Pre-seed an existing job so we exercise duplicate skipping
    db.upsert_job(
        raw_text="Existing job",
        canonical_url="https://boards.greenhouse.io/existing/jobs/10",
        company="ExistingCo",
        role="SWE",
        db_path=env["db_path"],
    )

    client, _, _ = _make_client(env)

    # Missing file GET & import
    r_get_missing = client.get("/api/sources/manual-jobs")
    assert r_get_missing.status_code == 200
    assert r_get_missing.json() == {"content": "", "line_count": 0}
    assert not env["jobs_file"].exists()

    r_imp_missing = client.post("/api/sources/manual-jobs/import")
    assert r_imp_missing.status_code == 200
    assert r_imp_missing.json() == {"ok": True, "imported": 0, "skipped": 0, "errors": []}

    # PUT empty content
    r_put_empty = client.put("/api/sources/manual-jobs", json={"content": "   \n"})
    assert r_put_empty.status_code == 200
    assert r_put_empty.json() == {"ok": True, "line_count": 1}
    r_imp_ws = client.post("/api/sources/manual-jobs/import")
    assert r_imp_ws.status_code == 200
    assert r_imp_ws.json() == {"ok": True, "imported": 0, "skipped": 0, "errors": []}

    # PUT mixed URLs (1 new, 1 duplicate, 1 failing fetch)
    payload = "\n".join(
        [
            "https://boards.greenhouse.io/newco/jobs/200",
            "https://boards.greenhouse.io/existing/jobs/10",
            "https://boards.greenhouse.io/failco/jobs/404",
        ]
    )
    r_put = client.put("/api/sources/manual-jobs", json={"content": payload})
    assert r_put.status_code == 200
    assert r_put.json() == {"ok": True, "line_count": 3}

    r_get = client.get("/api/sources/manual-jobs")
    assert r_get.status_code == 200
    assert r_get.json() == {"content": payload, "line_count": 3}

    def fake_fetch(url: str) -> dict[str, Any] | None:
        if "newco" in url:
            return {
                "company": "NewCo",
                "role": "Backend Engineer",
                "job_id": "200",
                "location": "Remote",
                "canonical_url": "https://boards.greenhouse.io/newco/jobs/200",
                "raw_text": "Company: NewCo\nRole: Backend Engineer\n\nPython FastAPI SQL.",
            }
        if "existing" in url:
            return {
                "company": "ExistingCo",
                "role": "SWE",
                "job_id": "10",
                "location": "Remote",
                "canonical_url": "https://boards.greenhouse.io/existing/jobs/10",
                "raw_text": "Existing job",
            }
        return None

    with patch("resume_agent.discovery.prep_queue._fetch_ats_posting", side_effect=fake_fetch):
        r_imp = client.post("/api/sources/manual-jobs/import")

    assert r_imp.status_code == 200
    imp = r_imp.json()
    assert imp["ok"] is True
    assert imp["imported"] == 1
    assert imp["skipped"] == 1
    assert len(imp["errors"]) == 1
    assert "failed to fetch" in imp["errors"][0].lower()


# ---------------------------------------------------------------------------
# 8. Bulk Boards Import
# ---------------------------------------------------------------------------


def test_bulk_boards_import_mixed_formats_duplicates_and_errors(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    # Pre-seed an existing board in DB so duplicate detection against existing DB rows is verified
    db.upsert_discovered_board("greenhouse", "preexisting", "PreExisting", source="manual", db_path=env["db_path"])

    client, _, _ = _make_client(env)

    bulk_payload = "\n".join(
        [
            "",
            "# Ignore this comment",
            "https://boards.greenhouse.io/stripe",
            "Cohere,lever,https://jobs.lever.co/cohere",
            "Ashby Co,https://jobs.ashbyhq.com/ashbyco",
            "CustomSlugCo,greenhouse,custom-slug,eu",
            "https://boards.greenhouse.io/stripe",  # duplicate within same payload
            "PreExisting,greenhouse,https://boards.greenhouse.io/preexisting",  # duplicate in DB
            "https://unknown-site.example.com/jobs",  # malformed line 9
            "BadAtsCo,not_an_ats,some-slug",  # malformed line 10
            "BadRegionCo,greenhouse,some-slug,mars",  # malformed line 11
            "a,b,c,d,e",  # malformed line 12
        ]
    )

    resp = client.post("/api/sources/boards/bulk", json={"text": bulk_payload})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["added"] == 4
    assert data["skipped"] == 2
    assert len(data["errors"]) == 4
    assert data["errors"][0].startswith("Line 9:")
    assert data["errors"][1].startswith("Line 10:")
    assert data["errors"][2].startswith("Line 11:")
    assert data["errors"][3].startswith("Line 12:")

    assert db.get_board_by_key("greenhouse", "stripe", "global", db_path=env["db_path"]) is not None
    assert db.get_board_by_key("lever", "cohere", "global", db_path=env["db_path"])["company"] == "Cohere"
    assert db.get_board_by_key("ashby", "ashbyco", "global", db_path=env["db_path"])["company"] == "Ashby Co"
    custom = db.get_board_by_key("greenhouse", "custom-slug", "eu", db_path=env["db_path"])
    assert custom is not None
    assert custom["pinned"] == 1

    # Verify newly added boards were synced to the isolated sources.yaml
    sources_cfg = yaml.safe_load(env["sources_path"].read_text(encoding="utf-8"))
    slugs = {(b["ats"], b["slug"], b.get("region", "global")) for b in sources_cfg.get("ats_boards", [])}
    assert ("greenhouse", "stripe", "global") in slugs
    assert ("lever", "cohere", "global") in slugs


# ---------------------------------------------------------------------------
# 9. Prompt Settings GET / PUT / Reset & Allowlist / Path Traversal Validation
# ---------------------------------------------------------------------------


def test_prompt_settings_get_put_reset_and_allowlist_traversal(tmp_path: Path) -> None:
    env = _make_isolated_env(tmp_path)
    client, _, _ = _make_client(env)

    # Initial GET lists all 4 allowlisted prompts as defaults
    r_list = client.get("/api/settings/prompts")
    assert r_list.status_code == 200
    prompts = {p["key"]: p for p in r_list.json()["prompts"]}
    assert tuple(prompts.keys()) == routes_jobs_sources.ALLOWED_PROMPT_KEYS
    assert set(prompts.keys()) == {"fit_scoring", "resume_tailoring", "answer_drafting", "cover_letter"}
    for key, item in prompts.items():
        assert item["is_overridden"] is False
        assert item["content"] == item["default_content"]
        assert not (env["prompts_dir"] / f"{key}.txt").exists()

    # PUT override in tmp_path prompts_dir
    override_text = "Score strictly on distributed Python and SQLite mastery."
    r_put = client.put("/api/settings/prompts/fit_scoring", json={"content": override_text})
    assert r_put.status_code == 200
    put_data = r_put.json()
    assert put_data["ok"] is True
    assert put_data["key"] == "fit_scoring"
    assert put_data["is_overridden"] is True
    assert put_data["content"] == override_text
    assert (env["prompts_dir"] / "fit_scoring.txt").read_text(encoding="utf-8") == override_text

    # Confirm GET reflects override
    r_list_after = client.get("/api/settings/prompts")
    by_key = {p["key"]: p for p in r_list_after.json()["prompts"]}
    assert by_key["fit_scoring"]["is_overridden"] is True
    assert by_key["fit_scoring"]["content"] == override_text
    assert by_key["cover_letter"]["is_overridden"] is False

    # Blank override rejected with 422
    assert client.put("/api/settings/prompts/fit_scoring", json={"content": "   \n"}).status_code == 422

    # Reset deletes override file and restores default
    r_reset = client.post("/api/settings/prompts/fit_scoring/reset")
    assert r_reset.status_code == 200
    reset_data = r_reset.json()
    assert reset_data["ok"] is True
    assert reset_data["is_overridden"] is False
    assert reset_data["content"] == prompts["fit_scoring"]["default_content"]
    assert not (env["prompts_dir"] / "fit_scoring.txt").exists()

    # Resetting an already-default prompt is idempotent
    r_reset_again = client.post("/api/settings/prompts/fit_scoring/reset")
    assert r_reset_again.status_code == 200
    assert r_reset_again.json()["is_overridden"] is False

    # Allowlist rejects unknown keys & path traversal attempts
    for bad_key in ("unknown_key", "fit_scoring.txt", "%2e%2e", "..%2ffit_scoring", "%2e%2e%2ffit_scoring"):
        r_bad_put = client.put(f"/api/settings/prompts/{bad_key}", json={"content": "hack"})
        assert r_bad_put.status_code in (404, 422)
        r_bad_reset = client.post(f"/api/settings/prompts/{bad_key}/reset")
        assert r_bad_reset.status_code in (404, 422)

    # Unencoded traversal via HTTP also fails (404/422) and never writes outside prompts_dir
    assert client.put("/api/settings/prompts/../fit_scoring", json={"content": "hack"}).status_code in (404, 422)
    assert not (tmp_path / "data" / "fit_scoring.txt").exists()

    # Direct validator check for path traversal
    for raw_bad in ("../fit_scoring", "..", "fit_scoring/../../evil", "unknown_key"):
        with pytest.raises(HTTPException) as exc_info:
            routes_jobs_sources._validate_prompt_key(raw_bad)
        assert exc_info.value.status_code == 422
