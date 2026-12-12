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
        output = history.format_entry(*latest)
        self.assertIn("clone 'my repo'", output)
        self.assertIn("Downloaded: 1,000 B (avg 2,000 B/s)", output)
        self.assertIn("Returned: 4,500 B (avg 3,000 B/s)", output)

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
