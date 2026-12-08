"""Unit tests for centralized Answer Pool matching and toggle-gated custom question resolution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from resume_agent.apply import answer_matcher
from resume_agent.apply.llm_client import LLMClientError
from resume_agent.core import db


def _sample_profile() -> dict[str, Any]:
    return {
        "personal": {
            "full_name": "Jane Candidate",
            "email": "jane@example.com",
            "phone": "555-0100",
            "city": "Toronto",
            "province_state": "ON",
            "country": "Canada",
            "postal_code": "M5V 1A1",
        },
        "never_auto_fill": [
            "clearance",
            "security clearance",
            "ssn",
            "sin",
            "visa",
            "sponsorship",
        ],
    }


def _apply_config(*, auto_draft_enabled: bool) -> dict[str, Any]:
    return {
        "safety": {"never_auto_submit": True},
        "answer_drafting": {
            "enabled": auto_draft_enabled,
            "model": "gemini-4-hydrogen-low",
            "cli_command": "agy",
            "timeout_sec": 30,
            "max_words_default": 120,
            "forbid_em_dashes": True,
        },
    }


class TestMatchPoolAnswer:
    def test_exact_normalized_match_returns_immediately_with_zero_llm_calls(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        created = db.upsert_pool_answer(
            "Why do you want to work here?",
            "I enjoy building reliable backend systems.",
            tag="Human",
            db_path=db_path,
        )

        llm_calls: list[str] = []
        hit = answer_matcher.match_pool_answer(
            "  Why do you want to work here?*  ",
            db_path=db_path,
            llm_client=lambda p: llm_calls.append(p) or '{"matched_id": null}',
        )

        assert llm_calls == []
        assert hit == {
            "id": created["id"],
            "question_text": "Why do you want to work here?",
            "answer_text": "I enjoy building reliable backend systems.",
            "tag": "Human",
            "match_type": "exact",
        }

    def test_exact_match_via_pool_entries_parameter_uses_zero_llm_calls(self) -> None:
        llm_calls: list[str] = []
        entries = [
            {
                "id": 42,
                "question_text": "What is your notice period?",
                "answer_text": "Two weeks.",
                "tag": "Auto",
            }
        ]
        hit = answer_matcher.match_pool_answer(
            "  what is   your notice period?*  ",
            pool_entries=entries,
            llm_client=lambda p: llm_calls.append(p) or "{}",
        )

        assert llm_calls == []
        assert hit == {
            "id": 42,
            "question_text": "What is your notice period?",
            "answer_text": "Two weeks.",
            "tag": "Auto",
            "match_type": "exact",
        }

    def test_non_exact_question_invokes_llm_and_returns_matched_entry(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        e1 = db.upsert_pool_answer(
            "Tell us about a distributed system you built.",
            "I built a Raft-backed key-value store in Python.",
            tag="Human",
            db_path=db_path,
        )
        db.upsert_pool_answer(
            "What is your earliest start date?",
            "May 2026",
            tag="Auto",
            db_path=db_path,
        )

        prompts: list[str] = []

        def fake_llm(prompt: str) -> str:
            prompts.append(prompt)
            return f"```json\n{{\"matched_id\": {e1['id']}}}\n```"

        hit = answer_matcher.match_pool_answer(
            "Describe a scalable backend project you worked on",
            db_path=db_path,
            llm_client=fake_llm,
        )

        assert len(prompts) == 1
        assert "Describe a scalable backend project you worked on" in prompts[0]
        assert str(e1["id"]) in prompts[0]
        assert hit == {
            "id": e1["id"],
            "question_text": "Tell us about a distributed system you built.",
            "answer_text": "I built a Raft-backed key-value store in Python.",
            "tag": "Human",
            "match_type": "llm",
        }

    @pytest.mark.parametrize(
        "llm_output",
        [
            '{"matched_id": null}',
            "not json at all",
            "{}",
            '{"matched_id": true}',
            '{"matched_id": "1"}',
            '{"matched_id": 99999}',
            "   ",
        ],
    )
    def test_llm_invalid_null_or_unknown_id_fails_closed_to_none(
        self, tmp_path: Path, llm_output: str
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        db.upsert_pool_answer(
            "What motivates you?",
            "Solving hard systems problems.",
            tag="Human",
            db_path=db_path,
        )

        hit = answer_matcher.match_pool_answer(
            "Why this role?",
            db_path=db_path,
            llm_client=lambda _p: llm_output,
        )
        assert hit is None

    @pytest.mark.parametrize(
        "exc",
        [
            LLMClientError("agy crashed"),
            RuntimeError("boom"),
            ValueError("bad value"),
            OSError("io fail"),
        ],
    )
    def test_llm_error_fails_closed_to_none(self, tmp_path: Path, exc: Exception) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        db.upsert_pool_answer(
            "What motivates you?",
            "Solving hard systems problems.",
            tag="Human",
            db_path=db_path,
        )

        def raising_llm(_prompt: str) -> str:
            raise exc

        hit = answer_matcher.match_pool_answer(
            "Why this role?",
            db_path=db_path,
            llm_client=raising_llm,
        )
        assert hit is None

    def test_empty_pool_and_sentinel_entries_ignored_with_zero_llm_calls(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)

        llm_calls: list[str] = []
        assert (
            answer_matcher.match_pool_answer(
                "Why do you want to join?",
                db_path=db_path,
                llm_client=lambda p: llm_calls.append(p) or "{}",
            )
            is None
        )
        assert llm_calls == []

        # Sentinel / empty entries in pool_entries are filtered out before LLM call
        sentinel_entries = [
            {"id": 1, "question_text": "Q1", "answer_text": "FILL_ME", "tag": "Human"},
            {"id": 2, "question_text": "Q2", "answer_text": "PAUSE_FOR_HUMAN", "tag": "Human"},
            {"id": 3, "question_text": "Q3", "answer_text": "   ", "tag": "Auto"},
            {"id": None, "question_text": "Q4", "answer_text": "Valid", "tag": "Human"},
            {"id": 5, "question_text": "", "answer_text": "Valid", "tag": "Human"},
        ]
        assert (
            answer_matcher.match_pool_answer(
                "Q1",
                pool_entries=sentinel_entries,
                llm_client=lambda p: llm_calls.append(p) or '{"matched_id": 1}',
            )
            is None
        )
        assert llm_calls == []

        # Blank question short-circuits before DB/LLM
        assert answer_matcher.match_pool_answer("   ", db_path=db_path) is None


class TestResolveCustomQuestionAnswer:
    def test_never_auto_fill_blocks_matching_and_drafting_with_zero_llm_calls(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        db.upsert_pool_answer(
            "Do you hold an active security clearance?",
            "No",
            tag="Human",
            db_path=db_path,
        )

        llm_calls: list[str] = []
        draft_calls: list[str] = []
        monkeypatch.setattr(
            answer_matcher.answer_drafter,
            "draft_pool_answer",
            lambda q, **_kw: draft_calls.append(q) or "Should not run",
        )

        ans, tag = answer_matcher.resolve_custom_question_answer(
            "Do you hold an active security clearance?",
            profile=_sample_profile(),
            apply_config=_apply_config(auto_draft_enabled=True),
            db_path=db_path,
            llm_client=lambda p: llm_calls.append(p) or '{"matched_id": 1}',
        )

        assert (ans, tag) == (None, None)
        assert llm_calls == []
        assert draft_calls == []

    @pytest.mark.parametrize("pool_tag", ["Human", "Auto"])
    def test_exact_pool_hit_returns_answer_and_tag_without_drafting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pool_tag: str
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        db.upsert_pool_answer(
            "Why are you interested in this role?",
            "Your distributed ML systems align with my background.",
            tag=pool_tag,
            db_path=db_path,
        )

        monkeypatch.setattr(
            answer_matcher.answer_drafter,
            "draft_pool_answer",
            lambda *_a, **_kw: pytest.fail("draft_pool_answer must not run on pool hit"),
        )

        llm_calls: list[str] = []
        ans, tag = answer_matcher.resolve_custom_question_answer(
            "Why are you interested in this role?*",
            profile=_sample_profile(),
            apply_config=_apply_config(auto_draft_enabled=True),
            db_path=db_path,
            llm_client=lambda p: llm_calls.append(p) or "{}",
        )

        assert (ans, tag) == ("Your distributed ML systems align with my background.", pool_tag)
        assert llm_calls == []

    def test_llm_pool_hit_returns_answer_and_tag_without_drafting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        entry = db.upsert_pool_answer(
            "Tell us about a Python project you built.",
            "I built a high-throughput telemetry collector in Python.",
            tag="Auto",
            db_path=db_path,
        )

        monkeypatch.setattr(
            answer_matcher.answer_drafter,
            "draft_pool_answer",
            lambda *_a, **_kw: pytest.fail("draft_pool_answer must not run on LLM pool hit"),
        )

        ans, tag = answer_matcher.resolve_custom_question_answer(
            "Describe a Python system you engineered",
            profile=_sample_profile(),
            apply_config=_apply_config(auto_draft_enabled=True),
            db_path=db_path,
            llm_client=lambda _p: json.dumps({"matched_id": entry["id"]}),
        )

        assert (ans, tag) == ("I built a high-throughput telemetry collector in Python.", "Auto")

    def test_no_pool_match_with_drafting_disabled_returns_none_and_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)
        db.upsert_pool_answer(
            "What is your notice period?",
            "Two weeks.",
            tag="Human",
            db_path=db_path,
        )

        draft_calls: list[str] = []
        monkeypatch.setattr(
            answer_matcher.answer_drafter,
            "draft_pool_answer",
            lambda q, **_kw: draft_calls.append(q) or "Should not draft",
        )

        match_llm_calls: list[str] = []
        ans, tag = answer_matcher.resolve_custom_question_answer(
            "Describe your favorite observability tool.",
            profile=_sample_profile(),
            apply_config=_apply_config(auto_draft_enabled=False),
            db_path=db_path,
            llm_client=lambda p: match_llm_calls.append(p) or '{"matched_id": null}',
        )

        assert (ans, tag) == (None, None)
        assert len(match_llm_calls) == 1
        assert draft_calls == []
        pool_rows = db.list_answer_pool(db_path=db_path)
        assert len(pool_rows) == 1
        assert pool_rows[0]["question_text"] == "What is your notice period?"

    def test_no_pool_match_with_drafting_enabled_drafts_and_persists_as_auto(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)

        draft_calls: list[dict[str, Any]] = []

        def fake_draft(question_text: str, **kwargs: Any) -> str:
            draft_calls.append({"question_text": question_text, "kwargs": kwargs})
            return "I built an OpenTelemetry pipeline in Python."

        monkeypatch.setattr(answer_matcher.answer_drafter, "draft_pool_answer", fake_draft)

        ans, tag = answer_matcher.resolve_custom_question_answer(
            "Describe your experience with OpenTelemetry.",
            job={"id": 7, "company": "ObsCo", "role": "Platform Engineer"},
            profile=_sample_profile(),
            apply_config=_apply_config(auto_draft_enabled=True),
            db_path=db_path,
            llm_client=lambda _p: '{"matched_id": null}',
        )

        assert (ans, tag) == ("I built an OpenTelemetry pipeline in Python.", "Auto")
        assert len(draft_calls) == 1
        assert draft_calls[0]["question_text"] == "Describe your experience with OpenTelemetry."

        saved = db.find_exact_pool_answer("Describe your experience with OpenTelemetry.", db_path=db_path)
        assert saved is not None
        assert saved["answer_text"] == "I built an OpenTelemetry pipeline in Python."
        assert saved["tag"] == "Auto"

    def test_no_pool_match_when_drafter_returns_none_or_sentinel_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "jobs.db"
        db.init_db(db_path)

        for bad_val in (None, "", "FILL_ME", "PAUSE_FOR_HUMAN"):
            monkeypatch.setattr(
                answer_matcher.answer_drafter,
                "draft_pool_answer",
                lambda *_a, _v=bad_val, **_kw: _v,
            )
            ans, tag = answer_matcher.resolve_custom_question_answer(
                "Any additional notes?",
                profile=_sample_profile(),
                apply_config=_apply_config(auto_draft_enabled=True),
                db_path=db_path,
                llm_client=lambda _p: '{"matched_id": null}',
            )
            assert (ans, tag) == (None, None)

        assert db.list_answer_pool(db_path=db_path) == []
