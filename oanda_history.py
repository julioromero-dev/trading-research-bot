"""
OANDA daily history (fix plan G4) - read-only, practice API.

    python oanda_history.py save      # daily candles for the 6 traded markets, from the
                                      # start of OANDA's history, into reports/oanda_cache/
    python oanda_history.py survey    # every instrument this account can trade: where its
                                      # daily history starts -> reports/oanda_daily_history_survey.json

The saved daily candles (mid, bid and ask; 17:00 New York trading days) are
for a later trend-following test (fix plan prompt 3). Nothing here runs a
strategy.
"""

import json
import os
import sys
from datetime import datetime, timezone

from pipeline import oanda_data as od

SURVEY_PATH = os.path.join("reports", "oanda_daily_history_survey.json")
SURVEY_FROM = int(datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp())
STEP = 4000 * 86400            # 4000-day windows (< 5000 candles even with weekend candles)


def earliest_daily(client, instrument, now_ts=None):
    """(first daily candle date, its start epoch) or (None, None), scanning forward from 2000."""
    now_ts = int(now_ts or datetime.now(timezone.utc).timestamp())
    t = SURVEY_FROM
    while t < now_ts:
        try:
            page = client.candles(instrument, "D", start_ts=t, count=4000, now_ts=min(t + STEP, now_ts))
        except RuntimeError:
            page = []                      # some instruments refuse windows before their data starts
        if page:
            first = page[0]["t"]
            return od.oanda_trading_day(first).isoformat(), first
        t += STEP
    return None, None


def save(client):
    for inst in od.OANDA_INSTRUMENTS.values():
        rows = od.update_cache(client, inst, "D", backfill=True)
        first = od.oanda_trading_day(rows[0]["t"]) if rows else None
        last = od.oanda_trading_day(rows[-1]["t"]) if rows else None
        print(f"  {inst:<10} {len(rows):>6} daily candles  {first} .. {last}  -> {od.cache_path(inst, 'D')}")


def survey(client):
    instruments = client.instruments()
    out = []
    for i, ins in enumerate(sorted(instruments, key=lambda x: x["name"]), 1):
        first, _ = earliest_daily(client, ins["name"])
        years = None
        if first:
            years = round((datetime.now().date() - datetime.fromisoformat(first).date()).days / 365.25, 1)
        out.append({"instrument": ins["name"], "type": ins.get("type"), "name": ins.get("displayName"),
                    "daily_history_from": first, "years": years})
        print(f"  [{i}/{len(instruments)}] {ins['name']:<14} {ins.get('type', ''):<9} from {first} ({years} years)",
              flush=True)
    out.sort(key=lambda x: (x["daily_history_from"] or "9999"))
    data = {"surveyed": datetime.now().strftime("%Y-%m-%d"), "source": "OANDA practice API, D candles",
            "instruments": out}
    os.makedirs(os.path.dirname(SURVEY_PATH), exist_ok=True)
    with open(SURVEY_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    print(f"Saved {SURVEY_PATH}")


def main(argv):
    if len(argv) != 2 or argv[1] not in ("save", "survey"):
        print(__doc__)
        return 2
    client = od.OandaClient()
    (save if argv[1] == "save" else survey)(client)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
