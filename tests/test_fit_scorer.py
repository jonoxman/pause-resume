import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from resume_agent.apply import answer_drafter
from resume_agent.apply.llm_client import LLMClientError
from resume_agent.core import db
from resume_agent.discovery import prep_queue
from resume_agent.tailoring import fit_scorer, run_agent


def _write_sample_base_resume(path: Path) -> None:
    path.write_text(
        r"""
\documentclass{article}
\begin{document}
\header{Experience}
\textbf{Acme Lab} \hfill ML Intern
\begin{itemize}
\item Built an ETL pipeline using Python and SQL, cutting errors by 40\%.
\end{itemize}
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
    tex_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(tex_path)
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
    resume_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(resume_path)
    _write_filter_context(queue_dir, min_score=6)

    # Create 7 staged jobs so batch_size=6 produces 2 LLM calls (6 + 1)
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
            # First batch has 6 jobs, second batch has 1 job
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
        base_resume_path=resume_path,
        batch_size=6,
        max_workers=1,
        llm_client=FakeClient(),
        project_root=tmp_path,
    )

    assert len(seen_prompts) == 2
    assert "Commented Secret Project" in seen_prompts[0]
    # 2400-char smart truncation preserves head/constraints while dropping excessive length
    assert long_marker not in seen_prompts[0]

    assert summary["total"] == 7
    assert summary["scored"] == 7
    assert summary["rejected"] == 2
    assert summary["kept"] == 5
    assert summary["failed_open_batches"] == 0

    # Rejected jobs deleted from queue and marked REJECTED_LLM in DB
    for rejected_id in (job_ids[1], job_ids[6]):
        assert not (queue_dir / f"job_{rejected_id}.txt").exists()
        row = db.get_job(rejected_id, db_path=db_path)
        assert row is not None and row["status"] == "REJECTED_LLM"

    # Surviving job has metadata prepended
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
    resume_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(resume_path)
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

    # 1. Malformed JSON fails open
    class BadJsonClient:
        def complete(self, prompt: str) -> str:
            return "not valid json at all"

    res1 = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        base_resume_path=resume_path,
        llm_client=BadJsonClient(),
        project_root=tmp_path,
    )
    assert res1["failed_open_batches"] == 1
    assert (queue_dir / f"job_{jid1}.txt").exists()

    # 2. LLMClientError fails open
    class ErrorClient:
        def complete(self, prompt: str) -> str:
            raise LLMClientError("quota exceeded")

    res2 = fit_scorer.score_staged_queue(
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        base_resume_path=resume_path,
        llm_client=ErrorClient(),
        project_root=tmp_path,
    )
    assert res2["failed_open_batches"] == 1
    assert (queue_dir / f"job_{jid1}.txt").exists()


def test_run_agent_isolated_one_job_per_call_and_fallback_only_on_failed(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    sandbox_dir = tmp_path / "sandbox"
    resume_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(resume_path)
    _write_filter_context(queue_dir, min_score=6)

    jid1, _ = db.upsert_job(
        raw_text="Job 1",
        canonical_url="https://boards.greenhouse.io/c1/jobs/1",
        company="C1",
        role="ML",
        ats_type="greenhouse",
        db_path=db_path,
    )
    jid2, _ = db.upsert_job(
        raw_text="Job 2",
        canonical_url="https://boards.greenhouse.io/c2/jobs/2",
        company="C2",
        role="AI",
        ats_type="greenhouse",
        db_path=db_path,
    )
    (queue_dir / f"job_{jid1}.txt").write_text(f"DB_ID: {jid1}\n\nJob 1\n", encoding="utf-8")
    (queue_dir / f"job_{jid2}.txt").write_text(f"DB_ID: {jid2}\n\nJob 2\n", encoding="utf-8")

    invocations: list[tuple[str, list[str]]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        model_idx = cmd.index("--model") + 1
        used_model = cmd[model_idx]
        staged_jobs = sorted(p.name for p in (Path(cwd) / "queue").glob("job_*.txt"))
        invocations.append((used_model, staged_jobs))

        # Job 1 succeeds on primary model (delete sandbox job file + mark TAILORED)
        if staged_jobs == [f"job_{jid1}.txt"]:
            (Path(cwd) / "queue" / f"job_{jid1}.txt").unlink()
            db.update_tailoring_result(
                jid1,
                status="TAILORED",
                company="C1",
                role="ML",
                job_id="1",
                fit_score=8,
                fit_reason="Good fit",
                db_path=db_path,
            )
        # Job 2 fails on primary model with LATEX_ERROR, succeeds on fallback model
        elif staged_jobs == [f"job_{jid2}.txt"] and used_model == "gemini-4-hydrogen-low":
            db.update_tailoring_result(
                jid2,
                status="FAILED",
                company="C2",
                role="AI",
                job_id="2",
                fit_score=7,
                fit_reason="LATEX_ERROR: undefined control sequence",
                db_path=db_path,
            )
        elif staged_jobs == [f"job_{jid2}.txt"] and used_model == "gemini-4-hydrogen-medium":
            (Path(cwd) / "queue" / f"job_{jid2}.txt").unlink()
            db.update_tailoring_result(
                jid2,
                status="TAILORED",
                company="C2",
                role="AI",
                job_id="2",
                fit_score=7,
                fit_reason="Recovered on fallback",
                db_path=db_path,
            )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.run_agent.ops_utils.find_agy_executable", return_value="agy"), patch(
        "resume_agent.tailoring.run_agent.subprocess.run", side_effect=fake_run
    ):
        rc = run_agent.main(
            [
                "--skip-fit-prepass",
                "--workers",
                "1",
                "--sandbox-dir",
                str(sandbox_dir),
                "--base-resume-path",
                str(resume_path),
                "--queue-dir",
                str(queue_dir),
                "--db-path",
                str(db_path),
                "--output-dir",
                str(out_dir),
            ]
        )

    assert rc == 0
    assert invocations == [
        ("gemini-4-hydrogen-low", [f"job_{jid1}.txt"]),
        ("gemini-4-hydrogen-low", [f"job_{jid2}.txt"]),
        ("gemini-4-hydrogen-medium", [f"job_{jid2}.txt"]),
    ]
    assert not (queue_dir / f"job_{jid1}.txt").exists()
    assert not (queue_dir / f"job_{jid2}.txt").exists()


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

    # --skip-fit-prepass path (docs/AGENT_PROMPT.md) enforces the same hard geo rule
    agent_prompt = Path("docs/AGENT_PROMPT.md").read_text(encoding="utf-8")
    assert "RESIDENCE_COUNTRY" in agent_prompt
    assert "AUTHORIZED_COUNTRIES" in agent_prompt
    assert "ALLOWED_LOCATIONS" in agent_prompt
    assert "<= 2" in agent_prompt
    assert "REJECTED_LLM" in agent_prompt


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

    # Concurrent 10-job default batching + 429 retry backoff
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    resume_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(resume_path)
    _write_filter_context(queue_dir, min_score=6)

    job_ids: list[int] = []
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
        job_ids.append(jid)

    import threading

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
        base_resume_path=resume_path,
        llm_client=ConcurrentFakeClient(),
        project_root=tmp_path,
        retry_base_delay_sec=0.0,
    )
    # Default batch_size=10 splits 12 jobs into 10 + 2 (plus 1 retry on 429)
    assert sorted(seen_batch_sizes) in ([2, 10, 10], [2, 2, 10])
    assert summary["total"] == 12
    assert summary["scored"] == 12
    assert summary["rejected"] == 6
    assert summary["kept"] == 6
    assert (out_dir / "batch_summary.csv").exists()


def test_run_agent_parallel_sandboxes_clean_output_and_429_backoff(
    tmp_path: Path, capsys
):
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    sandbox_dir = tmp_path / "sandbox"
    resume_path = tmp_path / "base_resume.tex"
    _write_sample_base_resume(resume_path)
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

    import threading

    lock = threading.Lock()
    observed_cwds: list[Path] = []
    retried_429 = {"done": False}

    def fake_parallel_run(cmd, cwd=None, **kwargs):
        assert kwargs.get("capture_output") is True
        cwd_path = Path(cwd)
        staged = list((cwd_path / "queue").glob("job_*.txt"))
        assert len(staged) == 1
        jid = int(staged[0].stem.split("_", 1)[1])

        with lock:
            observed_cwds.append(cwd_path)
            if jid == job_ids[0] and not retried_429["done"]:
                retried_429["done"] = True
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 429 too many requests")

        # Simulate build_resume.py updating DB + deleting sandbox job file
        staged[0].unlink()
        db.update_tailoring_result(
            jid,
            status="TAILORED",
            company=f"Co{jid}",
            role="ML",
            job_id=f"J-{jid}",
            fit_score=8,
            fit_reason="Good fit",
            db_path=db_path,
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=f"COMPILED_OK {jid}\n", stderr="")

    with patch("resume_agent.tailoring.run_agent.ops_utils.find_agy_executable", return_value="agy"), patch(
        "resume_agent.tailoring.run_agent.subprocess.run", side_effect=fake_parallel_run
    ):
        rc = run_agent.run_headless_agent(
            skip_fit_prepass=True,
            workers=3,
            sandbox_dir=sandbox_dir,
            base_resume_path=resume_path,
            queue_dir=queue_dir,
            db_path=db_path,
            output_dir=out_dir,
            retry_base_delay_sec=0.0,
        )

    assert rc == 0
    # Each job used an isolated per-job sandbox folder under sandbox/job_<id>/
    assert all(p.parent == sandbox_dir and p.name.startswith("job_") for p in observed_cwds)
    assert len({p.name for p in observed_cwds}) == 4
    # Sandboxes cleaned up after completion
    assert not sandbox_dir.exists()
    # All 4 jobs marked TAILORED and queue drained
    for jid in job_ids:
        assert not (queue_dir / f"job_{jid}.txt").exists()
        assert db.get_job(jid, db_path=db_path)["status"] == "TAILORED"
    assert (out_dir / "batch_summary.csv").is_file()

    out_text = capsys.readouterr().out
    assert "[Tailor]" in out_text
    assert "ETA" in out_text
