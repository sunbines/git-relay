import hashlib
from unittest.mock import Mock

from support import TempCase

from relay_common import RelayError, Remote, RemoteStats
from relay_history import state_directory
from relay_resume import _claim, resumable_archive


class ResumeTests(TempCase):
    def setUp(self):
        super().setUp()
        self.data = b"a verified tar archive"
        self.runner = Mock(remote=Remote(host="relay", user="git"))
        self.runner.stats = RemoteStats(archive_bytes=len(self.data),
                                        archive_sha256=hashlib.sha256(self.data).hexdigest())
        self.runner.run_capture.return_value = (0, "", "")
        self.dest = self.root / "dest"

    def archive(self):
        return resumable_archive(self.runner, "generate archive", self.dest, "", 1024)

    def test_interruption_resumes_from_offset(self):
        def download(command, path, *, append):
            if not append:
                path.write_bytes(self.data[:5])
                return 255
            self.assertIn("tail -c +6", command)
            with path.open("ab") as stream:
                stream.write(self.data[5:])
            return 0
        self.runner.download.side_effect = download
        with self.archive() as path:
            self.assertEqual(path.read_bytes(), self.data)
        self.assertFalse(path.exists())
        self.assertEqual(self.runner.download.call_count, 2)
        self.runner.run_capture.assert_called_once()

    def test_checksum_failure_restarts_without_appending(self):
        def download(command, path, *, append):
            self.assertFalse(append)
            self.assertFalse(path.exists())
            data = b"x" * len(self.data) if self.runner.download.call_count == 1 else self.data
            path.write_bytes(data)
            return 0
        self.runner.download.side_effect = download
        with self.archive() as path:
            self.assertEqual(path.read_bytes(), self.data)
        self.assertEqual(self.runner.download.call_count, 2)

    def test_failure_leaves_the_previous_bytes_for_another_invocation(self):
        def fail(command, path, *, append):
            with path.open("ab" if append else "wb") as stream:
                stream.write(b"partial")
            return 255
        self.runner.download.side_effect = fail
        with self.assertRaisesRegex(RelayError, "same command"), self.archive():
            self.fail("incomplete archive was yielded")
        partial, = (state_directory() / "transfers").glob("*.part")
        self.assertEqual(partial.read_bytes(), b"partialpartial")
        self.runner.run_capture.assert_not_called()

    def test_second_writer_is_rejected_until_lock_is_closed(self):
        lock = self.root / "job.lock"
        with _claim(lock), self.assertRaises(RelayError), _claim(lock):
            self.fail("admitted a second writer")
        with _claim(lock):
            self.assertTrue(lock.exists())
