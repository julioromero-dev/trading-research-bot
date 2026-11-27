def _ema_series(values, period):
    """Returns a list of EMA values starting from the first full period."""
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    ema = sum(values[:period]) / period
    result = [ema]
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
        result.append(ema)
    return result


def calculate_rsi(closes, period=14):
    """Standard RSI using Wilder's smoothing. Returns float or None."""
    if len(closes) < period + 1:
        return None

    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains  = [max(c, 0) for c in changes]
    losses = [max(-c, 0) for c in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)


def calculate_macd(closes):
    """
    Standard MACD (12/26/9). Returns (macd_val, signal_val, histogram, direction).
    direction is 'Bullish', 'Bearish', or 'Neutral'. Returns Nones on failure.
    """
    if len(closes) < 35:
        return None, None, None, "Unknown"

    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)

    ema12_aligned = ema12[-len(ema26):]
    macd_series = [e12 - e26 for e12, e26 in zip(ema12_aligned, ema26)]

    if len(macd_series) < 9:
        return None, None, None, "Unknown"

    signal_series = _ema_series(macd_series, 9)

    macd_val   = macd_series[-1]
    signal_val = signal_series[-1]
    histogram  = macd_val - signal_val

    if macd_val > signal_val:
        direction = "Bullish"
    elif macd_val < signal_val:
        direction = "Bearish"
    else:
        direction = "Neutral"

    return round(macd_val, 6), round(signal_val, 6), round(histogram, 6), direction


def interpret_rsi(rsi):
    if rsi is None:
        return "Unknown"
    if rsi >= 70:
        return "Overbought"
    if rsi <= 30:
        return "Oversold"
    if rsi >= 50:
        return "Bullish territory"
    return "Bearish territory"


def generate_technical_context(price, support, resistance, trend, closes=None):
    technical = {}

    distance_to_support    = round(price - support, 4)
    distance_to_resistance = round(resistance - price, 4)

    technical["distance_to_support"]    = distance_to_support
    technical["distance_to_resistance"] = distance_to_resistance

    if distance_to_support < distance_to_resistance:
        price_location = "Closer to support"
    elif distance_to_resistance < distance_to_support:
        price_location = "Closer to resistance"
    else:
        price_location = "Middle of range"

    technical["price_location"] = price_location

    if trend == "Up" and price_location == "Closer to support":
        technical["technical_read"]  = "Price is trending up while sitting closer to support."
        technical["chart_warning"]   = "Watch for a possible bounce, but wait for confirmation."
    elif trend == "Up" and price_location == "Closer to resistance":
        technical["technical_read"]  = "Price is trending up but approaching resistance."
        technical["chart_warning"]   = "Avoid chasing longs directly into resistance."
    elif trend == "Down" and price_location == "Closer to support":
        technical["technical_read"]  = "Price is trending down and moving toward support."
        technical["chart_warning"]   = "Avoid shorting directly into support unless support breaks."
    elif trend == "Down" and price_location == "Closer to resistance":
        technical["technical_read"]  = "Price is trending down after being closer to resistance."
        technical["chart_warning"]   = "Watch for rejection or continuation lower."
    else:
        technical["technical_read"]  = "Price action is unclear or range-bound."
        technical["chart_warning"]   = "Wait for clearer direction before making a decision."

    # RSI
    rsi = calculate_rsi(closes) if closes else None
    technical["rsi"]        = rsi
    technical["rsi_signal"] = interpret_rsi(rsi)

    # MACD
    macd_val, signal_val, histogram, macd_direction = (
        calculate_macd(closes) if closes else (None, None, None, "Unknown")
    )
    technical["macd_value"]     = macd_val
    technical["macd_signal_val"] = signal_val
    technical["macd_histogram"] = histogram
    technical["macd_signal"]    = macd_direction

    return technical
