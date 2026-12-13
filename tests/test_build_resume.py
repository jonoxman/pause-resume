import csv
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch
import pytest

from resume_agent.core import db, resume_bank
from resume_agent.tailoring import build_resume, run_agent

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_BANK_DIR = PROJECT_ROOT / "templates" / "resume_bank"


def test_mark_job_skipped_updates_db_csv_and_deletes_queue_file(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="Senior Java Architect", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: custom\n\nSenior Java Architect", encoding="utf-8")

    build_resume.mark_job_skipped(
        db_id=jid,
        job_file=job_file,
        company="MegaBank",
        role="Java Architect",
        job_id="MB-1",
        score=3,
        reason="Requires 10+ years Java enterprise architecture.",
        db_path=db_file,
        output_dir=out_dir,
    )
    assert not job_file.exists()

    row = db.get_job(jid, db_path=db_file)
    assert row["status"] == "REJECTED_LLM"
    assert row["fit_score"] == 3
    assert row["company"] == "MegaBank"
    assert (out_dir / "batch_summary.csv").exists()


def test_compile_tex_source_multipage_fill_and_rerun_behavior(tmp_path: Path):
    tex = r"\documentclass{article}\begin{document}Test\end{document}"

    pass_counts = [0]

    def fake_single_pass(cmd, **kwargs):
        pass_counts[0] += 1
        assert "-no-shell-escape" in cmd
        assert not any(arg.startswith("-output-directory") for arg in cmd)
        work_dir = Path(kwargs["cwd"])
        work_tex = Path(cmd[-1])
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (1 page, 5000 bytes).\n"
            "RESUME_FILL_PT:450.0pt/500.0pt\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_single_pass
    ):
        res1 = build_resume.compile_tex_source(tex, work_dir_parent=tmp_path)

    assert res1.ok is True
    assert res1.pages == 1
    assert res1.fill_ratio == 0.9
    assert pass_counts[0] == 1

    # Multi-page + rerun case: 2 pages with 30% on page 2 -> cumulative 1.3
    pass_counts_2 = [0]

    def fake_two_page_rerun(cmd, **kwargs):
        pass_counts_2[0] += 1
        work_dir = Path(kwargs["cwd"])
        work_tex = Path(cmd[-1])
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        if pass_counts_2[0] == 1:
            (work_dir / f"{work_tex.stem}.log").write_text(
                "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"
                f"Output written on {work_tex.stem}.pdf (2 pages, 8000 bytes).\n",
                encoding="utf-8",
            )
        else:
            (work_dir / f"{work_tex.stem}.log").write_text(
                f"Output written on {work_tex.stem}.pdf (2 pages, 8000 bytes).\n"
                "RESUME_FILL_PT:150.0pt/500.0pt\n",
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_two_page_rerun
    ):
        res2 = build_resume.compile_tex_source(tex, work_dir_parent=tmp_path)

    assert res2.ok is True
    assert res2.pages == 2
    assert res2.fill_ratio == 1.3
    assert pass_counts_2[0] == 2


def test_real_pdflatex_smoke_compile_from_resume_bank(tmp_path: Path):
    """Renders templates/resume_bank/ and compiles a 1-page PDF via real MiKTeX pdflatex."""
    assert build_resume.find_pdflatex() is not None, "MiKTeX pdflatex must be installed for smoke test"

    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir(parents=True)

    jid, _ = db.upsert_job(
        raw_text="Smoke test ML Engineer role",
        canonical_url="https://jobs.lever.co/smokeco/101",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    staged_job = q_dir / f"job_{jid}.txt"
    staged_job.write_text(f"DB_ID: {jid}\nATS_TYPE: lever\n\nSmoke test", encoding="utf-8")

    bank = resume_bank.load_resume_bank(TEMPLATE_BANK_DIR)
    selection = resume_bank.resolve_selection(bank, {})
    rendered_tex = resume_bank.render_resume_tex(bank, selection)
    res = build_resume.compile_tex_source(rendered_tex, work_dir_parent=out_dir)

    assert res.ok is True, res.error
    assert res.pages == 1
    assert res.fill_ratio is not None and 0.4 <= res.fill_ratio <= 1.0
    assert res.pdf_bytes is not None

    tex_out, pdf_out = build_resume.save_compiled_resume(
        tex_source=rendered_tex,
        pdf_bytes=res.pdf_bytes,
        db_id=jid,
        job_file=staged_job,
        company="SmokeCo",
        role="ML Engineer",
        job_id="SMK-101",
        score=9,
        reason="End-to-end real pdflatex smoke test.",
        db_path=db_file,
        output_dir=out_dir,
    )
    assert pdf_out.exists()
    assert tex_out.exists()
    assert pdf_out.stat().st_size > 5000
    assert "RESUME_FILL_PT" not in tex_out.read_text(encoding="utf-8")

    row = db.get_job(jid, db_path=db_file)
    assert row["status"] == "TAILORED"
    assert row["fit_score"] == 9

    with open(out_dir / "batch_summary.csv", encoding="utf-8-sig", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 1
    assert csv_rows[0]["Company"] == "SmokeCo"
    assert csv_rows[0]["Status"] == "TAILORED"


def test_build_unique_stem_avoids_pdf_collision_across_jobs(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored"
    out_dir.mkdir(parents=True, exist_ok=True)

    jid1, _ = db.upsert_job(
        raw_text="JD 1",
        canonical_url="https://jobs.lever.co/acme/111",
        company="Acme",
        role="SWE",
        job_id="REQ-1",
        ats_type="lever",
        db_path=db_file,
    )
    jid2, _ = db.upsert_job(
        raw_text="JD 2",
        canonical_url="https://jobs.lever.co/acme/222",
        company="Acme",
        role="SWE",
        job_id="REQ-1",
        ats_type="lever",
        db_path=db_file,
    )

    first_pdf = out_dir / "Acme_SWE_REQ-1.pdf"
    first_pdf.write_bytes(b"%PDF-1.4\n")
    conn = db.get_connection(db_file)
    with conn:
        conn.execute("UPDATE jobs SET tailored_pdf_path = ? WHERE id = ?", (str(first_pdf), jid1))
    conn.close()

    stem1 = build_resume._build_unique_stem(out_dir, "Acme", "SWE", "REQ-1", jid1, db_path=db_file)
    assert stem1 == out_dir / "Acme_SWE_REQ-1"

    stem2 = build_resume._build_unique_stem(out_dir, "Acme", "SWE", "REQ-1", jid2, db_path=db_file)
    assert stem2 == out_dir / f"Acme_SWE_DB{jid2}"


def test_run_agent_forwards_custom_dir_flags_and_compiles_json_selection(tmp_path: Path):
    q_dir = tmp_path / "custom_queue"
    q_dir.mkdir(parents=True)
    db_file = tmp_path / "custom_data" / "jobs.db"
    out_dir = tmp_path / "custom_out"
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)

    jid, _ = db.upsert_job(
        raw_text="Python Backend Engineer",
        canonical_url="https://jobs.lever.co/acme/1",
        company="Acme",
        role="Backend Eng",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    (q_dir / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n\nPython Backend Engineer\n", encoding="utf-8")
    (q_dir / "filter_context.txt").write_text("MIN_LLM_FIT_SCORE: 6\n", encoding="utf-8")

    selection_payload = {
        "company": "Acme",
        "role": "Backend Eng",
        "job_id": "AC-42",
        "score": 8,
        "reason": "Strong Python/SQL/FastAPI fit.",
        "experience_ids": ["exp_example_corp", "exp_example_uni_ta"],
        "project_ids": ["proj_workflow_task_runner", "proj_distributed_log_analyzer"],
        "bullet_ids": ["exp_example_etl", "exp_example_cache_perf"],
        "skill_ids": ["python", "sql", "fastapi"],
    }

    def fake_complete(_self, _prompt: str) -> str:
        return json.dumps(selection_payload)

    def fake_compile(tex_source: str, **_kwargs) -> build_resume.CompileResult:
        assert "Jane Doe" in tex_source
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.92, pdf_bytes=b"%PDF-1.4 ok")

    with patch("resume_agent.tailoring.run_agent.LLMClient.complete", new=fake_complete), patch(
        "resume_agent.tailoring.run_agent.build_resume.compile_tex_source", side_effect=fake_compile
    ):
        rc = run_agent.main(
            [
                "--skip-fit-prepass",
                "--resume-bank-dir",
                str(bank_dir),
                "--queue-dir",
                str(q_dir),
                "--db-path",
                str(db_file),
                "--output-dir",
                str(out_dir),
            ]
        )

    assert rc == 0
    assert (out_dir / "Acme_Backend_Eng_AC-42.pdf").is_file()
    assert (out_dir / "Acme_Backend_Eng_AC-42.tex").is_file()
    assert not (q_dir / f"job_{jid}.txt").exists()


def test_run_agent_batched_selection_shares_llm_call_and_falls_back_on_omitted_item(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    q_dir = tmp_path / "queue"
    q_dir.mkdir(parents=True)
    (q_dir / "filter_context.txt").write_text("MIN_LLM_FIT_SCORE: 6\n", encoding="utf-8")
    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"

    jids: list[int] = []
    for idx in range(1, 4):
        jid, _ = db.upsert_job(
            raw_text=f"Python Backend Engineer {idx}",
            canonical_url=f"https://jobs.lever.co/acme/{idx}",
            company=f"Acme{idx}",
            role="Backend Eng",
            ats_type="lever",
            status="PREFILTER_PASSED",
            db_path=db_file,
        )
        jids.append(jid)
        (q_dir / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n\nPython Backend Engineer {idx}\n", encoding="utf-8")

    prompts_seen: list[str] = []
    base_ids = {
        "experience_ids": ["exp_example_corp", "exp_example_uni_ta"],
        "project_ids": ["proj_workflow_task_runner"],
        "bullet_ids": ["exp_example_etl", "exp_example_cache_perf"],
        "skill_ids": ["python", "sql", "fastapi"],
    }

    def fake_llm(prompt: str) -> str:
        prompts_seen.append(prompt)
        if "=== JOB key=" in prompt:
            assert prompt.count("CANDIDATE RESUME BANK (JSON):") == 1
            return json.dumps(
                [
                    {"key": str(jids[0]), "company": "Acme1", "role": "Backend Eng", "job_id": "A1", "score": 8, "reason": "fit", **base_ids},
                    {"key": str(jids[1]), "company": "Acme2", "role": "Backend Eng", "job_id": "A2", "score": 8, "reason": "fit", **base_ids},
                ]
            )
        return json.dumps({"company": "Acme3", "role": "Backend Eng", "job_id": "A3", "score": 7, "reason": "fallback", **base_ids})

    def fake_compile(_tex: str, **_kwargs) -> build_resume.CompileResult:
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.92, pdf_bytes=b"%PDF-1.4 ok")

    rc = run_agent.run_headless_agent(
        skip_fit_prepass=True,
        resume_bank_dir=bank_dir,
        queue_dir=q_dir,
        db_path=db_file,
        output_dir=out_dir,
        batch_size=3,
        tailor_llm_client=fake_llm,
        compile_fn=fake_compile,
    )
    assert rc == 0
    assert len(prompts_seen) == 2
    for jid in jids:
        assert db.get_job(jid, db_path=db_file)["status"] == "TAILORED"


def test_tailor_single_job_bypasses_min_fit_score_and_preserves_queue(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    q_dir = tmp_path / "queue"
    q_dir.mkdir(parents=True)
    sentinel = q_dir / "job_999.txt"
    sentinel.write_text("keep me", encoding="utf-8")
    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"

    jid, _ = db.upsert_job(
        raw_text="Low fit score role",
        canonical_url="https://jobs.lever.co/lowco/1",
        company="LowCo",
        role="SWE",
        ats_type="lever",
        status="REJECTED_LLM",
        db_path=db_file,
    )

    def fake_llm(_prompt: str) -> str:
        return json.dumps(
            {
                "company": "LowCo",
                "role": "SWE",
                "job_id": "LC-1",
                "score": 2,
                "reason": "Low fit but requested",
                "experience_ids": ["exp_example_corp"],
                "project_ids": ["proj_workflow_task_runner"],
                "bullet_ids": ["exp_example_etl"],
                "skill_ids": ["python", "sql"],
            }
        )

    def fake_compile(_tex: str) -> build_resume.CompileResult:
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.9, pdf_bytes=b"%PDF-1.4 ok")

    detail = run_agent.tailor_single_job(
        jid,
        db_path=db_file,
        resume_bank_dir=bank_dir,
        output_dir=out_dir,
        tailor_llm_client=fake_llm,
        compile_fn=fake_compile,
    )
    assert detail["status"] == "TAILORED"
    assert int(detail["fit_score"]) == 2
    assert sentinel.exists()


def test_tailor_single_job_submitted_confirmation_and_cli_yes(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"

    jid, _ = db.upsert_job(
        raw_text="Submitted role",
        canonical_url="https://jobs.lever.co/subco/1",
        company="SubCo",
        role="SWE",
        ats_type="lever",
        status="SUBMITTED",
        db_path=db_file,
    )

    try:
        run_agent.tailor_single_job(jid, db_path=db_file, resume_bank_dir=bank_dir, output_dir=out_dir)
        raise AssertionError("Expected SubmittedJobConfirmationError")
    except run_agent.SubmittedJobConfirmationError as exc:
        assert exc.job_id == jid
        assert exc.current_status == "SUBMITTED"

    def fake_complete(_self, _prompt: str) -> str:
        return json.dumps(
            {
                "company": "SubCo",
                "role": "SWE",
                "job_id": "SC-1",
                "score": 8,
                "reason": "Good fit",
                "experience_ids": ["exp_example_corp"],
                "project_ids": ["proj_workflow_task_runner"],
                "bullet_ids": ["exp_example_etl"],
                "skill_ids": ["python", "sql"],
            }
        )

    def fake_compile(_tex: str, **_kwargs) -> build_resume.CompileResult:
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.9, pdf_bytes=b"%PDF-1.4 ok")

    with patch("resume_agent.tailoring.run_agent.LLMClient.complete", new=fake_complete), patch(
        "resume_agent.tailoring.run_agent.build_resume.compile_tex_source", side_effect=fake_compile
    ):
        rc = run_agent.main(
            [
                "--job-id",
                str(jid),
                "--yes",
                "--db-path",
                str(db_file),
                "--resume-bank-dir",
                str(bank_dir),
                "--output-dir",
                str(out_dir),
            ]
        )
    assert rc == 0
    assert db.get_job(jid, db_path=db_file)["status"] == "TAILORED"


def test_fit_and_compile_selection_multipage_limit_and_rollback(tmp_path: Path):
    import shutil
    from resume_agent.core import resume_bank
    from resume_agent.tailoring import run_agent

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {})

    # 1. When max_pages=2 and initial compile is 2 pages with healthy fill, no trimming occurs
    calls: list[int] = []

    def compile_2p_ok(_tex: str) -> build_resume.CompileResult:
        calls.append(1)
        return build_resume.CompileResult(ok=True, pages=2, fill_ratio=0.95, pdf_bytes=b"%PDF-1.4\n")

    _tex, res, _final_sel = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_2p_ok, max_pages=2
    )
    assert res.ok and res.pages == 2
    assert len(calls) == 1

    # 2. When max_pages=2 and initial compile is 1 page with low fill, do NOT force promotion
    promo_calls: list[int] = []

    def compile_1p_when_2p_allowed(_tex: str) -> build_resume.CompileResult:
        promo_calls.append(1)
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.50, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_1p, _sel_1p = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_1p_when_2p_allowed, max_pages=2
    )
    assert res_1p.ok and res_1p.pages == 1
    assert len(promo_calls) == 1

    # 3. When max_pages=2 and initial compile is 3 pages, trims down to 2 pages
    trim_calls: list[int] = []

    def compile_3p_then_2p(_tex: str) -> build_resume.CompileResult:
        trim_calls.append(1)
        pages = 3 if len(trim_calls) == 1 else 2
        return build_resume.CompileResult(ok=True, pages=pages, fill_ratio=0.85, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_trim, _sel_trim = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_3p_then_2p, max_pages=2
    )
    assert res_trim.ok and res_trim.pages == 2
    assert len(trim_calls) == 2

    # 4. Underfill promotion at pages == max_pages rolls back if promotion causes pages > max_pages
    if sel.backup_bullets or sel.backup_generic_skills:
        rb_calls: list[int] = []

        def compile_underfill_then_overflow(_tex: str) -> build_resume.CompileResult:
            rb_calls.append(1)
            if len(rb_calls) == 1:
                return build_resume.CompileResult(ok=True, pages=2, fill_ratio=0.30, pdf_bytes=b"%PDF-1.4\n")
            return build_resume.CompileResult(ok=True, pages=3, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4\n")

        _tex, res_rb, _sel_rb = run_agent.fit_and_compile_selection(
            bank, sel, compile_fn=compile_underfill_then_overflow, max_pages=2
        )
        assert res_rb.ok and res_rb.pages == 2
