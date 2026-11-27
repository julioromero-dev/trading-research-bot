"""
Backtest runner (the lab) — replays history through the live-parity backtester
(pipeline/parity_backtester.py) and rebuilds reports/tracker/backtest_log.csv.

Since fix plan G4 (2026-11-15) the lab is the 6 markets the bot trades, on
OANDA history (1h + daily, mid for decisions, bid/ask + estimated financing
for results), from the start of OANDA's history (2002-2006). Candles are cached
in reports/oanda_cache/, so only the first run downloads everything.

Usage:
    python backtest.py           # rebuild the 6 OANDA markets (the file then holds only these)
    python backtest.py GOLD      # rebuild only assets whose name contains GOLD;
                                 # other assets' rows in the file are kept
    python backtest.py ALL       # all 17 assets (the 11 research assets on Yahoo, ~2 years)

Before writing, the existing file is copied to
reports/tracker/backtest_log.backup-<date_time>.csv. The new file is written
to a temporary file and swapped in only when every asset has finished, so an
interrupted run never leaves a half-written backtest log.

After this completes, train.py (part of the daily run) trains on it.
"""

import csv
import os
import shutil
import sys
from datetime import datetime

from pipeline.Assets import ASSETS
from pipeline.oanda_data import OandaClient, is_oanda_asset
from pipeline.parity_backtester import BACKTEST_COLUMNS, fetch_history, mode_of, run_asset
from pipeline.self_trainer import load_live_weights
from pipeline.strategy_config import load_geometry

BACKTEST_LOG = os.path.join("reports", "tracker", "backtest_log.csv")


def main(argv):
    assets = list(ASSETS.values())
    query = argv[1].upper() if len(argv) > 1 else None
    if query == "ALL":
        query = None
    elif not query:
        assets = [a for a in assets if is_oanda_asset(a["display_name"])]
    if query:
        assets = [a for a in assets if query in a["display_name"].upper() or query in a["yahoo_symbol"].upper()]
        if not assets:
            print(f"No assets matched '{query}'.")
            return 1

    weights = load_live_weights()
    geometry = load_geometry()      # same trade-geometry switches as live (strategy_config.json)
    print(f"\nRebuilding the live-parity backtest for {len(assets)} asset(s) "
          f"(1h data, 12:00 New York decisions, live grading rules)...\n")
    client = OandaClient() if any(is_oanda_asset(a["display_name"]) for a in assets) else None

    new_rows, failed = [], []
    for i, asset in enumerate(assets, 1):
        print(f"[{i}/{len(assets)}] {asset['display_name']}... ", end="", flush=True)
        try:
            hourly, daily, cot = fetch_history(asset, client=client, verbose=True)
            entry_params = weights.get("entry_params", {}).get(mode_of(asset))
            rows = list(run_asset(asset, hourly, daily, cot, entry_params, geometry=geometry))
            new_rows += rows
            span = f"{rows[0]['timestamp'][:10]} to {rows[-1]['timestamp'][:10]}" if rows else "no rows"
            print(f"{len(rows)} rows ({span}).")
        except Exception as e:
            failed.append(asset["display_name"])
            print(f"ERROR: {e}")

    if failed:
        print(f"\nNOT writing the backtest log: {len(failed)} asset(s) failed ({', '.join(failed)}). "
              "Existing file left untouched.")
        return 1

    kept = []
    if query and os.path.isfile(BACKTEST_LOG):
        rebuilt = {a["display_name"] for a in assets}
        with open(BACKTEST_LOG, newline="", encoding="utf-8") as f:
            kept = [r for r in csv.DictReader(f) if r.get("asset") not in rebuilt]

    if os.path.isfile(BACKTEST_LOG):
        backup = BACKTEST_LOG.replace(".csv", f".backup-{datetime.now():%Y-%m-%d_%H%M}.csv")
        shutil.copy2(BACKTEST_LOG, backup)
        print(f"\nBacked up the old file to {backup}")

    tmp = BACKTEST_LOG + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=BACKTEST_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(sorted(kept + new_rows, key=lambda r: (r["asset"], r["timestamp"])))
    os.replace(tmp, BACKTEST_LOG)
    print(f"Wrote {len(kept) + len(new_rows)} rows to {BACKTEST_LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
