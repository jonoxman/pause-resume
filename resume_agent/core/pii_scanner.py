"""Staged-diff and tracked-file PII scanner for repository hygiene."""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import yaml

from resume_agent import PROJECT_ROOT
from resume_agent.core.config_loader import USER_DATA_ENV_VAR, resolve_project_path

logger = logging.getLogger(__name__)

USER_PROFILE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\]Users[/\\][A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)"
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
_PROFILE_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|linkedin\.com/in)/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_LATEX_HUGE_NAME_RE = re.compile(r"\\Huge[^}]*\{([^{}]+)\}")
_CITY_STATE_RE = re.compile(
    r"^[A-Za-z][A-Za-z .'-]{1,40},\s*[A-Za-z]{2,20}(?:,\s*[A-Za-z .'-]{2,30})?$"
)

_GENERIC_EXACT = {
    "jane doe",
    "john doe",
    "alex candidate",
    "test user",
    "fill_me",
    "pause_for_human",
    "username",
    "janedoe",
    "janecandidate",
    "example university",
    "example corp",
    "anytown",
    "90210",
}

_GENERIC_SUBSTRINGS = (
    "example.com",
    "fill_me",
    "pause_for_human",
    "jane doe",
    "john doe",
    "janedoe",
    "janecandidate",
    "github.com/username",
)


def _is_generic_value(value: str) -> bool:
    norm = value.strip().lower()
    if not norm or len(norm) < 4:
        return True
    if norm in _GENERIC_EXACT:
        return True
    if any(sub in norm for sub in _GENERIC_SUBSTRINGS):
        return True
    digits = re.sub(r"\D", "", norm)
    if digits and "555" in digits and len(digits) <= 11:
        return True
    return False


def _resolve_user_dir(project_root: Path, user_dir: Path | None) -> Path:
    if user_dir is not None:
        return Path(user_dir)
    override = os.environ.get(USER_DATA_ENV_VAR, "").strip()
    if override:
        return resolve_project_path(override, project_root)
    return project_root / "user_data"


def _add_token(tokens: set[str], raw: str | None, *, min_len: int = 4) -> None:
    if not raw or not isinstance(raw, str):
        return
    cleaned = raw.strip()
    if len(cleaned) < min_len or _is_generic_value(cleaned):
        return
    tokens.add(cleaned)


def _add_phone_tokens(tokens: set[str], raw: str | None) -> None:
    if not raw or not isinstance(raw, str):
        return
    cleaned = raw.strip()
    if _is_generic_value(cleaned):
        return
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7 or "555" in digits:
        return
    tokens.add(cleaned)
    tokens.add(digits)


def _add_link_tokens(tokens: set[str], raw: str | None) -> None:
    if not raw or not isinstance(raw, str):
        return
    cleaned = raw.strip().rstrip("/")
    if not cleaned or _is_generic_value(cleaned):
        return
    match = _PROFILE_URL_RE.search(cleaned)
    if match:
        tokens.add(cleaned)
        slug = match.group(1).strip().rstrip("/")
        if len(slug) >= 4 and not _is_generic_value(slug):
            tokens.add(slug)
    elif len(cleaned) >= 4 and "github.com" not in cleaned.lower() and "linkedin.com" not in cleaned.lower():
        tokens.add(cleaned)


def extract_personal_tokens(
    project_root: Path = PROJECT_ROOT,
    user_dir: Path | None = None,
) -> list[str]:
    """Extract non-placeholder personal identifiers from user_data/ if present."""
    resolved_user_dir = _resolve_user_dir(Path(project_root), user_dir)
    if not resolved_user_dir.is_dir():
        return []

    tokens: set[str] = set()

    profile_path = resolved_user_dir / "config" / "profile.yaml"
    if profile_path.is_file():
        try:
            data = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            logger.warning("Failed to load profile %s for PII scan: %s", profile_path, exc)
            data = {}
        if isinstance(data, dict):
            personal = data.get("personal") or {}
            if isinstance(personal, dict):
                _add_token(tokens, personal.get("full_name"), min_len=4)
                _add_token(tokens, personal.get("email"), min_len=5)
                _add_phone_tokens(tokens, personal.get("phone"))
                _add_token(tokens, personal.get("postal_code"), min_len=5)
            links = data.get("links") or {}
            if isinstance(links, dict):
                _add_link_tokens(tokens, links.get("github"))
                _add_link_tokens(tokens, links.get("linkedin"))

    bank_path = resolved_user_dir / "resume_bank" / "bank.yaml"
    if bank_path.is_file():
        try:
            bank_data = yaml.safe_load(bank_path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            logger.warning("Failed to load resume bank %s for PII scan: %s", bank_path, exc)
            bank_data = {}
        if isinstance(bank_data, dict):
            header = bank_data.get("header") or {}
            if isinstance(header, dict):
                _add_token(tokens, header.get("full_name"), min_len=4)
                contact_items = header.get("contact_items") or []
                if isinstance(contact_items, list):
                    for item in contact_items:
                        if not isinstance(item, str):
                            continue
                        for email_match in _EMAIL_RE.finditer(item):
                            _add_token(tokens, email_match.group(0), min_len=5)
                        for phone_match in _PHONE_RE.finditer(item):
                            _add_phone_tokens(tokens, phone_match.group(0))
                        if not _CITY_STATE_RE.match(item.strip()):
                            _add_token(tokens, item, min_len=5)
                links = header.get("links") or []
                if isinstance(links, list):
                    for link in links:
                        if isinstance(link, dict):
                            _add_link_tokens(tokens, link.get("url"))
                        elif isinstance(link, str):
                            _add_link_tokens(tokens, link)

    resume_path = resolved_user_dir / "base_resume.tex"
    if resume_path.is_file():
        tex_text = resume_path.read_text(encoding="utf-8", errors="replace")
        header_lines: list[str] = []
        in_doc = False
        for line in tex_text.splitlines():
            if r"\begin{document}" in line:
                in_doc = True
                continue
            if not in_doc:
                continue
            if line.strip().startswith((r"\header{", r"\section{", r"\section*{")):
                break
            header_lines.append(line)
            if len(header_lines) >= 20:
                break

        header_text = "\n".join(header_lines)
        for name_match in _LATEX_HUGE_NAME_RE.finditer(header_text):
            _add_token(tokens, name_match.group(1), min_len=4)
        for email_match in _EMAIL_RE.finditer(header_text):
            _add_token(tokens, email_match.group(0), min_len=5)
        for phone_match in _PHONE_RE.finditer(header_text):
            _add_phone_tokens(tokens, phone_match.group(0))
        for url_match in _PROFILE_URL_RE.finditer(header_text):
            _add_link_tokens(tokens, url_match.group(0))

    return sorted(tokens)


def _scan_text(text: str, label: str, personal_tokens: Iterable[str]) -> list[str]:
    violations: list[str] = []
    match = USER_PROFILE_PATH_RE.search(text)
    if match:
        violations.append(f"{label}: hardcoded user profile path {match.group(0)!r}")

    lowered = text.lower()
    for token in personal_tokens:
        if token.lower() in lowered:
            violations.append(f"{label}: leaked personal token {token!r}")
    return violations


_BLOCKED_PREFIXES = ("user_data/", "tmp_staging/", "_staging/", "migration_tmp/")


def _is_blocked_repo_path(rel: str) -> bool:
    norm = rel.replace("\\", "/").lstrip("./")
    return any(norm.startswith(prefix) for prefix in _BLOCKED_PREFIXES)


def scan_tracked_files(
    project_root: Path = PROJECT_ROOT,
    user_dir: Path | None = None,
) -> list[str]:
    """Scan all git-tracked files for user_data/ paths, OS profile paths, and personal tokens."""
    root = Path(project_root)
    tracked = subprocess.check_output(
        ["git", "ls-files"],
        cwd=str(root),
        text=True,
        encoding="utf-8",
    ).splitlines()

    personal_tokens = extract_personal_tokens(root, user_dir=user_dir)
    violations: list[str] = []

    for rel in tracked:
        if _is_blocked_repo_path(rel):
            violations.append(f"{rel}: personal/staging file must not be tracked")
            continue
        p = root / rel
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        violations.extend(_scan_text(text, rel, personal_tokens))

    return violations


def scan_staged_changes(
    project_root: Path = PROJECT_ROOT,
    user_dir: Path | None = None,
) -> list[str]:
    """Scan staged filenames and added diff lines for user_data/ paths and personal tokens."""
    root = Path(project_root)
    staged_files = subprocess.check_output(
        ["git", "diff", "--cached", "--name-only"],
        cwd=str(root),
        text=True,
        encoding="utf-8",
    ).splitlines()

    violations: list[str] = []
    for rel in staged_files:
        if _is_blocked_repo_path(rel):
            violations.append(f"{rel}: staging files under blocked personal/staging directory is prohibited")

    diff_text = subprocess.check_output(
        ["git", "diff", "--cached", "-U0"],
        cwd=str(root),
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    personal_tokens = extract_personal_tokens(root, user_dir=user_dir)
    current_file = "<staged>"
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
            continue
        if line.startswith(("+++ ", "--- ", "@@ ")):
            continue
        if line.startswith("+"):
            violations.extend(_scan_text(line[1:], f"{current_file} (staged)", personal_tokens))

    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan tracked or staged git content for PII.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tracked", action="store_true", help="Scan all git-tracked files.")
    mode.add_argument("--staged", action="store_true", help="Scan staged git diff and filenames.")
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--user-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    violations = (
        scan_tracked_files(args.project_root, user_dir=args.user_dir)
        if args.tracked
        else scan_staged_changes(args.project_root, user_dir=args.user_dir)
    )
    if violations:
        for item in violations:
            print(f"[PII-SCANNER] {item}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
