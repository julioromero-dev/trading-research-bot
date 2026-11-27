"""
The scorecard (fix plan G3, 2026-11-15): the money numbers for the 6 OANDA
markets, per instrument and in total. The dashboard's headline.

Three sources:
  live   the bot's own setups (clean trade log: market-open rows, first per
         asset per day), graded by money on OANDA bid/ask after their
         5-trading-day window (pipeline/trade_grader.py)
  lab    the live-parity backtest on OANDA history (backtest_log.csv), all of
         it, and the part covering the same dates as the live record
  real   orders actually sent to OANDA (oanda_fills.csv) and what they made

For each: average R per filled trade AFTER costs with a 95% range, filled
trades, setups and fill rate, total R, and the worst drawdown (in R, and in %
of the balance at RISK_PCT risk per trade, compounded).

The 95% range is mean +- 1.96 standard errors, with the standard error
clustered by signal day (trades opened the same day move together, so they
aren't counted as independent). With few trades it is only a rough guide.
"""

import csv
import math
import os
from collections import defaultdict
from datetime import datetime

from pipeline.oanda_data import OANDA_INSTRUMENTS

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADE_LOG = os.path.join(_HERE, "reports", "tracker", "trade_log.csv")
BACKTEST_LOG = os.path.join(_HERE, "reports", "tracker", "backtest_log.csv")
FILLS_LOG = os.path.join(_HERE, "reports", "tracker", "oanda_fills.csv")

RISK_PCT = 0.5
FILLED = ("Target Hit", "Stopped Out", "Time Exit")
INSTRUMENTS = ["XAU_USD", "XAG_USD", "WTICO_USD", "EUR_USD", "GBP_USD", "USD_JPY"]


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def clustered_ci(values, groups, z=1.96):
    """(mean, low, high): mean +- z standard errors, clustered by `groups`. None parts if too few."""
    n = len(values)
    if n == 0:
        return None, None, None
    mean = sum(values) / n
    sums, counts = defaultdict(float), defaultdict(int)
    for v, g in zip(values, groups):
        sums[g] += v
        counts[g] += 1
    G = len(sums)
    if G < 2:
        return mean, None, None
    var = sum((sums[g] - counts[g] * mean) ** 2 for g in sums) / (n * n) * G / (G - 1)
    se = math.sqrt(var)
    return mean, mean - z * se, mean + z * se


def max_drawdown(rs, risk_pct=RISK_PCT):
    """
    Worst peak-to-trough fall of the equity curve of R results `rs` (in order):
    (in R, summed; in % of balance, compounding risk_pct% of the balance per trade).
    """
    peak_r = eq_r = dd_r = 0.0
    peak_b = bal = 1.0
    dd_pct = 0.0
    for r in rs:
        eq_r += r
        peak_r = max(peak_r, eq_r)
        dd_r = max(dd_r, peak_r - eq_r)
        bal *= 1 + risk_pct / 100 * r
        peak_b = max(peak_b, bal)
        dd_pct = max(dd_pct, (peak_b - bal) / peak_b * 100)
    return dd_r, dd_pct


def _order_key(row):
    return (row.get("trade_exit_time") or row.get("trade_fill_time") or row.get("timestamp", ""),
            row.get("timestamp", ""))


def summarize(rows):
    """Money stats for trade-result rows (one market or several)."""
    setups = [r for r in rows if r.get("trade_result") not in ("", None, "No Trade Setup")]
    filled = sorted((r for r in setups if r["trade_result"] in FILLED and _f(r.get("trade_r")) is not None),
                    key=_order_key)
    rs = [float(r["trade_r"]) for r in filled]
    mean, low, high = clustered_ci(rs, [r.get("timestamp", "")[:10] for r in filled])
    dd_r, dd_pct = max_drawdown(rs)

    def avg(col):
        v = [_f(r.get(col)) for r in filled]
        v = [x for x in v if x is not None]
        return sum(v) / len(v) if v else None

    dates = sorted(r.get("timestamp", "")[:10] for r in setups)
    return {
        "setups": len(setups), "filled": len(filled),
        "fill_rate": len(filled) / len(setups) if setups else None,
        "avg_r": mean, "ci_low": low, "ci_high": high,
        "total_r": sum(rs), "max_dd_r": dd_r, "max_dd_pct": dd_pct,
        "win_rate": sum(r > 0 for r in rs) / len(rs) if rs else None,
        "avg_r_gross": avg("trade_r_gross"), "avg_spread_at_fill_r": avg("trade_spread_at_fill_r"),
        "avg_financing_r": avg("trade_financing_r"),
        "first": dates[0] if dates else None, "last": dates[-1] if dates else None,
    }


def by_instrument(rows):
    """{instrument: summary, ..., "TOTAL": summary} for rows of the 6 markets."""
    groups = defaultdict(list)
    for r in rows:
        inst = OANDA_INSTRUMENTS.get(r.get("asset", ""))
        if inst:
            groups[inst].append(r)
    out = {inst: summarize(groups[inst]) for inst in INSTRUMENTS}
    out["TOTAL"] = summarize([r for inst in INSTRUMENTS for r in groups[inst]])
    return out


# ---------------------------------------------------------------------------
# Real OANDA orders
# ---------------------------------------------------------------------------

def real_orders(fills):
    """Orders OANDA accepted, per instrument: sent, filled, closed, P/L, average realized R."""
    placed = [f for f in fills if f.get("status") == "PLACED"]
    out = {}
    for inst in INSTRUMENTS + ["TOTAL"]:
        mine = placed if inst == "TOTAL" else [f for f in placed if f.get("oanda_instrument") == inst]
        filled = [f for f in mine if f.get("fill_time") or f.get("order_state") == "FILLED"]
        closed = [f for f in filled if f.get("trade_state") == "CLOSED"]
        rs = [_f(f.get("realized_r")) for f in closed]
        rs = [r for r in rs if r is not None]
        out[inst] = {
            "sent": len(mine), "filled": len(filled), "closed": len(closed),
            "open": sum(f.get("trade_state") == "OPEN" for f in filled),
            "waiting": sum(f.get("order_state") in ("", "PENDING") for f in mine),
            "fill_rate": len(filled) / len(mine) if mine else None,
            "avg_r": sum(rs) / len(rs) if rs else None,
            "total_pl": sum(_f(f.get("realized_pl")) or 0.0 for f in closed),
        }
    return out


def order_table(fills, limit=60):
    """The latest orders the bot sent (newest first), for the dashboard."""
    cols = ["placed_at", "oanda_instrument", "direction", "units", "entry_price", "stop_loss", "take_profit",
            "order_id", "order_state", "fill_price", "trade_state", "close_reason", "realized_pl", "realized_r",
            "validation_tag"]
    placed = [f for f in fills if f.get("status") == "PLACED"]
    return [{c: f.get(c, "") for c in cols} for f in reversed(placed[-limit:])]


def live_vs_real(live_rows, fills):
    """
    Same setups, two answers: the grader's simulated R vs what OANDA paid, for
    orders that filled and closed. Returns {"pairs", "avg_sim_r", "avg_real_r"}.
    """
    from oanda_bridge import make_client_tag
    sim = {}
    for r in live_rows:
        if r.get("trade_result") in FILLED and _f(r.get("trade_r")) is not None:
            sim[make_client_tag(r["timestamp"][:10], r["asset"])] = float(r["trade_r"])
    pairs = [(sim[f["client_tag"]], _f(f.get("realized_r"))) for f in fills
             if f.get("status") == "PLACED" and f.get("client_tag") in sim and _f(f.get("realized_r")) is not None]
    if not pairs:
        return {"pairs": 0, "avg_sim_r": None, "avg_real_r": None}
    return {"pairs": len(pairs), "avg_sim_r": sum(p[0] for p in pairs) / len(pairs),
            "avg_real_r": sum(p[1] for p in pairs) / len(pairs)}


# ---------------------------------------------------------------------------
# The whole scorecard
# ---------------------------------------------------------------------------

def _read(path):
    if not os.path.isfile(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_scorecard(trade_log=TRADE_LOG, backtest_log=BACKTEST_LOG, fills_log=FILLS_LOG):
    from pipeline.clean_data import clean_live_rows
    live = [r for r in clean_live_rows(_read(trade_log)) if r.get("asset") in OANDA_INSTRUMENTS]
    lab = [r for r in _read(backtest_log)
           if r.get("asset") in OANDA_INSTRUMENTS and (r.get("cost_model") or "").startswith("OANDA")]
    fills = _read(fills_log)

    live_card = by_instrument(live)
    lab_card = by_instrument(lab)
    first, last = live_card["TOTAL"]["first"], live_card["TOTAL"]["last"]
    same = [r for r in lab if first and first <= r.get("timestamp", "")[:10] <= last]
    lab_same = by_instrument(same)

    gap = {}
    for inst in INSTRUMENTS + ["TOTAL"]:
        lv, lb, ls = live_card[inst]["avg_r"], lab_card[inst]["avg_r"], lab_same[inst]["avg_r"]
        gap[inst] = {"vs_lab_all": lv - lb if lv is not None and lb is not None else None,
                     "vs_lab_same_period": lv - ls if lv is not None and ls is not None else None}
    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "risk_pct": RISK_PCT,
        "instruments": INSTRUMENTS,
        "live": live_card,
        "lab": lab_card,
        "lab_same_period": lab_same,
        "live_period": [first, last],
        "gap": gap,
        "real": real_orders(fills),
        "live_vs_real": live_vs_real(live, fills),
        "orders": order_table(fills),
    }
