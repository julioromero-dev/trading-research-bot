"""
Tests for fix plan G2 (2026-11-15): grading by money.
  - one trade walker; real orders fill and exit on bid/ask, so the spread is in R;
  - financing estimated from OANDA's rates and the rollovers held;
  - live trade results start when the order was placed and end with the one
    window (21:00 UTC, 5th trading day), the same window as the lab;
  - the 6 OANDA markets keep only the 1d direction grade, as a diagnostic.
No network (saved OANDA candles in tests/data/).

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import unittest
from datetime import date, datetime, timezone

from pipeline import grading as g
from pipeline import oanda_data as od
from pipeline import parity_backtester as pb
from pipeline import result_checker as rc
from pipeline import trade_grader as tg
from pipeline.candles import NEW_YORK
from tests.test_oanda_data import FakeSession, client, sample


def c(o, h, l, cl):
    return {"open": o, "high": h, "low": l, "close": cl}


def sided(start, mid, spread):
    """A bid/ask candle around a mid candle, `spread` wide."""
    half = spread / 2
    return {"start": start, "mid": mid,
            "bid": {k: v - half for k, v in mid.items()},
            "ask": {k: v + half for k, v in mid.items()}}


XAU_RATES = {"long": -0.0548, "short": 0.0268, "days": {0: 0, 1: 1, 2: 3, 3: 1, 4: 1, 5: 0, 6: 0}}
OIL_RATES = {"long": 0.207, "short": -0.257, "days": {d: 1 for d in range(7)}}


def ny(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=NEW_YORK).timestamp())


class BidAskWalk(unittest.TestCase):
    def test_a_buy_limit_needs_the_ask_to_reach_it(self):
        # mid dips to 99.99 but the ask (mid + 0.02) only to 100.01: a real buy limit at 100 never fills
        path = [sided(0, c(100.5, 100.6, 99.99, 100.3), 0.04), sided(3600, c(100.3, 101.0, 100.2, 100.9), 0.04)]
        self.assertEqual(g.walk_trade([p["mid"] for p in path], "Bullish", 100, 99, 102)[0], "Time Exit")
        self.assertEqual(g.walk_trade_sides(path, "Bullish", 100, 99, 102)["outcome"], "Not Filled")

    def test_a_long_target_needs_the_bid_to_reach_it(self):
        path = [sided(0, c(100.2, 100.3, 99.9, 100.1), 0.04),        # fills (ask low 99.92)
                sided(3600, c(100.1, 102.01, 100.0, 101.5), 0.04)]   # mid touches 102, bid only 101.99
        mid = g.walk_trade_detail([p["mid"] for p in path], "Bullish", 100, 99, 102)
        real = g.walk_trade_sides(path, "Bullish", 100, 99, 102)
        self.assertEqual(mid["outcome"], "Target Hit")
        self.assertEqual(real["outcome"], "Time Exit")
        self.assertAlmostEqual(real["exit_price"], 101.48)          # closes at the BID

    def test_a_short_is_stopped_by_the_ask(self):
        path = [sided(0, c(100.0, 100.1, 99.8, 99.9), 0.10),          # sell limit 100 fills (bid high 100.05)
                sided(3600, c(99.9, 100.97, 99.7, 100.5), 0.10)]      # ask high 101.02 >= stop 101
        real = g.walk_trade_sides(path, "Bearish", 100, 101, 98)
        self.assertEqual((real["outcome"], real["exit_price"]), ("Stopped Out", 101))

    def test_gap_through_the_stop_fills_at_the_open_of_the_exit_side(self):
        path = [sided(0, c(100.2, 100.3, 99.95, 100.1), 0.02),
                sided(3600, c(98.0, 98.5, 97.5, 98.2), 0.02)]          # gapped below the 99 stop
        real = g.walk_trade_sides(path, "Bullish", 100, 99, 102)
        self.assertEqual(real["outcome"], "Stopped Out")
        self.assertAlmostEqual(real["exit_price"], 97.99)             # bid open, worse than the stop

    def test_rules_unchanged_on_one_series(self):
        # stop wins a candle where both are touched, including the entry candle
        self.assertEqual(g.walk_trade([c(100.5, 103, 98.5, 101)], "Bullish", 100, 99, 102), ("Stopped Out", 99))
        self.assertEqual(g.walk_trade([c(101, 101, 100.5, 100.8)], "Bullish", 100, 99, 102), ("Not Filled", None))


class Financing(unittest.TestCase):
    def test_rollovers_are_at_5pm_new_york(self):
        rolls = g.rollovers_between(ny(2026, 11, 9, 12), ny(2026, 11, 12, 12))       # Mon noon -> Thu noon
        self.assertEqual([wd for _, wd in rolls], [0, 1, 2])                          # Mon, Tue, Wed 17:00
        self.assertEqual(g.rollovers_between(ny(2026, 11, 9, 12), ny(2026, 11, 9, 16, 59)), [])

    def test_fx_and_metals_charge_wednesday_three_times(self):
        days = sum(XAU_RATES["days"][wd] for _, wd in g.rollovers_between(ny(2026, 11, 9, 12), ny(2026, 11, 12, 12)))
        self.assertEqual(days, 0 + 1 + 3)

    def test_oil_charges_every_day_including_the_weekend(self):
        rolls = g.rollovers_between(ny(2026, 11, 13, 12), ny(2026, 11, 16, 12))      # Fri noon -> Mon noon
        self.assertEqual(sum(OIL_RATES["days"][wd] for _, wd in rolls), 3)

    def test_financing_in_r(self):
        # long gold at 4,000 with a 20 stop, held Mon->Thu (4 days charged at -5.48%/yr)
        r = g.financing_r("Bullish", 4000, 3980, ny(2026, 11, 9, 12), ny(2026, 11, 12, 12), XAU_RATES)
        self.assertAlmostEqual(r, -0.0548 / 365 * 4 * 4000 / 20)       # about -0.12R
        self.assertLess(r, 0)
        short = g.financing_r("Bearish", 4000, 4020, ny(2026, 11, 9, 12), ny(2026, 11, 12, 12), XAU_RATES)
        self.assertGreater(short, 0)                                   # shorts are paid on gold today
        self.assertIsNone(g.financing_r("Bullish", 4000, 3980, ny(2026, 11, 9, 12), ny(2026, 11, 12, 12), None))

    def test_trade_columns_add_up(self):
        path = [sided(ny(2026, 11, 9, 12) + i * 3600, c(100, 100.2, 99.9, 100.1), 0.02) for i in range(80)]
        path[0]["mid"] = c(100.5, 100.6, 99.95, 100.2); path[0] = sided(path[0]["start"], path[0]["mid"], 0.02)
        out = g.grade_trade_sides(path, "Bullish", 100, 99, 102, XAU_RATES)
        self.assertEqual(out["trade_result"], "Time Exit")
        self.assertAlmostEqual(out["trade_r"], out["trade_r_gross"] + out["trade_spread_r"] + out["trade_financing_r"],
                               places=3)
        self.assertLess(out["trade_spread_r"], 0)
        self.assertEqual(out["cost_model"], g.COST_MODEL_OANDA)


class LiveTradeGrader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = [od.parse_candle(x) for x in sample("XAU_USD", "H1")]
        cls.hourly = od.hourly_from_rows(rows, XAU_RATES)

    def row(self, ts="2026-11-03_10-15", entry=None):
        T = tg.local_epoch(ts, "%Y-%m-%d_%H-%M")
        price = self.hourly.close[self.hourly.window(T - 3600, T)[-1]]
        entry = round(price, 2) if entry is None else entry
        return {"timestamp": ts, "asset": "XAU/USD (Gold)", "bias": "Bullish",
                "decision_status": "Watch Long Setup", "entry_price": str(entry),
                "stop_loss": str(entry - 40), "take_profit": str(entry + 80), "trade_result": ""}

    def test_start_is_when_the_order_was_placed(self):
        r = self.row()
        fills = [{"client_tag": "trb-20261103-XAUUSD", "placed_at": "2026-11-03_10-17-40",
                  "source_row_timestamp": "2026-11-03_10-15", "status": "PLACED"}]
        start, source = tg.trade_start(r, fills)
        self.assertEqual((start, source), (ny(2026, 11, 3, 10, 17) + 40, "order placed"))

    def test_start_for_setups_the_bridge_checked_but_did_not_send(self):
        r = self.row()
        fills = [{"client_tag": "trb-20261103-XAUUSD", "placed_at": "2026-11-03_10-16-02",
                  "source_row_timestamp": "2026-11-03_10-15", "status": "BLOCKED"}]
        self.assertEqual(tg.trade_start(r, fills)[1], "bridge checked (BLOCKED)")
        self.assertEqual(tg.trade_start(r, []), (ny(2026, 11, 3, 10, 15), "row logged"))

    def test_window_end_is_the_order_expiry(self):
        from oanda_bridge import order_expiry_time
        self.assertEqual(tg.window_end_ts(self.row()), int(order_expiry_time("2026-11-03", 5).timestamp()))
        self.assertEqual(tg.window_end_ts(self.row()),
                         int(datetime(2026, 11, 10, 21, tzinfo=timezone.utc).timestamp()))

    def test_not_graded_before_the_window_is_over(self):
        r = self.row()
        done = tg.grade_row(r, [], self.hourly, client(FakeSession()), XAU_RATES,
                            now_ts=ny(2026, 11, 7, 12))
        self.assertFalse(done)
        self.assertEqual(r["trade_result"], "")

    def test_graded_on_bid_ask_after_the_window(self):
        r = self.row()
        s = FakeSession(); s.data[("XAU_USD", "M5")] = []                # no M5 sample: H1 from the next hour
        done = tg.grade_row(r, [], self.hourly, client(s), XAU_RATES, now_ts=ny(2026, 11, 13, 12))
        self.assertTrue(done)
        self.assertIn(r["trade_result"], ("Target Hit", "Stopped Out", "Time Exit"))
        self.assertEqual(r["trade_start"], "2026-11-03T15:15Z")
        self.assertEqual(r["trade_window_end"], "2026-11-10T21:00Z")
        self.assertEqual(r["trade_start_source"], "row logged")
        self.assertNotEqual(r["trade_r"], "")
        self.assertEqual(r["cost_model"], g.COST_MODEL_OANDA)

    def test_nothing_before_the_order_counts(self):
        # the 10:00 candle's low is before the 10:15 order: the path starts at 11:00 (no M5 data here)
        r = self.row()
        path = tg.sided_path("XAU_USD", tg.local_epoch(r["timestamp"], "%Y-%m-%d_%H-%M"),
                             tg.window_end_ts(r), self.hourly, client(FakeSession()))
        self.assertEqual(path[0]["start"], ny(2026, 11, 3, 11))

    def test_rows_without_a_setup(self):
        r = {"timestamp": "2026-11-03_10-15", "asset": "EUR/USD", "bias": "Neutral", "entry_price": "",
             "trade_result": ""}
        self.assertTrue(tg.grade_row(r, [], self.hourly, None, None, now_ts=0))
        self.assertEqual(r["trade_result"], "No Trade Setup")

    def test_yahoo_assets_are_not_trade_graded(self):
        self.assertFalse(tg.needs_trade_grade({"asset": "AAPL (Apple)", "trade_result": ""}))
        self.assertTrue(tg.needs_trade_grade({"asset": "XAG/USD (Silver)", "trade_result": ""}))
        self.assertFalse(tg.needs_trade_grade({"asset": "XAG/USD (Silver)", "trade_result": "Not Filled"}))

    def test_lab_and_live_grade_the_same_way(self):
        # the same setup started at 12:00 NY: lab grade_trade == live grader with that start
        day = date(2026, 11, 3)
        T = pb.decision_epoch(day)
        lab_row = dict(self.row("2026-11-03_12-00"))
        pb.grade_trade(lab_row, self.hourly, T)
        live_row = dict(self.row("2026-11-03_12-00"))
        tg.grade_row(live_row, [], self.hourly, client(FakeSession()), XAU_RATES, now_ts=ny(2026, 11, 13, 12))
        for col in ("trade_result", "trade_exit_price", "trade_r_gross", "trade_spread_r",
                    "trade_financing_r", "trade_r", "trade_window_end", "trade_start"):
            self.assertEqual(lab_row[col], live_row[col], col)


class LabDays(unittest.TestCase):
    def test_lab_decides_on_weekdays_only_like_live(self):
        from tests.test_backtest_parity import ASSET, synthetic_hourly       # 24/7 crypto-style data
        c = synthetic_hourly()
        rows = list(pb.run_asset(ASSET, c, pb.DailyCandles([]), [], {"zone_threshold": 0.5, "stop_multiplier": 1.5}))
        self.assertTrue(rows)
        self.assertTrue(all(datetime.strptime(r["timestamp"][:10], "%Y-%m-%d").weekday() < 5 for r in rows))


class DirectionDiagnosticOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hourly = od.hourly_from_rows([od.parse_candle(x) for x in sample("XAU_USD", "H1")])

    def test_only_the_1d_grade_on_oanda_mid(self):
        row = {"timestamp": "2026-11-03_10-15", "asset": "XAU/USD (Gold)", "price": "4000", "bias": "Bullish",
               "decision_status": "Watch Long Setup", "flat_threshold": "2.0", "entry_price": "",
               "price_after_1d": ""}
        n = rc.grade_oanda_direction_1d([row], lambda a: self.hourly, now=datetime(2026, 11, 13, 12))
        self.assertEqual(n, 1)
        T = ny(2026, 11, 3, 10, 15)
        self.assertEqual(row["price_after_1d"], pb.price_nearest(self.hourly, T + 86400))
        self.assertNotIn("price_after_1h", row)
        self.assertNotIn("price_after_4h", row)

    def test_research_assets_are_left_to_yahoo(self):
        row = {"timestamp": "2026-11-03_10-15", "asset": "AAPL (Apple)", "price_after_1d": ""}
        self.assertEqual(rc.grade_oanda_direction_1d([row], lambda a: self.hourly, now=datetime(2026, 11, 13)), 0)

    def test_lab_oanda_rows_have_no_1h_4h_grades(self):
        daily = od.daily_from_rows([od.parse_candle(x) for x in sample("XAU_USD", "D")])
        hourly = od.hourly_from_rows([od.parse_candle(x) for x in sample("XAU_USD", "H1")], XAU_RATES)
        asset = {"display_name": "XAU/USD (Gold)", "market_type": "Commodity", "flat_threshold": 2.0,
                 "signal_mode": "precious"}
        day = date(2026, 11, 3)
        row = pb.build_row(asset, day, hourly, daily, [], {"zone_threshold": 2.0, "stop_multiplier": 1.5})
        pb.grade_row(row, asset, hourly, pb.decision_epoch(day))
        self.assertEqual((row["price_after_1h"], row["price_after_4h"], row["price_after_5d"]), ("", "", ""))
        self.assertNotEqual(row["bias_result_1d"], "")
        self.assertEqual(row["trade_start_source"], "lab 12:00 New York")
        self.assertIn(row["notes"], ("backtest: live-parity 1h, OANDA mid",))


if __name__ == "__main__":
    unittest.main()
