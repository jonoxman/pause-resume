"""Lazy ATS API custom-question harvester for tailored jobs before answer drafting."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import parse_qs, urlsplit

from curl_cffi import requests

from resume_agent.apply.field_mapper import FieldSpec, map_field
from resume_agent.core import db
from resume_agent.discovery import ats_classifier

logger = logging.getLogger(__name__)

SUPPORTED_STATUSES = {"TAILORED", "READY_FOR_REVIEW"}
SUPPORTED_ATS_TYPES = {"greenhouse", "lever", "ashby"}


def _fetch_json(url: str, timeout_sec: float = 15.0) -> Any:
    """Fetches JSON from a public ATS API endpoint."""
    resp = requests.get(url, impersonate="chrome", timeout=timeout_sec)
    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} from {url}")
    return resp.json()


def _extract_job_id_from_url(url: str, ats_type: str, slug: str) -> Optional[str]:
    """Extracts the ATS posting ID from a canonical/apply URL when job.job_id is missing."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    segments = [seg for seg in (parts.path or "").split("/") if seg]
    lowered = [seg.lower() for seg in segments]

    if ats_type == "greenhouse":
        query_params = {k.lower(): v for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        for key in ("gh_jid", "token"):
            vals = query_params.get(key) or []
            if vals and vals[0].strip():
                return vals[0].strip()
        if "jobs" in lowered:
            idx = lowered.index("jobs")
            if idx + 1 < len(segments):
                return segments[idx + 1].strip()
        return None

    if ats_type == "lever":
        if segments and lowered[-1] == "apply":
            segments = segments[:-1]
            lowered = lowered[:-1]
        if slug.lower() in lowered:
            idx = lowered.index(slug.lower())
            if idx + 1 < len(segments):
                return segments[idx + 1].strip()
        if len(segments) >= 2:
            return segments[-1].strip()
        return None

    if ats_type == "ashby":
        if segments and lowered[-1] == "application":
            segments = segments[:-1]
            lowered = lowered[:-1]
        if slug.lower() in lowered:
            idx = lowered.index(slug.lower())
            if idx + 1 < len(segments):
                return segments[idx + 1].strip()
        if len(segments) >= 2:
            return segments[-1].strip()
        return None

    return None


def _normalize_input_type(raw_type: str) -> str:
    """Maps ATS API field types to FieldSpec input_type."""
    lowered = (raw_type or "").strip().lower()
    if lowered in {"input_file", "file-upload", "file"}:
        return "file"
    if lowered == "hidden":
        return "hidden"
    return "text"


def _parse_greenhouse_questions(payload: Any) -> list[FieldSpec]:
    """Parses Greenhouse ?questions=true JSON into FieldSpec candidates."""
    if not isinstance(payload, dict):
        return []
    questions = payload.get("questions")
    if not isinstance(questions, list):
        return []

    specs: list[FieldSpec] = []
    for item in questions:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        required = bool(item.get("required") or False)
        input_type = "text"
        fields = item.get("fields")
        if isinstance(fields, list) and fields:
            mapped_types = [
                _normalize_input_type(str(f.get("type") or ""))
                for f in fields
                if isinstance(f, dict)
            ]
            if mapped_types and all(t in {"file", "hidden"} for t in mapped_types):
                input_type = mapped_types[0]
        specs.append(FieldSpec(label=label, required=required, input_type=input_type))
    return specs


def _parse_lever_questions(payload: Any) -> list[FieldSpec]:
    """Parses Lever posting JSON customQuestions into FieldSpec candidates."""
    if not isinstance(payload, dict):
        return []
    custom_questions = payload.get("customQuestions")
    if not isinstance(custom_questions, list):
        return []

    specs: list[FieldSpec] = []
    for card in custom_questions:
        if not isinstance(card, dict):
            continue
        fields = card.get("fields")
        entries = fields if isinstance(fields, list) else [card]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("text") or entry.get("label") or "").strip()
            if not label:
                continue
            required = bool(entry.get("required") or False)
            input_type = _normalize_input_type(str(entry.get("type") or ""))
            specs.append(FieldSpec(label=label, required=required, input_type=input_type))
    return specs


def _find_ashby_job(payload: Any, job_id: Optional[str], job_urls: Sequence[str]) -> Optional[dict[str, Any]]:
    """Finds the matching job dict in an Ashby job-board JSON payload."""
    if not isinstance(payload, dict):
        return None
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        return None

    normalized_targets = {db.normalize_url(u) for u in job_urls if u}
    for item in jobs:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        if job_id and item_id == job_id:
            return item
        for url_key in ("jobUrl", "applyUrl"):
            cand_url = item.get(url_key)
            if isinstance(cand_url, str) and cand_url.strip():
                if db.normalize_url(cand_url) in normalized_targets:
                    return item
    return None


def _parse_ashby_questions(job_payload: Optional[dict[str, Any]]) -> list[FieldSpec]:
    """Parses Ashby applicationFormDefinition.sections[].fieldEntries[] into FieldSpec candidates."""
    if not isinstance(job_payload, dict):
        return []
    form_def = job_payload.get("applicationFormDefinition")
    if not isinstance(form_def, dict):
        return []
    sections = form_def.get("sections")
    if not isinstance(sections, list):
        return []

    specs: list[FieldSpec] = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        entries = section.get("fieldEntries")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            field_obj = entry.get("field") if isinstance(entry.get("field"), dict) else {}
            path = str(field_obj.get("path") or entry.get("path") or "").strip()
            if path.startswith("_systemfield_"):
                continue
            label = str(
                field_obj.get("title")
                or field_obj.get("label")
                or entry.get("title")
                or entry.get("label")
                or ""
            ).strip()
            if not label:
                continue
            required = bool(
                entry.get("isRequired")
                or field_obj.get("isRequired")
                or entry.get("required")
                or False
            )
            input_type = _normalize_input_type(str(field_obj.get("type") or entry.get("type") or ""))
            specs.append(FieldSpec(label=label, required=required, input_type=input_type))
    return specs


def _resolve_board_and_id(job: Mapping[str, Any]) -> tuple[Optional[dict[str, str]], Optional[str], list[str]]:
    """Extracts ATS board metadata and posting job_id from a job row."""
    urls = [
        str(u).strip()
        for u in (job.get("apply_url"), job.get("canonical_url"))
        if isinstance(u, str) and u.strip()
    ]
    board: Optional[dict[str, str]] = None
    matched_url = ""
    for url in urls:
        parsed = ats_classifier.extract_ats_board(url)
        if parsed is not None:
            board = parsed
            matched_url = url
            break
    if board is None:
        return (None, None, urls)

    job_id = str(job.get("job_id") or "").strip() or None
    if not job_id and matched_url:
        job_id = _extract_job_id_from_url(matched_url, board["ats_type"], board["slug"])
    return (board, job_id, urls)


def harvest_questions_for_jobs(
    jobs: Sequence[Mapping[str, Any]],
    *,
    profile: Mapping[str, Any],
    db_path: Path | str = db.DEFAULT_DB_PATH,
    timeout_sec: float = 15.0,
) -> dict[str, int]:
    """
    Lazily harvests custom application questions from Greenhouse, Lever, and Ashby
    public JSON APIs for TAILORED / READY_FOR_REVIEW jobs and persists only genuine
    UNANSWERED_CUSTOM questions without overwriting existing answers.
    """
    stats: dict[str, int] = {
        "jobs_checked": 0,
        "jobs_harvested": 0,
        "questions_found": 0,
        "questions_inserted": 0,
        "questions_skipped_mapped": 0,
        "questions_skipped_existing": 0,
        "errors": 0,
    }

    seen_job_ids: set[int] = set()
    ashby_board_cache: dict[str, tuple[bool, Any]] = {}
    profile_dict = dict(profile) if not isinstance(profile, dict) else profile

    for job in jobs:
        if not isinstance(job, Mapping):
            continue
        raw_id = job.get("id")
        if raw_id is None:
            continue
        job_db_id = int(raw_id)
        if job_db_id in seen_job_ids:
            continue
        seen_job_ids.add(job_db_id)

        status = str(job.get("status") or "").strip().upper()
        ats_type = str(job.get("ats_type") or "").strip().lower()
        if status not in SUPPORTED_STATUSES or ats_type not in SUPPORTED_ATS_TYPES:
            continue

        board, posting_id, urls = _resolve_board_and_id(job)
        if board is None or board.get("ats_type") != ats_type:
            continue

        slug = board["slug"]
        region = board.get("region", "global")
        if ats_type in {"greenhouse", "lever"} and not posting_id:
            continue

        stats["jobs_checked"] += 1

        try:
            if ats_type == "greenhouse":
                host = "boards-api.eu.greenhouse.io" if region == "eu" else "boards-api.greenhouse.io"
                api_url = f"https://{host}/v1/boards/{slug}/jobs/{posting_id}?questions=true"
                payload = _fetch_json(api_url, timeout_sec=timeout_sec)
                candidates = _parse_greenhouse_questions(payload)
            elif ats_type == "lever":
                host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
                api_url = f"https://{host}/v0/postings/{slug}/{posting_id}"
                payload = _fetch_json(api_url, timeout_sec=timeout_sec)
                candidates = _parse_lever_questions(payload)
            else:  # ashby
                if slug not in ashby_board_cache:
                    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
                    try:
                        board_payload = _fetch_json(api_url, timeout_sec=timeout_sec)
                        ashby_board_cache[slug] = (True, board_payload)
                    except Exception as exc:
                        ashby_board_cache[slug] = (False, exc)
                        raise
                ok, cached_val = ashby_board_cache[slug]
                if not ok:
                    raise cached_val
                matched_job = _find_ashby_job(cached_val, posting_id, urls)
                candidates = _parse_ashby_questions(matched_job)
        except Exception as exc:
            stats["errors"] += 1
            logger.warning("Question harvest failed for job #%d (%s/%s): %s", job_db_id, ats_type, slug, exc)
            continue

        stats["jobs_harvested"] += 1
        stats["questions_found"] += len(candidates)

        existing_rows = db.list_answers_for_job(job_db_id, db_path=db_path)
        existing_norm = {db.normalize_question_text(r["question_text"]) for r in existing_rows}

        for spec in candidates:
            decision = map_field(spec, profile_dict)
            if decision.action != "UNANSWERED_CUSTOM":
                stats["questions_skipped_mapped"] += 1
                continue

            norm_label = db.normalize_question_text(spec.label)
            if not norm_label:
                continue
            if norm_label in existing_norm:
                stats["questions_skipped_existing"] += 1
                continue

            db.upsert_application_answer(
                job_db_id,
                spec.label,
                None,
                source=None,
                db_path=db_path,
            )
            existing_norm.add(norm_label)
            stats["questions_inserted"] += 1

    return stats
