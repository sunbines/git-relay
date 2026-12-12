import errno
import io
import subprocess
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from support import TempCase

from relay_common import CloneOptions, GitOptions, RelayError, Remote
import relay_ops as ops


class RelayOperationTests(TempCase):
    def test_remote_clone_mode_and_features(self):
        regular = ops.remote_clone_command("https://example.org/repo.git", CloneOptions(cache=True))
        self.assertIn("clone-mirrors", regular)
        self.assertIn("--no-hardlinks", regular)
        self.assertIn("remote set-url origin", regular)
        shallow = ops.remote_clone_command("https://example.org/repo.git", CloneOptions(
            depth=1, cache=True, branch="main", recurse_submodules=True, jobs=8))
        self.assertIn("--depth 1 --branch main --recurse-submodules --shallow-submodules", shallow)
        self.assertIn("submodule.fetchJobs=8", shallow)
        self.assertNotIn("clone-mirrors", shallow)

    def test_remote_sync_scripts_use_bundle_refs(self):
        options = GitOptions(cache_dir="/tmp/relay mirrors")
        fetch = ops.remote_fetch_command("https://example.org/repo.git", options, ["a" * 40])
        self.assertIn("bundle create", fetch)
        self.assertIn("exit 3", fetch)
        self.assertIn("a" * 40, fetch)
        push = ops.remote_push_command("https://example.org/repo.git", options, "main")
        self.assertIn("refs/git-relay/push/main:refs/heads/main", push)
        self.assertIn("update-ref -d", push)

    def test_transport_exit_and_socket_errors_can_retry(self):
        for failure in (255, OSError(errno.ECONNRESET, "lost connection")):
            with self.subTest(failure=failure):
                runner = Mock()
                runner.download.side_effect = [failure, 0]
                self.assertEqual(ops.transfer_with_retry(runner, "script", self.root / "download", "test"), 0)
                self.assertEqual(runner.download.call_count, 2)

    def test_regular_remote_exit_is_not_retried(self):
        runner = Mock()
        runner.download.return_value = 3
        self.assertEqual(ops.transfer_with_retry(runner, "script", self.root / "download", "test"), 3)
        runner.download.assert_called_once()

    def test_force_clone_dry_run_leaves_file_and_ssh_alone(self):
        existing = self.root / "repo"
        existing.mkdir()
        (existing / "local").write_text("work")
        output = io.StringIO()
        with patch.object(ops.shutil, "which", return_value="git"), \
             patch.object(ops, "make_runner") as runner, redirect_stdout(output):
            ops.clone("https://example.org/repo.git", existing, Remote(), CloneOptions(resume=True),
                      False, True, force=True)
        self.assertIn("would be removed", output.getvalue())
        self.assertIn("resumable transfer", output.getvalue())
        self.assertTrue((existing / "local").exists())
        runner.assert_not_called()

    def test_clone_publishes_only_after_checkout(self):
        dest = self.root / "repo"
        runner = Mock()
        runner.stats.repo_bytes = 0
        def extract(archive, stage):
            self.assertFalse(dest.exists())
            (stage / "content").write_text("checked")
        with patch.object(ops.shutil, "which", return_value="git"), \
             patch.object(ops, "validate_remote"), patch.object(ops, "make_runner", return_value=runner), \
             patch.object(ops, "transfer_with_retry", return_value=0), \
             patch.object(ops, "extract_archive", side_effect=extract), patch.object(ops, "local_checkout") as checkout:
            ops.clone("https://example.org/repo.git", dest, Remote(), CloneOptions(), False, False)
        self.assertEqual((dest / "content").read_text(), "checked")
        checkout.assert_called_once()
        runner.close.assert_called_once()

    def test_batch_deduplicates_and_continues_after_failure(self):
        first, second = self.root / "first", self.root / "second"
        with patch.object(ops, "resolve_local_repo", side_effect=[first, first, second]), \
             patch.object(ops, "fetch_remote", side_effect=[RelayError("failed"), None]) as fetch:
            with self.assertRaisesRegex(RelayError, "1 repository"):
                ops.fetch_all([first, first, second], Remote(), CloneOptions(), GitOptions(),
                              verbose=False, dry_run=True)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [first, second])

    def test_direct_sync_dry_runs_print_without_running_git(self):
        dest = self.root / "repo"
        with patch.object(ops.shutil, "which", return_value="git"), \
             patch.object(ops, "resolve_local_repo", return_value=dest), \
             patch.object(ops, "run_local_stream") as execute, patch.object(ops, "validate_branch"), \
             redirect_stdout(io.StringIO()) as output:
            opts = (dest, Remote(), CloneOptions(), GitOptions(mode="direct"))
            ops.fetch_remote(*opts, dry_run=True)
            ops.pull_remote(*opts, branch="main", dry_run=True)
            ops.push_remote(*opts, branch="release", dry_run=True)
        self.assertIn("pull --ff-only origin main", output.getvalue())
        self.assertIn("push origin release", output.getvalue())
        execute.assert_not_called()
