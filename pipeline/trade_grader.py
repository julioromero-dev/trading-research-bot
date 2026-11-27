"""
Live grading by money (fix plan G2, 2026-11-15) for the 6 OANDA markets.

For every trade_log.csv row of XAU/XAG/WTICO/EUR/GBP/JPY with a trade setup,
once its window is over, this works out what the order did and what it was
worth in R, with the same rules as the lab (grading.grade_trade_sides ->
grading.walk_trade_detail): limit fill, stop (wins ties, gap -> worse fill),
target, or time exit at the window end.

  window start   when the order was actually PLACED (oanda_fills.csv placed_at).
                 Setups the bridge looked at but didn't send (blocked, dry run,
                 too small) start when the bridge checked them - when the order
                 would have gone in. Rows the bridge never saw (before it
                 existed) start at the row time. trade_start_source says which.
  window end     21:00 UTC on the 5th trading day after the signal - the same
                 moment the order expires and the auto-close closes it
                 (oanda_bridge.order_expiry_time).
  prices         OANDA bid/ask: M5 candles from the start to the next full
                 hour (so nothing before the order counts), then H1 candles.
  costs          the spread is in the walk (buys at the ask, sells at the bid);
                 trade_r_gross repeats it on mid; financing is estimated from
                 OANDA's current rates (grading.financing_r).

Results go in the TRADE_COLUMNS of the same row and are computed once.
"""

import math
from datetime import datetime

from pipeline import oanda_data as od
from pipeline.candles import HOUR, NEW_YORK
from pipeline.grading import TRADE_COLUMNS, grade_trade_sides, utc_text

M5 = 300
TRADE_DAYS = 5          # = execution_config order_expiry_trading_days (checked in tests)


def local_epoch(text, fmt):
    """This computer's local (New York) time text -> UTC epoch seconds."""
    return int(datetime.strptime(text, fmt).replace(tzinfo=NEW_YORK).timestamp())


def window_end_ts(row):
    from oanda_bridge import order_expiry_time
    return int(order_expiry_time(row["timestamp"][:10], TRADE_DAYS).timestamp())


def trade_start(row, fills):
    """
    (start epoch, source) for a trade_log row. `fills` = oanda_fills.csv rows.
    """
    from oanda_bridge import make_client_tag
    tag = make_client_tag(row["timestamp"][:10], row["asset"])
    mine = [f for f in fills if f.get("client_tag") == tag and f.get("placed_at")]
    same_row = [f for f in mine if f.get("source_row_timestamp") == row["timestamp"]] or mine
    placed = [f for f in same_row if f.get("status") == "PLACED"]
    if placed:
        return local_epoch(placed[0]["placed_at"], "%Y-%m-%d_%H-%M-%S"), "order placed"
    if same_row:
        f = same_row[0]
        return local_epoch(f["placed_at"], "%Y-%m-%d_%H-%M-%S"), f"bridge checked ({f.get('status', '?')})"
    return local_epoch(row["timestamp"], "%Y-%m-%d_%H-%M"), "row logged"


def sided_path(instrument, start_ts, end_ts, hourly, client):
    """
    Bid/ask path from start_ts to end_ts: M5 candles up to the next full hour,
    then the H1 candles. None if the H1 data doesn't reach the window end yet.
    """
    if not hourly.start or hourly.start[-1] + HOUR < end_ts:
        return None
    next_hour = math.ceil(start_ts / HOUR) * HOUR
    first = []
    m5_start = math.ceil(start_ts / M5) * M5
    if m5_start < next_hour:
        for c in client.candles_between(instrument, "M5", m5_start, next_hour):
            first.append({"start": c["t"],
                          "mid": {"open": c["mo"], "high": c["mh"], "low": c["ml"], "close": c["mc"]},
                          "bid": {"open": c["bo"], "high": c["bh"], "low": c["bl"], "close": c["bc"]},
                          "ask": {"open": c["ao"], "high": c["ah"], "low": c["al"], "close": c["ac"]}})
    return first + hourly.path_sides(next_hour, end_ts)


def needs_trade_grade(row):
    return od.is_oanda_asset(row.get("asset", "")) and not row.get("trade_result")


def grade_row(row, fills, hourly, client, rates, now_ts):
    """
    Fills the row's TRADE_COLUMNS if its window is over. Returns True if it did.
    """
    end = window_end_ts(row)
    if row.get("entry_price") in ("", None) or row.get("bias") not in ("Bullish", "Bearish"):
        row["trade_window_end"] = utc_text(end)
        row["trade_result"] = "No Trade Setup"
        return True
    if now_ts < end:
        return False
    start, source = trade_start(row, fills)
    path = sided_path(od.OANDA_INSTRUMENTS[row["asset"]], start, end, hourly, client)
    if path is None:
        return False
    entry, stop, target = float(row["entry_price"]), float(row["stop_loss"]), float(row["take_profit"])
    row.update(grade_trade_sides(path, row["bias"], entry, stop, target, rates))
    row["trade_start"], row["trade_start_source"], row["trade_window_end"] = utc_text(start), source, utc_text(end)
    return True


def update_trade_results(rows, fills, client=None, now_ts=None, load_hourly=None, rates=None, verbose=True):
    """
    Grades every OANDA-market row in `rows` (trade_log.csv dicts) that has no
    trade_result yet and whose window is over. Downloads what's missing from
    OANDA first (cached). Returns the number of rows graded.
    """
    import time
    now_ts = int(now_ts if now_ts is not None else time.time())
    todo = [r for r in rows if needs_trade_grade(r)]
    if not todo:
        return 0
    if client is None:
        client = od.OandaClient()
    if rates is None:
        rates = od.financing_rates(client)
    if load_hourly is None:
        def load_hourly(instrument, earliest):
            h_rows = od.update_cache(client, instrument, "H1", start_ts=earliest - 2 * 86400, backfill=True)
            return od.hourly_from_rows(h_rows, rates.get(instrument))
    by_instrument = {}
    for r in todo:
        by_instrument.setdefault(od.OANDA_INSTRUMENTS[r["asset"]], []).append(r)
    graded = 0
    for instrument, group in by_instrument.items():
        earliest = min(local_epoch(r["timestamp"], "%Y-%m-%d_%H-%M") for r in group)
        hourly = load_hourly(instrument, earliest)
        for r in group:
            if grade_row(r, fills, hourly, client, rates.get(instrument), now_ts):
                graded += 1
    if verbose:
        print(f"  Trade results (R after costs, OANDA bid/ask): {graded} row(s) graded.")
    return graded


__all__ = ["TRADE_COLUMNS", "update_trade_results", "grade_row", "trade_start", "sided_path"]
