"""FastAPI router for Jobs fit recalculation, notes, bulk actions, CSV export, Sources intake/bulk boards, and Prompt settings."""

from __future__ import annotations

import csv
import io
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

import yaml
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from resume_agent import PROJECT_ROOT
from resume_agent.apply.llm_client import LLMClientError
from resume_agent.core import config_loader, db, resume_bank
from resume_agent.discovery import ats_classifier, prep_queue
from resume_agent.filtering import fit_recalculator
from resume_agent.tailoring import fit_scorer


class JobNotesPatchRequest(BaseModel):
    user_notes: Optional[str] = None
    follow_up_date: Optional[str] = None


class BulkJobActionRequest(BaseModel):
    job_ids: list[int]
    action: str


class ManualJobsUpdateRequest(BaseModel):
    content: str


class BulkBoardsImportRequest(BaseModel):
    text: str


class PromptUpdateRequest(BaseModel):
    content: str


_PROMPT_DEFINITIONS: dict[str, dict[str, str]] = {
    "fit_scoring": {
        "title": "AI Fit Scoring Instructions",
        "description": "System instructions for scoring how well a job matches your resume bank (1-10).",
        "default_content": fit_scorer.DEFAULT_FIT_SCORING_INSTRUCTIONS,
    },
    "resume_tailoring": {
        "title": "Resume Tailoring Selector Instructions",
        "description": "System instructions for selecting resume bank bullet, project, and skill IDs.",
        "default_content": (
            "You are a strict technical resume selector.\n"
            "Select ONLY existing IDs from the CANDIDATE RESUME BANK JSON below to best match the job.\n"
            "NEVER invent IDs, never write prose bullets, and never fabricate facts."
        ),
    },
    "answer_drafting": {
        "title": "Application Answer Drafting Instructions",
        "description": "System instructions for drafting factual custom application question answers.",
        "default_content": (
            "You are drafting a job application answer on behalf of the candidate.\n"
            "Be strictly factual using ONLY the candidate's resume and profile facts.\n"
            "NEVER fabricate skills, metrics, projects, experience, employers, or credentials.\n"
            "Write plain, terse, direct prose with zero buzzwords or LLM cliches."
        ),
    },
    "cover_letter": {
        "title": "Cover Letter Writing Instructions",
        "description": "System instructions for writing concise, grounded cover letters (<= 200 words).",
        "default_content": (
            "Write a concise, grounded cover letter body for a job application (130-185 words).\n"
            "Ground every technical claim strictly in the provided resume and job description; never invent experience or metrics.\n"
            "Never use em-dashes, en-dashes, or AI cliches. Output plain prose paragraphs only."
        ),
    },
}
ALLOWED_PROMPT_KEYS = tuple(_PROMPT_DEFINITIONS.keys())
_BULK_ACTIONS = frozenset({"skip", "defer", "delete", "tailor"})


def _fallback_company_from_slug(ats_type: str, slug: str) -> str:
    if ats_type == "workday" and "|" in slug:
        tenant = slug.split("|", 1)[0]
        return tenant.replace("-", " ").replace("_", " ").strip().title() or slug
    return slug.replace("-", " ").replace("_", " ").strip().title() or slug


def _parse_bulk_board_line(line: str, line_no: int) -> tuple[Optional[dict[str, str]], Optional[str]]:
    raw = line.strip()
    if "," not in raw:
        extracted = ats_classifier.extract_ats_board(raw)
        if extracted is None:
            return None, f"Line {line_no}: unrecognized ATS board URL '{raw}'."
        return {
            "company": _fallback_company_from_slug(extracted["ats_type"], extracted["slug"]),
            "ats_type": extracted["ats_type"],
            "slug": extracted["slug"],
            "region": extracted.get("region", "global"),
        }, None

    parts = [p.strip() for p in raw.split(",")]
    if len(parts) == 2 and parts[1].lower().startswith(("http://", "https://")):
        company, url = parts[0], parts[1]
        extracted = ats_classifier.extract_ats_board(url)
        if extracted is None:
            return None, f"Line {line_no}: unrecognized ATS board URL '{url}'."
        return {
            "company": company or _fallback_company_from_slug(extracted["ats_type"], extracted["slug"]),
            "ats_type": extracted["ats_type"],
            "slug": extracted["slug"],
            "region": extracted.get("region", "global"),
        }, None

    if len(parts) in (3, 4):
        company, ats_or_hint, third = parts[0], parts[1].lower(), parts[2]
        region_hint = parts[3].lower() if len(parts) == 4 and parts[3] else "global"
        if third.lower().startswith(("http://", "https://")):
            extracted = ats_classifier.extract_ats_board(third)
            if extracted is None:
                return None, f"Line {line_no}: unrecognized ATS board URL '{third}'."
            return {
                "company": company or _fallback_company_from_slug(extracted["ats_type"], extracted["slug"]),
                "ats_type": extracted["ats_type"],
                "slug": extracted["slug"],
                "region": extracted.get("region", region_hint),
            }, None
        try:
            norm_ats = db._normalize_board_ats(ats_or_hint)
            norm_slug = db._normalize_board_slug(third, ats_type=norm_ats)
            norm_region = db._normalize_board_region(region_hint)
        except ValueError as exc:
            return None, f"Line {line_no}: {exc}"
        return {
            "company": company or _fallback_company_from_slug(norm_ats, norm_slug),
            "ats_type": norm_ats,
            "slug": norm_slug,
            "region": norm_region,
        }, None

    return None, f"Line {line_no}: expected URL or 'company,ats,url' row, got '{raw}'."


def _validate_prompt_key(key: str) -> str:
    clean = (key or "").strip()
    if clean not in _PROMPT_DEFINITIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid prompt key '{key}'. Allowed: {list(ALLOWED_PROMPT_KEYS)}.",
        )
    return clean


def _read_prompt_record(key: str, prompts_dir: Path) -> dict[str, Any]:
    meta = _PROMPT_DEFINITIONS[key]
    override_path = prompts_dir / f"{key}.txt"
    is_overridden = override_path.is_file()
    content = (
        override_path.read_text(encoding="utf-8")
        if is_overridden
        else meta["default_content"]
    )
    return {
        "key": key,
        "title": meta["title"],
        "description": meta["description"],
        "content": content,
        "default_content": meta["default_content"],
        "is_overridden": is_overridden,
    }


def create_jobs_sources_router(
    *,
    resolved_db: Path,
    resolved_settings_cfg: Path,
    settings_path_provided: bool,
    resolved_profile: Path,
    resolved_filters_cfg: Path,
    resolved_sources_cfg: Path,
    sources_path_provided: bool,
    resolved_bank_dir: Path,
    resolved_tailored_dir: Path,
    resolved_queue_dir: Path,
    resolved_csv_path: Path,
    resolved_project_root: Path,
    resolved_jobs_file: Path,
    resolved_prompts_dir: Path,
    llm_client: Any = None,
    popen_fn: Callable[..., Any] = subprocess.Popen,
    has_valid_pdf_fn: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> APIRouter:
    """Builds the APIRouter for Jobs, Sources, and AI Prompt Settings endpoints."""
    router = APIRouter()

    def _enrich_job(job: dict[str, Any]) -> dict[str, Any]:
        if has_valid_pdf_fn is not None:
            job["has_pdf"] = has_valid_pdf_fn(job)
        return job

    def _effective_filters_path() -> Path:
        if resolved_filters_cfg.is_file():
            return resolved_filters_cfg
        return PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"

    def _effective_profile_path() -> Optional[Path]:
        return resolved_profile if resolved_profile.is_file() else None

    @router.post("/api/jobs/{job_id}/fit/deterministic")
    def recalculate_deterministic_fit_endpoint(job_id: int) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "filters_path": _effective_filters_path(),
            "profile_path": resolved_profile,
            "settings_path": resolved_settings_cfg if settings_path_provided else None,
            "project_root": resolved_project_root,
        }
        if resolved_bank_dir.is_dir():
            cfg["resume_bank_dir"] = resolved_bank_dir
        try:
            res = fit_recalculator.recalculate_deterministic_fit(resolved_db, job_id, config=cfg)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        job = _enrich_job(res["job"])
        return {
            "ok": True,
            "job": job,
            "resume_match_score": res["resume_match_score"],
            "deterministic_fit_reason": res["deterministic_fit_reason"],
        }

    @router.post("/api/jobs/{job_id}/fit/llm")
    def recalculate_llm_fit_endpoint(job_id: int) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "filters_path": _effective_filters_path(),
            "profile_path": resolved_profile,
            "settings_path": resolved_settings_cfg if settings_path_provided else None,
            "prompts_dir": resolved_prompts_dir,
            "project_root": resolved_project_root,
            "llm_client": llm_client,
        }
        if resolved_bank_dir.is_dir():
            cfg["resume_bank_dir"] = resolved_bank_dir
        try:
            res = fit_recalculator.recalculate_llm_fit(resolved_db, job_id, config=cfg)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (LLMClientError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            from resume_agent.ops import quota_tracker

            quota_tracker.refresh_quota_async()
        except Exception:
            pass

        job = _enrich_job(res["job"])
        return {
            "ok": True,
            "job": job,
            "fit_score": res["fit_score"],
            "fit_reason": res["fit_reason"],
            "status_upgraded": res["status_upgraded"],
        }

    @router.patch("/api/jobs/{job_id}/notes")
    def update_job_notes_endpoint(job_id: int, body: JobNotesPatchRequest) -> dict[str, Any]:
        try:
            updated = db.update_job_notes(
                job_id,
                user_notes=body.user_notes,
                follow_up_date=body.follow_up_date,
                db_path=resolved_db,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return {"ok": True, "job": _enrich_job(updated)}

    @router.post("/api/jobs/bulk-action")
    def bulk_job_action_endpoint(body: BulkJobActionRequest) -> dict[str, Any]:
        action = (body.action or "").strip().lower()
        if action not in _BULK_ACTIONS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid bulk action '{body.action}'. Allowed: {sorted(_BULK_ACTIONS)}.",
            )
        clean_ids = list(dict.fromkeys(int(jid) for jid in (body.job_ids or [])))
        if not clean_ids:
            raise HTTPException(status_code=422, detail="job_ids must contain at least one job ID.")

        if action == "skip":
            affected = db.bulk_update_job_status(
                clean_ids,
                "CLOSED_OR_SKIPPED",
                note="Bulk skipped via dashboard",
                db_path=resolved_db,
            )
            return {"ok": True, "affected": affected, "message": f"Skipped {affected} job(s)."}

        if action == "defer":
            affected = db.bulk_update_job_status(
                clean_ids,
                "READY_FOR_REVIEW",
                note="Bulk deferred for review via dashboard",
                db_path=resolved_db,
            )
            return {"ok": True, "affected": affected, "message": f"Deferred {affected} job(s)."}

        if action == "delete":
            affected = db.bulk_delete_jobs(clean_ids, db_path=resolved_db)
            return {"ok": True, "affected": affected, "message": f"Deleted {affected} job(s)."}

        # action == "tailor"
        try:
            staged_count = prep_queue.stage_jobs_by_ids(
                clean_ids,
                db_path=resolved_db,
                queue_dir=resolved_queue_dir,
                filters_path=_effective_filters_path(),
                profile_path=_effective_profile_path(),
            )
        except (config_loader.ConfigValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if staged_count > 0:
            cmd = [
                sys.executable,
                "-m",
                "resume_agent.tailoring.run_agent",
                "--queue-dir",
                str(resolved_queue_dir),
                "--db-path",
                str(resolved_db),
                "--output-dir",
                str(resolved_tailored_dir),
                "--resume-bank-dir",
                str(resolved_bank_dir),
            ]
            if settings_path_provided:
                cmd.extend(["--settings-path", str(resolved_settings_cfg)])
            popen_fn(
                cmd,
                cwd=str(resolved_project_root),
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
            msg = f"Staged {staged_count} job(s) and started tailoring."
        else:
            msg = "No matching jobs found to tailor."

        return {"ok": True, "affected": staged_count, "message": msg}

    @router.get("/api/jobs/export.csv")
    def export_jobs_csv_endpoint(
        status: Optional[str] = None,
        search: Optional[str] = None,
        q: Optional[str] = None,
        min_fit: Optional[int] = Query(default=None),
    ) -> Response:
        clean_status = status.strip() if status and status.strip() else None
        effective_search = (
            search.strip()
            if search and search.strip()
            else (q.strip() if q and q.strip() else None)
        )
        rows = db.query_jobs(
            status=clean_status,
            search=effective_search,
            min_fit=min_fit,
            sort_by="fit_desc",
            limit=100000,
            offset=0,
            db_path=resolved_db,
        )["items"]

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "company",
                "title",
                "location",
                "status",
                "resume_match_score",
                "fit_score",
                "user_notes",
                "follow_up_date",
                "url",
                "created_at",
            ]
        )
        for job in rows:
            csv_row = [
                job.get("id"),
                job.get("company") or "",
                job.get("role") or "",
                job.get("location") or "",
                job.get("status") or "",
                "" if job.get("resume_match_score") is None else job.get("resume_match_score"),
                "" if job.get("fit_score") is None else job.get("fit_score"),
                job.get("user_notes") or "",
                job.get("follow_up_date") or "",
                job.get("apply_url") or job.get("canonical_url") or "",
                job.get("created_at") or "",
            ]
            writer.writerow([db._sanitize_csv_cell(cell) for cell in csv_row])

        payload_bytes = buf.getvalue().encode("utf-8-sig")
        return Response(
            content=payload_bytes,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="jobs_export.csv"'},
        )

    @router.get("/api/sources/manual-jobs")
    def get_manual_jobs_endpoint() -> dict[str, Any]:
        if resolved_jobs_file.is_file():
            content = resolved_jobs_file.read_text(encoding="utf-8", errors="replace")
        else:
            content = ""
        line_count = len(content.splitlines()) if content else 0
        return {"content": content, "line_count": line_count}

    @router.put("/api/sources/manual-jobs")
    def update_manual_jobs_endpoint(body: ManualJobsUpdateRequest) -> dict[str, Any]:
        content = body.content if body.content is not None else ""
        resolved_jobs_file.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(resolved_jobs_file, content)
        line_count = len(content.splitlines()) if content else 0
        return {"ok": True, "line_count": line_count}

    @router.post("/api/sources/manual-jobs/import")
    def import_manual_jobs_endpoint() -> dict[str, Any]:
        if not resolved_jobs_file.is_file():
            return {"ok": True, "imported": 0, "skipped": 0, "errors": []}
        raw = resolved_jobs_file.read_text(encoding="utf-8", errors="replace")
        if not raw.strip():
            return {"ok": True, "imported": 0, "skipped": 0, "errors": []}

        try:
            stats = prep_queue.run_prep_queue(
                jobs_file=resolved_jobs_file,
                db_path=resolved_db,
                queue_dir=resolved_queue_dir,
                filters_path=_effective_filters_path(),
                csv_path=resolved_csv_path,
                profile_path=_effective_profile_path(),
                resume_bank_dir=resolved_bank_dir if resolved_bank_dir.is_dir() else None,
            )
        except (config_loader.ConfigValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        imported = int(stats.get("inserted", 0))
        skipped = int(stats.get("duplicates", 0))
        fetch_failed = int(stats.get("fetch_failed", 0))
        errors = (
            [f"{fetch_failed} job URL(s) failed to fetch or hit a bot wall."]
            if fetch_failed > 0
            else []
        )
        return {"ok": True, "imported": imported, "skipped": skipped, "errors": errors}

    @router.post("/api/sources/boards/bulk")
    def bulk_import_boards_endpoint(body: BulkBoardsImportRequest) -> dict[str, Any]:
        raw_text = body.text or ""
        added = 0
        skipped = 0
        errors: list[str] = []
        newly_added_entries: list[dict[str, Any]] = []

        for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
            cleaned = raw_line.strip()
            if not cleaned or cleaned.startswith("#"):
                continue
            parsed, err = _parse_bulk_board_line(cleaned, line_no)
            if err is not None or parsed is None:
                errors.append(err or f"Line {line_no}: invalid entry.")
                continue

            try:
                inserted, _board_id = db.upsert_discovered_board(
                    parsed["ats_type"],
                    parsed["slug"],
                    parsed["company"],
                    source="manual",
                    region=parsed["region"],
                    pinned=True,
                    db_path=resolved_db,
                )
            except ValueError as exc:
                errors.append(f"Line {line_no}: {exc}")
                continue

            if inserted:
                added += 1
                newly_added_entries.append(
                    {
                        "company": parsed["company"],
                        "ats": parsed["ats_type"],
                        "slug": parsed["slug"],
                        "region": parsed["region"],
                        "enabled": True,
                        "pinned": True,
                    }
                )
            else:
                skipped += 1

        if newly_added_entries and sources_path_provided and resolved_sources_cfg.is_file():
            try:
                sources_data = config_loader.load_sources(resolved_sources_cfg)
                boards_list = list(sources_data.get("ats_boards") or [])
                existing_keys = {
                    (
                        str(e.get("ats") or "").strip().lower(),
                        db._normalize_board_slug(e.get("slug") or "", ats_type=str(e.get("ats") or "").strip().lower()),
                        str(e.get("region") or "global").strip().lower(),
                    )
                    for e in boards_list
                }
                for entry in newly_added_entries:
                    key = (entry["ats"], db._normalize_board_slug(entry["slug"], ats_type=entry["ats"]), entry["region"])
                    if key not in existing_keys:
                        boards_list.append(entry)
                        existing_keys.add(key)
                sources_data["ats_boards"] = boards_list
                validated = config_loader.validate_sources_data(sources_data, str(resolved_sources_cfg))
                resume_bank._atomic_write_text(
                    resolved_sources_cfg,
                    yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
                )
            except Exception:
                pass

        return {"ok": True, "added": added, "skipped": skipped, "errors": errors}

    @router.get("/api/settings/prompts")
    def get_prompts_endpoint() -> dict[str, Any]:
        items = [_read_prompt_record(key, resolved_prompts_dir) for key in ALLOWED_PROMPT_KEYS]
        return {"prompts": items}

    @router.put("/api/settings/prompts/{key}")
    def update_prompt_endpoint(key: str, body: PromptUpdateRequest) -> dict[str, Any]:
        valid_key = _validate_prompt_key(key)
        cleaned = (body.content or "").strip()
        if not cleaned:
            raise HTTPException(status_code=422, detail="Prompt content must not be empty.")
        resolved_prompts_dir.mkdir(parents=True, exist_ok=True)
        override_path = resolved_prompts_dir / f"{valid_key}.txt"
        resume_bank._atomic_write_text(override_path, body.content)
        record = _read_prompt_record(valid_key, resolved_prompts_dir)
        return {
            "ok": True,
            "prompt": record,
            "key": valid_key,
            "content": record["content"],
            "is_overridden": True,
        }

    @router.post("/api/settings/prompts/{key}/reset")
    def reset_prompt_endpoint(key: str) -> dict[str, Any]:
        valid_key = _validate_prompt_key(key)
        override_path = resolved_prompts_dir / f"{valid_key}.txt"
        if override_path.is_file():
            override_path.unlink()
        record = _read_prompt_record(valid_key, resolved_prompts_dir)
        return {
            "ok": True,
            "prompt": record,
            "key": valid_key,
            "content": record["content"],
            "is_overridden": False,
        }

    return router
