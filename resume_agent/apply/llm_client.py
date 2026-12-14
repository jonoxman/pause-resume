"""Backwards-compatibility re-export shim for resume_agent.core.llm_client."""

from __future__ import annotations

import json
import subprocess
import tempfile

from resume_agent.core import ops_utils
from resume_agent.core.llm_client import (
    LLMClient,
    LLMClientError,
    LLMTimeoutError,
    _parse_stream_json_output,
    _strip_json_fences,
    invoke_llm,
    strip_json_fences,
)

__all__ = [
    "LLMClient",
    "LLMClientError",
    "LLMTimeoutError",
    "_parse_stream_json_output",
    "_strip_json_fences",
    "invoke_llm",
    "json",
    "ops_utils",
    "strip_json_fences",
    "subprocess",
    "tempfile",
]
