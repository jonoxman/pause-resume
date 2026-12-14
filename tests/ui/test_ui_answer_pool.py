from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from resume_agent.core import db
from resume_agent.ops import dashboard


def _make_client(tmp_path: Path) -> TestClient:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    app = dashboard.create_app(db_path=db_path)
    return TestClient(app)


class _AnswerPoolDOMParser(HTMLParser):
    """Minimal HTML parser tracking element hierarchy, attributes, options, and text."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, object]] = []
        self.elements: list[dict[str, object]] = []
        self._void_tags = {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        ancestors = [e["id"] for e in self.stack if e.get("id")]
        ancestor_classes: list[str] = []
        ancestor_aria_labels: list[str] = []
        for e in self.stack:
            ancestor_classes.extend(e.get("classes", []))
            aria = e.get("attrs", {}).get("aria-label")
            if aria:
                ancestor_aria_labels.append(aria)
        node = {
            "tag": tag,
            "id": attr_map.get("id", ""),
            "classes": attr_map.get("class", "").split(),
            "attrs": attr_map,
            "ancestors": ancestors,
            "ancestor_classes": ancestor_classes,
            "ancestor_aria_labels": ancestor_aria_labels,
            "text_parts": [],
        }
        self.elements.append(node)
        if tag not in self._void_tags:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx]["tag"] == tag:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        for node in self.stack:
            node["text_parts"].append(data)

    def by_id(self, elem_id: str) -> dict[str, object] | None:
        for node in self.elements:
            if node["id"] == elem_id:
                return node
        return None


def _extract_css_block(css: str, selector: str) -> str:
    idx = css.index(selector)
    brace_start = css.index("{", idx)
    depth = 0
    for pos in range(brace_start, len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                return css[brace_start + 1 : pos]
    raise AssertionError(f"Unclosed CSS block for {selector}")


def _extract_js_block(js: str, signature: str) -> str:
    idx = js.index(signature)
    brace_start = js.index("{", idx)
    depth = 0
    in_str: str | None = None
    escaped = False
    for pos in range(brace_start, len(js)):
        ch = js[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js[brace_start + 1 : pos]
    raise AssertionError(f"Unclosed JS block for {signature}")


def test_answer_pool_tab_markup_and_tag_filter(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200

    parser = _AnswerPoolDOMParser()
    parser.feed(resp.text)

    # Top nav tab for Q&A Answer Pool
    vault_nav_btns = [
        e
        for e in parser.elements
        if e["tag"] == "button" and e["attrs"].get("data-tab") == "vault"
    ]
    assert len(vault_nav_btns) == 1
    assert "".join(vault_nav_btns[0]["text_parts"]).strip() == "Q&A"

    # Tab container and search/filter bar
    tab_vault = parser.by_id("tab-vault")
    assert tab_vault is not None

    for required_id in (
        "vault-filter-bar",
        "vault-search",
        "vault-add-toggle-btn",
        "vault-filters-toggle-btn",
        "vault-filters-panel",
        "vault-source-filter",
        "vault-add-form",
        "vault-new-question",
        "vault-new-answer",
        "vault-save-new-btn",
        "vault-cancel-new-btn",
        "vault-list-card",
        "vault-count-label",
        "vault-list",
    ):
        node = parser.by_id(required_id)
        assert node is not None, f"Missing #{required_id}"
        if required_id != "tab-vault":
            assert "tab-vault" in node["ancestors"]

    # Tag filter select options: All Tags / Human / Auto
    tag_select = parser.by_id("vault-source-filter")
    assert tag_select is not None
    assert "data-tag-filter" in tag_select["attrs"]
    tag_options = [
        (opt["attrs"].get("value", ""), "".join(opt["text_parts"]).strip())
        for opt in parser.elements
        if opt["tag"] == "option" and "vault-source-filter" in opt["ancestors"]
    ]
    assert tag_options == [
        ("", "All Tags"),
        ("Human", "Human"),
        ("Auto", "Auto"),
    ]

    # Add-answer paste form markup
    add_form = parser.by_id("vault-add-form")
    assert add_form is not None
    assert "Add Generic Q&A to Answer Pool" in "".join(add_form["text_parts"])

    new_q = parser.by_id("vault-new-question")
    new_a = parser.by_id("vault-new-answer")
    assert new_q is not None and new_q["tag"] == "input"
    assert new_a is not None and new_a["tag"] == "textarea"

    list_card = parser.by_id("vault-list-card")
    assert list_card is not None
    assert "Answer Pool" in "".join(list_card["text_parts"])


def test_answer_pool_crud_and_tag_badges_in_app_js(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/static/qa_tab.js")
    assert resp.status_code == 200
    js = resp.text.replace("\r\n", "\n")

    # GET /api/answer-pool with q and tag query params
    load_body = _extract_js_block(js, "async function loadAnswerPool()")
    assert 'el("vault-search").value.trim()' in load_body
    assert 'el("vault-source-filter").value.trim()' in load_body
    assert 'params.set("q", q)' in load_body
    assert 'params.set("tag", tag)' in load_body
    assert 'params.set("source"' not in load_body
    assert '`/api/answer-pool?${qs}` : "/api/answer-pool"' in load_body
    assert "counts.human" in load_body
    assert "counts.auto" in load_body
    assert "Human" in load_body and "Auto" in load_body

    # renderVaultList: badges, Auto highlight, review prompt, PUT update + reload, DELETE + reload
    render_body = _extract_js_block(js, "function renderAnswerPoolList()")

    assert 'const tag = ans.tag === "Auto" ? "Auto" : "Human";' in render_body
    assert 'const isAuto = tag === "Auto";' in render_body
    assert 'isAuto ? "vault-item vault-item-auto" : "vault-item"' in render_body
    assert 'isAuto ? "badge badge-auto" : "badge badge-human"' in render_body
    assert "tagBadge.textContent = tag;" in render_body
    assert "vault-auto-hint" in render_body
    assert "Auto-drafted — review & save to mark as Human" in render_body
    assert 'qInput.className = "vault-question-input";' in render_body

    # Editing/saving calls PUT /api/answer-pool/{id} and reloads pool + summary
    assert "`/api/answer-pool/${ans.id}`" in render_body
    assert 'method: "PUT"' in render_body
    assert "question_text: qInput.value" in render_body
    assert "answer_text: aTextarea.value" in render_body
    assert 'isAuto ? "Saved answer and marked as Human." : "Answer Pool entry updated."' in render_body
    assert "await Promise.all([loadAnswerPool(), getShell().loadSummary()]);" in render_body

    # Delete calls DELETE /api/answer-pool/{id} and reloads pool + summary
    assert 'method: "DELETE"' in render_body

    # Add-answer paste form posts to POST /api/answer-pool with tag: "Human"
    add_body = _extract_js_block(js, 'el("vault-save-new-btn").addEventListener("click"')
    assert 'apiFetch("/api/answer-pool"' in add_body
    assert 'method: "POST"' in add_body
    assert "question_text: qVal" in add_body
    assert "answer_text: aVal" in add_body
    assert 'tag: "Human"' in add_body
    assert "await Promise.all([loadAnswerPool(), getShell().loadSummary()]);" in add_body

    # Legacy vault endpoint removed
    assert "/api/answer-vault" not in js


def test_answer_pool_badges_and_auto_highlight_css_light_and_dark(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    tokens_resp = client.get("/static/tokens.css")
    assert tokens_resp.status_code == 200
    tokens_css = tokens_resp.text.replace("\r\n", "\n")

    resp = client.get("/static/styles.css")
    assert resp.status_code == 200
    css = resp.text.replace("\r\n", "\n")

    required_vars = (
        "--success:",
        "--success-soft:",
        "--success-border:",
        "--warn:",
        "--warn-soft:",
        "--warn-border:",
    )

    light_root = _extract_css_block(tokens_css, ":root {")
    for var_name in required_vars:
        assert var_name in light_root

    dark_media = _extract_css_block(tokens_css, "@media (prefers-color-scheme: dark)")
    assert ':root:not([data-theme="light"])' in dark_media
    for var_name in required_vars:
        assert var_name in dark_media

    dark_attr = _extract_css_block(tokens_css, ':root[data-theme="dark"]')
    for var_name in required_vars:
        assert var_name in dark_attr

    base_resp = client.get("/static/base.css")
    assert base_resp.status_code == 200
    base_css = base_resp.text.replace("\r\n", "\n")

    human_badge = _extract_css_block(base_css, ".badge-human {")
    assert "var(--success-soft)" in human_badge
    assert "var(--success)" in human_badge
    assert "var(--success-border)" in human_badge

    auto_badge = _extract_css_block(base_css, ".badge-auto {")
    assert "var(--warn-soft)" in auto_badge
    assert "var(--warn)" in auto_badge
    assert "var(--warn-border)" in auto_badge

    auto_item = _extract_css_block(css, ".vault-item-auto {")
    assert "var(--warn-soft)" in auto_item
    assert "var(--warn-border)" in auto_item
    assert "4px solid var(--warn)" in auto_item

    auto_hint = _extract_css_block(css, ".vault-auto-hint {")
    assert "var(--warn)" in auto_hint

    assert ".kpi-card[data-jump-tab]" in css
    assert "cursor: pointer" in _extract_css_block(css, ".kpi-card[data-filter-status],\n.kpi-card[data-jump-tab] {")


def test_per_job_answers_and_company_role_badges_removed(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    html = client.get("/").text
    js = client.get("/static/app.js").text.replace("\r\n", "\n")

    parser = _AnswerPoolDOMParser()
    parser.feed(html)

    # Legacy per-job #detail-answers-section and #open-answer-pool-btn removed from job detail & JS;
    # top-level Answer Pool tab (#tab-vault) remains intact.
    assert parser.by_id("detail-answers-section") is None
    assert parser.by_id("open-answer-pool-btn") is None
    assert parser.by_id("tab-vault") is not None
    assert "detail-answers-section" not in js
    assert "open-answer-pool-btn" not in js

    # Per-job editing UI removed from HTML
    assert parser.by_id("draft-answers-btn") is None
    assert parser.by_id("answers-list") is None

    # Per-job answer editing & per-job company/role context badges removed from JS
    for removed in (
        "renderAnswers",
        "answerSourceBadgeClass",
        "answers-list",
        "draft-answers-btn",
        "/api/answers/",
        "/draft-answers",
        "Global Vault",
        "ctxBadge",
    ):
        assert removed not in js

    qa_js = client.get("/static/qa_tab.js").text.replace("\r\n", "\n")
    render_body = _extract_js_block(qa_js, "function renderAnswerPoolList()")
    assert "ans.company" not in render_body
    assert "ans.role" not in render_body


def test_sixth_kpi_card_wired_to_answer_pool_counts(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    html = client.get("/").text
    js = client.get("/static/shell.js").text.replace("\r\n", "\n")

    parser = _AnswerPoolDOMParser()
    parser.feed(html)

    kpi_cards = [
        e
        for e in parser.elements
        if "kpi-card" in e["classes"] and "Pipeline Summary" in e["ancestor_aria_labels"]
    ]
    assert len(kpi_cards) == 8
    sixth = kpi_cards[6]
    assert sixth["id"] == "kpi-answer-pool-card"
    assert sixth["attrs"].get("data-jump-tab") == "vault"

    pool_val = parser.by_id("kpi-answer-pool")
    pool_meta = parser.by_id("kpi-answer-pool-meta")
    assert pool_val is not None and "kpi-answer-pool-card" in pool_val["ancestors"]
    assert pool_meta is not None and "kpi-answer-pool-card" in pool_meta["ancestors"]

    assert parser.by_id("kpi-unanswered") is None
    assert parser.by_id("kpi-unanswered-jobs") is None

    # loadSummary wires answer_pool_counts -> #kpi-answer-pool and #kpi-answer-pool-meta
    summary_body = _extract_js_block(js, "async function loadSummary()")
    assert "data.answer_pool_counts" in summary_body
    assert "apc.total" in summary_body
    assert "apc.auto" in summary_body
    assert 'el("kpi-answer-pool").textContent = String(poolTotal);' in summary_body
    assert 'el("kpi-answer-pool-meta").textContent = `${poolAuto} Auto to review`;' in summary_body

    # KPI click jump handler opens vault tab and reloads pool
    app_js = client.get("/static/app.js").text.replace("\r\n", "\n")
    assert 'document.querySelectorAll(".kpi-card[data-jump-tab]")' in js
    assert 'activateTab(tab);' in js
    assert 'if (tab === "vault")' in app_js

    for legacy in (
        "unanswered_questions_count",
        "jobs_with_unanswered_count",
        "kpi-unanswered",
    ):
        assert legacy not in js


def test_static_hygiene_zero_external_cdns_and_no_unsafe_innerhtml(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    html = client.get("/").text
    css = client.get("/static/styles.css").text
    app_js = client.get("/static/app.js").text
    settings_js = client.get("/static/settings_tab.js").text

    # Zero external CDN domains or about:blank across all served assets
    for blob in (html, css, app_js, settings_js):
        low = blob.lower()
        assert "cdn." not in low
        assert "cdnjs" not in low
        assert "unpkg.com" not in low
        assert "jsdelivr" not in low
        assert "fonts.googleapis.com" not in low
        assert "about:blank" not in low

    # Zero external asset links in HTML (<script src> and <link href> stay local under /static/)
    parser = _AnswerPoolDOMParser()
    parser.feed(html)
    for elem in parser.elements:
        if elem["tag"] == "script" and "src" in elem["attrs"]:
            assert elem["attrs"]["src"].startswith("/static/")
        if elem["tag"] == "link" and "href" in elem["attrs"]:
            assert elem["attrs"]["href"].startswith("/static/")

    # Zero http(s) URLs in CSS or settings_tab.js; only SVG namespace or placeholder ellipsis in HTML/app.js
    assert "http://" not in css and "https://" not in css
    assert "http://" not in settings_js and "https://" not in settings_js
    allowed_urls = {"http://www.w3.org/2000/svg", "https://..."}
    for blob in (html, app_js):
        urls = re.findall(r"https?://[^\s\"'<>]+", blob)
        assert all(u in allowed_urls for u in urls), f"Unexpected external URLs: {urls}"

    # No unsafe innerHTML / DOM-injection sinks in app.js or settings_tab.js
    for js_blob in (app_js, settings_js):
        inner_html_assignments = re.findall(r"\.innerHTML\s*=\s*([^\n;]+)", js_blob)
        assert all(rhs.strip() == '""' for rhs in inner_html_assignments), (
            f"Found non-empty innerHTML assignment: {inner_html_assignments}"
        )
        for sink in ("outerHTML", "insertAdjacentHTML", "document.write(", "eval("):
            assert sink not in js_blob
