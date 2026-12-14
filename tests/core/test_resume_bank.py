"""Unit tests for modular resume_bank schema, LaTeX hazards, constraint resolution, and 1-page fitting."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core import resume_bank
from resume_agent.tailoring import build_resume, run_agent

TEMPLATE_BANK_DIR = PROJECT_ROOT / "templates" / "resume_bank"


def _copy_bank(tmp_path: Path) -> Path:
    dest = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, dest)
    return dest


def test_load_template_bank_and_fallback_when_user_template_omitted(tmp_path: Path):
    bank_dir = _copy_bank(tmp_path)
    (bank_dir / "template.tex").unlink()

    bank = resume_bank.load_resume_bank(bank_dir)
    assert bank.schema_version == 1
    assert bank.text_format == "latex"
    assert bank.template_path == resume_bank.DEFAULT_TEMPLATE_PATH
    assert bank.selection_limits.min_page_fill_ratio == 0.9

    sel = resume_bank.resolve_selection(bank, {})
    rendered = resume_bank.render_resume_tex(bank, sel)
    assert r"\documentclass[letterpaper,10pt]{article}" in rendered
    assert "Jane Doe" in rendered
    assert "%%HEADER%%" not in rendered
    assert "%%SECTIONS%%" not in rendered


def test_latex_hazard_validator_catches_hazards_and_preserves_valid_latex():
    # Valid math mode, escaped chars, macros, and URL underscores/ampersands
    valid_samples = [
        r"Improved latency by 45\% using \textit{async} queues ($O(n \log n)$) and C++.",
        r"Processed 1M+ records $\cdot$ \href{https://example.com/a_b?x=1&y=2}{Demo Link}.",
        r"Built \#1 SQL \& Python ETL pipeline with \$50k annual savings.",
    ]
    for sample in valid_samples:
        assert resume_bank.validate_latex_string(sample, "test") == []

    # Unescaped hazards must fail
    assert resume_bank.validate_latex_string("Cut latency by 45% today.", "b.text")
    assert resume_bank.validate_latex_string("Built A & B pipeline.", "b.text")
    assert resume_bank.validate_latex_string("Used snake_case variable.", "b.text")
    assert resume_bank.validate_latex_string("Issue #42 fix.", "b.text")
    assert resume_bank.validate_latex_string(r"Unclosed \textbf{bold", "b.text")
    assert resume_bank.validate_latex_string("Odd $math token", "b.text")


def test_schema_validation_errors(tmp_path: Path):
    # 1. Missing directory
    with pytest.raises(FileNotFoundError):
        resume_bank.load_resume_bank(tmp_path / "missing_bank")

    # 2. Invalid schema_version
    bank_dir = _copy_bank(tmp_path)
    bank_yaml = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_yaml["schema_version"] = 2
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_yaml), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="schema_version"):
        resume_bank.load_resume_bank(bank_dir)

    # 3. Duplicate bullet IDs
    bank_yaml["schema_version"] = 1
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_yaml), encoding="utf-8")
    exp_data = yaml.safe_load((bank_dir / "experience.yaml").read_text(encoding="utf-8"))
    exp_data["experiences"][1]["bullets"][0]["id"] = exp_data["experiences"][0]["bullets"][0]["id"]
    (bank_dir / "experience.yaml").write_text(yaml.safe_dump(exp_data), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="duplicate bullet ID"):
        resume_bank.load_resume_bank(bank_dir)

    # 4. Invalid skill category and tier
    bank_dir2 = tmp_path / "bank2"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir2)
    sk_data = yaml.safe_load((bank_dir2 / "skills.yaml").read_text(encoding="utf-8"))
    sk_data["skills"][0]["category"] = "nonexistent_cat"
    (bank_dir2 / "skills.yaml").write_text(yaml.safe_dump(sk_data), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="unknown category"):
        resume_bank.load_resume_bank(bank_dir2)

    # 5. Unescaped LaTeX hazard inside bullet
    bank_dir3 = tmp_path / "bank3"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir3)
    exp3 = yaml.safe_load((bank_dir3 / "experience.yaml").read_text(encoding="utf-8"))
    exp3["experiences"][0]["bullets"][0]["text"] = "Cut latency by 50% unescaped."
    (bank_dir3 / "experience.yaml").write_text(yaml.safe_dump(exp3), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="unescaped LaTeX special character"):
        resume_bank.load_resume_bank(bank_dir3)


def test_resolve_selection_enforces_constraints_and_preserves_yaml_bullet_order(tmp_path: Path):
    bank_dir = _copy_bank(tmp_path)
    bank = resume_bank.load_resume_bank(bank_dir)

    # Provide reverse-ordered bullet_ids, both exclusive_group members, hallucinated IDs,
    # and unsubstantiated Tier 3 skills (latex, agile).
    raw_sel = {
        "experience_ids": ["exp_civic_data_lab", "hallucinated_exp"],
        "project_ids": ["proj_model_eval_harness", "proj_workflow_task_runner", "fake_proj"],
        "bullet_ids": [
            "exp_example_ci",          # listed before required exp_example_etl
            "exp_example_cache_infra", # exclusive_group: exp_example_perf_focus (higher priority)
            "exp_example_cache_perf",  # exclusive_group: exp_example_perf_focus (lower priority -> excluded)
            "fake_bullet_999",
        ],
        "skill_ids": ["latex", "agile", "linux", "pytorch", "fastapi", "ghost_skill"],
        "coursework_ids": ["cw_ml", "fake_cw"],
    }
    sel = resume_bank.resolve_selection(bank, raw_sel)

    # Hallucinated IDs recorded & excluded
    assert {"hallucinated_exp", "fake_proj", "fake_bullet_999", "ghost_skill", "fake_cw"}.issubset(
        set(sel.rejected_ids)
    )

    # Pinned experiences are always included even when omitted by LLM
    assert "exp_example_corp" in sel.experience_ids
    assert "exp_example_uni_ta" in sel.experience_ids
    assert "exp_civic_data_lab" in sel.experience_ids

    # Required bullet included; exclusive_group enforces at most 1; original YAML order preserved!
    corp_bullets = sel.selected_bullets["exp_example_corp"]
    assert "exp_example_etl" in corp_bullets
    assert "exp_example_cache_infra" in corp_bullets
    assert "exp_example_cache_perf" not in corp_bullets
    assert "exp_example_ci" in corp_bullets
    assert corp_bullets == ["exp_example_etl", "exp_example_cache_infra", "exp_example_ci"]

    # Skills anti-stuffing: always_include kept, unsubstantiated Tier 3 rejected, max_tier3_total enforced
    all_selected_skills = [sid for sids in sel.selected_skills_by_cat.values() for sid in sids]
    assert "python" in all_selected_skills
    assert "sql" in all_selected_skills
    assert "git" in all_selected_skills
    # latex and agile are tier 3 and unsubstantiated -> rejected when prefer_substantiated=True
    assert "latex" not in all_selected_skills
    assert "agile" not in all_selected_skills
    # generic_fill unused skills available as backups
    assert any(sid in sel.backup_generic_skills for sid in ("typescript", "bash", "docker"))

    rendered = resume_bank.render_resume_tex(bank, sel)
    etl_pos = rendered.index("automated ETL validation pipeline")
    infra_pos = rendered.index("Re-architected async worker queues")
    ci_pos = rendered.index("25+ pytest integration checks")
    assert etl_pos < infra_pos < ci_pos


def test_fit_and_compile_selection_overflow_trimming_and_underfill_promotion(tmp_path: Path):
    bank_dir = _copy_bank(tmp_path)
    bank = resume_bank.load_resume_bank(bank_dir)

    # 1. Overflow trimming: pages > 1 drops lowest-priority optional bullet first, never required bullets
    sel_over = resume_bank.resolve_selection(
        bank,
        {
            "experience_ids": ["exp_example_corp", "exp_example_uni_ta", "exp_civic_data_lab"],
            "project_ids": ["proj_distributed_log_analyzer", "proj_workflow_task_runner"],
            "bullet_ids": [
                "exp_example_etl",
                "exp_example_cache_perf",
                "exp_example_ci",
                "exp_ta_grading",
                "exp_ta_labs",
                "exp_civic_features",
                "exp_civic_postgres",
            ],
            "skill_ids": ["python", "sql", "fastapi", "pytorch"],
        },
    )

    def fake_overflow_then_fit(tex: str) -> build_resume.CompileResult:
        item_count = tex.count(r"\item ")
        if item_count >= 10:
            return build_resume.CompileResult(ok=True, pages=2, fill_ratio=0.15, pdf_bytes=b"%PDF-2p")
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.93, pdf_bytes=b"%PDF-1p")

    final_tex, final_res, final_sel = run_agent.fit_and_compile_selection(
        bank,
        sel_over,
        compile_fn=fake_overflow_then_fit,
    )
    assert final_res.ok and final_res.pages == 1
    # Required bullets must survive
    assert "exp_example_etl" in final_sel.selected_bullets["exp_example_corp"]
    assert "exp_ta_grading" in final_sel.selected_bullets["exp_example_uni_ta"]
    assert final_tex.count(r"\item ") < 10

    # 2. Underfill promotion: fill_ratio < 0.9 promotes backup bullets then generic_fill skills,
    #    and reverts any promotion that spills to page 2.
    sel_sparse = resume_bank.resolve_selection(
        bank,
        {
            "experience_ids": ["exp_example_corp", "exp_example_uni_ta"],
            "project_ids": ["proj_distributed_log_analyzer"],
            "bullet_ids": ["exp_example_etl", "exp_ta_grading", "proj_log_parser"],
            "skill_ids": ["python", "sql"],
        },
    )
    # Remove an optional bullet to ensure backup_bullets is non-empty
    if "exp_example_ci" in sel_sparse.selected_bullets["exp_example_corp"]:
        sel_sparse.selected_bullets["exp_example_corp"].remove("exp_example_ci")
        sel_sparse.backup_bullets.insert(0, ("experience", "exp_example_corp", "exp_example_ci"))

    def fake_sparse_until_promoted(tex: str) -> build_resume.CompileResult:
        # Adding "TypeScript" spills onto 2 pages -> must be reverted!
        if "TypeScript" in tex:
            return build_resume.CompileResult(ok=True, pages=2, fill_ratio=0.1, pdf_bytes=b"%PDF-2p")
        has_backup_bullet = "25+ pytest integration checks" in tex
        has_generic_skill = "Bash" in tex or "Docker" in tex
        if has_backup_bullet and has_generic_skill:
            return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.92, pdf_bytes=b"%PDF-1p")
        if has_backup_bullet:
            return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.84, pdf_bytes=b"%PDF-1p")
        return build_resume.CompileResult(ok=True, pages=1, fill_ratio=0.75, pdf_bytes=b"%PDF-1p")

    promoted_tex, promoted_res, promoted_sel = run_agent.fit_and_compile_selection(
        bank,
        sel_sparse,
        compile_fn=fake_sparse_until_promoted,
    )
    assert promoted_res.ok and promoted_res.pages == 1
    assert promoted_res.fill_ratio >= 0.9
    assert "exp_example_ci" in promoted_sel.selected_bullets["exp_example_corp"]
    assert "TypeScript" not in promoted_tex  # spilled to 2 pages -> reverted
    assert "Bash" in promoted_tex or "Docker" in promoted_tex


def test_publications_pool_and_missing_yaml_backward_compat(tmp_path: Path):
    from resume_agent.discovery import resume_parser

    bank_dir = _copy_bank(tmp_path)
    bank = resume_bank.load_resume_bank(bank_dir)
    assert len(bank.publications) == 1
    assert bank.publications[0].id == "pub_distributed_cache_2025"
    assert bank.selection_limits.max_publications == 3
    assert bank.pinned_sections == ("experience", "education", "skills")

    # Plain text and BM25 parser include publications
    plain = resume_bank.bank_to_plain_text(bank)
    assert "Publications" in plain
    assert "Adaptive Partitioning" in plain
    parsed = resume_parser.parse_resume_bank_obj(bank)
    assert "partitioning" in parsed.corpus_tokens

    # Missing publications.yaml cleanly defaults to publications: []
    (bank_dir / "publications.yaml").unlink()
    bank_no_pubs = resume_bank.load_resume_bank(bank_dir)
    assert bank_no_pubs.publications == ()

    # Backward compatibility when bank.yaml omits pinned_sections and publications from section_order
    bank_yaml = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_yaml.pop("pinned_sections", None)
    bank_yaml["section_order"] = ["experience", "education", "skills", "projects"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_yaml), encoding="utf-8")
    bank_legacy = resume_bank.load_resume_bank(bank_dir)
    assert bank_legacy.pinned_sections == ("experience", "education", "skills")
    assert bank_legacy.section_order == ("experience", "education", "skills", "projects")


def test_pinned_sections_and_unpinned_omission_and_catalog(tmp_path: Path):
    bank_dir = _copy_bank(tmp_path)
    pubs_data = {
        "publications": [
            {
                "id": "pub_pinned",
                "title": "Pinned Systems Paper",
                "authors": "J. Doe",
                "venue": "SysConf 2025",
                "url": "https://example.org/p1",
                "format": "Conference",
                "notes": "Best paper finalist.",
                "tags": ["systems"],
                "pinned": True,
            },
            {
                "id": "pub_opt_1",
                "title": "Optional ML Paper",
                "authors": "J. Doe, B. Lee",
                "venue": "MLConf 2024",
                "url": "",
                "format": "Workshop",
                "notes": "",
                "tags": ["ml"],
                "pinned": False,
            },
            {
                "id": "pub_opt_2",
                "title": "Optional Vision Paper",
                "authors": "J. Doe",
                "venue": "VisionConf 2023",
                "pinned": False,
            },
        ]
    }
    (bank_dir / "publications.yaml").write_text(yaml.safe_dump(pubs_data), encoding="utf-8")
    bank = resume_bank.load_resume_bank(bank_dir)

    # Catalog & prompt include publications and selected_publication_ids
    catalog = run_agent._build_resume_catalog(bank)
    assert catalog["pinned_sections"] == ["experience", "education", "skills"]
    assert catalog["selection_limits"]["max_publications"] == 3
    assert len(catalog["publications"]) == 3
    prompt = run_agent.build_selection_prompt(bank, "Backend Engineer role", {})
    assert "selected_publication_ids" in prompt

    # Unpinned section (projects) with [] from LLM -> omitted from rendered LaTeX
    # Pinned section (experience) with [] from LLM -> still populated with >=1 item
    sel_omit_proj = resume_bank.resolve_selection(
        bank,
        {
            "experience_ids": [],
            "project_ids": [],
            "selected_publication_ids": ["pub_opt_1"],
        },
    )
    assert len(sel_omit_proj.experience_ids) >= 1
    assert sel_omit_proj.project_ids == []
    assert sel_omit_proj.publication_ids == ["pub_pinned", "pub_opt_1"]

    tex = resume_bank.render_resume_tex(bank, sel_omit_proj)
    assert r"\header{Experience}" in tex
    assert r"\header{Projects}" not in tex
    assert r"\header{Publications}" in tex
    assert "Pinned Systems Paper" in tex
    assert "Optional ML Paper" in tex
    assert "Optional Vision Paper" not in tex

    # get_default_header_settings returns strictly non-personal defaults
    defaults = resume_bank.get_default_header_settings()
    assert defaults["pinned_sections"] == ["experience", "education", "skills"]
    assert defaults["section_order"] == ["experience", "education", "publications", "skills", "projects"]
    assert defaults["selection_limits"]["max_publications"] == 3
    assert "header" not in defaults
