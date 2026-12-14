"""Shared thread-local pooled HTTP client and bounded retry helper."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

import requests as std_requests
from curl_cffi import requests as curl_requests

DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
RETRYABLE_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_ORIG_CURL_GET = curl_requests.get
_ORIG_CURL_POST = curl_requests.post
_ORIG_STD_GET = std_requests.get
_ORIG_STD_POST = std_requests.post

_THREAD_LOCAL = threading.local()


def _create_curl_session() -> Any:
    session = curl_requests.Session()
    headers = getattr(session, "headers", None)
    if isinstance(headers, dict) or hasattr(headers, "setdefault"):
        headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
    return session


def _create_std_session() -> std_requests.Session:
    session = std_requests.Session()
    session.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
    return session


def get_session(impersonate: Optional[str] = "chrome") -> Any:
    """Returns a thread-local pooled HTTP Session for curl_cffi or standard requests."""
    if impersonate:
        session = getattr(_THREAD_LOCAL, "curl_session", None)
        if session is None:
            session = _create_curl_session()
            _THREAD_LOCAL.curl_session = session
        return session

    session = getattr(_THREAD_LOCAL, "std_session", None)
    if session is None:
        session = _create_std_session()
        _THREAD_LOCAL.std_session = session
    return session


def check_response(resp: Any, url: str) -> None:
    """Raises RuntimeError on HTTP >= 400 or delegates to raise_for_status when status_code is None."""
    status_code = getattr(resp, "status_code", None)
    if status_code is not None and status_code >= 400:
        raise RuntimeError(f"HTTP {status_code} from {url}")
    if status_code is None and hasattr(resp, "raise_for_status"):
        resp.raise_for_status()


def is_retryable_error(exc: Exception) -> bool:
    """Returns True for transient network/timeout errors and retryable HTTP status codes."""
    if isinstance(exc, ValueError):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if type(exc).__name__ in {"Timeout", "ConnectTimeout", "ReadTimeout", "ConnectionError"}:
        return True

    msg = str(exc)
    if msg.startswith("HTTP "):
        parts = msg.split(None, 2)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1]) in RETRYABLE_HTTP_STATUS_CODES
        return False

    resp_status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(resp_status, int):
        return resp_status in RETRYABLE_HTTP_STATUS_CODES

    msg_lower = msg.lower()
    return "timed out" in msg_lower or "curl: (28)" in msg_lower or "connection" in msg_lower


def request_with_retry(
    request_fn: Callable[[], Any],
    url: str,
    *,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
    raise_for_status: bool = True,
    sleep_fn: Optional[Callable[[float], Any]] = None,
) -> Any:
    """Executes an HTTP request with bounded exponential-backoff retry on transient failures."""
    sleeper = sleep_fn or time.sleep
    for attempt in range(max_retries + 1):
        try:
            resp = request_fn()
            if raise_for_status:
                check_response(resp, url)
            else:
                status_code = getattr(resp, "status_code", None)
                if (
                    attempt < max_retries
                    and isinstance(status_code, int)
                    and status_code in RETRYABLE_HTTP_STATUS_CODES
                ):
                    sleeper(base_delay_sec * (2**attempt))
                    continue
            return resp
        except Exception as exc:
            if attempt < max_retries and is_retryable_error(exc):
                sleeper(base_delay_sec * (2**attempt))
                continue
            raise


def _is_patched_method(requests_mod: Any, method_name: str) -> bool:
    if requests_mod is None:
        return False
    fn = getattr(requests_mod, method_name, None)
    if fn is None:
        return False
    if method_name == "get":
        return fn is not _ORIG_CURL_GET and fn is not _ORIG_STD_GET
    if method_name == "post":
        return fn is not _ORIG_CURL_POST and fn is not _ORIG_STD_POST
    return True


def http_request(
    method: str,
    url: str,
    *,
    requests_mod: Any = None,
    impersonate: Optional[str] = "chrome",
    timeout: float = DEFAULT_TIMEOUT_SEC,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
    raise_for_status: bool = True,
    sleep_fn: Optional[Callable[[float], Any]] = None,
    **kwargs: Any,
) -> Any:
    """Performs a pooled HTTP request with retry while preserving module-level monkeypatch seams."""
    method_norm = method.strip().lower()
    call_kwargs = dict(kwargs)
    call_kwargs["timeout"] = timeout
    if impersonate is not None and "impersonate" not in call_kwargs:
        call_kwargs["impersonate"] = impersonate

    if _is_patched_method(requests_mod, method_norm):
        target_fn = getattr(requests_mod, method_norm)
        do_call = lambda: target_fn(url, **call_kwargs)
    else:
        session = get_session(impersonate=impersonate)
        target_fn = getattr(session, method_norm)
        do_call = lambda: target_fn(url, **call_kwargs)

    return request_with_retry(
        do_call,
        url,
        max_retries=max_retries,
        base_delay_sec=base_delay_sec,
        raise_for_status=raise_for_status,
        sleep_fn=sleep_fn,
    )


def http_get(
    url: str,
    *,
    requests_mod: Any = None,
    impersonate: Optional[str] = "chrome",
    timeout: float = DEFAULT_TIMEOUT_SEC,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
    raise_for_status: bool = True,
    sleep_fn: Optional[Callable[[float], Any]] = None,
    **kwargs: Any,
) -> Any:
    """Performs a pooled HTTP GET request with bounded exponential backoff."""
    return http_request(
        "get",
        url,
        requests_mod=requests_mod,
        impersonate=impersonate,
        timeout=timeout,
        max_retries=max_retries,
        base_delay_sec=base_delay_sec,
        raise_for_status=raise_for_status,
        sleep_fn=sleep_fn,
        **kwargs,
    )


def http_post(
    url: str,
    *,
    requests_mod: Any = None,
    impersonate: Optional[str] = "chrome",
    timeout: float = DEFAULT_TIMEOUT_SEC,
    max_retries: int = 2,
    base_delay_sec: float = 0.5,
    raise_for_status: bool = True,
    sleep_fn: Optional[Callable[[float], Any]] = None,
    **kwargs: Any,
) -> Any:
    """Performs a pooled HTTP POST request with bounded exponential backoff."""
    return http_request(
        "post",
        url,
        requests_mod=requests_mod,
        impersonate=impersonate,
        timeout=timeout,
        max_retries=max_retries,
        base_delay_sec=base_delay_sec,
        raise_for_status=raise_for_status,
        sleep_fn=sleep_fn,
        **kwargs,
    )
