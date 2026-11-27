def generate_market_score(bias, confidence, trend, risks, price, support, resistance,
                          signal_strength=None):
    """
    signal_strength = abs(bullish_score - bearish_score) from the bias engine.
    Differentiates a setup backed by 4 agreeing signals from one backed by a
    single weak signal — without it, scores cluster around the same value.
    """
    score = 50
    reasons = []

    # Confidence scoring
    if confidence == "High":
        score += 20
        reasons.append("High confidence improves setup quality.")
    elif confidence == "Medium":
        score += 10
        reasons.append("Medium confidence gives some support to the setup.")
    else:
        score -= 15
        reasons.append("Low confidence weakens the setup.")

    # Signal strength — how decisively one side outweighs the other
    if signal_strength is not None:
        if signal_strength >= 3:
            score += 10
            reasons.append("Strong signal margin — one direction clearly dominates.")
        elif signal_strength >= 2:
            score += 6
            reasons.append("Decent signal margin in one direction.")
        elif signal_strength >= 1:
            score += 2
            reasons.append("Mild signal margin — direction only slightly favored.")
        else:
            score -= 6
            reasons.append("Signals nearly balanced — no real directional edge.")

    # Bias/trend alignment
    if bias == "Bullish" and trend == "Up":
        score += 20
        reasons.append("Bullish bias aligns with upward trend.")
    elif bias == "Bearish" and trend == "Down":
        score += 20
        reasons.append("Bearish bias aligns with downward trend.")
    elif bias == "Neutral":
        score -= 15
        reasons.append("Neutral bias — no clear directional signal.")
    elif trend in ("Neutral", "Unknown"):
        score -= 8
        reasons.append("Trend is sideways or unavailable — no momentum confirmation.")
    else:
        score -= 20
        reasons.append("Bias conflicts with current trend direction.")

    # Risk penalty
    risk_count = len(risks)

    if risk_count >= 4:
        score -= 15
        reasons.append("Multiple risk factors reduce setup quality.")
    elif risk_count >= 2:
        score -= 8
        reasons.append("Some risk factors are present.")

    # Support/resistance location
    distance_to_support = price - support
    distance_to_resistance = resistance - price

    if distance_to_support <= 0 or distance_to_resistance <= 0:
        score -= 10
        reasons.append("Price is outside the detected support/resistance range.")
    elif distance_to_support < distance_to_resistance:
        reasons.append("Price is closer to support than resistance.")
    else:
        reasons.append("Price is closer to resistance than support.")

    # Keep score inside 0-100
    score = max(10, min(100, score))

    if score >= 75:
        quality = "Strong"
    elif score >= 55:
        quality = "Moderate"
    elif score >= 35:
        quality = "Weak"
    else:
        quality = "Poor"

    return {
        "score": score,
        "quality": quality,
        "reasons": reasons
    }