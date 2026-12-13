"""Unit and edge-case tests for long fit_reason preservation in run_agent.py
and publication author initial shortening / user-preserving truncation in resume_bank.py.
"""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.tailoring import run_agent


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUN_AGENT_PATH = PROJECT_ROOT / "resume_agent" / "tailoring" / "run_agent.py"

LONG_FIT_REASON = (
    "Strong alignment with your Python, FastAPI, and PyTorch production systems background. "
    "The role emphasizes distributed inference pipelines, automated evaluation harnesses, "
    "and reproducible CUDA kernel benchmarking in Toronto, directly matching your Civic Data Lab "
    "and Example Corp experience while meeting your compensation and hybrid work preferences."
)


class _FakeCompileResult:
    ok = True
    pages = 1
    fill_ratio = 0.85
    pdf_bytes = b"%PDF-1.4\n%fake\n"
    error = None
    diagnostics = ""


def _write_filter_context(queue_dir: Path, *, min_score: int = 7) -> None:
    queue_dir.mkdir(parents=True, exist_ok=True)
    (queue_dir / "_filter_context.json").write_text(
        json.dumps(
            {
                "min_llm_fit_score": min_score,
                "target_role_summary": "ML / Backend Engineer",
                "custom_llm_notes": "",
                "allowed_locations": ["Toronto", "Canada", "Remote"],
                "disallowed_locations": [],
                "residence_country": "Canada",
                "authorized_countries": ["Canada"],
            }
        ),
        encoding="utf-8",
    )


def _write_filters_and_profile(tmp_path: Path) -> tuple[Path, Path, Path]:
    filters_path = tmp_path / "filters.yaml"
    filters_path.write_text(
        "\n".join(
            [
                "active_profile: default",
                "profiles:",
                "  default:",
                "    target_role_summary: ML and Backend Engineer",
                "    title_include: []",
                "    title_exclude: []",
                "    keywords_any: []",
                "    min_keyword_matches: 0",
                "    keywords_exclude: []",
                "    max_years_experience: 10",
                "    allowed_locations:",
                "      - Toronto",
                "      - Remote",
                "    disallowed_locations: []",
                "    blocked_companies: []",
                "    preferred_companies: []",
                "    min_resume_match_score: 0.0",
                "    min_llm_fit_score: 6",
                "    custom_llm_notes: ''",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    profile_path = tmp_path / "profile.yaml"
    profile_path.write_text(
        "residence_country: Canada\nauthorized_countries:\n  - Canada\n",
        encoding="utf-8",
    )
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text("{}", encoding="utf-8")
    return filters_path, profile_path, settings_path


def _build_preselected_payload(bank_dir: Path, *, reason: str) -> dict[str, Any]:
    bank = resume_bank.load_resume_bank(bank_dir, validate_latex=False)
    all_sel = resume_bank.build_all_selection(bank)
    return {
        "company": "Acme AI",
        "role": "ML Platform Engineer",
        "job_id": "9001",
        "score": 9,
        "reason": reason,
        "experience_ids": list(all_sel.experience_ids),
        "selected_experience_ids": list(all_sel.experience_ids),
        "selected_bullets": {k: list(v) for k, v in all_sel.selected_bullets.items()},
        "selected_education_ids": list(all_sel.education_ids),
        "project_ids": list(all_sel.project_ids),
        "selected_project_ids": list(all_sel.project_ids),
        "selected_publication_ids": list(all_sel.publication_ids),
        "skill_ids": [sid for sids in all_sel.selected_skills_by_cat.values() for sid in sids],
        "selected_skill_ids": [sid for sids in all_sel.selected_skills_by_cat.values() for sid in sids],
    }


# ---------------------------------------------------------------------------
# 1. run_agent.py fit_reason preservation (>300 chars, no _clean_str(..., 180))
# ---------------------------------------------------------------------------


def test_run_agent_has_no_clean_str_180_on_fit_reason():
    assert len(LONG_FIT_REASON) > 300
    source = RUN_AGENT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_clean_str":
            # Verify no _clean_str(..., 180) call remains anywhere in run_agent.py
            has_180_arg = any(
                isinstance(arg, ast.Constant) and arg.value == 180 for arg in node.args
            ) or any(
                kw.arg == "max_len" and isinstance(kw.value, ast.Constant) and kw.value.value == 180
                for kw in node.keywords
            )
            assert not has_180_arg, f"Found unexpected _clean_str(..., 180) at line {node.lineno}"

    assert "fit_scorer._clean_fit_reason" in source


def test_batch_tailoring_preserves_long_fit_reason_from_headers_and_selection(tmp_path: Path):
    assert len(LONG_FIT_REASON) > 300

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    queue_dir = tmp_path / "queue"
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    _write_filter_context(queue_dir, min_score=7)

    # Job 1: long FIT_REASON in queue file headers
    jid1, _ = db.upsert_job(
        raw_text="Distributed ML platforms in Python and PyTorch.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/9001",
        company="Acme AI",
        role="ML Platform Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    job_file_1 = queue_dir / f"job_{jid1}.txt"
    job_file_1.write_text(
        "\n".join(
            [
                "COMPANY: Acme AI",
                "ROLE: ML Platform Engineer",
                "JOB_ID: 9001",
                "FIT_SCORE: 9",
                f"FIT_REASON: {LONG_FIT_REASON}",
                f"DB_ID: {jid1}",
                "URL: https://boards.greenhouse.io/acme/jobs/9001",
                "",
                "Distributed ML platforms in Python and PyTorch.",
            ]
        ),
        encoding="utf-8",
    )

    # Job 2: no FIT_REASON in headers, long reason returned by selection JSON
    jid2, _ = db.upsert_job(
        raw_text="CUDA kernel engineering and PyTorch compiler work.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/9002",
        company="Acme AI",
        role="Compiler Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    job_file_2 = queue_dir / f"job_{jid2}.txt"
    job_file_2.write_text(
        "\n".join(
            [
                "COMPANY: Acme AI",
                "ROLE: Compiler Engineer",
                "JOB_ID: 9002",
                "FIT_SCORE: 8",
                f"DB_ID: {jid2}",
                "URL: https://boards.greenhouse.io/acme/jobs/9002",
                "",
                "CUDA kernel engineering and PyTorch compiler work.",
            ]
        ),
        encoding="utf-8",
    )

    payload_1 = _build_preselected_payload(bank_dir, reason=LONG_FIT_REASON)
    payload_2 = {
        **_build_preselected_payload(bank_dir, reason=LONG_FIT_REASON),
        "role": "Compiler Engineer",
        "job_id": "9002",
    }

    class _FakeLLMClient:
        def complete(self, prompt: str, **_kwargs: Any) -> str:
            if "Compiler Engineer" in prompt:
                return json.dumps(payload_2)
            return json.dumps(payload_1)

    rc = run_agent.run_headless_agent(
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_path,
        output_dir=out_dir,
        skip_fit_prepass=True,
        tailor_fallback_model="",
        tailor_llm_client=_FakeLLMClient(),
        compile_fn=lambda _tex: _FakeCompileResult(),
    )
    assert rc == 0

    row1 = db.get_job(jid1, db_path=db_path)
    row2 = db.get_job(jid2, db_path=db_path)
    assert row1 is not None and row1["fit_reason"] == LONG_FIT_REASON
    assert row2 is not None and row2["fit_reason"] == LONG_FIT_REASON


def test_single_job_tailoring_preserves_long_fit_reason(tmp_path: Path):
    assert len(LONG_FIT_REASON) > 300

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    out_dir = tmp_path / "tailored"
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    filters_path, profile_path, settings_path = _write_filters_and_profile(tmp_path)

    # Case A: reason provided by tailor_llm_client selection JSON
    jid_a, _ = db.upsert_job(
        raw_text="Build distributed ML training infrastructure in Python and PyTorch.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/9101",
        company="Acme AI",
        role="ML Platform Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    payload_a = _build_preselected_payload(bank_dir, reason=LONG_FIT_REASON)

    class _FakeSingleClientA:
        def complete(self, _prompt: str, **_kwargs: Any) -> str:
            return json.dumps(payload_a)

    detail_a = run_agent.tailor_single_job(
        jid_a,
        db_path=db_path,
        resume_bank_dir=bank_dir,
        output_dir=out_dir,
        settings_path=settings_path,
        filters_path=filters_path,
        profile_path=profile_path,
        tailor_fallback_model="",
        tailor_llm_client=_FakeSingleClientA(),
        compile_fn=lambda _tex: _FakeCompileResult(),
    )
    assert detail_a["fit_reason"] == LONG_FIT_REASON

    # Case B: selection JSON omits reason -> falls back to job.fit_reason without 180-char clipping
    jid_b, _ = db.upsert_job(
        raw_text="Build distributed ML evaluation harnesses in Python and PyTorch.",
        canonical_url="https://boards.greenhouse.io/acme/jobs/9102",
        company="Acme AI",
        role="Evaluation Engineer",
        location="Toronto, ON",
        ats_type="greenhouse",
        db_path=db_path,
    )
    db.update_llm_fit(jid_b, fit_score=9, fit_reason=LONG_FIT_REASON, db_path=db_path)
    payload_b = _build_preselected_payload(bank_dir, reason="")

    class _FakeSingleClientB:
        def complete(self, _prompt: str, **_kwargs: Any) -> str:
            return json.dumps(payload_b)

    detail_b = run_agent.tailor_single_job(
        jid_b,
        db_path=db_path,
        resume_bank_dir=bank_dir,
        output_dir=out_dir,
        settings_path=settings_path,
        filters_path=filters_path,
        profile_path=profile_path,
        tailor_fallback_model="",
        tailor_llm_client=_FakeSingleClientB(),
        compile_fn=lambda _tex: _FakeCompileResult(),
    )
    assert detail_b["fit_reason"] == LONG_FIT_REASON


# ---------------------------------------------------------------------------
# 2. format_publication_authors_for_line + render_resume_tex
# ---------------------------------------------------------------------------


def test_pub_authors_keeps_full_names_when_all_fit_on_one_line():
    authors = r"John Smith, \textbf{Jane Doe}, Peter Jones"
    out = resume_bank.format_publication_authors_for_line(
        authors,
        venue="ICLR 2025",
        format_label="Poster",
        user_full_name="Jane Doe",
        max_line_units=95.0,
    )
    assert out == authors
    assert "et al." not in out


def test_pub_authors_shortens_all_given_names_to_initials_and_preserves_latex():
    # Step 2: full names exceed 1 line, shortened initials fit
    out1 = resume_bank.format_publication_authors_for_line(
        "John Smith, Peter Jones",
        venue="NeurIPS 2025",
        format_label="Conference",
        max_line_units=45.0,
    )
    assert out1 == "J. Smith, P. Jones"
    assert "et al." not in out1

    # Middle initials dropped, LaTeX wrappers preserved
    out2 = resume_bank.format_publication_authors_for_line(
        r"John A. Smith, \textbf{Jane Doe}, {\textit{Alice Marie Johnson}}",
        venue="ICML 2025",
        format_label="Oral",
        max_line_units=62.0,
    )
    assert out2 == r"J. Smith, \textbf{J. Doe}, {\textit{A. Johnson}}"
    assert "et al." not in out2

    # Braced "Last, First" format and "et al." untouched
    out3 = resume_bank.format_publication_authors_for_line(
        "{Smith, John}, {Jones, Peter}, et al.",
        venue="ACL 2025",
        max_line_units=42.0,
    )
    assert out3 == "{Smith, J.}, {Jones, P.}, et al."


@pytest.mark.parametrize(
    ("user_index", "user_name"),
    [
        (0, "Alice Johnson"),
        (1, "Bob Williams"),
        (3, "Carol Davis"),
        (5, "Emily Wilson"),
        (6, "Frank Moore"),
        (-1, "Nobody Absent"),
    ],
)
def test_pub_authors_step3_always_keeps_first_user_and_last_in_order(user_index: int, user_name: str):
    authors_list = [
        "Alice Johnson",
        "Bob Williams",
        "David Miller",
        "Carol Davis",
        "Grace Hopper",
        "Emily Wilson",
        "Frank Moore",
    ]
    # Tight line budget so Step 2 (all 7 initials ~78 chars + venue ~34 + gap 4) cannot fit,
    # forcing Step 3 gap-collapsing.
    out = resume_bank.format_publication_authors_for_line(
        ", ".join(authors_list),
        venue="Very Long Conference Name",
        format_label="Oral",
        user_full_name=user_name,
        max_line_units=76.0,
    )

    parts = resume_bank._split_latex_comma_list(out)
    assert parts[0] == "A. Johnson"
    assert parts[-1] == r"\textit{et al.}"
    assert parts[-2] == "F. Moore"
    assert parts.count(r"\textit{et al.}") == 1

    shortened_all = [resume_bank._shorten_author_to_initial(a) for a in authors_list]
    if 0 <= user_index < len(authors_list):
        expected_user = shortened_all[user_index]
        assert expected_user in parts

    # Kept non-"et al." authors must appear in strictly increasing input order
    kept_indices = [shortened_all.index(p) for p in parts if p != r"\textit{et al.}"]
    assert kept_indices == sorted(kept_indices)
    assert len(set(kept_indices)) == len(kept_indices)
    assert len(kept_indices) < len(shortened_all)


def test_pub_authors_adjacent_user_does_not_insert_et_al_between_adjacent_authors():
    authors = "Alice Johnson, Bob Williams, Carol Davis, David Miller, Emily Wilson, Frank Moore, Grace Hopper"
    # Tight budget so only mandatory indices {0, 1, 6} fit
    out_adj_first = resume_bank.format_publication_authors_for_line(
        authors,
        venue="International Symposium on Distributed Systems",
        user_full_name="Bob Williams",
        max_line_units=90.0,
    )
    parts_first = resume_bank._split_latex_comma_list(out_adj_first)
    assert parts_first[0] == "A. Johnson"
    assert "B. Williams" in parts_first
    assert parts_first[-2] == "G. Hopper"
    assert parts_first[-1] == r"\textit{et al.}"
    assert parts_first.count(r"\textit{et al.}") == 1

    # Tight budget so only mandatory indices {0, 5, 6} fit
    out_adj_last = resume_bank.format_publication_authors_for_line(
        authors,
        venue="International Symposium on Distributed Systems",
        user_full_name="Frank Moore",
        max_line_units=90.0,
    )
    parts_last = resume_bank._split_latex_comma_list(out_adj_last)
    assert parts_last[0] == "A. Johnson"
    assert "F. Moore" in parts_last
    assert parts_last[-2] == "G. Hopper"
    assert parts_last[-1] == r"\textit{et al.}"
    assert parts_last.count(r"\textit{et al.}") == 1


@pytest.mark.parametrize(
    ("author_token", "user_full_name", "expected"),
    [
        ("jane doe", "Jane Doe", True),
        ("JANE DOE", "jane doe", True),
        ("J. Doe", "Jane Doe", True),
        ("J Doe", "Jane Doe", True),
        (r"\textbf{J. Doe}", "Jane Doe", True),
        (r"\textbf{Jane Doe}*", "Jane Doe", True),
        ("Doe, Jane", "Jane Doe", True),
        ("Jane Doe", "J. Doe", True),
        ("John Doe", "Jane Doe", False),
        ("Jane Smith", "Jane Doe", False),
    ],
)
def test_is_user_author_matching_variants(author_token: str, user_full_name: str, expected: bool):
    assert resume_bank._is_user_author(author_token, user_full_name) is expected


def test_render_resume_tex_passes_bank_header_full_name_end_to_end(tmp_path: Path):
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)

    bank_yaml_path = bank_dir / "bank.yaml"
    bank_yaml_text = bank_yaml_path.read_text(encoding="utf-8").replace(
        'full_name: "Jane Doe"',
        'full_name: "Elena Rostova"',
    )
    bank_yaml_path.write_text(bank_yaml_text, encoding="utf-8")

    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_mid_full",
                    "title": "Scalable Systems Verification",
                    "authors": (
                        "Alice Johnson, Bob Williams, Carol Davis, David Miller, "
                        "Elena Rostova, Frank Moore, Grace Hopper, Henry Ford, Irene Adler"
                    ),
                    "venue": "International Conference on Machine Learning",
                    "format": "Oral",
                    "notes": "",
                    "pinned": True,
                },
                {
                    "id": "pub_mid_init",
                    "title": "Compact Kernel Scheduling",
                    "authors": (
                        r"Alice Johnson, Bob Williams, Carol Davis, \textbf{E. Rostova}, "
                        "Frank Moore, Grace Hopper, Henry Ford, Irene Adler"
                    ),
                    "venue": "Advances in Neural Information Processing Systems",
                    "format": "Spotlight",
                    "notes": "",
                    "pinned": True,
                },
            ]
        },
    )

    bank = resume_bank.load_resume_bank(bank_dir)
    assert bank.header.full_name == "Elena Rostova"
    sel = resume_bank.resolve_selection(
        bank,
        {"selected_publication_ids": ["pub_mid_full", "pub_mid_init"]},
    )
    tex = resume_bank.render_resume_tex(bank, sel)
    pub_sec = tex.split(r"\header{Publications}")[1].split(r"\header{")[0]

    assert "A. Johnson" in pub_sec
    assert "E. Rostova" in pub_sec
    assert r"\textbf{E. Rostova}" in pub_sec
    assert "I. Adler" in pub_sec
    assert pub_sec.count(r"\textit{et al.}") == 2
    for line in pub_sec.splitlines():
        if r"\textit{et al.}" in line:
            assert r"\textit{et al.}" in line.split(r"\\")[0].strip().split(",")[-1]
