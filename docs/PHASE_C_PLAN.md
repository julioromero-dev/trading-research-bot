# Phase C — Trade Geometry: Pre-Registered Test Plan

*Written and committed **before** any Phase C result was computed (2026-10-07). Nothing in
this file may be changed after results are seen. Results go in `docs/PHASE_C_RESULTS.md`.*

## Lab

- **Engine:** the live-parity backtester (`pipeline/parity_backtester.py`), same data for
  every variant. Only `generate_entry_exit` geometry differs between variants; bias,
  confidence, decision logic, data and grading are identical.
- **Lab period:** 2023-11-29 to 2026-09-30 (1,036 days; assets start at different dates
  depending on Yahoo's hourly history).
- **Split (chronological):** **tune** = decisions dated **before 2025-10-02** (first 65%);
  **test** = decisions dated **2025-10-02 or later** (last 35%). Settings are chosen on tune
  only. The test period is used once per final variant.
- **Trade metric:** each filled trade's R from the B2 rule (limit entry may fill until the
  close of trading day 5; target, stop, or time exit at that close; gap-through stops exit
  at the open).

## Variants (each behind a switch in `strategy_config.json`; all OFF = today's live geometry)

| Change | Rule | Values tried on tune |
|---|---|---|
| **C1** no backwards setups | Long only if price − support ≤ N × **daily** ATR; short only if resistance − price ≤ N × **daily** ATR; otherwise no trade (Wait) | N ∈ {0.5, 1.0, 1.5} |
| **C2** stop on the levels' timeframe | stop = support − M × **daily** ATR (long) / resistance + M × daily ATR (short), instead of stop_multiplier × hourly ATR | M ∈ {0.5, 1.0} |
| **C3** reward:risk cap | if R:R > K, target = entry ± K × risk (R:R = K) | K ∈ {2, 3, 4} |

Daily ATR = Wilder ATR(14) on the same daily candles live uses for support/resistance
(3 months, including today's partial day).

**Why daily ATR in C1:** support/resistance are daily-scale levels. N × *hourly* ATR with
N ≤ 1.5 is about 0.05–0.15% of price for EUR/USD, which would allow almost no setups.
This choice is fixed here, before results.

The existing 1:1 minimum R:R filter, entry buffer and target shave are unchanged in all variants.

## Choosing settings on tune

For each change separately: pick the value with the **highest tune average R per filled
trade**, among values whose tune fill rate is ≥ 50% of the baseline's tune fill rate.
Ties go to the value that keeps more trades. If no value beats the baseline on tune, the
change is still reported on test with its best tune value, but it can't pass (see below).
**Combined** = all three changes at their tune-chosen values.

## Reported on the test period

For baseline, C1, C2, C3 (each alone, tune-chosen value) and combined:
number of setups, filled trades, fill rate (filled ÷ setups), win rate (R > 0), average R
with 95% CI, improvement vs baseline with 95% CI, and average position size as notional ÷
balance (at 0.5% risk: 0.005 × entry ÷ |entry − stop|), plus the share of trades above 3×
(which the exposure cap would block on their own).

**Confidence intervals:** day-clustered bootstrap, 5,000 resamples, seed 20261007. Each
resample draws trading days with replacement and takes all trades on those days, because
trades on the same day across 17 assets are correlated. The improvement CI resamples the
same days for both variant and baseline (paired by day).

## Pass rule (fixed)

A variant passes only if, on the **test** period:
1. its average R per filled trade is **higher than the baseline's**, **and**
2. the 95% CI of the improvement is **entirely above zero**, **and**
3. its fill rate is **≥ 50% of the baseline's test fill rate** ("doesn't collapse").

If more than one variant passes, the one with the largest average improvement is
activated. If **combined** passes, it's preferred over a single change only if its
improvement is larger. If nothing passes, **live stays unchanged** (all switches off).

If the winner is activated, live (still the OANDA demo) switches to it via
`strategy_config.json`. Nothing else changes.
