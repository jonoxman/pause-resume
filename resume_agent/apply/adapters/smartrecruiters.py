from __future__ import annotations

from typing import Any, Mapping

from resume_agent.apply.adapters.base import is_linkedin_job
from resume_agent.apply.adapters.custom_ai import CustomAIAdapter


class SmartRecruitersAdapter(CustomAIAdapter):
    """
    Bounded multi-step pre-fill adapter for SmartRecruiters application portals.
    Inherits deterministic field_mapper, structured Work/Education repeaters,
    multi-step wizard progression, auto-drafting, and strict never-submit gates.
    """

    ats_name = "smartrecruiters"

    def _is_entry_allowed(self, job: Mapping[str, Any]) -> bool:
        if is_linkedin_job(job):
            return False
        ats_type = str(job.get("ats_type") or "").strip().lower()
        if ats_type != "smartrecruiters":
            return False
        cfg = self._custom_ai_config()
        if cfg.get("enabled") is False:
            return False
        return True
