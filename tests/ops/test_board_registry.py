from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from resume_agent.core import config_loader, db


def test_ats_boards_migration_on_existing_db_is_idempotent(tmp_path: Path):
    db_file = tmp_path / "existing.db"
    jid, inserted = db.upsert_job(
        raw_text="ML Engineer at Acme",
        canonical_url="https://boards.greenhouse.io/acme/jobs/1",
        company="Acme",
        role="ML Engineer",
        ats_type="greenhouse",
        source="jobs_txt",
        db_path=db_file,
    )
    assert inserted is True

    # Re-running init_db is idempotent and preserves existing jobs rows
    db.init_db(db_file)
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(ats_boards)").fetchall()
        }
        assert {
            "id",
            "ats_type",
            "slug",
            "region",
            "company",
            "source",
            "enabled",
            "pinned",
            "consecutive_errors",
            "last_error",
            "last_polled_at",
            "last_match_at",
            "created_at",
            "updated_at",
        }.issubset(cols)

        indexes = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert "idx_ats_boards_enabled" in indexes
    finally:
        conn.close()

    existing_job = db.get_job(jid, db_path=db_file)
    assert existing_job is not None
    assert existing_job["company"] == "Acme"


def test_sync_manual_boards_upsert_and_unpin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "boards.db"
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T10:00:00+00:00")

    res1 = db.sync_manual_boards(
        [
            {"ats": "Greenhouse", "slug": " Anthropic ", "company": "Anthropic"},
            {"ats_type": "lever", "slug": "Waabi", "company": "Waabi", "region": " ", "enabled": False},
            {"ats": "lever", "slug": "Spotify", "company": "Spotify", "region": "EU"},
        ],
        db_path=db_file,
    )
    assert res1 == {"inserted": 3, "updated": 0, "unpinned": 0}

    anth = db.get_board_by_key("greenhouse", "anthropic", db_path=db_file)
    assert anth is not None
    assert anth["source"] == "manual"
    assert anth["pinned"] == 1
    assert anth["enabled"] == 1
    assert anth["region"] == "global"
    assert anth["ats"] == "greenhouse"

    waabi = db.get_board_by_key("lever", "waabi", db_path=db_file)
    assert waabi is not None
    assert waabi["enabled"] == 0
    assert waabi["pinned"] == 1

    spot = db.get_board_by_key("lever", "spotify", region="eu", db_path=db_file)
    assert spot is not None
    assert spot["region"] == "eu"

    # Update Anthropic, remove Waabi and Spotify from YAML -> unpinned, not deleted
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T11:00:00+00:00")
    res2 = db.sync_manual_boards(
        [
            {"ats": "greenhouse", "slug": "anthropic", "company": "Anthropic PBC", "enabled": True},
        ],
        db_path=db_file,
    )
    assert res2 == {"inserted": 0, "updated": 1, "unpinned": 2}

    anth2 = db.get_board_by_key("greenhouse", "anthropic", db_path=db_file)
    assert anth2["company"] == "Anthropic PBC"
    assert anth2["pinned"] == 1

    waabi2 = db.get_board_by_key("lever", "waabi", db_path=db_file)
    assert waabi2 is not None
    assert waabi2["pinned"] == 0
    assert waabi2["updated_at"] == "2026-11-25T11:00:00+00:00"

    # Third sync with empty list unpins Anthropic
    res3 = db.sync_manual_boards([], db_path=db_file)
    assert res3 == {"inserted": 0, "updated": 0, "unpinned": 1}
    assert db.get_board_by_key("greenhouse", "anthropic", db_path=db_file)["pinned"] == 0


def test_upsert_discovered_board_preserves_disabled_and_pinned_state(tmp_path: Path):
    db_file = tmp_path / "boards.db"

    # Manual pinned board (disabled in YAML)
    db.sync_manual_boards(
        [{"ats": "ashby", "slug": "cohere", "company": "Cohere", "enabled": False}],
        db_path=db_file,
    )
    manual_board = db.get_board_by_key("ashby", "cohere", db_path=db_file)
    assert manual_board is not None

    inserted, bid = db.upsert_discovered_board(
        "ASHBY",
        " Cohere ",
        "Cohere Inc.",
        "jobspy_harvest",
        region=None,  # type: ignore[arg-type]
        db_path=db_file,
    )
    assert inserted is False
    assert bid == manual_board["id"]

    after = db.get_board_by_key("ashby", "cohere", db_path=db_file)
    assert after["enabled"] == 0
    assert after["pinned"] == 1
    assert after["source"] == "manual"
    assert after["company"] == "Cohere"

    # New discovered board
    ins_new, new_id = db.upsert_discovered_board(
        "greenhouse",
        "scaleai",
        "Scale AI",
        "search_harvest",
        db_path=db_file,
    )
    assert ins_new is True
    assert new_id > 0

    # Disable it via errors and prune, then verify re-discovery never re-enables it
    db.record_board_poll_result(new_id, ok=False, error_msg="HTTP 404", db_path=db_file)
    db.record_board_poll_result(new_id, ok=False, error_msg="HTTP 404", db_path=db_file)
    prune_res = db.prune_boards(max_consecutive_errors=2, db_path=db_file)
    assert prune_res["error_pruned"] == 1

    ins_again, again_id = db.upsert_discovered_board(
        "greenhouse",
        "scaleai",
        "Scale AI Updated",
        "jobspy_harvest",
        db_path=db_file,
    )
    assert ins_again is False
    assert again_id == new_id
    scale_row = db.get_board_by_key("greenhouse", "scaleai", db_path=db_file)
    assert scale_row["enabled"] == 0
    assert scale_row["source"] == "search_harvest"
    assert scale_row["company"] == "Scale AI"

    with pytest.raises(ValueError):
        db.upsert_discovered_board("icims", "foo", "Foo", "search_harvest", db_path=db_file)
    with pytest.raises(ValueError):
        db.upsert_discovered_board("greenhouse", "foo", "Foo", "unknown_src", db_path=db_file)
    with pytest.raises(ValueError):
        db.upsert_discovered_board("greenhouse", "foo", "Foo", "search_harvest", region="ap", db_path=db_file)


def test_list_active_boards_filters_and_blocked_lists(tmp_path: Path):
    db_file = tmp_path / "boards.db"
    db.sync_manual_boards(
        [
            {"ats": "greenhouse", "slug": "anthropic", "company": "Anthropic"},
            {"ats": "greenhouse", "slug": "disabledco", "company": "DisabledCo", "enabled": False},
            {"ats": "lever", "slug": "spotify", "company": "Spotify", "region": "eu"},
        ],
        db_path=db_file,
    )
    db.upsert_discovered_board("ashby", "modal", "Modal Labs, Inc.", "search_harvest", db_path=db_file)
    db.upsert_discovered_board("lever", "palantir", "Palantir", "jobspy_harvest", db_path=db_file)

    active = db.list_active_boards(db_path=db_file)
    assert [(b["ats"], b["slug"], b["region"]) for b in active] == [
        ("greenhouse", "anthropic", "global"),
        ("lever", "spotify", "eu"),
        ("ashby", "modal", "global"),
        ("lever", "palantir", "global"),
    ]

    # ats_filter & company_filter (by company or slug, case-insensitive)
    assert [b["slug"] for b in db.list_active_boards(ats_filter="LEVER", db_path=db_file)] == [
        "spotify",
        "palantir",
    ]
    assert [b["slug"] for b in db.list_active_boards(company_filter="MODAL", db_path=db_file)] == ["modal"]
    assert [b["slug"] for b in db.list_active_boards(company_filter="anthropic", db_path=db_file)] == [
        "anthropic"
    ]

    # blocked_boards (with and without region) & blocked_companies (exact & normalized)
    filtered = db.list_active_boards(
        blocked_boards=[
            {"ats": "LEVER", "slug": "Palantir"},
            {"ats_type": "lever", "slug": "spotify", "region": "EU"},
        ],
        blocked_companies=["Modal Labs"],
        db_path=db_file,
    )
    assert [b["slug"] for b in filtered] == ["anthropic"]


def test_poll_tracking_match_timestamp_and_pruning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "prune.db"

    now_dt = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
    old_dt = now_dt - timedelta(days=75)
    recent_dt = now_dt - timedelta(days=10)

    monkeypatch.setattr(db, "utc_now_iso", lambda: old_dt.isoformat())
    db.sync_manual_boards(
        [
            {"ats": "greenhouse", "slug": "pinned_old", "company": "PinnedOld"},
            {"ats": "greenhouse", "slug": "pinned_err", "company": "PinnedErr"},
        ],
        db_path=db_file,
    )
    _, stale_id = db.upsert_discovered_board("ashby", "stale_co", "StaleCo", "search_harvest", db_path=db_file)
    _, active_match_id = db.upsert_discovered_board(
        "lever", "matched_co", "MatchedCo", "jobspy_harvest", db_path=db_file
    )
    _, err_and_stale_id = db.upsert_discovered_board(
        "greenhouse", "dead_co", "DeadCo", "search_harvest", db_path=db_file
    )

    # Recent match protects matched_co even though created_at is 75 days old
    monkeypatch.setattr(db, "utc_now_iso", lambda: recent_dt.isoformat())
    assert db.mark_board_matched("lever", "matched_co", db_path=db_file) is True
    assert db.mark_board_matched("lever", "nonexistent", db_path=db_file) is False

    # Poll results: pinned_err gets 2 errors, dead_co gets 2 errors, matched_co recovers from 1 error
    monkeypatch.setattr(db, "utc_now_iso", lambda: now_dt.isoformat())
    pinned_err = db.get_board_by_key("greenhouse", "pinned_err", db_path=db_file)
    db.record_board_poll_result(pinned_err["id"], ok=False, error_msg="HTTP 404", db_path=db_file)
    db.record_board_poll_result(pinned_err["id"], ok=False, error_msg="HTTP 404", db_path=db_file)

    db.record_board_poll_result(err_and_stale_id, ok=False, error_msg="HTTP 410", db_path=db_file)
    db.record_board_poll_result(err_and_stale_id, ok=False, error_msg="HTTP 410", db_path=db_file)

    db.record_board_poll_result(active_match_id, ok=False, error_msg="Timeout", db_path=db_file)
    assert db.get_board_by_key("lever", "matched_co", db_path=db_file)["consecutive_errors"] == 1
    db.record_board_poll_result(active_match_id, ok=True, db_path=db_file)
    matched_after_ok = db.get_board_by_key("lever", "matched_co", db_path=db_file)
    assert matched_after_ok["consecutive_errors"] == 0
    assert matched_after_ok["last_error"] is None

    with pytest.raises(KeyError):
        db.record_board_poll_result(999999, ok=True, db_path=db_file)

    # Prune: dead_co error-pruned (1); pinned_err kept because pinned=1; stale_co stale-pruned (1); pinned_old & matched_co kept
    prune_res = db.prune_boards(max_consecutive_errors=2, max_stale_days=60, db_path=db_file)
    assert prune_res == {"error_pruned": 1, "stale_pruned": 1, "total_pruned": 2}

    assert db.get_board_by_key("greenhouse", "pinned_old", db_path=db_file)["enabled"] == 1
    assert db.get_board_by_key("greenhouse", "pinned_err", db_path=db_file)["enabled"] == 1
    assert db.get_board_by_key("ashby", "stale_co", db_path=db_file)["enabled"] == 0
    assert db.get_board_by_key("greenhouse", "dead_co", db_path=db_file)["enabled"] == 0
    assert db.get_board_by_key("lever", "matched_co", db_path=db_file)["enabled"] == 1
    assert len(db.fetch_all_boards(include_disabled=False, db_path=db_file)) == 3
    assert len(db.fetch_all_boards(include_disabled=True, db_path=db_file)) == 5


def test_user_disabled_preserved_across_sync_manual_boards(tmp_path: Path):
    db_file = tmp_path / "boards.db"
    db.sync_manual_boards(
        [{"ats": "greenhouse", "slug": "acme", "company": "Acme", "enabled": True}],
        db_path=db_file,
    )
    board = db.get_board_by_key("greenhouse", "acme", db_path=db_file)
    assert board["enabled"] == 1
    assert board["user_disabled"] == 0

    assert db.set_board_enabled(board["id"], False, db_path=db_file) is True
    board_after_off = db.get_board_by_key("greenhouse", "acme", db_path=db_file)
    assert board_after_off["enabled"] == 0
    assert board_after_off["user_disabled"] == 1

    # YAML still says enabled=True, but user_disabled=1 must win
    db.sync_manual_boards(
        [{"ats": "greenhouse", "slug": "acme", "company": "Acme", "enabled": True}],
        db_path=db_file,
    )
    board_after_sync = db.get_board_by_key("greenhouse", "acme", db_path=db_file)
    assert board_after_sync["enabled"] == 0
    assert board_after_sync["user_disabled"] == 1

    # Re-enabling via Dashboard resets user_disabled and errors
    assert db.set_board_enabled(board["id"], True, db_path=db_file) is True
    board_after_on = db.get_board_by_key("greenhouse", "acme", db_path=db_file)
    assert board_after_on["enabled"] == 1
    assert board_after_on["user_disabled"] == 0
    assert board_after_on["consecutive_errors"] == 0
    assert board_after_on["last_error"] is None


def test_location_dedup_ca_canada_and_exact_city_matching():
    assert db._locations_compatible("Toronto, ON, CA", "Toronto, Canada") is True
    assert db._locations_compatible("Toronto, ON, CA", "San Francisco, CA") is False
    assert db._locations_compatible("San Jose, CA", "San Francisco, CA") is False
    assert db._locations_compatible("San Jose", "San") is False
    assert db._locations_compatible("Toronto, ON", "Toronto, Ontario, Canada") is True


def test_cross_order_soft_dedupe_ats_after_jobspy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "soft_dedupe.db"
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T01:00:00+00:00")

    # 1. JobSpy discovers a DISCOVERED job first
    js_id, js_new = db.upsert_job(
        raw_text="Indeed snippet for ML Engineer",
        canonical_url="https://ca.indeed.com/viewjob?jk=abc123",
        company="Acme Inc.",
        role="Machine Learning Engineer",
        ats_type="custom",
        source="jobspy:canada_ml_ai",
        location="Toronto, ON",
        db_path=db_file,
    )
    assert js_new is True

    # ATS poll finds canonical Greenhouse job -> upgrades DISCOVERED row in-place
    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T03:00:00+00:00")
    ats_id, ats_new = db.upsert_job(
        raw_text="Full canonical Greenhouse JD with PyTorch",
        canonical_url="https://boards.greenhouse.io/acme/jobs/777",
        company="Acme",
        role="Machine Learning Engineer",
        job_id="777",
        ats_type="greenhouse",
        source="ats:greenhouse:acme",
        apply_url="https://boards.greenhouse.io/acme/jobs/777#app",
        location="Toronto, Ontario",
        workplace_type="hybrid",
        posted_at="2026-11-24T12:00:00+00:00",
        requires_login=False,
        db_path=db_file,
    )
    assert ats_new is False
    assert ats_id == js_id

    upgraded = db.get_job(js_id, db_path=db_file)
    assert upgraded["dedupe_key"] == "https://boards.greenhouse.io/acme/jobs/777"
    assert upgraded["canonical_url"] == "https://boards.greenhouse.io/acme/jobs/777"
    assert upgraded["ats_type"] == "greenhouse"
    assert upgraded["requires_login"] == 0
    assert upgraded["raw_text"] == "Full canonical Greenhouse JD with PyTorch"
    assert upgraded["job_id"] == "777"
    assert upgraded["apply_url"] == "https://boards.greenhouse.io/acme/jobs/777#app"
    assert upgraded["location"] == "Toronto, Ontario"
    assert upgraded["workplace_type"] == "hybrid"
    assert upgraded["posted_at"] == "2026-11-24T12:00:00+00:00"
    assert upgraded["last_seen_at"] == "2026-11-25T03:00:00+00:00"
    assert upgraded["updated_at"] == "2026-11-25T03:00:00+00:00"

    # 2. JobSpy row already TAILORED -> NEVER overwrite tailored state/raw_text, only backfill & last_seen_at
    tailored_id, _ = db.upsert_job(
        raw_text="Original LinkedIn JD",
        canonical_url="https://www.linkedin.com/jobs/view/999",
        company="Beta Corp",
        role="AI Engineer",
        ats_type="linkedin_external",
        source="jobspy:remote_ai",
        location=None,
        apply_url=None,
        requires_login=True,
        db_path=db_file,
    )
    db.update_tailoring_result(
        tailored_id,
        status="TAILORED",
        fit_score=9,
        fit_reason="Strong match",
        tailored_tex_path="tailored_resumes/Beta_AI.tex",
        tailored_pdf_path="tailored_resumes/Beta_AI.pdf",
        db_path=db_file,
    )

    monkeypatch.setattr(db, "utc_now_iso", lambda: "2026-11-25T05:00:00+00:00")
    ats_t_id, ats_t_new = db.upsert_job(
        raw_text="Different ATS JD that must not overwrite TAILORED",
        canonical_url="https://jobs.lever.co/beta/111",
        company="Beta",
        role="AI Engineer",
        job_id="111",
        ats_type="lever",
        source="ats:lever:beta",
        apply_url="https://jobs.lever.co/beta/111/apply",
        location="Remote",
        db_path=db_file,
    )
    assert ats_t_new is False
    assert ats_t_id == tailored_id

    preserved = db.get_job(tailored_id, db_path=db_file)
    assert preserved["status"] == "TAILORED"
    assert preserved["fit_score"] == 9
    assert preserved["fit_reason"] == "Strong match"
    assert preserved["raw_text"] == "Original LinkedIn JD"
    assert preserved["tailored_tex_path"] == "tailored_resumes/Beta_AI.tex"
    assert preserved["tailored_pdf_path"] == "tailored_resumes/Beta_AI.pdf"
    assert preserved["last_seen_at"] == "2026-11-25T05:00:00+00:00"
    assert preserved["apply_url"] == "https://jobs.lever.co/beta/111/apply"
    assert preserved["location"] == "Remote"

    # 3. Two distinct openings on the same ATS board with same title/location must NOT false-merge
    op1_id, op1_new = db.upsert_job(
        raw_text="Opening 1 on Gamma board",
        canonical_url="https://jobs.ashbyhq.com/gamma/req-1",
        company="Gamma",
        role="Research Scientist",
        ats_type="ashby",
        source="ats:ashby:gamma",
        location="Toronto, ON",
        db_path=db_file,
    )
    op2_id, op2_new = db.upsert_job(
        raw_text="Opening 2 on Gamma board",
        canonical_url="https://jobs.ashbyhq.com/gamma/req-2",
        company="Gamma",
        role="Research Scientist",
        ats_type="ashby",
        source="ats:ashby:gamma",
        location="Toronto, ON",
        db_path=db_file,
    )
    assert op1_new is True
    assert op2_new is True
    assert op1_id != op2_id


def test_cli_boards_and_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_file = tmp_path / "cli_boards.db"
    db.sync_manual_boards(
        [{"ats": "greenhouse", "slug": "anthropic", "company": "Anthropic"}],
        db_path=db_file,
    )
    _, bad_id = db.upsert_discovered_board("lever", "deadco", "DeadCo", "search_harvest", db_path=db_file)
    db.record_board_poll_result(bad_id, ok=False, error_msg="HTTP 404 Not Found", db_path=db_file)
    db.record_board_poll_result(bad_id, ok=False, error_msg="HTTP 404 Not Found", db_path=db_file)
    db.prune_boards(max_consecutive_errors=2, db_path=db_file)

    db.main(["--db-path", str(db_file), "status"])
    status_out = capsys.readouterr().out
    assert "ATS boards: 1 active, 1 disabled (1 pinned)" in status_out
    assert "ats_poller" not in status_out

    db.main(["--db-path", str(db_file), "boards"])
    boards_out = capsys.readouterr().out
    assert "greenhouse=1" in boards_out
    assert "lever=1" in boards_out
    assert "manual=1" in boards_out
    assert "search_harvest=1" in boards_out
    assert "anthropic" in boards_out
    assert "deadco" in boards_out

    db.main(["--db-path", str(db_file), "boards", "--disabled"])
    disabled_out = capsys.readouterr().out
    assert "deadco" in disabled_out
    assert "HTTP 404 Not Found" in disabled_out
    assert "anthropic" not in disabled_out


def test_manual_board_pinned_validation_and_db_sync(tmp_path: Path):
    # YAML validation: pinned defaults to True when omitted, accepts bool, rejects non-bool
    default_board = config_loader._validate_ats_board(
        {"company": "Acme", "ats": "greenhouse", "slug": "acme"},
        "sources.ats_boards[0]",
    )
    assert default_board["pinned"] is True

    unpinned_board = config_loader._validate_ats_board(
        {"company": "Beta", "ats": "lever", "slug": "beta", "pinned": False},
        "sources.ats_boards[1]",
    )
    assert unpinned_board["pinned"] is False

    for bad_val in ("yes", 1, None):
        with pytest.raises(config_loader.ConfigValidationError):
            config_loader._validate_ats_board(
                {"company": "Bad", "ats": "greenhouse", "slug": "bad", "pinned": bad_val},
                "sources.ats_boards[2]",
            )

    # DB sync and reconcile honor pinned=False vs pinned=True
    db_file = tmp_path / "pinned_boards.db"
    res = db.sync_manual_boards(
        [
            {"ats": "greenhouse", "slug": "acme", "company": "Acme", "pinned": True},
            {"ats": "lever", "slug": "beta", "company": "Beta", "pinned": False},
        ],
        db_path=db_file,
    )
    assert res == {"inserted": 2, "updated": 0, "unpinned": 0}
    assert db.get_board_by_key("greenhouse", "acme", db_path=db_file)["pinned"] == 1
    assert db.get_board_by_key("lever", "beta", db_path=db_file)["pinned"] == 0

    # Updating pinned=True -> False unpins it, and reconcile keeps unpinned YAML board
    res_rec = db.reconcile_manual_boards(
        [
            {"ats": "greenhouse", "slug": "acme", "company": "Acme", "pinned": False},
            {"ats": "lever", "slug": "beta", "company": "Beta", "pinned": False},
        ],
        db_path=db_file,
    )
    assert res_rec["updated"] == 2
    assert res_rec["deleted"] == 0
    assert db.get_board_by_key("greenhouse", "acme", db_path=db_file)["pinned"] == 0
    assert db.get_board_by_key("lever", "beta", db_path=db_file)["pinned"] == 0
