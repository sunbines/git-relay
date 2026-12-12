"""Real SSH and Git integration on an isolated loopback server."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from support import TempCase

import relay_history
import relay_traffic
from relay_common import CANCEL_EVENT, Cancelled, CloneOptions, GitOptions, RelayError, Remote
from relay_ops import clone, fetch_remote, list_branches, manage_cache, push_remote
from relay_ssh import OpenSSHRunner


@unittest.skipUnless(os.environ.get("RELAY_TEST_SSH_PORT"), "Requires the isolated loopback sshd")
class RealSSHTests(TempCase):
    def setUp(self):
        super().setUp()
        self.remote = Remote(host="127.0.0.1", port=int(os.environ["RELAY_TEST_SSH_PORT"]),
                             user=os.environ["RELAY_TEST_SSH_USER"], key=os.environ["RELAY_TEST_SSH_KEY"],
                             backend="openssh")
        self.cache = str(self.root / "relay-cache")
        self.upstream = self.root / "upstream"
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-q", "-b", "main")
        self.git(self.upstream, "config", "receive.denyCurrentBranch", "updateInstead")
        self.commit(self.upstream, "start.txt", "first")
        self.url = self.upstream.as_uri()
        self.original_command = OpenSSHRunner._command
        self.dropped = False
        self.drop_next_archive = False
        lfs = shutil.which("git-lfs")

        def ssh_command(runner, script):
            if lfs:
                script = f"export PATH={shlex.quote(str(Path(lfs).parent))}:$PATH\n" + script
            args = self.original_command(runner, script)
            args[1:1] = ["-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={self.root / 'known_hosts'}"]
            if self.drop_next_archive and "archive_sha256" in script:
                self.drop_next_archive = False
                self.dropped = True
                args[-1] = "sh -c " + shlex.quote(script) + " | { head -c 64; cat >/dev/null; exit 255; }"
            return args

        patcher = patch.object(OpenSSHRunner, "_command", ssh_command)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, path: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(path), "-c", "user.name=Relay Test", "-c", "user.email=relay@example.invalid", *args],
            text=True, stderr=subprocess.PIPE,
        ).strip()

    def commit(self, repo: Path, name: str, content: str) -> None:
        (repo / name).write_text(content, encoding="utf-8")
        self.git(repo, "add", "--", name)
        self.git(repo, "commit", "-qm", name)

    def test_resume_selective_fetch_and_failed_push_are_accounted(self):
        self.drop_next_archive = True
        target = self.root / "copy"
        options = CloneOptions(resume=True)
        with relay_history.track(["clone", self.url]):
            clone(self.url, target, self.remote, options, False, False, cache_dir=self.cache)
        self.assertTrue(self.dropped)
        self.assertEqual((target / "start.txt").read_text(), "first")
        self.assertEqual(relay_history.recent(1)[0][2].retries, 1)

        self.git(self.upstream, "branch", "feature/demo")
        self.git(self.upstream, "branch", "unrelated")
        self.assertEqual(list_branches(self.remote, self.url, False), ["feature/demo", "main", "unrelated"])
        git = GitOptions(cache_dir=self.cache)
        with relay_history.track(["fetch", "--branch", "feature/demo"]):
            fetch_remote(target, self.remote, options, git, branch="feature/demo")
        self.assertEqual(self.git(target, "branch", "-r", "--list", "origin/feature/demo"), "origin/feature/demo")
        self.assertEqual(self.git(target, "branch", "-r", "--list", "origin/unrelated"), "")
        original = self.git(target, "rev-parse", "origin/feature/demo")
        self.commit(self.upstream, "advance.txt", "branch update")
        self.git(self.upstream, "branch", "-f", "feature/demo", "HEAD")
        with relay_history.track(["fetch", "--branch", "feature/demo"]):
            fetch_remote(target, self.remote, options, git, branch="feature/demo")
        self.assertNotEqual(self.git(target, "rev-parse", "origin/feature/demo"), original)
        self.git(self.upstream, "branch", "-f", "feature/demo", original)
        with relay_history.track(["fetch", "--branch", "feature/demo"]):
            fetch_remote(target, self.remote, options, git, branch="feature/demo")
        self.assertEqual(self.git(target, "rev-parse", "origin/feature/demo"), original)
        # Align the local main before trying a successful push.
        with relay_history.track(["fetch", "--branch", "main"]):
            fetch_remote(target, self.remote, options, git, branch="main")
        self.git(target, "merge", "--ff-only", "origin/main")
        listed = manage_cache(self.remote, False, self.cache, "list")
        self.assertIn("mirror", listed)
        mirror = next(Path(self.cache).glob("*.git"))
        os.utime(mirror, (1, 1))
        self.assertIn("Would remove", manage_cache(self.remote, False, self.cache, "prune", 1, True))
        self.assertTrue(mirror.is_dir())

        self.commit(target, "pushed.txt", "new data")
        with relay_history.track(["push"]):
            push_remote(target, self.remote, options, git, branch="main")
        self.assertTrue((self.upstream / "pushed.txt").is_file())
        self.commit(self.upstream, "diverged.txt", "upstream only")
        self.commit(target, "not-pushed.txt", "conflicting branch")
        with self.assertRaises(RelayError), relay_history.track(["push"]):
            push_remote(target, self.remote, options, git, branch="main")
        last, prior = relay_history.recent(2, newest_first=True)
        self.assertEqual(last[2].status, "failed")
        self.assertGreater(last[2].uploaded_bytes, 0)
        self.assertGreater(prior[2].uploaded_bytes, 0)
        row, = relay_traffic.details(by_repo=True)
        self.assertEqual(row[1], self.url)
        self.assertEqual(row[4], last[2].uploaded_bytes + prior[2].uploaded_bytes)
        os.utime(mirror, (1, 1))
        self.assertIn("Removed", manage_cache(self.remote, False, self.cache, "prune", 1))
        self.assertFalse(mirror.exists())

    def test_lfs_and_sparse_checkout(self):
        lfs = subprocess.run(["git", "lfs", "version"], capture_output=True)
        if lfs.returncode:
            self.skipTest("Git LFS is unavailable")
        self.git(self.upstream, "lfs", "install", "--local")
        self.git(self.upstream, "lfs", "track", "*.bin")
        for directory in ("keep", "omit"):
            (self.upstream / directory).mkdir()
        content = b"relay LFS object\x00" * 1024
        (self.upstream / "keep" / "asset.bin").write_bytes(content)
        (self.upstream / "omit" / "excluded.txt").write_text("not checked out")
        (self.upstream / "omit" / "excluded.bin").write_bytes(b"excluded LFS data\x00" * 1024)
        self.git(self.upstream, "add", ".")
        self.git(self.upstream, "commit", "-qm", "LFS asset")
        target = self.root / "lfs-copy"
        clone(self.url, target, self.remote, CloneOptions(lfs=True, sparse=("keep",)), False, False)
        self.assertEqual((target / "keep" / "asset.bin").read_bytes(), content)
        self.assertFalse((target / "omit").exists())

    def test_cancelling_closes_an_active_openssh_command(self):
        runner = OpenSSHRunner(self.remote)
        self.addCleanup(runner.close)
        cancel = threading.Event()
        timer = threading.Timer(0.5, cancel.set)
        token = CANCEL_EVENT.set(cancel)
        started = time.monotonic()
        timer.start()
        try:
            with self.assertRaises(Cancelled), relay_history.track(["check"]):
                runner.run_capture("sleep 10")
        finally:
            CANCEL_EVENT.reset(token)
            timer.cancel()
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(relay_history.recent(1)[0][2].status, "cancelled")
