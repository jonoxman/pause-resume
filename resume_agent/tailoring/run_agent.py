import argparse
import concurrent.futures
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db, ops_utils
from resume_agent.core.progress import ProgressReporter
from resume_agent.tailoring import build_resume, fit_scorer

DEFAULT_SANDBOX_DIR = PROJECT_ROOT / "sandbox"

# Single place to configure the tailoring agent models (overridable via env or CLI flags)
DEFAULT_FIT_MODEL = "gemini-4-hydrogen-low"
DEFAULT_AGENT_MODEL = os.environ.get("RESUME_AGENT_MODEL", "gemini-4-hydrogen-low")
DEFAULT_TAILOR_FALLBACK_MODEL = os.environ.get(
    "RESUME_AGENT_FALLBACK_MODEL",
    "gemini-4-hydrogen-medium",
)
DEFAULT_TAILOR_WORKERS = 3

_RATE_LIMIT_RE = re.compile(
    r"(?:\b429\b|rate[\s_-]*limit|too\s+many\s+requests|resource[_\s-]*exhausted)",
    re.IGNORECASE,
)


def build_agent_prompt(
    build_script_path: Path,
    *,
    queue_dir: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
    job_filename: Optional[str] = None,
    skip_csv: bool = False,
) -> str:
    script_posix = build_script_path.resolve().as_posix()
    extra_flags: list[str] = []
    if db_path is not None:
        extra_flags.append(f'--db-path "{Path(db_path).resolve().as_posix()}"')
    if output_dir is not None:
        extra_flags.append(f'--output-dir "{Path(output_dir).resolve().as_posix()}"')
    if skip_csv:
        extra_flags.append("--no-csv")
    extra_hint = (" " + " ".join(extra_flags)) if extra_flags else ""
    queue_hint = (
        f" (synced from {Path(queue_dir).resolve().as_posix()})"
        if queue_dir is not None
        else ""
    )
    target_desc = f"queue/{job_filename}" if job_filename else "every queue/job_*.txt file"
    return (
        "Read AGENT_PROMPT.md and queue/filter_context.txt once, then read base_resume.tex once. "
        f"Process {target_desc}{queue_hint} sequentially according to AGENT_PROMPT.md. "
        f'When invoking the compiler/skipper script, run `python "{script_posix}"{extra_hint}` '
        "and always include `--db-id <DB_ID>` from each job file header."
    )


def _resolve_base_resume_source(
    project_root: Path,
    base_resume_path: Optional[Path | str] = None,
) -> Path:
    """Resolves the read-only base_resume.tex path from user_data/ or explicit override."""
    if base_resume_path is not None:
        return config_loader.resolve_project_path(base_resume_path, project_root)
    if project_root.resolve() == PROJECT_ROOT.resolve():
        return config_loader.get_default_base_resume_path()
    user_candidate = project_root / "user_data" / "base_resume.tex"
    if user_candidate.exists():
        return user_candidate
    legacy_candidate = project_root / "base_resume.tex"
    if legacy_candidate.exists():
        return legacy_candidate
    return user_candidate


def _enrich_sandbox_filter_context(ctx_path: Path, project_root: Path) -> None:
    """Backfills missing geo-eligibility keys in sandbox/queue/filter_context.txt for live runs."""
    if not ctx_path.is_file() or project_root.resolve() != PROJECT_ROOT.resolve():
        return
    try:
        raw = ctx_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    extra_lines: list[str] = []
    if "RESIDENCE_COUNTRY:" not in raw or "AUTHORIZED_COUNTRIES:" not in raw:
        prof_path = config_loader.get_default_profile_path()
        if prof_path.exists():
            try:
                prof = config_loader.load_profile(prof_path)
                country = str((prof.get("personal") or {}).get("country") or "").strip()
                if country and country.lower() not in ("fill_me", "pause_for_human") and "RESIDENCE_COUNTRY:" not in raw:
                    extra_lines.append(f"RESIDENCE_COUNTRY: {country}")
                auth = [
                    str(c).strip()
                    for c in ((prof.get("work_authorization") or {}).get("authorized_countries") or ())
                    if isinstance(c, str) and str(c).strip().lower() not in ("", "fill_me", "pause_for_human")
                ]
                if auth and "AUTHORIZED_COUNTRIES:" not in raw:
                    extra_lines.append(f"AUTHORIZED_COUNTRIES: {', '.join(auth)}")
            except Exception:
                pass

    if "ALLOWED_LOCATIONS:" not in raw:
        flt_path = config_loader.get_default_filters_path()
        if flt_path.exists():
            try:
                _, active_prof = config_loader.get_active_filter_profile(flt_path)
                allowed = [str(x).strip() for x in (active_prof.get("allowed_locations") or ()) if str(x).strip()]
                disallowed = [str(x).strip() for x in (active_prof.get("disallowed_locations") or ()) if str(x).strip()]
                if allowed:
                    extra_lines.append(f"ALLOWED_LOCATIONS: {', '.join(allowed)}")
                if disallowed and "DISALLOWED_LOCATIONS:" not in raw:
                    extra_lines.append(f"DISALLOWED_LOCATIONS: {', '.join(disallowed)}")
            except Exception:
                pass

    if extra_lines:
        suffix = "" if raw.endswith("\n") else "\n"
        ctx_path.write_text(raw + suffix + "\n".join(extra_lines) + "\n", encoding="utf-8")


def stage_sandbox(
    project_root: Path,
    sandbox_dir: Path,
    *,
    base_resume_path: Optional[Path | str] = None,
    queue_dir: Optional[Path | str] = None,
    job_file: Optional[Path | str] = None,
) -> int:
    """
    Rebuilds sandbox/ containing ONLY base_resume.tex, AGENT_PROMPT.md, and staged queue/ files.
    When `job_file` is provided, stages only that single job file plus non-job queue files (e.g. filter_context.txt).
    Never copies data/jobs.db, user_data/config/, or harness scripts into sandbox/.
    Returns the number of staged job_*.txt files.
    """
    queue_src = Path(queue_dir) if queue_dir is not None else (project_root / "queue")
    if job_file is not None:
        target_job = Path(job_file)
        if not target_job.is_file():
            return 0
        job_files = [target_job]
    else:
        job_files = sorted(queue_src.glob("job_*.txt")) if queue_src.exists() else []
        if not job_files:
            return 0

    resume_src = _resolve_base_resume_source(project_root, base_resume_path=base_resume_path)
    if not resume_src.exists():
        template_hint = config_loader.TEMPLATES_DIR / "base_resume.example.tex"
        raise FileNotFoundError(
            f"Base resume not found: {resume_src}. Copy '{template_hint}' to '{resume_src}' "
            f"(or set {config_loader.USER_DATA_ENV_VAR}) before running the tailoring agent."
        )

    prompt_src = project_root / "docs" / "AGENT_PROMPT.md"
    if not prompt_src.exists():
        legacy_prompt = project_root / "AGENT_PROMPT.md"
        if legacy_prompt.exists():
            prompt_src = legacy_prompt
        else:
            raise FileNotFoundError(f"Required file missing in project: {prompt_src}")

    if sandbox_dir.exists():
        shutil.rmtree(sandbox_dir)
    sandbox_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(resume_src, sandbox_dir / "base_resume.tex")
    shutil.copy2(prompt_src, sandbox_dir / "AGENT_PROMPT.md")

    sandbox_queue = sandbox_dir / "queue"
    sandbox_queue.mkdir(parents=True, exist_ok=True)
    if queue_src.exists():
        for item in queue_src.iterdir():
            if item.is_file() and not item.name.startswith("job_"):
                shutil.copy2(item, sandbox_queue / item.name)
    _enrich_sandbox_filter_context(sandbox_queue / "filter_context.txt", project_root)
    for jf in job_files:
        shutil.copy2(jf, sandbox_queue / jf.name)

    return len(job_files)


def _should_retry_with_fallback(
    db_id: Optional[int],
    db_path: Path,
    job_path: Path,
) -> bool:
    """Returns True if the job remains FAILED (LATEX_ERROR/OVERFLOW/STYLE_ERROR) and its queue file still exists."""
    if db_id is None or not job_path.exists() or not db_path.exists():
        return False
    job_row = db.get_job(db_id, db_path=db_path)
    if not job_row or job_row.get("status") != "FAILED":
        return False
    reason = str(job_row.get("fit_reason") or "").upper()
    if not reason:
        return True
    return any(tag in reason for tag in ("LATEX_ERROR", "OVERFLOW", "STYLE_ERROR"))


def _sync_completed_job_file(
    db_id: Optional[int],
    db_path: Path,
    job_path: Path,
    sandbox_dir: Path,
) -> None:
    """Removes `job_path` from queue_dir if build_resume completed it in sandbox/ or DB."""
    if not job_path.exists():
        return
    sandbox_copy = sandbox_dir / "queue" / job_path.name
    if not sandbox_copy.exists():
        job_path.unlink(missing_ok=True)
        return
    if db_id is not None and db_path.exists():
        job_row = db.get_job(db_id, db_path=db_path)
        if job_row and job_row.get("status") in ("TAILORED", "READY_FOR_REVIEW", "REJECTED_LLM"):
            job_path.unlink(missing_ok=True)


def _is_rate_limit_output(text: str) -> bool:
    return bool(text and _RATE_LIMIT_RE.search(text))


class _WorkerRateCooldown:
    """Shared cooldown coordinator preventing worker stampedes on HTTP 429."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until_mono = 0.0

    def wait_if_needed(self) -> None:
        while True:
            with self._lock:
                remaining = self._until_mono - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 1.0))

    def trigger(self, delay_sec: float) -> None:
        with self._lock:
            target = time.monotonic() + max(0.0, float(delay_sec))
            if target > self._until_mono:
                self._until_mono = target


def _invoke_agy(
    *,
    agy_exe: str,
    model: str,
    sandbox_dir: Path,
    resolved_output_dir: Path,
    resolved_db_path: Path,
    resolved_queue_dir: Path,
    prompt: str,
    capture_output: bool = False,
) -> tuple[int, str]:
    cmd = [
        agy_exe,
        "--model",
        model,
        "--dangerously-skip-permissions",
        "--sandbox",
        "--add-dir",
        str(resolved_output_dir),
        "--add-dir",
        str(resolved_db_path.parent),
        "--add-dir",
        str(resolved_queue_dir),
        "-p",
        prompt,
    ]
    try:
        if capture_output:
            result = subprocess.run(
                cmd,
                cwd=str(sandbox_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            combined = "\n".join(
                part.strip()
                for part in (getattr(result, "stdout", None) or "", getattr(result, "stderr", None) or "")
                if part and part.strip()
            )
            return int(result.returncode), combined
        result = subprocess.run(cmd, cwd=str(sandbox_dir))
        combined = "\n".join(
            part.strip()
            for part in (getattr(result, "stdout", None) or "", getattr(result, "stderr", None) or "")
            if part and part.strip()
        )
        return int(result.returncode), combined
    except FileNotFoundError:
        return 1, "[ERROR] 'agy' CLI executable not found in PATH."


def _invoke_agy_with_backoff(
    *,
    agy_exe: str,
    model: str,
    sandbox_dir: Path,
    resolved_output_dir: Path,
    resolved_db_path: Path,
    resolved_queue_dir: Path,
    prompt: str,
    capture_output: bool,
    cooldown: _WorkerRateCooldown,
    max_rate_limit_retries: int = 2,
    retry_base_delay_sec: float = 2.0,
) -> tuple[int, str]:
    for attempt in range(max_rate_limit_retries + 1):
        cooldown.wait_if_needed()
        rc, output = _invoke_agy(
            agy_exe=agy_exe,
            model=model,
            sandbox_dir=sandbox_dir,
            resolved_output_dir=resolved_output_dir,
            resolved_db_path=resolved_db_path,
            resolved_queue_dir=resolved_queue_dir,
            prompt=prompt,
            capture_output=capture_output,
        )
        if rc != 0 and _is_rate_limit_output(output) and attempt < max_rate_limit_retries:
            delay = max(0.0, float(retry_base_delay_sec)) * (2**attempt) + random.uniform(0.0, 0.5)
            cooldown.trigger(delay)
            if delay > 0:
                time.sleep(delay)
            continue
        return rc, output
    return 1, "Rate limit retries exhausted."


def _summarize_job_outcome(
    job_path: Path,
    db_id: Optional[int],
    db_path: Path,
    rc: int,
    captured_output: str,
) -> str:
    if db_id is not None and db_path.exists():
        row = db.get_job(db_id, db_path=db_path)
        if row:
            status = row.get("status") or "UNKNOWN"
            score = row.get("fit_score")
            score_tag = f" fit={score}" if score is not None else ""
            if status in ("TAILORED", "READY_FOR_REVIEW", "REJECTED_LLM"):
                return f"{job_path.name} -> {status}{score_tag}"
            reason = str(row.get("fit_reason") or "").strip()
            if reason:
                return f"{job_path.name} -> {status}{score_tag} ({reason[:60]})"
            return f"{job_path.name} -> {status}{score_tag}"
    if rc != 0 and captured_output:
        last_line = captured_output.splitlines()[-1][:60]
        return f"{job_path.name} -> rc={rc} ({last_line})"
    return f"{job_path.name} -> rc={rc}"


def _load_pipeline_runtime_defaults(operations_path: Optional[Path | str] = None) -> dict[str, int]:
    """Loads optional concurrency/batch defaults from operations.yaml without failing if missing."""
    defaults = {
        "tailor_max_workers": DEFAULT_TAILOR_WORKERS,
        "fit_batch_size": fit_scorer.DEFAULT_BATCH_SIZE,
        "fit_max_workers": fit_scorer.DEFAULT_FIT_MAX_WORKERS,
    }
    try:
        ops_cfg = config_loader.load_operations_config(operations_path, missing_ok=True)
        pipe = ops_cfg.get("pipeline") or {}
        defaults["tailor_max_workers"] = int(pipe.get("tailor_max_workers", DEFAULT_TAILOR_WORKERS))
        defaults["fit_batch_size"] = int(pipe.get("fit_batch_size", fit_scorer.DEFAULT_BATCH_SIZE))
        defaults["fit_max_workers"] = int(pipe.get("fit_max_workers", fit_scorer.DEFAULT_FIT_MAX_WORKERS))
    except Exception:
        pass
    return defaults


def run_headless_agent(
    *,
    model: Optional[str] = None,
    tailor_model: Optional[str] = None,
    tailor_fallback_model: str = DEFAULT_TAILOR_FALLBACK_MODEL,
    fit_model: str = DEFAULT_FIT_MODEL,
    skip_fit_prepass: bool = False,
    sandbox_dir: Path = DEFAULT_SANDBOX_DIR,
    keep_sandbox: bool = False,
    base_resume_path: Optional[Path | str] = None,
    queue_dir: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
    workers: Optional[int] = None,
    fit_batch_size: Optional[int] = None,
    fit_max_workers: Optional[int] = None,
    operations_path: Optional[Path | str] = None,
    retry_base_delay_sec: float = 2.0,
) -> int:
    if workers is not None and (isinstance(workers, bool) or int(workers) < 1):
        raise ValueError(f"--workers must be an integer >= 1, got {workers!r}.")

    resolved_queue_dir = (
        Path(queue_dir).resolve() if queue_dir is not None else (PROJECT_ROOT / "queue")
    )
    resolved_db_path = (
        Path(db_path).resolve() if db_path is not None else (PROJECT_ROOT / "data" / "jobs.db")
    )
    resolved_output_dir = (
        Path(output_dir).resolve()
        if output_dir is not None
        else (PROJECT_ROOT / "tailored_resumes")
    )
    primary_model = (tailor_model or model or DEFAULT_AGENT_MODEL).strip()

    runtime_defaults = _load_pipeline_runtime_defaults(operations_path)
    effective_workers = max(
        1,
        int(workers) if workers is not None else runtime_defaults["tailor_max_workers"],
    )
    effective_fit_batch = max(
        1,
        int(fit_batch_size) if fit_batch_size is not None else runtime_defaults["fit_batch_size"],
    )
    effective_fit_workers = max(
        1,
        int(fit_max_workers) if fit_max_workers is not None else runtime_defaults["fit_max_workers"],
    )

    if not skip_fit_prepass:
        fit_scorer.score_staged_queue(
            queue_dir=resolved_queue_dir,
            db_path=resolved_db_path,
            output_dir=resolved_output_dir,
            base_resume_path=base_resume_path,
            fit_model=fit_model,
            batch_size=effective_fit_batch,
            max_workers=effective_fit_workers,
            project_root=PROJECT_ROOT,
            retry_base_delay_sec=retry_base_delay_sec,
        )

    surviving_jobs = (
        sorted(resolved_queue_dir.glob("job_*.txt"))
        if resolved_queue_dir.exists()
        else []
    )

    agy_exe = ops_utils.find_agy_executable("agy") or "agy"
    build_script = Path(__file__).resolve().parent / "build_resume.py"

    # Backwards-compatible fallback when queue_dir has no files on disk (e.g. mocked stage_sandbox in unit tests)
    if not surviving_jobs:
        count = stage_sandbox(
            PROJECT_ROOT,
            sandbox_dir,
            base_resume_path=base_resume_path,
            queue_dir=resolved_queue_dir,
        )
        if count == 0:
            print("No staged jobs found in 'queue\\job_*.txt'. Run prep_batch.bat first.", flush=True)
            return 0

        prompt = build_agent_prompt(
            build_script,
            queue_dir=queue_dir,
            db_path=db_path,
            output_dir=output_dir,
        )
        print(
            f"Launching Antigravity headless batch ({count} job(s)) with model '{primary_model}'...",
            flush=True,
        )
        try:
            rc, _ = _invoke_agy(
                agy_exe=agy_exe,
                model=primary_model,
                sandbox_dir=sandbox_dir,
                resolved_output_dir=resolved_output_dir,
                resolved_db_path=resolved_db_path,
                resolved_queue_dir=resolved_queue_dir,
                prompt=prompt,
                capture_output=False,
            )
            return rc
        finally:
            if not keep_sandbox and sandbox_dir.exists():
                shutil.rmtree(sandbox_dir, ignore_errors=True)

    total = len(surviving_jobs)
    pool_workers = min(effective_workers, total)
    capture_mode = pool_workers > 1
    skip_per_job_csv = total > 1
    reporter = ProgressReporter("Tailor", total)
    reporter.start(f"workers={pool_workers}, model={primary_model}")

    cooldown = _WorkerRateCooldown()
    db_sync_lock = threading.Lock()
    overall_rc = 0
    rc_lock = threading.Lock()

    def _process_one_job(job_path: Path) -> int:
        job_sandbox_dir = sandbox_dir / job_path.stem
        try:
            count = stage_sandbox(
                PROJECT_ROOT,
                job_sandbox_dir,
                base_resume_path=base_resume_path,
                queue_dir=resolved_queue_dir,
                job_file=job_path,
            )
            if count == 0:
                reporter.advance(1, detail=f"{job_path.name} -> skipped (missing)")
                return 0

            prompt = build_agent_prompt(
                build_script,
                queue_dir=queue_dir,
                db_path=db_path,
                output_dir=output_dir,
                job_filename=job_path.name,
                skip_csv=skip_per_job_csv,
            )
            if not capture_mode:
                reporter.log(
                    f"Launching isolated job {job_path.name} in '{job_sandbox_dir.name}/' "
                    f"with model '{primary_model}'..."
                )

            rc, out_text = _invoke_agy_with_backoff(
                agy_exe=agy_exe,
                model=primary_model,
                sandbox_dir=job_sandbox_dir,
                resolved_output_dir=resolved_output_dir,
                resolved_db_path=resolved_db_path,
                resolved_queue_dir=resolved_queue_dir,
                prompt=prompt,
                capture_output=capture_mode,
                cooldown=cooldown,
                retry_base_delay_sec=retry_base_delay_sec,
            )

            db_id = build_resume._infer_db_id(None, str(job_path))
            with db_sync_lock:
                _sync_completed_job_file(db_id, resolved_db_path, job_path, job_sandbox_dir)
                needs_fallback = bool(
                    tailor_fallback_model
                    and tailor_fallback_model != primary_model
                    and _should_retry_with_fallback(db_id, resolved_db_path, job_path)
                )

            if needs_fallback:
                reporter.log(
                    f"Retrying failed job {job_path.name} with fallback model '{tailor_fallback_model}'..."
                )
                stage_sandbox(
                    PROJECT_ROOT,
                    job_sandbox_dir,
                    base_resume_path=base_resume_path,
                    queue_dir=resolved_queue_dir,
                    job_file=job_path,
                )
                rc, out_text = _invoke_agy_with_backoff(
                    agy_exe=agy_exe,
                    model=tailor_fallback_model,
                    sandbox_dir=job_sandbox_dir,
                    resolved_output_dir=resolved_output_dir,
                    resolved_db_path=resolved_db_path,
                    resolved_queue_dir=resolved_queue_dir,
                    prompt=prompt,
                    capture_output=capture_mode,
                    cooldown=cooldown,
                    retry_base_delay_sec=retry_base_delay_sec,
                )
                with db_sync_lock:
                    _sync_completed_job_file(db_id, resolved_db_path, job_path, job_sandbox_dir)

            with db_sync_lock:
                detail = _summarize_job_outcome(job_path, db_id, resolved_db_path, rc, out_text)
            reporter.advance(1, detail=detail)
            return rc
        finally:
            if not keep_sandbox and job_sandbox_dir.exists():
                shutil.rmtree(job_sandbox_dir, ignore_errors=True)

    try:
        if pool_workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as executor:
                futures = [executor.submit(_process_one_job, jp) for jp in surviving_jobs]
                for fut in concurrent.futures.as_completed(futures):
                    rc = fut.result()
                    if rc != 0:
                        with rc_lock:
                            overall_rc = rc
        else:
            for jp in surviving_jobs:
                rc = _process_one_job(jp)
                if rc != 0:
                    overall_rc = rc
    finally:
        if not keep_sandbox and sandbox_dir.exists():
            try:
                if not any(sandbox_dir.iterdir()):
                    sandbox_dir.rmdir()
            except OSError:
                pass

    if resolved_db_path.exists():
        db.export_summary_csv(
            csv_path=resolved_output_dir / "batch_summary.csv",
            db_path=resolved_db_path,
        )

    reporter.finish(f"rc={overall_rc}")
    return overall_rc


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Isolated Sandbox Launcher for Resume Tailoring Agent")
    parser.add_argument("--model", default=None, help="Alias/override for --tailor-model")
    parser.add_argument(
        "--tailor-model",
        default=None,
        help=f"Primary Antigravity model for 1-job LaTeX tailoring (default: {DEFAULT_AGENT_MODEL})",
    )
    parser.add_argument(
        "--tailor-fallback-model",
        default=DEFAULT_TAILOR_FALLBACK_MODEL,
        help=f"Fallback Antigravity model on FAILED (LATEX_ERROR/OVERFLOW) (default: {DEFAULT_TAILOR_FALLBACK_MODEL})",
    )
    parser.add_argument(
        "--fit-model",
        default=DEFAULT_FIT_MODEL,
        help=f"Model for batched JSON fit-scoring pre-pass (default: {DEFAULT_FIT_MODEL})",
    )
    parser.add_argument(
        "--skip-fit-prepass",
        action="store_true",
        help="Skip the batched fit-scoring pre-pass before launching tailoring",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help=f"Max parallel per-job tailoring sandboxes (default: operations.yaml tailor_max_workers or {DEFAULT_TAILOR_WORKERS})",
    )
    parser.add_argument("--sandbox-dir", default=str(DEFAULT_SANDBOX_DIR), help="Path to temporary sandbox directory")
    parser.add_argument("--keep-sandbox", action="store_true", help="Preserve sandbox/ after completion for debugging")
    parser.add_argument(
        "--base-resume-path",
        default=None,
        help="Path to base_resume.tex (default: user_data/base_resume.tex)",
    )
    parser.add_argument(
        "--queue-dir",
        default=None,
        help="Path to queue directory containing staged job_*.txt files",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite jobs database",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Path to tailored_resumes output directory",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_headless_agent(
        model=args.model,
        tailor_model=args.tailor_model,
        tailor_fallback_model=args.tailor_fallback_model,
        fit_model=args.fit_model,
        skip_fit_prepass=args.skip_fit_prepass,
        workers=args.workers,
        sandbox_dir=Path(args.sandbox_dir),
        keep_sandbox=args.keep_sandbox,
        base_resume_path=args.base_resume_path,
        queue_dir=args.queue_dir,
        db_path=args.db_path,
        output_dir=args.output_dir,
    )


if __name__ == "__main__":
    sys.exit(main())
