"""
Parity tests for the live-matching backtester (fix plan B1).

Each test feeds the SAME candles to a live function (with its HTTP call
replaced by a fake Yahoo/CFTC response) and to the backtester's version, and
requires identical answers. No network.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import math
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from pipeline import cot_engine, scraper, support_resistance
from pipeline import parity_backtester as pb
from pipeline.technical_context_engine import generate_technical_context

DAYS = 40
START = int(datetime(2026, 1, 1, tzinfo=pb.NEW_YORK).timestamp())


def synthetic_hourly(days=DAYS, base=100.0, start=START, gaps=()):
    """24/7 hourly candles with a wavy drift; `gaps` = (t0, t1) ranges with no candles."""
    starts, o, h, l, c = [], [], [], [], []
    price = base
    for k in range(days * 24):
        t = start + k * pb.HOUR
        if any(g0 <= t < g1 for g0, g1 in gaps):
            continue
        nxt = base * (1 + 0.04 * math.sin(k / 37.0) + 0.015 * math.sin(k / 5.3)) + 0.002 * k
        hi, lo = max(price, nxt) * 1.002, min(price, nxt) * 0.998
        starts.append(t); o.append(price); h.append(hi); l.append(lo); c.append(nxt)
        price = nxt
    return pb.Candles(starts, o, h, l, c)


def daily_from(hourly):
    by_day = {}
    for t, hi, lo, cl in zip(hourly.start, hourly.high, hourly.low, hourly.close):
        d = datetime.fromtimestamp(t, pb.NEW_YORK).date()
        if d in by_day:
            H, L, _ = by_day[d]
            by_day[d] = (max(H, hi), min(L, lo), cl)
        else:
            by_day[d] = (hi, lo, cl)
    return pb.DailyCandles([(d, *v) for d, v in by_day.items()])


class FakeResp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._p = payload

    def json(self):
        return self._p


def chart(highs=None, lows=None, closes=None, timestamps=None, price=None, quote_time=None):
    quote = {"high": highs or [], "low": lows or [], "close": closes or []}
    result = {"indicators": {"quote": [quote]}, "meta": {"regularMarketPrice": price, "regularMarketTime": quote_time}}
    if timestamps is not None:
        result["timestamp"] = timestamps
    return FakeResp({"chart": {"result": [result]}})


class IndicatorParity(unittest.TestCase):
    def setUp(self):
        self.c = synthetic_hourly()
        self.T = START + 30 * pb.DAY + 12 * pb.HOUR
        self.idx7 = self.c.completed_before(self.T, self.T - 7 * pb.DAY)

    def test_atr_matches_scraper_get_atr(self):
        H = [self.c.high[i] for i in self.idx7]; L = [self.c.low[i] for i in self.idx7]; C = [self.c.close[i] for i in self.idx7]
        with mock.patch.object(scraper.requests, "get", return_value=chart(H, L, C)):
            live = scraper.get_atr("X")
        self.assertIsNotNone(live)
        self.assertEqual(pb.atr_like_live(H, L, C), live)

    def test_rsi_macd_use_the_same_50_closes_as_get_candles(self):
        C = [self.c.close[i] for i in self.idx7]
        with mock.patch.object(scraper.requests, "get", return_value=chart(closes=C)):
            live_closes = scraper.get_candles("X")
        bt_closes = C[-50:] if len(C) > 50 else C
        self.assertEqual(live_closes, bt_closes)
        live = generate_technical_context(100, 95, 105, "Up", live_closes)
        bt = generate_technical_context(100, 95, 105, "Up", bt_closes)
        self.assertEqual((live["rsi"], live["macd_signal"]), (bt["rsi"], bt["macd_signal"]))

    def test_trend_matches_scraper_get_trend(self):
        for drift in (0.01, -0.01, 0.0):
            closes = [100 * (1 + drift) ** k for k in range(63)]
            with mock.patch.object(scraper.requests, "get", return_value=chart(closes=closes)):
                live = scraper.get_trend("X")
            self.assertEqual(pb.trend_like_live(closes), live, drift)
        self.assertEqual(pb.trend_like_live([1.0] * 49), "Unknown")


class SupportResistanceParity(unittest.TestCase):
    def check(self, d, h10, h20, price):
        def fake_fetch(symbol, range_str, interval):
            if interval == "1d":
                return d[0], d[1], price
            hh = h10 if range_str == "10d" else h20
            return hh[0], hh[1], price
        with mock.patch.object(support_resistance, "_fetch_highs_lows", side_effect=fake_fetch):
            live = support_resistance.get_support_resistance("X")
        self.assertEqual(pb.sr_like_live(d[0], d[1], h10, h20, price), live)
        return live

    def test_normal_case(self):
        c = synthetic_hourly()
        T = START + 30 * pb.DAY + 12 * pb.HOUR
        i20 = c.completed_before(T, T - 20 * pb.DAY); i10 = c.completed_before(T, T - 10 * pb.DAY)
        dd = daily_from(c).between(date(2025, 1, 1), date(2027, 1, 1))
        price = c.close[i10[-1]]
        live = self.check(([r[1] for r in dd], [r[2] for r in dd]),
                          ([c.high[i] for i in i10], [c.low[i] for i in i10]),
                          ([c.high[i] for i in i20], [c.low[i] for i in i20]), price)
        self.assertIsInstance(live[0], float)

    def test_fallback_to_daily_min_max(self):
        live = self.check(([110.0, 120.0], [90.0, 80.0]), ([], []), ([], []), 200.0)
        self.assertEqual(live, (80.0, 120.0))

    def test_no_data_at_all(self):
        self.assertEqual(self.check(([], []), ([], []), ([], []), 100.0), ("Unknown", "Unknown"))


class CotParity(unittest.TestCase):
    def test_same_signal_as_live_get_cot_signal(self):
        # 200 weekly reports, newest first; a big short build-up in the last weeks
        newest = date(2026, 6, 2)
        series = [((newest - timedelta(weeks=k)).isoformat(), (-90000 if k < 4 else 1000 * math.sin(k)))
                  for k in range(200)]
        on_day = (newest + timedelta(days=3)).isoformat()      # first day that report is "published"
        with mock.patch.object(cot_engine, "_fetch_net_positions", return_value=series[:104]), \
                mock.patch.object(cot_engine, "_load_cache", return_value={}), \
                mock.patch.object(cot_engine, "_save_cache"):
            live = cot_engine.get_cot_signal("EUR/USD")
        self.assertEqual(pb.cot_like_live(series, on_day), live)
        self.assertEqual(live, ["cot_crowded_short"])

    def test_report_not_yet_published_is_not_used(self):
        newest = date(2026, 6, 2)
        series = [((newest - timedelta(weeks=k)).isoformat(), (-90000 if k == 0 else 1000 * math.sin(k)))
                  for k in range(200)]
        day_before_publication = (newest + timedelta(days=2)).isoformat()
        self.assertEqual(pb.cot_like_live(series, day_before_publication), [])


class GradingPriceParity(unittest.TestCase):
    def setUp(self):
        self.c = synthetic_hourly()
        self.target = START + 20 * pb.DAY + 12 * pb.HOUR + 1800      # mid-candle target

    def live_window(self, t0, t1):
        idx = self.c.window(t0, t1 + 1)
        return chart(closes=[self.c.close[i] for i in idx], timestamps=[self.c.start[i] for i in idx])

    def test_nearest_candle_like_get_price_at_time(self):
        with mock.patch.object(scraper.requests, "get",
                               return_value=self.live_window(self.target - pb.HOUR, self.target + 4 * pb.HOUR)):
            live = scraper.get_price_at_time("X", datetime.fromtimestamp(self.target))
        self.assertEqual(pb.price_nearest(self.c, self.target), live)

    def test_first_candle_after_like_get_price_at_or_after(self):
        with mock.patch.object(scraper.requests, "get",
                               return_value=self.live_window(self.target, self.target + 5 * pb.DAY)):
            live = scraper.get_price_at_or_after("X", datetime.fromtimestamp(self.target))
        self.assertEqual(pb.price_at_or_after(self.c, self.target), live)


ASSET = {"display_name": "BTC/USD (Bitcoin)", "yahoo_symbol": "BTC-USD", "market_type": "Crypto",
         "signal_mode": "crypto", "flat_threshold": 1.0}
FX = {"display_name": "EUR/USD", "yahoo_symbol": "EURUSD=X", "market_type": "Forex",
      "signal_mode": "forex_usd_quote", "flat_threshold": 0.001}


class DecisionRows(unittest.TestCase):
    def test_row_is_logged_at_noon_new_york_with_live_fields(self):
        c = synthetic_hourly()
        day = date(2026, 1, 25)
        row = pb.build_row(ASSET, day, c, daily_from(c), [], None)
        self.assertEqual(row["timestamp"], "2026-01-25_12-00")
        for k in ("price", "trend", "support", "resistance", "bias", "confidence", "decision_status",
                  "setup_score", "atr", "rsi", "macd_signal"):
            self.assertNotEqual(row[k], "", k)
        self.assertEqual(row["notes"], "backtest: live-parity 1h")

    def test_skipped_when_market_closed_at_decision_time(self):
        day = date(2026, 1, 25)
        noon = pb.decision_epoch(day)
        c = synthetic_hourly(gaps=[(noon - 6 * pb.HOUR, noon + 6 * pb.HOUR)])
        self.assertIsNone(pb.build_row(FX, day, c, daily_from(c), [], None))

    def test_price_is_the_candle_in_progress_at_noon_taken_at_its_open(self):
        c = synthetic_hourly()
        day = date(2026, 1, 25)
        T = pb.decision_epoch(day)
        row = pb.build_row(ASSET, day, c, daily_from(c), [], None)
        running = c.in_progress(T)
        self.assertEqual(c.start[running], T)                             # the 12:00-13:00 candle just opened
        self.assertEqual(float(row["price"]), scraper._round_price(c.open[running]))

    def test_nothing_after_noon_leaks_in(self):
        c = synthetic_hourly()
        T = pb.decision_epoch(date(2026, 1, 25))
        H, L, C = c.live_view(T, 7)
        running = c.in_progress(T)
        self.assertEqual((H[-1], L[-1], C[-1]), (c.open[running],) * 3)   # not the candle's later high/low/close
        # synthetic data is 24/7 with UTC trading days; noon New York = 17:00 UTC:
        # 6 full days + today's 17 completed candles + the one in progress
        self.assertEqual(len(C), 6 * 24 + 17 + 1)


class TradingDayWindows(unittest.TestCase):
    """Yahoo's range=7d is 7 TRADING days (checked live: AAPL 7d = 50 candles over 7 sessions)."""

    def stock_like(self):
        ny = pb.NEW_YORK
        starts, o, h, l, c = [], [], [], [], []
        d = date(2026, 9, 1)
        while d <= date(2026, 10, 7):
            if d.weekday() < 5:
                for hh, mm in ((9, 30), (10, 30), (11, 30), (12, 30), (13, 30), (14, 30), (15, 30)):
                    t = int(datetime(d.year, d.month, d.day, hh, mm, tzinfo=ny).timestamp())
                    starts.append(t); o.append(100.0); h.append(101.0); l.append(99.0); c.append(100.5)
            d += timedelta(days=1)
        return pb.Candles(starts, o, h, l, c, tz=ny)

    def test_seven_trading_days_like_yahoo(self):
        c = self.stock_like()
        T = pb.decision_epoch(date(2026, 10, 7))            # Wednesday noon
        start = datetime.fromtimestamp(c.sessions_start(T, 7), pb.NEW_YORK)
        self.assertEqual(start.strftime("%Y-%m-%d %H:%M"), "2026-09-29 09:30")   # 7 sessions incl. today
        H, L, C = c.live_view(T, 7)
        self.assertEqual(len(C), 6 * 7 + 2 + 1)             # 6 full days, today's 9:30 + 10:30, the 11:30 in progress

    def test_enough_candles_for_macd_on_stocks(self):
        c = self.stock_like()
        _, _, C = c.live_view(pb.decision_epoch(date(2026, 10, 7)), 7)
        self.assertGreaterEqual(len(C), 35)                 # MACD needs 35; 7 calendar days would give ~30

    def test_run_asset_grades_every_row_like_check_results(self):
        c = synthetic_hourly()
        rows = list(pb.run_asset(ASSET, c, daily_from(c), [], None))
        self.assertGreater(len(rows), 5)
        for r in rows:
            self.assertIn(r["bias_result_1d"], ("Correct", "Wrong", "Flat", "Unclear", "Unknown"))
            self.assertIn(r["entry_result_1d"], ("No Trade Setup", "Entry Not Reached", "Target Hit",
                                                 "Stopped Out", "Entry Hit, Open"))
        last_T = pb.decision_epoch(date.fromisoformat(rows[-1]["timestamp"][:10]))
        self.assertLessEqual(last_T + 6 * pb.DAY, c.start[-1] + pb.HOUR)   # full grading window exists


class StopOnEntryCandle(unittest.TestCase):
    def test_grading_uses_grading_py_rule(self):
        # One candle touches the long entry AND the stop: live rule = Stopped Out.
        T = START
        c = pb.Candles([T, T + pb.HOUR], [100, 99], [100.5, 99.5], [97.0, 98.5], [99, 99])
        row = {col: "" for col in pb.BACKTEST_COLUMNS}
        row.update({"price": 100, "bias": "Bullish", "decision_status": "Watch Long Setup",
                    "setup_quality": "Good", "flat_threshold": 0.1,
                    "entry_price": 99.0, "stop_loss": 97.5, "take_profit": 110.0})
        pb.grade_row(row, ASSET, c, T)
        self.assertEqual(row["entry_result_1h"], "Stopped Out")


if __name__ == "__main__":
    unittest.main()
