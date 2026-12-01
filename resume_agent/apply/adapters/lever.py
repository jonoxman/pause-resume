from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from resume_agent.apply.adapters.base import BaseATSAdapter, PrefillReport
from resume_agent.apply.browser import upload_resume


def _resolve_lever_apply_url(raw_url: str) -> str:
    """Appends /apply to hosted Lever posting URLs when not already targeting /apply."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/")
    if (host == "lever.co" or host.endswith(".lever.co")) and not path.endswith("/apply"):
        new_path = f"{path}/apply"
        return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))
    return url


class LeverAdapter(BaseATSAdapter):
    """
    Adapter for Lever job applications. Uploads resume FIRST so Lever's auto-parser
    finishes, then fills/overwrites canonical profile.yaml fields. Never clicks Submit.
    """

    ats_name = "lever"

    def prefill(
        self,
        job: dict[str, Any],
        pdf_path: Path,
        page: Any = None,
        *,
        target_frame: Any = None,
    ) -> PrefillReport:
        job_id = int(job.get("id") or 0)
        ats_type = str(job.get("ats_type") or "lever")
        url = _resolve_lever_apply_url(self._resolve_target_url(job))
        report = PrefillReport(job_db_id=job_id, ats_type=ats_type, url=url)

        if page is None or not url:
            report.page_status = "error"
            report.error_message = "Missing browser page or target URL for LeverAdapter."
            return report

        try:
            target = target_frame if target_frame is not None else page
            if target_frame is None:
                page.goto(url, wait_until="domcontentloaded")
                try:
                    page.wait_for_selector("form, input[name='resume'], input, textarea", timeout=5000)
                except Exception:
                    pass
            else:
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

            # 1. Upload resume FIRST so Lever's parser runs before we fill canonical values
            resume_input = self._find_resume_file_input(
                target,
                preferred_selectors=(
                    "input[name='resume'][type='file']",
                    "input#resume-upload-input[type='file']",
                ),
            )
            if resume_input is not None:
                report.resume_uploaded = upload_resume(page, resume_input, pdf_path)

            if report.resume_uploaded:
                # Wait briefly for Lever's auto-parse indicator / settle delay
                wait_ms = int(self._pacing().get("lever_parse_wait_ms", 1800))
                try:
                    target.wait_for_selector(
                        ".resume-upload-success, .resume-upload-failure, .filename",
                        timeout=min(max(wait_ms, 200), 3000),
                    )
                except Exception:
                    pass
                if wait_ms > 0:
                    time.sleep(wait_ms / 1000.0)

            # 2. Fill / overwrite canonical fields & custom .application-question cards
            self._fill_extracted_controls(page, target, job, report)
            self._auto_draft_and_inject(page, target, job, report)
            report.page_status = "ready"
            return report
        except Exception as exc:
            report.page_status = "error"
            report.error_message = str(exc)
            report.screenshot_path = self._screenshot_on_error(page, job_id, tag="lever_error")
            return report
