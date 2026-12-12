import os
import queue
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from support import TempCase

import git_relay_gui_launcher as launcher
import relay_history
from relay_common import CloneOptions, GitOptions, Remote, load_config

try:
    import tkinter as tk
except ImportError:
    tk = None
else:
    import git_relay_gui as gui_module
    import git_relay_gui_common as common
    from git_relay_gui_options import OptionsMixin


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

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_window_history_and_traffic_page_smoke(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._select_options_page(4)
        self.assertEqual(gui.traffic_status.cget("text"), "No relay traffic recorded yet.")
        gui._clear_log()
        gui._run_command()
        self.assertEqual(gui.log_text.index(gui.cmd_bar), "2.0")

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    def test_options_scroll_without_moving_the_footer(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._show_options()
        root.update()
        win = gui.options_win
        viewport = gui.options_viewport
        size = (win.winfo_width(), win.winfo_height())
        self.assertLessEqual(size[0], 840)
        self.assertLessEqual(size[1], 550)
        self.assertLess(viewport.yview()[1], 1.0)
        footer_y = gui.save_button.winfo_rooty()
        gui._scroll_options_page(SimpleNamespace(widget=viewport, num=5, delta=0))
        root.update()
        self.assertGreater(viewport.yview()[0], 0.0)
        self.assertEqual(gui.save_button.winfo_rooty(), footer_y)

        gui._select_options_page(2)
        root.update()
        self.assertFalse(gui.options_pages["Connection"].winfo_ismapped())
        self.assertEqual(viewport.yview(), (0.0, 1.0))
        self.assertEqual((win.winfo_width(), win.winfo_height()), size)

    @unittest.skipUnless(os.name == "nt", "Requires a native Windows desktop")
    @patch("relay_traffic.details", return_value=[])
    def test_traffic_dates_are_selected_in_calendar(self, totals):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        gui = gui_module.RelayGUI(root, self.root / "missing.toml", start_dir=self.root)
        gui._select_options_page(4)
        gui._show_options()
        gui.traffic_to.set("2024-02-28")

        from_button, to_button = [button for button, _ in gui.traffic_date_buttons]
        from_button.invoke()
        picker = gui.options_win.grab_current()
        controls = picker.winfo_children()[0].winfo_children()
        buttons = {widget.cget("text"): widget for widget in controls if hasattr(widget, "invoke")}
        self.assertEqual(buttons["29"].cget("state"), "disabled")
        buttons["27"].invoke()
        self.assertEqual(gui.traffic_period.get(), "Custom")
        self.assertEqual(from_button.cget("text"), "2024-02-27")
        totals.assert_called_with(("2024-02-27", "2024-02-28"), by_repo=False)

        to_button.invoke()
        picker = gui.options_win.grab_current()
        controls = picker.winfo_children()[0].winfo_children()
        buttons = {widget.cget("text"): widget for widget in controls if hasattr(widget, "invoke")}
        self.assertNotEqual(buttons["28"].cget("bg"), buttons["29"].cget("bg"))
        buttons["›"].invoke()
        controls = picker.winfo_children()[0].winfo_children()
        self.assertIn("31", [widget.cget("text") for widget in controls if hasattr(widget, "invoke")])
        buttons["Clear date"].invoke()
        self.assertEqual(gui.traffic_to.get(), "")
        totals.assert_called_with(("2024-02-27", "9999-12-31"), by_repo=False)
