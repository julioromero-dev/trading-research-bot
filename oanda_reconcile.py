"""
OANDA reconcile — runs before oanda_bridge.py in the daily run.

For every order in reports/tracker/oanda_fills.csv that OANDA accepted
(status PLACED), asks OANDA what has happened since and records it in the
same row, so backtest predictions can be compared with what really happened:

    order_state   PENDING (still waiting) / FILLED / EXPIRED (never filled) /
                  CANCELLED: <OANDA's reason>
    fill_time,    when and at what price the entry actually filled
    fill_price
    slippage      how much worse than the predicted entry_price the fill was,
                  in price units (negative = filled at a BETTER price)
    slippage_r    the same, as a fraction of the planned risk |entry - stop|
    trade_state   OPEN / CLOSED
    close_time,   when and at what price the trade closed, and why:
    close_price,  stop / target / time exit / <OANDA's reason>
    close_reason
    realized_pl   profit or loss in the account currency (CAD), financing included
    realized_r    realized_pl / risk_amount (+1.0R = made what was risked)

Rows that are finished (expired, cancelled, or trade closed) are not asked
about again.

Then auto-closes: any trade the bot opened that is still open at the end of
its window is closed at market. The window is the same everywhere (fix plan
G2): 5 trading days, ending 21:00 UTC on the 5th trading day after the signal
(oanda_bridge.order_expiry_time) - when its order would have expired and when
the lab and the live grader stop counting. A trade is closed by the first run
from CLOSE_LEAD_MINUTES before that moment on:

  - the daily morning run is too early on day 5, so it does NOT close then;
  - a short run at 16:05 New York time (setup_close_task.ps1, task
    "TradingResearchBot-Close") = 20:05 UTC in summer / 21:05 UTC in winter
    closes it at the window end, while the market is still open;
  - if that run was missed (laptop off), the next run closes it, late.

Only trades linked to the bot's own orders in oanda_fills.csv are ever
closed; trades opened by hand are never touched. With "dry_run": true it only
prints what it would close.

Usage:
    python oanda_reconcile.py
"""

import csv
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

from oanda_bridge import (
    FILLS_COLUMNS, FILLS_LOG_PATH, REQUEST_TIMEOUT,
    load_config, load_credentials, order_expiry_time, resolve_base_url, trade_window_days,
)

CLOSE_REASONS = {
    "STOP_LOSS_ORDER": "stop",
    "TAKE_PROFIT_ORDER": "target",
    "TRAILING_STOP_LOSS_ORDER": "trailing stop",
    "MARKET_ORDER_TRADE_CLOSE": "time exit",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def parse_oanda_time(text):
    """'2026-08-18T15:19:46.651323741Z' -> aware UTC datetime (sub-seconds dropped)."""
    return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def local_stamp(dt):
    """Same 'YYYY-MM-DD_HH-MM-SS' local-time format as the placed_at column."""
    return dt.astimezone().strftime("%Y-%m-%d_%H-%M-%S")


def slippage(direction, predicted_entry, fill_price):
    """Positive = filled at a worse price than predicted, negative = better."""
    if direction == "BUY":
        return fill_price - predicted_entry
    return predicted_entry - fill_price


def note_event(row, what, stamp):
    """Remember WHEN the bot first saw a fill / a close or expiry (for the daily summary)."""
    row["fill_noticed" if what == "filled" else "end_noticed"] = stamp


def is_finished(row):
    state = row.get("order_state", "")
    return state == "EXPIRED" or state.startswith("CANCELLED") or row.get("trade_state") == "CLOSED"


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class OandaReader:
    """Thin wrapper so every call uses the same account, address and timeout."""

    def __init__(self, session, base_url, account_id):
        self.session = session
        self.base = f"{base_url}/v3/accounts/{account_id}"

    def get(self, path):
        resp = self.session.get(f"{self.base}{path}", timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        return resp.json()

    def close_trade(self, trade_id):
        """Closes the whole trade at market. Raises RuntimeError with OANDA's message if refused."""
        resp = self.session.put(f"{self.base}/trades/{trade_id}/close", json={"units": "ALL"},
                                timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            try:
                message = resp.json().get("errorMessage", resp.status_code)
            except ValueError:
                message = f"HTTP {resp.status_code}"
            raise RuntimeError(f"OANDA refused to close trade {trade_id}: {message}")
        return resp.json()


# ---------------------------------------------------------------------------
# Reconcile one row
# ---------------------------------------------------------------------------

def reconcile_row(row, oanda):
    """
    Updates `row` in place from OANDA. Returns a short list of what changed
    since the last check, e.g. ["filled"], ["filled", "closed"], ["expired"].
    """
    events = []
    order = oanda.get(f"/orders/{row['order_id']}")["order"]
    state = order["state"]

    if state == "CANCELLED":
        cancel = oanda.get(f"/transactions/{order['cancellingTransactionID']}")["transaction"]
        reason = cancel.get("reason", "")
        new_state = "EXPIRED" if reason == "TIME_IN_FORCE_EXPIRED" else f"CANCELLED: {reason}"
        if row.get("order_state") != new_state:
            events.append("expired" if new_state == "EXPIRED" else "cancelled")
        row["order_state"] = new_state
        return events

    if state != "FILLED":
        row["order_state"] = state            # PENDING (or TRIGGERED, briefly)
        return events

    if row.get("order_state") != "FILLED":
        events.append("filled")
    row["order_state"] = "FILLED"
    row["trade_id"] = order["tradeOpenedID"]

    trade = oanda.get(f"/trades/{order['tradeOpenedID']}")["trade"]
    fill_price = float(trade["price"])
    row["fill_time"] = local_stamp(parse_oanda_time(trade["openTime"]))
    row["fill_price"] = trade["price"]

    entry, stop = _float(row.get("entry_price")), _float(row.get("stop_loss"))
    if entry is not None:
        slip = slippage(row["direction"], entry, fill_price)
        row["slippage"] = f"{slip:.6g}"
        if stop is not None and entry != stop:
            row["slippage_r"] = f"{slip / abs(entry - stop):.4f}"

    row["trade_state"] = trade["state"]
    if trade["state"] == "CLOSED":
        if row.get("close_time", "") == "":
            events.append("closed")
        closing = oanda.get(f"/transactions/{trade['closingTransactionIDs'][-1]}")["transaction"]
        raw_reason = closing.get("reason", "")
        row["close_reason"] = CLOSE_REASONS.get(raw_reason, raw_reason)
        row["close_time"] = local_stamp(parse_oanda_time(trade["closeTime"]))
        row["close_price"] = trade.get("averageClosePrice", "")
        pl = float(trade.get("realizedPL", 0)) + float(trade.get("financing", 0))
        row["realized_pl"] = f"{pl:.2f}"
        risk = _float(row.get("risk_amount"))
        if risk:
            row["realized_r"] = f"{pl / risk:.3f}"
    return events


# ---------------------------------------------------------------------------
# File + run
# ---------------------------------------------------------------------------

def load_fills(path):
    if not os.path.isfile(path):
        return []
    with open(path, "r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_fills(rows, path):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FILLS_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)   # all-or-nothing: a crash mid-write never leaves a half-written log


def reconcile_all(rows, oanda, now=None):
    """
    Reconciles every PLACED, unfinished row. Returns (events, failures):
    events is a list of (row, what_happened) for printing; failures counts rows
    OANDA couldn't be asked about (they're retried next run).
    """
    now = now or datetime.now(timezone.utc)
    events, failures = [], 0
    for row in rows:
        if row.get("status") != "PLACED" or not row.get("order_id") or is_finished(row):
            continue
        try:
            for what in reconcile_row(row, oanda):
                events.append((row, what))
                note_event(row, what, local_stamp(now))
            row["last_checked"] = local_stamp(now)
        except (requests.RequestException, KeyError) as e:
            failures += 1
            print(f"  [FAILED] couldn't check order {row['order_id']} ({row.get('asset') or row.get('oanda_instrument')}): {e}")
    return events, failures


# ---------------------------------------------------------------------------
# Auto-close
# ---------------------------------------------------------------------------

# A run this close to the window end closes the trade (see the module docstring).
CLOSE_LEAD_MINUTES = 70


def window_end(signal_date_str, trading_days):
    """21:00 UTC on the Nth trading day after the signal - the one trade window's end."""
    return order_expiry_time(signal_date_str, trading_days)


def close_due_time(signal_date_str, trading_days):
    """From when a run closes the trade: CLOSE_LEAD_MINUTES before the window end."""
    return window_end(signal_date_str, trading_days) - timedelta(minutes=CLOSE_LEAD_MINUTES)


def close_overdue(rows, oanda, now, trading_days, dry_run):
    """
    Closes the bot's open trades whose window is (about to be) over. `now` is
    a timezone-aware datetime. Returns (events, failures) like reconcile_all.
    """
    events, failures = [], 0
    for row in rows:
        if row.get("status") != "PLACED" or row.get("trade_state") != "OPEN" or not row.get("trade_id"):
            continue
        end = window_end(row["source_row_timestamp"][:10], trading_days)
        if now < close_due_time(row["source_row_timestamp"][:10], trading_days):
            continue
        asset = row.get("oanda_instrument") or row.get("asset")
        if dry_run:
            print(f"  [dry-run] would close {asset} trade {row['trade_id']} "
                  f"(window ends {end:%a %Y-%m-%d %H:%M} UTC; signal {row['source_row_timestamp'][:10]})")
            continue
        try:
            oanda.close_trade(row["trade_id"])
            for what in reconcile_row(row, oanda):      # records close price, P/L, "time exit"
                events.append((row, what))
                note_event(row, what, local_stamp(datetime.now(timezone.utc)))
        except (RuntimeError, requests.RequestException, KeyError) as e:
            failures += 1
            print(f"  [FAILED] couldn't close {asset} trade {row['trade_id']}: {e} - will retry next run")
    return events, failures


def describe(row, what):
    asset = row.get("oanda_instrument", row.get("asset", "?"))
    if what == "filled":
        slip = row.get("slippage", "")
        return (f"  [filled] {asset} {row['direction']} @ {row['fill_price']} "
                f"(predicted {row['entry_price']}, slippage {slip or '?'})")
    if what == "closed":
        r = f", {row['realized_r']}R" if row.get("realized_r") else ""
        return (f"  [closed] {asset} by {row['close_reason']} @ {row['close_price']}: "
                f"{row['realized_pl']} P/L{r}")
    return f"  [{what}] {asset} order {row['order_id']} ({row.get('order_state')})"


def main():
    config = load_config()
    base_url = resolve_base_url(config)
    api_key, account_id = load_credentials()
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    oanda = OandaReader(session, base_url, account_id)

    dry_run = config.get("dry_run") is True
    hold_days = trade_window_days(config)

    rows = load_fills(FILLS_LOG_PATH)
    print("Checking what happened to the bot's OANDA orders...")
    events, failures = reconcile_all(rows, oanda)
    save_fills(rows, FILLS_LOG_PATH)
    for row, what in events:
        print(describe(row, what))

    print(f"Closing bot trades at the end of their {hold_days}-trading-day window (21:00 UTC)...")
    close_events, close_failures = close_overdue(rows, oanda, datetime.now(timezone.utc), hold_days, dry_run)
    save_fills(rows, FILLS_LOG_PATH)
    for row, what in close_events:
        print(describe(row, what))
    events += close_events
    failures += close_failures
    waiting = sum(r.get("order_state") == "PENDING" for r in rows)
    open_trades = sum(r.get("trade_state") == "OPEN" for r in rows)
    print(f"Done: {len(events)} change(s). Bot orders still waiting: {waiting}, bot trades open: {open_trades}.")
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, requests.RequestException) as e:
        print(f"ERROR: {e}")
        sys.exit(1)
