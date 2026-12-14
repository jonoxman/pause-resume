"""Unit tests for the permanent LaTeX-to-resume_bank importer utility."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from resume_agent.core import resume_bank
from resume_agent.ops import import_resume, init_workspace
from resume_agent.tailoring import build_resume

SAMPLE_TEX_WITH_COMMENTED_POOL = r"""\documentclass[letterpaper,10pt]{article}

\usepackage{graphicx}
\usepackage{amsmath}
\usepackage{amssymb}
\usepackage{textcomp}
\usepackage[utf8]{inputenc}
\usepackage[T1]{fontenc}
\usepackage{xcolor}
\usepackage[hidelinks]{hyperref}
\usepackage[left=0.55in,right=0.55in,top=0.5in,bottom=0.5in]{geometry}
\usepackage{enumitem}

\setlist[itemize]{leftmargin=*, nosep, topsep=1.5pt, partopsep=0pt, parsep=0pt, itemsep=1.5pt}
\pagestyle{empty}
\raggedright

\newcommand{\lineunder} {
    \vspace*{-7pt} \\
    \hspace*{-14pt} \hrulefill \\
}

\newcommand{\header} [1] {
    {\large \hspace*{-14pt}\vspace*{4pt} \textsc{#1}}
    \vspace*{-5pt} \lineunder
}

\begin{document}

%==== Profile ====%
\begin{center}
    {\Huge \scshape {Jane Doe}}\\[2pt]
    (555) 000-0000 $\cdot$ jane.doe@example.com $\cdot$ Anytown, US $\cdot$ \href{https://github.com/janedoe}{GitHub}
\end{center}
\vspace{-3mm}

%==== Experience ====%
\header{Experience}
\textbf{Example Corp} \hfill Anytown, US\\
\textit{Software Engineer Intern} \hfill May 2025 -- Aug 2025\\
\begin{itemize}
    \item Built an automated ETL validation pipeline using Python and SQL, reducing malformed daily ingestion records by 95\% across 2M+ events.
    \item Accelerated batch scoring throughput by 4x via async worker pools and Redis caching, cutting P95 latency from 420ms to 105ms.
\end{itemize}
\vspace{1.5mm}

%==== Education ====%
\header{Education}
\textbf{Example University} \hfill Graduated May 2026\\
Bachelor of Science in Computer Science \hfill Anytown, US\\
\vspace{1.5mm}

%==== Skills ====%
\header{Skills}
\begin{tabular}{@{}ll@{}}
    \textbf{Languages:} & Python, TypeScript, SQL\\
    \textbf{AI \& ML:} & PyTorch, Scikit-Learn\\
\end{tabular}
\vspace{1.5mm}

%==== Projects ====%
\header{Projects}

\textbf{Distributed Log Analyzer}\\
\begin{itemize}
    \item Built a streaming log parser in Python and DuckDB capable of querying 5M+ structured records locally under 2GB RAM.
\end{itemize}

%==== Commented Project Pool (Available for Swapping) ====%

%\vspace{1.5mm}
%\href{https://github.com/janedoe/ml-bench}{\textbf{Model Evaluation Harness}}\\
%\begin{itemize}
%    \item Benchmarked 10+ sequence classifiers via PyTorch and Scikit-Learn, improving macro-F1 by 6\% on 20,000 test examples.
%    \item Automated hyperparameter sweeps and report generation, reducing manual experiment tracking time by 50\%.
%\end{itemize}

\end{document}
"""


def test_deterministic_import_round_trip_verbatim_including_commented_pool(tmp_path: Path):
    src_tex = tmp_path / "candidate.tex"
    src_tex.write_text(SAMPLE_TEX_WITH_COMMENTED_POOL, encoding="utf-8")
    out_bank = tmp_path / "imported_bank"

    summary = import_resume.import_tex_to_resume_bank(src_tex, out_bank)
    assert summary["experiences"] == 1
    assert summary["educations"] == 1
    assert summary["skills"] == 5
    assert summary["projects"] == 2
    assert (out_bank / "template.tex").is_file()

    bank = resume_bank.load_resume_bank(out_bank)
    assert bank.header.full_name == "Jane Doe"
    assert "(555) 000-0000" in bank.header.contact_items
    assert "jane.doe@example.com" in bank.header.contact_items
    assert bank.header.links[0].url == "https://github.com/janedoe"

    # Every bullet preserved 100% verbatim
    exp_bullets = [b.text for b in bank.experiences[0].bullets]
    assert exp_bullets == [
        r"Built an automated ETL validation pipeline using Python and SQL, reducing malformed daily ingestion records by 95\% across 2M+ events.",
        "Accelerated batch scoring throughput by 4x via async worker pools and Redis caching, cutting P95 latency from 420ms to 105ms.",
    ]

    proj_by_name = {p.name: p for p in bank.projects}
    assert "Distributed Log Analyzer" in proj_by_name
    assert "Model Evaluation Harness" in proj_by_name
    assert proj_by_name["Model Evaluation Harness"].url == "https://github.com/janedoe/ml-bench"
    assert proj_by_name["Model Evaluation Harness"].bullets[0].text == (
        r"Benchmarked 10+ sequence classifiers via PyTorch and Scikit-Learn, improving macro-F1 by 6\% on 20,000 test examples."
    )

    # Round-trip render and compile via pdflatex
    sel = resume_bank.resolve_selection(
        bank,
        {"project_ids": [proj_by_name["Model Evaluation Harness"].id]},
    )
    rendered = resume_bank.render_resume_tex(bank, sel)
    assert "Benchmarked 10+ sequence classifiers" in rendered
    if build_resume.find_pdflatex():
        res = build_resume.compile_tex_source(rendered, work_dir_parent=tmp_path)
        assert res.ok is True, res.error
        assert res.pages == 1


def test_init_workspace_import_resume_cli_dispatch(tmp_path: Path):
    src_tex = tmp_path / "candidate.tex"
    src_tex.write_text(SAMPLE_TEX_WITH_COMMENTED_POOL, encoding="utf-8")
    out_bank = tmp_path / "custom_bank"

    rc = init_workspace.main(
        ["--import-resume", str(src_tex), "--output", str(out_bank)]
    )
    assert rc == 0
    assert (out_bank / "bank.yaml").is_file()
    assert len(list((out_bank / "projects").glob("*.yaml"))) == 2

    # Without --force, second run raises FileExistsError
    with pytest.raises(FileExistsError):
        import_resume.import_tex_to_resume_bank(src_tex, out_bank, force=False)


def test_smart_import_validates_verbatim_bullets(tmp_path: Path):
    src_tex = tmp_path / "custom.tex"
    src_tex.write_text(SAMPLE_TEX_WITH_COMMENTED_POOL, encoding="utf-8")

    # 1. Valid verbatim LLM extraction succeeds
    valid_payload = {
        "header": {
            "full_name": "Jane Doe",
            "contact_items": ["(555) 000-0000", "jane.doe@example.com"],
            "links": [{"label": "GitHub", "url": "https://github.com/janedoe"}],
        },
        "section_order": ["experience", "education", "skills", "projects"],
        "section_titles": {
            "experience": "Experience",
            "education": "Education",
            "skills": "Skills",
            "projects": "Projects",
        },
        "experiences": [
            {
                "id": "exp_example_corp",
                "company": "Example Corp",
                "title": "Software Engineer Intern",
                "location": "Anytown, US",
                "dates": "May 2025 -- Aug 2025",
                "bullets": [
                    {
                        "id": "b1",
                        "text": r"Built an automated ETL validation pipeline using Python and SQL, reducing malformed daily ingestion records by 95\% across 2M+ events.",
                    }
                ],
            }
        ],
        "educations": [
            {
                "id": "edu_1",
                "institution": "Example University",
                "degree": "Bachelor of Science",
                "field": "Computer Science",
                "dates": "Graduated May 2026",
                "location": "Anytown, US",
                "notes": [],
                "coursework": [],
            }
        ],
        "skills": {
            "categories": [{"id": "lang", "label": "Languages"}],
            "skills": [{"id": "py", "name": "Python", "category": "lang"}],
        },
        "projects": [
            {
                "id": "proj_ml",
                "name": "Model Evaluation Harness",
                "url": "https://github.com/janedoe/ml-bench",
                "dates": None,
                "bullets": [
                    {
                        "id": "pb1",
                        "text": r"Benchmarked 10+ sequence classifiers via PyTorch and Scikit-Learn, improving macro-F1 by 6\% on 20,000 test examples.",
                    }
                ],
            }
        ],
    }
    res = import_resume.import_tex_to_resume_bank(
        src_tex,
        tmp_path / "smart_ok",
        smart=True,
        llm_client=lambda _p: json.dumps(valid_payload),
    )
    assert res["projects"] == 1

    # 2. Rewritten / hallucinated bullet text is rejected
    rewritten_payload = dict(valid_payload)
    rewritten_payload["experiences"] = [
        {
            "id": "exp_example_corp",
            "company": "Example Corp",
            "title": "Software Engineer Intern",
            "location": "Anytown, US",
            "dates": "May 2025 -- Aug 2025",
            "bullets": [{"id": "b1", "text": "Spearheaded an innovative ETL system with 99% accuracy."}],
        }
    ]
    with pytest.raises(ValueError, match="altered bullet text"):
        import_resume.import_tex_to_resume_bank(
            src_tex,
            tmp_path / "smart_bad",
            smart=True,
            llm_client=lambda _p: json.dumps(rewritten_payload),
        )
