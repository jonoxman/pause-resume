from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

from resume_agent.apply.browser import (
    detect_page_signals,
    human_fill,
    save_error_screenshot,
    select_option_best_match,
    upload_resume,
)
from resume_agent.apply.field_mapper import FieldDecision, FieldSpec, map_field

LINKEDIN_ATS_TYPES = frozenset({"linkedin_easy_apply", "linkedin_external", "linkedin"})


@dataclass
class PrefillReport:
    job_db_id: int
    ats_type: str
    url: str
    page_status: str = "ready"
    resume_uploaded: bool = False
    filled_fields: list[dict[str, Any]] = field(default_factory=list)
    paused_fields: list[dict[str, Any]] = field(default_factory=list)
    unanswered_questions: list[dict[str, Any]] = field(default_factory=list)
    knockout_warnings: list[str] = field(default_factory=list)
    screenshot_path: Optional[str] = None
    error_message: Optional[str] = None


def _host_matches(hostname: str, domain: str) -> bool:
    return hostname == domain or hostname.endswith(f".{domain}")


def is_linkedin_job(job: Mapping[str, Any]) -> bool:
    """
    Returns True for any LinkedIn job (by ats_type or canonical/apply URL hostname)
    so Patchright automation is strictly blocked.
    """
    ats = str(job.get("ats_type") or "").strip().lower()
    if ats in LINKEDIN_ATS_TYPES:
        return True
    for key in ("canonical_url", "apply_url"):
        raw = str(job.get(key) or "").strip()
        if not raw:
            continue
        try:
            host = (urlsplit(raw).hostname or "").lower()
        except ValueError:
            continue
        if host and _host_matches(host, "linkedin.com"):
            return True
    return False


def resolve_adapter_name(job: Mapping[str, Any]) -> str:
    """Resolves the adapter name for a job dict, forcing LinkedIn jobs to manual_assist."""
    if is_linkedin_job(job):
        return "manual_assist"
    ats = str(job.get("ats_type") or "").strip().lower()
    if ats in {"greenhouse", "lever", "ashby"}:
        return ats
    return "manual_assist"


def _normalize_label_key(label: str) -> str:
    """Normalizes a question label for matching live DOM fields during answer capture."""
    cleaned = re.sub(r"\s+", " ", str(label or "").strip())
    return cleaned.rstrip("*").strip().lower()


def _capture_from_target(target: Any, questions: Sequence[dict[str, Any]]) -> dict[str, str]:
    """Reads user-filled DOM values matching unanswered_questions labels from a Page or Frame."""
    labels = [str(q.get("label") or "").strip() for q in questions if str(q.get("label") or "").strip()]
    if not labels:
        return {}

    result = target.evaluate(
        """(targetLabels) => {
            const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().replace(/\\*+$/, '').trim().toLowerCase();
            const isVisible = (el) => {
                if (!el) return false;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                return el.getClientRects().length > 0;
            };
            const readControlValue = (el) => {
                if (!el) return '';
                const tag = (el.tagName || '').toLowerCase();
                const type = (el.getAttribute('type') || '').toLowerCase();
                if (tag === 'select') {
                    const opt = el.selectedOptions && el.selectedOptions[0];
                    if (!opt || !opt.value) return '';
                    return (opt.textContent || opt.value || '').replace(/\\s+/g, ' ').trim();
                }
                if (tag === 'input' && type === 'radio') {
                    const name = el.getAttribute('name');
                    const radios = name
                        ? Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(name)}"]`))
                        : [el];
                    const checked = radios.find((r) => r.checked);
                    if (!checked) return '';
                    if (checked.id) {
                        const lbl = document.querySelector(`label[for="${CSS.escape(checked.id)}"]`);
                        if (lbl) return (lbl.innerText || lbl.textContent || '').replace(/\\s+/g, ' ').trim();
                    }
                    const wrap = checked.closest('label');
                    if (wrap) return (wrap.innerText || wrap.textContent || '').replace(/\\s+/g, ' ').trim();
                    return (checked.value || '').trim();
                }
                if (tag === 'input' && type === 'checkbox') {
                    return el.checked ? 'Yes' : '';
                }
                if (tag === 'input' || tag === 'textarea') {
                    return (el.value || '').trim();
                }
                if (el.getAttribute('role') === 'combobox') {
                    const sv = el.closest('[class*="control"], [class*="select"], div')
                        ?.querySelector('[class*="singleValue"], .select__single-value');
                    if (sv) return (sv.innerText || sv.textContent || '').trim();
                    return (el.innerText || el.value || '').trim();
                }
                // Button group container
                const activeBtn = el.querySelector(
                    'button[aria-pressed="true"], button[aria-checked="true"], button.selected, button.active'
                );
                if (activeBtn) return (activeBtn.innerText || activeBtn.textContent || '').trim();
                return '';
            };

            const getLabelForControl = (el) => {
                if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
                const labelledBy = el.getAttribute('aria-labelledby');
                if (labelledBy) {
                    const ref = document.getElementById(labelledBy.split(/\\s+/)[0]);
                    if (ref) return ref.innerText || ref.textContent || '';
                }
                if (el.id) {
                    const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if (lbl) return lbl.innerText || lbl.textContent || '';
                }
                const wrap = el.closest('label');
                if (wrap) {
                    const clone = wrap.cloneNode(true);
                    clone.querySelectorAll('input, select, textarea').forEach((n) => n.remove());
                    return clone.innerText || clone.textContent || '';
                }
                const container = el.closest(
                    '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, [class*="form-group"]'
                );
                if (container) {
                    const lbl = container.querySelector(
                        'label, legend, .application-label, [class*="label"]'
                    );
                    if (lbl) return lbl.innerText || lbl.textContent || '';
                }
                return el.getAttribute('placeholder') || el.getAttribute('name') || '';
            };

            const controls = Array.from(
                document.querySelectorAll('input, textarea, select, [role="combobox"], [role="radiogroup"]')
            ).filter((el) => {
                const tag = el.tagName.toLowerCase();
                const type = (el.getAttribute('type') || '').toLowerCase();
                if (tag === 'input' && ['hidden', 'file', 'submit', 'button', 'reset', 'image'].includes(type)) {
                    return false;
                }
                return isVisible(el);
            });

            const out = {};
            for (const qLabel of targetLabels) {
                const targetKey = norm(qLabel);
                if (!targetKey) continue;
                let foundVal = '';
                for (const el of controls) {
                    const elKey = norm(getLabelForControl(el));
                    if (elKey && (elKey === targetKey || elKey.includes(targetKey) || targetKey.includes(elKey))) {
                        const v = readControlValue(el);
                        if (v) {
                            foundVal = v;
                            break;
                        }
                    }
                }
                if (!foundVal) {
                    // Check Yes/No button groups inside containers matching the label
                    const containers = Array.from(
                        document.querySelectorAll(
                            '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, div'
                        )
                    );
                    for (const container of containers) {
                        const lbl = container.querySelector('label, legend, .application-label, [class*="label"]');
                        if (!lbl) continue;
                        const elKey = norm(lbl.innerText || lbl.textContent || '');
                        if (elKey === targetKey || elKey.includes(targetKey)) {
                            const activeBtn = container.querySelector(
                                'button[aria-pressed="true"], button[aria-checked="true"], button.selected, button.active'
                            );
                            if (activeBtn) {
                                foundVal = (activeBtn.innerText || activeBtn.textContent || '').trim();
                                break;
                            }
                        }
                    }
                }
                if (foundVal) {
                    out[qLabel] = foundVal;
                }
            }
            return out;
        }""",
        labels,
    )
    return {str(k): str(v).strip() for k, v in (result or {}).items() if str(v).strip()}


def capture_filled_custom_answers(
    page: Any,
    unanswered_questions: Sequence[dict[str, Any]],
) -> dict[str, str]:
    """
    Reads the user's manually entered DOM values for previously unanswered custom questions
    before submission, returning {label: answer_text} for non-empty entries.
    """
    if page is None or not unanswered_questions:
        return {}

    collected: dict[str, str] = {}
    targets: list[Any] = [page]
    try:
        for frame in getattr(page, "frames", []) or []:
            if frame != getattr(page, "main_frame", None):
                targets.append(frame)
    except Exception:
        pass

    remaining = list(unanswered_questions)
    for target in targets:
        if not remaining:
            break
        try:
            partial = _capture_from_target(target, remaining)
        except Exception:
            continue
        for label, val in partial.items():
            if label not in collected and val:
                collected[label] = val
        collected_keys = {_normalize_label_key(k) for k in collected}
        remaining = [
            q for q in remaining if _normalize_label_key(q.get("label", "")) not in collected_keys
        ]
    return collected


class BaseATSAdapter:
    """Base class for Phase 3 ATS form pre-fill adapters (strictly HITL, never auto-submits)."""

    ats_name: str = "base"

    def __init__(
        self,
        profile: dict[str, Any],
        apply_config: dict[str, Any],
        reusable_answer_lookup: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.profile = profile or {}
        self.apply_config = apply_config or {}
        self.reusable_answer_lookup = reusable_answer_lookup

    def prefill(self, job: dict[str, Any], pdf_path: Path, page: Any = None) -> PrefillReport:
        raise NotImplementedError

    @staticmethod
    def capture_filled_custom_answers(
        page: Any,
        unanswered_questions: Sequence[dict[str, Any]],
    ) -> dict[str, str]:
        return capture_filled_custom_answers(page, unanswered_questions)

    def _pacing(self) -> dict[str, Any]:
        return dict(self.apply_config.get("pacing", {}))

    def _eligibility_guard(self) -> dict[str, Any]:
        return dict(self.apply_config.get("eligibility_guard", {}))

    def _screenshot_on_error(self, page: Any, job_db_id: int, tag: str = "error") -> Optional[str]:
        safety = self.apply_config.get("safety", {})
        if not safety.get("screenshot_on_error", True):
            return None
        return save_error_screenshot(
            page,
            job_db_id,
            safety.get("screenshot_dir", "data/apply_screenshots"),
            tag=tag,
        )

    def _resolve_target_url(self, job: Mapping[str, Any]) -> str:
        return str(job.get("apply_url") or job.get("canonical_url") or "").strip()

    def _inspect_signals(self, page: Any, target: Any = None) -> dict[str, Any]:
        guard = self._eligibility_guard()
        signals = detect_page_signals(page, guard)
        if target is not None and target is not page:
            frame_signals = detect_page_signals(target, guard)
            closed = list(dict.fromkeys(signals["closed_matches"] + frame_signals["closed_matches"]))
            knockout = list(
                dict.fromkeys(signals["knockout_warnings"] + frame_signals["knockout_warnings"])
            )
            signals = {
                "is_closed": bool(closed),
                "closed_matches": closed,
                "knockout_warnings": knockout,
            }
        return signals

    def _detect_blocker(self, target: Any) -> Optional[str]:
        """Checks for hard login walls or active CAPTCHA challenges when no form controls are present."""
        try:
            info = target.evaluate(
                """() => {
                    const controls = document.querySelectorAll(
                        'form input:not([type="hidden"]), form textarea, form select, [role="combobox"]'
                    ).length;
                    const text = ((document.body && document.body.innerText) || '').toLowerCase();
                    const hasCaptchaChallenge = Boolean(
                        document.querySelector(
                            'iframe[src*="recaptcha/api2/bframe"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
                        )
                    );
                    return { controls, text, hasCaptchaChallenge };
                }"""
            )
        except Exception:
            return None

        controls = int(info.get("controls") or 0)
        text = str(info.get("text") or "")
        if info.get("hasCaptchaChallenge") and controls == 0:
            return "captcha_or_blocked"
        if controls == 0 and any(
            phrase in text
            for phrase in ("sign in to apply", "log in to apply", "create an account to apply")
        ):
            return "login_required"
        return None

    def _find_resume_file_input(
        self,
        target: Any,
        preferred_selectors: Sequence[str] = (),
    ) -> Any:
        """
        Finds the resume/CV file input on the page or frame, explicitly avoiding cover-letter
        file inputs.
        """
        for selector in preferred_selectors:
            loc = target.locator(selector)
            if loc.count() > 0:
                return loc.first

        idx = target.evaluate(
            """() => {
                const inputs = Array.from(document.querySelectorAll('input[type="file"]'));
                const describe = (el) => {
                    const parts = [
                        el.id || '',
                        el.name || '',
                        el.getAttribute('aria-label') || '',
                        el.getAttribute('data-field') || '',
                    ];
                    if (el.id) {
                        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (lbl) parts.push(lbl.innerText || lbl.textContent || '');
                    }
                    const container = el.closest('label, .field, .application-question, [class*="field"], [class*="resume"], div');
                    if (container) parts.push(container.innerText || container.textContent || '');
                    return parts.join(' ').toLowerCase();
                };
                for (let i = 0; i < inputs.length; i++) {
                    const desc = describe(inputs[i]);
                    if (desc.includes('cover letter') || desc.includes('cover_letter')) continue;
                    if (desc.includes('resume') || desc.includes('cv')) return i;
                }
                for (let i = 0; i < inputs.length; i++) {
                    const desc = describe(inputs[i]);
                    if (!desc.includes('cover letter') && !desc.includes('cover_letter')) return i;
                }
                return -1;
            }"""
        )
        if isinstance(idx, int) and idx >= 0:
            return target.locator("input[type='file']").nth(idx)
        return None

    def _extract_controls(self, target: Any) -> list[dict[str, Any]]:
        """
        Inspects visible form controls in DOM order, assigns a deterministic data-ae-idx
        marker for targeting, and returns normalized descriptors for FieldSpec creation.
        """
        return target.evaluate(
            """() => {
                const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    return el.getClientRects().length > 0;
                };
                const getLabel = (el) => {
                    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
                    const labelledBy = el.getAttribute('aria-labelledby');
                    if (labelledBy) {
                        const firstId = labelledBy.split(/\\s+/)[0];
                        const ref = firstId ? document.getElementById(firstId) : null;
                        if (ref) return clean(ref.innerText || ref.textContent);
                    }
                    if (el.id) {
                        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (lbl) return clean(lbl.innerText || lbl.textContent);
                    }
                    const wrapLabel = el.closest('label');
                    if (wrapLabel) {
                        const clone = wrapLabel.cloneNode(true);
                        clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
                        const txt = clean(clone.innerText || clone.textContent);
                        if (txt) return txt;
                    }
                    const container = el.closest(
                        '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, [class*="form-group"], [class*="form-field"]'
                    );
                    if (container) {
                        const lbl = container.querySelector(
                            'label, legend, .application-label, [class*="label"]'
                        );
                        if (lbl) return clean(lbl.innerText || lbl.textContent);
                    }
                    return clean(el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '');
                };
                const isRequired = (el, rawLabel) => {
                    if (el.required || el.getAttribute('aria-required') === 'true') return true;
                    if ((rawLabel || '').includes('*')) return true;
                    const container = el.closest(
                        '.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset'
                    );
                    if (container && container.querySelector('.required, [class*="required"]')) return true;
                    return false;
                };

                // Clear old tags
                document.querySelectorAll('[data-ae-idx]').forEach((n) => n.removeAttribute('data-ae-idx'));

                const visited = new Set();
                const visitedRadioNames = new Set();
                const descriptors = [];
                let nextIdx = 0;

                // 1. Detect ARIA/React-Select comboboxes first so inner <input> isn't treated as plain text
                const comboboxes = Array.from(document.querySelectorAll('[role="combobox"]'));
                for (const cb of comboboxes) {
                    if (!isVisible(cb) || visited.has(cb)) continue;
                    visited.add(cb);
                    const innerInput = cb.tagName.toLowerCase() === 'input'
                        ? cb
                        : cb.querySelector('input');
                    if (innerInput) visited.add(innerInput);
                    const labelEl = innerInput || cb;
                    const rawLabel = getLabel(labelEl) || getLabel(cb);
                    const idx = nextIdx++;
                    cb.setAttribute('data-ae-idx', String(idx));
                    descriptors.push({
                        idx,
                        kind: 'combobox',
                        label: rawLabel.replace(/\\*+$/, '').trim(),
                        name: labelEl.getAttribute('name') || cb.getAttribute('name') || '',
                        field_id: labelEl.id || cb.id || '',
                        placeholder: labelEl.getAttribute('placeholder') || '',
                        input_type: 'select',
                        required: isRequired(labelEl, rawLabel),
                        options: [],
                        radio_name: '',
                    });
                }

                // 2. Detect Ashby/custom Yes-No button groups (non-submit buttons inside a field container)
                const groupContainers = Array.from(
                    document.querySelectorAll(
                        '[class*="fieldEntry"], [class*="field-entry"], [class*="question"], .application-question, fieldset, [role="radiogroup"]'
                    )
                );
                for (const container of groupContainers) {
                    if (!isVisible(container)) continue;
                    if (container.querySelector('input, select, textarea')) continue;
                    const buttons = Array.from(container.querySelectorAll('button')).filter((b) => {
                        if (!isVisible(b)) return false;
                        const t = (b.getAttribute('type') || 'button').toLowerCase();
                        if (t === 'submit' || t === 'reset') return false;
                        const txt = clean(b.innerText || b.textContent).toLowerCase();
                        if (!txt || txt.includes('submit') || txt.includes('apply for')) return false;
                        return true;
                    });
                    if (buttons.length >= 2 && buttons.length <= 6) {
                        const lblEl = container.querySelector('label, legend, .application-label, [class*="label"]');
                        const rawLabel = lblEl ? clean(lblEl.innerText || lblEl.textContent) : '';
                        if (!rawLabel) continue;
                        const idx = nextIdx++;
                        container.setAttribute('data-ae-idx', String(idx));
                        buttons.forEach((b) => visited.add(b));
                        descriptors.push({
                            idx,
                            kind: 'button_group',
                            label: rawLabel.replace(/\\*+$/, '').trim(),
                            name: '',
                            field_id: container.id || '',
                            placeholder: '',
                            input_type: 'radio',
                            required: isRequired(container, rawLabel),
                            options: buttons.map((b) => clean(b.innerText || b.textContent)),
                            radio_name: '',
                        });
                    }
                }

                // 3. Standard inputs, textareas, selects, and radio groups in DOM order
                const elements = Array.from(document.querySelectorAll('input, textarea, select'));
                for (const el of elements) {
                    if (visited.has(el) || !isVisible(el)) continue;
                    const tag = el.tagName.toLowerCase();
                    const type = (el.getAttribute('type') || (tag === 'textarea' ? 'textarea' : 'text')).toLowerCase();
                    if (tag === 'input' && ['hidden', 'file', 'submit', 'button', 'reset', 'image'].includes(type)) {
                        continue;
                    }

                    if (tag === 'input' && type === 'radio') {
                        const rName = el.getAttribute('name') || '';
                        const groupKey = rName || `anon_${nextIdx}`;
                        if (rName && visitedRadioNames.has(rName)) continue;
                        if (rName) visitedRadioNames.add(rName);

                        const radios = rName
                            ? Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(rName)}"]`))
                            : [el];
                        radios.forEach((r) => visited.add(r));

                        const container = el.closest(
                            'fieldset, [role="radiogroup"], .application-question, .field, [class*="fieldEntry"], [class*="question"]'
                        );
                        let rawLabel = '';
                        if (container) {
                            const lbl = container.querySelector('legend, .application-label, [class*="question-label"], label');
                            if (lbl && !lbl.querySelector('input[type="radio"]')) {
                                rawLabel = clean(lbl.innerText || lbl.textContent);
                            }
                        }
                        if (!rawLabel) rawLabel = getLabel(el);

                        const optLabels = radios.map((r) => {
                            if (r.id) {
                                const l = document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                                if (l) return clean(l.innerText || l.textContent);
                            }
                            const wl = r.closest('label');
                            if (wl) return clean(wl.innerText || wl.textContent);
                            return clean(r.value || '');
                        }).filter(Boolean);

                        const idx = nextIdx++;
                        el.setAttribute('data-ae-idx', String(idx));
                        descriptors.push({
                            idx,
                            kind: 'radio_group',
                            label: rawLabel.replace(/\\*+$/, '').trim() || rName,
                            name: rName,
                            field_id: el.id || '',
                            placeholder: '',
                            input_type: 'radio',
                            required: radios.some((r) => isRequired(r, rawLabel)),
                            options: optLabels,
                            radio_name: rName,
                        });
                        continue;
                    }

                    visited.add(el);
                    const rawLabel = getLabel(el);
                    const options = tag === 'select'
                        ? Array.from(el.options || [])
                            .filter((o) => !o.disabled && o.value !== '')
                            .map((o) => clean(o.textContent))
                            .filter(Boolean)
                        : [];

                    const idx = nextIdx++;
                    el.setAttribute('data-ae-idx', String(idx));
                    descriptors.push({
                        idx,
                        kind: tag === 'select' ? 'select' : (type === 'checkbox' ? 'checkbox' : 'text'),
                        label: rawLabel.replace(/\\*+$/, '').trim(),
                        name: el.getAttribute('name') || '',
                        field_id: el.id || '',
                        placeholder: el.getAttribute('placeholder') || '',
                        input_type: tag === 'select' ? 'select' : (tag === 'textarea' ? 'textarea' : type),
                        required: isRequired(el, rawLabel),
                        options,
                        radio_name: '',
                    });
                }

                return descriptors;
            }"""
        )

    def _fill_extracted_controls(
        self,
        page: Any,
        target: Any,
        job: Mapping[str, Any],
        report: PrefillReport,
    ) -> None:
        """Maps every extracted control with field_mapper and fills/pauses/logs safely."""
        pacing = self._pacing()
        job_location = job.get("location")
        controls = self._extract_controls(target)

        for ctrl in controls:
            label = str(ctrl.get("label") or ctrl.get("name") or ctrl.get("field_id") or "").strip()
            spec = FieldSpec(
                label=label,
                name=str(ctrl.get("name") or ""),
                field_id=str(ctrl.get("field_id") or ""),
                placeholder=str(ctrl.get("placeholder") or ""),
                input_type=str(ctrl.get("input_type") or "text"),
                required=bool(ctrl.get("required", False)),
                options=list(ctrl.get("options") or []),
            )
            decision: FieldDecision = map_field(
                spec,
                self.profile,
                reusable_answer_lookup=self.reusable_answer_lookup,
                job_location=job_location,
            )

            if decision.action == "PAUSE_FOR_HUMAN":
                report.paused_fields.append({"label": label, "reason": decision.reason})
                continue

            if decision.action == "UNANSWERED_CUSTOM":
                report.unanswered_questions.append(
                    {"label": label, "required": bool(spec.required)}
                )
                continue

            if decision.action == "SKIP" or not decision.value:
                continue

            # decision.action == "FILL"
            kind = ctrl.get("kind")
            idx = ctrl["idx"]
            if kind == "radio_group" and ctrl.get("radio_name"):
                radio_name = str(ctrl["radio_name"]).replace('"', '\\"')
                locator = target.locator(f'input[type="radio"][name="{radio_name}"]')
            else:
                locator = target.locator(f'[data-ae-idx="{idx}"]')

            if locator.count() == 0:
                continue

            filled_ok = False
            if kind in ("select", "combobox", "radio_group"):
                filled_ok = select_option_best_match(
                    page,
                    locator,
                    decision.value,
                    options=spec.options,
                )
            elif kind == "button_group":
                buttons = locator.locator("button")
                btn_labels = [
                    re.sub(r"\s+", " ", buttons.nth(i).inner_text().strip())
                    for i in range(buttons.count())
                ]
                # Exact or best-match click on non-submit button
                target_norm = _normalize_label_key(decision.value)
                chosen_i = None
                for i, b_lbl in enumerate(btn_labels):
                    if _normalize_label_key(b_lbl) == target_norm:
                        chosen_i = i
                        break
                if chosen_i is None:
                    for i, b_lbl in enumerate(btn_labels):
                        b_norm = _normalize_label_key(b_lbl)
                        if target_norm in b_norm or b_norm in target_norm:
                            chosen_i = i
                            break
                if chosen_i is not None:
                    buttons.nth(chosen_i).click()
                    filled_ok = True
            elif kind == "checkbox":
                val_low = decision.value.strip().lower()
                if val_low in ("yes", "true", "1", "checked"):
                    locator.first.check()
                    filled_ok = True
            else:
                human_fill(locator, decision.value, pacing)
                filled_ok = True

            if filled_ok:
                report.filled_fields.append(
                    {
                        "label": label,
                        "value": decision.value,
                        "highlight_for_review": bool(decision.highlight_for_review),
                    }
                )
            elif kind in ("select", "combobox", "radio_group", "button_group"):
                report.unanswered_questions.append(
                    {"label": label, "required": bool(spec.required)}
                )

    def _auto_draft_and_inject(
        self,
        page: Any,
        target: Any,
        job: Mapping[str, Any],
        report: PrefillReport,
    ) -> None:
        """
        When answer_drafting.auto_draft_on_apply is True, drafts answers for newly
        discovered unanswered_questions and injects them with [REVIEW] highlighting.
        Fails open gracefully if LLMClient, DB, or base_resume.tex is unavailable.
        """
        drafting_cfg = self.apply_config.get("answer_drafting")
        if not isinstance(drafting_cfg, Mapping) or not drafting_cfg.get("auto_draft_on_apply"):
            return
        if page is None or not report.unanswered_questions:
            return

        questions = [
            str(q.get("label") or "").strip()
            for q in report.unanswered_questions
            if str(q.get("label") or "").strip()
        ]
        if not questions:
            return

        job_db_id = int(job.get("id") or report.job_db_id or 0)
        if job_db_id <= 0:
            return

        try:
            import resume_agent.apply.answer_drafter as answer_drafter

            draft_resp = answer_drafter.draft_for_job(
                job_db_id,
                questions=questions,
                profile=self.profile,
                apply_config=self.apply_config,
            )
        except Exception:
            return

        results = draft_resp.get("results", []) or []
        paused_keys = {_normalize_label_key(p.get("label", "")) for p in report.paused_fields}
        answered_keys: set[str] = set()
        pacing = self._pacing()

        for item in results:
            q_text = str(item.get("question_text") or "").strip()
            status = str(item.get("status") or "").strip()
            ans_text = str(item.get("answer_text") or "").strip()
            if not q_text or not ans_text or status == "blocked_never_auto_fill":
                continue
            q_key = _normalize_label_key(q_text)
            if q_key in paused_keys:
                continue

            if self._inject_answer_by_label(page, target, q_text, ans_text, pacing):
                answered_keys.add(q_key)
                report.filled_fields.append(
                    {
                        "label": q_text,
                        "value": ans_text,
                        "highlight_for_review": True,
                    }
                )

        if answered_keys:
            report.unanswered_questions = [
                q
                for q in report.unanswered_questions
                if _normalize_label_key(q.get("label", "")) not in answered_keys
            ]

    def _inject_answer_by_label(
        self,
        page: Any,
        target: Any,
        label: str,
        value: str,
        pacing: dict[str, Any],
    ) -> bool:
        """Finds a matching non-submit, non-file control by label on target, fills it, and highlights it."""
        try:
            match_info = target.evaluate(
                """(targetLabel) => {
                    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().replace(/\\*+$/, '').trim().toLowerCase();
                    const isVisible = (el) => {
                        if (!el) return false;
                        const style = window.getComputedStyle(el);
                        if (style.display === 'none' || style.visibility === 'hidden') return false;
                        return el.getClientRects().length > 0;
                    };
                    const getLabel = (el) => {
                        if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
                        const labelledBy = el.getAttribute('aria-labelledby');
                        if (labelledBy) {
                            const ref = document.getElementById(labelledBy.split(/\\s+/)[0]);
                            if (ref) return ref.innerText || ref.textContent || '';
                        }
                        if (el.id) {
                            const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                            if (lbl) return lbl.innerText || lbl.textContent || '';
                        }
                        const wrap = el.closest('label');
                        if (wrap) {
                            const clone = wrap.cloneNode(true);
                            clone.querySelectorAll('input, select, textarea, button').forEach((n) => n.remove());
                            const txt = (clone.innerText || clone.textContent || '').trim();
                            if (txt) return txt;
                        }
                        const container = el.closest('.application-question, .field, [class*="fieldEntry"], [class*="question"], fieldset, [class*="form-group"], div');
                        if (container) {
                            const lbl = container.querySelector('label, legend, .application-label, [class*="label"]');
                            if (lbl && !lbl.contains(el)) return lbl.innerText || lbl.textContent || '';
                        }
                        return el.getAttribute('placeholder') || el.getAttribute('name') || '';
                    };
                    document.querySelectorAll('[data-autodraft-idx]').forEach((n) => n.removeAttribute('data-autodraft-idx'));
                    const targetKey = norm(targetLabel);
                    if (!targetKey) return null;

                    const controls = Array.from(document.querySelectorAll('input, textarea, select, [role="combobox"]'));
                    for (const el of controls) {
                        if (!isVisible(el)) continue;
                        const tag = (el.tagName || '').toLowerCase();
                        const type = (el.getAttribute('type') || '').toLowerCase();
                        if (tag === 'input' && ['hidden', 'file', 'submit', 'button', 'reset', 'image'].includes(type)) continue;
                        const elKey = norm(getLabel(el));
                        if (!elKey) continue;
                        if (elKey === targetKey || elKey.includes(targetKey) || targetKey.includes(elKey)) {
                            el.setAttribute('data-autodraft-idx', '1');
                            el.style.outline = '2px solid #f59e0b';
                            const kind = el.getAttribute('role') === 'combobox'
                                ? 'combobox'
                                : (tag === 'select' ? 'select' : (type === 'radio' ? 'radio_group' : (type === 'checkbox' ? 'checkbox' : 'text')));
                            const options = tag === 'select'
                                ? Array.from(el.options || []).filter((o) => !o.disabled && o.value !== '').map((o) => (o.textContent || '').replace(/\\s+/g, ' ').trim()).filter(Boolean)
                                : [];
                            return { kind, radio_name: type === 'radio' ? (el.getAttribute('name') || '') : '', options };
                        }
                    }
                    return null;
                }""",
                label,
            )
        except Exception:
            return False

        if not match_info:
            return False

        kind = match_info.get("kind")
        if kind == "radio_group" and match_info.get("radio_name"):
            r_name = str(match_info["radio_name"]).replace('"', '\\"')
            locator = target.locator(f'input[type="radio"][name="{r_name}"]')
        else:
            locator = target.locator('[data-autodraft-idx="1"]')

        if locator.count() == 0:
            return False

        if kind in ("select", "combobox", "radio_group"):
            return select_option_best_match(
                page,
                locator,
                value,
                options=list(match_info.get("options") or []),
            )
        if kind == "checkbox":
            if value.strip().lower() in ("yes", "true", "1", "checked"):
                locator.first.check()
                return True
            return False
        human_fill(locator, value, pacing)
        return True


def parse_structured_experience_and_education(
    profile: Mapping[str, Any],
    base_resume_path: Optional[Path] = None,
) -> dict[str, list[dict[str, str]]]:
    """
    Parses structured Work Experience and Education entries from user_data/base_resume.tex
    merged with profile.yaml for repeatable multi-step portal form sections.
    """
    from resume_agent.core import config_loader
    from resume_agent.ops import init_workspace

    experiences: list[dict[str, str]] = []
    educations: list[dict[str, str]] = []

    for exp in profile.get("experience") or []:
        if isinstance(exp, Mapping):
            experiences.append(
                {
                    "employer": str(exp.get("employer") or exp.get("company") or "").strip(),
                    "title": str(exp.get("title") or exp.get("role") or "").strip(),
                    "start_date": str(exp.get("start_date") or "").strip(),
                    "end_date": str(exp.get("end_date") or "").strip(),
                    "location": str(exp.get("location") or "").strip(),
                    "description": str(exp.get("description") or "").strip(),
                }
            )

    for edu in profile.get("education") or []:
        if isinstance(edu, Mapping):
            educations.append(
                {
                    "school": str(edu.get("institution") or edu.get("school") or "").strip(),
                    "degree": str(edu.get("degree") or "").strip(),
                    "field": str(edu.get("field") or edu.get("major") or "").strip(),
                    "graduation_date": str(edu.get("graduation_date") or "").strip(),
                    "location": str(edu.get("location") or "").strip(),
                }
            )

    resume_file = Path(base_resume_path) if base_resume_path else config_loader.get_default_base_resume_path()
    if resume_file.is_file():
        try:
            tex_text = resume_file.read_text(encoding="utf-8")
            if not educations:
                parsed = init_workspace.parse_base_resume(tex_text)
                for edu in parsed.get("education") or []:
                    educations.append(
                        {
                            "school": str(edu.get("institution") or "").strip(),
                            "degree": str(edu.get("degree") or "").strip(),
                            "field": str(edu.get("field") or "").strip(),
                            "graduation_date": str(edu.get("graduation_date") or "").strip(),
                            "location": str(edu.get("location") or "").strip(),
                        }
                    )

            if not experiences:
                stripped = init_workspace._strip_latex_comments(tex_text)
                doc_match = re.search(r"\\begin\{document\}", stripped)
                body = stripped[doc_match.end() :] if doc_match else stripped
                exp_sec = init_workspace._extract_header_section(
                    body, ("Experience", "Work Experience", "Professional Experience")
                )
                if exp_sec:
                    experiences.extend(_parse_latex_experience_section(exp_sec, init_workspace))
        except Exception:
            pass

    return {"experience": experiences, "education": educations}


def _parse_latex_experience_section(exp_section: str, init_mod: Any) -> list[dict[str, str]]:
    """Extracts structured employer/title/date/location/description blocks from a LaTeX Experience section."""
    entries: list[dict[str, str]] = []
    lines = [ln.strip() for ln in exp_section.splitlines() if ln.strip()]
    current: Optional[dict[str, Any]] = None
    in_bullets = False

    for line in lines:
        if line.startswith(("\\vspace", "\\begin{itemize}", "\\end{itemize}")):
            if line.startswith("\\begin{itemize}"):
                in_bullets = True
            elif line.startswith("\\end{itemize}"):
                in_bullets = False
            continue

        if line.startswith("\\item"):
            bullet = init_mod._clean_latex_inline(line[len("\\item") :].strip())
            if current is not None and bullet:
                current["bullets"].append(bullet)
            continue

        bf_match = re.search(r"\\textbf\{([^}]*)\}", line)
        if bf_match and not in_bullets:
            if current is not None and (current["employer"] or current["title"]):
                entries.append(
                    {
                        "employer": current["employer"],
                        "title": current["title"],
                        "start_date": current["start_date"],
                        "end_date": current["end_date"],
                        "location": current["location"],
                        "description": " ".join(current["bullets"]),
                    }
                )
            employer = init_mod._clean_latex_inline(bf_match.group(1))
            date_raw = ""
            if r"\hfill" in line:
                date_raw = init_mod._clean_latex_inline(line.split(r"\hfill", 1)[1])
            start_d, end_d = _split_date_range(date_raw)
            current = {
                "employer": employer,
                "title": "",
                "start_date": start_d,
                "end_date": end_d,
                "location": "",
                "bullets": [],
            }
            continue

        if current is not None and not current["title"] and not in_bullets:
            if r"\hfill" in line:
                left_raw, right_raw = line.split(r"\hfill", 1)
                current["title"] = init_mod._clean_latex_inline(left_raw)
                current["location"] = init_mod._clean_latex_inline(right_raw)
            else:
                current["title"] = init_mod._clean_latex_inline(line)

    if current is not None and (current["employer"] or current["title"]):
        entries.append(
            {
                "employer": current["employer"],
                "title": current["title"],
                "start_date": current["start_date"],
                "end_date": current["end_date"],
                "location": current["location"],
                "description": " ".join(current["bullets"]),
            }
        )
    return entries


def _split_date_range(raw: str) -> tuple[str, str]:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return "", ""
    parts = re.split(r"\s*(?:-|–|—|to)\s*", cleaned, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return cleaned, ""
