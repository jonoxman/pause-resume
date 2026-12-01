import csv
import hashlib
import subprocess
from pathlib import Path
from unittest.mock import patch
import pytest

from resume_agent.tailoring import build_resume
from resume_agent.core import db
from resume_agent.tailoring import run_agent

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_RESUME = PROJECT_ROOT / "templates" / "base_resume.example.tex"


def _extract_pdflatex_paths(cmd: list[str]) -> tuple[Path, Path]:
    out_dir = None
    for arg in cmd:
        if arg.startswith("-output-directory="):
            out_dir = Path(arg.split("=", 1)[1])
    tex_path = Path(cmd[-1])
    assert out_dir is not None
    return out_dir, tex_path


def test_skip_updates_db_csv_and_deletes_queue_file(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="Senior Java Architect", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: custom\n\nSenior Java Architect", encoding="utf-8")

    rc = build_resume.main(
        [
            "skip",
            "--db-id", str(jid),
            "--job-file", str(job_file),
            "--company", "MegaBank",
            "--role", "Java Architect",
            "--job-id", "MB-1",
            "--score", "3",
            "--reason", "Requires 10+ years Java enterprise architecture.",
            "--db-path", str(db_file),
            "--output-dir", str(out_dir),
        ]
    )
    assert rc == 0
    assert not job_file.exists()

    row = db.get_job(jid, db_path=db_file)
    assert row["status"] == "REJECTED_LLM"
    assert row["fit_score"] == 3
    assert row["company"] == "MegaBank"
    assert (out_dir / "batch_summary.csv").exists()


def test_compile_mocked_overflow_error_and_retry_success(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="AI Engineer Python PyTorch", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: greenhouse\n\nAI Engineer", encoding="utf-8")
    draft = tmp_path / "draft_resume.tex"
    draft.write_text("\\documentclass{article}\\begin{document}Test\\end{document}", encoding="utf-8")

    # 1. Simulate LaTeX syntax error -> marks FAILED, preserves job_file and draft, leaves no PDF in out_dir
    def fake_latex_error(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.log").write_text(
            "! Undefined control sequence.\nl.12 \\badmacro\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 1)

    with patch("resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_latex_error):
        rc_err = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme AI",
                "--role", "AI Engineer",
                "--job-id", "AC-9",
                "--score", "8",
                "--reason", "Strong match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc_err == 1
    assert "LATEX_ERROR" in capsys.readouterr().out
    assert job_file.exists()  # Preserved for agent retry
    assert db.get_job(jid, db_path=db_file)["status"] == "FAILED"
    assert list(out_dir.glob("*.pdf")) == []

    # 2. Simulate 2-page OVERFLOW -> marks FAILED, preserves job_file, leaves no 2-page PDF in out_dir
    def fake_overflow(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 fake 2p")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (2 pages, 12345 bytes).\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_overflow):
        rc_ovf = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme AI",
                "--role", "AI Engineer",
                "--job-id", "AC-9",
                "--score", "8",
                "--reason", "Strong match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc_ovf == 1
    assert "OVERFLOW" in capsys.readouterr().out
    assert job_file.exists()
    assert db.get_job(jid, db_path=db_file)["status"] == "FAILED"
    assert list(out_dir.glob("*.pdf")) == []

    # 3. Simulate trimmed 1-page retry -> transitions FAILED -> TAILORED, saves PDF/TeX, removes job_file & draft
    def fake_ok_1p(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 fake 1p")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (1 page, 9000 bytes).\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_ok_1p):
        rc_ok = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme AI",
                "--role", "AI Engineer",
                "--job-id", "AC-9",
                "--score", "8",
                "--reason", "Strong match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc_ok == 0
    assert "COMPILED_OK" in capsys.readouterr().out
    assert not job_file.exists()
    assert not draft.exists()

    row = db.get_job(jid, db_path=db_file)
    assert row["status"] == "TAILORED"
    assert (out_dir / "Acme_AI_AI_Engineer_AC-9.pdf").exists()
    assert (out_dir / "Acme_AI_AI_Engineer_AC-9.tex").exists()


def test_real_pdflatex_smoke_compile_from_sandbox_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Compiles a temporary copy of base_resume.example.tex via real MiKTeX pdflatex from a sandbox CWD."""
    assert build_resume.find_pdflatex() is not None, "MiKTeX pdflatex must be installed for smoke test"

    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    sandbox_cwd = tmp_path / "sandbox"
    sandbox_queue = sandbox_cwd / "queue"
    sandbox_queue.mkdir(parents=True)

    jid, _ = db.upsert_job(
        raw_text="Smoke test ML Engineer role",
        canonical_url="https://jobs.lever.co/smokeco/101",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )

    staged_job = sandbox_queue / f"job_{jid}.txt"
    staged_job.write_text(f"DB_ID: {jid}\nATS_TYPE: lever\n\nSmoke test", encoding="utf-8")

    import shutil

    draft_copy = sandbox_cwd / "draft_resume.tex"
    shutil.copy2(TEMPLATE_RESUME, draft_copy)

    # Run from inside sandbox_cwd to verify CWD-independent path resolution
    monkeypatch.chdir(sandbox_cwd)
    rc = build_resume.main(
        [
            "compile",
            "--db-id", str(jid),
            "--job-file", "queue/" + staged_job.name,
            "--company", "SmokeCo",
            "--role", "ML Engineer",
            "--job-id", "SMK-101",
            "--score", "9",
            "--reason", "End-to-end real pdflatex smoke test.",
            "--tex-file", "draft_resume.tex",
            "--db-path", str(db_file),
            "--output-dir", str(out_dir),
        ]
    )
    assert rc == 0
    compiled_pdf = out_dir / "SmokeCo_ML_Engineer_SMK-101.pdf"
    assert compiled_pdf.exists()
    assert compiled_pdf.stat().st_size > 5000

    row = db.get_job(jid, db_path=db_file)
    assert row["status"] == "TAILORED"
    assert row["fit_score"] == 9

    with open(out_dir / "batch_summary.csv", encoding="utf-8-sig", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 1
    assert csv_rows[0]["Company"] == "SmokeCo"
    assert csv_rows[0]["Status"] == "TAILORED"


def test_sandbox_isolation_and_base_resume_untouched(tmp_path: Path):
    import shutil

    fake_root = tmp_path / "project"
    (fake_root / "docs").mkdir(parents=True)
    (fake_root / "queue").mkdir(parents=True)
    (fake_root / "data").mkdir(parents=True)
    (fake_root / "user_data" / "config").mkdir(parents=True)

    source_resume = fake_root / "user_data" / "base_resume.tex"
    shutil.copy2(TEMPLATE_RESUME, source_resume)
    before_hash = hashlib.sha256(source_resume.read_bytes()).hexdigest()

    shutil.copy2(PROJECT_ROOT / "docs" / "AGENT_PROMPT.md", fake_root / "docs" / "AGENT_PROMPT.md")
    (fake_root / "queue" / "filter_context.txt").write_text("MIN_LLM_FIT_SCORE: 6\n", encoding="utf-8")
    (fake_root / "queue" / "job_1.txt").write_text("DB_ID: 1\nATS_TYPE: custom\n\nJob", encoding="utf-8")
    (fake_root / "data" / "jobs.db").write_text("secret db", encoding="utf-8")
    (fake_root / "user_data" / "config" / "profile.yaml").write_text("secret vault", encoding="utf-8")
    (fake_root / "build_resume.py").write_text("# script", encoding="utf-8")

    sandbox_dir = fake_root / "sandbox"
    staged_cnt = run_agent.stage_sandbox(fake_root, sandbox_dir)
    assert staged_cnt == 1

    sandbox_items = {p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.rglob("*")}
    assert sandbox_items == {
        "base_resume.tex",
        "AGENT_PROMPT.md",
        "queue",
        "queue/filter_context.txt",
        "queue/job_1.txt",
    }

    assert hashlib.sha256(source_resume.read_bytes()).hexdigest() == before_hash
    diff = subprocess.run(
        ["git", "diff", "--", "templates/base_resume.example.tex"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert diff.stdout == ""


def test_pdflatex_uses_no_shell_escape(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="ML Engineer", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: greenhouse\n\nML Engineer", encoding="utf-8")
    draft = tmp_path / "draft_resume.tex"
    draft.write_text("\\documentclass{article}\\begin{document}Test\\end{document}", encoding="utf-8")

    seen_cmds: list[list[str]] = []

    def fake_pdflatex(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.log").write_text("Output written on test.pdf (1 page).\n", encoding="utf-8")
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_pdflatex
    ):
        rc = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "SafeCo",
                "--role", "ML Engineer",
                "--job-id", "SF-1",
                "--score", "8",
                "--reason", "Good match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )

    assert rc == 0
    assert len(seen_cmds) == 1
    assert "-no-shell-escape" in seen_cmds[0]


def test_run_agent_passes_sandbox_flags_and_prompt_has_no_fabrication_rule(tmp_path: Path):
    seen_calls: list[tuple[list[str], str | None]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        seen_calls.append((list(cmd), cwd))
        return subprocess.CompletedProcess(cmd, 0)

    sandbox_dir = tmp_path / "sandbox"
    with patch("resume_agent.tailoring.run_agent.stage_sandbox", return_value=1), patch(
        "resume_agent.tailoring.run_agent.shutil.which", return_value="agy"
    ), patch("resume_agent.tailoring.run_agent.subprocess.run", side_effect=fake_run):
        rc = run_agent.run_headless_agent(sandbox_dir=sandbox_dir, keep_sandbox=True)

    assert rc == 0
    assert len(seen_calls) == 1
    cmd, cwd = seen_calls[0]
    assert cwd == str(sandbox_dir)
    assert "--sandbox" in cmd
    for folder in ("tailored_resumes", "data", "queue"):
        expected = str(run_agent.PROJECT_ROOT / folder)
        assert expected in cmd
        idx = cmd.index(expected)
        assert idx > 0 and cmd[idx - 1] == "--add-dir"

    agent_prompt = (PROJECT_ROOT / "docs" / "AGENT_PROMPT.md").read_text(encoding="utf-8")
    assert "regardless of whether it appears in the ground-truth base resume or not" not in agent_prompt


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

    # Same job re-compiling reuses its own stem
    stem1 = build_resume._build_unique_stem(out_dir, "Acme", "SWE", "REQ-1", jid1, db_path=db_file)
    assert stem1 == out_dir / "Acme_SWE_REQ-1"

    # Different job with colliding company/role/job_id gets _DB{id}
    stem2 = build_resume._build_unique_stem(out_dir, "Acme", "SWE", "REQ-1", jid2, db_path=db_file)
    assert stem2 == out_dir / f"Acme_SWE_DB{jid2}"


def test_run_agent_forwards_custom_dir_flags(tmp_path: Path):
    q_dir = tmp_path / "custom_queue"
    db_file = tmp_path / "custom_data" / "jobs.db"
    out_dir = tmp_path / "custom_out"
    sandbox_dir = tmp_path / "sandbox"
    seen_calls: list[list[str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        seen_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.run_agent.stage_sandbox", return_value=1) as mock_stage, patch(
        "resume_agent.tailoring.run_agent.shutil.which", return_value="agy"
    ), patch("resume_agent.tailoring.run_agent.subprocess.run", side_effect=fake_run):
        rc = run_agent.main(
            [
                "--sandbox-dir",
                str(sandbox_dir),
                "--queue-dir",
                str(q_dir),
                "--db-path",
                str(db_file),
                "--output-dir",
                str(out_dir),
            ]
        )

    assert rc == 0
    assert mock_stage.call_args.kwargs["queue_dir"] == q_dir.resolve()
    cmd = seen_calls[0]
    assert str(out_dir.resolve()) in cmd
    assert str(db_file.resolve().parent) in cmd
    assert str(q_dir.resolve()) in cmd
    prompt = cmd[-1]
    assert db_file.resolve().as_posix() in prompt
    assert out_dir.resolve().as_posix() in prompt


def test_lint_resume_style_detects_cliches_and_duplicate_verbs_and_ignores_comments():
    assert build_resume.lint_resume_style(TEMPLATE_RESUME.read_text(encoding="utf-8")) == []

    bad_tex = r"""
\documentclass{article}
\begin{document}
% \item Spearheaded a commented-out bullet that must be ignored.
% \item Built another commented bullet.
% \item Built a second commented bullet.
\begin{itemize}
    \item \textbf{Built} a streaming log parser in Python achieving 95\% accuracy.
    \item Built an automated CI suite using pytest.
    \item Leveraged cutting-edge tools to ship fast.
\end{itemize}
\begin{itemize}
    \item \textbf{Languages:} Python, SQL
    \item \textbf{Tools:} Docker, Git
\end{itemize}
\end{document}
"""
    violations = build_resume.lint_resume_style(bad_tex)
    assert any("cutting-edge" in v for v in violations)
    assert any("leveraged" in v for v in violations)
    assert any("Duplicate leading verb 'built'" in v for v in violations)
    assert not any("spearheaded" in v for v in violations)


def test_compile_style_error_blocks_pdflatex_and_skip_flag_bypasses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="AI Engineer", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: greenhouse\n\nAI Engineer", encoding="utf-8")
    draft = tmp_path / "draft_resume.tex"
    draft.write_text(
        r"\documentclass{article}\begin{document}\begin{itemize}\item Spearheaded an innovative pipeline.\end{itemize}\end{document}",
        encoding="utf-8",
    )

    with patch("resume_agent.tailoring.build_resume.subprocess.run") as mock_run:
        rc_style = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme",
                "--role", "AI Engineer",
                "--job-id", "AC-1",
                "--score", "8",
                "--reason", "Good match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc_style == 1
    mock_run.assert_not_called()
    assert "STYLE_ERROR" in capsys.readouterr().out
    assert db.get_job(jid, db_path=db_file)["status"] == "FAILED"

    def fake_ok_1p(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 fake 1p")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (1 page, 9000 bytes).\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_ok_1p
    ):
        rc_skip = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme",
                "--role", "AI Engineer",
                "--job-id", "AC-1",
                "--score", "8",
                "--reason", "Good match",
                "--tex-file", str(draft),
                "--skip-style-lint",
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc_skip == 0
    assert db.get_job(jid, db_path=db_file)["status"] == "TAILORED"


def test_pdflatex_skips_second_pass_without_xref_warning_and_reruns_when_needed(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid1, _ = db.upsert_job(raw_text="ML Role 1", status="PREFILTER_PASSED", db_path=db_file)
    jf1 = q_dir / f"job_{jid1}.txt"
    jf1.write_text(f"DB_ID: {jid1}\n\nML Role 1", encoding="utf-8")
    draft1 = tmp_path / "draft1.tex"
    draft1.write_text(r"\documentclass{article}\begin{document}Clean\end{document}", encoding="utf-8")

    pass_counts: list[int] = [0]

    def fake_single_pass(cmd, **kwargs):
        pass_counts[0] += 1
        assert "-no-shell-escape" in cmd
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 ok")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (1 page, 5000 bytes).\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_single_pass
    ):
        rc1 = build_resume.main(
            [
                "compile",
                "--db-id", str(jid1),
                "--job-file", str(jf1),
                "--company", "OnePassCo",
                "--role", "ML Eng",
                "--job-id", "OP-1",
                "--score", "8",
                "--reason", "Fits",
                "--tex-file", str(draft1),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
                "--no-csv",
            ]
        )

    assert rc1 == 0
    assert pass_counts[0] == 1
    assert not (out_dir / "batch_summary.csv").exists()

    # Now verify conditional 2nd pass when log warns about unresolved cross-references
    jid2, _ = db.upsert_job(raw_text="ML Role 2", status="PREFILTER_PASSED", db_path=db_file)
    jf2 = q_dir / f"job_{jid2}.txt"
    jf2.write_text(f"DB_ID: {jid2}\n\nML Role 2", encoding="utf-8")
    draft2 = tmp_path / "draft2.tex"
    draft2.write_text(r"\documentclass{article}\begin{document}Ref\end{document}", encoding="utf-8")

    pass_counts_2: list[int] = [0]

    def fake_two_pass(cmd, **kwargs):
        pass_counts_2[0] += 1
        assert "-no-shell-escape" in cmd
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 ok")
        if pass_counts_2[0] == 1:
            (work_dir / f"{work_tex.stem}.log").write_text(
                "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"
                f"Output written on {work_tex.stem}.pdf (1 page, 5000 bytes).\n",
                encoding="utf-8",
            )
        else:
            (work_dir / f"{work_tex.stem}.log").write_text(
                f"Output written on {work_tex.stem}.pdf (1 page, 5000 bytes).\n",
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(cmd, 0)

    with patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"), patch(
        "resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_two_pass
    ):
        rc2 = build_resume.main(
            [
                "compile",
                "--db-id", str(jid2),
                "--job-file", str(jf2),
                "--company", "TwoPassCo",
                "--role", "ML Eng",
                "--job-id", "TP-2",
                "--score", "9",
                "--reason", "Fits",
                "--tex-file", str(draft2),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )

    assert rc2 == 0
    assert pass_counts_2[0] == 2
    assert (out_dir / "batch_summary.csv").exists()
