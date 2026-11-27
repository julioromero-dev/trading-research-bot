def generate_risk_notes(bias, confidence, trend, all_text):
    """
    Returns a list of genuine risk warnings. Each trigger requires a
    directional or action phrase — not just a financial word being present.
    This stops "yield" or "dollar" appearing in routine headlines from
    adding a false risk penalty to every single run.
    """
    all_text = all_text.lower()
    risks = []

    # Yield risk — yields must be actively moving higher
    yield_risk = [
        "yields rise", "yields surge", "yields spike", "yields climb",
        "yields jump", "yields higher", "yield near high", "yield spike",
        "bond selloff", "treasury sell-off", "treasury selloff",
        "poor auction", "weak auction",
    ]
    if any(p in all_text for p in yield_risk):
        risks.append("Treasury yields are rising — may pressure risk assets.")

    # Dollar risk — dollar must be actively strengthening
    dollar_risk = [
        "dollar strengthens", "dollar rises", "dollar rallies",
        "strong dollar", "dollar surges", "dollar climbs", "dxy higher",
        "dollar at multi", "dollar hits high",
    ]
    if any(p in all_text for p in dollar_risk):
        risks.append("US dollar is strengthening — may weigh on commodities and risk assets.")

    # Inflation risk — data must be surprising to the upside
    inflation_risk = [
        "inflation hotter", "cpi beat", "inflation surges", "inflation accelerates",
        "inflation higher than expected", "core inflation rises", "pce hotter",
        "hotter than expected inflation", "inflation jumps",
    ]
    if any(p in all_text for p in inflation_risk):
        risks.append("Inflation came in hotter than expected — raises rate hike risk.")

    # Geopolitical — only specific escalation language
    geo_risk = [
        "escalation", "conflict escalates", "military action", "sanctions imposed",
        "ceasefire breaks", "troops deployed", "nuclear threat", "airstrike",
    ]
    if any(p in all_text for p in geo_risk):
        risks.append("Geopolitical escalation detected — may cause sudden safe haven flows.")

    # Structural trade warnings — always valid when present
    if bias == "Bullish" and trend == "Down":
        risks.append("Bullish bias conflicts with downward trend — higher chance of being wrong.")

    if bias == "Bearish" and trend == "Up":
        risks.append("Bearish bias conflicts with upward trend — higher chance of being wrong.")

    if confidence == "Low":
        risks.append("Low confidence — reduce size or skip this setup.")

    if not risks:
        risks.append("No major risks detected.")

    return risks
