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

    def _source_install_fixture(self):
        source = self.root / "checkout"
        files = ["setup-git-relay.sh", "script/git-relay", "man/git-relay.1"]
        files.extend(path.relative_to(ROOT) for path in (ROOT / "src").glob("*.py"))
        for relative in files:
            dest = source / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, dest)
        # This fixture has no configuration template. Setup cannot write a
        # system-wide /etc configuration while exercising a local prefix.
        return source, self.root / "custom prefix"

    @unittest.skipUnless(os.name != "nt" and shutil.which("sh"), "Requires a Unix shell")
    def test_source_install_upgrades_legacy_links_and_survives_moving_checkout(self):
        source, prefix = self._source_install_fixture()
        command = prefix / "bin/git-relay"
        manual = prefix / "share/man/man1/git-relay.1"
        library = prefix / "lib/git-relay"
        command.parent.mkdir(parents=True)
        manual.parent.mkdir(parents=True)
        command.symlink_to(source / "script/git-relay")
        manual.symlink_to(source / "man/git-relay.1")
        install = ["sh", str(source / "setup-git-relay.sh"), "--prefix", str(prefix)]

        subprocess.run(install, check=True, capture_output=True)
        self.assertEqual(command.resolve(), library / "script/git-relay")
        self.assertEqual(manual.resolve(), library / "man/git-relay.1")
        expected_manual = manual.read_bytes()
        subprocess.run(install, check=True, capture_output=True)
        source.rename(self.root / "moved checkout")
        version = subprocess.check_output([str(command), "--version"], encoding="utf-8")
        self.assertIn("git-relay v", version)
        self.assertIn("Built:", version)
        self.assertEqual(manual.read_bytes(), expected_manual)

        subprocess.run(["sh", str(library / "setup-git-relay.sh"), "--uninstall"],
                       check=True, capture_output=True, cwd=self.root)
        self.assertFalse(command.is_symlink())
        self.assertFalse(manual.exists())
        self.assertFalse(manual.is_symlink())
        self.assertFalse(library.exists())

    @unittest.skipUnless(os.name != "nt" and shutil.which("sh"), "Requires a Unix shell")
    def test_source_install_leaves_unrelated_manual_in_place(self):
        source, prefix = self._source_install_fixture()
        manual = prefix / "share/man/man1/git-relay.1"
        manual.parent.mkdir(parents=True)
        manual.write_text("existing manual")
        install = ["sh", str(source / "setup-git-relay.sh"), "--prefix", str(prefix)]
        self.assertNotEqual(subprocess.run(install, capture_output=True).returncode, 0)
        self.assertEqual(manual.read_text(), "existing manual")
        self.assertFalse((prefix / "bin/git-relay").exists())
