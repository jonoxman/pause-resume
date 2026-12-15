"""FastAPI router for AI-powered auto-population of Filters and Sources."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from resume_agent.core.llm_client import LLMClientError
from resume_agent.ops import ai_autopopulate
from resume_agent.ops.dashboard_context import DashboardContext


class FiltersAiPopulateRequest(BaseModel):
    target_role_summary: str = ""
    preset_name: Optional[str] = None
    current_filters: Optional[dict[str, Any]] = None


class SourcesAiPopulateRequest(BaseModel):
    preset_name: Optional[str] = None


def create_ai_populate_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/filters/ai-populate and /api/sources/ai-populate."""
    router = APIRouter()

    @router.post("/api/filters/ai-populate")
    def ai_populate_filters_endpoint(body: Optional[FiltersAiPopulateRequest] = None) -> dict[str, Any]:
        req = body or FiltersAiPopulateRequest()
        try:
            populated = ai_autopopulate.populate_filters_with_ai(
                ctx,
                target_role_summary=req.target_role_summary,
                current_filters=req.current_filters,
                llm_client=ctx.llm_client,
            )
        except (LLMClientError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "filters": populated}

    @router.post("/api/sources/ai-populate")
    def ai_populate_sources_endpoint(body: Optional[SourcesAiPopulateRequest] = None) -> dict[str, Any]:
        del body
        try:
            populated = ai_autopopulate.populate_sources_with_ai(
                ctx,
                llm_client=ctx.llm_client,
            )
        except (LLMClientError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, **populated}

    return router
