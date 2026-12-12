from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
import sqlite3
from unittest.mock import patch

from support import TempCase

import relay_traffic as traffic


class TrafficTests(TempCase):
    def test_recording_groups_normalized_addresses(self):
        self.assertEqual(traffic.totals(), [])
        traffic.record("[2001:0db8::1]", 5, 10)
        traffic.record("2001:db8::1", 7, 13)
        traffic.record("RELAY.Example", 1, 2)
        traffic.record("relay.example", 3, 4)
        self.assertEqual(traffic.totals(), [("2001:db8::1", 12, 23), ("relay.example", 4, 6)])

    def test_report_right_aligns_mixed_units_without_tabs(self):
        traffic.record("43.163.78.103", 54 << 20, 2 << 30)
        traffic.record("longer-relay.example", 512, 3 << 10)
        lines = traffic.report().splitlines()
        self.assertNotIn("\t", "\n".join(lines))
        self.assertTrue(lines[1].endswith("2.0 GiB       0 B"))
        self.assertTrue(lines[2].endswith("3.0 KiB       0 B"))
        self.assertEqual({len(line) for line in lines}, {len(lines[0])})
        self.assertEqual(lines[1].index("MiB") + 3, lines[2].index("512 B") + 5)

    def test_monthly_budget_warns_when_threshold_is_crossed(self):
        self.assertIsNone(traffic.record("relay", 399, 0, 500))
        self.assertEqual(traffic.record("relay", 1, 0, 500), 400)
        self.assertIsNone(traffic.record("relay", 0, 99, 500))
        self.assertEqual(traffic.record("relay", 0, 1, 500), 500)
        self.assertIsNone(traffic.record("relay", 1, 0, 500))
        self.assertEqual(traffic.totals(traffic.period(month="current")), [("relay", 401, 100)])

    def test_upload_only_counts_towards_budget_and_repository_export(self):
        self.assertEqual(traffic.record("relay", 0, 0, 100, uploaded=80, repository="one"), 80)
        self.assertEqual(traffic.record("relay", 0, 0, 100, uploaded=20, repository="two"), 100)
        self.assertEqual(traffic.details(), [("relay", "", 0, 0, 100)])
        self.assertIn("relay,one,0,0,80", traffic.export_csv(by_repo=True))
        self.assertIn("relay,two,0,0,20", traffic.export_csv(by_repo=True))

    def test_date_ranges_and_legacy_lifetime_data(self):
        with closing(sqlite3.connect(traffic.traffic_path())) as db, db:
            db.execute("CREATE TABLE traffic (host TEXT PRIMARY KEY, upstream INTEGER, returned INTEGER)")
            db.execute("INSERT INTO traffic VALUES ('relay', 10, 20)")
        self.assertEqual(traffic.totals(traffic.period(month="current")), [])
        class FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2024, 2, 29)
        with patch.object(traffic, "date", FixedDate):
            traffic.record("relay", 30, 40)
            self.assertEqual(traffic.period(month="current"), ("2024-02-01", "2024-02-29"))
        self.assertEqual(traffic.totals(traffic.period(start="2024-02-29", end="2024-02-29")),
                         [("relay", 30, 40)])
        self.assertEqual(traffic.totals(), [("relay", 40, 60)])

    def test_invalid_filters_are_rejected(self):
        for params in ({"month": "2024-13"}, {"month": "current", "start": "2024-01-01"},
                       {"start": "2024-10-01", "end": "2024-01-01"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                traffic.period(**params)

    def test_simultaneous_updates_preserve_totals(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: traffic.record("relay", 2, 3), range(20)))
        self.assertEqual(traffic.totals(), [("relay", 40, 60)])
