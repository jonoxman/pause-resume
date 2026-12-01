from __future__ import annotations

import copy
import csv
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db, resume_bank
from resume_agent.ops import dashboard
from resume_agent.tailoring import build_resume


def _seed_resume_bank_fixture(tmp_path: Path) -> dict[str, Any]:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    # Start without custom template.tex so default template fallback and custom save/reset are exercised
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
    }


def _make_client(
    fx: dict[str, Any],
    tmp_path: Path,
    *,
    llm_client: Any = None,
    pdflatex_exe: str | None = None,
) -> TestClient:
    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        resume_bank_dir=fx["bank_dir"],
        tailored_dir=fx["tailored_dir"],
        queue_dir=fx["queue_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
        llm_client=llm_client,
        pdflatex_exe=pdflatex_exe,
    )
    return TestClient(app)


def test_resume_bank_crud_endpoints(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # 1. GET full resume bank
    r_get = client.get("/api/resume-bank")
    assert r_get.status_code == 200
    data = r_get.json()
    assert data["bank"]["header"]["full_name"] == "Jane Doe"
    assert len(data["experiences"]) == 3
    assert len(data["educations"]) == 2
    assert len(data["projects"]) == 3
    assert data["template"]["is_custom"] is False
    assert "%%HEADER%%" in data["template"]["content"]

    # 2. PUT bank.yaml
    bank_payload = copy.deepcopy(data["bank"])
    bank_payload["header"]["full_name"] = "Alex Taylor"
    bank_payload["selection_limits"]["max_projects"] = 1
    r_bank = client.put("/api/resume-bank/bank", json=bank_payload)
    assert r_bank.status_code == 200
    assert r_bank.json()["bank"]["header"]["full_name"] == "Alex Taylor"
    assert r_bank.json()["reset_count"] == 0
    assert r_bank.json()["preserved_count"] == 0
    reloaded = resume_bank.load_resume_bank(fx["bank_dir"])
    assert reloaded.header.full_name == "Alex Taylor"
    assert reloaded.selection_limits.max_projects == 1

    # 3. PUT experience.yaml
    exp_payload = copy.deepcopy(data["experiences"])
    exp_payload[0]["title"] = "Staff Software Engineer"
    exp_payload[0]["bullets"][0]["required"] = True
    exp_payload[0]["bullets"][0]["tags"] = ["backend", "scale"]
    r_exp = client.put("/api/resume-bank/experience", json={"experiences": exp_payload})
    assert r_exp.status_code == 200
    assert r_exp.json()["experiences"][0]["title"] == "Staff Software Engineer"
    assert resume_bank.load_resume_bank(fx["bank_dir"]).experiences[0].title == "Staff Software Engineer"

    # 4. PUT education.yaml
    edu_payload = copy.deepcopy(data["educations"])
    edu_payload[0]["notes"] = ["GPA: 3.92/4.00", "Dean's Honors List"]
    edu_payload[0]["coursework"].append({"id": "cw_compilers", "name": "Compilers", "tags": ["systems"]})
    r_edu = client.put("/api/resume-bank/education", json={"educations": edu_payload})
    assert r_edu.status_code == 200
    assert "Dean's Honors List" in r_edu.json()["educations"][0]["notes"]
    assert len(resume_bank.load_resume_bank(fx["bank_dir"]).educations[0].coursework) == 4

    # 5. PUT skills.yaml
    skills_payload = copy.deepcopy(data["skills"])
    skills_payload["rules"]["max_tier3_total"] = 1
    skills_payload["skills"].append(
        {
            "id": "rust",
            "name": "Rust",
            "category": "languages",
            "tier": 3,
            "always_include": False,
            "generic_fill": True,
            "aliases": ["cargo"],
        }
    )
    r_sk = client.put("/api/resume-bank/skills", json=skills_payload)
    assert r_sk.status_code == 200
    assert r_sk.json()["skills"]["rules"]["max_tier3_total"] == 1
    assert any(s["id"] == "rust" for s in r_sk.json()["skills"]["skills"])

    # 6. POST / PUT / DELETE projects
    new_proj = {
        "id": "proj_vector_index",
        "name": "Vector Search Index",
        "url": "https://github.com/example/vector-index",
        "dates": "2026",
        "pinned": True,
        "tags": ["search", "systems"],
        "skills": ["python", "rust"],
        "bullets": [
            {
                "id": "proj_vec_b1",
                "text": "Built an HNSW vector index supporting 1M embeddings in 15ms P99.",
                "required": True,
                "exclusive_group": None,
                "skills": ["python"],
                "tags": ["search"],
            }
        ],
    }
    r_pcreate = client.post("/api/resume-bank/projects", json=new_proj)
    assert r_pcreate.status_code == 200
    created_fname = r_pcreate.json()["filename"]
    assert (fx["bank_dir"] / "projects" / created_fname).is_file()

    new_proj["name"] = "Vector Search Engine"
    r_pput = client.put("/api/resume-bank/projects/proj_vector_index", json=new_proj)
    assert r_pput.status_code == 200
    assert r_pput.json()["project"]["name"] == "Vector Search Engine"

    r_pdel = client.delete("/api/resume-bank/projects/proj_vector_index")
    assert r_pdel.status_code == 200
    assert r_pdel.json()["deleted"] is True
    assert not (fx["bank_dir"] / "projects" / created_fname).exists()
    assert client.delete("/api/resume-bank/projects/proj_vector_index").status_code == 404

    # 7. GET / PUT / DELETE template.tex
    r_tpl_get = client.get("/api/resume-bank/template")
    assert r_tpl_get.status_code == 200
    assert r_tpl_get.json()["is_custom"] is False

    custom_tpl = r_tpl_get.json()["default_content"].replace("10pt", "11pt")
    r_tpl_put = client.put("/api/resume-bank/template", json={"content": custom_tpl})
    assert r_tpl_put.status_code == 200
    assert r_tpl_put.json()["is_custom"] is True
    assert (fx["bank_dir"] / "template.tex").is_file()
    assert "11pt" in (fx["bank_dir"] / "template.tex").read_text(encoding="utf-8")

    r_tpl_del = client.delete("/api/resume-bank/template")
    assert r_tpl_del.status_code == 200
    assert r_tpl_del.json()["is_custom"] is False
    assert not (fx["bank_dir"] / "template.tex").exists()


def test_resume_bank_validation_422_preserves_disk_files(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    before_bank = (fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8")
    before_exp = (fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8")
    before_skills = (fx["bank_dir"] / "skills.yaml").read_text(encoding="utf-8")

    current = client.get("/api/resume-bank").json()

    # Unescaped '%' in header full_name -> 422
    bad_bank = copy.deepcopy(current["bank"])
    bad_bank["header"]["full_name"] = "Jane 100% Doe"
    assert client.put("/api/resume-bank/bank", json=bad_bank).status_code == 422
    assert (fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8") == before_bank

    # Duplicate bullet ID across experiences -> 422
    bad_exp = copy.deepcopy(current["experiences"])
    bad_exp[1]["bullets"][0]["id"] = bad_exp[0]["bullets"][0]["id"]
    assert client.put("/api/resume-bank/experience", json={"experiences": bad_exp}).status_code == 422
    assert (fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8") == before_exp

    # Unescaped '&' in bullet text -> 422
    bad_exp2 = copy.deepcopy(current["experiences"])
    bad_exp2[0]["bullets"][0]["text"] = "Built R&D tooling"
    assert client.put("/api/resume-bank/experience", json={"experiences": bad_exp2}).status_code == 422
    assert (fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8") == before_exp

    # Unknown skill category -> 422
    bad_skills = copy.deepcopy(current["skills"])
    bad_skills["skills"][0]["category"] = "nonexistent_cat"
    assert client.put("/api/resume-bank/skills", json=bad_skills).status_code == 422
    assert (fx["bank_dir"] / "skills.yaml").read_text(encoding="utf-8") == before_skills

    # Template missing %%SECTIONS%% -> 422 and no template.tex created
    assert client.put("/api/resume-bank/template", json={"content": "\\begin{document}%%HEADER%%\\end{document}"}).status_code == 422
    assert not (fx["bank_dir"] / "template.tex").exists()

    # Project path traversal / bad ID rejected
    assert client.delete("/api/resume-bank/projects/..%2Fsecret").status_code == 422
    assert client.delete("/api/resume-bank/projects/.hidden").status_code == 422

    # Invalid preview mode -> 422
    assert client.post("/api/resume-bank/preview", json={"mode": "bogus"}).status_code == 422


def test_resume_bank_import_tex_verbatim_and_smart(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)

    sample_tex = r"""
\documentclass[letterpaper,10pt]{article}
\newcommand{\header}[1]{\section*{#1}}
\begin{document}
\begin{center}
    {\Huge \scshape {Morgan Vance}}\\
    555-123-4567 $\cdot$ morgan@example.com $\cdot$ \href{https://github.com/mvance}{GitHub}
\end{center}

\header{Experience}
\textbf{Northstar Labs} \hfill Seattle, WA\\
\textit{Backend Intern} \hfill May 2025 -- Aug 2025\\
\begin{itemize}
    \item Shipped async Python ingestion pipelines handling 10M+ daily events with 99.9\% reliability.
\end{itemize}

\header{Education}
\textbf{State University} \hfill May 2026\\
B.S. in Computer Science \hfill Seattle, WA\\
Relevant Coursework: Operating Systems, Distributed Systems\\

\header{Skills}
\begin{tabular}{@{}ll@{}}
    \textbf{Languages:} & Python, SQL, Go\\
\end{tabular}

\header{Projects}
\href{https://github.com/mvance/kvstore}{\textbf{Raft KV Store}}\\
\begin{itemize}
    \item Implemented leader election and log replication in Go with 100\% deterministic simulation tests.
\end{itemize}
% ====== COMMENTED OUT PROJECTS ======
% \textbf{Offline Telemetry Daemon}\\
% \begin{itemize}
%     \item Built a zero-copy ring buffer collector in Rust reducing CPU overhead by 35\%.
% \end{itemize}
\end{document}
"""

    client = _make_client(fx, tmp_path)

    # Empty input -> 422 without touching files
    before_bank = (fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8")
    assert client.post("/api/resume-bank/import-tex", json={"tex_content": "   "}).status_code == 422
    assert (fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8") == before_bank

    # Deterministic verbatim import including commented project pool
    r_imp = client.post(
        "/api/resume-bank/import-tex",
        json={"tex_content": sample_tex, "smart_import": False},
    )
    assert r_imp.status_code == 200
    payload = r_imp.json()
    assert payload["bank"]["header"]["full_name"] == "Morgan Vance"
    assert payload["experiences"][0]["bullets"][0]["text"] == (
        r"Shipped async Python ingestion pipelines handling 10M+ daily events with 99.9\% reliability."
    )
    assert len(payload["projects"]) == 2
    assert any(p["name"] == "Offline Telemetry Daemon" for p in payload["projects"])

    # Smart import with stubbed LLM client (must verify verbatim bullets)
    class _StubLLM:
        def __init__(self, response_obj: dict[str, Any]):
            self._resp = json.dumps(response_obj)

        def complete(self, prompt: str) -> str:
            return self._resp

    bad_llm = _StubLLM(
        {
            "header": {"full_name": "Morgan Vance", "contact_items": ["morgan@example.com"], "links": []},
            "section_order": ["experience", "education", "skills", "projects"],
            "section_titles": {"experience": "Experience", "education": "Education", "skills": "Skills", "projects": "Projects"},
            "experiences": [
                {
                    "id": "exp_ns",
                    "company": "Northstar Labs",
                    "title": "Backend Intern",
                    "location": "Seattle, WA",
                    "dates": "May 2025 -- Aug 2025",
                    "bullets": [{"id": "b1", "text": "REWRITTEN BULLET PROSE"}],
                }
            ],
            "educations": [],
            "skills": {"categories": [{"id": "lang", "label": "Languages"}], "skills": []},
            "projects": [],
        }
    )
    bad_client = _make_client(fx, tmp_path, llm_client=bad_llm)
    before_exp = (fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8")
    r_bad_smart = bad_client.post(
        "/api/resume-bank/import-tex",
        json={"tex_content": sample_tex, "smart_import": True},
    )
    assert r_bad_smart.status_code == 422
    assert (fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8") == before_exp

    good_llm = _StubLLM(
        {
            "header": {"full_name": "Morgan Vance", "contact_items": ["morgan@example.com"], "links": []},
            "section_order": ["experience", "education", "skills", "projects"],
            "section_titles": {"experience": "Experience", "education": "Education", "skills": "Skills", "projects": "Projects"},
            "experiences": [
                {
                    "id": "exp_ns",
                    "company": "Northstar Labs",
                    "title": "Backend Intern",
                    "location": "Seattle, WA",
                    "dates": "May 2025 -- Aug 2025",
                    "bullets": [
                        {
                            "id": "exp_ns_b1",
                            "text": r"Shipped async Python ingestion pipelines handling 10M+ daily events with 99.9\% reliability.",
                        }
                    ],
                }
            ],
            "educations": [
                {
                    "id": "edu_state",
                    "institution": "State University",
                    "degree": "B.S.",
                    "field": "Computer Science",
                    "dates": "May 2026",
                    "location": "Seattle, WA",
                    "notes": [],
                    "coursework": [],
                }
            ],
            "skills": {
                "categories": [{"id": "languages", "label": "Languages"}],
                "skills": [{"id": "python", "name": "Python", "category": "languages"}],
            },
            "projects": [
                {
                    "id": "proj_raft",
                    "name": "Raft KV Store",
                    "url": "https://github.com/mvance/kvstore",
                    "dates": None,
                    "bullets": [
                        {
                            "id": "proj_raft_b1",
                            "text": r"Implemented leader election and log replication in Go with 100\% deterministic simulation tests.",
                        }
                    ],
                }
            ],
        }
    )
    good_client = _make_client(fx, tmp_path, llm_client=good_llm)
    r_good_smart = good_client.post(
        "/api/resume-bank/import-tex",
        json={"tex_content": sample_tex, "smart_import": True},
    )
    assert r_good_smart.status_code == 200
    assert r_good_smart.json()["projects"][0]["id"] == "proj_raft"


def test_resume_bank_preview_mocked_pdflatex_modes_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx = _seed_resume_bank_fixture(tmp_path)
    recorded_runs: list[dict[str, Any]] = []
    cleanup_calls: list[tuple[Path, str | None]] = []

    orig_cleanup = build_resume.cleanup_latex_artifacts

    def _spy_cleanup(directory: Path, stem: str | None = None):
        cleanup_calls.append((directory, stem))
        return orig_cleanup(directory, stem=stem)

    monkeypatch.setattr(build_resume, "cleanup_latex_artifacts", _spy_cleanup)

    def _fake_subprocess_run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        tex_name = cmd[-1]
        tex_content = (cwd / tex_name).read_text(encoding="utf-8")
        recorded_runs.append({"cmd": list(cmd), "cwd": cwd, "tex": tex_content})
        # Write auxiliary files to verify cleanup runs
        (cwd / "preview.aux").write_text("aux", encoding="utf-8")
        (cwd / "preview.log").write_text("RESUME_FILL_PT:620.0pt/680.0pt\n", encoding="utf-8")
        (cwd / "preview.out").write_text("out", encoding="utf-8")
        if "FAIL_COMPILE_NOW" in tex_content:
            (cwd / "preview.log").write_text("! Undefined control sequence.\nl.12 \\bogusmacro\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")
        (cwd / "preview.pdf").write_bytes(b"%PDF-1.4\n%mocked\n%%EOF\n")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dashboard.subprocess, "run", _fake_subprocess_run)

    client = _make_client(fx, tmp_path, pdflatex_exe="pdflatex")

    # Default mode: respects selection_limits / pinned / required
    r_def = client.post("/api/resume-bank/preview", json={"mode": "default"})
    assert r_def.status_code == 200
    assert r_def.headers["content-type"] == "application/pdf"
    assert r_def.headers["x-resume-preview-mode"] == "default"
    assert r_def.headers["x-resume-preview-fill-ratio"] == "0.9118"
    assert r_def.content.startswith(b"%PDF-1.4")

    run0 = recorded_runs[0]
    assert "-no-shell-escape" in run0["cmd"]
    assert run0["cmd"][-1] == "preview.tex"
    assert not any(arg.startswith("-output-directory") for arg in run0["cmd"])
    assert not any("~" in arg for arg in run0["cmd"])
    assert cleanup_calls[-1][1] == "preview"
    assert not run0["cwd"].exists()  # TemporaryDirectory cleaned up

    # Mode='all': renders unpinned experiences, educations, and all projects/bullets
    r_all = client.post("/api/resume-bank/preview", json={"mode": "all"})
    assert r_all.status_code == 200
    assert r_all.headers["x-resume-preview-mode"] == "all"
    tex_all = recorded_runs[-1]["tex"]
    assert "Civic Data Lab" in tex_all
    assert "Distributed Log Analyzer" in tex_all
    assert "Model Evaluation Harness" in tex_all
    assert "Workflow Task Runner" in tex_all

    # Unsaved template_tex preview works without writing template.tex to disk
    default_tpl = (config_loader.TEMPLATES_DIR / "resume_bank" / "template.tex").read_text(encoding="utf-8")
    unsaved_tpl = default_tpl.replace("%%HEADER%%", "% UNSAVED_PREVIEW_MARKER\n%%HEADER%%")
    r_unsaved = client.post(
        "/api/resume-bank/preview",
        json={"mode": "default", "template_tex": unsaved_tpl},
    )
    assert r_unsaved.status_code == 200
    assert "UNSAVED_PREVIEW_MARKER" in recorded_runs[-1]["tex"]
    assert not (fx["bank_dir"] / "template.tex").exists()

    # Compile failure returns actionable 422 without corrupting saved files
    bad_tpl = default_tpl.replace("%%HEADER%%", "\\FAIL_COMPILE_NOW\n%%HEADER%%")
    r_err = client.post(
        "/api/resume-bank/preview",
        json={"mode": "default", "template_tex": bad_tpl},
    )
    assert r_err.status_code == 422
    assert "Undefined control sequence" in r_err.json()["detail"]
    assert not (fx["bank_dir"] / "template.tex").exists()


def test_resume_bank_preview_real_pdflatex_when_available(tmp_path: Path):
    exe = build_resume.find_pdflatex()
    if exe is None:
        pytest.skip("pdflatex not installed in environment")

    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path, pdflatex_exe=exe)

    for mode in ("default", "all"):
        resp = client.post("/api/resume-bank/preview", json={"mode": mode})
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"] == "application/pdf"
        assert resp.content.startswith(b"%PDF-")
        assert int(resp.headers["x-resume-preview-pages"]) >= 1


def test_resume_bank_mutation_resets_unsubmitted_jobs_and_preserves_protected(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)

    seeded_jobs: dict[str, int] = {}
    outside_file = tmp_path / "do_not_delete.pdf"
    outside_file.write_bytes(b"%PDF-1.4\n%outside\n%%EOF\n")

    for idx, status in enumerate(db.ALLOWED_STATUSES, start=1):
        jid, _ = db.upsert_job(
            raw_text=f"Job description for {status} #{idx}",
            canonical_url=f"https://boards.greenhouse.io/acme/jobs/{1000 + idx}",
            company=f"Company {idx}",
            role=f"Engineer {status}",
            job_id=str(1000 + idx),
            ats_type="greenhouse",
            source="ats:greenhouse:acme",
            status="DISCOVERED",
            db_path=fx["db_path"],
        )
        seeded_jobs[status] = jid

        pdf_rel = f"tailored_resumes/job_{jid}_{status.lower()}.pdf"
        tex_rel = f"tailored_resumes/job_{jid}_{status.lower()}.tex"
        (tmp_path / pdf_rel).write_bytes(b"%PDF-1.4\n%test\n%%EOF\n")
        (tmp_path / tex_rel).write_text("\\documentclass{article}\\begin{document}x\\end{document}", encoding="utf-8")

        if status != "DISCOVERED":
            stored_pdf = str(outside_file) if status == "FAILED" else pdf_rel
            db.update_tailoring_result(
                jid,
                status=status,
                fit_score=8,
                fit_reason=f"Reason for {status}",
                tailored_pdf_path=stored_pdf,
                tailored_tex_path=tex_rel,
                db_path=fx["db_path"],
            )
            if status == "FAILED":
                conn = db.get_connection(fx["db_path"])
                try:
                    with conn:
                        conn.execute(
                            "UPDATE jobs SET attempt_error = ? WHERE id = ?",
                            ("Compile failed earlier", jid),
                        )
                finally:
                    conn.close()

        if status in db.RESETTABLE_JOB_STATUSES:
            (fx["queue_dir"] / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n", encoding="utf-8")

    client = _make_client(fx, tmp_path)
    bank_payload = client.get("/api/resume-bank").json()["bank"]
    bank_payload["header"]["full_name"] = "Updated Candidate"

    r_put = client.put("/api/resume-bank/bank", json=bank_payload)
    assert r_put.status_code == 200
    body = r_put.json()
    assert body["reset_count"] == len(db.RESETTABLE_JOB_STATUSES)  # 6
    assert body["preserved_count"] == len(db.PROTECTED_JOB_STATUSES)  # 7

    # Verify resettable jobs are reset to DISCOVERED, cleared, logged, files & queue cleaned
    for status in db.RESETTABLE_JOB_STATUSES:
        jid = seeded_jobs[status]
        detail = db.get_job_detail(jid, db_path=fx["db_path"])
        assert detail is not None
        assert detail["status"] == "DISCOVERED"
        assert detail["fit_score"] is None
        assert detail["fit_reason"] is None
        assert detail["tailored_pdf_path"] is None
        assert detail["tailored_tex_path"] is None
        assert detail["attempt_error"] is None
        assert detail["events"][-1]["old_status"] == status
        assert detail["events"][-1]["new_status"] == "DISCOVERED"
        if status != "FAILED":
            assert not (fx["tailored_dir"] / f"job_{jid}_{status.lower()}.pdf").exists()
        assert not (fx["tailored_dir"] / f"job_{jid}_{status.lower()}.tex").exists()
        assert not (fx["queue_dir"] / f"job_{jid}.txt").exists()

    # Outside-jail file must NEVER be deleted
    assert outside_file.is_file()

    # Verify protected jobs remain completely untouched
    for status in db.PROTECTED_JOB_STATUSES:
        jid = seeded_jobs[status]
        detail = db.get_job_detail(jid, db_path=fx["db_path"])
        assert detail is not None
        assert detail["status"] == status
        assert detail["fit_score"] == 8
        assert detail["fit_reason"] == f"Reason for {status}"
        assert detail["tailored_pdf_path"] == f"tailored_resumes/job_{jid}_{status.lower()}.pdf"
        assert detail["tailored_tex_path"] == f"tailored_resumes/job_{jid}_{status.lower()}.tex"
        assert (fx["tailored_dir"] / f"job_{jid}_{status.lower()}.pdf").is_file()
        assert (fx["tailored_dir"] / f"job_{jid}_{status.lower()}.tex").is_file()

    # Already-DISCOVERED job untouched
    disc_detail = db.get_job_detail(seeded_jobs["DISCOVERED"], db_path=fx["db_path"])
    assert disc_detail is not None
    assert disc_detail["status"] == "DISCOVERED"
    assert (fx["tailored_dir"] / f"job_{seeded_jobs['DISCOVERED']}_discovered.pdf").is_file()

    # batch_summary.csv refreshed with DISCOVERED statuses for reset jobs
    assert fx["csv_path"].is_file()
    with fx["csv_path"].open("r", encoding="utf-8-sig", newline="") as fh:
        rows = {int(r["DB_ID"]): r for r in csv.DictReader(fh)}
    for status in db.RESETTABLE_JOB_STATUSES:
        assert rows[seeded_jobs[status]]["Status"] == "DISCOVERED"
        assert rows[seeded_jobs[status]]["PDF_Path"] == ""
    for status in db.PROTECTED_JOB_STATUSES:
        assert rows[seeded_jobs[status]]["Status"] == status


def test_resume_bank_security_guards_and_frontend_assets(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    # CSRF / Host / Origin / Sec-Fetch-Site guards on new mutating routes
    r_bad_host = client.put(
        "/api/resume-bank/template",
        json={"content": "%%HEADER%%\n%%SECTIONS%%"},
        headers={"Host": "evil.example.com"},
    )
    assert r_bad_host.status_code == 403

    r_bad_origin = client.post(
        "/api/resume-bank/import-tex",
        json={"tex_content": "hello"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_bad_origin.status_code == 403

    r_cross_site = client.delete(
        "/api/resume-bank/template",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_cross_site.status_code == 403

    # Frontend assets: zero CDNs, no about:blank, Resume Bank UI IDs present
    html = client.get("/").text
    css = client.get("/static/styles.css").text
    js = client.get("/static/app.js").text

    for blob in (html, css, js):
        assert "cdn." not in blob.lower()
        assert "unpkg.com" not in blob.lower()
        assert "jsdelivr" not in blob.lower()
        assert "fonts.googleapis.com" not in blob.lower()
    assert "about:blank" not in js

    for dom_id in (
        'data-tab="resume-bank"',
        'id="tab-resume-bank"',
        'id="rb-preview-all-toggle"',
        'id="rb-preview-btn"',
        'id="rb-preview-iframe"',
        'id="rb-save-bank-btn"',
        'id="rb-save-exp-btn"',
        'id="rb-save-edu-btn"',
        'id="rb-save-skills-btn"',
        'id="rb-new-project-btn"',
        'id="rb-save-template-btn"',
        'id="rb-reset-template-btn"',
        'id="rb-import-tex-btn"',
    ):
        assert dom_id in html
