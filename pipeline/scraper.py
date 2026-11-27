import requests
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# ============================================================
# KEYWORD LISTS
# ============================================================

# Universal macro words — relevant to ANY asset
MACRO_WORDS = [
    "inflation", "cpi", "pce", "fed", "federal reserve", "fomc",
    "interest rate", "rate hike", "rate cut", "basis points",
    "yield", "treasury", "bond", "10-year",
    "dollar", "usd", "dxy", "currency",
    "recession", "gdp", "economy", "economic",
    "jobs", "payroll", "unemployment", "nonfarm",
    "war", "geopolitical", "sanctions", "conflict",
    "central bank", "monetary policy", "quantitative",
    "market crash", "market rally", "risk off", "risk on",
    "volatility", "vix", "sell off", "selloff", "correction",
    "bull market", "bear market"
]

# Words that signal company/mining noise (not market-moving macro)
NOISE_WORDS_COMMODITY = [
    "quarterly", "q1 result", "q2 result", "q3 result", "q4 result",
    "ounces produced", "mining operation", "bullion producer",
    "gold producer", "silver producer", "shares rose", "profit margin"
]

# Words that signal irrelevant stock noise for non-stock assets
NOISE_WORDS_GENERAL = [
    "beat estimates", "earnings call", "revenue guidance",
    "stock split", "dividend declared"
]


# ============================================================
# FILTERING
# ============================================================

def is_relevant_headline(title, asset_keywords, market_type=""):
    text = title.lower()

    # Reject commodity/mining noise for non-stock assets
    if market_type not in ("Stock", "ETF"):
        if any(noise in text for noise in NOISE_WORDS_COMMODITY):
            return False

    # Reject general noise
    if any(noise in text for noise in NOISE_WORDS_GENERAL):
        return False

    # Accept if the headline mentions this specific asset
    if any(kw in text for kw in asset_keywords):
        return True

    # Accept if it mentions universal macro topics
    if any(macro in text for macro in MACRO_WORDS):
        return True

    return False


# Legacy filter kept for backward compatibility
def is_good_headline(title):
    text = title.lower()
    legacy_bad = ["earnings", "production", "costs", "q1", "q2", "q3", "q4",
                  "beat estimates", "earnings call", "quarterly", "ounces",
                  "miners", "mining stocks", "bullion producer", "gold producer",
                  "shares rose", "stock rose", "stocks rose", "profit"]
    legacy_good = ["gold", "inflation", "cpi", "fed", "federal reserve",
                   "rates", "interest", "yield", "treasury", "bond",
                   "dollar", "usd", "recession", "economy", "jobs",
                   "payroll", "unemployment", "war", "geopolitical",
                   "safe haven", "risk", "uncertainty"]
    if any(bad in text for bad in legacy_bad):
        return False
    return any(good in text for good in legacy_good)


# ============================================================
# RSS FETCHING
# ============================================================

def build_rss_url(symbol):
    return f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"


def fetch_rss_headlines(url, limit=5):
    """Original fetcher — uses legacy gold-only filter. Kept for economic events."""
    headlines = []
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code != 200:
            return []
        root = ET.fromstring(response.content)
        for item in root.findall(".//item"):
            title = item.find("title")
            if title is None or not title.text:
                continue
            clean_title = title.text.strip()
            if is_good_headline(clean_title):
                headlines.append(clean_title)
            if len(headlines) >= limit:
                break
    except Exception:
        return []
    return headlines


def _new_stats():
    """Per-source bookkeeping so get_all_news can say WHY a source gave nothing."""
    return {"fetched": 0, "errors": []}


def fetch_rss_smart(url, asset_keywords, market_type="", limit=5, stats=None):
    """
    Smart fetcher — uses asset-aware filter. Used for all new sources.
    `stats` (optional) collects how many items were fetched and any errors
    (e.g. "HTTP 429", "ConnectionError") instead of failing silently.
    """
    headlines = []
    stats = stats if stats is not None else _new_stats()
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code != 200:
            stats["errors"].append(f"HTTP {response.status_code}")
            return []
        root = ET.fromstring(response.content)
        items = root.findall(".//item")
        stats["fetched"] += len(items)
        for item in items:
            title = item.find("title")
            if title is None or not title.text:
                continue
            clean_title = title.text.strip()
            if is_relevant_headline(clean_title, asset_keywords, market_type):
                headlines.append(clean_title)
            if len(headlines) >= limit:
                break
    except Exception as e:
        stats["errors"].append(type(e).__name__)
        return []
    return headlines


# ============================================================
# NEWS SOURCES
# ============================================================

def get_asset_news(news_symbols, limit=5):
    """Yahoo Finance RSS — used for backward compatibility and economic events."""
    all_headlines = []
    for symbol in news_symbols:
        url = build_rss_url(symbol)
        all_headlines.extend(fetch_rss_headlines(url))
    unique = list(dict.fromkeys(h for h in all_headlines))
    return unique[:limit]


def get_economic_events(asset, limit=3):
    """
    Yahoo Finance RSS — pulls upcoming event/driver headlines.
    Uses the same asset-aware smart filter as get_all_news (P6 fix) — this
    used to run the legacy gold-only filter for every asset, silently
    stripping earnings/company drivers for stocks and ETFs.
    """
    asset_keywords = asset.get("asset_keywords", [])
    market_type    = asset.get("market_type", "")
    events = []
    for symbol in asset["news_symbols"]:
        url = build_rss_url(symbol)
        events.extend(fetch_rss_smart(url, asset_keywords, market_type, limit=5))
    unique = list(dict.fromkeys(e for e in events))
    return unique[:limit]


def get_google_news(asset, limit=5, stats=None):
    """
    Google News RSS — searches for the asset using its google_queries list.
    No API key needed. Works for any asset in the world.
    """
    asset_keywords = asset.get("asset_keywords", [])
    market_type = asset.get("market_type", "")
    all_headlines = []

    for query in asset.get("google_queries", []):
        encoded_query = quote_plus(query)
        url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-US&gl=US&ceid=US:en"
        headlines = fetch_rss_smart(url, asset_keywords, market_type, limit=limit, stats=stats)
        all_headlines.extend(headlines)

    unique = list(dict.fromkeys(h for h in all_headlines))
    return unique[:limit]


def _why_empty(stats):
    """'HTTP 429 x3', '15 fetched, none relevant', or 'feed had no items'."""
    if stats["errors"]:
        counts = {}
        for e in stats["errors"]:
            counts[e] = counts.get(e, 0) + 1
        return ", ".join(f"{e} x{n}" if n > 1 else e for e, n in counts.items())
    if stats["fetched"]:
        return f"{stats['fetched']} fetched, none relevant"
    return "feed had no items"


def merge_headlines(news, drivers):
    """
    News headlines plus any driver headlines that aren't already in the news.

    get_economic_events() reads the same Yahoo feeds with the same filter as
    get_all_news(), so its 3 "driver" headlines are normally copies of news
    headlines. Scoring news + drivers together counted those headlines twice
    (audit 2026-10-07, section 2). Each headline now counts once.
    """
    return list(news) + [d for d in drivers if d not in news]


def get_all_news(asset, limit=12):
    """
    Master news function — pulls from Yahoo Finance and Google News.
    Combines both sources, removes duplicates, returns the best headlines.
    This is what main.py should call.

    Reddit was removed 2026-10-07: it never contributed a headline (it answers
    in Atom format, which the parser doesn't read) and rate-limits the run.
    """
    all_headlines = []
    stats = {"Yahoo": _new_stats(), "Google News": _new_stats()}

    # Source 1: Yahoo Finance RSS — use smart filter so stock earnings headlines
    # aren't stripped by the legacy gold-only filter (P6 fix)
    asset_keywords = asset.get("asset_keywords", [])
    market_type    = asset.get("market_type", "")
    yahoo = []
    for symbol in asset["news_symbols"]:
        url = build_rss_url(symbol)
        yahoo.extend(fetch_rss_smart(url, asset_keywords, market_type, limit=5, stats=stats["Yahoo"]))
    all_headlines.extend(yahoo)

    # Source 2: Google News
    google = get_google_news(asset, limit=5, stats=stats["Google News"])
    all_headlines.extend(google)

    # Never fail silently: say which source gave nothing, and why.
    for name, got in (("Yahoo", yahoo), ("Google News", google)):
        if not got:
            print(f"  [news] WARNING: {name} returned 0 headlines for "
                  f"{asset.get('display_name', '?')} ({_why_empty(stats[name])})")

    # Deduplicate while preserving order
    unique = list(dict.fromkeys(h for h in all_headlines))

    if not unique:
        return ["No news found for this asset."]

    return unique[:limit]


# ============================================================
# PRICE DATA (unchanged)
# ============================================================

def _round_price(price):
    """
    Adaptive rounding — keeps enough decimals for the asset's price scale.
    Rounding EUR/USD (1.1504) to 2 decimals (1.15) destroys grading accuracy:
    the rounding error (up to 0.005) is 5x the forex flat_threshold (0.001).
    """
    price = float(price)
    if price < 1:
        return round(price, 6)
    if price < 100:
        return round(price, 4)
    return round(price, 2)


# Yahoo's quote endpoint has no reliable "market is closed" flag
# (marketState comes back None for forex/futures symbols in practice), so
# staleness has to be inferred from the quote's own timestamp. A normal
# weekday overnight close-to-open gap is ~17.5h (4pm ET close, 9:30am ET
# open) — 30h gives headroom above that while still catching a weekend or
# holiday close being served up as "Current Price" on a report that reads
# as live.
_MAX_PRICE_AGE_HOURS = 30


def get_price(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code != 200:
            return "Unknown"
        data = response.json()
        meta = data["chart"]["result"][0]["meta"]
        price = meta["regularMarketPrice"]

        quote_time = meta.get("regularMarketTime")
        if quote_time is not None:
            age_hours = (time.time() - quote_time) / 3600
            if age_hours > _MAX_PRICE_AGE_HOURS:
                return "Unknown"

        return _round_price(price)
    except Exception:
        return "Unknown"


def get_candles(symbol, count=50):
    """
    Fetches recent 1h close prices for RSI/MACD calculation.
    Returns a list of floats (oldest to newest). Empty list on failure.
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1h&range=7d"
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            return []
        data = response.json()
        result = data["chart"]["result"][0]
        closes = result["indicators"]["quote"][0].get("close", [])
        closes = [c for c in closes if c is not None]
        return closes[-count:] if len(closes) > count else closes
    except Exception:
        return []


def get_atr(symbol, period=14):
    """
    Calculates Average True Range from the last `period` hourly candles.
    ATR measures how much the asset actually moves per candle on average —
    used for stop placement that survives real volatility instead of getting
    picked off by normal noise.
    Returns None on failure (caller falls back to flat_threshold).
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1h&range=7d"
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            return None
        data = response.json()
        result = data["chart"]["result"][0]
        quote  = result["indicators"]["quote"][0]
        highs  = quote.get("high",  [])
        lows   = quote.get("low",   [])
        closes = quote.get("close", [])

        candles = [
            (h, l, c)
            for h, l, c in zip(highs, lows, closes)
            if h is not None and l is not None and c is not None
        ]

        if len(candles) < period + 1:
            return None

        true_ranges = []
        for i in range(1, len(candles)):
            h, l, _ = candles[i]
            prev_c  = candles[i - 1][2]
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            true_ranges.append(tr)

        # Wilder's smoothing — matches backtester._precompute_atr so live stops
        # and backtest stops use the same formula and are directly comparable.
        atr = sum(true_ranges[:period]) / period
        for tr in true_ranges[period:]:
            atr = (atr * (period - 1) + tr) / period
        return round(atr, 6)
    except Exception:
        return None


def get_daily_atr(symbol, period=14):
    """
    ATR(14) on DAILY candles (3 months, including today so far) — the same
    daily data the support/resistance levels come from. Used only by the
    Phase C geometry switches (strategy_config.json). None on failure.
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=3mo"
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            return None
        quote = response.json()["chart"]["result"][0]["indicators"]["quote"][0]
        candles = [(h, l, c) for h, l, c in zip(quote.get("high", []), quote.get("low", []), quote.get("close", []))
                   if h is not None and l is not None and c is not None]
        if len(candles) < period + 1:
            return None
        trs = [max(h - l, abs(h - candles[i - 1][2]), abs(l - candles[i - 1][2]))
               for i, (h, l, _) in enumerate(candles) if i > 0]
        atr = sum(trs[:period]) / period
        for tr in trs[period:]:
            atr = (atr * (period - 1) + tr) / period
        return round(atr, 6)
    except Exception:
        return None


def get_price_at_time(symbol, target_datetime):
    """
    Fetches the close price of the 1h candle closest to target_datetime.
    Uses Yahoo Finance historical chart API. Returns None on failure.
    """
    from datetime import timedelta

    period1 = int((target_datetime - timedelta(hours=1)).timestamp())
    period2 = int((target_datetime + timedelta(hours=4)).timestamp())

    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1h&period1={period1}&period2={period2}"
    )

    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            return None
        data = response.json()
        result = data["chart"]["result"][0]
        timestamps = result.get("timestamp", [])
        closes = result["indicators"]["quote"][0].get("close", [])

        if not timestamps or not closes:
            return None

        target_ts = target_datetime.timestamp()
        best_idx = min(range(len(timestamps)), key=lambda i: abs(timestamps[i] - target_ts))
        close_price = closes[best_idx]
        if close_price is None:
            return None
        return _round_price(close_price)
    except Exception:
        return None


def get_price_at_or_after(symbol, target_datetime):
    """
    For market-hours assets (stocks, ETFs): returns the close of the first
    available 1h candle at or after target_datetime, searching up to 5 calendar
    days forward. Skips over weekends and after-hours gaps automatically.
    Returns None only if no candle is found within that window.
    """
    from datetime import timedelta

    period1 = int(target_datetime.timestamp())
    period2 = int((target_datetime + timedelta(days=5)).timestamp())

    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1h&period1={period1}&period2={period2}"
    )

    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        if response.status_code != 200:
            return None
        data = response.json()
        result = data["chart"]["result"][0]
        timestamps = result.get("timestamp", [])
        closes = result["indicators"]["quote"][0].get("close", [])

        if not timestamps or not closes:
            return None

        target_ts = target_datetime.timestamp()
        for i, ts in enumerate(timestamps):
            if ts >= target_ts and i < len(closes) and closes[i] is not None:
                return _round_price(closes[i])
        return None
    except Exception:
        return None


def get_candles_between(symbol, start_dt, end_dt):
    """
    Fetches the intraday price path (high/low/close per candle) between two
    times. Used by result_checker to grade whether entry/stop/target were
    actually TOUCHED during the window — not just where price closed at the
    end. "close" is also included for callers that need an exit price;
    callers that only read "high"/"low" are unaffected.
    Tries 15m candles first, falls back to 1h. Returns a list of
    {"high": float, "low": float, "close": float|None} dicts in time order.
    Empty list on failure.
    """
    period1 = int(start_dt.timestamp())
    period2 = int(end_dt.timestamp())

    for interval in ("15m", "1h"):
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
            f"?interval={interval}&period1={period1}&period2={period2}"
        )
        try:
            response = requests.get(url, headers=HEADERS, timeout=15)
            if response.status_code != 200:
                continue
            data = response.json()
            result = data["chart"]["result"][0]
            quote = result["indicators"]["quote"][0]
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])
            path = [
                {"high": float(h), "low": float(l),
                 "close": (float(c) if c is not None else None)}
                for h, l, c in zip(highs, lows, closes)
                if h is not None and l is not None
            ]
            if path:
                return path
        except Exception:
            continue
    return []


def get_trend(symbol):
    """
    Trend based on 20-day SMA vs 50-day SMA on daily closes.
    Up = 20 SMA more than 0.5% above 50 SMA.
    Down = 20 SMA more than 0.5% below 50 SMA.
    Neutral = within 0.5% of each other (range-bound / transition).
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=3mo"
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code != 200:
            return "Unknown"
        data = response.json()
        result = data["chart"]["result"][0]
        closes = result["indicators"]["quote"][0].get("close", [])
        closes = [c for c in closes if c is not None]

        if len(closes) < 50:
            return "Unknown"

        sma20 = sum(closes[-20:]) / 20
        sma50 = sum(closes[-50:]) / 50

        pct_diff = (sma20 - sma50) / sma50

        if pct_diff > 0.005:
            return "Up"
        elif pct_diff < -0.005:
            return "Down"
        else:
            return "Neutral"
    except Exception:
        return "Unknown"
