import argparse
from pathlib import Path
from typing import Any, Iterable, Optional

from resume_agent.discovery import ats_classifier
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.discovery import discover_ats
from resume_agent.discovery import discover_feeds
from resume_agent.discovery import discover_jobspy
from resume_agent.discovery import harvest_boards
from resume_agent.discovery import ingested_cache as ingested_cache_mod
from resume_agent.discovery import prefilter
from resume_agent.discovery import prep_queue


def _resolve_active_channels(
    *,
    ats_only: bool,
    jobspy_only: bool,
    harvest_only: bool = False,
    feeds_only: bool = False,
    apis_only: bool = False,
    no_feeds: bool = False,
    no_apis: bool = False,
    company: Optional[str],
    query: Optional[str],
) -> tuple[bool, bool, bool, bool]:
    """Determines whether ATS polling, JobSpy, public feeds, and API aggregators should run."""
    active_modes = [
        flag
        for flag, enabled in (
            ("--ats-only", ats_only),
            ("--jobspy-only", jobspy_only),
            ("--harvest-only", harvest_only),
            ("--feeds-only", feeds_only),
            ("--apis-only", apis_only),
        )
        if enabled
    ]
    if len(active_modes) > 1:
        raise ValueError(f"Cannot specify both {active_modes[0]} and {active_modes[1]}.")
    if feeds_only and no_feeds:
        raise ValueError("Cannot specify both --feeds-only and --no-feeds.")
    if apis_only and no_apis:
        raise ValueError("Cannot specify both --apis-only and --no-apis.")

    if harvest_only:
        return False, False, False, False
    if ats_only:
        return True, False, False, False
    if jobspy_only:
        return False, True, False, False
    if feeds_only:
        return False, False, True, False
    if apis_only:
        return False, False, False, True

    has_company = bool(company and company.strip())
    has_query = bool(query and query.strip())
    if has_company and not has_query:
        return True, False, False, False
    if has_query and not has_company:
        return False, True, False, False
    return True, True, not no_feeds, not no_apis


def _build_run_notes(
    *,
    profile_name: str,
    company: Optional[str],
    query: Optional[str],
    ats_filter: Optional[str],
    no_stage: bool,
    harvest_only: bool = False,
    harvest_search: bool = False,
    no_harvest: bool = False,
    no_feeds: bool = False,
    no_apis: bool = False,
    max_workers: Optional[int] = None,
) -> str:
    parts = [f"profile={profile_name}"]
    if company:
        parts.append(f"company={company}")
    if ats_filter:
        parts.append(f"ats={ats_filter}")
    if query:
        parts.append(f"query={query}")
    if harvest_only:
        parts.append("harvest_only=true")
    if harvest_search:
        parts.append("harvest_search=true")
    if no_harvest:
        parts.append("no_harvest=true")
    if no_feeds:
        parts.append("no_feeds=true")
    if no_apis:
        parts.append("no_apis=true")
    if max_workers is not None:
        parts.append(f"max_workers={max_workers}")
    if no_stage:
        parts.append("no_stage=true")
    return ", ".join(parts)


def _extract_board_key_from_job(job: dict[str, Any]) -> Optional[tuple[str, str, str]]:
    """Extracts normalized (ats_type, slug, region) for a job row, with ats:<type>:<slug> source fallback."""
    extracted = ats_classifier.extract_ats_board(job.get("apply_url")) or ats_classifier.extract_ats_board(
        job.get("canonical_url")
    )
    if extracted is not None:
        return (extracted["ats_type"], extracted["slug"], extracted["region"])

    source = str(job.get("source") or "").strip()
    if source.startswith("ats:"):
        parts = source.split(":", 2)
        if len(parts) == 3:
            ats_type = parts[1].strip().lower()
            slug = parts[2].strip().lower()
            if ats_type in db.ALLOWED_BOARD_ATS_TYPES and slug:
                return (ats_type, slug, "global")
    return None


def _mark_matched_boards(run_started_at: str, *, db_path: Path | str) -> int:
    """Updates last_match_at on ats_boards for boards with PREFILTER_PASSED jobs touched in this run."""
    passed_jobs = db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=db_path)
    matched_keys: set[tuple[str, str, str]] = set()
    for job in passed_jobs:
        updated_at = job.get("updated_at") or ""
        last_seen_at = job.get("last_seen_at") or ""
        if updated_at < run_started_at and last_seen_at < run_started_at:
            continue
        key = _extract_board_key_from_job(job)
        if key is not None:
            matched_keys.add(key)

    updated = 0
    for ats_type, slug, region in sorted(matched_keys):
        if db.mark_board_matched(ats_type, slug, region=region, db_path=db_path):
            updated += 1
    return updated


def _print_summary_table(summary: dict[str, Any]) -> None:
    mode_tag = " [DRY-RUN]" if summary.get("dry_run") else ""
    print(f"\nDiscovery Summary ({summary['source']}){mode_tag}", flush=True)
    print("-" * 40, flush=True)
    rows = [
        ("fetched", summary["fetched"]),
        ("inserted", summary["inserted"]),
        ("duplicates", summary["duplicates"]),
        ("rule-rejected", summary["rule_rejected"]),
        ("prefilter-passed", summary["prefilter_passed"]),
        ("staged", summary["staged"]),
        ("boards-harvested", summary["boards_harvested"]),
        ("boards-pruned", summary["boards_pruned"]),
        ("errors", summary["errors"]),
    ]
    if summary.get("stopped_reason"):
        rows.append(("stopped-reason", summary["stopped_reason"]))
    for label, value in rows:
        print(f"  {label:<18} {value}", flush=True)


def run_discovery(
    *,
    sources_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    queue_dir: Path | str = prep_queue.DEFAULT_QUEUE_DIR,
    csv_path: Path | str = db.DEFAULT_CSV_PATH,
    ats_only: bool = False,
    jobspy_only: bool = False,
    harvest_only: bool = False,
    feeds_only: bool = False,
    apis_only: bool = False,
    no_feeds: bool = False,
    no_apis: bool = False,
    harvest_search: bool = False,
    no_harvest: bool = False,
    max_workers: Optional[int] = None,
    company: Optional[str] = None,
    query: Optional[str] = None,
    ats_filter: Optional[str] = None,
    profile_override: Optional[str] = None,
    dry_run: bool = False,
    no_stage: bool = False,
    resolve_redirects_override: Optional[bool] = None,
    settings_path: Optional[Path | str] = None,
    max_new_jobs: Optional[int] = None,
    max_runtime_sec: Optional[float] = None,
    cache_path: Optional[Path | str] = None,
    cache_ttl_days: Optional[int] = None,
) -> dict[str, Any]:
    """
    Unified discovery orchestrator:
    1. Sync manual YAML boards into ats_boards
    2. JobSpy discovery + public remote JSON feeds & optional API aggregators
    3. Board harvesting (Method A DB URLs + Method C search)
    4. Concurrent ATS discovery across all supported platforms
    5. Prefilter -> mark_board_matched -> prune_boards -> queue staging -> CSV export
    """
    if no_harvest and harvest_only:
        raise ValueError("Cannot specify both --no-harvest and --harvest-only.")
    if no_harvest and harvest_search:
        raise ValueError("Cannot specify both --no-harvest and --harvest-search.")
    if max_workers is not None and (isinstance(max_workers, bool) or int(max_workers) < 1):
        raise ValueError(f"max_workers must be an integer >= 1, got {max_workers!r}.")

    run_ats, run_jobspy, run_feeds, run_apis = _resolve_active_channels(
        ats_only=ats_only,
        jobspy_only=jobspy_only,
        harvest_only=harvest_only,
        feeds_only=feeds_only,
        apis_only=apis_only,
        no_feeds=no_feeds,
        no_apis=no_apis,
        company=company,
        query=query,
    )

    # Validate config files upfront before any network requests or DB writes
    sources_path = Path(sources_path) if sources_path is not None else config_loader.get_default_sources_path()
    filters_path = Path(filters_path) if filters_path is not None else config_loader.get_default_filters_path()
    sources = config_loader.load_sources(sources_path)
    profile_name, profile_cfg = prefilter.load_effective_filter_profile(
        filters_path,
        profile_override=profile_override,
        db_path=db_path,
    )
    pipe_settings = config_loader.load_settings(settings_path, missing_ok=True)["pipeline"]
    eff_max_new = max_new_jobs if max_new_jobs is not None else pipe_settings.get("discover_max_new_jobs")
    eff_max_runtime = (
        max_runtime_sec
        if max_runtime_sec is not None
        else pipe_settings.get("discover_max_runtime_sec")
    )
    eff_ttl_days = (
        int(cache_ttl_days)
        if cache_ttl_days is not None
        else int(pipe_settings.get("ingested_cache_ttl_days", 14))
    )
    budget = ingested_cache_mod.DiscoveryBudget(
        max_new_jobs=eff_max_new,
        max_runtime_sec=eff_max_runtime,
    )
    resolved_cache_path = ingested_cache_mod.resolve_cache_path(cache_path, db_path)
    cache = ingested_cache_mod.IngestedJobsCache(resolved_cache_path, ttl_days=eff_ttl_days)

    if harvest_only:
        run_source = "board_harvester"
    elif run_ats and not run_jobspy and not run_feeds and not run_apis:
        run_source = "ats_poller"
    elif run_jobspy and not run_ats and not run_feeds and not run_apis:
        run_source = "jobspy"
    elif run_feeds and not run_ats and not run_jobspy and not run_apis:
        run_source = "public_feeds"
    elif run_apis and not run_ats and not run_jobspy and not run_feeds:
        run_source = "api_aggregators"
    else:
        run_source = "all"

    run_started_at = db.utc_now_iso()

    ats_stats = {"fetched": 0, "inserted": 0, "duplicates": 0, "skipped_stale": 0, "errors": 0}
    jobspy_stats = {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_short": 0,
        "skipped_stale": 0,
        "errors": 0,
    }
    feeds_stats = {
        "fetched": 0,
        "inserted": 0,
        "duplicates": 0,
        "skipped_stale": 0,
        "skipped_blocked": 0,
        "errors": 0,
    }
    pf_stats = {"evaluated": 0, "passed": 0, "rejected": 0, "unchanged": 0}
    staged_count = 0
    boards_harvested = 0
    boards_pruned = 0
    run_id: Optional[int] = None
    base_notes = _build_run_notes(
        profile_name=profile_name,
        company=company,
        query=query,
        ats_filter=ats_filter,
        no_stage=no_stage,
        harvest_only=harvest_only,
        harvest_search=harvest_search,
        no_harvest=no_harvest,
        no_feeds=no_feeds,
        no_apis=no_apis,
        max_workers=max_workers,
    )

    if not dry_run:
        db.init_db(db_path)
        if cache.enabled and not resolved_cache_path.exists():
            cache.seed_from_db(db_path)
        run_id = db.start_discovery_run(source=run_source, notes=base_notes, db_path=db_path)

    run_error: Optional[BaseException] = None
    try:
        # Step 1: Sync manual YAML boards into SQLite ats_boards
        if not dry_run:
            db.sync_manual_boards(sources["ats_boards"], db_path=db_path)

        # Step 2: JobSpy discovery (runs before harvesting so new ATS URLs can be harvested in Step 3)
        if run_jobspy and not budget.should_stop():
            print("[Discover] Stage: JobSpy search queries...", flush=True)
            jobspy_stats = discover_jobspy.run_jobspy_discovery(
                sources_path=sources_path,
                db_path=db_path,
                query_filter=query,
                dry_run=dry_run,
                resolve_redirects_override=resolve_redirects_override,
                record_run=False,
                settings_path=settings_path,
                ingested_cache=cache,
                budget=budget,
            )

        # Step 2b: Public remote JSON feeds & optional API aggregators (runs before harvesting)
        if (run_feeds or run_apis) and not budget.should_stop():
            feeds_enabled = bool((sources.get("public_feeds") or {}).get("enabled", False))
            apis_enabled = bool((sources.get("api_aggregators") or {}).get("enabled", False))
            if (run_feeds and feeds_enabled) or (run_apis and apis_enabled):
                print("[Discover] Stage: Public feeds & API aggregators...", flush=True)
            feeds_stats = discover_feeds.run_feeds_discovery(
                sources_path=sources_path,
                db_path=db_path,
                run_feeds=run_feeds,
                run_apis=run_apis,
                dry_run=dry_run,
                resolve_redirects_override=resolve_redirects_override,
                blocked_companies=profile_cfg.get("blocked_companies"),
                record_run=False,
                settings_path=settings_path,
                ingested_cache=cache,
                budget=budget,
            )

        # Step 3: Board harvesting (Method A DB URLs and/or Method C search)
        harvest_cfg = sources.get("board_harvesting") or {}
        bh_enabled = bool(harvest_cfg.get("enabled", False))
        do_method_a = (
            not no_harvest
            and not dry_run
            and (harvest_only or (bh_enabled and bool(harvest_cfg.get("harvest_from_db", True))))
        )
        do_method_c = not no_harvest and (
            harvest_search
            or harvest_only
            or (
                not dry_run
                and bh_enabled
                and bool(harvest_cfg.get("harvest_from_search", False))
                and run_ats
                and run_jobspy
            )
        )
        if (do_method_a or do_method_c) and not budget.should_stop():
            print("[Discover] Stage: Board harvesting...", flush=True)
            harvest_stats = harvest_boards.run_harvest(
                from_db=do_method_a,
                from_search=do_method_c,
                db_path=db_path,
                sources_path=sources_path,
                filters_path=filters_path,
                profile_override=profile_override,
                dry_run=dry_run,
            )
            boards_harvested = int(harvest_stats.get("inserted", 0))

        # Step 4: Concurrent ATS discovery
        if run_ats and not budget.should_stop():
            print("[Discover] Stage: ATS board polling...", flush=True)
            ats_stats = discover_ats.run_ats_discovery(
                sources_path=sources_path,
                db_path=db_path,
                company_filter=company,
                ats_filter=ats_filter,
                dry_run=dry_run,
                record_run=False,
                max_workers=max_workers,
                blocked_companies=profile_cfg.get("blocked_companies"),
                sync_yaml=dry_run,
                settings_path=settings_path,
                ingested_cache=cache,
                budget=budget,
            )

        # Step 5: Prefilter, mark_board_matched, prune_boards, stage queue & export CSV
        if not dry_run and not harvest_only:
            print("[Discover] Stage: Prefiltering & queue staging...", flush=True)
            pf_stats = prefilter.run_prefilter(
                db_path=db_path,
                filters_path=filters_path,
                profile_override=profile_override,
                recheck=False,
            )
            _mark_matched_boards(run_started_at, db_path=db_path)
            prune_stats = db.prune_boards(
                max_consecutive_errors=int(sources["settings"]["prune_max_consecutive_errors"]),
                max_stale_days=sources["settings"]["prune_stale_days"],
                db_path=db_path,
            )
            boards_pruned = int(prune_stats.get("total_pruned", 0))
            if not no_stage:
                staged_count = prep_queue.stage_passed_jobs(
                    db_path=db_path,
                    queue_dir=queue_dir,
                    filters_path=filters_path,
                    filter_profile=profile_override,
                )
            db.export_summary_csv(csv_path=csv_path, db_path=db_path)
    except BaseException as exc:
        run_error = exc
        raise
    finally:
        if not dry_run:
            cache.save()
        if not dry_run and run_id is not None:
            fetched_total = (
                ats_stats.get("fetched", 0)
                + jobspy_stats.get("fetched", 0)
                + feeds_stats.get("fetched", 0)
            )
            inserted_total = (
                ats_stats.get("inserted", 0)
                + jobspy_stats.get("inserted", 0)
                + feeds_stats.get("inserted", 0)
            )
            duplicates_total = (
                ats_stats.get("duplicates", 0)
                + jobspy_stats.get("duplicates", 0)
                + feeds_stats.get("duplicates", 0)
            )
            errors_total = (
                ats_stats.get("errors", 0)
                + jobspy_stats.get("errors", 0)
                + feeds_stats.get("errors", 0)
            )
            finish_notes = f"{base_notes}, harvested={boards_harvested}, pruned={boards_pruned}"
            if budget.stopped_reason is not None:
                finish_notes = f"{finish_notes}, stopped_reason={budget.stopped_reason}"
            if run_error is not None:
                finish_notes = f"{finish_notes}, failed: {run_error}"
            db.finish_discovery_run(
                run_id,
                fetched_count=fetched_total,
                inserted_count=inserted_total,
                duplicate_count=duplicates_total,
                error_count=errors_total + (1 if run_error is not None else 0),
                notes=finish_notes,
                db_path=db_path,
            )

    summary: dict[str, Any] = {
        "source": run_source,
        "run_id": run_id,
        "dry_run": dry_run,
        "no_stage": no_stage,
        "fetched": (
            ats_stats.get("fetched", 0)
            + jobspy_stats.get("fetched", 0)
            + feeds_stats.get("fetched", 0)
        ),
        "inserted": (
            ats_stats.get("inserted", 0)
            + jobspy_stats.get("inserted", 0)
            + feeds_stats.get("inserted", 0)
        ),
        "duplicates": (
            ats_stats.get("duplicates", 0)
            + jobspy_stats.get("duplicates", 0)
            + feeds_stats.get("duplicates", 0)
        ),
        "rule_rejected": pf_stats["rejected"],
        "prefilter_passed": pf_stats["passed"],
        "staged": staged_count,
        "boards_harvested": boards_harvested,
        "boards_pruned": boards_pruned,
        "errors": (
            ats_stats.get("errors", 0)
            + jobspy_stats.get("errors", 0)
            + feeds_stats.get("errors", 0)
        ),
        "skipped_stale": (
            ats_stats.get("skipped_stale", 0)
            + jobspy_stats.get("skipped_stale", 0)
            + feeds_stats.get("skipped_stale", 0)
        ),
        "skipped_short": jobspy_stats.get("skipped_short", 0),
        "stopped_reason": budget.stopped_reason,
    }
    _print_summary_table(summary)
    return summary


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Unified Job Discovery, Prefilter & Queue Stager")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--ats-only", action="store_true", help="Run ATS board poller only (skip JobSpy, feeds, APIs)")
    mode_group.add_argument("--jobspy-only", action="store_true", help="Run JobSpy searches only (skip ATS, feeds, APIs)")
    mode_group.add_argument(
        "--harvest-only",
        action="store_true",
        help="Run board harvesting only (skip JobSpy, feeds, APIs, and ATS polling)",
    )
    mode_group.add_argument("--feeds-only", action="store_true", help="Run public remote JSON feeds only")
    mode_group.add_argument("--apis-only", action="store_true", help="Run optional API aggregators only")

    parser.add_argument("--no-feeds", action="store_true", help="Skip public remote JSON feeds")
    parser.add_argument("--no-apis", action="store_true", help="Skip optional API aggregators")
    parser.add_argument(
        "--harvest-search",
        action="store_true",
        help="Explicitly enable Method C search-index board harvesting",
    )
    parser.add_argument(
        "--no-harvest",
        action="store_true",
        help="Skip Method A and Method C board harvesting",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="Maximum concurrent worker threads for ATS polling",
    )
    parser.add_argument("--company", default=None, help="Target a specific ATS company from sources.yaml")
    parser.add_argument(
        "--ats",
        dest="ats_filter",
        default=None,
        choices=config_loader.ALLOWED_DISCOVERY_ATS,
        help="Filter ATS boards by platform",
    )
    parser.add_argument("--query", default=None, help="Target a specific JobSpy query name from sources.yaml")
    parser.add_argument("--profile", default=None, help="Override active_profile in filters.yaml")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and report counts without modifying data/jobs.db, queue/, or batch_summary.csv",
    )
    parser.add_argument(
        "--no-stage",
        action="store_true",
        help="Discover, prefilter, and export CSV into DB without rewriting queue/",
    )
    parser.add_argument(
        "--no-resolve-redirects",
        action="store_true",
        help="Disable HTTP redirect resolution for aggregator links in JobSpy and feeds/APIs",
    )
    parser.add_argument("--sources-path", default=None, help="Path to user_data/config/sources.yaml")
    parser.add_argument("--filters-path", default=None, help="Path to user_data/config/filters.yaml")
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    parser.add_argument("--queue-dir", default=str(prep_queue.DEFAULT_QUEUE_DIR), help="Path to queue/ folder")
    parser.add_argument("--csv-path", default=str(db.DEFAULT_CSV_PATH), help="Path to batch_summary.csv")
    parser.add_argument("--settings-path", default=None, help="Path to user_data/config/settings.yaml")
    parser.add_argument(
        "--max-new-jobs",
        type=int,
        default=None,
        help="Optional cap on newly inserted unique jobs",
    )
    parser.add_argument(
        "--max-runtime-sec",
        type=float,
        default=None,
        help="Optional runtime cap in seconds",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    run_discovery(
        sources_path=args.sources_path,
        filters_path=args.filters_path,
        db_path=args.db_path,
        queue_dir=args.queue_dir,
        csv_path=args.csv_path,
        ats_only=args.ats_only,
        jobspy_only=args.jobspy_only,
        harvest_only=args.harvest_only,
        feeds_only=args.feeds_only,
        apis_only=args.apis_only,
        no_feeds=args.no_feeds,
        no_apis=args.no_apis,
        harvest_search=args.harvest_search,
        no_harvest=args.no_harvest,
        max_workers=args.max_workers,
        company=args.company,
        query=args.query,
        ats_filter=args.ats_filter,
        profile_override=args.profile,
        dry_run=args.dry_run,
        no_stage=args.no_stage,
        resolve_redirects_override=False if args.no_resolve_redirects else None,
        settings_path=args.settings_path,
        max_new_jobs=args.max_new_jobs,
        max_runtime_sec=args.max_runtime_sec,
    )


if __name__ == "__main__":
    main()
