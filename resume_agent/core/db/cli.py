"""CLI entry point for resume_agent.core.db."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable, Optional

from .analytics_repo import get_ats_counts, get_status_counts
from .boards_repo import fetch_all_boards, get_board_counts
from .connection import DEFAULT_CSV_PATH, DEFAULT_DB_PATH
from .jobs_repo import export_summary_csv, fetch_all_jobs, fetch_jobs_by_status
from .runs_repo import fetch_recent_discovery_runs
from .schema import (
    ALLOWED_ATS_TYPES,
    ALLOWED_BOARD_ATS_TYPES,
    ALLOWED_BOARD_SOURCES,
    ALLOWED_STATUSES,
)

def _cmd_status(args: argparse.Namespace) -> None:
    counts = get_status_counts(args.db_path)
    ats_counts = get_ats_counts(args.db_path)
    board_counts = get_board_counts(args.db_path)
    recent_runs = fetch_recent_discovery_runs(limit=5, db_path=args.db_path)
    total = sum(counts.values())
    print(f"Database: {Path(args.db_path).resolve()} (Total jobs: {total})")
    for status_name in ALLOWED_STATUSES:
        print(f"  {status_name:<18} {counts[status_name]}")

    print(
        f"ATS boards: {board_counts['active']} active, "
        f"{board_counts['disabled']} disabled ({board_counts['pinned']} pinned)"
    )

    print("By ATS type:")
    for ats_name in ALLOWED_ATS_TYPES:
        print(f"  {ats_name:<21} {ats_counts.get(ats_name, 0)}")

    print("Recent discovery runs:")
    if not recent_runs:
        print("  (none)")
    else:
        for run in recent_runs:
            note_suffix = f" | {run['notes']}" if run.get("notes") else ""
            print(
                f"  #{run['id']} {run['source']} | started={run['started_at']} | "
                f"fetched={run['fetched_count']} inserted={run['inserted_count']} "
                f"dup={run['duplicate_count']} err={run['error_count']}{note_suffix}"
            )


def _cmd_boards(args: argparse.Namespace) -> None:
    board_counts = get_board_counts(args.db_path)
    print(
        f"ATS boards: {board_counts['total']} total | "
        f"active={board_counts['active']} disabled={board_counts['disabled']} pinned={board_counts['pinned']}"
    )
    print(
        "By ATS type: "
        + ", ".join(f"{k}={board_counts['by_ats'][k]}" for k in ALLOWED_BOARD_ATS_TYPES)
    )
    print(
        "By source:   "
        + ", ".join(f"{k}={board_counts['by_source'][k]}" for k in ALLOWED_BOARD_SOURCES)
    )

    boards = fetch_all_boards(include_disabled=True, db_path=args.db_path)
    if args.disabled:
        boards = [b for b in boards if not b["enabled"]]

    if not boards:
        print("No disabled boards found." if args.disabled else "No ATS boards registered.")
        return

    print(
        f"{'ID':<4} {'ATS':<11} {'SLUG':<20} {'REG':<7} {'SOURCE':<15} "
        f"{'STATE':<9} {'PIN':<4} {'ERR':<4} {'COMPANY':<22} {'LAST_ERROR'}"
    )
    print("-" * 116)
    for b in boards:
        state = "active" if b["enabled"] else "disabled"
        pin_str = "yes" if b["pinned"] else "no"
        err_msg = (b["last_error"] or "-")[:40]
        print(
            f"{b['id']:<4} {b['ats_type']:<11} {b['slug'][:19]:<20} {b['region']:<7} "
            f"{b['source']:<15} {state:<9} {pin_str:<4} {b['consecutive_errors']:<4} "
            f"{(b['company'] or '-')[:21]:<22} {err_msg}"
        )


def _cmd_export_csv(args: argparse.Namespace) -> None:
    out = export_summary_csv(csv_path=args.csv_path, db_path=args.db_path)
    total = len(fetch_all_jobs(args.db_path))
    print(f"Exported {total} job(s) to {out.resolve()}")


def _cmd_list(args: argparse.Namespace) -> None:
    if args.status:
        jobs = fetch_jobs_by_status(args.status, db_path=args.db_path)
    else:
        jobs = fetch_all_jobs(db_path=args.db_path)

    if not jobs:
        print("No matching jobs found.")
        return

    print(f"{'ID':<5} {'STATUS':<18} {'SCORE':<6} {'ATS':<11} {'COMPANY':<24} {'ROLE':<30}")
    print("-" * 98)
    for j in jobs:
        score_str = "-" if j["fit_score"] is None else str(j["fit_score"])
        comp = (j["company"] or "-")[:23]
        role = (j["role"] or "-")[:29]
        ats = (j["ats_type"] or "unknown")[:10]
        print(f"{j['id']:<5} {j['status']:<18} {score_str:<6} {ats:<11} {comp:<24} {role:<30}")


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="SQLite Job State Manager & Inspector")
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show job counts grouped by status")

    p_boards = sub.add_parser("boards", help="Inspect registered ATS boards")
    p_boards.add_argument("--disabled", action="store_true", help="Show only disabled boards")

    p_export = sub.add_parser("export-csv", help="Export jobs table to batch_summary.csv")
    p_export.add_argument("--csv-path", default=str(DEFAULT_CSV_PATH), help="Output CSV path")

    p_list = sub.add_parser("list", help="List jobs in the database")
    p_list.add_argument("--status", choices=ALLOWED_STATUSES, help="Filter by exact status")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "status":
        _cmd_status(args)
    elif args.command == "boards":
        _cmd_boards(args)
    elif args.command == "export-csv":
        _cmd_export_csv(args)
    elif args.command == "list":
        _cmd_list(args)

