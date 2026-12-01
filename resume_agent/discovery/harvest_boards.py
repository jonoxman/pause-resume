import argparse
import inspect
import logging
import math
import re
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from ddgs import DDGS

try:
    import primp
except ImportError:  # pragma: no cover
    primp = None  # type: ignore[assignment]

from resume_agent.discovery import ats_classifier
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core.progress import ProgressReporter
from resume_agent.discovery import prefilter

logger = logging.getLogger(__name__)

_ASHBY_JOBS_SITE_RE = re.compile(r"\bsite:jobs\.ashbyhq\.com\b", re.IGNORECASE)


def _zero_db_summary() -> dict[str, Any]:
    return {
        "candidates": 0,
        "verified": 0,
        "inserted": 0,
        "skipped_existing": 0,
        "skipped_blocked": 0,
        "failed_verify": 0,
        "boards": [],
    }


def _zero_search_summary() -> dict[str, Any]:
    return {
        "queries_run": 0,
        "query_errors": 0,
        "candidates": 0,
        "verified": 0,
        "prefilter_rejected": 0,
        "inserted": 0,
        "skipped_existing": 0,
        "skipped_blocked": 0,
        "failed_verify": 0,
        "boards": [],
    }


def _build_blocked_board_sets(
    blocked_boards: Optional[Sequence[Mapping[str, Any]]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str, str]]]:
    blocked_any_region: set[tuple[str, str]] = set()
    blocked_with_region: set[tuple[str, str, str]] = set()
    for item in blocked_boards or ():
        if not isinstance(item, Mapping):
            continue
        raw_ats = item.get("ats") if item.get("ats") is not None else item.get("ats_type")
        raw_slug = item.get("slug")
        if not raw_ats or not raw_slug:
            continue
        b_ats = str(raw_ats).strip().lower()
        b_slug = str(raw_slug).strip().lower()
        raw_reg = item.get("region")
        if raw_reg is not None and str(raw_reg).strip():
            blocked_with_region.add((b_ats, b_slug, str(raw_reg).strip().lower()))
        else:
            blocked_any_region.add((b_ats, b_slug))
    return blocked_any_region, blocked_with_region


def _build_blocked_company_sets(
    blocked_companies: Optional[Sequence[str]],
) -> tuple[set[str], set[str]]:
    raw_set: set[str] = set()
    norm_set: set[str] = set()
    for comp in blocked_companies or ():
        raw = str(comp or "").strip().lower()
        if not raw:
            continue
        raw_set.add(raw)
        norm = db._normalize_company_name(raw)
        if norm:
            norm_set.add(norm)
    return raw_set, norm_set


def _is_board_blocked(
    ats_type: str,
    slug: str,
    region: str,
    blocked_any_region: set[tuple[str, str]],
    blocked_with_region: set[tuple[str, str, str]],
) -> bool:
    return (ats_type, slug) in blocked_any_region or (ats_type, slug, region) in blocked_with_region


def _is_company_blocked(
    company: Optional[str],
    blocked_raw: set[str],
    blocked_norm: set[str],
) -> bool:
    if not company:
        return False
    raw = str(company).strip().lower()
    if not raw:
        return False
    if raw in blocked_raw:
        return True
    norm = db._normalize_company_name(raw)
    return bool(norm and norm in blocked_norm)


def _fallback_company_name(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def _existing_board_keys(db_path: Path | str, *, dry_run: bool) -> set[tuple[str, str, str]]:
    if dry_run and not Path(db_path).exists():
        return set()
    rows = db.fetch_all_boards(include_disabled=True, db_path=db_path)
    keys: set[tuple[str, str, str]] = set()
    for b in rows:
        ats_type = str(b["ats_type"]).strip().lower()
        slug = db._normalize_board_slug(b["slug"], ats_type=ats_type)
        region = str(b.get("region") or "global").strip().lower()
        keys.add((ats_type, slug, region))
    return keys


def _load_profile_and_blocked_companies(
    filters_path: Optional[Path | str],
    profile_override: Optional[str],
    *,
    require_profile: bool,
    db_path: Path | str = db.DEFAULT_DB_PATH,
) -> tuple[Optional[dict[str, Any]], list[str]]:
    if not require_profile and filters_path is not None and not Path(filters_path).exists():
        return None, []
    try:
        _, profile_cfg = prefilter.load_effective_filter_profile(
            filters_path,
            profile_override=profile_override,
            db_path=db_path,
        )
    except FileNotFoundError:
        if not require_profile:
            return None, []
        raise
    blocked = [str(c) for c in (profile_cfg.get("blocked_companies") or []) if str(c).strip()]
    return profile_cfg, blocked


def harvest_from_db(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    sources_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    profile_override: str | None = None,
    max_new: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Method A: Extracts Greenhouse, Lever, and Ashby board slugs from existing jobs in SQLite,
    verifies live endpoints, and registers newly discovered boards in ats_boards.
    """
    summary = _zero_db_summary()
    if dry_run and not Path(db_path).exists():
        return summary

    sources = config_loader.load_sources(sources_path)
    harvest_cfg = sources.get("board_harvesting") or {}
    cap = int(max_new) if max_new is not None else int(harvest_cfg.get("max_new_boards_per_run", 40))
    timeout = int((sources.get("settings") or {}).get("request_timeout_sec", 15))

    blocked_any_region, blocked_with_region = _build_blocked_board_sets(sources.get("blocked_boards"))
    _, blocked_companies = _load_profile_and_blocked_companies(
        filters_path,
        profile_override,
        require_profile=False,
        db_path=db_path,
    )
    blocked_comp_raw, blocked_comp_norm = _build_blocked_company_sets(blocked_companies)

    existing_keys = _existing_board_keys(db_path, dry_run=dry_run)
    failed_keys = (
        db.get_recent_failed_board_candidates(ttl_days=14, db_path=db_path)
        if not dry_run or Path(db_path).exists()
        else set()
    )
    board_ats_sql = ", ".join(f"'{a}'" for a in db.ALLOWED_BOARD_ATS_TYPES)

    conn = db.get_connection(db_path)
    try:
        rows = conn.execute(
            f"""
            SELECT id, company, canonical_url, apply_url, ats_type
              FROM jobs
             WHERE ((canonical_url IS NOT NULL AND canonical_url != '')
                OR (apply_url IS NOT NULL AND apply_url != ''))
               AND ats_type IN ({board_ats_sql})
             ORDER BY id ASC
            """
        ).fetchall()
    finally:
        conn.close()

    # Deduplicate candidates across jobs while preferring the first non-empty company name seen.
    ordered_candidates: list[tuple[str, str, str]] = []
    candidate_companies: dict[tuple[str, str, str], str] = {}
    for row in rows:
        extracted = ats_classifier.extract_ats_board(row["apply_url"]) or ats_classifier.extract_ats_board(
            row["canonical_url"]
        )
        if extracted is None:
            continue
        key = (extracted["ats_type"], extracted["slug"], extracted["region"])
        row_comp = str(row["company"] or "").strip()
        if key not in candidate_companies:
            ordered_candidates.append(key)
            candidate_companies[key] = row_comp
        elif not candidate_companies[key] and row_comp:
            candidate_companies[key] = row_comp

    reporter = ProgressReporter("Harvest DB", len(ordered_candidates))
    if ordered_candidates:
        reporter.start(f"cap={cap}")

    for ats_type, slug, region in ordered_candidates:
        if summary["inserted"] >= cap:
            break

        key = (ats_type, slug, region)
        summary["candidates"] += 1

        if key in existing_keys:
            summary["skipped_existing"] += 1
            reporter.advance(1)
            continue

        if key in failed_keys:
            summary["failed_verify"] += 1
            reporter.advance(1)
            continue

        row_company = candidate_companies[key]
        if _is_board_blocked(ats_type, slug, region, blocked_any_region, blocked_with_region):
            summary["skipped_blocked"] += 1
            reporter.advance(1)
            continue
        if _is_company_blocked(row_company, blocked_comp_raw, blocked_comp_norm):
            summary["skipped_blocked"] += 1
            reporter.advance(1)
            continue

        res = ats_classifier.verify_ats_board(ats_type, slug, region=region, timeout=timeout)
        if not res.get("ok") or int(res.get("job_count") or 0) <= 0:
            summary["failed_verify"] += 1
            if not dry_run:
                db.record_failed_board_candidate(ats_type, slug, region, db_path=db_path)
                failed_keys.add(key)
            reporter.advance(1, detail=f"{slug} failed")
            continue
        summary["verified"] += 1

        company_hint = str(res.get("company_hint") or "").strip()
        company = row_company or company_hint or _fallback_company_name(slug)
        if _is_company_blocked(company, blocked_comp_raw, blocked_comp_norm):
            summary["skipped_blocked"] += 1
            reporter.advance(1)
            continue

        if dry_run:
            summary["inserted"] += 1
            summary["boards"].append(
                {
                    "id": None,
                    "ats_type": ats_type,
                    "slug": slug,
                    "region": region,
                    "company": company,
                    "source": "jobspy_harvest",
                    "job_count": int(res["job_count"]),
                }
            )
            existing_keys.add(key)
            reporter.advance(1, detail=f"+{company} ({ats_type})")
            continue

        inserted_new, board_id = db.upsert_discovered_board(
            ats_type,
            slug,
            company,
            source="jobspy_harvest",
            region=region,
            db_path=db_path,
        )
        existing_keys.add(key)
        if inserted_new:
            summary["inserted"] += 1
            summary["boards"].append(
                {
                    "id": board_id,
                    "ats_type": ats_type,
                    "slug": slug,
                    "region": region,
                    "company": company,
                    "source": "jobspy_harvest",
                    "job_count": int(res["job_count"]),
                }
            )
        else:
            summary["skipped_existing"] += 1
        reporter.advance(1, detail=f"inserted={summary['inserted']}")

    if ordered_candidates:
        reporter.finish(f"inserted={summary['inserted']} verified={summary['verified']}")
    return summary


def _create_ddgs_client(timeout: int) -> Any:
    """Instantiates DDGS with request timeout while staying compatible with zero-arg test doubles."""
    try:
        return DDGS(timeout=timeout)
    except TypeError:
        return DDGS()


def _is_search_ad_url(url: Optional[str]) -> bool:
    """Returns True for search-engine ad click trackers that leak through ddgs post-filters."""
    if not url or not isinstance(url, str):
        return False
    low = url.strip().lower()
    return (
        "bing.com/aclick" in low
        or "duckduckgo.com/y.js" in low
        or "google.com/aclk" in low
    )


def _filter_organic_results(items: Iterable[Any]) -> list[Mapping[str, Any]]:
    organic: list[Mapping[str, Any]] = []
    for item in items or ():
        if not isinstance(item, Mapping):
            continue
        raw_url = item.get("href") or item.get("url") or item.get("link")
        if _is_search_ad_url(raw_url):
            continue
        organic.append(item)
    return organic


def _adapt_query_for_backend(query: str, backend: str) -> str:
    """Rewrites `site:jobs.ashbyhq.com` to `site:you.ashbyhq.com` for Yahoo (Bing index)."""
    if backend.strip().lower() == "yahoo":
        return _ASHBY_JOBS_SITE_RE.sub("site:you.ashbyhq.com", query)
    return query


def _configure_desktop_engine_clients(ddgs_client: Any, backend: str, timeout: int) -> None:
    """Configures real ddgs engines to use desktop Chrome/Windows TLS & User-Agent profiles.

    ddgs 9.x initializes primp.Client(impersonate='random', impersonate_os='random') once per
    cached engine; mobile iOS/Android profiles cause Yahoo to return an atomic mobile SERP
    that ddgs's desktop XPath cannot parse ('No results found.').
    """
    get_engines = getattr(ddgs_client, "_get_engines", None)
    if not callable(get_engines) or primp is None:
        return
    try:
        engines = get_engines("text", backend)
    except Exception:
        return
    proxy = getattr(ddgs_client, "_proxy", None)
    verify = getattr(ddgs_client, "_verify", True)
    for engine in engines or ():
        http_client = getattr(engine, "http_client", None)
        if http_client is None:
            continue
        try:
            client = primp.Client(
                proxy=proxy,
                timeout=timeout,
                impersonate="chrome",
                impersonate_os="windows",
                verify=verify if isinstance(verify, bool) else True,
                ca_cert_file=verify if isinstance(verify, str) else None,
            )
            headers_update = getattr(engine, "headers_update", None)
            if headers_update:
                client.headers_update(headers_update)
            http_client.client = client
        except Exception:
            continue


def _client_text_capabilities(ddgs_client: Any) -> tuple[bool, bool]:
    """Inspects ddgs_client.text signature for `backend` and `page` support."""
    text_fn = getattr(ddgs_client, "text", None)
    if not callable(text_fn):
        return (False, False)
    try:
        sig = inspect.signature(text_fn)
    except (TypeError, ValueError):
        return (True, True)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    return (
        has_var_kw or "backend" in params,
        has_var_kw or "page" in params,
    )


def _search_query_with_fallback(
    ddgs_client: Any,
    query: str,
    *,
    max_results_per_query: int,
    search_backends: Sequence[str],
    timeout: int,
) -> list[Mapping[str, Any]]:
    """Executes one search query sequentially across configured ddgs backends with pagination."""
    supports_backend, supports_page = _client_text_capabilities(ddgs_client)
    if not supports_backend:
        raw_legacy = ddgs_client.text(query, max_results=max_results_per_query) or []
        return _filter_organic_results(raw_legacy)[:max_results_per_query]

    backends = [b.strip().lower() for b in search_backends if str(b).strip()]
    if not backends:
        backends = list(config_loader.DEFAULT_SEARCH_BACKENDS)

    is_real_ddgs = callable(getattr(ddgs_client, "_get_engines", None))
    max_pages = max(1, min(4, math.ceil(max_results_per_query / 7))) if supports_page else 1
    last_error: Optional[Exception] = None

    for backend_norm in backends:
        effective_query = _adapt_query_for_backend(query, backend_norm)
        if is_real_ddgs:
            _configure_desktop_engine_clients(ddgs_client, backend_norm, timeout)

        page1_attempts = 3 if (is_real_ddgs and backend_norm == "yahoo") else 1
        page1_organic: list[Mapping[str, Any]] = []
        for attempt in range(page1_attempts):
            if attempt > 0:
                time.sleep(0.5)
                _configure_desktop_engine_clients(ddgs_client, backend_norm, timeout)
            try:
                call_kwargs: dict[str, Any] = {
                    "max_results": max_results_per_query,
                    "backend": backend_norm,
                }
                if supports_page:
                    call_kwargs["page"] = 1
                raw_items = ddgs_client.text(effective_query, **call_kwargs) or []
                page1_organic = _filter_organic_results(raw_items)
                if page1_organic:
                    break
            except Exception as exc:
                last_error = exc
                logger.debug(
                    "Search query %r failed on backend %r (attempt %d/%d): %s",
                    effective_query,
                    backend_norm,
                    attempt + 1,
                    page1_attempts,
                    exc,
                )

        if not page1_organic:
            continue

        collected: list[Mapping[str, Any]] = []
        seen_urls: set[str] = set()
        for item in page1_organic:
            u = str(item.get("href") or item.get("url") or item.get("link") or "")
            if u:
                if u in seen_urls:
                    continue
                seen_urls.add(u)
            collected.append(item)

        if supports_page and len(page1_organic) >= 5 and len(collected) < max_results_per_query:
            for page_num in range(2, max_pages + 1):
                if len(collected) >= max_results_per_query:
                    break
                try:
                    raw_next = (
                        ddgs_client.text(
                            effective_query,
                            max_results=max_results_per_query,
                            backend=backend_norm,
                            page=page_num,
                        )
                        or []
                    )
                except Exception as exc:
                    logger.debug(
                        "Pagination ended on backend %r page %d for %r: %s",
                        backend_norm,
                        page_num,
                        effective_query,
                        exc,
                    )
                    break
                next_organic = _filter_organic_results(raw_next)
                if not next_organic:
                    break
                added_on_page = 0
                for item in next_organic:
                    u = str(item.get("href") or item.get("url") or item.get("link") or "")
                    if u:
                        if u in seen_urls:
                            continue
                        seen_urls.add(u)
                    collected.append(item)
                    added_on_page += 1
                    if len(collected) >= max_results_per_query:
                        break
                if added_on_page == 0 or len(next_organic) < 5:
                    break

        return collected[:max_results_per_query]

    if last_error is not None:
        raise last_error
    return []


def harvest_from_search(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    sources_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    profile_override: str | None = None,
    max_new: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Method C: Searches web search backends via `ddgs` for ATS domain listings, verifies candidate
    boards, optionally filters by prefilter match on open roles, and registers them.
    """
    summary = _zero_search_summary()

    sources = config_loader.load_sources(sources_path)
    harvest_cfg = sources.get("board_harvesting") or {}
    search_queries = list(harvest_cfg.get("search_queries") or [])
    search_backends = list(harvest_cfg.get("search_backends") or config_loader.DEFAULT_SEARCH_BACKENDS)
    search_delay_sec = float(harvest_cfg.get("search_delay_sec", 5))
    max_results_per_query = int(harvest_cfg.get("max_results_per_query", 25))
    cap = int(max_new) if max_new is not None else int(harvest_cfg.get("max_new_boards_per_run", 40))
    require_prefilter = bool(harvest_cfg.get("require_prefilter_match_on_search", True))
    timeout = int((sources.get("settings") or {}).get("request_timeout_sec", 15))

    blocked_any_region, blocked_with_region = _build_blocked_board_sets(sources.get("blocked_boards"))
    profile_cfg, blocked_companies = _load_profile_and_blocked_companies(
        filters_path,
        profile_override,
        require_profile=require_prefilter,
        db_path=db_path,
    )
    blocked_comp_raw, blocked_comp_norm = _build_blocked_company_sets(blocked_companies)

    existing_keys: set[tuple[str, str, str]]
    if Path(db_path).exists():
        existing_keys = _existing_board_keys(db_path, dry_run=dry_run)
    else:
        existing_keys = set()

    if cap <= 0 or not search_queries:
        return summary

    ddgs_client = _create_ddgs_client(timeout=timeout)
    seen_keys: set[tuple[str, str, str]] = set()
    search_reporter = ProgressReporter("Harvest Search", len(search_queries))
    search_reporter.start(f"cap={cap}")

    for idx, query in enumerate(search_queries):
        if summary["inserted"] >= cap:
            break
        if idx > 0 and search_delay_sec > 0:
            time.sleep(search_delay_sec)

        summary["queries_run"] += 1
        try:
            results = _search_query_with_fallback(
                ddgs_client,
                query,
                max_results_per_query=max_results_per_query,
                search_backends=search_backends,
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning("Search harvest query %r failed across backends %s: %s", query, search_backends, exc)
            summary["query_errors"] += 1
            search_reporter.advance(1, detail="query error")
            continue

        for item in results:
            if summary["inserted"] >= cap:
                break
            if not isinstance(item, Mapping):
                continue

            raw_url = item.get("href") or item.get("url") or item.get("link")
            extracted = ats_classifier.extract_ats_board(raw_url)
            if extracted is None:
                continue

            ats_type = extracted["ats_type"]
            slug = extracted["slug"]
            region = extracted["region"]
            key = (ats_type, slug, region)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            summary["candidates"] += 1

            if key in existing_keys:
                summary["skipped_existing"] += 1
                continue
            if _is_board_blocked(ats_type, slug, region, blocked_any_region, blocked_with_region):
                summary["skipped_blocked"] += 1
                continue

            res = ats_classifier.verify_ats_board(ats_type, slug, region=region, timeout=timeout)
            if not res.get("ok") or int(res.get("job_count") or 0) <= 0:
                summary["failed_verify"] += 1
                continue
            summary["verified"] += 1

            company_hint = str(res.get("company_hint") or "").strip()
            company = company_hint or _fallback_company_name(slug)
            if _is_company_blocked(company, blocked_comp_raw, blocked_comp_norm):
                summary["skipped_blocked"] += 1
                continue

            sample_jobs = res.get("sample_jobs") or []
            matched_prefilter = False
            if profile_cfg is not None:
                matched_prefilter = any(
                    prefilter.evaluate_job_dict(job_dict, profile_cfg)[0]
                    for job_dict in sample_jobs
                )
            if require_prefilter and not matched_prefilter:
                summary["prefilter_rejected"] += 1
                continue

            if dry_run:
                summary["inserted"] += 1
                summary["boards"].append(
                    {
                        "id": None,
                        "ats_type": ats_type,
                        "slug": slug,
                        "region": region,
                        "company": company,
                        "source": "search_harvest",
                        "job_count": int(res["job_count"]),
                        "matched_prefilter": matched_prefilter,
                    }
                )
                existing_keys.add(key)
                continue

            inserted_new, board_id = db.upsert_discovered_board(
                ats_type,
                slug,
                company,
                source="search_harvest",
                region=region,
                db_path=db_path,
            )
            existing_keys.add(key)
            if inserted_new:
                if matched_prefilter:
                    db.mark_board_matched(ats_type, slug, region=region, db_path=db_path)
                summary["inserted"] += 1
                summary["boards"].append(
                    {
                        "id": board_id,
                        "ats_type": ats_type,
                        "slug": slug,
                        "region": region,
                        "company": company,
                        "source": "search_harvest",
                        "job_count": int(res["job_count"]),
                        "matched_prefilter": matched_prefilter,
                    }
                )
            else:
                summary["skipped_existing"] += 1

        search_reporter.advance(1, detail=f"inserted={summary['inserted']} candidates={summary['candidates']}")

    search_reporter.finish(f"inserted={summary['inserted']} verified={summary['verified']}")
    return summary


def run_harvest(
    *,
    from_db: bool = True,
    from_search: bool = True,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    sources_path: Optional[Path | str] = None,
    filters_path: Optional[Path | str] = None,
    profile_override: str | None = None,
    max_new: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Unified board harvesting runner executing Method A (DB URLs) and/or Method C (ddgs search)
    while sharing any `max_new` budget across both stages.
    """
    sources = config_loader.load_sources(sources_path)
    harvest_cfg = sources.get("board_harvesting") or {}
    cap = int(max_new) if max_new is not None else int(harvest_cfg.get("max_new_boards_per_run", 40))

    db_res: Optional[dict[str, Any]] = None
    search_res: Optional[dict[str, Any]] = None
    remaining = max(0, cap)

    if from_db:
        db_res = harvest_from_db(
            db_path=db_path,
            sources_path=sources_path,
            filters_path=filters_path,
            profile_override=profile_override,
            max_new=remaining,
            dry_run=dry_run,
        )
        remaining = max(0, cap - db_res["inserted"])

    if from_search:
        search_res = harvest_from_search(
            db_path=db_path,
            sources_path=sources_path,
            filters_path=filters_path,
            profile_override=profile_override,
            max_new=remaining,
            dry_run=dry_run,
        )

    boards: list[dict[str, Any]] = []
    if db_res:
        boards.extend(db_res["boards"])
    if search_res:
        boards.extend(search_res["boards"])

    return {
        "db": db_res,
        "search": search_res,
        "candidates": (db_res["candidates"] if db_res else 0) + (search_res["candidates"] if search_res else 0),
        "verified": (db_res["verified"] if db_res else 0) + (search_res["verified"] if search_res else 0),
        "inserted": (db_res["inserted"] if db_res else 0) + (search_res["inserted"] if search_res else 0),
        "skipped_existing": (
            (db_res["skipped_existing"] if db_res else 0)
            + (search_res["skipped_existing"] if search_res else 0)
        ),
        "skipped_blocked": (
            (db_res["skipped_blocked"] if db_res else 0)
            + (search_res["skipped_blocked"] if search_res else 0)
        ),
        "failed_verify": (
            (db_res["failed_verify"] if db_res else 0)
            + (search_res["failed_verify"] if search_res else 0)
        ),
        "prefilter_rejected": search_res["prefilter_rejected"] if search_res else 0,
        "queries_run": search_res["queries_run"] if search_res else 0,
        "query_errors": search_res["query_errors"] if search_res else 0,
        "boards": boards,
    }


def main(argv: Optional[Iterable[str]] = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(
        description="Automated ATS board harvester (Method A DB URLs + Method C search index)."
    )
    parser.add_argument("--from-db", action="store_true", help="Run Method A (DB URL harvesting).")
    parser.add_argument("--from-search", action="store_true", help="Run Method C (search-index harvesting).")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run both Method A and Method C (default when neither --from-db nor --from-search is passed).",
    )
    parser.add_argument("--profile", default=None, help="Override filters.yaml active_profile.")
    parser.add_argument("--max-new", type=int, default=None, help="Override max_new_boards_per_run.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Discover, verify, and report candidate boards without writing to SQLite.",
    )
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db.")
    parser.add_argument(
        "--sources-path",
        default=None,
        help="Path to user_data/config/sources.yaml.",
    )
    parser.add_argument(
        "--filters-path",
        default=None,
        help="Path to user_data/config/filters.yaml.",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.all or (not args.from_db and not args.from_search):
        run_db = True
        run_search = True
    else:
        run_db = bool(args.from_db)
        run_search = bool(args.from_search)

    result = run_harvest(
        from_db=run_db,
        from_search=run_search,
        db_path=args.db_path,
        sources_path=args.sources_path,
        filters_path=args.filters_path,
        profile_override=args.profile,
        max_new=args.max_new,
        dry_run=args.dry_run,
    )

    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(
        f"{prefix}Board harvest complete | Candidates: {result['candidates']} | "
        f"Verified: {result['verified']} | Inserted: {result['inserted']} | "
        f"Skipped existing: {result['skipped_existing']} | Skipped blocked: {result['skipped_blocked']} | "
        f"Prefilter rejected: {result['prefilter_rejected']} | Failed verify: {result['failed_verify']}"
    )
    for b in result["boards"]:
        print(
            f"  - {b['ats_type']}:{b['slug']} ({b['region']}) | {b['company']} | "
            f"source={b['source']} | open_jobs={b['job_count']}"
        )
    return result


if __name__ == "__main__":
    main()
