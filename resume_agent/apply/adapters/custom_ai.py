from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from resume_agent.apply.adapters.base import (
    BaseATSAdapter,
    PrefillReport,
    is_linkedin_job,
    parse_structured_experience_and_education,
)
from resume_agent.apply.adapters.manual_assist import (
    ManualAssistAdapter,
    _copy_to_clipboard,
    _format_cheat_sheet,
)
from resume_agent.apply.browser import (
    human_fill,
    select_option_best_match,
    upload_resume,
)
from resume_agent.apply.field_mapper import (
    FieldDecision,
    FieldSpec,
    _check_never_auto_fill,
    _is_sentinel,
    _parse_yes_no_value,
    _split_full_name,
    map_field,
)

HARD_BLOCKED_ATS_TYPES = frozenset(
    {
        "linkedin_easy_apply",
        "linkedin_external",
        "linkedin",
    }
)
AUTHENTICATED_PORTAL_ATS_TYPES = frozenset({"workday", "icims", "taleo"})
DEFAULT_ALLOWED_ATS_TYPES = ("custom", "smartrecruiters")

_WIZARD_NEXT_LABEL_RE = re.compile(r"^(next|continue|save and continue|next step)$", re.IGNORECASE)
_FINAL_SUBMIT_BLOCK_RE = re.compile(
    r"\b(submit|apply|send|confirm|finish|complete\s+application)\b",
    re.IGNORECASE,
)

_SUBMIT_DOM_CHECK_JS = """(el) => {
    if (!el) return true;
    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (tag === 'button' || role === 'button') return true;
    if (tag === 'input' && ['submit', 'button', 'reset', 'image', 'hidden'].includes(type)) {
        return true;
    }
    const parts = [
        el.getAttribute('value') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('name') || '',
        el.id || '',
    ];
    if (!['input', 'textarea', 'select'].includes(tag)) {
        parts.push(el.innerText || el.textContent || '');
    }
    const textBlob = parts.map(clean).filter(Boolean).join(' | ');
    if (!textBlob) return false;
    if (/\\bsubmit\\b|submit[_-]?app|submit[_-]?btn|submit[_-]?form/.test(textBlob)) return true;
    const exactActionRe = /^(apply|apply now|apply today|send|send application|confirm|confirm submission)$/;
    for (const part of parts.map(clean)) {
        if (!part) continue;
        if (exactActionRe.test(part)) return true;
        if (/\\b(apply\\s+(now|today|here|online)|send\\s+(application|form)|confirm\\s+(and\\s+)?(submit|apply|application))\\b/.test(part)) return true;
        if (/(apply|send|confirm)[_-]?(btn|button|submit)/.test(part)) return true;
    }
    return false;
}"""


def _strip_json_fences(raw: str) -> str:
    """Strips optional markdown code fences around a JSON payload."""
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _invoke_llm(client: Any, prompt: str) -> str:
    """Invokes an injected or default LLM client (callable, .complete, or .generate)."""
    if callable(client):
        return str(client(prompt))
    if hasattr(client, "complete") and callable(client.complete):
        return str(client.complete(prompt))
    if hasattr(client, "generate") and callable(client.generate):
        return str(client.generate(prompt))
    raise TypeError(
        "llm_client must be a callable or expose .complete(prompt) / .generate(prompt)."
    )


def _is_cover_letter_field(ctrl: Mapping[str, Any]) -> bool:
    blob = " ".join(
        str(ctrl.get(k) or "") for k in ("label", "name", "field_id", "placeholder")
    ).lower()
    return "cover letter" in blob or "cover_letter" in blob or "coverletter" in blob


def _is_resume_file_field(ctrl: Mapping[str, Any]) -> bool:
    blob = " ".join(
        str(ctrl.get(k) or "") for k in ("label", "name", "field_id", "placeholder")
    ).lower()
    return "resume" in blob or re.search(r"\bcv\b", blob) is not None


def _build_safe_profile_map(profile: Mapping[str, Any]) -> dict[str, str]:
    """
    Extracts strictly non-sensitive, non-sentinel, non-empty profile keys
    safe to expose as a schema to CustomAIAdapter's bounded LLM pass.
    Excludes eeo_defaults, never_auto_fill, secrets, and sentinel strings.
    """
    safe: dict[str, str] = {}

    def _put(key: str, raw_val: Any) -> None:
        if raw_val is None or _is_sentinel(raw_val):
            return
        text = str(raw_val).strip()
        if text:
            safe[key] = text

    personal = profile.get("personal") or {}
    if isinstance(personal, Mapping):
        full_name = personal.get("full_name")
        _put("personal.full_name", full_name)
        split_first, split_last = _split_full_name(full_name)
        _put("personal.first_name", personal.get("first_name", split_first))
        _put("personal.last_name", personal.get("last_name", split_last))
        for k in ("email", "phone", "city", "province_state", "country", "postal_code"):
            _put(f"personal.{k}", personal.get(k))

    links = profile.get("links") or {}
    if isinstance(links, Mapping):
        _put("links.github", links.get("github"))
        _put("links.linkedin", links.get("linkedin"))
        portfolio = links.get("portfolio_url")
        if portfolio is None or (isinstance(portfolio, str) and not portfolio.strip()):
            portfolio = links.get("portfolio")
        _put("links.portfolio_url", portfolio)

    edu_list = profile.get("education") or []
    if isinstance(edu_list, list) and edu_list and isinstance(edu_list[0], Mapping):
        edu0 = edu_list[0]
        inst = edu0.get("institution") if "institution" in edu0 else edu0.get("school")
        _put("education[0].institution", inst)
        for k in ("degree", "field", "graduation_date", "location"):
            _put(f"education[0].{k}", edu0.get(k))

    work_auth = profile.get("work_authorization") or {}
    if isinstance(work_auth, Mapping):
        relocate = _parse_yes_no_value(work_auth.get("willing_to_relocate"))
        if relocate and not _is_sentinel(relocate):
            safe["work_authorization.willing_to_relocate"] = relocate
        modes = work_auth.get("preferred_work_modes") or []
        if isinstance(modes, list):
            cleaned_modes = [
                str(m).strip()
                for m in modes
                if isinstance(m, str) and m.strip() and not _is_sentinel(m)
            ]
            if cleaned_modes:
                safe["work_authorization.preferred_work_modes"] = ", ".join(cleaned_modes)

    std_answers = profile.get("standard_answers") or {}
    if isinstance(std_answers, Mapping):
        _put("standard_answers.how_did_you_hear", std_answers.get("how_did_you_hear"))

    return safe


def _normalize_label(label: str) -> str:
    return re.sub(r"\s+", " ", str(label or "").strip()).rstrip("*").strip().lower()


_CONVERSATIONAL_PROMPT_PREFIXES = (
    "why ",
    "describe ",
    "tell us ",
    "explain ",
    "share ",
    "what excites ",
    "please provide an example",
)


def _is_potentially_profile_mappable(
    ctrl: Mapping[str, Any],
    reusable_keys: Sequence[str],
) -> bool:
    """Returns False for essay/textarea or long conversational prompts unless reusable."""
    label = str(ctrl.get("label") or "").strip()
    norm_label = _normalize_label(label)
    if norm_label:
        norm_reusable = {_normalize_label(k) for k in reusable_keys if str(k).strip()}
        if norm_label in norm_reusable:
            return True

    input_type = str(ctrl.get("input_type") or "").strip().lower()
    if input_type == "textarea":
        return False

    low_label = label.lower()
    if len(label.split()) >= 10 and low_label.startswith(_CONVERSATIONAL_PROMPT_PREFIXES):
        return False

    return True


class CustomAIAdapter(BaseATSAdapter):
    """
    Bounded DOM-indexed AI pre-fill adapter for non-standard company career sites
    (custom / smartrecruiters). Deterministic field_mapper runs first; LLM only maps
    remaining non-paused fields under strict local execution gates. Never submits.
    """

    ats_name = "custom_ai"

    def __init__(
        self,
        profile: dict[str, Any],
        apply_config: dict[str, Any],
        reusable_answer_lookup: Optional[
            Callable[[str], Optional[str] | tuple[Optional[str], Optional[str]]]
        ] = None,
        llm_client: Any = None,
        open_browser_on_fallback: bool = False,
        print_fn: Optional[Callable[[str], None]] = None,
        input_fn: Optional[Callable[[str], str]] = None,
    ) -> None:
        super().__init__(profile, apply_config, reusable_answer_lookup=reusable_answer_lookup)
        self.llm_client = llm_client
        self.open_browser_on_fallback = bool(open_browser_on_fallback)
        self.print_fn = print_fn or print
        self.input_fn = input_fn or input

    def _custom_ai_config(self) -> dict[str, Any]:
        cfg = self.apply_config.get("custom_site_assist")
        return dict(cfg) if isinstance(cfg, Mapping) else {}

    def _is_entry_allowed(self, job: Mapping[str, Any]) -> bool:
        if is_linkedin_job(job):
            return False
        ats_type = str(job.get("ats_type") or "unknown").strip().lower()
        if ats_type in HARD_BLOCKED_ATS_TYPES:
            return False
        cfg = self._custom_ai_config()
        if cfg.get("enabled") is False:
            return False
        allow_auth = bool(cfg.get("allow_authenticated_portals", False))
        if ats_type in AUTHENTICATED_PORTAL_ATS_TYPES:
            return allow_auth
        if bool(job.get("requires_login")) and not allow_auth:
            return False
        raw_allowed = cfg.get("allowed_ats_types", DEFAULT_ALLOWED_ATS_TYPES)
        allowed = {
            str(item).strip().lower()
            for item in (raw_allowed if isinstance(raw_allowed, (list, tuple, set)) else [])
            if str(item).strip()
        } - HARD_BLOCKED_ATS_TYPES
        return ats_type in allowed

    def _delegate_manual_assist(
        self, job: dict[str, Any], pdf_path: Path
    ) -> PrefillReport:
        return ManualAssistAdapter(
            self.profile,
            self.apply_config,
            reusable_answer_lookup=self.reusable_answer_lookup,
            open_browser=self.open_browser_on_fallback,
            print_fn=self.print_fn,
        ).prefill(job, pdf_path, page=None)

    def _get_llm_client(self) -> Any:
        if self.llm_client is not None:
            return self.llm_client
        from resume_agent.apply.llm_client import LLMClient

        cfg = self._custom_ai_config()
        return LLMClient(
            cli_command=str(cfg.get("cli_command") or "agy"),
            model=str(cfg.get("model") or "gemini-4-hydrogen-low"),
            timeout_sec=float(cfg.get("timeout_sec") or 90),
        )

    def _extract_dom_inventory(self, page: Any) -> list[dict[str, Any]]:
        """
        Extracts visible interactive form controls into an indexed inventory while
        strictly excluding every <button>, submit/button/reset/image input, [role="button"],
        and submit/apply/send/confirm control.
        """
        return page.evaluate(
            f"""() => {{
                const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {{
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    return el.getClientRects().length > 0;
                }};
                const isSubmitControl = {_SUBMIT_DOM_CHECK_JS};
                const getLabel = (el) => {{
                    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
                    const labelledBy = el.getAttribute('aria-labelledby');
                    if (labelledBy) {{
                        const firstId = labelledBy.split(/\\s+/)[0];
                        const ref = firstId ? document.getElementById(firstId) : null;
                        if (ref) return clean(ref.innerText || ref.textContent);
                    }}
                    if (el.id) {{
                        const lbl = document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
                        if (lbl) return clean(lbl.innerText || lbl.textContent);
                    }}
                    const wrapLabel = el.closest('label');
                    if (wrapLabel) {{
                        const clone = wrapLabel.cloneNode(true);
                        clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
                        const txt = clean(clone.innerText || clone.textContent);
                        if (txt) return txt;
                    }}
                    const container = el.closest(
                        '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, [class*="form-group"], [class*="form-field"], div'
                    );
                    if (container) {{
                        const lbl = container.querySelector('label, legend, .application-label, [class*="label"]');
                        if (lbl && !lbl.contains(el)) return clean(lbl.innerText || lbl.textContent);
                    }}
                    return clean(el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '');
                }};
                const isRequired = (el, rawLabel) => {{
                    if (el.required || el.getAttribute('aria-required') === 'true') return true;
                    if ((rawLabel || '').includes('*')) return true;
                    const container = el.closest(
                        '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset'
                    );
                    if (container && container.querySelector('.required, [class*="required"]')) return true;
                    return false;
                }};

                document.querySelectorAll('[data-custom-ai-idx]').forEach((n) => n.removeAttribute('data-custom-ai-idx'));

                const visited = new Set();
                const visitedRadioNames = new Set();
                const inventory = [];
                let nextIdx = 0;

                // 1. ARIA comboboxes
                for (const cb of Array.from(document.querySelectorAll('[role="combobox"]'))) {{
                    if (!isVisible(cb) || visited.has(cb) || isSubmitControl(cb)) continue;
                    visited.add(cb);
                    const innerInput = cb.tagName.toLowerCase() === 'input' ? cb : cb.querySelector('input');
                    if (innerInput) visited.add(innerInput);
                    const labelEl = innerInput || cb;
                    const rawLabel = getLabel(labelEl) || getLabel(cb);
                    const idx = nextIdx++;
                    cb.setAttribute('data-custom-ai-idx', String(idx));
                    inventory.push({{
                        index: idx,
                        kind: 'combobox',
                        tag: cb.tagName.toLowerCase(),
                        input_type: 'select',
                        label: rawLabel.replace(/\\*+$/, '').trim(),
                        name: labelEl.getAttribute('name') || cb.getAttribute('name') || '',
                        field_id: labelEl.id || cb.id || '',
                        placeholder: labelEl.getAttribute('placeholder') || '',
                        required: isRequired(labelEl, rawLabel),
                        options: [],
                        radio_name: '',
                    }});
                }}

                // 2. Standard inputs (including file), textareas, selects, and radio groups
                for (const el of Array.from(document.querySelectorAll('input, textarea, select'))) {{
                    if (visited.has(el) || !isVisible(el) || isSubmitControl(el)) continue;
                    const tag = el.tagName.toLowerCase();
                    const type = (el.getAttribute('type') || (tag === 'textarea' ? 'textarea' : (tag === 'select' ? 'select' : 'text'))).toLowerCase();
                    if (tag === 'input' && ['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) {{
                        continue;
                    }}

                    if (tag === 'input' && type === 'radio') {{
                        const rName = el.getAttribute('name') || '';
                        if (rName && visitedRadioNames.has(rName)) continue;
                        if (rName) visitedRadioNames.add(rName);

                        const radios = rName
                            ? Array.from(document.querySelectorAll(`input[type="radio"][name="${{CSS.escape(rName)}}"]`))
                            : [el];
                        radios.forEach((r) => visited.add(r));

                        const container = el.closest(
                            'fieldset, [role="radiogroup"], .application-question, .field, [class*="fieldEntry"], [class*="question"]'
                        );
                        let rawLabel = '';
                        if (container) {{
                            const lbl = container.querySelector('legend, .application-label, [class*="question-label"], label');
                            if (lbl && !lbl.querySelector('input[type="radio"]')) {{
                                rawLabel = clean(lbl.innerText || lbl.textContent);
                            }}
                        }}
                        if (!rawLabel) rawLabel = getLabel(el);

                        const optLabels = radios.map((r) => {{
                            if (r.id) {{
                                const l = document.querySelector(`label[for="${{CSS.escape(r.id)}}"]`);
                                if (l) return clean(l.innerText || l.textContent);
                            }}
                            const wl = r.closest('label');
                            if (wl) return clean(wl.innerText || wl.textContent);
                            return clean(r.value || '');
                        }}).filter(Boolean);

                        const idx = nextIdx++;
                        el.setAttribute('data-custom-ai-idx', String(idx));
                        inventory.push({{
                            index: idx,
                            kind: 'radio_group',
                            tag: 'input',
                            input_type: 'radio',
                            label: rawLabel.replace(/\\*+$/, '').trim() || rName,
                            name: rName,
                            field_id: el.id || '',
                            placeholder: '',
                            required: radios.some((r) => isRequired(r, rawLabel)),
                            options: optLabels,
                            radio_name: rName,
                        }});
                        continue;
                    }}

                    visited.add(el);
                    const rawLabel = getLabel(el);
                    const options = tag === 'select'
                        ? Array.from(el.options || [])
                            .filter((o) => !o.disabled && o.value !== '')
                            .map((o) => clean(o.textContent))
                            .filter(Boolean)
                        : [];

                    const idx = nextIdx++;
                    el.setAttribute('data-custom-ai-idx', String(idx));
                    inventory.push({{
                        index: idx,
                        kind: tag === 'select' ? 'select' : (type === 'checkbox' ? 'checkbox' : (type === 'file' ? 'file' : 'text')),
                        tag,
                        input_type: tag === 'select' ? 'select' : (tag === 'textarea' ? 'textarea' : type),
                        label: rawLabel.replace(/\\*+$/, '').trim(),
                        name: el.getAttribute('name') || '',
                        field_id: el.id || '',
                        placeholder: el.getAttribute('placeholder') || '',
                        required: isRequired(el, rawLabel),
                        options,
                        radio_name: '',
                    }});
                }}

                return inventory;
            }}"""
        )

    def _is_live_dom_submit_or_unsafe(self, page: Any, idx: int) -> bool:
        """Re-verifies live DOM element at [data-custom-ai-idx] before any mutation."""
        try:
            return bool(
                page.evaluate(
                    f"""(targetIdx) => {{
                        const el = document.querySelector(`[data-custom-ai-idx="${{targetIdx}}"]`);
                        if (!el) return true;
                        const checker = {_SUBMIT_DOM_CHECK_JS};
                        return checker(el);
                    }}""",
                    idx,
                )
            )
        except Exception:
            return True

    def _control_locator(self, page: Any, ctrl: Mapping[str, Any]) -> Any:
        if ctrl.get("kind") == "radio_group" and ctrl.get("radio_name"):
            radio_name = str(ctrl["radio_name"]).replace('"', '\\"')
            return page.locator(f'input[type="radio"][name="{radio_name}"]')
        return page.locator(f'[data-custom-ai-idx="{ctrl["index"]}"]')

    def _fill_control(
        self,
        page: Any,
        ctrl: Mapping[str, Any],
        value: str,
        pacing: dict[str, Any],
    ) -> bool:
        locator = self._control_locator(page, ctrl)
        if locator.count() == 0:
            return False

        kind = ctrl.get("kind")
        if kind in ("select", "combobox", "radio_group"):
            return select_option_best_match(
                page,
                locator,
                value,
                options=list(ctrl.get("options") or []),
            )
        if kind == "checkbox":
            val_low = str(value).strip().lower()
            if val_low in ("yes", "true", "1", "checked"):
                locator.first.check()
                return True
            return False
        if kind == "file":
            return False

        human_fill(locator, value, pacing)
        return True

    def _build_llm_prompt(
        self,
        remaining: list[dict[str, Any]],
        safe_keys: list[str],
        reusable_keys: list[str],
    ) -> str:
        compact_fields = [
            {
                "index": c["index"],
                "tag": c["tag"],
                "input_type": c["input_type"],
                "label": c["label"],
                "name": c["name"],
                "placeholder": c["placeholder"],
                "required": c["required"],
                "options": c["options"],
            }
            for c in remaining
        ]
        return (
            "Map the remaining non-sensitive career application form fields to safe candidate profile keys.\n"
            "Rules:\n"
            "1. Output ONLY a strict JSON array with no prose or markdown fences.\n"
            "2. Schema per item: "
            '{"index": int, "action": "fill_profile_key" | "select_option" | "upload_resume" | "skip", "key_or_value": str}\n'
            "3. Only use profile keys from available_profile_keys or exact option strings from the field's options.\n"
            "4. Use \"skip\" for open-ended custom questions or unknown fields.\n"
            f"available_profile_keys: {json.dumps(safe_keys)}\n"
            f"reusable_answer_keys: {json.dumps(reusable_keys)}\n"
            f"fields: {json.dumps(compact_fields)}\n"
        )

    def _run_clean_fallback(
        self,
        page: Any,
        job_id: int,
        pdf_path: Path,
        report: PrefillReport,
        *,
        tag: str = "custom_ai_fallback",
    ) -> None:
        if page is not None and not report.screenshot_path:
            report.screenshot_path = self._screenshot_on_error(page, job_id, tag=tag)
        resolved_pdf = str(Path(pdf_path).resolve())
        copied = _copy_to_clipboard(resolved_pdf)
        self.print_fn(
            f"[custom-ai] Fallback manual instructions (PDF: {resolved_pdf}, "
            f"{'copied to clipboard' if copied else 'clipboard unavailable'})"
        )
        for line in _format_cheat_sheet(self.profile):
            self.print_fn(line)

    def _ctrl_spec(self, ctrl: Mapping[str, Any]) -> FieldSpec:
        label = str(ctrl.get("label") or ctrl.get("name") or ctrl.get("field_id") or "").strip()
        return FieldSpec(
            label=label,
            name=str(ctrl.get("name") or ""),
            field_id=str(ctrl.get("field_id") or ""),
            placeholder=str(ctrl.get("placeholder") or ""),
            input_type=str(ctrl.get("input_type") or "text"),
            required=bool(ctrl.get("required", False)),
            options=list(ctrl.get("options") or []),
        )

    def _detect_embedded_ats_frame(self, page: Any) -> Optional[tuple[Any, Any]]:
        """Detects embedded Greenhouse, Lever, or Ashby iframes and returns (AdapterCls, frame)."""
        from resume_agent.apply.adapters.ashby import AshbyAdapter
        from resume_agent.apply.adapters.greenhouse import GreenhouseAdapter
        from resume_agent.apply.adapters.lever import LeverAdapter

        def _match_url(u: str, elem_id: str = "") -> Optional[Any]:
            low = (u or "").lower()
            low_id = (elem_id or "").lower()
            if "greenhouse.io" in low or "grnhse" in low or "grnhse" in low_id:
                return GreenhouseAdapter
            if "lever.co" in low:
                return LeverAdapter
            if "ashbyhq.com" in low:
                return AshbyAdapter
            return None

        try:
            main_frame = getattr(page, "main_frame", None)
            for frame in getattr(page, "frames", []) or []:
                if frame == main_frame:
                    continue
                cls = _match_url(getattr(frame, "url", "") or "")
                if cls is not None:
                    return cls, frame
        except Exception:
            pass

        try:
            iframes = page.locator("iframe")
            count = iframes.count()
            for i in range(count):
                el = iframes.nth(i)
                src = el.get_attribute("src") or ""
                elem_id = el.get_attribute("id") or ""
                cls = _match_url(src, elem_id)
                if cls is not None:
                    handle = el.element_handle()
                    content_frame = handle.content_frame() if handle is not None else None
                    if content_frame is not None:
                        return cls, content_frame
        except Exception:
            pass
        return None

    def _handle_blocker_gate(
        self,
        page: Any,
        job: Mapping[str, Any],
        pdf_path: Path,
        report: PrefillReport,
    ) -> bool:
        """
        Checks page blockers. Never bypasses CAPTCHAs. For opt-in authenticated portals,
        pauses on login_required so the human can sign in inside the visible browser.
        Returns True if safe to proceed with prefill, False if prefill should stop.
        """
        blocker = self._detect_blocker(page)
        if not blocker:
            return True
        if blocker == "captcha_or_blocked":
            report.page_status = "captcha_or_blocked"
            return False

        cfg = self._custom_ai_config()
        allow_auth = bool(cfg.get("allow_authenticated_portals", False))
        ats_type = str(job.get("ats_type") or "").strip().lower()
        if blocker == "login_required" and allow_auth and (
            ats_type in AUTHENTICATED_PORTAL_ATS_TYPES or bool(job.get("requires_login"))
        ):
            try:
                choice = (
                    self.input_fn(
                        "Sign in inside the open browser window, then press Enter to continue prefill (or 'm' for manual assist): "
                    )
                    or ""
                ).strip().lower()
            except EOFError:
                choice = "m"

            if choice == "m":
                report.page_status = "manual_assist"
                self._run_clean_fallback(
                    page, int(job.get("id") or 0), pdf_path, report, tag="custom_ai_manual_login"
                )
                return False

            recheck = self._detect_blocker(page)
            if recheck:
                report.page_status = recheck
                return False
            return True

        report.page_status = blocker
        return False

    def _handle_required_cover_letter(
        self,
        page: Any,
        job: Mapping[str, Any],
        inventory: list[dict[str, Any]],
        pacing: dict[str, Any],
        report: PrefillReport,
    ) -> set[int]:
        """Generates and attaches/fills cover letter ONLY when a cover-letter field has required=True."""
        handled: set[int] = set()
        req_cl_ctrls = [
            c for c in inventory if _is_cover_letter_field(c) and bool(c.get("required"))
        ]
        if not req_cl_ctrls:
            return handled

        need_pdf = any(c.get("input_type") == "file" for c in req_cl_ctrls)
        try:
            from resume_agent.apply.cover_letter import generate_cover_letter_pdf_and_text

            cl_res = generate_cover_letter_pdf_and_text(
                job,
                self.profile,
                self.apply_config,
                need_pdf=need_pdf,
                llm_client=self.llm_client,
            )
        except Exception:
            return handled

        for ctrl in req_cl_ctrls:
            idx = int(ctrl["index"])
            if ctrl.get("input_type") == "file":
                cl_pdf = cl_res.get("pdf_path")
                if cl_pdf and Path(cl_pdf).is_file():
                    loc = self._control_locator(page, ctrl)
                    if upload_resume(page, loc, Path(cl_pdf)):
                        handled.add(idx)
                        report.filled_fields.append(
                            {
                                "label": str(ctrl.get("label") or "Cover Letter"),
                                "value": str(cl_pdf),
                                "highlight_for_review": True,
                            }
                        )
            else:
                cl_text = str(cl_res.get("text") or "").strip()
                if cl_text and self._fill_control(page, ctrl, cl_text, pacing):
                    handled.add(idx)
                    report.filled_fields.append(
                        {
                            "label": str(ctrl.get("label") or "Cover Letter"),
                            "value": cl_text,
                            "highlight_for_review": True,
                        }
                    )
        return handled

    def _fill_repeater_sections(
        self,
        page: Any,
        inventory: list[dict[str, Any]],
        pacing: dict[str, Any],
        report: PrefillReport,
    ) -> set[int]:
        """
        Fills repeatable Work Experience and Education field groups from
        user_data/resume_bank/ + profile.yaml when detected in the DOM.
        """
        handled: set[int] = set()
        structured = parse_structured_experience_and_education(self.profile)
        experiences = structured.get("experience") or []
        educations = structured.get("education") or []
        if not experiences and not educations:
            return handled

        try:
            groups = page.evaluate(
                """() => {
                    const expSelectors = '[class*="experience"], [data-automation-id*="workExperience"], [id*="experience"], fieldset';
                    const eduSelectors = '[class*="education"], [data-automation-id*="education"], [id*="education"], fieldset';
                    const mapIndices = (containers) => {
                        const res = [];
                        for (const c of containers) {
                            const ctrls = Array.from(c.querySelectorAll('[data-custom-ai-idx]'))
                                .map((n) => parseInt(n.getAttribute('data-custom-ai-idx') || '-1', 10))
                                .filter((n) => n >= 0);
                            if (ctrls.length >= 2) res.push(ctrls);
                        }
                        return res;
                    };
                    const expC = Array.from(document.querySelectorAll(expSelectors)).filter((c) => {
                        const txt = (c.innerText || c.id || c.className || '').toLowerCase();
                        return txt.includes('experience') || txt.includes('employer') || txt.includes('work history');
                    });
                    const eduC = Array.from(document.querySelectorAll(eduSelectors)).filter((c) => {
                        const txt = (c.innerText || c.id || c.className || '').toLowerCase();
                        return txt.includes('education') || txt.includes('school') || txt.includes('university');
                    });
                    return { exp: mapIndices(expC), edu: mapIndices(eduC) };
                }"""
            )
        except Exception:
            return handled

        by_idx = {int(c["index"]): c for c in inventory}

        def _match_exp_value(ctrl: Mapping[str, Any], entry: Mapping[str, str]) -> str:
            blob = " ".join(
                str(ctrl.get(k) or "") for k in ("label", "name", "field_id", "placeholder")
            ).lower()
            if any(w in blob for w in ("employer", "company", "organization")):
                return entry.get("employer", "")
            if any(w in blob for w in ("job title", "title", "role", "position")):
                return entry.get("title", "")
            if any(w in blob for w in ("start date", "start_date", "from")):
                return entry.get("start_date", "")
            if any(w in blob for w in ("end date", "end_date", "to")):
                return entry.get("end_date", "")
            if any(w in blob for w in ("description", "responsibilities", "summary")):
                return entry.get("description", "")
            if "location" in blob:
                return entry.get("location", "")
            return ""

        def _match_edu_value(ctrl: Mapping[str, Any], entry: Mapping[str, str]) -> str:
            blob = " ".join(
                str(ctrl.get(k) or "") for k in ("label", "name", "field_id", "placeholder")
            ).lower()
            if any(w in blob for w in ("school", "university", "institution", "college")):
                return entry.get("school", "")
            if "degree" in blob:
                return entry.get("degree", "")
            if any(w in blob for w in ("field of study", "major", "discipline", "field")):
                return entry.get("field", "")
            if any(w in blob for w in ("grad", "end date", "completion")):
                return entry.get("graduation_date", "")
            if "location" in blob:
                return entry.get("location", "")
            return ""

        for group_idx, ctrl_indices in enumerate((groups or {}).get("exp") or []):
            if group_idx >= len(experiences):
                break
            entry = experiences[group_idx]
            for idx in ctrl_indices:
                if idx in handled or idx not in by_idx:
                    continue
                ctrl = by_idx[idx]
                if ctrl.get("input_type") == "file":
                    continue
                val = _match_exp_value(ctrl, entry)
                if val and self._fill_control(page, ctrl, val, pacing):
                    handled.add(idx)
                    report.filled_fields.append(
                        {"label": str(ctrl.get("label") or ""), "value": val, "highlight_for_review": False}
                    )

        for group_idx, ctrl_indices in enumerate((groups or {}).get("edu") or []):
            if group_idx >= len(educations):
                break
            entry = educations[group_idx]
            for idx in ctrl_indices:
                if idx in handled or idx not in by_idx:
                    continue
                ctrl = by_idx[idx]
                if ctrl.get("input_type") == "file":
                    continue
                val = _match_edu_value(ctrl, entry)
                if val and self._fill_control(page, ctrl, val, pacing):
                    handled.add(idx)
                    report.filled_fields.append(
                        {"label": str(ctrl.get("label") or ""), "value": val, "highlight_for_review": False}
                    )

        return handled

    def _find_and_click_wizard_next(self, page: Any) -> bool:
        """
        Finds a visible step-progression button matching ^(next|continue|save and continue|next step)$,
        hard-blocks any element whose label/attributes match final submit/apply/send/confirm/finish,
        and clicks it to advance the wizard.
        """
        try:
            candidates = page.evaluate(
                """() => {
                    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                    const isVisible = (el) => {
                        if (!el) return false;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden') return false;
                        return el.getClientRects().length > 0;
                    };
                    document.querySelectorAll('[data-custom-ai-wizard-next]').forEach((n) => n.removeAttribute('data-custom-ai-wizard-next'));
                    const els = Array.from(document.querySelectorAll('button, input[type="button"], input[type="submit"], a[role="button"], [role="button"]'));
                    const out = [];
                    for (let i = 0; i < els.length; i++) {
                        const el = els[i];
                        if (!isVisible(el) || el.disabled) continue;
                        const text = clean(el.innerText || el.textContent || el.getAttribute('value') || el.getAttribute('aria-label') || '');
                        const attrBlob = clean([
                            text,
                            el.getAttribute('value') || '',
                            el.getAttribute('aria-label') || '',
                            el.getAttribute('name') || '',
                            el.id || '',
                        ].join(' '));
                        if (!text) continue;
                        el.setAttribute('data-custom-ai-wizard-next', String(i));
                        out.push({ idx: i, text, attrBlob });
                    }
                    return out;
                }"""
            )
        except Exception:
            return False

        for cand in candidates or []:
            text = str(cand.get("text") or "").strip()
            attr_blob = str(cand.get("attrBlob") or "").strip()
            if _FINAL_SUBMIT_BLOCK_RE.search(attr_blob):
                continue
            if not _WIZARD_NEXT_LABEL_RE.match(text):
                continue
            loc = page.locator(f'[data-custom-ai-wizard-next="{cand["idx"]}"]')
            if loc.count() > 0:
                try:
                    loc.first.click()
                    return True
                except Exception:
                    continue
        return False

    def prefill(self, job: dict[str, Any], pdf_path: Path, page: Any = None) -> PrefillReport:
        if not self._is_entry_allowed(job):
            return self._delegate_manual_assist(job, pdf_path)

        job_id = int(job.get("id") or 0)
        ats_type = str(job.get("ats_type") or "custom")
        url = self._resolve_target_url(job)
        report = PrefillReport(job_db_id=job_id, ats_type=ats_type, url=url)

        if page is None or not url:
            report.page_status = "error"
            report.error_message = "Missing browser page or target URL for CustomAIAdapter."
            self._run_clean_fallback(page, job_id, pdf_path, report)
            return report

        try:
            page.goto(url, wait_until="domcontentloaded")
            try:
                page.wait_for_selector("form, input, textarea, select, iframe", timeout=5000)
            except Exception:
                pass

            embedded = self._detect_embedded_ats_frame(page)
            if embedded is not None:
                delegated_cls, target_frame = embedded
                delegated = delegated_cls(
                    self.profile,
                    self.apply_config,
                    reusable_answer_lookup=self.reusable_answer_lookup,
                )
                return delegated.prefill(dict(job), pdf_path, page=page, target_frame=target_frame)

            signals = self._inspect_signals(page, page)
            report.knockout_warnings = signals["knockout_warnings"]
            if signals["is_closed"]:
                report.page_status = "closed"
                return report

            if not self._handle_blocker_gate(page, job, pdf_path, report):
                return report

            cfg = self._custom_ai_config()
            max_wizard_steps = max(1, int(cfg.get("max_wizard_steps", 5)))
            max_llm_turns = max(1, int(cfg.get("max_llm_turns", 3)))
            max_actions_per_job = max(1, int(cfg.get("max_actions_per_job", 15)))
            pacing = self._pacing()
            safe_profile_map = _build_safe_profile_map(self.profile)
            safe_keys = sorted(safe_profile_map.keys())
            actions_taken = 0
            action_cap_exceeded = False

            lookup_cache: dict[str, Optional[str] | tuple[Optional[str], Optional[str]]] = {}

            def _lookup_reusable(label: str) -> Optional[str] | tuple[Optional[str], Optional[str]]:
                if self.reusable_answer_lookup is None:
                    return None
                if label not in lookup_cache:
                    lookup_cache[label] = self.reusable_answer_lookup(label)
                return lookup_cache[label]

            effective_lookup = _lookup_reusable if self.reusable_answer_lookup is not None else None

            for step_idx in range(max_wizard_steps):
                inventory = self._extract_dom_inventory(page)
                if not inventory:
                    if step_idx == 0:
                        report.page_status = "manual_assist"
                        self._run_clean_fallback(
                            page, job_id, pdf_path, report, tag="custom_ai_no_fields"
                        )
                        return report
                    break

                paused_indices: set[int] = set()
                handled_indices: set[int] = set()

                # Step 4a: File inputs (resume upload, required cover letter, never never_auto_fill)
                file_ctrls = [c for c in inventory if c.get("input_type") == "file"]
                non_cover_candidates: list[dict[str, Any]] = []
                for ctrl in file_ctrls:
                    idx = int(ctrl["index"])
                    spec = self._ctrl_spec(ctrl)
                    blocked_term = _check_never_auto_fill(spec, self.profile)
                    if blocked_term is not None:
                        paused_indices.add(idx)
                        report.paused_fields.append(
                            {
                                "label": spec.label,
                                "reason": f"Blocked by never_auto_fill: {blocked_term}",
                            }
                        )
                        continue
                    if _is_cover_letter_field(ctrl):
                        handled_indices.add(idx)
                        continue
                    non_cover_candidates.append(ctrl)

                for ctrl in non_cover_candidates:
                    if _is_resume_file_field(ctrl) or len(non_cover_candidates) == 1:
                        idx = int(ctrl["index"])
                        loc = self._control_locator(page, ctrl)
                        if upload_resume(page, loc, pdf_path):
                            report.resume_uploaded = True
                            handled_indices.add(idx)
                            break

                # Step 4a-bis: Required cover letter (file or text, ONLY if required=True)
                handled_indices |= self._handle_required_cover_letter(
                    page, job, inventory, pacing, report
                )

                # Step 4a-ter: Structured Work/Education repeater sections
                handled_indices |= self._fill_repeater_sections(page, inventory, pacing, report)

                # Step 4b: Deterministic zero-token field_mapper pass
                for ctrl in inventory:
                    idx = int(ctrl["index"])
                    if (
                        idx in paused_indices
                        or idx in handled_indices
                        or ctrl.get("input_type") == "file"
                    ):
                        continue
                    spec = self._ctrl_spec(ctrl)
                    decision: FieldDecision = map_field(
                        spec,
                        self.profile,
                        reusable_answer_lookup=effective_lookup,
                        job_location=job.get("location"),
                    )
                    if decision.action == "PAUSE_FOR_HUMAN":
                        paused_indices.add(idx)
                        report.paused_fields.append({"label": spec.label, "reason": decision.reason})
                    elif decision.action == "SKIP":
                        handled_indices.add(idx)
                    elif decision.action == "FILL" and decision.value:
                        if self._fill_control(page, ctrl, decision.value, pacing):
                            handled_indices.add(idx)
                            report.filled_fields.append(
                                {
                                    "label": spec.label,
                                    "value": decision.value,
                                    "highlight_for_review": bool(decision.highlight_for_review),
                                }
                            )

                # Step 5: Bounded LLM mapping pass for remaining non-paused fields
                skipped_by_llm: set[int] = set()
                remaining_for_llm = [
                    c
                    for c in inventory
                    if int(c["index"]) not in paused_indices and int(c["index"]) not in handled_indices
                ]

                if remaining_for_llm and actions_taken < max_actions_per_job:
                    client = self._get_llm_client()
                    for _turn in range(max_llm_turns):
                        turn_remaining = [
                            c
                            for c in inventory
                            if int(c["index"]) not in paused_indices
                            and int(c["index"]) not in handled_indices
                            and int(c["index"]) not in skipped_by_llm
                        ]
                        if not turn_remaining or actions_taken >= max_actions_per_job:
                            break

                        reusable_keys: list[str] = []
                        if effective_lookup is not None:
                            for c in turn_remaining:
                                lbl = str(c.get("label") or "").strip()
                                if lbl:
                                    try:
                                        raw_ans = effective_lookup(lbl)
                                        if isinstance(raw_ans, tuple):
                                            ans = raw_ans[0] if len(raw_ans) >= 1 else None
                                        else:
                                            ans = raw_ans
                                    except Exception:
                                        ans = None
                                    if isinstance(ans, str) and ans.strip() and not _is_sentinel(ans):
                                        reusable_keys.append(lbl)

                        mappable_remaining = [
                            c
                            for c in turn_remaining
                            if _is_potentially_profile_mappable(c, reusable_keys)
                        ]
                        if not mappable_remaining:
                            break

                        prompt = self._build_llm_prompt(mappable_remaining, safe_keys, reusable_keys)
                        raw_response = _invoke_llm(client, prompt)
                        cleaned_json = _strip_json_fences(raw_response)
                        try:
                            proposed = json.loads(cleaned_json)
                        except json.JSONDecodeError:
                            break
                        if not isinstance(proposed, list):
                            break

                        remaining_by_idx = {int(c["index"]): c for c in mappable_remaining}
                        made_progress = False

                        for item in proposed:
                            if not isinstance(item, Mapping):
                                continue
                            idx = item.get("index")
                            action = str(item.get("action") or "").strip()
                            key_or_val = item.get("key_or_value")

                            if not isinstance(idx, int) or isinstance(idx, bool):
                                continue
                            if idx not in remaining_by_idx:
                                continue

                            if action == "skip":
                                skipped_by_llm.add(idx)
                                continue

                            if actions_taken >= max_actions_per_job:
                                action_cap_exceeded = True
                                break

                            if action not in {"fill_profile_key", "select_option", "upload_resume"}:
                                continue

                            ctrl = remaining_by_idx[idx]
                            spec = self._ctrl_spec(ctrl)

                            if _check_never_auto_fill(spec, self.profile) is not None:
                                paused_indices.add(idx)
                                continue

                            if self._is_live_dom_submit_or_unsafe(page, idx):
                                continue

                            if action == "upload_resume":
                                if ctrl.get("input_type") != "file" or _is_cover_letter_field(ctrl):
                                    continue
                                loc = self._control_locator(page, ctrl)
                                if upload_resume(page, loc, pdf_path):
                                    report.resume_uploaded = True
                                    handled_indices.add(idx)
                                    actions_taken += 1
                                    made_progress = True
                                continue

                            if not isinstance(key_or_val, str) or _is_sentinel(key_or_val):
                                continue
                            key_or_val_clean = key_or_val.strip()
                            if not key_or_val_clean:
                                continue

                            if action == "fill_profile_key":
                                if ctrl.get("input_type") == "file":
                                    continue
                                if key_or_val_clean not in safe_profile_map:
                                    continue
                                resolved_val = safe_profile_map[key_or_val_clean]
                                if _is_sentinel(resolved_val) or not resolved_val.strip():
                                    continue
                                if self._fill_control(page, ctrl, resolved_val, pacing):
                                    handled_indices.add(idx)
                                    actions_taken += 1
                                    made_progress = True
                                    report.filled_fields.append(
                                        {
                                            "label": spec.label,
                                            "value": resolved_val,
                                            "highlight_for_review": True,
                                        }
                                    )
                            elif action == "select_option":
                                if ctrl.get("kind") not in {
                                    "select",
                                    "combobox",
                                    "radio_group",
                                    "checkbox",
                                }:
                                    continue
                                resolved_opt = safe_profile_map.get(
                                    key_or_val_clean, key_or_val_clean
                                )
                                if _is_sentinel(resolved_opt) or not str(resolved_opt).strip():
                                    continue
                                if self._fill_control(page, ctrl, str(resolved_opt), pacing):
                                    handled_indices.add(idx)
                                    actions_taken += 1
                                    made_progress = True
                                    report.filled_fields.append(
                                        {
                                            "label": spec.label,
                                            "value": str(resolved_opt),
                                            "highlight_for_review": True,
                                        }
                                    )

                        if action_cap_exceeded or not made_progress:
                            break

                # Log still-unmapped fields in report.unanswered_questions
                seen_unanswered: set[str] = {
                    _normalize_label(q.get("label", "")) for q in report.unanswered_questions
                }
                for ctrl in inventory:
                    idx = int(ctrl["index"])
                    if (
                        idx in paused_indices
                        or idx in handled_indices
                        or ctrl.get("input_type") == "file"
                    ):
                        continue
                    spec = self._ctrl_spec(ctrl)
                    if spec.label and _normalize_label(spec.label) not in seen_unanswered:
                        seen_unanswered.add(_normalize_label(spec.label))
                        report.unanswered_questions.append(
                            {"label": spec.label, "required": bool(spec.required)}
                        )

                self._auto_draft_and_inject(page, page, job, report)

                if step_idx + 1 >= max_wizard_steps:
                    break
                if not self._find_and_click_wizard_next(page):
                    break
                try:
                    page.wait_for_timeout(350)
                    page.wait_for_selector("form, input, textarea, select", timeout=3000)
                except Exception:
                    pass

            report.page_status = "ready"
            if action_cap_exceeded:
                self._run_clean_fallback(page, job_id, pdf_path, report, tag="custom_ai_cap")
            return report
        except Exception as exc:
            report.page_status = "error"
            report.error_message = str(exc)
            self._run_clean_fallback(page, job_id, pdf_path, report, tag="custom_ai_error")
            return report
