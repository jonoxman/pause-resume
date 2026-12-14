"""Dataclasses, constants, and validation error types for the resume bank."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from resume_agent.core import config_loader


ALLOWED_SECTIONS = ("experience", "education", "publications", "skills", "projects")
DEFAULT_PINNED_SECTIONS = ("experience", "education", "skills")
DEFAULT_TEMPLATE_PATH = config_loader.TEMPLATES_DIR / "resume_bank" / "template.tex"


class ResumeBankValidationError(config_loader.ConfigValidationError):
    """Raised when resume_bank YAML files or LaTeX strings fail validation."""


@dataclass(frozen=True)
class BulletItem:
    id: str
    text: str
    required: bool = False
    exclusive_group: Optional[str] = None
    skills: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExperienceEntry:
    id: str
    company: str
    title: str
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    dates: str = ""
    pinned: bool = False
    bullets: tuple[BulletItem, ...] = ()


@dataclass(frozen=True)
class CourseworkItem:
    id: str
    name: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class EducationEntry:
    id: str
    institution: str
    degree: str
    field: str = ""
    graduation_date: str = ""
    dates: str = ""
    location: str = ""
    pinned: bool = False
    notes: tuple[str, ...] = ()
    coursework: tuple[CourseworkItem, ...] = ()


@dataclass(frozen=True)
class ProjectEntry:
    id: str
    name: str
    url: Optional[str] = None
    dates: Optional[str] = None
    pinned: bool = False
    tags: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    bullets: tuple[BulletItem, ...] = ()


@dataclass(frozen=True)
class PublicationItem:
    id: str
    title: str
    authors: str
    venue: str
    url: str = ""
    format: str = ""
    notes: str = ""
    tags: tuple[str, ...] = ()
    pinned: bool = False


@dataclass(frozen=True)
class SkillCategory:
    id: str
    label: str


@dataclass(frozen=True)
class SkillItem:
    id: str
    name: str
    category: str
    tier: int = 2
    always_include: bool = False
    generic_fill: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillsRules:
    max_tier3_total: int = 2
    prefer_substantiated: bool = True


@dataclass(frozen=True)
class SelectionLimits:
    max_experience_entries: int = 3
    max_bullets_per_experience: int = 4
    max_projects: int = 2
    max_bullets_per_project: int = 3
    max_publications: int = 3
    max_skills_per_category: int = 10
    min_page_fill_ratio: float = 0.9


def get_default_header_settings() -> dict[str, Any]:
    """Returns default non-personal header settings (pinned_sections, selection_limits, section_order)."""
    limits = SelectionLimits()
    return {
        "pinned_sections": list(DEFAULT_PINNED_SECTIONS),
        "section_order": list(ALLOWED_SECTIONS),
        "selection_limits": {
            "max_experience_entries": limits.max_experience_entries,
            "max_bullets_per_experience": limits.max_bullets_per_experience,
            "max_projects": limits.max_projects,
            "max_bullets_per_project": limits.max_bullets_per_project,
            "max_publications": limits.max_publications,
            "max_skills_per_category": limits.max_skills_per_category,
            "min_page_fill_ratio": limits.min_page_fill_ratio,
        },
    }


@dataclass(frozen=True)
class HeaderLink:
    label: str
    url: str


@dataclass(frozen=True)
class ResumeHeader:
    full_name: str
    contact_items: tuple[str, ...] = ()
    links: tuple[HeaderLink, ...] = ()


@dataclass(frozen=True)
class ResumeBank:
    bank_dir: Path
    template_path: Path
    schema_version: int
    text_format: str
    header: ResumeHeader
    section_order: tuple[str, ...]
    section_titles: dict[str, str]
    selection_limits: SelectionLimits
    experiences: tuple[ExperienceEntry, ...]
    educations: tuple[EducationEntry, ...]
    skills_rules: SkillsRules
    skill_categories: tuple[SkillCategory, ...]
    skills: tuple[SkillItem, ...]
    projects: tuple[ProjectEntry, ...]
    publications: tuple[PublicationItem, ...] = ()
    pinned_sections: tuple[str, ...] = DEFAULT_PINNED_SECTIONS

    def experience_by_id(self) -> dict[str, ExperienceEntry]:
        return {e.id: e for e in self.experiences}

    def education_by_id(self) -> dict[str, EducationEntry]:
        return {e.id: e for e in self.educations}

    def project_by_id(self) -> dict[str, ProjectEntry]:
        return {p.id: p for p in self.projects}

    def publication_by_id(self) -> dict[str, PublicationItem]:
        return {p.id: p for p in self.publications}

    def skill_by_id(self) -> dict[str, SkillItem]:
        return {s.id: s for s in self.skills}


@dataclass
class ResolvedSelection:
    """Validated, constraint-enforced selection ready for deterministic rendering & fitting."""

    experience_ids: list[str]
    education_ids: list[str]
    project_ids: list[str]
    selected_bullets: dict[str, list[str]]
    selected_coursework: dict[str, list[str]]
    selected_skills_by_cat: dict[str, list[str]]
    publication_ids: list[str] = field(default_factory=list)
    rejected_ids: list[str] = field(default_factory=list)
    optional_bullet_priority: list[tuple[str, str, str]] = field(default_factory=list)
    backup_bullets: list[tuple[str, str, str]] = field(default_factory=list)
    backup_generic_skills: list[str] = field(default_factory=list)
    optional_project_priority: list[str] = field(default_factory=list)
    optional_publication_priority: list[str] = field(default_factory=list)
    optional_coursework_priority: list[tuple[str, str]] = field(default_factory=list)
    optional_skill_priority: list[str] = field(default_factory=list)

    def copy(self) -> ResolvedSelection:
        return copy.deepcopy(self)
