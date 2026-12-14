"""FastAPI router for Answer Pool CRUD endpoints (with thin deprecated /api/answer-vault alias)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

from resume_agent.core import db
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import AnswerPoolCreateRequest, AnswerPoolUpdateRequest

_SENTINEL_ANSWERS = frozenset({"FILL_ME", "PAUSE_FOR_HUMAN"})


def create_answer_pool_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/answer-pool (and deprecated /api/answer-vault alias)."""
    router = APIRouter()

    @router.get("/api/answer-pool")
    @router.get(
        "/api/answer-vault",
        deprecated=True,
        summary="Deprecated alias for GET /api/answer-pool",
    )
    def list_answer_pool_entries(
        q: Optional[str] = None,
        search: Optional[str] = None,
        tag: Optional[str] = None,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        """Lists Answer Pool entries. `/api/answer-vault` is a thin deprecated alias."""
        effective_search = (
            q.strip()
            if q and q.strip()
            else (search.strip() if search and search.strip() else None)
        )
        clean_tag = tag.strip() if tag and tag.strip() else None
        if clean_tag is not None and clean_tag not in db.ALLOWED_POOL_TAGS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid tag '{tag}'. Allowed: {list(db.ALLOWED_POOL_TAGS)}.",
            )
        try:
            items = db.list_answer_pool(
                search=effective_search,
                tag=clean_tag,
                limit=limit,
                db_path=ctx.db_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        counts = db.get_answer_pool_counts(db_path=ctx.db_path)
        return {"items": items, "total": len(items), "counts": counts}

    @router.post("/api/answer-pool")
    @router.post(
        "/api/answer-vault",
        deprecated=True,
        summary="Deprecated alias for POST /api/answer-pool",
    )
    def create_answer_pool_entry(body: AnswerPoolCreateRequest) -> dict[str, Any]:
        """Creates or upserts an Answer Pool entry. `/api/answer-vault` is a thin deprecated alias."""
        clean_q = (body.question_text or "").strip()
        clean_ans = (body.answer_text or "").strip()
        if not clean_q or not db.normalize_question_text(clean_q):
            raise HTTPException(
                status_code=422,
                detail="question_text must be a non-empty string.",
            )
        if not clean_ans or clean_ans in _SENTINEL_ANSWERS:
            raise HTTPException(
                status_code=422,
                detail="answer_text must be a non-empty, non-sentinel string.",
            )
        clean_tag = (body.tag or "").strip()
        if clean_tag not in db.ALLOWED_POOL_TAGS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid tag '{body.tag}'. Allowed: {list(db.ALLOWED_POOL_TAGS)}.",
            )
        try:
            return db.upsert_pool_answer(
                body.question_text,
                body.answer_text,
                tag=clean_tag,
                db_path=ctx.db_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/api/answer-pool/{answer_id}")
    @router.put(
        "/api/answer-vault/{answer_id}",
        deprecated=True,
        summary="Deprecated alias for PUT /api/answer-pool/{answer_id}",
    )
    def update_answer_pool_entry(answer_id: int, body: AnswerPoolUpdateRequest) -> dict[str, Any]:
        """Updates an Answer Pool entry. `/api/answer-vault` is a thin deprecated alias."""
        clean_ans = (body.answer_text or "").strip()
        if not clean_ans or clean_ans in _SENTINEL_ANSWERS:
            raise HTTPException(
                status_code=422,
                detail="answer_text must be a non-empty, non-sentinel string.",
            )
        clean_q: Optional[str] = None
        if body.question_text is not None:
            clean_q = body.question_text.strip()
            if not clean_q or not db.normalize_question_text(clean_q):
                raise HTTPException(
                    status_code=422,
                    detail="question_text must be a non-empty string.",
                )
        try:
            return db.update_pool_answer(
                answer_id,
                clean_ans,
                question_text=clean_q,
                tag="Human",
                db_path=ctx.db_path,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/answer-pool/{answer_id}")
    @router.delete(
        "/api/answer-vault/{answer_id}",
        deprecated=True,
        summary="Deprecated alias for DELETE /api/answer-pool/{answer_id}",
    )
    def delete_answer_pool_entry(answer_id: int) -> dict[str, Any]:
        """Deletes an Answer Pool entry. `/api/answer-vault` is a thin deprecated alias."""
        deleted = db.delete_pool_answer(answer_id, db_path=ctx.db_path)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Answer {answer_id} not found.")
        return {"deleted": True, "id": answer_id}

    return router
