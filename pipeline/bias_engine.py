import json
import os

# In-memory cache for bias_weights.json — avoids re-reading/re-parsing the
# same file on every _load_weights() call. Invalidated by mtime, so an
# updated weights file (e.g. after train.py runs) is picked up automatically.
_weights_cache = {"mtime": None, "data": None}

# ===========================================================================
# SIGNAL LISTS — per asset type
# Each asset type only gets signals that genuinely affect it.
# This prevents "safe haven demand" adding bullish score to NVDA,
# or "opec cuts" being ignored for Oil.
# ===========================================================================

# Signal dicts: {canonical_name: [phrase variants that trigger it]}
# Canonical name is what gets logged to triggered_signals and trained on.
# Variants cast a wide net over real headline language.

# Gold / Silver — macro and dollar driven
PRECIOUS_BULLISH = {
    "safe haven":         ["safe haven", "safe-haven", "haven demand", "haven assets",
                           "haven buying", "haven flows", "haven appeal",
                           "flight to safety", "flight to gold", "risk aversion",
                           "seeking safety", "refuge"],
    "rate cut":           ["rate cut", "rate cuts", "cutting rates", "rates cut",
                           "cut rates", "rate reduction", "lower rates", "easing rates",
                           "fed cuts", "rates lower", "rate lower", "pivot"],
    "dovish fed":         ["dovish fed", "dovish", "fed pivot", "rate pause",
                           "pause hike", "pauses hike", "rates on hold", "fed hold",
                           "easing cycle", "less aggressive fed", "softer fed"],
    "dollar weakens":     ["dollar weakens", "dollar weakness", "weak dollar",
                           "dollar falls", "dollar drops", "dollar declines",
                           "dollar falling", "dollar fell", "dollar lower",
                           "dollar slides", "dollar slips", "dollar retreats",
                           "dollar selling", "dollar under pressure",
                           "dxy falls", "dxy drops", "dxy lower", "dxy declines"],
    "inflation cools":    ["inflation cools", "inflation cooling", "inflation eases",
                           "inflation slowing", "inflation slows", "inflation declined",
                           "cpi lower", "cpi eases", "cpi falls", "softer inflation",
                           "inflation relief", "inflation moderated", "disinflation",
                           "prices ease", "prices cool", "cooling inflation"],
    "yields fall":        ["yields fall", "yields ease", "yields drop",
                           "yield ease", "yield falls", "yield drops",
                           "treasury yields ease", "bond yields fall", "yields lower",
                           "falling yields", "yields decline", "yields retreat",
                           "rates ease", "rates fall"],
    "cot_crowded_short":  ["cot_crowded_short"],  # speculators extreme net short → contrarian bullish
}

PRECIOUS_BEARISH = {
    "strong dollar":      ["strong dollar", "dollar rises", "dollar strengthens",
                           "dollar surges", "dollar rallies", "dollar climbs",
                           "dollar strength", "dollar at high", "dxy rises",
                           "dxy higher", "dxy strengthens", "dxy rallies",
                           "dollar gains", "dollar advances"],
    "rate hike":          ["rate hike", "rate hikes", "hike rates", "rates rise",
                           "rate increase", "rate increases", "raising rates",
                           "tighter policy", "policy tightening", "rate lift",
                           "hikes expected", "rate lifted", "rates higher",
                           "higher rates", "rates rising"],
    "hawkish fed":        ["hawkish fed", "hawkish", "fed hawkish",
                           "aggressive fed", "fed tightening", "fed warns",
                           "higher for longer", "fed signals hike", "fed signals higher"],
    "yield spike":        ["yield spike", "yields surge", "yields rise",
                           "yield rises", "yields higher", "yields climb",
                           "yields jump", "yields soar", "bond selloff",
                           "treasury sell-off", "treasury selloff",
                           "poor auction", "weak auction", "yields at high",
                           "yields hit", "10-year rises", "10-year climbs"],
    "cot_crowded_long":   ["cot_crowded_long"],   # speculators extreme net long → contrarian bearish
}

# WTI Crude Oil — supply/demand and macro
OIL_BULLISH = {
    "opec cuts":          ["opec cuts", "opec cut", "supply cut", "output cut",
                           "production cut", "opec reduces", "opec trims",
                           "oil cuts", "cartel cuts"],
    "inventory draw":     ["inventory draw", "crude draw", "inventory decline",
                           "drawdown", "inventory decrease", "crude inventory falls",
                           "stockpiles fall", "stockpiles draw"],
    "demand rise":        ["demand surge", "demand increase", "demand growth",
                           "demand rises", "demand picking up", "demand recovery",
                           "demand increases", "demand up", "demand rebounds"],
    "supply disruption":  ["supply disruption", "pipeline disruption",
                           "production disruption", "supply threat", "supply concern",
                           "geopolitical risk oil", "war premium", "strait", "hormuz",
                           "bab el-mandeb", "houthis", "sanctions oil"],
    "dollar weakens":     ["dollar weakens", "dollar weakness", "weak dollar",
                           "dollar falls", "dollar drops", "dollar lower",
                           "dxy falls", "dxy drops"],
    "rate cut":           ["rate cut", "rate cuts", "dovish fed", "fed pivot",
                           "lower rates", "easing rates"],
    "cot_crowded_short":  ["cot_crowded_short"],  # speculators extreme net short → contrarian bullish
}

OIL_BEARISH = {
    "opec hikes":         ["opec hikes", "opec increase", "opec raise",
                           "supply increase", "output increase", "production increase",
                           "opec adds", "opec boosts", "more supply"],
    "inventory build":    ["inventory build", "crude build", "inventory increase",
                           "inventory rises", "stockpile increase", "stockpiles rise",
                           "crude surplus", "inventories build"],
    "demand weakness":    ["oversupply", "demand weakness", "demand falls",
                           "demand drop", "weak demand", "demand concern",
                           "demand destruction", "sluggish demand", "demand softens",
                           "demand slows", "demand contracts"],
    "recession fears":    ["recession fears", "recession risk", "recession warning",
                           "economic slowdown", "growth fears", "slowdown",
                           "contraction", "recessionary", "gdp falls", "gdp contracts"],
    "strong dollar":      ["strong dollar", "dollar rises", "dollar strengthens",
                           "dollar surges", "dxy rises", "dxy higher"],
    "rate hike":          ["rate hike", "rate hikes", "rates rise", "rate increase",
                           "hawkish fed", "higher rates"],
    "cot_crowded_long":   ["cot_crowded_long"],   # speculators extreme net long → contrarian bearish
}

# Crypto — sentiment and regulatory driven
CRYPTO_BULLISH = {
    "bitcoin etf":        ["bitcoin etf", "crypto etf", "btc etf", "spot etf",
                           "etf approval", "etf approved", "etf flows"],
    "institutional buy":  ["institutional buying", "institutional adoption",
                           "institutional interest", "institutional demand",
                           "fund buying", "whale buying", "large buyer",
                           "corporate buying", "treasury buy"],
    "regulatory clarity": ["sec approves", "crypto approved", "regulatory clarity",
                           "friendly regulation", "clear regulation",
                           "crypto legal", "pro-crypto", "crypto bill passes"],
    "halving":            ["halving", "bitcoin halving", "btc halving",
                           "block reward", "supply reduction"],
    "risk appetite":      ["risk appetite", "risk on", "risk-on",
                           "market risk on", "bullish sentiment", "crypto rally",
                           "bitcoin rally", "market optimism", "greed",
                           "fear and greed", "crypto surge"],
    "rate cut":           ["rate cut", "rate cuts", "dovish fed", "fed pivot",
                           "lower rates", "easing rates"],
    "dollar weakens":     ["dollar weakens", "dollar weakness", "weak dollar",
                           "dollar falls", "dollar drops", "dxy falls"],
}

CRYPTO_BEARISH = {
    "regulatory crackdown": ["sec sues", "sec charges", "regulatory crackdown",
                              "crypto ban", "crypto lawsuit", "enforcement action",
                              "legal action crypto", "crypto restricted",
                              "government cracks down", "crypto regulation tightens"],
    "exchange hack":      ["exchange hack", "exchange collapse", "hack",
                           "theft crypto", "fraud crypto", "rug pull", "exploit",
                           "stolen crypto", "exchange fails", "exchange bankrupt"],
    "rate hike":          ["rate hike", "rate hikes", "rates rise", "rate increase",
                           "hawkish fed", "higher rates", "tighter policy"],
    "strong dollar":      ["strong dollar", "dollar rises", "dollar strengthens",
                           "dollar surges", "dxy rises", "dxy higher"],
    "risk off":           ["risk off", "risk-off", "market selloff", "sell-off",
                           "market crash", "crypto winter", "bear market",
                           "market fear", "fear index", "panic selling",
                           "crypto fear", "bitcoin drops", "crypto drops"],
}

# US Stocks and ETFs — rate and earnings driven
STOCK_ETF_BULLISH = {
    "rate cut":         ["rate cut", "rate cuts", "cutting rates", "rates cut",
                         "lower rates", "dovish fed", "fed pivot", "rate pause",
                         "easing rates", "fed holds"],
    "inflation cools":  ["inflation cools", "inflation eases", "inflation slows",
                         "cpi lower", "cpi eases", "softer inflation",
                         "disinflation", "prices ease"],
    "earnings beat":    ["earnings beat", "beat earnings", "beat estimates",
                         "better than expected earnings", "strong earnings",
                         "earnings surprise", "revenue beat", "revenue growth",
                         "blowout earnings", "topped estimates", "exceeded estimates",
                         "earnings top", "profit beat"],
    "economic growth":  ["economic growth", "gdp growth", "strong economy",
                         "strong jobs", "jobs beat", "payroll beat",
                         "nonfarm payroll beat", "employment strong",
                         "consumer spending rises", "consumer confidence up",
                         "retail sales beat", "solid economy"],
    "market rally":     ["market rally", "stocks rally", "stock rally",
                         "risk appetite", "market optimism", "bull market",
                         "equities rise", "stocks surge", "stocks climb",
                         "market advances", "indexes rise"],
}

STOCK_ETF_BEARISH = {
    "rate hike":        ["rate hike", "rate hikes", "rates rise", "rate increase",
                         "hawkish fed", "higher rates", "tighter policy",
                         "hikes expected"],
    "earnings miss":    ["earnings miss", "missed earnings", "miss estimates",
                         "below expectations", "revenue miss", "guidance cut",
                         "earnings warning", "profit warning", "missed forecasts",
                         "disappoints", "earnings disappoint", "weak earnings",
                         "lowered guidance"],
    "yield spike":      ["yield spike", "yields surge", "yields rise",
                         "yields higher", "bond selloff", "treasury selloff",
                         "yields at high", "10-year rises"],
    "recession":        ["recession", "recession fears", "recession risk",
                         "economic slowdown", "growth fears", "market selloff",
                         "risk off", "sell-off", "market crash",
                         "contraction", "gdp contracts"],
    "safe haven":       ["safe haven demand", "flight to safety",
                         "risk aversion", "haven buying",    # money leaving stocks
                         "investors flee", "panic selling", "market fear"],
    "strong dollar":    ["strong dollar", "dollar rises", "dollar strengthens",
                         "dollar surges", "dxy rises"],
}

# EUR/USD, GBP/USD — USD is the quote currency, dollar falling = pair goes UP
FOREX_USD_QUOTE_BULLISH = {
    "dollar weakens":     ["dollar weakens", "dollar weakness", "weak dollar",
                           "dollar falls", "dollar drops", "dollar declines",
                           "dollar falling", "dollar lower", "dollar slides",
                           "dxy falls", "dxy drops", "dxy lower"],
    "rate cut":           ["rate cut", "rate cuts", "dovish fed", "fed pivot",
                           "lower rates", "easing rates", "rates cut"],
    "yields fall":        ["yields fall", "yields ease", "yields drop",
                           "treasury yields ease", "yields lower", "yields decline"],
    "safe haven":         ["safe haven", "safe-haven", "haven demand",
                           "risk aversion"],   # sometimes USD drops = EUR/GBP rises
    "cot_crowded_short":  ["cot_crowded_short"],  # crowd short EUR/GBP → contrarian bullish pair
}

FOREX_USD_QUOTE_BEARISH = {
    "strong dollar":      ["strong dollar", "dollar rises", "dollar strengthens",
                           "dollar surges", "dollar rallies", "dollar strength",
                           "dxy rises", "dxy higher", "dxy strengthens"],
    "rate hike":          ["rate hike", "rate hikes", "rates rise", "rate increase",
                           "hawkish fed", "higher rates", "hikes expected"],
    "yield spike":        ["yield spike", "yields surge", "yields rise",
                           "yields higher", "yields climb", "bond selloff",
                           "treasury selloff", "poor auction", "weak auction"],
    "cot_crowded_long":   ["cot_crowded_long"],   # crowd long EUR/GBP → contrarian bearish pair
}

# USD/JPY — USD is the BASE currency, dollar RISING = pair goes UP (inverted)
FOREX_USD_BASE_BULLISH = {
    "strong dollar":      ["strong dollar", "dollar rises", "dollar strengthens",
                           "dollar surges", "dollar rallies", "dollar strength",
                           "dxy rises", "dxy higher", "dxy strengthens"],
    "rate hike":          ["rate hike", "rate hikes", "rates rise", "rate increase",
                           "hawkish fed", "higher rates", "hikes expected"],
    "yield spike":        ["yield spike", "yields surge", "yields rise",
                           "yields higher", "yields climb", "bond selloff",
                           "poor auction", "weak auction"],
    "risk appetite":      ["risk appetite", "risk on", "risk-on",
                           "market optimism", "equities rise", "stocks rally"],
    # JPY inversion: crowd long JPY futures → crowd expects JPY strength →
    # contrarian says JPY weakens → USD/JPY goes UP → bullish for this pair
    "cot_crowded_long":   ["cot_crowded_long"],
}

FOREX_USD_BASE_BEARISH = {
    "dollar weakens":     ["dollar weakens", "dollar weakness", "weak dollar",
                           "dollar falls", "dollar drops", "dollar lower",
                           "dxy falls", "dxy drops", "dxy lower"],
    "rate cut":           ["rate cut", "rate cuts", "dovish fed", "fed pivot",
                           "lower rates", "easing rates"],
    "yields fall":        ["yields fall", "yields ease", "yields drop",
                           "treasury yields ease", "yields lower", "yields decline"],
    "safe haven":         ["safe haven", "safe-haven", "flight to safety",
                           "yen strengthens", "yen demand", "flight to yen",
                           "haven flows", "risk off", "risk aversion"],
    # JPY inversion: crowd short JPY futures → crowd expects JPY weakness →
    # contrarian says JPY strengthens → USD/JPY goes DOWN → bearish for this pair
    "cot_crowded_short":  ["cot_crowded_short"],
}

# Map signal_mode → (bullish_dict, bearish_dict)
SIGNAL_SETS = {
    "precious":          (PRECIOUS_BULLISH,         PRECIOUS_BEARISH),
    "oil":               (OIL_BULLISH,              OIL_BEARISH),
    "crypto":            (CRYPTO_BULLISH,            CRYPTO_BEARISH),
    "stock":             (STOCK_ETF_BULLISH,         STOCK_ETF_BEARISH),
    "etf":               (STOCK_ETF_BULLISH,         STOCK_ETF_BEARISH),
    "forex_usd_quote":   (FOREX_USD_QUOTE_BULLISH,   FOREX_USD_QUOTE_BEARISH),
    "forex_usd_base":    (FOREX_USD_BASE_BULLISH,    FOREX_USD_BASE_BEARISH),
}


def _match_signals(signal_dict, all_text):
    """Returns canonical signal names where any phrase variant matched in all_text."""
    return [name for name, phrases in signal_dict.items()
            if any(p in all_text for p in phrases)]


def _count_signal_matches(signal_dict, news_items):
    """
    Counts how many INDIVIDUAL headlines matched each signal.

    _match_signals joins the whole feed into one blob, so 1 headline screaming
    "rate cut" scores the same as 8 of them — intensity is thrown away. This
    counts one hit per headline that contains any phrase variant for the signal
    (not per phrase, so a headline with two variants still counts once).

    Returns {signal_name: count}.
    """
    counts = {}
    lowered = [str(item).lower() for item in news_items]
    for name, phrases in signal_dict.items():
        c = 0
        for headline in lowered:
            if any(p in headline for p in phrases):
                c += 1
        if c:
            counts[name] = c
    return counts


# ===========================================================================
# WEIGHT LOADING
# ===========================================================================

def _load_weights(signal_mode="precious"):
    # While signal-weight learning is frozen (fix plan F1), every signal weighs
    # the same fixed amount, whatever bias_weights.json says. Imported here,
    # not at the top, because self_trainer imports this module.
    from pipeline import self_trainer
    if not self_trainer.LEARN_SIGNAL_WEIGHTS:
        return self_trainer.fixed_signal_weights()
    path =os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bias_weights.json")
    if not os.path.exists(path):
        return {}
    mtime = os.path.getmtime(path)
    if _weights_cache["mtime"] == mtime:
        w = _weights_cache["data"]
    else:
        with open(path, "r") as f:
            w = json.load(f)
        _weights_cache["mtime"] = mtime
        _weights_cache["data"] = w
    sw = w.get("signal_weights", {})
    if not sw:
        return {}
    # Detect old flat format (values are floats, not dicts) — use as-is until retrained
    if not isinstance(next(iter(sw.values()), None), dict):
        return sw
    # New nested format: return weights for this asset class
    return sw.get(signal_mode, {})


# ===========================================================================
# MAIN BIAS FUNCTION
# ===========================================================================

def generate_bias(
    all_text,
    trend,
    high_impact_events=0,
    medium_impact_events=0,
    rsi=None,
    macd_signal=None,
    signal_mode="precious",
    news_items=None,
):
    """
    signal_mode selects the asset-type signal list:
      precious         — Gold, Silver
      oil              — WTI Crude Oil
      crypto           — Bitcoin, Ethereum, Solana, XRP
      stock            — Individual stocks
      etf              — SPY, QQQ
      forex_usd_quote  — EUR/USD, GBP/USD  (dollar falling = pair UP)
      forex_usd_base   — USD/JPY           (dollar rising  = pair UP)
    """
    bullish_signals, bearish_signals = SIGNAL_SETS.get(signal_mode, SIGNAL_SETS["precious"])

    risk_event_words = [
        "fed speech", "fomc meeting", "cpi report",
        "payrolls report", "nonfarm payroll",
        "poor auction", "weak auction",
    ]

    weights = _load_weights(signal_mode)

    if news_items is None:
        news_items = []

    # fired_* drives what gets LOGGED (the :bull/:bear tags) — must stay a
    # plain presence check so the trainer sees the same signal names as before.
    fired_bullish = _match_signals(bullish_signals, all_text)
    fired_bearish = _match_signals(bearish_signals, all_text)

    # SCORING uses per-headline intensity when the raw news list is available:
    # 8 headlines screaming "rate cut" should outweigh a single passing mention.
    # Capped at 3 so a single viral story can't dominate the whole bias.
    if news_items:
        bull_counts = _count_signal_matches(bullish_signals, news_items)
        bear_counts = _count_signal_matches(bearish_signals, news_items)
        bullish_score = round(sum(weights.get(w, 1.0) * min(bull_counts[w], 3) for w in bull_counts), 2)
        bearish_score = round(sum(weights.get(w, 1.0) * min(bear_counts[w], 3) for w in bear_counts), 2)
    else:
        bullish_score = round(sum(weights.get(w, 1.0) for w in fired_bullish), 2)
        bearish_score = round(sum(weights.get(w, 1.0) for w in fired_bearish), 2)
    risk_event_score = sum(1 for word in risk_event_words if word in all_text)

    # Tag each signal with its own direction so the trainer can grade it
    # independently — a bearish signal that fired alongside a correct bullish
    # call should NOT get credit just because the bot was right overall.
    fired_signals = [f"{s}:bull" for s in fired_bullish] + [f"{s}:bear" for s in fired_bearish]

    # Trend adds small weight
    if trend == "Up":
        bullish_score += 1
    elif trend == "Down":
        bearish_score += 1

    # RSI — three levels
    if rsi is not None:
        if rsi <= 30:
            bullish_score = round(bullish_score + weights.get("rsi_oversold", 1.0), 2)
            fired_signals.append("rsi_oversold:bull")
        elif rsi <= 40:
            bullish_score = round(bullish_score + weights.get("rsi_low", 0.5), 2)
            fired_signals.append("rsi_low:bull")
        elif rsi >= 70:
            bearish_score = round(bearish_score + weights.get("rsi_overbought", 1.0), 2)
            fired_signals.append("rsi_overbought:bear")
        elif rsi >= 60:
            bearish_score = round(bearish_score + weights.get("rsi_high", 0.5), 2)
            fired_signals.append("rsi_high:bear")

    # MACD
    if macd_signal == "Bullish":
        bullish_score = round(bullish_score + weights.get("macd_bullish", 1.0), 2)
        fired_signals.append("macd_bullish:bull")
    elif macd_signal == "Bearish":
        bearish_score = round(bearish_score + weights.get("macd_bearish", 1.0), 2)
        fired_signals.append("macd_bearish:bear")

    score_difference = bullish_score - bearish_score

    if score_difference > 0:
        bias = "Bullish"
    elif score_difference < 0:
        bias = "Bearish"
    else:
        bias = "Neutral"

    # Confidence — use >= bands, not exact equality: trained weights are
    # floats (1.1, 0.9, ...) so a difference of e.g. 2.5 must land in Medium,
    # not fall through to Low.
    if abs(score_difference) >= 2.5:
        confidence = "High"
    elif abs(score_difference) >= 1.5:
        confidence = "Medium"
    else:
        confidence = "Low"

    # Reduce confidence only when BOTH sides have meaningful competing signals
    # (both > 1.5). A single RSI or MACD signal on the losing side is not
    # enough to call a setup "genuinely contested."
    if bullish_score > 1.5 and bearish_score > 1.5 and abs(score_difference) < 2:
        if confidence == "High":
            confidence = "Medium"
        elif confidence == "Medium":
            confidence = "Low"

    # Reduce confidence for multiple specific risk events in news text
    if risk_event_score >= 2 and confidence == "High":
        confidence = "Medium"

    # Calendar-based confidence reduction (most reliable).
    # One scheduled release derates confidence a step; it should not
    # completely override strong signal agreement (forcing Low also
    # suppresses every entry/exit level). Multiple distinct high-impact
    # releases inside 24h = genuinely unpredictable session → Low.
    if high_impact_events >= 2:
        confidence = "Low"
    elif high_impact_events == 1 and confidence == "High":
        confidence = "Medium"
    elif medium_impact_events >= 2 and confidence == "High":
        confidence = "Medium"

    # Build explanation
    explanation = []

    if bullish_score > 0:
        explanation.append(f"Bullish signals present: {', '.join(fired_bullish) if fired_bullish else 'trend/technicals'}.")
    if bearish_score > 0:
        explanation.append(f"Bearish signals present: {', '.join(fired_bearish) if fired_bearish else 'trend/technicals'}.")
    if risk_event_score > 0:
        explanation.append("Upcoming risk events may increase volatility.")
    if high_impact_events >= 2:
        explanation.append(f"WARNING: {high_impact_events} high-impact releases within 24h — confidence forced to Low.")
    elif high_impact_events == 1:
        explanation.append("Note: 1 high-impact release within 24h — confidence capped at Medium.")
    elif medium_impact_events >= 2:
        explanation.append(f"Note: {medium_impact_events} medium-impact events upcoming.")

    if rsi is not None:
        if rsi <= 30:
            explanation.append(f"RSI {rsi} — oversold, strong bullish add.")
        elif rsi <= 40:
            explanation.append(f"RSI {rsi} — low territory, mild bullish add.")
        elif rsi >= 70:
            explanation.append(f"RSI {rsi} — overbought, strong bearish add.")
        elif rsi >= 60:
            explanation.append(f"RSI {rsi} — high territory, mild bearish add.")
        else:
            explanation.append(f"RSI {rsi} — neutral zone, no extra weight.")

    if macd_signal == "Bullish":
        explanation.append("MACD above signal line — bullish momentum.")
    elif macd_signal == "Bearish":
        explanation.append("MACD below signal line — bearish momentum.")

    if bias == "Bullish" and trend == "Down":
        explanation.append("Bullish bias conflicts with downward trend.")
    if bias == "Bearish" and trend == "Up":
        explanation.append("Bearish bias conflicts with upward trend.")

    if not explanation:
        explanation.append("No strong directional signal detected.")

    return {
        "bias": bias,
        "confidence": confidence,
        "bullish_score": bullish_score,
        "bearish_score": bearish_score,
        "risk_event_score": risk_event_score,
        "explanation": explanation,
        "triggered_signals": "|".join(fired_signals),
    }
