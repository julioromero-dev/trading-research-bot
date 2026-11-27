"""
Tests for pipeline/tsmom.py (Phase D, docs/PHASE_D_PLAN.md) on synthetic data.
Written and run before the real test.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import math
import unittest
from datetime import date, datetime, timedelta

import numpy as np

from pipeline import tsmom as ts
from pipeline.candles import NEW_YORK

FX_DAYS = {0: 0, 1: 1, 2: 3, 3: 1, 4: 1, 5: 0, 6: 0}


def weekdays(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def market(name, closes, start=date(2010, 1, 4), spread=0.0, rates=None, opens=None, cluster="FX", dates=None):
    dates = dates or weekdays(start, len(closes))
    t_open = []
    for d in dates:
        prev = d - timedelta(days=3 if d.weekday() == 0 else 1)       # Monday's candle opens Sunday 17:00
        t_open.append(int(datetime(prev.year, prev.month, prev.day, 17, tzinfo=NEW_YORK).timestamp()))
    opens = opens or [closes[0]] + list(closes[:-1])
    return ts.Market(name, cluster, dates, t_open, opens, closes, [spread] * len(closes), rates, spread)


def random_walk(n, seed, drift=0.0, vol=0.01, start=100.0):
    rng = np.random.default_rng(seed)
    return list(start * np.cumprod(1 + drift + vol * rng.standard_normal(n)))


class Signal(unittest.TestCase):
    def test_signs_of_three_lookbacks(self):
        up = [100 * 1.001 ** i for i in range(300)]
        self.assertEqual(ts.momentum_signal(up, 299), 1)
        self.assertEqual(ts.momentum_signal([1 / x for x in up], 299), -1)
        # 12-month up, 1- and 3-month down -> (1 - 1 - 1) / 3
        mixed = [100 + i for i in range(237)] + [336 - 2 * j for j in range(1, 64)]
        self.assertAlmostEqual(ts.momentum_signal(mixed, len(mixed) - 1), -1 / 3)

    def test_needs_twelve_months(self):
        self.assertIsNone(ts.momentum_signal([1.0] * 252, 251))
        self.assertIsNotNone(ts.momentum_signal([1.0] * 253, 252))


class Sizing(unittest.TestCase):
    def test_equal_risk_and_ten_percent_portfolio(self):
        rng = np.random.default_rng(1)
        a, b = 0.01 * rng.standard_normal(60), 0.02 * rng.standard_normal(60)
        w = ts.target_weights({"A": 1, "B": 1}, {"A": a.std(ddof=1), "B": b.std(ddof=1)},
                              {"A": a, "B": b}, ann=260)
        self.assertAlmostEqual(w["A"] / w["B"], b.std(ddof=1) / a.std(ddof=1))
        port = w["A"] * a + w["B"] * b
        self.assertAlmostEqual(port.std(ddof=1) * math.sqrt(260), 0.10, places=6)

    def test_signal_strength_scales_the_weight(self):
        rng = np.random.default_rng(2)
        a, b = 0.01 * rng.standard_normal(60), 0.01 * rng.standard_normal(60)
        w = ts.target_weights({"A": 1, "B": -1 / 3}, {"A": 0.01, "B": 0.01}, {"A": a, "B": b}, ann=260)
        self.assertAlmostEqual(w["B"] / w["A"], -1 / 3)

    def test_cap(self):
        calm = 0.0002 * np.random.default_rng(3).standard_normal(60)            # a very quiet market
        w = ts.target_weights({"A": 1}, {"A": calm.std(ddof=1)}, {"A": calm}, ann=260)
        self.assertEqual(w["A"], ts.CAP)

    def test_flat_signals(self):
        self.assertEqual(ts.target_weights({"A": 0}, {"A": 0.01}, {"A": np.zeros(60)}, 260), {"A": 0.0})


class Backtest(unittest.TestCase):
    def test_a_steady_trend_makes_money_and_trades_at_the_next_open(self):
        up = [100 * 1.0005 ** i for i in range(600)]
        noise = random_walk(600, 4, vol=0.005)
        trend = market("UP", [u * n / 100 for u, n in zip(up, noise)])
        out = ts.run([trend], cost_mode="none")
        self.assertGreater(out["equity"][-1], 1.0)
        first_decision = out["decisions"][0][0]
        self.assertEqual(first_decision.weekday(), 4)                       # a Friday close
        self.assertGreater(out["dates"][0], first_decision)                 # returns count from the next day
        self.assertEqual(out["dates"][0].weekday(), 0)                      # ... the Monday candle

    def test_no_look_ahead(self):
        a = random_walk(700, 5, drift=0.0003)
        b = random_walk(700, 6, drift=-0.0002)
        base = ts.run([market("A", a), market("B", b)], cost_mode="open")
        cut = 550
        a2 = a[:cut] + [x * 3 for x in a[cut:]]                             # rewrite the future
        b2 = b[:cut] + [x * 0.2 for x in b[cut:]]
        alt = ts.run([market("A", a2), market("B", b2)], cost_mode="open", ann=base["ann"])
        dates = market("A", a).dates
        before = [x for x in base["decisions"] if x[0] < dates[cut - 1]]
        self.assertEqual(before, alt["decisions"][:len(before)])
        n = sum(d < dates[cut - 1] for d in base["dates"])
        self.assertEqual(base["returns"][:n], alt["returns"][:n])

    def test_spread_cost_is_the_full_spread_on_each_change(self):
        a = random_walk(600, 7, drift=0.0004)
        free = ts.run([market("A", a, spread=0.0)], cost_mode="open")
        costly = ts.run([market("A", a, spread=0.001)], cost_mode="open", ann=free["ann"])
        self.assertLess(costly["equity"][-1], free["equity"][-1])
        self.assertLess(costly["spread"]["A"], 0)
        # the first trade: exposure from 0 to |w| x equity pays |w| x 0.1%
        w0 = abs(costly["decisions"][0][1]["A"])
        self.assertAlmostEqual(costly["returns"][0] - free["returns"][0], -w0 * 0.001, places=6)

    def test_cost_modes(self):
        a = random_walk(600, 8, drift=0.0004)
        m = market("A", a, spread=0.002, rates={"long": -0.05, "short": -0.05, "days": FX_DAYS})
        m.typical_spread = 0.0005
        r = {mode: ts.run([m], cost_mode=mode)["equity"][-1] for mode in ("none", "typical", "open")}
        self.assertGreater(r["none"], r["typical"])
        self.assertGreater(r["typical"], r["open"])

    def test_financing_per_rollover(self):
        # constant price, always long (12-month rise then flat), FX day counts: a week = 0+1+3+1+1 = 6 days
        closes = [100 * 1.001 ** i for i in range(300)] + [100 * 1.001 ** 299] * 40
        m = market("A", closes, rates={"long": -0.0365, "short": 0.0, "days": FX_DAYS})
        out = ts.run([m], cost_mode="typical")                              # typical spread = 0
        self.assertLess(out["financing"]["A"], 0)
        no_fin = ts.run([market("A", closes)], cost_mode="typical")
        self.assertGreater(no_fin["equity"][-1], out["equity"][-1])

    def test_markets_with_missing_days(self):
        a = market("A", random_walk(600, 9, drift=0.0003))
        dates_b = [d for d in a.dates if d.day != 15]                       # B has holidays
        b = market("B", random_walk(len(dates_b), 10), dates=dates_b)
        out = ts.run([a, b], cost_mode="open")
        self.assertEqual(len(out["dates"]), len(set(out["dates"])))
        self.assertTrue(all(np.isfinite(out["returns"])))


class Accounting(unittest.TestCase):
    def test_daily_return_is_clusters_plus_costs(self):
        rates = {"long": -0.03, "short": 0.01, "days": FX_DAYS}
        a = market("A", random_walk(600, 12, drift=0.0003), spread=0.0005, rates=rates, cluster="FX")
        b = market("B", random_walk(600, 13, drift=-0.0003), spread=0.0008, rates=rates, cluster="bonds")
        out = ts.run([a, b], cost_mode="open")
        for i, r in enumerate(out["returns"]):
            parts = sum(out["contrib"][c][i] for c in out["contrib"]) + out["spread_daily"][i] + out["financing_daily"][i]
            self.assertAlmostEqual(parts, r, places=12)


class Statistics(unittest.TestCase):
    def test_sharpe_and_annual_figures(self):
        r = [0.001, -0.0005] * 130
        self.assertAlmostEqual(ts.sharpe(r, 260), np.mean(r) / np.std(r, ddof=1) * math.sqrt(260))
        self.assertAlmostEqual(ts.annual_return([0.0] * 260, 260), 0.0)

    def test_bootstrap_is_seeded_and_brackets_the_mean(self):
        r = np.random.default_rng(11).normal(0.0005, 0.01, 2000)
        lo, hi = ts.block_bootstrap_mean(r, n=1000)
        self.assertEqual((lo, hi), ts.block_bootstrap_mean(r, n=1000))
        self.assertLess(lo, r.mean())
        self.assertGreater(hi, r.mean())

    def test_sub_periods(self):
        r = [0.01] * 3 + [-0.01] * 3 + [0.0] * 3
        self.assertEqual([round(x, 6) for x in ts.sub_period_returns(r)], [round(1.01 ** 3 - 1, 6),
                                                                          round(0.99 ** 3 - 1, 6), 0.0])

    def test_drawdown_and_recovery(self):
        d = weekdays(date(2020, 1, 6), 6)
        dd, peak, trough, rec = ts.drawdown(d, [0.1, -0.5, 0.2, 0.5, 0.5, 0.0])
        self.assertAlmostEqual(dd, 0.5)
        self.assertEqual((peak, trough), (d[0], d[1]))
        self.assertEqual(rec, d[4])                                        # 1.1*0.5*1.2*1.5*1.5 = 1.485 >= 1.1
        self.assertIsNone(ts.drawdown(d[:3], [0.1, -0.5, 0.1])[3])

    def test_holding_days(self):
        self.assertEqual(ts.holding_days({"A": [1, 1, 1, -1, -1, 0, 1]}), (3 + 2 + 1) / 3)

    def test_sr_daily_returns(self):
        rows = [{"trade_result": "Target Hit", "trade_r": "2", "trade_exit_time": "2026-11-03T14:00Z"},
                {"trade_result": "Stopped Out", "trade_r": "-1", "trade_exit_time": "2026-11-03T18:00Z"},
                {"trade_result": "Not Filled", "trade_r": "", "trade_exit_time": ""},
                {"trade_result": "Time Exit", "trade_r": "0.5", "trade_exit_time": "2026-11-09T21:00Z"}]
        days, rets = ts.sr_daily_returns(rows)
        self.assertEqual(days[0], date(2026, 11, 3))
        self.assertEqual(len(days), 5)                                     # Tue..Mon, weekdays only
        self.assertAlmostEqual(rets[0], 0.005)
        self.assertAlmostEqual(rets[-1], 0.0025)


if __name__ == "__main__":
    unittest.main()
