"""The Options dialog: one page per group of settings.

Mixed into :class:`git_relay_gui.RelayGUI`. Every widget here edits the live
terminal immediately (font size, prompt colour, window grid) and the config is
only written to disk when the user saves.
"""

from __future__ import annotations

import calendar
import os
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import tkinter as tk
from tkinter import colorchooser, filedialog, font as tkfont, simpledialog, ttk

import relay_history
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
    _msys_to_windows,
    _read_ui_settings,
    save_config,
)


class OptionsMixin:
    """The Options dialog: page list, four forms, and their persistence."""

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
        nav.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        nav.columnconfigure(0, weight=1)
        nav.rowconfigure(0, weight=1)
        self.options_nav = nav
        nav_font = tkfont.Font(font="TkDefaultFont")
        line_height = nav_font.metrics("linespace")
        row_height = line_height + 10
        nav_top = 8
        rule_x = 14
        stub_x = 23
        text_x = 29
        widest = max(nav_font.measure(name) for name in OPTIONS_PAGES)
        canvas = tk.Canvas(
            nav, bg=LIGHT_LIST_BG, bd=0, highlightthickness=0, takefocus=0,
            width=max(164, text_x + widest + 24),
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
            box = canvas.create_rectangle(
                text_x - 4, y - selection_half_height,
                text_x + nav_font.measure(name) + 4, y + selection_half_height,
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
        pages = ttk.Frame(viewport)
        pages.columnconfigure(0, weight=1)
        page_window = viewport.create_window(0, 0, window=pages, anchor="nw")

        def fit_page(_event=None) -> None:
            page = self.options_pages[OPTIONS_PAGES[self.options_page_index]]
            width = viewport.winfo_width()
            required_width = page.winfo_reqwidth()
            viewport.itemconfigure(page_window, width=max(width, required_width))
            if required_width > width:
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()
                viewport.xview_moveto(0)

        viewport.bind("<Configure>", fit_page)
        pages.bind("<Configure>", lambda _event: viewport.configure(scrollregion=viewport.bbox(page_window)))
        self.options_viewport = viewport
        self._fit_options_page = fit_page
        win.bind("<MouseWheel>", self._scroll_options_page)
        win.bind("<Button-4>", self._scroll_options_page)
        win.bind("<Button-5>", self._scroll_options_page)
        win.bind("<FocusIn>", self._reveal_options_focus)
        self.options_pages: dict[str, ttk.Frame] = {}
        for name in OPTIONS_PAGES:
            page = ttk.Frame(pages)
            page.columnconfigure(0, weight=1)
            self.options_pages[name] = page

        self._build_options_connection(self.options_pages["Connection"])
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
        width = min(840, win.winfo_screenwidth() - 48)
        height = min(550, win.winfo_screenheight() - 104)
        win.geometry(f"{width}x{height}")
        win.minsize(min(width, 740), min(height, 420))
        self.options_win = win

    def _scroll_options_page(self, event) -> str | None:
        """Scroll the form while leaving scrolling inside tables and text boxes intact."""
        if isinstance(event.widget, (ttk.Treeview, tk.Text)):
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
        self._check(local, "Delete existing destination before cloning",
                    self.force_clone_var).grid(row=2, column=0, columnspan=4,
                                               sticky="w", pady=4)
        self._check(local, "Reuse remote clone cache", self.clone_cache_var).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=2)
        self._check(local, "Resume interrupted clone transfers", self.clone_resume_var).grid(
            row=4, column=0, columnspan=4, sticky="w", pady=2)

        sync = self._section(page, 2, "Sync repository")
        self._field(sync, 0, "Directory", self.repo_dir_var, span=2)
        self._button(sync, "Browse...", self._browse_repo_dir).grid(
            row=0, column=3, sticky="w", padx=(10, 0), pady=4)
        self._hint(sync, "Default local repository for fetch, pull and push.\n"
                         "Leave empty to use the current session's repository.", 1)

    def _build_options_appearance(self, page: ttk.Frame) -> None:
        """Build the prompt colour and mouse settings."""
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
        mouse = self._section(page, 1, "Mouse")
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
        self._hint(size, "Columns and rows are counted in characters.\n"
                          f"0 x 0 means the default window "
                          f"({DEFAULT_WIN_WIDTH} x {DEFAULT_WIN_HEIGHT}).", 1,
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
        self.traffic_period = tk.StringVar(value="All time")
        self.traffic_from = tk.StringVar()
        self.traffic_to = tk.StringVar()
        periods = ttk.Combobox(filters, textvariable=self.traffic_period, state="readonly", width=13,
                               values=("All time", "This month", "Last month", "Custom"))
        periods.grid(row=0, column=0, columnspan=2, sticky="w")
        periods.bind("<<ComboboxSelected>>", lambda _event: self._refresh_traffic())
        self.traffic_date_buttons = []
        for row, label, value, other in (
            (1, "From", self.traffic_from, self.traffic_to),
            (2, "To", self.traffic_to, self.traffic_from),
        ):
            self._label(filters, label).grid(row=row, column=0, sticky="w", padx=(0, 10))
            button = ttk.Button(
                filters, text="Select date…", width=16,
                command=lambda label=label, value=value, other=other:
                    self._pick_traffic_date(label, value, other))
            button.grid(row=row, column=1, sticky="w", pady=4)
            self.traffic_date_buttons.append((button, value))
        self._field(filters, 3, "Monthly budget (bytes)", self.traffic_budget_var)
        self.traffic_budget_bar = ttk.Progressbar(filters, maximum=100)
        self.traffic_budget_bar.grid(row=4, column=0, sticky="ew", padx=(0, 10))
        self.traffic_budget_status = self._label(filters, "", LIGHT_DIM)
        self.traffic_budget_status.grid(row=4, column=1, columnspan=3, sticky="w")
        meter = self._section(page, 1, "Relay traffic by address")
        meter.columnconfigure(0, weight=1)
        columns = ("host", "repository", "upstream", "returned", "uploaded")
        style = ttk.Style(meter)
        row_height = tkfont.nametofont("TkDefaultFont").metrics("linespace") + 8
        style.configure("OptionsTraffic.Treeview", rowheight=row_height)
        self.traffic_table = ttk.Treeview(meter, columns=columns, show="headings",
                                          displaycolumns=("host", "upstream", "returned", "uploaded"),
                                          height=8, style="OptionsTraffic.Treeview")
        for name, title, width in zip(columns,
                ("Relay host", "Repository", "Downloaded", "Returned", "Uploaded"), (145, 180, 110, 110, 110)):
            anchor = "w" if name in ("host", "repository") else "e"
            self.traffic_table.heading(name, text=title, anchor=anchor)
            self.traffic_table.column(name, width=width, anchor=anchor)
        self.traffic_table.grid(row=0, column=0, sticky="ew")
        scrollbar = ttk.Scrollbar(meter, command=self.traffic_table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(meter, orient="horizontal", command=self.traffic_table.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.traffic_table.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        self.traffic_status = self._label(meter, "", LIGHT_DIM)
        self.traffic_status.grid(row=2, column=0, sticky="w", pady=4)
        actions = ttk.Frame(meter)
        actions.grid(row=3, column=0, sticky="ew")
        self.traffic_by_repo = tk.BooleanVar(value=False)
        self._check(actions, "By repository", self.traffic_by_repo, self._refresh_traffic).pack(side="left")
        self._button(actions, "Export CSV…", self._export_traffic).pack(side="right", padx=(8, 0))
        self._button(actions, "Refresh", self._refresh_traffic).pack(side="right")
        self._hint(meter, "Downloaded: upstream Git packs received by the relay.\n"
                          "Returned: archives and bundles received from the relay.\n"
                          "Uploaded: push bundles sent to the relay.", 4, column=0, span=2)

    def _pick_traffic_date(self, label: str, value: tk.StringVar,
                           other: tk.StringVar) -> None:
        """Pick a calendar day or clear one end of the inclusive date range."""
        parent = self.options_win
        panel = "#FFFFFF"
        text = "#182433"
        muted = "#586779"
        accent = "#195DB0"
        hover = "#E8F2FF"
        picker = tk.Toplevel(parent, bg=panel)
        picker.title("Start date" if label == "From" else "End date")
        picker.transient(parent)
        picker.resizable(False, False)
        picker.bind("<Escape>", lambda _event: picker.destroy())

        selected = value.get()
        today = date.today()
        reference = selected or other.get() or today.isoformat()
        month = date.fromisoformat(reference).replace(day=1)
        limit = date.fromisoformat(other.get()) if other.get() else None
        first = limit if limit and label == "To" else date.min
        last = limit if limit and label == "From" else date.max

        def apply_day(day: str) -> None:
            value.set(day)
            self.traffic_period.set("Custom")
            picker.destroy()
            self._refresh_traffic()

        def move_month(direction: int) -> None:
            nonlocal month
            offset = -1 if direction < 0 else 32
            month = (month + timedelta(days=offset)).replace(day=1)
            draw_month()

        body = tk.Frame(picker, bg=panel)
        body.pack(padx=14, pady=12)
        normal_font = tkfont.nametofont("TkDefaultFont")
        heading_font = (normal_font.actual("family"), normal_font.actual("size") + 2, "bold")
        cell_width = max(38, max(normal_font.measure(day) for day in calendar.day_abbr) + 12)
        cell_height = max(32, normal_font.metrics("linespace") + 12)

        def flat_button(caption, command, *, fill=panel, ink=text, hover_fill=hover) -> tk.Button:
            button = tk.Button(body, text=caption, command=command, font=normal_font,
                               bg=fill, fg=ink, activebackground=hover_fill, activeforeground=ink,
                               disabledforeground="#8793A2", highlightbackground=fill,
                               highlightcolor=accent, highlightthickness=1,
                               borderwidth=0, relief="flat", overrelief="flat", padx=4, pady=2)

            def activate_hover(_event) -> None:
                if button.cget("state") != "disabled":
                    button.configure(bg=hover_fill, highlightbackground=hover_fill)

            def reset_hover(_event) -> None:
                if button.cget("state") != "disabled":
                    button.configure(bg=fill, highlightbackground=fill)

            def invoke(_event) -> str:
                button.invoke()
                return "break"

            button.bind("<Enter>", activate_hover)
            button.bind("<Leave>", reset_hover)
            button.bind("<Return>", invoke)
            return button

        previous = flat_button("‹", lambda: move_month(-1), fill="#F3F6FA")
        previous.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        heading = tk.Label(body, anchor="center", bg=panel, fg=text, font=heading_font)
        heading.grid(row=0, column=1, columnspan=5, sticky="ew")
        following = flat_button("›", lambda: move_month(1), fill="#F3F6FA")
        following.grid(row=0, column=6, sticky="nsew", padx=2, pady=2)
        body.rowconfigure(0, minsize=cell_height)
        for column, weekday in enumerate(calendar.day_abbr):
            tk.Label(body, text=weekday, anchor="center", bg=panel, fg=muted,
                     font=normal_font).grid(row=1, column=column, sticky="ew", pady=(10, 4))
            body.columnconfigure(column, minsize=cell_width, uniform="calendar_day")

        divider = tk.Frame(body, bg="#E2E8F0", height=1)
        clear = flat_button("Clear date", lambda: apply_day(""), ink=accent)
        if not selected:
            clear.configure(state="disabled")
        cancel = flat_button("Cancel", picker.destroy, fill="#F3F6FA")

        day_buttons: list[tk.Button] = []

        def draw_month() -> None:
            heading.configure(text=f"{calendar.month_name[month.month]} {month.year}")
            previous.configure(state="disabled" if month == date.min else "normal")
            following.configure(state="disabled" if month == date.max.replace(day=1) else "normal")
            for button in day_buttons:
                button.destroy()
            day_buttons.clear()
            weeks = calendar.Calendar().monthdayscalendar(month.year, month.month)
            for row in range(2, 8):
                body.rowconfigure(row, minsize=cell_height if row < 2 + len(weeks) else 0)
            for row, week in enumerate(weeks, 2):
                for column, day in enumerate(week):
                    if not day:
                        continue
                    current = month.replace(day=day)
                    iso_day = current.isoformat()
                    if iso_day == selected:
                        fill, ink, hover_fill = accent, panel, "#124A90"
                    elif current == today:
                        fill, ink, hover_fill = hover, accent, "#D5E8FF"
                    else:
                        fill, ink, hover_fill = panel, text, hover
                    button = flat_button(str(day), lambda day=iso_day: apply_day(day),
                                         fill=fill, ink=ink, hover_fill=hover_fill)
                    if current < first or current > last:
                        button.configure(state="disabled", bg=panel, highlightbackground=panel)
                    button.grid(row=row, column=column, sticky="nsew", padx=2, pady=2)
                    day_buttons.append(button)
            footer = 2 + len(weeks)
            divider.grid(row=footer, column=0, columnspan=7, sticky="ew", pady=(9, 7))
            clear.grid(row=footer + 1, column=0, columnspan=3, sticky="w", ipadx=4)
            cancel.grid(row=footer + 1, column=4, columnspan=3, sticky="e", ipadx=8)

        draw_month()
        picker.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - picker.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - picker.winfo_reqheight()) // 2
        picker.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        picker.grab_set()
        picker.focus_force()

    def _traffic_bounds(self) -> tuple[str, str] | None:
        view = self.traffic_period.get()
        if view == "Custom":
            return relay_traffic.period(start=self.traffic_from.get(), end=self.traffic_to.get())
        return relay_traffic.period(month={"This month": "current", "Last month": "previous"}.get(view, ""))

    def _export_traffic(self) -> None:
        try:
            data = relay_traffic.export_csv(self._traffic_bounds(), by_repo=self.traffic_by_repo.get())
            path = filedialog.asksaveasfilename(parent=self.options_win, defaultextension=".csv",
                                                filetypes=(("CSV files", "*.csv"),))
            if path:
                with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
                    handle.write(data)
        except (ValueError, OSError) as exc:
            self.traffic_status.configure(text=str(exc))

    def _refresh_traffic(self) -> None:
        view = self.traffic_period.get()
        for button, value in self.traffic_date_buttons:
            button.configure(text=(value.get() if view == "Custom" else "") or "Select date…")
        by_repo = self.traffic_by_repo.get()
        columns = self.traffic_table.cget("columns")
        self.traffic_table.configure(displaycolumns=columns if by_repo else tuple(
            column for column in columns if column != "repository"))
        self.traffic_budget_bar.configure(value=0)
        self.traffic_budget_status.configure(text="Monthly budget disabled")
        for row in self.traffic_table.get_children():
            self.traffic_table.delete(row)
        try:
            rows = relay_traffic.details(self._traffic_bounds(), by_repo=by_repo)
            budget = int(self.traffic_budget_var.get() or 0)
            host = relay_traffic.normalize_host(self.host_var.get())
            if budget > 0 and host:
                month = relay_traffic.details(relay_traffic.period(month="current"))
                used = next((up + back + upload for address, _, up, back, upload in month if address == host), 0)
                self.traffic_budget_bar.configure(value=min(100, used / budget * 100))
                self.traffic_budget_status.configure(
                    text=f"This month on {host}: {format_size(used)} / {format_size(budget)}")
            elif budget < 0:
                raise ValueError("Monthly budget must be non-negative.")
        except (OSError, ValueError) as exc:
            self.traffic_status.configure(text=str(exc))
            return
        for host, repo, upstream, returned, uploaded in rows:
            self.traffic_table.insert("", "end", values=(host, repo or "(unknown)", format_size(upstream),
                                                          format_size(returned), format_size(uploaded)))
        self.traffic_status.configure(text="" if rows else "No relay traffic recorded yet.")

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
        self.profile_choice.configure(values=["(Main config)", *names])
        active = self.config_path.stem if self.config_path.parent.name == "profiles" else "(Main config)"
        self.profile_choice.set(active)

    def _open_profile(self) -> None:
        if self.running or self.shell_running or self.pending_prompt is not None:
            self._set_options_status("Wait for the current command before switching profiles.", error=True)
            return
        name = self.profile_choice.get()
        try:
            path = (self.base_config_path if name == "(Main config)"
                    else profile_path(self.base_config_path, name))
        except RelayError as exc:
            self._set_options_status(str(exc), error=True)
            return
        if self._load_config_from(str(path)):
            self._refresh_profiles()
            self._set_options_status(f"Loaded {path}")

    def _save_profile(self) -> None:
        name = simpledialog.askstring("Save relay profile", "Profile name", parent=self.options_win)
        if not name:
            return
        try:
            path = profile_path(self.base_config_path, name.strip(), must_exist=False)
            if path.exists():
                raise RelayError("That profile already exists. Load it and use Apply to update it.")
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
        path = filedialog.askdirectory(parent=self.options_win, title="Choose a repository")
        if path:
            head = "\n" if self.repo_list.get("1.0", "end-1c") else ""
            self.repo_list.insert("end", head + path)

    def _fetch_batch_from_options(self) -> None:
        with relay_history.track(["fetch-all"]):
            if self._start_fetch_all():
                self._hide_options()
            else:
                self._set_options_status("Batch fetch could not start. Check the terminal message.", error=True)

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

    # ---------- Config and task orchestration ----------
    def _fill_fields_from_memory(self) -> None:
        """Push the in-memory config into the Tk variables (startup and cancel)."""
        self.host_var.set(self.remote.host)
        self.port_var.set(str(self.remote.port))
        self.user_var.set(self.remote.user)
        self.password_var.set(self.remote.password)
        self.key_var.set(self.remote.key)
        self.backend_var.set(self.remote.backend)
        self.traffic_budget_var.set(str(self.remote.traffic_budget_bytes))
        self.depth_var.set(str(self.options.depth))
        self.branch_var.set(self.options.branch)
        self.recurse_var.set(self.options.recurse_submodules)
        self.clone_cache_var.set(self.options.cache)
        self.clone_resume_var.set(self.options.resume)
        self.mode_var.set(self.git.mode)
        self.repo_dir_var.set(self.git.repo_dir)
        self.repo_list.delete("1.0", "end")
        self.repo_list.insert("1.0", "\n".join(self.git.repositories))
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

    def _browse_repo_dir(self) -> None:
        """Let the user select a local work tree for sync operations."""
        initial = configured_sync_repo(self._git_from_fields(), self.config_path)
        path = filedialog.askdirectory(
            title="Select default sync repository", parent=self.options_win,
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
            budget = int(self.traffic_budget_var.get().strip() or "0")
        except ValueError:
            raise RelayError("monthly traffic budget must be a whole number of bytes")
        if budget < 0:
            raise RelayError("monthly traffic budget cannot be negative")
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
        """Validate and persist the config, leaving the password out; True on success."""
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
            # The password is never persisted: it lives in memory or in
            # GIT_RELAY_PASSWORD.
            save_config(profile_target or self.config_path, remote, options, git,
                        self.prompt_color, self.font_size,
                        self.window_cols, self.window_rows,
                        right_click_copy_paste=right_click_copy_paste,
                        window_opacity=window_opacity, force_clone=force_clone)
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
        self.right_click_copy_paste = right_click_copy_paste
        self.force_clone = force_clone
        self.config_window_opacity = window_opacity
        if profile_target is not None:
            self.config_path = profile_target
            self._fill_fields_from_memory()
        self._refresh_prompt()
        self._set_options_status(f"Saved to {self.config_path}")
        self._append(f"[gui] settings saved (password not stored): {self.config_path}\n")
        self.status_var.set("settings saved; the password is not written to disk")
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
            self._popup("Test connection failed", f"Invalid settings: {exc}", error=True)
            return
        target = f"{remote.user}@{remote.host}:{remote.port}"
        cache_dir = self.git.cache_dir

        def action() -> None:
            """Run check and turn a non-zero exit into a RelayError."""
            if check(remote, self.verbose, options=options, cache_dir=cache_dir, repo_url=repo_url) != 0:
                raise RelayError(f"cannot connect to {target}")

        self._start_task("Test connection", action, "connection check passed",
                         notify=True, success_message=f"Connected to {target}")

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
        ui_settings = _read_ui_settings(path)
        self.config_prompt_color = ui_settings["color"]
        self.config_font_size = ui_settings["font_size"]
        self.config_window_cols = ui_settings["cols"]
        self.config_window_rows = ui_settings["rows"]
        self.right_click_copy_paste = ui_settings["right_click_copy_paste"]
        self.force_clone = ui_settings["force_clone"]
        self.config_window_opacity = ui_settings["window_opacity"]
        self._apply_config()
        self._append(f"[git-relay] switched to config file: {path}\n")
        return True
