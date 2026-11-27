"""
OANDA price data for the 6 traded markets (fix plan G1, 2026-11-15).

For XAU_USD, XAG_USD, WTICO_USD, EUR_USD, GBP_USD and USD_JPY the bot no longer
uses Yahoo (futures prices, a different instrument for gold/silver/oil, project
map issue C3). Everything - live decisions, live grading and the lab - reads
OANDA v20 candles from the PRACTICE API, read-only (GET requests only):

  - mid prices for signals (price, ATR, trend, support/resistance, RSI, MACD);
  - bid / ask for anything a real order touches (fills, stops, targets, exits).

Candles are cached under reports/oanda_cache/ as gzip CSV, one file per
instrument and granularity, complete candles only. A run only downloads what
is newer than the cache. Requests are spaced (MIN_REQUEST_GAP) and retried
with back-off on rate-limit (HTTP 429) and server errors.

Daily candles use OANDA's standard alignment: a trading day runs 17:00 ->
17:00 New York time and is keyed by the date it ends on (Sunday 17:00 NY
starts Monday's candle).

The other 11 research assets keep using Yahoo (pipeline/scraper.py).
"""

import csv
import gzip
import io
import json
import os
import time
from datetime import datetime, timezone

import requests

from pipeline.candles import DailyCandles, OandaCandles, oanda_trading_day

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(_HERE, "reports", "oanda_cache")
PRACTICE_URL = "https://api-fxpractice.oanda.com"
REQUEST_TIMEOUT = 30
MAX_CANDLES_PER_REQUEST = 5000      # OANDA's limit
MIN_REQUEST_GAP = 0.25              # seconds between requests (fast bursts get refused, see RETRY_CODES)
RETRIES = 6
# Retried with growing waits. 401 is here on purpose: after a burst of history
# downloads the practice API answered "Insufficient authorization" to EVERY
# request for a while, then worked again (seen 2026-11-15). A real key problem
# still fails, after about two minutes of retries.
RETRY_CODES = (401, 429, 500, 502, 503, 504)
FINANCING_MAX_AGE_DAYS = 7

# trade_log.csv "asset" values (display_name in Assets.py) -> OANDA instrument.
# The single list of markets the bot trades and reads from OANDA.
OANDA_INSTRUMENTS = {
    "EUR/USD": "EUR_USD",
    "GBP/USD": "GBP_USD",
    "USD/JPY": "USD_JPY",
    "XAU/USD (Gold)": "XAU_USD",
    "XAG/USD (Silver)": "XAG_USD",
    "US Oil (WTI Crude)": "WTICO_USD",
}

# Earliest candles OANDA's practice API serves (checked 2026-11-15). Asking for
# an earlier start can fail ("Insufficient authorization") for some instruments.
HISTORY_START = {
    "EUR_USD": "2002-05-06", "GBP_USD": "2002-05-06", "USD_JPY": "2002-05-06",
    "WTICO_USD": "2003-01-22", "XAU_USD": "2006-03-19", "XAG_USD": "2006-03-19",
}
DEFAULT_HISTORY_START = "2005-01-01"

GRANULARITY_SECONDS = {"M5": 300, "M15": 900, "H1": 3600, "D": 86400}
COLUMNS = ["t", "volume",
           "mo", "mh", "ml", "mc", "bo", "bh", "bl", "bc", "ao", "ah", "al", "ac"]


def is_oanda_asset(display_name):
    return display_name in OANDA_INSTRUMENTS


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class OandaClient:
    """Read-only, throttled client for the OANDA practice API."""

    def __init__(self, api_key=None, account_id=None, session=None, base_url=PRACTICE_URL,
                 min_gap=MIN_REQUEST_GAP, sleep=time.sleep):
        self.api_key = api_key or os.environ.get("OANDA_API_KEY")
        self.account_id = account_id or os.environ.get("OANDA_ACCOUNT_ID")
        if not self.api_key:
            raise RuntimeError("OANDA_API_KEY is not set - needed to read OANDA prices.")
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.api_key}",
                                     "Accept-Datetime-Format": "UNIX"})
        self.base_url = base_url
        self.min_gap = min_gap
        self.sleep = sleep
        self._last = 0.0
        self.requests_made = 0

    def get(self, path, params=None):
        """GET with spacing and retries. Returns the JSON body or raises RuntimeError."""
        error = None
        for attempt in range(RETRIES):
            wait = self.min_gap - (time.monotonic() - self._last)
            if wait > 0:
                self.sleep(wait)
            self._last = time.monotonic()
            self.requests_made += 1
            try:
                resp = self.session.get(f"{self.base_url}{path}", params=params, timeout=REQUEST_TIMEOUT)
            except requests.RequestException as e:
                error = f"connection error: {e}"
            else:
                if resp.status_code == 200:
                    return resp.json()
                error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if resp.status_code not in RETRY_CODES:
                    break                       # a real "no" - retrying won't help
            if attempt < RETRIES - 1:
                self.sleep(min(5 * 2 ** attempt, 60))
        raise RuntimeError(f"OANDA GET {path} failed: {error}")

    def candles(self, instrument, granularity, start_ts=None, count=MAX_CANDLES_PER_REQUEST, now_ts=None):
        """
        One request: up to `count` candles (mid, bid, ask) from start_ts on, or
        the latest `count` ones (including the one still forming) without start_ts.

        With a start, the request is sent as a from/to window that never reaches
        past now: OANDA answers "Insufficient authorization" (HTTP 401) for some
        instruments (gold, checked 2026-11-15) when from + count runs into the future.
        """
        params = {"granularity": granularity, "price": "MBA",
                  "dailyAlignment": 17, "alignmentTimezone": "America/New_York"}
        if start_ts is None:
            params["count"] = count
        else:
            now_ts = int(now_ts if now_ts is not None else time.time())
            end = min(start_ts + count * GRANULARITY_SECONDS[granularity], now_ts)
            if end <= start_ts:
                return []
            params["from"], params["to"] = f"{start_ts:.0f}", f"{end:.0f}"
        return [parse_candle(c) for c in self.get(f"/v3/instruments/{instrument}/candles", params)["candles"]]

    def candles_between(self, instrument, granularity, start_ts, end_ts, now_ts=None):
        """Every candle (complete or not) starting in [start_ts, end_ts), window by window."""
        return list(_pages(self, instrument, granularity, start_ts, end_ts, now_ts, complete_only=False))

    def instruments(self):
        if not self.account_id:
            raise RuntimeError("OANDA_ACCOUNT_ID is not set - needed for the instrument list.")
        return self.get(f"/v3/accounts/{self.account_id}/instruments")["instruments"]


def parse_candle(c):
    """OANDA candle JSON -> flat dict (floats; "t" = start, UTC epoch seconds)."""
    row = {"t": int(float(c["time"])), "volume": int(c.get("volume", 0)), "complete": c.get("complete", True)}
    for side, key in (("m", "mid"), ("b", "bid"), ("a", "ask")):
        p = c.get(key) or c.get("mid")          # some instruments may omit a side: fall back to mid
        for f in "ohlc":
            row[side + f] = float(p[f])
    return row


# ---------------------------------------------------------------------------
# Cache (complete candles only)
# ---------------------------------------------------------------------------

def cache_path(instrument, granularity, cache_dir=CACHE_DIR):
    return os.path.join(cache_dir, f"{instrument}_{granularity}.csv.gz")


def load_cache(instrument, granularity, cache_dir=CACHE_DIR):
    """Cached candles as a list of dicts, oldest first. [] if no cache yet."""
    path = cache_path(instrument, granularity, cache_dir)
    if not os.path.isfile(path):
        return []
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        rows = []
        for r in csv.DictReader(f):
            row = {k: float(v) for k, v in r.items() if k not in ("t", "volume")}
            row["t"], row["volume"] = int(r["t"]), int(r["volume"])
            rows.append(row)
    return rows


def _write_cache(rows, instrument, granularity, cache_dir=CACHE_DIR):
    os.makedirs(cache_dir, exist_ok=True)
    path = cache_path(instrument, granularity, cache_dir)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())
    for attempt in range(5):                     # OneDrive can hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(1 + attempt)
    os.replace(tmp, path)


def history_start_ts(instrument):
    day = HISTORY_START.get(instrument, DEFAULT_HISTORY_START)
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def _pages(client, instrument, granularity, start_ts, end_ts=None, now_ts=None, complete_only=True,
           verbose=False):
    """
    Yields candles starting in [start_ts, end_ts) (end default: now), one
    from/to window of MAX_CANDLES_PER_REQUEST candle-lengths at a time, each
    candle once. complete_only: stop at the first candle still forming.
    """
    now_ts = int(now_ts if now_ts is not None else time.time())
    limit = min(end_ts, now_ts) if end_ts is not None else now_ts
    span = MAX_CANDLES_PER_REQUEST * GRANULARITY_SECONDS[granularity]
    t, last = start_ts, None
    while t < limit:
        page = client.candles(instrument, granularity, start_ts=t, now_ts=min(t + span, limit))
        for c in page:
            if (last is not None and c["t"] <= last) or not (start_ts <= c["t"] < (end_ts or float("inf"))):
                continue
            if complete_only and not c["complete"]:
                return
            last = c["t"]
            yield c
        if verbose and last is not None:
            print(f"    {instrument} {granularity}: up to "
                  f"{datetime.fromtimestamp(last, timezone.utc):%Y-%m-%d}", flush=True)
        t += span


def _download_from(client, instrument, granularity, t, stop_before=None, verbose=False, now_ts=None):
    """Complete candles from t on (until the first incomplete one, or before `stop_before`)."""
    return [{k: c[k] for k in COLUMNS}               # the same shape load_cache() returns
            for c in _pages(client, instrument, granularity, t, stop_before, now_ts=now_ts,
                            complete_only=True, verbose=verbose)]


def update_cache(client, instrument, granularity, start_ts=None, cache_dir=CACHE_DIR, verbose=False,
                 backfill=False, now_ts=None):
    """
    Downloads candles newer than the cache (from `start_ts`, default the
    instrument's history start, if there is no cache) and saves the complete
    ones. With backfill=True, also downloads anything missing BEFORE the
    cache's first candle, back to the history start (the lab wants it all;
    a live run only needs recent data). Returns the full cached list.
    """
    rows = load_cache(instrument, granularity, cache_dir)
    first_wanted = start_ts if start_ts is not None else history_start_ts(instrument)
    added = []
    if backfill and rows and rows[0]["t"] > first_wanted + 7 * 86400:
        older = _download_from(client, instrument, granularity, first_wanted,
                               stop_before=rows[0]["t"], verbose=verbose, now_ts=now_ts)
        rows = older + rows
        added += older
    t = rows[-1]["t"] + 1 if rows else first_wanted
    newer = _download_from(client, instrument, granularity, t, verbose=verbose, now_ts=now_ts)
    rows += newer
    added += newer
    if added:
        _write_cache(rows, instrument, granularity, cache_dir)
    return rows


# ---------------------------------------------------------------------------
# Candle objects
# ---------------------------------------------------------------------------

def hourly_from_rows(rows, financing=None):
    """OandaCandles (mid main series + bid/ask) from cached/parsed H1 rows."""
    def col(k):
        return [r[k] for r in rows]
    c = OandaCandles(col("t"), col("mo"), col("mh"), col("ml"), col("mc"),
                     bid=(col("bo"), col("bh"), col("bl"), col("bc")),
                     ask=(col("ao"), col("ah"), col("al"), col("ac")))
    c.financing = financing
    return c


def daily_from_rows(rows):
    """DailyCandles (mid) keyed by OANDA trading date (the day the 17:00 NY candle ends on)."""
    return DailyCandles((oanda_trading_day(r["t"]), r["mh"], r["ml"], r["mc"]) for r in rows)


# ---------------------------------------------------------------------------
# Financing rates
# ---------------------------------------------------------------------------

WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


def parse_financing(instrument_json):
    """OANDA instrument JSON -> {"long", "short", "days": {weekday: days charged}} or None."""
    fin = instrument_json.get("financing")
    if not fin:
        return None
    days = {WEEKDAYS.index(d["dayOfWeek"]): int(d["daysCharged"]) for d in fin.get("financingDaysOfWeek", [])}
    return {"long": float(fin["longRate"]), "short": float(fin["shortRate"]), "days": days}


def financing_rates(client=None, cache_dir=CACHE_DIR, today=None):
    """
    {instrument: rates} for the 6 traded markets, from OANDA's instrument list
    (cached for FINANCING_MAX_AGE_DAYS). Falls back to the cached copy, then
    to {} (financing unknown), if OANDA can't be reached.
    """
    path = os.path.join(cache_dir, "financing_rates.json")
    today = today or datetime.now().date()
    cached = None
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
        age = (today - datetime.fromisoformat(cached["fetched"]).date()).days
        if age <= FINANCING_MAX_AGE_DAYS or client is None:
            return _rates_from_json(cached)
    if client is None:
        return {}
    try:
        wanted = set(OANDA_INSTRUMENTS.values())
        rates = {i["name"]: parse_financing(i) for i in client.instruments() if i["name"] in wanted}
    except RuntimeError as e:
        print(f"  (could not refresh OANDA financing rates: {e})")
        return _rates_from_json(cached) if cached else {}
    data = {"fetched": today.isoformat(), "source": "OANDA /v3/accounts/{id}/instruments",
            "rates": {k: v for k, v in rates.items() if v}}
    os.makedirs(cache_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return _rates_from_json(data)


def _rates_from_json(data):
    return {inst: {"long": r["long"], "short": r["short"], "days": {int(k): v for k, v in r["days"].items()}}
            for inst, r in data.get("rates", {}).items()}


# ---------------------------------------------------------------------------
# Loading for the lab and live
# ---------------------------------------------------------------------------

def load_history(instrument, client=None, cache_dir=CACHE_DIR, update=True, verbose=False, backfill=False,
                 now_ts=None):
    """
    (hourly OandaCandles, daily DailyCandles) for one instrument from the
    cache, after downloading anything newer (when `update` and a client are
    given; backfill=True also completes the history back to its start).
    """
    if update and client is not None:
        h_rows = update_cache(client, instrument, "H1", cache_dir=cache_dir, verbose=verbose,
                              backfill=backfill, now_ts=now_ts)
        d_rows = update_cache(client, instrument, "D", cache_dir=cache_dir, verbose=verbose,
                              backfill=backfill, now_ts=now_ts)
    else:
        h_rows = load_cache(instrument, "H1", cache_dir)
        d_rows = load_cache(instrument, "D", cache_dir)
    rates = financing_rates(client, cache_dir).get(instrument)
    return hourly_from_rows(h_rows, rates), daily_from_rows(d_rows)


def running_candle(client, instrument, now_ts):
    """
    The H1 candle in progress right now, as {"high", "low", "close", "start"} on
    mid prices, or None if OANDA has none (market closed).
    """
    latest = client.candles(instrument, "H1", count=3)
    live = [c for c in latest if not c["complete"] and c["t"] <= now_ts < c["t"] + 3600]
    if not live:
        return None
    c = live[-1]
    return {"start": c["t"], "open": c["mo"], "high": c["mh"], "low": c["ml"], "close": c["mc"]}


def live_inputs(asset, client=None, now_ts=None, cache_dir=CACHE_DIR):
    """
    Everything main.py needs about the market for one of the 6 OANDA assets,
    computed by the SAME code the lab uses (parity_backtester.market_inputs)
    on OANDA mid candles plus the candle running right now. Returns the
    market_inputs dict, or None when the market is closed / data is missing.
    """
    from pipeline.parity_backtester import market_inputs   # late import: avoids a cycle
    client = client or OandaClient()
    instrument = OANDA_INSTRUMENTS[asset["display_name"]]
    now_ts = int(now_ts if now_ts is not None else time.time())
    # live needs ~20 trading days of H1 and ~3 months of D; a first run fetches only that much
    recent = now_ts - 120 * 86400
    for gran in ("H1", "D"):
        if not load_cache(instrument, gran, cache_dir):
            update_cache(client, instrument, gran, start_ts=recent, cache_dir=cache_dir, now_ts=now_ts)
    hourly, daily = load_history(instrument, client, cache_dir, now_ts=now_ts)
    partial = running_candle(client, instrument, now_ts)
    return market_inputs(hourly, daily, now_ts, hourly.trading_day(now_ts), partial=partial)
