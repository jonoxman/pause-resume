from __future__ import annotations

import copy
import shutil
import sys
import types
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.discovery import resume_parser
from resume_agent.ops import dashboard
from resume_agent.tailoring import build_resume, run_agent


def _copy_template_bank(tmp_path: Path) -> Path:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    return bank_dir


def _seed_dashboard_fixture(tmp_path: Path) -> dict[str, Any]:
    bank_dir = _copy_template_bank(tmp_path)
    (bank_dir / "template.tex").unlink(missing_ok=True)

    db_path = tmp_path / "jobs.db"
    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    csv_path = tailored_dir / "batch_summary.csv"
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"

    apply_cfg = copy.deepcopy(config_loader.load_apply_config())
    apply_cfg["dashboard"] = {"host": "127.0.0.1", "port": 8765, "auto_open_browser": False}
    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")

    ops_cfg = copy.deepcopy(config_loader.load_operations_config(missing_ok=True))
    ops_cfg_path = tmp_path / "operations.yaml"
    ops_cfg_path.write_text(yaml.safe_dump(ops_cfg, sort_keys=False), encoding="utf-8")

    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        yaml.safe_dump(
            copy.deepcopy(
                config_loader.load_raw_profile(config_loader.TEMPLATES_DIR / "config" / "profile.example.yaml")
            ),
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    db.init_db(db_path)

    return {
        "bank_dir": bank_dir,
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "queue_dir": queue_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "apply_cfg_path": apply_cfg_path,
        "ops_cfg_path": ops_cfg_path,
        "profile_path": profile_path,
    }


def _make_client(fx: dict[str, Any], tmp_path: Path) -> TestClient:
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        profile_path=fx["profile_path"],
        resume_bank_dir=fx["bank_dir"],
        tailored_dir=fx["tailored_dir"],
        queue_dir=fx["queue_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. PublicationItem loading, saving, validation, LaTeX rendering & BM25
# ---------------------------------------------------------------------------


def test_publication_loading_backward_compat_absent_and_empty(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)

    # Present from template
    bank = resume_bank.load_resume_bank(bank_dir)
    assert len(bank.publications) == 1
    pub = bank.publications[0]
    assert isinstance(pub, resume_bank.PublicationItem)
    assert pub.id == "pub_distributed_cache_2025"

    # Absent publications.yaml -> empty tuple
    (bank_dir / "publications.yaml").unlink()
    bank_absent = resume_bank.load_resume_bank(bank_dir)
    assert bank_absent.publications == ()

    # Empty publications.yaml ({}) -> empty tuple
    (bank_dir / "publications.yaml").write_text("{}\n", encoding="utf-8")
    bank_empty_dict = resume_bank.load_resume_bank(bank_dir)
    assert bank_empty_dict.publications == ()

    # publications: [] -> empty tuple
    (bank_dir / "publications.yaml").write_text("publications: []\n", encoding="utf-8")
    bank_empty_list = resume_bank.load_resume_bank(bank_dir)
    assert bank_empty_list.publications == ()


def test_publication_save_and_validation_errors(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)

    # Save valid publications (minimal + full fields)
    saved = resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_full",
                    "title": "Zero-Copy Packet Processing",
                    "authors": "J. Doe, K. Patel",
                    "venue": "NSDI 2025",
                    "url": "https://example.org/nsdi25",
                    "format": "Full Paper",
                    "notes": "Oral presentation.",
                    "tags": ["networking", "systems"],
                    "pinned": True,
                },
                {
                    "id": "pub_min",
                    "title": "Short Workshop Note",
                    "authors": "J. Doe",
                    "venue": "HotNets 2024",
                },
            ]
        },
    )
    assert len(saved.publications) == 2
    assert saved.publications[0].pinned is True
    assert saved.publications[1].url == ""
    assert saved.publications[1].format == ""
    assert saved.publications[1].notes == ""
    assert saved.publications[1].pinned is False

    before_yaml = (bank_dir / "publications.yaml").read_text(encoding="utf-8")

    # Duplicate ID rejected without overwriting disk
    with pytest.raises(resume_bank.ResumeBankValidationError, match="duplicate publication ID"):
        resume_bank.save_publications_yaml(
            bank_dir,
            {
                "publications": [
                    {"id": "dup_1", "title": "A", "authors": "X", "venue": "V1"},
                    {"id": "dup_1", "title": "B", "authors": "Y", "venue": "V2"},
                ]
            },
        )
    assert (bank_dir / "publications.yaml").read_text(encoding="utf-8") == before_yaml

    # Unescaped LaTeX hazard (%) in notes rejected without overwriting disk
    with pytest.raises(resume_bank.ResumeBankValidationError, match="LaTeX syntax hazard"):
        resume_bank.save_publications_yaml(
            bank_dir,
            {
                "publications": [
                    {
                        "id": "pub_bad_tex",
                        "title": "Valid Title",
                        "authors": "J. Doe",
                        "venue": "ICML 2025",
                        "notes": "Top 5% of submissions",
                    }
                ]
            },
        )
    assert (bank_dir / "publications.yaml").read_text(encoding="utf-8") == before_yaml

    # Non-list publications rejected
    (bank_dir / "publications.yaml").write_text("publications: not-a-list\n", encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="expected list"):
        resume_bank.load_resume_bank(bank_dir)


def test_publication_latex_rendering_macro_and_fallback_no_bullets(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_rich",
                    "title": "Scalable Feature Stores",
                    "authors": "J. Doe, A. Smith",
                    "venue": "SysML 2025",
                    "url": "https://example.org/sysml",
                    "format": "Workshop Paper",
                    "notes": "Best paper runner-up.",
                    "pinned": True,
                },
                {
                    "id": "pub_bare",
                    "title": "Minimal Preprint",
                    "authors": "J. Doe",
                    "venue": "arXiv 2024",
                    "pinned": True,
                },
            ]
        },
    )
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {"selected_publication_ids": ["pub_rich", "pub_bare"]})

    # 1. Default template uses \resumePubItem macro
    tex_macro = resume_bank.render_resume_tex(bank, sel)
    pub_sec = tex_macro.split(r"\header{Publications}")[1].split(r"\header{")[0]
    assert r"\resumePubItem{\href{https://example.org/sysml}{\textbf{Scalable Feature Stores}}}{J. Doe, A. Smith}{SysML 2025 (Workshop Paper)}{Best paper runner-up.}" in pub_sec
    assert r"\resumePubItem{\textbf{Minimal Preprint}}{J. Doe}{arXiv 2024}{}" in pub_sec
    assert r"\vspace{1.0mm}" in pub_sec
    assert r"\begin{itemize}" not in pub_sec
    assert r"\item" not in pub_sec

    # 2. Custom template without \resumePubItem falls back to inline LaTeX without bullets
    custom_tpl = (
        r"\documentclass[10pt]{article}" "\n"
        r"\newcommand{\header}[1]{\section*{#1}}" "\n"
        r"\begin{document}" "\n"
        r"%%HEADER%%" "\n"
        r"%%SECTIONS%%" "\n"
        r"\end{document}" "\n"
    )
    (bank_dir / "template.tex").write_text(custom_tpl, encoding="utf-8")
    bank_fallback = resume_bank.load_resume_bank(bank_dir)
    tex_fb = resume_bank.render_resume_tex(bank_fallback, sel)
    pub_sec_fb = tex_fb.split(r"\header{Publications}")[1].split(r"\header{")[0]
    assert r"\href{https://example.org/sysml}{\textbf{Scalable Feature Stores}}\\" in pub_sec_fb
    assert r"J. Doe, A. Smith \hfill \textit{SysML 2025 (Workshop Paper)}\\" in pub_sec_fb
    assert r"Best paper runner-up.\\" in pub_sec_fb
    assert r"\textbf{Minimal Preprint}\\" in pub_sec_fb
    assert r"J. Doe \hfill \textit{arXiv 2024}\\" in pub_sec_fb
    assert r"\begin{itemize}" not in pub_sec_fb
    assert r"\item" not in pub_sec_fb


def test_publication_plain_text_and_bm25_corpus_inclusion(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_bm25",
                    "title": "Quorum Consensus in Geo-Replicated Databases",
                    "authors": "J. Doe, M. Chen",
                    "venue": "VLDB 2025",
                    "url": "https://example.org/vldb25",
                    "format": "Research Track",
                    "notes": "Achieved sub-millisecond tail latency.",
                }
            ]
        },
    )
    bank = resume_bank.load_resume_bank(bank_dir)
    plain = resume_bank.bank_to_plain_text(bank)
    assert "=== Publications ===" in plain
    assert "Quorum Consensus in Geo-Replicated Databases (https://example.org/vldb25)" in plain
    assert "VLDB 2025 [Research Track]" in plain
    assert "Achieved sub-millisecond tail latency." in plain

    parsed = resume_parser.parse_resume_bank_obj(bank)
    for tok in ("quorum", "consensus", "vldb", "millisecond"):
        assert tok in parsed.corpus_tokens

    # When publications list is empty, plain text omits === Publications ===
    resume_bank.save_publications_yaml(bank_dir, {"publications": []})
    bank_no_pubs = resume_bank.load_resume_bank(bank_dir)
    assert "=== Publications ===" not in resume_bank.bank_to_plain_text(bank_no_pubs)


# ---------------------------------------------------------------------------
# 2. run_agent.py tailoring prompt & selected_publication_ids constraints
# ---------------------------------------------------------------------------


def test_run_agent_prompts_and_usable_ids_include_publications(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    bank = resume_bank.load_resume_bank(bank_dir)

    catalog = run_agent._build_resume_catalog(bank)
    assert catalog["pinned_sections"] == ["experience", "education", "skills"]
    assert catalog["selection_limits"]["max_publications"] == 3
    assert catalog["publications"][0]["id"] == "pub_distributed_cache_2025"

    single_prompt = run_agent.build_selection_prompt(bank, "Staff Distributed Systems Engineer", {"job_id": "J1"})
    batch_prompt = run_agent.build_batch_selection_prompt(
        bank, [("J1", tmp_path / "j1.txt", "Staff Distributed Systems Engineer")], {}
    )
    for prompt in (single_prompt, batch_prompt):
        assert '"selected_publication_ids": [str]' in prompt
        assert "Sections in pinned_sections must include >= 1 item when available" in prompt

    assert run_agent._has_usable_selection_ids(bank, {"selected_publication_ids": ["pub_distributed_cache_2025"]})
    assert run_agent._has_usable_selection_ids(bank, {"publication_ids": ["pub_distributed_cache_2025"]})
    assert not run_agent._has_usable_selection_ids(bank, {"selected_publication_ids": ["nonexistent_pub"]})


def test_selected_publication_ids_pinned_and_max_publications_enforcement(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    bank_raw = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_raw["selection_limits"]["max_publications"] = 2
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_raw, sort_keys=False), encoding="utf-8")

    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {"id": "pub_p1", "title": "Pinned One", "authors": "A", "venue": "V1", "pinned": True},
                {"id": "pub_o1", "title": "Opt One", "authors": "A", "venue": "V2", "pinned": False},
                {"id": "pub_o2", "title": "Opt Two", "authors": "A", "venue": "V3", "pinned": False},
                {"id": "pub_o3", "title": "Opt Three", "authors": "A", "venue": "V4", "pinned": False},
            ]
        },
    )
    bank = resume_bank.load_resume_bank(bank_dir)

    # Pinned pub_p1 is always included even if omitted; only 1 optional slot remains (max_publications=2)
    sel = resume_bank.resolve_selection(
        bank,
        {
            "selected_publication_ids": ["pub_o3", "pub_o1", "pub_unknown"],
        },
    )
    assert sel.publication_ids == ["pub_p1", "pub_o3"]
    assert "pub_unknown" in sel.rejected_ids
    assert sel.optional_publication_priority == ["pub_o3"]

    # If pinned count exceeds max_publications, all pinned pubs are still kept
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {"id": "pub_p1", "title": "Pinned 1", "authors": "A", "venue": "V1", "pinned": True},
                {"id": "pub_p2", "title": "Pinned 2", "authors": "A", "venue": "V2", "pinned": True},
                {"id": "pub_p3", "title": "Pinned 3", "authors": "A", "venue": "V3", "pinned": True},
                {"id": "pub_o1", "title": "Opt 1", "authors": "A", "venue": "V4", "pinned": False},
            ]
        },
    )
    bank_many_pinned = resume_bank.load_resume_bank(bank_dir)
    sel_many = resume_bank.resolve_selection(
        bank_many_pinned,
        {"selected_publication_ids": ["pub_o1"]},
    )
    assert sel_many.publication_ids == ["pub_p1", "pub_p2", "pub_p3"]
    assert sel_many.optional_publication_priority == []


def test_fit_and_compile_drops_unpinned_publications_on_overflow(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {"id": "pub_1", "title": "Paper One", "authors": "A", "venue": "V1", "pinned": False},
                {"id": "pub_2", "title": "Paper Two", "authors": "A", "venue": "V2", "pinned": False},
            ]
        },
    )
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {"selected_publication_ids": ["pub_1", "pub_2"]})

    # Simulate 2 pages whenever pub_2 or pub_1 is present, 1 page once all optional pubs are dropped
    def _mock_compile(tex: str) -> build_resume.CompileResult:
        has_pub = ("Paper One" in tex) or ("Paper Two" in tex)
        return build_resume.CompileResult(
            ok=True,
            pages=2 if has_pub else 1,
            fill_ratio=0.95,
            pdf_bytes=b"%PDF-1.4\n",
        )

    _, res, final_sel = run_agent.fit_and_compile_selection(bank, sel, compile_fn=_mock_compile)
    assert res.pages == 1
    assert final_sel.publication_ids == []

    # When publications IS in pinned_sections, fit_and_compile_selection keeps >= 1 publication
    bank_raw = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_raw["pinned_sections"] = ["experience", "education", "skills", "publications"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_raw, sort_keys=False), encoding="utf-8")
    bank_pinned_pub = resume_bank.load_resume_bank(bank_dir)
    sel_pinned = resume_bank.resolve_selection(bank_pinned_pub, {"selected_publication_ids": ["pub_1", "pub_2"]})

    _, res_pinned, final_sel_pinned = run_agent.fit_and_compile_selection(
        bank_pinned_pub, sel_pinned, compile_fn=_mock_compile
    )
    assert len(final_sel_pinned.publication_ids) == 1
    assert res_pinned.pages == 2


# ---------------------------------------------------------------------------
# 3. pinned_sections defaults, validation, and render inclusion/omission
# ---------------------------------------------------------------------------


def test_pinned_sections_validation_and_behavior(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    bank = resume_bank.load_resume_bank(bank_dir)
    assert bank.pinned_sections == ("experience", "education", "skills")

    # Unknown section in pinned_sections -> validation error
    bank_raw = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bad_unknown = copy.deepcopy(bank_raw)
    bad_unknown["pinned_sections"] = ["experience", "awards"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bad_unknown, sort_keys=False), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="unknown section"):
        resume_bank.load_resume_bank(bank_dir)

    # Duplicate section in pinned_sections -> validation error
    bad_dup = copy.deepcopy(bank_raw)
    bad_dup["pinned_sections"] = ["experience", "experience"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bad_dup, sort_keys=False), encoding="utf-8")
    with pytest.raises(resume_bank.ResumeBankValidationError, match="duplicate section"):
        resume_bank.load_resume_bank(bank_dir)

    # Restore valid defaults: experience/education/skills pinned; projects/publications unpinned
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_raw, sort_keys=False), encoding="utf-8")
    bank_default = resume_bank.load_resume_bank(bank_dir)

    # Empty LLM arrays for all sections:
    # - pinned sections (experience, education, skills) STILL populate & render
    # - unpinned sections (projects, publications) omit completely
    sel_empty = resume_bank.resolve_selection(
        bank_default,
        {
            "experience_ids": [],
            "education_ids": [],
            "skill_ids": [],
            "project_ids": [],
            "selected_publication_ids": [],
        },
    )
    assert len(sel_empty.experience_ids) >= 1
    assert len(sel_empty.education_ids) >= 1
    assert any(sel_empty.selected_skills_by_cat.values())
    assert sel_empty.project_ids == []
    assert sel_empty.publication_ids == []

    tex_empty = resume_bank.render_resume_tex(bank_default, sel_empty)
    assert r"\header{Experience}" in tex_empty
    assert r"\header{Education}" in tex_empty
    assert r"\header{Skills}" in tex_empty
    assert r"\header{Projects}" not in tex_empty
    assert r"\header{Publications}" not in tex_empty

    # Selecting >= 1 item in unpinned sections includes them
    first_proj_id = bank_default.projects[0].id
    first_pub_id = bank_default.publications[0].id
    sel_with_unpinned = resume_bank.resolve_selection(
        bank_default,
        {
            "project_ids": [first_proj_id],
            "selected_publication_ids": [first_pub_id],
        },
    )
    tex_with_unpinned = resume_bank.render_resume_tex(bank_default, sel_with_unpinned)
    assert r"\header{Projects}" in tex_with_unpinned
    assert r"\header{Publications}" in tex_with_unpinned

    # Unpinning experience & education (with non-pinned entries) and pinning projects & publications reverses the behavior
    for fname in ("experience.yaml", "education.yaml"):
        raw_sec = yaml.safe_load((bank_dir / fname).read_text(encoding="utf-8"))
        for entry in raw_sec.get("experiences") or raw_sec.get("educations") or []:
            entry["pinned"] = False
        (bank_dir / fname).write_text(yaml.safe_dump(raw_sec, sort_keys=False), encoding="utf-8")

    flipped = copy.deepcopy(bank_raw)
    flipped["pinned_sections"] = ["projects", "publications"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(flipped, sort_keys=False), encoding="utf-8")
    bank_flipped = resume_bank.load_resume_bank(bank_dir)

    sel_flipped = resume_bank.resolve_selection(
        bank_flipped,
        {
            "experience_ids": [],
            "education_ids": [],
            "project_ids": [],
            "selected_publication_ids": [],
        },
    )
    assert sel_flipped.experience_ids == []
    assert sel_flipped.education_ids == []
    assert len(sel_flipped.project_ids) >= 1
    assert len(sel_flipped.publication_ids) >= 1
    tex_flipped = resume_bank.render_resume_tex(bank_flipped, sel_flipped)
    assert r"\header{Experience}" not in tex_flipped
    assert r"\header{Education}" not in tex_flipped
    assert r"\header{Projects}" in tex_flipped
    assert r"\header{Publications}" in tex_flipped


# ---------------------------------------------------------------------------
# 4. POST /api/resume-bank/restore-defaults
# ---------------------------------------------------------------------------


def test_restore_defaults_resets_pins_limits_order_and_preserves_personal_and_entries(tmp_path: Path):
    fx = _seed_dashboard_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    initial = client.get("/api/resume-bank").json()
    bank_payload = copy.deepcopy(initial["bank"])
    bank_payload["header"] = {
        "full_name": "Dr. Ada Lovelace",
        "contact_items": ["ada@analyticalengine.org", "555-0101"],
        "links": [{"label": "Scholar", "url": "https://scholar.example.org/ada"}],
    }
    bank_payload["pinned_sections"] = ["publications"]
    bank_payload["section_order"] = ["publications", "projects", "skills", "education", "experience"]
    bank_payload["section_titles"]["publications"] = "Selected Papers"
    bank_payload["selection_limits"] = {
        "max_experience_entries": 1,
        "max_bullets_per_experience": 2,
        "max_projects": 4,
        "max_bullets_per_project": 1,
        "max_publications": 7,
        "max_skills_per_category": 5,
        "min_page_fill_ratio": 0.75,
    }
    assert client.put("/api/resume-bank/bank", json=bank_payload).status_code == 200

    res = client.post("/api/resume-bank/restore-defaults")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["profile_outdated_notified"] is True

    # Reset fields match SelectionLimits & DEFAULT_PINNED_SECTIONS & ALLOWED_SECTIONS
    assert body["pinned_sections"] == ["experience", "education", "skills"]
    assert body["bank"]["pinned_sections"] == ["experience", "education", "skills"]
    assert body["bank"]["section_order"] == [
        "experience",
        "education",
        "publications",
        "skills",
        "projects",
    ]
    assert body["selection_limits"] == {
        "max_experience_entries": 3,
        "max_bullets_per_experience": 4,
        "max_projects": 2,
        "max_bullets_per_project": 3,
        "max_publications": 3,
        "max_skills_per_category": 10,
        "min_page_fill_ratio": 0.9,
    }

    # Personal header info, section_titles, and all entries preserved
    assert body["bank"]["header"] == bank_payload["header"]
    assert body["bank"]["section_titles"]["publications"] == "Selected Papers"
    assert len(body["experiences"]) == len(initial["experiences"])
    assert len(body["educations"]) == len(initial["educations"])
    assert len(body["projects"]) == len(initial["projects"])
    assert len(body["publications"]) == len(initial["publications"])
    assert len(body["skills"]["skills"]) == len(initial["skills"]["skills"])

    # Persisted on disk
    reloaded = resume_bank.load_resume_bank(fx["bank_dir"])
    assert reloaded.pinned_sections == ("experience", "education", "skills")
    assert reloaded.header.full_name == "Dr. Ada Lovelace"
    assert reloaded.selection_limits.max_publications == 3


# ---------------------------------------------------------------------------
# 5. Profile / Resume Bank saves do NOT reset unsubmitted jobs & notify hook
# ---------------------------------------------------------------------------


def test_profile_and_resume_bank_saves_preserve_jobs_and_invoke_notification_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fx = _seed_dashboard_fixture(tmp_path)

    # Seed unsubmitted jobs in PREFILTER_PASSED and TAILORED statuses
    jid_prefilter, _ = db.upsert_job(
        raw_text="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme",
        role="Backend Engineer",
        status="PREFILTER_PASSED",
        db_path=fx["db_path"],
    )
    jid_tailored, _ = db.upsert_job(
        raw_text="Systems Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/102",
        company="Acme",
        role="Systems Engineer",
        status="TAILORED",
        db_path=fx["db_path"],
    )

    # Spy on resume_agent.ops.notifications.raise_profile_outdated_notification
    notified_dbs: list[Path] = []
    stub_notifs = types.ModuleType("resume_agent.ops.notifications")
    stub_notifs.raise_profile_outdated_notification = lambda db_path: notified_dbs.append(Path(db_path))
    monkeypatch.setitem(sys.modules, "resume_agent.ops.notifications", stub_notifs)

    client = _make_client(fx, tmp_path)
    initial = client.get("/api/resume-bank").json()

    # 1. PUT /api/profile
    prof = client.get("/api/profile").json()["profile"]
    prof["personal"]["city"] = "Seattle"
    r_prof = client.put("/api/profile", json=prof)
    assert r_prof.status_code == 200
    assert r_prof.json()["profile_outdated_notified"] is True

    # 2. PUT /api/resume-bank/bank
    r_bank = client.put("/api/resume-bank/bank", json=initial["bank"])
    assert r_bank.status_code == 200
    assert r_bank.json()["profile_outdated_notified"] is True

    # 3. PUT /api/resume-bank/experience
    r_exp = client.put("/api/resume-bank/experience", json={"experiences": initial["experiences"]})
    assert r_exp.status_code == 200
    assert r_exp.json()["profile_outdated_notified"] is True

    # 4. PUT /api/resume-bank/education
    r_edu = client.put("/api/resume-bank/education", json={"educations": initial["educations"]})
    assert r_edu.status_code == 200
    assert r_edu.json()["profile_outdated_notified"] is True

    # 5. PUT /api/resume-bank/skills
    r_skills = client.put("/api/resume-bank/skills", json=initial["skills"])
    assert r_skills.status_code == 200
    assert r_skills.json()["profile_outdated_notified"] is True

    # 6. PUT /api/resume-bank/publications
    r_pubs = client.put("/api/resume-bank/publications", json={"publications": initial["publications"]})
    assert r_pubs.status_code == 200
    assert r_pubs.json()["profile_outdated_notified"] is True

    # 7. POST /api/resume-bank/restore-defaults
    r_restore = client.post("/api/resume-bank/restore-defaults")
    assert r_restore.status_code == 200
    assert r_restore.json()["profile_outdated_notified"] is True

    # Notification hook was invoked for all 7 mutations with the resolved DB path
    assert len(notified_dbs) == 7
    assert all(p == fx["db_path"].resolve() for p in notified_dbs)

    # Unsubmitted jobs were NOT reset
    assert db.get_job(jid_prefilter, db_path=fx["db_path"])["status"] == "PREFILTER_PASSED"
    assert db.get_job(jid_tailored, db_path=fx["db_path"])["status"] == "TAILORED"


def test_format_publication_authors_for_line_dynamic_truncation_and_latex_macros():
    # 1. Short list fits completely without et al., preserving exact order
    short = resume_bank.format_publication_authors_for_line(
        "Jane Doe, John Smith, Alex Lee",
        venue="NeurIPS 2025",
    )
    assert short == "Jane Doe, John Smith, Alex Lee"

    # 2. Long list with LaTeX bolding on a middle author shortens to initials and keeps first, user, last
    many = (
        "Alice Johnson, Bob Williams, \\textbf{Jane Doe}, Carol Davis, "
        "David Miller, Emily Wilson, Frank Moore, Grace Taylor"
    )
    truncated = resume_bank.format_publication_authors_for_line(
        many,
        venue="ICML 2025",
        format_label="Conference",
        user_full_name="Jane Doe",
        max_line_units=75.0,
    )
    assert r"\textit{et al.}" in truncated
    assert "A. Johnson" in truncated
    assert r"\textbf{J. Doe}" in truncated
    assert "G. Taylor" in truncated
    assert (
        truncated.index("A. Johnson")
        < truncated.index(r"\textbf{J. Doe}")
        < truncated.index("G. Taylor")
    )
    assert "Frank Moore" not in truncated
    # Visual width + venue + gap fits within max_line_units
    visual_authors = len(resume_bank.clean_latex_inline(truncated))
    visual_venue = len(resume_bank.clean_latex_inline("ICML 2025 (Conference)"))
    assert visual_authors + visual_venue + 4.0 <= 75.0

    # 3. Comma inside {...} LaTeX group is not split mid-group
    grouped = resume_bank.format_publication_authors_for_line(
        r"\textbf{Doe, Jane}, Smith, John, Lee, Alex",
        venue="ACL 2025",
        max_line_units=36.0,
    )
    assert grouped.startswith(r"\textbf{Doe, J.}")
    assert "Alex" in grouped
    assert grouped.endswith(r"\textit{et al.}")


def test_publication_latex_rendering_truncates_many_authors_cleanly(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)
    many_authors = ", ".join([f"Author {i} Lastname" for i in range(1, 15)])
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_many_authors",
                    "title": "Large Scale Systems",
                    "authors": many_authors,
                    "venue": "SOSP 2025",
                    "format": "Conference",
                    "pinned": True,
                }
            ]
        },
    )
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {"selected_publication_ids": ["pub_many_authors"]})
    tex = resume_bank.render_resume_tex(bank, sel)
    pub_sec = tex.split(r"\header{Publications}")[1].split(r"\header{")[0]
    assert r"\textit{et al.}" in pub_sec
    assert "Author 14 Lastname" not in pub_sec
    assert r"\resumePubItem{\textbf{Large Scale Systems}}" in pub_sec

