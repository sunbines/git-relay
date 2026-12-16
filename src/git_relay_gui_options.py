"""The Options dialog: one page per group of settings.

Mixed into :class:`git_relay_gui.RelayGUI`. Every widget here edits the live
terminal immediately (font size, prompt colour, window grid) and the config is
only written to disk when the user saves.
"""

from __future__ import annotations

import calendar
import math
import os
import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import tkinter as tk
from tkinter import colorchooser, filedialog, font as tkfont, simpledialog, ttk

import relay_history
import relay_secret
import relay_traffic

from relay_common import (
    CloneOptions, GitOptions, RelayError, Remote, config_relative_path,
    configured_sync_repo, format_size, load_config, profile_path, profiles_directory,
)
from relay_ops import check
from relay_ssh import validate_remote

from git_relay_gui_common import (
    CUSTOM_COLOR_LABEL,
    DEFAULT_WIN_HEIGHT,
    DEFAULT_WIN_WIDTH,
    DEFAULT_WINDOW_OPACITY,
    LIGHT_BG,
    LIGHT_DIM,
    LIGHT_ERROR,
    LIGHT_FG,
    LIGHT_LIST_BG,
    LIGHT_OK,
    LIGHT_SELECT,
    MAX_COLS,
    MAX_FONT_SIZE,
    MAX_ROWS,
    MIN_FONT_SIZE,
    MIN_WINDOW_OPACITY,
    OPTIONS_PAGES,
    PROMPT_COLORS,
    _mono,
    _msys_to_windows,
    _read_ui_settings,
    save_config,
)
from git_relay_i18n import month_name, tr, weekday_abbr
from git_relay_theme import (
    DEFAULT_THEME,
    normalize_theme,
    theme_label,
    theme_palette,
    theme_slugs,
)


_BUDGET_UNITS = {unit: 1024 ** power for power, unit in enumerate(("B", "KiB", "MiB", "GiB", "TiB"))}
# Canonical period names: the combobox shows them translated, the code keeps
# comparing against these.
_TRAFFIC_PERIODS = ("All time", "This month", "Last month", "Custom")
MAIN_CONFIG = "(Main config)"


def _budget_fields(budget: int) -> tuple[str, str]:
    """Use a compact unit only if displaying it preserves every byte."""
    if budget == 0:
        return "0", "GiB"
    for unit, scale in reversed(tuple(_BUDGET_UNITS.items())):
        if budget < scale:
            continue
        thousandths, remainder = divmod(budget * 1000, scale)
        if remainder == 0:
            whole, fraction = divmod(thousandths, 1000)
            return (f"{whole}.{fraction:03d}".rstrip("0") if fraction else str(whole)), unit
    return str(budget), "B"


def _budget_bytes(amount: str, unit: str) -> int:
    """Convert a decimal budget without rounding or binary floating-point error."""
    text = amount.strip() or "0"
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
        raise ValueError(tr("Enter a non-negative monthly budget."))
    scale = _BUDGET_UNITS.get(unit)
    if scale is None:
        raise ValueError(tr("Choose a unit for the monthly budget."))
    numerator, denominator = Decimal(text).as_integer_ratio()
    count, remainder = divmod(numerator * scale, denominator)
    if remainder:
        raise ValueError(tr("The monthly budget must equal a whole number of bytes."))
    return count


def _calendar_circle(canvas: tk.Canvas, diameter: int, background: str,
                     fill: str, outline: str) -> tk.PhotoImage:
    """Rasterize a date marker with blended edges on Tk's solid canvas."""
    colors = [tuple(channel // 257 for channel in canvas.winfo_rgb(color))
              for color in (background, outline or fill, fill or background)]
    radius = diameter / 2
    inner_radius = radius - 2 if outline else radius
    pixels = bytearray()
    for row in range(diameter):
        for column in range(diameter):
            distance = math.hypot(column + 0.5 - radius, row + 0.5 - radius)
            outer = max(0.0, min(1.0, radius - distance + 0.5))
            inner = max(0.0, min(1.0, inner_radius - distance + 0.5))
            # Blend the interior and the ring independently with the panel.
            for panel, edge, center in zip(*colors):
                pixels.append(round(panel * (1 - outer) + edge * (outer - inner) + center * inner))
    ppm = f"P6\n{diameter} {diameter}\n255\n".encode("ascii") + pixels
    return tk.PhotoImage(master=canvas, data=ppm, format="ppm")


class OptionsMixin:
    """The Options dialog: page list, four forms, and their persistence."""

    # ---------- Options dialog ----------
    def _build_options(self) -> None:
        """Build the hidden Options dialog: page list left, page content right."""
        win = tk.Toplevel(self.root)
        win.title(tr("git-relay Options"))
        self._set_window_icon(win)
        style = ttk.Style(win)
        # Borrow the theme background so the dialog matches native light windows.
        dialog_bg = style.lookup("TFrame", "background") or LIGHT_BG
        win.configure(bg=dialog_bg)
        win.withdraw()
        win.transient(self.root)
        win.protocol("WM_DELETE_WINDOW", self._cancel_options)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)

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
        # The list runs the full height of the dialog so its border ends
        # flush with the footer instead of stopping after the last entry.
        nav.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        nav.columnconfigure(0, weight=1)
        nav.rowconfigure(0, weight=1)
        self.options_nav = nav
        nav_font = tkfont.Font(font="TkDefaultFont")
        line_height = nav_font.metrics("linespace")
        row_height = line_height + 16
        nav_top = 12
        rule_x = 14
        stub_x = 23
        text_x = 29
        widest = max(nav_font.measure(tr(name)) for name in OPTIONS_PAGES)
        canvas = tk.Canvas(
            nav, bg=LIGHT_LIST_BG, bd=0, highlightthickness=0, takefocus=0,
            # Roomy vertical rhythm and a generous right gutter so the list
            # does not feel cramped, while still hugging its contents instead
            # of stretching to the dialog's height.
            width=text_x + widest + 40,
            height=2 * nav_top + row_height * len(OPTIONS_PAGES))
        canvas.grid(row=0, column=0, sticky="nsew")
        canvas.configure(cursor="hand2")
        self.options_nav_canvas = canvas
        self.options_nav_metrics = (nav_top, row_height)
        self.options_nav_rows: list[tuple[int, int]] = []
        selection_half_height = (line_height + 4) // 2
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
            shown = tr(name)
            box = canvas.create_rectangle(
                text_x - 4, y - selection_half_height,
                text_x + nav_font.measure(shown) + 4, y + selection_half_height,
                fill=LIGHT_LIST_BG, outline="")
            label = canvas.create_text(text_x, y, text=shown, anchor="w",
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

        # The selected page gets its own scrolling area. Keep the page list
        # and action buttons visible even when a long form needs scrolling.
        holder = ttk.Frame(body)
        holder.grid(row=0, column=1, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        viewport = tk.Canvas(holder, bg=dialog_bg, width=1, height=1,
                             bd=0, highlightthickness=0)
        viewport.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(holder, orient="vertical", command=viewport.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(holder, orient="horizontal", command=viewport.xview)
        viewport.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        self.options_vscroll = scroll
        self.options_hscroll = horizontal
        pages = ttk.Frame(viewport)
        pages.columnconfigure(0, weight=1)
        page_window = viewport.create_window(0, 0, window=pages, anchor="nw")

        # Scrollbar visibility is applied on idle: changing the grid inside
        # the canvas's own <Configure> handler leaves the canvas unmapped in
        # Tk, which showed up as a blank Options page.
        pending_bars = {"scheduled": False, "vertical": False, "horizontal": False}

        def apply_scrollbars() -> None:
            pending_bars["scheduled"] = False
            if pending_bars["vertical"]:
                scroll.grid(row=0, column=1, sticky="ns")
            else:
                scroll.grid_remove()
                viewport.yview_moveto(0)
            if pending_bars["horizontal"]:
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()
                viewport.xview_moveto(0)
            viewport.configure(scrollregion=viewport.bbox(page_window))

        def fit_page(_event=None) -> None:
            page = self.options_pages[OPTIONS_PAGES[self.options_page_index]]
            width = viewport.winfo_width()
            # Hint labels wrap to the space the viewport really gives us, so
            # high-DPI fonts never push the form into horizontal scrolling.
            wrap = max(240, width - 56)
            for hint in self._option_hints:
                try:
                    hint.configure(wraplength=wrap)
                except tk.TclError:
                    pass
            page.update_idletasks()
            required_width = page.winfo_reqwidth()
            required_height = page.winfo_reqheight()
            viewport.itemconfigure(page_window, width=max(width, required_width))
            # Only show a scrollbar when its form really overflows the
            # viewport: a short page must stay put instead of offering an
            # empty scroll track.
            pending_bars["vertical"] = required_height > viewport.winfo_height()
            pending_bars["horizontal"] = required_width > width
            if not pending_bars["scheduled"]:
                pending_bars["scheduled"] = True
                viewport.after_idle(apply_scrollbars)

        viewport.bind("<Configure>", fit_page)
        pages.bind("<Configure>", lambda _event: viewport.configure(scrollregion=viewport.bbox(page_window)))
        self.options_viewport = viewport
        self._fit_options_page = fit_page
        win.bind("<MouseWheel>", self._scroll_options_page)
        win.bind("<Button-4>", self._scroll_options_page)
        win.bind("<Button-5>", self._scroll_options_page)
        win.bind("<FocusIn>", self._reveal_options_focus)
        self.options_pages: dict[str, ttk.Frame] = {}
        self._option_hints: list[ttk.Label] = []
        for name in OPTIONS_PAGES:
            page = ttk.Frame(pages)
            page.columnconfigure(0, weight=1)
            self.options_pages[name] = page

        self._build_options_connection(self.options_pages["Connection"])
        self._build_options_directories(self.options_pages["Directories"])
        self._build_options_appearance(self.options_pages["Appearance"])
        self._build_options_text(self.options_pages["Text"])
        self._build_options_window(self.options_pages["Window"])
        self._build_options_traffic(self.options_pages["Traffic"])
        self._build_options_profiles(self.options_pages["Profiles"])
        self._build_options_repositories(self.options_pages["Repositories"])
        for page in self.options_pages.values():
            for section in page.winfo_children():
                section.rowconfigure("all", pad=4)

        # Show the result above the buttons: the dialog covers the log,
        # so anything written there reads as "the click did nothing".
        self.options_status = ttk.Label(
            body, text="", anchor="w", foreground=LIGHT_DIM)
        self.options_status.grid(row=1, column=0, columnspan=2, sticky="ew",
                                 pady=(10, 0))
        body.bind("<Configure>", lambda event: self.options_status.configure(wraplength=max(1, event.width - 28)))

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
        self.options_pages[OPTIONS_PAGES[0]].grid(row=0, column=0, sticky="ew")
        self._select_options_page(0)
        # Size the dialog from its content and the screen instead of a fixed
        # tiny box: at 125-200 % DPI scaling the forms were taller and wider
        # than 840x550, so fields and buttons were clipped.
        # Size the dialog like the original Git Bash options window: a narrow
        # column with roomy height, scaled with the display DPI. The forms
        # reflow to the width and scroll vertically, so the window no longer
        # has to stretch sideways to show every field.
        try:
            factor = float(win.tk.call("tk", "scaling")) / (96.0 / 72.0)
        except (tk.TclError, ValueError):
            factor = 1.0
        factor = max(0.8, factor)
        screen_width, screen_height = win.winfo_screenwidth(), win.winfo_screenheight()
        width = min(max(640, round(760 * factor)), screen_width - 48)
        height = min(max(540, round(600 * factor)), screen_height - 80)
        win.geometry(f"{width}x{height}")
        win.minsize(min(width, round(640 * factor)), min(height, round(480 * factor)))
        self.options_win = win

    def _scroll_options_page(self, event) -> str | None:
        """Scroll the form while leaving scrolling inside tables and text boxes intact."""
        if isinstance(event.widget, (ttk.Treeview, tk.Text)):
            return None
        first, last = self.options_viewport.yview()
        if first <= 0.0 and last >= 1.0:
            return None
        if event.num in (4, 5):
            steps = -1 if event.num == 4 else 1
        else:
            steps = max(1, abs(event.delta) // 120) * (-1 if event.delta > 0 else 1)
        self.options_viewport.yview_scroll(steps, "units")
        return "break"

    def _reveal_options_focus(self, event) -> None:
        """Keep a form control visible when moving through the page with Tab."""
        viewport = self.options_viewport
        page = self.options_pages[OPTIONS_PAGES[self.options_page_index]]
        widget = event.widget
        if not str(widget).startswith(f"{page}."):
            return
        for move, start, offset, size, visible, total in (
            (viewport.xview_moveto, viewport.canvasx(0), widget.winfo_rootx() - viewport.winfo_rootx(),
             widget.winfo_width(), viewport.winfo_width(), page.winfo_width()),
            (viewport.yview_moveto, viewport.canvasy(0), widget.winfo_rooty() - viewport.winfo_rooty(),
             widget.winfo_height(), viewport.winfo_height(), page.winfo_height()),
        ):
            if total <= visible:
                continue
            if offset < 0:
                move(max(0, start + offset) / total)
            elif offset + size > visible:
                move((start + offset + size - visible) / total)

    def _build_options_connection(self, page: ttk.Frame) -> None:
        """Connection page: relay host and credentials."""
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
                           "Key login: auto or openssh.\n"
                           "Saved passwords are encrypted for your Windows user.", 6)

    def _build_options_directories(self, page: ttk.Frame) -> None:
        """Directories page: where clones land and which repository sync uses."""
        # Clone options other than the download directory (url / dest /
        # depth / branch / mode) are no longer form fields: cloning is driven
        # from the terminal with `git-relay clone ...`.
        local = self._section(page, 0, "Download directory")
        self._field(local, 0, "Directory", self.dir_var, span=2)
        self._button(local, "Browse...", self._browse_dir).grid(
            row=0, column=3, sticky="w", padx=(10, 0), pady=4)
        # Two lines: one long line made the dialog wider than its controls.
        self._hint(local, "Without a target directory, git-relay clone downloads to\n"
                          "<download directory>/<repository name>; empty means the "
                          "current directory", 1)
        self._check(local, "Delete existing destination before cloning",
                    self.force_clone_var).grid(row=2, column=0, columnspan=4,
                                               sticky="w", pady=4)
        self._check(local, "Reuse remote clone cache", self.clone_cache_var).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=2)
        self._check(local, "Resume interrupted clone transfers", self.clone_resume_var).grid(
            row=4, column=0, columnspan=4, sticky="w", pady=2)

        sync = self._section(page, 1, "Sync repository")
        self._field(sync, 0, "Directory", self.repo_dir_var, span=2)
        self._button(sync, "Browse...", self._browse_repo_dir).grid(
            row=0, column=3, sticky="w", padx=(10, 0), pady=4)
        self._hint(sync, "Default local repository for fetch, pull and push.\n"
                         "Leave empty to use the current session's repository.", 1)

    def _build_options_appearance(self, page: ttk.Frame) -> None:
        """Build the terminal theme, prompt colour and mouse settings."""
        themes = self._section(page, 0, "Terminal theme")
        self._label(themes, "Theme").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.theme_var = tk.StringVar(value=tr(theme_label(self.theme)))
        self.theme_box = ttk.Combobox(
            themes, textvariable=self.theme_var, state="readonly", width=22,
            values=[tr(theme_label(slug)) for slug in theme_slugs()])
        self.theme_box.grid(row=0, column=1, columnspan=3, sticky="w", pady=4)
        self.theme_box.bind("<<ComboboxSelected>>", self._pick_theme)
        self.theme_preview = tk.Canvas(
            themes, width=360, height=62, bd=0, highlightthickness=1,
            takefocus=0)
        self.theme_preview.grid(row=1, column=0, columnspan=4, sticky="w",
                                pady=(4, 6))
        self._hint(themes, "Popular palettes: One Dark, Dracula, Nord, Solarized, "
                           "Gruvbox, Monokai, Tokyo Night and GitHub Light.\n"
                           "Terminal background, text, status bar and scrollbars "
                           "change together.", 2)
        self._draw_theme_preview()

        look = self._section(page, 1, "Prompt color")
        self._label(look, "Prompt color").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.prompt_color_box = ttk.Combobox(
            look, textvariable=self.prompt_color_var, state="readonly",
            width=18,
            values=[f"{tr(name)} {value}" for name, value in PROMPT_COLORS]
            + [tr(CUSTOM_COLOR_LABEL)])
        self.prompt_color_box.grid(row=0, column=1, sticky="w", pady=4)
        self.prompt_color_box.bind("<<ComboboxSelected>>",
                                   self._pick_prompt_color)
        self.prompt_color_swatch = tk.Label(
            look, text="    ", bg=self.prompt_color, relief="solid", bd=1)
        self.prompt_color_swatch.grid(
            row=0, column=2, sticky="w", padx=(10, 0), pady=4)
        self._hint(look, "Overrides the prompt colour of the selected theme.\n"
                          "Affects the prompt line, its echo lines and the caret.", 1)
        mouse = self._section(page, 2, "Mouse")
        self._check(mouse, "Right-click to copy or paste", self.right_click_copy_paste_var).grid(
            row=0, column=0, sticky="w", pady=4)
        self._hint(mouse, "Copies the selection or pastes at the cursor.\n"
                          "Right-click the title bar or use Shift+right-click for the menu.", 1)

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
        self.font_preview = tk.Label(
            fonts, text="Aa Bb Cc 0123  [user@host MINGW64 ~]$ ls -la",
            bg="#FFFFFF", fg="#000000", anchor="w", padx=10, pady=6, font=self.mono,
            relief="solid", bd=1)
        self.font_preview.grid(row=1, column=1, columnspan=3, sticky="ew",
                               pady=(6, 4))
        self._hint(fonts, "Applies to the log, the prompt line and the status bar.\n"
                          "Changes are live; Save or Apply keeps them.", 2)

    def _build_options_window(self, page: ttk.Frame) -> None:
        """Build the terminal size and opacity settings."""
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
        self._hint(size, tr("Columns and rows are counted in characters.\n"
                            "0 x 0 means the default window ({width} x {height}).").format(
                                width=DEFAULT_WIN_WIDTH, height=DEFAULT_WIN_HEIGHT), 1,
                   span=4)

        appearance = self._section(page, 1, "Transparency")
        self._label(appearance, "Opacity").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.opacity_label = self._label(appearance, "")
        self.opacity_label.configure(width=5)
        self.opacity_label.grid(row=0, column=2, sticky="w", padx=(10, 0))
        self.opacity_scale = ttk.Scale(
            appearance, from_=MIN_WINDOW_OPACITY, to=DEFAULT_WINDOW_OPACITY,
            length=180, command=self._preview_opacity)
        self.opacity_scale.grid(row=0, column=1, sticky="ew", pady=4)

    def _preview_opacity(self, value: str) -> None:
        """Preview the rounded opacity on the terminal window."""
        percent = round(float(value))
        self.root.attributes("-alpha", percent / 100)
        self.opacity_label.configure(text=f"{percent}%")

    def _build_options_traffic(self, page: ttk.Frame) -> None:
        filters = self._section(page, 0, "Period")
        filters.columnconfigure(3, weight=1)
        # traffic_period always holds a canonical name; the combobox shows the
        # translated label and maps the pick back onto it.
        self.traffic_period = tk.StringVar(value=_TRAFFIC_PERIODS[0])
        self.traffic_period_display = tk.StringVar(value=tr(self.traffic_period.get()))
        self.traffic_period.trace_add("write", self._sync_traffic_period_display)
        self.traffic_from = tk.StringVar()
        self.traffic_to = tk.StringVar()
        self._label(filters, "Range").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        periods = ttk.Combobox(filters, textvariable=self.traffic_period_display,
                               state="readonly", width=13,
                               values=[tr(name) for name in _TRAFFIC_PERIODS])
        periods.grid(row=0, column=1, columnspan=3, sticky="w", pady=4)
        periods.bind("<<ComboboxSelected>>", self._pick_traffic_period)
        self.traffic_date_buttons = []
        self._label(filters, "Dates").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        dates = ttk.Frame(filters)
        dates.grid(row=1, column=1, columnspan=3, sticky="w", pady=4)
        for index, (label, value, other) in enumerate((
            ("From", self.traffic_from, self.traffic_to),
            ("To", self.traffic_to, self.traffic_from),
        )):
            self._label(dates, label).pack(side="left", padx=(18 if index else 0, 6))
            button = ttk.Button(
                dates, text=tr("Select date…"), width=12,
                command=lambda label=label, value=value, other=other:
                    self._pick_traffic_date(label, value, other))
            button.pack(side="left")
            self.traffic_date_buttons.append((button, value))
        self._label(filters, "Monthly budget").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        budget_fields = ttk.Frame(filters)
        budget_fields.grid(row=2, column=1, columnspan=3, sticky="w", pady=4)
        amount = self._entry(budget_fields, self.traffic_budget_var, width=13)
        amount.pack(side="left", padx=(0, 6))
        amount.bind("<FocusOut>", self._refresh_traffic_budget)
        amount.bind("<Return>", self._refresh_traffic_budget)
        unit = ttk.Combobox(budget_fields, textvariable=self.traffic_budget_unit_var,
                            values=tuple(_BUDGET_UNITS), state="readonly", width=5)
        unit.pack(side="left")
        unit.bind("<<ComboboxSelected>>", self._refresh_traffic_budget)
        # A rounded pill meter with its caption underneath, instead of the
        # stock themed progressbar whose tall grey trough looked broken when
        # the fill was only a fraction of a pixel wide.
        self._traffic_budget_percent: float | None = None
        self.traffic_budget_bar = tk.Canvas(
            filters, width=240, height=10, bg=LIGHT_BG, bd=0,
            highlightthickness=0, takefocus=0)
        self.traffic_budget_bar.grid(row=3, column=0, columnspan=4, sticky="ew",
                                     pady=(10, 0))
        self.traffic_budget_bar.bind(
            "<Configure>", lambda _event: self._paint_traffic_budget_bar())
        self.traffic_budget_status = self._label(filters, "", LIGHT_DIM)
        self.traffic_budget_status.grid(row=4, column=0, columnspan=4,
                                        sticky="w", pady=(5, 0))
        meter = ttk.LabelFrame(page, text=tr("Relay traffic"), padding=(12, 8))
        meter.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        meter.columnconfigure(0, weight=1)
        actions = ttk.Frame(meter)
        actions.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.traffic_by_repo = tk.BooleanVar(value=False)
        self._check(actions, "Group by repository", self.traffic_by_repo, self._refresh_traffic).pack(side="left")
        self._button(actions, "Export CSV…", self._export_traffic).pack(side="right", padx=(8, 0))
        self._button(actions, "Refresh", self._refresh_traffic).pack(side="right")
        columns = ("host", "repository", "upstream", "returned", "uploaded")
        style = ttk.Style(meter)
        label_font = tkfont.nametofont("TkDefaultFont")
        row_height = label_font.metrics("linespace") + 12
        style.configure("OptionsTraffic.Treeview", rowheight=row_height)
        self.traffic_table = ttk.Treeview(meter, columns=columns, show="headings",
                                          displaycolumns=("host", "upstream", "returned", "uploaded"),
                                          height=3, style="OptionsTraffic.Treeview")
        self.traffic_table.tag_configure("alternate", background="#F2F6FB")
        for name, title, width in zip(columns,
                (tr("Relay host"), tr("Repository"), tr("Downloaded"),
                 tr("Returned"), tr("Uploaded")), (128, 132, 106, 100, 100)):
            self.traffic_table.heading(name, text=title, anchor="center")
            minimum = label_font.measure(title) + 18
            self.traffic_table.column(name, width=max(minimum, width), minwidth=minimum, anchor="center")
        self.traffic_table.grid(row=1, column=0, sticky="ew")
        scrollbar = ttk.Scrollbar(meter, command=self.traffic_table.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(meter, orient="horizontal", command=self.traffic_table.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        scrollbar.grid_remove()
        horizontal.grid_remove()

        def update_scrollbar(bar, start, end) -> None:
            bar.set(start, end)
            if float(start) == 0 and float(end) == 1:
                bar.grid_remove()
            else:
                bar.grid()

        self.traffic_table.configure(
            yscrollcommand=lambda start, end: update_scrollbar(scrollbar, start, end),
            xscrollcommand=lambda start, end: update_scrollbar(horizontal, start, end))
        self.traffic_status = self._label(meter, "", LIGHT_DIM)
        self.traffic_status.grid(row=3, column=0, sticky="w", pady=(6, 0))
        self._hint(meter, "Downloaded: upstream Git packs received by the relay.\n"
                          "Returned: archives and bundles received from the relay.\n"
                          "Uploaded: push bundles sent to the relay.", 4, column=0, span=2)

    def _pick_traffic_date(self, label: str, value: tk.StringVar,
                           other: tk.StringVar) -> None:
        """Pick a calendar day or clear one end of the inclusive date range."""
        parent = self.options_win
        panel = "#F5F8FC"
        text = "#202D3D"
        muted = "#626F80"
        quiet = "#8A96A5"
        accent = "#2161C6"
        hover = "#E4EDF9"
        picker = tk.Toplevel(parent, bg=panel)
        picker.withdraw()
        picker.title(tr("Choose date"))
        self._set_window_icon(picker)
        picker.transient(parent)
        picker.resizable(False, False)
        picker.bind("<Escape>", lambda _event: picker.destroy())

        selected = date.fromisoformat(value.get()) if value.get() else None
        today = date.today()
        limit = date.fromisoformat(other.get()) if other.get() else None
        first = limit if limit and label == "To" else date.min
        last = limit if limit and label == "From" else date.max
        cursor = selected or limit or today
        month = cursor.replace(day=1)
        hovered = None

        def apply_day(day: str) -> None:
            value.set(day)
            self.traffic_period.set("Custom")
            picker.destroy()
            self._refresh_traffic()

        body = tk.Frame(picker, bg=panel)
        body.pack(padx=16, pady=12)
        normal_font = tkfont.nametofont("TkDefaultFont")
        family = normal_font.actual("family")
        size = normal_font.actual("size")
        heading_font = (family, size + 2, "bold")
        cell = max(42, normal_font.metrics("linespace") + 16,
                   max(normal_font.measure(weekday_abbr(day)) for day in range(7)) + 10)

        def flat_button(parent, caption, command, ink=text) -> tk.Button:
            button = tk.Button(parent, text=caption, command=command, font=normal_font,
                               bg=panel, fg=ink, activebackground=hover, activeforeground=ink,
                               disabledforeground=quiet, highlightbackground=panel,
                               highlightcolor=accent, highlightthickness=1, borderwidth=0,
                               relief="flat", overrelief="flat", padx=8, pady=4)
            button.bind("<Return>", lambda _event: button.invoke())
            return button

        context = tr("Start date") if label == "From" else tr("End date")
        if selected:
            context += f"  ·  {selected.isoformat()}"
        tk.Label(body, text=context, anchor="w", bg=panel, fg=muted).pack(fill="x", pady=(0, 5))
        header = tk.Frame(body, bg=panel)
        header.pack(fill="x", pady=(0, 5))
        heading = tk.Label(header, anchor="w", bg=panel, fg=text, font=heading_font)
        heading.pack(side="left", fill="x", expand=True)
        following = flat_button(header, "↓", lambda: move_month(1))
        following.pack(side="right")
        previous = flat_button(header, "↑", lambda: move_month(-1))
        previous.pack(side="right")

        weekdays = tk.Canvas(body, bg=panel, width=cell * 7, height=normal_font.metrics("linespace") + 8,
                             borderwidth=0, highlightthickness=0)
        weekdays.pack()
        for column in range(7):
            weekdays.create_text((column + 0.5) * cell, int(weekdays.cget("height")) / 2,
                                 text=weekday_abbr(column), fill=muted, font=normal_font)

        days = tk.Canvas(body, bg=panel, width=cell * 7, height=cell * 6,
                         borderwidth=0, highlightthickness=0, takefocus=True)
        days.pack()
        markers: dict[tuple[str, str], tk.PhotoImage] = {}
        tk.Frame(body, bg="#DBE5F2", height=1).pack(fill="x", pady=(6, 7))
        footer = tk.Frame(body, bg=panel)
        footer.pack(fill="x")
        clear = flat_button(footer, tr("Clear date"), lambda: apply_day(""), ink=accent)
        clear.pack(side="left")
        if not selected:
            clear.configure(state="disabled")
        today_button = flat_button(footer, tr("Today"), lambda: apply_day(today.isoformat()), ink=accent)
        today_button.pack(side="left")
        if not first <= today <= last:
            today_button.configure(state="disabled")
        flat_button(footer, tr("Cancel"), picker.destroy).pack(side="right")

        def date_at(column: int, row: int) -> date | None:
            if not (0 <= column < 7 and 0 <= row < 6):
                return None
            ordinal = month.toordinal() - month.weekday() + row * 7 + column
            return date.fromordinal(ordinal) if 1 <= ordinal <= date.max.toordinal() else None

        def paint() -> None:
            days.delete("all")
            focused = picker.focus_get() == days
            for row in range(6):
                for column in range(7):
                    current = date_at(column, row)
                    if current is None:
                        continue
                    tag = current.isoformat()
                    active = first <= current <= last
                    x, y = (column + 0.5) * cell, (row + 0.5) * cell
                    ink = text if current.month == month.month and active else quiet
                    fill = ""
                    outline = ""
                    if active and current == selected:
                        fill, ink = accent, "#FFFFFF"
                    elif active and current == today:
                        outline, ink = accent, accent
                    if active and current == hovered and current != selected:
                        fill = hover
                    if focused and current == cursor and current != selected:
                        outline = accent if active else quiet
                    if fill or outline:
                        key = (fill, outline)
                        if key not in markers:
                            markers[key] = _calendar_circle(days, cell - 6, panel, fill, outline)
                        days.create_image(x, y, image=markers[key], tags=(tag, "date_circle"))
                    days.create_text(x, y, text=str(current.day), fill=ink, font=normal_font,
                                     tags=(tag, "date_number"))

        def redraw_month() -> None:
            heading.configure(text=f"{month_name(month.month)} {month.year}")
            previous.configure(state="disabled" if month == date.min else "normal")
            following.configure(state="disabled" if month == date.max.replace(day=1) else "normal")
            paint()

        def move_month(direction: int) -> str:
            nonlocal month, cursor, hovered
            if (direction < 0 and month == date.min) or (direction > 0 and month == date.max.replace(day=1)):
                return "break"
            month = (month + timedelta(days=-1 if direction < 0 else 32)).replace(day=1)
            cursor = month.replace(day=min(cursor.day, calendar.monthrange(month.year, month.month)[1]))
            hovered = None
            redraw_month()
            return "break"

        def move_day(offset: int) -> str:
            nonlocal cursor, month, hovered
            ordinal = min(date.max.toordinal(), max(1, cursor.toordinal() + offset))
            cursor = date.fromordinal(ordinal)
            month = cursor.replace(day=1)
            hovered = None
            redraw_month()
            return "break"

        def hover_day(event) -> None:
            nonlocal hovered
            current = date_at(event.x // cell, event.y // cell) if event.type == tk.EventType.Motion else None
            if current != hovered:
                hovered = current
                days.configure(cursor="hand2" if current and first <= current <= last else "")
                paint()

        def select_day(event) -> str:
            current = date_at(event.x // cell, event.y // cell) if event.num == 1 else cursor
            if current is not None and first <= current <= last:
                apply_day(current.isoformat())
            return "break"

        days.bind("<Motion>", hover_day)
        days.bind("<Leave>", hover_day)
        days.bind("<FocusIn>", lambda _event: paint())
        days.bind("<FocusOut>", lambda _event: paint())
        days.bind("<Button-1>", select_day)
        days.bind("<Return>", select_day)
        days.bind("<space>", select_day)
        for key, offset in (("Left", -1), ("Right", 1), ("Up", -7), ("Down", 7)):
            days.bind(f"<{key}>", lambda _event, step=offset: move_day(step))
        days.bind("<Prior>", lambda _event: move_month(-1))
        days.bind("<Next>", lambda _event: move_month(1))

        redraw_month()
        picker.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - picker.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - picker.winfo_reqheight()) // 2
        picker.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        picker.deiconify()
        picker.update_idletasks()
        picker.grab_set()
        days.focus_force()

    def _sync_traffic_period_display(self, *_args) -> None:
        """Show the canonical period name in the interface language."""
        self.traffic_period_display.set(tr(self.traffic_period.get()))

    def _pick_traffic_period(self, _event=None) -> None:
        """Map the picked label back onto its canonical period name."""
        shown = self.traffic_period_display.get()
        for name in _TRAFFIC_PERIODS:
            if tr(name) == shown:
                self.traffic_period.set(name)
                break
        self._refresh_traffic()

    def _traffic_bounds(self) -> tuple[str, str] | None:
        view = self.traffic_period.get()
        if view == "Custom":
            return relay_traffic.period(start=self.traffic_from.get(), end=self.traffic_to.get())
        return relay_traffic.period(month={"This month": "current", "Last month": "previous"}.get(view, ""))

    def _export_traffic(self) -> None:
        try:
            data = relay_traffic.export_csv(self._traffic_bounds(), by_repo=self.traffic_by_repo.get())
            path = filedialog.asksaveasfilename(parent=self.options_win, defaultextension=".csv",
                                                filetypes=((tr("CSV files"), "*.csv"),))
            if path:
                with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
                    handle.write(data)
        except (ValueError, OSError) as exc:
            self.traffic_status.configure(text=str(exc))

    def _refresh_traffic(self) -> None:
        view = self.traffic_period.get()
        for button, value in self.traffic_date_buttons:
            button.configure(text=(value.get() if view == "Custom" else "") or tr("Select date…"))
        by_repo = self.traffic_by_repo.get()
        columns = self.traffic_table.cget("columns")
        self.traffic_table.configure(displaycolumns=columns if by_repo else tuple(
            column for column in columns if column != "repository"))
        self.traffic_table.delete(*self.traffic_table.get_children())
        try:
            rows = relay_traffic.details(self._traffic_bounds(), by_repo=by_repo)
        except (OSError, ValueError) as exc:
            self.traffic_status.configure(text=str(exc))
            self.traffic_status.grid()
            rows = []
        else:
            self.traffic_status.configure(text="" if rows else tr("No relay traffic recorded yet."))
            if rows:
                self.traffic_status.grid_remove()
            else:
                self.traffic_status.grid()
        self.traffic_table.configure(height=max(2, min(6, len(rows))))
        for index, (host, repo, upstream, returned, uploaded) in enumerate(rows):
            self.traffic_table.insert(
                "", "end", tags=("alternate",) if index % 2 else (),
                values=(host, repo or tr("(unknown)"), format_size(upstream),
                        format_size(returned), format_size(uploaded)))
        self._refresh_traffic_budget()

    def _draw_traffic_budget(self, percent: float | None) -> None:
        """Remember the usage ratio and repaint the monthly budget pill."""
        self._traffic_budget_percent = percent
        self._paint_traffic_budget_bar()

    def _paint_traffic_budget_bar(self) -> None:
        """Paint a rounded usage meter: light track plus coloured fill."""
        bar = self.traffic_budget_bar
        try:
            width = bar.winfo_width()
            if width <= 1:
                width = int(bar.cget("width"))
            height = int(bar.cget("height"))
        except (tk.TclError, ValueError):
            return
        if width <= 2 or height < 4:
            return

        def pill(x1: float, y1: float, x2: float, y2: float, radius: float,
                 **options) -> int:
            points = (
                x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
                x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
                x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
            )
            return bar.create_polygon(points, smooth=True, splinesteps=24,
                                      **options)

        bar.delete("all")
        pill(0.5, 0.5, width - 0.5, height - 0.5, height / 2 - 0.5,
             fill="#E3EAF3", outline="#C8D4E3")
        percent = self._traffic_budget_percent
        if not percent or percent <= 0:
            return
        if percent >= 100:
            ink = "#C62828"
        elif percent >= 80:
            ink = "#D98B00"
        else:
            ink = "#2161C6"
        inner = width - 2
        # Keep a visible dot for tiny non-zero usage instead of letting the
        # fill collapse to a sub-pixel and look empty.
        fill = min(inner, max(height - 1, inner * min(percent, 100) / 100))
        pill(1, 1, 1 + fill - 1, height - 1, (height - 2) / 2,
             fill=ink, outline="")

    def _refresh_traffic_budget(self, _event=None) -> None:
        self._draw_traffic_budget(None)
        try:
            budget = _budget_bytes(self.traffic_budget_var.get(), self.traffic_budget_unit_var.get())
            host = relay_traffic.normalize_host(self.host_var.get())
            if budget and host:
                month = relay_traffic.details(relay_traffic.period(month="current"))
                used = next((up + back + upload for address, _, up, back, upload in month if address == host), 0)
                percent = used / budget * 100
                self._draw_traffic_budget(percent)
                message = tr("This month on {host}: {used} / {budget}").format(
                    host=host, used=format_size(used), budget=format_size(budget))
                message += f"  ·  {percent:.1f}%"
            else:
                message = (tr("Set a relay host to view monthly usage.") if budget
                           else tr("Monthly budget disabled"))
        except (OSError, ValueError) as exc:
            message = str(exc)
        self.traffic_budget_status.configure(text=message)

    def _build_options_profiles(self, page: ttk.Frame) -> None:
        group = self._section(page, 0, "Relay profiles")
        self.profile_choice = ttk.Combobox(group, state="readonly", width=22)
        self.profile_choice.grid(row=0, column=0, sticky="w")
        self._button(group, "Load", self._open_profile).grid(row=0, column=1, padx=6)
        self._button(group, "Save as…", self._save_profile).grid(row=0, column=2)
        self._hint(group, "Save the current Options as a named profile, then select it here.\n"
                          "Passwords are entered again or supplied by the environment.", 1)

    def _refresh_profiles(self) -> None:
        names = [path.stem for path in sorted(profiles_directory(self.base_config_path).glob("*.toml"))]
        # "(Main config)" is a value the code compares against, so it is stored
        # canonically and only the combobox label is translated.
        self.profile_choice.configure(values=[tr(MAIN_CONFIG), *names])
        active = self.config_path.stem if self.config_path.parent.name == "profiles" else MAIN_CONFIG
        self.profile_choice.set(tr(active) if active == MAIN_CONFIG else active)

    def _open_profile(self) -> None:
        if self.running or self.shell_running or self.pending_prompt is not None:
            self._set_options_status(
                tr("Wait for the current command before switching profiles."), error=True)
            return
        name = self.profile_choice.get()
        name = MAIN_CONFIG if name == tr(MAIN_CONFIG) else name
        try:
            path = (self.base_config_path if name == MAIN_CONFIG
                    else profile_path(self.base_config_path, name))
        except RelayError as exc:
            self._set_options_status(str(exc), error=True)
            return
        if self._load_config_from(str(path)):
            self._refresh_profiles()
            self._set_options_status(tr("Loaded {path}").format(path=path))

    def _save_profile(self) -> None:
        name = simpledialog.askstring(tr("Save relay profile"), tr("Profile name"),
                                      parent=self.options_win)
        if not name:
            return
        try:
            path = profile_path(self.base_config_path, name.strip(), must_exist=False)
            if path.exists():
                raise RelayError(tr("That profile already exists. Load it and use Apply to update it."))
        except RelayError as exc:
            self._set_options_status(str(exc), error=True)
            return
        if self._save_settings(path):
            self._refresh_profiles()

    def _build_options_repositories(self, page: ttk.Frame) -> None:
        group = self._section(page, 0, "Batch fetch")
        self.repo_list = tk.Text(group, height=9, width=45, wrap="none", spacing3=4)
        self.repo_list.grid(row=0, column=0, columnspan=4, sticky="ew")
        self._button(group, "Add folder…", self._add_batch_repo).grid(row=1, column=0, sticky="w")
        self._button(group, "Fetch all", self._fetch_batch_from_options).grid(row=1, column=3, sticky="e")
        self._hint(group, "One local repository per line.", 2)

    def _add_batch_repo(self) -> None:
        path = filedialog.askdirectory(parent=self.options_win, title=tr("Choose a repository"))
        if path:
            head = "\n" if self.repo_list.get("1.0", "end-1c") else ""
            self.repo_list.insert("end", head + path)

    def _fetch_batch_from_options(self) -> None:
        with relay_history.track(["fetch-all"]):
            if self._start_fetch_all():
                self._hide_options()
            else:
                self._set_options_status(
                    tr("Batch fetch could not start. Check the terminal message."), error=True)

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
        """Highlight the active page and switch the contents of the viewport."""
        if index is not None and index != self.options_page_index:
            target = max(0, min(len(OPTIONS_PAGES) - 1, int(index)))
            self.options_pages[OPTIONS_PAGES[self.options_page_index]].grid_remove()
            self.options_page_index = target
            self.options_pages[OPTIONS_PAGES[target]].grid(row=0, column=0, sticky="ew")
            self.options_viewport.yview_moveto(0)
            self.options_viewport.xview_moveto(0)
            self.options_viewport.after_idle(self._fit_options_page)
        for position, rows in enumerate(self.options_nav_rows):
            selected = position == self.options_page_index
            # Only the name sits in the box: the dotted rule keeps the panel
            # colour, exactly as in mintty's own options dialog.
            self.options_nav_canvas.itemconfigure(
                rows[1],
                fill=LIGHT_SELECT if selected else self.options_bg)
        page = OPTIONS_PAGES[self.options_page_index]
        if page == "Traffic":
            self._refresh_traffic()
        elif page == "Profiles":
            self._refresh_profiles()

    def _pick_options_page(self, event) -> None:
        """Switch to the page whose row was clicked in the dotted list."""
        top, row_height = self.options_nav_metrics
        index = (event.y - top) // row_height
        if 0 <= index < len(OPTIONS_PAGES):
            self._select_options_page(int(index))
            self.options_nav.focus_set()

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
        return (tr("Save applies and closes    ·    Apply applies without closing"
                   "    ·    Cancel discards your changes"))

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

    # ---------- Config and task orchestration ----------
    def _fill_fields_from_memory(self) -> None:
        """Push the in-memory config into the Tk variables (startup and cancel)."""
        self.host_var.set(self.remote.host)
        self.port_var.set(str(self.remote.port))
        self.user_var.set(self.remote.user)
        self.password_var.set(self.remote.password)
        self.key_var.set(self.remote.key)
        self.backend_var.set(self.remote.backend)
        amount, unit = _budget_fields(self.remote.traffic_budget_bytes)
        self.traffic_budget_var.set(amount)
        self.traffic_budget_unit_var.set(unit)
        self.depth_var.set(str(self.options.depth))
        self.branch_var.set(self.options.branch)
        self.recurse_var.set(self.options.recurse_submodules)
        self.clone_cache_var.set(self.options.cache)
        self.clone_resume_var.set(self.options.resume)
        self.mode_var.set(self.git.mode)
        self.repo_dir_var.set(self.git.repo_dir)
        self.repo_list.delete("1.0", "end")
        self.repo_list.insert("1.0", "\n".join(self.git.repositories))
        self._apply_theme(self.config_theme)
        self._apply_prompt_color(self.config_prompt_color)
        self._apply_font_size(self.config_font_size)
        self._apply_window_size(self.config_window_cols,
                                self.config_window_rows)
        self._sync_size_vars()
        self.right_click_copy_paste_var.set(self.right_click_copy_paste)
        self.force_clone_var.set(self.force_clone)
        self.opacity_scale.set(self.config_window_opacity)
        self._preview_opacity(str(self.config_window_opacity))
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
            self.status_var.set(tr("loaded {path}").format(path=self.config_path))

    def _color_label(self, color: str) -> str:
        """Name a prompt colour: preset name plus hex, or Custom plus hex."""
        for name, value in PROMPT_COLORS:
            if value.lower() == color.lower():
                return f"{tr(name)} {value}"
        return f"{tr(CUSTOM_COLOR_LABEL)} {color}"

    def _apply_theme(self, theme: str, adopt_prompt: bool = False) -> None:
        """Repaint the terminal with a built-in palette, keeping prompt choice."""
        slug = normalize_theme(theme)
        palette = theme_palette(slug)
        self.theme = slug
        self._theme = palette
        try:
            self.theme_var.set(tr(theme_label(slug)))
        except (AttributeError, tk.TclError):
            pass
        bg, fg = palette["bg"], palette["fg"]
        settings = (
            ("root", {"bg": bg}),
            ("outer_frame", {"bg": bg}),
            ("log_wrap", {"bg": bg}),
            ("log_text", {"bg": bg, "fg": fg,
                          "selectbackground": palette["selection_bg"],
                          "selectforeground": palette["selection_fg"]}),
            ("log_scrollbar", {"bg": palette["scrollbar_bg"],
                               "troughcolor": palette["scrollbar_trough"],
                               "activebackground": palette["scrollbar_active"]}),
            ("log_hscrollbar", {"bg": palette["scrollbar_bg"],
                                "troughcolor": palette["scrollbar_trough"],
                                "activebackground": palette["scrollbar_active"]}),
            ("cmd_bar", {"bg": bg}),
            ("prompt_label", {"bg": bg}),
            ("cmd_entry", {"bg": bg, "fg": fg,
                           "selectbackground": palette["selection_bg"],
                           "selectforeground": palette["selection_fg"]}),
            ("status_bar", {"bg": bg}),
            ("status_label", {"bg": bg, "fg": fg}),
            ("status_hint_label", {"bg": bg, "fg": palette["dim"]}),
        )
        for name, options in settings:
            widget = getattr(self, name, None)
            if widget is None:
                continue
            try:
                widget.configure(**options)
            except tk.TclError:
                pass
        try:
            for name, color in (
                ("info", fg), ("dim", palette["dim"]),
                ("accent", palette["accent"]), ("ok", palette["ok"]),
                ("warn", palette["warn"]), ("error", palette["error"]),
                ("banner", palette["banner"]),
            ):
                self.log_text.tag_configure(name, foreground=color)
        except (AttributeError, tk.TclError):
            pass
        if adopt_prompt:
            self._apply_prompt_color(palette["prompt"])
        self._draw_theme_preview()

    def _pick_theme(self, event=None) -> None:
        """Apply the theme picked in the Appearance page straight away."""
        choice = self.theme_var.get()
        slug = next((slug for slug in theme_slugs()
                     if tr(theme_label(slug)) == choice), DEFAULT_THEME)
        self._apply_theme(slug, adopt_prompt=True)

    def _draw_theme_preview(self) -> None:
        """Paint a small terminal preview in the selected theme's palette."""
        canvas = getattr(self, "theme_preview", None)
        if canvas is None:
            return
        palette = getattr(self, "_theme", None) or theme_palette(DEFAULT_THEME)
        font = getattr(self, "_theme_preview_font", None)
        if font is None:
            self._theme_preview_font = font = tkfont.Font(font=_mono(9))
        lines = (
            (("user@host ~$ ", "prompt"), ("git fetch origin", "fg")),
            (("[git-relay] ", "accent"), ("done", "ok"),
             ("  warning", "warn"), ("  fatal: error", "error")),
            (("git-relay ", "banner"), ("clone: receiving objects", "fg")),
        )
        line_height = font.metrics("linespace")
        widest = max(font.measure("".join(text for text, _key in parts))
                     for parts in lines)
        # Size the strip from the scaled font so high-DPI displays keep the
        # sample text in view instead of clipping it.
        width = max(360, widest + 24)
        height = len(lines) * line_height + 8
        try:
            canvas.configure(bg=palette["bg"], width=width, height=height,
                             highlightbackground=palette["scrollbar_active"])
            canvas.delete("all")
        except tk.TclError:
            return

        def write(y: int, parts: tuple[tuple[str, str], ...]) -> None:
            x = 10
            for text, key in parts:
                item = canvas.create_text(
                    x, y, text=text, anchor="w", font=font,
                    fill=self.prompt_color if key == "prompt" else palette[key])
                right = canvas.bbox(item)
                x = (right[2] if right else x) + 2

        y = 4 + line_height // 2
        for parts in lines:
            write(y, parts)
            y += line_height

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
        for name, options in (
            ("cmd_entry", {"insertbackground": color}),
            ("log_text", {"insertbackground": color}),
            ("output_cursor", {"bg": color}),
        ):
            widget = getattr(self, name, None)
            if widget is None:
                continue
            try:
                widget.configure(**options)
            except tk.TclError:
                pass
        try:
            self.log_text.tag_configure("prompt", foreground=color)
        except (AttributeError, tk.TclError):
            pass
        self._draw_theme_preview()

    def _apply_font_size(self, size: int) -> None:
        """Rebuild the terminal fonts at size and repaint every widget using them."""
        self.font_size = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size)))
        self._setup_fonts()
        for widget, font in (
            (getattr(self, "log_text", None), self.mono_small),
            (getattr(self, "prompt_label", None), self.mono_small),
            (getattr(self, "cmd_entry", None), self.mono_small),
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
        self._size_prompt_line()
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
        # The label is "<name> #RRGGBB" in the interface language, so the hex
        # value is what identifies a preset, not the word in front of it.
        if choice == tr(CUSTOM_COLOR_LABEL) or choice.startswith(
                tr(CUSTOM_COLOR_LABEL) + " "):
            _rgb, picked = colorchooser.askcolor(
                color=self.prompt_color, parent=self.options_win,
                title=tr("Prompt color"))
            if picked:
                self._apply_prompt_color(picked.upper())
            else:
                # Cancelled: put the previous choice back in the box.
                self.prompt_color_var.set(self._color_label(self.prompt_color))
            return
        match = re.search(r"#[0-9A-Fa-f]{6}", choice)
        if match:
            self._apply_prompt_color(match.group(0).upper())

    def _toggle_password(self) -> None:
        """Show or mask the password entry."""
        self.password_entry.configure(
            show="" if self.show_password_var.get() else "*")

    def _browse_key(self) -> None:
        """Let the user pick a private key file."""
        initial = Path.home() / ".ssh"
        path = filedialog.askopenfilename(
            title=tr("Select SSH private key"), parent=self.options_win,
            initialdir=str(initial) if initial.is_dir() else str(Path.home()))
        if path:
            self.key_var.set(path)

    def _browse_dir(self) -> None:
        """Let the user pick the directory clones are saved under."""
        initial = Path(self.options.download_dir or "").expanduser()
        path = filedialog.askdirectory(
            title=tr("Select download directory"), parent=self.options_win,
            initialdir=(str(initial) if initial.is_dir()
                        else str(Path.home())))
        if path:
            self.dir_var.set(os.path.normpath(path))

    def _browse_repo_dir(self) -> None:
        """Let the user select a local work tree for sync operations."""
        initial = configured_sync_repo(self._git_from_fields(), self.config_path)
        path = filedialog.askdirectory(
            title=tr("Select default sync repository"), parent=self.options_win,
            initialdir=str(initial if initial and initial.is_dir() else self.cwd))
        if path:
            self.repo_dir_var.set(os.path.normpath(path))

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
        try:
            budget = _budget_bytes(self.traffic_budget_var.get(), self.traffic_budget_unit_var.get())
        except ValueError as exc:
            raise RelayError(str(exc)) from exc
        remote = Remote(
            host=self.host_var.get().strip(),
            user=self.user_var.get().strip(),
            port=port,
            password=self.password_var.get(),
            key=self.key_var.get().strip(),
            backend=self.backend_var.get() or "auto",
            traffic_budget_bytes=budget,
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
            cache=self.clone_cache_var.get(),
            resume=self.clone_resume_var.get(),
        )

    def _git_from_fields(self) -> GitOptions:
        """Read the sync defaults from the current GUI fields."""
        return replace(self.git, mode=self.mode_var.get() or "relay",
                       repo_dir=self.repo_dir_var.get().strip(),
                       repositories=tuple(line.strip() for line in
                                          self.repo_list.get("1.0", "end-1c").splitlines()
                                          if line.strip()))

    def _save_settings(self, profile_target: Path | None = None) -> bool:
        """Validate and persist the config and the encrypted password; True on success."""
        target_path = profile_target or self.config_path
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
            git = self._git_from_fields()
            if profile_target is not None:
                repo_dir = configured_sync_repo(git, self.config_path)
                git = replace(git, repo_dir=str(repo_dir) if repo_dir else "",
                              repositories=tuple(str(config_relative_path(repo, self.config_path))
                                                 for repo in git.repositories))
            right_click_copy_paste = self.right_click_copy_paste_var.get()
            force_clone = self.force_clone_var.get()
            window_opacity = round(self.opacity_scale.get())
            # The config never contains the password. On Windows it is kept
            # encrypted with DPAPI beside the config; elsewhere it stays in
            # memory or in GIT_RELAY_PASSWORD.
            save_config(target_path, remote, options, git,
                        self.prompt_color, self.font_size,
                        self.window_cols, self.window_rows,
                        right_click_copy_paste=right_click_copy_paste,
                        window_opacity=window_opacity, force_clone=force_clone,
                        theme=self.theme)
            password_stored = relay_secret.save_password(target_path, remote.password)
        except Exception as exc:
            self._set_options_status(tr("Save failed: {error}").format(error=exc), error=True)
            self._error(f"cannot save the settings: {exc}")
            return False
        # Publish to memory as well: on Close, _fill_fields_from_memory would
        # otherwise write the old values back and the edit would look unsaved.
        self.remote, self.options, self.git = remote, options, git
        self.config_prompt_color = self.prompt_color
        self.config_theme = self.theme
        self.config_font_size = self.font_size
        self.config_window_cols = self.window_cols
        self.config_window_rows = self.window_rows
        self.right_click_copy_paste = right_click_copy_paste
        self.force_clone = force_clone
        self.config_window_opacity = window_opacity
        if profile_target is not None:
            self.config_path = profile_target
            self._fill_fields_from_memory()
        self._refresh_prompt()
        if remote.password and relay_secret.is_available():
            if password_stored:
                self._set_options_status(
                    tr("Saved to {path} (password encrypted for this Windows user)").format(
                        path=self.config_path))
                self._append(
                    f"[gui] settings saved; password encrypted with DPAPI: {self.config_path}\n")
                self.status_var.set(tr("settings saved; password stored encrypted for this user"))
            else:
                self._set_options_status(
                    tr("Saved to {path}, but the password could not be stored").format(
                        path=self.config_path),
                    error=True)
                self._append(
                    f"[gui] settings saved, but the encrypted password could not be written: "
                    f"{relay_secret.secret_path(self.config_path)}\n")
                self.status_var.set(tr("settings saved; password not stored"))
        else:
            self._set_options_status(tr("Saved to {path}").format(path=self.config_path))
            self._append(f"[gui] settings saved (password not stored): {self.config_path}\n")
            self.status_var.set(tr("settings saved; the password is not written to disk"))
        return True

    def _save_and_close(self) -> None:
        """Save button: apply the settings and close the dialog when that worked."""
        if self._save_settings():
            self._hide_options()

    def _test_connection(self, repo_url: str = "") -> None:
        """Validate the fields, then run the connection check as a background task."""
        try:
            remote = self._remote_from_fields()
            options = self._options_from_fields()
        except RelayError as exc:
            # The Options dialog covers the terminal, so the log alone would
            # read as "the click did nothing": say it in a popup as well.
            self._error(f"invalid settings: {exc}")
            self._popup(tr("Test connection failed"),
                        tr("Invalid settings: {error}").format(error=exc), error=True)
            return
        target = f"{remote.user}@{remote.host}:{remote.port}"
        cache_dir = self.git.cache_dir

        def action() -> None:
            """Run check and turn a non-zero exit into a RelayError."""
            if check(remote, self.verbose, options=options, cache_dir=cache_dir, repo_url=repo_url) != 0:
                reason = f"cannot connect to {target}"
                if not remote.password and not remote.key:
                    reason += ("; no password or private key is set "
                               "(enter the password or set GIT_RELAY_PASSWORD)")
                raise RelayError(reason)

        self._start_task(tr("Test connection"), action, tr("connection check passed"),
                         notify=True,
                         success_message=tr("Connected to {target}").format(target=target))

    def _load_config_from(self, path_text: str) -> bool:
        """Switch to another config file, reporting failures in the terminal."""
        path = Path(_msys_to_windows(path_text)).expanduser()
        try:
            remote, options, git = load_config(path)
        except (RelayError, OSError) as exc:
            self._error(f"failed to read the config: {exc}")
            return False
        if not remote.password:
            remote.password = relay_secret.load_password(path)
        self.remote, self.options, self.git = remote, options, git
        self.config_path = path
        ui_settings = _read_ui_settings(path)
        self.config_prompt_color = ui_settings["color"]
        self.config_theme = ui_settings["theme"]
        self.config_font_size = ui_settings["font_size"]
        self.config_window_cols = ui_settings["cols"]
        self.config_window_rows = ui_settings["rows"]
        self.right_click_copy_paste = ui_settings["right_click_copy_paste"]
        self.force_clone = ui_settings["force_clone"]
        self.config_window_opacity = ui_settings["window_opacity"]
        self._apply_config()
        self._append(f"[git-relay] switched to config file: {path}\n")
        return True
