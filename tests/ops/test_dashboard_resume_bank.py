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
    assert r_bank.json()["profile_outdated_notified"] is True
    reloaded = resume_bank.load_resume_bank(fx["bank_dir"])
    assert reloaded.header.full_name == "Alex Taylor"
    assert reloaded.selection_limits.max_projects == 1

    # 2b. PUT publications.yaml
    pubs_payload = copy.deepcopy(data["publications"])
    pubs_payload.append(
        {
            "id": "pub_new_2026",
            "title": "Deterministic Tailoring at Scale",
            "authors": "A. Taylor",
            "venue": "SystemsConf 2026",
            "url": "https://example.org/pub2",
            "format": "Poster",
            "notes": "Accepted poster.",
            "tags": ["systems"],
            "pinned": True,
        }
    )
    r_pubs = client.put("/api/resume-bank/publications", json={"publications": pubs_payload})
    assert r_pubs.status_code == 200
    assert len(r_pubs.json()["publications"]) == 2
    assert r_pubs.json()["profile_outdated_notified"] is True
    assert len(resume_bank.load_resume_bank(fx["bank_dir"]).publications) == 2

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


def test_resume_bank_mutation_notifies_without_auto_resetting_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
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

        if status in db.RESETTABLE_JOB_STATUSES:
            (fx["queue_dir"] / f"job_{jid}.txt").write_text(f"DB_ID: {jid}\n", encoding="utf-8")

    import sys
    import types
    notified_paths: list[Path] = []
    fake_mod = types.ModuleType("resume_agent.ops.notifications")
    fake_mod.raise_profile_outdated_notification = lambda p: notified_paths.append(Path(p))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "resume_agent.ops.notifications", fake_mod)

    client = _make_client(fx, tmp_path)
    bank_payload = client.get("/api/resume-bank").json()["bank"]
    bank_payload["header"]["full_name"] = "Updated Candidate"

    r_put = client.put("/api/resume-bank/bank", json=bank_payload)
    assert r_put.status_code == 200
    body = r_put.json()
    assert body["profile_outdated_notified"] is True
    assert "reset_count" not in body
    assert notified_paths == [fx["db_path"]]

    # Verify NO jobs were auto-reset
    for status in db.RESETTABLE_JOB_STATUSES:
        jid = seeded_jobs[status]
        detail = db.get_job_detail(jid, db_path=fx["db_path"])
        assert detail is not None
        assert detail["status"] == status
        assert (fx["queue_dir"] / f"job_{jid}.txt").is_file()
        assert (fx["tailored_dir"] / f"job_{jid}_{status.lower()}.tex").is_file()
    assert outside_file.is_file()


def test_resume_bank_restore_defaults_preserves_personal_info_and_entries(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    initial = client.get("/api/resume-bank").json()
    bank_payload = copy.deepcopy(initial["bank"])
    bank_payload["header"]["full_name"] = "Custom Name"
    bank_payload["header"]["contact_items"] = ["custom@example.com", "555-9999"]
    bank_payload["pinned_sections"] = ["projects", "publications"]
    bank_payload["section_order"] = ["projects", "skills", "publications", "education", "experience"]
    bank_payload["selection_limits"]["max_experience_entries"] = 1
    bank_payload["selection_limits"]["max_publications"] = 5

    r_put = client.put("/api/resume-bank/bank", json=bank_payload)
    assert r_put.status_code == 200

    r_restore = client.post("/api/resume-bank/restore-defaults")
    assert r_restore.status_code == 200
    restored = r_restore.json()
    assert restored["ok"] is True
    assert restored["profile_outdated_notified"] is True
    assert restored["pinned_sections"] == ["experience", "education", "skills"]
    assert restored["selection_limits"]["max_experience_entries"] == 3
    assert restored["selection_limits"]["max_publications"] == 3
    assert restored["bank"]["section_order"] == [
        "experience",
        "education",
        "publications",
        "skills",
        "projects",
    ]
    # Personal info & entries preserved
    assert restored["bank"]["header"]["full_name"] == "Custom Name"
    assert restored["bank"]["header"]["contact_items"] == ["custom@example.com", "555-9999"]
    assert len(restored["experiences"]) == len(initial["experiences"])
    assert len(restored["publications"]) == len(initial["publications"])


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
    static_dir = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static"
    html = client.get("/").text
    css = "\n".join(client.get(f"/static/{p.name}").text for p in sorted(static_dir.glob("*.css")))
    js = "\n".join(client.get(f"/static/{p.name}").text for p in sorted(static_dir.glob("*.js")))

    for blob in (html, css, js):
        assert "cdn." not in blob.lower()
        assert "unpkg.com" not in blob.lower()
        assert "jsdelivr" not in blob.lower()
        assert "fonts.googleapis.com" not in blob.lower()
    assert "about:blank" not in js

    for dom_id in (
        'data-tab="resume-bank"',
        'id="tab-resume-bank"',
        'id="theme-toggle-btn"',
        'id="action-notice-bar"',
        'id="action-notice-dismiss"',
        'id="rb-latex-warnings-dismiss"',
        'id="rb-preview-error-dismiss"',
        'id="rb-import-error"',
        'id="rb-import-error-dismiss"',
        'id="rb-preview-all-toggle"',
        'id="rb-preview-btn"',
        'id="rb-preview-iframe"',
        'id="rb-save-bank-btn"',
        'id="rb-preview-unsaved-bank-btn"',
        'id="rb-save-exp-btn"',
        'id="rb-preview-unsaved-exp-btn"',
        'id="rb-save-edu-btn"',
        'id="rb-preview-unsaved-edu-btn"',
        'id="rb-save-skills-btn"',
        'id="rb-preview-unsaved-skills-btn"',
        'id="rb-new-project-btn"',
        'id="rb-save-template-btn"',
        'id="rb-preview-unsaved-tpl-btn"',
        'id="rb-reset-template-btn"',
        'id="rb-import-tex-btn"',
    ):
        assert dom_id in html

    assert "Base Resume Preview" in html
    assert "Unrestricted Preview" in html
    assert "Show all entries (ignore limits)" not in html
    assert "Live PDF Preview" not in html
    assert "prefers-color-scheme: dark" in css
    assert ".rb-skill-card[data-tier=\"1\"]" in css
    assert ".rb-project-top-actions" in css
    assert "rb-preview-unsaved-project-btn" in js
    assert "proj.filename" not in js


def test_resume_bank_preview_multipage_count_and_cumulative_fill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fx = _seed_resume_bank_fixture(tmp_path)

    def _fake_multipage_run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        (cwd / "preview.pdf").write_bytes(b"%PDF-1.4\n%2pages\n%%EOF\n")
        (cwd / "preview.log").write_text(
            "Output written on preview.pdf (2 pages, 19842 bytes).\n"
            "RESUME_FILL_PT:210.0pt/700.0pt\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dashboard.subprocess, "run", _fake_multipage_run)
    client = _make_client(fx, tmp_path, pdflatex_exe="pdflatex")

    resp = client.post("/api/resume-bank/preview", json={"mode": "all"})
    assert resp.status_code == 200
    assert resp.headers["x-resume-preview-pages"] == "2"
    # 1 full first page + 0.30 of page 2 = 1.30
    assert resp.headers["x-resume-preview-fill-ratio"] == "1.3"

    # Real pdflatex multi-page compile check when MiKTeX is available
    exe = build_resume.find_pdflatex()
    if exe is not None:
        monkeypatch.undo()
        real_client = _make_client(fx, tmp_path, pdflatex_exe=exe)
        cur = real_client.get("/api/resume-bank").json()
        extra_exps = copy.deepcopy(cur["experiences"])
        for n in range(1, 7):
            extra_exps.append(
                {
                    "id": f"exp_extra_{n}",
                    "company": f"Overflow Corp {n}",
                    "title": "Senior Engineer",
                    "location": "Anytown, US",
                    "dates": "2020 -- 2024",
                    "pinned": True,
                    "bullets": [
                        {
                            "id": f"exp_extra_{n}_b{b}",
                            "text": f"Engineered high-throughput distributed service {n}-{b} handling 50k RPS across clusters.",
                            "required": True,
                            "exclusive_group": None,
                            "skills": ["python"],
                            "tags": ["backend"],
                        }
                        for b in (1, 2, 3)
                    ],
                }
            )
        r_real = real_client.post(
            "/api/resume-bank/preview",
            json={"mode": "all", "experiences": extra_exps},
        )
        assert r_real.status_code == 200, r_real.text
        pages = int(r_real.headers["x-resume-preview-pages"])
        assert pages >= 2
        fill_val = float(r_real.headers["x-resume-preview-fill-ratio"])
        assert fill_val > 1.0


def test_resume_bank_preview_unsaved_sections_without_mutating_disk_or_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fx = _seed_resume_bank_fixture(tmp_path)
    recorded_tex: list[str] = []

    def _fake_run(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        recorded_tex.append((cwd / cmd[-1]).read_text(encoding="utf-8"))
        (cwd / "preview.pdf").write_bytes(b"%PDF-1.4\n%unsaved\n%%EOF\n")
        (cwd / "preview.log").write_text(
            "Output written on preview.pdf (1 page, 5000 bytes).\nRESUME_FILL_PT:550.0pt/680.0pt\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dashboard.subprocess, "run", _fake_run)

    # Seed one PREFILTER_PASSED job to ensure preview NEVER resets jobs
    jid, _ = db.upsert_job(
        raw_text="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/777",
        company="Acme",
        role="Backend Engineer",
        status="PREFILTER_PASSED",
        db_path=fx["db_path"],
    )

    client = _make_client(fx, tmp_path, pdflatex_exe="pdflatex")
    cur = client.get("/api/resume-bank").json()
    disk_before = {
        f: (fx["bank_dir"] / f).read_text(encoding="utf-8")
        for f in ("bank.yaml", "experience.yaml", "education.yaml", "skills.yaml")
    }

    # 1. Unsaved Header & Limits
    unsaved_bank = copy.deepcopy(cur["bank"])
    unsaved_bank["header"]["full_name"] = "Unsaved Preview Person"
    assert client.post("/api/resume-bank/preview", json={"bank": unsaved_bank}).status_code == 200
    assert "Unsaved Preview Person" in recorded_tex[-1]

    # 2. Unsaved Experience
    unsaved_exp = copy.deepcopy(cur["experiences"])
    unsaved_exp[0]["company"] = "Unsaved Rocket Corp"
    assert client.post("/api/resume-bank/preview", json={"experiences": unsaved_exp}).status_code == 200
    assert "Unsaved Rocket Corp" in recorded_tex[-1]

    # 3. Unsaved Education
    unsaved_edu = copy.deepcopy(cur["educations"])
    unsaved_edu[0]["institution"] = "Unsaved Polytech Institute"
    assert client.post("/api/resume-bank/preview", json={"educations": unsaved_edu}).status_code == 200
    assert "Unsaved Polytech Institute" in recorded_tex[-1]

    # 4. Unsaved Skills
    unsaved_skills = copy.deepcopy(cur["skills"])
    unsaved_skills["skills"].append(
        {
            "id": "zig_unsaved",
            "name": "ZigLangUnsaved",
            "category": "languages",
            "tier": 1,
            "always_include": True,
            "generic_fill": False,
            "aliases": [],
        }
    )
    assert client.post("/api/resume-bank/preview", json={"skills": unsaved_skills}).status_code == 200
    assert "ZigLangUnsaved" in recorded_tex[-1]

    # 5. Unsaved Project (existing override + new draft)
    unsaved_proj = copy.deepcopy(cur["projects"][0])
    unsaved_proj["name"] = "Unsaved Edited Project"
    unsaved_proj["pinned"] = True
    assert (
        client.post(
            "/api/resume-bank/preview",
            json={"project": unsaved_proj, "project_target_id": unsaved_proj["id"]},
        ).status_code
        == 200
    )
    assert "Unsaved Edited Project" in recorded_tex[-1]

    new_proj_draft = {
        "id": "proj_unsaved_brand_new",
        "name": "Brand New Unsaved Draft",
        "url": None,
        "dates": None,
        "pinned": True,
        "tags": [],
        "skills": [],
        "bullets": [
            {
                "id": "proj_unsaved_b1",
                "text": "Built unsaved draft prototype.",
                "required": True,
                "exclusive_group": None,
                "skills": [],
                "tags": [],
            }
        ],
    }
    assert client.post("/api/resume-bank/preview", json={"project": new_proj_draft}).status_code == 200
    assert "Brand New Unsaved Draft" in recorded_tex[-1]

    # 6. Invalid unsaved payload returns HTTP 422 without touching disk
    bad_exp = copy.deepcopy(cur["experiences"])
    bad_exp[0]["bullets"][0]["text"] = "Bad 50% unescaped"
    assert client.post("/api/resume-bank/preview", json={"experiences": bad_exp}).status_code == 422

    # Disk files and SQLite job status remain completely untouched
    for fname, before_txt in disk_before.items():
        assert (fx["bank_dir"] / fname).read_text(encoding="utf-8") == before_txt
    assert db.get_job(jid, db_path=fx["db_path"])["status"] == "PREFILTER_PASSED"



def test_profile_tab_frontend_asset_and_contract(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    res = client.get("/static/profile_tab.js")
    assert res.status_code == 200
    js = res.text

    assert "http://" not in js
    assert "https://" not in js
    assert "about:blank" not in js
    assert "/api/profile" in js
    assert "PAUSE_FOR_HUMAN" in js
    assert "rb-panel-app-profile" in js
    assert "Pulled from Resume" in js


def test_profile_api_save_preserves_tailored_jobs(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    jid, _ = db.upsert_job(
        raw_text="Senior Python Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/888",
        company="Acme",
        role="Senior Python Engineer",
        status="TAILORED",
        db_path=fx["db_path"],
    )

    client = _make_client(fx, tmp_path)
    get_res = client.get("/api/profile")
    assert get_res.status_code == 200
    body = get_res.json()
    assert "profile" in body and "inherited" in body and "effective" in body

    payload = copy.deepcopy(body["profile"])
    payload.setdefault("personal", {})["country"] = "PAUSE_FOR_HUMAN"
    payload.setdefault("work_authorization", {})["willing_to_relocate"] = "PAUSE_FOR_HUMAN"
    put_res = client.put("/api/profile", json=payload)
    assert put_res.status_code == 200
    assert put_res.json()["profile"]["personal"]["country"] == "PAUSE_FOR_HUMAN"
    assert db.get_job(jid, db_path=fx["db_path"])["status"] == "TAILORED"


def test_resume_bank_default_preview_enforces_page_limit_deterministically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fx = _seed_resume_bank_fixture(tmp_path)
    # Seed settings with strict 1-page limit
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "pipeline:\n  allow_multi_page_resume: false\n  max_resume_pages: 1\n",
        encoding="utf-8",
    )

    # Seed an optional experience entry so optional bullets + optional projects + optional exp + optional skills exist
    exp_doc = yaml.safe_load((fx["bank_dir"] / "experience.yaml").read_text(encoding="utf-8"))
    exp_list = list(exp_doc.get("experiences") or [])
    exp_list.append(
        {
            "id": "exp_optional_extra",
            "company": "Optional Overflow Corp",
            "title": "Software Engineer",
            "location": "Remote",
            "dates": "2020 -- 2021",
            "pinned": False,
            "bullets": [
                {"id": "opt_b1", "text": "Built optional overflow service.", "required": False},
                {"id": "opt_b2", "text": "Reduced optional latency by 10\\%.", "required": False},
            ],
        }
    )
    resume_bank.save_experience_yaml(fx["bank_dir"], {"experiences": exp_list})

    compiled_tex_history: list[str] = []

    def _fake_overflow_until_trimmed(cmd, **kwargs):
        cwd = Path(kwargs["cwd"])
        tex = (cwd / "preview.tex").read_text(encoding="utf-8")
        compiled_tex_history.append(tex)
        # Simulate 2 pages (104% fill) as long as optional overflow content is still present
        still_overflowing = (
            "Optional Overflow Corp" in tex
            or "Model Evaluation Harness" in tex
            or "opt_b2" in tex
            or "Reduced optional latency" in tex
        )
        pages = 2 if still_overflowing else 1
        fill_str = "728.0pt/700.0pt" if still_overflowing else "640.0pt/700.0pt"
        (cwd / "preview.pdf").write_bytes(b"%PDF-1.4\n%trimmed\n%%EOF\n")
        (cwd / "preview.log").write_text(
            f"Output written on preview.pdf ({pages} pages, 19842 bytes).\n"
            f"RESUME_FILL_PT:{fill_str}\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dashboard.subprocess, "run", _fake_overflow_until_trimmed)
    app = dashboard.create_app(
        db_path=fx["db_path"],
        settings_path=settings_path,
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        resume_bank_dir=fx["bank_dir"],
        tailored_dir=fx["tailored_dir"],
        queue_dir=fx["queue_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
        pdflatex_exe="pdflatex",
    )
    client = TestClient(app)

    # mode='default' must trim optional items until pages <= 1
    r_def = client.post("/api/resume-bank/preview", json={"mode": "default"})
    assert r_def.status_code == 200
    assert r_def.headers["x-resume-preview-mode"] == "default"
    assert r_def.headers["x-resume-preview-pages"] == "1"
    assert len(compiled_tex_history) > 1
    final_def_tex = compiled_tex_history[-1]
    assert "Optional Overflow Corp" not in final_def_tex
    assert "Model Evaluation Harness" not in final_def_tex

    # mode='all' (Unrestricted Preview) must NOT trim and can exceed max_pages
    compiled_tex_history.clear()
    r_all = client.post("/api/resume-bank/preview", json={"mode": "all"})
    assert r_all.status_code == 200
    assert r_all.headers["x-resume-preview-mode"] == "all"
    assert r_all.headers["x-resume-preview-pages"] == "2"
    assert len(compiled_tex_history) == 1
    assert "Optional Overflow Corp" in compiled_tex_history[0]


def test_get_resume_bank_includes_layout_check(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    bank_data = yaml.safe_load((fx["bank_dir"] / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "A" * 60
    (fx["bank_dir"] / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    client = _make_client(fx, tmp_path)
    res = client.get("/api/resume-bank")
    assert res.status_code == 200
    body = res.json()
    assert "layout_check" in body
    assert body["layout_check"]["ok"] is False
    assert any(
        i.get("subtab") == "header" and i.get("field") == "full_name"
        for i in body["layout_check"]["issues"]
    )


def test_put_resume_bank_all_atomic_and_syncs_profile(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    profile_path = tmp_path / "user_data" / "config" / "profile.yaml"
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_tpl = Path("templates/config/profile.example.yaml").read_text(encoding="utf-8")
    profile_data = yaml.safe_load(profile_tpl)
    profile_data["work_authorization"]["willing_to_relocate"] = "Yes"
    profile_data["eeo_defaults"]["veteran_status"] = "No"
    profile_path.write_text(yaml.safe_dump(profile_data, sort_keys=False), encoding="utf-8")

    app = dashboard.create_app(
        db_path=fx["db_path"],
        apply_config_path=fx["apply_cfg_path"],
        operations_path=fx["ops_cfg_path"],
        resume_bank_dir=fx["bank_dir"],
        profile_path=profile_path,
        tailored_dir=fx["tailored_dir"],
        queue_dir=fx["queue_dir"],
        csv_path=fx["csv_path"],
        digest_dir=fx["digest_dir"],
        backup_dir=fx["backup_dir"],
        project_root=tmp_path,
    )
    client = TestClient(app)
    loaded = client.get("/api/resume-bank").json()

    # Invalid staged payload must 422 and leave disk untouched
    bad_payload = {
        "bank": {**loaded["bank"], "header": {**loaded["bank"]["header"], "full_name": "Should Not Persist"}},
        "template": {"is_custom": True, "content": "invalid template without markers"},
    }
    bad_res = client.put("/api/resume-bank/all", json=bad_payload)
    assert bad_res.status_code == 422
    assert client.get("/api/resume-bank").json()["bank"]["header"]["full_name"] == loaded["bank"]["header"]["full_name"]

    # Valid multi-section update persists atomically and syncs profile.yaml without clobbering EEO/work_auth
    good_bank = copy.deepcopy(loaded["bank"])
    good_bank["header"]["full_name"] = "Ada Lovelace"
    good_exps = copy.deepcopy(loaded["experiences"])
    good_exps[0]["company"] = "Analytical Engine Co"
    good_res = client.put(
        "/api/resume-bank/all",
        json={
            "bank": good_bank,
            "experiences": good_exps,
            "educations": loaded["educations"],
            "publications": loaded["publications"],
            "skills": loaded["skills"],
            "projects": loaded["projects"],
            "template": loaded["template"],
        },
    )
    assert good_res.status_code == 200, good_res.text
    gbody = good_res.json()
    assert gbody["profile_outdated_notified"] is True
    assert gbody["layout_check"]["ok"] is True
    assert gbody["bank"]["header"]["full_name"] == "Ada Lovelace"
    assert gbody["experiences"][0]["company"] == "Analytical Engine Co"

    synced_profile = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    assert synced_profile["personal"]["full_name"] == "Ada Lovelace"
    assert synced_profile["work_authorization"]["willing_to_relocate"] == "Yes"
    assert synced_profile["eeo_defaults"]["veteran_status"] == "No"

    # Also succeeds cleanly when profile.yaml does not exist
    profile_path.unlink()
    no_prof_res = client.put("/api/resume-bank/all", json={"bank": good_bank})
    assert no_prof_res.status_code == 200
    assert no_prof_res.json()["profile_synced"] is False


def test_profile_cache_highlights_and_jump_top_frontend_contract(tmp_path: Path):
    fx = _seed_resume_bank_fixture(tmp_path)
    client = _make_client(fx, tmp_path)

    css_res = client.get("/static/styles.css")
    assert css_res.status_code == 200
    css = css_res.text
    assert "bottom: 24px;" in css
    assert ".rb-field-error" in css
    assert ".rb-subtab-btn.rb-subtab-has-error" in css

    rb_js = client.get("/static/resume_bank_tab.js").text
    assert "/api/resume-bank/all" in rb_js
    assert "applyResumeBankLayoutHighlights" in rb_js
    assert "data-rb-subtab" in rb_js or "dataset.rbSubtab" in rb_js

    pub_js = client.get("/static/profile_publications.js").text
    assert "saveAllResumeBankSections" in pub_js
    assert "dataset.rbSubtab" in pub_js
