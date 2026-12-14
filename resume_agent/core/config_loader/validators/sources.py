"""Validation for sources.yaml configuration."""

from __future__ import annotations

import os
from typing import Any

from . import (
    ConfigValidationError,
    _is_int_not_bool,
    _is_number_not_bool,
    _require_bool,
    _require_dict,
    _require_str,
    _require_str_list,
)

ALLOWED_DISCOVERY_ATS = (
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
    "recruitee",
    "rippling",
    "workday",
    "pinpoint",
    "breezy",
    "personio",
    "teamtailor",
)
ALLOWED_BOARD_REGIONS = ("global", "eu")
DEFAULT_SEARCH_BACKENDS = ("yahoo", "duckduckgo", "brave", "startpage", "mojeek")

def _validate_sources_settings(settings_raw: Any, path_label: str) -> dict[str, Any]:
    settings = _require_dict(settings_raw, path_label)
    for key in ("request_timeout_sec", "ats_delay_sec", "resolve_aggregator_redirects", "max_job_age_days"):
        if key not in settings:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    timeout = settings["request_timeout_sec"]
    if not _is_number_not_bool(timeout) or timeout <= 0:
        raise ConfigValidationError(
            f"{path_label}.request_timeout_sec: expected positive number (> 0), got {timeout!r}."
        )

    delay = settings["ats_delay_sec"]
    if not _is_number_not_bool(delay) or delay < 0:
        raise ConfigValidationError(
            f"{path_label}.ats_delay_sec: expected non-negative number (>= 0), got {delay!r}."
        )

    _require_bool(settings["resolve_aggregator_redirects"], f"{path_label}.resolve_aggregator_redirects")

    max_age = settings["max_job_age_days"]
    if max_age is not None and (not _is_int_not_bool(max_age) or max_age <= 0):
        raise ConfigValidationError(
            f"{path_label}.max_job_age_days: expected positive integer (> 0) or null, got {max_age!r}."
        )

    if "ats_max_workers" in settings:
        workers = settings["ats_max_workers"]
        if not _is_int_not_bool(workers) or workers < 1:
            raise ConfigValidationError(
                f"{path_label}.ats_max_workers: expected positive integer (>= 1), got {workers!r}."
            )
    else:
        settings["ats_max_workers"] = 6

    if "prune_max_consecutive_errors" in settings:
        prune_errs = settings["prune_max_consecutive_errors"]
        if not _is_int_not_bool(prune_errs) or prune_errs < 1:
            raise ConfigValidationError(
                f"{path_label}.prune_max_consecutive_errors: expected positive integer (>= 1), got {prune_errs!r}."
            )
    else:
        settings["prune_max_consecutive_errors"] = 2

    if "prune_stale_days" in settings:
        stale_days = settings["prune_stale_days"]
        if stale_days is not None and (not _is_int_not_bool(stale_days) or stale_days < 1):
            raise ConfigValidationError(
                f"{path_label}.prune_stale_days: expected positive integer (>= 1) or null, got {stale_days!r}."
            )
    else:
        settings["prune_stale_days"] = 60

    if "workday_max_jobs" in settings:
        wd_max = settings["workday_max_jobs"]
        if not _is_int_not_bool(wd_max) or wd_max < 1:
            raise ConfigValidationError(
                f"{path_label}.workday_max_jobs: expected positive integer (>= 1), got {wd_max!r}."
            )
    else:
        settings["workday_max_jobs"] = 100

    return settings


def _validate_board_slug(slug: Any, ats: str, path_label: str) -> str:
    cleaned = _require_str(slug, f"{path_label}.slug")
    if ats == "workday":
        parts = cleaned.split("|")
        if len(parts) != 3 or any(not p.strip() or any(ch.isspace() for ch in p.strip()) for p in parts):
            raise ConfigValidationError(
                f"{path_label}.slug: Workday slug must be '{{tenant}}|{{instance}}|{{site}}', got {cleaned!r}."
            )
    return cleaned


def _validate_ats_board(entry: Any, path_label: str) -> dict[str, Any]:
    board = _require_dict(entry, path_label)
    for key in ("company", "ats", "slug"):
        if key not in board:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    _require_str(board["company"], f"{path_label}.company")
    ats = _require_str(board["ats"], f"{path_label}.ats")
    if ats not in ALLOWED_DISCOVERY_ATS:
        raise ConfigValidationError(
            f"{path_label}.ats: expected one of {ALLOWED_DISCOVERY_ATS}, got {ats!r}."
        )
    _validate_board_slug(board["slug"], ats, path_label)

    if "enabled" in board:
        _require_bool(board["enabled"], f"{path_label}.enabled")
    else:
        board["enabled"] = True

    if "pinned" in board:
        _require_bool(board["pinned"], f"{path_label}.pinned")
    else:
        board["pinned"] = True

    if "region" in board:
        region = _require_str(board["region"], f"{path_label}.region")
        if region not in ALLOWED_BOARD_REGIONS:
            raise ConfigValidationError(
                f"{path_label}.region: expected one of {ALLOWED_BOARD_REGIONS}, got {region!r}."
            )
    else:
        board["region"] = "global"

    return board


def _validate_proxies_list(raw_proxies: Any, path_label: str) -> list[str]:
    """Validates a proxy list of non-empty strings and strips surrounding whitespace."""
    items = _require_str_list(raw_proxies, path_label, allow_empty_list=True)
    return [item.strip() for item in items]


def _validate_jobspy_query(entry: Any, path_label: str) -> dict[str, Any]:
    query = _require_dict(entry, path_label)
    for key in ("name", "enabled", "sites", "search_term", "location", "is_remote", "results_wanted"):
        if key not in query:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    _require_str(query["name"], f"{path_label}.name")
    _require_bool(query["enabled"], f"{path_label}.enabled")
    _require_str_list(query["sites"], f"{path_label}.sites", allow_empty_list=False)
    _require_str(query["search_term"], f"{path_label}.search_term")
    _require_str(query["location"], f"{path_label}.location", allow_empty=True)

    if "country_indeed" in query and query["country_indeed"] is not None:
        _require_str(query["country_indeed"], f"{path_label}.country_indeed", allow_empty=True)

    _require_bool(query["is_remote"], f"{path_label}.is_remote")

    if "hours_old" in query and query["hours_old"] is not None:
        hours_old = query["hours_old"]
        if not _is_int_not_bool(hours_old) or hours_old <= 0:
            raise ConfigValidationError(
                f"{path_label}.hours_old: expected positive integer (> 0) or null, got {hours_old!r}."
            )

    results_wanted = query["results_wanted"]
    if not _is_int_not_bool(results_wanted) or results_wanted <= 0:
        raise ConfigValidationError(
            f"{path_label}.results_wanted: expected positive integer (> 0), got {results_wanted!r}."
        )

    if "linkedin_fetch_description" in query:
        _require_bool(query["linkedin_fetch_description"], f"{path_label}.linkedin_fetch_description")

    if "google_search_term" in query and query["google_search_term"] is not None:
        _require_str(query["google_search_term"], f"{path_label}.google_search_term")

    if "proxies" in query and query["proxies"] is not None:
        query["proxies"] = _validate_proxies_list(query["proxies"], f"{path_label}.proxies")

    if "linkedin_search_fallback" in query and query["linkedin_search_fallback"] is not None:
        _require_bool(query["linkedin_search_fallback"], f"{path_label}.linkedin_search_fallback")

    return query


def _validate_blocked_board(entry: Any, path_label: str) -> dict[str, Any]:
    """Validates a single blocked_boards entry with required ats/slug and optional region."""
    board = _require_dict(entry, path_label)
    for key in ("ats", "slug"):
        if key not in board:
            raise ConfigValidationError(f"{path_label}: missing required key '{key}'.")

    ats = _require_str(board["ats"], f"{path_label}.ats")
    if ats not in ALLOWED_DISCOVERY_ATS:
        raise ConfigValidationError(
            f"{path_label}.ats: expected one of {ALLOWED_DISCOVERY_ATS}, got {ats!r}."
        )
    _validate_board_slug(board["slug"], ats, path_label)

    if "region" in board:
        region = _require_str(board["region"], f"{path_label}.region")
        if region not in ALLOWED_BOARD_REGIONS:
            raise ConfigValidationError(
                f"{path_label}.region: expected one of {ALLOWED_BOARD_REGIONS}, got {region!r}."
            )

    return board


def _validate_board_harvesting(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates board_harvesting config and populates spec defaults for omitted sub-keys."""
    cfg = _require_dict(raw_cfg, path_label)

    bool_defaults = {
        "enabled": True,
        "harvest_from_db": True,
        "harvest_from_search": True,
        "require_prefilter_match_on_search": True,
    }
    for key, default_val in bool_defaults.items():
        if key in cfg:
            _require_bool(cfg[key], f"{path_label}.{key}")
        else:
            cfg[key] = default_val

    if "search_delay_sec" in cfg:
        delay = cfg["search_delay_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.search_delay_sec: expected non-negative number (>= 0), got {delay!r}."
            )
    else:
        cfg["search_delay_sec"] = 5

    for int_key, default_int in (("max_results_per_query", 25), ("max_new_boards_per_run", 40)):
        if int_key in cfg:
            val = cfg[int_key]
            if not _is_int_not_bool(val) or val <= 0:
                raise ConfigValidationError(
                    f"{path_label}.{int_key}: expected positive integer (> 0), got {val!r}."
                )
        else:
            cfg[int_key] = default_int

    if "search_backends" in cfg:
        raw_backends = _require_str_list(
            cfg["search_backends"],
            f"{path_label}.search_backends",
            allow_empty_list=False,
        )
        cfg["search_backends"] = [b.strip().lower() for b in raw_backends]
    else:
        cfg["search_backends"] = list(DEFAULT_SEARCH_BACKENDS)

    if "search_queries" in cfg:
        _require_str_list(cfg["search_queries"], f"{path_label}.search_queries", allow_empty_list=True)
    else:
        cfg["search_queries"] = []

    return cfg

_FORBIDDEN_SECRET_KEYS = (
    "api_key",
    "app_id",
    "app_key",
    "bearer_token",
    "token",
    "secret",
    "rapidapi_key",
)
_JSEARCH_DATE_POSTED = ("all", "today", "3days", "week", "month")


def _reject_literal_secret_keys(cfg: dict[str, Any], path_label: str) -> None:
    for bad_key in _FORBIDDEN_SECRET_KEYS:
        if bad_key in cfg and cfg[bad_key] not in (None, ""):
            raise ConfigValidationError(
                f"{path_label}.{bad_key}: literal credentials are prohibited in YAML; "
                "specify an environment variable name via the corresponding '*_env' key instead."
            )


def _default_public_feeds() -> dict[str, Any]:
    return {
        "enabled": False,
        "delay_between_requests_sec": 1.0,
        "himalayas": {
            "enabled": False,
            "queries": [],
            "country": "",
            "worldwide_only": False,
            "seniority": [],
            "limit": 50,
            "max_pages": 2,
            "api_key_env": "HIMALAYAS_API_KEY",
        },
        "remotive": {
            "enabled": False,
            "searches": [],
            "category": "",
            "limit": 100,
        },
        "jobicy": {
            "enabled": False,
            "tags": [],
            "geo": "",
            "industry": "",
            "count": 50,
        },
    }


def _validate_public_feeds(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates optional public_feeds section and populates defaults."""
    cfg = _require_dict(raw_cfg, path_label)
    defaults = _default_public_feeds()

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = True

    if "delay_between_requests_sec" in cfg:
        delay = cfg["delay_between_requests_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.delay_between_requests_sec: expected non-negative number (>= 0), got {delay!r}."
            )
        cfg["delay_between_requests_sec"] = float(delay)
    else:
        cfg["delay_between_requests_sec"] = defaults["delay_between_requests_sec"]

    # Himalayas
    if "himalayas" in cfg and cfg["himalayas"] is not None:
        h_cfg = _require_dict(cfg["himalayas"], f"{path_label}.himalayas")
        _reject_literal_secret_keys(h_cfg, f"{path_label}.himalayas")
        if "enabled" in h_cfg:
            _require_bool(h_cfg["enabled"], f"{path_label}.himalayas.enabled")
        else:
            h_cfg["enabled"] = True
        if "queries" in h_cfg and h_cfg["queries"] is not None:
            h_cfg["queries"] = [
                s.strip()
                for s in _require_str_list(h_cfg["queries"], f"{path_label}.himalayas.queries", allow_empty_list=True)
            ]
        else:
            h_cfg["queries"] = []
        if "country" in h_cfg and h_cfg["country"] is not None:
            h_cfg["country"] = _require_str(
                h_cfg["country"], f"{path_label}.himalayas.country", allow_empty=True
            ).strip()
        else:
            h_cfg["country"] = ""
        if "worldwide_only" in h_cfg:
            _require_bool(h_cfg["worldwide_only"], f"{path_label}.himalayas.worldwide_only")
        else:
            h_cfg["worldwide_only"] = False
        if "seniority" in h_cfg and h_cfg["seniority"] is not None:
            if isinstance(h_cfg["seniority"], str):
                cleaned_sen = h_cfg["seniority"].strip()
                h_cfg["seniority"] = [cleaned_sen] if cleaned_sen else []
            else:
                h_cfg["seniority"] = [
                    s.strip()
                    for s in _require_str_list(
                        h_cfg["seniority"], f"{path_label}.himalayas.seniority", allow_empty_list=True
                    )
                ]
        else:
            h_cfg["seniority"] = []
        if "limit" in h_cfg:
            lim = h_cfg["limit"]
            if not _is_int_not_bool(lim) or lim <= 0:
                raise ConfigValidationError(
                    f"{path_label}.himalayas.limit: expected positive integer (> 0), got {lim!r}."
                )
        else:
            h_cfg["limit"] = 50
        if "max_pages" in h_cfg:
            mp = h_cfg["max_pages"]
            if not _is_int_not_bool(mp) or mp < 1:
                raise ConfigValidationError(
                    f"{path_label}.himalayas.max_pages: expected integer >= 1, got {mp!r}."
                )
        else:
            h_cfg["max_pages"] = 2
        if "api_key_env" in h_cfg and h_cfg["api_key_env"] is not None:
            h_cfg["api_key_env"] = _require_str(
                h_cfg["api_key_env"], f"{path_label}.himalayas.api_key_env"
            ).strip()
        else:
            h_cfg["api_key_env"] = "HIMALAYAS_API_KEY"
        cfg["himalayas"] = h_cfg
    else:
        cfg["himalayas"] = defaults["himalayas"]

    # Remotive
    if "remotive" in cfg and cfg["remotive"] is not None:
        r_cfg = _require_dict(cfg["remotive"], f"{path_label}.remotive")
        if "enabled" in r_cfg:
            _require_bool(r_cfg["enabled"], f"{path_label}.remotive.enabled")
        else:
            r_cfg["enabled"] = True
        if "searches" in r_cfg and r_cfg["searches"] is not None:
            r_cfg["searches"] = [
                s.strip()
                for s in _require_str_list(r_cfg["searches"], f"{path_label}.remotive.searches", allow_empty_list=True)
            ]
        else:
            r_cfg["searches"] = []
        if "category" in r_cfg and r_cfg["category"] is not None:
            r_cfg["category"] = _require_str(
                r_cfg["category"], f"{path_label}.remotive.category", allow_empty=True
            ).strip()
        else:
            r_cfg["category"] = ""
        if "limit" in r_cfg and r_cfg["limit"] is not None:
            lim = r_cfg["limit"]
            if not _is_int_not_bool(lim) or lim <= 0:
                raise ConfigValidationError(
                    f"{path_label}.remotive.limit: expected positive integer (> 0) or null, got {lim!r}."
                )
        else:
            r_cfg["limit"] = 100
        cfg["remotive"] = r_cfg
    else:
        cfg["remotive"] = defaults["remotive"]

    # Jobicy
    if "jobicy" in cfg and cfg["jobicy"] is not None:
        j_cfg = _require_dict(cfg["jobicy"], f"{path_label}.jobicy")
        if "enabled" in j_cfg:
            _require_bool(j_cfg["enabled"], f"{path_label}.jobicy.enabled")
        else:
            j_cfg["enabled"] = True
        if "tags" in j_cfg and j_cfg["tags"] is not None:
            j_cfg["tags"] = [
                s.strip()
                for s in _require_str_list(j_cfg["tags"], f"{path_label}.jobicy.tags", allow_empty_list=True)
            ]
        else:
            j_cfg["tags"] = []
        if "geo" in j_cfg and j_cfg["geo"] is not None:
            j_cfg["geo"] = _require_str(j_cfg["geo"], f"{path_label}.jobicy.geo", allow_empty=True).strip()
        else:
            j_cfg["geo"] = ""
        if "industry" in j_cfg and j_cfg["industry"] is not None:
            j_cfg["industry"] = _require_str(
                j_cfg["industry"], f"{path_label}.jobicy.industry", allow_empty=True
            ).strip()
        else:
            j_cfg["industry"] = ""
        if "count" in j_cfg:
            cnt = j_cfg["count"]
            if not _is_int_not_bool(cnt) or not (1 <= cnt <= 100):
                raise ConfigValidationError(
                    f"{path_label}.jobicy.count: expected integer between 1 and 100, got {cnt!r}."
                )
        else:
            j_cfg["count"] = 50
        cfg["jobicy"] = j_cfg
    else:
        cfg["jobicy"] = defaults["jobicy"]

    return cfg


def _default_api_aggregators() -> dict[str, Any]:
    return {
        "enabled": False,
        "delay_between_requests_sec": 1.0,
        "adzuna": {
            "enabled": False,
            "app_id_env": "ADZUNA_APP_ID",
            "app_key_env": "ADZUNA_APP_KEY",
            "queries": [],
        },
        "jsearch": {
            "enabled": False,
            "api_key_env": "JSEARCH_API_KEY",
            "queries": [],
        },
    }


def _validate_adzuna_query(entry: Any, path_label: str) -> dict[str, Any]:
    q = _require_dict(entry, path_label)
    for req_key in ("name", "country", "what"):
        if req_key not in q:
            raise ConfigValidationError(f"{path_label}: missing required key '{req_key}'.")
    q["name"] = _require_str(q["name"], f"{path_label}.name").strip()
    q["country"] = _require_str(q["country"], f"{path_label}.country").strip().lower()
    q["what"] = _require_str(q["what"], f"{path_label}.what").strip()

    if "enabled" in q:
        _require_bool(q["enabled"], f"{path_label}.enabled")
    else:
        q["enabled"] = True

    if "where" in q and q["where"] is not None:
        q["where"] = _require_str(q["where"], f"{path_label}.where", allow_empty=True).strip()
    else:
        q["where"] = ""

    if "max_days_old" in q and q["max_days_old"] is not None:
        mdo = q["max_days_old"]
        if not _is_int_not_bool(mdo) or mdo <= 0:
            raise ConfigValidationError(
                f"{path_label}.max_days_old: expected positive integer (> 0) or null, got {mdo!r}."
            )
    else:
        q["max_days_old"] = None

    if "results_per_page" in q:
        rpp = q["results_per_page"]
        if not _is_int_not_bool(rpp) or not (1 <= rpp <= 50):
            raise ConfigValidationError(
                f"{path_label}.results_per_page: expected integer between 1 and 50, got {rpp!r}."
            )
    else:
        q["results_per_page"] = 50

    if "max_pages" in q:
        mp = q["max_pages"]
        if not _is_int_not_bool(mp) or mp < 1:
            raise ConfigValidationError(
                f"{path_label}.max_pages: expected integer >= 1, got {mp!r}."
            )
    else:
        q["max_pages"] = 1

    return q


def _validate_jsearch_query(entry: Any, path_label: str) -> dict[str, Any]:
    q = _require_dict(entry, path_label)
    for req_key in ("name", "query"):
        if req_key not in q:
            raise ConfigValidationError(f"{path_label}: missing required key '{req_key}'.")
    q["name"] = _require_str(q["name"], f"{path_label}.name").strip()
    q["query"] = _require_str(q["query"], f"{path_label}.query").strip()

    if "enabled" in q:
        _require_bool(q["enabled"], f"{path_label}.enabled")
    else:
        q["enabled"] = True

    if "date_posted" in q and q["date_posted"] is not None:
        dp = _require_str(q["date_posted"], f"{path_label}.date_posted").strip().lower()
        if dp not in _JSEARCH_DATE_POSTED:
            raise ConfigValidationError(
                f"{path_label}.date_posted: expected one of {_JSEARCH_DATE_POSTED}, got {dp!r}."
            )
        q["date_posted"] = dp
    else:
        q["date_posted"] = "week"

    if "remote_jobs_only" in q:
        _require_bool(q["remote_jobs_only"], f"{path_label}.remote_jobs_only")
    else:
        q["remote_jobs_only"] = False

    if "num_pages" in q:
        np = q["num_pages"]
        if not _is_int_not_bool(np) or np < 1:
            raise ConfigValidationError(
                f"{path_label}.num_pages: expected integer >= 1, got {np!r}."
            )
    else:
        q["num_pages"] = 1

    return q


def _validate_api_aggregators(raw_cfg: Any, path_label: str) -> dict[str, Any]:
    """Validates optional api_aggregators section; credentials must be env var names only."""
    cfg = _require_dict(raw_cfg, path_label)
    defaults = _default_api_aggregators()

    if "enabled" in cfg:
        _require_bool(cfg["enabled"], f"{path_label}.enabled")
    else:
        cfg["enabled"] = False

    if "delay_between_requests_sec" in cfg:
        delay = cfg["delay_between_requests_sec"]
        if not _is_number_not_bool(delay) or delay < 0:
            raise ConfigValidationError(
                f"{path_label}.delay_between_requests_sec: expected non-negative number (>= 0), got {delay!r}."
            )
        cfg["delay_between_requests_sec"] = float(delay)
    else:
        cfg["delay_between_requests_sec"] = defaults["delay_between_requests_sec"]

    if "adzuna" in cfg and cfg["adzuna"] is not None:
        az = _require_dict(cfg["adzuna"], f"{path_label}.adzuna")
        _reject_literal_secret_keys(az, f"{path_label}.adzuna")
        if "enabled" in az:
            _require_bool(az["enabled"], f"{path_label}.adzuna.enabled")
        else:
            az["enabled"] = False
        if "app_id_env" in az and az["app_id_env"] is not None:
            az["app_id_env"] = _require_str(az["app_id_env"], f"{path_label}.adzuna.app_id_env").strip()
        else:
            az["app_id_env"] = "ADZUNA_APP_ID"
        if "app_key_env" in az and az["app_key_env"] is not None:
            az["app_key_env"] = _require_str(az["app_key_env"], f"{path_label}.adzuna.app_key_env").strip()
        else:
            az["app_key_env"] = "ADZUNA_APP_KEY"
        if "queries" in az and az["queries"] is not None:
            if not isinstance(az["queries"], list):
                raise ConfigValidationError(
                    f"{path_label}.adzuna.queries: expected list, got {type(az['queries']).__name__}."
                )
            az["queries"] = [
                _validate_adzuna_query(item, f"{path_label}.adzuna.queries[{idx}]")
                for idx, item in enumerate(az["queries"])
            ]
        else:
            az["queries"] = []
        cfg["adzuna"] = az
    else:
        cfg["adzuna"] = defaults["adzuna"]

    if "jsearch" in cfg and cfg["jsearch"] is not None:
        js = _require_dict(cfg["jsearch"], f"{path_label}.jsearch")
        _reject_literal_secret_keys(js, f"{path_label}.jsearch")
        if "enabled" in js:
            _require_bool(js["enabled"], f"{path_label}.jsearch.enabled")
        else:
            js["enabled"] = False
        if "api_key_env" in js and js["api_key_env"] is not None:
            js["api_key_env"] = _require_str(js["api_key_env"], f"{path_label}.jsearch.api_key_env").strip()
        else:
            js["api_key_env"] = "JSEARCH_API_KEY"
        if "queries" in js and js["queries"] is not None:
            if not isinstance(js["queries"], list):
                raise ConfigValidationError(
                    f"{path_label}.jsearch.queries: expected list, got {type(js['queries']).__name__}."
                )
            js["queries"] = [
                _validate_jsearch_query(item, f"{path_label}.jsearch.queries[{idx}]")
                for idx, item in enumerate(js["queries"])
            ]
        else:
            js["queries"] = []
        cfg["jsearch"] = js
    else:
        cfg["jsearch"] = defaults["jsearch"]

    return cfg


def validate_sources_data(data: Any, source_label: str = "sources.yaml") -> dict[str, Any]:
    """Validates sources.yaml structure, ATS board entries, and JobSpy query definitions."""
    root = _require_dict(data, source_label)
    for sec in ("settings", "ats_boards", "jobspy_searches"):
        if sec not in root:
            raise ConfigValidationError(f"{source_label}: missing required section '{sec}'.")

    _validate_sources_settings(root["settings"], f"{source_label}.settings")

    boards = root["ats_boards"]
    if not isinstance(boards, list) or len(boards) == 0:
        raise ConfigValidationError(f"{source_label}.ats_boards: expected non-empty list of board mappings.")
    for idx, board in enumerate(boards):
        _validate_ats_board(board, f"{source_label}.ats_boards[{idx}]")

    if "blocked_boards" in root:
        blocked = root["blocked_boards"]
        if not isinstance(blocked, list):
            raise ConfigValidationError(
                f"{source_label}.blocked_boards: expected list, got {type(blocked).__name__}."
            )
        for idx, entry in enumerate(blocked):
            _validate_blocked_board(entry, f"{source_label}.blocked_boards[{idx}]")
    else:
        root["blocked_boards"] = []

    if "board_harvesting" in root:
        _validate_board_harvesting(root["board_harvesting"], f"{source_label}.board_harvesting")
    else:
        root["board_harvesting"] = {
            "enabled": False,
            "harvest_from_db": True,
            "harvest_from_search": False,
            "require_prefilter_match_on_search": True,
            "search_delay_sec": 5,
            "max_results_per_query": 25,
            "max_new_boards_per_run": 40,
            "search_backends": list(DEFAULT_SEARCH_BACKENDS),
            "search_queries": [],
        }

    jobspy = _require_dict(root["jobspy_searches"], f"{source_label}.jobspy_searches")
    for key in ("enabled", "delay_between_queries_sec", "queries"):
        if key not in jobspy:
            raise ConfigValidationError(f"{source_label}.jobspy_searches: missing required key '{key}'.")
    _require_bool(jobspy["enabled"], f"{source_label}.jobspy_searches.enabled")

    j_delay = jobspy["delay_between_queries_sec"]
    if not _is_number_not_bool(j_delay) or j_delay < 0:
        raise ConfigValidationError(
            f"{source_label}.jobspy_searches.delay_between_queries_sec: "
            f"expected non-negative number (>= 0), got {j_delay!r}."
        )

    if "proxies" not in jobspy or jobspy["proxies"] is None:
        jobspy["proxies"] = []
    else:
        jobspy["proxies"] = _validate_proxies_list(
            jobspy["proxies"], f"{source_label}.jobspy_searches.proxies"
        )

    for delay_key, default_delay in (("linkedin_delay_sec", 45.0), ("linkedin_jitter_sec", 20.0)):
        if delay_key in jobspy:
            val = jobspy[delay_key]
            if not _is_number_not_bool(val) or val < 0:
                raise ConfigValidationError(
                    f"{source_label}.jobspy_searches.{delay_key}: "
                    f"expected non-negative number (>= 0), got {val!r}."
                )
        else:
            jobspy[delay_key] = default_delay

    for bool_key, default_bool in (
        ("linkedin_circuit_breaker", True),
        ("linkedin_search_fallback", True),
    ):
        if bool_key in jobspy:
            _require_bool(jobspy[bool_key], f"{source_label}.jobspy_searches.{bool_key}")
        else:
            jobspy[bool_key] = default_bool

    if "linkedin_fallback_backends" in jobspy:
        raw_backends = _require_str_list(
            jobspy["linkedin_fallback_backends"],
            f"{source_label}.jobspy_searches.linkedin_fallback_backends",
            allow_empty_list=False,
        )
        jobspy["linkedin_fallback_backends"] = [b.strip().lower() for b in raw_backends]
    else:
        jobspy["linkedin_fallback_backends"] = list(DEFAULT_SEARCH_BACKENDS)

    queries = jobspy["queries"]
    if not isinstance(queries, list):
        raise ConfigValidationError(
            f"{source_label}.jobspy_searches.queries: expected list, got {type(queries).__name__}."
        )
    for idx, q in enumerate(queries):
        _validate_jobspy_query(q, f"{source_label}.jobspy_searches.queries[{idx}]")

    if "public_feeds" in root and root["public_feeds"] is not None:
        root["public_feeds"] = _validate_public_feeds(
            root["public_feeds"], f"{source_label}.public_feeds"
        )
    else:
        root["public_feeds"] = _default_public_feeds()

    if "api_aggregators" in root and root["api_aggregators"] is not None:
        root["api_aggregators"] = _validate_api_aggregators(
            root["api_aggregators"], f"{source_label}.api_aggregators"
        )
    else:
        root["api_aggregators"] = _default_api_aggregators()

    return root
