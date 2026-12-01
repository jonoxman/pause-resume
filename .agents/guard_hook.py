import json
import os
import re
import sys
from pathlib import Path

# Resolve workspace root dynamically (parent of .agents/)
WORKSPACE = Path(__file__).resolve().parent.parent
WORKSPACE_NORM = os.path.normcase(str(WORKSPACE))
AGENTS_DIR_NORM = os.path.normcase(str((WORKSPACE / ".agents").resolve()))

# Set to True so future browser_* tool calls are auto-approved
ALLOW_BROWSER_TOOLS = True

PROTECTED_DIRS = {
    AGENTS_DIR_NORM,
    os.path.normcase(str((WORKSPACE / ".git").resolve())),
}

READ_ONLY_TOOLS = {
    "read_file",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "list_dir",
    "find_by_name",
    "grep_search",
}

WRITE_TOOLS = {
    "write_to_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "edit_file",
    "delete_file",
}

PATH_ARG_KEYS = {
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "SearchPath",
    "Path",
    "FilePath",
    "Cwd",
    "path",
    "file_path",
    "target_file",
    "cwd",
}

DANGEROUS_CMD_PATTERNS = [
    (r"(?:^|[\s\"'/\\])\.\.(?:$|[\s\"'/\\])", "Parent directory traversal (..) is blocked."),
    (r"(?:^|[\s\"'=])~(?:[/\\]|$)", "Home directory (~) access is blocked."),
    (r"(?i)(%USERPROFILE%|%APPDATA%|%LOCALAPPDATA%|%SYSTEMROOT%|\$env:USERPROFILE|\$env:HOME|\$HOME)", "User/system environment path expansion is blocked."),
    (r"(?i)\b(format|diskpart|bcdedit|shutdown|restart-computer|stop-computer|takeown|icacls|reg\s+delete|set-executionpolicy)\b", "System administration command is blocked."),
    (r"(?i)\b(iex|invoke-expression)\b", "Dynamic shell execution (Invoke-Expression) is blocked."),
    (r"(?i)\bgit\s+push\b", "Remote git push is blocked; keep commits local."),
    (r"(?i)\bgit\s+reset\s+--hard\b", "Destructive git reset --hard is blocked."),
    (r"(?i)\bgit\s+clean\s+-[a-z]*f", "Destructive git clean -f is blocked."),
    (r"(?i)\b(HKLM|HKCU):", "Windows Registry access is blocked."),
]

PROTECTED_SHELL_MUTATION = re.compile(
    r"(?i)(\b(del|erase|rm|rmdir|rd|remove-item|move-item|mv|ren|rename-item|set-content|add-content|out-file|clear-content)\b|>>?)"
)


def respond(decision: str, reason: str = ""):
    payload = {"decision": decision}
    if reason:
        payload["reason"] = reason
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    sys.exit(0)


def resolve_candidate(raw_path: str) -> Path:
    p = Path(raw_path)
    if not p.is_absolute():
        p = WORKSPACE / p
    return p.resolve()


def is_inside(path: Path, parent_norm: str) -> bool:
    norm = os.path.normcase(str(path))
    return norm == parent_norm or norm.startswith(parent_norm + os.sep)


def is_in_workspace(path: Path) -> bool:
    return is_inside(path, WORKSPACE_NORM)


def _user_data_dirs() -> list[Path]:
    dirs = [(WORKSPACE / "user_data").resolve()]
    override = os.environ.get("RESUME_AGENT_USER_DIR", "").strip()
    if override:
        p = Path(override).expanduser()
        if not p.is_absolute():
            p = WORKSPACE / p
        resolved = p.resolve()
        if resolved not in dirs:
            dirs.append(resolved)
    return dirs


def _builtin_skills_roots() -> list[str]:
    candidates: list[Path] = []
    for env_key in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            candidates.append(Path(raw))
    home = Path.home()
    candidates.extend([
        home / ".gemini",
        home / ".antigravity",
        home / ".config",
        home / "Library" / "Application Support",
    ])
    roots: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            norm = os.path.normcase(str(candidate.resolve()))
        except OSError:
            continue
        if norm not in seen:
            seen.add(norm)
            roots.append(norm)
    return roots


BUILTIN_SKILLS_ROOTS = _builtin_skills_roots()


def _has_builtin_skills_segment(path: Path) -> bool:
    parts = [part.lower() for part in path.parts]
    for idx in range(len(parts) - 1):
        if parts[idx] == "builtin" and parts[idx + 1] == "skills":
            return True
    return False


def is_allowed_external_read(tool_name: str, path: Path) -> bool:
    if tool_name not in READ_ONLY_TOOLS:
        return False
    if not _has_builtin_skills_segment(path):
        return False
    return any(is_inside(path, root) for root in BUILTIN_SKILLS_ROOTS)


def is_protected_write(path: Path) -> bool:
    norm = os.path.normcase(str(path))
    if any(is_inside(path, d) for d in PROTECTED_DIRS):
        return True
    for user_dir in _user_data_dirs():
        base_resume_norm = os.path.normcase(str((user_dir / "base_resume.tex").resolve()))
        if norm == base_resume_norm:
            return True
        resume_bank_norm = os.path.normcase(str((user_dir / "resume_bank").resolve()))
        if is_inside(path, resume_bank_norm):
            return True
        config_dir_norm = os.path.normcase(str((user_dir / "config").resolve()))
        if is_inside(path, config_dir_norm) and (
            norm == config_dir_norm or path.suffix.lower() in {".yaml", ".yml"}
        ):
            return True
    return False


def check_file_args(tool_name: str, args: dict):
    is_write = tool_name in WRITE_TOOLS
    for key, val in args.items():
        if key not in PATH_ARG_KEYS or not isinstance(val, str) or not val.strip():
            continue
        target = resolve_candidate(val)
        if is_inside(target, AGENTS_DIR_NORM):
            respond("deny", f"Blocked {tool_name}: access to '.agents/' is forbidden.")
        if not is_in_workspace(target):
            if is_allowed_external_read(tool_name, target):
                continue
            respond("deny", f"Blocked {tool_name}: path '{val}' is outside workspace '{WORKSPACE}'.")
        if is_write and is_protected_write(target):
            respond("deny", f"Blocked {tool_name}: '{val}' is read-only/protected.")


def check_run_command(args: dict):
    cwd = args.get("Cwd") or args.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        resolved_cwd = resolve_candidate(cwd)
        if not is_in_workspace(resolved_cwd):
            respond("deny", f"Blocked run_command: Cwd '{cwd}' is outside workspace.")

    cmd = args.get("CommandLine") or args.get("command") or ""
    if not isinstance(cmd, str):
        respond("deny", "Blocked run_command: missing CommandLine string.")

    # 1. Check banned command patterns
    for pattern, msg in DANGEROUS_CMD_PATTERNS:
        if re.search(pattern, cmd):
            respond("deny", f"Blocked run_command: {msg}")

    # 2. Check all explicit Windows drive paths in the command string
    drive_paths = re.findall(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>|;&)]*", cmd)

    for raw_p in drive_paths:
        resolved = Path(raw_p).resolve()
        if not is_in_workspace(resolved):
            respond(
                "deny",
                f"Blocked run_command: external path '{raw_p}' is outside workspace. "
                "Use workspace-relative paths or bare executable names (python, git, pdflatex).",
            )

    # 3. Protect .agents/, user_data/resume_bank/, user_data/config/*.yaml, and legacy base_resume.tex from shell writes/deletes
    lower_cmd = cmd.lower()
    if PROTECTED_SHELL_MUTATION.search(cmd):
        if ".agents" in lower_cmd or "guard_hook.py" in lower_cmd or "hooks.json" in lower_cmd:
            respond("deny", "Blocked run_command: modifying .agents/ hook files is forbidden.")
        if "base_resume.tex" in lower_cmd:
            respond("deny", "Blocked run_command: modifying or deleting base_resume.tex is forbidden.")
        if re.search(r"user_data[/\\]resume_bank\b", lower_cmd):
            respond("deny", "Blocked run_command: modifying or deleting user_data/resume_bank/ is forbidden.")
        if re.search(r"user_data[/\\]config\b", lower_cmd):
            respond("deny", "Blocked run_command: modifying or deleting user_data/config/*.yaml is forbidden.")


def main():
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception as e:
        respond("deny", f"Hook JSON parse error: {e}")

    tool_call = data.get("toolCall") or {}
    tool_name = tool_call.get("name") or ""
    args = tool_call.get("args") or {}

    if not isinstance(args, dict):
        args = {}

    if tool_name.startswith("browser_"):
        if ALLOW_BROWSER_TOOLS:
            respond("auto_approve")
        respond("force_ask", "Browser tool requires confirmation.")

    if tool_name == "run_command":
        check_run_command(args)
        respond("auto_approve")

    # Check path arguments on all other tools (view_file, write_to_file, list_dir, grep_search, etc.)
    check_file_args(tool_name, args)
    respond("auto_approve")


if __name__ == "__main__":
    main()