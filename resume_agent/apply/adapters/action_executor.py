"""DOM control action execution helpers for CustomAIAdapter."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from resume_agent.apply.adapters.dom_snapshot import control_locator
from resume_agent.apply.browser import human_fill, select_option_best_match


def fill_control(
    page: Any,
    ctrl: Mapping[str, Any],
    value: str,
    pacing: dict[str, Any],
    *,
    select_fn: Callable[..., bool] = select_option_best_match,
    fill_fn: Callable[..., Any] = human_fill,
) -> bool:
    """Executes the appropriate Playwright action for a single form control."""
    locator = control_locator(page, ctrl)
    if locator.count() == 0:
        return False

    kind = ctrl.get("kind")
    if kind in ("select", "combobox", "radio_group"):
        return select_fn(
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

    fill_fn(locator, value, pacing)
    return True
