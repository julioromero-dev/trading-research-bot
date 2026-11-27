"""
Tests for fix plan B3: the clean view of the live trade log (market-open rows,
first row per asset per day) and that training and stats use it.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import csv
import os
import tempfile
import unittest
from unittest import mock

from pipeline import clean_data as cd
from pipeline import self_trainer

GOLD, EUR, AAPL, BTC = "XAU/USD (Gold)", "EUR/USD", "AAPL (Apple)", "BTC/USD (Bitcoin)"


def row(ts, asset, **kw):
    r = {"timestamp": ts, "asset": asset, "price": "100", "price_after_1h": "", "price_after_4h": "",
         "bias_result_1d": "Correct"}
    r.update(kw)
    return r


class MarketClosed(unittest.TestCase):
    # 2026-10-03 = Saturday, 10-04 = Sunday, 10-05 = Monday, 10-09 = Friday
    def test_crypto_never_closed(self):
        self.assertFalse(cd.market_was_closed(row("2026-10-03_12-04", BTC)))

    def test_stocks_regular_hours_only(self):
        self.assertFalse(cd.market_was_closed(row("2026-10-05_12-00", AAPL)))
        self.assertTrue(cd.market_was_closed(row("2026-10-05_09-15", AAPL)))   # pre-market
        self.assertTrue(cd.market_was_closed(row("2026-10-05_16-30", AAPL)))   # after close
        self.assertTrue(cd.market_was_closed(row("2026-10-03_12-00", AAPL)))   # Saturday

    def test_forex_weekend(self):
        self.assertFalse(cd.market_was_closed(row("2026-10-09_16-30", EUR)))   # Friday before 17:00
        self.assertTrue(cd.market_was_closed(row("2026-10-09_17-30", EUR)))    # Friday after 17:00
        self.assertTrue(cd.market_was_closed(row("2026-10-03_12-00", EUR)))    # Saturday
        self.assertTrue(cd.market_was_closed(row("2026-10-04_13-24", EUR)))    # Sunday afternoon
        self.assertFalse(cd.market_was_closed(row("2026-10-04_18-00", EUR)))   # Sunday evening open
        self.assertFalse(cd.market_was_closed(row("2026-10-05_22-00", EUR)))   # weekday night

    def test_commodity_weekend_and_daily_break(self):
        self.assertTrue(cd.market_was_closed(row("2026-10-05_17-30", GOLD)))   # daily 17-18 break
        self.assertFalse(cd.market_was_closed(row("2026-10-05_18-30", GOLD)))
        self.assertTrue(cd.market_was_closed(row("2026-10-04_17-30", GOLD)))   # Sunday before 18:00

    def test_frozen_price_means_holiday(self):
        self.assertTrue(cd.market_was_closed(row("2026-10-05_12-00", EUR, price="1.1",
                                                 price_after_1h="1.1", price_after_4h="1.1")))
        self.assertFalse(cd.market_was_closed(row("2026-10-05_12-00", EUR, price="1.1",
                                                  price_after_1h="1.1001", price_after_4h="1.1")))


class CleanRows(unittest.TestCase):
    def test_closed_dropped_then_first_per_asset_day(self):
        rows = [row("2026-10-05_09-15", AAPL),            # pre-market: dropped
                row("2026-10-05_12-00", AAPL),            # first OPEN row of the day: kept
                row("2026-10-05_13-00", AAPL),            # same-day repeat: dropped
                row("2026-10-05_12-00", EUR),             # other asset: kept
                row("2026-10-06_12-00", AAPL)]            # next day: kept
        clean = cd.clean_live_rows(rows)
        self.assertEqual([(r["timestamp"], r["asset"]) for r in clean],
                         [("2026-10-05_12-00", AAPL), ("2026-10-05_12-00", EUR), ("2026-10-06_12-00", AAPL)])

    def test_view_file_written_and_raw_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "trade_log.csv"), os.path.join(tmp, "trade_log_clean.csv")
            rows = [row("2026-10-05_12-00", AAPL), row("2026-10-05_13-00", AAPL), row("2026-10-03_12-00", EUR)]
            with open(src, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
            with open(src, encoding="utf-8") as f:
                before = f.read()
            self.assertEqual(cd.write_clean_view(src, dst), (3, 1))
            with open(src, encoding="utf-8") as f:
                self.assertEqual(f.read(), before)
            with open(dst, newline="", encoding="utf-8") as f:
                self.assertEqual([r["timestamp"] for r in csv.DictReader(f)], ["2026-10-05_12-00"])


class TrainingUsesCleanView(unittest.TestCase):
    def test_load_trade_log_cleans_live_rows_and_keeps_backtest_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            live, bt = os.path.join(tmp, "trade_log.csv"), os.path.join(tmp, "backtest_log.csv")
            live_rows = [row("2026-10-05_12-00", AAPL), row("2026-10-05_13-00", AAPL),   # repeat
                         row("2026-10-03_12-00", EUR)]                                    # weekend
            bt_rows = [row("2025-01-06_12-00", EUR), row("2025-01-07_12-00", EUR)]
            for path, rows in ((live, live_rows), (bt, bt_rows)):
                with open(path, "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
            with mock.patch.object(self_trainer, "TRADE_LOG_PATH", live), \
                    mock.patch.object(self_trainer, "BACKTEST_LOG_PATH", bt):
                got = self_trainer.load_trade_log()
        self.assertEqual([(r["timestamp"], r["asset"]) for r in got],
                         [("2026-10-05_12-00", AAPL), ("2025-01-06_12-00", EUR), ("2025-01-07_12-00", EUR)])


if __name__ == "__main__":
    unittest.main()
