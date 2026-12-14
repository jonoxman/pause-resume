from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db, resume_health
from resume_agent.ops import dashboard, notifications
from resume_agent.tailoring import build_resume


def _copy_template_bank(tmp_path: Path) -> Path:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    return bank_dir


def test_evaluate_resume_layout_clean_template_bank(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    res = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _src: build_resume.CompileResult(
            ok=True, pages=1, fill_ratio=0.75, pdf_bytes=b"%PDF-1.4", error=""
        ),
    )
    assert res["ok"] is True
    assert res["max_pages"] == 1
    assert res["minimal_pages"] == 1
    assert res["offending_subtab"] is None
    assert res["issues"] == []


def test_evaluate_resume_layout_page_overflow_and_max_pages_override(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    two_page = lambda _src: build_resume.CompileResult(
        ok=True, pages=2, fill_ratio=1.4, pdf_bytes=b"%PDF-1.4", error=""
    )
    res_fail = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=two_page)
    assert res_fail["ok"] is False
    assert res_fail["minimal_pages"] == 2
    assert res_fail["offending_subtab"] in {"experience", "education", "skills", "header"}
    assert any(i["kind"] == "page_overflow" for i in res_fail["issues"])

    res_ok = resume_health.evaluate_resume_layout(bank_dir, max_pages=2, compile_fn=two_page)
    assert res_ok["ok"] is True
    assert res_ok["minimal_pages"] == 2


def test_evaluate_resume_layout_pdflatex_missing_falls_back_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    monkeypatch.setattr(
        build_resume,
        "compile_tex_source",
        lambda *_a, **_kw: build_resume.CompileResult(
            ok=False,
            pages=0,
            fill_ratio=None,
            pdf_bytes=None,
            error="LATEX_ERROR: pdflatex executable not found in PATH or MiKTeX install paths",
        ),
    )
    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1)
    assert res["ok"] is True
    assert res["minimal_pages"] == 1


def test_evaluate_resume_layout_overfull_hbox_maps_to_subtab(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)

    def _compile_with_hbox(tex_src: str) -> build_resume.CompileResult:
        lines = tex_src.splitlines()
        exp_line = next(
            (idx for idx, line in enumerate(lines, start=1) if r"\header{Experience}" in line),
            10,
        )
        return build_resume.CompileResult(
            ok=True,
            pages=1,
            fill_ratio=0.8,
            pdf_bytes=b"%PDF-1.4",
            error="",
            log_text=f"Overfull \\hbox (24.5pt too wide) in paragraph at lines {exp_line + 1}--{exp_line + 1}",
        )

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_compile_with_hbox)
    assert res["ok"] is False
    assert res["offending_subtab"] == "experience"
    assert any(i["kind"] == "line_overflow" and i["subtab"] == "experience" for i in res["issues"])


def test_evaluate_resume_layout_single_line_overflow_across_subtabs(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    pubs_path = bank_dir / "publications.yaml"
    pubs_data = yaml.safe_load(pubs_path.read_text(encoding="utf-8"))
    pubs_data["publications"][0]["venue"] = (
        "Proceedings of the International Conference on Extremely Long Workshop and Symposium Names That Overflow"
    )
    pubs_path.write_text(yaml.safe_dump(pubs_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _s: build_resume.CompileResult(
            ok=True, pages=1, fill_ratio=0.7, pdf_bytes=b"%PDF-1.4", error=""
        ),
    )
    assert res["ok"] is False
    assert res["offending_subtab"] == "publications"
    assert any(i["subtab"] == "publications" and i["kind"] == "line_overflow" for i in res["issues"])


def test_resume_layout_notification_non_dismissible_and_clear(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    row = notifications.raise_resume_layout_notification(
        db_path,
        offending_subtab="publications",
        summary="Publication venue exceeds 1-line width.",
    )
    assert row["key"] == notifications.RESUME_LAYOUT_OVERFLOW_KEY
    assert row["urgency"] == "red"
    assert row["target_tab"] == "resume-bank"
    assert row["target_subtab"] == "publications"
    assert row["dismissible"] is False
    assert row["active"] is True

    with pytest.raises(ValueError):
        notifications.dismiss_notification(db_path, notifications.RESUME_LAYOUT_OVERFLOW_KEY)

    assert notifications.clear_notification(db_path, notifications.RESUME_LAYOUT_OVERFLOW_KEY) is True
    active = notifications.get_active_notifications(db_path)
    assert all(n["key"] != notifications.RESUME_LAYOUT_OVERFLOW_KEY for n in active)


def test_dashboard_save_hooks_raise_and_clear_layout_notification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    settings_path = tmp_path / "settings.yaml"
    settings_data = copy.deepcopy(config_loader.load_settings(missing_ok=True))
    settings_path.write_text(yaml.safe_dump(settings_data, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr(
        build_resume,
        "compile_tex_source",
        lambda *_a, **_kw: build_resume.CompileResult(
            ok=True, pages=1, fill_ratio=0.75, pdf_bytes=b"%PDF-1.4", error=""
        ),
    )

    app = dashboard.create_app(
        db_path=db_path,
        resume_bank_dir=bank_dir,
        settings_path=settings_path,
        project_root=tmp_path,
    )
    client = TestClient(app)

    # Save an overflowing header name
    bank_resp = client.get("/api/resume-bank").json()
    bank_payload = copy.deepcopy(bank_resp["bank"])
    bank_payload["header"]["full_name"] = "A" * 60
    save_bad = client.put("/api/resume-bank/bank", json=bank_payload)
    assert save_bad.status_code == 200
    assert save_bad.json()["layout_check"]["ok"] is False
    assert save_bad.json()["layout_check"]["offending_subtab"] == "header"

    notifs_resp = client.get("/api/notifications").json()
    notifs = notifs_resp.get("notifications", notifs_resp.get("items", []))
    layout_notifs = [n for n in notifs if n["key"] == notifications.RESUME_LAYOUT_OVERFLOW_KEY]
    assert len(layout_notifs) == 1
    assert layout_notifs[0]["target_tab"] == "resume-bank"
    assert layout_notifs[0]["target_subtab"] == "header"
    assert layout_notifs[0]["dismissible"] is False

    # Fix the header name and save again -> notification clears automatically
    bank_payload["header"]["full_name"] = "Jane Doe"
    save_ok = client.put("/api/resume-bank/bank", json=bank_payload)
    assert save_ok.status_code == 200
    assert save_ok.json()["layout_check"]["ok"] is True

    notifs_after_resp = client.get("/api/notifications").json()
    notifs_after = notifs_after_resp.get("notifications", notifs_after_resp.get("items", []))
    assert all(n["key"] != notifications.RESUME_LAYOUT_OVERFLOW_KEY for n in notifs_after)

    # Settings save hook also returns layout_check when bank exists
    settings_put = client.put("/api/settings", json=settings_data)
    assert settings_put.status_code == 200
    assert settings_put.json()["layout_check"]["ok"] is True


def test_evaluate_resume_layout_issues_include_structured_locators(tmp_path: Path):
    bank_dir = _copy_template_bank(tmp_path)

    # Overflow header full_name
    bank_data = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "A" * 60
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    # Overflow experience bullet and company
    exp_data = yaml.safe_load((bank_dir / "experience.yaml").read_text(encoding="utf-8"))
    exp_id = exp_data["experiences"][0]["id"]
    bullet_id = exp_data["experiences"][0]["bullets"][0]["id"]
    exp_data["experiences"][0]["company"] = "C" * 105
    exp_data["experiences"][0]["bullets"][0]["text"] = "B" * 500
    (bank_dir / "experience.yaml").write_text(yaml.safe_dump(exp_data, sort_keys=False), encoding="utf-8")

    result = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _src: {"ok": True, "pages": 1, "error": "", "log_text": ""},
    )
    assert result["ok"] is False
    issues = result["issues"]
    assert all("entry_id" in i and "field" in i for i in issues)

    name_issue = next(i for i in issues if i["subtab"] == "header" and i["field"] == "full_name")
    assert name_issue["entry_id"] is None

    comp_issue = next(i for i in issues if i["subtab"] == "experience" and i["field"] == "company")
    assert comp_issue["entry_id"] == exp_id

    bullet_issue = next(i for i in issues if i["subtab"] == "experience" and i["field"] == "bullets")
    assert bullet_issue["entry_id"] == exp_id
    assert bullet_issue["bullet_id"] == bullet_id
