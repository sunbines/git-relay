import argparse
import gzip
import os
import shutil
import subprocess
import unittest

from support import ROOT, TempCase

import git_relay


class PackageTests(TempCase):
    def test_manual_covers_every_canonical_command_and_option(self):
        text = (ROOT / "man/git-relay.1").read_text(encoding="utf-8").replace(r"\-", "-")
        parser = git_relay.build_parser()
        commands = next(action.choices for action in parser._actions
                        if isinstance(action, argparse._SubParsersAction))
        self.assertIn(".SH EXAMPLES", text)
        self.assertIn(".SH EXIT STATUS", text)
        for name, command in commands.items():
            with self.subTest(command=name):
                self.assertIn(name, text)
                for action in command._actions:
                    for option in action.option_strings:
                        self.assertIn(option, text)
        for action in parser._actions:
            for option in action.option_strings:
                self.assertIn(option, text)

    @unittest.skipUnless(os.name != "nt" and shutil.which("sh"), "Requires a Unix shell")
    def test_linux_stage_installs_config_wrapper_manual_and_provenance(self):
        stage = self.root / "stage"
        subprocess.run(["sh", str(ROOT / "packaging/stage-linux.sh"), str(ROOT), str(stage)], check=True)
        command = stage / "usr/bin/git-relay"
        version = subprocess.check_output([str(command), "--version"], encoding="utf-8")
        self.assertIn("git-relay v", version)
        self.assertIn("Built:", version)
        self.assertTrue((stage / "etc/git-relay/git-relay.toml").exists())
        man = stage / "usr/share/man/man1/git-relay.1.gz"
        self.assertEqual(gzip.decompress(man.read_bytes()), (ROOT / "man/git-relay.1").read_bytes())

    @unittest.skipUnless(os.name != "nt" and shutil.which("sh"), "Requires a Unix shell")
    def test_source_install_places_manual_in_prefix_and_removes_only_its_link(self):
        source = self.root / "checkout"
        files = ("setup-git-relay.sh", "script/git-relay", "src/git_relay.py", "man/git-relay.1")
        for relative in files:
            dest = source / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        # This fixture has no configuration template. Setup cannot write a
        # system-wide /etc configuration while exercising a local prefix.
        prefix = self.root / "prefix"
        install = ["sh", str(source / "setup-git-relay.sh"), "--prefix", str(prefix)]
        subprocess.run(install, check=True, capture_output=True)
        manual = prefix / "share/man/man1/git-relay.1"
        self.assertTrue(manual.is_symlink())
        self.assertEqual(manual.resolve(), source / "man/git-relay.1")
        subprocess.run([*install, "--uninstall"], check=True, capture_output=True)
        self.assertFalse(manual.exists())
        manual.write_text("existing manual")
        self.assertNotEqual(subprocess.run(install, capture_output=True).returncode, 0)
        self.assertEqual(manual.read_text(), "existing manual")
        self.assertFalse((prefix / "bin/git-relay").exists())
