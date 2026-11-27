"""
Tests for audit fix A5: the dashboard's accuracy stats use one row per asset per
day (first row), with the raw figure alongside. Runs the dashboard's own
JavaScript (the block between the accuracy-stats markers) in Node.js; skipped
if Node isn't installed.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import csv
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DASHBOARD = os.path.join(ROOT, "dashboard.html")
TRADE_LOG = os.path.join(ROOT, "reports", "tracker", "trade_log.csv")
START = "// == accuracy-stats"
END = "// == end accuracy-stats =="


def dashboard_js():
    with open(DASHBOARD, encoding="utf-8") as f:
        html = f.read()
    return html[html.index(START):html.index(END)]


def run_js(rows):
    """Returns {'dedup': n, 'raw': {...}, 'dd': {...}} computed by the dashboard's JS."""
    script = dashboard_js() + """
const rows = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const dd = dedupeFirstPerAssetDay(rows);
const out = {dedup: dd.length, keptTimestamps: dd.map(r => r.timestamp + ' ' + r.asset)};
for (const col of ['bias_result_1h', 'bias_result_4h', 'bias_result_1d']) {
  out[col] = {raw: calcAccuracy(rows, col), dd: calcAccuracy(dd, col)};
}
process.stdout.write(JSON.stringify(out));
"""
    res = subprocess.run(["node", "-e", script], input=json.dumps(rows), capture_output=True,
                         text=True, encoding="utf-8", timeout=60)
    if res.returncode != 0:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


def py_dedupe(rows):
    seen, out = set(), []
    for r in rows:
        key = (r.get("asset", ""), r.get("timestamp", "")[:10])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def row(ts, asset, result):
    return {"timestamp": ts, "asset": asset, "bias_result_1d": result}


@unittest.skipUnless(shutil.which("node"), "Node.js not installed")
class DashboardDedupe(unittest.TestCase):
    def test_first_row_of_the_day_is_kept(self):
        rows = [row("2026-06-09_13-04", "XAU/USD (Gold)", "Wrong"),
                row("2026-06-09_13-10", "XAU/USD (Gold)", "Correct"),   # same-day re-run -> dropped
                row("2026-06-09_13-05", "EUR/USD", "Correct"),           # other asset -> kept
                row("2026-06-10_09-30", "XAU/USD (Gold)", "Correct")]    # next day -> kept
        out = run_js(rows)
        self.assertEqual(out["dedup"], 3)
        self.assertEqual(out["keptTimestamps"], ["2026-06-09_13-04 XAU/USD (Gold)", "2026-06-09_13-05 EUR/USD",
                                                 "2026-06-10_09-30 XAU/USD (Gold)"])

    def test_stats_differ_raw_vs_deduped(self):
        rows = [row("2026-06-09_13-04", "XAU/USD (Gold)", "Wrong"),
                row("2026-06-09_13-10", "XAU/USD (Gold)", "Correct"),
                row("2026-06-09_13-11", "XAU/USD (Gold)", "Correct")]
        out = run_js(rows)["bias_result_1d"]
        self.assertEqual((out["dd"]["correct"], out["dd"]["wrong"], out["dd"]["pct"]), (0, 1, 0))
        self.assertEqual((out["raw"]["correct"], out["raw"]["wrong"], out["raw"]["pct"]), (2, 1, 67))

    @unittest.skipUnless(os.path.isfile(TRADE_LOG), "no trade_log.csv")
    def test_matches_python_dedupe_on_the_real_trade_log(self):
        with open(TRADE_LOG, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        dd = py_dedupe(rows)
        out = run_js(rows)
        self.assertEqual(out["dedup"], len(dd))
        for col in ("bias_result_1h", "bias_result_4h", "bias_result_1d"):
            c = sum(r[col] == "Correct" for r in dd)
            w = sum(r[col] == "Wrong" for r in dd)
            self.assertEqual((out[col]["dd"]["correct"], out[col]["dd"]["wrong"]), (c, w), col)
            self.assertEqual(out[col]["raw"]["correct"], sum(r[col] == "Correct" for r in rows), col)


if __name__ == "__main__":
    unittest.main()
