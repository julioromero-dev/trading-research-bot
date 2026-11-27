def generate_entry_exit(bias, confidence, trend, price, support, resistance, asset, atr=None, entry_params=None,
                        geometry=None, daily_atr=None):
    """
    Calculates entry price, stop loss, take profit, and risk/reward ratio
    based on bias, price location, support and resistance.

    entry_params (optional): per-asset-class learned parameters
        {"zone_threshold": float, "stop_multiplier": float}
    Falls back to the hardcoded defaults (2.0 / 1.5) when None.

    geometry (optional): Phase C switches from strategy_config.json (see
    pipeline/strategy_config.py); None or all-null = the original geometry.
    daily_atr: daily ATR(14), needed by the switches that use it.
    """
    geometry = geometry or {}
    max_daily_atr = geometry.get("no_backwards_max_daily_atr")

    market_type = asset.get("market_type", "Custom")
    flat_threshold = asset.get("flat_threshold", 1.0)

    # Learned (or default) entry parameters
    if entry_params is None:
        entry_params = {}
    zone_threshold  = entry_params.get("zone_threshold", 2.0)
    stop_multiplier = entry_params.get("stop_multiplier", 1.5)

    # Stop distance: stop_multiplier x ATR when available — places stop far
    # enough beyond the key level to survive real volatility without getting
    # picked off by normal candle noise. Falls back to flat_threshold if ATR
    # fetch failed.
    if atr and atr > 0:
        stop_dist  = round(atr * stop_multiplier, 6)
        entry_dist = round(atr * 0.25, 6)   # P3: breathes with volatility, not a grading constant
    else:
        stop_dist  = round(flat_threshold * stop_multiplier, 6)
        entry_dist = stop_dist
    stop_method = f"ATR×{stop_multiplier} ({round(atr,4)})" if (atr and atr > 0) else "flat threshold"
    result = {
        "entry_price": None,
        "stop_loss": None,
        "take_profit": None,
        "risk_reward": None,
        "direction": None,
        "stop_method": stop_method,
        "entry_type": None,
        "note": ""
    }

    # C2 (Phase C): stop on the same timeframe as the daily support/resistance
    # levels — level -/+ M x DAILY ATR instead of stop_multiplier x hourly ATR.
    stop_daily_mult = geometry.get("stop_daily_atr_mult")
    if stop_daily_mult is not None:
        if not daily_atr or daily_atr <= 0:
            result["note"] = "No trade — daily ATR unavailable for the daily-ATR stop."
            return result
        stop_dist = round(daily_atr * stop_daily_mult, 6)
        result["stop_method"] = f"daily ATR×{stop_daily_mult} ({round(daily_atr, 4)})"

    # No trade conditions
    if bias == "Neutral":
        result["note"] = "No trade — no clear directional bias."
        return result

    # trend is only ever meaningful as "Up"/"Down"/"Neutral" — anything else
    # (e.g. "Unknown" from a failed trend fetch) must not produce a
    # directional setup, or this engine and generate_trade_idea.py (which
    # defaults to "Wait" for any trend outside that set) end up disagreeing:
    # a full entry/stop/target printed under a "Wait" decision status.
    if trend not in ("Up", "Down", "Neutral"):
        result["note"] = f"No trade — trend data unavailable or invalid ({trend!r})."
        return result

    if bias == "Bullish" and trend == "Down":
        result["note"] = "No trade — bullish bias conflicts with downward trend."
        return result

    if bias == "Bearish" and trend == "Up":
        result["note"] = "No trade — bearish bias conflicts with upward trend."
        return result

    # C1 (Phase C): no "backwards" setups. Only take a long when price is
    # already near support (a short: near resistance), measured in DAILY ATR —
    # otherwise the entry waits far away while the target sits next to price.
    if max_daily_atr is not None:
        if not daily_atr or daily_atr <= 0:
            result["note"] = "No trade — daily ATR unavailable for the no-backwards rule."
            return result
        distance = (price - support) if bias == "Bullish" else (resistance - price)
        level = "support" if bias == "Bullish" else "resistance"
        if distance > max_daily_atr * daily_atr:
            result["note"] = (f"No trade — price is {distance / daily_atr:.1f} daily ATRs from {level} "
                              f"(no-backwards rule: max {max_daily_atr}).")
            return result

    # Degenerate range guard: if the S/R range is narrower than the entry
    # buffer, entry would land at or beyond the target (inverted trade).
    # Stops are allowed to extend beyond the range — that's intentional.
    if (resistance - support) <= entry_dist:
        result["note"] = "No trade — support/resistance range too narrow for a valid entry."
        return result

    # Zone threshold: if price is within this many ATRs of the key S/R level,
    # enter near current price instead of waiting at the boundary.
    # This fixes the fill-rate problem where limit entries at S/R never trigger
    # because price is already sitting in the entry zone.
    zone_atr = zone_threshold if (atr and atr > 0) else None

    if bias == "Bullish":
        result["direction"] = "Long"

        stop   = round(support - stop_dist, 6)
        target = round(resistance - (atr * 0.5 if atr and atr > 0 else flat_threshold * 0.5), 6)

        dist_to_support = price - support
        in_zone = zone_atr is not None and dist_to_support <= zone_atr * atr
        result["entry_type"] = "zone" if in_zone else "limit"

        if in_zone:
            # Price is near support — enter close to current price with a small pullback buffer
            entry = round(price - entry_dist, 6)
            result["note"] = "Price is near support zone — zone entry, trigger on slight pullback."
        else:
            # Price is far from support — wait for pullback (original behaviour)
            entry = round(support + entry_dist, 6)
            if dist_to_support > (resistance - support) * 0.6:
                result["note"] = "Price is already deep into the range — wait for a pullback to the entry zone."
            else:
                result["note"] = "Look for entry near support. Wait for price to pull back before entering."

        result["entry_price"] = entry
        result["stop_loss"]   = stop
        result["take_profit"] = target

    elif bias == "Bearish":
        result["direction"] = "Short"

        stop   = round(resistance + stop_dist, 6)
        target = round(support + (atr * 0.5 if atr and atr > 0 else flat_threshold * 0.5), 6)

        dist_to_resistance = resistance - price
        in_zone = zone_atr is not None and dist_to_resistance <= zone_atr * atr
        result["entry_type"] = "zone" if in_zone else "limit"

        if in_zone:
            # Price is near resistance — enter close to current price with a small bounce buffer
            entry = round(price + entry_dist, 6)
            result["note"] = "Price is near resistance zone — zone entry, trigger on slight bounce."
        else:
            # Price is far from resistance — wait for rally (original behaviour)
            entry = round(resistance - entry_dist, 6)
            if dist_to_resistance > (resistance - support) * 0.6:
                result["note"] = "Price is already deep into the range — wait for a rally to the entry zone."
            else:
                result["note"] = "Look for entry near resistance. Wait for price to push up before shorting."

        result["entry_price"] = entry
        result["stop_loss"]   = stop
        result["take_profit"] = target

    # Calculate risk/reward
    if result["entry_price"] and result["stop_loss"] and result["take_profit"]:
        risk = abs(result["entry_price"] - result["stop_loss"])
        reward = abs(result["take_profit"] - result["entry_price"])

        # C3 (Phase C): reward:risk sanity cap — pull the target in to K x risk.
        max_rr = geometry.get("max_reward_risk")
        if risk > 0 and max_rr is not None and reward / risk > max_rr:
            sign = 1 if result["direction"] == "Long" else -1
            result["take_profit"] = round(result["entry_price"] + sign * max_rr * risk, 6)
            reward = abs(result["take_profit"] - result["entry_price"])
            result["note"] += f" Target pulled in to {max_rr}:1 (reward:risk cap)."

        if risk > 0:
            rr = round(reward / risk, 2)
            result["risk_reward"] = rr
            # P5: kill setups with negative expectancy — below 1:1 is not worth taking
            if rr < 1.0:
                result["entry_price"] = None
                result["stop_loss"]   = None
                result["take_profit"] = None
                result["risk_reward"] = None
                result["direction"]   = None
                result["entry_type"]  = None
                result["note"] = f"No trade — risk/reward is {rr}:1 (below minimum 1:1)."
        else:
            result["risk_reward"] = None

    return result


def format_entry_exit_for_report(ee):
    """Formats the entry/exit data for the research report."""
    if ee["entry_price"] is None:
        return f"No Trade Setup\nReason: {ee['note']}"

    direction = ee["direction"] or "—"
    rr = f"1:{ee['risk_reward']}" if ee["risk_reward"] else "—"

    lines = [
        f"Direction: {direction}",
        f"Entry Price: {ee['entry_price']}",
        f"Stop Loss: {ee['stop_loss']}  (stop method: {ee.get('stop_method','—')})",
        f"Take Profit: {ee['take_profit']}",
        f"Risk/Reward: {rr}",
        f"Note: {ee['note']}"
    ]
    return "\n".join(lines)
