"""
Tests for fix plan G3 (2026-11-15): the money scorecard (pipeline/scorecard.py)
and the dashboard code that shows it (run in Node.js; skipped without Node).

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import csv
import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest

from pipeline import scorecard as sc
from pipeline.paper_trade_tracker import ALL_COLUMNS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DASHBOARD = os.path.join(ROOT, "dashboard.html")


def trade(ts, asset, result, r=None, exit_time=None, **extra):
    row = {"timestamp": ts, "asset": asset, "trade_result": result,
           "trade_r": "" if r is None else str(r), "trade_exit_time": exit_time or ts}
    row.update({k: str(v) for k, v in extra.items()})
    return row


class Stats(unittest.TestCase):
    def test_clustered_ci(self):
        mean, low, high = sc.clustered_ci([1.0, -1.0, 2.0, -1.0], ["d1", "d1", "d2", "d3"])
        self.assertAlmostEqual(mean, 0.25)
        self.assertLess(low, mean)
        self.assertGreater(high, mean)
        self.assertEqual(sc.clustered_ci([], []), (None, None, None))
        self.assertEqual(sc.clustered_ci([1.0, 2.0], ["d1", "d1"])[1:], (None, None))   # one day: no range

    def test_same_day_trades_widen_the_range(self):
        values = [1.0, 1.0, -1.0, -1.0, 1.0, -1.0]
        independent = sc.clustered_ci(values, list("abcdef"))
        clustered = sc.clustered_ci(values, list("aabbcc"))
        self.assertGreater(clustered[2] - clustered[1], independent[2] - independent[1])

    def test_max_drawdown(self):
        dd_r, dd_pct = sc.max_drawdown([1, -1, -1, -1, 2])
        self.assertEqual(dd_r, 3)
        # compounding 0.5% per R: 1.005 -> x 0.995^3; fall from the 1.005 peak
        self.assertAlmostEqual(dd_pct, (1 - 0.995 ** 3) * 100, places=6)
        self.assertEqual(sc.max_drawdown([]), (0.0, 0.0))
        self.assertEqual(sc.max_drawdown([1, 2])[0], 0)


class Summaries(unittest.TestCase):
    ROWS = [
        trade("2026-10-01_10-00", "XAU/USD (Gold)", "Target Hit", 2.0, trade_spread_at_fill_r=0.03,
              trade_financing_r=-0.02, trade_r_gross=2.05),
        trade("2026-10-02_10-00", "XAU/USD (Gold)", "Stopped Out", -1.0, trade_spread_at_fill_r=0.05,
              trade_financing_r=0.0, trade_r_gross=-1.0),
        trade("2026-10-03_10-00", "XAU/USD (Gold)", "Not Filled"),
        trade("2026-10-03_10-00", "EUR/USD", "No Trade Setup"),
        trade("2026-10-04_10-00", "EUR/USD", "Time Exit", -0.5),
        trade("2026-10-04_10-00", "AAPL (Apple)", "Target Hit", 9.0),          # not an OANDA market
    ]

    def test_one_market(self):
        s = sc.summarize(self.ROWS[:3])
        self.assertEqual((s["setups"], s["filled"]), (3, 2))
        self.assertAlmostEqual(s["fill_rate"], 2 / 3)
        self.assertAlmostEqual(s["avg_r"], 0.5)
        self.assertAlmostEqual(s["total_r"], 1.0)
        self.assertEqual(s["max_dd_r"], 1.0)
        self.assertAlmostEqual(s["avg_spread_at_fill_r"], 0.04)
        self.assertAlmostEqual(s["avg_financing_r"], -0.01)
        self.assertEqual(s["win_rate"], 0.5)

    def test_per_instrument_and_total(self):
        card = sc.by_instrument(self.ROWS)
        self.assertEqual(card["XAU_USD"]["filled"], 2)
        self.assertEqual(card["EUR_USD"]["setups"], 1)                         # "No Trade Setup" isn't a setup
        self.assertEqual(card["TOTAL"]["filled"], 3)                           # AAPL left out
        self.assertAlmostEqual(card["TOTAL"]["total_r"], 0.5)
        self.assertEqual(card["GBP_USD"]["filled"], 0)
        self.assertIsNone(card["GBP_USD"]["avg_r"])

    def test_drawdown_follows_exit_order(self):
        rows = [trade("2026-10-01_10-00", "EUR/USD", "Target Hit", 2.0, exit_time="2026-10-09T10:00Z"),
                trade("2026-10-02_10-00", "EUR/USD", "Stopped Out", -1.0, exit_time="2026-10-03T10:00Z"),
                trade("2026-10-03_10-00", "EUR/USD", "Stopped Out", -1.0, exit_time="2026-10-04T10:00Z")]
        self.assertEqual(sc.summarize(rows)["max_dd_r"], 2.0)                  # both losses came first


class RealOrders(unittest.TestCase):
    FILLS = [
        {"status": "PLACED", "oanda_instrument": "XAU_USD", "order_state": "FILLED", "fill_time": "x",
         "trade_state": "CLOSED", "realized_r": "1.5", "realized_pl": "750", "client_tag": "trb-20261001-XAUUSD"},
        {"status": "PLACED", "oanda_instrument": "XAU_USD", "order_state": "EXPIRED"},
        {"status": "PLACED", "oanda_instrument": "WTICO_USD", "order_state": "PENDING"},
        {"status": "BLOCKED", "oanda_instrument": "EUR_USD"},
    ]

    def test_counts(self):
        real = sc.real_orders(self.FILLS)
        self.assertEqual((real["XAU_USD"]["sent"], real["XAU_USD"]["filled"], real["XAU_USD"]["closed"]), (2, 1, 1))
        self.assertEqual(real["TOTAL"]["sent"], 3)                             # BLOCKED wasn't sent
        self.assertEqual(real["TOTAL"]["waiting"], 1)
        self.assertEqual(real["XAU_USD"]["avg_r"], 1.5)
        self.assertEqual(real["TOTAL"]["total_pl"], 750.0)

    def test_same_setup_graded_vs_paid(self):
        live = [trade("2026-10-01_09-30", "XAU/USD (Gold)", "Target Hit", 1.9)]
        self.assertEqual(sc.live_vs_real(live, self.FILLS), {"pairs": 1, "avg_sim_r": 1.9, "avg_real_r": 1.5})

    def test_order_table_is_newest_first(self):
        table = sc.order_table(self.FILLS)
        self.assertEqual(len(table), 3)
        self.assertEqual(table[0]["oanda_instrument"], "WTICO_USD")


def write_csv(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def sample_files(d):
    live = [
        trade("2026-10-05_10-00", "XAU/USD (Gold)", "Target Hit", 2.0),
        trade("2026-10-06_10-00", "XAU/USD (Gold)", "Stopped Out", -1.0),
        trade("2026-10-10_10-00", "XAU/USD (Gold)", "Target Hit", 2.0),         # Saturday: market closed, dropped
        trade("2026-10-07_10-00", "EUR/USD", "Not Filled"),
    ]
    lab = [dict(trade("2026-10-05_12-00", "XAU/USD (Gold)", "Stopped Out", -1.0), cost_model="OANDA bid/ask + est. financing"),
           dict(trade("2025-01-06_12-00", "XAU/USD (Gold)", "Target Hit", 2.0), cost_model="OANDA bid/ask + est. financing"),
           dict(trade("2026-10-05_12-00", "AAPL (Apple)", "Target Hit", 2.0), cost_model="none (one price series)")]
    paths = {k: os.path.join(d, f"{k}.csv") for k in ("trade_log", "backtest_log", "fills_log")}
    write_csv(paths["trade_log"], live, ALL_COLUMNS)
    write_csv(paths["backtest_log"], lab, ALL_COLUMNS)
    write_csv(paths["fills_log"], RealOrders.FILLS, ["status", "oanda_instrument", "order_state", "fill_time",
                                                      "trade_state", "realized_r", "realized_pl", "client_tag",
                                                      "placed_at", "order_id"])
    return paths


class WholeScorecard(unittest.TestCase):
    def test_build(self):
        with tempfile.TemporaryDirectory() as d:
            card = sc.build_scorecard(**sample_files(d))
        self.assertEqual(card["live"]["XAU_USD"]["filled"], 2)                 # clean view: Saturday row dropped
        self.assertEqual(card["live_period"], ["2026-10-05", "2026-10-07"])
        self.assertEqual(card["lab"]["TOTAL"]["filled"], 2)                    # only OANDA-cost rows
        self.assertEqual(card["lab_same_period"]["TOTAL"]["filled"], 1)
        self.assertAlmostEqual(card["gap"]["XAU_USD"]["vs_lab_same_period"], 0.5 - (-1.0))
        self.assertAlmostEqual(card["gap"]["XAU_USD"]["vs_lab_all"], 0.5 - 0.5)
        json.dumps(card)                                                       # served as JSON


@unittest.skipIf(shutil.which("node") is None, "Node.js not installed")
class DashboardRendering(unittest.TestCase):
    def test_scorecard_tables_render(self):
        with tempfile.TemporaryDirectory() as d:
            card = sc.build_scorecard(**sample_files(d))
        with open(DASHBOARD, encoding="utf-8") as f:
            html = f.read()
        js = html[html.index("// == scorecard =="):html.index("// == end scorecard ==")]
        script = js + """
const sc = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = {
  live: scMoneyTable(sc.live, sc.instruments, sc.risk_pct),
  gap: scGapTable(sc), real: scRealTable(sc), orders: scOrdersTable(sc.orders), head: scHeadlineHTML(sc),
};
process.stdout.write(JSON.stringify(out));
"""
        res = subprocess.run(["node", "-e", script], input=json.dumps(card), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertIn("Gold", out["live"])
        self.assertIn("+0.500", out["live"])                                   # gold average R
        self.assertIn("too few trades to judge", out["live"])
        self.assertIn("All 6", out["gap"])
        self.assertIn("#", out["orders"])
        self.assertIn("Live · avg R after costs", out["head"])

    def test_tabs_and_labels(self):
        with open(DASHBOARD, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("const TAB_NAMES = ['scorecard','live','accuracy','training','reports'];", html)
        self.assertIn('<div class="page active" id="tab-scorecard">', html)
        self.assertIn("This is NOT profit.", html)
        buttons = [line for line in html.splitlines() if 'class="tab-btn' in line and "switchTab(" in line]
        self.assertEqual(len(buttons), 5)                       # one button per TAB_NAMES entry, same order
        self.assertIn("switchTab('scorecard')", buttons[0])


if __name__ == "__main__":
    unittest.main()
