"""Single-shot batched LLM fit scorer for staged queue/job_*.txt files."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import random
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core.llm_client import LLMClient, LLMClientError, invoke_llm
from resume_agent.core import config_loader, db, resume_bank
from resume_agent.core.models import FilterResult
from resume_agent.core.progress import ProgressReporter
from resume_agent.discovery import pay_extractor
from resume_agent.tailoring import build_resume

logger = logging.getLogger(__name__)

DEFAULT_FIT_MODEL = "gemini-4-hydrogen-low"
DEFAULT_BATCH_SIZE = 10
DEFAULT_FIT_MAX_WORKERS = 2
MAX_JOB_DESC_CHARS = 2400
DEFAULT_TIMEOUT_SEC = 120

_METADATA_PREFIXES = ("COMPANY:", "ROLE:", "JOB_ID:", "FIT_SCORE:", "FIT_REASON:")
_PLACEHOLDER_GEO = frozenset({"", "fill_me", "pause_for_human"})
_RATE_LIMIT_RE = re.compile(
    r"(?:\b429\b|rate[\s_-]*limit|too\s+many\s+requests|resource[_\s-]*exhausted)",
    re.IGNORECASE,
)
_BOILERPLATE_PARAGRAPH_RE = re.compile(
    r"\b(?:equal\s+opportunity\s+employer|eeo|reasonable\s+accommodation|"
    r"without\s+regard\s+to\s+race|veteran\s+status|disability\s+status|"
    r"e-?verify|applicant\s+privacy\s+notice)\b",
    re.IGNORECASE,
)
_CRITICAL_LINE_RE = re.compile(
    r"\b(?:must\s+(?:already\s+)?be\s+(?:based|located|residing)|already\s+be\s+based|"
    r"must\s+reside|must\s+live|hiring\s+(?:specifically|exclusively|only)\s+for|"
    r"candidates\s+(?:must\s+be\s+)?(?:based|located)|remote\s+(?:from|within|in)\s+[^\n]{2,60}\bonly|"
    r"unable\s+to\s+sponsor|cannot\s+sponsor|will\s+not\s+sponsor|no\s+visa\s+sponsorship|"
    r"security\s+clearance|citizens\s+only|phd\s+required|doctorate\s+required)\b",
    re.IGNORECASE,
)


def _is_rate_limit_error(exc_or_text: Any) -> bool:
    return bool(_RATE_LIMIT_RE.search(str(exc_or_text or "")))


class _SharedRateCooldown:
    """Coordinates temporary pauses across concurrent workers when HTTP 429 occurs."""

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


def _resolve_resume_bank_dir(
    project_root: Path = PROJECT_ROOT,
    resume_bank_dir: Optional[Path | str] = None,
) -> Path:
    """Resolves the read-only resume_bank/ directory from user_data/ or explicit override."""
    if resume_bank_dir is not None:
        return config_loader.resolve_project_path(resume_bank_dir, project_root)
    if project_root.resolve() == PROJECT_ROOT.resolve():
        return config_loader.get_default_resume_bank_dir()
    return project_root / "user_data" / "resume_bank"


def load_resume_bank_text(
    *,
    resume_bank_dir: Optional[Path | str] = None,
    project_root: Path = PROJECT_ROOT,
) -> str:
    """Loads the full resume bank corpus as plain text for fit scoring."""
    bank_dir = _resolve_resume_bank_dir(project_root=project_root, resume_bank_dir=resume_bank_dir)
    bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
    return resume_bank.bank_to_plain_text(bank)


def _split_csv_list(raw_val: str) -> list[str]:
    return [item.strip() for item in str(raw_val or "").split(",") if item.strip()]


def _backfill_geo_context(
    result: dict[str, Any],
    *,
    queue_dir: Path,
    project_root: Path,
    profile_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
) -> None:
    """Best-effort backfill of residence/allowed geo fields when missing from filter_context.txt."""
    is_live_workspace = project_root.resolve() == PROJECT_ROOT.resolve() and (
        queue_dir.resolve().parent == PROJECT_ROOT.resolve()
    )
    if (profile_path is not None or is_live_workspace) and (
        not result["residence_country"] or not result["authorized_countries"]
    ):
        resolved_profile = (
            Path(profile_path) if profile_path is not None else config_loader.get_default_profile_path()
        )
        if resolved_profile.exists():
            try:
                prof = config_loader.load_profile(resolved_profile)
                personal = prof.get("personal") or {}
                if not result["residence_country"] and isinstance(personal, dict):
                    country = str(personal.get("country") or "").strip()
                    if country.lower() not in _PLACEHOLDER_GEO:
                        result["residence_country"] = country
                work_auth = prof.get("work_authorization") or {}
                if not result["authorized_countries"] and isinstance(work_auth, dict):
                    result["authorized_countries"] = [
                        str(c).strip()
                        for c in (work_auth.get("authorized_countries") or ())
                        if isinstance(c, str) and str(c).strip().lower() not in _PLACEHOLDER_GEO
                    ]
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
                logger.debug("Optional geo backfill profile load skipped: %s", exc)

    if (filters_path is not None or is_live_workspace) and not result["allowed_locations"]:
        resolved_filters = (
            Path(filters_path) if filters_path is not None else config_loader.get_default_filters_path()
        )
        if resolved_filters.exists():
            try:
                _, active_prof = config_loader.get_active_filter_profile(resolved_filters)
                result["allowed_locations"] = [
                    str(x).strip()
                    for x in (active_prof.get("allowed_locations") or ())
                    if str(x).strip()
                ]
                if not result["disallowed_locations"]:
                    result["disallowed_locations"] = [
                        str(x).strip()
                        for x in (active_prof.get("disallowed_locations") or ())
                        if str(x).strip()
                    ]
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
                logger.debug("Optional geo backfill filters load skipped: %s", exc)


def parse_filter_context(
    queue_dir: Path,
    *,
    project_root: Path = PROJECT_ROOT,
    profile_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Parses filter rules and geo-eligibility context from queue/filter_context.txt."""
    ctx_path = queue_dir / "filter_context.txt"
    result: dict[str, Any] = {
        "min_llm_fit_score": 6,
        "target_role_summary": "",
        "custom_llm_notes": "",
        "allowed_locations": [],
        "disallowed_locations": [],
        "residence_country": "",
        "authorized_countries": [],
    }
    if ctx_path.exists():
        text = ctx_path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("MIN_LLM_FIT_SCORE:"):
                raw_val = line.split(":", 1)[1].strip()
                try:
                    score = int(raw_val)
                    if 1 <= score <= 10:
                        result["min_llm_fit_score"] = score
                except ValueError:
                    pass
            elif line.startswith("TARGET_ROLE_SUMMARY:"):
                result["target_role_summary"] = line.split(":", 1)[1].strip()
            elif line.startswith("CUSTOM_LLM_NOTES:"):
                result["custom_llm_notes"] = line.split(":", 1)[1].strip()
            elif line.startswith("ALLOWED_LOCATIONS:"):
                result["allowed_locations"] = _split_csv_list(line.split(":", 1)[1])
            elif line.startswith("DISALLOWED_LOCATIONS:"):
                result["disallowed_locations"] = _split_csv_list(line.split(":", 1)[1])
            elif line.startswith("RESIDENCE_COUNTRY:"):
                val = line.split(":", 1)[1].strip()
                if val.lower() not in _PLACEHOLDER_GEO:
                    result["residence_country"] = val
            elif line.startswith("AUTHORIZED_COUNTRIES:"):
                result["authorized_countries"] = [
                    c for c in _split_csv_list(line.split(":", 1)[1]) if c.lower() not in _PLACEHOLDER_GEO
                ]

    _backfill_geo_context(
        result,
        queue_dir=queue_dir,
        project_root=project_root,
        profile_path=profile_path,
        filters_path=filters_path,
    )
    return result


def parse_staged_job_file(job_path: Path) -> tuple[int, str]:
    """Extracts (db_id, text) from a staged queue/job_<id>.txt file."""
    text = job_path.read_text(encoding="utf-8", errors="replace")
    db_id: Optional[int] = None
    m = re.search(r"^DB_ID:\s*(\d+)\b", text[:512], re.MULTILINE)
    if m:
        db_id = int(m.group(1))
    else:
        m_name = re.match(r"^job_(\d+)\.txt$", job_path.name, re.IGNORECASE)
        if m_name:
            db_id = int(m_name.group(1))
    if db_id is None:
        raise ValueError(f"Could not determine DB_ID for staged job file: {job_path}")
    return db_id, text


def smart_truncate_job_text(raw_text: str, max_chars: int = MAX_JOB_DESC_CHARS) -> str:
    """
    Trims EEO/fluff boilerplate and keeps metadata headers plus any residency/eligibility
    constraint lines intact within `max_chars`.
    """
    text = (raw_text or "").strip()
    if len(text) <= max_chars:
        return text

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    kept_paragraphs: list[str] = []
    for idx, para in enumerate(paragraphs):
        # Never drop the first 2 metadata/intro paragraphs or paragraphs with critical eligibility clauses
        if idx >= 2 and _BOILERPLATE_PARAGRAPH_RE.search(para) and not _CRITICAL_LINE_RE.search(para):
            continue
        kept_paragraphs.append(para)

    cleaned = "\n\n".join(kept_paragraphs) if kept_paragraphs else text
    if len(cleaned) <= max_chars:
        return cleaned

    critical_lines: list[str] = []
    seen_crit: set[str] = set()
    for line in cleaned.splitlines():
        s = line.strip()
        if s and _CRITICAL_LINE_RE.search(s) and s not in seen_crit:
            seen_crit.add(s)
            critical_lines.append(s)

    if not critical_lines:
        return cleaned[:max_chars].rstrip()

    crit_block = "\n[KEY CONSTRAINTS]\n" + "\n".join(critical_lines)
    if len(crit_block) >= max_chars // 2:
        crit_block = crit_block[: max_chars // 2].rstrip()

    head_budget = max(0, max_chars - len(crit_block) - 2)
    head = cleaned[:head_budget].rstrip()
    missing_crit = [ln for ln in critical_lines if ln not in head]
    if not missing_crit:
        return cleaned[:max_chars].rstrip()

    tail = "\n\n[KEY CONSTRAINTS]\n" + "\n".join(missing_crit)
    if len(head) + len(tail) <= max_chars:
        return f"{head}{tail}"
    allowed_tail = max(0, max_chars - len(head))
    return (head + tail[:allowed_tail]).rstrip()


DEFAULT_FIT_SCORING_INSTRUCTIONS = (
    "You are a strict technical resume fit evaluator.\n"
    "Score each job posting from 1 to 10 based ONLY on the candidate's credentials, skills, "
    "projects (including commented/alternate projects), and the filter/geo criteria below."
)


def _build_batch_prompt(
    *,
    resume_text: str,
    filter_ctx: dict[str, Any],
    batch_items: list[tuple[int, Path, str]],
    instructions_override: Optional[str] = None,
) -> str:
    """Builds a strict single-shot JSON-array fit-scoring prompt for batched jobs."""
    jobs_block_parts: list[str] = []
    for db_id, _path, raw_text in batch_items:
        truncated = smart_truncate_job_text(raw_text, MAX_JOB_DESC_CHARS)
        jobs_block_parts.append(f"=== JOB db_id={db_id} ===\n{truncated}")
    jobs_block = "\n\n".join(jobs_block_parts)

    residence = filter_ctx.get("residence_country") or "Unspecified"
    auth_list = filter_ctx.get("authorized_countries") or []
    auth_str = ", ".join(auth_list) if auth_list else "Unspecified"
    allowed_list = filter_ctx.get("allowed_locations") or []
    allowed_str = ", ".join(allowed_list) if allowed_list else "Any"
    disallowed_list = filter_ctx.get("disallowed_locations") or []
    disallowed_str = ", ".join(disallowed_list) if disallowed_list else "None"

    instructions = (
        instructions_override.strip()
        if isinstance(instructions_override, str) and instructions_override.strip()
        else DEFAULT_FIT_SCORING_INSTRUCTIONS
    )

    return (
        f"{instructions}\n\n"
        f"MIN_LLM_FIT_SCORE: {filter_ctx['min_llm_fit_score']}\n"
        f"TARGET_ROLE_SUMMARY: {filter_ctx['target_role_summary']}\n"
        f"CUSTOM_LLM_NOTES: {filter_ctx['custom_llm_notes']}\n"
        f"CANDIDATE_RESIDENCE_COUNTRY: {residence}\n"
        f"AUTHORIZED_COUNTRIES: {auth_str}\n"
        f"ALLOWED_LOCATIONS: {allowed_str}\n"
        f"DISALLOWED_LOCATIONS: {disallowed_str}\n\n"
        "HARD GEO-RESIDENCY RULE:\n"
        "- Whenever a posting restricts residency or remote work location outside the candidate's "
        "ALLOWED_LOCATIONS and AUTHORIZED_COUNTRIES/CANDIDATE_RESIDENCE_COUNTRY, or matches "
        "DISALLOWED_LOCATIONS (e.g., 'Remote - Indonesia', 'must be based in Brazil', "
        "'hiring specifically for EMEA market'), you MUST cap score <= 2 (1 or 2) and state the "
        "residency mismatch in reason.\n"
        "- On-site or hybrid roles located inside ALLOWED_LOCATIONS remain fully eligible.\n\n"
        "CANDIDATE RESUME:\n"
        f"{resume_text}\n\n"
        "STAGED JOBS:\n"
        f"{jobs_block}\n\n"
        "OUTPUT FORMAT:\n"
        "Return ONLY a valid JSON array (no markdown fences, no commentary) with one object per job:\n"
        '[{"db_id": int, "company": str, "role": str, "job_id": str, "score": int, "reason": str, "pay": str}]\n'
        'Use "NoID" for job_id if no requisition/job ID is present, keep reason concise (1-2 complete sentences), '
        'and set "pay" to numeric compensation in "<amount> <CURRENCY>/<hour|month|year>" format '
        '(e.g. "80000-120000 CAD/year") or "" if not stated.'
    )


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Extracts and validates a JSON array of score dicts from raw LLM output."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("[")
        end = cleaned.rfind("]")
        if start != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise

    if not isinstance(parsed, list):
        raise ValueError(f"Expected JSON array from fit scorer, got {type(parsed).__name__}")
    return [item for item in parsed if isinstance(item, dict)]


def _clean_header_value(value: Any, default: str, max_len: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    return text[:max_len] if text else default


def _clean_fit_reason(value: Any, default: str, max_len: int = 1200) -> str:
    """Normalizes whitespace and preserves full sentences up to `max_len` without mid-sentence truncation."""
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    if not text:
        return default
    if len(text) <= max_len:
        return text
    window = text[:max_len]
    for punct in (". ", "! ", "? "):
        idx = window.rfind(punct)
        if idx >= max_len // 2:
            return window[: idx + 1].strip()
    if window.endswith((".", "!", "?")):
        return window.strip()
    space_idx = window.rfind(" ")
    if space_idx >= max_len // 2:
        return window[:space_idx].rstrip(" ,;:-")
    return window


def prepend_job_metadata(
    job_path: Path,
    *,
    company: str,
    role: str,
    job_id: str,
    score: int,
    reason: str,
) -> None:
    """Prepends COMPANY, ROLE, JOB_ID, FIT_SCORE, and FIT_REASON metadata lines to a surviving job file."""
    existing = job_path.read_text(encoding="utf-8", errors="replace")
    lines = existing.splitlines()
    while lines and any(lines[0].startswith(prefix) for prefix in _METADATA_PREFIXES):
        lines.pop(0)
    body = "\n".join(lines).lstrip("\n")

    header_lines = [
        f"COMPANY: {_clean_header_value(company, 'Unknown', 120)}",
        f"ROLE: {_clean_header_value(role, 'Unknown', 120)}",
        f"JOB_ID: {_clean_header_value(job_id, 'NoID', 80)}",
        f"FIT_SCORE: {int(score)}",
        f"FIT_REASON: {_clean_fit_reason(reason, 'Passed fit pre-screen.', 1200)}",
    ]
    new_content = "\n".join(header_lines) + "\n" + body
    if not new_content.endswith("\n"):
        new_content += "\n"
    job_path.write_text(new_content, encoding="utf-8")


def _invoke_batch_with_backoff(
    client: Any,
    prompt: str,
    *,
    cooldown: _SharedRateCooldown,
    max_retries: int = 2,
    retry_base_delay_sec: float = 2.0,
) -> list[dict[str, Any]]:
    for attempt in range(max_retries + 1):
        cooldown.wait_if_needed()
        try:
            raw_resp = invoke_llm(client, prompt)
            return _extract_json_array(raw_resp)
        except LLMClientError as exc:
            if _is_rate_limit_error(exc) and attempt < max_retries:
                delay = max(0.0, float(retry_base_delay_sec)) * (2**attempt) + random.uniform(0.0, 0.5)
                cooldown.trigger(delay)
                if delay > 0:
                    time.sleep(delay)
                continue
            raise
    raise LLMClientError("Fit scorer exhausted retries.")


def score_staged_queue(
    *,
    queue_dir: Path | str,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    output_dir: Path | str = PROJECT_ROOT / "tailored_resumes",
    resume_bank_dir: Optional[Path | str] = None,
    fit_model: str = DEFAULT_FIT_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_workers: int = DEFAULT_FIT_MAX_WORKERS,
    timeout_sec: int | float = DEFAULT_TIMEOUT_SEC,
    llm_client: Optional[Any] = None,
    project_root: Path = PROJECT_ROOT,
    profile_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    cli_command: Optional[str] = None,
    progress: Optional[ProgressReporter] = None,
    retry_base_delay_sec: float = 2.0,
) -> FilterResult:
    """
    Runs batched fit scoring on staged queue/job_*.txt files with bounded concurrency.
    Rejects jobs with score < MIN_LLM_FIT_SCORE via `build_resume.main(["skip", ...])`
    and prepends fit metadata to surviving files. Fails open on LLM/JSON errors.
    """
    q_dir = Path(queue_dir)
    resolved_db = Path(db_path)
    resolved_out = Path(output_dir)
    job_files = sorted(q_dir.glob("job_*.txt")) if q_dir.exists() else []
    if not job_files:
        return {
            "total": 0,
            "scored": 0,
            "rejected": 0,
            "kept": 0,
            "failed_open_batches": 0,
            "kept_files": [],
            "rejected_ids": [],
        }

    resume_text = load_resume_bank_text(
        resume_bank_dir=resume_bank_dir,
        project_root=project_root,
    )
    filter_ctx = parse_filter_context(
        q_dir,
        project_root=project_root,
        profile_path=profile_path,
        filters_path=filters_path,
    )
    min_score = int(filter_ctx["min_llm_fit_score"])
    if llm_client is not None:
        client = llm_client
    else:
        effective_cli = cli_command
        if effective_cli is None:
            settings_cfg = config_loader.load_settings(settings_path, missing_ok=True)
            effective_cli = str(settings_cfg.get("llm", {}).get("cli_command") or "agy")
        client = LLMClient(
            cli_command=effective_cli,
            model=fit_model,
            timeout_sec=timeout_sec,
        )

    parsed_items: list[tuple[int, Path, str]] = []
    for jf in job_files:
        db_id, text = parse_staged_job_file(jf)
        parsed_items.append((db_id, jf, text))

    effective_batch_size = max(1, int(batch_size))
    effective_workers = max(1, int(max_workers))
    batches: list[list[tuple[int, Path, str]]] = [
        parsed_items[idx : idx + effective_batch_size]
        for idx in range(0, len(parsed_items), effective_batch_size)
    ]

    reporter = progress if progress is not None else ProgressReporter("Fit Score", len(parsed_items))
    if progress is None:
        reporter.start(f"{len(batches)} batch(es), workers={min(effective_workers, len(batches))}")

    cooldown = _SharedRateCooldown()
    scored_count = 0
    rejected_ids: list[int] = []
    kept_files: list[Path] = []
    failed_open_batches = 0

    def _run_batch(batch_idx: int, batch: list[tuple[int, Path, str]]) -> tuple[int, Optional[list[dict[str, Any]]], Optional[Exception]]:
        prompt = _build_batch_prompt(
            resume_text=resume_text,
            filter_ctx=filter_ctx,
            batch_items=batch,
        )
        try:
            entries = _invoke_batch_with_backoff(
                client,
                prompt,
                cooldown=cooldown,
                retry_base_delay_sec=retry_base_delay_sec,
            )
            return batch_idx, entries, None
        except (LLMClientError, ValueError, json.JSONDecodeError) as exc:
            return batch_idx, None, exc

    batch_results: dict[int, tuple[Optional[list[dict[str, Any]]], Optional[Exception]]] = {}
    if effective_workers > 1 and len(batches) > 1:
        pool_workers = min(effective_workers, len(batches))
        with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as executor:
            future_map = {
                executor.submit(_run_batch, b_idx, batch): (b_idx, len(batch))
                for b_idx, batch in enumerate(batches)
            }
            for fut in concurrent.futures.as_completed(future_map):
                b_idx, b_len = future_map[fut]
                _, entries, err = fut.result()
                batch_results[b_idx] = (entries, err)
                reporter.advance(
                    b_len,
                    detail=f"batch {b_idx + 1}/{len(batches)} {'failed-open' if err else 'scored'}",
                )
    else:
        for b_idx, batch in enumerate(batches):
            _, entries, err = _run_batch(b_idx, batch)
            batch_results[b_idx] = (entries, err)
            reporter.advance(
                len(batch),
                detail=f"batch {b_idx + 1}/{len(batches)} {'failed-open' if err else 'scored'}",
            )

    for b_idx, batch in enumerate(batches):
        entries, err = batch_results[b_idx]
        if err is not None or entries is None:
            logger.warning(
                "Fit scorer batch failed open (%d job(s) left in queue): %s",
                len(batch),
                err,
            )
            failed_open_batches += 1
            kept_files.extend(jf for _, jf, _ in batch)
            continue

        by_id: dict[int, dict[str, Any]] = {}
        for entry in entries:
            try:
                entry_id = int(entry["db_id"])
                by_id[entry_id] = entry
            except (KeyError, TypeError, ValueError):
                continue

        for db_id, job_path, _raw_text in batch:
            entry = by_id.get(db_id)
            if entry is None:
                logger.warning("Fit scorer omitted db_id=%d; failing open.", db_id)
                kept_files.append(job_path)
                continue

            try:
                score = int(entry["score"])
            except (KeyError, TypeError, ValueError):
                logger.warning("Fit scorer returned invalid score for db_id=%d; failing open.", db_id)
                kept_files.append(job_path)
                continue

            score = max(1, min(10, score))
            company = _clean_header_value(entry.get("company"), "Unknown", 120)
            role = _clean_header_value(entry.get("role"), "Unknown", 120)
            job_id = _clean_header_value(entry.get("job_id"), "NoID", 80)
            reason = _clean_fit_reason(entry.get("reason"), "Evaluated by fit scorer.", 1200)
            scored_count += 1

            raw_pay = str(entry.get("pay") or "").strip()
            if raw_pay and resolved_db.exists():
                existing_job = db.get_job(db_id, db_path=resolved_db)
                if existing_job is not None:
                    pay_info = pay_extractor.extract_compensation(
                        raw_pay,
                        location=str(existing_job.get("location") or ""),
                    )
                    if pay_info.get("pay_display"):
                        db.update_job_pay(db_id, pay_info, db_path=resolved_db)

            if score < min_score:
                build_resume.mark_job_skipped(
                    db_id=db_id,
                    job_file=job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=score,
                    reason=reason,
                    db_path=resolved_db,
                    output_dir=resolved_out,
                    skip_csv=True,
                )
                rejected_ids.append(db_id)
            else:
                if resolved_db.exists() and db.get_job(db_id, db_path=resolved_db) is not None:
                    db.update_tailoring_result(
                        db_id,
                        status="AI_FILTER_PASSED",
                        company=company,
                        role=role,
                        job_id=job_id,
                        fit_score=score,
                        fit_reason=reason,
                        note=f"Passed AI fit filter (score={score}): {reason}",
                        db_path=resolved_db,
                    )
                prepend_job_metadata(
                    job_path,
                    company=company,
                    role=role,
                    job_id=job_id,
                    score=score,
                    reason=reason,
                )
                kept_files.append(job_path)

    if resolved_db.exists() and (scored_count > 0 or rejected_ids):
        db.export_summary_csv(
            csv_path=resolved_out / "batch_summary.csv",
            db_path=resolved_db,
        )

    if progress is None:
        reporter.finish(f"kept={len(kept_files)} rejected={len(rejected_ids)}")

    return {
        "total": len(parsed_items),
        "scored": scored_count,
        "rejected": len(rejected_ids),
        "kept": len(kept_files),
        "failed_open_batches": failed_open_batches,
        "kept_files": kept_files,
        "rejected_ids": rejected_ids,
    }


def run_ai_filter(
    *,
    max_jobs: Optional[int] = None,
    dry_run: bool = False,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    queue_dir: Path | str = PROJECT_ROOT / "queue",
    output_dir: Path | str = PROJECT_ROOT / "tailored_resumes",
    resume_bank_dir: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    profile_path: Optional[Path | str] = None,
    fit_model: Optional[str] = None,
    batch_size: Optional[int] = None,
    max_workers: Optional[int] = None,
    timeout_sec: Optional[int | float] = None,
    llm_client: Optional[Any] = None,
    project_root: Path = PROJECT_ROOT,
    progress: Optional[ProgressReporter] = None,
) -> FilterResult:
    """
    Standalone AI fit-filtering runner:
    selects top PREFILTER_PASSED jobs, stages them, runs batched LLM fit scoring,
    updates DB statuses (AI_FILTER_PASSED / REJECTED_LLM), and exports CSV.
    """
    from resume_agent.discovery import prefilter, prep_queue
    from resume_agent.ops import daily_pipeline

    if max_jobs is not None and (isinstance(max_jobs, bool) or int(max_jobs) < 0):
        raise ValueError(f"max_jobs must be an integer >= 0 (0 = all), got {max_jobs!r}.")

    effective_settings = settings_path if settings_path is not None else operations_path
    settings_cfg = config_loader.load_settings(effective_settings, missing_ok=True)
    pipe_cfg = settings_cfg.get("pipeline") or {}
    llm_cfg = settings_cfg.get("llm") or {}

    raw_cap = int(max_jobs) if max_jobs is not None else int(pipe_cfg.get("ai_filter_max_jobs", 20))
    effective_model = str(
        fit_model
        or pipe_cfg.get("fit_model")
        or llm_cfg.get("fit_model")
        or llm_cfg.get("default_model")
        or DEFAULT_FIT_MODEL
    )
    effective_batch_size = max(
        1,
        int(batch_size if batch_size is not None else pipe_cfg.get("fit_batch_size", DEFAULT_BATCH_SIZE)),
    )
    effective_workers = max(
        1,
        int(max_workers if max_workers is not None else pipe_cfg.get("fit_max_workers", DEFAULT_FIT_MAX_WORKERS)),
    )
    effective_timeout = float(
        timeout_sec if timeout_sec is not None else pipe_cfg.get("fit_timeout_sec", DEFAULT_TIMEOUT_SEC)
    )
    effective_cli = str(llm_cfg.get("cli_command") or "agy")

    resolved_db = Path(db_path)
    resolved_queue = Path(queue_dir)
    resolved_out = Path(output_dir)
    resolved_bank_dir = _resolve_resume_bank_dir(
        project_root=project_root,
        resume_bank_dir=resume_bank_dir,
    )

    if filters_path is not None:
        effective_filters = Path(filters_path)
    else:
        default_filters = config_loader.get_default_filters_path()
        tpl_filters = project_root / "templates" / "config" / "filters.example.yaml"
        effective_filters = default_filters if default_filters.is_file() else tpl_filters

    preferred_companies: list[str] = []
    if effective_filters.is_file():
        try:
            _, effective_profile = prefilter.load_effective_filter_profile(
                effective_filters,
                db_path=resolved_db,
            )
            preferred_companies = list(effective_profile.get("preferred_companies") or [])
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            logger.debug("Optional effective filter profile load skipped: %s", exc)
            preferred_companies = []

    passed_jobs = (
        db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=resolved_db)
        if resolved_db.exists()
        else []
    )
    cap = len(passed_jobs) if raw_cap == 0 else raw_cap
    selected_jobs = daily_pipeline.select_jobs_for_tailoring(
        passed_jobs,
        preferred_companies,
        cap,
        resume_bank_dir=resolved_bank_dir,
    )
    selected_ids = [int(job["id"]) for job in selected_jobs]

    if dry_run or not selected_ids:
        return {
            "dry_run": bool(dry_run),
            "selected_count": len(selected_ids),
            "selected_ids": selected_ids,
            "total": len(selected_ids) if dry_run else 0,
            "scored": 0,
            "passed": 0,
            "rejected": 0,
            "kept": 0,
            "failed_open_batches": 0,
            "kept_files": [],
            "rejected_ids": [],
        }

    prep_queue.stage_jobs_by_ids(
        selected_ids,
        db_path=resolved_db,
        queue_dir=resolved_queue,
        filters_path=effective_filters if effective_filters.is_file() else None,
        profile_path=profile_path,
    )

    result = score_staged_queue(
        queue_dir=resolved_queue,
        db_path=resolved_db,
        output_dir=resolved_out,
        resume_bank_dir=resolved_bank_dir,
        fit_model=effective_model,
        batch_size=effective_batch_size,
        max_workers=effective_workers,
        timeout_sec=effective_timeout,
        llm_client=llm_client,
        project_root=project_root,
        profile_path=profile_path,
        filters_path=effective_filters if effective_filters.is_file() else None,
        settings_path=effective_settings,
        cli_command=effective_cli,
        progress=progress,
    )
    result["passed"] = int(result["kept"])
    result["selected_count"] = len(selected_ids)
    result["selected_ids"] = selected_ids
    result["dry_run"] = False
    return result


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone LLM AI Fit Filter Runner")
    parser.add_argument(
        "--max-jobs",
        type=int,
        default=None,
        help="Max PREFILTER_PASSED jobs to score (0 = all; default: settings.yaml ai_filter_max_jobs)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview selected job count without calling LLM or updating DB/queue",
    )
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    parser.add_argument(
        "--queue-dir",
        default=str(PROJECT_ROOT / "queue"),
        help="Path to staging queue directory",
    )
    parser.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "tailored_resumes"),
        help="Path to tailored_resumes output directory for batch_summary.csv",
    )
    parser.add_argument("--resume-bank-dir", default=None, help="Path to resume_bank/ directory")
    parser.add_argument("--settings-path", default=None, help="Path to user_data/config/settings.yaml")
    parser.add_argument("--operations-path", default=None, help="Deprecated alias for --settings-path")
    parser.add_argument("--filters-path", default=None, help="Path to user_data/config/filters.yaml")
    parser.add_argument("--profile-path", default=None, help="Path to user_data/config/profile.yaml")
    parser.add_argument("--fit-model", default=None, help="Override LLM model for fit scoring")
    parser.add_argument("--batch-size", type=int, default=None, help="Override fit_batch_size")
    parser.add_argument("--workers", type=int, default=None, help="Override fit_max_workers")
    parser.add_argument("--timeout-sec", type=float, default=None, help="Override fit_timeout_sec")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        res = run_ai_filter(
            max_jobs=args.max_jobs,
            dry_run=args.dry_run,
            db_path=args.db_path,
            queue_dir=args.queue_dir,
            output_dir=args.output_dir,
            resume_bank_dir=args.resume_bank_dir,
            settings_path=args.settings_path,
            operations_path=args.operations_path,
            filters_path=args.filters_path,
            profile_path=args.profile_path,
            fit_model=args.fit_model,
            batch_size=args.batch_size,
            max_workers=args.workers,
            timeout_sec=args.timeout_sec,
        )
    except (ValueError, config_loader.ConfigValidationError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(
            f"AI Fit Filter [DRY-RUN]: selected={res['selected_count']} PREFILTER_PASSED job(s).",
            flush=True,
        )
    else:
        print(
            f"AI Fit Filter complete | scored={res['scored']} | "
            f"passed={res['passed']} | rejected={res['rejected']} | "
            f"failed_open_batches={res['failed_open_batches']}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
