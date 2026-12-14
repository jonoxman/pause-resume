"""Maintenance & stale-link pruner CLI for Phase 5."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests

from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core import http_client
from resume_agent.core import ops_utils
from resume_agent.core.db.connection import get_connection
from resume_agent.discovery import ats_classifier

from resume_agent import PROJECT_ROOT

logger = logging.getLogger(__name__)

SUPPORTED_LINK_CHECK_ATS = frozenset({"greenhouse", "lever", "ashby"})
OPEN_JOB_STATUSES = ("PREFILTER_PASSED", "TAILORED", "READY_FOR_REVIEW")
_DEFAULT_CLOSED_PHRASES = (
    "no longer open",
    "position has been filled",
    "no longer accepting applications",
    "this job is closed",
    "job not found",
)

logger = logging.getLogger("maintenance")


def _resolve_project_path(raw_path: Path | str) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def _is_valid_http_url(url: Optional[str]) -> bool:
    if not url or not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def _load_closed_phrases(
    apply_config_path: Optional[Path | str] = None,
    *,
    settings_path: Optional[Path | str] = None,
) -> list[str]:
    cfg_override = settings_path if settings_path is not None else apply_config_path
    if cfg_override is not None:
        resolved = Path(cfg_override)
        if resolved.exists():
            apply_cfg = config_loader.load_settings(resolved, missing_ok=True)
            raw_phrases = apply_cfg.get("eligibility_guard", {}).get("detect_closed_phrases", [])
        else:
            raw_phrases = list(_DEFAULT_CLOSED_PHRASES)
    elif config_loader.get_default_settings_path().exists():
        apply_cfg = config_loader.load_settings(missing_ok=True)
        raw_phrases = apply_cfg.get("eligibility_guard", {}).get("detect_closed_phrases", [])
    else:
        resolved = config_loader.get_default_apply_path()
        if resolved.exists():
            apply_cfg = config_loader.load_apply_config(resolved)
            raw_phrases = apply_cfg.get("eligibility_guard", {}).get("detect_closed_phrases", [])
        else:
            raw_phrases = list(_DEFAULT_CLOSED_PHRASES)
    return [str(p).strip().lower() for p in raw_phrases if str(p).strip()]


def _extract_scannable_text(body_text: str) -> str:
    if not body_text:
        return ""
    if "<" in body_text and ">" in body_text:
        soup = BeautifulSoup(body_text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        visible = soup.get_text(" ", strip=True)
        return re.sub(r"\s+", " ", visible).lower()
    return re.sub(r"\s+", " ", body_text).lower()


def _json_indicates_closed(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False

    if payload.get("isListed") is False:
        return True
    if payload.get("isActive") is False or payload.get("closed") is True or payload.get("isClosed") is True:
        return True

    for key in ("status", "statusCode", "code"):
        val = payload.get(key)
        if val in (404, 410, "404", "410"):
            return True

    if payload.get("error"):
        return True

    if payload.get("success") is False and (
        payload.get("errors") or "not found" in str(payload).lower()
    ):
        return True

    nested_job = payload.get("job")
    if isinstance(nested_job, dict) and nested_job.get("isListed") is False:
        return True

    return False


def _is_greenhouse_error_redirect(ats_type: str, final_url: str) -> bool:
    if ats_type != "greenhouse" or not final_url:
        return False
    try:
        parts = urlsplit(final_url)
    except ValueError:
        return False
    qs = {
        k.lower(): [v.lower() for v in vals]
        for k, vals in parse_qs(parts.query, keep_blank_values=True).items()
    }
    return "true" in qs.get("error", [])


def _has_active_application_form(html_text: str) -> bool:
    if not html_text:
        return False
    low = html_text.lower()
    if "<form" not in low and "<input" not in low:
        return False
    soup = BeautifulSoup(html_text, "html.parser")
    if soup.select_one('input[type="file"]'):
        return True
    for form in soup.find_all("form"):
        if form.find(["input", "textarea"]):
            return True
    return False


def _classify_response(
    ats_type: str,
    resp: Any,
    closed_phrases: Sequence[str],
) -> str:
    status_code = getattr(resp, "status_code", None)
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        return "inconclusive"

    if status_code in (404, 410):
        return "closed"

    if status_code == 429 or status_code >= 500 or status_code < 200:
        return "inconclusive"

    if status_code >= 400:
        return "inconclusive"

    final_url = str(getattr(resp, "url", "") or "").strip()
    if _is_greenhouse_error_redirect(ats_type, final_url):
        return "closed"

    json_fn = getattr(resp, "json", None)
    if callable(json_fn):
        try:
            payload = json_fn()
        except (ValueError, TypeError) as exc:
            logger.debug("Failed to decode JSON response during link check: %s", exc)
            payload = None
        if _json_indicates_closed(payload):
            return "closed"

    raw_text = getattr(resp, "text", None)
    body_text = str(raw_text) if isinstance(raw_text, str) else ""
    if status_code == 200 and _has_active_application_form(body_text):
        return "active"
    if body_text and closed_phrases:
        scannable = _extract_scannable_text(body_text)
        if any(phrase in scannable for phrase in closed_phrases):
            return "closed"

    return "active"


def _probe_job_url(
    job_id: int,
    ats_type: str,
    target_url: str,
    timeout_sec: float,
    closed_phrases: Sequence[str],
) -> tuple[int, str]:
    try:
        resp = http_client.http_get(
            target_url,
            requests_mod=requests,
            impersonate="chrome",
            timeout=timeout_sec,
            max_retries=1,
            raise_for_status=False,
            allow_redirects=True,
        )
    except Exception:
        return (job_id, "inconclusive")

    return (job_id, _classify_response(ats_type, resp, closed_phrases))


def check_stale_open_jobs(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    timeout_sec: Optional[float] = None,
    max_workers: Optional[int] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Checks open Greenhouse, Lever, and Ashby jobs for unambiguous closure signals.
    Worker threads perform HTTP requests only; SQLite writes happen sequentially
    on the main thread.
    """
    resolved_db = Path(db_path)
    if dry_run and not resolved_db.exists():
        return {
            "checked": 0,
            "closed": 0,
            "closed_ids": [],
            "active": 0,
            "inconclusive": 0,
            "skipped_unsupported": 0,
        }

    ops_cfg = config_loader.load_settings(
        settings_path if settings_path is not None else operations_path,
        missing_ok=True,
    )
    maint_cfg = ops_cfg["maintenance"]
    resolved_timeout = float(
        timeout_sec if timeout_sec is not None else maint_cfg["link_check_timeout_sec"]
    )
    resolved_workers = max(
        1,
        int(max_workers if max_workers is not None else maint_cfg["link_check_max_workers"]),
    )
    closed_phrases = _load_closed_phrases(apply_config_path, settings_path=settings_path)

    open_jobs = db.fetch_jobs_by_status(OPEN_JOB_STATUSES, db_path=resolved_db)

    targets: list[tuple[int, str, str]] = []
    ashby_jobs: list[tuple[dict[str, Any], str, str]] = []
    skipped_unsupported = 0

    for job in open_jobs:
        ats_type = str(job.get("ats_type") or "").strip().lower()
        if ats_type not in SUPPORTED_LINK_CHECK_ATS:
            skipped_unsupported += 1
            continue

        raw_canonical = job.get("canonical_url")
        raw_apply = job.get("apply_url")
        if _is_valid_http_url(raw_canonical):
            target_url = str(raw_canonical).strip()
        elif _is_valid_http_url(raw_apply):
            target_url = str(raw_apply).strip()
        else:
            skipped_unsupported += 1
            continue

        if ats_type == "ashby":
            board_info = ats_classifier.extract_ats_board(target_url)
            if board_info and board_info.get("ats_type") == "ashby":
                ashby_jobs.append(
                    (job, board_info["slug"], board_info.get("region", "global"))
                )
                continue

        targets.append((int(job["id"]), ats_type, target_url))

    closed_ids: list[int] = []
    active = 0
    inconclusive = 0

    if ashby_jobs:
        unique_boards = sorted({(slug, region) for _, slug, region in ashby_jobs})
        board_results: dict[tuple[str, str], dict[str, Any]] = {}
        board_workers = min(resolved_workers, len(unique_boards))
        with ThreadPoolExecutor(max_workers=board_workers) as executor:
            fetched = list(
                executor.map(
                    lambda sr: (
                        sr,
                        ats_classifier.verify_ats_board(
                            "ashby",
                            sr[0],
                            region=sr[1],
                            timeout=int(resolved_timeout),
                        ),
                    ),
                    unique_boards,
                )
            )
        for sr, res in fetched:
            board_results[sr] = res

        for job, slug, region in ashby_jobs:
            res = board_results[(slug, region)]
            if not res.get("ok"):
                inconclusive += 1
                continue
            sample_jobs = res.get("sample_jobs") or []
            active_ids = {
                (j.get("job_id") or "").strip()
                for j in sample_jobs
                if (j.get("job_id") or "").strip()
            }
            active_urls = {
                ats_classifier.normalize_url(j.get("canonical_url"))
                for j in sample_jobs
                if j.get("canonical_url")
            }
            job_ext_id = str(job.get("job_id") or "").strip()
            norm_canonical = (
                ats_classifier.normalize_url(job.get("canonical_url"))
                if job.get("canonical_url")
                else ""
            )
            if (job_ext_id and job_ext_id in active_ids) or (
                norm_canonical and norm_canonical in active_urls
            ):
                active += 1
            else:
                closed_ids.append(int(job["id"]))

    if targets:
        worker_count = min(resolved_workers, len(targets))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            outcomes = list(
                executor.map(
                    lambda item: _probe_job_url(
                        item[0],
                        item[1],
                        item[2],
                        resolved_timeout,
                        closed_phrases,
                    ),
                    targets,
                )
            )

        for jid, outcome in outcomes:
            if outcome == "closed":
                closed_ids.append(jid)
            elif outcome == "active":
                active += 1
            else:
                inconclusive += 1

    closed_ids.sort()

    if not dry_run and closed_ids:
        for jid in closed_ids:
            db.update_job_status(
                jid,
                "CLOSED_OR_SKIPPED",
                note="auto_stale_check",
                db_path=resolved_db,
            )

    return {
        "checked": len(targets) + len(ashby_jobs),
        "closed": len(closed_ids),
        "closed_ids": closed_ids,
        "active": active,
        "inconclusive": inconclusive,
        "skipped_unsupported": skipped_unsupported,
    }


def run_integrity_and_backup(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    backup_dir: Optional[Path | str] = None,
    keep_count: Optional[int] = None,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Runs SQLite PRAGMA integrity_check and performs an online backup unless dry_run."""
    resolved_db = Path(db_path)
    if not resolved_db.exists():
        return {
            "db_exists": False,
            "integrity_ok": None,
            "integrity_messages": [],
            "backup_path": None,
            "dry_run": dry_run,
        }

    ops_cfg = config_loader.load_settings(
        settings_path if settings_path is not None else operations_path,
        missing_ok=True,
    )
    maint_cfg = ops_cfg["maintenance"]
    resolved_backup_dir = (
        Path(backup_dir)
        if backup_dir is not None
        else _resolve_project_path(maint_cfg["backup_dir"])
    )
    resolved_keep_count = int(
        keep_count if keep_count is not None else maint_cfg["backup_keep_count"]
    )

    conn = get_connection(resolved_db)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        conn.close()

    messages = [str(row[0]) for row in rows]
    integrity_ok = bool(messages) and all(msg.lower() == "ok" for msg in messages)

    backup_path_str: Optional[str] = None
    if not dry_run:
        backup_path = ops_utils.backup_database(
            resolved_db,
            resolved_backup_dir,
            keep_count=resolved_keep_count,
        )
        backup_path_str = str(backup_path)

    return {
        "db_exists": True,
        "integrity_ok": integrity_ok,
        "integrity_messages": messages,
        "backup_path": backup_path_str,
        "dry_run": dry_run,
    }


def _cleanup_old_files(
    directory: Path,
    pattern: str,
    retention_days: int,
    *,
    dry_run: bool,
) -> tuple[int, list[str]]:
    if retention_days < 0 or not directory.exists() or not directory.is_dir():
        return (0, [])

    cutoff_ts = (datetime.now(timezone.utc) - timedelta(days=int(retention_days))).timestamp()
    checked = 0
    removed: list[str] = []

    for candidate in sorted(directory.glob(pattern)):
        if not candidate.is_file():
            continue
        checked += 1
        if candidate.stat().st_mtime < cutoff_ts:
            if not dry_run:
                candidate.unlink(missing_ok=True)
            removed.append(str(candidate))

    return (checked, removed)


def cleanup_artifacts(
    *,
    screenshot_dir: Optional[Path | str] = None,
    screenshot_retention_days: Optional[int] = None,
    digest_dir: Optional[Path | str] = None,
    digest_retention_days: Optional[int] = None,
    ingested_cache_path: Optional[Path | str] = None,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Removes expired PNG screenshots, expired Markdown digests, and expired ingested-cache entries."""
    ops_cfg = config_loader.load_settings(
        settings_path if settings_path is not None else operations_path,
        missing_ok=True,
    )
    maint_cfg = ops_cfg["maintenance"]

    if screenshot_dir is not None:
        resolved_screenshot_dir = Path(screenshot_dir)
    else:
        cfg_override = settings_path if settings_path is not None else apply_config_path
        if cfg_override is not None and Path(cfg_override).exists():
            apply_cfg = config_loader.load_settings(cfg_override, missing_ok=True)
            raw_ss_dir = apply_cfg.get("safety", {}).get("screenshot_dir", "data/apply_screenshots")
        elif cfg_override is None:
            apply_cfg = config_loader.load_settings(missing_ok=True)
            raw_ss_dir = apply_cfg.get("safety", {}).get("screenshot_dir", "data/apply_screenshots")
        else:
            raw_ss_dir = "data/apply_screenshots"
        resolved_screenshot_dir = _resolve_project_path(raw_ss_dir)

    resolved_ss_days = int(
        screenshot_retention_days
        if screenshot_retention_days is not None
        else maint_cfg["screenshot_retention_days"]
    )

    ss_checked, ss_removed = _cleanup_old_files(
        resolved_screenshot_dir,
        "*.png",
        resolved_ss_days,
        dry_run=dry_run,
    )

    digests_checked = 0
    digests_removed: list[str] = []
    if digest_retention_days is not None:
        resolved_digest_dir = (
            Path(digest_dir)
            if digest_dir is not None
            else _resolve_project_path(ops_cfg["pipeline"]["digest_dir"])
        )
        digests_checked, digests_removed = _cleanup_old_files(
            resolved_digest_dir,
            "*.md",
            int(digest_retention_days),
            dry_run=dry_run,
        )

    cache_pruned = 0
    resolved_cache_path = (
        Path(ingested_cache_path)
        if ingested_cache_path is not None
        else _resolve_project_path("data/ingested_jobs_cache.json")
    )
    if resolved_cache_path.exists():
        from resume_agent.discovery.ingested_cache import IngestedJobsCache

        cache_ttl = int(ops_cfg["pipeline"].get("ingested_cache_ttl_days", 14))
        if cache_ttl <= 0:
            if not dry_run:
                resolved_cache_path.unlink(missing_ok=True)
            cache_pruned = 1
        else:
            cache = IngestedJobsCache(resolved_cache_path, ttl_days=cache_ttl)
            cache_pruned = cache.last_pruned_count
            if cache_pruned > 0 and not dry_run:
                cache.save()

    return {
        "screenshots_checked": ss_checked,
        "screenshots_removed": len(ss_removed),
        "removed_screenshots": ss_removed,
        "digests_checked": digests_checked,
        "digests_removed": len(digests_removed),
        "removed_digests": digests_removed,
        "ingested_cache_pruned": cache_pruned,
        "dry_run": dry_run,
    }


def run_maintenance(
    *,
    check_links: bool = False,
    mark_ghosted: bool = False,
    backup: bool = False,
    cleanup: bool = False,
    dry_run: bool = False,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    apply_config_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Runs selected maintenance tasks (defaulting to all tasks when none are specified)."""
    if not any((check_links, mark_ghosted, backup, cleanup)):
        check_links = mark_ghosted = backup = cleanup = True

    ops_cfg = config_loader.load_settings(
        settings_path if settings_path is not None else operations_path,
        missing_ok=True,
    )
    maint_cfg = ops_cfg["maintenance"]
    lifecycle_cfg = ops_cfg["lifecycle"]

    summary: dict[str, Any] = {"dry_run": dry_run}

    if check_links:
        summary["links"] = check_stale_open_jobs(
            db_path=db_path,
            settings_path=settings_path,
            operations_path=operations_path,
            apply_config_path=apply_config_path,
            dry_run=dry_run,
        )

    if mark_ghosted:
        resolved_db = Path(db_path)
        if dry_run and not resolved_db.exists():
            ghosted_ids: list[int] = []
        else:
            ghosted_ids = db.auto_mark_ghosted(
                ghosted_after_days=int(lifecycle_cfg["ghosted_after_days"]),
                dry_run=dry_run,
                db_path=resolved_db,
            )
        summary["ghosted"] = {
            "count": len(ghosted_ids),
            "job_ids": ghosted_ids,
            "dry_run": dry_run,
        }

    if backup:
        summary["backup"] = run_integrity_and_backup(
            db_path=db_path,
            backup_dir=_resolve_project_path(maint_cfg["backup_dir"]),
            keep_count=int(maint_cfg["backup_keep_count"]),
            settings_path=settings_path,
            operations_path=operations_path,
            dry_run=dry_run,
        )

    if cleanup:
        summary["cleanup"] = cleanup_artifacts(
            digest_retention_days=maint_cfg.get("digest_retention_days"),
            settings_path=settings_path,
            operations_path=operations_path,
            apply_config_path=apply_config_path,
            dry_run=dry_run,
        )

    summary["pruned_rejected_text"] = db.prune_rejected_raw_text(
        db_path=db_path,
        dry_run=dry_run,
    )

    closed_count = int((summary.get("links") or {}).get("closed", 0))
    ghosted_count = int((summary.get("ghosted") or {}).get("count", 0))
    if not dry_run and (closed_count > 0 or ghosted_count > 0):
        db.export_summary_csv(
            csv_path=db._resolve_summary_csv_path(db_path),
            db_path=db_path,
        )

    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run Phase 5 maintenance tasks (stale-link pruning, auto-ghosting, backup, cleanup)."
    )
    parser.add_argument("--check-links", action="store_true", help="Check open Greenhouse/Lever/Ashby links for closed jobs.")
    parser.add_argument("--mark-ghosted", action="store_true", help="Auto-mark stale SUBMITTED jobs as GHOSTED.")
    parser.add_argument("--backup", action="store_true", help="Run PRAGMA integrity_check and online SQLite backup.")
    parser.add_argument("--cleanup", action="store_true", help="Remove expired screenshots and configured digests.")
    parser.add_argument("--all", action="store_true", help="Run all maintenance tasks (default if no task flag is given).")
    parser.add_argument("--dry-run", action="store_true", help="Report planned actions without modifying DB or disk.")
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs database.")
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml.",
    )
    parser.add_argument(
        "--operations-path",
        default=None,
        help="Deprecated alias for --settings-path.",
    )
    parser.add_argument(
        "--apply-config-path",
        default=None,
        help="Deprecated alias for --settings-path.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    run_all = args.all or not any(
        (args.check_links, args.mark_ghosted, args.backup, args.cleanup)
    )
    result = run_maintenance(
        check_links=run_all or args.check_links,
        mark_ghosted=run_all or args.mark_ghosted,
        backup=run_all or args.backup,
        cleanup=run_all or args.cleanup,
        dry_run=bool(args.dry_run),
        db_path=Path(args.db_path),
        settings_path=Path(args.settings_path) if args.settings_path else None,
        operations_path=Path(args.operations_path) if args.operations_path else None,
        apply_config_path=Path(args.apply_config_path) if args.apply_config_path else None,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
