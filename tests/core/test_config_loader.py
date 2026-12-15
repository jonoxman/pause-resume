import copy
from pathlib import Path
import pytest

from resume_agent.core import config_loader
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.discovery import prep_queue

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_real_workspace_configs_are_valid():
    example_prof = config_loader.load_profile(PROJECT_ROOT / "templates" / "config" / "profile.example.yaml")
    filters = config_loader.load_filters(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml")

    assert example_prof["personal"]["full_name"] == "Jane Doe"
    assert len(example_prof["education"]) == 2
    assert "clearance" in example_prof["never_auto_fill"]

    name, active = config_loader.get_active_filter_profile(
        PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
    )
    assert name == filters["active_profile"] == "default"
    assert 1 <= active["min_llm_fit_score"] <= 10


def test_profile_validation_rejects_missing_and_wrong_types(tmp_path: Path):
    base = config_loader.load_profile(PROJECT_ROOT / "templates" / "config" / "profile.example.yaml")

    missing_sec = copy.deepcopy(base)
    del missing_sec["work_authorization"]
    with pytest.raises(ConfigValidationError, match="work_authorization"):
        config_loader.validate_profile_data(missing_sec)

    empty_never = copy.deepcopy(base)
    empty_never["never_auto_fill"] = []
    with pytest.raises(ConfigValidationError, match="never_auto_fill"):
        config_loader.validate_profile_data(empty_never)

    empty_country = copy.deepcopy(base)
    empty_country["personal"]["country"] = ""
    with pytest.raises(ConfigValidationError, match="country"):
        config_loader.validate_profile_data(empty_country)

    legacy_prefs = copy.deepcopy(base)
    legacy_prefs["preferences"] = {"target_salary_min": "invalid_not_validated"}
    validated_legacy = config_loader.validate_profile_data(legacy_prefs)
    assert validated_legacy["personal"]["country"] == "United States"

    missing_file = tmp_path / "does_not_exist.yaml"
    with pytest.raises(ConfigValidationError, match="not found"):
        config_loader.load_profile(missing_file)


def test_filters_validation_rejects_malformed_presets(tmp_path: Path):
    filters_example = PROJECT_ROOT / "templates" / "config" / "filters.example.yaml"
    base = config_loader.load_filters(filters_example)

    bad_active = copy.deepcopy(base)
    bad_active["active_profile"] = "nonexistent"
    with pytest.raises(ConfigValidationError, match="nonexistent"):
        config_loader.validate_filters_data(bad_active)

    bad_bool_int = copy.deepcopy(base)
    bad_bool_int["profiles"]["default"]["min_keyword_matches"] = True
    with pytest.raises(ConfigValidationError, match="min_keyword_matches"):
        config_loader.validate_filters_data(bad_bool_int)

    bad_score = copy.deepcopy(base)
    bad_score["profiles"]["default"]["min_llm_fit_score"] = 15
    with pytest.raises(ConfigValidationError, match="min_llm_fit_score"):
        config_loader.validate_filters_data(bad_score)

    bad_yaml = tmp_path / "broken.yaml"
    bad_yaml.write_text("active_profile: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="Invalid YAML"):
        config_loader.load_filters(bad_yaml)

    with pytest.raises(ConfigValidationError, match="not found"):
        config_loader.get_active_filter_profile(
            filters_example,
            profile_override="unknown_preset",
        )


def test_default_path_constants_track_resume_agent_user_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    custom_dir = tmp_path / "alt_user_data"
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(custom_dir))

    assert config_loader.DEFAULT_USER_DATA_DIR == custom_dir
    assert config_loader.DEFAULT_RESUME_BANK_DIR == custom_dir / "resume_bank"
    assert config_loader.DEFAULT_JOBS_FILE == custom_dir / "jobs.txt"
    assert config_loader.DEFAULT_PROFILE_PATH == custom_dir / "config" / "profile.yaml"
    assert config_loader.DEFAULT_FILTERS_PATH == custom_dir / "config" / "filters.yaml"
    assert config_loader.DEFAULT_SOURCES_PATH == custom_dir / "config" / "sources.yaml"
    assert config_loader.DEFAULT_APPLY_PATH == custom_dir / "config" / "apply.yaml"
    assert config_loader.DEFAULT_OPERATIONS_PATH == custom_dir / "config" / "operations.yaml"
    assert prep_queue.DEFAULT_JOBS_FILE == custom_dir / "jobs.txt"

    monkeypatch.delenv(config_loader.USER_DATA_ENV_VAR, raising=False)
    assert config_loader.DEFAULT_USER_DATA_DIR == PROJECT_ROOT / "user_data"
    assert prep_queue.DEFAULT_JOBS_FILE == PROJECT_ROOT / "user_data" / "jobs.txt"


def test_settings_defaults_validation_and_legacy_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tpl = config_loader.load_settings(PROJECT_ROOT / "templates" / "config" / "settings.example.yaml")
    assert set(tpl["llm"].keys()) == {"cli_command", "default_model"}
    assert tpl["llm"]["cli_command"] == "agy"
    assert tpl["llm"]["default_model"] == "gemini-4-hydrogen-low"
    assert tpl["pipeline"]["max_tailor_per_run"] == 5
    assert tpl["pipeline"]["tailor_batch_size"] == 3
    assert "fit_model" not in tpl["pipeline"]
    assert "tailor_fallback_model" not in tpl["pipeline"]

    defaults = config_loader.validate_settings_data({})
    assert defaults["pipeline"]["max_tailor_per_run"] == 5
    assert defaults["pipeline"]["tailor_batch_size"] == 3
    assert "cli_command" not in defaults["answer_drafting"]
    assert "model" not in defaults["answer_drafting"]
    assert defaults["answer_drafting"]["enabled"] is False
    assert defaults["answer_drafting"]["auto_draft_on_apply"] is False
    assert tpl["answer_drafting"]["enabled"] is False

    zero_cap = config_loader.validate_settings_data({"pipeline": {"max_tailor_per_run": 0}})
    assert zero_cap["pipeline"]["max_tailor_per_run"] == 0

    with pytest.raises(ConfigValidationError, match="max_tailor_per_run"):
        config_loader.validate_settings_data({"pipeline": {"max_tailor_per_run": -1}})
    with pytest.raises(ConfigValidationError, match="tailor_batch_size"):
        config_loader.validate_settings_data({"pipeline": {"tailor_batch_size": 0}})

    # Legacy fallback: when settings.yaml is absent, load_settings() merges apply.yaml + operations.yaml
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "apply.yaml").write_text(
        "browser:\n  headless: false\n  channel: chrome\n  user_data_dir: data/browser_profile\n"
        "  no_viewport: true\n  navigation_timeout_ms: 30000\n  action_timeout_ms: 10000\n"
        "safety:\n  never_auto_submit: true\n",
        encoding="utf-8",
    )
    (cfg_dir / "operations.yaml").write_text(
        "pipeline:\n  max_tailor_per_run: 0\n  tailor_batch_size: 4\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(user_dir))
    merged = config_loader.load_settings()
    assert merged["pipeline"]["max_tailor_per_run"] == 0
    assert merged["pipeline"]["tailor_batch_size"] == 4
    assert merged["safety"]["never_auto_submit"] is True


def test_profile_runtime_resume_bank_inheritance_and_overrides(tmp_path: Path):
    import shutil
    import yaml

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    tpl_data = yaml.safe_load(
        (PROJECT_ROOT / "templates" / "config" / "profile.example.yaml").read_text(encoding="utf-8")
    )
    tpl_data["personal"]["full_name"] = ""
    tpl_data["personal"]["email"] = "override@example.com"
    tpl_data["personal"]["country"] = "Canada"
    tpl_data["personal"]["postal_code"] = "M5V 2T6"
    tpl_data["links"] = {"github": ""}
    tpl_data["education"] = []
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(yaml.safe_dump(tpl_data, sort_keys=False), encoding="utf-8")
    raw = config_loader.load_raw_profile(profile_path)
    assert raw["personal"]["full_name"] == ""
    assert raw["education"] == []

    loaded = config_loader.load_profile(profile_path, resume_bank_dir=bank_dir)
    assert loaded["personal"]["full_name"] == "Jane Doe"
    assert loaded["personal"]["email"] == "override@example.com"
    assert loaded["links"]["github"] == "https://github.com/janedoe"
    assert len(loaded["education"]) == 2


def test_profile_education_partial_validation_and_manual_override(tmp_path: Path):
    import shutil
    import yaml

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    tpl_data = yaml.safe_load(
        (PROJECT_ROOT / "templates" / "config" / "profile.example.yaml").read_text(encoding="utf-8")
    )
    tpl_data["personal"]["country"] = "Canada"
    tpl_data["personal"]["postal_code"] = "M5V 2T6"
    # Manual override with empty optional/degree field must validate and persist without clobbering
    tpl_data["education"] = [
        {
            "institution": "Custom Tech Institute",
            "degree": "",
            "field": "Systems",
            "graduation_date": "2026",
            "location": "",
        }
    ]
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(yaml.safe_dump(tpl_data, sort_keys=False), encoding="utf-8")

    loaded = config_loader.load_profile(profile_path, resume_bank_dir=bank_dir)
    assert loaded["education"] == tpl_data["education"]

    # Non-string degree in education still raises ConfigValidationError
    bad = copy.deepcopy(tpl_data)
    bad["education"] = [{"institution": "MIT", "degree": 123}]
    with pytest.raises(ConfigValidationError, match="education\\[0\\]\\.degree"):
        config_loader.validate_profile_data(bad)

    # Empty education inherits from resume_bank without inventing "Unknown" / "Degree"
    merged_missing = config_loader._merge_profile_with_resume_bank(
        config_loader.validate_profile_data(
            {**tpl_data, "education": []},
            str(profile_path),
        ),
        {"personal": {}, "links": {}, "education": [{"institution": "Waterloo", "degree": ""}]},
    )
    assert merged_missing["education"] == [
        {
            "institution": "Waterloo",
            "degree": "",
            "field": "",
            "graduation_date": "",
            "location": "",
        }
    ]


def test_multipage_resume_settings_validation_and_helper():
    defaults = config_loader.validate_settings_data({})
    assert defaults["pipeline"]["allow_multi_page_resume"] is False
    assert defaults["pipeline"]["max_resume_pages"] == 2
    assert config_loader.get_effective_max_resume_pages(defaults) == 1
    assert config_loader.get_effective_max_resume_pages(None) == 1

    enabled_3 = config_loader.validate_settings_data(
        {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 3}}
    )
    assert enabled_3["pipeline"]["allow_multi_page_resume"] is True
    assert enabled_3["pipeline"]["max_resume_pages"] == 3
    assert config_loader.get_effective_max_resume_pages(enabled_3) == 3

    for bad_pages in (1, 6, 0, -1, True, "2", 2.5):
        with pytest.raises(ConfigValidationError, match="max_resume_pages"):
            config_loader.validate_settings_data({"pipeline": {"max_resume_pages": bad_pages}})

    with pytest.raises(ConfigValidationError, match="allow_multi_page_resume"):
        config_loader.validate_settings_data({"pipeline": {"allow_multi_page_resume": "yes"}})