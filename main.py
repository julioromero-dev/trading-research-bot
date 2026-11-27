from pipeline.scraper import get_all_news, get_price, get_trend, get_economic_events, get_candles, get_atr, merge_headlines, get_daily_atr
from pipeline.strategy_config import load_geometry, needs_daily_atr
from pipeline.Assets import ASSETS
from pipeline.asset_selector import select_asset
from pipeline.bias_engine import generate_bias
from pipeline.calendar_engine import get_economic_calendar, format_calendar_for_report, get_high_impact_count, get_medium_impact_count
from pipeline.cot_engine import get_cot_signal, get_cot_summary
from pipeline.risk_engine import generate_risk_notes
from pipeline.generate_trade_idea import generate_trade_idea
from pipeline.support_resistance import get_support_resistance
from pipeline.market_score_engine import generate_market_score
from pipeline.technical_context_engine import generate_technical_context
from pipeline.paper_trade_tracker import log_market_snapshot
from pipeline.entry_exit_engine import generate_entry_exit, format_entry_exit_for_report
from pipeline.self_trainer import load_live_weights, ASSET_SIGNAL_MODE, HISTORICALLY_UNPROFITABLE_MODES
from pipeline.oanda_data import is_oanda_asset, live_inputs as oanda_live_inputs
import os
import sys
from datetime import datetime

# Load the weights once at startup (frozen values forced, see LEARN_* flags in
# pipeline/self_trainer.py) so each asset can pull its
# per-asset-class entry parameters (zone_threshold / stop_multiplier).
_WEIGHTS_DATA = load_live_weights()

# Phase C trade-geometry switches (strategy_config.json; all null = original geometry).
_GEOMETRY = load_geometry()

# Training needs the full distribution — including bad setups and conflicting signals.
# Filtering to only trend-aligned rows produces a biased training set.
# Score threshold is used for user-facing display only, not for logging.


def run_for_asset(asset):
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")

    # --------------------
    # GET DATA
    # --------------------
    news = get_all_news(asset)
    daily_atr = None
    if is_oanda_asset(asset["display_name"]):
        # The 6 traded markets (fix plan G1): OANDA mid candles, through the
        # same market_inputs() the lab uses. None = market closed / no data.
        m = oanda_live_inputs(asset)
        if m is None:
            raise RuntimeError(f"No live OANDA price for {asset['display_name']} "
                               "(market closed or no data), skipping.")
        price, trend, support, resistance = m["price"], m["trend"], m["support"], m["resistance"]
        candles, atr, daily_atr = m["candles"], m["atr"], m["daily_atr"]
        data_source = "OANDA mid"
    else:
        price = get_price(asset["yahoo_symbol"])
        trend = get_trend(asset["yahoo_symbol"])
        support, resistance = get_support_resistance(asset["yahoo_symbol"])
        candles = get_candles(asset["yahoo_symbol"])
        atr     = get_atr(asset["yahoo_symbol"])
        data_source = "Yahoo"

    # Hard guard: never run the math (or log training data) on missing price
    # data. "Unknown" strings would either crash mid-report or silently
    # poison the training log with garbage rows.
    if not isinstance(price, (int, float)):
        raise RuntimeError(f"No live price for {asset['display_name']} — {data_source} fetch failed, skipping.")
    if not isinstance(support, (int, float)) or not isinstance(resistance, (int, float)):
        raise RuntimeError(f"No support/resistance data for {asset['display_name']} — skipping.")

    technical_context = generate_technical_context(price, support, resistance, trend, candles)
    economic_events = get_economic_events(asset)
    calendar_events = get_economic_calendar(asset)
    cot_signals = get_cot_signal(asset["display_name"])
    headlines = merge_headlines(news, economic_events)   # each headline counted once
    all_text = " ".join(headlines + cot_signals).lower()

    high_impact = get_high_impact_count(calendar_events)
    medium_impact = get_medium_impact_count(calendar_events)

    bias_result = generate_bias(
        all_text, trend, high_impact, medium_impact,
        rsi=technical_context["rsi"],
        macd_signal=technical_context["macd_signal"],
        signal_mode=asset.get("signal_mode", "stock"),
        news_items=headlines + cot_signals,
    )

    bias              = bias_result["bias"]
    confidence        = bias_result["confidence"]
    bullish_score     = bias_result["bullish_score"]
    bearish_score     = bias_result["bearish_score"]
    risk_event_score  = bias_result["risk_event_score"]
    bias_explanation  = bias_result["explanation"]
    triggered_signals = bias_result["triggered_signals"]

    # --------------------
    # RISK DETECTION
    # --------------------
    risks = generate_risk_notes(bias, confidence, trend, all_text)

    # --------------------
    # TRADE IDEA
    # --------------------
    trade_idea = generate_trade_idea(bias, confidence, trend, price, support, resistance)

    market_score = generate_market_score(
        bias, confidence, trend, risks, price, support, resistance,
        signal_strength=abs(bullish_score - bearish_score),
    )

    mode = ASSET_SIGNAL_MODE.get(asset["display_name"], "stock")
    is_unprofitable = mode in HISTORICALLY_UNPROFITABLE_MODES
    entry_params = _WEIGHTS_DATA.get("entry_params", {}).get(mode)
    if daily_atr is None and data_source == "Yahoo" and needs_daily_atr(_GEOMETRY):
        daily_atr = get_daily_atr(asset["yahoo_symbol"])
    if not needs_daily_atr(_GEOMETRY):
        daily_atr = None
    entry_exit = generate_entry_exit(
        bias, confidence, trend, price, support, resistance, asset,
        atr=atr, entry_params=entry_params, geometry=_GEOMETRY, daily_atr=daily_atr,
    )

    if entry_exit.get("direction") is None and trade_idea["decision_status"].startswith(("Watch Long Setup", "Watch Short Setup")):
        trade_idea["decision_status"] = "Wait"

    # --------------------
    # REPORT
    # --------------------
    report = f"""
==================================================
TRADING RESEARCH REPORT
==================================================

Report Created: {timestamp}
""" + ("""
⚠ HISTORICALLY UNPROFITABLE — DO NOT TRADE THIS CALL ⚠
5-year walk-forward backtest shows consistent negative expectancy for this
asset class in both older and recent periods (not a small-sample fluke).
Still logged daily for ongoing data collection. Source: the legacy
optimize_params.py test (archived 2026-11-15, outside the project folder).
""" if is_unprofitable else "") + f"""
1. ASSET INFORMATION
--------------------
Asset: {asset["display_name"]}
Market Type: {asset["market_type"]}
Timeframe: {asset["timeframe"]}

2. MARKET BIAS
--------------
Bias: {bias}
Confidence: {confidence}
Bullish Score: {bullish_score}
Bearish Score: {bearish_score}
Risk Event Score: {risk_event_score}
Bias Explanation:
""" + "\n".join([f"- {item}" for item in bias_explanation]) + f"""

3. MARKET NEWS
--------------
""" + "\n".join([f"- {n}" for n in news]) + f"""

4. MARKET DRIVERS
-----------------
""" + "\n".join([f"- {event}" for event in economic_events]) + f"""

5. ECONOMIC CALENDAR (Upcoming Events)
---------------------------------------
""" + "\n".join(format_calendar_for_report(calendar_events)) + f"""

6. TECHNICAL CONTEXT
--------------------
Current Price: {price}  (data: {data_source})
Trend: {trend}
Key Support: {support}
Key Resistance: {resistance}
Price Location: {technical_context["price_location"]}

RSI (14): {technical_context["rsi"] if technical_context["rsi"] is not None else "N/A"} — {technical_context["rsi_signal"]}
MACD Signal: {technical_context["macd_signal"]}
ATR (14, 1h): {round(atr, 4) if atr else "N/A"} — {"stop buffer: " + str(round(atr * 1.5, 4)) if atr else "fallback to flat threshold"}
{get_cot_summary(asset["display_name"]) or "COT: No institutional positioning data for this asset."}

Technical Read:
{technical_context["technical_read"]}

Chart Warning:
{technical_context["chart_warning"]}

7. RISK NOTES
-------------
""" + "\n".join([f"- {r}" for r in risks]) + f"""

8. DECISION CONTEXT
-------------------
Research Direction: {trade_idea["research_direction"]}
Decision Status: {trade_idea["decision_status"]}

Reason:
{trade_idea["reason"]}

Confirmation Needed:
{trade_idea["confirmation_needed"]}

Invalidation:
{trade_idea["invalidation"]}

Distance To Support:
{trade_idea["distance_to_support"]}

Distance To Resistance:
{trade_idea["distance_to_resistance"]}

9. MARKET SCORE
---------------
Setup Quality: {market_score["quality"]}
Setup Score: {market_score["score"]}/100

Score Reasons:
""" + "\n".join([f"- {reason}" for reason in market_score["reasons"]]) + f"""

10. ENTRY / EXIT LEVELS
-----------------------
{format_entry_exit_for_report(entry_exit)}
"""

    # --------------------
    # LOG TO TRAINING DATA
    # --------------------
    logged = log_market_snapshot(
        timestamp, asset, price, trend, support, resistance,
        bias, confidence, bullish_score, bearish_score,
        risk_event_score, trade_idea["decision_status"],
        market_score["quality"], market_score["score"],
        entry_price=entry_exit["entry_price"],
        stop_loss=entry_exit["stop_loss"],
        take_profit=entry_exit["take_profit"],
        risk_reward=entry_exit["risk_reward"],
        atr=atr,
        stop_method=entry_exit.get("stop_method"),
        rsi=technical_context["rsi"],
        macd_signal=technical_context["macd_signal"],
        triggered_signals=triggered_signals,
        entry_type=entry_exit.get("entry_type"),
        notes=f"data: {data_source}",
    )
    if logged:
        print(f"  Logged to training data (score {market_score['score']}/100)")
    else:
        print("  Already logged today — report only, no new training row (one row per asset per day)")

    return {
        "report": report,
        "timestamp": timestamp,
        "asset": asset,
        "price": price,
        "atr": atr,
        "bias": bias,
        "confidence": confidence,
        "market_score": market_score,
        "entry_exit": entry_exit,
        "decision_status": trade_idea["decision_status"],
        "is_unprofitable": is_unprofitable,
    }


def save_report(report_text, file_path):
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(report_text)
    print(f"Report saved: {file_path}")


def build_summary_table(results):
    lines = [
        "SUMMARY — ALL ASSETS",
        "=" * 77,
        f"  {'Asset':<24} {'Bias':<10} {'Conf':<8} {'Score':<7} {'Decision'}",
        "-" * 77,
    ]
    ready_found = False
    for r in results:
        name = r["asset"]["display_name"]
        entry_price = r["entry_exit"].get("entry_price")
        price       = r.get("price")
        atr         = r.get("atr")

        ready = False
        if entry_price and price and atr and not r.get("is_unprofitable"):
            try:
                if float(atr) > 0:
                    dist  = abs(float(price) - float(entry_price)) / float(atr)
                    ready = dist <= 1.5
            except (TypeError, ValueError):
                pass

        if ready:
            ready_found = True

        marker = "★ " if ready else "  "
        decision_display = r["decision_status"]
        if r.get("is_unprofitable"):
            decision_display += "  [⚠ DO NOT TRADE — legacy backtest label]"
        lines.append(
            f"{marker}{name:<24} {r['bias']:<10} {r['confidence']:<8} "
            f"{r['market_score']['score']:<7} {decision_display}"
        )

    lines.append("=" * 77)
    if ready_found:
        lines.append("★ = Entry within 1.5× ATR of current price at time of this report")
    return "\n".join(lines)


# --------------------
# ENTRY POINT
# --------------------
selection = select_asset()
timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")

if isinstance(selection, list):
    print(f"\nRunning reports for {len(selection)} assets...\n")
    results = []
    for i, asset in enumerate(selection, 1):
        print(f"[{i}/{len(selection)}] {asset['display_name']}")
        try:
            result = run_for_asset(asset)
            results.append(result)
        except Exception as e:
            print(f"  Error: {e}")
        print()

    if results:
        summary = build_summary_table(results)
        full_report = summary + "\n\n" + "\n\n".join(r["report"] for r in results)
        save_report(full_report, f"reports/txt/{timestamp}_ALL.txt")

    print(f"Done. {len(results)} assets processed.")
    if not results:
        sys.exit(1)  # every asset errored - lets run_daily.bat log this step as FAILED

else:
    try:
        result = run_for_asset(selection)
        safe_name = result["asset"]["display_name"].replace("/", "")
        save_report(result["report"], f"reports/txt/{result['timestamp']}_{safe_name}.txt")
    except Exception as e:
        print(f"\nError running {selection['display_name']}: {e}")
        sys.exit(1)
