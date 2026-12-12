from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from support import TempCase

import relay_history as history


class HistoryTests(TempCase):
    def test_legacy_and_measured_entries_share_a_file(self):
        history.history_path().write_text("2026-01-01 00:00:00\tcheck\n")
        with history.track(["clone", "my repo"]):
            history.add_transfer(1000, 4500, 500_000_000, 1_500_000_000)
        latest, older = history.recent(0, newest_first=True)
        self.assertEqual(older, ("2026-01-01 00:00:00", "check", None))
        self.assertEqual(history.format_report([latest, older]), "git-relay clone 'my repo'\ngit-relay check")
        header, measured, legacy = history.format_report([latest, older], detail=True).splitlines()
        download_pos = header.index("Downloaded")
        returned_pos = header.index("Returned")
        command_pos = header.index("Command")
        self.assertTrue(measured[download_pos:].startswith("1000 B @ 2.0 KiB/s"))
        self.assertTrue(measured[returned_pos:].startswith("4.4 KiB @ 2.9 KiB/s"))
        self.assertEqual(legacy[download_pos], "-")
        self.assertEqual(legacy[returned_pos], "-")
        self.assertEqual(legacy[command_pos:], "git-relay check")

    def test_history_selects_units_independently_for_size_and_speed(self):
        metrics = history.TransferMetrics(3 << 30, 54 << 20, 500_000_000, 2_000_000_000)
        output = history.format_report([("2026-12-01 12:00:00", "clone repo", metrics)], detail=True)
        self.assertIn("3.0 GiB @ 6.0 GiB/s", output)
        self.assertIn("54.0 MiB @ 27.0 MiB/s", output)
        self.assertNotIn("Uploaded", output)

    def test_handoff_keeps_one_record_and_combines_transfer_attempts(self):
        with history.track(["fetch"]):
            run = history.take_run()
        self.assertEqual(history.entries(), [])
        def worker():
            with history.resume(run):
                history.add_transfer(10, 40, 100, 200)
                history.add_transfer(20, 50, None, 300)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(worker).result()
        row, = history.entries()
        self.assertEqual(row[2], history.TransferMetrics(30, 90, None, 500))

    def test_operation_failure_retains_partial_transfer_record(self):
        with self.assertRaises(RuntimeError), history.track(["clone"]):
            history.add_transfer(0, 5, 0, 25)
            raise RuntimeError("transfer interrupted")
        self.assertEqual(history.recent(1)[0][2].returned_bytes, 5)

    def test_redacts_web_credentials_and_records_transfer_outcome(self):
        with history.track(["clone", "https://user:secret@example.org/app?token=hidden"]):
            history.retrying()
            history.add_transfer(0, 0, None, None, uploaded=1024, uploaded_ns=100, host="relay")
        log = history.history_path().read_text()
        self.assertNotIn("secret", log)
        self.assertNotIn("hidden", log)
        _, _, metrics = history.recent(1)[0]
        self.assertEqual((metrics.status, metrics.host, metrics.retries, metrics.uploaded_bytes),
                         ("success", "relay", 1, 1024))

    def test_limit_trim_and_clear_count_commands(self):
        with patch.object(history, "MAX_ENTRIES", 5), patch.object(history, "KEEP_ENTRIES", 3):
            for value in range(6):
                history.record(["check", str(value)])
        self.assertEqual([row[1] for row in history.recent(2, newest_first=True)],
                         ["check 5", "check 4"])
        self.assertEqual(history.clear(), 3)
        self.assertEqual(history.recent(), [])

    def test_malformed_rows_do_not_hide_valid_history(self):
        history.history_path().write_text('broken\n{"timestamp": ""}\n2026-01-01\tcheck\n')
        self.assertEqual(history.recent(), [("2026-01-01", "check", None)])
