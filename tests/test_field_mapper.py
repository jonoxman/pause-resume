"""Unit tests for apply_engine.field_mapper and safety guardrails."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from resume_agent.apply import FieldDecision, FieldSpec, map_field
from resume_agent.apply.browser import _best_match_index
from resume_agent.apply.field_mapper import match_option_index


def _sample_profile() -> dict:
    """Self-contained synthetic profile modeled on config/profile.example.yaml."""
    return {
        "personal": {
            "full_name": "Jane Doe",
            "email": "jane.doe@example.com",
            "phone": "(555) 123-4567",
            "city": "Toronto",
            "province_state": "ON",
            "country": "Canada",
            "postal_code": "90210",
        },
        "links": {
            "github": "https://github.com/janedoe",
            "linkedin": "https://linkedin.com/in/janedoe",
            "portfolio_url": "https://janedoe.dev",
        },
        "education": [
            {
                "institution": "Example University",
                "degree": "Master of Science",
                "field": "Computer Science",
                "graduation_date": "2026-05",
                "location": "Toronto, ON",
            }
        ],
        "work_authorization": {
            "authorized_countries": ["United States, United Kingdom"],
            "requires_sponsorship_by_country": {
                "Canada": False,
                "United States": True,
            },
            "willing_to_relocate": True,
            "preferred_work_modes": ["Hybrid", "Remote", "On-site"],
        },
        "preferences": {
            "target_salary_min": None,
            "earliest_start_date": "2026-05-01",
            "notice_period": "2 weeks",
        },
        "eeo_defaults": {
            "gender": "Decline to answer",
            "race_ethnicity": "Decline to answer",
            "veteran_status": "PAUSE_FOR_HUMAN",
            "disability_status": "Decline to answer",
        },
        "standard_answers": {
            "how_did_you_hear": "Online Job Board",
            "additional_information": "",
        },
        "never_auto_fill": [
            "clearance",
            "security clearance",
            "criminal",
            "background check",
            "visa",
            "sponsorship",
            "work permit",
            "legal",
            "citizenship",
            "sin",
            "ssn",
        ],
    }


class TestNeverAutoFillGuardrail:
    def test_word_boundary_blocks_sin_in_label_name_placeholder(self) -> None:
        profile = _sample_profile()
        for spec in (
            FieldSpec(label="SIN Number"),
            FieldSpec(label="Tax ID", name="user_sin"),
            FieldSpec(label="ID", placeholder="Enter SIN/SSN"),
            FieldSpec(label="Security Clearance Level"),
            FieldSpec(label="Do you require visa sponsorship?"),
        ):
            decision = map_field(spec, profile)
            assert isinstance(decision, FieldDecision)
            assert decision.action == "PAUSE_FOR_HUMAN"
            assert decision.value is None
            assert "never_auto_fill" in decision.reason

    def test_word_boundary_does_not_false_positive_on_substrings(self) -> None:
        profile = _sample_profile()
        biz = map_field(FieldSpec(label="Business Name"), profile)
        assert biz.action == "UNANSWERED_CUSTOM"

        using = map_field(FieldSpec(label="Describe a system built using Python"), profile)
        assert using.action == "UNANSWERED_CUSTOM"

        single = map_field(FieldSpec(label="Single favorite project?"), profile)
        assert single.action == "UNANSWERED_CUSTOM"

    def test_never_auto_fill_runs_even_before_input_type_skip_or_work_auth(self) -> None:
        profile = _sample_profile()
        spec = FieldSpec(label="Social Insurance Number (SIN)", name="sin", input_type="text")
        decision = map_field(spec, profile)
        assert decision.action == "PAUSE_FOR_HUMAN"

        sponsorship = FieldSpec(
            label="Will you require visa sponsorship in Canada?",
            options=["Yes", "No"],
        )
        assert map_field(sponsorship, profile).action == "PAUSE_FOR_HUMAN"


class TestInputTypeAndSentinels:
    @pytest.mark.parametrize("input_type", ["submit", "button", "reset", "image", "hidden", "file"])
    def test_skips_non_applicable_input_types(self, input_type: str) -> None:
        profile = _sample_profile()
        decision = map_field(FieldSpec(label="Resume", input_type=input_type), profile)
        assert decision.action == "SKIP"
        assert decision.value is None

    @pytest.mark.parametrize("sentinel", ["FILL_ME", "PAUSE_FOR_HUMAN", " fill_me ", " pause_for_human "])
    def test_strict_sentinel_refusal_on_profile_values(self, sentinel: str) -> None:
        profile = _sample_profile()
        profile["personal"]["postal_code"] = sentinel
        profile["links"]["linkedin"] = sentinel
        profile["standard_answers"]["how_did_you_hear"] = sentinel

        for label in ("Postal Code", "LinkedIn Profile", "How did you hear about us?"):
            decision = map_field(FieldSpec(label=label, required=False), profile)
            assert decision.action == "PAUSE_FOR_HUMAN"
            assert decision.value is None

    def test_sentinel_refusal_on_reusable_lookup(self) -> None:
        profile = _sample_profile()
        for sentinel in ("FILL_ME", "PAUSE_FOR_HUMAN"):
            decision = map_field(
                FieldSpec(label="Tell us about your favorite bug"),
                profile,
                reusable_answer_lookup=lambda _q, s=sentinel: s,
            )
            assert decision.action == "PAUSE_FOR_HUMAN"
            assert decision.value is None

    def test_empty_optional_mapped_field_skips_and_required_is_unanswered(self) -> None:
        profile = _sample_profile()
        profile["links"]["portfolio_url"] = "   "

        opt_decision = map_field(FieldSpec(label="Portfolio URL", required=False), profile)
        assert opt_decision.action == "SKIP"
        assert opt_decision.value is None

        req_decision = map_field(FieldSpec(label="Portfolio URL", required=True), profile)
        assert req_decision.action == "UNANSWERED_CUSTOM"
        assert req_decision.value is None

        add_opt = map_field(FieldSpec(label="Additional Information", required=False), profile)
        assert add_opt.action == "SKIP"

        add_req = map_field(FieldSpec(label="Additional Information", required=True), profile)
        assert add_req.action == "UNANSWERED_CUSTOM"


class TestPersonalLinksAndEducation:
    def test_personal_fields_and_name_splitting(self) -> None:
        profile = _sample_profile()
        assert map_field(FieldSpec(label="First Name"), profile).value == "Jane"
        assert map_field(FieldSpec(label="Last Name"), profile).value == "Doe"
        assert map_field(FieldSpec(label="Full Name"), profile).value == "Jane Doe"
        assert map_field(FieldSpec(label="Email Address"), profile).value == "jane.doe@example.com"
        assert map_field(FieldSpec(label="Phone Number"), profile).value == "(555) 123-4567"
        assert map_field(FieldSpec(label="City"), profile).value == "Toronto"
        assert map_field(FieldSpec(label="Location"), profile).value == "Toronto, ON"
        assert map_field(FieldSpec(label="Province / State"), profile).value == "ON"
        assert map_field(FieldSpec(label="Country"), profile).value == "Canada"
        assert map_field(FieldSpec(label="Postal Code"), profile).value == "90210"

    def test_location_and_province_options_resolution(self) -> None:
        profile = _sample_profile()
        prov = map_field(
            FieldSpec(label="Province", options=["Select...", "British Columbia", "Ontario", "Quebec"]),
            profile,
        )
        assert prov.action == "FILL"
        assert prov.value == "Ontario"

    def test_camel_case_name_attribute_matching(self) -> None:
        profile = _sample_profile()
        assert map_field(FieldSpec(name="firstName"), profile).value == "Jane"
        assert map_field(FieldSpec(name="lastName"), profile).value == "Doe"

    def test_links_mapping(self) -> None:
        profile = _sample_profile()
        assert map_field(FieldSpec(label="GitHub URL"), profile).value == "https://github.com/janedoe"
        assert map_field(FieldSpec(label="LinkedIn"), profile).value == "https://linkedin.com/in/janedoe"
        assert map_field(FieldSpec(label="Website"), profile).value == "https://janedoe.dev"

        legacy = _sample_profile()
        legacy["links"] = {"github": "g", "linkedin": "l", "portfolio": "https://legacy.dev"}
        assert map_field(FieldSpec(label="Portfolio"), legacy).value == "https://legacy.dev"

    def test_education_mapping_and_graduation_date_options(self) -> None:
        profile = _sample_profile()
        assert map_field(FieldSpec(label="School / University"), profile).value == "Example University"
        assert map_field(FieldSpec(label="Degree"), profile).value == "Master of Science"
        assert (
            map_field(
                FieldSpec(label="Degree", options=["Bachelor's", "Master's", "PhD"]),
                profile,
            ).value
            == "Master's"
        )
        assert map_field(FieldSpec(label="Discipline / Major"), profile).value == "Computer Science"
        assert map_field(FieldSpec(label="Graduation Year"), profile).value == "2026"
        assert map_field(FieldSpec(label="Graduation Date"), profile).value == "2026-05"
        assert (
            map_field(
                FieldSpec(label="Graduation Month", options=["January", "May", "September", "October"]),
                profile,
            ).value
            == "May"
        )
        assert (
            map_field(
                FieldSpec(label="Graduation Month", options=["04", "05", "09", "10"]),
                profile,
            ).value
            == "05"
        )


class TestWorkAuthorization:
    def _auth_profile_without_blocking_terms(self) -> dict:
        profile = _sample_profile()
        profile["never_auto_fill"] = ["clearance", "sin", "ssn", "criminal"]
        return profile

    def test_comma_joined_authorized_countries_and_highlight(self) -> None:
        profile = self._auth_profile_without_blocking_terms()

        us = map_field(
            FieldSpec(label="Are you authorized to work in the United States?", options=["Yes", "No"]),
            profile,
        )
        assert us.action == "FILL"
        assert us.value == "Yes"
        assert us.highlight_for_review is True

        uk = map_field(
            FieldSpec(label="Are you authorized to work in the United Kingdom?", options=["Yes", "No"]),
            profile,
        )
        assert uk.action == "FILL"
        assert uk.value == "Yes"
        assert uk.highlight_for_review is True

        ca = map_field(
            FieldSpec(label="Are you authorized to work in Canada?", options=["Yes", "No"]),
            profile,
        )
        assert ca.action == "FILL"
        assert ca.value == "No"
        assert ca.highlight_for_review is True

    def test_label_country_overrides_job_location_and_fallback_works(self) -> None:
        profile = self._auth_profile_without_blocking_terms()

        # Fallback to job_location when label omits country
        fallback = map_field(
            FieldSpec(label="Are you legally authorized to work?", options=["Yes", "No"]),
            profile,
            job_location="London, United Kingdom",
        )
        assert fallback.action == "FILL"
        assert fallback.value == "Yes"
        assert fallback.highlight_for_review is True

        # Label mentions US -> overrides Canada job_location
        override = map_field(
            FieldSpec(label="Do you require sponsorship in the U.S.?", options=["Yes", "No"]),
            profile,
            job_location="Toronto, ON, Canada",
        )
        assert override.action == "FILL"
        assert override.value == "Yes"
        assert override.highlight_for_review is True

    def test_ambiguous_or_absent_country_pauses_for_human(self) -> None:
        profile = self._auth_profile_without_blocking_terms()

        no_country = map_field(
            FieldSpec(label="Are you authorized to work?", options=["Yes", "No"]),
            profile,
            job_location="Remote",
        )
        assert no_country.action == "PAUSE_FOR_HUMAN"

        ambiguous_loc = map_field(
            FieldSpec(label="Are you authorized to work?", options=["Yes", "No"]),
            profile,
            job_location="Remote (Canada / United States)",
        )
        assert ambiguous_loc.action == "PAUSE_FOR_HUMAN"

        absent_sponsorship_country = map_field(
            FieldSpec(label="Do you require sponsorship in Germany?", options=["Yes", "No"]),
            profile,
        )
        assert absent_sponsorship_country.action == "PAUSE_FOR_HUMAN"

    def test_relocate_and_preferred_work_modes_highlighted(self) -> None:
        profile = self._auth_profile_without_blocking_terms()

        reloc = map_field(
            FieldSpec(label="Are you willing to relocate?", options=["Yes", "No"]),
            profile,
        )
        assert reloc.action == "FILL"
        assert reloc.value == "Yes"
        assert reloc.highlight_for_review is True

        mode = map_field(
            FieldSpec(label="Preferred Work Mode", options=["On-site", "Hybrid", "Remote"]),
            profile,
        )
        assert mode.action == "FILL"
        assert mode.value == "Hybrid"
        assert mode.highlight_for_review is True


class TestEEOAndReusableAnswers:
    @pytest.mark.parametrize(
        "option_label",
        [
            "Prefer not to say",
            "I don't wish to answer",
            "I do not wish to answer",
            "Decline to self-identify",
            "I do not wish to disclose",
            "Prefer not to disclose",
            "Choose not to disclose",
        ],
    )
    def test_eeo_decline_synonym_matching(self, option_label: str) -> None:
        profile = _sample_profile()
        spec = FieldSpec(label="Gender", options=["Select...", "Female", "Male", option_label])
        decision = map_field(spec, profile)
        assert decision.action == "FILL"
        assert decision.value == option_label

    def test_eeo_veteran_sentinel_pauses_and_unmatched_option_returns_unanswered(self) -> None:
        profile = _sample_profile()
        vet = map_field(FieldSpec(label="Veteran Status", options=["Yes", "No"]), profile)
        assert vet.action == "PAUSE_FOR_HUMAN"

        unmatched = map_field(
            FieldSpec(label="Disability Status", options=["Yes", "No"]),
            profile,
        )
        assert unmatched.action == "UNANSWERED_CUSTOM"
        assert unmatched.value is None

    def test_male_does_not_falsely_match_female(self) -> None:
        profile = deepcopy(_sample_profile())
        profile["eeo_defaults"]["gender"] = "Male"
        decision = map_field(FieldSpec(label="Gender", options=["Female", "Non-binary"]), profile)
        assert decision.action == "UNANSWERED_CUSTOM"

    def test_standard_and_reusable_answer_lookup(self) -> None:
        profile = _sample_profile()
        heard = map_field(FieldSpec(label="How did you hear about this position?"), profile)
        assert heard.action == "FILL"
        assert heard.value == "Online Job Board"

        called_with: list[str] = []

        def lookup(label: str):
            called_with.append(label)
            if label == "Years of Python experience?":
                return "5 years"
            return None

        custom_hit = map_field(
            FieldSpec(label="Years of Python experience?"),
            profile,
            reusable_answer_lookup=lookup,
        )
        assert custom_hit.action == "FILL"
        assert custom_hit.value == "5 years"
        assert called_with == ["Years of Python experience?"]

        custom_miss = map_field(
            FieldSpec(label="Why do you want to join our team?"),
            profile,
            reusable_answer_lookup=lookup,
        )
        assert custom_miss.action == "UNANSWERED_CUSTOM"
        assert custom_miss.value is None
        assert custom_miss.highlight_for_review is False

    def test_reusable_answer_pool_tag_highlighting_and_unmatched_tuple(self) -> None:
        profile = _sample_profile()

        auto_hit = map_field(
            FieldSpec(label="Describe a Python system you built."),
            profile,
            reusable_answer_lookup=lambda _q: ("Built a distributed queue.", "Auto"),
        )
        assert auto_hit.action == "FILL"
        assert auto_hit.value == "Built a distributed queue."
        assert auto_hit.highlight_for_review is True
        assert "Auto" in auto_hit.reason

        human_hit = map_field(
            FieldSpec(label="Describe a Python system you built."),
            profile,
            reusable_answer_lookup=lambda _q: ("Verified human answer.", "Human"),
        )
        assert human_hit.action == "FILL"
        assert human_hit.value == "Verified human answer."
        assert human_hit.highlight_for_review is False

        unmatched = map_field(
            FieldSpec(label="Why this company?", required=True),
            profile,
            reusable_answer_lookup=lambda _q: (None, None),
        )
        assert unmatched.action == "UNANSWERED_CUSTOM"
        assert unmatched.value is None
        assert unmatched.highlight_for_review is False


class TestProfileExampleAndOptionMatching:
    def test_profile_example_unblocks_configured_work_auth_without_editing_never_auto_fill(self) -> None:
        template_path = (
            Path(__file__).resolve().parent.parent / "templates" / "config" / "profile.example.yaml"
        )
        profile = yaml.safe_load(template_path.read_text(encoding="utf-8"))

        # Unconfigured template defaults still pause for human
        unconfigured = map_field(
            FieldSpec(label="Are you legally authorized to work in Canada?", options=["Yes", "No"]),
            profile,
        )
        assert unconfigured.action == "PAUSE_FOR_HUMAN"

        # Configuring only work_authorization (without touching never_auto_fill) unblocks mapping
        profile["work_authorization"]["authorized_countries"] = ["Canada"]
        profile["work_authorization"]["requires_sponsorship_by_country"] = {
            "Canada": False,
            "United States": True,
        }

        auth_ca = map_field(
            FieldSpec(label="Are you legally authorized to work in Canada?", options=["Yes", "No"]),
            profile,
        )
        assert auth_ca.action == "FILL"
        assert auth_ca.value == "Yes"
        assert auth_ca.highlight_for_review is True

        spons_ca = map_field(
            FieldSpec(label="Will you require visa sponsorship in Canada?", options=["Yes", "No"]),
            profile,
        )
        assert spons_ca.action == "FILL"
        assert spons_ca.value == "No"
        assert spons_ca.highlight_for_review is True

        spons_us = map_field(
            FieldSpec(label="Do you require sponsorship in the United States?", options=["Yes", "No"]),
            profile,
        )
        assert spons_us.action == "FILL"
        assert spons_us.value == "Yes"
        assert spons_us.highlight_for_review is True

    @pytest.mark.parametrize(
        ("target", "labels", "expected"),
        [
            ("ON", ["Arizona", "Ontario"], 1),
            ("Male", ["Identify as Female", "Identify as Male"], 1),
            ("No", ["Prefer not to answer", "No, I do not"], 1),
            ("ON", ["Arizona", "Indiana", "Oregon"], None),
            ("No", ["Prefer not to answer", "Yes, I do"], None),
        ],
    )
    def test_best_match_index_and_match_option_index_prevent_substring_false_matches(
        self,
        target: str,
        labels: list[str],
        expected: int | None,
    ) -> None:
        assert _best_match_index(target, labels) == expected
        assert match_option_index(target, labels) == expected
