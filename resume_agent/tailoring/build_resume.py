import argparse
from dataclasses import dataclass
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from resume_agent import PROJECT_ROOT
from resume_agent.core import db
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "tailored_resumes"
ROOT_QUEUE_DIR = PROJECT_ROOT / "queue"
PDFLATEX_TIMEOUT_SECONDS = 60
LATEX_ARTIFACT_SUFFIXES = (
    ".aux",
    ".log",
    ".out",
    ".fls",
    ".fdb_latexmk",
    ".synctex.gz",
    ".toc",
)

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

BANNED_RESUME_CLICHES = (
    "spearheaded",
    "synergized",
    "delved",
    "testament",
    "cutting-edge",
    "transformative",
    "paramount",
    "tapestry",
    "overarching",
    "pivotal",
    "seamless",
    "seamlessly",
    "holistic",
    "fostered",
    "harnessed",
    "poised",
    "realm",
    "landscape",
    "fast-paced",
    "leveraged",
    "utilized",
    "streamlined",
    "innovative",
    "impactful",
)
_BANNED_RESUME_CLICHE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in BANNED_RESUME_CLICHES) + r")\b",
    re.IGNORECASE,
)


def _strip_tex_comments(text: str) -> str:
    """Removes unescaped LaTeX `%` comments line by line while preserving `\\%`."""
    kept_lines: list[str] = []
    for line in text.splitlines():
        m = re.search(r"(?<!\\)(?:\\\\)*%", line)
        if m:
            kept = line[: m.start()]
            if not kept.strip():
                continue
            kept_lines.append(kept)
        else:
            kept_lines.append(line)
    return "\n".join(kept_lines)


def _strip_latex_formatting(text: str) -> str:
    """Unwraps common inline LaTeX formatting macros and escapes for style linting."""
    cleaned = text
    cleaned = re.sub(r"\\href\{[^{}]*\}\{([^{}]*)\}", r"\1", cleaned)
    for macro in ("textbf", "textit", "textsc", "emph", "underline", "text", "mathrm", "texttt"):
        pattern = re.compile(rf"\\{macro}\{{([^{{}}]*)\}}")
        while pattern.search(cleaned):
            cleaned = pattern.sub(r"\1", cleaned)
    for src, dst in ((r"\&", "&"), (r"\%", "%"), (r"\$", "$"), (r"\#", "#"), (r"\_", "_")):
        cleaned = cleaned.replace(src, dst)
    cleaned = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", cleaned)
    cleaned = re.sub(r"\\[a-zA-Z]+\*?", " ", cleaned)
    cleaned = cleaned.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", cleaned).strip()


def lint_resume_style(tex_text: str) -> list[str]:
    """
    Checks active `\\item` bullets inside `\\begin{document}...\\end{document}` for:
    (a) banned AI cliche words/phrases, and
    (b) duplicate leading verbs within the same `\\begin{itemize}...\\end{itemize}` block.
    """
    if not isinstance(tex_text, str) or not tex_text.strip():
        return []

    body = _strip_tex_comments(tex_text.replace("\r\n", "\n").replace("\r", "\n"))
    begin_match = re.search(r"\\begin\{document\}", body)
    if begin_match:
        body = body[begin_match.end() :]
    end_match = re.search(r"\\end\{document\}", body)
    if end_match:
        body = body[: end_match.start()]

    violations: list[str] = []

    # (a) Banned AI cliches across all active \item bullets
    all_items = re.split(r"\\item\b(?:\s*\[[^\]]*\])?", body)[1:]
    seen_cliches: set[str] = set()
    for raw_item in all_items:
        # Stop at \end{itemize} or next section header if \item was followed by trailing content
        item_chunk = re.split(r"\\end\{itemize\}|\\header\{|\\section\*?\{", raw_item, maxsplit=1)[0]
        plain = _strip_latex_formatting(item_chunk)
        for match in _BANNED_RESUME_CLICHE_RE.finditer(plain):
            phrase = match.group(0).lower()
            if phrase not in seen_cliches:
                seen_cliches.add(phrase)
                violations.append(f"Banned AI cliche '{phrase}'")

    # (b) Duplicate leading verbs within each \begin{itemize}...\end{itemize} block
    for block_match in re.finditer(r"\\begin\{itemize\}(.*?)\\end\{itemize\}", body, flags=re.DOTALL):
        block_body = block_match.group(1)
        block_items = re.split(r"\\item\b(?:\s*\[[^\]]*\])?", block_body)[1:]
        verb_counts: dict[str, int] = {}
        for raw_item in block_items:
            raw_stripped = raw_item.lstrip()
            # Skip Skills-style category rows like \item \textbf{Languages:} ...
            if re.match(r"\\textbf\{[^}]+:\}", raw_stripped):
                continue
            plain = _strip_latex_formatting(raw_stripped)
            if not plain:
                continue
            if re.match(r"^[A-Za-z0-9 &/+-]+:\s*", plain):
                continue
            m_verb = re.match(r"^['\"`]*([A-Za-z]+(?:-[A-Za-z]+)?)", plain)
            if not m_verb:
                continue
            verb = m_verb.group(1).lower()
            verb_counts[verb] = verb_counts.get(verb, 0) + 1

        for verb, count in verb_counts.items():
            if count >= 2:
                violations.append(f"Duplicate leading verb '{verb}' ({count}x in itemize block)")

    return violations


def sanitize(text: str) -> str:
    """Strips invalid Windows filename characters, reserved names, and normalizes whitespace."""
    clean = re.sub(r'[\\/*?:"<>|,\x00-\x1f]', "", text or "")
    clean = re.sub(r"\s+", "_", clean.strip())
    clean = clean.strip("._ ")
    if not clean:
        return "Unknown"
    if clean.upper() in WINDOWS_RESERVED_NAMES:
        clean = f"_{clean}"
    return clean[:45] or "Unknown"


def _infer_db_id(explicit_db_id: Optional[int], job_file: str) -> Optional[int]:
    """Uses explicit --db-id if provided, otherwise attempts to read DB_ID from job_file."""
    if explicit_db_id is not None:
        return explicit_db_id

    p = Path(job_file)
    if p.exists():
        try:
            head = p.read_text(encoding="utf-8", errors="ignore")[:256]
            m = re.search(r"^DB_ID:\s*(\d+)\b", head, re.MULTILINE)
            if m:
                return int(m.group(1))
        except OSError:
            pass

    m_name = re.match(r"^job_(\d+)\.txt$", p.name, re.IGNORECASE)
    if m_name:
        return int(m_name.group(1))
    return None


def _format_stored_path(path: Path) -> str:
    """Formats path relative to PROJECT_ROOT when inside workspace, else full path."""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def _remove_queued_job_file(job_file: str, db_path: Path) -> None:
    """Removes the processed job file from CWD/sandbox queue and root queue (when using root DB)."""
    job_path = Path(job_file)
    try:
        job_path.unlink(missing_ok=True)
    except OSError:
        pass

    if Path(db_path).resolve() == db.DEFAULT_DB_PATH.resolve():
        root_copy = ROOT_QUEUE_DIR / job_path.name
        try:
            root_copy.unlink(missing_ok=True)
        except OSError:
            pass


def _sync_db_and_csv(
    *,
    db_id: Optional[int],
    db_path: Path,
    output_dir: Path,
    status: str,
    company: str,
    role: str,
    job_id: str,
    score: int,
    reason: str,
    tex_path: Optional[str] = None,
    pdf_path: Optional[str] = None,
    note: Optional[str] = None,
    skip_csv: bool = False,
) -> None:
    """Updates SQLite row + job_events (if db_id exists in DB) and optionally regenerates batch_summary.csv."""
    if db_id is not None and db.get_job(db_id, db_path=db_path) is not None:
        db.update_tailoring_result(
            db_id,
            status=status,
            company=company,
            role=role,
            job_id=job_id,
            fit_score=score,
            fit_reason=reason,
            tailored_tex_path=tex_path,
            tailored_pdf_path=pdf_path,
            note=note,
            db_path=db_path,
        )
    if not skip_csv:
        db.export_summary_csv(csv_path=output_dir / "batch_summary.csv", db_path=db_path)


def handle_skip(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir)
    db_path = Path(args.db_path)
    db_id = _infer_db_id(args.db_id, args.job_file)

    _sync_db_and_csv(
        db_id=db_id,
        db_path=db_path,
        output_dir=output_dir,
        status="REJECTED_LLM",
        company=args.company,
        role=args.role,
        job_id=args.job_id,
        score=args.score,
        reason=args.reason,
        note=f"Skipped by LLM (score={args.score}): {args.reason}",
        skip_csv=bool(getattr(args, "no_csv", False)),
    )
    _remove_queued_job_file(args.job_file, db_path)
    print(f"SKIPPED_OK | {args.company} - {args.role} ({args.job_id}) logged and removed from queue.")
    return 0


def _build_unique_stem(
    output_dir: Path,
    company: str,
    role: str,
    job_id: str,
    db_id: Optional[int],
    db_path: Optional[Path | str] = None,
) -> Path:
    base_name = f"{sanitize(company)}_{sanitize(role)}_{sanitize(job_id)}"
    candidate = output_dir / base_name
    if db_id is not None and (candidate.with_suffix(".pdf").exists() or candidate.with_suffix(".tex").exists()):
        resolved_db = Path(db_path) if db_path is not None else db.DEFAULT_DB_PATH
        existing = db.get_job(db_id, db_path=resolved_db) if resolved_db.exists() else None
        existing_pdf = (existing or {}).get("tailored_pdf_path") or ""
        candidate_pdf = candidate.with_suffix(".pdf")
        try:
            same_target = bool(
                existing_pdf and Path(existing_pdf).resolve() == candidate_pdf.resolve()
            )
        except OSError:
            same_target = False
        if not same_target:
            return output_dir / f"{sanitize(company)}_{sanitize(role)}_DB{db_id}"
    return candidate


def find_pdflatex() -> Optional[str]:
    """Finds pdflatex on PATH or in standard Windows MiKTeX installation directories."""
    on_path = shutil.which("pdflatex")
    if on_path:
        return on_path

    if sys.platform != "win32" and os.name != "nt":
        return None

    env_roots: list[Path] = []
    for env_key in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw:
            env_roots.append(Path(raw))

    candidates: list[Path] = []
    for root in env_roots:
        candidates.extend(
            [
                root / "Programs" / "MiKTeX" / "miktex" / "bin" / "x64" / "pdflatex.exe",
                root / "Programs" / "MiKTeX" / "miktex" / "bin" / "pdflatex.exe",
                root / "MiKTeX" / "miktex" / "bin" / "x64" / "pdflatex.exe",
                root / "MiKTeX" / "miktex" / "bin" / "pdflatex.exe",
            ]
        )
        for base in (root, root / "Programs"):
            if base.is_dir():
                candidates.extend(sorted(base.glob("MiKTeX*/miktex/bin/*/pdflatex.exe")))
                candidates.extend(sorted(base.glob("MiKTeX*/miktex/bin/pdflatex.exe")))

    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def cleanup_latex_artifacts(directory: Path, stem: Optional[str] = None) -> list[Path]:
    """Removes LaTeX auxiliary/build artifacts from `directory`, ignoring missing/locked files."""
    removed: list[Path] = []
    if not directory.is_dir():
        return removed

    for ext in LATEX_ARTIFACT_SUFFIXES:
        targets = [directory / f"{stem}{ext}"] if stem else sorted(directory.glob(f"*{ext}"))
        for target in targets:
            if not target.is_file():
                continue
            try:
                target.unlink()
                removed.append(target)
            except (FileNotFoundError, PermissionError, OSError):
                pass
    return removed


def _extract_latex_error_snippet(log_text: str, stdout_text: str, stderr_text: str, returncode: int) -> str:
    """Extracts concise LaTeX error details from .log first, falling back to stdout/stderr."""
    for text in (log_text, stdout_text):
        if not text:
            continue
        err_match = re.search(r"^!.*(?:\r?\nl\.\d+.*)?", text, re.MULTILINE)
        if err_match:
            return err_match.group(0).replace("\r", "").replace("\n", " | ").strip()

    for stream_text in (stdout_text, stderr_text):
        lines = [ln.strip() for ln in (stream_text or "").splitlines() if ln.strip()]
        if lines:
            return " | ".join(lines[-3:])[:240]

    return f"Exit code {returncode}"


_PDFLATEX_RERUN_RE = re.compile(
    r"Rerun to get cross-references right|Label\(s\) may have changed|"
    r"Rerun to get outlines right|Package hyperref Warning:\s*Rerun",
    re.IGNORECASE,
)
_FILL_PT_RE = re.compile(r"RESUME_FILL_PT:\s*([0-9]+(?:\.[0-9]+)?)pt/([0-9]+(?:\.[0-9]+)?)pt")


@dataclass(frozen=True)
class CompileResult:
    """Result of compiling a LaTeX resume string via pdflatex -no-shell-escape."""

    ok: bool
    pages: int
    fill_ratio: Optional[float]
    pdf_bytes: Optional[bytes]
    error: str = ""


def _inject_fill_measurement(tex_source: str) -> str:
    """Injects a temporary \\AtEndDocument pagetotal/textheight probe for 1-page fill ratio measurement."""
    hook = r"\AtEndDocument{\typeout{RESUME_FILL_PT:\the\pagetotal/\the\textheight}}"
    if hook in tex_source:
        return tex_source
    m = re.search(r"\\begin\{document\}", tex_source)
    if m:
        return tex_source[: m.start()] + hook + "\n" + tex_source[m.start() :]
    return tex_source


def _parse_fill_ratio(log_text: str, stdout_text: str) -> Optional[float]:
    for stream in (log_text, stdout_text):
        if not stream:
            continue
        matches = list(_FILL_PT_RE.finditer(stream))
        if matches:
            last = matches[-1]
            try:
                total_pt = float(last.group(1))
                textheight_pt = float(last.group(2))
                if textheight_pt > 0:
                    return round(max(0.0, total_pt / textheight_pt), 4)
            except ValueError:
                pass
    return None


def compile_tex_source(
    tex_source: str,
    *,
    work_dir_parent: Optional[Path] = None,
    pdflatex_exe: Optional[str] = None,
    measure_fill: bool = True,
) -> CompileResult:
    """
    Compiles `tex_source` in an isolated temporary directory using `pdflatex -no-shell-escape`,
    measures page count and vertical fill ratio, reads PDF bytes, and cleans up all LaTeX artifacts.
    """
    exe = pdflatex_exe if pdflatex_exe is not None else find_pdflatex()
    if exe is None:
        return CompileResult(
            ok=False,
            pages=0,
            fill_ratio=None,
            pdf_bytes=None,
            error="LATEX_ERROR: pdflatex executable not found in PATH or MiKTeX install paths",
        )

    probe_source = _inject_fill_measurement(tex_source) if measure_fill else tex_source
    parent_dir = str(work_dir_parent) if work_dir_parent is not None else None
    if work_dir_parent is not None:
        work_dir_parent.mkdir(parents=True, exist_ok=True)

    stem = "resume_build"
    with tempfile.TemporaryDirectory(prefix=".build_", dir=parent_dir) as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        work_tex = tmp_dir / f"{stem}.tex"
        work_pdf = tmp_dir / f"{stem}.pdf"
        work_log = tmp_dir / f"{stem}.log"
        work_tex.write_text(probe_source, encoding="utf-8")

        cmd = [
            exe,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error",
            f"-output-directory={tmp_dir}",
            work_tex.name,
        ]

        def _invoke():
            return subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=PDFLATEX_TIMEOUT_SECONDS,
                shell=False,
            )

        try:
            proc = _invoke()
        except FileNotFoundError:
            return CompileResult(
                ok=False,
                pages=0,
                fill_ratio=None,
                pdf_bytes=None,
                error="LATEX_ERROR: pdflatex executable not found in PATH",
            )
        except subprocess.TimeoutExpired:
            return CompileResult(
                ok=False,
                pages=0,
                fill_ratio=None,
                pdf_bytes=None,
                error=f"LATEX_ERROR: pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s",
            )

        stdout_raw = proc.stdout if isinstance(proc.stdout, (bytes, bytearray)) else (proc.stdout or "").encode("utf-8", errors="replace")
        stderr_raw = proc.stderr if isinstance(proc.stderr, (bytes, bytearray)) else (proc.stderr or "").encode("utf-8", errors="replace")
        stdout_text = stdout_raw.decode("utf-8", errors="replace")
        stderr_text = stderr_raw.decode("utf-8", errors="replace")
        log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else ""

        if not work_log.exists() and not work_pdf.exists():
            snippet = _extract_latex_error_snippet("", stdout_text, stderr_text, proc.returncode)
            detail_msg = f" ({snippet[:160]})" if snippet else ""
            return CompileResult(
                ok=False,
                pages=0,
                fill_ratio=None,
                pdf_bytes=None,
                error=f"LATEX_ERROR: pdflatex produced no log file{detail_msg}",
            )

        err_match = re.search(r"^!.*(?:\r?\nl\.\d+.*)?", log_text, re.MULTILINE)
        if proc.returncode != 0 or err_match or not work_pdf.exists():
            snippet = _extract_latex_error_snippet(log_text, stdout_text, stderr_text, proc.returncode)
            return CompileResult(
                ok=False,
                pages=0,
                fill_ratio=None,
                pdf_bytes=None,
                error=f"LATEX_ERROR: {snippet}",
            )

        if _needs_pdflatex_rerun(log_text):
            try:
                proc = _invoke()
                stdout_raw = proc.stdout if isinstance(proc.stdout, (bytes, bytearray)) else (proc.stdout or "").encode("utf-8", errors="replace")
                stderr_raw = proc.stderr if isinstance(proc.stderr, (bytes, bytearray)) else (proc.stderr or "").encode("utf-8", errors="replace")
                stdout_text = stdout_raw.decode("utf-8", errors="replace")
                stderr_text = stderr_raw.decode("utf-8", errors="replace")
                log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else log_text
                err_match = re.search(r"^!.*(?:\r?\nl\.\d+.*)?", log_text, re.MULTILINE)
                if proc.returncode != 0 or err_match or not work_pdf.exists():
                    snippet = _extract_latex_error_snippet(log_text, stdout_text, stderr_text, proc.returncode)
                    return CompileResult(
                        ok=False,
                        pages=0,
                        fill_ratio=None,
                        pdf_bytes=None,
                        error=f"LATEX_ERROR: {snippet}",
                    )
            except subprocess.TimeoutExpired:
                return CompileResult(
                    ok=False,
                    pages=0,
                    fill_ratio=None,
                    pdf_bytes=None,
                    error=f"LATEX_ERROR: pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s",
                )

        page_match = re.search(r"Output written on .*?\((\d+)\s+page", log_text, re.DOTALL)
        pages = int(page_match.group(1)) if page_match else 1
        fill_ratio = _parse_fill_ratio(log_text, stdout_text)
        pdf_bytes = work_pdf.read_bytes()
        cleanup_latex_artifacts(tmp_dir, stem)

    return CompileResult(
        ok=True,
        pages=pages,
        fill_ratio=fill_ratio,
        pdf_bytes=pdf_bytes,
        error="",
    )


def save_compiled_resume(
    *,
    tex_source: str,
    pdf_bytes: bytes,
    db_id: Optional[int],
    job_file: Path | str,
    company: str,
    role: str,
    job_id: str,
    score: int,
    reason: str,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
    skip_csv: bool = False,
) -> tuple[Path, Path]:
    """Writes verified 1-page .tex + .pdf to output_dir, updates SQLite, and removes queue file."""
    resolved_out = Path(output_dir)
    resolved_out.mkdir(parents=True, exist_ok=True)
    resolved_db = Path(db_path)
    resolved_job_id = _infer_db_id(db_id, str(job_file))

    target_stem = _build_unique_stem(
        resolved_out,
        company,
        role,
        job_id,
        resolved_job_id,
        db_path=resolved_db,
    )
    target_tex = target_stem.with_suffix(".tex")
    target_pdf = target_stem.with_suffix(".pdf")
    target_tex.write_text(tex_source, encoding="utf-8")
    target_pdf.write_bytes(pdf_bytes)
    cleanup_latex_artifacts(resolved_out, target_stem.name)

    stored_tex = _format_stored_path(target_tex)
    stored_pdf = _format_stored_path(target_pdf)
    _sync_db_and_csv(
        db_id=resolved_job_id,
        db_path=resolved_db,
        output_dir=resolved_out,
        status="TAILORED",
        company=company,
        role=role,
        job_id=job_id,
        score=score,
        reason=reason,
        tex_path=stored_tex,
        pdf_path=stored_pdf,
        note=f"Compiled 1-page PDF: {stored_pdf}",
        skip_csv=skip_csv,
    )
    _remove_queued_job_file(str(job_file), resolved_db)
    return target_tex, target_pdf


def mark_tailoring_failed(
    *,
    db_id: Optional[int],
    job_file: Path | str,
    company: str,
    role: str,
    job_id: str,
    score: int,
    reason: str,
    note: str,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
    skip_csv: bool = False,
) -> None:
    """Marks a job FAILED in SQLite without deleting its queue file."""
    resolved_db = Path(db_path)
    resolved_job_id = _infer_db_id(db_id, str(job_file))
    _sync_db_and_csv(
        db_id=resolved_job_id,
        db_path=resolved_db,
        output_dir=Path(output_dir),
        status="FAILED",
        company=company,
        role=role,
        job_id=job_id,
        score=score,
        reason=reason,
        note=note,
        skip_csv=skip_csv,
    )


def _needs_pdflatex_rerun(log_text: str) -> bool:
    """Returns True only when pdflatex log indicates unresolved cross-references/labels."""
    return bool(log_text and _PDFLATEX_RERUN_RE.search(log_text))


def handle_compile(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db_path)
    db_id = _infer_db_id(args.db_id, args.job_file)
    skip_csv = bool(getattr(args, "no_csv", False))

    draft_path = Path(args.tex_file)
    if not draft_path.exists():
        _sync_db_and_csv(
            db_id=db_id,
            db_path=db_path,
            output_dir=output_dir,
            status="FAILED",
            company=args.company,
            role=args.role,
            job_id=args.job_id,
            score=args.score,
            reason=f"Draft file missing: {draft_path}",
            note=f"Compile failed: missing draft {draft_path}",
            skip_csv=skip_csv,
        )
        print(f"ERROR | Draft file not found: {draft_path}")
        return 1

    if not getattr(args, "skip_style_lint", False):
        draft_text = draft_path.read_text(encoding="utf-8", errors="replace")
        style_violations = lint_resume_style(draft_text)
        if style_violations:
            violations_str = "; ".join(style_violations)
            _sync_db_and_csv(
                db_id=db_id,
                db_path=db_path,
                output_dir=output_dir,
                status="FAILED",
                company=args.company,
                role=args.role,
                job_id=args.job_id,
                score=args.score,
                reason=f"STYLE_ERROR: {violations_str}",
                note=f"Style lint failed (awaiting retry): {violations_str}",
                skip_csv=skip_csv,
            )
            print(f"STYLE_ERROR | {violations_str} | Rewrite flagged bullets in {args.tex_file} and re-run.")
            return 1

    pdflatex_exe = find_pdflatex()
    if pdflatex_exe is None:
        _sync_db_and_csv(
            db_id=db_id,
            db_path=db_path,
            output_dir=output_dir,
            status="FAILED",
            company=args.company,
            role=args.role,
            job_id=args.job_id,
            score=args.score,
            reason="LATEX_ERROR: pdflatex executable not found in PATH or MiKTeX install paths",
            note="pdflatex missing from PATH",
            skip_csv=skip_csv,
        )
        print("LATEX_ERROR | pdflatex failed to start. Check MiKTeX PATH or installation.")
        return 1

    target_stem = _build_unique_stem(
        output_dir,
        args.company,
        args.role,
        args.job_id,
        db_id,
        db_path=db_path,
    )
    target_tex = target_stem.with_suffix(".tex")
    target_pdf = target_stem.with_suffix(".pdf")

    with tempfile.TemporaryDirectory(prefix=".build_", dir=str(output_dir)) as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        work_tex = tmp_dir / target_tex.name
        work_pdf = tmp_dir / target_pdf.name
        work_log = tmp_dir / f"{target_stem.name}.log"

        shutil.copyfile(draft_path, work_tex)

        cmd = [
            pdflatex_exe,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error",
            f"-output-directory={tmp_dir}",
            work_tex.name,
        ]

        try:
            def _invoke_pdflatex():
                return subprocess.run(
                    cmd,
                    cwd=str(tmp_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=PDFLATEX_TIMEOUT_SECONDS,
                )

            try:
                proc = _invoke_pdflatex()
            except FileNotFoundError:
                _sync_db_and_csv(
                    db_id=db_id,
                    db_path=db_path,
                    output_dir=output_dir,
                    status="FAILED",
                    company=args.company,
                    role=args.role,
                    job_id=args.job_id,
                    score=args.score,
                    reason="LATEX_ERROR: pdflatex executable not found in PATH",
                    note="pdflatex missing from PATH",
                    skip_csv=skip_csv,
                )
                print("LATEX_ERROR | pdflatex failed to start. Check MiKTeX PATH.")
                return 1
            except subprocess.TimeoutExpired:
                _sync_db_and_csv(
                    db_id=db_id,
                    db_path=db_path,
                    output_dir=output_dir,
                    status="FAILED",
                    company=args.company,
                    role=args.role,
                    job_id=args.job_id,
                    score=args.score,
                    reason=f"LATEX_ERROR: pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s",
                    note="pdflatex timeout",
                    skip_csv=skip_csv,
                )
                print(f"LATEX_ERROR | pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s.")
                return 1

            stdout_raw = proc.stdout if isinstance(proc.stdout, (bytes, bytearray)) else (proc.stdout or "").encode("utf-8", errors="replace")
            stderr_raw = proc.stderr if isinstance(proc.stderr, (bytes, bytearray)) else (proc.stderr or "").encode("utf-8", errors="replace")
            stdout_text = stdout_raw.decode("utf-8", errors="replace")
            stderr_text = stderr_raw.decode("utf-8", errors="replace")
            log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else ""

            if not work_log.exists() and not work_pdf.exists():
                snippet = _extract_latex_error_snippet("", stdout_text, stderr_text, proc.returncode)
                detail_msg = f" ({snippet[:160]})" if snippet else ""
                _sync_db_and_csv(
                    db_id=db_id,
                    db_path=db_path,
                    output_dir=output_dir,
                    status="FAILED",
                    company=args.company,
                    role=args.role,
                    job_id=args.job_id,
                    score=args.score,
                    reason=f"LATEX_ERROR: pdflatex produced no log file{detail_msg}",
                    note=f"pdflatex produced no log file{detail_msg}",
                    skip_csv=skip_csv,
                )
                print(f"LATEX_ERROR | pdflatex failed to start. Check MiKTeX PATH.{detail_msg}")
                return 1

            err_match = re.search(r"^!.*(?:\r?\nl\.\d+.*)?", log_text, re.MULTILINE)
            if proc.returncode != 0 or err_match or not work_pdf.exists():
                snippet = _extract_latex_error_snippet(log_text, stdout_text, stderr_text, proc.returncode)
                _sync_db_and_csv(
                    db_id=db_id,
                    db_path=db_path,
                    output_dir=output_dir,
                    status="FAILED",
                    company=args.company,
                    role=args.role,
                    job_id=args.job_id,
                    score=args.score,
                    reason=f"LATEX_ERROR: {snippet}",
                    note=f"Compile failed (awaiting retry): {snippet}",
                    skip_csv=skip_csv,
                )
                print(f"LATEX_ERROR | {snippet} | Fix syntax in {args.tex_file} and re-run.")
                return 1

            # Skip redundant 2nd pdflatex pass when no cross-references/labels need resolving
            if _needs_pdflatex_rerun(log_text):
                try:
                    proc = _invoke_pdflatex()
                    log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else log_text
                    err_match = re.search(r"^!.*(?:\r?\nl\.\d+.*)?", log_text, re.MULTILINE)
                    if proc.returncode != 0 or err_match or not work_pdf.exists():
                        snippet = _extract_latex_error_snippet(log_text, stdout_text, stderr_text, proc.returncode)
                        _sync_db_and_csv(
                            db_id=db_id,
                            db_path=db_path,
                            output_dir=output_dir,
                            status="FAILED",
                            company=args.company,
                            role=args.role,
                            job_id=args.job_id,
                            score=args.score,
                            reason=f"LATEX_ERROR: {snippet}",
                            note=f"Compile failed on rerun pass: {snippet}",
                            skip_csv=skip_csv,
                        )
                        print(f"LATEX_ERROR | {snippet} | Fix syntax in {args.tex_file} and re-run.")
                        return 1
                except subprocess.TimeoutExpired:
                    _sync_db_and_csv(
                        db_id=db_id,
                        db_path=db_path,
                        output_dir=output_dir,
                        status="FAILED",
                        company=args.company,
                        role=args.role,
                        job_id=args.job_id,
                        score=args.score,
                        reason=f"LATEX_ERROR: pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s",
                        note="pdflatex timeout",
                        skip_csv=skip_csv,
                    )
                    print(f"LATEX_ERROR | pdflatex timed out after {PDFLATEX_TIMEOUT_SECONDS}s.")
                    return 1

            page_match = re.search(r"Output written on .*?\((\d+)\s+page", log_text, re.DOTALL)
            pages = int(page_match.group(1)) if page_match else 1

            if pages > 1:
                _sync_db_and_csv(
                    db_id=db_id,
                    db_path=db_path,
                    output_dir=output_dir,
                    status="FAILED",
                    company=args.company,
                    role=args.role,
                    job_id=args.job_id,
                    score=args.score,
                    reason=f"OVERFLOW: Compiled PDF is {pages} pages",
                    note=f"Overflow ({pages} pages, awaiting retry)",
                    skip_csv=skip_csv,
                )
                print(f"OVERFLOW | Compiled PDF is {pages} pages. Trim 2-3 wrapped bullets in {args.tex_file} and re-run.")
                return 1

            # Verified 1-page PDF: promote outputs to tailored_resumes/
            shutil.copyfile(work_tex, target_tex)
            shutil.copyfile(work_pdf, target_pdf)
        finally:
            cleanup_latex_artifacts(tmp_dir, target_stem.name)
            cleanup_latex_artifacts(output_dir, target_stem.name)
            if draft_path.parent.resolve() != output_dir.resolve():
                cleanup_latex_artifacts(draft_path.parent, draft_path.stem)

    stored_tex = _format_stored_path(target_tex)
    stored_pdf = _format_stored_path(target_pdf)
    _sync_db_and_csv(
        db_id=db_id,
        db_path=db_path,
        output_dir=output_dir,
        status="TAILORED",
        company=args.company,
        role=args.role,
        job_id=args.job_id,
        score=args.score,
        reason=args.reason,
        tex_path=stored_tex,
        pdf_path=stored_pdf,
        note=f"Compiled 1-page PDF: {stored_pdf}",
        skip_csv=skip_csv,
    )

    _remove_queued_job_file(args.job_file, db_path)
    if draft_path.exists() and draft_path.resolve() != target_tex.resolve():
        draft_path.unlink()

    print(f"COMPILED_OK | 1 page | Saved: {stored_pdf}")
    return 0


def _add_shared_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--db-id", type=int, default=None, help="SQLite job ID from DB_ID header")
    p.add_argument("--job-file", required=True)
    p.add_argument("--company", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--job-id", default="NoID")
    p.add_argument("--score", type=int, required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help=argparse.SUPPRESS)
    p.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help=argparse.SUPPRESS)
    p.add_argument("--no-csv", action="store_true", help=argparse.SUPPRESS)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Silent LaTeX Resume Builder & SQLite Verifier")
    sub = parser.add_subparsers(dest="action", required=True)

    p_compile = sub.add_parser("compile")
    _add_shared_args(p_compile)
    p_compile.add_argument("--tex-file", default="draft_resume.tex")
    p_compile.add_argument(
        "--skip-style-lint",
        action="store_true",
        help="Bypass deterministic AI-cliche and duplicate-verb stylometry check.",
    )

    p_skip = sub.add_parser("skip")
    _add_shared_args(p_skip)

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.action == "compile":
        return handle_compile(args)
    if args.action == "skip":
        return handle_skip(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
