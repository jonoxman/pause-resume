"""Prompt building, budget classification, and draft text sanitization helpers."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from resume_agent import PROJECT_ROOT
from resume_agent.apply import field_mapper
from resume_agent.core import config_loader, resume_bank
from resume_agent.core.latex_text import clean_latex_resume

DEFAULT_MAX_WORDS = 120
MAX_RAW_TEXT_CHARS = 6000

BANNED_ANSWER_CLICHES = (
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
    "thrilled",
    "passionate",
    "admire your mission",
)

_BANNED_ANSWER_CLICHE_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in BANNED_ANSWER_CLICHES) + r")\b",
    re.IGNORECASE,
)


def _classify_question_budget(question_text: str, default_max_words: int) -> tuple[str, int]:
    """Classifies question type and returns (category, max_words_budget)."""
    q_low = re.sub(r"\s+", " ", (question_text or "").strip().lower())
    if (
        "why do you want" in q_low
        or q_low.startswith("why ")
        or " why " in q_low
        or "what interests you" in q_low
        or "what excites you" in q_low
        or "why are you interested" in q_low
    ):
        return ("motivation", min(75, default_max_words))

    if any(
        kw in q_low
        for kw in (
            "describe",
            "tell us about",
            "challenge",
            "built",
            "project",
            "walk us through",
            "explain how",
        )
    ):
        return ("technical_behavioral", min(95, default_max_words))

    if any(
        kw in q_low
        for kw in (
            "salary",
            "compensation",
            "notice period",
            "start date",
            "earliest start",
            "availability",
            "available",
            "years of",
            "how many years",
            "github",
            "linkedin",
            "portfolio",
            "website",
            "url",
            "link",
            "relocate",
            "authorized",
            "sponsorship",
            "graduation",
        )
    ) or q_low.startswith(("are you ", "do you ", "have you ", "can you ", "will you ", "when ")):
        return ("short_factual", min(25, default_max_words))

    return ("general", default_max_words)


def _budget_guidance(q_type: str, budget: int) -> str:
    if q_type == "short_factual":
        return f"At most {budget} words (a short phrase, number, or 1 direct sentence)."
    if q_type == "technical_behavioral":
        return (
            f"At most {budget} words. Jump straight to concrete engineering actions and metrics "
            "with zero throat-clearing preamble."
        )
    if q_type == "motivation":
        return (
            f"At most {budget} words. Link 1 concrete requirement from the job posting to 1 specific "
            "project or experience from the resume with zero generic flattery "
            "(never use 'thrilled', 'passionate', or 'admire your mission')."
        )
    return f"At most {budget} words (or a short phrase/number if the question calls for one)."


def _lint_draft_answer(answer_text: str, *, budget: int) -> list[str]:
    """Checks a drafted answer for banned AI cliches and word-budget overflow."""
    violations: list[str] = []
    found_cliches = sorted({m.group(0).lower() for m in _BANNED_ANSWER_CLICHE_RE.finditer(answer_text)})
    if found_cliches:
        violations.append("Banned cliche(s): " + ", ".join(found_cliches))
    word_count = len(answer_text.split())
    if word_count > budget * 1.25:
        violations.append(f"Word count {word_count} exceeds cap {int(budget * 1.25)} (budget {budget})")
    return violations


def _is_sentinel_or_empty(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, str):
        text = str(value).strip()
    else:
        text = value.strip()
    if not text:
        return True
    return text.upper() in field_mapper.SENTINEL_VALUES


def sanitize_draft_text(text: str, *, forbid_em_dashes: bool = True) -> str:
    """Strips markdown fences and replaces stray em/en-dashes and `--` cleanly."""
    if not isinstance(text, str):
        return ""

    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()

    # Strip surrounding markdown code fences if present
    fence_match = re.match(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    if forbid_em_dashes:
        # Preserve numeric ranges (e.g., 2024–2026) as single hyphen
        cleaned = re.sub(r"(?<=\d)\s*(?:\u2014|\u2013|--+)\s*(?=\d)", "-", cleaned)

        def _replace_dash(match: re.Match[str]) -> str:
            start, end = match.span()
            before = cleaned[start - 1] if start > 0 else ""
            after = cleaned[end] if end < len(cleaned) else ""
            if not before or before in "\n(":
                return ""
            if not after or after in ".,;:!?)\n":
                return ""
            if before in ".,;:!?":
                return " "
            return ", "

        cleaned = re.sub(r"\s*(?:\u2014|\u2013|--+)\s*", _replace_dash, cleaned)

    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in cleaned.splitlines()]
    # Preserve paragraph breaks while collapsing 3+ newlines
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _extract_safe_profile_context(profile: dict[str, Any]) -> dict[str, Any]:
    """
    Extracts ONLY non-sensitive profile fields (`education`, `links`, `standard_answers`)
    with empty strings and sentinel tokens stripped.
    """
    safe: dict[str, Any] = {}

    raw_edu = profile.get("education")
    if isinstance(raw_edu, list):
        safe_edu: list[dict[str, str]] = []
        for entry in raw_edu:
            if not isinstance(entry, dict):
                continue
            filtered_entry = {
                str(k): str(v).strip()
                for k, v in entry.items()
                if not _is_sentinel_or_empty(v)
            }
            if filtered_entry:
                safe_edu.append(filtered_entry)
        if safe_edu:
            safe["education"] = safe_edu

    raw_links = profile.get("links")
    if isinstance(raw_links, dict):
        safe_links = {
            str(k): str(v).strip()
            for k, v in raw_links.items()
            if not _is_sentinel_or_empty(v)
        }
        if safe_links:
            safe["links"] = safe_links

    raw_std = profile.get("standard_answers")
    if isinstance(raw_std, dict):
        safe_std = {
            str(k): str(v).strip()
            for k, v in raw_std.items()
            if not _is_sentinel_or_empty(v)
        }
        if safe_std:
            safe["standard_answers"] = safe_std

    return safe


def _load_resume_context(
    job: dict[str, Any],
    project_root: Path,
    resume_bank_dir: Optional[Path | str] = None,
    *,
    clean_tex_fn: Callable[[str], str] = clean_latex_resume,
) -> str:
    """Reads the job's tailored `.tex` resume (falling back to `user_data/resume_bank/` read-only)."""
    raw_tex_path = (job.get("tailored_tex_path") or "").strip()
    if raw_tex_path:
        p = Path(raw_tex_path)
        if not p.is_absolute():
            p = project_root / p
        if p.is_file():
            try:
                raw_tex = p.read_text(encoding="utf-8")
                cleaned = clean_tex_fn(raw_tex)
                if cleaned:
                    return cleaned
            except OSError:
                pass

    if resume_bank_dir is not None:
        bank_dir = config_loader.resolve_project_path(resume_bank_dir, project_root)
    elif project_root.resolve() == PROJECT_ROOT.resolve():
        bank_dir = config_loader.get_default_resume_bank_dir()
    else:
        bank_dir = project_root / "user_data" / "resume_bank"

    if bank_dir.is_dir():
        try:
            bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
            plain = resume_bank.bank_to_plain_text(bank)
            if plain.strip():
                return plain.strip()
        except Exception:
            pass
    return ""


def _build_draft_prompt(
    *,
    question_text: str,
    job: dict[str, Any],
    resume_text: str,
    safe_profile: dict[str, Any],
    reference_examples: Sequence[dict[str, Any]],
    max_words: int,
    forbid_em_dashes: bool,
) -> str:
    company = (job.get("company") or "Unknown Company").strip()
    role = (job.get("role") or "Unknown Role").strip()
    raw_desc = (job.get("raw_text") or "").strip()
    if len(raw_desc) > MAX_RAW_TEXT_CHARS:
        raw_desc = raw_desc[:MAX_RAW_TEXT_CHARS].rstrip() + "\n[...truncated]"

    q_type, budget = _classify_question_budget(question_text, max_words)
    guidance = _budget_guidance(q_type, budget)

    parts: list[str] = [
        "You are drafting a job application answer on behalf of the candidate.",
        "Follow every rule strictly:",
        f"1. {guidance}",
        "2. Be strictly factual using ONLY the candidate's resume and profile facts provided below.",
        "3. NEVER fabricate skills, metrics, projects, experience, employers, or credentials.",
        "4. Write plain, terse, direct prose. No buzzwords, no fluff, and no LLM cliches.",
    ]
    if forbid_em_dashes:
        parts.append("5. NEVER use em-dashes, en-dashes, or double hyphens (--).")
        parts.append("6. Output ONLY the plain answer text (no markdown code fences, quotes, or preamble).")
    else:
        parts.append("5. Output ONLY the plain answer text (no markdown code fences, quotes, or preamble).")

    parts.extend(
        [
            "",
            f"TARGET COMPANY: {company}",
            f"TARGET ROLE: {role}",
            "",
            "JOB DESCRIPTION (EXCERPT):",
            raw_desc or "(none provided)",
            "",
            "CANDIDATE RESUME (CLEANED):",
            resume_text or "(none provided)",
            "",
            "CANDIDATE NON-SENSITIVE PROFILE FACTS (JSON):",
            json.dumps(safe_profile, ensure_ascii=False, indent=2),
        ]
    )

    if reference_examples:
        parts.append("")
        parts.append("PRIOR HUMAN REFERENCE ANSWERS (for tone and factual consistency):")
        for idx, ex in enumerate(reference_examples, start=1):
            q_ex = (ex.get("question_text") or "").strip()
            a_ex = (ex.get("answer_text") or "").strip()
            if q_ex and a_ex:
                parts.append(f"{idx}. Q: {q_ex}\n   A: {a_ex}")

    parts.extend(
        [
            "",
            f"QUESTION TO ANSWER:\n{question_text.strip()}",
        ]
    )
    return "\n".join(parts)


def _build_batch_draft_prompt(
    *,
    question_items: Sequence[dict[str, Any]],
    job: dict[str, Any],
    resume_text: str,
    safe_profile: dict[str, Any],
    max_words_default: int,
    forbid_em_dashes: bool,
) -> str:
    company = (job.get("company") or "Unknown Company").strip()
    role = (job.get("role") or "Unknown Role").strip()
    raw_desc = (job.get("raw_text") or "").strip()
    if len(raw_desc) > MAX_RAW_TEXT_CHARS:
        raw_desc = raw_desc[:MAX_RAW_TEXT_CHARS].rstrip() + "\n[...truncated]"

    parts: list[str] = [
        "You are drafting job application answers on behalf of the candidate.",
        "Follow every rule strictly:",
        "1. Respect each question's max_words and guidance in the JSON array below.",
        "2. Be strictly factual using ONLY the candidate's resume and profile facts provided below.",
        "3. NEVER fabricate skills, metrics, projects, experience, employers, or credentials.",
        "4. Write plain, terse, direct prose. No buzzwords, no fluff, and no LLM cliches.",
    ]
    if forbid_em_dashes:
        parts.append("5. NEVER use em-dashes, en-dashes, or double hyphens (--).")
        parts.append(
            '6. Output ONLY a strict JSON object mapping stringified index ("0", "1", ...) -> plain-text answer '
            "(no markdown code fences or commentary)."
        )
    else:
        parts.append(
            '5. Output ONLY a strict JSON object mapping stringified index ("0", "1", ...) -> plain-text answer '
            "(no markdown code fences or commentary)."
        )

    parts.extend(
        [
            "",
            f"TARGET COMPANY: {company}",
            f"TARGET ROLE: {role}",
            "",
            "JOB DESCRIPTION (EXCERPT):",
            raw_desc or "(none provided)",
            "",
            "CANDIDATE RESUME (CLEANED):",
            resume_text or "(none provided)",
            "",
            "CANDIDATE NON-SENSITIVE PROFILE FACTS (JSON):",
            json.dumps(safe_profile, ensure_ascii=False, indent=2),
        ]
    )

    seen_refs: set[tuple[str, str]] = set()
    ref_lines: list[str] = []
    for item in question_items:
        for ex in item.get("reference_examples") or ():
            q_ex = (ex.get("question_text") or "").strip()
            a_ex = (ex.get("answer_text") or "").strip()
            if q_ex and a_ex and (q_ex, a_ex) not in seen_refs:
                seen_refs.add((q_ex, a_ex))
                ref_lines.append(f"{len(ref_lines) + 1}. Q: {q_ex}\n   A: {a_ex}")
    if ref_lines:
        parts.append("")
        parts.append("PRIOR HUMAN REFERENCE ANSWERS (for tone and factual consistency):")
        parts.extend(ref_lines)

    payload_questions: list[dict[str, Any]] = []
    for idx, item in enumerate(question_items):
        q_text = item["question_text"]
        q_type, budget = _classify_question_budget(q_text, max_words_default)
        payload_questions.append(
            {
                "index": str(idx),
                "question": q_text,
                "max_words": budget,
                "guidance": _budget_guidance(q_type, budget),
            }
        )

    parts.extend(
        [
            "",
            "QUESTIONS (JSON ARRAY):",
            json.dumps(payload_questions, ensure_ascii=False, indent=2),
        ]
    )
    return "\n".join(parts)
