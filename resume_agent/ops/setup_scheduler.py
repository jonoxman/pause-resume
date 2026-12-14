"""Windows Task Scheduler command generator and opt-in installer for the daily pipeline."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from resume_agent.core import config_loader

from resume_agent import PROJECT_ROOT
DEFAULT_BATCH_PATH = PROJECT_ROOT / "run_pipeline.bat"
_RUN_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def validate_run_time(value: str) -> str:
    """Validates a 24-hour HH:MM local time string for schtasks /ST."""
    text = (value or "").strip()
    if not _RUN_TIME_RE.fullmatch(text):
        raise ValueError(f"Invalid --time value {value!r}; expected 24-hour HH:MM (00:00..23:59).")
    return text


def build_create_command(
    task_name: str,
    run_time: str,
    *,
    batch_path: Path | str = DEFAULT_BATCH_PATH,
    default_args: str = "--trigger scheduled",
) -> list[str]:
    """Builds a non-elevated Windows schtasks.exe /Create command list."""
    valid_time = validate_run_time(run_time)
    resolved_bat = Path(batch_path).resolve()
    args_clean = (default_args or "").strip()
    quoted_bat = f'"{resolved_bat}"'
    task_run = f"{quoted_bat} {args_clean}" if args_clean else quoted_bat
    return [
        "schtasks.exe",
        "/Create",
        "/SC",
        "DAILY",
        "/TN",
        task_name,
        "/TR",
        task_run,
        "/ST",
        valid_time,
        "/F",
    ]


def build_delete_command(task_name: str) -> list[str]:
    """Builds a Windows schtasks.exe /Delete command list."""
    return ["schtasks.exe", "/Delete", "/TN", task_name, "/F"]


def build_query_command(task_name: str) -> list[str]:
    """Builds a read-only Windows schtasks.exe /Query command list."""
    return ["schtasks.exe", "/Query", "/TN", task_name]


def build_settings_command(task_name: str) -> list[str]:
    """Builds a PowerShell command to enable wake/battery catch-up on the scheduled task."""
    escaped_name = task_name.replace("'", "''")
    return [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        (
            f"Set-ScheduledTask -TaskName '{escaped_name}' "
            "-Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)"
        ),
    ]


def format_command(cmd: Sequence[str]) -> str:
    """Formats a command list as a Windows command-line string."""
    return subprocess.list2cmdline(list(cmd))


def run_scheduler_action(
    *,
    action: str = "print",
    time_override: Optional[str] = None,
    settings_path: Optional[Path | str] = None,
    operations_path: Optional[Path | str] = None,
    batch_path: Path | str = DEFAULT_BATCH_PATH,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """
    Executes the requested scheduler action:
    - 'print': returns and prints exact /Create and /Delete commands (zero subprocess calls)
    - 'status': runs read-only schtasks /Query
    - 'install': runs schtasks /Create (opt-in only)
    - 'uninstall': runs schtasks /Delete /F (opt-in only)
    """
    ops_cfg = config_loader.load_settings(
        settings_path if settings_path is not None else operations_path,
        missing_ok=True,
    )
    sched_cfg = ops_cfg["scheduler"]
    task_name = str(sched_cfg["task_name"]).strip()
    run_time = validate_run_time(time_override if time_override is not None else str(sched_cfg["run_time"]))
    default_args = str(sched_cfg.get("default_args") or "")

    create_cmd = build_create_command(
        task_name,
        run_time,
        batch_path=batch_path,
        default_args=default_args,
    )
    delete_cmd = build_delete_command(task_name)
    query_cmd = build_query_command(task_name)
    settings_cmd = build_settings_command(task_name)

    if action == "print":
        create_str = format_command(create_cmd)
        settings_str = format_command(settings_cmd)
        delete_str = format_command(delete_cmd)
        print(f"Task Name : {task_name}")
        print(f"Run Time  : {run_time}")
        print("Create Command (non-elevated, opt-in):")
        print(f"  {create_str}")
        print("Catch-Up Settings Command (run after /Create):")
        print(f"  {settings_str}")
        print("Delete Command:")
        print(f"  {delete_str}")
        return {
            "action": "print",
            "task_name": task_name,
            "run_time": run_time,
            "create_command": create_cmd,
            "settings_command": settings_cmd,
            "delete_command": delete_cmd,
            "create_command_str": create_str,
            "settings_command_str": settings_str,
            "delete_command_str": delete_str,
            "returncode": 0,
        }

    if action == "status":
        target_cmd = query_cmd
    elif action == "install":
        target_cmd = create_cmd
    elif action == "uninstall":
        target_cmd = delete_cmd
    else:
        raise ValueError(f"Unsupported scheduler action: {action!r}")

    proc = runner(
        target_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    if stdout.strip():
        print(stdout.strip())
    if stderr.strip():
        print(stderr.strip(), file=sys.stderr)

    returncode = int(getattr(proc, "returncode", 0))
    result: dict[str, Any] = {
        "action": action,
        "task_name": task_name,
        "run_time": run_time,
        "command": target_cmd,
        "command_str": format_command(target_cmd),
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
    }

    if action == "install" and returncode == 0:
        settings_proc = runner(
            settings_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        s_stdout = getattr(settings_proc, "stdout", "") or ""
        s_stderr = getattr(settings_proc, "stderr", "") or ""
        if s_stdout.strip():
            print(s_stdout.strip())
        if s_stderr.strip():
            print(s_stderr.strip(), file=sys.stderr)
        s_rc = int(getattr(settings_proc, "returncode", 0))
        result["settings_command"] = settings_cmd
        result["settings_command_str"] = format_command(settings_cmd)
        result["settings_returncode"] = s_rc
        if s_rc != 0:
            result["returncode"] = s_rc

    return result


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Windows Task Scheduler helper for daily_pipeline.py (read-only by default)."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--print-command",
        action="store_true",
        help="Print exact schtasks /Create and /Delete commands without executing (default)",
    )
    mode_group.add_argument(
        "--status",
        action="store_true",
        help="Query current Windows Scheduled Task status (read-only)",
    )
    mode_group.add_argument(
        "--install",
        action="store_true",
        help="Register or update the daily Windows Scheduled Task (opt-in)",
    )
    mode_group.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove the Windows Scheduled Task (opt-in)",
    )
    parser.add_argument(
        "--time",
        default=None,
        help="Override scheduled local run time in 24-hour HH:MM format",
    )
    parser.add_argument(
        "--settings-path",
        default=None,
        help="Path to user_data/config/settings.yaml",
    )
    parser.add_argument(
        "--operations-path",
        default=None,
        help="Deprecated alias for --settings-path",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.status:
        action = "status"
    elif args.install:
        action = "install"
    elif args.uninstall:
        action = "uninstall"
    else:
        action = "print"

    try:
        result = run_scheduler_action(
            action=action,
            time_override=args.time,
            settings_path=args.settings_path,
            operations_path=args.operations_path,
        )
        return int(result["returncode"])
    except (ValueError, config_loader.ConfigValidationError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
