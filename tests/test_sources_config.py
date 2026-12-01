import copy
from pathlib import Path
import pytest

from resume_agent.core import config_loader
from resume_agent.core.config_loader import ConfigValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _minimal_valid_sources() -> dict:
    return {
        "settings": {
            "request_timeout_sec": 20,
            "ats_delay_sec": 0.75,
            "resolve_aggregator_redirects": True,
            "max_job_age_days": 30,
        },
        "ats_boards": [
            {
                "company": "Anthropic",
                "ats": "greenhouse",
                "slug": "anthropic",
                "enabled": True,
            },
            {
                "company": "Mistral AI",
                "ats": "lever",
                "slug": "mistral",
                "region": "eu",
            },
        ],
        "jobspy_searches": {
            "enabled": True,
            "delay_between_queries_sec": 12,
            "queries": [
                {
                    "name": "canada_ml_ai",
                    "enabled": True,
                    "sites": ["indeed", "linkedin"],
                    "search_term": "Machine Learning Engineer",
                    "location": "Canada",
                    "country_indeed": "Canada",
                    "is_remote": False,
                    "hours_old": 72,
                    "results_wanted": 20,
                    "linkedin_fetch_description": True,
                }
            ],
        },
    }


def test_real_sources_yaml_is_valid():
    template_data = config_loader.load_sources(
        PROJECT_ROOT / "templates" / "config" / "sources.example.yaml"
    )
    assert template_data["settings"]["request_timeout_sec"] > 0
    assert template_data["settings"]["ats_delay_sec"] >= 0
    assert template_data["settings"]["workday_max_jobs"] == 100
    assert len(template_data["ats_boards"]) >= 12
    assert len(template_data["board_harvesting"]["search_queries"]) >= 15
    assert template_data["public_feeds"]["enabled"] is True
    assert template_data["public_feeds"]["himalayas"]["enabled"] is True
    assert template_data["public_feeds"]["remotive"]["enabled"] is True
    assert template_data["public_feeds"]["jobicy"]["enabled"] is True
    assert template_data["api_aggregators"]["enabled"] is False
    assert template_data["api_aggregators"]["adzuna"]["enabled"] is False
    assert template_data["api_aggregators"]["jsearch"]["enabled"] is False
    all_template_sites = {
        site
        for q in template_data["jobspy_searches"]["queries"]
        for site in q["sites"]
    }
    assert "google" not in all_template_sites
    assert "zip_recruiter" not in all_template_sites
    assert {
        "indeed",
        "glassdoor",
        "linkedin",
        "seek",
        "hellowork",
        "bayt",
        "naukri",
        "bdjobs",
    }.issubset(all_template_sites)

    data = config_loader.validate_sources_data(
        {
            "settings": {
                "request_timeout_sec": 20,
                "ats_delay_sec": 0.75,
                "ats_max_workers": 6,
                "prune_max_consecutive_errors": 2,
                "prune_stale_days": 60,
                "resolve_aggregator_redirects": True,
                "max_job_age_days": 30,
            },
            "ats_boards": [
                {"company": "Anthropic", "ats": "greenhouse", "slug": "anthropic"},
                {"company": "Mistral", "ats": "lever", "slug": "mistral", "region": "eu"},
                {"company": "Cohere", "ats": "ashby", "slug": "cohere"},
            ],
            "blocked_boards": [],
            "board_harvesting": {
                "enabled": True,
                "harvest_from_db": True,
                "harvest_from_search": True,
                "search_queries": ["site:boards.greenhouse.io machine learning"],
            },
            "jobspy_searches": {
                "enabled": True,
                "delay_between_queries_sec": 12,
                "queries": [
                    {
                        "name": "canada_ml_ai",
                        "enabled": True,
                        "sites": ["indeed"],
                        "search_term": "Machine Learning Engineer",
                        "location": "Canada",
                        "country_indeed": "Canada",
                        "is_remote": False,
                        "hours_old": 72,
                        "results_wanted": 20,
                    },
                    {
                        "name": "canada_ml_google",
                        "enabled": True,
                        "sites": ["google"],
                        "search_term": "Machine Learning Engineer",
                        "google_search_term": "Machine Learning Engineer Canada",
                        "location": "Canada",
                        "is_remote": False,
                        "results_wanted": 20,
                    },
                ],
            },
        }
    )
    boards = data["ats_boards"]
    assert len(boards) == 3
    ats_types = {b["ats"] for b in boards}
    assert ats_types == {"greenhouse", "lever", "ashby"}
    companies_by_slug = {(b["ats"], b["slug"]): b["company"] for b in boards}
    assert ("greenhouse", "anthropic") in companies_by_slug
    assert ("ashby", "cohere") in companies_by_slug

    queries = data["jobspy_searches"]["queries"]
    assert any(q["name"] == "canada_ml_ai" for q in queries)
    google_queries = [q for q in queries if q["name"] == "canada_ml_google"]
    assert len(google_queries) == 1
    assert google_queries[0]["enabled"] is True
    assert google_queries[0]["sites"] == ["google"]
    assert "Canada" in google_queries[0]["google_search_term"]

    assert data["settings"]["ats_max_workers"] == 6
    assert data["settings"]["prune_max_consecutive_errors"] == 2
    assert data["settings"]["prune_stale_days"] == 60
    assert data["blocked_boards"] == []
    assert data["board_harvesting"]["enabled"] is True
    assert data["board_harvesting"]["harvest_from_db"] is True
    assert data["board_harvesting"]["harvest_from_search"] is True
    assert data["board_harvesting"]["search_backends"] == [
        "yahoo",
        "duckduckgo",
        "brave",
        "startpage",
        "mojeek",
    ]
    assert len(data["board_harvesting"]["search_queries"]) == 1


def test_sources_defaults_applied_when_optional_board_fields_omitted():
    data = _minimal_valid_sources()
    validated = config_loader.validate_sources_data(data)
    eu_board = validated["ats_boards"][1]
    assert eu_board["enabled"] is True
    assert eu_board["region"] == "eu"

    del data["ats_boards"][1]["region"]
    validated2 = config_loader.validate_sources_data(data)
    assert validated2["ats_boards"][1]["region"] == "global"


def test_sources_rejects_invalid_ats_and_missing_board_fields():
    bad_ats = _minimal_valid_sources()
    bad_ats["ats_boards"][0]["ats"] = "icims"
    with pytest.raises(ConfigValidationError, match="ats"):
        config_loader.validate_sources_data(bad_ats)

    bad_wd = _minimal_valid_sources()
    bad_wd["ats_boards"][0]["ats"] = "workday"
    bad_wd["ats_boards"][0]["slug"] = "not-a-composite-slug"
    with pytest.raises(ConfigValidationError, match="slug"):
        config_loader.validate_sources_data(bad_wd)

    ok_wd = _minimal_valid_sources()
    ok_wd["ats_boards"][0]["ats"] = "workday"
    ok_wd["ats_boards"][0]["slug"] = "nvidia|wd5|NVIDIAExternalCareerSite"
    validated_wd = config_loader.validate_sources_data(ok_wd)
    assert validated_wd["ats_boards"][0]["slug"] == "nvidia|wd5|NVIDIAExternalCareerSite"

    missing_slug = _minimal_valid_sources()
    del missing_slug["ats_boards"][0]["slug"]
    with pytest.raises(ConfigValidationError, match="slug"):
        config_loader.validate_sources_data(missing_slug)

    empty_slug = _minimal_valid_sources()
    empty_slug["ats_boards"][0]["slug"] = "   "
    with pytest.raises(ConfigValidationError, match="slug"):
        config_loader.validate_sources_data(empty_slug)

    missing_company = _minimal_valid_sources()
    del missing_company["ats_boards"][0]["company"]
    with pytest.raises(ConfigValidationError, match="company"):
        config_loader.validate_sources_data(missing_company)

    empty_boards = _minimal_valid_sources()
    empty_boards["ats_boards"] = []
    with pytest.raises(ConfigValidationError, match="ats_boards"):
        config_loader.validate_sources_data(empty_boards)

    bad_region = _minimal_valid_sources()
    bad_region["ats_boards"][0]["region"] = "us"
    with pytest.raises(ConfigValidationError, match="region"):
        config_loader.validate_sources_data(bad_region)

    bad_enabled = _minimal_valid_sources()
    bad_enabled["ats_boards"][0]["enabled"] = "true"
    with pytest.raises(ConfigValidationError, match="enabled"):
        config_loader.validate_sources_data(bad_enabled)


def test_sources_rejects_invalid_numeric_and_bool_traps():
    neg_ats_delay = _minimal_valid_sources()
    neg_ats_delay["settings"]["ats_delay_sec"] = -0.1
    with pytest.raises(ConfigValidationError, match="ats_delay_sec"):
        config_loader.validate_sources_data(neg_ats_delay)

    zero_timeout = _minimal_valid_sources()
    zero_timeout["settings"]["request_timeout_sec"] = 0
    with pytest.raises(ConfigValidationError, match="request_timeout_sec"):
        config_loader.validate_sources_data(zero_timeout)

    neg_timeout = _minimal_valid_sources()
    neg_timeout["settings"]["request_timeout_sec"] = -5
    with pytest.raises(ConfigValidationError, match="request_timeout_sec"):
        config_loader.validate_sources_data(neg_timeout)

    neg_jobspy_delay = _minimal_valid_sources()
    neg_jobspy_delay["jobspy_searches"]["delay_between_queries_sec"] = -1
    with pytest.raises(ConfigValidationError, match="delay_between_queries_sec"):
        config_loader.validate_sources_data(neg_jobspy_delay)

    # Bool-for-int/float traps
    bool_timeout = _minimal_valid_sources()
    bool_timeout["settings"]["request_timeout_sec"] = True
    with pytest.raises(ConfigValidationError, match="request_timeout_sec"):
        config_loader.validate_sources_data(bool_timeout)

    bool_ats_delay = _minimal_valid_sources()
    bool_ats_delay["settings"]["ats_delay_sec"] = False
    with pytest.raises(ConfigValidationError, match="ats_delay_sec"):
        config_loader.validate_sources_data(bool_ats_delay)

    bool_max_age = _minimal_valid_sources()
    bool_max_age["settings"]["max_job_age_days"] = True
    with pytest.raises(ConfigValidationError, match="max_job_age_days"):
        config_loader.validate_sources_data(bool_max_age)

    bool_jobspy_delay = _minimal_valid_sources()
    bool_jobspy_delay["jobspy_searches"]["delay_between_queries_sec"] = True
    with pytest.raises(ConfigValidationError, match="delay_between_queries_sec"):
        config_loader.validate_sources_data(bool_jobspy_delay)

    bool_hours_old = _minimal_valid_sources()
    bool_hours_old["jobspy_searches"]["queries"][0]["hours_old"] = True
    with pytest.raises(ConfigValidationError, match="hours_old"):
        config_loader.validate_sources_data(bool_hours_old)

    bool_results_wanted = _minimal_valid_sources()
    bool_results_wanted["jobspy_searches"]["queries"][0]["results_wanted"] = True
    with pytest.raises(ConfigValidationError, match="results_wanted"):
        config_loader.validate_sources_data(bool_results_wanted)


def test_sources_rejects_invalid_max_job_age_and_jobspy_fields(tmp_path: Path):
    for bad_age in (0, -7, 1.5, "30"):
        data = _minimal_valid_sources()
        data["settings"]["max_job_age_days"] = bad_age
        with pytest.raises(ConfigValidationError, match="max_job_age_days"):
            config_loader.validate_sources_data(data)

    # null max_job_age_days is explicitly allowed
    null_age = _minimal_valid_sources()
    null_age["settings"]["max_job_age_days"] = None
    assert config_loader.validate_sources_data(null_age)["settings"]["max_job_age_days"] is None

    empty_sites = _minimal_valid_sources()
    empty_sites["jobspy_searches"]["queries"][0]["sites"] = []
    with pytest.raises(ConfigValidationError, match="sites"):
        config_loader.validate_sources_data(empty_sites)

    bad_hours = _minimal_valid_sources()
    bad_hours["jobspy_searches"]["queries"][0]["hours_old"] = 0
    with pytest.raises(ConfigValidationError, match="hours_old"):
        config_loader.validate_sources_data(bad_hours)

    bad_results = _minimal_valid_sources()
    bad_results["jobspy_searches"]["queries"][0]["results_wanted"] = 0
    with pytest.raises(ConfigValidationError, match="results_wanted"):
        config_loader.validate_sources_data(bad_results)

    bad_linkedin_flag = _minimal_valid_sources()
    bad_linkedin_flag["jobspy_searches"]["queries"][0]["linkedin_fetch_description"] = "yes"
    with pytest.raises(ConfigValidationError, match="linkedin_fetch_description"):
        config_loader.validate_sources_data(bad_linkedin_flag)

    missing_file = tmp_path / "missing_sources.yaml"
    with pytest.raises(ConfigValidationError, match="not found"):
        config_loader.load_sources(missing_file)


def test_phase2_minimal_fixture_defaults_for_phase2_5_keys():
    omitted_data = _minimal_valid_sources()
    validated = config_loader.validate_sources_data(omitted_data)

    assert validated["settings"]["ats_max_workers"] == 6
    assert validated["settings"]["prune_max_consecutive_errors"] == 2
    assert validated["settings"]["prune_stale_days"] == 60
    assert validated["blocked_boards"] == []
    assert validated["board_harvesting"] == {
        "enabled": False,
        "harvest_from_db": True,
        "harvest_from_search": False,
        "require_prefilter_match_on_search": True,
        "search_delay_sec": 5,
        "max_results_per_query": 25,
        "max_new_boards_per_run": 40,
        "search_backends": ["yahoo", "duckduckgo", "brave", "startpage", "mojeek"],
        "search_queries": [],
    }

    present_empty = _minimal_valid_sources()
    present_empty["board_harvesting"] = {}
    validated_present = config_loader.validate_sources_data(present_empty)
    assert validated_present["board_harvesting"] == {
        "enabled": True,
        "harvest_from_db": True,
        "harvest_from_search": True,
        "require_prefilter_match_on_search": True,
        "search_delay_sec": 5,
        "max_results_per_query": 25,
        "max_new_boards_per_run": 40,
        "search_backends": ["yahoo", "duckduckgo", "brave", "startpage", "mojeek"],
        "search_queries": [],
    }


def test_phase2_5_settings_validation_and_bool_traps():
    for bad_workers in (0, -1, 2.5, "6", True, False, None):
        data = _minimal_valid_sources()
        data["settings"]["ats_max_workers"] = bad_workers
        with pytest.raises(ConfigValidationError, match="ats_max_workers"):
            config_loader.validate_sources_data(data)

    for bad_errs in (0, -2, 1.5, "2", True, False, None):
        data = _minimal_valid_sources()
        data["settings"]["prune_max_consecutive_errors"] = bad_errs
        with pytest.raises(ConfigValidationError, match="prune_max_consecutive_errors"):
            config_loader.validate_sources_data(data)

    for bad_stale in (0, -10, 10.5, "60", True, False):
        data = _minimal_valid_sources()
        data["settings"]["prune_stale_days"] = bad_stale
        with pytest.raises(ConfigValidationError, match="prune_stale_days"):
            config_loader.validate_sources_data(data)

    null_stale = _minimal_valid_sources()
    null_stale["settings"]["prune_stale_days"] = None
    assert config_loader.validate_sources_data(null_stale)["settings"]["prune_stale_days"] is None

    valid = _minimal_valid_sources()
    valid["settings"]["ats_max_workers"] = 4
    valid["settings"]["prune_max_consecutive_errors"] = 3
    valid["settings"]["prune_stale_days"] = 45
    res = config_loader.validate_sources_data(valid)
    assert res["settings"]["ats_max_workers"] == 4
    assert res["settings"]["prune_max_consecutive_errors"] == 3
    assert res["settings"]["prune_stale_days"] == 45


def test_blocked_boards_validation():
    valid = _minimal_valid_sources()
    valid["blocked_boards"] = [
        {"ats": "greenhouse", "slug": "spamco"},
        {"ats": "lever", "slug": "euco", "region": "eu"},
    ]
    res = config_loader.validate_sources_data(valid)
    assert len(res["blocked_boards"]) == 2
    assert "region" not in res["blocked_boards"][0]
    assert res["blocked_boards"][1]["region"] == "eu"

    for bad_top in ({}, "none", None, 123):
        data = _minimal_valid_sources()
        data["blocked_boards"] = bad_top
        with pytest.raises(ConfigValidationError, match="blocked_boards"):
            config_loader.validate_sources_data(data)

    bad_entry = _minimal_valid_sources()
    bad_entry["blocked_boards"] = ["greenhouse:spam"]
    with pytest.raises(ConfigValidationError, match="blocked_boards"):
        config_loader.validate_sources_data(bad_entry)

    missing_slug = _minimal_valid_sources()
    missing_slug["blocked_boards"] = [{"ats": "ashby"}]
    with pytest.raises(ConfigValidationError, match="slug"):
        config_loader.validate_sources_data(missing_slug)

    empty_slug = _minimal_valid_sources()
    empty_slug["blocked_boards"] = [{"ats": "ashby", "slug": "  "}]
    with pytest.raises(ConfigValidationError, match="slug"):
        config_loader.validate_sources_data(empty_slug)

    bad_ats = _minimal_valid_sources()
    bad_ats["blocked_boards"] = [{"ats": "icims", "slug": "acme"}]
    with pytest.raises(ConfigValidationError, match="ats"):
        config_loader.validate_sources_data(bad_ats)

    bad_region = _minimal_valid_sources()
    bad_region["blocked_boards"] = [{"ats": "lever", "slug": "acme", "region": "us"}]
    with pytest.raises(ConfigValidationError, match="region"):
        config_loader.validate_sources_data(bad_region)


def test_board_harvesting_validation_and_bool_traps():
    for bad_root in ([], "yes", None, 42):
        data = _minimal_valid_sources()
        data["board_harvesting"] = bad_root
        with pytest.raises(ConfigValidationError, match="board_harvesting"):
            config_loader.validate_sources_data(data)

    for bool_key in (
        "enabled",
        "harvest_from_db",
        "harvest_from_search",
        "require_prefilter_match_on_search",
    ):
        for bad_bool in ("true", 1, None):
            data = _minimal_valid_sources()
            data["board_harvesting"] = {bool_key: bad_bool}
            with pytest.raises(ConfigValidationError, match=bool_key):
                config_loader.validate_sources_data(data)

    for bad_delay in (-0.1, "5", True, False, None):
        data = _minimal_valid_sources()
        data["board_harvesting"] = {"search_delay_sec": bad_delay}
        with pytest.raises(ConfigValidationError, match="search_delay_sec"):
            config_loader.validate_sources_data(data)

    for int_key in ("max_results_per_query", "max_new_boards_per_run"):
        for bad_int in (0, -5, 2.5, "25", True, False, None):
            data = _minimal_valid_sources()
            data["board_harvesting"] = {int_key: bad_int}
            with pytest.raises(ConfigValidationError, match=int_key):
                config_loader.validate_sources_data(data)

    for bad_backends in ("yahoo", [], [""], ["   "], [123], None):
        data = _minimal_valid_sources()
        data["board_harvesting"] = {"search_backends": bad_backends}
        with pytest.raises(ConfigValidationError, match="search_backends"):
            config_loader.validate_sources_data(data)

    for bad_queries in ("site:jobs.ashbyhq.com", [""], ["   "], [123], None):
        data = _minimal_valid_sources()
        data["board_harvesting"] = {"search_queries": bad_queries}
        with pytest.raises(ConfigValidationError, match="search_queries"):
            config_loader.validate_sources_data(data)

    valid = _minimal_valid_sources()
    valid["board_harvesting"] = {
        "enabled": True,
        "harvest_from_db": True,
        "harvest_from_search": False,
        "require_prefilter_match_on_search": False,
        "search_delay_sec": 0,
        "max_results_per_query": 10,
        "max_new_boards_per_run": 15,
        "search_backends": [" Yahoo ", "Brave"],
        "search_queries": ['site:jobs.ashbyhq.com "ML Engineer"'],
    }
    res = config_loader.validate_sources_data(valid)
    assert res["board_harvesting"]["search_delay_sec"] == 0
    assert res["board_harvesting"]["max_results_per_query"] == 10
    assert res["board_harvesting"]["search_backends"] == ["yahoo", "brave"]


def test_jobspy_google_search_term_validation():
    ok_str = _minimal_valid_sources()
    ok_str["jobspy_searches"]["queries"][0]["google_search_term"] = "ML Engineer Canada"
    assert config_loader.validate_sources_data(ok_str)["jobspy_searches"]["queries"][0]["google_search_term"] == "ML Engineer Canada"

    ok_none = _minimal_valid_sources()
    ok_none["jobspy_searches"]["queries"][0]["google_search_term"] = None
    assert config_loader.validate_sources_data(ok_none)["jobspy_searches"]["queries"][0]["google_search_term"] is None

    for bad_term in ("", "   ", 123, True, []):
        data = _minimal_valid_sources()
        data["jobspy_searches"]["queries"][0]["google_search_term"] = bad_term
        with pytest.raises(ConfigValidationError, match="google_search_term"):
            config_loader.validate_sources_data(data)


def test_jobspy_linkedin_and_proxy_defaults():
    data = _minimal_valid_sources()
    validated = config_loader.validate_sources_data(data)
    jobspy = validated["jobspy_searches"]

    assert jobspy["proxies"] == []
    assert jobspy["linkedin_delay_sec"] == 45.0
    assert jobspy["linkedin_jitter_sec"] == 20.0
    assert jobspy["linkedin_circuit_breaker"] is True
    assert jobspy["linkedin_search_fallback"] is True
    assert jobspy["linkedin_fallback_backends"] == list(config_loader.DEFAULT_SEARCH_BACKENDS)

    query = jobspy["queries"][0]
    assert "proxies" not in query
    assert "linkedin_search_fallback" not in query


def test_jobspy_linkedin_and_proxy_normalization_and_overrides():
    data = _minimal_valid_sources()
    data["jobspy_searches"]["proxies"] = [
        "  user:pass@host:port  ",
        " http://127.0.0.1:8080",
        "localhost ",
    ]
    data["jobspy_searches"]["linkedin_delay_sec"] = 0
    data["jobspy_searches"]["linkedin_jitter_sec"] = 5.5
    data["jobspy_searches"]["linkedin_circuit_breaker"] = False
    data["jobspy_searches"]["linkedin_search_fallback"] = False
    data["jobspy_searches"]["linkedin_fallback_backends"] = [" Yahoo ", "Brave"]
    data["jobspy_searches"]["queries"][0]["proxies"] = [" http://10.0.0.1:3128 "]
    data["jobspy_searches"]["queries"][0]["linkedin_search_fallback"] = True

    validated = config_loader.validate_sources_data(data)
    jobspy = validated["jobspy_searches"]
    assert jobspy["proxies"] == ["user:pass@host:port", "http://127.0.0.1:8080", "localhost"]
    assert jobspy["linkedin_delay_sec"] == 0
    assert jobspy["linkedin_jitter_sec"] == 5.5
    assert jobspy["linkedin_circuit_breaker"] is False
    assert jobspy["linkedin_search_fallback"] is False
    assert jobspy["linkedin_fallback_backends"] == ["yahoo", "brave"]
    assert jobspy["queries"][0]["proxies"] == ["http://10.0.0.1:3128"]
    assert jobspy["queries"][0]["linkedin_search_fallback"] is True

    # None at top-level normalizes to [], while None per-query is preserved for inheritance
    null_proxies = _minimal_valid_sources()
    null_proxies["jobspy_searches"]["proxies"] = None
    null_proxies["jobspy_searches"]["queries"][0]["proxies"] = None
    null_proxies["jobspy_searches"]["queries"][0]["linkedin_search_fallback"] = None
    res_null = config_loader.validate_sources_data(null_proxies)
    assert res_null["jobspy_searches"]["proxies"] == []
    assert res_null["jobspy_searches"]["queries"][0]["proxies"] is None
    assert res_null["jobspy_searches"]["queries"][0]["linkedin_search_fallback"] is None

    # Empty list [] is valid at both levels
    empty_proxies = _minimal_valid_sources()
    empty_proxies["jobspy_searches"]["proxies"] = []
    empty_proxies["jobspy_searches"]["queries"][0]["proxies"] = []
    res_empty = config_loader.validate_sources_data(empty_proxies)
    assert res_empty["jobspy_searches"]["proxies"] == []
    assert res_empty["jobspy_searches"]["queries"][0]["proxies"] == []


def test_jobspy_linkedin_and_proxy_validation_errors():
    for bad_proxies in ("http://127.0.0.1:8080", [""], ["   "], [123], 123):
        data = _minimal_valid_sources()
        data["jobspy_searches"]["proxies"] = bad_proxies
        with pytest.raises(ConfigValidationError, match="proxies"):
            config_loader.validate_sources_data(data)

        q_data = _minimal_valid_sources()
        q_data["jobspy_searches"]["queries"][0]["proxies"] = bad_proxies
        with pytest.raises(ConfigValidationError, match="proxies"):
            config_loader.validate_sources_data(q_data)

    for delay_key in ("linkedin_delay_sec", "linkedin_jitter_sec"):
        for bad_val in (-1, -0.1, True, False, None, "45"):
            data = _minimal_valid_sources()
            data["jobspy_searches"][delay_key] = bad_val
            with pytest.raises(ConfigValidationError, match=delay_key):
                config_loader.validate_sources_data(data)

    for bool_key in ("linkedin_circuit_breaker", "linkedin_search_fallback"):
        for bad_bool in ("true", 1, None, []):
            data = _minimal_valid_sources()
            data["jobspy_searches"][bool_key] = bad_bool
            with pytest.raises(ConfigValidationError, match=bool_key):
                config_loader.validate_sources_data(data)

    for bad_q_fallback in ("true", 1, []):
        data = _minimal_valid_sources()
        data["jobspy_searches"]["queries"][0]["linkedin_search_fallback"] = bad_q_fallback
        with pytest.raises(ConfigValidationError, match="linkedin_search_fallback"):
            config_loader.validate_sources_data(data)

    for bad_backends in ([], "yahoo", [""], ["   "], [123], None):
        data = _minimal_valid_sources()
        data["jobspy_searches"]["linkedin_fallback_backends"] = bad_backends
        with pytest.raises(ConfigValidationError, match="linkedin_fallback_backends"):
            config_loader.validate_sources_data(data)


def test_sources_example_yaml_loads_with_linkedin_defaults():
    template_data = config_loader.load_sources(
        PROJECT_ROOT / "templates" / "config" / "sources.example.yaml"
    )
    jobspy = template_data["jobspy_searches"]
    assert jobspy["proxies"] == []
    assert jobspy["linkedin_delay_sec"] == 45
    assert jobspy["linkedin_jitter_sec"] == 20
    assert jobspy["linkedin_circuit_breaker"] is True
    assert jobspy["linkedin_search_fallback"] is True
    assert jobspy["linkedin_fallback_backends"] == list(config_loader.DEFAULT_SEARCH_BACKENDS)


def test_minimal_sources_defaults_for_feeds_apis_and_workday_max_jobs():
    validated = config_loader.validate_sources_data(_minimal_valid_sources())
    assert validated["settings"]["workday_max_jobs"] == 100
    assert validated["public_feeds"]["enabled"] is False
    assert validated["public_feeds"]["himalayas"]["enabled"] is False
    assert validated["public_feeds"]["remotive"]["enabled"] is False
    assert validated["public_feeds"]["jobicy"]["enabled"] is False
    assert validated["api_aggregators"]["enabled"] is False
    assert validated["api_aggregators"]["adzuna"]["enabled"] is False
    assert validated["api_aggregators"]["jsearch"]["enabled"] is False


def test_sources_validates_new_ats_and_feeds_and_rejects_literal_secrets():
    data = _minimal_valid_sources()
    data["ats_boards"].extend(
        [
            {"company": "PinCo", "ats": "pinpoint", "slug": "pinco"},
            {"company": "BreezyCo", "ats": "breezy", "slug": "breezyco"},
            {"company": "PersonioCo", "ats": "personio", "slug": "personioco", "region": "eu"},
            {"company": "TTCo", "ats": "teamtailor", "slug": "ttco"},
        ]
    )
    data["settings"]["workday_max_jobs"] = 60
    data["public_feeds"] = {
        "enabled": True,
        "himalayas": {"enabled": True, "seniority": "Senior"},
        "remotive": {"enabled": True, "searches": ["python"]},
        "jobicy": {"enabled": True, "count": 25},
    }
    data["api_aggregators"] = {
        "enabled": True,
        "adzuna": {
            "enabled": True,
            "queries": [{"name": "ca_ml", "country": "ca", "what": "machine learning"}],
        },
        "jsearch": {
            "enabled": True,
            "queries": [{"name": "js_ml", "query": "ML Engineer Canada"}],
        },
    }
    validated = config_loader.validate_sources_data(data)
    assert validated["settings"]["workday_max_jobs"] == 60
    assert validated["public_feeds"]["himalayas"]["seniority"] == ["Senior"]
    assert validated["api_aggregators"]["adzuna"]["queries"][0]["country"] == "ca"

    bad_secret = _minimal_valid_sources()
    bad_secret["api_aggregators"] = {
        "enabled": True,
        "adzuna": {"enabled": True, "app_key": "hardcoded-secret", "queries": []},
    }
    with pytest.raises(ConfigValidationError, match="literal credentials"):
        config_loader.validate_sources_data(bad_secret)

    bad_jsearch_secret = _minimal_valid_sources()
    bad_jsearch_secret["api_aggregators"] = {
        "enabled": True,
        "jsearch": {"enabled": True, "api_key": "hardcoded-secret", "queries": []},
    }
    with pytest.raises(ConfigValidationError, match="literal credentials"):
        config_loader.validate_sources_data(bad_jsearch_secret)
