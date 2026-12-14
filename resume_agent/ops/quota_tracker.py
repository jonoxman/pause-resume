"""AI model quota tracker backed by `agy usage --json` and settings.yaml."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import subprocess
import threading
from typing import Any, Callable, Optional

import yaml

from resume_agent.core import config_loader, ops_utils

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gemini-4-hydrogen-low"
_FAMILY_LABELS: dict[str, str] = {
    "gemini": "Gemini Models",
    "claude_gpt": "Claude and GPT models",
}
_FAMILY_ORDER = ("gemini", "claude_gpt")

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, dict[str, Any]] = {}
_IN_FLIGHT_LOCK = threading.Lock()
_IN_FLIGHT_THREADS: dict[str, threading.Thread] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _classify_model_family(model_name: str) -> Optional[str]:
    lower = (model_name or "").strip().lower()
    if not lower:
        return None
    if "gemini" in lower:
        return "gemini"
    if "claude" in lower or "gpt" in lower:
        return "claude_gpt"
    return None


def _classify_group_name(group_name: str) -> Optional[str]:
    lower = (group_name or "").strip().lower()
    if not lower:
        return None
    if "gemini" in lower:
        return "gemini"
    if "claude" in lower or "gpt" in lower:
        return "claude_gpt"
    return None


def get_configured_model_families(
    settings_path: Optional[Path | str] = None,
) -> list[str]:
    """Inspects settings.yaml to return the ordered list of configured model families."""
    models: list[str] = []
    try:
        cfg = config_loader.load_settings(settings_path, missing_ok=True)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        logger.debug("Optional settings load for quota families skipped: %s", exc)
        cfg = {}

    if isinstance(cfg, dict):
        llm_cfg = cfg.get("llm")
        if isinstance(llm_cfg, dict):
            for key in (
                "default_model",
                "fit_model",
                "tailor_model",
                "tailor_fallback_model",
                "answer_drafting_model",
                "custom_site_assist_model",
            ):
                val = llm_cfg.get(key)
                if isinstance(val, str) and val.strip():
                    models.append(val.strip())

        pipe_cfg = cfg.get("pipeline")
        if isinstance(pipe_cfg, dict):
            for key in ("fit_model", "tailor_model", "tailor_fallback_model"):
                val = pipe_cfg.get(key)
                if isinstance(val, str) and val.strip():
                    models.append(val.strip())

        for section_key in ("answer_drafting", "custom_site_assist"):
            section = cfg.get(section_key)
            if isinstance(section, dict):
                val = section.get("model")
                if isinstance(val, str) and val.strip():
                    models.append(val.strip())

    if not models:
        models = [_DEFAULT_MODEL]

    found: set[str] = set()
    for model_name in models:
        family = _classify_model_family(model_name)
        if family:
            found.add(family)

    if not found:
        found.add("gemini")

    return [fam for fam in _FAMILY_ORDER if fam in found]


def _pct_from_fraction(raw: Any) -> Optional[int]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    pct = int(round(float(raw) * 100.0))
    return max(0, min(100, pct))


def _parse_json_groups(payload: Any) -> Optional[dict[str, dict[str, Any]]]:
    if not isinstance(payload, dict):
        return None

    raw_groups = None
    command = payload.get("command")
    if isinstance(command, dict) and isinstance(command.get("data"), dict):
        raw_groups = command["data"].get("groups")
    if raw_groups is None and isinstance(payload.get("data"), dict):
        raw_groups = payload["data"].get("groups")
    if raw_groups is None:
        raw_groups = payload.get("groups")

    if not isinstance(raw_groups, list):
        return None

    parsed: dict[str, dict[str, Any]] = {}
    for group in raw_groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "").strip()
        family = _classify_group_name(group_name)
        if not family:
            continue

        entry: dict[str, Any] = {
            "family": family,
            "label": _FAMILY_LABELS[family],
            "weekly_pct": None,
            "weekly_resets": None,
            "five_hour_pct": None,
            "five_hour_resets": None,
        }
        buckets = group.get("buckets")
        if isinstance(buckets, list):
            for bucket in buckets:
                if not isinstance(bucket, dict):
                    continue
                window = str(bucket.get("window") or "").strip().lower()
                bname = str(bucket.get("name") or "").strip().lower()
                pct = _pct_from_fraction(bucket.get("remaining_fraction"))
                reset_raw = bucket.get("reset_time")
                reset_str = (
                    reset_raw.strip()
                    if isinstance(reset_raw, str) and reset_raw.strip()
                    else None
                )
                if window == "weekly" or "weekly" in bname:
                    entry["weekly_pct"] = pct
                    entry["weekly_resets"] = reset_str
                elif window in ("5h", "five_hour") or "five hour" in bname or "5-hour" in bname:
                    entry["five_hour_pct"] = pct
                    entry["five_hour_resets"] = reset_str
        parsed[family] = entry

    return parsed


_PCT_RE = re.compile(r"(\d+)\s*%")


def _parse_text_groups(text: str) -> dict[str, dict[str, Any]]:
    parsed: dict[str, dict[str, Any]] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            continue
        group_name, metric_name, pct_raw = parts[0], parts[1], parts[2]
        reset_raw = parts[3] if len(parts) >= 4 else ""

        family = _classify_group_name(group_name)
        if not family:
            continue

        pct_match = _PCT_RE.search(pct_raw)
        pct = max(0, min(100, int(pct_match.group(1)))) if pct_match else None
        reset_str = reset_raw.strip() or None

        entry = parsed.setdefault(
            family,
            {
                "family": family,
                "label": _FAMILY_LABELS[family],
                "weekly_pct": None,
                "weekly_resets": None,
                "five_hour_pct": None,
                "five_hour_resets": None,
            },
        )
        metric_low = metric_name.lower()
        if "weekly" in metric_low:
            entry["weekly_pct"] = pct
            entry["weekly_resets"] = reset_str
        elif "five hour" in metric_low or "5h" in metric_low or "5-hour" in metric_low:
            entry["five_hour_pct"] = pct
            entry["five_hour_resets"] = reset_str

    return parsed


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
        shell=False,
    )


def _cache_key(settings_path: Optional[Path | str]) -> str:
    if settings_path is None:
        return "__default__"
    return str(Path(settings_path).resolve())


def clear_cache() -> None:
    """Clears the in-memory quota cache (intended for tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def refresh_quota(
    settings_path: Optional[Path | str] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> dict[str, Any]:
    """Queries `agy usage --json`, filters to configured model families, and updates cache."""
    configured_families = get_configured_model_families(settings_path)
    now_iso = _utc_now_iso()
    key = _cache_key(settings_path)

    if runner is None:
        agy_exe = ops_utils.find_agy_executable()
        if not agy_exe:
            result = {
                "ok": False,
                "updated_at": now_iso,
                "configured_families": configured_families,
                "groups": [],
                "error": "agy executable not found on PATH or in %LOCALAPPDATA%\\agy\\bin.",
            }
            with _CACHE_LOCK:
                _CACHE[key] = result
            return dict(result)
        cmd = [agy_exe, "usage", "--json"]
        exec_fn = _default_runner
    else:
        cmd = ["agy", "usage", "--json"]
        exec_fn = runner

    try:
        proc_res = exec_fn(cmd)
    except Exception as exc:
        result = {
            "ok": False,
            "updated_at": now_iso,
            "configured_families": configured_families,
            "groups": [],
            "error": f"Failed to execute agy usage: {exc}",
        }
        with _CACHE_LOCK:
            _CACHE[key] = result
        return dict(result)

    if isinstance(proc_res, str):
        rc = 0
        stdout = proc_res
        stderr = ""
    else:
        rc = getattr(proc_res, "returncode", 0)
        stdout = getattr(proc_res, "stdout", "") or ""
        stderr = getattr(proc_res, "stderr", "") or ""

    if rc not in (0, None) and not stdout.strip():
        err_msg = stderr.strip() or f"agy usage exited with code {rc}."
        result = {
            "ok": False,
            "updated_at": now_iso,
            "configured_families": configured_families,
            "groups": [],
            "error": err_msg,
        }
        with _CACHE_LOCK:
            _CACHE[key] = result
        return dict(result)

    parsed_by_family: Optional[dict[str, dict[str, Any]]] = None
    response_text_fallback = ""
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, ValueError, TypeError):
        payload = None

    if isinstance(payload, dict):
        parsed_by_family = _parse_json_groups(payload)
        if isinstance(payload.get("response"), str):
            response_text_fallback = payload["response"]

    if not parsed_by_family:
        text_source = response_text_fallback or stdout
        parsed_by_family = _parse_text_groups(text_source)

    if not parsed_by_family:
        err_detail = stderr.strip() or "Unable to parse quota output from agy usage."
        result = {
            "ok": False,
            "updated_at": now_iso,
            "configured_families": configured_families,
            "groups": [],
            "error": err_detail,
        }
        with _CACHE_LOCK:
            _CACHE[key] = result
        return dict(result)

    filtered_groups = [
        dict(parsed_by_family[fam])
        for fam in configured_families
        if fam in parsed_by_family
    ]
    result = {
        "ok": True,
        "updated_at": now_iso,
        "configured_families": configured_families,
        "groups": filtered_groups,
        "error": None,
    }
    with _CACHE_LOCK:
        _CACHE[key] = result
    return dict(result)


def get_quota(
    force_refresh: bool = False,
    settings_path: Optional[Path | str] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> dict[str, Any]:
    """Returns cached quota data or refreshes from `agy usage --json` when needed."""
    key = _cache_key(settings_path)
    if not force_refresh:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is not None:
                return dict(cached)
    return refresh_quota(settings_path=settings_path, runner=runner)


def refresh_quota_async(
    settings_path: Optional[Path | str] = None,
    runner: Optional[Callable[[list[str]], Any]] = None,
) -> threading.Thread:
    """Triggers a non-blocking background quota refresh, deduplicating in-flight refreshes."""
    key = _cache_key(settings_path)
    with _IN_FLIGHT_LOCK:
        existing = _IN_FLIGHT_THREADS.get(key)
        if existing is not None and existing.is_alive():
            return existing

        def _worker() -> None:
            try:
                refresh_quota(settings_path=settings_path, runner=runner)
            except Exception:
                pass
            finally:
                with _IN_FLIGHT_LOCK:
                    if _IN_FLIGHT_THREADS.get(key) is threading.current_thread():
                        _IN_FLIGHT_THREADS.pop(key, None)

        thread = threading.Thread(
            target=_worker,
            name="quota-refresh",
            daemon=True,
        )
        _IN_FLIGHT_THREADS[key] = thread
        thread.start()
        return thread
