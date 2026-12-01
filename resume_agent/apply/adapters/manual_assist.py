from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

from resume_agent.apply.adapters.base import BaseATSAdapter, PrefillReport, is_linkedin_job

_SENTINELS = frozenset({"", "FILL_ME", "PAUSE_FOR_HUMAN"})
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _copy_to_clipboard_win32(text: str) -> bool:
    """Writes Unicode text (UTF-16LE) directly to the Windows clipboard via user32/kernel32."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    raw = (text + "\x00").encode("utf-16-le")
    hglobal = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
    if not hglobal:
        return False

    ptr = kernel32.GlobalLock(hglobal)
    if not ptr:
        kernel32.GlobalFree(hglobal)
        return False
    try:
        ctypes.memmove(ptr, raw, len(raw))
    finally:
        kernel32.GlobalUnlock(hglobal)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hglobal)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(_CF_UNICODETEXT, hglobal):
            kernel32.GlobalFree(hglobal)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _copy_to_clipboard(text: str) -> bool:
    """Copies Unicode text to the Windows clipboard via Win32 API or UTF-16 clip.exe fallback."""
    if sys.platform == "win32" or os.name == "nt":
        try:
            if _copy_to_clipboard_win32(text):
                return True
        except Exception:
            pass
    try:
        subprocess.run(
            ["clip.exe"],
            input=text.encode("utf-16"),
            check=True,
            timeout=5,
        )
        return True
    except Exception:
        return False


def _format_cheat_sheet(profile: dict[str, Any]) -> list[str]:
    """Formats a compact copy-ready personal + links cheat sheet from profile.yaml."""
    personal = profile.get("personal", {}) or {}
    links = profile.get("links", {}) or {}
    lines = ["--- Candidate Quick Reference ---"]
    for key, label in (
        ("full_name", "Name"),
        ("email", "Email"),
        ("phone", "Phone"),
        ("city", "City"),
        ("province_state", "State/Province"),
        ("country", "Country"),
        ("postal_code", "Postal Code"),
    ):
        val = str(personal.get(key) or "").strip()
        if val and val not in _SENTINELS:
            lines.append(f"  {label}: {val}")
    for key, label in (
        ("linkedin", "LinkedIn"),
        ("github", "GitHub"),
        ("portfolio_url", "Portfolio"),
        ("portfolio", "Portfolio"),
    ):
        val = str(links.get(key) or "").strip()
        if val and val not in _SENTINELS:
            lines.append(f"  {label}: {val}")
    return lines


class ManualAssistAdapter(BaseATSAdapter):
    """
    Safe manual-assist fallback for Workday, iCIMS, Taleo, SmartRecruiters, custom,
    unknown, and all LinkedIn jobs. Never invokes Patchright.
    """

    ats_name = "manual_assist"

    def __init__(
        self,
        profile: dict[str, Any],
        apply_config: dict[str, Any],
        reusable_answer_lookup: Optional[Callable[[str], Optional[str]]] = None,
        *,
        open_browser: bool = True,
        prompt_fn: Optional[Callable[[str], str]] = None,
        print_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(profile, apply_config, reusable_answer_lookup=reusable_answer_lookup)
        self.open_browser = bool(open_browser)
        self.prompt_fn = prompt_fn
        self.print_fn = print_fn or print

    def prefill(self, job: dict[str, Any], pdf_path: Path, page: Any = None) -> PrefillReport:
        job_id = int(job.get("id") or 0)
        ats_type = str(job.get("ats_type") or "unknown")
        url = self._resolve_target_url(job)
        resolved_pdf = str(Path(pdf_path).resolve())

        if is_linkedin_job(job):
            copied = _copy_to_clipboard(resolved_pdf)
            self.print_fn(
                "[manual-assist] LinkedIn automation is disabled to protect your account."
            )
            self.print_fn(f"  URL: {url}")
            self.print_fn(
                f"  PDF: {resolved_pdf} "
                f"({'copied to clipboard' if copied else 'clipboard unavailable'})"
            )
            if self.prompt_fn is not None and url:
                ans = self.prompt_fn("Open this LinkedIn URL in your default browser? [y/N]: ")
                if str(ans or "").strip().lower() in ("y", "yes") and self.open_browser:
                    webbrowser.open(url)
            for line in _format_cheat_sheet(self.profile):
                self.print_fn(line)
            return PrefillReport(
                job_db_id=job_id,
                ats_type=ats_type,
                url=url,
                page_status="manual_assist",
                resume_uploaded=False,
            )

        if self.open_browser and url:
            webbrowser.open(url)

        copied = _copy_to_clipboard(resolved_pdf)
        self.print_fn(f"[manual-assist] Opened manual-assist instructions for ATS={ats_type}")
        self.print_fn(f"  URL: {url}")
        self.print_fn(
            f"  PDF: {resolved_pdf} "
            f"({'copied to clipboard' if copied else 'clipboard unavailable'})"
        )
        for line in _format_cheat_sheet(self.profile):
            self.print_fn(line)

        return PrefillReport(
            job_db_id=job_id,
            ats_type=ats_type,
            url=url,
            page_status="manual_assist",
            resume_uploaded=False,
        )
