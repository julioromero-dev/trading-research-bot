"""
OANDA execution bridge — places practice-account orders matching today's
"Watch Long/Short Setup" rows from reports/tracker/trade_log.csv.

This is read-only with respect to the rest of the pipeline: it never imports
or calls bias_engine, entry_exit_engine, or generate_trade_idea. It only
reads trade_log.csv (the same file the dashboard reads) and writes its own
log at reports/tracker/oanda_fills.csv.

The 6 assets with an OANDA instrument are handled (EUR/USD, GBP/USD,
USD/JPY, gold, silver, oil). Each order is labelled with that asset's
validation tag from execution_config.json ("disqualified", "mixed",
"unknown") so results can later be split by how much the backtest
supports the asset.

Setup:
    Set OANDA_API_KEY and OANDA_ACCOUNT_ID as Windows environment variables.
    Settings (practice/live, dry run, asset tags) live in execution_config.json.

Usage:
    python oanda_bridge.py --dry-run                # preview today's orders, sends nothing
    python oanda_bridge.py --asset XAUUSD --dry-run  # preview a single asset
    python oanda_bridge.py                           # place today's orders (unless config dry_run is true)
    python oanda_bridge.py --date 2026-08-14          # a past day's rows (all stale, so nothing is sent)

Safety rules:
    - Refuses to run unless execution_config.json says "environment": "practice".
      Going live needs BOTH "environment": "live" AND "allow_live_trading": true.
    - At most one order per asset per day. Every order carries a tag like
      trb-20261006-XAUUSD, and before sending, both the local log and OANDA's
      own order history are checked for that tag. Dry runs and orders OANDA
      rejected don't count as placed.
    - Only rows logged while the market was open and less than
      "max_signal_age_minutes" old are traded.
    - One bet per instrument: at most one open trade or waiting order per
      instrument, and instruments in one "correlated_groups" entry (gold +
      silver) count as one. A new day's setup replaces the bot's older waiting
      order (cancel first, then send); an open trade blocks it.
    - BLOCKED / SKIPPED setups are written to oanda_fills.csv once per tag.

Exit code is 1 if anything failed, so run_daily.bat can log a FAILED line.
"""

import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

from pipeline.Assets import ASSETS
from pipeline.clean_data import market_was_closed
from pipeline.oanda_data import OANDA_INSTRUMENTS

_HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(_HERE, "execution_config.json")

ENDPOINTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live":     "https://api-fxtrade.oanda.com",
}

REQUEST_TIMEOUT = 30  # seconds — never hang the daily run on a stuck connection

TRADE_LOG_PATH = "reports/tracker/trade_log.csv"
FILLS_LOG_PATH = "reports/tracker/oanda_fills.csv"

FILLS_COLUMNS = [
    "placed_at", "client_tag", "source_row_timestamp", "asset", "oanda_instrument",
    "direction", "units", "risk_amount", "entry_price", "stop_loss", "take_profit",
    "setup_score", "setup_quality", "confidence", "validation_tag",
    "status", "reason", "order_id", "fill_price", "error_message",
    # Filled in later by oanda_reconcile.py from what OANDA reports:
    "order_state", "fill_time", "slippage", "slippage_r",
    "trade_id", "trade_state", "close_time", "close_price", "close_reason",
    "realized_pl", "realized_r",
    "fill_noticed", "end_noticed",   # when the bot first saw the fill / the close or expiry
    "last_checked",
]

# Statuses in oanda_fills.csv:
#   PLACED   — OANDA accepted the order (counts toward "one order per asset per day")
#   REJECTED — OANDA answered and said no (doesn't count; can be retried)
#   FAILED   — no clear answer, e.g. connection error (doesn't count locally,
#              but the OANDA-side tag check catches it if it actually went through)
#   DRY_RUN  — preview only, nothing sent (doesn't count)
#   SKIPPED  — not sent on purpose, e.g. position too small; see "reason" (doesn't count)
#   BLOCKED  — stopped by a risk limit (kill switch / caps); see "reason" (doesn't count)
COUNTS_AS_PLACED = {"PLACED"}

# trade_log.csv "asset" values (display_name from Assets.py) -> OANDA instrument.
# One list for the whole bot: pipeline/oanda_data.OANDA_INSTRUMENTS.
ASSET_TO_OANDA = OANDA_INSTRUMENTS

# Pending orders of these types are new positions waiting to open. Stop-loss /
# take-profit orders attached to an open trade are not — they close it.
ENTRY_ORDER_TYPES = {"LIMIT", "STOP", "MARKET_IF_TOUCHED", "MARKET"}

# Limit orders expire at the daily market close (5pm New York ~= 21:00 UTC)
# on the Nth trading day after the signal — the same window the backtest
# gives a setup to fill and resolve (5 trading days, pipeline/grading.walk_trade).
EXPIRY_HOUR_UTC = 21

# display_name -> Assets.py key (e.g. "XAU/USD (Gold)" -> "XAUUSD"), used in order tags
DISPLAY_TO_KEY = {a["display_name"]: key for key, a in ASSETS.items()}

# ---------------------------------------------------------------------------
# Config, safety guard, credentials
# ---------------------------------------------------------------------------

def load_config(path=CONFIG_PATH):
    if not os.path.isfile(path):
        raise RuntimeError(f"{path} not found - it holds the practice/live setting and must exist.")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _setting(config, key):
    """A required execution_config.json value — refuse to trade if it's missing."""
    if key not in config:
        raise RuntimeError(f"execution_config.json is missing \"{key}\" - add it before running.")
    return config[key]


def trade_window_days(config):
    """
    The one trade window (fix plan G2): orders expire, the auto-close closes,
    and the lab and the live grader stop counting after the same N trading
    days (ending 21:00 UTC). Refuses to run if the two settings disagree.
    """
    expiry = _setting(config, "order_expiry_trading_days")
    close = config.get("close_after_trading_days", expiry)
    if close != expiry:
        raise RuntimeError(
            f"execution_config.json: order_expiry_trading_days ({expiry}) and close_after_trading_days "
            f"({close}) must be the same - one trade window everywhere.")
    return expiry


def resolve_base_url(config):
    """
    Live-money guard. Returns the API address to use, or raises.

    practice                                  -> practice endpoint
    live + allow_live_trading: true           -> live endpoint, with a loud warning
    anything else (live without the flag,
    a typo, missing value)                    -> refuse to run
    """
    environment = config.get("environment")

    if environment == "practice":
        return ENDPOINTS["practice"]

    if environment == "live" and config.get("allow_live_trading") is True:
        print("!" * 70)
        print("!!  WARNING: LIVE TRADING IS ON - ORDERS WILL USE REAL MONEY.       !!")
        print("!!  To go back to the demo account, set \"environment\": \"practice\"   !!")
        print("!!  in execution_config.json.                                       !!")
        print("!" * 70)
        return ENDPOINTS["live"]

    raise RuntimeError(
        f"Refusing to run: execution_config.json has environment={environment!r}, "
        f"allow_live_trading={config.get('allow_live_trading')!r}. "
        "Use \"environment\": \"practice\" for the demo account. Going live requires "
        "BOTH \"environment\": \"live\" AND \"allow_live_trading\": true."
    )


def load_credentials():
    """
    Reads OANDA_API_KEY / OANDA_ACCOUNT_ID from environment variables only.
    Needed even for dry runs: sizing uses the live balance and exchange rates.
    """
    api_key = os.environ.get("OANDA_API_KEY")
    account_id = os.environ.get("OANDA_ACCOUNT_ID")
    if api_key and account_id:
        return api_key, account_id
    raise RuntimeError(
        "OANDA credentials not found. Set the OANDA_API_KEY and OANDA_ACCOUNT_ID "
        "environment variables (Windows: Settings > System > About > Advanced system "
        "settings > Environment Variables), then open a new terminal."
    )


# ---------------------------------------------------------------------------
# Reading setups
# ---------------------------------------------------------------------------

def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def make_client_tag(date_str, asset_name):
    """'2026-10-06', 'XAU/USD (Gold)' -> 'trb-20261006-XAUUSD'"""
    key = DISPLAY_TO_KEY.get(asset_name, asset_name.replace("/", "").replace(" ", ""))
    return f"trb-{date_str.replace('-', '')}-{key}"


def order_expiry_time(signal_date_str, trading_days):
    """
    '2026-10-05' (a Monday), 5 -> 2026-10-12 21:00 UTC (the following Monday).
    Counts weekdays only; market holidays are not skipped.
    """
    day = datetime.strptime(signal_date_str, "%Y-%m-%d")
    added = 0
    while added < trading_days:
        day += timedelta(days=1)
        if day.weekday() < 5:
            added += 1
    return day.replace(hour=EXPIRY_HOUR_UTC, tzinfo=timezone.utc)


def _prices_make_sense(direction, entry, stop, target):
    if direction == "BUY":
        return stop < entry < target
    return target < entry < stop


def row_freshness_problem(row, now, max_age_minutes):
    """
    "" if the row may be traded, else why not. A row is only traded when it was
    logged while its market was open (same session rules as the clean view,
    pipeline/clean_data.py) and is less than max_age_minutes old at `now`
    (this computer's local time, like the row timestamps).

    Added 2026-11-15 (fix plan F2, project map H5): the bridge used to trade
    any first row of the day, e.g. a 00:19 row at 10:22, or Friday-night and
    Saturday rows logged with a closed market.
    """
    if market_was_closed(row):
        return f"row logged {row['timestamp']} while the market was closed"
    try:
        logged = datetime.strptime(row["timestamp"], "%Y-%m-%d_%H-%M")
    except (KeyError, ValueError):
        return f"row has an unreadable timestamp {row.get('timestamp')!r}"
    age_minutes = (now - logged).total_seconds() / 60
    if age_minutes >= max_age_minutes:
        return (f"row logged {row['timestamp']} is {age_minutes:.0f} min old "
                f"(limit {max_age_minutes} min)")
    return ""


def read_days_setups(date_str, asset_filter=None, trade_log_path=TRADE_LOG_PATH, not_setups=None,
                     now=None, max_age_minutes=None):
    """
    Returns the setups to consider for `date_str` (YYYY-MM-DD): the FIRST
    trade_log.csv row of that day for each OANDA-covered asset, kept only if
    it's a Watch Long/Short Setup with entry/stop/target that make sense for
    its direction, logged while the market was open and less than
    `max_age_minutes` old at `now` (default: this computer's clock). Anything
    dropped is printed with the reason (and added to `not_setups` as
    (instrument, reason) when a list is given).
    """
    not_setups = [] if not_setups is None else not_setups
    now = now or datetime.now()
    if not os.path.isfile(trade_log_path):
        raise RuntimeError(f"{trade_log_path} not found - has main.py been run yet?")

    first_rows = {}
    with open(trade_log_path, "r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if not row.get("timestamp", "").startswith(date_str):
                continue
            asset = row.get("asset", "")
            if asset not in ASSET_TO_OANDA:
                continue
            if asset_filter and asset_filter != asset:
                continue
            first_rows.setdefault(asset, row)

    setups = []
    for asset, row in first_rows.items():
        decision = row.get("decision_status", "")
        if decision.startswith("Watch Long Setup"):
            direction = "BUY"
        elif decision.startswith("Watch Short Setup"):
            direction = "SELL"
        else:
            print(f"  [skip] {asset} - decision is {decision or 'blank'!r}, not a setup")
            not_setups.append((ASSET_TO_OANDA[asset], f"no setup ({decision.split('(')[0].strip() or 'blank'})"))
            continue
        try:
            entry = float(row["entry_price"])
            stop = float(row["stop_loss"])
            target = float(row["take_profit"])
        except (KeyError, ValueError):
            print(f"  [skip] {asset} - missing entry/stop/target")
            not_setups.append((ASSET_TO_OANDA[asset], "missing entry/stop/target"))
            continue
        if not _prices_make_sense(direction, entry, stop, target):
            print(f"  [skip] {asset} - {direction} with entry {entry}, stop {stop}, "
                  f"target {target} is not a valid order shape")
            not_setups.append((ASSET_TO_OANDA[asset], "prices on the wrong side of entry"))
            continue
        if max_age_minutes is not None:
            problem = row_freshness_problem(row, now, max_age_minutes)
            if problem:
                print(f"  [skip] {asset} - {problem}")
                not_setups.append((ASSET_TO_OANDA[asset], "stale or closed-market row"))
                continue
        setups.append({
            "row": row, "asset": asset, "direction": direction,
            "entry": entry, "stop": stop, "target": target,
        })
    return setups


# ---------------------------------------------------------------------------
# Duplicate guard
# ---------------------------------------------------------------------------

def local_placed_tags(fills_log_path=FILLS_LOG_PATH):
    """Tags our own log says OANDA accepted. Dry runs / rejections / failures don't count."""
    if not os.path.isfile(fills_log_path):
        return set()
    with open(fills_log_path, "r", newline="", encoding="utf-8") as f:
        return {
            row["client_tag"] for row in csv.DictReader(f)
            if row.get("client_tag") and row.get("status") in COUNTS_AS_PLACED
        }


def oanda_order_tags(session, base_url, account_id):
    """
    Tags on every recent order OANDA has for this account, in any state
    (pending, filled, cancelled). This catches orders that went through even
    if our local log missed them (e.g. a crash right after sending).
    """
    resp = session.get(
        f"{base_url}/v3/accounts/{account_id}/orders",
        params={"state": "ALL", "count": 500},
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return {
        o["clientExtensions"]["id"]
        for o in resp.json().get("orders", [])
        if o.get("clientExtensions", {}).get("id")
    }


# ---------------------------------------------------------------------------
# Position sizing
# ---------------------------------------------------------------------------

def calculate_units(balance, risk_pct, entry, stop, loss_rate, units_precision, min_units, max_units):
    """
    How many units to trade so that hitting the stop loses about risk_pct% of
    the balance:

        risk amount   = balance x risk_pct / 100      (in the account currency, CAD)
        loss per unit = |entry - stop| x loss_rate    (loss_rate converts the
                                                       instrument's price currency
                                                       to CAD)
        units         = risk amount / loss per unit

    Rounded DOWN to the step size OANDA allows (so the real risk is never more
    than planned) and capped at OANDA's maximum order size.

    Returns (units, risk_amount, reason). units is 0 when the trade can't be
    sized, and reason says why.
    """
    risk_amount = balance * risk_pct / 100
    loss_per_unit = abs(entry - stop) * loss_rate
    if loss_per_unit <= 0:
        return 0, risk_amount, "entry and stop are the same price"

    raw_units = risk_amount / loss_per_unit
    step = 10 ** units_precision
    units = math.floor(raw_units * step + 1e-9) / step
    units = min(units, max_units)
    if units < min_units:
        return 0, risk_amount, (f"position too small: {raw_units:.4f} units to risk "
                                f"{risk_amount:.2f}, OANDA minimum is {min_units:g}")
    if units_precision == 0:
        units = int(units)
    return units, risk_amount, ""


def get_account_summary(session, base_url, account_id):
    resp = session.get(f"{base_url}/v3/accounts/{account_id}/summary", timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    account = resp.json()["account"]
    return {"balance": float(account["balance"]), "currency": account["currency"],
            "unrealized_pl": float(account.get("unrealizedPL", 0)),
            "position_value": float(account.get("positionValue", 0))}


def get_loss_rate(session, base_url, account_id, instrument, account_currency, cache):
    """
    Rate that turns a loss in the instrument's price currency (USD for XAU_USD,
    JPY for USD_JPY) into the account currency (CAD), using OANDA's own
    "accountLoss" conversion — the slightly worse side, so sizing errs small.
    """
    quote = instrument.split("_")[1]
    if quote == account_currency:
        return 1.0
    if quote not in cache:
        resp = session.get(
            f"{base_url}/v3/accounts/{account_id}/pricing",
            params={"instruments": instrument, "includeHomeConversions": "true"},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        for conv in resp.json().get("homeConversions", []):
            cache[conv["currency"]] = float(conv["accountLoss"])
    if quote not in cache:
        raise RuntimeError(f"OANDA gave no {quote}->{account_currency} conversion rate for {instrument}")
    return cache[quote]


# ---------------------------------------------------------------------------
# Kill switch
# ---------------------------------------------------------------------------

def get_book(session, base_url, account_id):
    """
    What the account holds right now: (trade_instruments, pending_orders).
    trade_instruments has one entry per open trade. pending_orders has one
    dict per pending ENTRY order (id, instrument, units, price, tag), where
    tag is the clientExtensions id - "trb-YYYYMMDD-ASSET" for the bot's own.
    """
    trades = session.get(f"{base_url}/v3/accounts/{account_id}/openTrades", timeout=REQUEST_TIMEOUT)
    trades.raise_for_status()
    orders = session.get(f"{base_url}/v3/accounts/{account_id}/orders",
                         params={"state": "PENDING", "count": 500}, timeout=REQUEST_TIMEOUT)
    orders.raise_for_status()
    trade_instruments = [t["instrument"] for t in trades.json().get("trades", [])]
    pending = [
        {"id": str(o.get("id", "")), "instrument": o["instrument"], "units": o.get("units"),
         "price": o.get("price"), "tag": o.get("clientExtensions", {}).get("id", "")}
        for o in orders.json().get("orders", []) if o.get("type") in ENTRY_ORDER_TYPES
    ]
    return trade_instruments, pending


def get_positions_in_use(session, base_url, account_id):
    """
    Instruments of every open trade plus every pending entry order (a limit
    order waiting to fill will become a position, so it uses up a slot too).
    One list entry per trade/order.
    """
    trade_instruments, pending = get_book(session, base_url, account_id)
    return trade_instruments + [o["instrument"] for o in pending]


# ---------------------------------------------------------------------------
# One bet per instrument (fix plan F2, project map H6)
# ---------------------------------------------------------------------------
#
# At most ONE open trade or waiting order per instrument, and instruments in
# the same "correlated_groups" entry of execution_config.json (gold + silver)
# count as one instrument. When a new day brings a setup and the bot's own
# order from an EARLIER day is still waiting, the old order is cancelled and
# the new one sent ("newest signal wins"). An open trade, a waiting order the
# bot didn't place, or a bot order from the same day blocks the new setup.

BOT_TAG_PREFIX = "trb-"


def instrument_group(instrument, groups):
    """The set of instruments that count as the same bet as `instrument`."""
    for group in groups:
        if instrument in group:
            return set(group)
    return {instrument}


def tag_day(tag):
    """'trb-20261110-XAUUSD' -> '20261110'; '' for tags the bot didn't make."""
    parts = (tag or "").split("-")
    if not tag or not tag.startswith(BOT_TAG_PREFIX) or len(parts) < 3 or not parts[1].isdigit():
        return ""
    return parts[1]


def one_bet_check(instrument, groups, trade_instruments, pending_orders, date_str):
    """
    Returns (block_reason, orders_to_replace) for a new setup on `instrument`
    dated `date_str`. block_reason is "" when it may go ahead; orders_to_replace
    are the bot's older waiting orders on the same bet, to cancel first.
    """
    group = instrument_group(instrument, groups)
    same_bet = (f" ({' and '.join(sorted(group))} count as one bet)" if len(group) > 1 else "")
    held = [i for i in trade_instruments if i in group]
    if held:
        return f"one bet per instrument: a {held[0]} trade is already open{same_bet}", []
    waiting = [o for o in pending_orders if o["instrument"] in group]
    today = date_str.replace("-", "")
    for o in waiting:
        day = tag_day(o["tag"])
        if not day:
            return (f"one bet per instrument: order {o['id']} on {o['instrument']} "
                    f"was not placed by the bot{same_bet}"), []
        if day >= today:
            return (f"one bet per instrument: {o['instrument']} already has order {o['id'] or o['tag']} "
                    f"from {day}{same_bet}"), []
    return "", waiting


def cancel_order(session, base_url, account_id, order_id):
    """Cancels one pending order. Returns "" on success, else the error."""
    try:
        resp = session.put(f"{base_url}/v3/accounts/{account_id}/orders/{order_id}/cancel",
                           timeout=REQUEST_TIMEOUT)
    except requests.RequestException as e:
        return f"connection error: {e}"
    if resp.status_code == 200:
        return ""
    try:
        body = resp.json()
    except ValueError:
        body = {}
    return str(body.get("errorMessage", f"HTTP {resp.status_code}"))


def notional(units, price, rate):
    """Value of a position in the account currency: |units| x price x (price currency -> CAD)."""
    return abs(units) * price * rate


def get_total_exposure(session, base_url, account_id, account, rates):
    """
    Combined notional (account currency) of all open trades plus all pending
    entry orders. Open trades come from OANDA's own positionValue; pending
    orders are valued at their limit price, converted with the same CAD rate
    used for sizing.

    Added 2026-10-07 (audit section 8): tight stops make positions large —
    two EUR/GBP orders that each risked 0.5% together controlled ~8.3x the
    balance — so total size is capped separately from risk.
    """
    orders = session.get(f"{base_url}/v3/accounts/{account_id}/orders",
                         params={"state": "PENDING", "count": 500}, timeout=REQUEST_TIMEOUT)
    orders.raise_for_status()
    total = account["position_value"]
    for o in orders.json().get("orders", []):
        if o.get("type") not in ENTRY_ORDER_TYPES or not o.get("price"):
            continue
        rate = get_loss_rate(session, base_url, account_id, o["instrument"], account["currency"], rates)
        total += notional(float(o["units"]), float(o["price"]), rate)
    return total


def start_of_today_utc():
    """Midnight on this computer's clock, as a UTC time."""
    local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(timezone.utc)


def get_realized_pl_since(session, base_url, account_id, since_utc):
    """Profit/loss (account currency) of every trade closed since `since_utc`, financing included."""
    resp = session.get(f"{base_url}/v3/accounts/{account_id}/trades",
                       params={"state": "CLOSED", "count": 500}, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    total = 0.0
    for t in resp.json().get("trades", []):
        closed_at = datetime.strptime(t["closeTime"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        if closed_at >= since_utc:
            total += float(t.get("realizedPL", 0)) + float(t.get("financing", 0))
    return total


def daily_loss_block_reason(balance, realized_today, max_daily_loss_pct):
    """
    "" if trading may continue, else why not. The limit is measured against
    the balance at the start of the day (current balance minus today's
    realized P/L), so it doesn't shrink as losses pile up.
    """
    start_balance = balance - realized_today
    limit = start_balance * max_daily_loss_pct / 100
    if realized_today < 0 and -realized_today >= limit:
        return (f"daily loss limit hit: lost {-realized_today:,.2f} today, "
                f"limit is {max_daily_loss_pct}% = {limit:,.2f}")
    return ""


# ---------------------------------------------------------------------------
# Logging + OANDA calls
# ---------------------------------------------------------------------------

def _migrate_fills_header(fills_log_path):
    """Rewrites an older oanda_fills.csv with the current columns (old rows keep their values)."""
    with open(fills_log_path, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if list(reader.fieldnames or []) == FILLS_COLUMNS:
            return
        rows = list(reader)
    with open(fills_log_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FILLS_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def log_fill(record, fills_log_path=FILLS_LOG_PATH):
    os.makedirs(os.path.dirname(fills_log_path), exist_ok=True)
    file_exists = os.path.isfile(fills_log_path)
    if file_exists:
        _migrate_fills_header(fills_log_path)
    with open(fills_log_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FILLS_COLUMNS)
        if not file_exists:
            writer.writeheader()
        writer.writerow({col: record.get(col, "") for col in FILLS_COLUMNS})


def get_instrument_specs(session, base_url, account_id):
    """
    Returns {instrument_name: specs} for every instrument this account can
    trade: price decimals, unit step size, and min/max order size.
    """
    resp = session.get(f"{base_url}/v3/accounts/{account_id}/instruments", timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return {
        i["name"]: {
            "precision": i["displayPrecision"],
            "units_precision": i.get("tradeUnitsPrecision", 0),
            "min_units": float(i.get("minimumTradeSize", 1)),
            "max_units": float(i.get("maximumOrderUnits", 1e12)),
        }
        for i in resp.json().get("instruments", [])
    }


def build_order_payload(instrument, direction, entry_price, stop_loss, take_profit,
                        precision, units, units_precision, client_tag, comment, expires_at):
    signed_units = f"{units if direction == 'BUY' else -units:.{units_precision}f}"
    gtd_time = expires_at.strftime("%Y-%m-%dT%H:%M:%S.000000000Z")
    return {
        "order": {
            "type": "LIMIT",
            "instrument": instrument,
            "units": signed_units,
            "price": f"{entry_price:.{precision}f}",
            "timeInForce": "GTD",
            "gtdTime": gtd_time,
            "positionFill": "DEFAULT",
            "stopLossOnFill": {"price": f"{stop_loss:.{precision}f}"},
            "takeProfitOnFill": {"price": f"{take_profit:.{precision}f}"},
            "clientExtensions": {"id": client_tag, "tag": "TradingResearchBot", "comment": comment},
        }
    }


def place_order(session, base_url, account_id, payload):
    resp = session.post(f"{base_url}/v3/accounts/{account_id}/orders", json=payload, timeout=REQUEST_TIMEOUT)
    try:
        body = resp.json()
    except ValueError:
        body = {"errorMessage": f"HTTP {resp.status_code}, non-JSON response"}
    if resp.status_code != 201:
        return {"ok": False, "error_message": str(body.get("errorMessage", body))}

    order_id = body.get("orderCreateTransaction", {}).get("id", "")
    fill_price = body.get("orderFillTransaction", {}).get("price", "")
    if "orderCancelTransaction" in body:
        reason = body["orderCancelTransaction"].get("reason", "cancelled")
        return {"ok": False, "error_message": f"OANDA cancelled the order immediately: {reason}"}
    return {"ok": True, "order_id": order_id, "fill_price": fill_price}


def base_record(setup, instrument, client_tag, validation_tag):
    """The oanda_fills.csv fields every row has, whether the order is sent or not."""
    row = setup["row"]
    return {
        "placed_at": datetime.now().strftime("%Y-%m-%d_%H-%M-%S"),
        "client_tag": client_tag,
        "source_row_timestamp": row["timestamp"],
        "asset": setup["asset"],
        "oanda_instrument": instrument,
        "direction": setup["direction"],
        "entry_price": setup["entry"],
        "stop_loss": setup["stop"],
        "take_profit": setup["target"],
        "setup_score": row.get("setup_score", ""),
        "setup_quality": row.get("setup_quality", ""),
        "confidence": row.get("confidence", ""),
        "validation_tag": validation_tag,
    }


# Not-sent-on-purpose statuses are logged once per tag (the tag holds the day):
# every retry run used to add another identical row (project map L1).
LOG_ONCE_STATUSES = {"BLOCKED", "SKIPPED"}


def already_logged(client_tag, status, fills_log_path=FILLS_LOG_PATH):
    """True if oanda_fills.csv already has a row with this tag and status."""
    if not os.path.isfile(fills_log_path):
        return False
    with open(fills_log_path, "r", newline="", encoding="utf-8") as f:
        return any(r.get("client_tag") == client_tag and r.get("status") == status
                   for r in csv.DictReader(f))


def log_not_sent(setup, instrument, client_tag, validation_tag, status, reason, fills_log_path):
    print(f"  [{status.lower()}] {setup['asset']} - {reason}")
    if status in LOG_ONCE_STATUSES and already_logged(client_tag, status, fills_log_path):
        print(f"      (already in the log as {status} for {client_tag}; not logged again)")
        return
    record = base_record(setup, instrument, client_tag, validation_tag)
    record["status"] = status
    record["reason"] = reason
    log_fill(record, fills_log_path)


def process_setup(setup, instrument, spec, units, risk_amount, account_currency,
                  client_tag, validation_tag, expires_at,
                  session, base_url, account_id, dry_run, fills_log_path=FILLS_LOG_PATH, note=""):
    """
    Sends (or previews) one order. Returns True if it went OK, False if it failed.
    `note` goes in the row's reason column, e.g. which older order it replaced.
    """
    direction = setup["direction"]
    record = base_record(setup, instrument, client_tag, validation_tag)
    record["units"] = units if direction == "BUY" else -units
    record["risk_amount"] = round(risk_amount, 2)
    record["reason"] = note
    label = (f"{direction} {units} {instrument} @ {setup['entry']} "
             f"(SL {setup['stop']} / TP {setup['target']}, risking {risk_amount:.2f} {account_currency}) "
             f"[{client_tag}, {validation_tag}, "
             f"score {record['setup_score']}, {record['confidence']} confidence, "
             f"expires {expires_at:%a %Y-%m-%d %H:%M} UTC]")

    if dry_run:
        print(f"  [dry-run] would send: {label}")
        record["status"] = "DRY_RUN"
        log_fill(record, fills_log_path)
        return True

    comment = f"{validation_tag}; score {record['setup_score']}; {record['confidence']}"
    payload = build_order_payload(instrument, direction, setup["entry"], setup["stop"],
                                  setup["target"], spec["precision"], units, spec["units_precision"],
                                  client_tag, comment, expires_at)
    try:
        result = place_order(session, base_url, account_id, payload)
    except requests.RequestException as e:
        record["status"] = "FAILED"
        record["error_message"] = f"connection error: {e}"
        log_fill(record, fills_log_path)
        print(f"  [FAILED] {setup['asset']} - connection error: {e}")
        return False

    if result["ok"]:
        record["status"] = "PLACED"
        record["order_id"] = result["order_id"]
        record["fill_price"] = result["fill_price"]
        print(f"  [placed] {label} -> order {result['order_id']} "
              f"({'filled @ ' + result['fill_price'] if result['fill_price'] else 'pending'})")
        ok = True
    else:
        record["status"] = "REJECTED"
        record["error_message"] = result["error_message"]
        print(f"  [REJECTED] {setup['asset']} - {result['error_message']}")
        ok = False

    log_fill(record, fills_log_path)
    return ok


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------

def run_bridge(date_str, config, session, credentials, dry_run, asset_filter=None,
               trade_log_path=TRADE_LOG_PATH, fills_log_path=FILLS_LOG_PATH, not_setups=None,
               now=None):
    """
    Processes one day's setups. `credentials` is (api_key, account_id).
    Returns the number of failures. Setups dropped before any order logic
    (Wait, stale row, already placed, ...) are added to `not_setups` for the
    daily summary. `now` (local time) decides how old a row is; default: the clock.
    """
    base_url = resolve_base_url(config)
    api_key, account_id = credentials
    asset_tags = config.get("asset_tags", {})
    expiry_days = trade_window_days(config)
    risk_pct = _setting(config, "risk_pct_per_trade")
    max_open = _setting(config, "max_open_positions")
    max_daily_loss_pct = _setting(config, "max_daily_loss_pct")
    # These all tend to move together with the US dollar, so several at once is
    # really one bigger bet on the dollar — capped separately.
    usd_driven = set(_setting(config, "usd_driven_instruments"))
    max_usd_driven = _setting(config, "max_usd_driven_positions")
    max_exposure_x = _setting(config, "max_total_exposure_x_balance")
    max_age_minutes = _setting(config, "max_signal_age_minutes")
    groups = _setting(config, "correlated_groups")

    session.headers.update({"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    print("Checking which instruments this OANDA account can trade...")
    specs = get_instrument_specs(session, base_url, account_id)
    oanda_tags = oanda_order_tags(session, base_url, account_id)

    not_setups = [] if not_setups is None else not_setups
    setups = read_days_setups(date_str, asset_filter=asset_filter, trade_log_path=trade_log_path,
                              not_setups=not_setups, now=now, max_age_minutes=max_age_minutes)
    if not setups:
        print(f"No valid Watch Long/Short setups for {date_str} among the OANDA assets.")
        return 0

    account = get_account_summary(session, base_url, account_id)
    print(f"Account balance: {account['balance']:,.2f} {account['currency']}; "
          f"risking {risk_pct}% per trade.")
    rates = {}

    trade_instruments, pending_orders = get_book(session, base_url, account_id)
    in_use = trade_instruments + [o["instrument"] for o in pending_orders]
    realized_today = get_realized_pl_since(session, base_url, account_id, start_of_today_utc())
    kill_reason = daily_loss_block_reason(account["balance"], realized_today, max_daily_loss_pct)
    exposure = get_total_exposure(session, base_url, account_id, account, rates)
    exposure_limit = max_exposure_x * account["balance"]
    print(f"Positions in use (open trades + waiting orders): {len(in_use)} of {max_open} allowed, "
          f"{sum(i in usd_driven for i in in_use)} of {max_usd_driven} USD-driven. "
          f"Closed P/L today: {realized_today:,.2f} {account['currency']}.")
    print(f"Total exposure (open + waiting): {exposure:,.0f} {account['currency']} = "
          f"{exposure / account['balance']:.1f}x balance (limit {max_exposure_x}x).")
    if kill_reason:
        print(f"KILL SWITCH: {kill_reason} - no new orders today.")

    # Best setups first, so they get the slots when a limit is close.
    setups.sort(key=lambda st: _as_float(st["row"].get("setup_score")), reverse=True)

    local_tags = local_placed_tags(fills_log_path)
    print(f"Found {len(setups)} setup(s) for {date_str}.")
    failures = 0
    for setup in setups:
        asset = setup["asset"]
        instrument = ASSET_TO_OANDA[asset]
        if instrument not in specs:
            print(f"  [skip] {asset} ({instrument}) - not offered on this OANDA account")
            not_setups.append((instrument, "not offered on this account"))
            continue
        client_tag = make_client_tag(date_str, asset)
        if client_tag in local_tags:
            print(f"  [skip] {asset} - already placed today ({client_tag}, found in local log)")
            not_setups.append((instrument, "already placed earlier today"))
            continue
        if client_tag in oanda_tags:
            print(f"  [skip] {asset} - already placed today ({client_tag}, found on OANDA)")
            not_setups.append((instrument, "already placed earlier today"))
            continue
        validation_tag = asset_tags.get(instrument, "untagged")
        spec = specs[instrument]

        if kill_reason:
            log_not_sent(setup, instrument, client_tag, validation_tag, "BLOCKED", kill_reason, fills_log_path)
            continue

        # One bet per instrument / correlated group. Older bot orders on the same
        # bet will be replaced, so the limits below are checked as if they were
        # already gone (the new order takes their slot rather than adding one).
        block, to_replace = one_bet_check(instrument, groups, trade_instruments, pending_orders, date_str)
        if block:
            log_not_sent(setup, instrument, client_tag, validation_tag, "BLOCKED", block, fills_log_path)
            continue
        in_use_after = list(in_use)
        for o in to_replace:
            in_use_after.remove(o["instrument"])

        if len(in_use_after) >= max_open:
            log_not_sent(setup, instrument, client_tag, validation_tag, "BLOCKED",
                         f"max open positions reached ({len(in_use_after)} of {max_open})", fills_log_path)
            continue
        usd_in_use = [i for i in in_use_after if i in usd_driven]
        if instrument in usd_driven and len(usd_in_use) >= max_usd_driven:
            log_not_sent(setup, instrument, client_tag, validation_tag, "BLOCKED",
                         f"USD-driven cap reached ({len(usd_in_use)} of {max_usd_driven}: "
                         f"{', '.join(usd_in_use)})", fills_log_path)
            continue

        try:
            loss_rate = get_loss_rate(session, base_url, account_id, instrument, account["currency"], rates)
            replaced_value = {
                id(o): notional(float(o["units"]), float(o["price"]),
                                get_loss_rate(session, base_url, account_id, o["instrument"],
                                              account["currency"], rates)) if o.get("price") else 0.0
                for o in to_replace
            }
            replaced_notional = sum(replaced_value.values())
        except (RuntimeError, requests.RequestException) as e:
            log_not_sent(setup, instrument, client_tag, validation_tag, "FAILED",
                         f"could not get exchange rate for sizing: {e}", fills_log_path)
            failures += 1
            continue
        units, risk_amount, reason = calculate_units(
            account["balance"], risk_pct, setup["entry"], setup["stop"], loss_rate,
            spec["units_precision"], spec["min_units"], spec["max_units"],
        )
        if not units:
            log_not_sent(setup, instrument, client_tag, validation_tag, "SKIPPED", reason, fills_log_path)
            continue

        order_notional = notional(units, setup["entry"], loss_rate)
        exposure_after = exposure - replaced_notional
        if exposure_after + order_notional > exposure_limit:
            log_not_sent(setup, instrument, client_tag, validation_tag, "BLOCKED",
                         f"total exposure cap: this order is {order_notional / account['balance']:.1f}x balance; "
                         f"open + waiting would be {(exposure_after + order_notional) / account['balance']:.1f}x "
                         f"(limit {max_exposure_x}x)", fills_log_path)
            continue

        # Cancel the older order(s) FIRST. If a cancel fails (e.g. it just
        # filled), send nothing: never end up with two bets on one instrument.
        note = ""
        if to_replace:
            replaced = ", ".join(f"{o['id']} ({o['tag']}, {o['instrument']})" for o in to_replace)
            note = f"replaces older order {replaced}"
            cancel_failed = None
            for o in to_replace:
                if dry_run:
                    print(f"  [dry-run] would cancel order {o['id']} ({o['tag']}, {o['instrument']}) "
                          f"- replaced by today's {asset} setup")
                else:
                    error = cancel_order(session, base_url, account_id, o["id"])
                    if error:
                        cancel_failed = (o, error)
                        break
                    print(f"  [cancelled] order {o['id']} ({o['tag']}, {o['instrument']}) "
                          f"- replaced by today's {asset} setup")
                # gone (or, in a dry run, treated as gone for the rest of the preview)
                pending_orders.remove(o)
                in_use.remove(o["instrument"])
                exposure -= replaced_value[id(o)]
            if cancel_failed:
                o, error = cancel_failed
                log_not_sent(setup, instrument, client_tag, validation_tag, "FAILED",
                             f"could not cancel older order {o['id']} ({o['tag']}): {error} "
                             f"- new order not sent", fills_log_path)
                failures += 1
                continue

        expires_at = order_expiry_time(setup["row"]["timestamp"][:10], expiry_days)
        ok = process_setup(setup, instrument, spec, units, risk_amount, account["currency"],
                           client_tag, validation_tag, expires_at,
                           session, base_url, account_id, dry_run, fills_log_path, note=note)
        if ok:
            # counts toward the limits for the rest of this run (dry runs too)
            in_use.append(instrument)
            exposure += order_notional
            pending_orders.append({"id": "", "instrument": instrument, "units": units,
                                   "price": setup["entry"], "tag": client_tag})
        else:
            failures += 1
    return failures


# ---------------------------------------------------------------------------
# Daily summary
# ---------------------------------------------------------------------------

def _short_reason(reason):
    """'USD-driven cap reached (2 of 2: ...)' -> 'USD-driven cap reached'"""
    return re.split(r"[:(]", reason, maxsplit=1)[0].strip()


def _grouped(pairs):
    """[(instrument, reason), ...] -> ['reason: A, B', ...] in first-seen order."""
    groups = {}
    for instrument, reason in pairs:
        groups.setdefault(reason, []).append(instrument)
    return [f"{reason}: {', '.join(instruments)}" for reason, instruments in groups.items()]


def _money(value, currency):
    return f"{value:+,.2f} {currency}"


def daily_summary_lines(rows, today, account, slots_in_use, max_open, not_setups):
    """
    Plain-English summary of the bot's day from oanda_fills.csv rows.
    `today` is 'YYYY-MM-DD' (local). Fills/closes count on the day the bot
    NOTICED them (the morning reconcile), so nothing that happened after
    yesterday's run is missed.
    """
    cur = account["currency"]
    placed_today = [r for r in rows if r.get("placed_at", "").startswith(today)]
    sent = [r for r in placed_today if r.get("status") == "PLACED"]
    previewed = [r for r in placed_today if r.get("status") == "DRY_RUN"]
    problems = [r for r in placed_today if r.get("status") in ("REJECTED", "FAILED")]
    not_sent = list(not_setups) + [
        (r["oanda_instrument"], f"{r['status'].lower()} - {_short_reason(r.get('reason', ''))}")
        for r in placed_today if r.get("status") in ("BLOCKED", "SKIPPED")
    ]
    filled = [r for r in rows if r.get("fill_noticed", "").startswith(today)]
    ended = [r for r in rows if r.get("end_noticed", "").startswith(today)]
    closed = [r for r in ended if r.get("trade_state") == "CLOSED"]
    expired = [r for r in ended if r.get("trade_state") != "CLOSED"]
    closed_pl = sum(float(r.get("realized_pl") or 0) for r in closed)
    waiting = sum(r.get("status") == "PLACED" and r.get("order_state") in ("", "PENDING") for r in rows)
    open_trades = sum(r.get("status") == "PLACED" and r.get("trade_state") == "OPEN" for r in rows)

    lines = [f"======== Daily summary {today} ========"]
    lines.append(f"Orders sent today: {len(sent)}" +
                 (f" ({', '.join(r['oanda_instrument'] + ' ' + r['direction'] for r in sent)})" if sent else ""))
    if previewed:
        lines.append(f"Previewed only (dry run): {len(previewed)} "
                     f"({', '.join(r['oanda_instrument'] for r in previewed)})")
    if problems:
        lines.append(f"Rejected / failed: {len(problems)} " +
                     "; ".join(f"{r['oanda_instrument']}: {r.get('error_message') or r.get('reason')}"
                               for r in problems))
    lines.append(f"Not sent: {len(not_sent)}")
    lines += [f"    {g}" for g in _grouped(not_sent)]
    lines.append(f"Filled since last run: {len(filled)}")
    for r in filled:
        slip = f", slippage {r['slippage']} ({float(r['slippage_r']):+.3f}R)" if r.get("slippage_r") else ""
        lines.append(f"    {r['oanda_instrument']} {r['direction']} @ {r['fill_price']} "
                     f"(predicted {r['entry_price']}{slip})")
    lines.append(f"Closed since last run: {len(closed)}")
    for r in closed:
        r_mult = f", {float(r['realized_r']):+.2f}R" if r.get("realized_r") else ""
        lines.append(f"    {r['oanda_instrument']} by {r['close_reason']}: "
                     f"{_money(float(r['realized_pl']), cur)}{r_mult}")
    if expired:
        lines.append(f"Expired / cancelled unfilled: {len(expired)} "
                     f"({', '.join(r['oanda_instrument'] for r in expired)})")
    lines.append(f"Closed P/L noticed today: {_money(closed_pl, cur)}")
    lines.append(f"Now: {waiting} bot order(s) waiting, {open_trades} bot trade(s) open; "
                 f"{slots_in_use} of {max_open} account slots in use.")
    lines.append(f"Account: balance {account['balance']:,.2f} {cur}, "
                 f"open P/L {_money(account['unrealized_pl'], cur)}")
    return lines


def print_daily_summary(session, config, credentials, not_setups, fills_log_path=FILLS_LOG_PATH):
    base_url = resolve_base_url(config)
    _, account_id = credentials
    rows = []
    if os.path.isfile(fills_log_path):
        with open(fills_log_path, "r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    account = get_account_summary(session, base_url, account_id)
    in_use = get_positions_in_use(session, base_url, account_id)
    print()
    for line in daily_summary_lines(rows, datetime.now().strftime("%Y-%m-%d"), account,
                                    len(in_use), _setting(config, "max_open_positions"), not_setups):
        print(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"),
                        help="Date to process, YYYY-MM-DD (default: today)")
    parser.add_argument("--asset", default=None,
                        help="Restrict to a single Assets.py key, e.g. XAUUSD (for manual single-asset testing)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be sent without sending anything")
    args = parser.parse_args()

    config = load_config()
    resolve_base_url(config)  # refuse early on a bad environment setting

    dry_run = args.dry_run or config.get("dry_run") is True
    if dry_run and not args.dry_run:
        print("DRY RUN: execution_config.json has \"dry_run\": true - nothing will be sent.")

    asset_filter = None
    if args.asset:
        if args.asset not in ASSETS:
            print(f"Unknown asset key '{args.asset}'. Valid keys: {', '.join(ASSETS)}")
            sys.exit(1)
        asset_filter = ASSETS[args.asset]["display_name"]
        if asset_filter not in ASSET_TO_OANDA:
            print(f"'{args.asset}' ({asset_filter}) has no OANDA instrument - covered assets are: "
                  f"{', '.join(ASSET_TO_OANDA)}")
            sys.exit(1)

    credentials = load_credentials()
    session = requests.Session()
    not_setups = []
    failures = run_bridge(args.date, config, session, credentials, dry_run, asset_filter,
                          not_setups=not_setups)
    print_daily_summary(session, config, credentials, not_setups)
    if failures:
        print(f"{failures} order(s) failed - see messages above.")
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, requests.RequestException) as e:
        print(f"ERROR: {e}")
        sys.exit(1)
