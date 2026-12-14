"""Unit tests for ARCH-08 (http_client), ARCH-06 (ats_providers), and ARCH-01 DB connection cleanup."""

from __future__ import annotations

import ast
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from resume_agent.core import http_client
from resume_agent.discovery import ats_classifier, ats_providers, discover_ats

EXPECTED_PROVIDERS = frozenset(
    {
        "greenhouse",
        "lever",
        "ashby",
        "workday",
        "smartrecruiters",
        "workable",
        "recruitee",
        "rippling",
        "pinpoint",
        "breezy",
        "personio",
        "teamtailor",
    }
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# ARCH-08: resume_agent.core.http_client
# ---------------------------------------------------------------------------


def test_http_client_thread_local_sessions_and_default_user_agent():
    s1 = http_client.get_session(impersonate="chrome")
    s2 = http_client.get_session(impersonate="chrome")
    assert s1 is s2
    assert s1.headers.get("User-Agent") == http_client.DEFAULT_USER_AGENT

    std1 = http_client.get_session(impersonate=None)
    std2 = http_client.get_session(impersonate=None)
    assert std1 is std2
    assert isinstance(std1, requests.Session)
    assert std1 is not s1
    assert std1.headers.get("User-Agent") == http_client.DEFAULT_USER_AGENT

    other_thread_sessions: list[tuple[object, object]] = []

    def _worker():
        other_thread_sessions.append(
            (
                http_client.get_session(impersonate="chrome"),
                http_client.get_session(impersonate=None),
            )
        )

    t = threading.Thread(target=_worker)
    t.start()
    t.join()

    other_curl, other_std = other_thread_sessions[0]
    assert other_curl is not s1
    assert other_std is not std1


def test_http_client_passes_default_timeout_and_impersonate(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=200)

    mock_mod = SimpleNamespace(get=fake_get)
    resp = http_client.http_get("https://example.com/jobs", requests_mod=mock_mod)

    assert resp.status_code == 200
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == "https://example.com/jobs"
    assert kwargs["timeout"] == http_client.DEFAULT_TIMEOUT_SEC
    assert kwargs["impersonate"] == "chrome"


@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
def test_http_client_retries_429_and_5xx_with_exponential_backoff(status_code):
    attempts = 0
    sleeps: list[float] = []

    def flaky_request():
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            return SimpleNamespace(status_code=status_code)
        return SimpleNamespace(status_code=200)

    resp = http_client.request_with_retry(
        flaky_request,
        "https://example.com/api",
        max_retries=2,
        base_delay_sec=0.5,
        sleep_fn=sleeps.append,
    )

    assert resp.status_code == 200
    assert attempts == 3
    assert sleeps == [0.5, 1.0]


def test_http_client_retries_transient_timeout_and_exhausts_bounded_retries():
    attempts = 0
    sleeps: list[float] = []

    def always_timeout():
        nonlocal attempts
        attempts += 1
        raise TimeoutError("Read timed out")

    with pytest.raises(TimeoutError):
        http_client.request_with_retry(
            always_timeout,
            "https://example.com/slow",
            max_retries=2,
            base_delay_sec=0.25,
            sleep_fn=sleeps.append,
        )

    assert attempts == 3
    assert sleeps == [0.25, 0.5]


def test_http_client_does_not_retry_non_retryable_4xx():
    attempts = 0
    sleeps: list[float] = []

    def not_found():
        nonlocal attempts
        attempts += 1
        return SimpleNamespace(status_code=404)

    with pytest.raises(RuntimeError, match="HTTP 404"):
        http_client.request_with_retry(
            not_found,
            "https://example.com/missing",
            max_retries=2,
            base_delay_sec=0.5,
            sleep_fn=sleeps.append,
        )

    assert attempts == 1
    assert sleeps == []


def test_http_client_raise_for_status_false_retries_and_returns_response():
    attempts = 0
    sleeps: list[float] = []

    def rate_limited_then_ok():
        nonlocal attempts
        attempts += 1
        return SimpleNamespace(status_code=429 if attempts == 1 else 200)

    resp = http_client.request_with_retry(
        rate_limited_then_ok,
        "https://example.com/rl",
        max_retries=2,
        base_delay_sec=0.5,
        raise_for_status=False,
        sleep_fn=sleeps.append,
    )

    assert resp.status_code == 200
    assert attempts == 2
    assert sleeps == [0.5]


# ---------------------------------------------------------------------------
# ARCH-06: resume_agent.discovery.ats_providers & delegation
# ---------------------------------------------------------------------------


def test_ats_providers_exposes_all_12_modules_and_parsers():
    assert set(ats_providers.PROVIDER_MODULES.keys()) == EXPECTED_PROVIDERS
    assert set(ats_providers.BOARD_JOB_PARSERS.keys()) == EXPECTED_PROVIDERS
    assert set(ats_providers.BOARD_PAYLOAD_PARSERS.keys()) == EXPECTED_PROVIDERS

    for name in EXPECTED_PROVIDERS:
        mod = ats_providers.get_provider(name)
        assert mod is ats_providers.PROVIDER_MODULES[name]
        assert callable(mod.build_board_url)
        assert callable(mod.parse_jobs)
        assert callable(mod.parse_board_payload)
        assert ats_providers.BOARD_JOB_PARSERS[name] is mod.parse_jobs
        assert ats_providers.BOARD_PAYLOAD_PARSERS[name] is mod.parse_board_payload

    with pytest.raises(ValueError, match="Unsupported ATS provider"):
        ats_providers.get_provider("unknown_ats")


def test_discover_ats_delegates_to_ats_providers_and_preserves_symbols():
    assert discover_ats._PARSERS is ats_providers.BOARD_JOB_PARSERS
    assert discover_ats._build_board_url({"ats": "greenhouse", "slug": "acme"}) == (
        ats_providers.build_board_url("greenhouse", "acme", region="global")
    )

    mock_build = MagicMock(return_value="https://mocked.example/board")
    orig = ats_providers.build_board_url
    try:
        ats_providers.build_board_url = mock_build
        url = discover_ats._build_board_url({"ats": "personio", "slug": "acme", "region": "de"})
        assert url == "https://mocked.example/board"
        mock_build.assert_called_once_with("personio", "acme", region="de")
    finally:
        ats_providers.build_board_url = orig

    expected_reexports = [
        "MAX_DESCRIPTION_CHARS",
        "_html_to_clean_text",
        "_clean_plain_text",
        "_parse_timestamp",
        "_match_workplace_text",
        "_normalize_workplace_type",
        "_format_raw_text",
        "_distinct_apply_url",
        "_parse_smartrecruiters_description",
        "_normalize_breezy_workplace",
        *[f"_parse_{name}_jobs" for name in EXPECTED_PROVIDERS],
    ]
    for sym in expected_reexports:
        assert hasattr(discover_ats, sym), f"discover_ats missing re-exported symbol {sym}"


def test_ats_classifier_delegates_to_ats_providers_and_preserves_symbols():
    assert ats_classifier._BOARD_PAYLOAD_PARSERS is ats_providers.BOARD_PAYLOAD_PARSERS
    assert ats_classifier._build_verify_url("lever", "acme", "global") == (
        ats_providers.build_board_url("lever", "acme", region="global")
    )

    mock_build = MagicMock(return_value="https://mocked.example/verify")
    orig = ats_providers.build_board_url
    try:
        ats_providers.build_board_url = mock_build
        url = ats_classifier._build_verify_url("ashby", "acme", "global")
        assert url == "https://mocked.example/verify"
        mock_build.assert_called_once_with("ashby", "acme", region="global")
    finally:
        ats_providers.build_board_url = orig

    expected_reexports = [
        "STRIP_QUERY_PARAMS",
        "normalize_url",
        "_xml_local_tag",
        "_xml_child_text",
        "_extract_breezy_workplace_label",
        "_extract_teamtailor_xml_location",
        *[f"_parse_{name}_board_payload" for name in EXPECTED_PROVIDERS],
    ]
    for sym in expected_reexports:
        assert hasattr(ats_classifier, sym), f"ats_classifier missing re-exported symbol {sym}"


# ---------------------------------------------------------------------------
# ARCH-01: no direct sqlite3.connect( in discover_ats.py or maintenance.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel_path",
    [
        "resume_agent/discovery/discover_ats.py",
        "resume_agent/ops/maintenance.py",
    ],
)
def test_no_direct_sqlite3_connect_calls(rel_path: str):
    source = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert "sqlite3.connect(" not in source

    tree = ast.parse(source, filename=rel_path)
    sqlite_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "connect"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "sqlite3"
    ]
    assert sqlite_calls == []

    imported_get_connection = any(
        isinstance(node, ast.ImportFrom)
        and node.module == "resume_agent.core.db.connection"
        and any(alias.name == "get_connection" for alias in node.names)
        for node in ast.walk(tree)
    )
    assert imported_get_connection
