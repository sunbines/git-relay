import io
from types import SimpleNamespace
from unittest.mock import Mock, patch

from support import TempCase

from relay_common import RelayError, Remote, RemoteStats
import relay_ssh as ssh
import relay_traffic


class SSHTests(TempCase):
    def test_validate_remote_fields(self):
        valid = Remote(host=" relay.example ", user=" git ", port=2222)
        ssh.validate_remote(valid)
        self.assertEqual((valid.host, valid.user), ("relay.example", "git"))
        for remote in (Remote(user="git"), Remote(host="relay", user=""),
                       Remote(host="relay", user="git", port=65536)):
            with self.subTest(remote=remote), self.assertRaises(RelayError):
                ssh.validate_remote(remote)

    def test_auto_backend_with_and_without_paramiko(self):
        with patch.object(ssh.importlib.util, "find_spec", return_value=object()):
            self.assertEqual(ssh.resolve_backend(Remote(password="test")), "paramiko")
            self.assertEqual(ssh.resolve_backend(Remote()), "openssh")
        with patch.object(ssh.importlib.util, "find_spec", return_value=None):
            self.assertEqual(ssh.resolve_backend(Remote(password="test")), "openssh")
        self.assertEqual(ssh.resolve_backend(Remote(backend="openssh", password="test")), "openssh")

    def test_download_append_counts_only_new_data(self):
        path = self.root / "data"
        path.write_bytes(b"earlier")
        stats = RemoteStats()
        progress = Mock()
        ssh.stream_download(io.BytesIO(b"later"), path, progress, stats, append=True)
        self.assertEqual(path.read_bytes(), b"earlierlater")
        self.assertEqual(stats.returned_bytes, 5)
        self.assertGreater(stats.returned_ns, 0)
        progress.end.assert_called_once()

    def test_stream_error_counts_already_received_bytes(self):
        stream = Mock()
        stream.read1.side_effect = [b"partial", ConnectionResetError]
        progress, stats = Mock(), RemoteStats()
        path = self.root / "data"
        with self.assertRaises(ConnectionResetError):
            ssh.stream_download(stream, path, progress, stats)
        self.assertEqual((path.read_bytes(), stats.returned_bytes), (b"partial", 7))
        progress.end.assert_called_once()

    def test_upload_preserves_bytes(self):
        path = self.root / "upload"
        path.write_bytes(b"contents" * 100)
        stream = io.BytesIO()
        ssh.stream_upload(stream, path, Mock())
        self.assertEqual(stream.getvalue(), path.read_bytes())

    def test_fragmented_metadata_and_visible_output(self):
        progress = Mock()
        stats = RemoteStats()
        forwarder = ssh.StderrForwarder(stats, progress)
        for chunk in ("remote: @@git-relay@@ upstream_bytes=999\n",
                      "Receiving objects: 100% (3/3), done.\r\n", "@@git-",
                      "relay@@ upstream_bytes=12 upstream_ns=23\n",
                      "@@git-relay@@ archive_bytes=18 archive_sha256=" + "a" * 64 + "\n"):
            forwarder.feed(chunk)
        forwarder.flush()
        self.assertEqual((stats.upstream_bytes, stats.upstream_ns, stats.archive_bytes), (12, 23, 18))
        self.assertEqual(stats.archive_sha256, "a" * 64)
        progress.update.assert_called()
        progress.write_line.assert_called_with("remote: @@git-relay@@ upstream_bytes=999")

    def test_openssh_backend_with_piped_output(self):
        runner = ssh.OpenSSHRunner(Remote(host="relay", user="git"))
        proc = Mock(stdout=io.BytesIO(b"archive"), stderr=io.BytesIO(b"@@git-relay@@ upstream_bytes=4\n"))
        proc.wait.return_value = 0
        proc.poll.return_value = 0
        dest = self.root / "archive"
        with patch.object(ssh.subprocess, "Popen", return_value=proc) as start:
            self.assertEqual(runner.download("remote command", dest), 0)
        argv = start.call_args.args[0]
        self.assertIn("git@relay", argv)
        self.assertEqual(dest.read_bytes(), b"archive")
        self.assertEqual(relay_traffic.totals(), [("relay", 4, 7)])

    def test_paramiko_download_preserves_nonzero_exit_and_byte_counts(self):
        with patch.dict("sys.modules", {"paramiko": SimpleNamespace()}):
            runner = ssh.ParamikoRunner(Remote(host="relay", user="git"))
        channel = Mock()
        channel.recv.side_effect = [b"part", b""]
        channel.recv_stderr.side_effect = [b"@@git-relay@@ upstream_bytes=8\n", b""]
        channel.recv_exit_status.return_value = 7
        client = Mock()
        client.exec_command.return_value = Mock(), SimpleNamespace(channel=channel), SimpleNamespace(channel=channel)
        with patch.object(runner, "_connect", return_value=client):
            self.assertEqual(runner.download("command", self.root / "download"), 7)
        client.close.assert_called_once()
        self.assertEqual(relay_traffic.totals(), [("relay", 8, 4)])
