"""Grounded custom-question answer drafter with safety boundaries and prior-human reuse."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core import resume_bank
from resume_agent.core.latex_text import (
    clean_latex_resume,
    strip_latex_comments as _strip_latex_comments,
)
from resume_agent.apply import field_mapper
from resume_agent.apply.draft_prompts import (
    BANNED_ANSWER_CLICHES,
    DEFAULT_MAX_WORDS,
    MAX_RAW_TEXT_CHARS,
    _BANNED_ANSWER_CLICHE_RE,
    _budget_guidance,
    _build_batch_draft_prompt,
    _build_draft_prompt,
    _classify_question_budget,
    _extract_safe_profile_context,
    _is_sentinel_or_empty,
    _lint_draft_answer,
    _load_resume_context as _load_resume_context_impl,
    sanitize_draft_text,
)
from resume_agent.apply.llm_client import LLMClient, LLMClientError, invoke_llm

from resume_agent import PROJECT_ROOT
DEFAULT_SIMILARITY_REFERENCE_MIN = 0.75
DEFAULT_SIMILARITY_REUSE_THRESHOLD = 0.88


def _load_resume_context(
    job: dict[str, Any],
    project_root: Path,
    resume_bank_dir: Optional[Path | str] = None,
) -> str:
    return _load_resume_context_impl(
        job,
        project_root,
        resume_bank_dir,
        clean_tex_fn=clean_latex_resume,
    )


def _find_existing_answer_row(
    question_text: str,
    existing_answers: Sequence[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    norm_target = db.normalize_question_text(question_text)
    if not norm_target:
        return None
    for row in existing_answers:
        if db.normalize_question_text(row.get("question_text") or "") == norm_target:
            return dict(row)
    return None


def _resolve_drafting_config(apply_config: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    raw_cfg = apply_config.get("answer_drafting") if isinstance(apply_config, Mapping) else None
    cfg = dict(raw_cfg) if isinstance(raw_cfg, Mapping) else {}
    raw_llm = apply_config.get("llm") if isinstance(apply_config, Mapping) else None
    llm_cfg = dict(raw_llm) if isinstance(raw_llm, Mapping) else {}
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "model": str(
            cfg.get("model")
            or llm_cfg.get("answer_drafting_model")
            or llm_cfg.get("default_model")
            or "gemini-4-hydrogen-low"
        ).strip(),
        "cli_command": str(cfg.get("cli_command") or llm_cfg.get("cli_command") or "agy").strip(),
        "timeout_sec": cfg.get("timeout_sec") or llm_cfg.get("timeout_sec") or 90,
        "max_words_default": int(cfg.get("max_words_default", DEFAULT_MAX_WORDS)),
        "similarity_reuse_threshold": float(
            cfg.get("similarity_reuse_threshold", DEFAULT_SIMILARITY_REUSE_THRESHOLD)
        ),
        "forbid_em_dashes": bool(cfg.get("forbid_em_dashes", True)),
    }


def _evaluate_zero_token_question(
    job_db_id: int,
    question_text: str,
    *,
    loaded_profile: dict[str, Any],
    drafting_cfg: dict[str, Any],
    loaded_existing: Sequence[dict[str, Any]],
    force: bool,
    dry_run: bool,
    db_path: Path | str,
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """
    Runs zero-token checks (a)-(d) for a single question.
    Returns (resolved_result, reference_examples). If resolved_result is None,
    the question requires LLM drafting (or dry_run/disabled handling).
    """
    clean_q = (question_text or "").strip()
    if not clean_q:
        return (
            {
                "question_text": question_text,
                "status": "failed",
                "answer_text": None,
                "source": None,
                "reason": "Question text must not be empty.",
            },
            [],
        )

    # (a) never_auto_fill boundary check FIRST (0 LLM calls, 0 DB writes)
    blocked_term = field_mapper._check_never_auto_fill(
        field_mapper.FieldSpec(label=clean_q),
        loaded_profile,
    )
    if blocked_term is not None:
        return (
            {
                "question_text": clean_q,
                "status": "blocked_never_auto_fill",
                "answer_text": None,
                "source": None,
                "reason": f"Blocked by never_auto_fill: {blocked_term}",
            },
            [],
        )

    # (b) Existing non-empty human/vault/llm_draft protection (NULL/empty or sentinel IS unanswered)
    matched_row = _find_existing_answer_row(clean_q, loaded_existing)
    if matched_row is not None and not force:
        existing_ans = matched_row.get("answer_text")
        src = matched_row.get("source")
        if src in ("human", "vault", "llm_draft") and not _is_sentinel_or_empty(existing_ans):
            return (
                {
                    "question_text": clean_q,
                    "status": f"skipped_existing_{src}",
                    "answer_text": str(existing_ans).strip(),
                    "source": src,
                    "reason": f"Existing non-empty {src} answer preserved.",
                },
                [],
            )

    # (c) Exact prior human/vault reuse (0 LLM calls; bypassed when force=True)
    if not force:
        exact_reusable = db.find_reusable_answer(clean_q, db_path=db_path)
        if not _is_sentinel_or_empty(exact_reusable):
            exact_clean = str(exact_reusable).strip()
            if not dry_run:
                db.upsert_application_answer(
                    job_db_id,
                    clean_q,
                    exact_clean,
                    source="vault",
                    db_path=db_path,
                )
            return (
                {
                    "question_text": clean_q,
                    "status": "reused_human",
                    "answer_text": exact_clean,
                    "source": "vault",
                    "reason": "Reused exact prior human/vault answer.",
                },
                [],
            )

    # (d) Fuzzy prior human/vault check (>= similarity_reuse_threshold reuses with 0 LLM calls when not force)
    similar_fn = getattr(db, "find_similar_human_answers", None)
    similar_matches: list[dict[str, Any]] = []
    if callable(similar_fn):
        similar_matches = similar_fn(
            clean_q,
            min_ratio=DEFAULT_SIMILARITY_REFERENCE_MIN,
            limit=3,
            db_path=db_path,
        )

    reuse_threshold = drafting_cfg["similarity_reuse_threshold"]
    reference_examples: list[dict[str, Any]] = []
    if similar_matches:
        top = similar_matches[0]
        top_score = float(top.get("similarity", top.get("ratio", 0.0)))
        top_answer = top.get("answer_text")
        if not force and top_score >= reuse_threshold and not _is_sentinel_or_empty(top_answer):
            reused_fuzzy = str(top_answer).strip()
            if not dry_run:
                db.upsert_application_answer(
                    job_db_id,
                    clean_q,
                    reused_fuzzy,
                    source="vault",
                    db_path=db_path,
                )
            return (
                {
                    "question_text": clean_q,
                    "status": "reused_human",
                    "answer_text": reused_fuzzy,
                    "source": "vault",
                    "reason": f"Reused similar prior human/vault answer (similarity={top_score:.2f}).",
                    "similarity": top_score,
                },
                [],
            )

        for item in similar_matches:
            score = float(item.get("similarity", item.get("ratio", 0.0)))
            if DEFAULT_SIMILARITY_REFERENCE_MIN <= score < reuse_threshold and not _is_sentinel_or_empty(
                item.get("answer_text")
            ):
                reference_examples.append(item)

    return (None, reference_examples)


def _resolve_llm_client(llm_client: Any, drafting_cfg: dict[str, Any]) -> Any:
    if llm_client is not None:
        return llm_client
    return LLMClient(
        cli_command=drafting_cfg["cli_command"],
        model=drafting_cfg["model"],
        timeout_sec=drafting_cfg["timeout_sec"],
    )


def _finalize_draft_text(
    *,
    clean_q: str,
    raw_response: str,
    client: Any,
    drafting_cfg: dict[str, Any],
) -> Optional[str]:
    """
    Sanitizes `raw_response` and runs stylometry/word-budget validation with at most 1
    corrective LLM retry. Returns None if empty after sanitization.
    """
    forbid_em = drafting_cfg["forbid_em_dashes"]
    cleaned_answer = sanitize_draft_text(raw_response, forbid_em_dashes=forbid_em)
    if not cleaned_answer:
        return None

    _, budget = _classify_question_budget(clean_q, drafting_cfg["max_words_default"])
    violations = _lint_draft_answer(cleaned_answer, budget=budget)
    if violations:
        retry_prompt = (
            f"Your previous draft violated style rules: {'; '.join(violations)}.\n"
            f"Rewrite the answer to the question below in at most {budget} words using plain, "
            "direct prose with zero banned cliches or generic flattery.\n"
            + ("NEVER use em-dashes, en-dashes, or double hyphens (--).\n" if forbid_em else "")
            + f"Output ONLY the plain answer text.\n\nQUESTION:\n{clean_q}\n\nPREVIOUS DRAFT:\n{cleaned_answer}"
        )
        try:
            retry_raw = invoke_llm(client, retry_prompt)
            retry_cleaned = sanitize_draft_text(retry_raw, forbid_em_dashes=forbid_em)
            if retry_cleaned:
                cleaned_answer = retry_cleaned
        except (LLMClientError, RuntimeError, ValueError, OSError):
            pass

    return cleaned_answer


def _finalize_and_persist_draft(
    *,
    job_db_id: int,
    clean_q: str,
    raw_response: str,
    client: Any,
    drafting_cfg: dict[str, Any],
    db_path: Path | str,
) -> Optional[dict[str, Any]]:
    """
    Sanitizes `raw_response`, runs stylometry/word-budget validation with at most 1
    corrective LLM retry, and persists to SQLite. Returns None if empty after sanitization.
    """
    cleaned_answer = _finalize_draft_text(
        clean_q=clean_q,
        raw_response=raw_response,
        client=client,
        drafting_cfg=drafting_cfg,
    )
    if not cleaned_answer:
        return None

    db.upsert_application_answer(
        job_db_id,
        clean_q,
        cleaned_answer,
        source="llm_draft",
        db_path=db_path,
    )
    return {
        "question_text": clean_q,
        "status": "drafted",
        "answer_text": cleaned_answer,
        "source": "llm_draft",
        "reason": "Drafted via LLM and saved with source='llm_draft'.",
    }


def draft_pool_answer(
    question_text: str,
    *,
    job: Optional[Mapping[str, Any]] = None,
    profile: Optional[Mapping[str, Any]] = None,
    apply_config: Optional[Mapping[str, Any]] = None,
    llm_client: Any = None,
    project_root: Path | str = PROJECT_ROOT,
) -> Optional[str]:
    """
    Generates a clean, grounded, sanitized answer for the centralized Answer Pool
    without writing per-job `application_answers` rows.
    """
    clean_q = str(question_text or "").strip()
    if not clean_q:
        return None

    if profile is not None:
        loaded_profile = dict(profile)
    else:
        try:
            loaded_profile = config_loader.load_profile()
        except (config_loader.ConfigValidationError, OSError):
            loaded_profile = {}

    if field_mapper._check_never_auto_fill(field_mapper.FieldSpec(label=clean_q), loaded_profile) is not None:
        return None

    if apply_config is not None:
        loaded_apply_cfg = dict(apply_config)
    else:
        try:
            loaded_apply_cfg = config_loader.load_settings(missing_ok=True)
        except (config_loader.ConfigValidationError, OSError):
            loaded_apply_cfg = {}

    drafting_cfg = _resolve_drafting_config(loaded_apply_cfg)
    loaded_job = dict(job) if isinstance(job, Mapping) else {}
    resume_text = _load_resume_context(loaded_job, Path(project_root))
    safe_profile = _extract_safe_profile_context(loaded_profile)
    prompt = _build_draft_prompt(
        question_text=clean_q,
        job=loaded_job,
        resume_text=resume_text,
        safe_profile=safe_profile,
        reference_examples=(),
        max_words=drafting_cfg["max_words_default"],
        forbid_em_dashes=drafting_cfg["forbid_em_dashes"],
    )

    client = _resolve_llm_client(llm_client, drafting_cfg)
    try:
        raw_response = invoke_llm(client, prompt)
    except (LLMClientError, RuntimeError, ValueError, OSError):
        return None

    cleaned_answer = _finalize_draft_text(
        clean_q=clean_q,
        raw_response=raw_response,
        client=client,
        drafting_cfg=drafting_cfg,
    )
    if _is_sentinel_or_empty(cleaned_answer):
        return None
    return cleaned_answer


def _parse_batch_json_response(raw_response: str) -> Optional[dict[str, Any]]:
    cleaned = sanitize_draft_text(raw_response, forbid_em_dashes=False)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def draft_answer_for_question(
    job_db_id: int,
    question_text: str,
    *,
    job: Optional[dict[str, Any]] = None,
    existing_answers: Optional[Sequence[dict[str, Any]]] = None,
    force: bool = False,
    dry_run: bool = False,
    llm_client: Any = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    profile_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    profile: Optional[dict[str, Any]] = None,
    apply_config: Optional[dict[str, Any]] = None,
    project_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """
    Drafts or reuses an answer for a single question on `job_db_id` following strict safety order:
    (a) never_auto_fill check -> (b) existing non-empty human protection ->
    (c) exact prior human/vault reuse -> (d) fuzzy >= threshold reuse ->
    (e) grounded LLM drafting + sanitization + persistence.
    """
    loaded_profile = profile if profile is not None else config_loader.load_profile(profile_path)
    cfg_override = settings_path if settings_path is not None else apply_config_path
    loaded_apply_cfg = (
        apply_config
        if apply_config is not None
        else config_loader.load_settings(cfg_override, missing_ok=(cfg_override is None))
    )
    drafting_cfg = _resolve_drafting_config(loaded_apply_cfg)

    loaded_job = job if job is not None else db.get_job(job_db_id, db_path=db_path)
    if loaded_job is None:
        raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

    if existing_answers is None:
        list_fn = getattr(db, "list_answers_for_job", None)
        loaded_existing = list_fn(job_db_id, db_path=db_path) if callable(list_fn) else []
    else:
        loaded_existing = list(existing_answers)

    pre_result, reference_examples = _evaluate_zero_token_question(
        job_db_id,
        question_text,
        loaded_profile=loaded_profile,
        drafting_cfg=drafting_cfg,
        loaded_existing=loaded_existing,
        force=force,
        dry_run=dry_run,
        db_path=db_path,
    )
    if pre_result is not None:
        return pre_result

    clean_q = (question_text or "").strip()

    # (e) Grounded LLM Drafting
    if dry_run:
        return {
            "question_text": clean_q,
            "status": "would_draft",
            "answer_text": None,
            "source": None,
            "reason": "Dry-run: would invoke LLM.",
        }

    if not drafting_cfg["enabled"]:
        return {
            "question_text": clean_q,
            "status": "failed",
            "answer_text": None,
            "source": None,
            "reason": "answer_drafting is disabled in apply.yaml.",
        }

    resume_text = _load_resume_context(loaded_job, Path(project_root))
    safe_profile = _extract_safe_profile_context(loaded_profile)
    prompt = _build_draft_prompt(
        question_text=clean_q,
        job=loaded_job,
        resume_text=resume_text,
        safe_profile=safe_profile,
        reference_examples=reference_examples,
        max_words=drafting_cfg["max_words_default"],
        forbid_em_dashes=drafting_cfg["forbid_em_dashes"],
    )

    client = _resolve_llm_client(llm_client, drafting_cfg)

    try:
        raw_response = invoke_llm(client, prompt)
    except (LLMClientError, RuntimeError, ValueError, OSError) as exc:
        return {
            "question_text": clean_q,
            "status": "failed",
            "answer_text": None,
            "source": None,
            "reason": f"LLM drafting failed: {exc}",
        }

    finalized = _finalize_and_persist_draft(
        job_db_id=job_db_id,
        clean_q=clean_q,
        raw_response=raw_response,
        client=client,
        drafting_cfg=drafting_cfg,
        db_path=db_path,
    )
    if finalized is None:
        return {
            "question_text": clean_q,
            "status": "failed",
            "answer_text": None,
            "source": None,
            "reason": "LLM returned empty text after sanitization.",
        }
    return finalized


def draft_for_job(
    job_db_id: int,
    *,
    questions: Optional[Sequence[str]] = None,
    force: bool = False,
    dry_run: bool = False,
    llm_client: Any = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    profile_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    profile: Optional[dict[str, Any]] = None,
    apply_config: Optional[dict[str, Any]] = None,
    project_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """Drafts or reuses answers for a job's custom questions and returns structured results + counts."""
    job = db.get_job(job_db_id, db_path=db_path)
    if job is None:
        raise KeyError(f"Job ID {job_db_id} does not exist in {db_path}")

    loaded_profile = profile if profile is not None else config_loader.load_profile(profile_path)
    cfg_override = settings_path if settings_path is not None else apply_config_path
    loaded_apply_cfg = (
        apply_config
        if apply_config is not None
        else config_loader.load_settings(cfg_override, missing_ok=(cfg_override is None))
    )
    drafting_cfg = _resolve_drafting_config(loaded_apply_cfg)
    existing_rows = db.list_answers_for_job(job_db_id, db_path=db_path)

    target_questions: list[str] = []
    seen_norms: set[str] = set()
    if questions is None:
        for row in existing_rows:
            q_text = (row.get("question_text") or "").strip()
            norm = db.normalize_question_text(q_text)
            if not q_text or norm in seen_norms:
                continue
            seen_norms.add(norm)
            target_questions.append(q_text)
    else:
        for raw_q in questions:
            q_text = (raw_q or "").strip()
            norm = db.normalize_question_text(q_text)
            if norm and norm in seen_norms:
                continue
            if norm:
                seen_norms.add(norm)
            target_questions.append(q_text)

    ordered_results: list[Optional[dict[str, Any]]] = [None] * len(target_questions)
    to_draft: list[dict[str, Any]] = []

    for pos, q_text in enumerate(target_questions):
        pre_result, ref_examples = _evaluate_zero_token_question(
            job_db_id,
            q_text,
            loaded_profile=loaded_profile,
            drafting_cfg=drafting_cfg,
            loaded_existing=existing_rows,
            force=force,
            dry_run=dry_run,
            db_path=db_path,
        )
        if pre_result is not None:
            ordered_results[pos] = pre_result
        else:
            to_draft.append(
                {
                    "pos": pos,
                    "question_text": q_text,
                    "reference_examples": ref_examples,
                }
            )

    if to_draft:
        if dry_run:
            for item in to_draft:
                ordered_results[item["pos"]] = {
                    "question_text": item["question_text"],
                    "status": "would_draft",
                    "answer_text": None,
                    "source": None,
                    "reason": "Dry-run: would invoke LLM.",
                }
        elif not drafting_cfg["enabled"]:
            for item in to_draft:
                ordered_results[item["pos"]] = {
                    "question_text": item["question_text"],
                    "status": "failed",
                    "answer_text": None,
                    "source": None,
                    "reason": "answer_drafting is disabled in apply.yaml.",
                }
        elif len(to_draft) == 1:
            item = to_draft[0]
            ordered_results[item["pos"]] = draft_answer_for_question(
                job_db_id,
                item["question_text"],
                job=job,
                existing_answers=existing_rows,
                force=force,
                dry_run=dry_run,
                llm_client=llm_client,
                db_path=db_path,
                profile=loaded_profile,
                apply_config=loaded_apply_cfg,
                project_root=project_root,
            )
        else:
            resume_text = _load_resume_context(job, Path(project_root))
            safe_profile = _extract_safe_profile_context(loaded_profile)
            client = _resolve_llm_client(llm_client, drafting_cfg)
            batch_prompt = _build_batch_draft_prompt(
                question_items=to_draft,
                job=job,
                resume_text=resume_text,
                safe_profile=safe_profile,
                max_words_default=drafting_cfg["max_words_default"],
                forbid_em_dashes=drafting_cfg["forbid_em_dashes"],
            )

            parsed_batch: Optional[dict[str, Any]] = None
            batch_error: Optional[Exception] = None
            try:
                raw_batch = invoke_llm(client, batch_prompt)
                parsed_batch = _parse_batch_json_response(raw_batch)
            except (LLMClientError, RuntimeError, ValueError, OSError) as exc:
                batch_error = exc

            for idx, item in enumerate(to_draft):
                pos = item["pos"]
                q_text = item["question_text"]
                if batch_error is not None:
                    ordered_results[pos] = {
                        "question_text": q_text,
                        "status": "failed",
                        "answer_text": None,
                        "source": None,
                        "reason": f"LLM drafting failed: {batch_error}",
                    }
                    continue

                raw_val = parsed_batch.get(str(idx)) if parsed_batch is not None else None
                if isinstance(raw_val, str):
                    finalized = _finalize_and_persist_draft(
                        job_db_id=job_db_id,
                        clean_q=q_text,
                        raw_response=raw_val,
                        client=client,
                        drafting_cfg=drafting_cfg,
                        db_path=db_path,
                    )
                    if finalized is not None:
                        ordered_results[pos] = finalized
                        continue

                # Fall back to single-question drafting only for missing or unparseable indices
                ordered_results[pos] = draft_answer_for_question(
                    job_db_id,
                    q_text,
                    job=job,
                    existing_answers=existing_rows,
                    force=True,
                    dry_run=False,
                    llm_client=client,
                    db_path=db_path,
                    profile=loaded_profile,
                    apply_config=loaded_apply_cfg,
                    project_root=project_root,
                )

    counts = {
        "reused": 0,
        "drafted": 0,
        "blocked": 0,
        "skipped": 0,
        "failed": 0,
        "would_draft": 0,
    }
    results = [res for res in ordered_results if res is not None]
    for res in results:
        _tally_result(counts, res["status"])

    return {
        "job_db_id": int(job_db_id),
        "results": results,
        "counts": counts,
    }


def _tally_result(counts: dict[str, int], status: str) -> None:
    if status == "reused_human":
        counts["reused"] += 1
    elif status == "drafted":
        counts["drafted"] += 1
    elif status == "blocked_never_auto_fill":
        counts["blocked"] += 1
    elif status.startswith("skipped_"):
        counts["skipped"] += 1
    elif status == "would_draft":
        counts["would_draft"] += 1
    else:
        counts["failed"] += 1
