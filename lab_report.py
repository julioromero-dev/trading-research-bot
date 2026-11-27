"""
The lab baseline (fix plan G4): money numbers for the 6 OANDA markets from
reports/tracker/backtest_log.csv, compared with the old Yahoo-based lab.

    python lab_report.py                       # print, and save reports/lab_baseline.json
    python lab_report.py OLD_BACKTEST.csv      # compare with a specific older lab file

Numbers per instrument and total: average R per filled trade AFTER costs with
its 95% range (day-clustered, see pipeline/scorecard.py), filled trades, fill
rate, total R, worst drawdown (R and % of balance at 0.5% risk, compounded),
plus the same average before costs (mid prices) and the cost per trade.

The old Yahoo lab (backup made before the rebuild) has no costs, so it is
compared on gross R; the overlap row compares both labs on the same dates.
"""

import csv
import json
import os
import sys

from pipeline.oanda_data import OANDA_INSTRUMENTS
from pipeline.scorecard import INSTRUMENTS, by_instrument

NEW = os.path.join("reports", "tracker", "backtest_log.csv")
OLD = os.path.join("reports", "tracker", "backtest_log.backup-before-G4-yahoo-2026-11-15.csv")
OUT = os.path.join("reports", "lab_baseline.json")
NAMES = {"XAU_USD": "Gold", "XAG_USD": "Silver", "WTICO_USD": "US Oil", "EUR_USD": "EUR/USD",
         "GBP_USD": "GBP/USD", "USD_JPY": "USD/JPY", "TOTAL": "All 6"}


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("asset") in OANDA_INSTRUMENTS]


def gross_view(rows):
    """Rows with trade_r replaced by the before-costs R (old files: trade_r already is gross)."""
    out = []
    for r in rows:
        r = dict(r)
        if r.get("trade_r_gross") not in (None, ""):
            r["trade_r"] = r["trade_r_gross"]
        out.append(r)
    return out


def fmt(v, d=3, sign=True):
    if v is None:
        return "   n/a"
    return f"{v:+.{d}f}" if sign else f"{v:.{d}f}"


def print_card(title, card):
    print(f"\n{title}")
    print(f"  {'market':<8} {'avg R':>7} {'95% range':>17} {'filled':>7} {'setups':>7} {'fill':>5} "
          f"{'total R':>8} {'worst DD':>16} {'gross R':>8} {'spread':>7} {'financ.':>8}  dates")
    for inst in INSTRUMENTS + ["TOTAL"]:
        s = card[inst]
        rng = f"{fmt(s['ci_low'], 3)} to {fmt(s['ci_high'], 3)}" if s["ci_low"] is not None else "n/a"
        fill = f"{s['fill_rate']:.0%}" if s["fill_rate"] is not None else "n/a"
        print(f"  {NAMES[inst]:<8} {fmt(s['avg_r']):>7} {rng:>17} {s['filled']:>7} {s['setups']:>7} {fill:>5} "
              f"{fmt(s['total_r'], 1):>8} {('-' + fmt(s['max_dd_r'], 1, False) + 'R/-' + fmt(s['max_dd_pct'], 1, False) + '%'):>16} "
              f"{fmt(s['avg_r_gross']):>8} {fmt(s['avg_spread_at_fill_r'], 3, False):>7} {fmt(s['avg_financing_r']):>8}  "
              f"{s['first']}..{s['last']}")


def main(argv):
    old_path = argv[1] if len(argv) > 1 else OLD
    new = read(NEW)
    if not any((r.get("cost_model") or "").startswith("OANDA") for r in new):
        print(f"{NEW} has no OANDA lab rows yet - run python backtest.py first.")
        return 1
    card = by_instrument(new)
    gross = by_instrument(gross_view(new))
    print_card("NEW BASELINE - OANDA history, after costs (spread via bid/ask + estimated financing)", card)
    report = {"new_after_costs": card, "new_before_costs": gross}

    if os.path.isfile(old_path):
        old = read(old_path)
        old_card = by_instrument(old)
        first, last = old_card["TOTAL"]["first"], old_card["TOTAL"]["last"]
        same_new = [r for r in new if first <= r["timestamp"][:10] <= last]
        report.update({
            "old_yahoo_before_costs": old_card,
            "new_same_dates_after_costs": by_instrument(same_new),
            "new_same_dates_before_costs": by_instrument(gross_view(same_new)),
            "old_file": old_path, "overlap": [first, last],
        })
        print_card(f"OLD lab - Yahoo futures/spot, BEFORE costs ({old_path})", old_card)
        print_card(f"NEW lab on the same dates ({first}..{last}), after costs", report["new_same_dates_after_costs"])
        print(f"\nAverage R per filled trade, all 6 markets:")
        print(f"  old Yahoo lab, before costs, {first}..{last}:  {fmt(old_card['TOTAL']['avg_r'])} "
              f"(n={old_card['TOTAL']['filled']})")
        print(f"  new OANDA lab, before costs, same dates:          "
              f"{fmt(report['new_same_dates_before_costs']['TOTAL']['avg_r'])} "
              f"(n={report['new_same_dates_before_costs']['TOTAL']['filled']})")
        print(f"  new OANDA lab, after costs, same dates:           "
              f"{fmt(report['new_same_dates_after_costs']['TOTAL']['avg_r'])}")
        print(f"  new OANDA lab, after costs, all history:          {fmt(card['TOTAL']['avg_r'])} "
              f"(n={card['TOTAL']['filled']}, {card['TOTAL']['first']}..{card['TOTAL']['last']})")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print(f"\nSaved {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
