import argparse
import io
import re
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from support import TempCase

import git_relay
import relay_history
import relay_traffic


class CliTests(TempCase):
    def setUp(self):
        super().setUp()
        self.config = self.root / "git-relay.toml"
        self.config.write_text('[remote]\nhost="relay.example"\nuser="git"\n'
                               '[git]\nrepo_dir="repo"\nrepositories=["one", "two"]\n')

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = git_relay.main(["-c", str(self.config), *args])
        return code, out.getvalue(), err.getvalue()

    def test_top_level_help_lists_accepted_subcommand_options(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as result:
            git_relay.main(["--help"])
        self.assertEqual(result.exception.code, 0)
        summary = output.getvalue().split("Options per command", 1)[1]
        commands = next(action.choices for action in git_relay.build_parser()._actions
                        if isinstance(action, argparse._SubParsersAction))
        usages = dict(re.findall(r"^  git-relay (\S+)(.*(?:\n(?!  git-relay ).*)*)", summary, re.M))
        for name, command in commands.items():
            with self.subTest(command=name):
                self.assertIn(name, usages)
                detailed = command.format_help()
                for action in command._actions:
                    for option in action.option_strings:
                        pattern = rf"(?<![\w-]){re.escape(option)}(?![\w-])"
                        self.assertRegex(detailed, pattern)
                        if action.dest != "help":
                            self.assertRegex(usages[name], pattern)

    def test_clone_overrides_and_shared_history(self):
        with patch.object(git_relay, "clone") as clone, patch.object(git_relay, "prompt_branch") as prompt:
            code, _, _ = self.run_cli("clone", "--depth", "1", "--branch", "main",
                                      "--cache", "--resume", "--force", "--dry-run",
                                      "https://example.org/repo.git", "work")
        self.assertEqual(code, 0)
        prompt.assert_not_called()
        options = clone.call_args.args[3]
        self.assertEqual((options.depth, options.branch, options.cache, options.resume), (1, "main", True, True))
        self.assertTrue(clone.call_args.kwargs["force"])
        self.assertIn("--resume", relay_history.recent(1)[0][1])

    def test_sync_uses_configured_default_and_positional_override(self):
        for command, handler in (("fetch", "fetch_remote"), ("pull", "pull_remote"), ("push", "push_remote")):
            with self.subTest(command=command), patch.object(git_relay, handler) as sync:
                self.assertEqual(self.run_cli(command, "--dry-run")[0], 0)
                self.assertEqual(sync.call_args.args[0], self.root / "repo")
                other = self.root / "other"
                self.assertEqual(self.run_cli(command, str(other), "--dry-run")[0], 0)
                self.assertEqual(sync.call_args.args[0], other)

    def test_batch_resolves_paths_relative_to_selected_profile(self):
        profile = self.root / "profiles" / "office.toml"
        profile.parent.mkdir()
        profile.write_text('[remote]\nhost="office"\nuser="git"\n[git]\nrepositories=["work"]\n')
        with patch.object(git_relay, "fetch_all") as fetch:
            self.assertEqual(self.run_cli("--profile", "office", "fetch-all", "--dry-run")[0], 0)
        self.assertEqual(fetch.call_args.args[0], [profile.parent / "work"])
        self.assertEqual(fetch.call_args.args[1].host, "office")
        self.assertEqual(self.run_cli("profiles")[1].splitlines(), ["office"])

    def test_history_read_limits_and_clear(self):
        for index in range(25):
            relay_history.record(["check", str(index)])
        _, output, _ = self.run_cli("history")
        self.assertEqual(len(output.splitlines()), 20)
        self.assertTrue(output.splitlines()[0].endswith("check 24"))
        self.assertEqual(len(self.run_cli("history", "-n", "100")[1].splitlines()), 25)
        self.assertEqual(self.run_cli("history", "--path")[1].strip(), str(relay_history.history_path()))
        self.assertEqual(self.run_cli("history", "--clear")[0], 0)
        self.assertEqual(relay_history.entries(), [])

    def test_history_details_are_opt_in_with_both_flag_names(self):
        with relay_history.track(["clone", "repo"]):
            relay_history.add_transfer(1 << 20, 2 << 20, 1_000_000_000, 1_000_000_000)
        self.assertEqual(self.run_cli("history")[1], "git-relay clone repo\n")
        detailed = self.run_cli("history", "--detail")[1]
        self.assertEqual(self.run_cli("history", "--details")[1], detailed)
        heading, row = detailed.splitlines()
        self.assertIn("Downloaded", heading)
        self.assertIn("Returned", heading)
        self.assertNotIn("Downloaded", row)
        self.assertIn("2.0 MiB/s", row)

    def test_traffic_filter_errors_and_reporting(self):
        relay_traffic.record("192.0.2.12", 20, 30)
        output = self.run_cli("traffic", "--month", "current")[1]
        self.assertEqual(output.splitlines()[1].split(), ["192.0.2.12", "20", "B", "30", "B", "0", "B"])
        self.assertEqual(self.run_cli("traffic", "--month", "invalid")[0], 1)
        self.assertEqual(relay_history.entries(), [])

    def test_interrupted_clone_returns_130_and_records_invocation(self):
        with patch.object(git_relay, "prompt_branch", side_effect=KeyboardInterrupt):
            code, _, stderr = self.run_cli("clone", "https://example.org/repo.git")
        self.assertEqual(code, 130)
        self.assertIn("interrupted", stderr)
        self.assertEqual(len(relay_history.entries()), 1)
