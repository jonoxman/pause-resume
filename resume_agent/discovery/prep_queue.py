import argparse
import logging
import re
import shutil
from pathlib import Path
from typing import Iterable, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import yaml

from bs4 import BeautifulSoup
from curl_cffi import requests
from markdownify import markdownify as md

from resume_agent.discovery import ats_classifier
from resume_agent.discovery.ats_classifier import classify_ats, normalize_url, resolve_canonical_url
from resume_agent.core import config_loader
from resume_agent.core import db
from resume_agent.core import http_client
from resume_agent.discovery import prefilter

from resume_agent import PROJECT_ROOT
logger = logging.getLogger(__name__)
DEFAULT_QUEUE_DIR = PROJECT_ROOT / "queue"
MAX_CHARS_PER_JOB = 200_000
MIN_EXTRACTED_CHARS = 120


def __getattr__(name: str):
    if name == "DEFAULT_JOBS_FILE":
        return config_loader.get_default_jobs_file()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"DEFAULT_JOBS_FILE"})


BOT_WALL_TITLE_PATTERNS = (
    "just a moment",
    "attention required",
    "access denied",
    "security check",
    "verify you are human",
    "verify you are a human",
    "are you a human",
    "robot or human",
    "pardon our interruption",
    "ddos-guard",
    "cloudflare",
    "captcha",
)

BOT_WALL_HTML_MARKERS = (
    "cf-browser-verification",
    "cf_chl_opt",
    "cdn-cgi/challenge-platform",
    "challenge-error-text",
    "turnstile",
    "g-recaptcha",
    "hcaptcha",
)


def html_to_clean_markdown(html_text: str) -> Tuple[str, str]:
    """Returns (page_title, cleaned_markdown_body) from raw HTML."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    title_text = soup.title.get_text(" ", strip=True) if soup.title else ""

    for header_tag in soup.find_all("header"):
        preserved = [h.extract() for h in header_tag.find_all(["h1", "h2"])]
        for h in reversed(preserved):
            header_tag.insert_after(h)
        header_tag.decompose()

    for tag in soup(["script", "style", "nav", "footer", "noscript", "aside", "form"]):
        tag.decompose()

    markdown_text = md(str(soup), strip=["a", "img"], heading_style="ATX")
    clean_text = re.sub(r"\n{3,}", "\n\n", markdown_text).strip()
    return title_text, clean_text


def detect_bot_wall_or_empty(html_text: str, page_title: str, clean_body: str) -> Optional[str]:
    """
    Checks an HTTP 200 HTML response for Cloudflare/CAPTCHA bot walls or empty JS shells.
    Returns a human-readable rejection reason if invalid, or None if clean.
    """
    title_low = (page_title or "").lower()
    for pat in BOT_WALL_TITLE_PATTERNS:
        if pat in title_low:
            return f"Bot-wall/challenge page title detected ('{page_title}')"

    html_low = (html_text or "").lower()
    if len(clean_body) < 600:
        for marker in BOT_WALL_HTML_MARKERS:
            if marker in html_low:
                return f"Bot-wall/challenge HTML marker detected ('{marker}')"

    body_low = (clean_body or "").lower()
    if len(clean_body) < 400 and (
        "enable javascript and cookies to continue" in body_low
        or "checking if the site connection is secure" in body_low
        or "verify you are human" in body_low
    ):
        return "Cloudflare/JS verification challenge text detected"

    if len(clean_body.strip()) < MIN_EXTRACTED_CHARS:
        return f"Extracted job text too short ({len(clean_body.strip())} chars < {MIN_EXTRACTED_CHARS})"

    return None


def _strip_comment_lines(entry: str) -> str:
    """Removes '#' comment lines from a raw ===JOB=== chunk."""
    return "\n".join(
        ln for ln in entry.splitlines()
        if not ln.lstrip().startswith("#")
    ).strip()


def _fetch_ats_posting(url: str) -> Optional[dict[str, str]]:
    """
    When url points to a Greenhouse, Lever, or Ashby board/posting, fetches the board's
    public JSON API and returns the matching posting dict, or None if not found/unsupported.
    """
    board = ats_classifier.extract_ats_board(url)
    if not board or board.get("ats_type") not in ("greenhouse", "lever", "ashby"):
        return None

    result = ats_classifier.verify_ats_board(
        board["ats_type"],
        board["slug"],
        region=board.get("region", "global"),
    )
    if not result.get("ok"):
        return None

    target_norm = ats_classifier.normalize_url(url)
    parts = [seg for seg in urlsplit(target_norm).path.split("/") if seg]
    candidate_ids: set[str] = set()
    if parts:
        if parts[-1].lower() == "application" and len(parts) >= 2:
            candidate_ids.add(parts[-2])
        else:
            candidate_ids.add(parts[-1])

    for posting in result.get("sample_jobs") or []:
        posting_url = ats_classifier.normalize_url(posting.get("canonical_url"))
        posting_id = (posting.get("job_id") or "").strip()
        if posting_url and posting_url == target_norm:
            return posting
        if posting_id and posting_id in candidate_ids:
            return posting
    return None


def fetch_clean_url(url: str) -> Optional[Tuple[str, str]]:
    """
    Fetches a URL via ATS JSON API (for Greenhouse/Lever/Ashby) or curl_cffi HTML scrape,
    rejects bot walls/empty scrapes, and returns (normalized_canonical_url, formatted_raw_text)
    or None on failure.
    """
    target = url.strip()
    posting = _fetch_ats_posting(target)
    if posting is not None:
        canonical_url = posting.get("canonical_url") or ats_classifier.normalize_url(target)
        return canonical_url, (posting.get("raw_text") or "")[:MAX_CHARS_PER_JOB]

    try:
        response = http_client.http_get(
            target,
            requests_mod=requests,
            impersonate="chrome",
            timeout=25,
            max_retries=1,
            raise_for_status=False,
            allow_redirects=True,
        )
        response.raise_for_status()

        final_url = str(getattr(response, "url", None) or target).strip()
        canonical_url = ats_classifier.normalize_url(final_url)

        page_title, clean_body = html_to_clean_markdown(response.text)
        bad_reason = detect_bot_wall_or_empty(response.text, page_title, clean_body)
        if bad_reason:
            print(f"  [!] Rejected scrape for {target}: {bad_reason}")
            return None

        title_prefix = f"Role: {page_title.strip()}\n" if (page_title or "").strip() else ""
        formatted = f"SOURCE_URL: {canonical_url}\n{title_prefix}\n{clean_body[:MAX_CHARS_PER_JOB]}"
        return canonical_url, formatted

    except Exception as exc:
        print(f"  [!] Error fetching {target}: {exc}")
        return None


def _extract_entry_url(entry: str) -> Optional[str]:
    """
    If an entry is a URL submission (ignoring blank or '#' comment lines), returns the URL.
    Otherwise returns None so the entry is treated as pasted job text.
    """
    content_lines = [
        ln.strip()
        for ln in entry.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not content_lines:
        return None
    first = content_lines[0]
    if first.startswith(("http://", "https://")) and len(content_lines) == 1 and " " not in first:
        return first
    return None


_PLACEHOLDER_GEO = frozenset({"", "fill_me", "pause_for_human"})


def _load_optional_geo_profile(profile_path: Optional[Path | str] = None) -> tuple[str, list[str]]:
    """Best-effort loader returning (residence_country, authorized_countries) from profile.yaml."""
    resolved = Path(profile_path) if profile_path is not None else config_loader.get_default_profile_path()
    if not resolved.exists():
        return "", []
    try:
        prof = config_loader.load_profile(resolved)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        logger.debug("Optional geo profile load skipped: %s", exc)
        return "", []

    personal = prof.get("personal") or {}
    country = str(personal.get("country") or "").strip() if isinstance(personal, dict) else ""
    if country.lower() in _PLACEHOLDER_GEO:
        country = ""

    work_auth = prof.get("work_authorization") or {}
    auth_raw = work_auth.get("authorized_countries") or [] if isinstance(work_auth, dict) else []
    auth_countries = [
        str(c).strip()
        for c in auth_raw
        if isinstance(c, str) and str(c).strip().lower() not in _PLACEHOLDER_GEO
    ]
    return country, auth_countries


def write_filter_context(
    queue_dir: Path,
    profile_name: str,
    profile: dict,
    *,
    profile_path: Optional[Path | str] = None,
) -> Path:
    """Writes compact filter_context.txt into queue/ for the sandboxed tailoring agent."""
    queue_dir.mkdir(parents=True, exist_ok=True)
    summary = re.sub(r"\s+", " ", profile["target_role_summary"]).strip()
    notes = re.sub(r"\s+", " ", profile.get("custom_llm_notes") or "").strip()
    min_score = profile["min_llm_fit_score"]

    lines = [
        f"ACTIVE_PROFILE: {profile_name}",
        f"MIN_LLM_FIT_SCORE: {min_score}",
        f"TARGET_ROLE_SUMMARY: {summary}",
        f"CUSTOM_LLM_NOTES: {notes}",
    ]

    allowed_locs = [str(x).strip() for x in (profile.get("allowed_locations") or []) if str(x).strip()]
    disallowed_locs = [str(x).strip() for x in (profile.get("disallowed_locations") or []) if str(x).strip()]
    residence_country, auth_countries = _load_optional_geo_profile(profile_path)

    if allowed_locs:
        lines.append(f"ALLOWED_LOCATIONS: {', '.join(allowed_locs)}")
    if disallowed_locs:
        lines.append(f"DISALLOWED_LOCATIONS: {', '.join(disallowed_locs)}")
    if residence_country:
        lines.append(f"RESIDENCE_COUNTRY: {residence_country}")
    if auth_countries:
        lines.append(f"AUTHORIZED_COUNTRIES: {', '.join(auth_countries)}")

    content = "\n".join(lines) + "\n"
    out_path = queue_dir / "filter_context.txt"
    out_path.write_text(content, encoding="utf-8")
    return out_path


def _write_staged_queue_files(
    selected_jobs: Sequence[dict],
    *,
    queue_dir: Path | str,
    filters_path: Optional[Path | str] = None,
    profile_override: Optional[str] = None,
    filter_profile: Optional[str] = None,
    profile_path: Optional[Path | str] = None,
) -> int:
    """Rebuilds `queue_dir` with `filter_context.txt` and `job_<id>.txt` files for `selected_jobs`."""
    resolved_filters = Path(filters_path) if filters_path is not None else config_loader.get_default_filters_path()
    q_dir = Path(queue_dir)
    if q_dir.exists():
        shutil.rmtree(q_dir)
    q_dir.mkdir(parents=True, exist_ok=True)

    chosen_profile = filter_profile if filter_profile is not None else profile_override
    profile_name, profile = config_loader.get_active_filter_profile(
        resolved_filters,
        profile_override=chosen_profile,
    )
    write_filter_context(q_dir, profile_name, profile, profile_path=profile_path)

    for job in selected_jobs:
        job_db_id = job["id"]
        ats_type = job.get("ats_type") or "unknown"
        requires_login = 1 if job.get("requires_login") else 0
        location = (job.get("location") or "").strip()
        apply_url = (job.get("apply_url") or job.get("canonical_url") or "").strip()
        staged_text = (
            f"DB_ID: {job_db_id}\n"
            f"ATS_TYPE: {ats_type}\n"
            f"REQUIRES_LOGIN: {requires_login}\n"
            f"LOCATION: {location}\n"
            f"APPLY_URL: {apply_url}\n\n"
            f"{(job.get('raw_text') or '').strip()}\n"
        )
        out_file = q_dir / f"job_{job_db_id}.txt"
        out_file.write_text(staged_text, encoding="utf-8")

    return len(selected_jobs)


def stage_passed_jobs(
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    queue_dir: Path | str = DEFAULT_QUEUE_DIR,
    filters_path: Optional[Path | str] = None,
    profile_override: Optional[str] = None,
    filter_profile: Optional[str] = None,
    job_ids: Optional[Sequence[int]] = None,
    profile_path: Optional[Path | str] = None,
) -> int:
    """Rebuilds queue/ with PREFILTER_PASSED jobs (optionally filtered/ordered by job_ids) + filter_context.txt."""
    passed_jobs = db.fetch_jobs_by_status("PREFILTER_PASSED", db_path=db_path)
    if job_ids is not None:
        by_id = {int(job["id"]): job for job in passed_jobs}
        selected_jobs = []
        seen_ids: set[int] = set()
        for raw_id in job_ids:
            jid = int(raw_id)
            if jid in by_id and jid not in seen_ids:
                selected_jobs.append(by_id[jid])
                seen_ids.add(jid)
    else:
        selected_jobs = passed_jobs

    return _write_staged_queue_files(
        selected_jobs,
        queue_dir=queue_dir,
        filters_path=filters_path,
        profile_override=profile_override,
        filter_profile=filter_profile,
        profile_path=profile_path,
    )


def stage_jobs_by_ids(
    job_ids: Sequence[int],
    *,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    queue_dir: Path | str = DEFAULT_QUEUE_DIR,
    filters_path: Optional[Path | str] = None,
    profile_override: Optional[str] = None,
    filter_profile: Optional[str] = None,
    profile_path: Optional[Path | str] = None,
) -> int:
    """Rebuilds queue/ with the explicitly requested DB job IDs regardless of current status."""
    selected_jobs = []
    seen_ids: set[int] = set()
    for raw_id in job_ids:
        jid = int(raw_id)
        if jid in seen_ids:
            continue
        job = db.get_job(jid, db_path=db_path)
        if job is not None:
            selected_jobs.append(job)
            seen_ids.add(jid)

    return _write_staged_queue_files(
        selected_jobs,
        queue_dir=queue_dir,
        filters_path=filters_path,
        profile_override=profile_override,
        filter_profile=filter_profile,
        profile_path=profile_path,
    )


def _expand_job_entries(raw_content: str) -> list[str]:
    """Splits jobs.txt content by ===JOB=== and expands newline-only URL lists."""
    entries: list[str] = []
    for chunk in raw_content.split("===JOB==="):
        cleaned_chunk = _strip_comment_lines(chunk)
        if (
            not cleaned_chunk
            or cleaned_chunk == "Paste job descriptions or URLs here, separated by ===JOB==="
        ):
            continue
        lines = [ln.strip() for ln in cleaned_chunk.splitlines() if ln.strip()]
        if len(lines) > 1 and all(
            ln.startswith(("http://", "https://")) and " " not in ln for ln in lines
        ):
            entries.extend(lines)
        else:
            entries.append(cleaned_chunk)
    return entries


def run_prep_queue(
    *,
    jobs_file: Optional[Path | str] = None,
    db_path: Path | str = db.DEFAULT_DB_PATH,
    queue_dir: Path | str = DEFAULT_QUEUE_DIR,
    filters_path: Optional[Path | str] = None,
    csv_path: Path | str = db.DEFAULT_CSV_PATH,
    profile_override: Optional[str] = None,
    profile_path: Optional[Path | str] = None,
    resume_bank_dir: Optional[Path | str] = None,
) -> dict[str, int]:
    """
    End-to-end intake pipeline:
    user_data/jobs.txt -> curl_cffi / text clean -> SQLite DISCOVERED -> prefilter -> queue/ + CSV.
    """
    j_file = Path(jobs_file) if jobs_file is not None else config_loader.get_default_jobs_file()
    resolved_filters = Path(filters_path) if filters_path is not None else config_loader.get_default_filters_path()
    if not j_file.exists():
        j_file.parent.mkdir(parents=True, exist_ok=True)
        j_file.write_text(
            "Paste job descriptions or URLs here, separated by ===JOB===\n",
            encoding="utf-8",
        )
        print(f"Created template {j_file}. Paste your jobs there and re-run.")
        return {"inserted": 0, "duplicates": 0, "fetch_failed": 0, "staged": 0}

    # Fail fast on malformed filter config before scraping
    config_loader.get_active_filter_profile(resolved_filters, profile_override=profile_override)
    db.init_db(db_path)

    raw_content = j_file.read_text(encoding="utf-8")
    raw_entries = _expand_job_entries(raw_content)

    inserted = 0
    duplicates = 0
    fetch_failed = 0

    for idx, entry in enumerate(raw_entries, start=1):
        entry_url = _extract_entry_url(entry)
        if entry_url:
            prelim_key = ats_classifier.normalize_url(entry_url)
            if db.get_job_by_dedupe_key(prelim_key, db_path=db_path):
                print(f"[{idx}/{len(raw_entries)}] Duplicate input URL skipped: {entry_url}")
                duplicates += 1
                continue

            print(f"[{idx}/{len(raw_entries)}] Fetching job URL: {entry_url} ...")
            posting = _fetch_ats_posting(entry_url)
            if posting is not None:
                canonical_url = posting.get("canonical_url") or prelim_key
                formatted_text = (posting.get("raw_text") or "")[:MAX_CHARS_PER_JOB]
                ats_type, requires_login = ats_classifier.classify_ats(canonical_url)
                _, is_new = db.upsert_job(
                    raw_text=formatted_text,
                    canonical_url=canonical_url,
                    ats_type=ats_type,
                    requires_login=requires_login,
                    company=posting.get("company") or None,
                    role=posting.get("role") or None,
                    job_id=posting.get("job_id") or None,
                    location=posting.get("location") or None,
                    source="jobs_txt",
                    status="DISCOVERED",
                    db_path=db_path,
                )
            else:
                fetched = fetch_clean_url(entry_url)
                if not fetched:
                    fetch_failed += 1
                    continue

                canonical_url, formatted_text = fetched
                ats_type, requires_login = ats_classifier.classify_ats(canonical_url)
                _, is_new = db.upsert_job(
                    raw_text=formatted_text,
                    canonical_url=canonical_url,
                    ats_type=ats_type,
                    requires_login=requires_login,
                    source="jobs_txt",
                    status="DISCOVERED",
                    db_path=db_path,
                )
            if is_new:
                inserted += 1
            else:
                duplicates += 1
        else:
            clean_pasted = re.sub(r"\n{3,}", "\n\n", entry).strip()[:MAX_CHARS_PER_JOB]
            if not clean_pasted:
                continue
            print(f"[{idx}/{len(raw_entries)}] Ingesting pasted job description...")
            _, is_new = db.upsert_job(
                raw_text=clean_pasted,
                canonical_url=None,
                ats_type="unknown",
                source="jobs_txt",
                status="DISCOVERED",
                db_path=db_path,
            )
            if is_new:
                inserted += 1
            else:
                duplicates += 1

    pf_stats = prefilter.run_prefilter(
        db_path=db_path,
        filters_path=resolved_filters,
        profile_override=profile_override,
        recheck=False,
        resume_bank_dir=resume_bank_dir,
        profile_path=profile_path,
    )
    staged_count = stage_passed_jobs(
        db_path=db_path,
        queue_dir=queue_dir,
        filters_path=resolved_filters,
        profile_override=profile_override,
        profile_path=profile_path,
    )
    db.export_summary_csv(csv_path=csv_path, db_path=db_path)

    print(
        f"\nDone! Inserted: {inserted} | Duplicates skipped: {duplicates} | "
        f"Fetch rejected: {fetch_failed} | Rule rejected: {pf_stats['rejected']} | "
        f"Staged in '{Path(queue_dir)}': {staged_count}"
    )
    return {
        "inserted": inserted,
        "duplicates": duplicates,
        "fetch_failed": fetch_failed,
        "passed": int(pf_stats.get("passed", 0)),
        "rejected": int(pf_stats.get("rejected", 0)),
        "staged": staged_count,
    }


def main(argv: Optional[Iterable[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Job Intake, Prefilter & Queue Preprocessor")
    parser.add_argument(
        "--jobs-file",
        default=str(config_loader.get_default_jobs_file()),
        help="Path to jobs.txt (default: user_data/jobs.txt)",
    )
    parser.add_argument("--db-path", default=str(db.DEFAULT_DB_PATH), help="Path to SQLite jobs.db")
    parser.add_argument("--queue-dir", default=str(DEFAULT_QUEUE_DIR), help="Path to queue/ folder")
    parser.add_argument(
        "--filters-path",
        default=str(config_loader.get_default_filters_path()),
        help="Path to filters.yaml (default: user_data/config/filters.yaml)",
    )
    parser.add_argument("--profile", default=None, help="Override active_profile in filters.yaml")

    args = parser.parse_args(list(argv) if argv is not None else None)
    run_prep_queue(
        jobs_file=args.jobs_file,
        db_path=args.db_path,
        queue_dir=args.queue_dir,
        filters_path=args.filters_path,
        profile_override=args.profile,
    )


if __name__ == "__main__":
    main()