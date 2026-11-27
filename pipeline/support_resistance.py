import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}

# ---------------------------------------------------------------------------
# TUNING CONSTANTS
# ---------------------------------------------------------------------------

# Tolerance for grouping nearby touches into one level — 0.5% of the
# timeframe's own mid-range price, so it scales for any asset:
# BTC-USD (~100,000), GC=F (~3,000), AAPL (~290), EURUSD=X (~1.15).
TOLERANCE_PCT = 0.005

# A touch on a DAILY candle is worth more than a touch on an HOURLY candle:
# one daily touch means an entire session respected the level. This is what
# lets a major level like a crash low (few hourly touches — price fell
# through it fast) outrank a 3-day bounce consolidation shelf.
DAILY_TOUCH_WEIGHT = 3.0
HOURLY_TOUCH_WEIGHT = 1.0

# Sideways hourly chop can register 10-20+ "touches" inside one cluster.
# That is noise, not strength. Cap the hourly contribution so a consolidation
# shelf (the AAPL $295 bug) can never outrank a genuine multi-week daily
# level (the June 9 crash low at ~$288). With weight 3.0 and cap 4, any
# 2-touch daily level (strength 6) beats any hourly-only shelf (max 4).
HOURLY_TOUCH_CAP = 4

# Levels further than this from current price aren't actionable on the
# intraday horizon this bot trades. Used as a soft filter: if every
# candidate is outside the band, the filter is ignored rather than
# returning nothing.
MAX_LEVEL_DISTANCE_PCT = 0.10

# A level closer than this to current price is not support/resistance —
# it's simply where price IS right now. Without this guard, a bounce
# consolidation shelf $0.30 below price gets picked as "support" and the
# entry triggers instantly with zero pullback (the AAPL $295 bug).
# Soft filter: ignored if it would empty the candidate pool.
MIN_LEVEL_DISTANCE_PCT = 0.01

# Strength is discounted by distance: score = strength / (1 + 0.15 per
# percentage point away from price). A 16-strength level 2.5% away (11.6)
# beats a 9-strength level 2% away (6.9), but a heavily-traded zone 10%
# away can no longer outrank a solid level right where the trade lives.
DISTANCE_DISCOUNT_PER_PCT = 0.15


# ---------------------------------------------------------------------------
# DATA FETCHING
# ---------------------------------------------------------------------------

def _fetch_highs_lows(symbol, range_str, interval):
    """
    Fetches candle highs/lows for any (range, interval) combination.
    Returns (highs, lows, current_price). Empty lists / None on failure.
    """
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?range={range_str}&interval={interval}"
    )
    try:
        response = requests.get(url, headers=HEADERS, timeout=10)
        if response.status_code != 200:
            return [], [], None
        data = response.json()
        result = data["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        meta  = result["meta"]
        highs = [h for h in quote.get("high", []) if h is not None]
        lows  = [l for l in quote.get("low",  []) if l is not None]
        price = meta.get("regularMarketPrice")
        return highs, lows, price
    except Exception:
        return [], [], None


# ---------------------------------------------------------------------------
# CLUSTERING
# ---------------------------------------------------------------------------

def _cluster_levels(prices, tolerance, min_touches=2):
    """
    Groups nearby price touches into clusters.

    Returns a list of (center, touch_count) pairs for every cluster that
    was touched at least `min_touches` times, so callers can rank levels
    by how many times the market actually respected them.
    """
    if not prices:
        return []

    sorted_prices = sorted(prices)
    clusters = []
    current = [sorted_prices[0]]

    for price in sorted_prices[1:]:
        cluster_center = sum(current) / len(current)
        if price - cluster_center <= tolerance:
            current.append(price)
        else:
            if len(current) >= min_touches:
                clusters.append((sum(current) / len(current), len(current)))
            current = [price]

    if len(current) >= min_touches:
        clusters.append((sum(current) / len(current), len(current)))

    return clusters


def _merge_timeframes(daily_clusters, hourly_clusters, tolerance,
                      daily_extremes=None):
    """
    Combines daily and hourly clusters into one weighted level list.

    Each level is {"center": price, "strength": weighted_touch_score}.
      - daily touches  count DAILY_TOUCH_WEIGHT each
      - hourly touches count HOURLY_TOUCH_WEIGHT each, capped at
        HOURLY_TOUCH_CAP touches per cluster (anti-chop guard)
      - an hourly cluster that lands on a daily level MERGES into it,
        adding strength (multi-timeframe confluence = stronger level)
      - the absolute 3-month daily low/high are injected as 1-touch daily
        levels if clustering missed them: the period extreme is always a
        significant level even if price only touched it once (crash lows).
    """
    levels = [
        {"center": center, "strength": touches * DAILY_TOUCH_WEIGHT}
        for center, touches in daily_clusters
    ]

    # Inject period extremes (3mo low / high) if no daily cluster covers them
    if daily_extremes:
        for extreme in daily_extremes:
            if extreme is None:
                continue
            covered = any(abs(extreme - lv["center"]) <= tolerance for lv in levels)
            if not covered:
                levels.append({"center": extreme,
                               "strength": 1 * DAILY_TOUCH_WEIGHT})

    for center, touches in hourly_clusters:
        strength = min(touches, HOURLY_TOUCH_CAP) * HOURLY_TOUCH_WEIGHT
        merged = False
        for lv in levels:
            if abs(center - lv["center"]) <= tolerance:
                total = lv["strength"] + strength
                # strength-weighted average keeps the center honest
                lv["center"] = (lv["center"] * lv["strength"]
                                + center * strength) / total
                lv["strength"] = total
                merged = True
                break
        if not merged:
            levels.append({"center": center, "strength": strength})

    return levels


def _pick_strongest(candidates, current_price):
    """
    Picks the best level from a candidate list:
      1. levels closer than MIN_LEVEL_DISTANCE_PCT are excluded — price is
         sitting on them, they can't act as a bounce/rejection level
      2. levels beyond MAX_LEVEL_DISTANCE_PCT are excluded — not actionable
      3. remaining levels are ranked by distance-discounted strength, so
         the strongest RELEVANT level wins: equal-strength ties go to the
         closer level, but a weak 2-touch level never beats a strong
         4-touch level slightly further away
    Both filters are soft — if they would empty the pool, they are relaxed
    rather than returning nothing. Returns the level's center price, or
    None if there are no candidates at all.
    """
    if not candidates:
        return None

    min_dist = current_price * MIN_LEVEL_DISTANCE_PCT
    max_dist = current_price * MAX_LEVEL_DISTANCE_PCT

    pool = [lv for lv in candidates
            if min_dist <= abs(lv["center"] - current_price) <= max_dist]
    if not pool:
        # Relax the far-side cap first, then the near-side exclusion
        pool = [lv for lv in candidates
                if abs(lv["center"] - current_price) >= min_dist]
    if not pool:
        pool = candidates

    def score(lv):
        dist_pct = abs(lv["center"] - current_price) / current_price * 100
        return lv["strength"] / (1 + DISTANCE_DISCOUNT_PER_PCT * dist_pct)

    return max(pool, key=score)["center"]


# ---------------------------------------------------------------------------
# PUBLIC API
# ---------------------------------------------------------------------------

def compute_levels(daily_highs, daily_lows, hourly_highs, hourly_lows, current_price):
    """
    Pure clustering core of get_support_resistance — takes pre-fetched candle
    arrays instead of hitting the network. Shared by the live fetcher below
    and by the backtester, so both pick levels with the identical algorithm
    (same distance caps, same touch weighting) instead of the backtester
    using a cruder proxy that disagrees with what live trading would do.

    Returns (support, resistance) as floats, or (None, None) if no candidate
    levels exist on either side of current_price.
    """
    daily_clusters = []
    daily_extremes = []
    if daily_highs and daily_lows:
        d_mid = (max(daily_highs) + min(daily_lows)) / 2
        d_tol = d_mid * TOLERANCE_PCT
        daily_clusters = _cluster_levels(daily_highs + daily_lows, d_tol)
        daily_extremes = [min(daily_lows), max(daily_highs)]

    hourly_clusters = []
    if hourly_highs and hourly_lows:
        h_mid = (max(hourly_highs) + min(hourly_lows)) / 2
        h_tol = h_mid * TOLERANCE_PCT
        hourly_clusters = _cluster_levels(hourly_highs + hourly_lows, h_tol)

    if not daily_clusters and not hourly_clusters and not daily_extremes:
        return None, None

    merge_tol = current_price * TOLERANCE_PCT
    levels = _merge_timeframes(daily_clusters, hourly_clusters,
                               merge_tol, daily_extremes)

    support_candidates    = [lv for lv in levels if lv["center"] < current_price]
    resistance_candidates = [lv for lv in levels if lv["center"] > current_price]

    support    = _pick_strongest(support_candidates, current_price)
    resistance = _pick_strongest(resistance_candidates, current_price)
    return support, resistance


def get_support_resistance(symbol):
    """
    Multi-timeframe support/resistance.

    DAILY candles (3 months) find the MAJOR levels — swing lows/highs that
    short-term data can't see (e.g. a crash low touched once on the way down).
    HOURLY candles (10d, widened to 20d) find the immediate intraday levels
    and add confluence strength when they line up with a daily level.

    Levels are ranked by weighted touch count (daily touches count 3x,
    hourly capped at 4 to stop consolidation chop from dominating),
    discounted by distance from price. Levels within 1% of price are
    excluded (price is sitting on them — no pullback possible). The
    strongest relevant level below price = support; strongest above =
    resistance.

    Fallback chain:
      multi-timeframe clustering (10d hourly) ->
      multi-timeframe clustering (20d hourly) ->
      simple daily 3mo min/max ->
      simple hourly 10d min/max ->
      ("Unknown", "Unknown")

    Returns (support, resistance) as floats, or ("Unknown", "Unknown").
    """
    # Daily data does not change with the hourly lookback — fetch it once.
    d_highs, d_lows, d_price = _fetch_highs_lows(symbol, "3mo", "1d")

    for hourly_range in ("10d", "20d"):
        h_highs, h_lows, h_price = _fetch_highs_lows(symbol, hourly_range, "1h")

        current_price = h_price if h_price is not None else d_price
        if current_price is None:
            continue

        support, resistance = compute_levels(d_highs, d_lows, h_highs, h_lows, current_price)

        if support is not None and resistance is not None:
            return round(support, 4), round(resistance, 4)

    # Fallback 1: simple daily 3-month min/max
    if d_highs and d_lows:
        return round(min(d_lows), 4), round(max(d_highs), 4)

    # Fallback 2: simple hourly 10-day min/max
    h_highs, h_lows, _ = _fetch_highs_lows(symbol, "10d", "1h")
    if h_highs and h_lows:
        return round(min(h_lows), 4), round(max(h_highs), 4)

    return "Unknown", "Unknown"
