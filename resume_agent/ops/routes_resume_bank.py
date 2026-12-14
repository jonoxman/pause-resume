"""FastAPI router for Resume Bank CRUD, LaTeX import, and PDF preview endpoints."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response

from resume_agent.core import resume_bank
from resume_agent.ops.dashboard_context import DashboardContext
from resume_agent.ops.dashboard_schemas import (
    ResumeBankAllUpdateRequest,
    ResumeBankConfigUpdateRequest,
    ResumeBankEducationUpdateRequest,
    ResumeBankExperienceUpdateRequest,
    ResumeBankImportTexRequest,
    ResumeBankPreviewRequest,
    ResumeBankProjectRequest,
    ResumeBankPublicationsUpdateRequest,
    ResumeBankSkillsUpdateRequest,
    ResumeBankTemplateUpdateRequest,
)
from resume_agent.tailoring import build_resume


def _compile_preview_pdf(
    tex_source: str,
    *,
    pdflatex_exe: Optional[str] = None,
) -> tuple[bytes, int, Optional[float]]:
    """
    Compiles `tex_source` in a temporary directory using `pdflatex -no-shell-escape`
    with `cwd=tmp_dir` and a bare relative filename (Windows 8.3 short-path safe),
    cleans LaTeX auxiliary files, and returns `(pdf_bytes, pages, fill_ratio)`.
    """
    exe = pdflatex_exe if pdflatex_exe is not None else build_resume.find_pdflatex()
    if exe is None:
        raise HTTPException(
            status_code=422,
            detail="LATEX_ERROR: pdflatex executable not found in PATH or MiKTeX install paths.",
        )

    probe_source = build_resume._inject_fill_measurement(tex_source)
    with tempfile.TemporaryDirectory(prefix="rb_preview_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        work_tex = tmp_dir / "preview.tex"
        work_pdf = tmp_dir / "preview.pdf"
        work_log = tmp_dir / "preview.log"
        work_tex.write_text(probe_source, encoding="utf-8")

        cmd = [
            exe,
            "-no-shell-escape",
            "-interaction=nonstopmode",
            "-halt-on-error",
            work_tex.name,
        ]

        def _invoke() -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(
                cmd,
                cwd=str(tmp_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=build_resume.PDFLATEX_TIMEOUT_SECONDS,
                shell=False,
            )

        try:
            try:
                proc = _invoke()
            except FileNotFoundError as exc:
                raise HTTPException(
                    status_code=422,
                    detail="LATEX_ERROR: pdflatex executable not found in PATH.",
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: pdflatex timed out after {build_resume.PDFLATEX_TIMEOUT_SECONDS}s.",
                ) from exc

            stdout_raw = (
                proc.stdout
                if isinstance(proc.stdout, (bytes, bytearray))
                else (proc.stdout or "").encode("utf-8", errors="replace")
            )
            stderr_raw = (
                proc.stderr
                if isinstance(proc.stderr, (bytes, bytearray))
                else (proc.stderr or "").encode("utf-8", errors="replace")
            )
            stdout_text = stdout_raw.decode("utf-8", errors="replace")
            stderr_text = stderr_raw.decode("utf-8", errors="replace")
            log_text = work_log.read_text(encoding="utf-8", errors="replace") if work_log.exists() else ""

            if build_resume._PDFLATEX_RERUN_RE.search(log_text):
                try:
                    proc = _invoke()
                    stdout_raw = (
                        proc.stdout
                        if isinstance(proc.stdout, (bytes, bytearray))
                        else (proc.stdout or "").encode("utf-8", errors="replace")
                    )
                    stderr_raw = (
                        proc.stderr
                        if isinstance(proc.stderr, (bytes, bytearray))
                        else (proc.stderr or "").encode("utf-8", errors="replace")
                    )
                    stdout_text = stdout_raw.decode("utf-8", errors="replace")
                    stderr_text = stderr_raw.decode("utf-8", errors="replace")
                    log_text = (
                        work_log.read_text(encoding="utf-8", errors="replace")
                        if work_log.exists()
                        else ""
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired):
                    pass

            if not work_log.exists() and not work_pdf.exists():
                snippet = build_resume._extract_latex_error_snippet(
                    "", stdout_text, stderr_text, proc.returncode
                )
                detail_msg = f" ({snippet[:200]})" if snippet else ""
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: pdflatex produced no log file{detail_msg}",
                )

            if proc.returncode != 0 or not work_pdf.exists():
                snippet = build_resume._extract_latex_error_snippet(
                    log_text, stdout_text, stderr_text, proc.returncode
                )
                raise HTTPException(
                    status_code=422,
                    detail=f"LATEX_ERROR: {snippet}",
                )

            pdf_bytes = work_pdf.read_bytes()
            pages = build_resume.count_pdf_pages(log_text, stdout_text, pdf_bytes)
            last_page_fill = build_resume._parse_fill_ratio(log_text, stdout_text)
            fill_ratio = build_resume.compute_total_fill_ratio(pages, last_page_fill)
            return pdf_bytes, pages, fill_ratio
        finally:
            build_resume.cleanup_latex_artifacts(tmp_dir, stem="preview")


def create_resume_bank_router(ctx: DashboardContext) -> APIRouter:
    """Builds the APIRouter for /api/resume-bank/* endpoints."""
    router = APIRouter()

    def _finish_bank_mutation(bank: resume_bank.ResumeBank, note: str) -> tuple[dict[str, Any], dict[str, Any]]:
        ctx.sync_profile_from_resume_bank(bank)
        notify_info = ctx.notify_profile_outdated(note)
        layout_check = ctx.run_and_sync_layout_check()
        return notify_info, layout_check

    @router.get("/api/resume-bank")
    def get_resume_bank_endpoint() -> dict[str, Any]:
        latex_warnings: list[str] = []
        try:
            bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=True)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            try:
                bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=False)
                latex_warnings.append(str(exc))
            except FileNotFoundError as fnf:
                raise HTTPException(status_code=404, detail=str(fnf)) from fnf
            except resume_bank.ResumeBankValidationError as inner:
                raise HTTPException(status_code=422, detail=str(inner)) from inner
        payload = resume_bank.serialize_bank_to_dict(bank)
        payload["latex_warnings"] = latex_warnings
        payload["layout_check"] = ctx.run_and_sync_layout_check()
        return payload

    @router.put("/api/resume-bank/all")
    def update_resume_bank_all(body: ResumeBankAllUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_all_resume_bank(
                ctx.resolved_bank_dir,
                bank_payload=body.bank,
                experiences_payload=body.experiences,
                educations_payload=body.educations,
                publications_payload=body.publications,
                skills_payload=body.skills,
                projects_payload=body.projects,
                template_payload=body.template,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        profile_synced = ctx.sync_profile_from_resume_bank(bank)
        notify_info = ctx.notify_profile_outdated("Resume bank updated via dashboard")
        layout_check = ctx.run_and_sync_layout_check()
        return {
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
            "profile_synced": profile_synced,
        }

    @router.put("/api/resume-bank/bank")
    def update_resume_bank_config(body: ResumeBankConfigUpdateRequest) -> dict[str, Any]:
        try:
            payload = body.model_dump()
            if payload.get("pinned_sections") is None:
                payload.pop("pinned_sections", None)
            elif isinstance(payload.get("pinned_sections"), dict):
                payload["pinned_sections"] = [
                    str(k) for k, v in payload["pinned_sections"].items() if v
                ]
            bank = resume_bank.save_bank_yaml(ctx.resolved_bank_dir, payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank config (bank.yaml) updated via dashboard"
        )
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @router.post("/api/resume-bank/restore-defaults")
    def restore_resume_bank_defaults() -> dict[str, Any]:
        try:
            existing = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=True)
            defaults = resume_bank.get_default_header_settings()
            payload = {
                "schema_version": existing.schema_version,
                "text_format": existing.text_format,
                "header": {
                    "full_name": existing.header.full_name,
                    "contact_items": list(existing.header.contact_items),
                    "links": [{"label": ln.label, "url": ln.url} for ln in existing.header.links],
                },
                "section_order": defaults["section_order"],
                "pinned_sections": defaults["pinned_sections"],
                "section_titles": dict(existing.section_titles),
                "selection_limits": defaults["selection_limits"],
            }
            bank = resume_bank.save_bank_yaml(ctx.resolved_bank_dir, payload)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank header settings restored to defaults"
        )
        serialized = resume_bank.serialize_bank_to_dict(bank)
        return {
            "ok": True,
            "pinned_sections": list(bank.pinned_sections),
            "selection_limits": serialized["bank"]["selection_limits"],
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @router.put("/api/resume-bank/experience")
    def update_resume_bank_experience(body: ResumeBankExperienceUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_experience_yaml(ctx.resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank experience.yaml updated via dashboard"
        )
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @router.put("/api/resume-bank/education")
    def update_resume_bank_education(body: ResumeBankEducationUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_education_yaml(ctx.resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank education.yaml updated via dashboard"
        )
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @router.put("/api/resume-bank/skills")
    def update_resume_bank_skills(body: ResumeBankSkillsUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_skills_yaml(ctx.resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank skills.yaml updated via dashboard"
        )
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @router.put("/api/resume-bank/publications")
    def update_resume_bank_publications(body: ResumeBankPublicationsUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_publications_yaml(ctx.resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank publications.yaml updated via dashboard"
        )
        return {**resume_bank.serialize_bank_to_dict(bank), **notify_info, "layout_check": layout_check}

    @router.post("/api/resume-bank/projects")
    def create_resume_bank_project(body: ResumeBankProjectRequest) -> dict[str, Any]:
        try:
            bank, created_path = resume_bank.create_project_yaml(ctx.resolved_bank_dir, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, f"Resume bank project '{created_path.name}' created via dashboard"
        )
        serialized = resume_bank.serialize_bank_to_dict(bank)
        created_proj = next(
            (p for p in serialized["projects"] if p["filename"] == created_path.name),
            None,
        )
        return {
            "project": created_proj,
            "filename": created_path.name,
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @router.put("/api/resume-bank/projects/{project_id:path}")
    def update_resume_bank_project(project_id: str, body: ResumeBankProjectRequest) -> dict[str, Any]:
        try:
            bank, updated_path = resume_bank.update_project_yaml(
                ctx.resolved_bank_dir,
                project_id,
                body.model_dump(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, f"Resume bank project '{updated_path.name}' updated via dashboard"
        )
        serialized = resume_bank.serialize_bank_to_dict(bank)
        updated_proj = next(
            (p for p in serialized["projects"] if p["filename"] == updated_path.name),
            None,
        )
        return {
            "project": updated_proj,
            "filename": updated_path.name,
            **serialized,
            **notify_info,
            "layout_check": layout_check,
        }

    @router.delete("/api/resume-bank/projects/{project_id:path}")
    def delete_resume_bank_project(project_id: str) -> dict[str, Any]:
        try:
            bank = resume_bank.delete_project_yaml(ctx.resolved_bank_dir, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, f"Resume bank project '{project_id}' deleted via dashboard"
        )
        return {
            "deleted": True,
            "id": project_id,
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
        }

    @router.get("/api/resume-bank/template")
    def get_resume_bank_template() -> dict[str, Any]:
        user_tpl = ctx.resolved_bank_dir / "template.tex"
        is_custom = user_tpl.is_file()
        active_path = user_tpl if is_custom else resume_bank.DEFAULT_TEMPLATE_PATH
        if not active_path.is_file():
            raise HTTPException(status_code=404, detail=f"Template file not found: {active_path}")
        default_content = (
            resume_bank.DEFAULT_TEMPLATE_PATH.read_text(encoding="utf-8")
            if resume_bank.DEFAULT_TEMPLATE_PATH.is_file()
            else ""
        )
        return {
            "is_custom": is_custom,
            "content": active_path.read_text(encoding="utf-8"),
            "default_content": default_content,
        }

    @router.put("/api/resume-bank/template")
    def update_resume_bank_template(body: ResumeBankTemplateUpdateRequest) -> dict[str, Any]:
        try:
            bank = resume_bank.save_template_tex(ctx.resolved_bank_dir, body.content)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank custom template.tex updated via dashboard"
        )
        return {
            "is_custom": True,
            "content": bank.template_path.read_text(encoding="utf-8"),
            **notify_info,
            "layout_check": layout_check,
        }

    @router.delete("/api/resume-bank/template")
    def delete_resume_bank_template() -> dict[str, Any]:
        try:
            bank = resume_bank.reset_template_tex(ctx.resolved_bank_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank template reset to default via dashboard"
        )
        return {
            "is_custom": False,
            "content": bank.template_path.read_text(encoding="utf-8"),
            **notify_info,
            "layout_check": layout_check,
        }

    @router.post("/api/resume-bank/import-tex")
    def import_resume_bank_tex(body: ResumeBankImportTexRequest) -> dict[str, Any]:
        tex_raw = (body.tex_content or "").strip()
        if not tex_raw:
            raise HTTPException(status_code=422, detail="tex_content must be non-empty.")

        from resume_agent.core.llm_client import LLMClientError
        from resume_agent.ops import import_resume

        with tempfile.TemporaryDirectory(prefix="rb_import_") as tmp_str:
            tmp_root = Path(tmp_str)
            src_tex = tmp_root / "import_resume.tex"
            src_tex.write_text(body.tex_content, encoding="utf-8")
            staged_bank = tmp_root / "staged_bank"
            try:
                summary = import_resume.import_tex_to_resume_bank(
                    src_tex,
                    staged_bank,
                    smart=bool(body.smart_import),
                    force=True,
                    llm_client=ctx.llm_client,
                )
                tpl_text = (staged_bank / "template.tex").read_text(encoding="utf-8")
                resume_bank.validate_template_tex(tpl_text)
            except (
                resume_bank.ResumeBankValidationError,
                LLMClientError,
                ValueError,
                json.JSONDecodeError,
                FileNotFoundError,
                FileExistsError,
            ) as exc:
                raise HTTPException(status_code=422, detail=f"LaTeX import failed: {exc}") from exc

            ctx.resolved_bank_dir.mkdir(parents=True, exist_ok=True)
            projects_dir = (ctx.resolved_bank_dir / "projects").resolve()
            projects_dir.mkdir(parents=True, exist_ok=True)

            for fname in ("bank.yaml", "experience.yaml", "education.yaml", "skills.yaml", "template.tex"):
                resume_bank._atomic_write_text(
                    ctx.resolved_bank_dir / fname,
                    (staged_bank / fname).read_text(encoding="utf-8"),
                )

            staged_projects = staged_bank / "projects"
            new_project_names: set[str] = set()
            for pfile in sorted(staged_projects.glob("*.yaml")) + sorted(staged_projects.glob("*.yml")):
                new_project_names.add(pfile.name)
                resume_bank._atomic_write_text(
                    projects_dir / pfile.name,
                    pfile.read_text(encoding="utf-8"),
                )

            for old_p in list(projects_dir.glob("*.yaml")) + list(projects_dir.glob("*.yml")):
                if old_p.name not in new_project_names:
                    old_p.unlink()

        bank = resume_bank.load_resume_bank(ctx.resolved_bank_dir, validate_latex=True)
        notify_info, layout_check = _finish_bank_mutation(
            bank, "Resume bank imported from pasted .tex via dashboard"
        )
        return {
            "import_summary": summary,
            **resume_bank.serialize_bank_to_dict(bank),
            **notify_info,
            "layout_check": layout_check,
        }

    @router.post("/api/resume-bank/preview")
    def preview_resume_bank(
        body: Optional[ResumeBankPreviewRequest] = Body(default=None),
    ) -> Response:
        req = body if body is not None else ResumeBankPreviewRequest()
        mode = (req.mode or "default").strip().lower()
        if mode not in ("default", "all"):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid preview mode '{mode}'. Allowed: ['default', 'all'].",
            )

        effective_max_pages = ctx.resolve_effective_max_pages() if mode == "default" else None
        try:
            pdf_bytes, pages, fill_ratio = resume_bank.compile_staged_bank_preview(
                ctx.resolved_bank_dir,
                compile_fn=lambda tex_source: _compile_preview_pdf(
                    tex_source,
                    pdflatex_exe=ctx.pdflatex_exe,
                ),
                bank_payload=req.bank,
                experience_payload=req.experiences,
                education_payload=req.educations,
                skills_payload=req.skills,
                publications_payload=req.publications,
                project_payload=req.project,
                project_target_id=req.project_target_id,
                template_tex=req.template_tex,
                mode=mode,
                max_pages=effective_max_pages,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except resume_bank.ResumeBankValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        headers = {
            "Content-Disposition": 'inline; filename="resume_preview.pdf"',
            "X-Resume-Preview-Pages": str(pages),
            "X-Resume-Preview-Mode": mode,
        }
        if fill_ratio is not None:
            headers["X-Resume-Preview-Fill-Ratio"] = str(fill_ratio)
        return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)

    return router
