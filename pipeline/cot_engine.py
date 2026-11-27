"""
COT (Commitments of Traders) engine.

Pulls institutional positioning data from the CFTC's free public API (no key needed).
Reports are published every Friday after market close — the cache TTL is 5 days so the
bot never hits the API more than once per week per asset.

Signal logic (contrarian interpretation):
  cot_crowded_long  — speculators are extremely net long vs their own 2-year history.
                      Crowded trades tend to reverse — treated as a bearish signal by the
                      bias engine, weighted by the trainer from live outcomes.
  cot_crowded_short — speculators are extremely net short.
                      Contrarian bullish signal.

Assets covered: Gold, Silver, Oil (COMEX/NYMEX futures), EUR/USD, GBP/USD, USD/JPY
  (CME forex futures). Not applicable to individual stocks or crypto — no COT data exists.
"""

import json
import math
import os
import requests
from datetime import datetime, timedelta

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

CACHE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "reports", "cot_cache.json"
)
CACHE_TTL_DAYS = 5
Z_THRESHOLD    = 1.5   # z-score beyond which positioning is "extreme"
MIN_WEEKS      = 26    # need at least 26 weeks to compute a meaningful z-score

# CFTC contract codes (Legacy Futures-Only report, dataset jun7-fc8e)
COT_CODES = {
    "XAU/USD (Gold)":     "088691",
    "XAG/USD (Silver)":   "084691",
    "US Oil (WTI Crude)": "067651",
    "EUR/USD":            "099741",
    "GBP/USD":            "096742",
    "USD/JPY":            "097741",
}


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def _load_cache():
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)


def _cache_entry_fresh(entry):
    try:
        saved_at = datetime.fromisoformat(entry["saved_at"])
        return datetime.now() - saved_at < timedelta(days=CACHE_TTL_DAYS)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# CFTC data fetch
# ---------------------------------------------------------------------------

def _fetch_net_positions(code, weeks=104):
    """
    Returns list of (date_str, net_spec_position) tuples, newest first.
    net = NonComm Long - NonComm Short.
    """
    url = (
        f"https://publicreporting.cftc.gov/resource/jun7-fc8e.json"
        f"?cftc_contract_market_code={code}"
        f"&$order=report_date_as_yyyy_mm_dd+DESC"
        f"&$limit={weeks}"
    )
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        data = resp.json()
        results = []
        for row in data:
            try:
                longs  = float(row["noncomm_positions_long_all"])
                shorts = float(row["noncomm_positions_short_all"])
                date   = row.get("report_date_as_yyyy_mm_dd", "")[:10]
                results.append((date, longs - shorts))
            except (KeyError, ValueError, TypeError):
                continue
        return results
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Z-score calculation
# ---------------------------------------------------------------------------

def _z_score(series):
    """Z-score of the first (most recent) value against the full series."""
    if len(series) < MIN_WEEKS:
        return None
    vals    = [v for _, v in series]
    current = vals[0]
    mean    = sum(vals) / len(vals)
    variance = sum((x - mean) ** 2 for x in vals) / len(vals)
    std     = math.sqrt(variance)
    if std == 0:
        return None
    return (current - mean) / std


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_cot_signal(display_name):
    """
    Returns a list of COT signal strings for an asset, or [] if no data / neutral.

    Possible return values:
      []                    — asset has no COT data, or positioning is neutral
      ["cot_crowded_long"]  — speculators are at a 2-year extreme long (z > 1.5)
      ["cot_crowded_short"] — speculators are at a 2-year extreme short (z < -1.5)

    Results are cached for 5 days (COT reports are weekly).
    On any fetch failure the function returns [] rather than crashing the daily run.
    """
    code = COT_CODES.get(display_name)
    if not code:
        return []

    cache = _load_cache()
    entry = cache.get(display_name, {})
    if _cache_entry_fresh(entry):
        return entry.get("signals", [])

    series = _fetch_net_positions(code, weeks=104)
    if not series:
        return entry.get("signals", [])  # stale cache beats nothing

    z = _z_score(series)
    if z is None:
        signals = []
    elif z > Z_THRESHOLD:
        signals = ["cot_crowded_long"]
    elif z < -Z_THRESHOLD:
        signals = ["cot_crowded_short"]
    else:
        signals = []

    most_recent_date = series[0][0] if series else "unknown"
    net_current      = series[0][1] if series else 0

    cache[display_name] = {
        "saved_at":    datetime.now().isoformat(),
        "report_date": most_recent_date,
        "net_position": round(net_current),
        "z_score":     round(z, 3) if z is not None else None,
        "signals":     signals,
    }
    _save_cache(cache)
    return signals


def get_historical_cot_series(display_name, weeks=270):
    """
    Fetches the full historical weekly net-position series for an asset —
    one API call, meant to be reused across every day of a backtest rather
    than re-fetched per day. Returns the same (date_str, net) tuples as
    _fetch_net_positions, newest first. [] if the asset has no COT data.
    270 weeks (~5.2 years) covers the backtester's 5-year lookback window.
    """
    code = COT_CODES.get(display_name)
    if not code:
        return []
    return _fetch_net_positions(code, weeks=weeks)


def cot_signal_as_of(series, target_date):
    """
    Returns the COT signal that would have been knowable on target_date
    (a "YYYY-MM-DD" string), using only reports already published by then.

    CFTC publishes each Tuesday's positioning data the following Friday —
    a ~3 day lag. Without this cutoff a backtest would "know" Tuesday's
    institutional positioning on Tuesday itself, which is impossible in
    real trading and would make the signal look artificially predictive.
    """
    if not series:
        return []
    cutoff = (datetime.fromisoformat(target_date) - timedelta(days=3)).strftime("%Y-%m-%d")
    known = [(d, v) for d, v in series if d <= cutoff]
    if len(known) < MIN_WEEKS:
        return []
    z = _z_score(known)
    if z is None:
        return []
    if z > Z_THRESHOLD:
        return ["cot_crowded_long"]
    if z < -Z_THRESHOLD:
        return ["cot_crowded_short"]
    return []


def get_cot_summary(display_name):
    """
    Returns a human-readable summary of the COT position for reporting.
    E.g. "COT: Speculators net long 165,904 contracts (z=+2.1, crowded long)"
    Returns "" if no data.
    """
    code = COT_CODES.get(display_name)
    if not code:
        return ""
    cache = _load_cache()
    entry = cache.get(display_name, {})
    if not entry:
        return ""
    net = entry.get("net_position")
    z   = entry.get("z_score")
    sig = entry.get("signals", [])
    dt  = entry.get("report_date", "")
    if net is None or z is None:
        return ""
    direction = "net long" if net > 0 else "net short"
    tag = f" — {sig[0].replace('_', ' ')}" if sig else ""
    return f"COT ({dt}): Speculators {direction} {abs(net):,} contracts (z={z:+.1f}{tag})"
