"""Unified registry of ATS board/job parser and URL-builder adapters."""

from __future__ import annotations

from typing import Any, Callable, Optional

from . import (
    ashby,
    breezy,
    greenhouse,
    lever,
    personio,
    pinpoint,
    recruitee,
    rippling,
    smartrecruiters,
    teamtailor,
    workable,
    workday,
)

PROVIDER_MODULES = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
    "workable": workable,
    "recruitee": recruitee,
    "rippling": rippling,
    "workday": workday,
    "pinpoint": pinpoint,
    "breezy": breezy,
    "personio": personio,
    "teamtailor": teamtailor,
}

BOARD_JOB_PARSERS: dict[str, Callable[..., list[dict[str, Any]]]] = {
    name: mod.parse_jobs for name, mod in PROVIDER_MODULES.items()
}

BOARD_PAYLOAD_PARSERS: dict[
    str, Callable[..., tuple[Optional[str], list[dict[str, str]]]]
] = {name: mod.parse_board_payload for name, mod in PROVIDER_MODULES.items()}


def get_provider(ats_type: str) -> Any:
    """Returns the provider adapter module for ats_type or raises ValueError."""
    key = ats_type.strip().lower() if isinstance(ats_type, str) else ""
    mod = PROVIDER_MODULES.get(key)
    if mod is None:
        raise ValueError(f"Unsupported ATS provider '{ats_type}'")
    return mod


def build_board_url(ats_type: str, slug: str, region: str = "global") -> str:
    """Builds the public board endpoint URL for the given ATS provider."""
    mod = get_provider(ats_type)
    region_norm = str(region or "global").strip().lower()
    return mod.build_board_url(slug.strip(), region=region_norm)
