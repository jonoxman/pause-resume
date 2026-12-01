import copy
from pathlib import Path
import pytest

from resume_agent.core import config_loader
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.discovery import prep_queue

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_real_workspace_configs_are_valid():
    example_prof = config_loader.load_profile(PROJECT_ROOT / "templates" / "config" / "profile.example.yaml")
    filters = config_loader.load_filters(PROJECT_ROOT / "templates" / "config" / "filters.example.yaml")

    assert example_prof["personal"]["full_name"] == "Jane Doe"
    assert len(example_prof["education"]) == 1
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

    bool_salary = copy.deepcopy(base)
    bool_salary["preferences"]["target_salary_min"] = True
    with pytest.raises(ConfigValidationError, match="target_salary_min"):
        config_loader.validate_profile_data(bool_salary)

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
    assert config_loader.DEFAULT_BASE_RESUME_PATH == custom_dir / "base_resume.tex"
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