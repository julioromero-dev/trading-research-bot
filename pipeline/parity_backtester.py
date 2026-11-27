"""
Live-parity backtester (fix plan B1, 2026-10-07).

Replays history through the SAME code the live bot runs, at the same time of
day, with the same data timeframes, so backtest results describe the strategy
that actually trades:

  live step                         how this backtest does it
  --------------------------------  ---------------------------------------------
  decision time (main.py)           12:00 New York time each day (the most common
                                    live run hour); weekdays the market is open,
                                    every day for crypto
  price (scraper.get_price)         the 1h candle in progress at 12:00 (at its open),
                                    else the last close; scraper._round_price
  1h data windows                   Candles.live_view(): Yahoo's range=7d/10d/20d
                                    = the last 7/10/20 TRADING days, plus the
                                    candle still in progress (as live sees it)
  RSI / MACD (get_candles, 1h 7d)   technical_context_engine on the last 50 1h
                                    closes of that 7-trading-day window
  ATR (scraper.get_atr, 1h 7d)      atr_like_live(): same Wilder math, same window
  trend (scraper.get_trend, 1d 3mo) trend_like_live(): same SMA20/SMA50 math on
                                    3 months of daily closes + today's partial day
  S/R (get_support_resistance)      sr_like_live(): same compute_levels() on daily
                                    3mo + hourly 10d (then 20d) candles, same
                                    fallbacks, same 4-decimal rounding
  COT                               cot_signal_as_of() (3-day publication lag)
  bias / risk / decision / score /  the live functions themselves
  entry-exit / entry params
  grading 1h / 4h / 1d / 5d         result_checker.update_result_for_timeframe()
                                    itself, with the same price-lookup rules and
                                    the same candle walk (grading.py, stop checked
                                    on the entry candle)
  trade result (B2)                 grading.walk_trade(): limit entry may fill until
                                    the close of trading day 5 (when live orders
                                    expire); a filled trade still open then is
                                    closed at that day's close and its real R kept

What it cannot reproduce (documented in docs/BACKTEST_PARITY.md): headline
news, the economic calendar, 15-minute grading candles, the in-progress candle
live sees at run time, and anything before Yahoo's ~730-day limit on hourly
history.

Writes reports/tracker/backtest_log.csv (via backtest.py).
"""

from datetime import datetime, time as dtime, timedelta

from pipeline.bias_engine import generate_bias
from pipeline.candles import DAY, HOUR, NEW_YORK, Candles, DailyCandles, OandaCandles  # noqa: F401 (re-exported)
from pipeline.cot_engine import cot_signal_as_of, get_historical_cot_series
from pipeline.entry_exit_engine import generate_entry_exit
from pipeline.generate_trade_idea import generate_trade_idea
from pipeline.grading import (COST_MODEL_NONE, TRADE_COLUMNS, grade_trade_sides, realized_r,
                              utc_text, walk_trade)
from pipeline.market_score_engine import generate_market_score
from pipeline.paper_trade_tracker import ALL_COLUMNS
from pipeline.result_checker import update_result_for_timeframe, _mark_ungraded
from pipeline.risk_engine import generate_risk_notes
from pipeline.scraper import _round_price
from pipeline.self_trainer import ASSET_SIGNAL_MODE
from pipeline.support_resistance import compute_levels
from pipeline.technical_context_engine import generate_technical_context

DECISION_TIME = dtime(12, 0)          # New York time
MAX_PRICE_STALENESS = 90 * 60         # last 1h candle must have ended within 90 min of the decision
# Fix plan B2 / G2: every filled trade gets a result (pipeline/grading.TRADE_COLUMNS).
# trade_result is "No Trade Setup", "Not Filled", "Target Hit", "Stopped Out" or
# "Time Exit" (still open at the end of the 5-trading-day window); trade_r is the
# result in multiples of the planned risk AFTER the costs named in cost_model.
BACKTEST_COLUMNS = list(ALL_COLUMNS) + [c for c in TRADE_COLUMNS if c not in ALL_COLUMNS]
TRADE_DAYS = 5   # same holding window as live orders (order_expiry_trading_days)


# ---------------------------------------------------------------------------
# Live math, on historical candles (each mirrors a scraper / S/R function;
# tests/test_backtest_parity.py feeds both the same candles and checks they agree)
# ---------------------------------------------------------------------------

def atr_like_live(highs, lows, closes, period=14):
    """Same as scraper.get_atr() on the given 1h candles (Wilder's smoothing)."""
    candles = [(h, l, c) for h, l, c in zip(highs, lows, closes)
               if h is not None and l is not None and c is not None]
    if len(candles) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        h, l, _ = candles[i]
        prev_c = candles[i - 1][2]
        true_ranges.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    atr = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        atr = (atr * (period - 1) + tr) / period
    return round(atr, 6)


def trend_like_live(daily_closes):
    """Same as scraper.get_trend() on the given daily closes."""
    closes = [c for c in daily_closes if c is not None]
    if len(closes) < 50:
        return "Unknown"
    sma20 = sum(closes[-20:]) / 20
    sma50 = sum(closes[-50:]) / 50
    pct_diff = (sma20 - sma50) / sma50
    if pct_diff > 0.005:
        return "Up"
    if pct_diff < -0.005:
        return "Down"
    return "Neutral"


LIVE_COT_WEEKS = 104   # cot_engine.get_cot_signal() fetches 104 weeks for its z-score


def cot_like_live(series, date_str):
    """
    COT signal as live would have seen it on date_str: only reports published
    by then (3-day lag, via cot_signal_as_of) AND only the latest 104 weeks of
    them, the window live's get_cot_signal() uses for its z-score.
    """
    if not series:
        return []
    cutoff = (datetime.fromisoformat(date_str) - timedelta(days=3)).strftime("%Y-%m-%d")
    known = sorted((p for p in series if p[0] <= cutoff), key=lambda p: p[0], reverse=True)
    return cot_signal_as_of(known[:LIVE_COT_WEEKS], date_str)


def sr_like_live(d_highs, d_lows, h10, h20, price):
    """
    Same chain as support_resistance.get_support_resistance():
    daily 3mo + hourly 10d -> daily 3mo + hourly 20d -> daily min/max ->
    hourly 10d min/max -> Unknown. h10 / h20 are (highs, lows) tuples.
    """
    for h_highs, h_lows in (h10, h20):
        support, resistance = compute_levels(d_highs, d_lows, h_highs, h_lows, price)
        if support is not None and resistance is not None:
            return round(support, 4), round(resistance, 4)
    if d_highs and d_lows:
        return round(min(d_lows), 4), round(max(d_highs), 4)
    if h10[0] and h10[1]:
        return round(min(h10[1]), 4), round(max(h10[0]), 4)
    return "Unknown", "Unknown"


# ---------------------------------------------------------------------------
# Grading-price lookups (same rules as scraper.get_price_at_time / _or_after)
# ---------------------------------------------------------------------------

def price_at_or_after(c, target):
    """Close of the first 1h candle starting at/after target, within 5 days (stocks/ETFs)."""
    for i in c.window(target, target + 5 * DAY):
        return _round_price(c.close[i])
    return None


def price_nearest(c, target):
    """Close of the 1h candle starting nearest target, among [target-1h, target+4h] (non-stocks)."""
    idx = list(c.window(target - HOUR, target + 4 * HOUR + 1))
    if not idx:
        return price_at_or_after(c, target)
    best = min(idx, key=lambda i: abs(c.start[i] - target))
    return _round_price(c.close[best])


# ---------------------------------------------------------------------------
# One decision = one live-style trade-log row
# ---------------------------------------------------------------------------

def decision_epoch(day):
    return int(datetime.combine(day, DECISION_TIME, tzinfo=NEW_YORK).timestamp())


def market_inputs(hourly, daily, T, day, partial=None):
    """
    The market data a decision at time T (UTC epoch seconds) is made from - the
    same for the lab and for live OANDA decisions (fix plan G1):

      price      the candle running at T: in the lab its OPEN (a 12:00 decision
                 is made as the 12:00 candle starts); live, `partial` = the
                 candle running right now (its latest close), as OANDA reports it
      1h data    the last 7 / 10 / 20 trading days of completed candles, plus
                 the running candle (Candles.live_view)
      RSI/MACD   the last 50 of those 7-day closes; ATR = Wilder ATR(14) on them
      trend      SMA20 vs SMA50 of ~3 months of daily closes + today's partial day
      S/R        compute_levels() on daily 3mo + hourly 10d (then 20d)
      daily ATR  ATR(14) on the same daily data (Phase C switches only)

    `day` is the trading day T belongs to. Returns a dict, or None when live
    would skip the asset (no data, market closed, no support/resistance).
    """
    done = hourly.completed_before(T, T - 20 * DAY)
    if not done:
        return None
    last = done[-1]
    running = None
    if partial is not None:
        price_raw = partial["close"]
        run_high, run_low = partial["high"], partial["low"]
    else:
        running = hourly.in_progress(T)
        if running is None and T - (hourly.start[last] + HOUR) > MAX_PRICE_STALENESS:
            return None                                 # market closed at decision time
        # live price = the current quote: the in-progress candle (at its open), else the last close
        price_raw = hourly.open[running] if running is not None else hourly.close[last]
        run_high = run_low = price_raw
    price = _round_price(price_raw)

    # the same 1h data live requests (range=7d / 10d / 20d = trading days), in-progress candle included
    h7, l7, c7 = hourly.live_view(T, 7, partial)
    candles50 = c7[-50:] if len(c7) > 50 else c7          # scraper.get_candles keeps the last 50
    atr = atr_like_live(h7, l7, c7)
    h10_h, h10_l, _ = hourly.live_view(T, 10, partial)
    h20_h, h20_l, _ = hourly.live_view(T, 20, partial)

    # daily 3mo window + today's partial candle (live's 1d data includes today so far)
    d_rows = daily.between(day - timedelta(days=92), day)
    today_idx = [i for i in hourly.completed_before(T, T - DAY)
                 if hourly.trading_day(hourly.start[i]) == day]
    d_highs = [r[1] for r in d_rows]
    d_lows = [r[2] for r in d_rows]
    d_closes = [r[3] for r in d_rows]
    if today_idx or running is not None or partial is not None:
        d_highs.append(max([hourly.high[i] for i in today_idx] + [run_high]))
        d_lows.append(min([hourly.low[i] for i in today_idx] + [run_low]))
        d_closes.append(price_raw)
    trend = trend_like_live(d_closes)

    support, resistance = sr_like_live(d_highs, d_lows, (h10_h, h10_l), (h20_h, h20_l), price_raw)
    if not isinstance(support, (int, float)) or not isinstance(resistance, (int, float)):
        return None
    return {"price": price, "price_raw": price_raw, "trend": trend, "support": support,
            "resistance": resistance, "candles": candles50, "atr": atr,
            "daily_atr": atr_like_live(d_highs, d_lows, d_closes)}


def build_row(asset, day, hourly, daily, cot_series, entry_params, geometry=None):
    """
    Returns the row main.py would have logged at 12:00 New York time on `day`
    (ungraded), or None if live would have skipped the asset (market closed,
    no price, no S/R) - mirroring main.py's guards.
    """
    T = decision_epoch(day)
    m = market_inputs(hourly, daily, T, day)
    if m is None:
        return None
    price, trend, support, resistance = m["price"], m["trend"], m["support"], m["resistance"]
    atr, candles50, daily_atr = m["atr"], m["candles"], m["daily_atr"]

    technical = generate_technical_context(price, support, resistance, trend, candles50)
    cot_signals = cot_like_live(cot_series, day.isoformat())
    all_text = " ".join(cot_signals).lower()
    bias_result = generate_bias(
        all_text, trend, 0, 0,                      # no historical economic calendar
        rsi=technical["rsi"], macd_signal=technical["macd_signal"],
        signal_mode=asset.get("signal_mode", "stock"), news_items=cot_signals,
    )
    bias, confidence = bias_result["bias"], bias_result["confidence"]
    bull, bear = bias_result["bullish_score"], bias_result["bearish_score"]

    risks = generate_risk_notes(bias, confidence, trend, all_text)
    idea = generate_trade_idea(bias, confidence, trend, price, support, resistance)
    score = generate_market_score(bias, confidence, trend, risks, price, support, resistance,
                                  signal_strength=abs(bull - bear))
    ee = generate_entry_exit(bias, confidence, trend, price, support, resistance, asset,
                             atr=atr, entry_params=entry_params, geometry=geometry, daily_atr=daily_atr)
    decision = idea["decision_status"]
    if ee.get("direction") is None and decision.startswith(("Watch Long Setup", "Watch Short Setup")):
        decision = "Wait"

    row = {col: "" for col in BACKTEST_COLUMNS}
    row.update({
        "timestamp": f"{day.isoformat()}_{DECISION_TIME:%H-%M}",
        "asset": asset["display_name"], "price": price, "trend": trend,
        "support": support, "resistance": resistance, "bias": bias, "confidence": confidence,
        "bullish_score": bull, "bearish_score": bear,
        "risk_event_score": bias_result["risk_event_score"],
        "decision_status": decision, "setup_quality": score["quality"], "setup_score": score["score"],
        "flat_threshold": asset["flat_threshold"],
        "entry_price": ee["entry_price"] if ee["entry_price"] is not None else "",
        "stop_loss": ee["stop_loss"] if ee["stop_loss"] is not None else "",
        "take_profit": ee["take_profit"] if ee["take_profit"] is not None else "",
        "risk_reward": ee["risk_reward"] if ee["risk_reward"] is not None else "",
        "atr": atr if atr is not None else "", "stop_method": ee.get("stop_method") or "",
        "entry_type": ee.get("entry_type") or "",
        "rsi": technical["rsi"] if technical["rsi"] is not None else "",
        "macd_signal": technical["macd_signal"] or "",
        "triggered_signals": bias_result["triggered_signals"] or "",
        "notes": ("backtest: live-parity 1h, OANDA mid" if isinstance(hourly, OandaCandles)
                  else "backtest: live-parity 1h"),
    })
    return row


def grade_row(row, asset, hourly, T):
    """
    Grades a lab row the way the live grader grades the same market:
      - Yahoo assets: 1h/4h/1d (and 5d for trades open at 1d), exactly as
        check_results.py does, plus the trade result on the one price series;
      - the 6 OANDA markets (fix plan G2): only the 1d direction diagnostic (on
        mid), and the trade result on bid/ask with costs.
    """
    oanda = isinstance(hourly, OandaCandles)
    stock_like = asset.get("market_type") in ("Stock", "ETF")
    lookup = price_at_or_after if stock_like else price_nearest
    for tf, hours in ((("1d", 24),) if oanda else (("1h", 1), ("4h", 4), ("1d", 24))):
        target = T + hours * HOUR
        price = lookup(hourly, target)
        if price is None:
            _mark_ungraded(row, tf)
            continue
        path = hourly.path(T, target) if row.get("entry_price") != "" else []
        update_result_for_timeframe(row, price, tf, path)
    if not oanda and row.get("entry_result_1d") == "Entry Hit, Open":
        target = T + 5 * DAY
        price = lookup(hourly, target)
        if price is None:
            _mark_ungraded(row, "5d")
        else:
            update_result_for_timeframe(row, price, "5d", hourly.path(T, target))
    grade_trade(row, hourly, T)


def trade_window_end(T):
    """Close of the 5th trading day after the decision day - when live orders expire (21:00 UTC)."""
    from oanda_bridge import order_expiry_time
    day = datetime.fromtimestamp(T, NEW_YORK).date()
    return int(order_expiry_time(day.isoformat(), TRADE_DAYS).timestamp())


def grade_trade(row, hourly, T):
    """
    How the setup would have ended as a real trade over the one window (fix
    plans B2 / G2): from the decision to 21:00 UTC on the 5th trading day. On
    OANDA candles the order is walked on bid/ask with estimated financing
    (grading.grade_trade_sides); on Yahoo candles on the one series, no costs.
    """
    end = trade_window_end(T)
    row["trade_start"], row["trade_window_end"] = utc_text(T), utc_text(end)
    row["trade_start_source"] = "lab 12:00 New York"
    if row.get("entry_price") in ("", None) or row.get("bias") not in ("Bullish", "Bearish"):
        row["trade_result"] = "No Trade Setup"
        return
    entry, stop, target = float(row["entry_price"]), float(row["stop_loss"]), float(row["take_profit"])
    if isinstance(hourly, OandaCandles) and hourly.has_sides:
        row.update(grade_trade_sides(hourly.path_sides(T, end), row["bias"], entry, stop, target,
                                     getattr(hourly, "financing", None)))
        return
    outcome, exit_price = walk_trade(hourly.path(T, end), row["bias"], entry, stop, target)
    row["trade_result"] = outcome
    row["cost_model"] = COST_MODEL_NONE
    if exit_price is not None:
        r = realized_r(row["bias"], entry, stop, exit_price)
        row["trade_exit_price"] = round(exit_price, 6)
        row["trade_r_gross"] = row["trade_r"] = round(r, 4)


# ---------------------------------------------------------------------------
# Per-asset run
# ---------------------------------------------------------------------------

def run_asset(asset, hourly, daily, cot_series, entry_params, first_day=None, last_day=None, geometry=None):
    """Yields graded rows for every weekday the asset's market was open at 12:00 New York time."""
    if not hourly.start:
        return
    data_start = datetime.fromtimestamp(hourly.start[0], NEW_YORK).date() + timedelta(days=21)
    data_end = hourly.start[-1] + HOUR
    day = max(first_day or data_start, data_start)
    end = last_day or datetime.fromtimestamp(data_end, NEW_YORK).date()
    while day <= end:
        if day.weekday() >= 5:
            # live runs Monday-Friday only (run_guard skips weekends since fix plan F2);
            # OANDA's oldest data also has stray weekend candles that would look "open"
            day += timedelta(days=1)
            continue
        T = decision_epoch(day)
        # the whole grading window must exist: 5 trading days (B2) and the +5-day check
        if max(trade_window_end(T), T + 5 * DAY + 4 * HOUR) <= data_end:
            row = build_row(asset, day, hourly, daily, cot_series, entry_params, geometry)
            if row is not None:
                grade_row(row, asset, hourly, T)
                yield row
        day += timedelta(days=1)


def fetch_history(asset, client=None, verbose=False):
    """
    (hourly, daily, cot) for one asset. The 6 OANDA markets: every OANDA 1h and
    daily candle since the start of OANDA's history (cached, see
    pipeline/oanda_data.py), with bid/ask and financing rates. Other assets:
    max Yahoo 1h history (~730 days) and 3 years of daily candles.
    """
    from pipeline import oanda_data
    if oanda_data.is_oanda_asset(asset["display_name"]):
        client = client or oanda_data.OandaClient()
        hourly, daily = oanda_data.load_history(oanda_data.OANDA_INSTRUMENTS[asset["display_name"]],
                                                client, verbose=verbose, backfill=True)
        return hourly, daily, get_historical_cot_series(asset["display_name"])
    import yfinance as yf
    t = yf.Ticker(asset["yahoo_symbol"])
    hourly = Candles.from_frame(t.history(period="730d", interval="1h"))
    daily = DailyCandles.from_frame(t.history(period="3y", interval="1d"))
    cot = get_historical_cot_series(asset["display_name"])     # [] for assets without COT data
    return hourly, daily, cot


def mode_of(asset):
    return ASSET_SIGNAL_MODE.get(asset["display_name"], asset.get("signal_mode", "stock"))
