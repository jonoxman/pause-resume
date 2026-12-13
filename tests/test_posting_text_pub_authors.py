"""Unit and edge-case tests for long job posting preservation, publication author formatting, and LaTeX rendering."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.discovery import ats_classifier, discover_ats, discover_feeds, prep_queue
from resume_agent.tailoring import build_resume, fit_scorer


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROFILE_PUBS_JS = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static" / "profile_publications.js"


# ---------------------------------------------------------------------------
# 1. Long job posting storage (>12,000 chars) vs bounded LLM truncation
# ---------------------------------------------------------------------------


def test_long_posting_preserved_in_discover_ats_feeds_and_ats_classifier():
    long_body = ("Systems engineering with Python, PyTorch, and distributed training. " * 220).strip()
    assert len(long_body) > 12_000
    tail_marker = "UNIQUE_TAIL_MARKER_12K_PLUS"
    full_desc = f"{long_body}\n\n{tail_marker}"
    assert len(full_desc) > 12_500

    ats_raw = discover_ats._format_raw_text(
        company="Acme AI",
        title="ML Systems Engineer",
        job_id="ats-12k",
        location="Remote",
        workplace_type="remote",
        canonical_url="https://boards.greenhouse.io/acmeai/jobs/123",
        description=full_desc,
    )
    assert tail_marker in ats_raw
    assert len(ats_raw.split("\n\n", 1)[1]) == len(full_desc)

    feeds_raw = discover_feeds._format_raw_text(
        company="Acme AI",
        title="ML Systems Engineer",
        job_id="feed-12k",
        location="Remote",
        workplace_type="remote",
        canonical_url="https://example.com/jobs/123",
        description=full_desc,
    )
    assert tail_marker in feeds_raw
    assert len(feeds_raw.split("\n\n", 1)[1]) == len(full_desc)

    classifier_raw = ats_classifier._format_sample_raw_text(
        company="Acme AI",
        title="ML Systems Engineer",
        job_id="cls-12k",
        location="Remote",
        canonical_url="https://boards.greenhouse.io/acmeai/jobs/123",
        description=full_desc,
        workplace="remote",
    )
    assert tail_marker in classifier_raw
    assert len(classifier_raw.split("\n\n", 1)[1]) == len(full_desc)


def test_long_posting_preserved_through_prep_queue_and_bounded_by_smart_truncate(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    queue_dir = tmp_path / "queue"
    jobs_file = tmp_path / "jobs.txt"
    filters_file = tmp_path / "filters.yaml"
    csv_file = tmp_path / "jobs.csv"

    filters_file.write_text(
        """
active_profile: "default"
profiles:
  default:
    target_role_summary: "Research Engineer."
    title_include: ["research engineer", "machine learning engineer"]
    title_exclude: []
    keywords_any: ["python", "pytorch"]
    min_keyword_matches: 1
    keywords_exclude: []
    max_years_experience: 10
    allowed_locations: ["Remote"]
    blocked_companies: []
    preferred_companies: []
    min_llm_fit_score: 5
    custom_llm_notes: ""
""".strip()
        + "\n",
        encoding="utf-8",
    )

    intro = "Company: Acme\nRole: Research Engineer\nLocation: Remote"
    eligibility = "Must be authorized to work in the US without sponsorship."
    filler = ("Python and PyTorch distributed ML infrastructure and CUDA kernel optimization. " * 220).strip()
    tail_marker = "END_OF_15K_POSTING"
    full_posting = f"{intro}\n\n{filler}\n\n{eligibility}\n\n{tail_marker}"
    assert len(full_posting) > 12_000

    jobs_file.write_text(f"===JOB===\n{full_posting}\n", encoding="utf-8")

    stats = prep_queue.run_prep_queue(
        jobs_file=jobs_file,
        db_path=db_file,
        queue_dir=queue_dir,
        filters_path=filters_file,
        csv_path=csv_file,
    )
    assert stats["inserted"] == 1
    rows = db.fetch_all_jobs(db_file)
    assert len(rows) == 1
    stored = rows[0]["raw_text"]
    assert len(stored) > 12_000
    assert tail_marker in stored
    assert stored == full_posting

    # LLM truncation in fit_scorer remains strictly bounded
    truncated_default = fit_scorer.smart_truncate_job_text(stored)
    assert len(truncated_default) <= fit_scorer.MAX_JOB_DESC_CHARS
    assert "Company: Acme" in truncated_default

    truncated_custom = fit_scorer.smart_truncate_job_text(stored, max_chars=4000)
    assert len(truncated_custom) <= 4000
    assert "Company: Acme" in truncated_custom


# ---------------------------------------------------------------------------
# 2. format_publication_authors_for_line
# ---------------------------------------------------------------------------


def test_format_publication_authors_preserves_order_and_braced_latex_names():
    # Empty / whitespace
    assert resume_bank.format_publication_authors_for_line("") == ""
    assert resume_bank.format_publication_authors_for_line("   ") == ""

    # Short list with bolding and nested braces keeps all authors without et al.
    authors = r"Alice Zhang, \textbf{Jane Doe}, {Smith, John}, Bob Lee"
    out = resume_bank.format_publication_authors_for_line(
        authors,
        venue="NeurIPS 2025",
        format_label="Conference",
        max_line_units=95.0,
    )
    assert out == r"Alice Zhang, \textbf{Jane Doe}, {Smith, John}, Bob Lee"
    assert "et al." not in out
    assert out.index("Alice Zhang") < out.index(r"\textbf{Jane Doe}") < out.index("{Smith, John}") < out.index("Bob Lee")


def test_format_publication_authors_dynamic_truncation_and_single_author_long_venue():
    # Step 2: When full names don't fit, shorten all given names to initials (preserving LaTeX wrappers)
    short_enough = resume_bank.format_publication_authors_for_line(
        r"John A. Smith, \textbf{Jane Doe}, Alice Johnson",
        venue="NeurIPS 2025",
        format_label="Conference",
        max_line_units=65.0,
    )
    assert short_enough == r"J. Smith, \textbf{J. Doe}, A. Johnson"
    assert "et al." not in short_enough

    # Step 3: Many authors + long venue keeps first, user (if present), and last with et al. for gaps
    many = ", ".join(
        [
            "Alice Johnson",
            "Bob Williams",
            r"\textbf{Jane Doe}",
            "Carol Davis",
            "David Miller",
            "Emily Wilson",
            "Frank Moore",
        ]
    )
    venue = "International Conference on Machine Learning"
    fmt = "Oral"
    max_units = 100.0

    truncated = resume_bank.format_publication_authors_for_line(
        many,
        venue=venue,
        format_label=fmt,
        user_full_name="jane doe",
        max_line_units=max_units,
    )
    assert truncated.startswith("A. Johnson")
    assert r"\textbf{J. Doe}" in truncated
    assert truncated.endswith("F. Moore")
    assert r"\textit{et al.}" in truncated
    assert "D. Miller" not in truncated

    visual_authors = len(resume_bank.clean_latex_inline(truncated))
    visual_venue = len(resume_bank.clean_latex_inline(f"{venue} ({fmt})"))
    assert visual_authors + visual_venue + 4.0 <= max_units

    # User matched even when already shortened to initial + last name
    initial_user = resume_bank.format_publication_authors_for_line(
        "Alice Johnson, Bob Williams, J. Doe, Carol Davis, David Miller, Frank Moore",
        venue=venue,
        format_label=fmt,
        user_full_name="Jane Doe",
        max_line_units=max_units,
    )
    assert "A. Johnson" in initial_user
    assert "J. Doe" in initial_user
    assert "F. Moore" in initial_user

    # Edge case: 1 author + very long venue must NOT append et al.
    single = resume_bank.format_publication_authors_for_line(
        r"\textbf{Jane Doe}",
        venue="Proceedings of the Very Long International Symposium on Distributed Computing Systems",
        format_label="Journal",
        max_line_units=60.0,
    )
    assert single == r"\textbf{J. Doe}"
    assert "et al." not in single

    # Edge case: 2 authors + very long venue keeps both first and last without et al.
    two_long = resume_bank.format_publication_authors_for_line(
        r"\textbf{Jane Doe}, John Smith",
        venue="Proceedings of the Very Long International Symposium on Distributed Computing Systems",
        max_line_units=60.0,
    )
    assert two_long == r"\textbf{J. Doe}, J. Smith"
    assert "et al." not in two_long


# ---------------------------------------------------------------------------
# 3. \resumePubItem rendering & LaTeX compilation
# ---------------------------------------------------------------------------


def test_resume_pub_item_rendering_and_template_syntax(tmp_path: Path):
    template_path = config_loader.TEMPLATES_DIR / "resume_bank" / "template.tex"
    template_src = template_path.read_text(encoding="utf-8")
    assert r"\newcommand{\resumePubItem}[4]" in template_src
    assert r"\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lr@{}}#2 & \textit{#3}\end{tabular*}" in template_src

    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)

    many_authors = ", ".join([f"Firstname{i} Lastname{i}" for i in range(1, 15)])
    resume_bank.save_publications_yaml(
        bank_dir,
        {
            "publications": [
                {
                    "id": "pub_short",
                    "title": r"Efficient Kernel Fusion \& Scheduling",
                    "authors": r"\textbf{Jane Doe}, John Smith",
                    "venue": "NeurIPS 2025",
                    "format": "Spotlight",
                    "notes": "Best Paper Finalist",
                    "pinned": True,
                },
                {
                    "id": "pub_many",
                    "title": "Distributed Training at Scale",
                    "authors": many_authors,
                    "venue": "ICML 2025",
                    "format": "Conference",
                    "notes": "",
                    "pinned": True,
                },
            ]
        },
    )

    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(
        bank,
        {"selected_publication_ids": ["pub_short", "pub_many"]},
    )
    tex = resume_bank.render_resume_tex(bank, sel)
    pub_sec = tex.split(r"\header{Publications}")[1].split(r"\header{")[0]

    assert r"\resumePubItem{\textbf{Efficient Kernel Fusion \& Scheduling}}{\textbf{Jane Doe}, John Smith}{NeurIPS 2025 (Spotlight)}{Best Paper Finalist}" in pub_sec
    assert r"\textit{et al.}" in pub_sec
    assert "F. Lastname14" in pub_sec
    assert "Firstname7" not in pub_sec

    pdflatex = build_resume.find_pdflatex()
    if pdflatex is None:
        pytest.skip("pdflatex not installed in environment")

    res = build_resume.compile_tex_source(tex, work_dir_parent=tmp_path / "compile")
    assert res.ok, f"pdflatex failed: {res.diagnostics}"
    assert res.pdf_bytes is not None and res.pdf_bytes.startswith(b"%PDF")


# ---------------------------------------------------------------------------
# 4. profile_publications.js placeholder & zero external CDN links
# ---------------------------------------------------------------------------


def test_profile_publications_js_placeholder_and_no_external_cdns():
    js = PROFILE_PUBS_JS.read_text(encoding="utf-8")

    # Authors placeholder hints at comma-separated order
    m = re.search(r'authorsIn\.placeholder\s*=\s*"([^"]+)"', js)
    assert m is not None, "Expected authorsIn.placeholder assignment"
    placeholder = m.group(1).lower()
    assert "comma-separated" in placeholder
    assert "order" in placeholder

    # Zero external CDN links
    cdn_patterns = (
        "cdn.",
        "cdnjs",
        "jsdelivr",
        "unpkg.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "ajax.googleapis.com",
    )
    low = js.lower()
    for pat in cdn_patterns:
        assert pat not in low, f"Unexpected external CDN reference '{pat}' in profile_publications.js"
