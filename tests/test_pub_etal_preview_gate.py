from __future__ import annotations

import copy
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.ops import dashboard


def _seed_bank_and_app_fixture(
    tmp_path: Path,
    *,
    allow_multi_page: bool = False,
    max_resume_pages: int = 1,
) -> dict[str, Any]:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    (bank_dir / "template.tex").unlink(missing_ok=True)

    db_path = tmp_path / "jobs.db"
    csv_path = tmp_path / "tailored_resumes" / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"

    apply_cfg = copy.deepcopy(config_loader.load_apply_config())
    apply_cfg["dashboard"] = {
        "host": "127.0.0.1",
        "port": 8765,
        "auto_open_browser": False,
    }
    apply_cfg_path = tmp_path / "apply.yaml"
    apply_cfg_path.write_text(yaml.safe_dump(apply_cfg, sort_keys=False), encoding="utf-8")

    ops_cfg = copy.deepcopy(config_loader.load_operations_config(missing_ok=True))
    ops_cfg_path = tmp_path / "operations.yaml"
    ops_cfg_path.write_text(yaml.safe_dump(ops_cfg, sort_keys=False), encoding="utf-8")

    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump(
            {
                "pipeline": {
                    "allow_multi_page_resume": allow_multi_page,
                    "max_resume_pages": max_resume_pages,
                }
            },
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
        "settings_path": settings_path,
    }


def _make_client(
    fx: dict[str, Any],
    tmp_path: Path,
    *,
    pdflatex_exe: str = "pdflatex",
) -> TestClient:
    app = dashboard.create_app(
        db_path=fx["db_path"],
        settings_path=fx["settings_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        resume_bank_dir=fx["bank_dir"],
        tailored_dir=fx["tailored_dir"],
        queue_dir=fx["queue_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
        pdflatex_exe=pdflatex_exe,
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Publication author et al. placement tests
# ---------------------------------------------------------------------------


def test_render_kept_authors_places_et_al_strictly_at_end():
    authors = ["A. Alpha", "B. Beta", "C. Gamma", "D. Delta", "E. Epsilon"]

    # No omissions -> no et al.
    assert resume_bank._render_kept_authors(authors, [0, 1, 2, 3, 4]) == (
        "A. Alpha, B. Beta, C. Gamma, D. Delta, E. Epsilon"
    )

    # Single gap -> et al. strictly at end
    assert resume_bank._render_kept_authors(authors, [0, 2, 4]) == (
        r"A. Alpha, C. Gamma, E. Epsilon, \textit{et al.}"
    )

    # Multiple gaps -> single et al. strictly at end
    out_multi = resume_bank._render_kept_authors(authors, [0, 4])
    assert out_multi == r"A. Alpha, E. Epsilon, \textit{et al.}"
    assert out_multi.count(r"\textit{et al.}") == 1


@pytest.mark.parametrize(
    "case_name,user_full_name,expected_user_token",
    [
        ("user_at_index_0", "Jane Smith", "J. Smith"),
        ("user_in_middle", "Alice User", "A. User"),
        ("user_at_last", "Paul Jones", "P. Jones"),
        ("user_adjacent_to_first", "Bob Brown", "B. Brown"),
        ("user_adjacent_to_last", "Carol White", "C. White"),
        ("user_absent_empty", "", None),
        ("user_absent_nonmatch", "Zoe Nobody", None),
    ],
)
def test_pub_authors_et_al_always_at_end_across_user_positions(
    case_name: str,
    user_full_name: str,
    expected_user_token: str | None,
):
    authors = "Jane Smith, Bob Brown, Alice User, David Lee, Carol White, Paul Jones"
    out = resume_bank.format_publication_authors_for_line(
        authors=authors,
        venue="NeurIPS 2025",
        user_full_name=user_full_name,
        max_line_units=55.0,
    )
    parts = resume_bank._split_latex_comma_list(out)
    assert parts[0] == "J. Smith", f"{case_name}: missing first author in {parts}"
    assert parts[-1] == r"\textit{et al.}", f"{case_name}: et al. not at end in {parts}"
    assert parts[-2] == "P. Jones", f"{case_name}: last author not immediately before et al. in {parts}"
    assert parts.count(r"\textit{et al.}") == 1
    assert r"\textit{et al.}" not in parts[:-1]

    if expected_user_token is not None:
        assert expected_user_token in parts[:-1]


def test_pub_authors_exact_example_and_latex_wrapper_preservation():
    authors = r"Jane Smith, \textbf{Alice User}, Bob Brown, Carol White, Paul Jones"
    out = resume_bank.format_publication_authors_for_line(
        authors=authors,
        venue="ICML 2025",
        user_full_name="Alice User",
        max_line_units=52.0,
    )
    assert out == r"J. Smith, \textbf{A. User}, P. Jones, \textit{et al.}"

    plain_authors = "Jane Smith, Alice User, Bob Brown, Carol White, Paul Jones"
    out_plain = resume_bank.format_publication_authors_for_line(
        authors=plain_authors,
        venue="ICML 2025",
        user_full_name="Alice User",
        max_line_units=52.0,
    )
    assert out_plain == r"J. Smith, A. User, P. Jones, \textit{et al.}"


def test_pub_authors_no_et_al_when_all_authors_fit():
    authors = "Jane Smith, Alice User, Paul Jones"

    # Step 1: all full names fit
    out_full = resume_bank.format_publication_authors_for_line(
        authors=authors,
        venue="ICLR",
        user_full_name="Alice User",
        max_line_units=120.0,
    )
    assert out_full == "Jane Smith, Alice User, Paul Jones"
    assert r"\textit{et al.}" not in out_full

    # Step 2: shortened initials fit
    out_short = resume_bank.format_publication_authors_for_line(
        authors=authors,
        venue="ICLR",
        user_full_name="Alice User",
        max_line_units=40.0,
    )
    assert out_short == "J. Smith, A. User, P. Jones"
    assert r"\textit{et al.}" not in out_short


# ---------------------------------------------------------------------------
# 2. fit_selection_to_max_pages priority order & multi-page tests
# ---------------------------------------------------------------------------


def test_fit_selection_to_max_pages_strict_trimming_order_and_pins(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)

    # Ensure bank has pinned_sections and realistic optional vs pinned items
    bank_doc = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_doc["pinned_sections"] = ["experience", "education", "skills"]
    bank_doc["selection_limits"] = {
        "max_experiences": 6,
        "max_projects": 6,
        "max_publications": 6,
        "max_bullets_per_entry": 6,
    }
    resume_bank.save_bank_yaml(bank_dir, bank_doc)

    # Add an optional experience entry with 1 required and 1 optional bullet
    exp_doc = yaml.safe_load((bank_dir / "experience.yaml").read_text(encoding="utf-8"))
    exp_list = list(exp_doc.get("experiences") or [])
    exp_list.append(
        {
            "id": "exp_opt_trim",
            "company": "Optional Trim Corp",
            "title": "Engineer",
            "location": "Remote",
            "dates": "2020 -- 2021",
            "pinned": False,
            "bullets": [
                {"id": "trim_req", "text": "Required trim bullet.", "required": True},
                {"id": "trim_opt", "text": "Optional trim bullet.", "required": False},
            ],
        }
    )
    resume_bank.save_experience_yaml(bank_dir, {"experiences": exp_list})

    # Ensure there is a publication
    pub_doc = yaml.safe_load((bank_dir / "publications.yaml").read_text(encoding="utf-8"))
    pubs = list(pub_doc.get("publications") or [])
    if not pubs:
        pubs.append(
            {
                "id": "pub_opt_1",
                "title": "Optional Paper",
                "authors": "J. Doe",
                "venue": "Workshop",
                "year": "2024",
                "pinned": False,
            }
        )
        resume_bank.save_publications_yaml(bank_dir, {"publications": pubs})

    bank = resume_bank.load_resume_bank(bank_dir)
    initial_sel = resume_bank.resolve_selection(bank, {})

    # Track compile steps until everything optional is exhausted
    compile_steps: list[str] = []

    def _always_overflow_compile(tex: str) -> tuple[bytes, int, float]:
        compile_steps.append(tex)
        return b"%PDF-1.4\n", 2, 1.04

    _, pages, _, final_sel = resume_bank.fit_selection_to_max_pages(
        bank,
        initial_sel,
        max_pages=1,
        compile_fn=_always_overflow_compile,
    )
    assert pages == 2
    assert len(compile_steps) > 1

    # Required bullets must NEVER be dropped, and every remaining entry keeps >= 1 bullet
    assert "trim_req" not in final_sel.selected_bullets.get("exp_opt_trim", [])  # exp_opt_trim itself was dropped in stage 3
    for eid in final_sel.experience_ids:
        exp = bank.experience_by_id()[eid]
        kept_bullets = final_sel.selected_bullets.get(eid, [])
        assert len(kept_bullets) >= 1
        for b in exp.bullets:
            if b.required:
                assert b.id in kept_bullets

    # Pinned sections retain >= 1 item; always_include skills are never dropped
    assert len(final_sel.experience_ids) >= 1
    assert len(final_sel.education_ids) >= 1
    assert sum(len(v) for v in final_sel.selected_skills_by_cat.values()) >= 1
    skill_map = bank.skill_by_id()
    for sid, sk in skill_map.items():
        if sk.always_include:
            assert sid in final_sel.selected_skills_by_cat.get(sk.category, [])

    # Unpinned projects and publications (sections not pinned) are fully dropped when overflowing
    for pid in final_sel.project_ids:
        assert bank.project_by_id()[pid].pinned
    for pid in final_sel.publication_ids:
        assert bank.publication_by_id()[pid].pinned


def test_fit_selection_to_max_pages_104pct_overflow_and_multipage_2(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    bank = resume_bank.load_resume_bank(bank_dir)
    initial_sel = resume_bank.resolve_selection(bank, {})

    # 104% 2-page overflow with non-pinned items -> trimmed to 1 page
    calls_1p: list[str] = []

    def _compile_104_to_1p(tex: str) -> tuple[bytes, int, float]:
        calls_1p.append(tex)
        overflowing = "Model Evaluation Harness" in tex
        return (b"%PDF-1.4\n", 2, 1.04) if overflowing else (b"%PDF-1.4\n", 1, 0.91)

    _, p1, fill1, sel1 = resume_bank.fit_selection_to_max_pages(
        bank, initial_sel, max_pages=1, compile_fn=_compile_104_to_1p
    )
    assert p1 == 1
    assert fill1 == pytest.approx(0.91)
    assert len(calls_1p) > 1
    assert "Model Evaluation Harness" not in resume_bank.render_resume_tex(bank, sel1)

    # Multi-page max_pages=2: 2-page doc does NOT trigger trimming (1 compile)
    calls_2p_ok: list[str] = []

    def _compile_already_2p(tex: str) -> tuple[bytes, int, float]:
        calls_2p_ok.append(tex)
        return b"%PDF-1.4\n", 2, 0.85

    _, p2_ok, _, sel2_ok = resume_bank.fit_selection_to_max_pages(
        bank, initial_sel, max_pages=2, compile_fn=_compile_already_2p
    )
    assert p2_ok == 2
    assert len(calls_2p_ok) == 1
    assert sel2_ok.project_ids == initial_sel.project_ids

    # Multi-page max_pages=2: 3-page overflow trims until 2 pages
    calls_3p: list[str] = []

    def _compile_3p_to_2p(tex: str) -> tuple[bytes, int, float]:
        calls_3p.append(tex)
        overflowing = "Model Evaluation Harness" in tex
        return (b"%PDF-1.4\n", 3, 1.12) if overflowing else (b"%PDF-1.4\n", 2, 0.88)

    _, p2_trimmed, fill2_trimmed, _ = resume_bank.fit_selection_to_max_pages(
        bank, initial_sel, max_pages=2, compile_fn=_compile_3p_to_2p
    )
    assert p2_trimmed == 2
    assert fill2_trimmed == pytest.approx(0.88)
    assert len(calls_3p) > 1


# ---------------------------------------------------------------------------
# 3. compile_staged_bank_preview & POST /api/resume-bank/preview tests
# ---------------------------------------------------------------------------


def test_compile_staged_bank_preview_default_vs_unrestricted(tmp_path: Path):
    fx = _seed_bank_and_app_fixture(tmp_path)
    bank_dir = fx["bank_dir"]

    # Add an unpinned experience so build_all_selection vs trimmed default is distinct
    exp_doc = yaml.safe_load((bank_dir / "experience.yaml").read_text(encoding="utf-8"))
    exp_list = list(exp_doc.get("experiences") or [])
    exp_list.append(
        {
            "id": "exp_unrestricted_only",
            "company": "Unrestricted Overflow Labs",
            "title": "Researcher",
            "location": "Remote",
            "dates": "2019 -- 2020",
            "pinned": False,
            "bullets": [
                {"id": "u_b1", "text": "Unrestricted overflow bullet.", "required": False},
            ],
        }
    )
    resume_bank.save_experience_yaml(bank_dir, {"experiences": exp_list})

    seen_tex: list[str] = []

    def _compile_fn(tex: str) -> tuple[bytes, int, float]:
        seen_tex.append(tex)
        overflow = "Unrestricted Overflow Labs" in tex or "Model Evaluation Harness" in tex
        return (b"%PDF-1.4\n", 2, 1.04) if overflow else (b"%PDF-1.4\n", 1, 0.90)

    # mode='default' with max_pages=1 trims down to 1 page
    _, pages_def, _ = resume_bank.compile_staged_bank_preview(
        bank_dir, compile_fn=_compile_fn, mode="default", max_pages=1
    )
    assert pages_def == 1
    assert len(seen_tex) > 1
    assert "Unrestricted Overflow Labs" not in seen_tex[-1]

    # mode='all' (Unrestricted Preview) skips trimming even when max_pages=1 is passed
    seen_tex.clear()
    _, pages_all, _ = resume_bank.compile_staged_bank_preview(
        bank_dir, compile_fn=_compile_fn, mode="all", max_pages=1
    )
    assert pages_all == 2
    assert len(seen_tex) == 1
    assert "Unrestricted Overflow Labs" in seen_tex[0]
    assert "Model Evaluation Harness" in seen_tex[0]

    with pytest.raises(resume_bank.ResumeBankValidationError):
        resume_bank.compile_staged_bank_preview(bank_dir, compile_fn=_compile_fn, mode="invalid")


@pytest.mark.parametrize(
    "allow_multi_page,max_resume_pages,overflow_pages,expected_default_pages",
    [
        (False, 1, 2, "1"),
        (True, 2, 3, "2"),
    ],
)
def test_api_preview_default_trims_to_effective_max_pages_while_all_is_unrestricted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_multi_page: bool,
    max_resume_pages: int,
    overflow_pages: int,
    expected_default_pages: str,
):
    fx = _seed_bank_and_app_fixture(
        tmp_path,
        allow_multi_page=allow_multi_page,
        max_resume_pages=max_resume_pages,
    )
    exp_doc = yaml.safe_load((fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8"))
    exp_list = list(exp_doc.get("experiences") or [])
    exp_list.append(
        {
            "id": "exp_api_overflow",
            "company": "API Overflow Systems",
            "title": "Staff Engineer",
            "location": "Remote",
            "dates": "2018 -- 2020",
            "pinned": False,
            "bullets": [
                {"id": "api_b1", "text": "API overflow bullet 1.", "required": False},
                {"id": "api_b2", "text": "API overflow bullet 2.", "required": False},
            ],
        }
    )
    resume_bank.save_experience_yaml(fx["bank_dir"], {"experiences": exp_list})

    compiled_history: list[str] = []

    def _fake_pdflatex(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        tex = (cwd / "preview.tex").read_text(encoding="utf-8")
        compiled_history.append(tex)
        still_overflowing = "API Overflow Systems" in tex or "Model Evaluation Harness" in tex
        pages = overflow_pages if still_overflowing else int(expected_default_pages)
        fill_str = "728.0pt/700.0pt" if still_overflowing else "640.0pt/700.0pt"
        (cwd / "preview.pdf").write_bytes(b"%PDF-1.4\n%ok\n%%EOF\n")
        (cwd / "preview.log").write_text(
            f"Output written on preview.pdf ({pages} pages, 19842 bytes).\n"
            f"RESUME_FILL_PT:{fill_str}\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dashboard.subprocess, "run", _fake_pdflatex)
    client = _make_client(fx, tmp_path)

    r_def = client.post("/api/resume-bank/preview", json={"mode": "default"})
    assert r_def.status_code == 200
    assert r_def.headers["x-resume-preview-mode"] == "default"
    assert r_def.headers["x-resume-preview-pages"] == expected_default_pages
    assert len(compiled_history) > 1
    assert "API Overflow Systems" not in compiled_history[-1]

    compiled_history.clear()
    r_all = client.post("/api/resume-bank/preview", json={"mode": "all"})
    assert r_all.status_code == 200
    assert r_all.headers["x-resume-preview-mode"] == "all"
    assert r_all.headers["x-resume-preview-pages"] == str(overflow_pages)
    assert len(compiled_history) == 1
    assert "API Overflow Systems" in compiled_history[0]
    assert "Model Evaluation Harness" in compiled_history[0]


# ---------------------------------------------------------------------------
# 4. index.html Unrestricted Preview label & zero external CDNs
# ---------------------------------------------------------------------------


def test_index_html_unrestricted_preview_label_and_zero_external_cdns():
    static_dir = Path(dashboard.__file__).resolve().parent / "dashboard_static"
    index_html = (static_dir / "index.html").read_text(encoding="utf-8")
    styles_css = (static_dir / "styles.css").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")

    # #rb-preview-all-toggle label must read exactly "Unrestricted Preview"
    label_match = re.search(
        r'<label[^>]*>\s*<input[^>]*id="rb-preview-all-toggle"[^>]*>\s*<span>([^<]+)</span>\s*</label>',
        index_html,
        flags=re.DOTALL,
    )
    assert label_match is not None
    assert label_match.group(1).strip() == "Unrestricted Preview"

    # Zero external CDNs across static assets
    for blob in (index_html, styles_css, app_js):
        lower = blob.lower()
        assert "cdn." not in lower
        assert "cdnjs.cloudflare.com" not in lower
        assert "unpkg.com" not in lower
        assert "jsdelivr" not in lower
        assert "fonts.googleapis.com" not in lower

    assert not re.search(r'<(script|link)[^>]+(src|href)\s*=\s*["\']https?://', index_html, flags=re.IGNORECASE)
