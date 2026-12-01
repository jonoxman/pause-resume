from __future__ import annotations

import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from resume_agent.apply.field_mapper import match_option_index
from resume_agent.core import config_loader

try:
    from patchright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - allows importing non-browser helpers before install
    sync_playwright = None  # type: ignore[assignment]


_PLACEHOLDER_OPTIONS = frozenset(
    {
        "",
        "select",
        "select...",
        "select one",
        "please select",
        "choose",
        "choose...",
        "--",
        "---",
        "none selected",
    }
)


def _norm_text(value: Any) -> str:
    """Normalizes whitespace and strips trailing required markers for option matching."""
    if value is None:
        return ""
    cleaned = re.sub(r"\s+", " ", str(value).strip())
    return cleaned.rstrip("*").strip().lower()


def _best_match_index(
    target_text: str,
    candidate_labels: Sequence[str],
    candidate_values: Sequence[str] | None = None,
) -> Optional[int]:
    """Finds the best matching option index via the shared field_mapper matcher."""
    return match_option_index(target_text, candidate_labels, candidate_values)


class StealthBrowserSession:
    """
    Persistent Patchright Chromium/Chrome session configured for HITL stealth rules.
    Never injects custom user_agent or extra_http_headers, and never attaches console listeners.
    """

    def __init__(
        self,
        apply_config: dict[str, Any],
        *,
        headless_override: bool = False,
        user_data_dir_override: Path | str | None = None,
    ) -> None:
        self.apply_config = apply_config or {}
        self.headless_override = bool(headless_override)
        self.user_data_dir_override = user_data_dir_override
        self._playwright: Any = None
        self._context: Any = None

    def start(self) -> "StealthBrowserSession":
        """Starts Patchright and launches the persistent browser context."""
        if self._context is not None:
            return self
        if sync_playwright is None:
            raise RuntimeError(
                "patchright is not installed. Run 'pip install patchright && patchright install chromium'."
            )

        browser_cfg = self.apply_config.get("browser", {})
        raw_dir = (
            self.user_data_dir_override
            if self.user_data_dir_override is not None
            else browser_cfg.get("user_data_dir", "data/browser_profile")
        )
        user_data_dir = config_loader.resolve_project_path(raw_dir)
        user_data_dir.mkdir(parents=True, exist_ok=True)

        effective_headless = bool(self.headless_override or browser_cfg.get("headless", False))
        no_viewport = False if effective_headless else bool(browser_cfg.get("no_viewport", True))
        channel_raw = browser_cfg.get("channel", "chrome")
        channel = str(channel_raw).strip() if channel_raw else None

        channel_attempts: list[Optional[str]] = []
        if channel:
            channel_attempts.append(channel)
            if (sys.platform == "win32" or os.name == "nt") and channel.lower() == "chrome":
                channel_attempts.append("msedge")
        channel_attempts.append(None)

        self._playwright = sync_playwright().start()
        base_kwargs: dict[str, Any] = {
            "user_data_dir": str(user_data_dir),
            "headless": effective_headless,
            "no_viewport": no_viewport,
        }

        last_exc: Optional[Exception] = None
        try:
            for idx, attempt_channel in enumerate(channel_attempts):
                launch_kwargs = dict(base_kwargs)
                if attempt_channel:
                    launch_kwargs["channel"] = attempt_channel
                try:
                    self._context = self._playwright.chromium.launch_persistent_context(
                        **launch_kwargs
                    )
                    break
                except Exception as exc:
                    last_exc = exc
                    if idx < len(channel_attempts) - 1:
                        next_label = channel_attempts[idx + 1] or "bundled Chromium"
                        print(
                            f"[browser] Warning: could not launch channel={attempt_channel!r} ({exc}); "
                            f"falling back to {next_label}."
                        )
            if self._context is None and last_exc is not None:
                raise last_exc
        except Exception as exc:
            self.close()
            msg = str(exc)
            if any(tok in msg.lower() for tok in ("lock", "in use", "user data")):
                raise RuntimeError(
                    f"Browser profile directory '{user_data_dir}' appears locked or in use by "
                    f"another Chrome/Edge/Chromium instance. Close other sessions and retry. ({exc})"
                ) from exc
            raise

        nav_timeout = int(browser_cfg.get("navigation_timeout_ms", 30000))
        action_timeout = int(browser_cfg.get("action_timeout_ms", 10000))
        self._context.set_default_navigation_timeout(nav_timeout)
        self._context.set_default_timeout(action_timeout)
        return self

    def new_page(self) -> Any:
        """Opens and returns a new page in the persistent browser context."""
        if self._context is None:
            self.start()
        return self._context.new_page()

    def close(self) -> None:
        """Closes the persistent browser context and stops Patchright cleanly."""
        ctx = self._context
        pw = self._playwright
        self._context = None
        self._playwright = None
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass

    def __enter__(self) -> "StealthBrowserSession":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def human_fill(locator: Any, text: str, pacing: dict[str, Any]) -> None:
    """
    Clears a text input/textarea and types text with randomized pacing.
    Short inputs (<= 80 chars) type character-by-character; longer inputs
    type in 16-character chunks with 15-35ms sleeps capped by max_field_fill_ms.
    """
    text_str = "" if text is None else str(text)
    pacing_cfg = pacing or {}
    min_type = max(0, int(pacing_cfg.get("typing_delay_min_ms", 25)))
    max_type = max(min_type, int(pacing_cfg.get("typing_delay_max_ms", 85)))
    min_pause = max(0, int(pacing_cfg.get("field_pause_min_ms", 150)))
    max_pause = max(min_pause, int(pacing_cfg.get("field_pause_max_ms", 450)))
    max_field_fill_ms = max(0, int(pacing_cfg.get("max_field_fill_ms", 2500)))

    target = locator.first
    target.scroll_into_view_if_needed()
    target.fill("")
    target.click()

    if len(text_str) <= 80:
        for ch in text_str:
            target.press_sequentially(ch, delay=0)
            delay_ms = random.randint(min_type, max_type)
            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

        pause_ms = random.randint(min_pause, max_pause)
        if pause_ms > 0:
            time.sleep(pause_ms / 1000.0)
        return

    start_t = time.monotonic()
    chunk_size = 16
    chunks = [text_str[i : i + chunk_size] for i in range(0, len(text_str), chunk_size)]
    for idx, chunk in enumerate(chunks):
        target.press_sequentially(chunk, delay=0)
        if idx < len(chunks) - 1:
            elapsed_ms = (time.monotonic() - start_t) * 1000.0
            remaining_ms = max_field_fill_ms - elapsed_ms
            if remaining_ms > 0:
                delay_ms = random.randint(15, 35)
                time.sleep(min(delay_ms, remaining_ms) / 1000.0)

    pause_ms = random.randint(min_pause, max_pause)
    elapsed_ms = (time.monotonic() - start_t) * 1000.0
    remaining_ms = max_field_fill_ms - elapsed_ms
    if pause_ms > 0 and remaining_ms > 0:
        time.sleep(min(pause_ms, remaining_ms) / 1000.0)


def _get_radio_label(page: Any, radio_locator: Any) -> str:
    """Extracts the visible label text associated with a radio input or ARIA radio."""
    try:
        label = radio_locator.evaluate(
            """(el) => {
                const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
                if (el.id) {
                    const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if (lbl) return clean(lbl.innerText || lbl.textContent);
                }
                const parentLabel = el.closest('label');
                if (parentLabel) return clean(parentLabel.innerText || parentLabel.textContent);
                const next = el.nextElementSibling;
                if (next && ['LABEL', 'SPAN', 'DIV'].includes(next.tagName)) {
                    return clean(next.innerText || next.textContent);
                }
                return clean(el.innerText || el.textContent || el.value || '');
            }"""
        )
        return str(label or "").strip()
    except Exception:
        return ""


def _select_radio_group(page: Any, radios: Any, target_text: str) -> bool:
    """Selects the matching radio option from a radio group locator."""
    count = radios.count()
    if count == 0:
        return False
    labels: list[str] = []
    values: list[str] = []
    for idx in range(count):
        item = radios.nth(idx)
        labels.append(_get_radio_label(page, item))
        try:
            values.append(str(item.get_attribute("value") or ""))
        except Exception:
            values.append("")

    match_idx = _best_match_index(target_text, labels, values)
    if match_idx is None:
        return False

    chosen = radios.nth(match_idx)
    chosen.scroll_into_view_if_needed()
    try:
        chosen.check()
    except Exception:
        chosen.click()
    return True


def _select_native_select(select_locator: Any, target_text: str) -> bool:
    """Selects the best matching <option> inside a native <select> element."""
    options_meta = select_locator.evaluate(
        """(el) => Array.from(el.options || []).map((opt) => ({
            text: (opt.textContent || '').replace(/\\s+/g, ' ').trim(),
            value: opt.value || '',
            disabled: Boolean(opt.disabled),
        }))"""
    )
    if not options_meta:
        return False

    usable_indices = [
        i
        for i, opt in enumerate(options_meta)
        if not opt.get("disabled") and _norm_text(opt.get("text")) not in _PLACEHOLDER_OPTIONS
    ]
    if not usable_indices:
        usable_indices = [i for i, opt in enumerate(options_meta) if not opt.get("disabled")]
    if not usable_indices:
        return False

    usable_labels = [options_meta[i]["text"] for i in usable_indices]
    usable_values = [options_meta[i]["value"] for i in usable_indices]
    rel_idx = _best_match_index(target_text, usable_labels, usable_values)
    if rel_idx is None:
        return False

    chosen = options_meta[usable_indices[rel_idx]]
    if chosen["value"]:
        select_locator.select_option(value=chosen["value"])
    else:
        select_locator.select_option(label=chosen["text"])
    return True


def _collect_combobox_options(page: Any, field_locator: Any) -> tuple[Any, list[str]]:
    """Collects visible option locators and labels for an opened ARIA/React-Select combobox."""
    controls_id = None
    try:
        controls_id = field_locator.get_attribute("aria-controls") or field_locator.get_attribute(
            "aria-owns"
        )
    except Exception:
        controls_id = None

    option_locator = None
    if controls_id:
        candidate = page.locator(f"#{controls_id} [role='option']")
        if candidate.count() > 0:
            option_locator = candidate

    if option_locator is None:
        for selector in (
            "[role='listbox'] [role='option']",
            "[role='option']",
            ".select__menu .select__option",
            "[class*='menu'] [class*='option']",
        ):
            candidate = page.locator(selector)
            if candidate.count() > 0:
                option_locator = candidate
                break

    if option_locator is None:
        return (None, [])

    labels: list[str] = []
    count = option_locator.count()
    for idx in range(count):
        try:
            labels.append(re.sub(r"\s+", " ", option_locator.nth(idx).inner_text().strip()))
        except Exception:
            labels.append("")
    return (option_locator, labels)


def select_option_best_match(
    page: Any,
    field_locator: Any,
    target_text: str,
    options: Sequence[str] | None = None,
) -> bool:
    """
    Selects the closest matching option for native <select>, React-Select / ARIA comboboxes
    (role="combobox"), and radio button groups. Returns True if an option was selected.
    """
    if not str(target_text or "").strip():
        return False

    count = field_locator.count()
    if count == 0:
        return False

    first = field_locator.first
    meta = first.evaluate(
        """(el) => ({
            tag: (el.tagName || '').toLowerCase(),
            type: (el.getAttribute('type') || '').toLowerCase(),
            role: (el.getAttribute('role') || '').toLowerCase(),
        })"""
    )
    tag = meta["tag"]
    input_type = meta["type"]
    role = meta["role"]

    # Radio button group (either direct radio locator list or container)
    if tag == "input" and input_type == "radio":
        return _select_radio_group(page, field_locator, target_text)
    if role == "radiogroup" or first.locator("input[type='radio'], [role='radio']").count() > 0:
        radios = first.locator("input[type='radio'], [role='radio']")
        return _select_radio_group(page, radios, target_text)

    # Native <select>
    if tag == "select":
        first.scroll_into_view_if_needed()
        return _select_native_select(first, target_text)

    # React-Select / ARIA combobox
    first.scroll_into_view_if_needed()
    first.click()
    option_locator, labels = _collect_combobox_options(page, first)

    if (option_locator is None or not labels) and tag == "input":
        try:
            first.fill(str(target_text))
            option_locator, labels = _collect_combobox_options(page, first)
        except Exception:
            pass

    if option_locator is not None and labels:
        match_idx = _best_match_index(target_text, labels)
        if match_idx is not None:
            option_locator.nth(match_idx).click()
            return True

    # Fallback: if caller provided known static options and it's a button-group container
    if options:
        buttons = first.locator("button")
        if buttons.count() > 0:
            btn_labels: list[str] = []
            for idx in range(buttons.count()):
                try:
                    btn_labels.append(re.sub(r"\s+", " ", buttons.nth(idx).inner_text().strip()))
                except Exception:
                    btn_labels.append("")
            match_idx = _best_match_index(target_text, btn_labels)
            if match_idx is not None:
                buttons.nth(match_idx).click()
                return True

    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    return False


def upload_resume(page: Any, file_input_locator: Any, pdf_path: Path | str) -> bool:
    """Verifies the resume PDF exists on disk and attaches it via set_input_files."""
    resolved = Path(pdf_path).resolve()
    if not resolved.is_file():
        return False
    try:
        if file_input_locator.count() == 0:
            return False
        file_input_locator.first.set_input_files(str(resolved))
        return True
    except Exception:
        return False


def detect_page_signals(page: Any, eligibility_guard: dict[str, Any]) -> dict[str, Any]:
    """
    Scans visible body text case-insensitively for closed-job phrases and
    knockout eligibility phrases defined in apply.yaml -> eligibility_guard.
    """
    guard = eligibility_guard or {}
    closed_phrases = [str(p) for p in guard.get("detect_closed_phrases", []) if str(p).strip()]
    knockout_phrases = [str(p) for p in guard.get("flag_knockout_phrases", []) if str(p).strip()]

    try:
        body_text = page.locator("body").inner_text()
    except Exception:
        try:
            body_text = page.evaluate("() => document.body ? document.body.innerText : ''")
        except Exception:
            body_text = ""

    normalized_body = re.sub(r"\s+", " ", str(body_text or "")).lower()

    has_active_form = False
    try:
        has_active_form = bool(
            page.evaluate(
                "() => Boolean(document.querySelector('form input, form textarea, input[type=\"file\"]'))"
            )
        )
    except Exception:
        has_active_form = False

    closed_matches: list[str] = []
    if not has_active_form:
        for phrase in closed_phrases:
            if phrase.lower() in normalized_body and phrase not in closed_matches:
                closed_matches.append(phrase)

    knockout_warnings: list[str] = []
    for phrase in knockout_phrases:
        if phrase.lower() in normalized_body and phrase not in knockout_warnings:
            knockout_warnings.append(phrase)

    return {
        "is_closed": bool(closed_matches),
        "closed_matches": closed_matches,
        "knockout_warnings": knockout_warnings,
    }


def save_error_screenshot(
    page: Any,
    job_db_id: int,
    screenshot_dir: Path | str,
    tag: str = "error",
) -> Optional[str]:
    """Saves a timestamped diagnostic PNG screenshot and returns its path string."""
    if page is None:
        return None
    out_dir = config_loader.resolve_project_path(screenshot_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(tag or "error")).strip("_") or "error"
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"job_{int(job_db_id)}_{safe_tag}_{ts}.png"
    try:
        page.screenshot(path=str(out_path), full_page=True)
        return str(out_path)
    except Exception:
        try:
            page.screenshot(path=str(out_path), full_page=False)
            return str(out_path)
        except Exception:
            return None
