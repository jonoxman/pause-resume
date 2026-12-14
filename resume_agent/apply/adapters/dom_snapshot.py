"""DOM inventory snapshot extraction and submit-control safety checks for CustomAIAdapter."""

from __future__ import annotations

from typing import Any, Mapping

SUBMIT_DOM_CHECK_JS = """(el) => {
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


def extract_dom_inventory(page: Any) -> list[dict[str, Any]]:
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
            const isSubmitControl = {SUBMIT_DOM_CHECK_JS};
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


def is_live_dom_submit_or_unsafe(page: Any, idx: int) -> bool:
    """Re-verifies live DOM element at [data-custom-ai-idx] before any mutation."""
    try:
        return bool(
            page.evaluate(
                f"""(targetIdx) => {{
                    const el = document.querySelector(`[data-custom-ai-idx="${{targetIdx}}"]`);
                    if (!el) return true;
                    const checker = {SUBMIT_DOM_CHECK_JS};
                    return checker(el);
                }}""",
                idx,
            )
        )
    except Exception:
        return True


def control_locator(page: Any, ctrl: Mapping[str, Any]) -> Any:
    """Returns a Playwright locator for a control from `extract_dom_inventory`."""
    if ctrl.get("kind") == "radio_group" and ctrl.get("radio_name"):
        radio_name = str(ctrl["radio_name"]).replace('"', '\\"')
        return page.locator(f'input[type="radio"][name="{radio_name}"]')
    return page.locator(f'[data-custom-ai-idx="{ctrl["index"]}"]')
