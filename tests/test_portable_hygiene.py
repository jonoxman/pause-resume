"""Regression tests for portability, privacy hygiene, pdflatex cleanup, and Windows 10/11 safety."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from resume_agent.apply import answer_drafter
from resume_agent.apply.adapters import manual_assist
from resume_agent.tailoring import build_resume
from resume_agent.core import config_loader
from resume_agent.ops import dashboard
from resume_agent.core import db
from resume_agent.core import ops_utils
from resume_agent.core import pii_scanner
from resume_agent.discovery import prep_queue
from resume_agent.tailoring import run_agent
from resume_agent.ops import setup_scheduler

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_RESUME = PROJECT_ROOT / "templates" / "base_resume.example.tex"
TEMPLATE_CONFIG_DIR = PROJECT_ROOT / "templates" / "config"


# ---------------------------------------------------------------------------
# 1. pdflatex artifact cleanup & MiKTeX fallback discovery
# ---------------------------------------------------------------------------


def _extract_pdflatex_paths(cmd: list[str]) -> tuple[Path, Path]:
    out_dir = None
    for arg in cmd:
        if arg.startswith("-output-directory="):
            out_dir = Path(arg.split("=", 1)[1])
    tex_arg = Path(cmd[-1])
    assert out_dir is not None
    return out_dir, tex_arg


def _spawn_all_latex_artifacts(work_dir: Path, stem: str) -> None:
    for ext in build_resume.LATEX_ARTIFACT_SUFFIXES:
        (work_dir / f"{stem}{ext}").write_text(f"artifact {ext}", encoding="utf-8")


@pytest.mark.parametrize("mode", ["success", "log_error", "stdout_only_error"])
def test_pdflatex_removes_all_artifacts_and_preserves_diagnostics(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
):
    db_file = tmp_path / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    q_dir = tmp_path / "queue"
    q_dir.mkdir()

    jid, _ = db.upsert_job(raw_text="Python Backend Engineer", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\nATS_TYPE: custom\n\nBackend role", encoding="utf-8")

    draft = tmp_path / "draft_resume.tex"
    draft.write_text(r"\documentclass{article}\begin{document}Hi\end{document}", encoding="utf-8")
    # Also pre-plant stale artifacts next to draft and output_dir to confirm cleanup
    _spawn_all_latex_artifacts(tmp_path, "draft_resume")

    observed_work_dirs: list[Path] = []

    def fake_run(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        observed_work_dirs.append(work_dir)
        _spawn_all_latex_artifacts(work_dir, work_tex.stem)
        if mode == "success":
            (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 ok")
            (work_dir / f"{work_tex.stem}.log").write_text(
                f"Output written on {work_tex.stem}.pdf (1 page, 5000 bytes).\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Output written", stderr=b"")
        if mode == "log_error":
            (work_dir / f"{work_tex.stem}.log").write_text(
                "! Undefined control sequence.\nl.42 \\brokenmacro\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")

        # stdout_only_error: remove .log before returning so diagnostics come from stdout
        (work_dir / f"{work_tex.stem}.log").unlink()
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout=b"! Missing $ inserted.\nl.19 bad_underscore\n",
            stderr=b"",
        )

    with (
        patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value="pdflatex"),
        patch("resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_run),
    ):
        rc = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Acme",
                "--role", "Backend",
                "--job-id", "A-1",
                "--score", "8",
                "--reason", "Good match",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )

    stdout_out = capsys.readouterr().out
    row = db.get_job(jid, db_path=db_file)

    if mode == "success":
        assert rc == 0
        assert "COMPILED_OK" in stdout_out
        assert (out_dir / "Acme_Backend_A-1.pdf").is_file()
        assert row["status"] == "TAILORED"
    elif mode == "log_error":
        assert rc == 1
        assert "Undefined control sequence" in stdout_out
        assert "Undefined control sequence" in (row["fit_reason"] or "")
        assert row["status"] == "FAILED"
    else:
        assert rc == 1
        assert "Missing $ inserted" in stdout_out
        assert "Missing $ inserted" in (row["fit_reason"] or "")
        assert row["status"] == "FAILED"

    # Zero LaTeX auxiliary artifacts may survive in output_dir or draft dir
    for folder in (out_dir, tmp_path):
        for ext in build_resume.LATEX_ARTIFACT_SUFFIXES:
            assert list(folder.glob(f"*{ext}")) == [], f"Leftover {ext} in {folder}"
    assert observed_work_dirs and not observed_work_dirs[0].exists()


def test_find_pdflatex_miktex_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_local = tmp_path / "LocalAppData"
    miktex_exe = fake_local / "Programs" / "MiKTeX" / "miktex" / "bin" / "x64" / "pdflatex.exe"
    miktex_exe.parent.mkdir(parents=True, exist_ok=True)
    miktex_exe.write_bytes(b"")

    monkeypatch.setattr(build_resume.shutil, "which", lambda _name: None)
    monkeypatch.setattr(build_resume.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "NoPF"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "NoPF86"))

    assert build_resume.find_pdflatex() == str(miktex_exe)


# ---------------------------------------------------------------------------
# 2. user_data/ & RESUME_AGENT_USER_DIR resolution + setup errors
# ---------------------------------------------------------------------------


def test_user_data_env_override_and_missing_setup_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    custom_user = tmp_path / "my_user_data"
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(custom_user))

    assert config_loader.get_user_data_dir() == custom_user
    assert config_loader.get_default_profile_path() == custom_user / "config" / "profile.yaml"
    assert config_loader.get_default_base_resume_path() == custom_user / "base_resume.tex"
    assert config_loader.get_default_jobs_file() == custom_user / "jobs.txt"

    # Missing config error gives actionable template + env-var instructions
    with pytest.raises(config_loader.ConfigValidationError) as exc_cfg:
        config_loader.load_profile()
    msg_cfg = str(exc_cfg.value)
    assert "not found" in msg_cfg
    assert "templates" in msg_cfg
    assert config_loader.USER_DATA_ENV_VAR in msg_cfg

    # Missing base_resume.tex gives actionable template + env-var instructions
    q_dir = tmp_path / "queue"
    q_dir.mkdir()
    (q_dir / "job_1.txt").write_text("DB_ID: 1\n\nJob", encoding="utf-8")
    (q_dir / "filter_context.txt").write_text("MIN_LLM_FIT_SCORE: 6\n", encoding="utf-8")

    with patch.object(run_agent, "PROJECT_ROOT", tmp_path):
        # Simulate default PROJECT_ROOT check by passing custom_user directly via stage_sandbox
        with pytest.raises(FileNotFoundError) as exc_res:
            run_agent.stage_sandbox(
                tmp_path,
                tmp_path / "sandbox",
                base_resume_path=config_loader.get_default_base_resume_path(),
            )
    msg_res = str(exc_res.value)
    assert "base_resume.example.tex" in msg_res
    assert config_loader.USER_DATA_ENV_VAR in msg_res

    # Populate custom_user and confirm end-to-end resolution
    (custom_user / "config").mkdir(parents=True, exist_ok=True)
    shutil.copy2(TEMPLATE_RESUME, custom_user / "base_resume.tex")
    for name in ("profile", "filters", "sources", "apply", "operations"):
        shutil.copy2(
            TEMPLATE_CONFIG_DIR / f"{name}.example.yaml",
            custom_user / "config" / f"{name}.yaml",
        )

    loaded = config_loader.load_profile()
    assert loaded["personal"]["full_name"] == "Jane Doe"

    # answer_drafter resolves base_resume.tex from RESUME_AGENT_USER_DIR when project_root == answer_drafter.PROJECT_ROOT
    ctx = answer_drafter._load_resume_context({}, answer_drafter.PROJECT_ROOT)
    assert "Jane Doe" in ctx


# ---------------------------------------------------------------------------
# 3. Paths with spaces & Windows 10/11 compatibility helpers
# ---------------------------------------------------------------------------


def test_paths_with_spaces_across_build_scheduler_sandbox_and_dashboard(tmp_path: Path):
    spaced = tmp_path / "My Resume Workspace (v2)"
    spaced.mkdir(parents=True)

    # 3a. build_resume compile in space-containing directory
    db_file = spaced / "data" / "jobs.db"
    out_dir = spaced / "tailored resumes"
    q_dir = spaced / "queue dir"
    q_dir.mkdir(parents=True)
    jid, _ = db.upsert_job(raw_text="Space Path Role", status="PREFILTER_PASSED", db_path=db_file)
    job_file = q_dir / f"job_{jid}.txt"
    job_file.write_text(f"DB_ID: {jid}\n\nSpace test", encoding="utf-8")
    draft = spaced / "draft resume.tex"
    shutil.copy2(TEMPLATE_RESUME, draft)

    def fake_ok(cmd, **kwargs):
        work_dir, work_tex = _extract_pdflatex_paths(cmd)
        assert kwargs["cwd"] == str(work_dir)
        assert "My Resume Workspace (v2)" in str(work_dir)
        assert work_tex.name == Path(cmd[-1]).name
        (work_dir / f"{work_tex.stem}.pdf").write_bytes(b"%PDF-1.4 space-ok")
        (work_dir / f"{work_tex.stem}.log").write_text(
            f"Output written on {work_tex.stem}.pdf (1 page, 1234 bytes).\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    with (
        patch("resume_agent.tailoring.build_resume.find_pdflatex", return_value=r"C:\Program Files\MiKTeX\pdflatex.exe"),
        patch("resume_agent.tailoring.build_resume.subprocess.run", side_effect=fake_ok),
    ):
        rc = build_resume.main(
            [
                "compile",
                "--db-id", str(jid),
                "--job-file", str(job_file),
                "--company", "Space Co",
                "--role", "ML Eng",
                "--job-id", "SP-1",
                "--score", "9",
                "--reason", "Fits",
                "--tex-file", str(draft),
                "--db-path", str(db_file),
                "--output-dir", str(out_dir),
            ]
        )
    assert rc == 0
    assert (out_dir / "Space_Co_ML_Eng_SP-1.pdf").is_file()

    # 3b. setup_scheduler space quoting
    bat_with_spaces = spaced / "run_daily.bat"
    bat_with_spaces.write_text("@echo off\n", encoding="utf-8")
    cmd = setup_scheduler.build_create_command(
        "SpaceTask",
        "08:30",
        batch_path=bat_with_spaces,
        default_args="--trigger scheduled",
    )
    tr_idx = cmd.index("/TR") + 1
    assert cmd[tr_idx].startswith(f'"{bat_with_spaces.resolve()}"')
    assert cmd[tr_idx].endswith("--trigger scheduled")
    assert "My Resume Workspace (v2)" in setup_scheduler.format_command(cmd)

    # 3c. run_agent.stage_sandbox with spaces
    (spaced / "user_data").mkdir()
    (spaced / "docs").mkdir()
    shutil.copy2(TEMPLATE_RESUME, spaced / "user_data" / "base_resume.tex")
    shutil.copy2(PROJECT_ROOT / "docs" / "AGENT_PROMPT.md", spaced / "docs" / "AGENT_PROMPT.md")
    (spaced / "queue").mkdir()
    (spaced / "queue" / "filter_context.txt").write_text("MIN_LLM_FIT_SCORE: 6\n", encoding="utf-8")
    (spaced / "queue" / "job_1.txt").write_text("DB_ID: 1\n\nTest", encoding="utf-8")
    assert run_agent.stage_sandbox(spaced, spaced / "sandbox dir") == 1
    assert (spaced / "sandbox dir" / "base_resume.tex").is_file()

    # 3d. dashboard launch-apply with cmd.exe /k call for spaced batch path
    apply_cfg = spaced / "apply.yaml"
    shutil.copy2(TEMPLATE_CONFIG_DIR / "apply.example.yaml", apply_cfg)
    profile_cfg = spaced / "profile.yaml"
    shutil.copy2(TEMPLATE_CONFIG_DIR / "profile.example.yaml", profile_cfg)
    ops_cfg = spaced / "operations.yaml"
    shutil.copy2(TEMPLATE_CONFIG_DIR / "operations.example.yaml", ops_cfg)

    recorded_popen: list[list[str]] = []

    def fake_popen(argv, **kwargs):
        recorded_popen.append(list(argv))
        return object()

    app = dashboard.create_app(
        db_path=db_file,
        apply_config_path=apply_cfg,
        profile_path=profile_cfg,
        tailored_dir=out_dir,
        project_root=spaced,
        operations_path=ops_cfg,
        popen_fn=fake_popen,
    )
    client = TestClient(app)
    resp = client.post(f"/api/jobs/{jid}/launch-apply", json={"spawn": True})
    assert resp.status_code == 200
    assert recorded_popen == [
        ["cmd.exe", "/k", "call", str((spaced / "apply_batch.bat").resolve()), "--job-id", str(jid)]
    ]


def test_windows_helpers_clipboard_and_pid_alive(monkeypatch: pytest.MonkeyPatch):
    # Current PID is alive; 0, negative, bool, and >DWORD_MAX PIDs are safely False
    assert ops_utils.is_pid_alive(os.getpid()) is True
    assert ops_utils.is_pid_alive(0) is False
    assert ops_utils.is_pid_alive(-10) is False
    assert ops_utils.is_pid_alive(True) is False
    assert ops_utils.is_pid_alive(0x1_0000_0000) is False

    # Fallback clip.exe path uses UTF-16 bytes for Unicode paths/text
    captured_inputs: list[bytes] = []

    def fake_clip_run(cmd, **kwargs):
        captured_inputs.append(kwargs["input"])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(manual_assist, "_copy_to_clipboard_win32", lambda _t: False)
    monkeypatch.setattr(manual_assist.subprocess, "run", fake_clip_run)
    sample = "C:\\Résumé\\Café—Path.pdf"
    assert manual_assist._copy_to_clipboard(sample) is True
    assert captured_inputs == [sample.encode("utf-16")]


# ---------------------------------------------------------------------------
# 4. Repository privacy & portability hygiene
# ---------------------------------------------------------------------------


def test_repo_has_no_tracked_pii_user_paths_or_legacy_specs():
    tracked = subprocess.check_output(
        ["git", "ls-files"],
        cwd=str(PROJECT_ROOT),
        text=True,
        encoding="utf-8",
    ).splitlines()

    allowed_root_non_bat = {".gitignore", "requirements.txt"}

    for rel in tracked:
        assert not rel.startswith("user_data/"), f"Personal file must not be tracked: {rel}"
        assert not rel.startswith("config/"), f"Legacy config file must not be tracked: {rel}"
        assert rel != "jobs.txt", "jobs.txt must not be tracked at repo root"
        assert not re.match(r"^PHASE\d.*_SPEC\.md$", rel), f"Historical spec must be removed: {rel}"

        if "/" not in rel:
            is_allowed_root_md = rel.endswith(".md") and not re.match(r"^PHASE\d.*_SPEC\.md$", rel)
            assert rel in allowed_root_non_bat or rel.endswith(".bat") or is_allowed_root_md, (
                f"Unexpected non-entrypoint file at repo root: {rel}"
            )

    violations = pii_scanner.scan_tracked_files(PROJECT_ROOT)
    assert violations == [], f"PII scanner violations in tracked files: {violations}"

    expected_docs = {"docs/AGENT_PROMPT.md", "docs/ARCHITECTURE.md"}
    assert expected_docs.issubset(set(tracked))

    expected_templates = {
        "templates/base_resume.example.tex",
        "templates/jobs.example.txt",
        "templates/config/apply.example.yaml",
        "templates/config/filters.example.yaml",
        "templates/config/operations.example.yaml",
        "templates/config/profile.example.yaml",
        "templates/config/sources.example.yaml",
    }
    assert expected_templates.issubset(set(tracked))
    for tpl in expected_templates:
        assert (PROJECT_ROOT / tpl).is_file()


def _init_temp_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=str(repo_dir), check=True, capture_output=True)

    user_cfg = repo_dir / "user_data" / "config"
    user_cfg.mkdir(parents=True, exist_ok=True)
    (user_cfg / "profile.yaml").write_text(
        "\n".join(
            [
                "personal:",
                '  full_name: "Priya Ramanathan"',
                '  email: "priya.r@customdomain.org"',
                '  phone: "(416) 987-6543"',
                '  postal_code: "L5B 2T4"',
                "links:",
                '  github: "https://github.com/priyaramanathan"',
                '  linkedin: "https://linkedin.com/in/priya-ramanathan"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (repo_dir / "user_data" / "base_resume.tex").write_text(
        "\\begin{document}\n{\\Huge \\scshape {Priya Ramanathan}}\n\\end{document}\n",
        encoding="utf-8",
    )


def test_pii_scanner_tracked_and_staged_modes(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _init_temp_git_repo(repo_dir)

    # Clean tracked file passes --tracked
    clean_file = repo_dir / "notes.py"
    clean_file.write_text("# Generic Jane Doe example\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.py"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "clean"], cwd=str(repo_dir), check=True, capture_output=True)
    assert pii_scanner.main(["--tracked", "--project-root", str(repo_dir)]) == 0

    # Leaked personal token + OS profile path fails --tracked
    synthetic_home = "/home/" + "alice/" + "work"
    leaked_file = repo_dir / "leak.py"
    leaked_file.write_text(f"EMAIL = 'priya.r@customdomain.org'\nPATH = '{synthetic_home}'\n", encoding="utf-8")
    subprocess.run(["git", "add", "leak.py"], cwd=str(repo_dir), check=True)
    assert pii_scanner.main(["--staged", "--project-root", str(repo_dir)]) == 1
    subprocess.run(["git", "commit", "-m", "leak"], cwd=str(repo_dir), check=True, capture_output=True)
    assert pii_scanner.main(["--tracked", "--project-root", str(repo_dir)]) == 1

    # Staging a file under user_data/ fails --staged
    subprocess.run(["git", "add", "-f", "user_data/config/profile.yaml"], cwd=str(repo_dir), check=True)
    assert pii_scanner.main(["--staged", "--project-root", str(repo_dir)]) == 1
