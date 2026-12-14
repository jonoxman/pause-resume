"""Unit tests for the modular resume_agent.core.resume_bank package split (ARCH-04)."""

from __future__ import annotations

import importlib
import shutil
from pathlib import Path

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import resume_bank

TEMPLATE_BANK_DIR = PROJECT_ROOT / "templates" / "resume_bank"


def test_resume_bank_is_package_with_expected_submodules():
    assert hasattr(resume_bank, "__path__"), "resume_bank must be a package with __path__"
    pkg_dir = Path(resume_bank.__file__).resolve().parent
    assert pkg_dir.name == "resume_bank"
    assert (pkg_dir / "__init__.py").is_file()

    expected_submodules = (
        "models",
        "loader",
        "selection",
        "renderer",
        "corpus",
        "persistence",
    )
    for sub in expected_submodules:
        mod = importlib.import_module(f"resume_agent.core.resume_bank.{sub}")
        assert mod is not None
        assert (pkg_dir / f"{sub}.py").is_file()


def test_key_public_and_helper_symbols_importable():
    # Every symbol declared in __all__ must be importable from the package root.
    for name in resume_bank.__all__:
        assert hasattr(resume_bank, name), f"Missing __all__ symbol: {name}"

    expected_public = (
        "load_resume_bank",
        "resolve_selection",
        "build_all_selection",
        "fit_selection_to_max_pages",
        "render_resume_tex",
        "save_all_resume_bank",
        "save_bank_yaml",
        "save_experience_yaml",
        "save_education_yaml",
        "save_publications_yaml",
        "save_skills_yaml",
        "serialize_bank_to_dict",
        "bank_to_plain_text",
        "validate_latex_string",
        "DEFAULT_TEMPLATE_PATH",
        "ResumeBank",
        "ResumeBankValidationError",
    )
    for name in expected_public:
        assert hasattr(resume_bank, name), f"Missing public symbol: {name}"

    expected_helpers = (
        "_load_yaml_dict",
        "_parse_bullets",
        "_clean_id_list",
        "_collect_substantiated_skills",
        "_extract_name_parts",
        "_render_kept_authors",
        "_normalize_bank_payload",
        "_dump_yaml_str",
        "_CITY_STATE_RE",
    )
    for name in expected_helpers:
        assert hasattr(resume_bank, name), f"Missing helper symbol: {name}"


def _snapshot_yaml_tree(bank_dir: Path) -> dict[str, object]:
    snapshot: dict[str, object] = {}
    for path in sorted(bank_dir.rglob("*.yaml")):
        rel = path.relative_to(bank_dir).as_posix()
        snapshot[rel] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return snapshot


def test_round_trip_load_select_render_save_preserves_yaml_and_output(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)

    before_yaml = _snapshot_yaml_tree(bank_dir)

    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {})
    rendered_before = resume_bank.render_resume_tex(bank, sel)
    serialized_before = resume_bank.serialize_bank_to_dict(bank)

    resume_bank.save_all_resume_bank(
        bank_dir,
        bank_payload=serialized_before["bank"],
        experiences_payload=serialized_before["experiences"],
        educations_payload=serialized_before["educations"],
        publications_payload=serialized_before["publications"],
        skills_payload=serialized_before["skills"],
        projects_payload=serialized_before["projects"],
    )

    after_yaml = _snapshot_yaml_tree(bank_dir)
    assert set(after_yaml.keys()) == set(before_yaml.keys())
    assert after_yaml == before_yaml

    reloaded = resume_bank.load_resume_bank(bank_dir)
    reloaded_sel = resume_bank.resolve_selection(reloaded, {})
    rendered_after = resume_bank.render_resume_tex(reloaded, reloaded_sel)
    serialized_after = resume_bank.serialize_bank_to_dict(reloaded)

    assert rendered_after == rendered_before
    assert serialized_after == serialized_before
