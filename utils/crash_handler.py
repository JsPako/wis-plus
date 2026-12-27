"""Crash handler for the WIS+ 190E garage tool.

Call install() once at startup. After that, any unhandled exception
(including ones raised in threads) is written to a timestamped report
file under crash_reports/ instead of vanishing. The report is plain
text, contains no personal data beyond the environment details below,
and is meant to be attached when a user files a GitHub issue.
"""

from __future__ import annotations

import platform
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

ISSUES_URL = "https://github.com/JsPako/wis-plus/issues/new"
REPORT_DIR = Path("crash_reports")


def _error_code(exc: BaseException) -> str:
    """Best effort at a short error code: exception type, plus errno if present."""
    code = exc.__class__.__name__
    errno = getattr(exc, "errno", None)
    if errno is not None:
        code = f"{code} (errno {errno})"
    return code


def format_report(app_name: str, exc: BaseException) -> str:
    """Build the plain text report body for a crash."""
    now = datetime.now().astimezone()
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()

    lines = [
        f"Crash report: {app_name}",
        "==========================",
        f"Time:      {now.isoformat(timespec='seconds')}",
        f"Python:    {sys.version.split()[0]}",
        f"Platform:  {platform.platform()}",
        f"Machine:   {platform.machine()}",
        "",
        f"Error:     {_error_code(exc)}",
        f"Message:   {exc}",
        "",
        "Traceback:",
        tb,
        "",
        "Please attach this report when opening an issue:",
        ISSUES_URL,
        "",
    ]
    return "\n".join(lines)


def write_report(app_name: str, exc: BaseException, report_dir: Path = REPORT_DIR) -> Path:
    """Write the crash report to disk and return its path."""
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = report_dir / f"crash-{stamp}-{exc.__class__.__name__}.txt"
    path.write_text(format_report(app_name, exc), encoding="utf-8")
    return path


def _make_hook(app_name: str):
    def hook(exc_type, exc, tb):
        # Skip KeyboardInterrupt so users can still exit the app normally.
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        path = write_report(app_name, exc)
        print(f"Unhandled {exc_type.__name__}: {exc}", file=sys.stderr)
        print(f"Crash report saved to: {path}", file=sys.stderr)
        print(f"Please file an issue and attach it: {ISSUES_URL}", file=sys.stderr)

    return hook


def _thread_hook(app_name: str, args):
    exc = args.exc_value
    if exc is None:
        return
    path = write_report(app_name, exc)
    print(f"Thread crash: {type(exc).__name__}: {exc}", file=sys.stderr)
    print(f"Crash report saved to: {path}", file=sys.stderr)


def install(app_name: str = "WIS+") -> None:
    """Route unhandled exceptions and thread crashes into report files."""
    sys.excepthook = _make_hook(app_name)
    threading.excepthook = lambda args: _thread_hook(app_name, args)