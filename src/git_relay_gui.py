"""Windows 11 interface: a mintty-style terminal driving the relay engine.

The window is the whole app: commands are typed at the prompt (built-ins plus a
real Git Bash), and everything configurable lives behind the right-click menu's
Options dialog. The relay engine itself is platform-neutral and lives in the
sibling ``relay_*`` modules; the shared widget kit and the Options pages live in
``git_relay_gui_common`` and ``git_relay_gui_options``.
"""

from __future__ import annotations

import codecs
import locale
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import replace
from pathlib import Path

import tkinter as tk
from tkinter import ttk

from git_relay import build_parser
from relay_common import (
    CANCEL_EVENT,
    Cancelled,
    BRANCH_PROMPT,
    BRANCH_PROMPT_SECONDS,
    VERSION,
    version_report,
    CloneOptions,
    GitOptions,
    RelayError,
    Remote,
    config_relative_path,
    configured_sync_repo,
    finish_progress_line,
    load_config,
    profile_path,
    profiles_directory,
    resolve_dest,
)
from relay_ops import (
    clone,
    fetch_all,
    fetch_remote,
    fetch_submodules,
    list_branches,
    manage_cache,
    pull_remote,
    push_remote,
)
import relay_history
import relay_secret
import relay_traffic
from git_relay_gui_common import (
    BG,
    BLUE,
    CYAN,
    CWD_MARK,
    DIM,
    FG,
    GREEN,
    LOG_PREFIX,
    RED,
    YELLOW,
    DialogMixin,
    _mono,
    _msys_to_windows,
    _read_ui_settings,
    _windows_to_msys,
    default_config_path,
)
from git_relay_gui_options import OptionsMixin
from git_relay_i18n import tr
from git_relay_theme import theme_palette
from win_cpu import windows_cpu_summary


SHELL_OUTPUT_BATCH = 128 * 1024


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
    "--sparse": "sparse",
}


_CLONE_SWITCHES = {
    "--recurse-submodules": "submodules", "--recursive": "submodules",
    "--force": "force", "--dry-run": "dry_run",
    "--safe-replace": "safe_replace", "--select-branch": "select_branch",
}

_CLONE_OVERRIDES = {"--cache": ("cache", True), "--no-cache": ("cache", False),
                    "--resume": ("resume", True), "--no-resume": ("resume", False),
                    "--lfs": ("lfs", True), "--no-lfs": ("lfs", False)}


_CLONE_IGNORED = {
    "--single-branch", "--no-single-branch", "--progress", "--quiet", "-q",
    "--verbose", "-v", "--no-tags", "--tags",
}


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
                    "jobs": None, "submodules": False, "direct": False,
                    "force": False, "dry_run": False, "sparse": []}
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
            elif key == "sparse":
                parsed["sparse"].append(value)
            else:
                parsed["branch"] = value
        elif arg in _CLONE_SWITCHES:
            parsed[_CLONE_SWITCHES[name]] = True
        elif arg in _CLONE_OVERRIDES:
            flag, value = _CLONE_OVERRIDES[arg]
            parsed[flag] = value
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
    if parsed["force"] and parsed.get("safe_replace"):
        raise ValueError("choose either --force or --safe-replace")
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


class RelayGUI(OptionsMixin, DialogMixin):
    """Terminal-styled Tk front end that drives relay_ops on a worker thread."""

    def __init__(
        self,
        root: tk.Tk,
        config_path: Path,
        backend_override: str | None = None,
        verbose: bool = False,
        start_dir: Path | None = None,
        base_config_path: Path | None = None,
    ) -> None:
        """Load config (tolerating failures), then build the whole widget tree."""
        self.root = root
        self.config_path = config_path
        self.base_config_path = base_config_path or config_path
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
        self._task_cancel: threading.Event | None = None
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
        self.theme = ui_settings["theme"]
        self.config_theme = self.theme
        self._theme = theme_palette(self.theme)
        self.prompt_color = ui_settings["color"]
        self.config_prompt_color = self.prompt_color
        self.font_size = ui_settings["font_size"]
        self.config_font_size = self.font_size
        self.window_cols = ui_settings["cols"]
        self.config_window_cols = self.window_cols
        self.window_rows = ui_settings["rows"]
        self.config_window_rows = self.window_rows
        self.right_click_copy_paste = ui_settings["right_click_copy_paste"]
        self.force_clone = ui_settings["force_clone"]
        self.config_window_opacity = ui_settings["window_opacity"]
        try:
            self.remote, self.options, self.git = load_config(config_path)
        except Exception as exc:
            self.remote, self.options, self.git = (
                Remote(), CloneOptions(), GitOptions())
            self.startup_error = str(exc)
        if not self.remote.password:
            # A password saved from the Options dialog is stored encrypted
            # beside the config, never inside it.
            self.remote.password = relay_secret.load_password(config_path)
        if backend_override:
            self.remote.backend = backend_override

        self._setup_fonts()
        self._build_vars()
        self._build()
        self.about_win: tk.Toplevel | None = None
        self._build_menu()
        self._build_options()
        self._apply_config()
        # Started inside a repository ("Open Git-relay Bash here" on a repo folder):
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
            self.status_var.set(tr("failed"))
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
        self._task_cancel = None
        self._set_buttons(True)
        self._append("[git-relay] the previous task had finished but the UI was not reset; recovered\n")
        self._refresh_prompt()
        return True

    def _refuse_busy(self) -> None:
        """Tell the user a task is still running, in the log and the status bar."""
        self._append("[git-relay] warning: a task is still running, wait for it to finish (Ctrl+C interrupts)\n")
        self.status_var.set(tr("task running · Ctrl+C to interrupt"))

    # ---------- Fonts and state variables ----------
    def _setup_fonts(self) -> None:
        """Cache the configured font size and the smaller terminal font."""
        self.mono = _mono(self.font_size)
        self.mono_small = _mono(max(self.font_size - 1, 7))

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
        self.clone_cache_var = tk.BooleanVar(value=self.options.cache)
        self.clone_resume_var = tk.BooleanVar(value=self.options.resume)
        self.traffic_budget_var = tk.StringVar(value="0")
        self.traffic_budget_unit_var = tk.StringVar(value="GiB")
        self.repo_dir_var = tk.StringVar()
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
        self.right_click_copy_paste_var = tk.BooleanVar(value=self.right_click_copy_paste)
        self.force_clone_var = tk.BooleanVar(value=self.force_clone)
        self.status_var = tk.StringVar(value=tr("ready"))
        self.cmd_var = tk.StringVar()
        self.history: list[str] = []
        self.history_pos = 0
        # While a one-line question waits for an answer, the prompt shows its
        # hint instead of the usual "[user@host MINGW64 dir]$" and the next
        # typed line goes to this callback rather than to the shell.
        self.pending_prompt = None
        self.pending_history = None
        self.prompt_timer: str | None = None
        self.prompt_deadline = 0.0
        self.prompt_hint = ""
        self._prompt_busy = False
        # Command names Tab can complete to; built on first use because it
        # means walking PATH.
        self._completion_cache: list[str] | None = None

    # ---------- Main window: terminal only ----------
    def _build(self) -> None:
        """Build the terminal-style window with log, prompt line and status bar."""
        theme = self._theme
        bg, fg = theme["bg"], theme["fg"]
        self.root.title(f"MINGW64 {self._short_cwd()} - git-relay {VERSION}")
        self._set_window_icon(self.root)
        self.root.geometry("900x560")
        self.root.minsize(720, 420)
        self.root.configure(bg=bg)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        outer = tk.Frame(self.root, bg=bg, padx=6, pady=6)
        outer.grid(row=0, column=0, sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        self.outer_frame = outer

        log_wrap = tk.Frame(outer, bg=bg)
        log_wrap.grid(row=0, column=0, sticky="nsew")
        log_wrap.columnconfigure(0, weight=1)
        log_wrap.rowconfigure(0, weight=1)
        self.log_wrap = log_wrap

        self.log_text = tk.Text(
            log_wrap, wrap="char", state="disabled",
            bg=bg, fg=fg, font=self.mono_small,
            insertbackground=self.prompt_color,
            selectbackground=theme["selection_bg"],
            selectforeground=theme["selection_fg"],
            relief="flat", bd=0, highlightthickness=0,
            padx=0, pady=2, spacing1=1, spacing3=1)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scrollbar = tk.Scrollbar(
            log_wrap, orient="vertical", command=self.log_text.yview,
            bg=theme["scrollbar_bg"], troughcolor=theme["scrollbar_trough"],
            activebackground=theme["scrollbar_active"],
            relief="flat", bd=0, highlightthickness=0, width=10)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log_scrollbar = scrollbar
        horizontal = tk.Scrollbar(
            log_wrap, orient="horizontal", command=self.log_text.xview,
            bg=theme["scrollbar_bg"], troughcolor=theme["scrollbar_trough"],
            activebackground=theme["scrollbar_active"],
            relief="flat", bd=0, highlightthickness=0, width=10)
        self.log_hscrollbar = horizontal

        def update_horizontal(first: str, last: str) -> None:
            horizontal.set(first, last)
            if float(first) > 0 or float(last) < 1:
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()

        self.log_text.configure(yscrollcommand=scrollbar.set, xscrollcommand=update_horizontal)
        self.log_text.tag_configure("single_line", wrap="none")
        for name, color in (
            ("prompt", self.prompt_color), ("info", fg), ("dim", theme["dim"]),
            ("accent", theme["accent"]), ("ok", theme["ok"]), ("warn", theme["warn"]),
            ("error", theme["error"]), ("banner", theme["banner"]),
        ):
            self.log_text.tag_configure(name, foreground=color)
        self.log_text.bind("<ButtonRelease-1>", self._log_clicked)
        self.log_text.bind("<MouseWheel>", self._log_wheel)
        self.log_text.bind("<Control-c>", self._copy_or_interrupt)

        cmd_bar = tk.Frame(self.log_text, bg=bg)
        cmd_bar.grid_propagate(False)
        cmd_bar.columnconfigure(1, weight=1)
        self.cmd_bar = cmd_bar
        self.prompt_label = tk.Label(
            cmd_bar, textvariable=self.prompt_var, bg=bg,
            fg=self.prompt_color, font=self.mono_small,
            bd=0, highlightthickness=0, padx=0, pady=0)
        self.prompt_label.grid(row=0, column=0, sticky="w")
        self.cmd_entry = tk.Entry(
            cmd_bar, textvariable=self.cmd_var,
            bg=bg, fg=fg, font=self.mono_small,
            insertbackground=self.prompt_color, insertwidth=6,
            insertborderwidth=0,
            selectbackground=theme["selection_bg"],
            selectforeground=theme["selection_fg"],
            relief="flat", bd=0, highlightthickness=0)
        self.cmd_entry.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self.cmd_entry.bind("<Return>", self._run_command)
        self.cmd_entry.bind("<KP_Enter>", self._run_command)
        self.cmd_entry.bind("<Up>", self._history_prev)
        self.cmd_entry.bind("<Down>", self._history_next)
        self.cmd_entry.bind("<Control-c>", self._copy_or_interrupt)
        self.cmd_entry.bind("<Tab>", self._tab_complete)
        self.output_cursor = tk.Frame(cmd_bar, bg=self.prompt_color, width=6)
        for widget in (cmd_bar, self.prompt_label, self.cmd_entry, self.output_cursor):
            widget.bind("<MouseWheel>", self._log_wheel)
        self.prompt_label.bind("<Button-1>", lambda event: self._focus_prompt())

        self.log_text.configure(state="normal")
        self.log_text.window_create("end", window=cmd_bar)
        self.log_text.configure(state="disabled")
        self.log_text.bind("<Configure>", self._size_prompt_line)
        self.cmd_var.trace_add("write", self._reveal_prompt)

        status = tk.Frame(outer, bg=bg)
        status.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        self.status_bar = status
        self.status_label = tk.Label(
            status, textvariable=self.status_var, bg=bg, fg=fg,
            font=self.mono_small, bd=0, highlightthickness=0, padx=0)
        self.status_label.pack(side="left")
        self.status_hint_label = tk.Label(
            status, text=tr("Ctrl+O: Options  ·  Title bar right-click: Menu"),
            bg=bg, fg=theme["dim"], font=self.mono_small)
        self.status_hint_label.pack(side="right")

    # ---------- Context menu (native light menu) ----------
    def _build_menu(self) -> None:
        """Build the right-click menu and bind its keyboard shortcuts."""
        # No custom colours: the native theme paints a standard light popup menu.
        # The accelerator strings are display only: _bind_shortcuts below does
        # the actual key handling, so the menu can stay short and readable.
        self.menu = tk.Menu(self.root, tearoff=0)
        # Labels follow the language chosen in the installer, so the entries
        # that grey out while a task runs are remembered by index, never by
        # their wording.
        self._menu_task_entries: list[int] = []
        entries = (
            (tr("Options..."), self._show_options, "Ctrl+O", False),
            None,
            (tr("Test connection"), self._test_connection, "Ctrl+T", True),
            (tr("Fetch"), lambda: self._start_sync("fetch"), "Ctrl+F", True),
            (tr("Pull"), lambda: self._start_sync("pull"), "Ctrl+Shift+P", True),
            (tr("Push"), lambda: self._start_sync("push"), "Ctrl+Shift+U", True),
            None,
            (tr("Copy"), self._copy_selection, "Ctrl+C", False),
            (tr("Cancel task"), self._cancel_active_task, "", False),
            (tr("Paste"), self._paste_clipboard, "Ctrl+Shift+V", False),
            (tr("Clear"), self._clear_log, "Ctrl+L", False),
            None,
            (tr("Exit"), self._on_close, "Ctrl+Q", False),
        )
        for entry in entries:
            if entry is None:
                self.menu.add_separator()
                continue
            label, command, accelerator, task = entry
            self.menu.add_command(label=label, command=command,
                                  accelerator=accelerator)
            if task:
                self._menu_task_entries.append(self.menu.index("end"))

        self.root.bind("<Button-3>", self._popup_menu)
        for widget in (self.log_text, self.cmd_bar, self.prompt_label,
                       self.cmd_entry, self.output_cursor):
            widget.bind("<Button-3>", self._right_click)
            widget.bind("<Shift-Button-3>", self._popup_menu)
        self._bind_title_bar_menu()
        self._bind_shortcuts()

    def _bind_title_bar_menu(self) -> None:
        """Route right-clicks on the Windows caption to the terminal menu."""
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        self.root.update_idletasks()
        frame = user32.GetParent(self.root.winfo_id())
        if not frame:
            return

        wm_ncdestroy = 0x0082
        wm_ncrbuttondown, wm_ncrbuttonup = 0x00A4, 0x00A5
        htcaption = 2
        comctl32 = ctypes.windll.comctl32
        subclass_proc = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
            wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
        comctl32.SetWindowSubclass.argtypes = [
            wintypes.HWND, subclass_proc, ctypes.c_size_t, ctypes.c_size_t]
        comctl32.SetWindowSubclass.restype = wintypes.BOOL
        comctl32.RemoveWindowSubclass.argtypes = [
            wintypes.HWND, subclass_proc, ctypes.c_size_t]
        comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
        comctl32.DefSubclassProc.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        comctl32.DefSubclassProc.restype = ctypes.c_ssize_t
        pending_menu = None

        @subclass_proc
        def handle_caption(hwnd, message, hit, coords, subclass_id, _data):
            nonlocal pending_menu
            if message == wm_ncdestroy:
                comctl32.RemoveWindowSubclass(hwnd, handle_caption, subclass_id)
            elif hit == htcaption:
                if message == wm_ncrbuttondown:
                    return 0
                if message == wm_ncrbuttonup:
                    x = ctypes.c_short(coords & 0xFFFF).value
                    y = ctypes.c_short((coords >> 16) & 0xFFFF).value
                    pending_menu = (x, y)
                    return 0
            return comctl32.DefSubclassProc(hwnd, message, hit, coords)

        def show_pending_menu() -> None:
            nonlocal pending_menu
            self.root.after(25, show_pending_menu)
            if pending_menu is not None:
                x, y = pending_menu
                pending_menu = None
                self._show_menu(x, y)

        # Windows keeps the callback pointer until the frame is destroyed.
        if comctl32.SetWindowSubclass(frame, handle_caption, 1, 0):
            self._caption_menu_callback = handle_caption
            # Calling Tk inside the native window procedure can reenter Tcl
            # while Tkinter is processing the original Windows message.
            self.root.after(25, show_pending_menu)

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

    def _right_click(self, event) -> str:
        """Copy a selection or paste at the prompt when direct mode is enabled."""
        if not self.right_click_copy_paste:
            return self._popup_menu(event)
        selected = self._selected_text()
        if selected:
            self._copy_text(selected)
            self.log_text.tag_remove("sel", "1.0", "end")
            self.cmd_entry.selection_clear()
        else:
            self._paste_clipboard()
        return "break"

    def _popup_menu(self, event) -> str:
        self._show_menu(event.x_root, event.y_root)
        return "break"

    def _show_menu(self, x: int, y: int) -> None:
        """Show the context menu, greying out task actions while a task runs."""
        state = "disabled" if self.running else "normal"
        for index in self._menu_task_entries:
            try:
                self.menu.entryconfigure(index, state=state)
            except tk.TclError:
                pass
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    # ---------- Tab completion ----------
    # Commands the GUI answers itself. Kept in step with _dispatch.
    _BUILTIN_COMMANDS = (
        "help", "clear", "cls", "check", "test", "clone", "fetch", "pull",
        "push", "cd", "pwd", "set", "config", "save", "options", "settings",
        "shell", "sh", "exec", "exit", "quit", "about", "git-relay",
        "git_relay",
    ) + (("lscpu",) if os.name == "nt" else ())
    # Bash built-ins and the tools a terminal reaches for. Several of them are
    # shell built-ins with no file on PATH (cd, echo, ...), so scanning PATH
    # alone would not find them.
    _SHELL_BUILTINS = (
        "alias", "bg", "cat", "cd", "chmod", "cp", "echo", "env", "export",
        "fg", "find", "grep", "head", "history", "jobs", "kill", "less",
        "ln", "ls", "mkdir", "mv", "printf", "read", "rm", "sed", "source",
        "ssh", "tail", "tar", "test", "touch", "type", "unset", "wait",
        "wc", "which",
    )
    # Subcommands of the terminal's own entry point (see _git_relay).
    _RELAY_COMMANDS = ("branches", "cache", "check", "clone", "config", "fetch", "fetch-all", "gui", "history",
                       "profiles", "traffic",
                       "pull", "push", "submodules")

    def _completion_names(self) -> list[str]:
        """Every command name Tab completes to; built once, then cached."""
        if self._completion_cache is not None:
            return self._completion_cache
        names = set(self._BUILTIN_COMMANDS) | set(self._SHELL_BUILTINS)
        folders = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        # Git Bash ships its tools in usr\bin and mingw64\bin, which are not on
        # PATH when the GUI is started by Explorer instead of from Bash.
        if self.shell_exe:
            shell_path = Path(shutil.which(self.shell_exe)
                              or self.shell_exe).resolve()
            base = shell_path.parent
            for sub in ("../usr/bin", "../mingw64/bin", "../bin"):
                candidate = base / sub
                if candidate.is_dir():
                    folders.append(str(candidate))
        suffixes = (".exe", ".cmd", ".bat", ".com")
        for folder in folders:
            try:
                entries = os.listdir(folder)
            except OSError:
                continue
            for name in entries:
                stem, suffix = os.path.splitext(name)
                if stem and suffix.lower() in suffixes:
                    names.add(stem)
        self._completion_cache = sorted(names)
        return self._completion_cache

    def _command_candidates(self, word: str,
                            builtin_only: bool = False) -> list[str]:
        """Command names starting with the word, GUI built-ins first."""
        prefix = word.lower()
        source = self._BUILTIN_COMMANDS if builtin_only else self._completion_names()
        names = [name for name in source if name.lower().startswith(prefix)]
        builtins = set(self._BUILTIN_COMMANDS)
        # The terminal's own commands come before same-prefixed tools on PATH,
        # so "git-re" shows git-relay first instead of git-receive-pack.
        return sorted(names, key=lambda name: (name not in builtins, name.lower()))

    def _path_candidates(self, word: str) -> list[str]:
        """Files and folders matching the last path segment of the word."""
        cut = max(word.rfind("/"), word.rfind("\\"))
        head, tail = (word[:cut + 1], word[cut + 1:]) if cut >= 0 else ("", word)
        if head in ("", "./", ".\\"):
            folder = self.cwd
        else:
            raw = _msys_to_windows(head).rstrip("/\\")
            if raw.startswith("~"):
                folder = Path.home() / raw[1:].lstrip("/\\")
            else:
                candidate = Path(raw)
                folder = (candidate if candidate.is_absolute()
                          else self.cwd / candidate)
        if not folder.is_dir():
            return []
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            return []
        matches = []
        for entry in entries:
            if not entry.lower().startswith(tail.lower()):
                continue
            # Keep the separator the user typed, and add one for a folder so
            # the next Tab continues inside it.
            matches.append(head + entry + ("/" if (folder / entry).is_dir() else ""))
        return matches

    def _tab_complete(self, event=None):
        """Complete the word before the cursor: command, subcommand or path."""
        line = self.cmd_var.get()
        cursor = int(self.cmd_entry.index("insert"))
        before = line[:cursor]
        match = re.search(r"\S*$", before)
        start = match.start()
        word = match.group(0)
        words = before[:start].split()
        if not word:
            # "git-relay " with nothing typed yet: show what can follow.
            if words and words[0].lower() in ("git-relay", "git_relay") and len(words) == 1:
                self._append(f"{self.prompt_var.get()} {line}\n")
                self._list_candidates(list(self._RELAY_COMMANDS))
            return "break"
        if not words:
            # A name the GUI answers itself wins over same-prefixed tools on
            # PATH: "git-re" completes to git-relay, not git-receive-pack.
            own = self._command_candidates(word, builtin_only=True)
            candidates = own if len(own) == 1 else self._command_candidates(word)
        elif words[0].lower() in ("git-relay", "git_relay") and len(words) == 1:
            # Only right after the command name: later words are arguments.
            candidates = [name for name in self._RELAY_COMMANDS
                          if name.startswith(word.lower())]
        else:
            candidates = self._path_candidates(word)
        if not candidates:
            self.root.bell()
            return "break"
        if len(candidates) == 1:
            # A finished command word is followed by a space, ready for its
            # argument; a folder already carries its separator.
            filled = candidates[0] + ("" if candidates[0].endswith("/") else " ")
        else:
            common = os.path.commonprefix(candidates)
            if len(common) <= len(word):
                # Extending would not narrow anything down: show the choices.
                self._append(f"{self.prompt_var.get()} {line}\n")
                self._list_candidates(candidates)
                return "break"
            filled = common
        self.cmd_var.set(line[:start] + filled + line[cursor:])
        self.cmd_entry.icursor(start + len(filled))
        return "break"

    def _list_candidates(self, names: list[str]) -> None:
        """Print completion candidates in columns, like bash's Tab listing."""

        def cells(name: str) -> int:
            # CJK characters occupy two terminal cells.
            return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1
                       for ch in name)

        column = max(cells(name) for name in names) + 2
        per_row = max(1, 100 // column)
        rows = []
        for index in range(0, len(names), per_row):
            chunk = names[index:index + per_row]
            rows.append("".join(
                name + " " * max(1, column - cells(name)) for name in chunk
            ).rstrip())
        self._append("\n".join(rows) + "\n")

    # ---------- Command line ----------
    def _run_command(self, event=None):
        """Echo, record and execute the line typed at the prompt."""
        self._reveal_prompt()
        line = self.cmd_var.get().strip()
        if self.pending_prompt is not None:
            self._answer_prompt(line)
            return "break"
        self.cmd_var.set("")

        if not line:
            self._append(f"{self.prompt_var.get()}\n")
            return "break"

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

    def _ask(self, question: str, callback) -> None:
        """Show the question and start the countdown for an empty answer."""
        self.pending_prompt = callback
        self.pending_history = relay_history.take_run()
        self.prompt_hint = question.rstrip() + " "
        self.prompt_var.set(question.rstrip())
        self._set_prompt_busy(False)
        self.cmd_var.set("")
        self.cmd_entry.focus_set()
        self.prompt_deadline = time.monotonic() + BRANCH_PROMPT_SECONDS
        self._update_prompt_countdown()

    def _update_prompt_countdown(self) -> None:
        self.prompt_timer = None
        remaining = self.prompt_deadline - time.monotonic()
        if remaining <= 0:
            self._answer_prompt("")
            return
        seconds = math.ceil(remaining)
        self.prompt_var.set(f"{self.prompt_hint.rstrip(': ')} [{seconds}s]:")
        delay = max(1, math.ceil((remaining - seconds + 1) * 1000))
        self.prompt_timer = self.root.after(delay, self._update_prompt_countdown)

    def _cancel_prompt_countdown(self) -> None:
        if self.prompt_timer is not None:
            self.root.after_cancel(self.prompt_timer)
            self.prompt_timer = None

    def _answer_prompt(self, answer: str) -> None:
        """Echo the typed answer and hand it to the question waiting for it."""
        callback = self.pending_prompt
        history = self.pending_history
        hint = self.prompt_hint
        self._cancel_prompt_countdown()
        self.pending_prompt = None
        self.pending_history = None
        self.prompt_hint = ""
        self._append(f"{hint}{answer}\n")
        self.cmd_var.set("")
        self._refresh_prompt()
        with relay_history.resume(history):
            if callback is not None:
                callback(answer)

    def _dispatch(self, parts: list[str], line: str = "") -> None:
        """Route a parsed command to a built-in handler or pass it to the shell."""
        cmd = parts[0].lower()
        args = parts[1:]
        # Commands that touch no remote state stay usable while a task runs.
        read_only = {"help", "?", "clear", "cls", "config", "options",
                     "settings", "exit", "quit", "about", "pwd", "lscpu"}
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
            with relay_history.track(parts):
                self._start_clone()
        elif cmd in ("fetch", "pull", "push"):
            if args:
                with relay_history.track(parts):
                    self._relay_sync(cmd, args)
            else:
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
        elif cmd == "lscpu" and os.name == "nt" and not args:
            try:
                self._append(windows_cpu_summary())
            except (OSError, RelayError) as exc:
                self._error(f"lscpu: {exc}")
        elif cmd == "lscpu" and os.name == "nt" and args in (["-h"], ["--help"]):
            self._append("Usage: lscpu\nDisplay local Windows CPU topology, caches, NUMA, and processor features.\n")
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
        """Update the input line and rebuild the prompt from user, host and directory."""
        self._set_prompt_busy(
            (self.running or self.shell_running) and self.pending_prompt is None)
        if self.pending_prompt is not None:
            # A question owns the prompt line until it has been answered.
            return
        user = self.user_var.get().strip()
        host = self.host_var.get().strip()
        who = f"{user}@{host}" if user and host else "user@win11"
        self.prompt_var.set(f"[{who} MINGW64 {self._short_cwd()}]$")
        # Keep the task-bar title in step with the prompt, so the working
        # directory stays visible when the window is not focused.
        self.root.title(f"MINGW64 {self._short_cwd()} - git-relay {VERSION}")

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
        self.status_var.set(tr("shell: {command}").format(command=command[:40]))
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
        lines = []
        start = 0
        index = 0
        length = len(data)
        while index < length:
            char = data[index]
            if char == "\n":
                self._emit_shell_segment(data[start:index], "\n", lines)
                index += 1
                start = index
            elif char == "\r":
                if index + 1 >= length:
                    # Probably a "\r\n" split across chunks; keep it with the
                    # following text and decide once the next block arrives.
                    break
                if data[index + 1] == "\n":
                    self._emit_shell_segment(data[start:index], "\n", lines)
                    index += 2
                else:
                    self._emit_shell_segment(data[start:index], "\r", lines)
                    index += 1
                start = index
            else:
                index += 1
        if start < length:
            self.shell_pending = data[start:]
        if lines:
            self._append("".join(lines))

    def _emit_shell_segment(self, body: str, terminator: str, lines: list[str]) -> None:
        """Collect a log line, sync cwd, or update progress."""
        if CWD_MARK in body:
            head, _, tail = body.partition(CWD_MARK)
            if head.strip():
                lines.append(head + "\n")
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
        lines.append(body + "\n")

    def _update_shell_status(self) -> None:
        """Refresh the status bar with progress or elapsed time."""
        if self._task_cancel is not None and self._task_cancel.is_set():
            return
        elapsed = int(time.monotonic() - self.shell_started)
        if self.shell_progress:
            self.status_var.set(f"{self.shell_progress}  ·  {elapsed}s")
        else:
            self.status_var.set(tr("running {seconds}s  ·  {command}").format(
                seconds=elapsed, command=self.shell_command[:48]))

    def _poll_shell(self) -> None:
        """Drain shell output on the Tk event loop and detect completion."""
        try:
            self._drain_shell()
        except Exception as exc:
            # A dead poll loop would never reschedule itself, leaving the run
            # flags set and every later command silently refused.
            self._append(
                f"[git-relay] error: output handling failed: {type(exc).__name__}: {exc}\n")
            self.status_var.set(tr("failed"))
            self._finish_run_state()

    def _finish_run_state(self) -> None:
        """Release every run flag and re-enable the buttons after a failure."""
        self._cancel_active_task()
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
        chunks = []
        size = 0
        while size < SHELL_OUTPUT_BATCH:
            try:
                kind, payload = self.shell_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "out":
                chunk = str(payload)
                chunks.append(chunk)
                size += len(chunk)
                continue
            if chunks:
                self._feed_shell_output("".join(chunks))
                chunks.clear()
            if kind == "error":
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
            break
        if chunks:
            self._feed_shell_output("".join(chunks))
        if finished:
            self.shell_running = False
            self.shell_progress = ""
            self._refresh_prompt()
            if self._relay_active:
                self._relay_active = False
                self._task_cancel = None
                self.running = False
                self._set_buttons(True)
                ok = not failed and payload in (0, None)
                self.status_var.set(
                    self._pending_success if ok else tr("cancelled") if payload == 130 else tr("failed"))
                self._refresh_prompt()
            elif not self.running:
                self.status_var.set(tr("ready"))
        else:
            now = time.monotonic()
            if now - self.status_tick >= 1.0:
                self.status_tick = now
                self._update_shell_status()
                self._refresh_prompt()
            self.root.after(1 if size >= SHELL_OUTPUT_BATCH else 60, self._poll_shell)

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
            "mode": self.mode_var, "repo-dir": self.repo_dir_var,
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
            f"repo-dir  = {self.repo_dir_var.get() or '(unset)'}",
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
            "  lscpu                    show local CPU information on Windows\n"
            "  set <key> [value]        show or change a setting\n"
            "  config                   print the current settings\n"
            "  save                     write the config file (password excluded)\n"
            "  options                  open the Options window (or right-click -> Options)\n"
            "  clear | cls              clear the screen\n"
            "  exit | quit              exit\n"
            "  shell <command>          run a command in the shell\n"
            "  git-relay --help         list relay commands and options\n"
            "  git-relay COMMAND -h    show options for one relay command\n"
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
            "Ctrl+Q exit\n"
            "Tab completes a command name, a git-relay subcommand or a path;\n"
            "on an ambiguous prefix it prints the choices instead\n")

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
                self._focus_prompt()
        except tk.TclError:
            pass

    def _at_bottom(self) -> bool:
        """True when the newest output is in view (the user has not scrolled up)."""
        try:
            first, last = self.log_text.yview()
        except tk.TclError:
            return True
        return last >= 0.999

    def _log_wheel(self, event=None):
        """Scroll the log and put the caret back at the prompt.

        The entry keeps the focus while scrolling, so the caret never stays
        stranded in the output the way it does when the wheel only moves the
        Text view.
        """
        if event is not None and event.delta:
            self.log_text.yview_scroll(-1 if event.delta > 0 else 1, "units")
        self._focus_prompt()
        return "break"

    def _focus_prompt(self) -> None:
        """Give the command line the focus with the caret at the end."""
        if self._prompt_busy:
            return
        self.cmd_entry.focus_set()
        self.cmd_entry.icursor("end")

    def _set_prompt_busy(self, busy: bool) -> None:
        """Show the output cursor while a task owns the terminal."""
        if busy == self._prompt_busy:
            return
        self._prompt_busy = busy
        if busy:
            if self.root.focus_get() == self.cmd_entry:
                self.log_text.focus_set()
            self.cmd_entry.configure(state="disabled")
            self.cmd_entry.grid_remove()
            self.prompt_label.grid_remove()
            self.output_cursor.place(x=0, y=0, relheight=1)
        else:
            self.output_cursor.place_forget()
            self.cmd_entry.configure(state="normal")
            self.prompt_label.grid()
            self.cmd_entry.grid()
            if self.root.focus_get() == self.log_text:
                self._focus_prompt()

    def _copy_text(self, text: str) -> None:
        """Put text on the clipboard and report its length in the status bar."""
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set(tr("copied {count} chars").format(count=len(text)))

    def _selected_text(self) -> str:
        """Read the selected characters from the terminal output or input."""
        if self.log_text.tag_ranges("sel"):
            text = self.log_text.get("sel.first", "sel.last")
            if text:
                return text
        if self.cmd_entry.selection_present():
            first = self.cmd_entry.index("sel.first")
            last = self.cmd_entry.index("sel.last")
            return self.cmd_entry.tk.call("string", "range", self.cmd_var.get(), first, last - 1)
        return ""

    def _copy_selection(self) -> None:
        """Copy the selection, or the whole input line when nothing is selected."""
        text = self._selected_text() or self.cmd_var.get()
        if not text:
            self.status_var.set(tr("nothing to copy"))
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
        """Copy a selection, otherwise interrupt the shell or drop a question."""
        try:
            text = self.log_text.get("sel.first", "sel.last")
        except tk.TclError:
            text = ""
        if text:
            self._copy_text(text)
        elif self.pending_prompt is not None:
            # ^C at a question answers nothing: drop it, like Ctrl+C on input().
            self._append(f"{self.prompt_hint}{self.cmd_var.get()}^C\n")
            self._cancel_prompt_countdown()
            if self.pending_history is not None:
                self.pending_history.metrics.status = "cancelled"
                self.pending_history.save()
                self.pending_history = None
            self.pending_prompt = None
            self.prompt_hint = ""
            self.cmd_var.set("")
            self._refresh_prompt()
            self.status_var.set(tr("interrupted"))
        elif self._cancel_active_task():
            pass
        elif self._interrupt_shell():
            self._append("^C\n")
            self.status_var.set(tr("interrupted"))
        elif not self._prompt_busy:
            # Nothing selected and nothing running: behave like ^C on an empty prompt.
            self._append(f"{self.prompt_var.get()} {self.cmd_var.get()}^C\n")
            self.cmd_var.set("")
        return "break"

    def _cancel_active_task(self) -> bool:
        if not self.running or self._task_cancel is None:
            return False
        self._task_cancel.set()
        self.status_var.set(tr("cancelling task…"))
        return True

    def _paste_clipboard(self) -> None:
        """Insert clipboard text at the cursor in the command entry."""
        if self._prompt_busy:
            return
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        self.cmd_entry.insert("insert", text)
        self.cmd_entry.focus_set()

    # ---------- Log output and prompt ----------
    def _reveal_prompt(self, *_args) -> None:
        """Bring the active input line back into view when typing resumes."""
        if self.prompt_timer is not None and self.cmd_var.get():
            self._cancel_prompt_countdown()
            self.prompt_var.set(self.prompt_hint.rstrip())
        self.log_text.see("end")

    def _size_prompt_line(self, event=None) -> None:
        """Fit the embedded input row to the text area and its font."""
        padding = self.log_text.winfo_pixels(self.log_text.cget("padx"))
        self.cmd_bar.configure(
            width=max(1, self.log_text.winfo_width() - 2 * padding),
            height=self.cmd_entry.winfo_reqheight())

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
        if body.startswith("commit ") and re.match(r"commit [0-9a-fA-F]{4,64}(?=\s|$)", body):
            return "warn"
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

    def _append(self, text: str, *, single_line: bool = False) -> None:
        """Append text to the log, colouring each line and trimming old output."""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        # Decide before inserting: the new lines change the view fractions, so
        # asking afterwards would always look like "the user scrolled up".
        follow = self._at_bottom()
        segments = []
        wrap_tags = ("single_line",) if single_line else ()
        for line in normalized.splitlines(keepends=True):
            has_newline = line.endswith("\n")
            body = line[:-1] if has_newline else line
            newline = "\n" if has_newline else ""
            tag = self._line_tag(body)
            tags = (tag, *wrap_tags)
            if body.startswith(LOG_PREFIX):
                segments.extend((LOG_PREFIX, ("accent", *wrap_tags), body[len(LOG_PREFIX):] + newline, tags))
            else:
                segments.extend((body + newline, tags))
        if not segments:
            return
        self.log_text.configure(state="normal")
        self.log_text.insert(self.cmd_bar, *segments)
        try:
            last_line = int(self.log_text.index("end-1c").split(".")[0])
            # Keep the buffer bounded so long-running commands cannot grow it
            # without end.
            if last_line > 3000:
                self.log_text.delete("1.0", f"{last_line - 2500}.0")
        except (tk.TclError, ValueError):
            pass
        # Only chase new output when the user was already at the bottom. If
        # they scrolled up to read something, leave the view where it is, like
        # a real terminal does; the status bar still shows the newest state.
        if follow:
            self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self, event=None) -> str:
        """Clear the log (Ctrl+L, clear, cls) and keep typing state intact."""
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", self.cmd_bar)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")
        return "break"

    def _error(self, message: str) -> None:
        """Log an error line and flag the status bar as failed."""
        self._append(f"[git-relay] error: {message}\n")
        self.status_var.set(tr("failed"))
        relay_history.set_result("failed")

    # ---------- git-relay command ----------
    def _git_relay(self, args: list[str], line: str = "") -> None:
        """Dispatch a `git-relay ...` line the way the CLI would."""
        config_override = ""
        profile = ""
        backend = ""
        rest: list[str] = []
        index = 0
        while index < len(args):
            arg = args[index]
            if arg == "--":
                rest.extend(args[index:])
                break
            if arg in ("-c", "--config"):
                index += 1
                if index >= len(args):
                    self._append("[git-relay] error: -c/--config needs a file path\n")
                    return
                config_override = args[index]
            elif arg.startswith("--config="):
                config_override = arg.split("=", 1)[1]
            elif arg == "--profile":
                index += 1
                if index >= len(args):
                    self._error("--profile needs a name")
                    return
                profile = args[index]
            elif arg.startswith("--profile="):
                profile = arg.split("=", 1)[1]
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
                command = rest[0].lower() if rest else ""
                self._append(build_parser(command).format_help())
                return
            elif arg in ("-V", "--version", "version"):
                self._append(version_report() + "\n")
                return
            else:
                rest.append(arg)
            index += 1

        if profile:
            base = Path(_msys_to_windows(config_override)).expanduser() if config_override else self.config_path
            try:
                config_override = str(profile_path(base, profile))
            except RelayError as exc:
                self._error(str(exc))
                return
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
            self._append(build_parser().format_help())
            return
        sub = rest[0].lower()
        tail = rest[1:]
        if sub in ("history", "traffic", "profiles"):
            self._dispatch_git_relay(sub, tail)
        else:
            with relay_history.track(args):
                self._dispatch_git_relay(sub, tail)

    def _dispatch_git_relay(self, sub: str, tail: list[str]) -> None:
        if sub == "clone":
            self._relay_clone(tail)
        elif sub == "check":
            try:
                positional, flags, unknown = _split_flags(tail, {"--repo"}, set())
                if positional or unknown:
                    raise ValueError("usage: git-relay check [--repo URL]")
                self._test_connection(str(flags.get("--repo", "")))
            except ValueError as exc:
                self._error(str(exc))
        elif sub == "config":
            self._print_config()
        elif sub == "history":
            self._show_history(tail)
        elif sub == "traffic":
            try:
                positional, flags, unknown = _split_flags(tail, {"--month", "--from", "--to"}, {"--by-repo", "--csv"})
                if positional or unknown:
                    raise ValueError("traffic takes --month or --from/--to filters")
                bounds = relay_traffic.period(flags.get("--month", ""), flags.get("--from", ""),
                                              flags.get("--to", ""))
                render = relay_traffic.export_csv if flags.get("--csv") else relay_traffic.report
                self._append(render(bounds, by_repo=bool(flags.get("--by-repo"))).rstrip("\n") + "\n")
            except (OSError, ValueError) as exc:
                self._error(str(exc))
        elif sub == "profiles":
            entries = sorted(profiles_directory(self.config_path).glob("*.toml"))
            self._append("\n".join(entry.stem for entry in entries) + "\n")
        elif sub in ("branches", "cache"):
            try:
                args = build_parser(sub).parse_args(tail)
                remote = self._remote_from_fields()
            except SystemExit:
                self._error(f"invalid arguments; see git-relay {sub} --help")
                return
            except RelayError as exc:
                self._error(str(exc))
                return
            remote_git, cache_dir = self.options.remote_git, self.git.cache_dir
            if sub == "branches":
                def action():
                    for branch in list_branches(remote, args.url, self.verbose, remote_git):
                        print(branch)
            else:
                def action():
                    print(manage_cache(remote, self.verbose, cache_dir, args.action, args.older_than, args.dry_run))
            self._start_relay(sub, action, tr("{command} done").format(command=sub))
        elif sub == "fetch-all":
            if tail not in ([], ["--dry-run"]):
                self._error("usage: git-relay fetch-all [--dry-run]")
                return
            self._start_fetch_all(bool(tail))
        elif sub == "submodules":
            self._relay_submodules(tail)
        elif sub in ("fetch", "pull", "push"):
            self._relay_sync(sub, tail)
        elif sub == "gui":
            self._append("[git-relay] already running inside the GUI\n")
        else:
            self._append(f"[git-relay] error: unknown subcommand: {sub}\n")
            self._append(build_parser().format_help())

    def _relay_clone(self, argv: list[str]) -> None:
        """Run `git-relay clone` through the relay host, refusing what it cannot do."""
        try:
            parsed = _parse_clone_args(argv)
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if parsed is None:
            self._append("[git-relay] error: unsupported clone arguments\n"
                         "       see git-relay clone --help for supported options\n")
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
            options.cache = parsed.get("cache", options.cache)
            options.resume = parsed.get("resume", options.resume)
            options.lfs = parsed.get("lfs", options.lfs)
            options.sparse = tuple(parsed["sparse"] or options.sparse)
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
        safe_replace = parsed.get("safe_replace", False)
        self._choose_clone_branch(url, dest, remote, options, parsed["dry_run"],
                                  parsed["force"] or (self.force_clone and not safe_replace),
                                  safe_replace=safe_replace, select_branch=parsed.get("select_branch", False))

    def _choose_clone_branch(self, url: str, dest: Path, remote, options,
                             dry_run: bool, force: bool, *, safe_replace: bool = False,
                             select_branch: bool = False) -> None:
        def begin(answer: str = "") -> None:
            self._begin_clone(url, dest, remote, options, dry_run, force, answer,
                              safe_replace=safe_replace)

        if options.branch or dry_run:
            begin()
        elif select_branch:
            def choose(branches: list[str]) -> None:
                self._show_branch_picker(branches, begin)
            self._start_task(tr("List branches"), lambda: list_branches(remote, url, self.verbose, options.remote_git),
                             tr("branches loaded"), on_done=choose)
        else:
            self._ask(f"{BRANCH_PROMPT}:", begin)

    def _show_branch_picker(self, branches: list[str], begin) -> None:
        win = tk.Toplevel(self.root)
        win.title(tr("Choose branch"))
        win.transient(self.root)
        win.resizable(False, False)
        frame = ttk.Frame(win, padding=12)
        frame.grid(sticky="nsew")
        choices = ttk.Combobox(frame, values=(tr("(Default branch)"), *branches),
                               state="readonly", width=36)
        choices.current(0)
        choices.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        selected = None

        def accept() -> None:
            nonlocal selected
            selected = choices.get() if choices.current() else ""
            win.destroy()

        self._button(frame, "Cancel", win.destroy).grid(row=1, column=0, sticky="e")
        self._button(frame, "Clone", accept, accent=True).grid(row=1, column=1, sticky="e")
        win.bind("<Escape>", lambda _event: win.destroy())
        win.bind("<Return>", lambda _event: accept())
        win.update_idletasks()
        win.grab_set()
        choices.focus_set()
        win.wait_window()
        if selected is None:
            relay_history.set_result("cancelled")
            self.status_var.set(tr("cancelled"))
        else:
            begin(selected)

    def _begin_clone(self, url: str, dest: Path, remote, options,
                     dry_run: bool, force: bool, branch: str, *, safe_replace: bool = False) -> None:
        """Start the relay clone once the branch question (if any) is answered."""
        if branch:
            options.branch = branch
        self.dest_var.set(str(dest))
        self.url_var.set(url)
        depth = f"--depth {options.depth} " if options.depth > 0 else ""
        self._append(
            f"{LOG_PREFIX}{remote.user}@{remote.host} clones {url} "
            f"{depth}-> streaming back to {dest}\n")
        working_dir = self.cwd
        cache_dir = self.git.cache_dir
        self._start_relay(
            f"clone {url}",
            lambda: clone(url, dest, remote, options, self.verbose,
                          dry_run=dry_run, force=force, safe_replace=safe_replace,
                          working_dir=working_dir, cache_dir=cache_dir),
            tr("clone done: {dest}").format(dest=dest))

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
            tr("submodules done: {dest}").format(dest=dest))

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
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        dest = self._sync_dest(positional[0] if positional else "", git)
        if dest is None:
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
            tr("{action} done: {dest}").format(action=names[kind], dest=dest))

    def _sync_dest(self, text: str, git: GitOptions) -> Path | None:
        """Prefer the explicit destination, then the configured sync repository."""
        if text:
            return self._dest_from_arg(text)
        configured = configured_sync_repo(git, self.config_path)
        return self._dest_from_arg(str(configured) if configured else "")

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
                argv, {"-n", "--limit"}, {"--clear", "--path", "--all", "--detail", "--details"})
        except ValueError as exc:
            self._append(f"[git-relay] error: {exc}\n")
            return
        if unknown or len(positional) > 1:
            self._append(
                "[git-relay] error: see git-relay history --help for supported options\n")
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
        detail = bool(flags.get("--detail") or flags.get("--details"))
        self._append(relay_history.format_report(items, detail=detail) + "\n", single_line=True)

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
        if not dest.is_absolute():
            dest = self.cwd / dest
        self._choose_clone_branch(url, dest, remote, options, False, self.force_clone)

    def _start_sync(self, kind: str) -> None:
        """Run fetch, pull or push as a background task."""
        with relay_history.track([kind]):
            self._start_configured_sync(kind)

    def _start_fetch_all(self, dry_run: bool = False) -> bool:
        if self.running or self.shell_running:
            self._refuse_busy()
            return False
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
            paths = [config_relative_path(repo, self.config_path) for repo in git.repositories]
            if not paths:
                raise RelayError("no batch repositories configured in git.repositories")
        except RelayError as exc:
            self._error(str(exc))
            return False
        self._start_relay("fetch-all", lambda: fetch_all(paths, remote, options, git,
                                                        verbose=self.verbose, dry_run=dry_run),
                          tr("batch fetch done"))
        return True

    def _start_configured_sync(self, kind: str) -> None:
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
        except RelayError as exc:
            self._error(f"invalid settings: {exc}")
            return
        dest = self._sync_dest("", git)
        if dest is None:
            return
        branch = self.branch_var.get().strip()
        func = {"fetch": fetch_remote, "pull": pull_remote,
                "push": push_remote}[kind]
        names = {"fetch": "fetch", "pull": "pull", "push": "push"}

        def action() -> None:
            """Call the selected sync operation with the current settings."""
            func(dest, remote, options, git, branch=branch,
                 verbose=self.verbose, dry_run=False)

        self._start_task(names[kind], action,
                         tr("{action} done: {dest}").format(action=names[kind], dest=dest))

    def _start_task(self, name: str, action, success_status: str,
                    notify: bool = False, success_message: str = "", *, on_done=None) -> None:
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
        self.status_var.set(tr("{name} running...").format(name=name))
        self._refresh_prompt()
        self._append(f"\n=== {name} ===\n")
        self.log_queue = queue.Queue()
        output = self.log_queue
        writer = QueueWriter(output)
        history = relay_history.take_run()
        cancel = self._task_cancel = threading.Event()

        def worker() -> None:
            """Run the task with stdout/stderr redirected, then signal the Tk loop."""
            stdout, stderr = sys.stdout, sys.stderr
            sys.stdout = writer
            sys.stderr = writer
            token = CANCEL_EVENT.set(cancel)
            try:
                with relay_history.resume(history):
                    result = action()
                    continuation = relay_history.take_run() if on_done else None
                completion = ("continue", (on_done, result, continuation)) if on_done else ("done", None)
            except Cancelled:
                completion = ("cancelled", None)
            except RelayError as exc:
                completion = ("error", str(exc))
            except Exception as exc:
                completion = ("error", f"{type(exc).__name__}: {exc}")
            finally:
                CANCEL_EVENT.reset(token)
                sys.stdout, sys.stderr = stdout, stderr
            output.put(completion)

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
        self.status_var.set(tr("{name} running...").format(name=name))
        self._refresh_prompt()
        self._append(f"\n=== {name} ===\n")
        writer = StatusWriter(self.shell_queue)
        history = relay_history.take_run()
        cancel = self._task_cancel = threading.Event()

        def worker() -> None:
            stdout, stderr = sys.stdout, sys.stderr
            sys.stdout = sys.stderr = writer
            code = 0
            token = CANCEL_EVENT.set(cancel)
            try:
                with relay_history.resume(history):
                    action()
            except Cancelled as exc:
                writer.write(f"{LOG_PREFIX}{exc}\n")
                code = 130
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
                CANCEL_EVENT.reset(token)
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
            self.status_var.set(tr("failed"))
            self._finish_run_state()

    def _drain_log(self) -> None:
        """Consume queued task output; reschedule the poll while work remains."""
        finished = False
        continuation = None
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
                elif kind == "cancelled":
                    self._notify_result = False
                    self.status_var.set(tr("cancelled"))
                elif kind == "continue":
                    continuation = payload
                    self.status_var.set(self._pending_success)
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
            self._task_cancel = None
            self._set_buttons(True)
            self._refresh_prompt()
            if announce:
                self.root.after(80, self._announce_result)
            if continuation is not None:
                callback, result, history = continuation
                with relay_history.resume(history):
                    callback(result)
        elif self.running:
            self._refresh_prompt()
            self.root.after(100, self._poll_log)

    def _announce_result(self) -> None:
        """Pop up how the notified task ended, with its last output lines."""
        if self._task_failed:
            title = tr("{name} failed").format(name=self._task_name)
            message = self._result_message
        else:
            title = tr("{name} succeeded").format(name=self._task_name)
            message = self._success_message
        lines = [line.rstrip() for line in "".join(self._task_output).splitlines()
                 if line.strip()]
        if lines:
            message += "\n\n" + "\n".join(lines[-15:])
        self._popup(title, message or tr("Task finished"), error=self._task_failed)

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
        if not self._cancel_active_task() and self.shell_running:
            self._interrupt_shell()
        if self.running and not self._closing_confirmed:
            # A second close during the same task exits without asking again.
            self._closing_confirmed = True
            self.status_var.set(tr("task still running; close again to force exit"))
            self._append("\n[git-relay] warning: a task is still running; closing again will exit.\n")
            return
        self._cancel_prompt_countdown()
        if self.pending_history is not None:
            self.pending_history.save()
            self.pending_history = None
        self.root.destroy()


def _resolve_start_dir(start_dir: Path | str | None) -> Path:
    """Pick the directory the terminal opens in.

    The Explorer entry "Open Git-relay Bash here" passes the folder that was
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
    profile: str | None = None,
) -> int:
    """Enable DPI awareness, build the root window, and run the Tk main loop."""
    enable_dpi_awareness()
    config_path = config_path or default_config_path()
    base_config_path = config_path
    if profile:
        config_path = profile_path(config_path, profile)
    root = tk.Tk()
    RelayGUI(root, config_path, backend_override,
             verbose, start_dir, base_config_path)
    root.mainloop()
    return 0
