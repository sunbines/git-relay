"""Shared pieces of the Windows 11 interface: palette, widget kit, dialogs.

The terminal window and the Options dialog both build on this module: it holds
the colour constants, the small ttk factory helpers, the config reader/writer
used by Options, and the About / message dialogs. The widget helpers are mixed
into :class:`git_relay_gui.RelayGUI` rather than instantiated on their own.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import re
import struct
import sys
import time
import webbrowser
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

from relay_common import (
    DEFAULT_CONFIG,
    REPO_URL,
    VERSION,
    CloneOptions,
    GitOptions,
    Remote,
)
from git_relay_i18n import tr
from git_relay_theme import DEFAULT_THEME, normalize_theme, theme_palette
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
MIN_WINDOW_OPACITY = 25
DEFAULT_WINDOW_OPACITY = 100
MIN_FONT_SIZE, MAX_FONT_SIZE = 8, 20
DEFAULT_WIN_WIDTH, DEFAULT_WIN_HEIGHT = 900, 560
MAX_COLS, MAX_ROWS = 400, 300
# Pages of the Options dialog, in display order.
OPTIONS_PAGES = ("Connection", "Directories", "Appearance", "Text", "Window", "Traffic", "Profiles", "Repositories")
LIGHT_LIST_BG = "#FFFFFF"
LIGHT_SELECT = "#CCE8FF"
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
    """Render a Windows path in MSYS form (/f/repo, or /f for a drive root)."""
    posix = path.as_posix()
    if os.name == "nt" and len(posix) > 1 and posix[1] == ":":
        posix = "/" + posix[0].lower() + posix[2:]
    # A drive root keeps a trailing separator after the drive letter ("F:/"),
    # which MSYS bash reports as /f, not /f/.
    if len(posix) > 1:
        posix = posix.rstrip("/")
    return posix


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
    """Return the [ui] settings with defaults.

    Every value is validated here: a hand-edited config must never crash the
    terminal or set a nonsensical size.
    """
    settings = {"color": GREEN, "font_size": DEFAULT_FONT_SIZE,
                "cols": 0, "rows": 0, "right_click_copy_paste": False,
                "force_clone": False,
                "window_opacity": DEFAULT_WINDOW_OPACITY,
                "theme": DEFAULT_THEME}
    try:
        data = parse_toml(path.read_text(encoding="utf-8"))
    except Exception:
        # A broken config is reported elsewhere; the prompt stays usable.
        return settings
    ui = data.get("ui") or {}
    settings["right_click_copy_paste"] = ui.get("right_click_copy_paste") is True
    settings["force_clone"] = ui.get("force_clone") is True
    settings["theme"] = normalize_theme(ui.get("theme", DEFAULT_THEME))
    opacity = ui.get("window_opacity")
    if type(opacity) is int and MIN_WINDOW_OPACITY <= opacity <= DEFAULT_WINDOW_OPACITY:
        settings["window_opacity"] = opacity
    color = str(ui.get("prompt_color", "")).strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        settings["color"] = color
    elif "prompt_color" not in ui:
        # A theme chosen without a prompt override gets its suggested prompt.
        settings["color"] = theme_palette(settings["theme"])["prompt"]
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
                rows: int = 0, *, right_click_copy_paste: bool = False,
                window_opacity: int = DEFAULT_WINDOW_OPACITY,
                force_clone: bool = False,
                theme: str = DEFAULT_THEME) -> None:
    """Persist the config file without ever writing the password to disk."""
    lines = [
        "# git-relay 配置（由图形界面保存，不包含明文密码）",
        "# 密码请在图形界面输入，或设置 GIT_RELAY_PASSWORD 环境变量。",
        "",
        "[remote]",
        f"host = {_toml_string(remote.host)}",
        f"user = {_toml_string(remote.user)}",
        f"port = {remote.port}",
        f"traffic_budget_bytes = {remote.traffic_budget_bytes}",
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
        f"cache = {str(options.cache).lower()}",
        f"resume = {str(options.resume).lower()}",
        f"resume_max_bytes = {options.resume_max_bytes}",
        "",
        "[git]",
        f"mode = {_toml_string(git.mode)}",
        f"remote = {_toml_string(git.remote)}",
        f"cache_dir = {_toml_string(git.cache_dir)}",
        f"repo_dir = {_toml_string(git.repo_dir)}",
        "repositories = [" + ", ".join(_toml_string(repo) for repo in git.repositories) + "]",
        "",
        "[ui]",
        f"prompt_color = {_toml_string(prompt_color)}",
        f"font_size = {font_size}",
        f"columns = {cols}",
        f"rows = {rows}",
        f"right_click_copy_paste = {str(right_click_copy_paste).lower()}",
        f"window_opacity = {window_opacity}",
        f"force_clone = {str(force_clone).lower()}",
        f"theme = {_toml_string(normalize_theme(theme))}",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    # Replace atomically so a crash never leaves a half-written config behind.
    os.replace(tmp, path)


class UiKitMixin:
    """ttk factory helpers shared by the terminal window and the dialogs."""

    # ---------- Native light-theme widgets used by the Options dialog ----------
    # Every caption, hint and button goes through tr() here, so a page only
    # writes the English source text and the whole dialog follows the language
    # chosen in the installer.
    def _section(self, parent: tk.Widget, row: int, title: str,
                 expand: bool = False) -> ttk.Frame:
        """Create a padded label frame laid out as a four-column form section."""
        frame = ttk.LabelFrame(parent, text=tr(title), padding=(12, 8))
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(0, minsize=0)
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(2, minsize=0)
        frame.columnconfigure(3, weight=1)
        return frame

    def _label(self, parent: tk.Widget, text: str,
               color: str | None = None) -> ttk.Label:
        """Create a left-aligned label in the light dialog palette."""
        return ttk.Label(parent, text=tr(text), foreground=color or LIGHT_FG,
                         anchor="w")

    def _hint(self, parent: tk.Widget, text: str, row: int,
              column: int = 0, span: int = 4) -> None:
        """Place a dimmed helper line that wraps to the dialog width."""
        label = ttk.Label(parent, text=tr(text), foreground=LIGHT_DIM,
                          justify="left", wraplength=420)
        label.grid(row=row, column=column, columnspan=span, sticky="w",
                   pady=(2, 2))
        hints = getattr(self, "_option_hints", None)
        if hints is not None:
            hints.append(label)

    def _entry(self, parent: tk.Widget, var: tk.StringVar,
               width: int | None = None, show: str | None = None) -> ttk.Entry:
        """Create an entry bound to var, optionally sized or masked."""
        # A width of one character lets the grid column decide the real width,
        # so the form shrinks and grows with the dialog instead of forcing a
        # horizontal scrollbar on scaled Windows displays.
        entry = ttk.Entry(parent, textvariable=var, width=width or 1)
        if show:
            entry.configure(show=show)
        return entry

    def _field(self, parent: tk.Widget, row: int, label: str,
               var: tk.StringVar, *, span: int = 1, width: int | None = None,
               show: str | None = None, col: int = 0,
               entry_col: int = 1) -> ttk.Entry:
        """Lay out a caption plus entry on one form row and return the entry."""
        ttk.Label(parent, text=tr(label), anchor="w").grid(
            row=row, column=col, sticky="w", padx=(0, 10), pady=4)
        entry = self._entry(parent, var, width=width, show=show)
        entry.grid(row=row, column=entry_col, columnspan=span,
                   sticky="ew", pady=4)
        return entry

    def _button(self, parent: tk.Widget, text: str, command,
                accent: bool = False) -> ttk.Button:
        """Create a button, optionally flagged as the dialog's default action."""
        button = ttk.Button(parent, text=tr(text), command=command)
        if accent:
            try:
                button.configure(default="active")
            except tk.TclError:
                pass
        return button

    def _check(self, parent: tk.Widget, text: str, variable: tk.BooleanVar,
               command=None) -> ttk.Checkbutton:
        """Create a checkbutton bound to a BooleanVar."""
        return ttk.Checkbutton(parent, text=tr(text), variable=variable,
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


class DialogMixin(UiKitMixin):
    """The About box and message boxes, on top of the widget kit."""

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
            tr("License: not declared yet, see the project page."),
            tr("Icon: Git logo by Jason Long, CC BY 3.0."),
            tr("There is no warranty, to the extent permitted by law."),
            "",
            tr("Please report bugs or request enhancements through the issue"),
            tr("tracker on the git-relay project page located at"),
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
        win.title(tr("About git-relay"))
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
