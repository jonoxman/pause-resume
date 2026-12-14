"""Tests for ARCH-05 (core.llm_client + shim + fence stripping) and ARCH-07 (core.config_loader package)."""

from __future__ import annotations

import importlib
import inspect
import json
from pathlib import Path

import pytest

from resume_agent.apply import answer_matcher
from resume_agent.apply import llm_client as apply_llm_client
from resume_agent.apply.adapters import custom_ai
from resume_agent.core import config_loader
from resume_agent.core import llm_client as core_llm_client


def test_core_llm_client_exports_and_apply_shim_identity():
    expected_shared = (
        "LLMClient",
        "LLMClientError",
        "LLMTimeoutError",
        "invoke_llm",
        "strip_json_fences",
        "_strip_json_fences",
        "_parse_stream_json_output",
    )
    for name in expected_shared:
        assert hasattr(core_llm_client, name), f"core.llm_client missing {name}"
        assert getattr(apply_llm_client, name) is getattr(core_llm_client, name)

    assert core_llm_client._strip_json_fences is core_llm_client.strip_json_fences
    for patch_target in ("subprocess", "tempfile", "json", "ops_utils"):
        assert hasattr(apply_llm_client, patch_target)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('```json\n{"ok": true}\n```', '{"ok": true}'),
        ('```\n{"ok": true}\n```', '{"ok": true}'),
        ('  {"ok": true}  ', '{"ok": true}'),
        ("", ""),
        (None, ""),
    ],
)
def test_strip_json_fences_variants(raw, expected):
    assert core_llm_client.strip_json_fences(raw) == expected


def test_strip_json_fences_reused_by_custom_ai_and_answer_matcher():
    assert custom_ai._strip_json_fences is core_llm_client.strip_json_fences
    assert answer_matcher._strip_json_fences is core_llm_client.strip_json_fences


def test_config_loader_package_structure_and_reexports():
    assert hasattr(config_loader, "__path__")

    expected_submodules = (
        "resume_agent.core.config_loader.paths",
        "resume_agent.core.config_loader.inheritance",
        "resume_agent.core.config_loader.validators",
        "resume_agent.core.config_loader.validators.profile",
        "resume_agent.core.config_loader.validators.filters",
        "resume_agent.core.config_loader.validators.sources",
        "resume_agent.core.config_loader.validators.settings",
    )
    for mod_name in expected_submodules:
        mod = importlib.import_module(mod_name)
        assert mod is not None

    expected_exports = (
        "ConfigValidationError",
        "load_profile",
        "load_raw_profile",
        "load_filters",
        "load_sources",
        "load_settings",
        "load_apply_config",
        "load_apply",
        "load_operations_config",
        "load_operations",
        "get_active_filter_profile",
        "validate_profile_data",
        "validate_filters_data",
        "validate_sources_data",
        "validate_settings_data",
        "validate_apply_data",
        "validate_operations_data",
        "get_user_data_dir",
        "get_default_settings_path",
    )
    for sym in expected_exports:
        assert hasattr(config_loader, sym), f"config_loader missing {sym}"


def test_config_loader_dynamic_default_constants(monkeypatch, tmp_path):
    custom_dir = tmp_path / "custom_data"
    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(custom_dir))

    assert config_loader.DEFAULT_USER_DATA_DIR == custom_dir.resolve()
    assert config_loader.DEFAULT_SETTINGS_PATH == custom_dir.resolve() / "config" / "settings.yaml"
    assert config_loader.DEFAULT_APPLY_PATH == custom_dir.resolve() / "config" / "apply.yaml"
    assert config_loader.DEFAULT_OPERATIONS_PATH == custom_dir.resolve() / "config" / "operations.yaml"
    assert "DEFAULT_SETTINGS_PATH" in dir(config_loader)

    with pytest.raises(AttributeError):
        getattr(config_loader, "DOES_NOT_EXIST_DEFAULT")


def test_config_loader_legacy_aliases_and_passthroughs(monkeypatch, tmp_path):
    assert config_loader.load_apply is config_loader.load_apply_config
    assert config_loader.load_operations is config_loader.load_operations_config

    monkeypatch.setenv(config_loader.USER_DATA_ENV_VAR, str(tmp_path / "ud"))
    cfg_dir = tmp_path / "ud" / "config"
    cfg_dir.mkdir(parents=True)
    settings_file = cfg_dir / "settings.yaml"
    settings_file.write_text("llm:\n  default_model: gemini-4-hydrogen-low\n", encoding="utf-8")

    # Missing default apply.yaml / operations.yaml transparently fall back to settings.yaml
    apply_cfg = config_loader.load_apply_config()
    ops_cfg = config_loader.load_operations_config()
    assert apply_cfg["llm"]["default_model"] == "gemini-4-hydrogen-low"
    assert ops_cfg["llm"]["default_model"] == "gemini-4-hydrogen-low"

    # Explicit legacy path pass-through aliases remain on downstream entrypoints
    from resume_agent.apply import answer_drafter
    from resume_agent.discovery import prefilter
    from resume_agent.tailoring import fit_scorer

    assert "apply_config_path" in inspect.signature(answer_drafter.draft_answer_for_question).parameters
    assert "apply_config_path" in inspect.signature(prefilter.run_prefilter).parameters
    assert "operations_path" in inspect.signature(fit_scorer.run_ai_filter).parameters
