"""
Clean view of the live trade log (fix plan B3).

trade_log.csv keeps every row ever logged. For training and statistics the
bot now uses a cleaned view:

  1. drop rows logged while the asset's market was CLOSED — the price was
     stale and the result gets graded against a frozen market;
  2. keep the FIRST remaining row per asset per day (same-day re-runs are
     near-duplicates that would be counted twice).

The raw file is never changed. write_clean_view() saves the view as
reports/tracker/trade_log_clean.csv for the dashboard and other readers.

Timestamps in trade_log.csv are this computer's local time (New York).
"""

import csv
import os
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from pipeline.Assets import ASSETS

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADE_LOG_PATH = os.path.join(_HERE, "reports", "tracker", "trade_log.csv")
CLEAN_LOG_PATH = os.path.join(_HERE, "reports", "tracker", "trade_log_clean.csv")
NEW_YORK = ZoneInfo("America/New_York")

MARKET_TYPE = {a["display_name"]: a.get("market_type", "") for a in ASSETS.values()}


def _local_time(timestamp):
    return datetime.strptime(timestamp, "%Y-%m-%d_%H-%M").replace(tzinfo=NEW_YORK)


def _session_open(market_type, t):
    """Regular trading hours, New York time. Holidays are caught by _frozen()."""
    wd, hm = t.weekday(), t.time()          # Monday = 0 ... Sunday = 6
    if market_type == "Crypto":
        return True
    if market_type in ("Stock", "ETF"):
        return wd < 5 and dtime(9, 30) <= hm < dtime(16, 0)
    if market_type == "Forex":              # Sunday 17:00 -> Friday 17:00
        if wd == 5:
            return False
        if wd == 6:
            return hm >= dtime(17, 0)
        if wd == 4:
            return hm < dtime(17, 0)
        return True
    if market_type == "Commodity":          # CME metals/energy: Sunday 18:00 -> Friday 17:00, 17:00-18:00 daily break
        if wd == 5:
            return False
        if wd == 6:
            return hm >= dtime(18, 0)
        if dtime(17, 0) <= hm < dtime(18, 0):
            return False
        if wd == 4:
            return hm < dtime(17, 0)
        return True
    return True                             # unknown/custom assets: don't guess


def _frozen(row):
    """Price didn't move at all for 4 hours after the snapshot -> market was closed (e.g. a holiday)."""
    p, p1, p4 = (row.get(k, "") for k in ("price", "price_after_1h", "price_after_4h"))
    if not (p and p1 and p4):
        return False
    try:
        return float(p) == float(p1) == float(p4)
    except ValueError:
        return False


def market_was_closed(row):
    market_type = MARKET_TYPE.get(row.get("asset", ""), "")
    if market_type == "Crypto":
        return False
    try:
        t = _local_time(row.get("timestamp", ""))
    except ValueError:
        return False
    return not _session_open(market_type, t) or _frozen(row)


def clean_live_rows(rows):
    """Rows with the market open, then the first row per asset per day, in file order."""
    seen, out = set(), []
    for r in rows:
        if market_was_closed(r):
            continue
        key = (r.get("asset", ""), r.get("timestamp", "")[:10])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def load_clean_trade_log(path=TRADE_LOG_PATH):
    if not os.path.isfile(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return clean_live_rows(list(csv.DictReader(f)))


def write_clean_view(src=TRADE_LOG_PATH, dst=CLEAN_LOG_PATH):
    """Writes the clean view next to the raw log. Returns (raw_count, clean_count)."""
    if not os.path.isfile(src):
        return 0, 0
    with open(src, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        raw = list(reader)
    clean = clean_live_rows(raw)
    tmp = dst + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(clean)
    os.replace(tmp, dst)
    return len(raw), len(clean)
