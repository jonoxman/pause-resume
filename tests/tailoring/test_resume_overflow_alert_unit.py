"""Comprehensive unit and UI tests for resume layout overflow alerts."""

from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest
import yaml

from resume_agent.core import config_loader, db, resume_health
from resume_agent.ops import dashboard, notifications
from resume_agent.tailoring import build_resume

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "resume_agent" / "ops" / "dashboard_static"


def _copy_template_bank(tmp_path: Path) -> Path:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(config_loader.TEMPLATES_DIR / "resume_bank", bank_dir)
    return bank_dir


def _clean_compile(_src: str) -> build_resume.CompileResult:
    return build_resume.CompileResult(
        ok=True, pages=1, fill_ratio=0.72, pdf_bytes=b"%PDF-1.4", error=""
    )


def _seed_dashboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    compile_fn: Any = None,
) -> tuple[TestClient, Path, dict[str, Any]]:
    bank_dir = _copy_template_bank(tmp_path)
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)

    settings_path = tmp_path / "settings.yaml"
    settings_data = copy.deepcopy(config_loader.load_settings(missing_ok=True))
    settings_path.write_text(yaml.safe_dump(settings_data, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr(
        build_resume,
        "compile_tex_source",
        compile_fn or (lambda *_a, **_kw: _clean_compile("")),
    )

    app = dashboard.create_app(
        db_path=db_path,
        resume_bank_dir=bank_dir,
        settings_path=settings_path,
        project_root=tmp_path,
    )
    return TestClient(app), db_path, settings_data


# ---------------------------------------------------------------------------
# resume_health.evaluate_resume_layout: minimal pinned feasibility & max_pages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("max_pages,actual_pages", [(1, 1), (2, 2), (3, 2), (5, 5)])
def test_minimal_pinned_feasibility_passes_within_max_pages(
    tmp_path: Path, max_pages: int, actual_pages: int
) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    res = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=max_pages,
        compile_fn=lambda _s: build_resume.CompileResult(
            ok=True, pages=actual_pages, fill_ratio=0.8, pdf_bytes=b"%PDF-1.4", error=""
        ),
    )
    assert res["ok"] is True
    assert res["max_pages"] == max_pages
    assert res["minimal_pages"] == actual_pages
    assert res["offending_subtab"] is None
    assert res["issues"] == []


def test_minimal_pinned_page_overflow_attributes_heaviest_section_and_clears_at_2(
    tmp_path: Path,
) -> None:
    bank_dir = _copy_template_bank(tmp_path)

    # Make publications the heaviest pinned section by pinning many publications
    pubs_path = bank_dir / "publications.yaml"
    pubs_data = yaml.safe_load(pubs_path.read_text(encoding="utf-8"))
    base_pub = copy.deepcopy(pubs_data["publications"][0])
    pubs_data["publications"] = [
        {**base_pub, "id": f"pub-{i}", "title": f"Short Paper {i}", "venue": "ICML", "pinned": True}
        for i in range(15)
    ]
    pubs_path.write_text(yaml.safe_dump(pubs_data, sort_keys=False), encoding="utf-8")

    bank_yaml = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_yaml["pinned_sections"] = ["publications", "skills"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_yaml, sort_keys=False), encoding="utf-8")

    two_page_compile = lambda _s: build_resume.CompileResult(
        ok=True, pages=2, fill_ratio=1.35, pdf_bytes=b"%PDF-1.4", error=""
    )
    res_fail = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=two_page_compile)
    assert res_fail["ok"] is False
    assert res_fail["minimal_pages"] == 2
    assert res_fail["offending_subtab"] == "publications"
    assert any(i["kind"] == "page_overflow" and i["subtab"] == "publications" for i in res_fail["issues"])

    # Respects max_pages=2 clearing a 2-page overflow
    res_pass = resume_health.evaluate_resume_layout(bank_dir, max_pages=2, compile_fn=two_page_compile)
    assert res_pass["ok"] is True
    assert res_pass["max_pages"] == 2
    assert res_pass["minimal_pages"] == 2
    assert res_pass["offending_subtab"] is None


# ---------------------------------------------------------------------------
# resume_health.evaluate_resume_layout: per-item single-line overflow checks
# ---------------------------------------------------------------------------


def test_single_line_overflow_header_name_and_contact(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    bank_path = bank_dir / "bank.yaml"
    bank_data = yaml.safe_load(bank_path.read_text(encoding="utf-8"))
    bank_data["header"]["full_name"] = "Alexandria Bartholomew-Montgomery-Featherstone"  # > 45 chars
    bank_path.write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "header"
    assert any(i["subtab"] == "header" and i["kind"] == "line_overflow" for i in res["issues"])

    # Reset name, overflow contact line (> 110 chars)
    bank_data["header"]["full_name"] = "Jane Doe"
    bank_data["header"]["contact_items"] = [
        "San Francisco Bay Area, CA",
        "jane.doe.very.long.email@example-corporation.com",
    ]
    bank_data["header"]["links"] = [
        {"label": "github.com/jane-doe-engineering-portfolio-site", "url": "https://github.com/jane"}
    ]
    bank_path.write_text(yaml.safe_dump(bank_data, sort_keys=False), encoding="utf-8")

    res2 = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res2["ok"] is False
    assert res2["offending_subtab"] == "header"
    assert any("contact/links" in i["detail"].lower() for i in res2["issues"])


def test_single_line_overflow_experience(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    exp_path = bank_dir / "experience.yaml"
    exp_data = yaml.safe_load(exp_path.read_text(encoding="utf-8"))
    exp_data["experiences"][0]["company"] = "International MegaCorp of Advanced Distributed Systems Engineering"
    exp_data["experiences"][0]["location"] = "San Francisco Bay Area, California, USA"
    exp_path.write_text(yaml.safe_dump(exp_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "experience"
    assert any(i["subtab"] == "experience" and i["kind"] == "line_overflow" for i in res["issues"])


def test_single_line_overflow_education(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    edu_path = bank_dir / "education.yaml"
    edu_data = yaml.safe_load(edu_path.read_text(encoding="utf-8"))
    edu_data["educations"][0]["institution"] = (
        "Massachusetts Institute of Technology and Advanced Computational Research Center"
    )
    edu_data["educations"][0]["dates"] = "September 2018 -- May 2022"
    edu_path.write_text(yaml.safe_dump(edu_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "education"
    assert any(i["subtab"] == "education" and i["kind"] == "line_overflow" for i in res["issues"])


def test_single_line_overflow_publications_venue_and_title(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    pubs_path = bank_dir / "publications.yaml"
    pubs_data = yaml.safe_load(pubs_path.read_text(encoding="utf-8"))
    pubs_data["publications"][0]["venue"] = (
        "Proceedings of the International Conference on Extremely Long Workshop Names That Overflow"
    )
    pubs_path.write_text(yaml.safe_dump(pubs_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "publications"
    assert any(i["subtab"] == "publications" and "venue" in i["detail"].lower() for i in res["issues"])


def test_single_line_overflow_skills(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    skills_path = bank_dir / "skills.yaml"
    skills_data = yaml.safe_load(skills_path.read_text(encoding="utf-8"))
    cat_id = skills_data["categories"][0]["id"]
    skills_data["skills"] = [
        {"id": f"sk-{i}", "name": f"VeryLongFrameworkName{i}", "category": cat_id, "always_include": True}
        for i in range(6)
    ]
    skills_path.write_text(yaml.safe_dump(skills_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "skills"
    assert any(i["subtab"] == "skills" and i["kind"] == "line_overflow" for i in res["issues"])


def test_single_line_overflow_projects(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    proj_files = sorted((bank_dir / "projects").glob("*.yaml"))
    assert proj_files, "Expected at least one template project yaml"
    proj_data = yaml.safe_load(proj_files[0].read_text(encoding="utf-8"))
    proj_data["name"] = "Distributed Multi-Region Real-Time Telemetry and Observability Control Plane Platform"
    proj_data["dates"] = "Jan 2024 -- Present"
    proj_files[0].write_text(yaml.safe_dump(proj_data, sort_keys=False), encoding="utf-8")

    res = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_clean_compile)
    assert res["ok"] is False
    assert res["offending_subtab"] == "projects"
    assert any(i["subtab"] == "projects" and i["kind"] == "line_overflow" for i in res["issues"])


def test_template_compile_error_attributes_template_subtab(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)
    res = resume_health.evaluate_resume_layout(
        bank_dir,
        max_pages=1,
        compile_fn=lambda _s: build_resume.CompileResult(
            ok=False,
            pages=0,
            fill_ratio=None,
            pdf_bytes=None,
            error="LATEX_ERROR: Undefined control sequence \\badmacro",
        ),
    )
    assert res["ok"] is False
    assert res["offending_subtab"] == "template"
    assert any(i["subtab"] == "template" and i["kind"] == "compile_error" for i in res["issues"])


# ---------------------------------------------------------------------------
# Overfull \hbox detection (> 10pt) & heuristic fallback when pdflatex missing
# ---------------------------------------------------------------------------


def test_overfull_hbox_threshold_and_subtab_mapping(tmp_path: Path) -> None:
    bank_dir = _copy_template_bank(tmp_path)

    def _compile_under_threshold(_src: str) -> build_resume.CompileResult:
        return build_resume.CompileResult(
            ok=True,
            pages=1,
            fill_ratio=0.75,
            pdf_bytes=b"%PDF-1.4",
            error="",
            log_text="Overfull \\hbox (10.0pt too wide) in paragraph at lines 12--12",
        )

    res_ok = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_compile_under_threshold)
    assert res_ok["ok"] is True

    def _compile_over_threshold(tex_src: str) -> build_resume.CompileResult:
        lines = tex_src.splitlines()
        edu_line = next(
            (idx for idx, line in enumerate(lines, start=1) if r"\header{Education}" in line),
            15,
        )
        return build_resume.CompileResult(
            ok=True,
            pages=1,
            fill_ratio=0.75,
            pdf_bytes=b"%PDF-1.4",
            error="",
            log_text=f"Overfull \\hbox (12.4pt too wide) in paragraph at lines {edu_line + 1}--{edu_line + 1}",
        )

    res_fail = resume_health.evaluate_resume_layout(bank_dir, max_pages=1, compile_fn=_compile_over_threshold)
    assert res_fail["ok"] is False
    assert res_fail["offending_subtab"] == "education"
    assert any(i["kind"] == "line_overflow" and "12.4pt" in i["detail"] for i in res_fail["issues"])


def test_pdflatex_unavailable_heuristic_fallback_detects_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank_dir = _copy_template_bank(tmp_path)

    # Pin 20 publications so heuristic line count (3 + 2 + 20*3 = 65 > 52) estimates 2 pages
    pubs_path = bank_dir / "publications.yaml"
    pubs_data = yaml.safe_load(pubs_path.read_text(encoding="utf-8"))
    base_pub = copy.deepcopy(pubs_data["publications"][0])
    pubs_data["publications"] = [
        {**base_pub, "id": f"pub-{i}", "title": f"Paper {i}", "venue": "NeurIPS", "pinned": True}
        for i in range(20)
    ]
    pubs_path.write_text(yaml.safe_dump(pubs_data, sort_keys=False), encoding="utf-8")

    bank_yaml = yaml.safe_load((bank_dir / "bank.yaml").read_text(encoding="utf-8"))
    bank_yaml["pinned_sections"] = ["publications"]
    (bank_dir / "bank.yaml").write_text(yaml.safe_dump(bank_yaml, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr(
        build_resume,
        "compile_tex_source",
        lambda *_a, **_kw: build_resume.CompileResult(
            ok=False,
            pages=0,
            fill_ratio=None,
            pdf_bytes=None,
            error="LATEX_ERROR: pdflatex executable not found in PATH",
        ),
    )

    res_1p = resume_health.evaluate_resume_layout(bank_dir, max_pages=1)
    assert res_1p["ok"] is False
    assert res_1p["minimal_pages"] == 2
    assert res_1p["offending_subtab"] == "publications"
    assert any(i["kind"] == "page_overflow" for i in res_1p["issues"])

    res_2p = resume_health.evaluate_resume_layout(bank_dir, max_pages=2)
    assert res_2p["ok"] is True
    assert res_2p["minimal_pages"] == 2


# ---------------------------------------------------------------------------
# notifications.py + dashboard.py: raise, 400 on dismiss, auto-clear on fix or multi-page
# ---------------------------------------------------------------------------


def test_dashboard_overflow_notification_non_dismissible_and_clears_on_subtab_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _db_path, _settings = _seed_dashboard(tmp_path, monkeypatch)

    pubs_data = client.get("/api/resume-bank").json()["publications"]
    bad_pubs = copy.deepcopy(pubs_data)
    bad_pubs[0]["venue"] = (
        "Proceedings of the International Conference on Very Long Symposium Titles That Overflow"
    )
    save_bad = client.put("/api/resume-bank/publications", json={"publications": bad_pubs})
    assert save_bad.status_code == 200
    assert save_bad.json()["layout_check"]["ok"] is False
    assert save_bad.json()["layout_check"]["offending_subtab"] == "publications"

    notifs = client.get("/api/notifications").json()["notifications"]
    layout_notifs = [n for n in notifs if n["key"] == notifications.RESUME_LAYOUT_OVERFLOW_KEY]
    assert len(layout_notifs) == 1
    assert layout_notifs[0]["urgency"] == "red"
    assert layout_notifs[0]["dismissible"] is False
    assert layout_notifs[0]["target_tab"] == "resume-bank"
    assert layout_notifs[0]["target_subtab"] == "publications"

    # Manual dismiss must return 400
    dismiss_resp = client.post(f"/api/notifications/{notifications.RESUME_LAYOUT_OVERFLOW_KEY}/dismiss")
    assert dismiss_resp.status_code == 400

    # Fix publications venue and save -> clears resume_layout_overflow
    good_pubs = copy.deepcopy(pubs_data)
    good_pubs[0]["venue"] = "ICML 2025"
    save_ok = client.put("/api/resume-bank/publications", json={"publications": good_pubs})
    assert save_ok.status_code == 200
    assert save_ok.json()["layout_check"]["ok"] is True

    notifs_after = client.get("/api/notifications").json()["notifications"]
    assert all(n["key"] != notifications.RESUME_LAYOUT_OVERFLOW_KEY for n in notifs_after)


def test_dashboard_enabling_multipage_in_settings_clears_page_overflow_notification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_page_compile = lambda *_a, **_kw: build_resume.CompileResult(
        ok=True, pages=2, fill_ratio=1.4, pdf_bytes=b"%PDF-1.4", error=""
    )
    client, _db_path, settings_data = _seed_dashboard(tmp_path, monkeypatch, compile_fn=two_page_compile)

    # Save bank with 1-page limit -> raises resume_layout_overflow
    bank_payload = client.get("/api/resume-bank").json()["bank"]
    save_bank = client.put("/api/resume-bank/bank", json=bank_payload)
    assert save_bank.status_code == 200
    assert save_bank.json()["layout_check"]["ok"] is False

    notifs = client.get("/api/notifications").json()["notifications"]
    assert any(n["key"] == notifications.RESUME_LAYOUT_OVERFLOW_KEY for n in notifs)

    # Enable allow_multi_page_resume with max_resume_pages=2 -> clears notification
    updated_settings = copy.deepcopy(settings_data)
    updated_settings["pipeline"]["allow_multi_page_resume"] = True
    updated_settings["pipeline"]["max_resume_pages"] = 2
    put_settings = client.put("/api/settings", json=updated_settings)
    assert put_settings.status_code == 200
    assert put_settings.json()["layout_check"]["ok"] is True
    assert put_settings.json()["layout_check"]["max_pages"] == 2

    notifs_after = client.get("/api/notifications").json()["notifications"]
    assert all(n["key"] != notifications.RESUME_LAYOUT_OVERFLOW_KEY for n in notifs_after)


# ---------------------------------------------------------------------------
# topbar_widgets.js: notification click subtab routing, pr:settings-saved, zero CDNs
# ---------------------------------------------------------------------------


def test_topbar_widgets_zero_external_cdns() -> None:
    js_text = (STATIC_DIR / "topbar_widgets.js").read_text(encoding="utf-8")
    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"https?://", js_text), "topbar_widgets.js must not reference external URLs"
    external_tags = re.findall(r"<(?:script|link)\b[^>]*(?:src|href)=[\"']https?://[^\"']+[\"']", html_text, re.I)
    assert external_tags == [], f"External CDN tags found in index.html: {external_tags}"


def test_ui_layout_overflow_notification_routes_to_subtab_and_settings_saved_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from patchright.sync_api import sync_playwright

    client, _db_path, _settings = _seed_dashboard(tmp_path, monkeypatch)

    notif_state: dict[str, Any] = {
        "notifications": [
            {
                "key": notifications.RESUME_LAYOUT_OVERFLOW_KEY,
                "urgency": "red",
                "title": "Resume Layout Issue",
                "message": "Publication 'pub-1' venue exceeds 1-line width.",
                "target_tab": "resume-bank",
                "target_subtab": "publications",
                "dismissible": False,
                "active": True,
            }
        ],
        "api_calls": 0,
    }
    external_requests: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def handle_route(route) -> None:
                req = route.request
                parsed = urlsplit(req.url)
                if parsed.hostname not in {"127.0.0.1", "localhost"}:
                    external_requests.append(req.url)
                    route.abort()
                    return

                if parsed.path == "/api/notifications":
                    notif_state["api_calls"] += 1
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"notifications": notif_state["notifications"]}),
                    )
                    return

                if parsed.path == "/api/settings" and req.method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"settings": {"pipeline": {"allow_multi_page_resume": False}}}),
                    )
                    return

                if parsed.path == "/api/boards":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"boards": [], "active_count": 0}),
                    )
                    return

                if parsed.path == "/api/jobs/current-task":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"running": False, "name": ""}),
                    )
                    return

                if parsed.path == "/api/quota":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"available": True, "models": []}),
                    )
                    return

                if parsed.path == "/api/resume-bank" and req.method == "GET":
                    resp = client.get("/api/resume-bank")
                    route.fulfill(
                        status=resp.status_code,
                        headers={"content-type": "application/json"},
                        body=resp.text,
                    )
                    return

                if parsed.path.startswith("/static/") or parsed.path == "/":
                    resp = client.get(parsed.path)
                    ctype = resp.headers.get("content-type", "text/plain")
                    route.fulfill(status=resp.status_code, headers={"content-type": ctype}, body=resp.content)
                    return

                route.fulfill(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps({"ok": True}),
                )

            page.route("**/*", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Red non-dismissible notification is visible
            tile = page.locator("#tile-notifications")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-red')"
            )
            assert "Resume Layout Issue" in tile.inner_text()
            assert not page.locator("#tile-notifications-dismiss").is_visible()

            # Clicking notification expands popover, and clicking the tile navigates to Profile (resume-bank) publications subtab
            tile.click()
            page.wait_for_selector("#notif-popover:not(.hidden) .notif-popover-item-clickable")
            page.locator("#notif-popover .notif-popover-item-clickable").first.click()
            page.wait_for_function(
                "() => document.getElementById('tab-resume-bank')?.classList.contains('active')"
            )
            page.wait_for_function(
                "() => document.querySelector('#tab-resume-bank .rb-subtabs [data-rb-section=\"publications\"]')?.classList.contains('active')"
            )

            # Verify #rb-subtabs [data-rb-section="<offender>"] selector also works when present
            page.evaluate(
                """() => {
                    const el = document.createElement('div');
                    el.id = 'rb-subtabs';
                    const btn = document.createElement('button');
                    btn.setAttribute('data-rb-section', 'skills');
                    btn.addEventListener('click', () => { btn.dataset.clicked = '1'; });
                    el.appendChild(btn);
                    document.body.appendChild(el);
                }"""
            )
            notif_state["notifications"] = [
                {
                    "key": notifications.RESUME_LAYOUT_OVERFLOW_KEY,
                    "urgency": "red",
                    "title": "Skills Layout Overflow",
                    "message": "Skills row too wide.",
                    "target_tab": "resume-bank",
                    "target_subtab": "skills",
                    "dismissible": False,
                    "active": True,
                }
            ]
            # Dispatch pr:settings-saved -> refreshes notifications
            calls_before = notif_state["api_calls"]
            page.evaluate("() => window.dispatchEvent(new CustomEvent('pr:settings-saved'))")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications-title')?.textContent.includes('Skills Layout Overflow')"
            )
            assert notif_state["api_calls"] > calls_before

            # Clear notifications via pr:settings-saved -> red alert disappears
            notif_state["notifications"] = []
            page.evaluate("() => window.dispatchEvent(new CustomEvent('pr:settings-saved'))")
            page.wait_for_function(
                "() => document.getElementById('tile-notifications')?.classList.contains('notify-clear')"
            )

            assert external_requests == []
            assert errors == []
        finally:
            browser.close()
