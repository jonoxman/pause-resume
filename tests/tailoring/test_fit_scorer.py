import json
import shutil
import threading
from pathlib import Path

from resume_agent import PROJECT_ROOT
from resume_agent.apply import answer_drafter
from resume_agent.apply.llm_client import LLMClientError
from resume_agent.core import db, resume_bank
from resume_agent.discovery import prep_queue
from resume_agent.tailoring import build_resume, fit_scorer, run_agent

TEMPLATE_BANK_DIR = PROJECT_ROOT / "templates" / "resume_bank"


def _copy_sample_resume_bank(bank_dir: Path) -> None:
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir, dirs_exist_ok=True)


def _write_filter_context(queue_dir: Path, min_score: int = 6) -> None:
    queue_dir.mkdir(parents=True, exist_ok=True)
    (queue_dir / "filter_context.txt").write_text(
        f"ACTIVE_PROFILE: ml_intern\n"
        f"MIN_LLM_FIT_SCORE: {min_score}\n"
        f"TARGET_ROLE_SUMMARY: ML/AI Engineering Intern\n"
        f"CUSTOM_LLM_NOTES: Reject senior roles requiring 5+ years.\n",
        encoding="utf-8",
    )


def test_clean_latex_resume_includes_commented_projects_only_when_requested(tmp_path: Path):
    tex_path = tmp_path / "sample.tex"
    tex_path.write_text(
        r"""
\documentclass{article}
\begin{document}
\header{Projects}
\textbf{Active Project}
\begin{itemize}
\item Trained a PyTorch classifier achieving 92\% accuracy.
\end{itemize}
% \textbf{Commented Secret Project}
% \begin{itemize}
% \item Built a Kubernetes distributed inference engine in Go and Rust.
% \end{itemize}
\end{document}
""".strip(),
        encoding="utf-8",
    )
    raw = tex_path.read_text(encoding="utf-8")

    without_comments = answer_drafter.clean_latex_resume(raw)
    assert "Active Project" in without_comments
    assert "Commented Secret Project" not in without_comments

    with_comments = answer_drafter.clean_latex_resume(raw, include_comments=True)
    assert "Active Project" in with_comments
    assert "Commented Secret Project" in with_comments
    assert "Kubernetes distributed inference engine" in with_comments


def test_score_staged_queue_batches_truncates_skips_and_prepends_metadata(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=6)

    job_ids: list[int] = []
    long_marker = "X" * 4000
    for idx in range(1, 8):
        jid, _ = db.upsert_job(
            raw_text=f"Role {idx} description {long_marker}",
            canonical_url=f"https://boards.greenhouse.io/co{idx}/jobs/{idx}",
            company=f"Co{idx}",
            role=f"Role{idx}",
            job_id=f"REQ-{idx}",
            ats_type="greenhouse",
            db_path=db_path,
        )
        db.update_job_status(jid, "PREFILTER_PASSED", db_path=db_path)
        (queue_dir / f"job_{jid}.txt").write_text(
            f"DB_ID: {jid}\nATS_TYPE: greenhouse\n\nRole {idx} description {long_marker}\n",
            encoding="utf-8",
        )
        job_ids.append(jid)

    seen_prompts: list[str] = []

    class FakeClient:
        def complete(self, prompt: str) -> str:
            seen_prompts.append(prompt)
            if len(seen_prompts) == 1:
                payload = [
                    {
                        "db_id": job_ids[0],
                        "company": "AlphaCo",
                        "role": "ML Intern",
                        "job_id": "A-1",
                        "score": 8,
                        "reason": "Strong PyTorch match.",
                    },
                    {
                        "db_id": job_ids[1],
                        "company": "BetaCo",
                        "role": "Senior Staff",
                        "job_id": "B-2",
                        "score": 3,
                        "reason": "Requires 8+ years experience.",
                    },
                ]
                for jid in job_ids[2:6]:
                    payload.append(
                        {
                            "db_id": jid,
                            "company": f"Co{jid}",
                            "role": "ML Engineer",
                            "job_id": f"REQ-{jid}",
                            "score": 7,
                            "reason": "Good fit.",
                        }
                    )
                return json.dumps(payload)
            return json.dumps(
                [
                    {
                        "db_id": job_ids[6],
                        "company": "GammaCo",
                        "role": "AI Intern",
                        "job_id": "G-7",
                        "score": 4,
                        "reason": "Domain mismatch.",
                    }
                ]
            )

    summary = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        batch_size=6,
        max_workers=1,
        llm_client=FakeClient(),
        project_root=tmp_path,
    )

    assert len(seen_prompts) == 2
    assert "Model Evaluation Harness" in seen_prompts[0]
    assert long_marker not in seen_prompts[0]

    assert summary["total"] == 7
    assert summary["scored"] == 7
    assert summary["rejected"] == 2
    assert summary["kept"] == 5
    assert summary["failed_open_batches"] == 0

    for rejected_id in (job_ids[1], job_ids[6]):
        assert not (queue_dir / f"job_{rejected_id}.txt").exists()
        row = db.get_job(rejected_id, db_path=db_path)
        assert row is not None and row["status"] == "REJECTED_LLM"

    surviving_text = (queue_dir / f"job_{job_ids[0]}.txt").read_text(encoding="utf-8")
    assert surviving_text.startswith(
        "COMPANY: AlphaCo\nROLE: ML Intern\nJOB_ID: A-1\nFIT_SCORE: 8\nFIT_REASON: Strong PyTorch match.\n"
    )
    assert f"DB_ID: {job_ids[0]}" in surviving_text
    assert (out_dir / "batch_summary.csv").exists()


def test_score_staged_queue_fails_open_on_llm_error_or_malformed_json(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=6)

    jid1, _ = db.upsert_job(
        raw_text="Job 1 text",
        canonical_url="https://boards.greenhouse.io/c1/jobs/1",
        company="C1",
        role="SWE",
        ats_type="greenhouse",
        db_path=db_path,
    )
    (queue_dir / f"job_{jid1}.txt").write_text(f"DB_ID: {jid1}\n\nJob 1 text\n", encoding="utf-8")

    class BadJsonClient:
        def complete(self, prompt: str) -> str:
            return "not valid json at all"

    res1 = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=BadJsonClient(),
        project_root=tmp_path,
    )
    assert res1["failed_open_batches"] == 1
    assert (queue_dir / f"job_{jid1}.txt").exists()

    class ErrorClient:
        def complete(self, prompt: str) -> str:
            raise LLMClientError("quota exceeded")

    res2 = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=ErrorClient(),
        project_root=tmp_path,
    )
    assert res2["failed_open_batches"] == 1
    assert (queue_dir / f"job_{jid1}.txt").exists()


def test_run_agent_json_selection_and_fallback_only_on_invalid_json(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=6)

    jid1, _ = db.upsert_job(
        raw_text="Job 1 Python Backend",
        canonical_url="https://boards.greenhouse.io/c1/jobs/1",
        company="C1",
        role="Backend",
        ats_type="greenhouse",
        db_path=db_path,
    )
    jid2, _ = db.upsert_job(
        raw_text="Job 2 ML Engineer",
        canonical_url="https://boards.greenhouse.io/c2/jobs/2",
        company="C2",
        role="ML",
        ats_type="greenhouse",
        db_path=db_path,
    )
    (q_file1 := queue_dir / f"job_{jid1}.txt").write_text(f"DB_ID: {jid1}\n\nJob 1 Python Backend\n", encoding="utf-8")
    (q_file2 := queue_dir / f"job_{jid2}.txt").write_text(f"DB_ID: {jid2}\n\nJob 2 ML Engineer\n", encoding="utf-8")

    primary_calls: list[str] = []
    fallback_calls: list[str] = []

    class PrimaryClient:
        def complete(self, prompt: str) -> str:
            primary_calls.append(prompt)
            if "Job 1 Python Backend" in prompt:
                return json.dumps(
                    {
                        "company": "C1",
                        "role": "Backend",
                        "job_id": "J1",
                        "score": 8,
                        "reason": "Good fit",
                        "experience_ids": ["exp_example_corp"],
                        "project_ids": ["proj_workflow_task_runner"],
                        "bullet_ids": ["exp_example_etl", "exp_example_cache_perf"],
                        "skill_ids": ["python", "sql", "fastapi"],
                    }
                )
            # Job 2 returns malformed JSON -> triggers fallback client
            return "not-json"

    class FallbackClient:
        def complete(self, prompt: str) -> str:
            fallback_calls.append(prompt)
            return json.dumps(
                {
                    "company": "C2",
                    "role": "ML",
                    "job_id": "J2",
                    "score": 9,
                    "reason": "Recovered via fallback",
                    "experience_ids": ["exp_example_corp", "exp_civic_data_lab"],
                    "project_ids": ["proj_model_eval_harness"],
                    "bullet_ids": ["exp_civic_features", "proj_eval_bench"],
                    "skill_ids": ["python", "pytorch", "scikit_learn"],
                }
            )

    rc = run_agent.run_headless_agent(
        skip_fit_prepass=True,
        workers=1,
        batch_size=1,
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        tailor_llm_client=PrimaryClient(),
        fallback_llm_client=FallbackClient(),
        compile_fn=lambda _tex: build_resume.CompileResult(
            ok=True, pages=1, fill_ratio=0.92, pdf_bytes=b"%PDF-1.4 ok"
        ),
    )

    assert rc == 0
    assert len(primary_calls) == 2
    assert len(fallback_calls) == 1
    assert "Job 2 ML Engineer" in fallback_calls[0]
    assert not q_file1.exists()
    assert not q_file2.exists()
    assert db.get_job(jid1, db_path=db_path)["status"] == "TAILORED"
    assert db.get_job(jid2, db_path=db_path)["status"] == "TAILORED"


def test_geo_residency_rules_in_fit_scorer_and_skip_fit_prepass_prompt(tmp_path: Path):
    queue_dir = tmp_path / "queue"
    profile_yaml = tmp_path / "profile.yaml"
    profile_yaml.write_text(
        Path("templates/config/profile.example.yaml").read_text(encoding="utf-8").replace(
            '    - "PAUSE_FOR_HUMAN"', '    - "Canada"\n    - "United States"'
        ),
        encoding="utf-8",
    )
    filter_profile = {
        "target_role_summary": "Early-career ML Engineer",
        "custom_llm_notes": "",
        "min_llm_fit_score": 6,
        "allowed_locations": ["Toronto", "Remote"],
        "disallowed_locations": ["Indonesia"],
    }
    ctx_path = prep_queue.write_filter_context(
        queue_dir,
        "default",
        filter_profile,
        profile_path=profile_yaml,
    )
    ctx_text = ctx_path.read_text(encoding="utf-8")
    assert "RESIDENCE_COUNTRY: United States" in ctx_text
    assert "AUTHORIZED_COUNTRIES: Canada, United States" in ctx_text
    assert "ALLOWED_LOCATIONS: Toronto, Remote" in ctx_text
    assert "DISALLOWED_LOCATIONS: Indonesia" in ctx_text

    parsed_ctx = fit_scorer.parse_filter_context(queue_dir, project_root=tmp_path)
    prompt = fit_scorer._build_batch_prompt(
        resume_text="Python ML Engineer",
        filter_ctx=parsed_ctx,
        batch_items=[(1, queue_dir / "job_1.txt", "Remote - Indonesia. Must be based in Indonesia.")],
    )
    assert "CANDIDATE_RESIDENCE_COUNTRY: United States" in prompt
    assert "AUTHORIZED_COUNTRIES: Canada, United States" in prompt
    assert "ALLOWED_LOCATIONS: Toronto, Remote" in prompt
    assert "DISALLOWED_LOCATIONS: Indonesia" in prompt
    assert "score <= 2" in prompt
    assert "On-site or hybrid roles located inside ALLOWED_LOCATIONS remain fully eligible" in prompt

    # --skip-fit-prepass path (run_agent.build_selection_prompt) enforces the same hard geo rule
    bank = resume_bank.load_resume_bank(TEMPLATE_BANK_DIR)
    sel_prompt = run_agent.build_selection_prompt(
        bank,
        "Remote - Indonesia. Must be based in Indonesia.",
        parsed_ctx,
    )
    assert "CANDIDATE_RESIDENCE_COUNTRY: United States" in sel_prompt
    assert "AUTHORIZED_COUNTRIES: Canada, United States" in sel_prompt
    assert "ALLOWED_LOCATIONS: Toronto, Remote" in sel_prompt
    assert "DISALLOWED_LOCATIONS: Indonesia" in sel_prompt
    assert "score <= 2" in sel_prompt


def test_smart_truncate_preserves_residency_clause_and_concurrent_batch_429_retry(tmp_path: Path):
    long_jd = (
        "Company: GlobalCo\nRole: ML Engineer\nLocation: Remote\n\n"
        + ("We build scalable cloud systems. " * 90)
        + "\n\nEqual Opportunity Employer: We do not discriminate based on race or veteran status.\n\n"
        + "Eligibility: Candidates must be based in Indonesia for this remote market.\n"
    )
    truncated = fit_scorer.smart_truncate_job_text(long_jd, max_chars=2400)
    assert len(truncated) <= 2400
    assert "must be based in Indonesia" in truncated
    assert "Equal Opportunity Employer" not in truncated

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=6)

    for idx in range(1, 13):
        jid, _ = db.upsert_job(
            raw_text=f"Job {idx} Python PyTorch",
            canonical_url=f"https://boards.greenhouse.io/c{idx}/jobs/{idx}",
            company=f"Co{idx}",
            role="ML Eng",
            ats_type="greenhouse",
            db_path=db_path,
        )
        (queue_dir / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n\nJob {idx}", encoding="utf-8")

    lock = threading.Lock()
    rate_limit_once = {"done": False}
    seen_batch_sizes: list[int] = []

    class ConcurrentFakeClient:
        def complete(self, prompt: str) -> str:
            ids_in_prompt = [int(m.group(1)) for m in __import__("re").finditer(r"=== JOB db_id=(\d+) ===", prompt)]
            with lock:
                seen_batch_sizes.append(len(ids_in_prompt))
                if not rate_limit_once["done"]:
                    rate_limit_once["done"] = True
                    raise LLMClientError("HTTP 429 rate limit exceeded")
            return json.dumps(
                [
                    {
                        "db_id": jid,
                        "company": f"Co{jid}",
                        "role": "ML Eng",
                        "job_id": f"R-{jid}",
                        "score": 8 if jid % 2 == 0 else 2,
                        "reason": "Geo or fit eval.",
                    }
                    for jid in ids_in_prompt
                ]
            )

    summary = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=ConcurrentFakeClient(),
        project_root=tmp_path,
        retry_base_delay_sec=0.0,
    )
    assert sorted(seen_batch_sizes) in ([2, 10, 10], [2, 2, 10])
    assert summary["total"] == 12
    assert summary["scored"] == 12
    assert summary["rejected"] == 6
    assert summary["kept"] == 6
    assert (out_dir / "batch_summary.csv").exists()


def test_run_agent_parallel_workers_clean_output_and_429_backoff(
    tmp_path: Path, capsys
):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    _copy_sample_resume_bank(bank_dir)
    _write_filter_context(queue_dir, min_score=6)

    job_ids: list[int] = []
    for idx in range(1, 5):
        jid, _ = db.upsert_job(
            raw_text=f"Job {idx}",
            canonical_url=f"https://boards.greenhouse.io/c{idx}/jobs/{idx}",
            company=f"Co{idx}",
            role="ML",
            ats_type="greenhouse",
            db_path=db_path,
        )
        (queue_dir / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n\nJob {idx}\n", encoding="utf-8")
        job_ids.append(jid)

    lock = threading.Lock()
    retried_429 = {"done": False}
    seen_threads: set[int] = set()

    class ParallelFakeClient:
        def complete(self, prompt: str) -> str:
            with lock:
                seen_threads.add(threading.get_ident())
                if not retried_429["done"]:
                    retried_429["done"] = True
                    raise LLMClientError("HTTP 429 too many requests")
            m = __import__("re").search(r"Job (\d+)", prompt)
            num = m.group(1) if m else "1"
            return json.dumps(
                {
                    "company": f"Co{num}",
                    "role": "ML",
                    "job_id": f"J-{num}",
                    "score": 8,
                    "reason": "Good fit",
                    "experience_ids": ["exp_example_corp"],
                    "project_ids": ["proj_model_eval_harness"],
                    "bullet_ids": ["exp_example_etl", "proj_eval_bench"],
                    "skill_ids": ["python", "pytorch"],
                }
            )

    rc = run_agent.run_headless_agent(
        skip_fit_prepass=True,
        workers=3,
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        tailor_llm_client=ParallelFakeClient(),
        compile_fn=lambda _tex: build_resume.CompileResult(
            ok=True, pages=1, fill_ratio=0.91, pdf_bytes=b"%PDF-1.4 ok"
        ),
        retry_base_delay_sec=0.0,
    )

    assert rc == 0
    assert len(seen_threads) >= 1
    for jid in job_ids:
        assert not (queue_dir / f"job_{jid}.txt").exists()
        assert db.get_job(jid, db_path=db_path)["status"] == "TAILORED"
    assert (out_dir / "batch_summary.csv").is_file()

    out_text = capsys.readouterr().out
    assert "[Tailor]" in out_text
    assert "ETA" in out_text


def test_fit_scorer_preserves_long_reason_and_persists_pay(tmp_path: Path):
    from resume_agent.filtering import fit_recalculator

    queue_dir = tmp_path / "queue"
    queue_dir.mkdir(parents=True)
    db_path = tmp_path / "jobs.db"
    out_dir = tmp_path / "out"
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree("templates/resume_bank", bank_dir)
    db.init_db(db_path)

    jid, _ = db.upsert_job(
        dedupe_key="long-reason-pay",
        canonical_url="https://example.com/jobs/101",
        company="PayCo",
        role="ML Engineer",
        job_id="101",
        ats_type="greenhouse",
        source="test",
        raw_text="ML Engineer in Toronto, ON. Python PyTorch. Compensation: 80000-120000 CAD/year.",
        location="Toronto, ON",
        db_path=db_path,
    )
    q_file = queue_dir / f"job_{jid}.txt"
    q_file.write_text(f"DB_ID: {jid}\nML Engineer at PayCo.\n", encoding="utf-8")

    long_reason = (
        "Strong alignment with Python, PyTorch, and production ML pipelines demonstrated across recent projects. "
        "Location in Toronto, ON matches the candidate's Canadian work authorization cleanly without sponsorship hurdles. "
        "Compensation is clearly stated in the target range and role seniority fits early-career engineering experience well."
    )
    assert len(long_reason) > 250

    class StubClient:
        def complete(self, prompt: str) -> str:
            assert '"pay": str' in prompt
            return json.dumps(
                [
                    {
                        "db_id": jid,
                        "company": "PayCo",
                        "role": "ML Engineer",
                        "job_id": "101",
                        "score": 9,
                        "reason": long_reason,
                        "pay": "80000-120000 CAD/year",
                    }
                ]
            )

    summary = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        resume_bank_dir=bank_dir,
        llm_client=StubClient(),
    )
    assert summary["scored"] == 1
    staged_text = q_file.read_text(encoding="utf-8")
    assert f"FIT_REASON: {long_reason}" in staged_text
    job_row = db.get_job(jid, db_path=db_path)
    assert job_row["pay_display"] == "80000-120000 CAD/year"
    assert job_row["pay_currency"] == "CAD"

    # Also verify recalculate_llm_fit preserves long reason and updates pay
    class RecalcClient:
        def complete(self, _prompt: str) -> str:
            return json.dumps(
                {
                    "db_id": jid,
                    "company": "PayCo",
                    "role": "ML Engineer",
                    "job_id": "101",
                    "score": 9,
                    "reason": long_reason,
                    "pay": "90000-130000 CAD/year",
                }
            )

    recalc = fit_recalculator.recalculate_llm_fit(
        db_path,
        jid,
        config={"resume_bank_dir": bank_dir, "llm_client": RecalcClient()},
    )
    assert recalc["fit_reason"] == long_reason
    assert recalc["job"]["fit_reason"] == long_reason
    assert recalc["job"]["pay_display"] == "90000-130000 CAD/year"
