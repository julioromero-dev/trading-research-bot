def generate_trade_idea(
    bias,
    confidence,
    trend,
    price,
    support,
    resistance
):
    idea = {}

    idea["research_direction"] = bias

    # Distance calculations
    distance_to_support = round(price - support, 2)
    distance_to_resistance = round(resistance - price, 2)

    # Default values
    decision = "Wait"
    reason = "Conditions are mixed."
    confirmation = "Wait for stronger confirmation."
    invalidation = "Market structure weakens further."

    # Strong bullish alignment
    if bias == "Bullish" and trend == "Up":
        decision = "Watch Long Setup"
        reason = "Bullish bias aligns with upward trend."
        confirmation = "Price continues holding above support."
        invalidation = "Break below support."

    # Strong bearish alignment
    elif bias == "Bearish" and trend == "Down":
        decision = "Watch Short Setup"
        reason = "Bearish bias aligns with downward trend."
        confirmation = "Price continues rejecting resistance."
        invalidation = "Break above resistance."

    # Ranging / neutral trend — valid range setups
    elif bias == "Bullish" and trend == "Neutral":
        decision = "Watch Long Setup"
        reason = "Bullish bias in ranging market — range breakout or bounce off support."
        confirmation = "Price holds above support and pushes toward resistance."
        invalidation = "Break below support."

    elif bias == "Bearish" and trend == "Neutral":
        decision = "Watch Short Setup"
        reason = "Bearish bias in ranging market — range breakout or rejection at resistance."
        confirmation = "Price rejects resistance and pushes toward support."
        invalidation = "Break above resistance."

    # Mixed conditions — trend directly opposes bias
    elif bias == "Bullish" and trend == "Down":
        decision = "Wait"
        reason = "Bullish macro conditions conflict with bearish price trend."
        confirmation = "Price reclaims momentum or bounces from support."
        invalidation = "Continued downside with stronger bearish momentum."

    elif bias == "Bearish" and trend == "Up":
        decision = "Wait"
        reason = "Bearish macro conditions conflict with bullish price trend."
        confirmation = "Price loses momentum near resistance."
        invalidation = "Continued upside breakout."

    # Low confidence — keep directional setups but flag them clearly
    if confidence == "Low" and decision != "Wait":
        decision = decision + " (Low Conf)"
        confirmation = "Low confidence — reduce size or wait for confirmation before entering."

    idea["decision_status"] = decision
    idea["reason"] = reason
    idea["confirmation_needed"] = confirmation
    idea["invalidation"] = invalidation
    idea["distance_to_support"] = distance_to_support
    idea["distance_to_resistance"] = distance_to_resistance

    return idea