"""Windowed entry point for the Windows GUI build.

Thin wrapper so a startup failure becomes a log file plus a message box instead
of a silently disappearing process. The interface itself is in
``git_relay_gui``.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path


def _report_error(exc: BaseException) -> None:
    """Write the traceback to a log file and try to show a Windows message box."""
    detail = "".join(traceback.format_exception(exc))
    try:
        # A frozen exe has no source tree, so log next to the executable;
        # otherwise use the project root, one level above src/.
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
        else:
            base = Path(__file__).resolve().parents[1]
        (base / "git-relay-error.log").write_text(detail, encoding="utf-8")
    except Exception:
        # Logging is best effort; never mask the original startup failure.
        pass
    try:
        import ctypes

        # GUI apps have no console, so surface the error in a dialog instead.
        ctypes.windll.user32.MessageBoxW(
            None, f"Failed to start the GUI:\n\n{exc}", "git-relay", 0x10)
    except Exception:
        # Not running on Windows; the log file remains the only report.
        pass


def _clean_directory(text: str) -> str:
    r"""Repair a folder argument whose closing quote was eaten by escaping.

    Windows reads a backslash before a quote as escaping that quote, so the
    context menu entry ``"...git-relay.exe" "F:\"`` hands the app ``F:"``
    instead of ``F:\``. The installer now appends a separator (``"%V\"``) to
    avoid this, but entries written by older versions are still around, so a
    trailing quote is stripped here and a lone drive letter gets its separator
    back.
    """
    # Quotes cannot be part of a Windows file name. Explorer and hand-written
    # shortcuts may leave either or both boundary quotes in this argument.
    text = text.strip().strip('"')
    if len(text) == 2 and text[1] == ":":
        text += "\\"
    return text


def main() -> int:
    """Start the GUI, reporting startup failures instead of crashing silently."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-c", "--config")
    parser.add_argument("--profile")
    # The folder to open in, passed by the Explorer entry "Open Git-relay Bash here".
    parser.add_argument("directory", nargs="?")
    # Unknown arguments are ignored so launcher-only flags cannot break startup.
    args, _ = parser.parse_known_args()
    directory = _clean_directory(args.directory) if args.directory else None
    try:
        from git_relay_gui import run_gui

        config = Path(args.config).expanduser() if args.config else None
        return run_gui(config, start_dir=directory, profile=args.profile)
    except Exception as exc:
        _report_error(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
