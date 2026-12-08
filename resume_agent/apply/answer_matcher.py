"""Centralized Answer Pool matcher and toggle-gated custom question resolver."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from resume_agent import PROJECT_ROOT
from resume_agent.apply import answer_drafter, field_mapper
from resume_agent.apply.field_mapper import FieldSpec
from resume_agent.apply.llm_client import LLMClient, LLMClientError, invoke_llm
from resume_agent.core import db


def _clean_valid_answer(answer_text: Any) -> Optional[str]:
    """Returns stripped answer text if non-empty and not a sentinel token, else None."""
    if answer_text is None:
        return None
    cleaned = str(answer_text).strip()
    if not cleaned:
        return None
    if cleaned.upper() in field_mapper.SENTINEL_VALUES:
        return None
    return cleaned


def _strip_json_fences(raw_text: str) -> str:
    """Strips optional surrounding markdown code fences from an LLM JSON response."""
    cleaned = str(raw_text or "").strip()
    fence_match = re.match(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


def _resolve_llm_client(
    llm_client: Any,
    apply_config: Optional[Mapping[str, Any]],
) -> Any:
    """Returns injected llm_client or constructs an LLMClient from apply_config."""
    if llm_client is not None:
        return llm_client

    cfg = apply_config if isinstance(apply_config, Mapping) else {}
    raw_llm = cfg.get("llm")
    llm_cfg = raw_llm if isinstance(raw_llm, Mapping) else {}
    raw_draft = cfg.get("answer_drafting")
    draft_cfg = raw_draft if isinstance(raw_draft, Mapping) else {}

    model = str(
        draft_cfg.get("model")
        or llm_cfg.get("answer_drafting_model")
        or llm_cfg.get("default_model")
        or "gemini-4-hydrogen-low"
    ).strip()
    cli_command = str(
        draft_cfg.get("cli_command")
        or llm_cfg.get("cli_command")
        or "agy"
    ).strip()
    timeout_sec = draft_cfg.get("timeout_sec") or llm_cfg.get("timeout_sec") or 90

    return LLMClient(
        cli_command=cli_command,
        model=model,
        timeout_sec=timeout_sec,
    )


def _build_pool_match_prompt(
    question_text: str,
    pool_candidates: Sequence[dict[str, Any]],
) -> str:
    """Builds a compact strict-JSON prompt for matching a form question against the Answer Pool."""
    return (
        "You match a job application form question to an existing Answer Pool entry.\n"
        "Rules:\n"
        "1. Choose the single best-fitting pool `id` ONLY if the stored question asks for essentially "
        "the same information as the form question so the stored generic answer genuinely fits.\n"
        "2. If no stored question is a genuine semantic fit, return `null`.\n"
        '3. Output ONLY a strict JSON object of the exact form {"matched_id": <int or null>} '
        "with no prose or markdown.\n\n"
        f"FORM QUESTION:\n{question_text.strip()}\n\n"
        "ANSWER POOL ENTRIES (JSON):\n"
        f"{json.dumps(list(pool_candidates), ensure_ascii=False)}"
    )


def _format_match_result(
    row: Mapping[str, Any],
    clean_answer: str,
    *,
    match_type: str,
) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "question_text": str(row.get("question_text") or ""),
        "answer_text": clean_answer,
        "tag": str(row.get("tag") or "Human"),
        "match_type": match_type,
    }


def match_pool_answer(
    question_text: str,
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    pool_entries: Optional[Sequence[Mapping[str, Any]]] = None,
    llm_client: Any = None,
    apply_config: Optional[Mapping[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """
    Matches `question_text` against the centralized Answer Pool:
    1. Exact normalized-text match (0 LLM calls).
    2. Compact LLM semantic fit over valid pool entries, failing closed to None.
    """
    clean_q = str(question_text or "").strip()
    norm_target = db.normalize_question_text(clean_q)
    if not norm_target:
        return None

    # Step 1: Direct normalized-text match (fast path when pool_entries not preloaded)
    if pool_entries is None:
        find_exact_fn = getattr(db, "find_exact_pool_answer", None)
        if callable(find_exact_fn):
            exact_row = find_exact_fn(clean_q, db_path=db_path)
            if isinstance(exact_row, Mapping) and exact_row.get("id") is not None:
                clean_ans = _clean_valid_answer(exact_row.get("answer_text"))
                if clean_ans is not None:
                    return _format_match_result(exact_row, clean_ans, match_type="exact")

        list_fn = getattr(db, "list_answer_pool", None)
        if not callable(list_fn):
            return None
        raw_entries: Sequence[Mapping[str, Any]] = list_fn(db_path=db_path) or ()
    else:
        raw_entries = pool_entries

    valid_entries: list[tuple[Mapping[str, Any], str]] = []
    for entry in raw_entries:
        if not isinstance(entry, Mapping):
            continue
        raw_id = entry.get("id")
        if raw_id is None or isinstance(raw_id, bool):
            continue
        try:
            int(raw_id)
        except (TypeError, ValueError):
            continue
        q_text = str(entry.get("question_text") or "").strip()
        if not q_text:
            continue
        clean_ans = _clean_valid_answer(entry.get("answer_text"))
        if clean_ans is None:
            continue
        valid_entries.append((entry, clean_ans))

    if not valid_entries:
        return None

    # Also check exact match against loaded/provided entries (backward-safe for isolated list mocks)
    for entry, clean_ans in valid_entries:
        entry_norm = str(entry.get("question_normalized") or "").strip()
        if not entry_norm:
            entry_norm = db.normalize_question_text(str(entry.get("question_text") or ""))
        if entry_norm == norm_target:
            return _format_match_result(entry, clean_ans, match_type="exact")

    # Step 2: LLM decides best fit among valid pool entries
    candidates = [
        {"id": int(entry["id"]), "question_text": str(entry.get("question_text") or "").strip()}
        for entry, _ in valid_entries
    ]
    entries_by_id = {int(entry["id"]): (entry, clean_ans) for entry, clean_ans in valid_entries}
    prompt = _build_pool_match_prompt(clean_q, candidates)

    try:
        client = _resolve_llm_client(llm_client, apply_config)
        raw_response = invoke_llm(client, prompt)
    except (LLMClientError, RuntimeError, ValueError, TypeError, OSError):
        return None

    cleaned_json = _strip_json_fences(raw_response)
    if not cleaned_json:
        return None
    try:
        parsed = json.loads(cleaned_json)
    except json.JSONDecodeError:
        return None

    if not isinstance(parsed, dict) or "matched_id" not in parsed:
        return None
    matched_id = parsed.get("matched_id")
    if matched_id is None or isinstance(matched_id, bool) or not isinstance(matched_id, int):
        return None

    hit = entries_by_id.get(matched_id)
    if hit is None:
        return None
    matched_row, clean_ans = hit
    return _format_match_result(matched_row, clean_ans, match_type="llm")


def resolve_custom_question_answer(
    question_text: str,
    *,
    job: Optional[Mapping[str, Any]] = None,
    profile: Optional[Mapping[str, Any]] = None,
    apply_config: Optional[Mapping[str, Any]] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    pool_entries: Optional[Sequence[Mapping[str, Any]]] = None,
    llm_client: Any = None,
    project_root: Path | str = PROJECT_ROOT,
) -> tuple[Optional[str], Optional[str]]:
    """
    Resolves a custom form question against `never_auto_fill`, the Answer Pool, and
    (only when `answer_drafting.enabled` is True) automatic LLM drafting saved as `Auto`.
    """
    clean_q = str(question_text or "").strip()
    if not clean_q:
        return (None, None)

    profile_dict = dict(profile) if isinstance(profile, Mapping) else {}
    if field_mapper._check_never_auto_fill(FieldSpec(label=clean_q), profile_dict) is not None:
        return (None, None)

    matched = match_pool_answer(
        clean_q,
        db_path=db_path,
        pool_entries=pool_entries,
        llm_client=llm_client,
        apply_config=apply_config,
    )
    if matched is not None:
        return (matched["answer_text"], matched["tag"])

    auto_draft_on = bool(((apply_config or {}).get("answer_drafting") or {}).get("enabled", False))
    if not auto_draft_on:
        return (None, None)

    drafted = answer_drafter.draft_pool_answer(
        clean_q,
        job=job,
        profile=profile_dict,
        apply_config=apply_config,
        llm_client=llm_client,
        project_root=project_root,
    )
    clean_draft = _clean_valid_answer(drafted)
    if clean_draft is None:
        return (None, None)

    upsert_fn = getattr(db, "upsert_pool_answer", None)
    if callable(upsert_fn):
        upsert_fn(clean_q, clean_draft, tag="Auto", db_path=db_path)
    return (clean_draft, "Auto")
