"""
Tests for fix plan B2: every filled backtest trade gets a result (target, stop
or a time exit at the close of trading day 5) and its real R.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import random
import unittest
from datetime import date, datetime, timezone

from pipeline import parity_backtester as pb
from pipeline.fill_stats import fill_bucket
from pipeline.grading import realized_r, walk_entry_stop_target, walk_trade
from tests.test_backtest_parity import ASSET, START, daily_from, synthetic_hourly


def C(o, h, l, c):
    return {"open": o, "high": h, "low": l, "close": c}


class WalkTrade(unittest.TestCase):
    def test_target_stop_time_exit_not_filled(self):
        long_args = ("Bullish", 99.0, 97.0, 104.0)
        self.assertEqual(walk_trade([C(100, 100, 98.5, 99), C(99, 104.5, 99, 104)], *long_args), ("Target Hit", 104.0))
        self.assertEqual(walk_trade([C(100, 100, 98.5, 99), C(99, 99.5, 96.5, 97)], *long_args), ("Stopped Out", 97.0))
        self.assertEqual(walk_trade([C(100, 100, 98.5, 99), C(99, 101, 98, 100.5)], *long_args), ("Time Exit", 100.5))
        self.assertEqual(walk_trade([C(100, 101, 99.5, 100), C(100, 102, 99.2, 101)], *long_args), ("Not Filled", None))

    def test_stop_checked_on_the_entry_candle_and_wins_ties(self):
        self.assertEqual(walk_trade([C(100, 100, 96.0, 99)], "Bullish", 99.0, 97.0, 104.0), ("Stopped Out", 97.0))
        self.assertEqual(walk_trade([C(100, 100, 98, 99), C(99, 105, 96, 100)], "Bullish", 99.0, 97.0, 104.0),
                         ("Stopped Out", 97.0))

    def test_gap_through_the_stop_exits_at_the_worse_open(self):
        self.assertEqual(walk_trade([C(100, 100, 98.5, 99), C(95.0, 96, 94, 95)], "Bullish", 99.0, 97.0, 104.0),
                         ("Stopped Out", 95.0))
        # a short that gaps up through its stop
        self.assertEqual(walk_trade([C(100, 101.5, 100, 101), C(104.0, 105, 103.5, 104)], "Bearish", 101.0, 103.0, 96.0),
                         ("Stopped Out", 104.0))

    def test_the_entry_candle_open_is_not_a_gap(self):
        # opens below the stop on the entry candle itself: we only filled at entry, so exit at the stop
        self.assertEqual(walk_trade([C(96.0, 99.5, 95.5, 98)], "Bullish", 99.0, 97.0, 104.0), ("Stopped Out", 97.0))

    def test_agrees_with_live_grading_on_random_paths(self):
        rng = random.Random(7)
        for _ in range(500):
            p, path = 100.0, []
            for _ in range(rng.randint(1, 30)):
                o = p; p = p * (1 + rng.uniform(-0.01, 0.01))
                path.append(C(o, max(o, p) * (1 + rng.uniform(0, .005)), min(o, p) * (1 - rng.uniform(0, .005)), p))
            d = rng.choice(["Bullish", "Bearish"])
            entry, stop, target = (99.5, 98.0, 103.0) if d == "Bullish" else (100.5, 102.0, 97.0)
            hit_e, hit_s, hit_t = walk_entry_stop_target(path, d, entry, stop, target)
            outcome, _ = walk_trade(path, d, entry, stop, target)
            expected = ("Not Filled" if not hit_e else "Stopped Out" if hit_s else "Target Hit" if hit_t else "Time Exit")
            self.assertEqual(outcome, expected)


class RealizedR(unittest.TestCase):
    def test_r_multiples(self):
        self.assertAlmostEqual(realized_r("Bullish", 99, 97, 104), 2.5)     # target = R:R
        self.assertAlmostEqual(realized_r("Bullish", 99, 97, 97), -1.0)     # stop = -1R
        self.assertAlmostEqual(realized_r("Bullish", 99, 97, 95), -2.0)     # gap = worse than -1R
        self.assertAlmostEqual(realized_r("Bearish", 101, 103, 100), 0.5)   # short time exit in profit
        self.assertIsNone(realized_r("Bullish", 99, 99, 100))


class BacktestTrades(unittest.TestCase):
    def test_window_ends_at_close_of_5th_trading_day(self):
        friday_noon = pb.decision_epoch(date(2026, 10, 9))
        end = datetime.fromtimestamp(pb.trade_window_end(friday_noon), timezone.utc)
        self.assertEqual(end.strftime("%Y-%m-%d %H:%M"), "2026-10-16 21:00")    # next Friday, like OANDA expiry

    def test_every_setup_has_a_trade_result_and_every_fill_an_r(self):
        c = synthetic_hourly(days=60)
        rows = list(pb.run_asset(ASSET, c, daily_from(c), [], None))
        self.assertTrue(rows)
        results = {r["trade_result"] for r in rows}
        self.assertTrue(results <= {"No Trade Setup", "Not Filled", "Target Hit", "Stopped Out", "Time Exit"})
        for r in rows:
            filled = r["trade_result"] in ("Target Hit", "Stopped Out", "Time Exit")
            self.assertEqual(r["trade_r"] != "", filled, r["trade_result"])
            if r["entry_price"] == "":
                self.assertEqual(r["trade_result"], "No Trade Setup")
        self.assertTrue(any(r["trade_result"] in ("Target Hit", "Stopped Out", "Time Exit") for r in rows))

    def test_trades_open_at_day_5_are_counted_not_dropped(self):
        T = START
        flat_path = [(T + k * pb.HOUR, 100.0, 100.3, 99.7, 100.0) for k in range(24 * 9)]
        c = pb.Candles(*[list(x) for x in zip(*flat_path)])
        row = {col: "" for col in pb.BACKTEST_COLUMNS}
        row.update({"bias": "Bullish", "entry_price": 99.9, "stop_loss": 99.0, "take_profit": 102.0})
        pb.grade_trade(row, c, T)
        self.assertEqual((row["trade_result"], row["trade_r"]), ("Time Exit", round((100.0 - 99.9) / 0.9, 4)))


class FillOdds(unittest.TestCase):
    def test_new_rows_use_trade_result(self):
        self.assertEqual(fill_bucket({"trade_result": "Not Filled", "entry_result_1d": "Entry Not Reached"}), "never")
        self.assertEqual(fill_bucket({"trade_result": "Time Exit", "entry_result_1d": "Entry Not Reached"}), "within_5d")
        self.assertEqual(fill_bucket({"trade_result": "Stopped Out", "entry_result_1d": "Stopped Out"}), "same_day")
        self.assertIsNone(fill_bucket({"trade_result": "No Trade Setup"}))

    def test_old_rows_keep_the_old_rule(self):
        self.assertEqual(fill_bucket({"entry_result_1d": "Entry Not Reached", "entry_result_5d": "Entry Not Reached"}), "never")
        self.assertEqual(fill_bucket({"entry_result_1d": "Entry Not Reached", "entry_result_5d": "Target Hit"}), "within_5d")


if __name__ == "__main__":
    unittest.main()
