"""
Phase C geometry lab — runs the pre-registered test in docs/PHASE_C_PLAN.md.

    python geometry_lab.py

1. Downloads the same history the live-parity backtester uses (once).
2. TUNE (decisions before 2025-10-02): runs the baseline and every candidate
   value of C1 / C2 / C3 and picks each change's value by the plan's rule.
   Test-period numbers are not shown at this stage.
3. TEST (2025-10-02 onwards): baseline, each change alone at its tune value,
   and all three combined; day-clustered bootstrap CIs; applies the pass rule.
4. Saves everything to reports/phase_c_lab_results.json.

Changes nothing in the live setup — strategy_config.json is only edited by hand
(and only if a variant passes).
"""

import json
import os
import random
import statistics
import sys
from collections import defaultdict

from pipeline.Assets import ASSETS
from pipeline import parity_backtester as pb
from pipeline.self_trainer import load_live_weights
from pipeline.strategy_config import OFF

SPLIT = "2025-10-02"          # tune < SPLIT <= test   (docs/PHASE_C_PLAN.md)
GRID = {
    "C1": ("no_backwards_max_daily_atr", [0.5, 1.0, 1.5]),
    "C2": ("stop_daily_atr_mult", [0.5, 1.0]),
    "C3": ("max_reward_risk", [2, 3, 4]),
}
RESAMPLES, SEED = 5000, 20261007
RISK_PCT = 0.5
RESULTS_PATH = os.path.join("reports", "phase_c_lab_results.json")


def geometry(**switches):
    g = dict(OFF); g.update(switches)
    return g


def run_variant(data, weights, g):
    """All 17 assets through the parity backtester with geometry g -> list of trade dicts."""
    out = []
    for asset, (hourly, daily, cot) in data.values():
        params = weights.get("entry_params", {}).get(pb.mode_of(asset))
        for r in pb.run_asset(asset, hourly, daily, cot, params, geometry=g):
            if r["entry_price"] == "":
                continue
            e, s = float(r["entry_price"]), float(r["stop_loss"])
            out.append({
                "date": r["timestamp"][:10], "asset": r["asset"],
                "filled": r["trade_result"] in ("Target Hit", "Stopped Out", "Time Exit"),
                "r": float(r["trade_r"]) if r["trade_r"] != "" else None,
                "notional_x": RISK_PCT / 100 * e / abs(e - s) if e != s else None,
            })
    return out


def split(trades, part):
    return [t for t in trades if (t["date"] < SPLIT) == (part == "tune")]


def by_day(trades):
    d = defaultdict(list)
    for t in trades:
        if t["filled"]:
            d[t["date"]].append(t["r"])
    return d


def boot_mean_ci(trades, rng):
    days = by_day(trades)
    keys = list(days)
    if not keys:
        return None, None
    means = []
    for _ in range(RESAMPLES):
        s = n = 0
        for k in rng.choices(keys, k=len(keys)):
            s += sum(days[k]); n += len(days[k])
        if n:
            means.append(s / n)
    means.sort()
    return means[int(0.025 * len(means))], means[int(0.975 * len(means))]


def boot_diff_ci(variant, base, rng):
    """Paired by trading day: the same resampled days for both."""
    dv, db = by_day(variant), by_day(base)
    keys = sorted(set(dv) | set(db))
    diffs = []
    for _ in range(RESAMPLES):
        sv = nv = sb = nb = 0
        for k in rng.choices(keys, k=len(keys)):
            sv += sum(dv.get(k, ())); nv += len(dv.get(k, ()))
            sb += sum(db.get(k, ())); nb += len(db.get(k, ()))
        if nv and nb:
            diffs.append(sv / nv - sb / nb)
    if not diffs:
        return None, None
    diffs.sort()
    return diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs))]


def stats(trades):
    filled = [t for t in trades if t["filled"]]
    rs = [t["r"] for t in filled]
    nx = [t["notional_x"] for t in filled if t["notional_x"] is not None]
    return {
        "setups": len(trades), "filled": len(filled),
        "fill_rate": len(filled) / len(trades) if trades else 0.0,
        "win_rate": sum(r > 0 for r in rs) / len(rs) if rs else 0.0,
        "avg_r": statistics.mean(rs) if rs else float("nan"),
        "avg_notional_x": statistics.mean(nx) if nx else float("nan"),
        "median_notional_x": statistics.median(nx) if nx else float("nan"),
        "share_over_3x": sum(x > 3 for x in nx) / len(nx) if nx else 0.0,
    }


def fmt_ci(ci):
    return "n/a" if ci[0] is None else f"{ci[0]:+.3f} to {ci[1]:+.3f}"


def passes(s, base):
    """The fixed pass rule (docs/PHASE_C_PLAN.md)."""
    lo = s["improvement_ci"][0]
    return bool(s["improvement"] > 0 and lo is not None and lo > 0
                and s["fill_rate"] >= 0.5 * base["fill_rate"])


def fmt(s):
    return (f"setups {s['setups']:5}  filled {s['filled']:5}  fill {100*s['fill_rate']:5.1f}%  "
            f"win {100*s['win_rate']:5.1f}%  avgR {s['avg_r']:+.3f}  "
            f"size {s['avg_notional_x']:.1f}x (median {s['median_notional_x']:.1f}x, >3x {100*s['share_over_3x']:.0f}%)")


def main():
    weights = load_live_weights()
    print("Downloading history (same as backtest.py)...", flush=True)
    data = {}                                   # display_name -> (asset, (hourly, daily, cot))
    for a in ASSETS.values():
        data[a["display_name"]] = (a, pb.fetch_history(a))
    runs = {}

    def run(name, g):
        if name not in runs:
            print(f"  running {name} {({k: v for k, v in g.items() if v is not None}) or '(baseline)'}...", flush=True)
            runs[name] = {"geometry": g, "trades": run_variant(data, weights, g)}
        return runs[name]["trades"]

    # ---------------- TUNE ----------------
    print("\n=== TUNE (decisions before %s) ===" % SPLIT)
    base_tune = stats(split(run("baseline", geometry()), "tune"))
    print(f"baseline        {fmt(base_tune)}")
    chosen, tune_table = {}, {}
    for change, (key, values) in GRID.items():
        candidates = []
        for v in values:
            name = f"{change}={v}"
            s = stats(split(run(name, geometry(**{key: v})), "tune"))
            tune_table[name] = s
            ok = s["fill_rate"] >= 0.5 * base_tune["fill_rate"]
            print(f"{name:15} {fmt(s)}{'' if ok else '   [fill rate collapsed - not eligible]'}")
            if ok:
                candidates.append((s["avg_r"], s["filled"], v))
        if candidates:
            best = max(candidates)          # highest tune avg R; ties -> more trades
            chosen[change] = (key, best[2], best[0] > base_tune["avg_r"])
        else:
            chosen[change] = (key, None, False)
        k, v, beats = chosen[change]
        print(f"  -> {change} tune choice: {k} = {v}  ({'beats' if beats else 'does NOT beat'} baseline on tune)\n")

    # ---------------- TEST ----------------
    finals = {"baseline": geometry()}
    for change, (key, v, _) in chosen.items():
        if v is not None:
            finals[change] = geometry(**{key: v})
    finals["combined"] = geometry(**{k: v for k, v, _ in chosen.values() if v is not None})

    print("=== TEST (decisions from %s on) — final variants only ===" % SPLIT)
    rng = random.Random(SEED)
    base_test_trades = split(run("baseline", finals["baseline"]), "test")
    base_test = stats(base_test_trades)
    base_test["ci"] = boot_mean_ci(base_test_trades, rng)
    report = {"split": SPLIT, "chosen": {c: {"key": k, "value": v, "beats_baseline_on_tune": b}
                                         for c, (k, v, b) in chosen.items()},
              "tune": {"baseline": base_tune, **tune_table}, "test": {"baseline": base_test}}
    print(f"baseline   {fmt(base_test)}  CI {fmt_ci(base_test['ci'])}")
    for name, g in finals.items():
        if name == "baseline":
            continue
        run_name = name if name == "combined" else f"{name}={chosen[name][1]}"
        trades = split(run(run_name, g), "test")
        s = stats(trades)
        s["ci"] = boot_mean_ci(trades, rng)
        s["improvement"] = s["avg_r"] - base_test["avg_r"]
        s["improvement_ci"] = boot_diff_ci(trades, base_test_trades, rng)
        s["fill_ok"] = s["fill_rate"] >= 0.5 * base_test["fill_rate"]
        s["passes"] = passes(s, base_test)
        s["geometry"] = {k: v for k, v in g.items() if v is not None}
        report["test"][name] = s
        print(f"{name:10} {fmt(s)}  CI {fmt_ci(s['ci'])}\n"
              f"{'':10} improvement {s['improvement']:+.3f} (CI {fmt_ci(s['improvement_ci'])}), "
              f"fill ok: {s['fill_ok']}  ->  {'PASS' if s['passes'] else 'FAIL'}")

    passing = [(report["test"][n]["improvement"], n) for n in finals if n != "baseline" and report["test"][n]["passes"]]
    report["winner"] = max(passing)[1] if passing else None
    print("\nWINNER:", report["winner"] or "none - live stays unchanged")
    os.makedirs("reports", exist_ok=True)
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"Saved {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
