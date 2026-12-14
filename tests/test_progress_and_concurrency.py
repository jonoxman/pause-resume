"""Tests for progress/ETA reporting, unbuffered .bat flags, config defaults, and SQLite concurrency."""

from __future__ import annotations

import concurrent.futures
import csv
import io
from pathlib import Path

from resume_agent.core import config_loader, db
from resume_agent.core.progress import ProgressReporter, format_duration

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _FlushTrackingStream(io.StringIO):
    def __init__(self, *, isatty_val: bool = False) -> None:
        super().__init__()
        self.flush_count = 0
        self._isatty_val = isatty_val

    def flush(self) -> None:
        self.flush_count += 1
        super().flush()

    def isatty(self) -> bool:
        return self._isatty_val


def test_progress_reporter_formatting_eta_ascii_and_flush():
    assert format_duration(None) == "--:--"
    assert format_duration(-1) == "--:--"
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "01:01:01"

    stream = _FlushTrackingStream(isatty_val=False)
    reporter = ProgressReporter("ATS Poll", 4, stream=stream, min_interval_sec=0.0)
    reporter.start("workers=4")
    reporter.advance(1, detail="Acme—Inc (greenhouse)")
    reporter.advance(3, detail="done")
    reporter.finish()

    output = stream.getvalue()
    assert "\r" not in output
    assert "—" not in output  # non-ASCII sanitized for cmd.exe cp1252 safety
    assert "[ATS Poll] [0/4]   0.0% | elapsed " in output
    assert "[ATS Poll] [1/4]  25.0% | elapsed " in output
    assert "[ATS Poll] [4/4] 100.0% | elapsed " in output
    assert "ETA 00:00" in output
    assert stream.flush_count >= 3


def test_bat_launchers_use_unbuffered_python_u():
    disc_bat = (PROJECT_ROOT / "01_find_jobs.bat").read_text(encoding="utf-8")
    prefilter_bat = (PROJECT_ROOT / "02_pre_filter.bat").read_text(encoding="utf-8")
    ai_filter_bat = (PROJECT_ROOT / "03_ai_filter.bat").read_text(encoding="utf-8")
    tailor_bat = (PROJECT_ROOT / "04_tailor.bat").read_text(encoding="utf-8")
    pipeline_bat = (PROJECT_ROOT / "run_pipeline.bat").read_text(encoding="utf-8")
    assert "python -u -m resume_agent.discovery.discover --no-stage" in disc_bat
    assert "python -u -m resume_agent.core.db status" in disc_bat
    assert "python -u -m resume_agent.discovery.prefilter --recheck" in prefilter_bat
    assert "python -u -m resume_agent.tailoring.fit_scorer" in ai_filter_bat
    assert "python -u -m resume_agent.tailoring.run_agent" in tailor_bat
    assert "python -u -m resume_agent.ops.daily_pipeline" in pipeline_bat


def test_optional_config_keys_have_backward_compatible_defaults():
    ops_default = config_loader.validate_operations_data({})
    assert ops_default["pipeline"]["tailor_max_workers"] == 3
    assert ops_default["pipeline"]["fit_batch_size"] == 10
    assert ops_default["pipeline"]["fit_max_workers"] == 2

    ops_tpl = config_loader.load_operations_config(PROJECT_ROOT / "templates" / "config" / "settings.example.yaml")
    assert ops_tpl["pipeline"]["tailor_max_workers"] == 3
    assert ops_tpl["pipeline"]["fit_batch_size"] == 10
    assert ops_tpl["pipeline"]["fit_max_workers"] == 2

    flt_legacy = config_loader.validate_filters_data(
        {
            "active_profile": "default",
            "profiles": {
                "default": {
                    "target_role_summary": "SWE",
                    "title_include": ["engineer"],
                    "title_exclude": [],
                    "keywords_any": ["python"],
                    "min_keyword_matches": 1,
                    "keywords_exclude": [],
                    "max_years_experience": 5,
                    "allowed_locations": ["Remote"],
                    "blocked_companies": [],
                    "preferred_companies": [],
                    "min_llm_fit_score": 6,
                    "custom_llm_notes": "",
                }
            },
        }
    )
    assert flt_legacy["profiles"]["default"]["disallowed_locations"] == []


def test_concurrent_sqlite_writes_and_atomic_csv_export(tmp_path: Path):
    db_file = tmp_path / "jobs.db"
    csv_file = tmp_path / "batch_summary.csv"
    db.init_db(db_file)

    job_ids: list[int] = []
    for idx in range(20):
        jid, _ = db.upsert_job(
            raw_text=f"Concurrent SWE {idx}",
            canonical_url=f"https://boards.greenhouse.io/co/jobs/{idx}",
            company=f"Co{idx}",
            role="SWE",
            status="PREFILTER_PASSED",
            db_path=db_file,
        )
        job_ids.append(jid)

    def _worker(jid: int) -> None:
        db.update_tailoring_result(
            jid,
            status="TAILORED",
            fit_score=8,
            fit_reason="Concurrent OK",
            db_path=db_file,
        )
        db.export_summary_csv(csv_path=csv_file, db_path=db_file)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(_worker, jid) for jid in job_ids]
        for fut in futures:
            fut.result()

    for jid in job_ids:
        assert db.get_job(jid, db_path=db_file)["status"] == "TAILORED"

    with open(csv_file, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 20
    assert all(r["Status"] == "TAILORED" for r in rows)
