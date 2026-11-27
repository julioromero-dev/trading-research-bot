"""
Tests for "one trade_log.csv row per asset per day" (pipeline/paper_trade_tracker.py).

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import csv
import os
import tempfile
import unittest

from pipeline.paper_trade_tracker import log_market_snapshot

GOLD = {"display_name": "XAU/USD (Gold)", "flat_threshold": 2.0}
OIL = {"display_name": "US Oil (WTI Crude)", "flat_threshold": 0.5}


def _log(path, timestamp, asset, decision="Watch Long Setup"):
    return log_market_snapshot(
        timestamp, asset, 100.0, "Up", 95.0, 110.0,
        "Bullish", "Medium", 3, 1, 0, decision, "Good", 70,
        entry_price=99.0, stop_loss=97.0, take_profit=105.0,
        file_path=path,
    )


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class OneRowPerAssetPerDay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "trade_log.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_run_same_day_is_skipped_and_first_row_kept(self):
        self.assertTrue(_log(self.path, "2026-10-06_09-30", GOLD, "Watch Long Setup"))
        self.assertFalse(_log(self.path, "2026-10-06_15-00", GOLD, "Wait"))
        rows = _rows(self.path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["timestamp"], "2026-10-06_09-30")
        self.assertEqual(rows[0]["decision_status"], "Watch Long Setup")

    def test_different_asset_same_day_is_logged(self):
        self.assertTrue(_log(self.path, "2026-10-06_09-30", GOLD))
        self.assertTrue(_log(self.path, "2026-10-06_09-31", OIL))
        self.assertEqual(len(_rows(self.path)), 2)

    def test_same_asset_next_day_is_logged(self):
        self.assertTrue(_log(self.path, "2026-10-06_09-30", GOLD))
        self.assertTrue(_log(self.path, "2026-10-07_09-30", GOLD))
        self.assertEqual(len(_rows(self.path)), 2)


if __name__ == "__main__":
    unittest.main()
