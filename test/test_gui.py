import os
import queue
import struct
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from support import TempCase

import git_relay_gui_launcher as launcher
import git_relay_i18n as i18n
import git_relay_theme as theme_module
import relay_history
import relay_secret
import relay_traffic
import win_cpu
from relay_common import CloneOptions, GitOptions, RelayError, Remote, load_config

try:
    import tkinter as tk
except ImportError:
    tk = None
else:
    import git_relay_gui as gui_module
    import git_relay_gui_common as common
    import git_relay_gui_options as options_module
    from git_relay_gui_options import OptionsMixin, _budget_bytes, _budget_fields


def _destroy_root(root):
    for callback in root.tk.call("after", "info"):
        root.tk.call("after", "cancel", callback)
    root.destroy()


class LauncherTests(TempCase):
    def test_drive_root_and_surrounding_quotes(self):
        self.assertEqual(launcher._clean_directory('"F:"'), "F:\\")
        self.assertEqual(launcher._clean_directory('"F:\\some folder"'), "F:\\some folder")

    def test_options_are_forwarded_to_gui(self):
        run_gui = Mock(return_value=0)
        session = SimpleNamespace(run_gui=run_gui)
        with patch.dict(sys.modules, {"git_relay_gui": session}), \
             patch.object(sys, "argv", ["git-relay", "-c", "config.toml", "--profile", "office", "F:"]):
            self.assertEqual(launcher.main(), 0)
        self.assertEqual(run_gui.call_args.args[0].name, "config.toml")
        self.assertEqual(run_gui.call_args.kwargs, {"profile": "office", "start_dir": "F:\\"})


@unittest.skipIf(tk is None, "Tkinter is unavailable")
class GuiHelpersTests(TempCase):
    def test_windows_lscpu_reports_local_topology(self):
        def record(kind, fields):
            return struct.pack("<II", kind, 8 + len(fields)) + fields

        group0 = struct.pack("<QH6x", 0b11, 0)
        group1 = struct.pack("<QH6x", 0b1, 1)
        cache = struct.pack("<BBHIi20x", 1, 8, 64, 32 * 1024, 2) + group0
        data = b"".join((
            record(0, struct.pack("<22xH", 1) + group0),
            record(0, struct.pack("<22xH", 1) + group1),
            record(3, struct.pack("<22xH", 2) + group0 + group1),
            record(1, struct.pack("<I18xH", 0, 0) + group0),
            record(6, struct.pack("<I18xH", 1, 1) + group1),
            record(2, cache), record(2, cache),
        ))
        topology = win_cpu._parse_topology(data, pointer_size=8)
        info = win_cpu._SystemInfo(architecture=9, page_size=4096)
        report = win_cpu._format_summary(info, {"ProcessorNameString": "Example CPU"}, topology, {21, 40})
        values = dict(tuple(part.strip() for part in line.split(":", 1)) for line in report.splitlines() if ":" in line)
        self.assertEqual(values["Architecture"], "x86_64")
        self.assertEqual(values["CPU(s)"], "3")
        self.assertEqual(values["On-line CPU(s) list"], "0-1,64")
        self.assertEqual(values["Core(s)"], "2")
        self.assertEqual(values["Socket(s)"], "1")
        self.assertEqual(values["Thread(s) per core"], "1, 2")
        self.assertEqual(values["Model name"], "Example CPU")
        self.assertEqual(values["L1d"], "64.0 KiB (2 instances)")
        self.assertEqual(values["NUMA node0 CPU(s)"], "0-1")
        self.assertEqual(values["NUMA node1 CPU(s)"], "64")
        self.assertEqual(values["Flags (Windows)"], "avx2")
        self.assertEqual(values["Virtualization firmware"], "enabled")

    def test_windows_lscpu_uses_the_builtin_without_using_the_shell(self):
        terminal = SimpleNamespace(running=False, shell_running=False, _reset_stale_state=Mock(),
                                   _start_task=Mock(), _append=Mock(), _run_shell=Mock())
        with patch.object(gui_module.os, "name", "nt"), \
             patch.object(gui_module, "windows_cpu_summary", return_value="CPU summary\n"):
            gui_module.RelayGUI._dispatch(terminal, ["lscpu"], "lscpu")
            terminal._append.assert_called_once_with("CPU summary\n")
            gui_module.RelayGUI._dispatch(terminal, ["lscpu", "--help"], "lscpu --help")
        terminal._run_shell.assert_not_called()
        terminal._start_task.assert_not_called()
        self.assertIn("Usage: lscpu", terminal._append.call_args.args[0])

    def test_monthly_budget_units_round_trip_without_changing_bytes(self):
        self.assertEqual(_budget_bytes("1.5", "GiB"), 1610612736)
        self.assertEqual(_budget_bytes("512", "MiB"), 536870912)
        self.assertEqual(_budget_fields(50 << 30), ("50", "GiB"))
        self.assertEqual(_budget_fields(1536), ("1.5", "KiB"))
        for budget in (0, 31, 1048577, 1610612736, 1999999999, 2 << 40):
            with self.subTest(budget=budget):
                self.assertEqual(_budget_bytes(*_budget_fields(budget)), budget)
        for amount in ("-1", "abc", "0.5", "NaN"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                _budget_bytes(amount, "B")

    def test_terminal_help_uses_cli_help_for_top_level_and_subcommands(self):
        terminal = SimpleNamespace(_append=Mock())
        for command in ("", "check", "clone", "branches", "cache", "history", "traffic", "fetch", "fetch-all"):
            with self.subTest(command=command):
                args = [command, "--help"] if command else ["--help"]
                gui_module.RelayGUI._git_relay(terminal, args)
                terminal._append.assert_called_with(gui_module.build_parser(command).format_help())

    def test_terminal_history_uses_the_shared_report(self):
        with relay_history.track(["clone", "repo"]):
            relay_history.add_transfer(1024, 2048, 1_000_000_000, 1_000_000_000)
        terminal = SimpleNamespace(_append=Mock())
        gui_module.RelayGUI._show_history(terminal, [])
        terminal._append.assert_called_with("git-relay clone repo\n", single_line=True)
        expected = relay_history.format_report(relay_history.recent(), detail=True) + "\n"
        for flag in ("--detail", "--details"):
            gui_module.RelayGUI._show_history(terminal, [flag])
            terminal._append.assert_called_with(expected, single_line=True)

    def test_argument_splitting_preserves_windows_backslashes(self):
        line = r'git-relay clone https://example.org/repo.git "D:\work area\repo"'
        self.assertEqual(gui_module._split_args(line)[-1], r"D:\work area\repo")
        with self.assertRaisesRegex(ValueError, "unterminated"):
            gui_module._split_args('clone "broken')

    def test_gui_flags_and_double_dash(self):
        args = gui_module._parse_clone_args(["--depth=3", "--cache", "--no-resume", "--force",
                                             "url", "--", "--folder"])
        self.assertEqual((args["depth"], args["cache"], args["resume"], args["force"], args["dest"]),
                         (3, True, False, True, "--folder"))
        self.assertIsNone(gui_module._parse_clone_args(["--mirror", "url"]))
        with self.assertRaisesRegex(ValueError, "integer"):
            gui_module._parse_clone_args(["--depth=no", "url"])

    def test_progress_injection_respects_quiet_and_shell_commands(self):
        self.assertEqual(gui_module._inject_progress('git clone "url"'), 'git clone --progress "url"')
        for command in ("git fetch -q", "git push --progress", "git log", "echo git fetch"):
            self.assertEqual(gui_module._inject_progress(command), command)

    def test_worker_writers_send_the_shapes_expected_by_pollers(self):
        target = queue.Queue()
        gui_module.QueueWriter(target).write("line")
        gui_module.StatusWriter(target).write("progress\r")
        gui_module.StatusWriter(target).write("")
        self.assertEqual(target.get_nowait(), "line")
        self.assertEqual(target.get_nowait(), ("out", "progress\r"))
        self.assertTrue(target.empty())

    def test_ui_settings_round_trip_and_no_password(self):
        path = self.root / "conf.toml"
        common.save_config(path, Remote(host="relay", password="hidden"), CloneOptions(cache=True),
                           GitOptions(repositories=("repo",)), right_click_copy_paste=True,
                           window_opacity=70, force_clone=True)
        settings = common._read_ui_settings(path)
        self.assertTrue(settings["right_click_copy_paste"] and settings["force_clone"])
        self.assertEqual(settings["window_opacity"], 70)
        self.assertNotIn("hidden", path.read_text(encoding="utf-8"))
        self.assertEqual(load_config(path)[2].repositories, ("repo",))

    def test_options_git_settings_trim_empty_batch_entries(self):
        options = OptionsMixin()
        options.git = GitOptions(cache_dir="/mirror")
        options.mode_var = Mock(get=Mock(return_value="direct"))
        options.repo_dir_var = Mock(get=Mock(return_value=" repo "))
        options.repo_list = Mock(get=Mock(return_value="A\n\n B \n"))
        git = options._git_from_fields()
        self.assertEqual((git.mode, git.repo_dir, git.cache_dir, git.repositories),
                         ("direct", "repo", "/mirror", ("A", "B")))

    def test_test_connection_explains_missing_credentials(self):
        options = OptionsMixin()
        options.verbose = False
        options.git = GitOptions()
        options.host_var = Mock(get=Mock(return_value="relay.example"))
        options.user_var = Mock(get=Mock(return_value="git"))
        options.port_var = Mock(get=Mock(return_value="22"))
        options.password_var = Mock(get=Mock(return_value=""))
        options.key_var = Mock(get=Mock(return_value=""))
        options.backend_var = Mock(get=Mock(return_value="auto"))
        options.traffic_budget_var = Mock(get=Mock(return_value="0"))
        options.traffic_budget_unit_var = Mock(get=Mock(return_value="GiB"))
        options._options_from_fields = Mock(return_value=CloneOptions())
        options._start_task = Mock()
        options._error = Mock()
        options._popup = Mock()
        with patch.object(options_module, "check", return_value=1):
            options._test_connection()
            action = options._start_task.call_args.args[1]
            with self.assertRaisesRegex(RelayError, "no password or private key"):
                action()
        options._popup.assert_not_called()

    @unittest.skipUnless(os.name == "nt" and tk is not None, "Requires Windows and Tk")
    def test_password_survives_save_and_restart(self):
        def new_gui():
            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(str(exc))
            root.withdraw()
            return root, gui_module.RelayGUI(root, config, start_dir=self.root)

        config = self.root / "git-relay.toml"
        common.save_config(config, Remote(host="relay.example", user="git"),
                           CloneOptions(), GitOptions())
        root, gui = new_gui()
        gui.password_var.set("s3cret-pass")
        self.assertTrue(gui._save_settings())
        stored = relay_secret.secret_path(config).read_bytes()
        self.assertNotIn(b"s3cret-pass", stored)
        self.assertNotIn("s3cret-pass", config.read_text(encoding="utf-8"))
        _destroy_root(root)

        root, gui = new_gui()
        self.addCleanup(_destroy_root, root)
        self.assertEqual(gui.password_var.get(), "s3cret-pass")
        self.assertEqual(gui.password_entry.get(), "s3cret-pass")
        self.assertEqual(gui.remote.password, "s3cret-pass")
        # Test connection now uses the restored password without retyping it.
        self.assertEqual(gui._remote_from_fields().password, "s3cret-pass")

        gui.password_var.set("")
        self.assertTrue(gui._save_settings())
        self.assertFalse(relay_secret.secret_path(config).exists())
        self.assertEqual(relay_secret.load_password(config), "")

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_window_history_and_traffic_page_smoke(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        root.withdraw()
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._select_options_page(common.OPTIONS_PAGES.index("Traffic"))
        self.assertEqual(gui.traffic_status.cget("text"), "No relay traffic recorded yet.")
        gui._clear_log()
        gui._run_command()
        self.assertEqual(gui.log_text.index(gui.cmd_bar), "2.0")

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_terminal_output_prompt_and_status_share_left_edge(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._clear_log()
        gui._append("Terminal output\n")
        root.update()

        output_x = gui.log_text.winfo_rootx() + gui.log_text.bbox("1.0")[0]
        for label in (gui.prompt_label, gui.status_label):
            inset = sum(label.winfo_pixels(label.cget(option))
                        for option in ("padx", "borderwidth", "highlightthickness"))
            self.assertEqual(label.winfo_rootx() + inset, output_x)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_options_scroll_without_moving_the_footer(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._show_options()
        root.update()
        win = gui.options_win
        viewport = gui.options_viewport
        size = (win.winfo_width(), win.winfo_height())
        self.assertLessEqual(size[0], root.winfo_screenwidth() - 48)
        self.assertLessEqual(size[1], root.winfo_screenheight() - 80)
        connection = gui.options_pages["Connection"]
        self.assertEqual(viewport.xview(), (0.0, 1.0))
        self.assertLessEqual(connection.winfo_reqwidth(), viewport.winfo_width())
        for hint in gui._option_hints:
            self.assertLessEqual(int(hint.cget("wraplength")), viewport.winfo_width())

        # Force a short window on the tallest page so the form must scroll
        # vertically; the footer stays put and horizontal scrolling is still
        # unnecessary. Lift the minimum temporarily: at high DPI scaling it is
        # taller than the Traffic form.
        gui._select_options_page(common.OPTIONS_PAGES.index("Traffic"))
        min_width, min_height = win.minsize()
        win.minsize(1, 1)
        win.geometry(f"{size[0]}x300")
        root.update()
        self.assertLess(viewport.yview()[1], 1.0)
        self.assertEqual(viewport.xview(), (0.0, 1.0))
        self.assertTrue(gui.options_vscroll.winfo_ismapped())
        footer_y = gui.save_button.winfo_rooty()
        gui._scroll_options_page(SimpleNamespace(widget=viewport, num=5, delta=0))
        root.update()
        self.assertGreater(viewport.yview()[0], 0.0)
        self.assertEqual(gui.save_button.winfo_rooty(), footer_y)

        # Back at the real minimum height a compact page fits without scrolling.
        win.minsize(min_width, min_height)
        gui._select_options_page(common.OPTIONS_PAGES.index("Appearance"))
        win.geometry(f"{size[0]}x{min_height}")
        root.update()
        self.assertFalse(gui.options_pages["Connection"].winfo_ismapped())
        self.assertFalse(gui.options_vscroll.winfo_ismapped())
        self.assertEqual(viewport.yview(), (0.0, 1.0))
        self.assertEqual((win.winfo_width(), win.winfo_height()), (size[0], min_height))
        # Compact portrait-ish column rather than a stretched panel.
        self.assertLess(size[0], size[1] * 1.6)
        self.assertEqual(min_width, win.minsize()[0])

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_directories_page_holds_the_clone_and_sync_sections(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)

        def sections(name):
            return [child.cget("text") for child in gui.options_pages[name].winfo_children()]

        self.assertEqual(sections("Directories"),
                         ["Download directory", "Sync repository"])
        self.assertEqual(sections("Connection"), ["Remote"])
        navigation = list(common.OPTIONS_PAGES)
        self.assertEqual(navigation.index("Directories"), navigation.index("Connection") + 1)
        self.assertEqual(len(gui.options_nav_rows), len(navigation))
        # Every page fits at the default size, so no scrollbar is offered.
        gui._show_options()
        root.update()
        # The page list runs the full height of the dialog body instead of
        # stopping right after its last entry.
        self.assertGreater(gui.options_nav.winfo_height(),
                           gui.options_nav_canvas.winfo_reqheight() + 40)
        self.assertLessEqual(abs(gui.options_nav.winfo_height()
                                 - gui.options_nav_canvas.winfo_height()), 4)
        nav_bottom = gui.options_nav.winfo_rooty() + gui.options_nav.winfo_height()
        self.assertLess(nav_bottom, gui.save_button.winfo_rooty())
        self.assertGreater(nav_bottom, gui.save_button.winfo_rooty() - 60)
        # The list is only as wide as its longest name plus a modest gutter.
        text_right = max(gui.options_nav_canvas.bbox(label)[2]
                         for label, _ in gui.options_nav_rows)
        self.assertLessEqual(gui.options_nav_canvas.winfo_reqwidth(),
                             text_right + 44)
        for index, name in enumerate(navigation):
            gui._select_options_page(index)
            root.update()
            self.assertTrue(gui.options_viewport.winfo_ismapped(), msg=name)
            self.assertTrue(gui.options_pages[name].winfo_viewable(), msg=name)
            self.assertFalse(gui.options_vscroll.winfo_ismapped(), msg=name)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_options_fit_high_dpi_without_horizontal_clipping(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        root.withdraw()
        root.tk.call("tk", "scaling", 2.0)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._show_options()
        root.update()
        viewport = gui.options_viewport
        names = list(gui.options_pages)
        for index, name in enumerate(names):
            gui._select_options_page(index)
            root.update()
            page = gui.options_pages[name]
            self.assertEqual(viewport.xview(), (0.0, 1.0), msg=name)
            self.assertLessEqual(page.winfo_reqwidth(), viewport.winfo_width(), msg=name)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_traffic_budget_saves_bytes_and_table_fits_small_results(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        config = self.root / "git-relay.toml"
        common.save_config(config, Remote(host="relay.example", traffic_budget_bytes=50 << 30),
                           CloneOptions(download_dir=str(self.root)), GitOptions())
        relay_traffic.record("relay.example", 53 << 20, 54 << 20)
        relay_traffic.record("other.example", 2 << 20, 1 << 20)
        gui = gui_module.RelayGUI(root, config, start_dir=self.root)
        gui._select_options_page(common.OPTIONS_PAGES.index("Traffic"))
        self.assertEqual((gui.traffic_budget_var.get(), gui.traffic_budget_unit_var.get()), ("50", "GiB"))
        self.assertEqual(int(gui.traffic_table.cget("height")), 2)
        _, alternate = gui.traffic_table.get_children()
        self.assertIn("alternate", gui.traffic_table.item(alternate, "tags"))
        self.assertEqual(gui.traffic_table.heading("upstream", "text"), "Downloaded")
        for column in gui.traffic_table.cget("columns"):
            self.assertEqual(str(gui.traffic_table.heading(column, "anchor")), "center")
            self.assertEqual(str(gui.traffic_table.column(column, "anchor")), "center")
        self.assertEqual(gui.traffic_table.item(alternate, "values"),
                         ("relay.example", "(unknown)", "53.0 MiB", "54.0 MiB", "0 B"))

        gui.traffic_budget_unit_var.set("MiB")
        gui.traffic_budget_var.set("256.5")
        gui._refresh_traffic_budget()
        self.assertIn("256.5 MiB", gui.traffic_budget_status.cget("text"))
        self.assertTrue(gui._save_settings())
        self.assertEqual(load_config(config)[0].traffic_budget_bytes, 268959744)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    @patch("relay_traffic.details", return_value=[])
    def test_traffic_dates_are_selected_in_calendar(self, totals):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._select_options_page(common.OPTIONS_PAGES.index("Traffic"))
        gui._show_options()
        gui.traffic_to.set("2024-02-28")

        from_button, to_button = [button for button, _ in gui.traffic_date_buttons]
        from_button.invoke()
        picker = gui.options_win.grab_current()
        root.update()

        def date_grid(dialog):
            return next(widget for widget in dialog.winfo_children()[0].winfo_children()
                        if isinstance(widget, tk.Canvas) and widget.find_withtag("date_number"))

        def date_number(grid, day):
            return grid.find_withtag(f"{day}&&date_number")[0]

        def click_date(grid, day):
            x, y = grid.coords(date_number(grid, day))
            grid.event_generate("<Button-1>", x=int(x), y=int(y))

        grid = date_grid(picker)
        self.assertNotEqual(grid.itemcget(date_number(grid, "2024-02-28"), "fill"),
                            grid.itemcget(date_number(grid, "2024-02-29"), "fill"))
        click_date(grid, "2024-02-29")
        self.assertEqual(gui.traffic_from.get(), "")
        click_date(grid, "2024-02-27")
        self.assertEqual(gui.traffic_period.get(), "Custom")
        self.assertEqual(from_button.cget("text"), "2024-02-27")
        totals.assert_called_with(("2024-02-27", "2024-02-28"), by_repo=False)

        to_button.invoke()
        picker = gui.options_win.grab_current()
        root.update()
        grid = date_grid(picker)
        marker, = grid.find_withtag("2024-02-28&&date_circle")
        self.assertEqual(grid.type(marker), "image")
        photo = grid.itemcget(marker, "image")
        width = grid.tk.call("image", "width", photo)
        background = grid.tk.call(photo, "get", 0, 0)
        center = grid.tk.call(photo, "get", width // 2, width // 2)
        self.assertNotEqual(center, background)
        rim = [grid.tk.call(photo, "get", x, 0) for x in range(width)]
        self.assertTrue(any(pixel not in (background, center) for pixel in rim))
        self.assertTrue(grid.find_withtag("2024-03-01&&date_number"))
        size = (picker.winfo_width(), picker.winfo_height())
        grid.event_generate("<Next>")
        root.update()
        self.assertTrue(grid.find_withtag("2024-03-31&&date_number"))
        self.assertEqual((picker.winfo_width(), picker.winfo_height()), size)
        click_date(grid, "2024-02-26")
        self.assertEqual(gui.traffic_to.get(), "2024-02-28")
        click_date(grid, "2024-04-01")
        self.assertEqual(gui.traffic_to.get(), "2024-04-01")

        to_button.invoke()
        picker = gui.options_win.grab_current()
        footer = picker.winfo_children()[0].winfo_children()[-1]
        clear = next(button for button in footer.winfo_children() if button.cget("text") == "Clear date")
        clear.invoke()
        self.assertEqual(gui.traffic_to.get(), "")
        totals.assert_called_with(("2024-02-27", "9999-12-31"), by_repo=False)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_terminal_theme_recolours_window_and_persists(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(_destroy_root, root)
        config = self.root / "git-relay.toml"
        common.save_config(config, Remote(host="relay.example", user="git"),
                           CloneOptions(), GitOptions())
        gui = gui_module.RelayGUI(root, config, start_dir=self.root)
        gui._show_options()
        gui._select_options_page(common.OPTIONS_PAGES.index("Appearance"))
        root.update()
        default = theme_module.theme_palette("mintty")
        self.assertEqual(gui.theme, "mintty")
        self.assertEqual(gui.log_text.cget("bg"), default["bg"])
        self.assertGreaterEqual(len(gui.theme_preview.find_all()), 4)

        dracula = theme_module.theme_palette("dracula")
        gui.theme_var.set(i18n.tr(theme_module.theme_label("dracula")))
        gui._pick_theme()
        root.update()
        self.assertEqual(gui.theme, "dracula")
        self.assertEqual(gui.log_text.cget("bg"), dracula["bg"])
        self.assertEqual(gui.log_text.cget("fg"), dracula["fg"])
        self.assertEqual(gui.log_text.tag_cget("ok", "foreground"), dracula["ok"])
        self.assertEqual(gui.log_scrollbar.cget("bg"), dracula["scrollbar_bg"])
        self.assertEqual(gui.log_scrollbar.cget("troughcolor"),
                         dracula["scrollbar_trough"])
        self.assertEqual(gui.status_label.cget("fg"), dracula["fg"])
        self.assertEqual(gui.prompt_label.cget("fg"), dracula["prompt"])
        self.assertEqual(gui.prompt_color, dracula["prompt"])
        self.assertEqual(gui.theme_preview.cget("bg"), dracula["bg"])

        self.assertTrue(gui._save_settings())
        self.assertEqual(common._read_ui_settings(gui.config_path)["theme"],
                         "dracula")
        # Unsaved theme switches are discarded by Cancel.
        gui.theme_var.set(i18n.tr(theme_module.theme_label("nord")))
        gui._pick_theme()
        gui._cancel_options()
        root.update()
        self.assertEqual(gui.theme, "dracula")
        self.assertEqual(gui.log_text.cget("bg"), dracula["bg"])
        self.assertEqual(gui.prompt_color, dracula["prompt"])
