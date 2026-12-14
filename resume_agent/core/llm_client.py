"""Headless Antigravity CLI text-only LLM client wrapper and JSON fence helpers."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from typing import Any, Callable, Optional

from resume_agent.core import ops_utils


def strip_json_fences(raw_text: str) -> str:
    """Strips optional surrounding markdown code fences from an LLM JSON response."""
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


_strip_json_fences = strip_json_fences


def _parse_stream_json_output(stdout_text: str) -> tuple[Optional[dict[str, Any]], bool]:
    """
    Parses NDJSON lines emitted by `agy --output-format stream-json`.
    Returns `(last_result_payload, parsed_any_json)`.
    """
    last_result: Optional[dict[str, Any]] = None
    parsed_any = False
    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        parsed_any = True
        if obj.get("event") == "result" and isinstance(obj.get("result"), dict):
            last_result = obj["result"]
    return last_result, parsed_any


class LLMClientError(RuntimeError):
    """Raised when an LLM invocation fails, is misconfigured, or returns empty output."""


class LLMTimeoutError(LLMClientError):
    """Raised when an LLM CLI invocation exceeds its configured timeout."""


class LLMClient:
    """Thin text-in / text-out wrapper around headless Antigravity CLI (`agy`)."""

    def __init__(
        self,
        *,
        cli_command: str = "agy",
        model: str = "gemini-4-hydrogen-low",
        timeout_sec: int | float = 90,
        runner: Optional[Callable[[str], str]] = None,
    ) -> None:
        if not isinstance(cli_command, str) or not cli_command.strip():
            raise ValueError("cli_command must be a non-empty string.")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string.")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)) or timeout_sec <= 0:
            raise ValueError("timeout_sec must be a positive number.")

        self.cli_command = cli_command.strip()
        self.model = model.strip()
        self.timeout_sec = timeout_sec
        self.runner = runner

    def complete(self, prompt: str) -> str:
        """Runs a single text completion prompt and returns stripped response text."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise LLMClientError("Prompt must be a non-empty string.")

        if self.runner is not None:
            try:
                raw = self.runner(prompt)
            except subprocess.TimeoutExpired as exc:
                raise LLMTimeoutError(f"LLM runner timed out after {self.timeout_sec}s.") from exc
            except TimeoutError as exc:
                raise LLMTimeoutError(f"LLM runner timed out: {exc}") from exc
            except LLMClientError:
                raise
            except Exception as exc:
                raise LLMClientError(f"LLM runner failed: {exc}") from exc

            if not isinstance(raw, str) or not raw.strip():
                raise LLMClientError("LLM runner returned an empty response.")
            return raw.strip()

        agy_exe = ops_utils.find_agy_executable(self.cli_command) or self.cli_command
        cmd = [
            agy_exe,
            "--model",
            self.model,
            "--sandbox",
            "--disable-slash-commands",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            f"--print-timeout={int(self.timeout_sec)}s",
        ]
        stream_input = (
            json.dumps(
                {"event": "user", "message": {"content": prompt}},
                ensure_ascii=False,
            )
            + "\n"
        )

        # Run inside an isolated empty temp directory so zero workspace files can ever be mutated.
        with tempfile.TemporaryDirectory() as temp_empty_dir:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=temp_empty_dir,
                    input=stream_input,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_sec,
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise LLMTimeoutError(
                    f"LLM CLI '{self.cli_command}' timed out after {self.timeout_sec}s."
                ) from exc
            except FileNotFoundError as exc:
                raise LLMClientError(
                    f"LLM CLI executable '{self.cli_command}' not found."
                ) from exc
            except OSError as exc:
                raise LLMClientError(
                    f"Failed to invoke LLM CLI '{self.cli_command}': {exc}"
                ) from exc

        result_payload, _parsed_any = _parse_stream_json_output(proc.stdout or "")
        stderr_clean = (proc.stderr or "").strip()

        if proc.returncode != 0:
            err_from_result = (
                str(result_payload.get("error") or "").strip()
                if isinstance(result_payload, dict)
                else ""
            )
            err_detail = err_from_result or stderr_clean or (proc.stdout or "").strip()
            snippet = err_detail[:400] if err_detail else "no error output"
            raise LLMClientError(
                f"LLM CLI '{self.cli_command}' exited with code {proc.returncode}: {snippet}"
            )

        if result_payload is not None:
            status = str(result_payload.get("status") or "").strip().upper()
            result_err = str(result_payload.get("error") or "").strip()
            if (status and status != "SUCCESS") or result_err:
                detail = result_err or stderr_clean or f"status={status or 'UNKNOWN'}"
                raise LLMClientError(
                    f"LLM CLI '{self.cli_command}' returned error ({status or 'ERROR'}): {detail[:400]}"
                )
            output = str(result_payload.get("response") or "").strip()
            if not output:
                if stderr_clean:
                    raise LLMClientError(
                        f"LLM CLI '{self.cli_command}' returned an empty response ({stderr_clean[:400]})."
                    )
                raise LLMClientError(f"LLM CLI '{self.cli_command}' returned an empty response.")
            return output

        if stderr_clean:
            raise LLMClientError(
                f"LLM CLI '{self.cli_command}' returned an empty response ({stderr_clean[:400]})."
            )
        raise LLMClientError(f"LLM CLI '{self.cli_command}' returned an empty response.")

    def generate(self, prompt: str) -> str:
        """Alias for complete(prompt)."""
        return self.complete(prompt)


def invoke_llm(llm_client: Any, prompt: str) -> str:
    """Invokes an LLMClient, `.complete`/`.generate` object, or plain callable."""
    if llm_client is None:
        raise LLMClientError("llm_client must not be None.")

    if not isinstance(prompt, str) or not prompt.strip():
        raise LLMClientError("Prompt must be a non-empty string.")

    complete_fn = getattr(llm_client, "complete", None)
    if callable(complete_fn):
        result = complete_fn(prompt)
    else:
        generate_fn = getattr(llm_client, "generate", None)
        if callable(generate_fn):
            result = generate_fn(prompt)
        elif callable(llm_client):
            result = llm_client(prompt)
        else:
            raise LLMClientError(
                "Unsupported llm_client: expected LLMClient, .complete/.generate method, or callable."
            )

    if not isinstance(result, str) or not result.strip():
        raise LLMClientError("LLM returned an empty response.")
    return result.strip()
