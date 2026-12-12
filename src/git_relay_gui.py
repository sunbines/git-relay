"""Windows 11 interface: a mintty-style terminal driving the relay engine.

The window is the whole app: commands are typed at the prompt (built-ins plus a
real Git Bash), and everything configurable lives behind the right-click menu's
Options dialog. The relay engine itself is platform-neutral and lives in the
sibling ``relay_*`` modules.
"""

from __future__ import annotations

import base64
import codecs
import json
import locale
import os
import platform
import queue
import re
import shlex
import shutil
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import replace
from pathlib import Path

import tkinter as tk
from tkinter import (
    colorchooser, filedialog, font as tkfont, messagebox, ttk)

from relay_common import (
    DEFAULT_CONFIG,
    VERSION,
    CloneOptions,
    GitOptions,
    RelayError,
    Remote,
    finish_progress_line,
    load_config,
    resolve_dest,
)
from relay_ops import (
    check,
    clone,
    fetch_remote,
    fetch_submodules,
    pull_remote,
    push_remote,
)
from relay_ssh import validate_remote
import relay_history
from toml_parse import parse_toml


# Default mintty look: solid black background, light grey text, Consolas,
# no rounded 3D edges.
BG = "#000000"
FG = "#BFBFBF"
DIM = "#5A5A5A"
LINE = "#333333"
GREEN = "#00BF00"
CYAN = "#00BFBF"
YELLOW = "#BFBF00"
RED = "#FF5555"
BLUE = "#5C5CFF"
LOG_PREFIX = "[git-relay] "
# Prompt colours offered in Options. The first entry is the default; the
# rest stay readable on the black background.
PROMPT_COLORS = (
    ("Green", GREEN),
    ("Cyan", CYAN),
    ("Amber", "#FFB000"),
    ("Yellow", YELLOW),
    ("White", "#FFFFFF"),
    ("Magenta", "#FF5FD7"),
    ("Blue", "#8EA9FF"),
    ("Red", RED),
)
CUSTOM_COLOR_LABEL = "Custom..."

# Terminal look-and-feel knobs kept in the [ui] section of the config.
DEFAULT_FONT_SIZE = 11
MIN_FONT_SIZE, MAX_FONT_SIZE = 8, 20
DEFAULT_WIN_WIDTH, DEFAULT_WIN_HEIGHT = 900, 560
MAX_COLS, MAX_ROWS = 400, 300
# Pages of the Options dialog, in display order.
OPTIONS_PAGES = ("Connection", "Appearance", "Text", "Window")
LIGHT_LIST_BG = "#FFFFFF"
LIGHT_SELECT = "#CCE8FF"
REPO_URL = "https://github.com/sunbines/git-relay"
AUTHOR = "sunbines"
CWD_MARK = "__GR_CWD__"

# The Options dialog keeps the native light theme, so it reads as a normal
# window rather than a terminal.
LIGHT_BG = "#F3F3F3"
LIGHT_FG = "#1A1A1A"
LIGHT_DIM = "#5F5F5F"
LIGHT_OK = "#0B6B0B"
LIGHT_ERROR = "#B00020"


def _mono(size: int = 11) -> tuple[str, int]:
    """Return the terminal font, falling back to DejaVu where Consolas is absent."""
    # The GUI can still run on Linux without Consolas; the CLI path is unaffected.
    if os.name == "nt":
        return ("Consolas", size)
    return ("DejaVu Sans Mono", size)


def _split_args(line: str) -> list[str]:
    """Split a line like a shell: honour quotes, not backslash escapes."""
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in line:
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if quote:
        raise ValueError("unterminated quote")
    if buf:
        out.append("".join(buf))
    return out


def _inject_progress(command: str) -> str:
    """Append --progress to git network subcommands.

    The GUI reads stderr through a pipe, so git treats it as a non-terminal and
    prints no progress at all; cloning a large repository then looks frozen.
    The flag is spliced into the original command string instead of rebuilding
    it, so the user's quoting, paths, and globs stay intact.
    """
    match = re.match(r"\s*git(?:\.exe)?\s+(clone|fetch|pull|push)\b", command)
    if not match:
        return command
    rest = command[match.end():]
    if re.search(r"--progress|--quiet|(?<![\w-])-q(?![\w-])", rest):
        return command
    return command[:match.end()] + " --progress" + rest


# `git-relay clone` in the terminal mirrors the CLI: the remote host downloads,
# packs and streams the repository back. Arguments it cannot cover are refused
# instead of silently falling back to native git, so the command always means
# "go through the relay".
_CLONE_VALUE_FLAGS = {
    "--depth": "depth", "-b": "branch", "--branch": "branch",
    "-j": "jobs", "--jobs": "jobs",
}
_CLONE_SWITCHES = {
    "--recurse-submodules": "submodules", "--recursive": "submodules",
}
_CLONE_IGNORED = {
    "--single-branch", "--no-single-branch", "--progress", "--quiet", "-q",
    "--verbose", "-v", "--no-tags", "--tags",
}
_GIT_RELAY_USAGE = (
    "Usage: git-relay [-c CONFIG] [--ssh-backend auto|openssh|paramiko] "
    "[--verbose] <subcommand>\n"
    "  clone <url> [dest] [--depth N] [--branch B] "
    "[--recurse-submodules] [--jobs N] [--dry-run]\n"
    "  submodules [dest] [--jobs N] [--dry-run]\n"
    "  fetch | pull | push [dest] [--branch B] [--remote NAME] "
    "[--mode relay|direct] [--dry-run]\n"
    "  check                     check local/remote tools and the SSH connection\n"
    "  config                    print the effective configuration\n"
    "  history [N] [-n N] [--all] [--clear] [--path]   (newest first)\n"
    "  --version | --help\n"
    "Example: git-relay clone --depth 1 https://github.com/ceph/ceph.git ceph\n"
    "    git-relay pull ceph --branch main\n")


def _split_flags(argv: list[str], value_flags: set[str],
                 switches: set[str]) -> tuple[list[str], dict, list[str]]:
    """Split argv into positionals, recognised flags and unsupported tokens.

    ``--flag=value`` and ``--flag value`` are both accepted; ``--`` ends flag
    parsing so paths starting with a dash still work.
    """
    positional: list[str] = []
    flags: dict[str, object] = {}
    unknown: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            positional.extend(argv[index + 1:])
            break
        if not arg.startswith("-"):
            positional.append(arg)
            index += 1
            continue
        name, sep, inline = arg.partition("=")
        if name in value_flags:
            if sep:
                value = inline
            else:
                index += 1
                if index >= len(argv):
                    raise ValueError(f"{name} requires a value")
                value = argv[index]
            flags[name] = value
        elif name in switches:
            flags[name] = True
        else:
            unknown.append(arg)
        index += 1
    return positional, flags, unknown


def _parse_clone_args(argv: list[str]) -> dict | None:
    """Translate `git clone` arguments into the fields the relay needs.

    Returns None when an argument exceeds relay capabilities (--filter,
    --mirror, --bare, extra path arguments); the caller then hands the whole
    line back to native git.
    """
    parsed: dict = {"url": "", "dest": "", "depth": None, "branch": None,
                    "jobs": None, "submodules": False, "direct": False}
    positional: list[str] = []
    index = 0
    paths_only = False
    while index < len(argv):
        arg = argv[index]
        if paths_only or not arg.startswith("-"):
            positional.append(arg)
            index += 1
            continue
        if arg == "--":
            paths_only = True
            index += 1
            continue
        name, sep, inline = arg.partition("=")
        key = _CLONE_VALUE_FLAGS.get(name)
        if key:
            if sep:
                value = inline
            else:
                index += 1
                if index >= len(argv):
                    raise ValueError(f"{name} requires a value")
                value = argv[index]
            if key == "depth":
                try:
                    parsed["depth"] = int(value)
                except ValueError:
                    raise ValueError(f"--depth expects an integer: {value}")
                if parsed["depth"] < 0:
                    raise ValueError("--depth cannot be negative")
            elif key == "jobs":
                try:
                    parsed["jobs"] = int(value)
                except ValueError:
                    raise ValueError(f"-j/--jobs expects an integer: {value}")
                if parsed["jobs"] < 1:
                    raise ValueError("jobs must be greater than 0")
            else:
                parsed["branch"] = value
        elif name in _CLONE_SWITCHES:
            parsed[_CLONE_SWITCHES[name]] = True
        elif name == "--direct":
            parsed["direct"] = True
        elif name in _CLONE_IGNORED:
            pass
        else:
            return None
        index += 1
    if not positional:
        raise ValueError("usage: git-relay clone <url> [dest] [--depth N] "
                         "[--branch B] [--recurse-submodules]")
    if len(positional) > 2:
        return None
    parsed["url"] = positional[0]
    if len(positional) == 2:
        parsed["dest"] = positional[1]
    return parsed


def _is_local_repo_url(url: str) -> bool:
    """Return True for local paths, which the relay host cannot see."""
    low = url.lower()
    if low.startswith("file://"):
        return True
    if url.startswith(("/", "./", "../", "~", "\\\\")):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", url):
        return True
    if "://" not in url and "@" not in url:
        try:
            return Path(url).expanduser().exists()
        except OSError:
            return False
    return False


_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
)


def _bash_from_git() -> str | None:
    """Derive Git for Windows' bash (<root>\\bin\\bash.exe) from the git.exe on PATH."""
    git = shutil.which("git")
    if not git:
        return None
    try:
        resolved = Path(git).resolve()
    except OSError:
        return None
    for parent in resolved.parents:
        candidate = parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _is_wsl_bash(path: str) -> bool:
    """Detect the WSL launcher at system32\\bash.exe, which is not Git Bash."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return False
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    return resolved.parent == system32


def _detect_shell() -> tuple[str, str]:
    """Choose Git Bash, then cmd, else $SHELL on POSIX."""
    if os.name == "nt":
        for candidate in _BASH_CANDIDATES:
            if Path(candidate).is_file():
                return ("bash", candidate)
        from_git = _bash_from_git()
        if from_git:
            return ("bash", from_git)
        found = shutil.which("bash")
        if found and not _is_wsl_bash(found):
            return ("bash", found)
        return ("cmd", os.environ.get("COMSPEC", "cmd.exe"))
    shell = os.environ.get("SHELL") or "/bin/sh"
    return ("sh", shell if Path(shell).is_file() else "/bin/sh")


def _shell_encoding(kind: str) -> str:
    """Return how a shell encodes stdout: UTF-8 for bash, the ANSI code page for cmd."""
    # Git Bash always emits UTF-8, while cmd inherits the console code page.
    if kind == "bash":
        return "utf-8"
    try:
        return locale.getpreferredencoding(False) or "utf-8"
    except Exception:
        return "utf-8"


def _shell_argv(kind: str, exe: str, command: str) -> list[str]:
    """Wrap command so the shell also reports its final PWD after running."""
    # The trailing echo lets a cd inside the shell feed back into the prompt bar.
    if kind == "bash":
        # -l sources /etc/profile so PATH contains git, ls and ssh.
        return [exe, "-lc", f"{command}\nprintf '\\n{CWD_MARK}%s\\n' \"$PWD\""]
    if kind == "cmd":
        return [exe, "/c", f"{command} & echo {CWD_MARK}%CD%"]
    return [exe, "-c", f"{command}\nprintf '\\n{CWD_MARK}%s\\n' \"$PWD\""]


def _msys_to_windows(path: str) -> str:
    """Turn an MSYS-style path such as /f/repo back into F:\\repo."""
    if os.name != "nt" or not path.startswith("/") or path.startswith("//"):
        return path
    parts = path.lstrip("/").split("/", 1)
    if len(parts[0]) == 1 and parts[0].isalpha():
        rest = parts[1].replace("/", "\\") if len(parts) > 1 else ""
        return f"{parts[0].upper()}:\\{rest}"
    return path


def _windows_to_msys(path: Path) -> str:
    """Render a Windows path in MSYS form (/f/repo) for display in the prompt."""
    posix = path.as_posix()
    if os.name == "nt" and len(posix) > 1 and posix[1] == ":":
        return "/" + posix[0].lower() + posix[2:]
    return posix


def _icon_path() -> Path | None:
    """Locate the window icon: bundled beside a frozen app, or in the repo."""
    candidates = (
        Path(getattr(sys, "_MEIPASS", "")) / "git-relay.ico",
        Path(__file__).resolve().parent.parent / "packaging" / "git-relay.ico",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


class QueueWriter:
    """File-like object that forwards worker output into a queue read by the Tk loop."""

    def __init__(self, target: queue.Queue) -> None:
        """Remember the queue that receives every chunk written here."""
        self.target = target

    def write(self, text: str) -> None:
        """Enqueue non-empty text; empty writes are dropped to avoid log noise."""
        if text:
            self.target.put(text)

    def flush(self) -> None:
        """No-op flush, present because callers treat this object as a stream."""

    def isatty(self) -> bool:
        """Report a non-TTY so libraries skip colour codes and cursor tricks."""
        return False


class StatusWriter(QueueWriter):
    """Output channel for relay tasks that pretends to be a terminal.

    The relay reporter only redraws its progress line with "\\r" when it thinks
    stderr is a TTY. Letting it take that branch keeps progress out of the log
    and lets _feed_shell_output push it into the bottom status bar instead of
    writing several lines per second.
    """

    def isatty(self) -> bool:
        """Report a TTY so the relay reporter redraws with "\\r" status lines."""
        return True

    def write(self, text: str) -> None:
        """Queue text as an "out" event, the shape _poll_shell expects."""
        # shell_queue carries (kind, payload) tuples, matching _poll_shell
        if text:
            self.target.put(("out", text))


def _toml_string(value: str) -> str:
    """Quote a value as a TOML basic string, leaning on JSON string escaping."""
    return json.dumps(value, ensure_ascii=False)


def default_config_path() -> Path:
    """Return the config path the GUI uses by default.

    On Windows /etc/git-relay/git-relay.toml would resolve to the root of the
    current drive (moving with the working directory) and plain users may not
    be allowed to write there, so the GUI uses
    %APPDATA%\\git-relay\\git-relay.toml. An existing file at the old location
    still wins, so upgrades keep reading the previous configuration.
    """
    if os.name != "nt":
        return DEFAULT_CONFIG
    try:
        if DEFAULT_CONFIG.exists():
            return DEFAULT_CONFIG
    except OSError:
        pass
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    return root / "git-relay" / "git-relay.toml"


def _read_ui_settings(path: Path) -> dict:
    """Return the [ui] settings (colour, font size, window size) with defaults.

    Every value is validated here: a hand-edited config must never crash the
    terminal or set a nonsensical size.
    """
    settings = {"color": GREEN, "font_size": DEFAULT_FONT_SIZE,
                "cols": 0, "rows": 0}
    try:
        data = parse_toml(path.read_text(encoding="utf-8"))
    except Exception:
        # A broken config is reported elsewhere; the prompt stays usable.
        return settings
    ui = data.get("ui") or {}
    color = str(ui.get("prompt_color", "")).strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        settings["color"] = color
    try:
        size = int(ui.get("font_size", DEFAULT_FONT_SIZE))
        if MIN_FONT_SIZE <= size <= MAX_FONT_SIZE:
            settings["font_size"] = size
    except (TypeError, ValueError):
        pass
    for key, bound in (("columns", MAX_COLS), ("rows", MAX_ROWS)):
        try:
            value = int(ui.get(key, 0))
        except (TypeError, ValueError):
            continue
        settings["cols" if key == "columns" else "rows"] = max(0, min(bound, value))
    # 0 means automatic for both; one zero without the other is meaningless.
    if (settings["cols"] == 0) != (settings["rows"] == 0):
        settings["cols"] = settings["rows"] = 0
    return settings


def save_config(path: Path, remote: Remote, options: CloneOptions,
                git: GitOptions, prompt_color: str = GREEN,
                font_size: int = DEFAULT_FONT_SIZE, cols: int = 0,
                rows: int = 0) -> None:
    """Persist the config file without ever writing the password to disk."""
    lines = [
        "# git-relay 配置（由图形界面保存，不包含密码）",
        "# 密码请在图形界面输入，或设置 GIT_RELAY_PASSWORD 环境变量。",
        "",
        "[remote]",
        f"host = {_toml_string(remote.host)}",
        f"user = {_toml_string(remote.user)}",
        f"port = {remote.port}",
    ]
    if remote.key:
        lines.append(f"key = {_toml_string(remote.key)}")
    lines.append(f"ssh_backend = {_toml_string(remote.backend)}")
    lines += [
        "",
        "[clone]",
        f"depth = {options.depth}",
        f"jobs = {options.jobs}",
        f"recurse_submodules = {str(options.recurse_submodules).lower()}",
        f"remote_git = {_toml_string(options.remote_git)}",
        f"download_dir = {_toml_string(options.download_dir)}",
        "",
        "[git]",
        f"mode = {_toml_string(git.mode)}",
        f"remote = {_toml_string(git.remote)}",
        f"cache_dir = {_toml_string(git.cache_dir)}",
        "",
        "[ui]",
        f"prompt_color = {_toml_string(prompt_color)}",
        f"font_size = {font_size}",
        f"columns = {cols}",
        f"rows = {rows}",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    # Replace atomically so a crash never leaves a half-written config behind.
    os.replace(tmp, path)


def hide_console_if_owned() -> None:
    """Hide the console of a double-clicked GUI build only."""
    # Only hide the console when this process is its sole owner.
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        kernel32.GetConsoleProcessList.argtypes = [
            ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong]
        kernel32.GetConsoleProcessList.restype = ctypes.c_ulong
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.ShowWindow.restype = ctypes.c_int

        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        process_ids = (ctypes.c_ulong * 2)()
        count = kernel32.GetConsoleProcessList(process_ids, 2)
        if count == 1:
            user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def enable_dpi_awareness() -> None:
    """Turn on DPI awareness so Tk text stays sharp on scaled Windows displays."""
    if os.name != "nt":
        return
    try:
        import ctypes

        # System DPI awareness via shcore is preferred; fall back to the
        # legacy system-wide call.
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class RelayGUI:
    """Terminal-styled Tk front end that drives relay_ops on a worker thread."""

    def __init__(
        self,
        root: tk.Tk,
        config_path: Path,
        backend_override: str | None = None,
        verbose: bool = False,
        start_dir: Path | None = None,
    ) -> None:
        """Load config (tolerating failures), then build the whole widget tree."""
        self.root = root
        self.config_path = config_path
        self.verbose = verbose
        self.running = False
        self._pending_success = ""
        # Result popup support: the name of the running task, whether to
        # announce its outcome in a dialog, and the text it printed.
        self._task_name = ""
        self._notify_result = False
        self._task_output: list[str] = []
        self._task_failed = False
        self._result_message = ""
        self._success_message = ""
        self._relay_active = False
        self._closing_confirmed = False
        self.log_queue: queue.Queue = queue.Queue()

        self.cwd = _resolve_start_dir(start_dir)
        self.prev_cwd = self.cwd
        self.shell_kind, self.shell_exe = _detect_shell()
        self.shell_encoding = _shell_encoding(self.shell_kind)
        self.shell_running = False
        self.shell_queue: queue.Queue = queue.Queue()
        self._shell_proc: subprocess.Popen | None = None
        self.shell_command = ""
        self.shell_started = 0.0
        self.shell_pending = ""
        self.shell_progress = ""
        self.status_tick = 0.0
        # The worker thread behind the current task, used to detect a run flag
        # left behind by a poll loop that died on an exception.
        self._worker: threading.Thread | None = None
        # Start time of a _start_task job, which has no shell_started stamp.
        self._task_started = 0.0

        self.startup_error = ""
        # The prompt colour survives restarts through the [ui] section; the
        # live value is separate so Cancel can put the saved one back.
        ui_settings = _read_ui_settings(config_path)
        self.prompt_color = ui_settings["color"]
        self.config_prompt_color = self.prompt_color
        self.font_size = ui_settings["font_size"]
        self.config_font_size = self.font_size
        self.window_cols = ui_settings["cols"]
        self.config_window_cols = self.window_cols
        self.window_rows = ui_settings["rows"]
        self.config_window_rows = self.window_rows
        try:
            self.remote, self.options, self.git = load_config(config_path)
        except Exception as exc:
            self.remote, self.options, self.git = (
                Remote(), CloneOptions(), GitOptions())
            self.startup_error = str(exc)
        if backend_override:
            self.remote.backend = backend_override

        self._setup_fonts()
        self._build_vars()
        self._build()
        self.about_win: tk.Toplevel | None = None
        self._build_menu()
        self._build_options()
        self._apply_config()
        # Started inside a repository ("Open git-relay Bash here" on a repo folder):
        # fetch / pull / push can be used straight away.
        if (self.cwd / ".git").exists():
            self.dest_var.set(str(self.cwd))
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._write_banner()
        if self.startup_error:
            self._append(f"[git-relay] error: failed to read the config: {self.startup_error}\n")
        self.cmd_entry.focus_set()
        # The windowed build has no console, so Tk's default handler would drop
        # callback tracebacks and a failed command would look like nothing ran.
        self.root.report_callback_exception = self._report_callback_exception
        hide_console_if_owned()

    # ---------- Failure surfacing ----------

    def _report_callback_exception(self, exc_type, exc_value, _tb) -> None:
        """Write an unhandled Tk callback error into the terminal."""
        message = f"{exc_type.__name__}: {exc_value}"
        try:
            self._append(f"[git-relay] error: internal error: {message}\n")
            self.status_var.set("failed")
        except tk.TclError:
            pass

    def _reset_stale_state(self) -> bool:
        """Clear run flags whose task already ended, returning True when reset.

        A poll loop that dies on an exception stops rescheduling itself, which
        leaves running/shell_running set forever; every later command is then
        refused with a warning and the GUI looks unresponsive.
        """
        if not (self.running or self.shell_running):
            return False
        worker = self._worker
        if worker is not None and worker.is_alive():
            return False
        proc = self._shell_proc
        if proc is not None and proc.poll() is None:
            return False
        self.running = False
        self.shell_running = False
        self._relay_active = False
        self._shell_proc = None
        self._set_buttons(True)
        self._append("[git-relay] the previous task had finished but the UI was not reset; recovered\n")
        self._refresh_prompt()
        return True

    def _refuse_busy(self) -> None:
        """Tell the user a task is still running, in the log and the status bar."""
        self._append("[git-relay] warning: a task is still running, wait for it to finish (Ctrl+C interrupts)\n")
        self.status_var.set("task running · Ctrl+C to interrupt")

    # ---------- Fonts and state variables ----------

    def _setup_fonts(self) -> None:
        """Cache the terminal font in three sizes derived from the chosen size."""
        self.mono = _mono(self.font_size)
        self.mono_small = _mono(max(self.font_size - 1, 7))
        self.mono_big = _mono(self.font_size + 2)

    def _build_vars(self) -> None:
        """Create every Tk variable plus the prompt and history state."""
        self.host_var = tk.StringVar()
        self.port_var = tk.StringVar(value="22")
        self.user_var = tk.StringVar()
        self.password_var = tk.StringVar()
        self.key_var = tk.StringVar()
        self.backend_var = tk.StringVar(value="auto")
        self.show_password_var = tk.BooleanVar(value=False)

        self.url_var = tk.StringVar()
        self.dest_var = tk.StringVar()
        self.depth_var = tk.StringVar(value="0")
        self.branch_var = tk.StringVar()
        self.recurse_var = tk.BooleanVar(value=False)
        self.mode_var = tk.StringVar(value="relay")
        # The one clone setting still editable in the dialog: where a clone
        # without an explicit dest lands (clone.download_dir).
        self.dir_var = tk.StringVar()

        self.prompt_var = tk.StringVar(
            value="[user@win11 MINGW64 ~]$")
        self.prompt_color_var = tk.StringVar(
            value=self._color_label(self.prompt_color))
        self.font_size_var = tk.StringVar(value=str(self.font_size))
        self.window_cols_var = tk.StringVar(value=str(self.window_cols))
        self.window_rows_var = tk.StringVar(value=str(self.window_rows))
        self.status_var = tk.StringVar(value="ready")
        self.cmd_var = tk.StringVar()
        self.history: list[str] = []
        self.history_pos = 0

    # ---------- Native light-theme widgets used by the Options dialog ----------

    def _section(self, parent: tk.Widget, row: int, title: str,
                 expand: bool = False) -> ttk.Frame:
        """Create a padded label frame laid out as a four-column form section."""
        frame = ttk.LabelFrame(parent, text=title, padding=(12, 8))
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(0, minsize=88)
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(2, minsize=52)
        frame.columnconfigure(3, weight=1)
        return frame

    def _label(self, parent: tk.Widget, text: str,
               color: str | None = None) -> ttk.Label:
        """Create a left-aligned label in the light dialog palette."""
        return ttk.Label(parent, text=text, foreground=color or LIGHT_FG,
                         anchor="w")

    def _hint(self, parent: tk.Widget, text: str, row: int,
              column: int = 1, span: int = 3) -> None:
        """Place a dimmed helper line under a form row."""
        ttk.Label(parent, text=text, foreground=LIGHT_DIM).grid(
            row=row, column=column, columnspan=span, sticky="w",
            pady=(2, 2))

    def _entry(self, parent: tk.Widget, var: tk.StringVar,
               width: int | None = None, show: str | None = None) -> ttk.Entry:
        """Create an entry bound to var, optionally sized or masked."""
        entry = ttk.Entry(parent, textvariable=var)
        if width:
            entry.configure(width=width)
        if show:
            entry.configure(show=show)
        return entry

    def _field(self, parent: tk.Widget, row: int, label: str,
               var: tk.StringVar, *, span: int = 1, width: int | None = None,
               show: str | None = None, col: int = 0,
               entry_col: int = 1) -> ttk.Entry:
        """Lay out a caption plus entry on one form row and return the entry."""
        ttk.Label(parent, text=label, anchor="w").grid(
            row=row, column=col, sticky="w", padx=(0, 10), pady=4)
        entry = self._entry(parent, var, width=width, show=show)
        entry.grid(row=row, column=entry_col, columnspan=span,
                   sticky="ew", pady=4)
        return entry

    def _button(self, parent: tk.Widget, text: str, command,
                accent: bool = False) -> ttk.Button:
        """Create a button, optionally flagged as the dialog's default action."""
        button = ttk.Button(parent, text=text, command=command)
        if accent:
            try:
                button.configure(default="active")
            except tk.TclError:
                pass
        return button

    def _check(self, parent: tk.Widget, text: str, variable: tk.BooleanVar,
               command=None) -> ttk.Checkbutton:
        """Create a checkbutton bound to a BooleanVar."""
        return ttk.Checkbutton(parent, text=text, variable=variable,
                               command=command)

    def _choice(self, parent: tk.Widget, values: tuple[str, ...],
                variable: tk.StringVar) -> ttk.Frame:
        """Lay out radio buttons in a row and return the container."""
        frame = ttk.Frame(parent)
        for value in values:
            ttk.Radiobutton(frame, text=value, value=value,
                            variable=variable).pack(side="left",
                                                    padx=(0, 14))
        return frame

    # ---------- Main window: terminal only ----------

    def _build(self) -> None:
        """Build the black mintty-style window with log, prompt line and status bar."""
        self.root.title(f"MINGW64 ~ - git-relay {VERSION}")
        self._set_window_icon(self.root)
        self.root.geometry("900x560")
        self.root.minsize(720, 420)
        self.root.configure(bg=BG)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        outer = tk.Frame(self.root, bg=BG, padx=12, pady=6)
        outer.grid(row=0, column=0, sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        head = tk.Frame(outer, bg=BG)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.title_label = tk.Label(head, text="git-relay", bg=BG, fg=GREEN,
                                    font=self.mono_big)
        self.title_label.pack(side="left")
        self.version_label = tk.Label(
            head, text=f"  {VERSION}  -  MINGW64", bg=BG, fg=DIM,
            font=self.mono_small)
        self.version_label.pack(side="left")
        self.window_buttons_label = tk.Label(
            head, text="-  []  X", bg=BG, fg=DIM, font=self.mono_small)
        self.window_buttons_label.pack(side="right")

        log_wrap = tk.Frame(outer, bg=BG)
        log_wrap.grid(row=1, column=0, sticky="nsew")
        log_wrap.columnconfigure(0, weight=1)
        log_wrap.rowconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_wrap, wrap="char", state="disabled",
            bg=BG, fg=FG, font=self.mono_small,
            insertbackground=GREEN, selectbackground="#264F78",
            selectforeground="#FFFFFF",
            relief="flat", bd=0, highlightthickness=0,
            padx=8, pady=2, spacing1=1, spacing3=1)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scrollbar = tk.Scrollbar(
            log_wrap, orient="vertical", command=self.log_text.yview,
            bg="#2A2A2A", troughcolor=BG, activebackground="#404040",
            relief="flat", bd=0, highlightthickness=0, width=10)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scrollbar.set)
        for name, color in (
            ("prompt", self.prompt_color), ("info", FG), ("dim", DIM),
            ("accent", CYAN), ("ok", GREEN), ("warn", YELLOW),
            ("error", RED), ("banner", BLUE),
        ):
            self.log_text.tag_configure(name, foreground=color)
        self.log_text.bind("<ButtonRelease-1>", self._log_clicked)

        cmd_bar = tk.Frame(outer, bg=BG)
        cmd_bar.grid(row=2, column=0, sticky="ew", pady=(6, 2))
        cmd_bar.columnconfigure(1, weight=1)
        self.prompt_label = tk.Label(
            cmd_bar, textvariable=self.prompt_var, bg=BG,
            fg=self.prompt_color, font=self.mono)
        self.prompt_label.grid(row=0, column=0, sticky="w")
        self.cmd_entry = tk.Entry(
            cmd_bar, textvariable=self.cmd_var,
            bg=BG, fg=FG, font=self.mono,
            insertbackground=self.prompt_color, insertwidth=6,
            insertborderwidth=0,
            selectbackground=CYAN, selectforeground=BG,
            relief="flat", bd=0, highlightthickness=0)
        self.cmd_entry.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self.cmd_entry.bind("<Return>", self._run_command)
        self.cmd_entry.bind("<Up>", self._history_prev)
        self.cmd_entry.bind("<Down>", self._history_next)
        self.cmd_entry.bind("<Control-c>", self._copy_or_interrupt)

        status = tk.Frame(outer, bg=BG)
        status.grid(row=3, column=0, sticky="ew", pady=(2, 0))
        self.status_label = tk.Label(
            status, textvariable=self.status_var, bg=BG, fg=FG,
            font=self.mono_small)
        self.status_label.pack(side="left")
        self.status_hint_label = tk.Label(
            status, text="help  ·  right-click -> Options", bg=BG, fg=DIM,
            font=self.mono_small)
        self.status_hint_label.pack(side="right")

    # ---------- Context menu (native light menu) ----------

    def _build_menu(self) -> None:
        """Build the right-click menu and bind its keyboard shortcuts."""
        # No custom colours: the native theme paints a standard light popup menu.
        # The accelerator strings are display only: _bind_shortcuts below does
        # the actual key handling, so the menu can stay short and readable.
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Options...", command=self._show_options,
                              accelerator="Ctrl+O")
        self.menu.add_separator()
        self.menu.add_command(label="Test connection",
                              command=self._test_connection,
                              accelerator="Ctrl+T")
        self.menu.add_command(label="Fetch",
                              command=lambda: self._start_sync("fetch"),
                              accelerator="Ctrl+F")
        self.menu.add_command(label="Pull",
                              command=lambda: self._start_sync("pull"),
                              accelerator="Ctrl+Shift+P")
        self.menu.add_command(label="Push",
                              command=lambda: self._start_sync("push"),
                              accelerator="Ctrl+Shift+U")
        self.menu.add_separator()
        self.menu.add_command(label="Copy", command=self._copy_selection,
                              accelerator="Ctrl+C")
        self.menu.add_command(label="Paste", command=self._paste_clipboard,
                              accelerator="Ctrl+Shift+V")
        self.menu.add_command(label="Clear", command=self._clear_log,
                              accelerator="Ctrl+L")
        self.menu.add_separator()
        self.menu.add_command(label="Exit", command=self._on_close,
                              accelerator="Ctrl+Q")

        for widget in (self.root, self.log_text, self.cmd_entry):
            widget.bind("<Button-3>", self._popup_menu)
        self._bind_shortcuts()

    def _bind_shortcuts(self) -> None:
        """Bind the accelerator keys on the main window.

        The bindings sit on the root window, so they fire wherever the focus is
        inside the terminal, but not inside the Options or About dialogs.
        """
        actions = (
            ("<Control-o>", self._show_options),
            ("<Control-t>", self._test_connection),
            ("<Control-f>", lambda: self._start_sync("fetch")),
            # Ctrl+Shift+letter reaches Tk as an uppercase keysym on Windows,
            # so both spellings are bound to be safe.
            ("<Control-Shift-P>", lambda: self._start_sync("pull")),
            ("<Control-Shift-p>", lambda: self._start_sync("pull")),
            ("<Control-Shift-U>", lambda: self._start_sync("push")),
            ("<Control-Shift-u>", lambda: self._start_sync("push")),
            ("<Control-Shift-V>", self._paste_clipboard),
            ("<Control-Shift-v>", self._paste_clipboard),
            ("<Control-l>", self._clear_log),
            ("<Control-q>", self._on_close),
        )
        for sequence, action in actions:
            self.root.bind(sequence, lambda _event, act=action: act())
        # Ctrl+C keeps the entry's copy/interrupt behaviour (bound on the
        # entry); here it only copies a log selection, so an accidental press
        # in the output does not print ^C.
        self.root.bind("<Control-c>", self._shortcut_copy)

    def _popup_menu(self, event) -> None:
        """Show the context menu, greying out task actions while a task runs."""
        state = "disabled" if self.running else "normal"
        for label in ("Test connection", "Fetch", "Pull", "Push"):
            try:
                self.menu.entryconfigure(label, state=state)
            except tk.TclError:
                pass
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # ---------- Options dialog ----------

    def _build_options(self) -> None:
        """Build the hidden Options dialog: page list left, page content right."""
        win = tk.Toplevel(self.root)
        win.title("git-relay Options")
        self._set_window_icon(win)
        style = ttk.Style(win)
        # Borrow the theme background so the dialog matches native light windows.
        dialog_bg = style.lookup("TFrame", "background") or LIGHT_BG
        win.configure(bg=dialog_bg)
        win.withdraw()
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", self._cancel_options)
        win.columnconfigure(0, weight=1)

        body = ttk.Frame(win, padding=(14, 12))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        # Let the page list grow with the dialog: it ends flush with the
        # bottom row instead of leaving an empty strip under "Window".
        body.rowconfigure(0, weight=1)

        # Page list on the left, drawn on a canvas in the style of Xshell's
        # tree: a fine vertical dotted rule with a short dotted stub leading to
        # each page name, the picked name sitting in a light box.
        self.options_bg = LIGHT_LIST_BG
        nav = tk.Frame(body, bg=LIGHT_LIST_BG, takefocus=1,
                       relief="solid", bd=1, highlightthickness=0)
        nav.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        nav.columnconfigure(0, weight=1)
        nav.rowconfigure(0, weight=1)
        self.options_nav = nav
        nav_font = tkfont.Font(font="TkDefaultFont")
        row_height = 17
        nav_top = 6
        rule_x = 10
        stub_x = 19
        text_x = 23
        widest = max(nav_font.measure(name) for name in OPTIONS_PAGES)
        canvas = tk.Canvas(
            nav, bg=LIGHT_LIST_BG, bd=0, highlightthickness=0, takefocus=0,
            width=text_x + widest + 13,
            height=nav_top + row_height * len(OPTIONS_PAGES) + 5)
        canvas.grid(row=0, column=0, sticky="nsew")
        canvas.configure(cursor="hand2")
        self.options_nav_canvas = canvas
        self.options_nav_metrics = (nav_top, row_height)
        self.options_nav_rows: list[tuple[int, int]] = []
        first_y = nav_top + row_height // 2
        last_y = nav_top + row_height * (len(OPTIONS_PAGES) - 1) + row_height // 2
        # Tk scales dash patterns by the display factor, so dash=(1, 1) comes
        # out as 3 px blocks here; the dots are drawn one pixel at a time to get
        # Xshell's fine 1 px guide with a 2 px gap.
        for y in range(first_y, last_y + 1, 3):
            canvas.create_line(rule_x, y, rule_x + 1, y, fill=LIGHT_DIM)
        for index, name in enumerate(OPTIONS_PAGES):
            y = nav_top + index * row_height + row_height // 2
            # The corner dot sits exactly on the guide so each row reads as a
            # small L, the way a tree branch does in Xshell.
            canvas.create_line(rule_x, y, rule_x + 1, y, fill=LIGHT_DIM)
            for x in range(rule_x + 3, stub_x + 1, 3):
                canvas.create_line(x, y, x + 1, y, fill=LIGHT_DIM)
            box = canvas.create_rectangle(
                text_x - 4, y - 7, text_x + nav_font.measure(name) + 4, y + 7,
                fill=LIGHT_LIST_BG, outline="")
            label = canvas.create_text(text_x, y, text=name, anchor="w",
                                       fill=LIGHT_FG, font="TkDefaultFont")
            self.options_nav_rows.append((label, box))
        canvas.bind("<Button-1>", self._pick_options_page)
        nav.bind("<Up>", lambda _event: self._select_options_page(
            max(0, self.options_page_index - 1)))
        nav.bind("<Down>", lambda _event: self._select_options_page(
            min(len(OPTIONS_PAGES) - 1, self.options_page_index + 1)))
        nav.bind("<Home>", lambda _event: self._select_options_page(0))
        nav.bind("<End>", lambda _event: self._select_options_page(
            len(OPTIONS_PAGES) - 1))

        # Every page sits in the same cell and is raised on top of the others:
        # switching pages never changes the dialog's size.
        holder = ttk.Frame(body)
        holder.grid(row=0, column=1, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.options_pages: dict[str, ttk.Frame] = {}
        for name in OPTIONS_PAGES:
            page = ttk.Frame(holder)
            page.grid(row=0, column=0, sticky="nsew")
            page.columnconfigure(0, weight=1)
            self.options_pages[name] = page

        self._build_options_connection(self.options_pages["Connection"])
        self._build_options_appearance(self.options_pages["Appearance"])
        self._build_options_text(self.options_pages["Text"])
        self._build_options_window(self.options_pages["Window"])

        # Show the result above the buttons: the dialog covers the log,
        # so anything written there reads as "the click did nothing".
        self.options_status = ttk.Label(
            body, text="", anchor="w", foreground=LIGHT_DIM)
        self.options_status.grid(row=1, column=0, columnspan=2, sticky="ew",
                                 pady=(10, 0))

        # Bottom row as in Git Bash's Options dialog: About on the left, and
        # Save (apply and close) / Cancel (discard and close) / Apply (apply,
        # keep the dialog open) grouped on the right.
        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._button(buttons, "About...", self._show_about).pack(side="left")
        actions = ttk.Frame(buttons)
        actions.pack(side="right")
        self._button(actions, "Save", self._save_and_close).pack(
            side="left", padx=(0, 8))
        self._button(actions, "Cancel", self._cancel_options).pack(
            side="left", padx=(0, 8))
        self.save_button = self._button(
            actions, "Apply", self._save_settings, accent=True)
        self.save_button.pack(side="left")

        win.bind("<Escape>", lambda _event: self._cancel_options())
        self.options_page_index = 0
        self._select_options_page(0)
        # Size the dialog to what its controls ask for, then keep it fixed.
        win.update_idletasks()
        width = max(720, win.winfo_reqwidth())
        win.geometry(f"{width}x{win.winfo_reqheight()}")
        win.resizable(False, False)
        self.options_win = win

    def _build_options_connection(self, page: ttk.Frame) -> None:
        """Connection page: relay host, credentials and download directory."""
        remote = self._section(page, 0, "Remote")
        # The test button sits beside the Host field: it is about the values
        # typed in this section, and the bottom row keeps only About, Save,
        # Cancel and Apply.
        self.host_entry = self._field(
            remote, 0, "Host", self.host_var, span=2)
        self.test_button = self._button(
            remote, "Test connection", self._test_connection)
        self.test_button.grid(
            row=0, column=3, sticky="w", padx=(10, 0), pady=4)
        # One setting per row: every caption sits in column 0 and its control
        # starts in column 1, so the form reads top to bottom.
        self._field(remote, 1, "Port", self.port_var, span=2)
        self._field(remote, 2, "User", self.user_var, span=2)
        self.password_entry = self._field(
            remote, 3, "Password", self.password_var, span=2, show="*")
        self._check(remote, "Show password", self.show_password_var,
                    self._toggle_password).grid(
            row=3, column=3, sticky="w", padx=(10, 0), pady=4)
        self._field(remote, 4, "Private key", self.key_var, span=2)
        self._button(remote, "Browse...", self._browse_key).grid(
            row=4, column=3, sticky="w", padx=(10, 0), pady=4)
        self._label(remote, "Backend").grid(
            row=5, column=0, sticky="w", padx=(0, 10), pady=4)
        self._choice(remote, ("auto", "paramiko", "openssh"),
                     self.backend_var).grid(
            row=5, column=1, columnspan=3, sticky="w", pady=4)
        self._hint(remote, "Password login: prefer paramiko. "
                           "Key login: auto or openssh.", 6)

        # Clone options other than the download directory (url / dest /
        # depth / branch / mode) are no longer form fields: cloning is driven
        # from the terminal with `git-relay clone ...`.
        local = self._section(page, 1, "Download directory")
        self._field(local, 0, "Directory", self.dir_var, span=2)
        self._button(local, "Browse...", self._browse_dir).grid(
            row=0, column=3, sticky="w", padx=(10, 0), pady=4)
        # Two lines: one long line made the dialog wider than its controls.
        self._hint(local, "Without a target directory, git-relay clone downloads to\n"
                          "<download directory>/<repository name>; empty means the "
                          "current directory", 1)

    def _build_options_appearance(self, page: ttk.Frame) -> None:
        """Appearance page: one knob, the prompt colour."""
        look = self._section(page, 0, "Prompt color")
        self._label(look, "Prompt color").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.prompt_color_box = ttk.Combobox(
            look, textvariable=self.prompt_color_var, state="readonly",
            width=18,
            values=[f"{name} {value}" for name, value in PROMPT_COLORS]
            + [CUSTOM_COLOR_LABEL])
        self.prompt_color_box.grid(row=0, column=1, sticky="w", pady=4)
        self.prompt_color_box.bind("<<ComboboxSelected>>",
                                   self._pick_prompt_color)
        self.prompt_color_swatch = tk.Label(
            look, text="    ", bg=self.prompt_color, relief="solid", bd=1)
        self.prompt_color_swatch.grid(
            row=0, column=2, sticky="w", padx=(10, 0), pady=4)
        self._hint(look, "Changes the prompt line, its echo lines and the caret.\n"
                          "The rest of the terminal keeps the mintty colours.", 1)

    def _build_options_text(self, page: ttk.Frame) -> None:
        """Text page: terminal font size with a live sample."""
        fonts = self._section(page, 0, "Font")
        self._label(fonts, "Size").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.font_size_box = self._size_spinbox(
            fonts, self.font_size_var, MIN_FONT_SIZE, MAX_FONT_SIZE,
            self._pick_font_size)
        self.font_size_box.grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(fonts, text=f"{MIN_FONT_SIZE}-{MAX_FONT_SIZE} pt",
                  foreground=LIGHT_DIM).grid(
            row=0, column=2, sticky="w", padx=(10, 0), pady=4)
        # A black strip so the chosen size is judged on the real background.
        self.font_preview = tk.Label(
            fonts, text="Aa Bb Cc 0123  [user@host MINGW64 ~]$ ls -la",
            bg=BG, fg=FG, anchor="w", padx=10, pady=6, font=self.mono,
            relief="solid", bd=1)
        self.font_preview.grid(row=1, column=1, columnspan=3, sticky="ew",
                               pady=(6, 4))
        self._hint(fonts, "Applies to the log, the prompt line and the status bar.\n"
                          "Changes are live; Save or Apply keeps them.", 2)

    def _build_options_window(self, page: ttk.Frame) -> None:
        """Window page: terminal size in columns and rows of characters."""
        size = self._section(page, 0, "Terminal size")
        self._label(size, "Columns").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.cols_box = self._size_spinbox(
            size, self.window_cols_var, 0, MAX_COLS, self._pick_window_size)
        self.cols_box.grid(row=0, column=1, sticky="w", pady=4)
        self._label(size, "Rows").grid(
            row=0, column=2, sticky="w", padx=(10, 10), pady=4)
        self.rows_box = self._size_spinbox(
            size, self.window_rows_var, 0, MAX_ROWS, self._pick_window_size)
        self.rows_box.grid(row=0, column=3, sticky="w", pady=4)
        self._hint(size, "Columns and rows are counted in characters.\n"
                          f"0 x 0 means the default window "
                          f"({DEFAULT_WIN_WIDTH} x {DEFAULT_WIN_HEIGHT}).", 1,
                   span=4)

    def _size_spinbox(self, parent: tk.Widget, variable: tk.StringVar,
                      minimum: int, maximum: int,
                      command) -> ttk.Spinbox:
        """Create a size box that applies on the arrows, Enter and focus loss."""
        box = ttk.Spinbox(parent, from_=minimum, to=maximum, increment=1,
                          width=6, textvariable=variable, command=command)
        box.bind("<Return>", lambda _event: command())
        box.bind("<FocusOut>", lambda _event: command())
        return box

    def _select_options_page(self, index: int | None = None) -> None:
        """Highlight one page in the list on the left and raise its panel."""
        if index is not None:
            self.options_page_index = max(
                0, min(len(OPTIONS_PAGES) - 1, int(index)))
        for position, rows in enumerate(self.options_nav_rows):
            selected = position == self.options_page_index
            # Only the name sits in the box: the dotted rule keeps the panel
            # colour, exactly as in mintty's own options dialog.
            self.options_nav_canvas.itemconfigure(
                rows[1],
                fill=LIGHT_SELECT if selected else self.options_bg)
        self.options_pages[OPTIONS_PAGES[self.options_page_index]].tkraise()

    def _pick_options_page(self, event) -> None:
        """Switch to the page whose row was clicked in the dotted list."""
        top, row_height = self.options_nav_metrics
        index = (event.y - top) // row_height
        if 0 <= index < len(OPTIONS_PAGES):
            self._select_options_page(int(index))
            self.options_nav.focus_set()

    @staticmethod
    def _set_window_icon(window: tk.Tk | tk.Toplevel) -> None:
        """Give a window the app icon; a missing icon must never stop startup."""
        icon = _icon_path()
        if icon is None:
            return
        try:
            window.iconbitmap(str(icon))
        except tk.TclError:
            pass

    def _show_options(self) -> None:
        """Reveal the hidden Options dialog on the page shown last."""
        self._set_options_status(self._options_status_hint(), neutral=True)
        self._select_options_page()
        self.options_win.deiconify()
        self.options_win.lift()
        self.options_win.focus_force()
        if OPTIONS_PAGES[self.options_page_index] == "Connection":
            self.host_entry.focus_set()
        else:
            self.options_nav.focus_set()

    def _hide_options(self) -> None:
        """Withdraw the dialog and hand focus back to the command entry."""
        self.options_win.withdraw()
        self.cmd_entry.focus_set()

    def _options_status_hint(self) -> str:
        """Neutral hint shown at the bottom of the Options dialog."""
        # The config path is left to the About window: here it pushed this
        # line past the dialog's right edge.
        return ("Save applies and closes    ·    Apply applies without closing"
                "    ·    Cancel discards your changes")

    def _set_options_status(self, text: str, error: bool = False,
                            neutral: bool = False) -> None:
        """Write a result line inside the dialog (green/red/grey)."""
        color = LIGHT_DIM if neutral else (LIGHT_ERROR if error else LIGHT_OK)
        try:
            self.options_status.configure(text=text, foreground=color)
        except tk.TclError:
            pass

    def _cancel_options(self) -> None:
        """Discard unsaved edits, restore config values, and hide the dialog."""
        # Discard edits that were never applied: go back to what is in memory.
        self._fill_fields_from_memory()
        self._hide_options()

    # ---------- Command line ----------

    def _run_command(self, event=None):
        """Echo, record and execute the line typed at the prompt."""
        line = self.cmd_var.get().strip()
        if not line:
            return "break"
        self.cmd_var.set("")

        echo = line
        if line.lower().startswith("set password"):
            # Mask the secret in the echoed prompt line.
            echo = "set password ***"
        self._append(f"{self.prompt_var.get()} {echo}\n")
        self.history.append(line)
        self.history_pos = len(self.history)

        if line.startswith("!"):
            # A leading bang forces the raw shell, bypassing built-ins.
            self._run_shell(line[1:].strip())
            return "break"
        if line.startswith("|"):
            # A leading pipe carries shell syntax that _split_args cannot model.
            self._run_shell(line)
            return "break"

        try:
            parts = _split_args(line)
        except ValueError as exc:
            self._append(f"parse error: {exc}\n")
            return "break"
        if not parts:
            return "break"
        self._dispatch(parts, line)
        return "break"

    def _dispatch(self, parts: list[str], line: str = "") -> None:
        """Route a parsed command to a built-in handler or pass it to the shell."""
        cmd = parts[0].lower()
        args = parts[1:]
        # Commands that touch no remote state stay usable while a task runs.
        read_only = {"help", "?", "clear", "cls", "config", "options",
                     "settings", "exit", "quit", "about", "pwd"}
        self._reset_stale_state()
        if self.running and cmd not in read_only:
            self._refuse_busy()
            return

        if cmd in ("help", "?"):
            self._help()
        elif cmd in ("clear", "cls"):
            self._clear_log()
        elif cmd in ("check", "test"):
            self._test_connection()
        elif cmd == "clone":
            if args:
                self.url_var.set(args[0])
            elif not self.url_var.get().strip():
                self._append("[git-relay] error: usage: clone <url> [dest]\n")
                return
            if len(args) > 1:
                self.dest_var.set(args[1])
            self._start_clone()
        elif cmd in ("fetch", "pull", "push"):
            self._start_sync(cmd)
        elif cmd == "cd":
            if args and (len(args) > 1
                         or any(ch in line for ch in "&|;<>")):
                # More commands follow cd, so run the whole line in the shell
                # and read PWD back.
                self._run_shell(line)
            else:
                self._cmd_cd(args)
        elif cmd == "pwd":
            self._append(_windows_to_msys(self.cwd) + "\n")
        elif cmd == "set":
            self._cmd_set(args)
        elif cmd == "config":
            self._print_config()
        elif cmd == "save":
            self._save_settings()
        elif cmd in ("options", "settings"):
            self._show_options()
        elif cmd in ("shell", "sh", "exec"):
            target = " ".join(parts[1:]) if args else ""
            if not target:
                self._append("[git-relay] error: usage: shell <command>\n")
            else:
                self._run_shell(target)
        elif cmd in ("exit", "quit"):
            self._on_close()
        elif cmd == "about":
            self._append(
                f"git-relay {VERSION} - clone Git repositories through a "
                "remote Linux host\n")
        elif cmd in ("git-relay", "git_relay"):
            # The terminal's official entry point: same subcommands as the CLI.
            self._git_relay(args, line)
        else:
            self._run_shell(line or " ".join(parts))

    def _cmd_cd(self, args: list[str]) -> None:
        """Implement cd with ~, cd - and dest syncing when a repo is entered."""
        target_text = args[0] if args else str(Path.home())
        if target_text == "-":
            destination = self.prev_cwd
        elif target_text.startswith("~"):
            destination = Path.home() / target_text[1:].lstrip("/\\")
        else:
            raw = _msys_to_windows(target_text)
            candidate = Path(raw)
            destination = candidate if candidate.is_absolute() else self.cwd / candidate
        try:
            resolved = destination.resolve()
        except OSError:
            resolved = destination
        if not resolved.is_dir():
            self._append(f"cd: {target_text}: No such directory\n")
            return
        if resolved != self.cwd:
            self.prev_cwd = self.cwd
            self.cwd = resolved
            self._refresh_prompt()
        # Entering a repo also sets dest so fetch/pull/push work straight away.
        if (resolved / ".git").exists():
            self.dest_var.set(str(resolved))

    def _short_cwd(self) -> str:
        """Render the working directory relative to home for the prompt."""
        home = Path.home()
        try:
            relative = self.cwd.relative_to(home)
        except ValueError:
            return _windows_to_msys(self.cwd)
        text = relative.as_posix()
        return "~" if text in ("", ".") else f"~/{text}"

    def _refresh_prompt(self) -> None:
        """Rebuild the prompt text from user, host, directory and run state."""
        user = self.user_var.get().strip()
        host = self.host_var.get().strip()
        who = f"{user}@{host}" if user and host else "user@win11"
        prompt = f"[{who} MINGW64 {self._short_cwd()}]$"
        if self.running or self.shell_running:
            # An idle-looking prompt invites commands that would be refused,
            # so the busy state is spelled out where the user is looking.
            prompt += f" (running {self._elapsed()}s · Ctrl+C to interrupt)"
        self.prompt_var.set(prompt)

    def _elapsed(self) -> int:
        """Return whole seconds since the current task or shell command began."""
        started = self.shell_started if self.shell_running else self._task_started
        if not started:
            return 0
        return int(time.monotonic() - started)

    # ---------- External shell ----------

    def _run_shell(self, command: str) -> None:
        """Run a raw shell command on a worker thread, streaming output into the log."""
        if not command:
            return
        self._reset_stale_state()
        if self.running or self.shell_running:
            self._refuse_busy()
            return

        command = _inject_progress(command)
        self.shell_running = True
        self.shell_command = command
        self.shell_started = time.monotonic()
        self.shell_pending = ""
        self.shell_progress = ""
        self.status_tick = 0.0
        self.status_var.set(f"shell: {command[:40]}")
        self._refresh_prompt()
        argv = _shell_argv(self.shell_kind, self.shell_exe, command)
        kwargs = dict(
            cwd=str(self.cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
        )
        if os.name == "nt":
            # Avoid flashing a console window for every child process.
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000)

        def worker() -> None:
            """Pump the child's stdout into the shell queue until it exits."""
            try:
                proc = subprocess.Popen(argv, **kwargs)
            except OSError as exc:
                self.shell_queue.put(
                    ("error", f"cannot start the shell: {exc}"))
                return
            self._shell_proc = proc
            decoder = codecs.getincrementaldecoder(self.shell_encoding)(
                errors="replace")
            try:
                assert proc.stdout is not None
                # Drain whatever bytes are already available regardless of
                # buffering; otherwise git's "\r" progress only reaches the UI
                # at the next newline and still looks frozen.
                while True:
                    raw = proc.stdout.read(4096)
                    if not raw:
                        break
                    text = decoder.decode(raw)
                    if text:
                        self.shell_queue.put(("out", text))
                tail = decoder.decode(b"", True)
                if tail:
                    self.shell_queue.put(("out", tail))
                code = proc.wait()
            except Exception as exc:  # interruptions and broken pipes land here
                self.shell_queue.put(
                    ("error", f"{type(exc).__name__}: {exc}"))
                return
            finally:
                self._shell_proc = None
            self.shell_queue.put(("end", code))

        # The thread only enqueues; the Tk loop drains the queue in _poll_shell.
        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()
        self.root.after(60, self._poll_shell)

    def _feed_shell_output(self, text: str) -> None:
        """Consume output with terminal semantics: "\\n" logs, "\\r" overwrites."""
        data = self.shell_pending + text
        self.shell_pending = ""
        start = 0
        index = 0
        length = len(data)
        while index < length:
            char = data[index]
            if char == "\n":
                self._emit_shell_segment(data[start:index], "\n")
                index += 1
                start = index
            elif char == "\r":
                if index + 1 >= length:
                    # Probably a "\r\n" split across chunks; keep it with the
                    # following text and decide once the next block arrives.
                    break
                if data[index + 1] == "\n":
                    self._emit_shell_segment(data[start:index], "\n")
                    index += 2
                else:
                    self._emit_shell_segment(data[start:index], "\r")
                    index += 1
                start = index
            else:
                index += 1
        if start < length:
            self.shell_pending = data[start:]

    def _emit_shell_segment(self, body: str, terminator: str) -> None:
        """Handle one finished segment: log it, sync cwd, or update progress."""
        if CWD_MARK in body:
            head, _, tail = body.partition(CWD_MARK)
            if head.strip():
                self._append(head if head.endswith("\n") else head + "\n")
            self._sync_cwd(tail.strip())
            return
        if terminator == "\r":
            # Progress line: refresh the status bar only. Logging every redraw
            # would scroll the real output away within seconds.
            if body.strip():
                self.shell_progress = body.strip()
                self._update_shell_status()
            return
        self.shell_progress = ""
        self._append(body + "\n")

    def _update_shell_status(self) -> None:
        """Refresh the status bar with progress or elapsed time."""
        elapsed = int(time.monotonic() - self.shell_started)
        if self.shell_progress:
            self.status_var.set(f"{self.shell_progress}  ·  {elapsed}s")
        else:
            self.status_var.set(f"running {elapsed}s  ·  {self.shell_command[:48]}")

    def _poll_shell(self) -> None:
        """Drain shell output on the Tk event loop and detect completion."""
        try:
            self._drain_shell()
        except Exception as exc:
            # A dead poll loop would never reschedule itself, leaving the run
            # flags set and every later command silently refused.
            self._append(
                f"[git-relay] error: output handling failed: {type(exc).__name__}: {exc}\n")
            self.status_var.set("failed")
            self._finish_run_state()

    def _finish_run_state(self) -> None:
        """Release every run flag and re-enable the buttons after a failure."""
        self.shell_running = False
        self._relay_active = False
        self.running = False
        self.shell_progress = ""
        self._shell_proc = None
        self._set_buttons(True)
        self._refresh_prompt()

    def _drain_shell(self) -> None:
        """Consume queued shell events; reschedule the poll while work remains."""
        finished = False
        failed = False
        while True:
            try:
                kind, payload = self.shell_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "out":
                self._feed_shell_output(str(payload))
            elif kind == "error":
                self._error(str(payload))
                failed = True
                finished = True
            else:
                finished = True
                if self.shell_pending:
                    self._append(self.shell_pending + "\n")
                    self.shell_pending = ""
                if payload not in (0, None):
                    self._append(f"[exit {payload}]\n")
        if finished:
            self.shell_running = False
            self.shell_progress = ""
            self._refresh_prompt()
            if self._relay_active:
                self._relay_active = False
                self.running = False
                self._set_buttons(True)
                ok = not failed and payload in (0, None)
                self.status_var.set(
                    self._pending_success if ok else "failed")
                self._refresh_prompt()
            elif not self.running:
                self.status_var.set("ready")
        else:
            now = time.monotonic()
            if now - self.status_tick >= 1.0:
                self.status_tick = now
                self._update_shell_status()
                self._refresh_prompt()
            self.root.after(60, self._poll_shell)

    def _sync_cwd(self, value: str) -> None:
        """Adopt the directory echoed by the shell and refresh the prompt."""
        if not value:
            return
        path = Path(_msys_to_windows(value))
        try:
            if not path.is_dir():
                return
            resolved = path.resolve()
        except OSError:
            return
        if resolved != self.cwd:
            self.prev_cwd = self.cwd
            self.cwd = resolved
            self._refresh_prompt()
        if (resolved / ".git").exists():
            self.dest_var.set(str(resolved))

    def _interrupt_shell(self) -> bool:
        """Kill the running shell process tree, returning False when nothing runs."""
        proc = self._shell_proc
        if proc is None or proc.poll() is not None:
            return False
        if os.name == "nt":
            try:
                # /T kills descendants too, since bash spawns git and ssh as children.
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW",
                                           0x08000000), timeout=10)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        else:
            try:
                proc.terminate()
            except Exception:
                pass
        return True

    def _cmd_set(self, args: list[str]) -> None:
        """Implement set: print or update a single configuration field."""
        settable = {
            "host": self.host_var, "port": self.port_var,
            "user": self.user_var, "password": self.password_var,
            "key": self.key_var, "backend": self.backend_var,
            "url": self.url_var, "dest": self.dest_var,
            "depth": self.depth_var, "branch": self.branch_var,
            "mode": self.mode_var,
            "dir": self.dir_var, "download-dir": self.dir_var,
            "download_dir": self.dir_var,
        }
        if not args:
            self._print_config()
            return
        key = args[0].lower()
        if key in settable:
            var = settable[key]
            if len(args) == 1:
                value = var.get()
                shown = "***" if key == "password" and value else value
                self._append(f"{key} = {shown or '(unset)'}\n")
                return
            var.set(" ".join(args[1:]))
            shown = "***" if key == "password" else var.get()
            self._append(f"{key} = {shown}\n")
            return
        if key in ("recurse", "recurse-submodules"):
            if len(args) == 1:
                self._append(f"recurse-submodules = {self.recurse_var.get()}\n")
                return
            self.recurse_var.set(
                args[1].lower() in ("1", "on", "true", "yes", "y"))
            self._append(f"recurse-submodules = {self.recurse_var.get()}\n")
            return
        self._append(f"unknown setting: {key}\n")

    def _print_config(self) -> None:
        """Print current settings with the password masked."""
        password = "***" if self.password_var.get() else "(unset)"
        lines = [
            f"host      = {self.host_var.get() or '(unset)'}",
            f"port      = {self.port_var.get()}",
            f"user      = {self.user_var.get() or '(unset)'}",
            f"password  = {password}",
            f"key       = {self.key_var.get() or '(unset)'}",
            f"backend   = {self.backend_var.get()}",
            f"url       = {self.url_var.get() or '(unset)'}",
            f"dest      = {self.dest_var.get() or '(unset)'}",
            f"depth     = {self.depth_var.get()}",
            f"branch    = {self.branch_var.get() or '(default)'}",
            f"recurse   = {self.recurse_var.get()}",
            f"mode      = {self.mode_var.get()}",
            f"dir       = {self.dir_var.get() or '(current directory)'}",
            f"config    = {self.config_path}",
        ]
        self._append("\n".join(lines) + "\n")

    def _help(self) -> None:
        """Print the built-in command reference."""
        self._append(
            "Built-in commands:\n"
            "  help                     show this help (bash's own help: !help)\n"
            "  check | test             test the connection to the relay host\n"
            "  clone <url> [dest]       clone a repository (dest is derived when omitted)\n"
            "  fetch | pull | push      sync an existing repository (dest)\n"
            "  cd [path]                change directory (entering a repo syncs dest; cd - works)\n"
            "  pwd                      print the working directory\n"
            "  set <key> [value]        show or change a setting\n"
            "  config                   print the current settings\n"
            "  save                     write the config file (password excluded)\n"
            "  options                  open the Options window (or right-click -> Options)\n"
            "  clear | cls              clear the screen\n"
            "  exit | quit              exit\n"
            "  shell <command>          run a command in the shell\n"
            "  git-relay <subcommand>   relay commands, same arguments as the command line\n"
            "     clone <url> [dest] [--depth N] [--branch B] "
            "[--recurse-submodules] [--jobs N] [--dry-run]\n"
            "     submodules [dest] | fetch | pull | push [dest] "
            "[--branch B] [--remote NAME] [--mode relay|direct]\n"
            "     check | config | history [N] [-n N] [--all] [--clear] [--path] | "
            "--version\n"
            "     global options: -c CONFIG  --ssh-backend auto|openssh|paramiko  "
            "--verbose\n"
            "  git clone <url>          plain git, direct connection (no relay)\n"
            "Other commands are handed to Git Bash, for example:\n"
            "  ls  ll  cat  less  grep  find  cp  mv  rm  mkdir  touch  chmod\n"
            "  git  ssh  scp  tar  unzip  curl  make  python  ps  kill  which\n"
            "  pipes and redirection work: ls -la | grep txt > out.txt\n"
            "  git clone/fetch/pull/push get --progress; progress is shown in the status bar\n"
            "  prefix a built-in name with ! to force bash, e.g. !test -f a.txt\n"
            "Settings: host port user password key backend url dest depth branch "
            "recurse mode\n"
            "Keyboard: Ctrl+O options, Ctrl+T test connection\n"
            "          Ctrl+F fetch, Ctrl+Shift+P pull, Ctrl+Shift+U push\n"
            "          Ctrl+C copy, Ctrl+Shift+V paste, Ctrl+L clear, "
            "Ctrl+Q exit\n")

    # ---------- History and clipboard ----------

    def _history_prev(self, event=None):
        """Step one entry back through the command history."""
        if not self.history:
            return "break"
        self.history_pos = max(0, self.history_pos - 1)
        self.cmd_var.set(self.history[self.history_pos])
        self.cmd_entry.icursor("end")
        return "break"

    def _history_next(self, event=None):
        """Step forward, showing an empty line once past the newest entry."""
        if not self.history:
            return "break"
        self.history_pos = min(len(self.history), self.history_pos + 1)
        if self.history_pos >= len(self.history):
            self.cmd_var.set("")
        else:
            self.cmd_var.set(self.history[self.history_pos])
        self.cmd_entry.icursor("end")
        return "break"

    def _log_clicked(self, event=None) -> None:
        """Return focus to the entry when a click left no log selection."""
        try:
            if not self.log_text.tag_ranges("sel"):
                self.cmd_entry.focus_set()
        except tk.TclError:
            pass

    def _copy_text(self, text: str) -> None:
        """Put text on the clipboard and report its length in the status bar."""
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set(f"copied {len(text)} chars")

    def _copy_selection(self) -> None:
        """Copy the log selection, else the entry selection, else the whole entry."""
        text = ""
        try:
            text = self.log_text.get("sel.first", "sel.last")
        except tk.TclError:
            pass
        if not text:
            if self.cmd_entry.selection_present():
                text = self.cmd_entry.selection_get()
            else:
                text = self.cmd_var.get()
        if not text:
            self.status_var.set("nothing to copy")
            return
        self._copy_text(text)

    def _shortcut_copy(self, event=None):
        """Ctrl+C outside the entry: copy a log selection, otherwise stay quiet."""
        try:
            text = self.log_text.get("sel.first", "sel.last")
        except tk.TclError:
            return None
        if text:
            self._copy_text(text)
        return "break"

    def _copy_or_interrupt(self, event=None):
        """Copy a selection, otherwise interrupt the shell or clear the input line."""
        try:
            text = self.log_text.get("sel.first", "sel.last")
        except tk.TclError:
            text = ""
        if text:
            self._copy_text(text)
        elif self._interrupt_shell():
            self._append("^C\n")
            self.status_var.set("interrupted")
        else:
            # Nothing selected and nothing running: behave like ^C on an empty prompt.
            self._append(f"{self.prompt_var.get()} {self.cmd_var.get()}^C\n")
            self.cmd_var.set("")
        return "break"

    def _paste_clipboard(self) -> None:
        """Insert clipboard text at the cursor in the command entry."""
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        self.cmd_entry.insert("insert", text)
        self.cmd_entry.focus_set()

    # ---------- Log output and prompt ----------

    def _write_banner(self) -> None:
        """Print the startup banner with the shell path and usage hints."""
        self._append(
            f"git-relay {VERSION} - MINGW64 terminal UI\n"
            f"shell: {self.shell_exe}\n"
            "Type a command: built-ins are listed by help, everything else goes to bash "
            "(ls / cat / grep / git / ssh ...).\n"
            "Server and clone settings: right-click -> Options.\n"
            "\n")

    @staticmethod
    def _line_tag(body: str) -> str:
        """Pick a colour tag for a log line from keywords it contains."""
        low = body.lower()
        if not body.strip():
            return "info"
        if (("MINGW64" in body and "]$" in body)
                or body.startswith("$ ")
                or body.startswith("=== ")):
            return "prompt"
        if (body.startswith(LOG_PREFIX + "error:") or "error:" in low
                or "fatal:" in low or "failed" in low
                or "traceback" in low):
            return "error"
        if ("warning" in low or body.startswith(LOG_PREFIX + "warning:")
                or "retry" in low):
            return "warn"
        if ("done" in low or "passed" in low or "saved" in low
                or "already up to date" in low or "success" in low):
            return "ok"
        if body.startswith("[gui]") or body.startswith("#"):
            return "dim"
        if body.startswith("git-relay ") and "MINGW64" in body:
            return "banner"
        if "clone:" in low or "receiving objects" in low:
            return "accent"
        return "info"

    def _append(self, text: str) -> None:
        """Append text to the log, colouring each line and trimming old output."""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        self.log_text.configure(state="normal")
        for line in normalized.splitlines(keepends=True):
            has_newline = line.endswith("\n")
            body = line[:-1] if has_newline else line
            newline = "\n" if has_newline else ""
            tag = self._line_tag(body)
            if body.startswith(LOG_PREFIX):
                self.log_text.insert("end", LOG_PREFIX, "accent")
                self.log_text.insert(
                    "end", body[len(LOG_PREFIX):] + newline, tag)
            else:
                self.log_text.insert("end", body + newline, tag)
        try:
            last_line = int(self.log_text.index("end-1c").split(".")[0])
            # Keep the buffer bounded so long-running commands cannot grow it
            # without end.
            if last_line > 3000:
                self.log_text.delete("1.0", "500.0")
        except (tk.TclError, ValueError):
            pass
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self, event=None) -> str:
        """Clear the log (Ctrl+L, clear, cls) and keep typing state intact."""
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.log_text.see("end")
        return "break"

    def _error(self, message: str) -> None:
        """Log an error line and flag the status bar as failed."""
        self._append(f"[git-relay] error: {message}\n")
        self.status_var.set("failed")

    # ---------- Config and task orchestration ----------

    def _fill_fields_from_memory(self) -> None:
        """Push the in-memory config into the Tk variables (startup and cancel)."""
        self.host_var.set(self.remote.host)
        self.port_var.set(str(self.remote.port))
        self.user_var.set(self.remote.user)
        self.password_var.set(self.remote.password)
        self.key_var.set(self.remote.key)
        self.backend_var.set(self.remote.backend)
        self.depth_var.set(str(self.options.depth))
        self.branch_var.set(self.options.branch)
        self.recurse_var.set(self.options.recurse_submodules)
        self.mode_var.set(self.git.mode)
        self._apply_prompt_color(self.config_prompt_color)
        self._apply_font_size(self.config_font_size)
        self._apply_window_size(self.config_window_cols,
                                self.config_window_rows)
        self._sync_size_vars()
        # A Linux-only value such as "/root" (the CLI default) is unusable
        # here; show it as empty rather than fail validation on every save.
        configured_dir = Path(self.options.download_dir or "").expanduser()
        usable_dir = bool(configured_dir) and configured_dir.is_absolute()
        self.dir_var.set(
            str(configured_dir) if usable_dir and self.options.download_dir
            else "")
        self._refresh_prompt()

    def _apply_config(self) -> None:
        """Fill the fields from memory and report which config file is loaded."""
        self._fill_fields_from_memory()
        if self.remote.host and self.remote.user:
            self.status_var.set(f"loaded {self.config_path}")

    def _color_label(self, color: str) -> str:
        """Name a prompt colour: preset name plus hex, or Custom plus hex."""
        for name, value in PROMPT_COLORS:
            if value.lower() == color.lower():
                return f"{name} {value}"
        return f"{CUSTOM_COLOR_LABEL} {color}"

    def _apply_prompt_color(self, color: str) -> None:
        """Paint the prompt line, its log tag and the caret in one colour."""
        self.prompt_color = color
        self.prompt_color_var.set(self._color_label(color))
        for widget in (getattr(self, "prompt_label", None),
                       getattr(self, "prompt_color_swatch", None)):
            if widget is None:
                continue
            try:
                if widget is self.prompt_label:
                    widget.configure(fg=color)
                else:
                    widget.configure(bg=color)
            except tk.TclError:
                pass
        try:
            self.cmd_entry.configure(insertbackground=color)
            self.log_text.tag_configure("prompt", foreground=color)
        except tk.TclError:
            pass

    def _apply_font_size(self, size: int) -> None:
        """Rebuild the terminal fonts at size and repaint every widget using them."""
        self.font_size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size)))
        self._setup_fonts()
        for widget, font in (
            (getattr(self, "title_label", None), self.mono_big),
            (getattr(self, "version_label", None), self.mono_small),
            (getattr(self, "window_buttons_label", None), self.mono_small),
            (getattr(self, "log_text", None), self.mono_small),
            (getattr(self, "prompt_label", None), self.mono),
            (getattr(self, "cmd_entry", None), self.mono),
            (getattr(self, "status_label", None), self.mono_small),
            (getattr(self, "status_hint_label", None), self.mono_small),
            (getattr(self, "font_preview", None), self.mono),
        ):
            if widget is None:
                continue
            try:
                widget.configure(font=font)
            except tk.TclError:
                pass
        # Re-derive the window from the character grid, but never reset a
        # window the user resized by hand (cols/rows 0 means automatic).
        if self.window_cols > 0 and self.window_rows > 0:
            self._apply_window_size(self.window_cols, self.window_rows)

    def _apply_window_size(self, cols: int, rows: int) -> None:
        """Resize the terminal window from columns and rows of characters.

        A zero pair means "automatic": the window gets the default size and the
        text widget no longer asks for a particular column count.
        """
        self.window_cols, self.window_rows = cols, rows
        try:
            if cols > 0 and rows > 0:
                self.log_text.configure(width=cols, height=rows)
                self.root.update_idletasks()
                min_w, min_h = self.root.minsize()
                # The text widget's request leaves out its own padding, the
                # scrollbar and the frame margins, so a column or two would
                # wrap. The extra margins make the column count honest.
                width = max(self.root.winfo_reqwidth() + 60, min_w)
                height = max(self.root.winfo_reqheight() + 24, min_h)
                self.root.geometry(f"{width}x{height}")
            else:
                # 1x1 removes the old request so the default geometry wins.
                self.log_text.configure(width=1, height=1)
                self.root.geometry(f"{DEFAULT_WIN_WIDTH}x{DEFAULT_WIN_HEIGHT}")
        except tk.TclError:
            pass

    def _sync_size_vars(self) -> None:
        """Push the live size settings back into the dialog's spin boxes."""
        self.font_size_var.set(str(self.font_size))
        self.window_cols_var.set(str(self.window_cols))
        self.window_rows_var.set(str(self.window_rows))

    def _pick_font_size(self, event=None) -> None:
        """Apply the font size picked in the Text page straight away."""
        try:
            size = int(self.font_size_var.get().strip())
        except ValueError:
            self.font_size_var.set(str(self.font_size))
            return
        size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, size))
        self.font_size_var.set(str(size))
        if size != self.font_size:
            self._apply_font_size(size)

    def _pick_window_size(self, event=None) -> None:
        """Apply the columns/rows picked in the Window page (0 = automatic)."""
        try:
            cols = int(self.window_cols_var.get().strip())
            rows = int(self.window_rows_var.get().strip())
        except ValueError:
            self._sync_size_vars()
            return
        cols = max(0, min(MAX_COLS, cols))
        rows = max(0, min(MAX_ROWS, rows))
        if (cols == 0) != (rows == 0):
            # Half a size cannot be honoured; treat it as automatic.
            cols = rows = 0
        self.window_cols_var.set(str(cols))
        self.window_rows_var.set(str(rows))
        if (cols, rows) != (self.window_cols, self.window_rows):
            self._apply_window_size(cols, rows)

    def _pick_prompt_color(self, event=None) -> None:
        """Apply the colour chosen in the Options drop-down."""
        choice = self.prompt_color_var.get()
        if choice == CUSTOM_COLOR_LABEL or choice.startswith(
                CUSTOM_COLOR_LABEL + " "):
            _rgb, picked = colorchooser.askcolor(
                color=self.prompt_color, parent=self.options_win,
                title="Prompt color")
            if picked:
                self._apply_prompt_color(picked.upper())
            else:
                # Cancelled: put the previous choice back in the box.
                self.prompt_color_var.set(self._color_label(self.prompt_color))
            return
        for name, value in PROMPT_COLORS:
            if choice.startswith(name + " "):
                self._apply_prompt_color(value)
                return

    def _toggle_password(self) -> None:
        """Show or mask the password entry."""
        self.password_entry.configure(
            show="" if self.show_password_var.get() else "*")

    def _browse_key(self) -> None:
        """Let the user pick a private key file."""
        initial = Path.home() / ".ssh"
        path = filedialog.askopenfilename(
            title="Select SSH private key", parent=self.options_win,
            initialdir=str(initial) if initial.is_dir() else str(Path.home()))
        if path:
            self.key_var.set(path)

    def _browse_dir(self) -> None:
        """Let the user pick the directory clones are saved under."""
        initial = Path(self.options.download_dir or "").expanduser()
        path = filedialog.askdirectory(
            title="Select download directory", parent=self.options_win,
            initialdir=(str(initial) if initial.is_dir()
                        else str(Path.home())))
        if path:
            self.dir_var.set(os.path.normpath(path))

    def _default_clone_base(self) -> Path:
        """Pick where a clone without an explicit dest lands.

        clone.download_dir is usually "/root" on the Linux CLI; on Windows
        that would resolve under the current drive root, so only configured
        paths that are absolute on Windows are honoured. Everything else
        falls back to the current directory, matching Git Bash's feel. The
        configured directory is created when missing, because the finished
        clone is renamed into place under it.
        """
        configured = (self.options.download_dir or "").strip()
        if configured:
            candidate = Path(configured).expanduser()
            if os.name != "nt" or candidate.is_absolute():
                try:
                    candidate.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise RelayError(f"cannot create the download directory {candidate}: {exc}")
                return candidate
        return self.cwd

    def _remote_from_fields(self) -> Remote:
        """Validate Remote fields, raising RelayError on bad input."""
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            raise RelayError("port must be an integer")
        remote = Remote(
            host=self.host_var.get().strip(),
            user=self.user_var.get().strip(),
            port=port,
            password=self.password_var.get(),
            key=self.key_var.get().strip(),
            backend=self.backend_var.get() or "auto",
        )
        validate_remote(remote)
        return remote

    def _options_from_fields(self) -> CloneOptions:
        """Validate clone fields, raising RelayError on bad input."""
        try:
            depth = int(self.depth_var.get().strip())
        except ValueError:
            raise RelayError("clone depth must be an integer")
        if depth < 0:
            raise RelayError("clone depth cannot be negative")
        download_dir = self.dir_var.get().strip()
        if download_dir:
            target = Path(download_dir).expanduser()
            if not target.is_absolute():
                raise RelayError(
                    f"the download directory must be an absolute path: {download_dir}")
            download_dir = str(target)
        return replace(
            self.options,
            depth=depth,
            branch=self.branch_var.get().strip(),
            recurse_submodules=bool(self.recurse_var.get()),
            download_dir=download_dir,
        )

    def _git_from_fields(self) -> GitOptions:
        """Return GitOptions carrying the mode selected in the dialog."""
        return replace(self.git, mode=self.mode_var.get() or "relay")

    def _save_settings(self) -> bool:
        """Validate and persist the config, leaving the password out; True on success."""
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
            # The password is never persisted: it lives in memory or in
            # GIT_RELAY_PASSWORD.
            save_config(self.config_path, remote, options, git,
                        self.prompt_color, self.font_size,
                        self.window_cols, self.window_rows)
        except Exception as exc:
            self._set_options_status(f"Save failed: {exc}", error=True)
            self._error(f"cannot save the settings: {exc}")
            return False
        # Publish to memory as well: on Close, _fill_fields_from_memory would
        # otherwise write the old values back and the edit would look unsaved.
        self.remote, self.options, self.git = remote, options, git
        self.config_prompt_color = self.prompt_color
        self.config_font_size = self.font_size
        self.config_window_cols = self.window_cols
        self.config_window_rows = self.window_rows
        self._refresh_prompt()
        self._set_options_status(f"Saved to {self.config_path}")
        self._append(f"[gui] settings saved (password not stored): {self.config_path}\n")
        self.status_var.set("settings saved; the password is not written to disk")
        return True

    def _save_and_close(self) -> None:
        """Save button: apply the settings and close the dialog when that worked."""
        if self._save_settings():
            self._hide_options()

    def _test_connection(self) -> None:
        """Validate the fields, then run the connection check as a background task."""
        try:
            remote = self._remote_from_fields()
        except RelayError as exc:
            # The Options dialog covers the terminal, so the log alone would
            # read as "the click did nothing": say it in a popup as well.
            self._error(f"invalid settings: {exc}")
            self._popup("Test connection failed", f"Invalid settings: {exc}", error=True)
            return
        target = f"{remote.user}@{remote.host}:{remote.port}"

        def action() -> None:
            """Run check and turn a non-zero exit into a RelayError."""
            if check(remote, self.verbose) != 0:
                raise RelayError(f"cannot connect to {target}")

        self._start_task("Test connection", action, "connection check passed",
                         notify=True, success_message=f"Connected to {target}")

    def _open_repo(self) -> None:
        """Open the project page; a missing browser must never break the app."""
        try:
            webbrowser.open(REPO_URL)
        except Exception as exc:
            self._append(f"[git-relay] error: cannot open a browser: {exc}\n")

    @staticmethod
    def _build_stamp() -> str:
        """Return the build time of the frozen exe (empty when run from source)."""
        if not getattr(sys, "frozen", False):
            return ""
        try:
            return time.strftime(
                "%Y-%m-%d %H:%M",
                time.localtime(Path(sys.executable).stat().st_mtime))
        except OSError:
            return ""

    def _about_lines(self) -> list[str]:
        """Collect the facts shown in the About window, in mintty's layout."""
        runtime = "Python " + sys.version.split()[0]
        try:
            runtime += ", Tk " + self.root.tk.call("info", "patchlevel")
        except tk.TclError:
            pass
        try:
            import paramiko
            runtime += ", Paramiko " + paramiko.__version__
        except Exception:
            pass
        stamp = self._build_stamp()
        first = "git-relay " + VERSION + " ("
        if stamp:
            first += stamp + ", "
        first += runtime + ") [" + platform.platform() + "] (PID " + str(os.getpid()) + ")"
        return [
            first,
            "\N{COPYRIGHT SIGN} " + time.strftime("%Y") + " " + AUTHOR,
            "License: not declared yet, see the project page.",
            "Icon: Git logo by Jason Long, CC BY 3.0.",
            "There is no warranty, to the extent permitted by law.",
            "",
            "Please report bugs or request enhancements through the issue",
            "tracker on the git-relay project page located at",
        ]

    def _about_image(self):
        """Load the app icon at about 32 px from the PNG entry of the .ico file."""
        icon = _icon_path()
        if icon is None:
            return None
        try:
            data = icon.read_bytes()
            count = struct.unpack_from("<H", data, 4)[0]
            for index in range(count):
                header = struct.unpack_from("<BBBBHHII", data, 6 + 16 * index)
                size, offset = header[6], header[7]
                chunk = data[offset:offset + size]
                if chunk[:4] != b"\x89PNG":
                    continue
                image = tk.PhotoImage(
                    data=base64.b64encode(chunk).decode("ascii"),
                    format="png", master=self.root)
                return image.subsample(max(1, image.width() // 32))
        except (OSError, struct.error, tk.TclError):
            pass
        return None

    def _show_about(self) -> None:
        """Show the About window: version, build, platform, author and project page."""
        try:
            if self.about_win is not None and self.about_win.winfo_exists():
                self.about_win.lift()
                self.about_win.focus_force()
                return
        except tk.TclError:
            pass
        parent = self._popup_parent()
        win = tk.Toplevel(parent)
        self.about_win = win
        win.title("About git-relay")
        self._set_window_icon(win)
        dialog_bg = ttk.Style(win).lookup("TFrame", "background") or LIGHT_BG
        win.configure(bg=dialog_bg)
        win.transient(parent)
        win.resizable(False, False)

        # Laid out like mintty's About box: icon on the left, the text block
        # on the right, a single button at the bottom right.
        body = ttk.Frame(win, padding=(14, 14, 14, 12))
        body.grid(row=0, column=0, sticky="nsew")
        image = self._about_image()
        if image is not None:
            # Tk drops an image as soon as no Python name refers to it, and a
            # label only stores the image name, so keep one here or the icon
            # shows up empty.
            win.about_image = image
            ttk.Label(body, image=image).grid(
                row=0, column=0, sticky="nw", padx=(0, 16), pady=(2, 0))
        ttk.Label(body, justify="left", text="\n".join(self._about_lines())).grid(
            row=0, column=1, sticky="nw")
        link = tk.Label(body, text=REPO_URL, bg=dialog_bg, fg="#0645AD",
                        cursor="hand2")
        link.grid(row=1, column=1, sticky="w")
        link.bind("<Button-1>", lambda _event: self._open_repo())
        self._button(body, "I see", win.destroy, accent=True).grid(
            row=2, column=0, columnspan=2, sticky="e", pady=(12, 0))
        win.bind("<Return>", lambda _event: win.destroy())
        win.bind("<Escape>", lambda _event: win.destroy())
        # Centre on the parent window, then make it modal like a message box.
        win.update_idletasks()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        x = px + (pw - win.winfo_width()) // 2
        y = py + (ph - win.winfo_height()) // 2
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()
        win.focus_force()

    def _popup_parent(self) -> tk.Misc:
        """Anchor popups to the Options dialog while it is on screen."""
        try:
            if self.options_win.winfo_viewable():
                return self.options_win
        except (tk.TclError, AttributeError):
            pass
        return self.root

    def _popup(self, title: str, message: str, error: bool = False) -> None:
        """Show a native message box; a dialog failure must never break the app."""
        try:
            show = messagebox.showwarning if error else messagebox.showinfo
            show(title, message, parent=self._popup_parent())
        except tk.TclError as exc:
            self._append(f"[git-relay] error: cannot show the dialog: {exc}\n")

    # ---------- git-relay command ----------

    def _git_relay(self, args: list[str], line: str = "") -> None:
        """Dispatch a `git-relay ...` line the way the CLI would."""
        config_override = ""
        backend = ""
        rest: list[str] = []
        index = 0
        while index < len(args):
            arg = args[index]
            if arg in ("-c", "--config"):
                index += 1
                if index >= len(args):
                    self._append("[git-relay] error: -c/--config needs a file path\n")
                    return
                config_override = args[index]
            elif arg.startswith("--config="):
                config_override = arg.split("=", 1)[1]
            elif arg == "--ssh-backend":
                index += 1
                if index >= len(args):
                    self._append("[git-relay] error: --ssh-backend needs a value\n")
                    return
                backend = args[index]
            elif arg.startswith("--ssh-backend="):
                backend = arg.split("=", 1)[1]
            elif arg == "--verbose":
                self.verbose = True
            elif arg in ("-h", "--help", "help"):
                self._append(_GIT_RELAY_USAGE)
                return
            elif arg in ("-V", "--version", "version"):
                self._append(f"git-relay {VERSION}\n")
                return
            else:
                rest.append(arg)
            index += 1

        if config_override and not self._load_config_from(config_override):
            return
        if backend:
            if backend not in ("auto", "openssh", "paramiko"):
                self._append(
                    "[git-relay] error: --ssh-backend must be auto, openssh or paramiko\n")
                return
            self.remote.backend = backend
            self.backend_var.set(backend)

        if not rest:
            self._append(_GIT_RELAY_USAGE)
            return
        sub = rest[0].lower()
        tail = rest[1:]
        if sub != "history":
            # Mirrors the CLI, which records every command except history.
            relay_history.record(args)
        if sub == "clone":
            self._relay_clone(tail)
        elif sub == "check":
            self._test_connection()
        elif sub == "config":
            self._print_config()
        elif sub == "history":
            self._show_history(tail)
        elif sub == "submodules":
            self._relay_submodules(tail)
        elif sub in ("fetch", "pull", "push"):
            self._relay_sync(sub, tail)
        elif sub == "gui":
            self._append("[git-relay] already running inside the GUI\n")
        else:
            self._append(f"[git-relay] error: unknown subcommand: {sub}\n")
            self._append(_GIT_RELAY_USAGE)

    def _load_config_from(self, path_text: str) -> bool:
        """Switch to another config file, reporting failures in the terminal."""
        path = Path(_msys_to_windows(path_text)).expanduser()
        try:
            remote, options, git = load_config(path)
        except (RelayError, OSError) as exc:
            self._error(f"failed to read the config: {exc}")
            return False
        self.remote, self.options, self.git = remote, options, git
        self.config_path = path
        self._apply_config()
        self._append(f"[git-relay] switched to config file: {path}\n")
        return True

    def _relay_clone(self, argv: list[str]) -> None:
        """Run `git-relay clone` through the relay host, refusing what it cannot do."""
        dry_run = "--dry-run" in argv
        argv = [arg for arg in argv if arg != "--dry-run"]
        try:
            parsed = _parse_clone_args(argv)
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if parsed is None:
            self._append(
                "[git-relay] error: git-relay clone does not accept these arguments; allowed: <url> [dest] "
                "--depth N --branch B --recurse-submodules --jobs N "
                "--dry-run\n"
                "       for a plain direct clone use !git clone ...\n")
            return
        if parsed["direct"]:
            self._append(
                "[git-relay] error: git-relay clone does not accept --direct; "
                "for a plain direct clone use !git clone ...\n")
            return
        if _is_local_repo_url(parsed["url"]):
            self._append(
                "[git-relay] error: a local path cannot go through the relay "
                "(the relay host cannot see it); use !git clone ...\n")
            return
        if self.running or self.shell_running:
            self._reset_stale_state()
        if self.running or self.shell_running:
            self._refuse_busy()
            return
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            if parsed["depth"] is not None:
                options.depth = parsed["depth"]
            if parsed["branch"]:
                options.branch = parsed["branch"]
            if parsed["submodules"]:
                options.recurse_submodules = True
            if parsed["jobs"] is not None:
                options.jobs = parsed["jobs"]
            url = parsed["url"]
            if parsed["dest"]:
                dest = Path(_msys_to_windows(parsed["dest"])).expanduser()
                if not dest.is_absolute():
                    dest = self.cwd / dest
            else:
                dest = resolve_dest(url, None,
                                    replace(options, download_dir=""),
                                    self._default_clone_base())
            dest = Path(os.path.abspath(dest))
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        self.dest_var.set(str(dest))
        self.url_var.set(url)
        depth = f"--depth {options.depth} " if options.depth > 0 else ""
        self._append(
            f"{LOG_PREFIX}{remote.user}@{remote.host} clones {url} "
            f"{depth}-> streaming back to {dest}\n")
        self._start_relay(
            f"clone {url}",
            lambda: clone(url, dest, remote, options, self.verbose,
                          dry_run=dry_run),
            f"clone done: {dest}")

    def _relay_submodules(self, argv: list[str]) -> None:
        """Run `git-relay submodules [dest] [--jobs N] [--dry-run]`."""
        try:
            positional, flags, unknown = _split_flags(
                argv, {"--jobs", "-j"}, {"--dry-run"})
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if unknown or len(positional) > 1:
            self._append(
                "[git-relay] error: usage: git-relay submodules [dest] [--jobs N] "
                "[--dry-run]\n")
            return
        dest = self._dest_from_arg(positional[0] if positional else "")
        if dest is None:
            return
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            jobs = flags.get("--jobs", flags.get("-j"))
            if jobs is not None:
                options.jobs = int(str(jobs))
            if options.jobs < 1:
                raise RelayError("jobs must be greater than 0")
        except (RelayError, ValueError) as exc:
            self._error(f"invalid settings: {exc}")
            return
        dry_run = bool(flags.get("--dry-run"))
        self._start_relay(
            f"submodules {dest}",
            lambda: fetch_submodules(dest, remote, options, self.verbose,
                                     dry_run),
            f"submodules done: {dest}")

    def _relay_sync(self, kind: str, argv: list[str]) -> None:
        """Run `git-relay fetch|pull|push [dest]` with the CLI's flags."""
        try:
            positional, flags, unknown = _split_flags(
                argv, {"--branch", "--remote", "--mode"}, {"--dry-run"})
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if unknown or len(positional) > 1:
            self._append(
                f"[git-relay] error: usage: git-relay {kind} [dest] [--branch B] "
                "[--remote NAME] [--mode relay|direct] [--dry-run]\n")
            return
        mode = str(flags.get("--mode", ""))
        if mode and mode not in ("relay", "direct"):
            self._append("[git-relay] error: --mode must be relay or direct\n")
            return
        dest = self._dest_from_arg(positional[0] if positional else "")
        if dest is None:
            return
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        branch = str(flags.get("--branch", "")) or self.branch_var.get().strip()
        name = str(flags.get("--remote", ""))
        dry_run = bool(flags.get("--dry-run"))
        func = {"fetch": fetch_remote, "pull": pull_remote,
                "push": push_remote}[kind]
        names = {"fetch": "fetch", "pull": "pull", "push": "push"}
        self.dest_var.set(str(dest))
        self._start_relay(
            f"{names[kind]} {dest}",
            lambda: func(dest, remote, options, git, branch=branch,
                         name=name, mode=mode, verbose=self.verbose,
                         dry_run=dry_run),
            f"{names[kind]} done: {dest}")

    def _dest_from_arg(self, text: str) -> Path | None:
        """Resolve a dest argument, falling back to dest_var then the cwd."""
        if text:
            dest = Path(_msys_to_windows(text)).expanduser()
            if not dest.is_absolute():
                dest = self.cwd / dest
        else:
            current = self.dest_var.get().strip()
            dest = Path(current).expanduser() if current else self.cwd
        dest = Path(os.path.abspath(dest))
        if not dest.exists():
            self._error(f"the local repository path does not exist: {dest}")
            return None
        return dest

    def _show_history(self, argv: list[str]) -> None:
        """Print, clear or locate the recorded command history."""
        try:
            positional, flags, unknown = _split_flags(
                argv, {"-n", "--limit"}, {"--clear", "--path", "--all"})
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if unknown or len(positional) > 1:
            self._append(
                "[git-relay] error: usage: git-relay history [N] [-n N] [--all] "
                "[--clear] [--path]\n")
            return
        path = relay_history.history_path()
        if flags.get("--path"):
            self._append(f"{path}\n")
            return
        if flags.get("--clear"):
            removed = relay_history.clear(path)
            if removed:
                self._append(
                    f"[git-relay] removed {removed} history entries: {path}\n")
            else:
                self._append("[git-relay] history is already empty\n")
            return
        limit = relay_history.DEFAULT_SHOW
        raw = positional[0] if positional else flags.get("-n", flags.get("--limit"))
        if flags.get("--all"):
            limit = 0
        elif raw is not None:
            try:
                limit = int(str(raw))
            except ValueError:
                self._append(f"[git-relay] error: expects an integer: {raw}\n")
                return
        # Newest first: the command you just looked for is at the top.
        items = relay_history.recent(limit if limit > 0 else 0, path,
                                     newest_first=True)
        if not items:
            self._append("[git-relay] no history yet, run a command first\n")
            return
        for stamp, command in items:
            self._append(f"{stamp}  git-relay {command}\n")

    def _start_clone(self) -> None:
        """Validate fields, resolve the destination, then clone in the background."""
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            url = self.url_var.get().strip()
            if not url:
                raise RelayError("the repository URL is required")
            dest_text = self.dest_var.get().strip()
            dest = resolve_dest(url, dest_text,
                                replace(options, download_dir=""),
                                self._default_clone_base())
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        self.dest_var.set(str(dest))

        def action() -> None:
            """Perform the clone; progress is reported through the log queue."""
            clone(url, dest, remote, options, self.verbose, dry_run=False)

        self._start_task("Clone", action, f"clone done: {dest}")

    def _start_sync(self, kind: str) -> None:
        """Run fetch, pull or push as a background task."""
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
            dest_text = self.dest_var.get().strip()
            # dest follows `cd` into a repo or a finished clone; with no form
            # field any more, fall back to the current directory.
            dest = (Path(dest_text).expanduser() if dest_text else self.cwd)
            dest = Path(os.path.abspath(dest))
            if not (dest / ".git").exists():
                raise RelayError(
                    f"{dest} is not a Git repository (cd into the repository first, "
                    "or pass it: git-relay fetch <dest>)")
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        branch = self.branch_var.get().strip()
        func = {"fetch": fetch_remote, "pull": pull_remote,
                "push": push_remote}[kind]
        names = {"fetch": "fetch", "pull": "pull", "push": "push"}

        def action() -> None:
            """Call the selected sync operation with the current settings."""
            func(dest, remote, options, git, branch=branch,
                 verbose=self.verbose, dry_run=False)

        self._start_task(names[kind], action, f"{names[kind]} done: {dest}")

    def _start_task(self, name: str, action, success_status: str,
                    notify: bool = False, success_message: str = "") -> None:
        """Run action on a daemon thread, funnelling its output into log_queue.

        With notify=True the outcome is also announced in a popup, together
        with the last lines the task printed.
        """
        if self.running:
            self._reset_stale_state()
        if self.running:
            self._refuse_busy()
            return
        self.running = True
        self._task_started = time.monotonic()
        self._pending_success = success_status
        self._task_name = name
        self._notify_result = notify
        self._task_output = []
        self._success_message = success_message
        self._set_buttons(False)
        self.status_var.set(f"{name} running...")
        self._refresh_prompt()
        self._append(f"\n=== {name} ===\n")
        self.log_queue = queue.Queue()
        writer = QueueWriter(self.log_queue)

        def worker() -> None:
            """Run the task with stdout/stderr redirected, then signal the Tk loop."""
            stdout, stderr = sys.stdout, sys.stderr
            sys.stdout = writer
            sys.stderr = writer
            try:
                action()
                self.log_queue.put(("done", None))
            except RelayError as exc:
                self.log_queue.put(("error", str(exc)))
            except Exception as exc:
                self.log_queue.put(("error", f"{type(exc).__name__}: {exc}"))
            finally:
                sys.stdout, sys.stderr = stdout, stderr

        # Worker output reaches the widgets only through _poll_log on the Tk event loop.
        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()
        self.root.after(100, self._poll_log)

    def _start_relay(self, name: str, action, success_status: str) -> None:
        """Run a relay task in a worker thread over the shell output pipeline.

        Sharing that pipeline means the SSH transfer's "\\r" progress is folded
        into the bottom status bar instead of scrolling the log away.
        """
        if self.running or self.shell_running:
            self._reset_stale_state()
        if self.running or self.shell_running:
            self._refuse_busy()
            return
        self.running = True
        self._relay_active = True
        self._pending_success = success_status
        self._set_buttons(False)
        self.shell_running = True
        self.shell_command = name
        self.shell_started = time.monotonic()
        self.shell_pending = ""
        self.shell_progress = ""
        self.status_tick = time.monotonic()
        self.status_var.set(f"{name} running...")
        self._refresh_prompt()
        self._append(f"\n=== {name} ===\n")
        writer = StatusWriter(self.shell_queue)

        def worker() -> None:
            stdout, stderr = sys.stdout, sys.stderr
            sys.stdout = sys.stderr = writer
            code = 0
            try:
                action()
            except RelayError as exc:
                finish_progress_line()
                writer.write(f"{LOG_PREFIX}error: {exc}\n")
                code = 1
            except Exception as exc:
                finish_progress_line()
                writer.write(
                    f"{LOG_PREFIX}error: {type(exc).__name__}: {exc}\n")
                code = 1
            finally:
                finish_progress_line()
                sys.stdout, sys.stderr = stdout, stderr
            self.shell_queue.put(("end", code))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()
        self.root.after(60, self._poll_shell)

    def _poll_log(self) -> None:
        """Drain the task queue on the Tk event loop and restore the UI when done."""
        try:
            self._drain_log()
        except Exception as exc:
            self._append(
                f"[git-relay] error: task output failed: {type(exc).__name__}: {exc}\n")
            self.status_var.set("failed")
            self._finish_run_state()

    def _drain_log(self) -> None:
        """Consume queued task output; reschedule the poll while work remains."""
        finished = False
        while True:
            try:
                item = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, tuple):
                kind, payload = item
                self._task_failed = kind == "error"
                self._result_message = str(payload)
                if self._task_failed:
                    self._error(self._result_message)
                else:
                    self.status_var.set(self._pending_success)
                finished = True
            else:
                self._append(item)
                if self._notify_result:
                    self._task_output.append(item)
        if finished:
            # Announce only after the log, status bar and buttons are settled;
            # the message box runs a nested event loop.
            announce, self._notify_result = self._notify_result, False
            self.running = False
            self._set_buttons(True)
            self._refresh_prompt()
            if announce:
                self.root.after(80, self._announce_result)
        elif self.running:
            self._refresh_prompt()
            self.root.after(100, self._poll_log)

    def _announce_result(self) -> None:
        """Pop up how the notified task ended, with its last output lines."""
        if self._task_failed:
            title = f"{self._task_name} failed"
            message = self._result_message
        else:
            title = f"{self._task_name} succeeded"
            message = self._success_message
        lines = [line.rstrip() for line in "".join(self._task_output).splitlines()
                 if line.strip()]
        if lines:
            message += "\n\n" + "\n".join(lines[-15:])
        self._popup(title, message or "Task finished", error=self._task_failed)

    def _set_buttons(self, enabled: bool) -> None:
        """Enable or disable the task buttons while a job runs."""
        state = "normal" if enabled else "disabled"
        for button in (self.test_button, self.save_button):
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _on_close(self) -> None:
        """Stop any shell, confirm once if a task runs, then destroy the window."""
        if self.shell_running:
            self._interrupt_shell()
        if self.running and not self._closing_confirmed:
            # A second close during the same task exits without asking again.
            self._closing_confirmed = True
            self.status_var.set("task still running; close again to force exit")
            self._append("\n[git-relay] warning: a task is still running; closing again will exit.\n")
            return
        self.root.destroy()


def _resolve_start_dir(start_dir: Path | str | None) -> Path:
    """Pick the directory the terminal opens in.

    The Explorer entry "Open git-relay Bash here" passes the folder that was
    right-clicked. A missing folder (it was renamed or deleted meanwhile)
    is not an error: the terminal then opens in the home directory.
    """
    home = Path.home()
    if start_dir is None:
        return home
    try:
        candidate = Path(start_dir).expanduser().resolve()
    except OSError:
        return home
    return candidate if candidate.is_dir() else home


def run_gui(
    config_path: Path | None = None,
    backend_override: str | None = None,
    verbose: bool = False,
    start_dir: Path | None = None,
) -> int:
    """Enable DPI awareness, build the root window, and run the Tk main loop."""
    enable_dpi_awareness()
    root = tk.Tk()
    RelayGUI(root, config_path or default_config_path(), backend_override,
             verbose, start_dir)
    root.mainloop()
    return 0
