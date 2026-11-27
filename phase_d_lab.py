"""
Phase D: the pre-registered trend-following test (docs/PHASE_D_PLAN.md).

    python phase_d_lab.py            # download, run once, write the results

Runs the plan exactly once for the primary basket P and the secondary basket S:
the plan's run (full open spread + estimated financing) and the two
informational runs (no costs; typical spread). Writes
docs/PHASE_D_RESULTS.md, reports/phase_d_results.json and
reports/phase_d_equity.svg.
"""

import csv
import json
import os
import sys
from datetime import date, datetime

import numpy as np

from pipeline import oanda_data as od
from pipeline import tsmom as ts
from pipeline.candles import oanda_trading_day

SELECTION = os.path.join("reports", "phase_d_selection.json")
SURVEY = os.path.join("reports", "oanda_daily_history_survey.json")
RATES_OUT = os.path.join("reports", "phase_d_financing_rates.json")
RESULTS_JSON = os.path.join("reports", "phase_d_results.json")
SVG_OUT = os.path.join("reports", "phase_d_equity.svg")
RESULTS_MD = os.path.join("docs", "PHASE_D_RESULTS.md")
BACKTEST_LOG = os.path.join("reports", "tracker", "backtest_log.csv")

S_BASKET = [("XAU_USD", "metals"), ("XAG_USD", "metals"), ("WTICO_USD", "energy"),
            ("EUR_USD", "FX"), ("GBP_USD", "FX"), ("USD_JPY", "FX")]


def baskets():
    with open(SELECTION, encoding="utf-8") as f:
        sel = json.load(f)
    p = [(m["instrument"], m["cluster"]) for m in sel["selected"]]
    typical = {m["instrument"]: m["spread"] for m in sel["measured"]}
    return p, S_BASKET, typical


def history_starts():
    with open(SURVEY, encoding="utf-8") as f:
        return {x["instrument"]: x["daily_history_from"] for x in json.load(f)["instruments"]}


def download(client, instruments, verbose=True):
    starts = history_starts()
    for inst in instruments:
        start = int(datetime.fromisoformat(starts[inst]).timestamp()) - 7 * 86400
        rows = od.update_cache(client, inst, "D", start_ts=start, backfill=True)
        if verbose:
            print(f"  {inst:<12} {len(rows):>6} daily candles "
                  f"{oanda_trading_day(rows[0]['t'])} .. {oanda_trading_day(rows[-1]['t'])}", flush=True)


def candles(inst):
    """Cached daily candles as (trading date, open time, mid open, mid close, open spread fraction)."""
    out = []
    for r in od.load_cache(inst, "D"):
        spread = (r["ao"] - r["bo"]) / r["mo"] if r["mo"] > 0 else None
        out.append((oanda_trading_day(r["t"]), r["t"], r["mo"], r["mc"], spread))
    return out


def build_market(inst, cluster, rates, typical):
    """A tsmom.Market from the cache: Monday-Friday trading dates only (plan s.9 note)."""
    rows = [r for r in candles(inst) if r[0].weekday() < 5]
    return ts.Market(inst, cluster, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
                     [r[3] for r in rows], [r[4] for r in rows], rates, typical)


def fetch_rates(client, instruments):
    rates = {}
    for ins in client.instruments():
        if ins["name"] in instruments:
            rates[ins["name"]] = od.parse_financing(ins)
    with open(RATES_OUT, "w", encoding="utf-8") as f:
        json.dump({"fetched": datetime.now().strftime("%Y-%m-%d"), "rates": rates}, f, indent=1)
    return rates


def sr_rows():
    with open(BACKTEST_LOG, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def years_between(d0, d1):
    return (d1 - d0).days / 365.25


def summarize(name, markets, run, plan_run=True):
    """All the plan's report numbers for one run."""
    d, r, ann = run["dates"], np.asarray(run["returns"]), run["ann"]
    dd, peak, trough, rec = ts.drawdown(d, r)
    weekly = [w for _, w in run["weekly"]]
    years = len(r) / ann
    out = {
        "basket": name, "markets": [m.name for m in markets], "start": d[0].isoformat(), "end": d[-1].isoformat(),
        "days": len(r), "ann_factor": ann,
        "annual_return": ts.annual_return(r, ann), "volatility": ts.annual_vol(r, ann), "sharpe": ts.sharpe(r, ann),
        "max_drawdown": dd, "dd_peak": peak.isoformat() if peak else None,
        "dd_trough": trough.isoformat() if trough else None, "dd_recovered": rec.isoformat() if rec else None,
        "dd_length_days": ((rec or d[-1]) - peak).days if peak else 0,
        "winning_weeks": float(np.mean([w > 0 for w in weekly])) if weekly else None,
        "holding_days": ts.holding_days(run["sign_by_day"]),
        "yearly": {str(k): v for k, v in sorted(ts.yearly_returns(d, r).items())},
        "spread_drag": float(np.mean(run["spread_daily"]) * ann),
        "financing_drag": float(np.mean(run["financing_daily"]) * ann),
        "gross_arith": float(np.mean(r) * ann - np.mean(run["spread_daily"]) * ann - np.mean(run["financing_daily"]) * ann),
        "clusters": {c: {"annual_contribution": float(np.mean(v) * ann),
                         "sharpe": ts.sharpe(v, ann) if np.std(v) > 0 else None}
                     for c, v in run["contrib"].items()},
        "decade_2010s": ts.period_stats(d, r, ann, date(2010, 1, 1), date(2019, 12, 31)),
        "year_2022": ts.period_stats(d, r, ann, date(2022, 1, 1), date(2022, 12, 31)),
        "avg_gross_leverage": float(np.mean(run["gross_leverage"])),
        "max_gross_leverage": float(np.max(run["gross_leverage"])),
        "capped_weights": run["capped"], "rebalances": len(run["decisions"]),
    }
    eq = 100000 * np.cumprod(1 + r)
    peak_eq = np.maximum.accumulate(np.concatenate([[100000.0], eq]))[1:]
    out["account_100k"] = {"end_value": float(eq[-1]), "worst_drawdown_usd": float(np.max(peak_eq - eq)),
                           "worst_year": min(out["yearly"].items(), key=lambda kv: kv[1]),
                           "best_year": max(out["yearly"].items(), key=lambda kv: kv[1]), "years": years}
    if plan_run:
        out["bootstrap_mean_daily"] = ts.block_bootstrap_mean(r)
        out["mean_daily"] = float(r.mean())
        out["sub_periods"] = ts.sub_period_returns(r)
    return out


def sr_comparison(run):
    """Plan s.5 condition 5: Sharpe of TSMOM P vs the S/R lab over the dates both cover."""
    days, rets = ts.sr_daily_returns(sr_rows())
    first, last = max(days[0], run["dates"][0]), min(days[-1], run["dates"][-1])
    sr = [x for dd, x in zip(days, rets) if first <= dd <= last]
    tm = [x for dd, x in zip(run["dates"], run["returns"]) if first <= dd <= last]
    sr_ann = len(sr) / years_between(first, last)
    tm_ann = len(tm) / years_between(first, last)
    return {"from": first.isoformat(), "to": last.isoformat(),
            "sr_sharpe": ts.sharpe(sr, sr_ann), "tsmom_sharpe": ts.sharpe(tm, tm_ann),
            "sr_annual_return_at_10pct_vol": ts.sharpe(sr, sr_ann) * 0.10,
            "tsmom_annual_return_at_10pct_vol": ts.sharpe(tm, tm_ann) * 0.10}


def pass_rule(p, cmp):
    lo, hi = p["bootstrap_mean_daily"]
    checks = [
        ("Sharpe after costs >= 0.4", p["sharpe"] >= 0.4, f"{p['sharpe']:.2f}"),
        ("Bootstrap 95% range of mean daily return above 0", lo > 0,
         f"{lo * 1e4:+.2f} to {hi * 1e4:+.2f} bp/day (mean {p['mean_daily'] * 1e4:+.2f})"),
        ("Positive in >= 2 of 3 sub-periods", sum(x > 0 for x in p["sub_periods"]) >= 2,
         ", ".join(f"{x:+.1%}" for x in p["sub_periods"])),
        ("Worst drawdown <= 30%", p["max_drawdown"] <= 0.30, f"{p['max_drawdown']:.1%}"),
        ("Higher Sharpe than the S/R strategy (same dates)", cmp["tsmom_sharpe"] > cmp["sr_sharpe"],
         f"{cmp['tsmom_sharpe']:.2f} vs {cmp['sr_sharpe']:.2f} ({cmp['from']}..{cmp['to']})"),
    ]
    return all(ok for _, ok, _ in checks), checks


# ---------------------------------------------------------------------------
# Equity curve (SVG, no plotting library needed)
# ---------------------------------------------------------------------------

def equity_svg(series, path, title):
    """series: [(label, colour, dates, returns)] -> a simple log-scale growth-of-$100,000 chart."""
    W, H, L, R_, T, B = 900, 420, 70, 20, 40, 40
    curves = []
    for label, colour, dates, rets in series:
        eq = 100000 * np.cumprod(1 + np.asarray(rets))
        curves.append((label, colour, dates, eq))
    d0 = min(c[2][0] for c in curves).toordinal()
    d1 = max(c[2][-1] for c in curves).toordinal()
    lo = min(float(c[3].min()) for c in curves + [("", "", [], np.array([100000.0]))] if len(c[3]))
    hi = max(float(c[3].max()) for c in curves)
    lo, hi = np.log10(lo * 0.95), np.log10(hi * 1.05)

    def x(d):
        return L + (d.toordinal() - d0) / (d1 - d0) * (W - L - R_)

    def y(v):
        return T + (hi - np.log10(v)) / (hi - lo) * (H - T - B)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
             'font-family="Segoe UI, Arial, sans-serif" font-size="11">',
             f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
             f'<text x="{L}" y="22" font-size="14" font-weight="bold" fill="#222">{title}</text>']
    for v in (5000, 10000, 20000, 50000, 100000, 200000, 500000):
        if lo <= np.log10(v) <= hi:
            parts.append(f'<line x1="{L}" x2="{W - R_}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#e5e5e5"/>')
            parts.append(f'<text x="{L - 6}" y="{y(v) + 4:.1f}" text-anchor="end" fill="#666">${v / 1000:.0f}k</text>')
    for yr in range(date.fromordinal(d0).year + 1, date.fromordinal(d1).year + 1, 2):
        xx = x(date(yr, 1, 1))
        parts.append(f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{T}" y2="{H - B}" stroke="#f0f0f0"/>')
        parts.append(f'<text x="{xx:.1f}" y="{H - B + 16}" text-anchor="middle" fill="#666">{yr}</text>')
    for i, (label, colour, dates, eq) in enumerate(curves):
        step = max(1, len(eq) // 1500)
        pts = " ".join(f"{x(dd):.1f},{y(v):.1f}" for dd, v in list(zip(dates, eq))[::step])
        parts.append(f'<polyline fill="none" stroke="{colour}" stroke-width="1.6" points="{pts}"/>')
        parts.append(f'<rect x="{L + 10 + i * 260}" y="{T + 6}" width="14" height="3" fill="{colour}"/>')
        parts.append(f'<text x="{L + 30 + i * 260}" y="{T + 11}" fill="#222">{label}</text>')
    parts.append("</svg>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def pct(v, d=1):
    return "n/a" if v is None else f"{v * 100:+.{d}f}%"


def basket_section(title, b, info):
    lines = [f"### {title}", "",
             f"{len(b['markets'])} markets: {', '.join(b['markets'])}. Test period {b['start']} to {b['end']} "
             f"({b['days']} days, {b['days'] / b['ann_factor']:.1f} years; A = {b['ann_factor']:.1f} days/year).", "",
             "| | After costs (plan) | Typical spread (info) | No costs (info) |", "|---|---|---|---|"]
    rows = [("Annual return", "annual_return", pct), ("Volatility", "volatility", lambda v: f"{v * 100:.1f}%"),
            ("Sharpe", "sharpe", lambda v: f"{v:.2f}"), ("Worst drawdown", "max_drawdown", lambda v: f"-{v * 100:.1f}%")]
    for label, key, f in rows:
        lines.append(f"| {label} | **{f(b[key])}** | {f(info['typical'][key])} | {f(info['none'][key])} |")
    rec = b["dd_recovered"] or "not recovered by the end"
    lines += ["",
              f"- Worst drawdown: **-{b['max_drawdown'] * 100:.1f}%**, peak {b['dd_peak']}, bottom {b['dd_trough']}, "
              f"recovered {rec} ({b['dd_length_days']} calendar days from the peak).",
              f"- Winning weeks: {b['winning_weeks'] * 100:.0f}%. Average holding time: {b['holding_days']:.0f} trading days "
              f"per same-direction position.",
              f"- Costs per year: spread {pct(b['spread_drag'], 2)}, financing (estimate) {pct(b['financing_drag'], 2)}; "
              f"return before costs about {pct(b['gross_arith'], 1)} a year (arithmetic).",
              f"- Leverage: average gross {b['avg_gross_leverage']:.1f}x equity, highest {b['max_gross_leverage']:.1f}x; "
              f"a market hit the 5x cap {b['capped_weights']} times in {b['rebalances']} weekly rebalances.",
              f"- 2010s (2010-2019): {pct(b['decade_2010s']['annual_return'])} a year, Sharpe {b['decade_2010s']['sharpe']:.2f}. "
              f"2022: {pct(b['year_2022']['total_return'])} (Sharpe {b['year_2022']['sharpe']:.2f}).",
              f"- $100,000 demo account at 10% target volatility: **${b['account_100k']['end_value']:,.0f}** after "
              f"{b['account_100k']['years']:.1f} years; worst drawdown ${b['account_100k']['worst_drawdown_usd']:,.0f}; "
              f"worst year {b['account_100k']['worst_year'][0]} ({pct(b['account_100k']['worst_year'][1])}), "
              f"best {b['account_100k']['best_year'][0]} ({pct(b['account_100k']['best_year'][1])}).", "",
              "Per cluster (price P/L contribution before costs, % of equity per year; Sharpe of that stream):", "",
              "| Cluster | Contribution / year | Sharpe |", "|---|---|---|"]
    for c, v in b["clusters"].items():
        sh = f"{v['sharpe']:.2f}" if v["sharpe"] is not None else "n/a"
        lines.append(f"| {c} | {pct(v['annual_contribution'], 2)} | {sh} |")
    lines += ["", "Calendar-year returns (after costs; first and last years are partial):", "",
              "| " + " | ".join(b["yearly"]) + " |", "|" + "---|" * len(b["yearly"]),
              "| " + " | ".join(f"{v * 100:+.1f}%" for v in b["yearly"].values()) + " |", ""]
    return lines


def write_markdown(p, s, info_p, info_s, cmp, passed, checks):
    verdict = "PASS" if passed else "FAIL"
    lines = ["# Phase D results: pre-registered trend-following test", "",
             f"*Run {datetime.now():%Y-%m-%d %H:%M} by `phase_d_lab.py`, exactly as fixed in `docs/PHASE_D_PLAN.md` "
             "(committed before any result; one dated note on data cleaning, also before any result). "
             "Run once, no changes after seeing results.*", "",
             f"## Verdict for the primary basket: **{verdict}**", "",
             "| Condition (plan s.5) | Result | Value |", "|---|---|---|"]
    for name, ok, val in checks:
        lines.append(f"| {name} | {'pass' if ok else '**FAIL**'} | {val} |")
    lines += ["", f"Comparison footing (condition 5): Sharpe ratio, the same as annual return at equal volatility. "
              f"At 10% volatility, trend following would have made {pct(cmp['tsmom_annual_return_at_10pct_vol'])} a year "
              f"and the S/R strategy {pct(cmp['sr_annual_return_at_10pct_vol'])}, over {cmp['from']}..{cmp['to']}.", "",
              "## Results", ""]
    lines += basket_section("Primary basket P (pass rule applies)", p, info_p)
    lines += basket_section("Secondary basket S (the 6 current markets; reported only)", s, info_s)
    lines += ["Equity curves: `reports/phase_d_equity.svg` (growth of $100,000, log scale, after costs).", "",
              "Raw numbers: `reports/phase_d_results.json`. Financing rates used: `reports/phase_d_financing_rates.json` "
              "(today's rates applied to all history: an estimate).", ""]
    with open(RESULTS_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    p_list, s_list, typical = baskets()
    instruments = sorted({i for i, _ in p_list + s_list})
    client = od.OandaClient()
    print("Downloading / updating daily candles...")
    download(client, instruments, verbose=False)
    rates = fetch_rates(client, set(instruments))
    for inst in instruments:
        if typical.get(inst) is None:                          # S markets outside the P survey (gold, silver, WTI)
            from phase_d_select import typical_spread
            typical[inst] = typical_spread(client, inst)[0]
    results = {}
    for name, lst in (("P", p_list), ("S", s_list)):
        markets = [build_market(i, c, rates.get(i), typical.get(i)) for i, c in lst]
        runs = {mode: ts.run(markets, cost_mode=mode) for mode in ("open", "typical", "none")}
        results[name] = {"runs": runs, "markets": markets,
                         "summary": summarize(name, markets, runs["open"]),
                         "info": {m: summarize(name, markets, runs[m], plan_run=False) for m in ("typical", "none")}}
        b = results[name]["summary"]
        print(f"{name}: {b['start']}..{b['end']} annual {b['annual_return']:+.2%} vol {b['volatility']:.2%} "
              f"Sharpe {b['sharpe']:.2f} maxDD {b['max_drawdown']:.1%}")
    cmp = sr_comparison(results["P"]["runs"]["open"])
    passed, checks = pass_rule(results["P"]["summary"], cmp)
    for name, ok, val in checks:
        print(f"  [{'pass' if ok else 'FAIL'}] {name}: {val}")
    print(f"VERDICT (primary basket): {'PASS' if passed else 'FAIL'}")
    equity_svg([("Primary basket P (15 markets), after costs", "#1f6feb",
                 results["P"]["runs"]["open"]["dates"], results["P"]["runs"]["open"]["returns"]),
                ("Secondary basket S (6 current markets), after costs", "#d97706",
                 results["S"]["runs"]["open"]["dates"], results["S"]["runs"]["open"]["returns"])],
               SVG_OUT, "Phase D trend following: growth of $100,000 at 10% target volatility (log scale)")
    with open(RESULTS_JSON, "w", encoding="utf-8") as f:
        json.dump({"verdict": "PASS" if passed else "FAIL",
                   "checks": [{"condition": n, "ok": ok, "value": v} for n, ok, v in checks],
                   "sr_comparison": cmp,
                   "P": results["P"]["summary"], "P_info": results["P"]["info"],
                   "S": results["S"]["summary"], "S_info": results["S"]["info"],
                   "typical_spreads": typical}, f, indent=1, default=str)
    write_markdown(results["P"]["summary"], results["S"]["summary"], results["P"]["info"], results["S"]["info"],
                   cmp, passed, checks)
    print(f"Wrote {RESULTS_MD}, {RESULTS_JSON}, {SVG_OUT}")
    return 0


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--inspect":
    # calendar inspection only (no returns): weekend-dated candles and duplicate dates per market
    p, s, _ = baskets()
    client = od.OandaClient()
    download(client, sorted({i for i, _ in p + s}))
    for inst in sorted({i for i, _ in p + s}):
        rows = candles(inst)
        dates = [r[0] for r in rows]
        weekend = [d for d in dates if d.weekday() >= 5]
        dup = len(dates) - len(set(dates))
        bad_spread = sum(1 for r in rows if r[4] is None or r[4] <= 0)
        print(f"  {inst:<12} weekend-dated {len(weekend):>4} (years {sorted({d.year for d in weekend})[:6]}) "
              f"duplicates {dup}  open spread <= 0: {bad_spread}")
    sys.exit(0)


if __name__ == "__main__":
    sys.exit(main())
