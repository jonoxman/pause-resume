"""FastAPI router for ATS Boards CRUD, toggle, block, and unblock endpoints."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel
import yaml

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.discovery import ats_classifier
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import (
    BoardCreateRequest,
    BoardToggleRequest,
    BoardUnblockRequest,
)


class BoardFromUrlRequest(BaseModel):
    url: str
    company: Optional[str] = None
    enabled: bool = True
    pinned: bool = True


def _derive_company_from_slug(ats_type: str, slug: str) -> str:
    if ats_type == "workday" and "|" in slug:
        tenant = slug.split("|", 1)[0]
        return tenant.replace("-", " ").replace("_", " ").strip().title() or slug
    return slug.replace("-", " ").replace("_", " ").strip().title() or slug


def _save_board_to_sources_and_db(
    ctx: DashboardContext,
    *,
    company: str,
    ats_norm: str,
    slug_raw: str,
    region_norm: str,
    enabled: bool,
    pinned: bool,
) -> dict[str, Any]:
    sources_data = ctx.load_sources_or_default()
    new_entry = {
        "company": company,
        "ats": ats_norm,
        "slug": slug_raw,
        "region": region_norm,
        "enabled": bool(enabled),
        "pinned": bool(pinned),
    }

    boards_list = list(sources_data.get("ats_boards") or [])
    replaced = False
    for idx, entry in enumerate(boards_list):
        e_ats = str(entry.get("ats") or "").strip().lower()
        e_slug = str(entry.get("slug") or "").strip().lower()
        e_reg = str(entry.get("region") or "global").strip().lower()
        if e_ats == ats_norm and e_slug == slug_raw.lower() and e_reg == region_norm:
            boards_list[idx] = new_entry
            replaced = True
            break
    if not replaced:
        boards_list.append(new_entry)
    sources_data["ats_boards"] = boards_list

    try:
        validated = config_loader.validate_sources_data(
            sources_data,
            str(ctx.resolved_sources_cfg),
        )
    except config_loader.ConfigValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ctx.resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
    resume_bank._atomic_write_text(
        ctx.resolved_sources_cfg,
        yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
    )
    db.sync_manual_boards(validated.get("ats_boards") or [], db_path=ctx.db_path)
    norm_slug = db._normalize_board_slug(slug_raw, ats_type=ats_norm)
    created = db.get_board_by_key(ats_norm, norm_slug, region_norm, db_path=ctx.db_path)
    if created is None:
        raise HTTPException(status_code=500, detail="Board created in YAML but missing from DB.")
    return created


def create_boards_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/boards endpoints."""
    router = APIRouter()

    @router.get("/api/boards")
    def list_boards() -> dict[str, Any]:
        return {
            "counts": db.get_board_counts(db_path=ctx.db_path),
            "items": db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path),
        }

    @router.post("/api/boards")
    def create_board_endpoint(body: BoardCreateRequest) -> dict[str, Any]:
        ats_norm = (body.ats or "").strip().lower()
        slug_raw = (body.slug or "").strip()
        region_norm = (body.region or "global").strip().lower() or "global"
        company_clean = (body.company or "").strip() or slug_raw
        return _save_board_to_sources_and_db(
            ctx,
            company=company_clean,
            ats_norm=ats_norm,
            slug_raw=slug_raw,
            region_norm=region_norm,
            enabled=bool(body.enabled),
            pinned=bool(body.pinned),
        )

    @router.post("/api/boards/from-url")
    def create_board_from_url_endpoint(body: BoardFromUrlRequest) -> dict[str, Any]:
        raw_url = (body.url or "").strip()
        if not raw_url:
            raise HTTPException(
                status_code=422,
                detail="Please paste a company careers page URL.",
            )
        candidate_url = raw_url if "://" in raw_url else f"https://{raw_url}"
        extracted = ats_classifier.extract_ats_board(candidate_url)
        if extracted is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "That URL doesn't look like a supported careers board. "
                    "Try a Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, "
                    "Recruitee, Rippling, Pinpoint, Breezy, Personio, or Teamtailor URL."
                ),
            )

        ats_norm = extracted["ats_type"].strip().lower()
        slug_raw = extracted["slug"].strip()
        region_norm = (extracted.get("region") or "global").strip().lower() or "global"
        company_clean = (body.company or "").strip() or _derive_company_from_slug(
            ats_norm, slug_raw
        )
        return _save_board_to_sources_and_db(
            ctx,
            company=company_clean,
            ats_norm=ats_norm,
            slug_raw=slug_raw,
            region_norm=region_norm,
            enabled=bool(body.enabled),
            pinned=bool(body.pinned),
        )

    @router.post("/api/boards/unblock")
    def unblock_board_endpoint(body: BoardUnblockRequest) -> dict[str, Any]:
        ats_norm = (body.ats or "").strip().lower()
        slug_raw = (body.slug or "").strip()
        if not ats_norm or not slug_raw:
            raise HTTPException(status_code=422, detail="ats and slug must be non-empty.")
        slug_norm = db._normalize_board_slug(slug_raw, ats_type=ats_norm)
        reg_norm = (body.region or "").strip().lower() if body.region and body.region.strip() else None

        sources_data = ctx.load_sources_or_default()
        blocked_list = list(sources_data.get("blocked_boards") or [])
        filtered_blocked: list[dict[str, Any]] = []
        for item in blocked_list:
            b_ats = str(item.get("ats") or "").strip().lower()
            b_slug = db._normalize_board_slug(item.get("slug") or "", ats_type=b_ats)
            b_reg = str(item.get("region") or "").strip().lower() or None
            if b_ats == ats_norm and b_slug == slug_norm:
                if reg_norm is None or b_reg is None or b_reg == reg_norm:
                    continue
            filtered_blocked.append(item)
        sources_data["blocked_boards"] = filtered_blocked

        try:
            validated = config_loader.validate_sources_data(
                sources_data,
                str(ctx.resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        return {
            "unblocked": True,
            "ats": ats_norm,
            "slug": slug_norm,
            "region": reg_norm,
            "blocked_boards": validated.get("blocked_boards") or [],
        }

    @router.post("/api/boards/{board_id}/toggle")
    def toggle_board(
        board_id: int,
        body: Optional[BoardToggleRequest] = Body(default=None),
    ) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        if body is not None and body.enabled is not None:
            target_enabled = bool(body.enabled)
        else:
            target_enabled = not bool(existing["enabled"])

        ok = db.set_board_enabled(board_id, target_enabled, db_path=ctx.db_path)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        if existing.get("source") == "manual" and ctx.resolved_sources_cfg.is_file():
            sources_data = config_loader.load_sources(ctx.resolved_sources_cfg)
            ex_ats = str(existing.get("ats_type") or "").strip().lower()
            ex_slug = str(existing.get("slug") or "").strip().lower()
            ex_reg = str(existing.get("region") or "global").strip().lower()
            changed = False
            for entry in sources_data.get("ats_boards") or []:
                e_ats = str(entry.get("ats") or "").strip().lower()
                e_slug = db._normalize_board_slug(entry.get("slug") or "", ats_type=e_ats)
                e_reg = str(entry.get("region") or "global").strip().lower()
                if e_ats == ex_ats and e_slug == ex_slug and e_reg == ex_reg:
                    entry["enabled"] = target_enabled
                    changed = True
            if changed:
                validated = config_loader.validate_sources_data(
                    sources_data,
                    str(ctx.resolved_sources_cfg),
                )
                resume_bank._atomic_write_text(
                    ctx.resolved_sources_cfg,
                    yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
                )

        refreshed = db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path)
        updated = next((b for b in refreshed if int(b["id"]) == board_id), None)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")
        return updated

    @router.delete("/api/boards/{board_id}")
    def delete_board_endpoint(board_id: int) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        if existing.get("source") == "manual" and ctx.resolved_sources_cfg.is_file():
            sources_data = config_loader.load_sources(ctx.resolved_sources_cfg)
            ex_ats = str(existing.get("ats_type") or "").strip().lower()
            ex_slug = str(existing.get("slug") or "").strip().lower()
            ex_reg = str(existing.get("region") or "global").strip().lower()
            sources_data["ats_boards"] = [
                entry
                for entry in (sources_data.get("ats_boards") or [])
                if not (
                    str(entry.get("ats") or "").strip().lower() == ex_ats
                    and db._normalize_board_slug(entry.get("slug") or "", ats_type=ex_ats) == ex_slug
                    and str(entry.get("region") or "global").strip().lower() == ex_reg
                )
            ]
            validated = config_loader.validate_sources_data(
                sources_data,
                str(ctx.resolved_sources_cfg),
            )
            resume_bank._atomic_write_text(
                ctx.resolved_sources_cfg,
                yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
            )

        db.delete_board(board_id, db_path=ctx.db_path)
        return {"deleted": True, "id": board_id}

    @router.post("/api/boards/{board_id}/block")
    def block_board_endpoint(board_id: int) -> dict[str, Any]:
        boards = db.fetch_all_boards(include_disabled=True, db_path=ctx.db_path)
        existing = next((b for b in boards if int(b["id"]) == board_id), None)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Board {board_id} not found.")

        ex_ats = str(existing.get("ats_type") or "").strip().lower()
        ex_slug = str(existing.get("slug") or "").strip().lower()
        ex_reg = str(existing.get("region") or "global").strip().lower()

        sources_data = ctx.load_sources_or_default()
        sources_data["ats_boards"] = [
            entry
            for entry in (sources_data.get("ats_boards") or [])
            if not (
                str(entry.get("ats") or "").strip().lower() == ex_ats
                and db._normalize_board_slug(entry.get("slug") or "", ats_type=ex_ats) == ex_slug
                and str(entry.get("region") or "global").strip().lower() == ex_reg
            )
        ]
        blocked_list = list(sources_data.get("blocked_boards") or [])
        already_blocked = any(
            str(b.get("ats") or "").strip().lower() == ex_ats
            and db._normalize_board_slug(b.get("slug") or "", ats_type=ex_ats) == ex_slug
            and (str(b.get("region") or "").strip().lower() or ex_reg) == ex_reg
            for b in blocked_list
        )
        if not already_blocked:
            blocked_list.append(
                {
                    "ats": ex_ats,
                    "slug": ex_slug,
                    "region": ex_reg,
                }
            )
        sources_data["blocked_boards"] = blocked_list

        try:
            validated = config_loader.validate_sources_data(
                sources_data,
                str(ctx.resolved_sources_cfg),
            )
        except config_loader.ConfigValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ctx.resolved_sources_cfg.parent.mkdir(parents=True, exist_ok=True)
        resume_bank._atomic_write_text(
            ctx.resolved_sources_cfg,
            yaml.safe_dump(validated, sort_keys=False, allow_unicode=True),
        )
        db.reconcile_manual_boards(
            validated.get("ats_boards") or [],
            blocked_boards=validated.get("blocked_boards") or [],
            db_path=ctx.db_path,
        )
        return {
            "blocked": True,
            "id": board_id,
            "ats": ex_ats,
            "slug": ex_slug,
            "region": ex_reg,
        }

    return router
