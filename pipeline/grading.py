"""
Shared grading logic used by both live trades (result_checker.py) and the
historical simulation (parity_backtester.py) — and read by self_trainer.py when it
grades individual signals. Used to be implemented separately in each file;
consolidated here so the two can't silently diverge again.
"""


def effective_threshold(flat_threshold, price):
    """
    Floors flat_threshold at 0.2% of price, so a move has to be meaningful
    relative to the asset's current price before it counts as a real
    directional signal — a fixed dollar value picked when prices were lower
    becomes meaningless once an asset's price has moved a lot (e.g. Gold
    nearly doubling) without this floor.
    """
    return max(flat_threshold, price * 0.002)


def walk_entry_stop_target(candles, direction, entry, stop, target):
    """
    Walks candles in order and checks, IN ORDER, whether the entry was
    touched and — only after entry — whether the stop or target was touched.
    This is how a real trade plays out.

    The stop is checked on every candle including the one that first
    triggers entry, and stop wins any candle where both stop and target
    are touched (never credit an ambiguous win). This matters most on the
    backtester's daily candles: a candle whose low fills a long entry can
    still crash through the stop later the same day, and skipping the
    stop check on that candle would silently grant a full day of
    stop-immunity the live (intraday) engine never gets.

    candles: iterable of objects with "high" and "low" keys.
    direction: "Bullish" (long) or "Bearish" (short).

    Returns (hit_entry, hit_stop, hit_target) as booleans.
    """
    hit_entry = hit_stop = hit_target = False

    for c in candles:
        hi, lo = c["high"], c["low"]

        if not hit_entry:
            if direction == "Bullish" and lo <= entry:
                hit_entry = True
            elif direction == "Bearish" and hi >= entry:
                hit_entry = True
            else:
                continue

        if direction == "Bullish":
            stop_touched   = lo <= stop
            target_touched = hi >= target
        else:
            stop_touched   = hi >= stop
            target_touched = lo <= target

        if stop_touched:           # stop wins ambiguous candles, including the entry candle
            hit_stop = True
            break
        if target_touched:
            hit_target = True
            break

    return hit_entry, hit_stop, hit_target


def walk_trade_detail(candles, direction, entry, stop, target, entry_side=None, exit_side=None):
    """
    The one trade walker (fix plan B2; sides added in G2, 2026-11-15). Every
    trade result - lab, live grading, mid or bid/ask - comes from here:

      - the limit entry fills on the first candle that touches it;
      - from the entry candle on, the stop is checked on every candle, and the
        stop wins a candle where both stop and target are touched;
      - a stop hit at a gap (the candle OPENS beyond the stop, after the entry
        candle) exits at that open, as a real stop order would;
      - a trade still open at the end of the window exits at the last close
        ("Time Exit"), so every filled trade gets a real result.

    entry_side / exit_side: None = use each candle as it is (one price series,
    e.g. mid). Otherwise the key of the sub-dict to use, e.g. "ask" / "bid":
    candles then look like {"bid": {...}, "ask": {...}, "start": ...}.

    Returns {"outcome", "exit_price", "fill_index", "exit_index"}; outcome is
    "Not Filled", "Stopped Out", "Target Hit" or "Time Exit"; exit_price and the
    indexes are None when not filled.
    """
    def ent(c):
        return c[entry_side] if entry_side else c

    def ext(c):
        return c[exit_side] if exit_side else c

    fill_index = None
    candles = list(candles)
    for i, c in enumerate(candles):
        if fill_index is None:
            e = ent(c)
            if (direction == "Bullish" and e["low"] <= entry) or (direction == "Bearish" and e["high"] >= entry):
                fill_index = i
            else:
                continue
        x = ext(c)
        hi, lo, op = x["high"], x["low"], x.get("open")
        entry_candle = i == fill_index
        if direction == "Bullish":
            stop_touched, target_touched = lo <= stop, hi >= target
            gapped = op is not None and not entry_candle and op < stop
        else:
            stop_touched, target_touched = hi >= stop, lo <= target
            gapped = op is not None and not entry_candle and op > stop
        if stop_touched:
            return {"outcome": "Stopped Out", "exit_price": op if gapped else stop,
                    "fill_index": fill_index, "exit_index": i}
        if target_touched:
            return {"outcome": "Target Hit", "exit_price": target, "fill_index": fill_index, "exit_index": i}
    if fill_index is None:
        return {"outcome": "Not Filled", "exit_price": None, "fill_index": None, "exit_index": None}
    return {"outcome": "Time Exit", "exit_price": ext(candles[-1])["close"],
            "fill_index": fill_index, "exit_index": len(candles) - 1}


def walk_trade(candles, direction, entry, stop, target):
    """
    How a trade ENDED over a fixed window, on one price series (mid, or Yahoo).
    See walk_trade_detail for the rules. Returns (outcome, exit_price).

    candles: dicts with "high", "low", "close" and optionally "open".
    """
    d = walk_trade_detail(candles, direction, entry, stop, target)
    return d["outcome"], d["exit_price"]


def order_sides(direction):
    """
    (entry_side, exit_side) for a real order: a long BUYS at the ask and SELLS
    (stop / target / close) at the bid; a short sells at the bid, buys back at the ask.
    """
    return ("ask", "bid") if direction == "Bullish" else ("bid", "ask")


def walk_trade_sides(candles, direction, entry, stop, target):
    """walk_trade_detail on bid/ask candles, as OANDA fills orders. The spread is in the result."""
    entry_side, exit_side = order_sides(direction)
    return walk_trade_detail(candles, direction, entry, stop, target, entry_side, exit_side)


# ---------------------------------------------------------------------------
# Financing (fix plan G2): an ESTIMATE, from OANDA's published rates
# ---------------------------------------------------------------------------
#
# OANDA charges (or pays) financing on positions held through the daily
# rollover at 17:00 New York time:
#     cost = units x price x annual rate / 365 x days charged
# where "days charged" depends on the weekday of the rollover (FX and metals:
# Wednesday counts 3 for the weekend, Saturday/Sunday 0; oil CFD: 1 every day)
# and the rate is the instrument's longRate or shortRate (negative = you pay).
# In R (units of the planned risk units x |entry - stop|) the units cancel:
#     financing R = rate / 365 x days charged x entry / |entry - stop|
# The estimate uses TODAY's rates for every trade, including old lab trades
# (real rates moved with interest rates over the years), so treat it as an
# order of magnitude, not an exact cost.

ROLLOVER_HOUR_NY = 17


def rollovers_between(t0, t1):
    """New York 17:00 rollover moments (UTC epoch seconds) in (t0, t1]."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    ny = ZoneInfo("America/New_York")
    out = []
    day = datetime.fromtimestamp(t0, ny).date()
    while True:
        moment = datetime(day.year, day.month, day.day, ROLLOVER_HOUR_NY, tzinfo=ny)
        ts = int(moment.timestamp())
        if ts > t1:
            return out
        if ts > t0:
            out.append((ts, moment.weekday()))
        day += timedelta(days=1)


def financing_r(direction, entry, stop, fill_ts, exit_ts, rates):
    """
    Estimated financing in R for a position held from fill_ts to exit_ts (UTC
    epoch seconds). `rates`: {"long": annual rate, "short": annual rate,
    "days": {weekday 0=Mon..6: days charged}}. Negative = a cost. None if unknown.
    """
    risk = abs(entry - stop)
    if not rates or not risk or fill_ts is None or exit_ts is None:
        return None
    rate = rates["long"] if direction == "Bullish" else rates["short"]
    days = sum(rates["days"].get(wd, 1) for _, wd in rollovers_between(fill_ts, exit_ts))
    return rate / 365 * days * entry / risk


# ---------------------------------------------------------------------------
# Trade-result columns (lab rows in backtest_log.csv and live rows in trade_log.csv)
# ---------------------------------------------------------------------------

TRADE_COLUMNS = [
    "trade_start",        # when the 5-trading-day window starts (UTC): order placement live, 12:00 NY in the lab
    "trade_start_source", # live: "order placed" / "bridge checked (...)" / "row logged"; lab: "lab 12:00 New York"
    "trade_window_end",   # 21:00 UTC on the 5th trading day: order expiry = auto-close = end of grading
    "trade_result",       # No Trade Setup / Not Filled / Target Hit / Stopped Out / Time Exit
    "trade_fill_time", "trade_exit_time",   # UTC, start of the candle where it happened
    "trade_exit_price",
    "trade_r_gross",      # R on mid prices, no costs
    "trade_spread_r",     # what walking on bid/ask instead of mid changed in THIS trade (often 0)
    "trade_spread_at_fill_r",  # the bid/ask spread when it filled / planned risk: the typical cost per trade
    "trade_financing_r",  # estimated overnight financing (negative = cost)
    "trade_r",            # R after every cost the cost_model includes: the money number
    "cost_model",
]
COST_MODEL_OANDA = "OANDA bid/ask + est. financing"
COST_MODEL_NO_FINANCING = "OANDA bid/ask, financing unknown"
COST_MODEL_NONE = "none (one price series)"


def utc_text(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if ts is not None else ""


def grade_trade_sides(path, direction, entry, stop, target, rates=None, candle_seconds=3600):
    """
    Trade-result columns for one setup from an OANDA bid/ask path (a list of
    {"start", "mid", "bid", "ask"} candles covering the trade window).
      - the trade itself (fill, stop, target, gap, time exit) is walked on the
        sides a real order uses (walk_trade_sides), so the spread is included;
      - trade_r_gross repeats the walk on mid prices, and trade_spread_r is the
        difference. With limit and stop orders the spread doesn't change the
        fill PRICE (orders fill at their level); it changes WHEN they trigger:
        a long fills only when the ASK reaches the entry and exits when the
        BID reaches the stop / target, i.e. price has to travel half a spread
        further each way. So per trade trade_spread_r is usually 0 and now and
        then a whole outcome; on average it costs about trade_spread_at_fill_r
        (one full spread / risk) per trade;
      - financing is estimated from `rates` (see financing_r) between the fill
        candle and the exit (an exit at the window end counts to its close).
    Does not set trade_start / trade_window_end.
    """
    out = {c: "" for c in TRADE_COLUMNS if c not in ("trade_start", "trade_start_source", "trade_window_end")}
    real = walk_trade_sides(path, direction, entry, stop, target)
    out["trade_result"] = real["outcome"]
    out["cost_model"] = COST_MODEL_OANDA if rates else COST_MODEL_NO_FINANCING
    if real["fill_index"] is None:
        return out
    gross = walk_trade_detail([c["mid"] for c in path], direction, entry, stop, target)
    r_real = realized_r(direction, entry, stop, real["exit_price"])
    r_gross = realized_r(direction, entry, stop, gross["exit_price"]) if gross["fill_index"] is not None else r_real
    fill_ts = path[real["fill_index"]]["start"]
    exit_ts = path[real["exit_index"]]["start"]
    if real["outcome"] == "Time Exit":
        exit_ts += candle_seconds
    fin = financing_r(direction, entry, stop, fill_ts, exit_ts, rates)
    out.update({
        "trade_fill_time": utc_text(fill_ts),
        "trade_exit_time": utc_text(exit_ts),
        "trade_exit_price": round(real["exit_price"], 6),
        "trade_r_gross": round(r_gross, 4),
        "trade_spread_r": round(r_real - r_gross, 4),
        "trade_spread_at_fill_r": round((path[real["fill_index"]]["ask"]["close"]
                                         - path[real["fill_index"]]["bid"]["close"]) / abs(entry - stop), 4),
        "trade_financing_r": round(fin, 4) if fin is not None else "",
        "trade_r": round(r_real + (fin or 0.0), 4),
    })
    return out


def realized_r(direction, entry, stop, exit_price):
    """Result in multiples of the planned risk |entry - stop| (+1.0 = made what was risked)."""
    risk = abs(entry - stop)
    if not risk or exit_price is None:
        return None
    move = exit_price - entry if direction == "Bullish" else entry - exit_price
    return move / risk
