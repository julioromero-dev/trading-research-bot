"""
Phase D market selection (docs/PHASE_D_PLAN.md, section 3) - BY RULE, from spreads only.

    python phase_d_select.py

Reads NO returns and runs NO strategy. For every OANDA instrument whose daily
history starts in 2004 or earlier (reports/oanda_daily_history_survey.json) it
measures the typical spread, then applies the selection rule:

  1. typical spread = median over H1 candles from SPREAD_FROM to SPREAD_TO of
     (ask close - bid close) / mid close; eligible if < MAX_SPREAD (0.05%);
  2. each eligible instrument gets a cluster and an "underlying group"
     (CLASSIFY below); within a group only the lowest-spread instrument is kept
     (gold in any currency is gold; US 2Y/5Y/10Y/30Y are all US bonds; ...);
  3. FX: only pairs against the US dollar, so each FX market is one currency,
     and not a currency pegged to the dollar or the euro (PEGGED: a peg can't trend);
  4. at most PER_CLUSTER markets per cluster, lowest spread first.

Writes reports/phase_d_selection.json.
    python phase_d_select.py --reuse   # re-apply the rule to the spreads already measured
"""

import json
import os
import statistics
import sys
from datetime import datetime, timezone

from pipeline import oanda_data as od

SURVEY = os.path.join("reports", "oanda_daily_history_survey.json")
OUT = os.path.join("reports", "phase_d_selection.json")
HISTORY_BY = "2004-12-31"
SPREAD_FROM = datetime(2025, 11, 14, tzinfo=timezone.utc)
SPREAD_TO = datetime(2026, 11, 14, tzinfo=timezone.utc)
MAX_SPREAD = 0.0005          # 0.05% of price
PER_CLUSTER = 5
PEGGED = {"HKD", "DKK"}   # HKD: US dollar peg since 1983; DKK: euro peg (ERM II)

# instrument -> (cluster, underlying group). FX is classified by rule (below).
CLASSIFY = {
    "WTICO_USD": ("energy", "crude oil"), "BCO_USD": ("energy", "crude oil"),
    "NATGAS_USD": ("energy", "natural gas"),
    "XCU_USD": ("metals", "copper"),
    "SUGAR_USD": ("agriculture", "sugar"), "CORN_USD": ("agriculture", "corn"),
    "SOYBN_USD": ("agriculture", "soybeans"), "WHEAT_USD": ("agriculture", "wheat"),
    "USB02Y_USD": ("bonds", "US"), "USB05Y_USD": ("bonds", "US"), "USB10Y_USD": ("bonds", "US"),
    "USB30Y_USD": ("bonds", "US"), "DE10YB_EUR": ("bonds", "Germany"), "UK10YB_GBP": ("bonds", "UK"),
    "SPX500_USD": ("stock indices", "US"), "NAS100_USD": ("stock indices", "US"),
    "US30_USD": ("stock indices", "US"), "US2000_USD": ("stock indices", "US"),
    "DE30_EUR": ("stock indices", "euro area"), "FR40_EUR": ("stock indices", "euro area"),
    "EU50_EUR": ("stock indices", "euro area"), "UK100_GBP": ("stock indices", "UK"),
    "CH20_CHF": ("stock indices", "Switzerland"), "JP225_USD": ("stock indices", "Japan"),
    "JP225Y_JPY": ("stock indices", "Japan"), "HK33_HKD": ("stock indices", "Hong Kong"),
    "SG30_SGD": ("stock indices", "Singapore"), "AU200_AUD": ("stock indices", "Australia"),
}


def classify(name, kind):
    if kind == "CURRENCY":
        base, quote = name.split("_")
        if "USD" not in (base, quote):
            return None                      # rule 3: crosses are combinations of USD pairs
        currency = base if quote == "USD" else quote
        if currency in PEGGED:
            return None                      # rule 3: pegged currency
        return "FX", currency
    return CLASSIFY.get(name)


def typical_spread(client, instrument):
    candles = client.candles_between(instrument, "H1", int(SPREAD_FROM.timestamp()), int(SPREAD_TO.timestamp()))
    spreads = [(c["ac"] - c["bc"]) / c["mc"] for c in candles if c["mc"] > 0 and c["ac"] >= c["bc"]]
    return (statistics.median(spreads), len(spreads)) if spreads else (None, 0)


def select(measured):
    """measured: [{"instrument", "cluster", "group", "spread"}] -> (selected, notes) by rules 1, 2 and 4."""
    eligible = [m for m in measured if m["spread"] is not None and m["spread"] < MAX_SPREAD]
    best = {}
    for m in sorted(eligible, key=lambda m: m["spread"]):
        best.setdefault((m["cluster"], m["group"]), m)
    by_cluster = {}
    for m in sorted(best.values(), key=lambda m: m["spread"]):
        by_cluster.setdefault(m["cluster"], []).append(m)
    selected = [m for ms in by_cluster.values() for m in ms[:PER_CLUSTER]]
    return sorted(selected, key=lambda m: (m["cluster"], m["spread"]))


def main():
    with open(SURVEY, encoding="utf-8") as f:
        survey = json.load(f)["instruments"]
    candidates = [x for x in survey if x["daily_history_from"] and x["daily_history_from"] <= HISTORY_BY]
    measured = []
    if "--reuse" in sys.argv:
        with open(OUT, encoding="utf-8") as f:
            saved = {m["instrument"]: m for m in json.load(f)["measured"]}
    else:
        saved, client = None, od.OandaClient()
    for i, x in enumerate(candidates, 1):
        cls = classify(x["instrument"], x["type"])
        if cls is None:
            continue
        if saved is not None:
            if x["instrument"] not in saved:
                continue
            spread, n = saved[x["instrument"]]["spread"], saved[x["instrument"]]["hours"]
        else:
            spread, n = typical_spread(client, x["instrument"])
        measured.append({"instrument": x["instrument"], "name": x["name"], "cluster": cls[0], "group": cls[1],
                         "history_from": x["daily_history_from"], "spread": spread, "hours": n})
        print(f"  [{i}/{len(candidates)}] {x['instrument']:<12} {cls[0]:<14} {cls[1]:<12} "
              f"spread {spread * 100 if spread else float('nan'):.4f}%  ({n} hours)", flush=True)
    selected = select(measured)
    data = {"rule": {"history_by": HISTORY_BY, "spread_window": [SPREAD_FROM.isoformat(), SPREAD_TO.isoformat()],
                     "max_spread": MAX_SPREAD, "per_cluster": PER_CLUSTER},
            "measured": sorted(measured, key=lambda m: (m["cluster"], m["spread"] or 9)),
            "selected": selected}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    print(f"\nSelected {len(selected)}:")
    for m in selected:
        print(f"  {m['cluster']:<14} {m['instrument']:<12} {m['group']:<12} spread {m['spread'] * 100:.4f}%  "
              f"from {m['history_from']}")
    print(f"Saved {OUT}")


if __name__ == "__main__":
    sys.exit(main())
