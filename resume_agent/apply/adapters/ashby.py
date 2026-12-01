from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from resume_agent.apply.adapters.base import BaseATSAdapter, PrefillReport
from resume_agent.apply.browser import upload_resume


def _resolve_ashby_application_url(raw_url: str) -> str:
    """Appends /application to hosted Ashby job overview URLs when needed."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/")
    if (host == "ashbyhq.com" or host.endswith(".ashbyhq.com")) and not path.endswith(
        "/application"
    ):
        new_path = f"{path}/application"
        return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))
    return url


class AshbyAdapter(BaseATSAdapter):
    """
    Adapter for Ashby job applications. Handles overview->application tab transitions,
    _systemfield_* inputs, and dynamic Yes/No button groups. Never clicks Submit.
    """

    ats_name = "ashby"

    def _ensure_application_tab(self, page: Any) -> None:
        """Clicks the 'Apply for this Job' overview button/tab if the form is not yet visible."""
        try:
            has_form_inputs = page.locator(
                "input[name='_systemfield_name'], input[name='_systemfield_email'], input[type='file']"
            ).count()
            if has_form_inputs > 0 and page.locator(
                "input[name='_systemfield_name'], input[name='_systemfield_email'], input[type='file']"
            ).first.is_visible():
                return
        except Exception:
            pass

        for selector in (
            "button:has-text('Apply for this Job')",
            "a:has-text('Apply for this Job')",
            "[role='tab']:has-text('Application')",
            "button:has-text('Apply Now')",
        ):
            try:
                btn = page.locator(selector)
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click()
                    page.wait_for_selector("form, input, textarea", timeout=5000)
                    return
            except Exception:
                continue

    def prefill(
        self,
        job: dict[str, Any],
        pdf_path: Path,
        page: Any = None,
        *,
        target_frame: Any = None,
    ) -> PrefillReport:
        job_id = int(job.get("id") or 0)
        ats_type = str(job.get("ats_type") or "ashby")
        url = _resolve_ashby_application_url(self._resolve_target_url(job))
        report = PrefillReport(job_db_id=job_id, ats_type=ats_type, url=url)

        if page is None or not url:
            report.page_status = "error"
            report.error_message = "Missing browser page or target URL for AshbyAdapter."
            return report

        try:
            target = target_frame if target_frame is not None else page
            if target_frame is None:
                page.goto(url, wait_until="domcontentloaded")
                try:
                    page.wait_for_selector("form, input, button", timeout=5000)
                except Exception:
                    pass
            else:
                try:
                    target.wait_for_selector("form, input, button", timeout=5000)
                except Exception:
                    pass

            signals = self._inspect_signals(page, target)
            report.knockout_warnings = signals["knockout_warnings"]
            if signals["is_closed"]:
                report.page_status = "closed"
                return report

            self._ensure_application_tab(target)

            blocker = self._detect_blocker(target)
            if blocker:
                report.page_status = blocker
                return report

            resume_input = self._find_resume_file_input(
                target,
                preferred_selectors=(
                    "input[name='_systemfield_resume'][type='file']",
                    "input#_systemfield_resume[type='file']",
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
            report.screenshot_path = self._screenshot_on_error(page, job_id, tag="ashby_error")
            return report
