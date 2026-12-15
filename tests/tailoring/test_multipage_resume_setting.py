from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from fastapi.testclient import TestClient

from resume_agent import PROJECT_ROOT
from resume_agent.core import config_loader, db, resume_bank
from resume_agent.core.config_loader import ConfigValidationError
from resume_agent.ops import dashboard
from resume_agent.tailoring import build_resume, run_agent


TEMPLATE_BANK_DIR = PROJECT_ROOT / "templates" / "resume_bank"


class _StaticLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def complete(self, _prompt: str) -> str:
        return json.dumps(self._payload)


def _valid_selection_payload(company: str = "MultiCo", role: str = "SWE", job_id: str = "MC-1") -> dict[str, Any]:
    return {
        "company": company,
        "role": role,
        "job_id": job_id,
        "score": 8,
        "reason": "Strong match",
        "experience_ids": ["exp_example_corp"],
        "project_ids": ["proj_workflow_task_runner"],
        "bullet_ids": ["exp_example_etl"],
        "skill_ids": ["python", "sql"],
    }


# ---------------------------------------------------------------------------
# 1. config_loader.py tests
# ---------------------------------------------------------------------------


def test_config_loader_multipage_defaults_and_valid_range() -> None:
    defaults = config_loader.validate_settings_data({})
    pipe = defaults["pipeline"]
    assert pipe["allow_multi_page_resume"] is False
    assert pipe["max_resume_pages"] == 2
    assert config_loader.get_effective_max_resume_pages(defaults) == 1

    for pages in (2, 3, 4, 5):
        validated = config_loader.validate_settings_data(
            {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": pages}}
        )
        assert validated["pipeline"]["allow_multi_page_resume"] is True
        assert validated["pipeline"]["max_resume_pages"] == pages
        assert config_loader.get_effective_max_resume_pages(validated) == pages


@pytest.mark.parametrize(
    "bad_value",
    [1, 6, 0, -1, True, False, 2.0, 2.5, "2", "3", None, []],
)
def test_config_loader_max_resume_pages_rejects_invalid_values(bad_value: Any) -> None:
    with pytest.raises(ConfigValidationError, match="max_resume_pages"):
        config_loader.validate_settings_data({"pipeline": {"max_resume_pages": bad_value}})


@pytest.mark.parametrize("bad_flag", ["true", "false", 1, 0, None, []])
def test_config_loader_allow_multi_page_resume_rejects_non_bool(bad_flag: Any) -> None:
    with pytest.raises(ConfigValidationError, match="allow_multi_page_resume"):
        config_loader.validate_settings_data({"pipeline": {"allow_multi_page_resume": bad_flag}})


def test_get_effective_max_resume_pages_edge_cases() -> None:
    assert config_loader.get_effective_max_resume_pages(None) == 1
    assert config_loader.get_effective_max_resume_pages({}) == 1
    assert config_loader.get_effective_max_resume_pages({"pipeline": None}) == 1
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": False, "max_resume_pages": 5}}
        )
        == 1
    )
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": True}}
        )
        == 2
    )
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": True}}
        )
        == 2
    )
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": "invalid"}}
        )
        == 2
    )
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 1}}
        )
        == 2
    )
    assert (
        config_loader.get_effective_max_resume_pages(
            {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 9}}
        )
        == 5
    )


# ---------------------------------------------------------------------------
# 2. run_agent.py tests
# ---------------------------------------------------------------------------


def test_fit_and_compile_selection_respects_effective_max_pages_and_trims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {})

    # 2a. Explicit max_pages=1 trims a 2-page compile down to 1 page
    calls_1p: list[int] = []

    def compile_2p_to_1p(_tex: str) -> build_resume.CompileResult:
        calls_1p.append(1)
        pages = 2 if len(calls_1p) == 1 else 1
        return build_resume.CompileResult(ok=True, pages=pages, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_1p, _sel = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_2p_to_1p, max_pages=1
    )
    assert res_1p.ok and res_1p.pages == 1
    assert len(calls_1p) == 2

    # 2b. Explicit max_pages=3 accepts 2-page and 3-page without trimming
    for target_pages in (2, 3):
        calls_ok: list[int] = []

        def compile_ok(_tex: str, p: int = target_pages, c: list[int] = calls_ok) -> build_resume.CompileResult:
            c.append(1)
            return build_resume.CompileResult(ok=True, pages=p, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4\n")

        _tex, res_ok, _sel = run_agent.fit_and_compile_selection(
            bank, sel, compile_fn=compile_ok, max_pages=3
        )
        assert res_ok.ok and res_ok.pages == target_pages
        assert len(calls_ok) == 1

    # 2c. Explicit max_pages=3 trims 4-page compile down to 3 pages
    calls_trim: list[int] = []

    def compile_4p_to_3p(_tex: str) -> build_resume.CompileResult:
        calls_trim.append(1)
        pages = 4 if len(calls_trim) == 1 else 3
        return build_resume.CompileResult(ok=True, pages=pages, fill_ratio=0.85, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_trim, _sel = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_4p_to_3p, max_pages=3
    )
    assert res_trim.ok and res_trim.pages == 3
    assert len(calls_trim) == 2

    # 2d. max_pages=None reads settings via config_loader.load_settings
    monkeypatch.setattr(
        config_loader,
        "load_settings",
        lambda missing_ok=True: {"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 4}},
    )
    calls_cfg: list[int] = []

    def compile_4p_cfg(_tex: str) -> build_resume.CompileResult:
        calls_cfg.append(1)
        return build_resume.CompileResult(ok=True, pages=4, fill_ratio=0.92, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_cfg, _sel = run_agent.fit_and_compile_selection(bank, sel, compile_fn=compile_4p_cfg)
    assert res_cfg.ok and res_cfg.pages == 4
    assert len(calls_cfg) == 1


def test_fit_and_compile_selection_underfill_rollback_at_limit(tmp_path: Path) -> None:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    bank = resume_bank.load_resume_bank(bank_dir)
    sel = resume_bank.resolve_selection(bank, {})
    assert sel.backup_bullets or sel.backup_generic_skills

    # At pages == max_pages (3) with low fill_ratio, promotion runs and rolls back if it hits 4 pages
    rb_calls: list[int] = []

    def compile_underfill_3p_overflow_4p(_tex: str) -> build_resume.CompileResult:
        rb_calls.append(1)
        if len(rb_calls) == 1:
            return build_resume.CompileResult(ok=True, pages=3, fill_ratio=0.30, pdf_bytes=b"%PDF-1.4\n")
        return build_resume.CompileResult(ok=True, pages=4, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_rb, final_sel = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_underfill_3p_overflow_4p, max_pages=3
    )
    assert res_rb.ok and res_rb.pages == 3
    assert len(rb_calls) > 1
    assert final_sel.selected_bullets == sel.selected_bullets

    # At pages < max_pages (e.g. 2 when max_pages=3) with low fill_ratio, promotion does NOT run
    no_promo_calls: list[int] = []

    def compile_2p_under_3p_limit(_tex: str) -> build_resume.CompileResult:
        no_promo_calls.append(1)
        return build_resume.CompileResult(ok=True, pages=2, fill_ratio=0.30, pdf_bytes=b"%PDF-1.4\n")

    _tex, res_np, _sel_np = run_agent.fit_and_compile_selection(
        bank, sel, compile_fn=compile_2p_under_3p_limit, max_pages=3
    )
    assert res_np.ok and res_np.pages == 2
    assert len(no_promo_calls) == 1


def test_tailor_single_job_multipage_setting_allow_and_overflow(tmp_path: Path) -> None:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    settings_file = tmp_path / "settings.yaml"

    jid, _ = db.upsert_job(
        raw_text="Senior Engineer role",
        canonical_url="https://jobs.lever.co/multico/1",
        company="MultiCo",
        role="SWE",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    fake_llm = _StaticLLM(_valid_selection_payload())

    # Enabled with max_resume_pages=3: 2-page and 3-page resumes succeed
    settings_file.write_text(
        yaml.safe_dump({"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 3}}),
        encoding="utf-8",
    )
    for page_count in (2, 3):
        detail = run_agent.tailor_single_job(
            jid,
            db_path=db_file,
            resume_bank_dir=bank_dir,
            output_dir=out_dir,
            settings_path=settings_file,
            tailor_llm_client=fake_llm,
            compile_fn=lambda _tex, p=page_count: build_resume.CompileResult(
                ok=True, pages=p, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4 ok"
            ),
        )
        assert detail["status"] == "TAILORED"

    # Disabled (effective max=1): 2-page resume fails
    settings_file.write_text(
        yaml.safe_dump({"pipeline": {"allow_multi_page_resume": False, "max_resume_pages": 3}}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="LATEX_COMPILE_ERROR"):
        run_agent.tailor_single_job(
            jid,
            db_path=db_file,
            resume_bank_dir=bank_dir,
            output_dir=out_dir,
            settings_path=settings_file,
            tailor_llm_client=fake_llm,
            compile_fn=lambda _tex: build_resume.CompileResult(
                ok=True, pages=2, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4 overflow"
            ),
        )

    # Explicit max_pages=2 rejects 3-page compile with limit message
    with pytest.raises(RuntimeError, match=r"limit 2"):
        run_agent.tailor_single_job(
            jid,
            db_path=db_file,
            resume_bank_dir=bank_dir,
            output_dir=out_dir,
            settings_path=settings_file,
            tailor_llm_client=fake_llm,
            compile_fn=lambda _tex: build_resume.CompileResult(
                ok=True, pages=3, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4 overflow"
            ),
            max_pages=2,
        )


def test_run_headless_agent_multipage_success_and_overflow(tmp_path: Path) -> None:
    bank_dir = tmp_path / "resume_bank"
    shutil.copytree(TEMPLATE_BANK_DIR, bank_dir)
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "data" / "jobs.db"
    out_dir = tmp_path / "tailored_resumes"
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(
        yaml.safe_dump({"pipeline": {"allow_multi_page_resume": True, "max_resume_pages": 3}}),
        encoding="utf-8",
    )

    jid_ok, _ = db.upsert_job(
        raw_text="Multi-page ok role",
        canonical_url="https://jobs.lever.co/multico/ok",
        company="MultiCo",
        role="SWE",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    (queue_dir / f"job_{jid_ok}.txt").write_text(
        f"DB_ID: {jid_ok}\nMulti-page ok role", encoding="utf-8"
    )

    fake_llm = _StaticLLM(_valid_selection_payload())
    rc_ok = run_agent.run_headless_agent(
        skip_fit_prepass=True,
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_file,
        output_dir=out_dir,
        settings_path=settings_file,
        workers=1,
        tailor_llm_client=fake_llm,
        compile_fn=lambda _tex: build_resume.CompileResult(
            ok=True, pages=3, fill_ratio=0.88, pdf_bytes=b"%PDF-1.4 ok"
        ),
    )
    assert rc_ok == 0
    assert db.get_job(jid_ok, db_path=db_file)["status"] == "TAILORED"

    # Now verify overflow beyond limit=2 marks job FAILED with OVERFLOW message
    jid_ov, _ = db.upsert_job(
        raw_text="Multi-page overflow role",
        canonical_url="https://jobs.lever.co/multico/ov",
        company="OverCo",
        role="SWE",
        ats_type="lever",
        status="PREFILTER_PASSED",
        db_path=db_file,
    )
    (queue_dir / f"job_{jid_ov}.txt").write_text(
        f"DB_ID: {jid_ov}\nMulti-page overflow role", encoding="utf-8"
    )
    rc_ov = run_agent.run_headless_agent(
        skip_fit_prepass=True,
        resume_bank_dir=bank_dir,
        queue_dir=queue_dir,
        db_path=db_file,
        output_dir=out_dir,
        settings_path=settings_file,
        workers=1,
        tailor_llm_client=_StaticLLM(_valid_selection_payload(company="OverCo", job_id="OC-1")),
        compile_fn=lambda _tex: build_resume.CompileResult(
            ok=True, pages=3, fill_ratio=0.90, pdf_bytes=b"%PDF-1.4 overflow"
        ),
        max_pages=2,
    )
    assert rc_ov == 1
    ov_row = db.get_job(jid_ov, db_path=db_file)
    assert ov_row["status"] == "FAILED"
    assert "OVERFLOW: Compiled PDF is 3 pages (limit 2)" in (ov_row.get("fit_reason") or "")


# ---------------------------------------------------------------------------
# 3. settings_tab.js & /api/settings UI tests
# ---------------------------------------------------------------------------


def test_settings_api_multipage_resume_roundtrip_and_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "jobs.db"
    db.init_db(db_path)
    settings_path = tmp_path / "settings.yaml"

    app = dashboard.create_app(
        db_path=db_path,
        settings_path=settings_path,
        project_root=tmp_path,
    )
    client = TestClient(app)

    r_get = client.get("/api/settings")
    assert r_get.status_code == 200
    settings_data = r_get.json()["settings"]
    assert settings_data["pipeline"]["allow_multi_page_resume"] is False
    assert settings_data["pipeline"]["max_resume_pages"] == 2

    updated = copy.deepcopy(settings_data)
    updated["pipeline"]["allow_multi_page_resume"] = True
    updated["pipeline"]["max_resume_pages"] = 4
    r_put = client.put("/api/settings", json=updated)
    assert r_put.status_code == 200
    assert r_put.json()["settings"]["pipeline"]["allow_multi_page_resume"] is True
    assert r_put.json()["settings"]["pipeline"]["max_resume_pages"] == 4

    r_get_after = client.get("/api/settings")
    assert r_get_after.status_code == 200
    assert r_get_after.json()["settings"]["pipeline"]["allow_multi_page_resume"] is True
    assert r_get_after.json()["settings"]["pipeline"]["max_resume_pages"] == 4

    for bad_pages in (1, 6, 0, "3", True):
        bad_payload = copy.deepcopy(updated)
        bad_payload["pipeline"]["max_resume_pages"] = bad_pages
        assert client.put("/api/settings", json=bad_payload).status_code == 422


def test_browser_settings_tab_multipage_controls_persist_and_event(tmp_path: Path) -> None:
    from patchright.sync_api import sync_playwright

    db_path = tmp_path / "data" / "jobs.db"
    db.init_db(db_path)
    settings_path = tmp_path / "settings.yaml"
    app = dashboard.create_app(
        db_path=db_path,
        settings_path=settings_path,
        project_root=tmp_path,
    )
    client = TestClient(app)

    js_resp = client.get("/static/settings_tab.js")
    assert js_resp.status_code == 200
    assert "https://" not in js_resp.text
    assert "http://" not in js_resp.text
    assert "//cdn" not in js_resp.text

    put_calls: list[dict[str, Any]] = []
    settings_state = client.get("/api/settings").json()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            console_errors: list[str] = []
            page_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            def handle_route(route):
                nonlocal settings_state
                req = route.request
                parsed = urlsplit(req.url)
                if parsed.scheme in ("http", "https") and parsed.netloc not in ("testserver", "localhost", "127.0.0.1"):
                    raise AssertionError(f"Unexpected external request: {req.url}")

                if parsed.path == "/api/settings" and req.method == "PUT":
                    payload = json.loads(req.post_data or "{}")
                    put_calls.append(payload)
                    r = client.put("/api/settings", json=payload)
                    settings_state = r.json()
                    route.fulfill(
                        status=r.status_code,
                        content_type="application/json",
                        body=r.text,
                    )
                    return

                if parsed.path.startswith("/api/") or parsed.path.startswith("/static/") or parsed.path == "/":
                    if req.method == "GET":
                        r = client.get(parsed.path + (f"?{parsed.query}" if parsed.query else ""))
                    elif req.method == "POST":
                        r = client.post(parsed.path, content=req.post_data or "")
                    else:
                        r = client.get(parsed.path)
                    route.fulfill(
                        status=r.status_code,
                        content_type=r.headers.get("content-type", "application/octet-stream"),
                        body=r.content,
                    )
                    return

                route.abort()

            page.route("**/*", handle_route)
            page.add_init_script(
                "window.__savedEventCount = 0; "
                "window.addEventListener('pr:settings-saved', () => { "
                "window.__savedEventCount += 1; "
                "document.documentElement.dataset.savedCount = String(window.__savedEventCount); "
                "});"
            )
            page.goto("http://testserver/", wait_until="networkidle")

            # Open Settings tab via header gear icon (AI & Pipeline is the default active subtab)
            page.locator("#topbar-settings-btn").click()
            page.wait_for_selector("#tab-ops.active")
            checkbox = page.locator("label", has_text="Allow multi-page resumes").locator("xpath=..").locator('input[type="checkbox"]')
            max_pages_row = page.locator("label", has_text="Maximum Resume Pages").locator("xpath=..")
            max_pages_input = max_pages_row.locator('input[type="number"]')

            checkbox.wait_for(state="visible", timeout=5000)
            assert not checkbox.is_checked()
            assert max_pages_input.is_disabled()
            assert max_pages_input.get_attribute("min") == "2"
            assert max_pages_input.get_attribute("max") == "5"
            assert max_pages_row.evaluate("el => getComputedStyle(el).display") == "none"

            # Enable multi-page resumes -> number input becomes visible and enabled with default 2
            checkbox.check()
            assert max_pages_row.evaluate("el => getComputedStyle(el).display") != "none"
            assert not max_pages_input.is_disabled()
            assert max_pages_input.input_value() == "2"

            # Set max_resume_pages to 4
            max_pages_input.fill("4")

            # Click Save and verify pr:settings-saved event fires
            page.locator("#settings-save-btn").click()
            page.wait_for_function(
                "() => document.documentElement.dataset.savedCount === '1'",
                timeout=5000,
            )

            assert len(put_calls) == 1
            assert put_calls[0]["pipeline"]["allow_multi_page_resume"] is True
            assert put_calls[0]["pipeline"]["max_resume_pages"] == 4

            # Uncheck -> hides and disables max_resume_pages again
            checkbox.uncheck()
            assert max_pages_input.is_disabled()
            assert max_pages_row.evaluate("el => getComputedStyle(el).display") == "none"

            assert console_errors == []
            assert page_errors == []
        finally:
            browser.close()
