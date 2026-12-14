from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
import pytest

from resume_agent.core import db
from resume_agent.ops import dashboard


class _DomParser(HTMLParser):
    """Lightweight HTML parser tracking element hierarchy, attributes, classes, and text."""

    _VOID_TAGS = {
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

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict[str, Any]] = []
        self.nodes: list[dict[str, Any]] = []
        self.by_id_map: dict[str, dict[str, Any]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = {k: (v if v is not None else "") for k, v in attrs}
        ancestors = [n["id"] for n in self.stack if n.get("id")]
        node = {
            "tag": tag,
            "attrs": attr_dict,
            "id": attr_dict.get("id", ""),
            "classes": attr_dict.get("class", "").split(),
            "ancestors": ancestors,
            "text_parts": [],
        }
        self.nodes.append(node)
        if node["id"]:
            self.by_id_map[node["id"]] = node
        if tag not in self._VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx]["tag"] == tag:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        for node in self.stack:
            node["text_parts"].append(data)

    def by_id(self, dom_id: str) -> dict[str, Any] | None:
        return self.by_id_map.get(dom_id)

    def text_of(self, dom_id: str) -> str:
        node = self.by_id(dom_id)
        if not node:
            return ""
        return "".join(node["text_parts"]).strip()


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


def _assert_balanced_js_syntax(source: str, label: str) -> None:
    """Verify balanced delimiters and closed strings/comments/regexes in JS source."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    closing = {")": "(", "}": "{", "]": "["}
    regex_prev_tokens = set("=([{,;:!&|?+-*%^~<>")
    regex_prev_words = {"return", "throw", "case", "else", "typeof", "void", "delete", "await", "yield"}

    stack: list[tuple[str, int]] = []
    template_expr_stack: list[int] = []
    i = 0
    n = len(source)
    line = 1
    last_sig_char = ""
    last_word = ""

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if ch == "\n":
            line += 1
            i += 1
            continue

        # Line comment
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue

        # Block comment
        if ch == "/" and nxt == "*":
            start_line = line
            i += 2
            closed = False
            while i < n - 1:
                if source[i] == "\n":
                    line += 1
                if source[i] == "*" and source[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            assert closed, f"{label}: unclosed block comment starting at line {start_line}"
            continue

        # Single or double quoted string
        if ch in ("'", '"'):
            quote = ch
            start_line = line
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    break
                if c == quote:
                    closed = True
                    i += 1
                    break
                i += 1
            assert closed, f"{label}: unclosed string literal ({quote}) at line {start_line}"
            last_sig_char = quote
            last_word = ""
            continue

        # Template literal
        if ch == "`":
            start_line = line
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    line += 1
                if c == "$" and i + 1 < n and source[i + 1] == "{":
                    stack.append(("{", line))
                    template_expr_stack.append(len(stack))
                    i += 2
                    break
                if c == "`":
                    closed = True
                    i += 1
                    break
                i += 1
            if i <= n and template_expr_stack and source[i - 2 : i] == "${":
                last_sig_char = "{"
                last_word = ""
                continue
            assert closed, f"{label}: unclosed template literal at line {start_line}"
            last_sig_char = "`"
            last_word = ""
            continue

        # Regex literal heuristic (when '/' cannot be division)
        if ch == "/" and (last_sig_char == "" or last_sig_char in regex_prev_tokens or last_word in regex_prev_words):
            start_line = line
            i += 1
            in_class = False
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    break
                if c == "[":
                    in_class = True
                elif c == "]" and in_class:
                    in_class = False
                elif c == "/" and not in_class:
                    closed = True
                    i += 1
                    while i < n and source[i].isalpha():
                        i += 1
                    break
                i += 1
            assert closed, f"{label}: unclosed regex literal at line {start_line}"
            last_sig_char = "/"
            last_word = ""
            continue

        if ch in pairs:
            stack.append((ch, line))
            last_sig_char = ch
            last_word = ""
            i += 1
            continue

        if ch in closing:
            assert stack, f"{label}: unexpected closing {ch!r} at line {line}"
            top, open_line = stack.pop()
            assert closing[ch] == top, f"{label}: mismatched {top!r} (line {open_line}) and {ch!r} (line {line})"
            if ch == "}" and template_expr_stack and len(stack) + 1 == template_expr_stack[-1]:
                template_expr_stack.pop()
                # Resume scanning the enclosing template literal
                start_line = line
                i += 1
                closed = False
                while i < n:
                    c = source[i]
                    if c == "\\":
                        i += 2
                        continue
                    if c == "\n":
                        line += 1
                    if c == "$" and i + 1 < n and source[i + 1] == "{":
                        stack.append(("{", line))
                        template_expr_stack.append(len(stack))
                        i += 2
                        break
                    if c == "`":
                        closed = True
                        i += 1
                        break
                    i += 1
                if template_expr_stack and source[i - 2 : i] == "${":
                    last_sig_char = "{"
                    last_word = ""
                    continue
                assert closed, f"{label}: unclosed template literal after interpolation at line {start_line}"
                last_sig_char = "`"
                last_word = ""
                continue
            last_sig_char = ch
            last_word = ""
            i += 1
            continue

        if ch.isalnum() or ch in "_$":
            j = i
            while j < n and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            last_word = source[i:j]
            last_sig_char = source[j - 1]
            i = j
            continue

        if not ch.isspace():
            last_sig_char = ch
            last_word = ""
        i += 1

    assert not stack, f"{label}: unclosed delimiters remaining: {stack}"


def _assert_balanced_css_braces(css: str, label: str) -> None:
    depth = 0
    in_comment = False
    in_str: str | None = None
    i = 0
    n = len(css)
    while i < n:
        ch = css[i]
        nxt = css[i + 1] if i + 1 < n else ""
        if in_comment:
            if ch == "*" and nxt == "/":
                in_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, f"{label}: unexpected '}}' in CSS"
        i += 1
    assert not in_comment, f"{label}: unclosed CSS comment"
    assert in_str is None, f"{label}: unclosed CSS string"
    assert depth == 0, f"{label}: unclosed '{{' in CSS (depth={depth})"


def _make_client(tmp_path: Path) -> tuple[TestClient, Path]:
    db_path = tmp_path / "jobs.db"
    db.init_db(db_path=db_path)
    app = dashboard.create_app(db_path=db_path, project_root=tmp_path)
    return TestClient(app), db_path


def test_split_fit_assessment_markup_and_js_hooks(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    app_js = client.get("/static/app.js").text.replace("\r\n", "\n")
    jobs_js = client.get("/static/jobs_enhancements.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    # Split Fit Assessment subsections inside #detail-fit-reason-wrap
    wrap = parser.by_id("detail-fit-reason-wrap")
    assert wrap is not None
    assert "job-detail-pane" in wrap["ancestors"]

    det_sec = parser.by_id("detail-det-fit-section")
    llm_sec = parser.by_id("detail-llm-fit-section")
    assert det_sec is not None and "detail-fit-reason-wrap" in det_sec["ancestors"]
    assert llm_sec is not None and "detail-fit-reason-wrap" in llm_sec["ancestors"]
    assert "fit-subsection" in det_sec["classes"]
    assert "fit-subsection" in llm_sec["classes"]

    assert parser.by_id("detail-det-fit-score") is not None
    assert "detail-det-fit-section" in parser.by_id("detail-det-fit-score")["ancestors"]
    assert parser.by_id("detail-det-fit-reason") is not None
    assert "detail-det-fit-section" in parser.by_id("detail-det-fit-reason")["ancestors"]
    det_btn = parser.by_id("recalc-det-fit-btn")
    assert det_btn is not None and det_btn["tag"] == "button"
    assert "detail-det-fit-section" in det_btn["ancestors"]
    assert parser.text_of("recalc-det-fit-btn") == "Recalculate Deterministic Fit"

    assert parser.by_id("detail-llm-fit-score") is not None
    assert "detail-llm-fit-section" in parser.by_id("detail-llm-fit-score")["ancestors"]
    assert parser.by_id("detail-fit-reason") is not None
    assert "detail-llm-fit-section" in parser.by_id("detail-fit-reason")["ancestors"]
    llm_btn = parser.by_id("recalc-llm-fit-btn")
    assert llm_btn is not None and llm_btn["tag"] == "button"
    assert "detail-llm-fit-section" in llm_btn["ancestors"]
    assert parser.text_of("recalc-llm-fit-btn") == "Recalculate AI Fit"

    # app.js emits pause-resume:job-detail and exposes required PauseResume helpers
    render_detail_body = _extract_js_block(app_js, "function renderJobDetail(job)")
    assert 'new CustomEvent("pause-resume:job-detail"' in render_detail_body

    # jobs_enhancements.js handles score formatting, detail rendering, and POST recalculate routes
    det_fmt = _extract_js_block(jobs_js, "function formatDeterministicScore(score)")
    assert "Math.round(num * 10)" in det_fmt
    assert "/10" in det_fmt

    llm_fmt = _extract_js_block(jobs_js, "function formatAiFitScore(score)")
    assert "`${Math.round(num)}/10`" in llm_fmt

    split_render = _extract_js_block(jobs_js, "function renderSplitFitAndNotes(job)")
    assert "job.resume_match_score" in split_render
    assert "job.deterministic_fit_reason" in split_render
    assert "job.fit_score" in split_render
    assert "job.fit_reason" in split_render

    det_bind = _extract_js_block(jobs_js, "function bindRecalcDeterministic()")
    assert "`/api/jobs/${job.id}/fit/deterministic`" in det_bind
    assert 'method: "POST"' in det_bind
    assert "pr().renderJobDetail?." in det_bind
    assert "pr().loadJobs?." in det_bind

    llm_bind = _extract_js_block(jobs_js, "function bindRecalcLlm()")
    assert "`/api/jobs/${job.id}/fit/llm`" in llm_bind
    assert 'method: "POST"' in llm_bind
    assert "res?.status_upgraded" in llm_bind
    assert "formatStatusLabel" in llm_bind
    assert "Status upgraded to ${friendlyStatus}" in llm_bind
    assert "pr().loadSummary?." in llm_bind


def test_deprecated_per_job_qa_removed_while_tab_vault_intact(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    app_js = client.get("/static/app.js").text
    jobs_js = client.get("/static/jobs_enhancements.js").text
    sources_js = client.get("/static/sources_enhancements.js").text

    parser = _DomParser()
    parser.feed(html)

    assert parser.by_id("detail-answers-section") is None
    assert parser.by_id("open-answer-pool-btn") is None
    assert "Open Q&amp;A Pool" not in html
    assert "Open Q&A Pool" not in html
    assert "Custom application answers are managed centrally in the Q&A Answer Pool." not in html

    for js_blob in (app_js, jobs_js, sources_js):
        assert "detail-answers-section" not in js_blob
        assert "open-answer-pool-btn" not in js_blob

    # Top-level Answer Pool tab remains intact
    vault_tab = parser.by_id("tab-vault")
    assert vault_tab is not None
    assert parser.by_id("vault-search") is not None
    assert parser.by_id("vault-list") is not None
    assert parser.by_id("vault-add-form") is not None
    assert any(
        n["tag"] == "button" and n["attrs"].get("data-tab") == "vault"
        for n in parser.nodes
    )


def test_notes_and_followup_markup_and_js_hooks(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    jobs_js = client.get("/static/jobs_enhancements.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    notes_sec = parser.by_id("detail-notes-section")
    assert notes_sec is not None
    assert "job-detail-pane" in notes_sec["ancestors"]

    follow_up = parser.by_id("job-follow-up-date")
    assert follow_up is not None
    assert follow_up["tag"] == "input"
    assert follow_up["attrs"].get("type") == "date"
    assert "detail-notes-section" in follow_up["ancestors"]

    user_notes = parser.by_id("job-user-notes")
    assert user_notes is not None
    assert user_notes["tag"] == "textarea"
    assert "detail-notes-section" in user_notes["ancestors"]

    save_btn = parser.by_id("save-job-notes-btn")
    assert save_btn is not None
    assert save_btn["tag"] == "button"
    assert "detail-notes-section" in save_btn["ancestors"]

    split_render = _extract_js_block(jobs_js, "function renderSplitFitAndNotes(job)")
    assert 'el("job-user-notes")' in split_render
    assert "job.user_notes" in split_render
    assert 'el("job-follow-up-date")' in split_render
    assert "job.follow_up_date" in split_render

    notes_bind = _extract_js_block(jobs_js, "function bindJobNotes()")
    assert "`/api/jobs/${job.id}/notes`" in notes_bind
    assert 'method: "PATCH"' in notes_bind
    assert "user_notes: userNotes" in notes_bind
    assert "follow_up_date: followUpDate" in notes_bind


def test_jobs_bulk_selection_actions_and_export_csv(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    app_js = client.get("/static/app.js").text.replace("\r\n", "\n")
    jobs_js = client.get("/static/jobs_enhancements.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    # Select-all header checkbox & 10-column table (including Pay)
    select_all = parser.by_id("jobs-select-all")
    assert select_all is not None
    assert select_all["tag"] == "input"
    assert select_all["attrs"].get("type") == "checkbox"
    assert "jobs-table" in select_all["ancestors"]

    header_ths = [
        n for n in parser.nodes
        if n["tag"] == "th" and "jobs-table" in n["ancestors"]
    ]
    assert len(header_ths) == 10
    empty_tds = [
        n for n in parser.nodes
        if n["tag"] == "td" and "jobs-tbody" in n["ancestors"]
    ]
    assert empty_tds and empty_tds[0]["attrs"].get("colspan") == "10"

    # Bulk actions bar and buttons
    bulk_bar = parser.by_id("jobs-bulk-bar")
    assert bulk_bar is not None
    assert "hidden" in bulk_bar["classes"]
    assert "jobs-table-card" in bulk_bar["ancestors"]
    assert parser.by_id("bulk-selected-count") is not None
    assert parser.by_id("bulk-clear-btn") is not None

    bulk_actions_in_bar = [
        n["attrs"].get("data-bulk-action")
        for n in parser.nodes
        if n["tag"] == "button" and "jobs-bulk-bar" in n["ancestors"] and "data-bulk-action" in n["attrs"]
    ]
    assert bulk_actions_in_bar == ["skip", "defer", "tailor", "delete"]

    # Export Spreadsheet button inside #tab-jobs
    export_btn = parser.by_id("export-jobs-csv-btn")
    assert export_btn is not None
    assert export_btn["tag"] == "button"
    assert "tab-jobs" in export_btn["ancestors"]
    assert "Export Spreadsheet" in parser.text_of("export-jobs-csv-btn")

    # app.js renders row checkboxes with stopPropagation and emits pause-resume:jobs-rendered
    render_table_body = _extract_js_block(app_js, "function renderJobsTable()")
    assert "td.colSpan = 10;" in render_table_body
    assert 'cb.className = "job-row-checkbox";' in render_table_body
    assert "e.stopPropagation()" in render_table_body
    assert 'new CustomEvent("pause-resume:jobs-rendered"' in render_table_body

    # jobs_enhancements.js wires bulk selection, confirm-gated delete, and export.csv
    bulk_bind = _extract_js_block(jobs_js, "function bindBulkSelectionAndActions()")
    assert 'if (action === "delete")' in bulk_bind
    assert "window.confirm(" in bulk_bind
    assert 'apiFetch("/api/jobs/bulk-action"' in bulk_bind
    assert 'method: "POST"' in bulk_bind
    assert "job_ids: jobIds" in bulk_bind
    assert "pr().clearSelectedJob?." in bulk_bind

    export_bind = _extract_js_block(jobs_js, "function bindExportCsv()")
    assert "/api/jobs/export.csv" in export_bind
    for param in ("status", "search", "min_fit", "ats_type", "requires_login"):
        assert f'params.set("{param}"' in export_bind
    assert 'link.download = "jobs_export.csv";' in export_bind


def test_sources_manual_jobs_and_bulk_boards_markup_and_js_hooks(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    html = client.get("/").text
    sources_js = client.get("/static/sources_enhancements.js").text.replace("\r\n", "\n")

    parser = _DomParser()
    parser.feed(html)

    for dom_id in (
        "sources-enhancements-grid",
        "sources-manual-jobs-card",
        "manual-jobs-count",
        "manual-jobs-textarea",
        "manual-jobs-save-btn",
        "manual-jobs-clear-btn",
        "manual-jobs-import-btn",
        "manual-jobs-status",
        "sources-bulk-boards-card",
        "bulk-boards-textarea",
        "bulk-boards-import-btn",
        "bulk-boards-status",
    ):
        node = parser.by_id(dom_id)
        assert node is not None, f"Missing #{dom_id}"
        assert "sources-panel-boards" in node["ancestors"]

    assert parser.by_id("manual-jobs-textarea")["tag"] == "textarea"
    assert parser.by_id("bulk-boards-textarea")["tag"] == "textarea"

    # JS checks
    count_fn = _extract_js_block(sources_js, "function countNonEmptyLinks(text)")
    assert '!line.startsWith("#")' in count_fn

    load_fn = _extract_js_block(sources_js, "async function loadManualJobs()")
    assert 'apiFetch("/api/sources/manual-jobs")' in load_fn

    editor_fn = _extract_js_block(sources_js, "function bindManualJobsEditor()")
    assert 'apiFetch("/api/sources/manual-jobs"' in editor_fn
    assert 'method: "PUT"' in editor_fn
    assert 'apiFetch("/api/sources/manual-jobs/import"' in editor_fn
    assert 'method: "POST"' in editor_fn
    assert "pr().loadJobs?." in editor_fn

    bulk_fn = _extract_js_block(sources_js, "function bindBulkBoardsImport()")
    assert 'apiFetch("/api/sources/boards/bulk"' in bulk_fn
    assert 'method: "POST"' in bulk_fn
    assert "pr().loadBoards?." in bulk_fn
    assert "pr().loadSummary?." in bulk_fn


def test_static_assets_zero_cdns_js_syntax_and_pauseresume_exports(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    html = client.get("/").text
    app_js = client.get("/static/app.js").text
    jobs_js = client.get("/static/jobs_enhancements.js").text
    sources_js = client.get("/static/sources_enhancements.js").text
    css = client.get("/static/jobs_sources.css").text

    # Served with 200 OK
    for path in (
        "/",
        "/static/app.js",
        "/static/jobs_enhancements.js",
        "/static/sources_enhancements.js",
        "/static/jobs_sources.css",
    ):
        assert client.get(path).status_code == 200

    # Zero external CDNs across all new/modified static files
    cdn_markers = (
        "cdn.",
        "cdnjs",
        "unpkg.com",
        "jsdelivr",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "ajax.googleapis.com",
        "stackpath",
        "about:blank",
    )
    for blob in (html, app_js, jobs_js, sources_js, css):
        low = blob.lower()
        for marker in cdn_markers:
            assert marker not in low

    # All HTML stylesheet & script tags point strictly to local /static/
    parser = _DomParser()
    parser.feed(html)
    for node in parser.nodes:
        if node["tag"] == "script" and "src" in node["attrs"]:
            assert node["attrs"]["src"].startswith("/static/")
        if node["tag"] == "link" and "href" in node["attrs"]:
            assert node["attrs"]["href"].startswith("/static/")

    # Zero http(s) URLs or unsafe DOM sinks in new static files
    for asset in (jobs_js, sources_js, css):
        assert "http://" not in asset
        assert "https://" not in asset
    for js_blob in (jobs_js, sources_js):
        assert "innerHTML" not in js_blob
        assert "outerHTML" not in js_blob
        assert "insertAdjacentHTML" not in js_blob
        assert "document.write(" not in js_blob
        assert "eval(" not in js_blob
        assert "new Function(" not in js_blob

    # Balanced JS & CSS syntax validation
    _assert_balanced_js_syntax(jobs_js, "jobs_enhancements.js")
    _assert_balanced_js_syntax(sources_js, "sources_enhancements.js")
    _assert_balanced_js_syntax(app_js, "app.js")
    _assert_balanced_css_braces(css, "jobs_sources.css")

    # If node is installed, also run `node --check` on the JS files
    node_bin = shutil.which("node")
    if node_bin:
        static_dir = Path(__file__).resolve().parents[2] / "resume_agent" / "ops" / "dashboard_static"
        for js_name in ("app.js", "jobs_enhancements.js", "sources_enhancements.js"):
            proc = subprocess.run(
                [node_bin, "--check", str(static_dir / js_name)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"node --check failed for {js_name}: {proc.stderr}"

    # Verify window.PauseResume exports every hook referenced by jobs_enhancements.js and sources_enhancements.js
    pr_block = _extract_js_block(app_js, "window.PauseResume =")
    for exported_name in (
        "showToast",
        "apiFetch",
        "loadSummary",
        "loadJobs",
        "loadBoards",
        "loadAnalytics",
        "selectJob",
        "renderJobDetail",
        "getJobs",
        "getSelectedJobId",
        "getSelectedJobDetail",
        "clearSelectedJob",
    ):
        assert re.search(rf"\b{exported_name}\b", pr_block), f"Missing window.PauseResume.{exported_name}"


def test_jobs_and_sources_enhancements_browser_flow(tmp_path: Path) -> None:
    sync_api = pytest.importorskip("patchright.sync_api")

    client, db_path = _make_client(tmp_path)
    job1_id, _ = db.upsert_job(
        company="Acme",
        role="Backend Engineer",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        ats_type="greenhouse",
        location="Remote",
        raw_text="Build distributed Python services.",
        status="REJECTED_LLM",
        db_path=db_path,
    )
    db.update_job_status(
        job1_id,
        "REJECTED_LLM",
        fit_score=4,
        fit_reason="Initial LLM reason",
        db_path=db_path,
    )
    job2_id, _ = db.upsert_job(
        company="Beta",
        role="Platform Engineer",
        canonical_url="https://jobs.lever.co/beta/2",
        ats_type="lever",
        location="Toronto, ON",
        raw_text="Kubernetes and Go platform.",
        status="TAILORED",
        db_path=db_path,
    )
    db.update_job_status(
        job2_id,
        "TAILORED",
        fit_score=8,
        fit_reason="Strong platform match",
        db_path=db_path,
    )

    api_calls: list[tuple[str, str, Any]] = []
    manual_jobs_content = "https://boards.greenhouse.io/acme/jobs/1\n# comment line\n"

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            dialog_actions: list[tuple[str, bool]] = []
            next_confirm_accept = False

            def on_dialog(dialog) -> None:
                dialog_actions.append((dialog.message, next_confirm_accept))
                if next_confirm_accept:
                    dialog.accept()
                else:
                    dialog.dismiss()

            page.on("dialog", on_dialog)

            def handle_route(route) -> None:
                nonlocal manual_jobs_content
                req = route.request
                parsed = urlparse(req.url)
                path = parsed.path
                method = req.method

                if path == f"/api/jobs/{job1_id}" and method == "GET":
                    data = client.get(path).json()
                    if data.get("resume_match_score") is None:
                        data["resume_match_score"] = 0.72
                    if data.get("deterministic_fit_reason") is None:
                        data["deterministic_fit_reason"] = "Matched Python, Backend"
                    if data.get("user_notes") is None:
                        data["user_notes"] = "Check referral"
                    if data.get("follow_up_date") is None:
                        data["follow_up_date"] = "2026-12-20"
                    route.fulfill(status=200, headers={"content-type": "application/json"}, body=json.dumps(data))
                    return

                if path == f"/api/jobs/{job1_id}/fit/deterministic" and method == "POST":
                    api_calls.append((method, path, None))
                    job_data = client.get(f"/api/jobs/{job1_id}").json()
                    job_data["resume_match_score"] = 0.85
                    job_data["deterministic_fit_reason"] = "BM25 0.85 + 5 skills"
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "ok": True,
                            "job": job_data,
                            "resume_match_score": 0.85,
                            "deterministic_fit_reason": "BM25 0.85 + 5 skills",
                        }),
                    )
                    return

                if path == f"/api/jobs/{job1_id}/fit/llm" and method == "POST":
                    api_calls.append((method, path, None))
                    job_data = client.get(f"/api/jobs/{job1_id}").json()
                    job_data["fit_score"] = 8
                    job_data["fit_reason"] = "Upgraded after recalculation"
                    job_data["status"] = "PREFILTER_PASSED"
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "ok": True,
                            "job": job_data,
                            "fit_score": 8,
                            "fit_reason": "Upgraded after recalculation",
                            "status_upgraded": True,
                        }),
                    )
                    return

                if path == f"/api/jobs/{job1_id}/notes" and method == "PATCH":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    job_data = client.get(f"/api/jobs/{job1_id}").json()
                    job_data["user_notes"] = payload.get("user_notes", "")
                    job_data["follow_up_date"] = payload.get("follow_up_date", "")
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "job": job_data}),
                    )
                    return

                if path == "/api/jobs/bulk-action" and method == "POST":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({
                            "ok": True,
                            "affected": len(payload.get("job_ids", [])),
                            "message": f"Bulk {payload.get('action')} complete",
                        }),
                    )
                    return

                if path == "/api/jobs/export.csv" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={
                            "content-type": "text/csv; charset=utf-8",
                            "content-disposition": 'attachment; filename="jobs_export.csv"',
                        },
                        body="id,company,role\n1,Acme,Backend Engineer\n",
                    )
                    return

                if path == "/api/sources/manual-jobs" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": manual_jobs_content, "line_count": 1}),
                    )
                    return

                if path == "/api/sources/manual-jobs" and method == "PUT":
                    payload = json.loads(req.post_data or "{}")
                    manual_jobs_content = payload.get("content", "")
                    api_calls.append((method, path, payload))
                    lines = [ln for ln in manual_jobs_content.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "line_count": len(lines)}),
                    )
                    return

                if path == "/api/sources/manual-jobs/import" and method == "POST":
                    api_calls.append((method, path, None))
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "imported": 2, "skipped": 1, "errors": []}),
                    )
                    return

                if path == "/api/sources/boards/bulk" and method == "POST":
                    payload = json.loads(req.post_data or "{}")
                    api_calls.append((method, path, payload))
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"ok": True, "added": 2, "skipped": 1, "errors": []}),
                    )
                    return

                if path == "/api/home" and method == "GET":
                    route.fulfill(
                        status=200,
                        headers={"content-type": "application/json"},
                        body=json.dumps({"content": "# Home"}),
                    )
                    return

                path_qs = f"{path}?{parsed.query}" if parsed.query else path
                resp = client.request(
                    method,
                    path_qs,
                    content=req.post_data_buffer or b"",
                    headers={"content-type": req.headers.get("content-type", "application/json")},
                )
                route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

            page.route("http://127.0.0.1:8765/**", handle_route)
            page.goto("http://127.0.0.1:8765/", wait_until="networkidle")

            # Deprecated per-job Q&A controls absent in live DOM; Q&A tab present
            assert page.locator("#detail-answers-section").count() == 0
            assert page.locator("#open-answer-pool-btn").count() == 0
            assert page.locator("#tab-vault").count() == 1

            # Switch to Jobs tab; verify clicking row checkbox does NOT open detail pane
            page.click('.tab-btn[data-tab="jobs"]')
            page.wait_for_selector("#tab-jobs.active")
            page.wait_for_selector("#jobs-tbody .job-row-checkbox")

            first_cb = page.locator(f'#jobs-tbody .job-row-checkbox[data-job-id="{job1_id}"]')
            first_cb.click()
            assert page.locator("#detail-content").evaluate("el => el.classList.contains('hidden')") is True
            assert page.locator("#jobs-bulk-bar").evaluate("el => el.classList.contains('hidden')") is False
            assert page.locator("#bulk-selected-count").inner_text() == "1 selected"
            assert page.locator("#jobs-select-all").evaluate("el => el.indeterminate") is True

            # Select All + Clear
            page.click("#jobs-select-all")
            assert page.locator("#bulk-selected-count").inner_text() == "2 selected"
            assert page.locator("#jobs-select-all").evaluate("el => el.checked") is True
            page.click("#bulk-clear-btn")
            assert page.locator("#jobs-bulk-bar").evaluate("el => el.classList.contains('hidden')") is True

            # Open job 1 detail pane by clicking its row
            page.locator(f'#jobs-tbody tr:has(.job-row-checkbox[data-job-id="{job1_id}"])').click()
            page.wait_for_selector("#detail-content:not(.hidden)")

            assert page.locator("#detail-det-fit-score").inner_text() == "7/10"
            assert page.locator("#detail-det-fit-reason").inner_text() == "Matched Python, Backend"
            assert page.locator("#detail-llm-fit-score").inner_text() == "4/10"
            assert page.locator("#detail-fit-reason").inner_text() == "Initial LLM reason"
            assert page.locator("#job-user-notes").input_value() == "Check referral"
            assert page.locator("#job-follow-up-date").input_value() == "2026-12-20"

            # Recalculate Deterministic Fit
            page.click("#recalc-det-fit-btn")
            page.wait_for_timeout(120)
            assert page.locator("#detail-det-fit-score").inner_text() == "9/10"
            assert page.locator("#detail-det-fit-reason").inner_text() == "BM25 0.85 + 5 skills"

            # Recalculate AI Fit -> status upgrade toast queued behind det-fit notice (FIFO)
            page.click("#recalc-llm-fit-btn")
            page.wait_for_timeout(120)
            assert page.locator("#detail-llm-fit-score").inner_text() == "8/10"
            assert "Resume match recalculated for job #1." in page.locator("#action-notice-message").inner_text()
            page.click("#action-notice-dismiss")
            assert "Status upgraded to Passed Rules" in page.locator("#action-notice-message").inner_text()

            # Save Notes & Follow-Up
            page.fill("#job-user-notes", "Reached out to Alice")
            page.fill("#job-follow-up-date", "2026-12-24")
            page.click("#save-job-notes-btn")
            page.wait_for_timeout(120)
            assert any(
                c == ("PATCH", f"/api/jobs/{job1_id}/notes", {"user_notes": "Reached out to Alice", "follow_up_date": "2026-12-24"})
                for c in api_calls
            )

            # Bulk delete confirm gate: dismiss -> no POST; accept -> POST + clears detail pane
            page.locator(f'#jobs-tbody .job-row-checkbox[data-job-id="{job1_id}"]').check()
            next_confirm_accept = False
            page.click('[data-bulk-action="delete"]')
            page.wait_for_timeout(80)
            assert len(dialog_actions) == 1
            assert not any(c[1] == "/api/jobs/bulk-action" for c in api_calls)
            assert page.locator("#bulk-selected-count").inner_text() == "1 selected"

            next_confirm_accept = True
            page.click('[data-bulk-action="delete"]')
            page.wait_for_timeout(120)
            assert len(dialog_actions) == 2
            assert any(
                c == ("POST", "/api/jobs/bulk-action", {"job_ids": [job1_id], "action": "delete"})
                for c in api_calls
            )
            assert page.locator("#detail-content").evaluate("el => el.classList.contains('hidden')") is True

            # Export Spreadsheet includes active filters
            page.fill("#filter-search", "Platform")
            page.select_option("#filter-ats", "lever")
            with page.expect_download() as dl_info:
                page.click("#export-jobs-csv-btn")
            download = dl_info.value
            assert download.suggested_filename == "jobs_export.csv"
            dl_parsed = urlparse(download.url)
            assert dl_parsed.path == "/api/jobs/export.csv"
            qs = parse_qs(dl_parsed.query)
            assert qs.get("search") == ["Platform"]
            assert qs.get("ats_type") == ["lever"]

            # Sources tab: Manual Job Links editor & Bulk Import Boards
            page.click('.tab-btn[data-tab="boards"]')
            page.wait_for_selector("#tab-boards.active")
            page.wait_for_timeout(120)
            assert "1 link" in page.locator("#manual-jobs-count").inner_text()

            page.click("#manual-jobs-clear-btn")
            assert page.locator("#manual-jobs-textarea").input_value() == ""
            assert "0 links" in page.locator("#manual-jobs-count").inner_text()
            assert "Click Save Links" in page.locator("#manual-jobs-status").inner_text()

            page.fill(
                "#manual-jobs-textarea",
                "https://boards.greenhouse.io/acme/jobs/1\n# ignore comment\nhttps://jobs.lever.co/beta/2",
            )
            assert "2 links" in page.locator("#manual-jobs-count").inner_text()
            page.click("#manual-jobs-save-btn")
            page.wait_for_timeout(120)
            assert any(c[0] == "PUT" and c[1] == "/api/sources/manual-jobs" for c in api_calls)

            page.click("#manual-jobs-import-btn")
            page.wait_for_timeout(120)
            assert "Imported: 2, Skipped: 1" in page.locator("#manual-jobs-status").inner_text()

            # Bulk Import empty guard
            page.click("#bulk-boards-import-btn")
            page.wait_for_timeout(60)
            assert not any(c[1] == "/api/sources/boards/bulk" for c in api_calls)

            page.fill("#bulk-boards-textarea", "https://boards.greenhouse.io/stripe\nhttps://jobs.lever.co/figma")
            page.click("#bulk-boards-import-btn")
            page.wait_for_timeout(120)
            assert any(c[0] == "POST" and c[1] == "/api/sources/boards/bulk" for c in api_calls)
            assert "Added: 2, Skipped: 1" in page.locator("#bulk-boards-status").inner_text()
            assert page.locator("#bulk-boards-textarea").input_value() == ""
        finally:
            browser.close()
