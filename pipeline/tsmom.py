"""
Time-series momentum (trend following) for the Phase D test - see
docs/PHASE_D_PLAN.md, which fixes every rule here. Nothing in this module is a
tuned parameter: the numbers come from the plan (Hurst, Ooi & Pedersen 2017).

Input: per market, its daily OANDA candles (trading date, open time, mid open,
mid close, open spread as a fraction of mid), its cluster and financing rates.
Output: the daily equity curve and everything the report needs.

Conventions (plan sections 1, 2, 4):
  - weights are notional exposure as a multiple of equity;
  - decisions at the last trading day of each week (normally Friday) close,
    using only candles that closed by then; each market trades at its next
    candle's open, sized from that decision-day equity;
  - units are held between rebalances (exposure drifts with price);
  - spread cost = |change in exposure| x full spread at that open (or the
    typical spread / nothing, for the informational runs);
  - financing per 17:00 New York rollover held, OANDA rates and day counts.
"""

import bisect
import math
from datetime import date, datetime

import numpy as np

from pipeline.candles import NEW_YORK
from pipeline.grading import rollovers_between

LOOKBACKS = (21, 63, 252)       # 1, 3 and 12 months of trading days
VOL_DAYS = 60
TARGET_VOL = 0.10
CAP = 5.0
MIN_CLOSES = LOOKBACKS[-1] + 1  # a 12-month return needs 253 closes
SPREAD_FALLBACK_DAYS = 260


# ---------------------------------------------------------------------------
# Signal and sizing
# ---------------------------------------------------------------------------

def momentum_signal(closes, i):
    """Average of the signs of the 1-, 3- and 12-month returns up to closes[i]; None if too short."""
    if i < LOOKBACKS[-1]:
        return None
    signs = []
    for k in LOOKBACKS:
        r = closes[i] / closes[i - k] - 1
        signs.append(1 if r > 0 else -1 if r < 0 else 0)
    return sum(signs) / 3


def daily_returns(closes, i, n):
    """The last n close-to-close returns ending at closes[i]."""
    return [closes[j] / closes[j - 1] - 1 for j in range(i - n + 1, i + 1)]


def daily_vol(closes, i, n=VOL_DAYS):
    if i < n:
        return None
    r = daily_returns(closes, i, n)
    return float(np.std(r, ddof=1))


def target_weights(signals, vols, recent_returns, ann, target=TARGET_VOL, cap=CAP):
    """
    signals, vols: {market: signal, daily vol}; recent_returns: {market: list of
    the last VOL_DAYS portfolio-day returns (0 when it didn't trade)}.
    raw = signal / annual vol; scaled so the raw portfolio's annual vol over
    those days is `target`; each weight clipped to [-cap, cap].
    """
    raw = {m: (signals[m] / (vols[m] * math.sqrt(ann)) if vols[m] else 0.0) for m in signals}
    if not any(raw.values()):
        return {m: 0.0 for m in signals}
    n = len(next(iter(recent_returns.values())))
    port = np.zeros(n)
    for m, w in raw.items():
        port += w * np.asarray(recent_returns[m])
    sd = float(np.std(port, ddof=1)) * math.sqrt(ann)
    k = target / sd if sd > 0 else 0.0
    return {m: max(-cap, min(cap, k * w)) for m, w in raw.items()}


# ---------------------------------------------------------------------------
# Market data
# ---------------------------------------------------------------------------

class Market:
    """Daily candles of one market, keyed by trading date (17:00 New York close)."""

    def __init__(self, name, cluster, dates, t_open, opens, closes, spread_open, rates=None, typical_spread=None):
        self.name, self.cluster = name, cluster
        self.dates, self.t_open = list(dates), list(t_open)
        self.o, self.c = list(opens), list(closes)
        self.spread_open = list(spread_open)
        self.rates, self.typical_spread = rates, typical_spread
        self.index = {d: i for i, d in enumerate(self.dates)}
        self.t_close = [int(datetime(d.year, d.month, d.day, 17, tzinfo=NEW_YORK).timestamp()) for d in self.dates]

    def last_index_on_or_before(self, d):
        return bisect.bisect_right(self.dates, d) - 1

    def execution_spread(self, i):
        """Plan s.2: the candle's open spread; if missing or <= 0, the median of the previous 260."""
        s = self.spread_open[i]
        if s is not None and s > 0:
            return s
        prior = [x for x in self.spread_open[max(0, i - SPREAD_FALLBACK_DAYS):i] if x and x > 0]
        return float(np.median(prior)) if prior else 0.0


def annualization(all_dates):
    """Average portfolio days per year over the given dates."""
    span = (all_dates[-1] - all_dates[0]).days / 365.25
    return len(all_dates) / span if span > 0 else 260.0


# ---------------------------------------------------------------------------
# The backtest
# ---------------------------------------------------------------------------

def run(markets, cost_mode="open", target=TARGET_VOL, cap=CAP, ann=None):
    """
    markets: list of Market. cost_mode: "open" (the plan), "typical" or "none"
    (informational). Returns a dict of daily series and breakdowns.
    """
    union = sorted({d for m in markets for d in m.dates})
    pos = {d: i for i, d in enumerate(union)}
    ann = ann or annualization(union)
    week_end = [i + 1 == len(union) or union[i + 1].isocalendar()[:2] != union[i].isocalendar()[:2]
                for i in range(len(union))]

    # each market's return on every portfolio day (0 when it didn't trade), for the portfolio vol
    port_ret = {m.name: np.zeros(len(union)) for m in markets}
    for m in markets:
        for i in range(1, len(m.dates)):
            port_ret[m.name][pos[m.dates[i]]] = m.c[i] / m.c[i - 1] - 1

    equity = 1.0
    expo = {m.name: 0.0 for m in markets}           # exposure as equity-currency notional
    last_close_t = {m.name: None for m in markets}
    pending = {}                                    # market -> target notional, executed at its next open
    started = False
    out = {"dates": [], "returns": [], "equity": [], "weekly": [], "decisions": [],
           "pnl": {m.name: 0.0 for m in markets}, "spread": {m.name: 0.0 for m in markets},
           "financing": {m.name: 0.0 for m in markets}, "gross_leverage": [],
           "sign_by_day": {m.name: [] for m in markets}, "ann": ann, "capped": 0,
           # per started day, as fractions of that day's opening equity:
           "contrib": {c: [] for c in sorted({m.cluster for m in markets})},   # price P/L by cluster
           "spread_daily": [], "financing_daily": []}
    week_start_equity = None

    for di, d in enumerate(union):
        e0 = equity
        day_contrib = {c: 0.0 for c in out["contrib"]}
        day_spread = day_fin = 0.0
        for m in markets:
            i = m.index.get(d)
            if i is None:
                continue
            name = m.name
            prev_t = last_close_t[name]
            if prev_t is None or i == 0:
                last_close_t[name] = m.t_close[i]
                continue
            n = expo[name]
            # 1) close -> open: price gap and rollovers before the open, on the old position
            gap = n * (m.o[i] / m.c[i - 1] - 1)
            n *= m.o[i] / m.c[i - 1]
            fin = _financing(m, n, prev_t, m.t_open[i])
            # 2) the rebalance at the open
            spread_cost = 0.0
            if name in pending:
                new = pending.pop(name)
                if cost_mode == "open":
                    spread_cost = abs(new - n) * m.execution_spread(i)
                elif cost_mode == "typical":
                    spread_cost = abs(new - n) * (m.typical_spread or 0.0)
                n = new
            # 3) open -> close on the (new) position, and the rollover at the close
            move = n * (m.c[i] / m.o[i] - 1)
            n *= m.c[i] / m.o[i]
            fin += _financing(m, n, m.t_open[i], m.t_close[i])
            if cost_mode == "none":
                fin = 0.0
            expo[name] = n
            last_close_t[name] = m.t_close[i]
            equity += gap + move - spread_cost + fin
            day_contrib[m.cluster] += (gap + move) / e0
            day_spread -= spread_cost / e0
            day_fin += fin / e0
            out["pnl"][name] += (gap + move) if started else 0.0
            out["spread"][name] += -spread_cost if started else 0.0
            out["financing"][name] += fin if started else 0.0
            if started:
                out["sign_by_day"][name].append(1 if n > 0 else -1 if n < 0 else 0)
        if started:
            out["dates"].append(d)
            out["returns"].append(equity / e0 - 1)
            out["equity"].append(equity)
            out["gross_leverage"].append(sum(abs(v) for v in expo.values()) / equity)
            for c, v in day_contrib.items():
                out["contrib"][c].append(v)
            out["spread_daily"].append(day_spread)
            out["financing_daily"].append(day_fin)

        if week_end[di]:
            idx = {m.name: m.last_index_on_or_before(d) for m in markets}
            ready = all(idx[m.name] + 1 >= MIN_CLOSES and idx[m.name] >= VOL_DAYS for m in markets)
            if not ready:
                continue
            if not started:
                started = True                          # returns count from the first execution on
                week_start_equity = equity
            else:
                out["weekly"].append((d, equity / week_start_equity - 1))
                week_start_equity = equity
            signals = {m.name: momentum_signal(m.c, idx[m.name]) for m in markets}
            vols = {m.name: daily_vol(m.c, idx[m.name]) for m in markets}
            lo = max(0, di - VOL_DAYS + 1)
            recent = {m.name: port_ret[m.name][lo:di + 1] for m in markets}
            weights = target_weights(signals, vols, recent, ann, target, cap)
            out["capped"] += sum(abs(w) >= cap for w in weights.values())
            out["decisions"].append((d, dict(weights), dict(signals)))
            for m in markets:
                pending[m.name] = weights[m.name] * equity
    return out


def _financing(m, notional, t0, t1):
    """OANDA financing on `notional` for the rollovers in (t0, t1] (negative = cost)."""
    if not m.rates or not notional:
        return 0.0
    rate = m.rates["long"] if notional > 0 else m.rates["short"]
    days = sum(m.rates["days"].get(wd, 1) for _, wd in rollovers_between(t0, t1))
    return abs(notional) * rate / 365 * days


# ---------------------------------------------------------------------------
# Statistics (plan sections 4-6)
# ---------------------------------------------------------------------------

def sharpe(returns, ann):
    r = np.asarray(returns)
    sd = r.std(ddof=1)
    return float(r.mean() / sd * math.sqrt(ann)) if sd > 0 else float("nan")


def annual_return(returns, ann):
    r = np.asarray(returns)
    growth = float(np.prod(1 + r))
    years = len(r) / ann
    return growth ** (1 / years) - 1 if years > 0 else float("nan")


def annual_vol(returns, ann):
    return float(np.std(returns, ddof=1) * math.sqrt(ann))


def block_bootstrap_mean(returns, block=20, n=5000, seed=20261115):
    """Circular block bootstrap of the mean: (2.5th percentile, 97.5th percentile)."""
    r = np.asarray(returns)
    size = len(r)
    rng = np.random.default_rng(seed)
    blocks = math.ceil(size / block)
    starts = rng.integers(0, size, size=(n, blocks))      # all random draws first: chunking can't change them
    means = np.empty(n)
    for lo in range(0, n, 250):                           # 250 resamples at a time (memory)
        s = starts[lo:lo + 250]
        idx = (s[:, :, None] + np.arange(block)[None, None, :]) % size
        means[lo:lo + 250] = r[idx.reshape(len(s), -1)[:, :size]].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def sub_period_returns(returns, parts=3):
    return [float(np.prod(1 + p) - 1) for p in np.array_split(np.asarray(returns), parts)]


def drawdown(dates, returns):
    """(worst drawdown as a fraction, peak date, trough date, recovery date or None)."""
    eq = np.cumprod(1 + np.asarray(returns))
    peak_val, peak_i = 1.0, None
    worst, w_peak, w_trough = 0.0, None, None
    for i, v in enumerate(eq):
        if v > peak_val:
            peak_val, peak_i = v, i
        dd = 1 - v / peak_val
        if dd > worst:
            worst, w_peak, w_trough = dd, peak_i, i
    if w_trough is None:
        return 0.0, None, None, None
    peak_level = eq[w_peak] if w_peak is not None else 1.0
    recovery = next((dates[i] for i in range(w_trough, len(eq)) if eq[i] >= peak_level), None)
    return worst, (dates[w_peak] if w_peak is not None else dates[0]), dates[w_trough], recovery


def yearly_returns(dates, returns):
    out = {}
    for d, r in zip(dates, returns):
        out[d.year] = out.get(d.year, 1.0) * (1 + r)
    return {y: v - 1 for y, v in out.items()}


def holding_days(sign_by_day):
    """Average length (market trading days) of runs of the same non-zero direction, over all markets."""
    runs = []
    for signs in sign_by_day.values():
        cur, length = 0, 0
        for s in signs:
            if s == cur and s != 0:
                length += 1
            else:
                if cur != 0 and length:
                    runs.append(length)
                cur, length = s, 1
        if cur != 0 and length:
            runs.append(length)
    return float(np.mean(runs)) if runs else float("nan")


def period_stats(dates, returns, ann, start, end):
    sel = [r for d, r in zip(dates, returns) if start <= d <= end]
    if len(sel) < 2:
        return None
    return {"annual_return": annual_return(sel, ann), "sharpe": sharpe(sel, ann),
            "total_return": float(np.prod(1 + np.asarray(sel)) - 1), "days": len(sel)}


def sr_daily_returns(backtest_rows, risk_pct=0.5):
    """
    The S/R strategy's daily returns (plan s.5): each filled trade adds
    trade_r x risk_pct% on the UTC date of trade_exit_time; weekdays, 0 if no exit.
    """
    by_day = {}
    for r in backtest_rows:
        if r.get("trade_result") not in ("Target Hit", "Stopped Out", "Time Exit") or not r.get("trade_r"):
            continue
        d = date.fromisoformat(r["trade_exit_time"][:10])
        by_day[d] = by_day.get(d, 0.0) + float(r["trade_r"]) * risk_pct / 100
    if not by_day:
        return [], []
    first, last = min(by_day), max(by_day)
    days = [date.fromordinal(o) for o in range(first.toordinal(), last.toordinal() + 1)
            if date.fromordinal(o).weekday() < 5]
    return days, [by_day.get(d, 0.0) for d in days]
