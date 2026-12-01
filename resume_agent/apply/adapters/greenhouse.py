from __future__ import annotations

from pathlib import Path
from typing import Any

from resume_agent.apply.adapters.base import BaseATSAdapter, PrefillReport
from resume_agent.apply.browser import upload_resume


class GreenhouseAdapter(BaseATSAdapter):
    """
    Adapter for classic boards.greenhouse.io, modern React job-boards.greenhouse.io,
    and embedded Greenhouse application iframes. Never clicks Submit.
    """

    ats_name = "greenhouse"

    def _resolve_form_target(self, page: Any) -> Any:
        """Returns an embedded Greenhouse frame if present, otherwise the main page."""
        try:
            for frame in page.frames:
                if frame == page.main_frame:
                    continue
                frame_url = (frame.url or "").lower()
                if "greenhouse" in frame_url or "grnhse" in frame_url:
                    return frame
        except Exception:
            pass
        # Also check iframe elements whose src/id indicates Greenhouse (e.g. local test embed)
        try:
            iframes = page.locator("iframe[src*='greenhouse'], iframe#grnhse_iframe")
            if iframes.count() > 0:
                content_frame = iframes.first.content_frame()
                if content_frame is not None:
                    return content_frame
        except Exception:
            pass
        return page

    def prefill(
        self,
        job: dict[str, Any],
        pdf_path: Path,
        page: Any = None,
        *,
        target_frame: Any = None,
    ) -> PrefillReport:
        job_id = int(job.get("id") or 0)
        ats_type = str(job.get("ats_type") or "greenhouse")
        url = self._resolve_target_url(job)
        report = PrefillReport(job_db_id=job_id, ats_type=ats_type, url=url)

        if page is None or not url:
            report.page_status = "error"
            report.error_message = "Missing browser page or target URL for GreenhouseAdapter."
            return report

        try:
            if target_frame is None:
                page.goto(url, wait_until="domcontentloaded")
                try:
                    page.wait_for_selector("form, input, textarea, iframe", timeout=5000)
                except Exception:
                    pass
                target = self._resolve_form_target(page)
            else:
                target = target_frame

            if target is not page:
                try:
                    target.wait_for_selector("form, input, textarea", timeout=5000)
                except Exception:
                    pass

            signals = self._inspect_signals(page, target)
            report.knockout_warnings = signals["knockout_warnings"]
            if signals["is_closed"]:
                report.page_status = "closed"
                return report

            blocker = self._detect_blocker(target)
            if blocker:
                report.page_status = blocker
                return report

            resume_input = self._find_resume_file_input(
                target,
                preferred_selectors=(
                    "input#resume[type='file']",
                    "input[name='resume'][type='file']",
                    "input[data-field='resume'][type='file']",
                ),
            )
            if resume_input is not None:
                report.resume_uploaded = upload_resume(page, resume_input, pdf_path)

            self._fill_extracted_controls(page, target, job, report)
            self._auto_draft_and_inject(page, target, job, report)
            report.page_status = "ready"
            return report
        except Exception as exc:
            report.page_status = "error"
            report.error_message = str(exc)
            report.screenshot_path = self._screenshot_on_error(page, job_id, tag="greenhouse_error")
            return report
