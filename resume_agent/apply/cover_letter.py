from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from resume_agent import PROJECT_ROOT
from resume_agent.apply.answer_drafter import (
    _lint_draft_answer,
    clean_latex_resume,
    sanitize_draft_text,
)
from resume_agent.apply.llm_client import LLMClient
from resume_agent.core import config_loader, resume_bank
from resume_agent.tailoring.build_resume import find_pdflatex

MAX_COVER_LETTER_WORDS = 200

_LATEX_SPECIAL_CHARS = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _LATEX_SPECIAL_CHARS))


def _escape_latex(text: str) -> str:
    return _LATEX_ESCAPE_RE.sub(lambda m: _LATEX_SPECIAL_CHARS[m.group(0)], text or "")


def _invoke_client(client: Any, prompt: str) -> str:
    if callable(client):
        return str(client(prompt))
    if hasattr(client, "complete") and callable(client.complete):
        return str(client.complete(prompt))
    if hasattr(client, "generate") and callable(client.generate):
        return str(client.generate(prompt))
    raise TypeError("llm_client must be callable or expose .complete() / .generate().")


def _truncate_to_word_limit(text: str, max_words: int = MAX_COVER_LETTER_WORDS) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text.strip()
    clipped = " ".join(words[:max_words])
    last_period = clipped.rfind(".")
    if last_period > len(clipped) // 2:
        return clipped[: last_period + 1].strip()
    return clipped.rstrip(",;:-") + "."


def _build_cover_letter_prompt(
    job: Mapping[str, Any],
    profile: Mapping[str, Any],
    resume_text: str,
    lint_feedback: str = "",
) -> str:
    personal = profile.get("personal") or {}
    full_name = str(personal.get("full_name") or "Candidate").strip()
    company = str(job.get("company") or "the company").strip()
    role = str(job.get("role") or "the role").strip()
    raw_job = str(job.get("raw_text") or "").strip()[:3500]
    cleaned_resume = resume_text.strip()[:3500]

    lines = [
        "Write a concise, grounded cover letter body for a job application.",
        "Strict rules:",
        f"1. Maximum {MAX_COVER_LETTER_WORDS} words (aim for 130-185 words).",
        "2. Ground every technical claim strictly in the provided resume and job description; never invent experience or metrics.",
        "3. Never use em-dashes or en-dashes. Never use AI cliches (delve, tapestry, leverage, spearheaded, synergy, passionate about, excited to apply, dynamic, proven track record, fast-paced environment).",
        "4. Output plain prose paragraphs only (no markdown headings, no bullet lists, no LaTeX, no salutation/signature if not needed, or a brief 'Dear Hiring Team,' + 2-3 short paragraphs).",
        f"Candidate: {full_name}",
        f"Target Company: {company}",
        f"Target Role: {role}",
        f"Job Description:\n{raw_job}",
        f"Candidate Resume:\n{cleaned_resume}",
    ]
    if lint_feedback:
        lines.append(f"Fix these issues from your previous draft: {lint_feedback}")
    return "\n\n".join(lines)


def _compile_cover_letter_pdf(
    body_text: str,
    *,
    job: Mapping[str, Any],
    profile: Mapping[str, Any],
    output_pdf_path: Path,
) -> Optional[Path]:
    pdflatex_exe = find_pdflatex()
    if not pdflatex_exe:
        return None

    personal = profile.get("personal") or {}
    full_name = _escape_latex(str(personal.get("full_name") or "Candidate").strip())
    email = _escape_latex(str(personal.get("email") or "").strip())
    phone = _escape_latex(str(personal.get("phone") or "").strip())
    contact_parts = [p for p in (email, phone) if p]
    contact_line = " | ".join(contact_parts)

    company = _escape_latex(str(job.get("company") or "").strip())
    role = _escape_latex(str(job.get("role") or "").strip())
    header_sub = " - ".join(p for p in (role, company) if p)

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_text.strip()) if p.strip()]
    escaped_body = "\n\n".join(_escape_latex(p) for p in paragraphs)

    tex_source = (
        "\\documentclass[11pt,letterpaper]{article}\n"
        "\\usepackage[margin=0.9in]{geometry}\n"
        "\\usepackage[T1]{fontenc}\n"
        "\\usepackage[utf8]{inputenc}\n"
        "\\setlength{\\parindent}{0pt}\n"
        "\\setlength{\\parskip}{0.8em}\n"
        "\\pagestyle{empty}\n"
        "\\begin{document}\n"
        f"{{\\Large\\bfseries {full_name}}}\\\\[2pt]\n"
        + (f"{{\\small {contact_line}}}\\\\[6pt]\n" if contact_line else "")
        + (f"{{\\bfseries Re: {header_sub}}}\\\\[10pt]\n" if header_sub else "")
        + f"{escaped_body}\n"
        "\\end{document}\n"
    )

    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        tex_path = tmp_dir / "cover_letter.tex"
        tex_path.write_text(tex_source, encoding="utf-8")
        cmd = [
            pdflatex_exe,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error",
            f"-output-directory={tmp_dir}",
            tex_path.name,
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                shell=False,
            )
        except Exception:
            return None

        compiled_pdf = tmp_dir / "cover_letter.pdf"
        if proc.returncode != 0 or not compiled_pdf.is_file():
            return None
        shutil.copyfile(compiled_pdf, output_pdf_path)
        return output_pdf_path


def generate_cover_letter_pdf_and_text(
    job: Mapping[str, Any],
    profile: Mapping[str, Any],
    apply_config: Mapping[str, Any],
    *,
    need_pdf: bool = False,
    output_dir: Optional[Path] = None,
    resume_bank_dir: Optional[Path] = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """
    Generates a grounded cover letter (<= 200 words, zero em-dashes/cliches)
    from tailored `.tex` or `resume_bank/` + job['raw_text'], optionally compiling a PDF via pdflatex.
    """
    resume_text = ""
    raw_tex_path = str(job.get("tailored_tex_path") or "").strip()
    if raw_tex_path:
        p = Path(raw_tex_path)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        if p.is_file():
            resume_text = clean_latex_resume(p.read_text(encoding="utf-8"))

    if not resume_text.strip():
        bank_dir = Path(resume_bank_dir) if resume_bank_dir else config_loader.get_default_resume_bank_dir()
        if not bank_dir.is_dir():
            return {"text": "", "pdf_path": None, "error": f"Resume bank not found: {bank_dir}"}
        try:
            bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
            resume_text = resume_bank.bank_to_plain_text(bank)
        except Exception as exc:
            return {"text": "", "pdf_path": None, "error": f"Failed to load resume bank: {exc}"}

    if not resume_text.strip():
        return {"text": "", "pdf_path": None, "error": "Resume bank text is empty."}

    client = llm_client
    if client is None:
        draft_cfg = apply_config.get("answer_drafting") or {}
        client = LLMClient(
            cli_command=str(draft_cfg.get("cli_command") or "agy"),
            model=str(draft_cfg.get("model") or "gemini-4-hydrogen-low"),
            timeout_sec=float(draft_cfg.get("timeout_sec") or 90),
        )

    text = ""
    feedback = ""
    for attempt in range(2):
        prompt = _build_cover_letter_prompt(job, profile, resume_text, lint_feedback=feedback)
        try:
            raw_resp = _invoke_client(client, prompt)
        except Exception as exc:
            return {"text": "", "pdf_path": None, "error": str(exc)}

        cleaned = sanitize_draft_text(raw_resp, forbid_em_dashes=True).strip()
        issues = _lint_draft_answer(cleaned, budget=MAX_COVER_LETTER_WORDS)
        if not issues or attempt == 1:
            text = _truncate_to_word_limit(cleaned, MAX_COVER_LETTER_WORDS)
            break
        feedback = "; ".join(issues)

    if not text:
        return {"text": "", "pdf_path": None, "error": "Empty cover letter generated."}

    pdf_out: Optional[Path] = None
    err: Optional[str] = None
    if need_pdf:
        job_id = int(job.get("id") or 0)
        target_dir = Path(output_dir) if output_dir else (PROJECT_ROOT / "tailored_resumes" / "cover_letters")
        pdf_target = target_dir / f"cover_letter_{job_id}.pdf"
        pdf_out = _compile_cover_letter_pdf(
            text,
            job=job,
            profile=profile,
            output_pdf_path=pdf_target,
        )
        if pdf_out is None:
            err = "pdflatex unavailable or compilation failed"

    return {"text": text, "pdf_path": pdf_out, "error": err}
