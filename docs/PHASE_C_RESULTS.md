# Phase C — Trade Geometry: Results

*Ran 2026-10-07 with `python geometry_lab.py`, following `docs/PHASE_C_PLAN.md` (committed
`3d8c648`, unchanged since). Raw output: `reports/phase_c_lab_results.json`. The first
attempt crashed while downloading data, before any variant ran; the only change before the
rerun was a data-lookup bug fix (`bea1297`).*

## Plain-English summary

Of the three geometry changes, **capping reward:risk at 2:1 (C3)** helped the most: on the
test year it cut the average loss per trade from −0.124R to −0.041R, a gain of +0.083R
whose 95% range (+0.031 to +0.139) is clearly above zero. It **passes** the pre-set rule
and is switched on for the demo.

**It does not make the strategy profitable.** The test-year average is still slightly
negative, and its range (−0.115 to +0.035) includes zero. Not entering "backwards"
setups (C1) also passed, by a hair. Daily-ATR stops (C2) and all three combined did not.

## Tune period (decisions before 2025-10-02) — used only to pick settings

| Variant | Setups | Filled | Fill rate | Win rate | Avg R | Avg size (median, >3× share) |
|---|---|---|---|---|---|---|
| Baseline | 5,438 | 2,157 | 39.7% | 27.4% | −0.145 | 0.6× (0.4×, 3%) |
| C1 N=0.5 | 853 | 731 | 85.7% | 26.5% | −0.149 | 0.7× (0.4×, 4%) |
| C1 N=1.0 | 2,127 | 1,544 | 72.6% | 27.3% | −0.147 | 0.6× (0.4×, 3%) |
| **C1 N=1.5** ← chosen | 3,006 | 1,888 | 62.8% | 27.6% | −0.140 | 0.6× (0.4×, 2%) |
| C2 M=0.5 | 5,221 | 1,971 | 37.8% | 34.4% | −0.129 | 0.4× (0.3×, 0%) |
| **C2 M=1.0** ← chosen | 4,377 | 1,333 | 30.5% | 44.0% | −0.076 | 0.3× (0.2×, 0%) |
| **C3 K=2** ← chosen | 5,438 | 2,157 | 39.7% | 34.3% | −0.093 | 0.6× (0.4×, 3%) |
| C3 K=3 | 5,438 | 2,157 | 39.7% | 29.6% | −0.118 | 0.6× (0.4×, 3%) |
| C3 K=4 | 5,438 | 2,157 | 39.7% | 28.3% | −0.117 | 0.6× (0.4×, 3%) |

All tune-chosen values beat the baseline on tune, and none collapsed the fill rate.

## Test period (2025-10-02 onwards) — the decision

95% intervals are day-clustered bootstrap, 5,000 resamples; improvement intervals are
paired by trading day.

| Variant | Setups | Filled | Fill rate | Win rate | Avg R (95% CI) | Improvement vs baseline (95% CI) | Avg size (median, >3×) | Result |
|---|---|---|---|---|---|---|---|---|
| Baseline | 3,807 | 1,811 | 47.6% | 27.2% | −0.124 (−0.213 to −0.035) | — | 0.6× (0.4×, 2%) | — |
| C1 N=1.5 | 2,392 | 1,599 | 66.8% | 27.5% | −0.096 (−0.188 to +0.003) | +0.029 (+0.002 to +0.056) | 0.5× (0.4×, 1%) | **PASS** |
| C2 M=1.0 | 2,835 | 1,060 | 37.4% | 41.3% | −0.137 (−0.203 to −0.070) | −0.012 (−0.084 to +0.062) | 0.2× (0.2×, 0%) | FAIL |
| **C3 K=2** | 3,807 | 1,811 | 47.6% | 34.8% | **−0.041 (−0.115 to +0.035)** | **+0.083 (+0.031 to +0.139)** | 0.6× (0.4×, 2%) | **PASS — winner** |
| Combined | 1,420 | 848 | 59.7% | 42.6% | −0.100 (−0.174 to −0.028) | +0.024 (−0.056 to +0.100) | 0.2× (0.2×, 0%) | FAIL |

Fill rate: every variant stays ≥ 50% of the baseline's 47.6% (the lowest is C2 at 37.4%).

## Decision (by the fixed rule)

- **C3 (max_reward_risk = 2)** passes with the largest improvement, so it's switched on in
  `strategy_config.json` for the OANDA demo. C1 and C2 stay off.
- Combined fails. C2 helps the win rate (41%) but its wider stops leave fewer trades and
  smaller wins, and it drags the combination down.

## What this means (honest reading)

1. **Better, not good.** C3 removes the 10–35:1 long-shot targets that rarely got hit. The
   win rate rises from 27% to 35% and the loss per trade drops by two-thirds. The test-year
   average is still below zero, so **no evidence of an edge**; the demo now loses less per trade.
2. **C1's pass is marginal.** Its improvement range starts at +0.002, and four variants were
   tested on the same test year, so one borderline pass is quite possibly luck.
3. **C1 + C3 together was not tested.** The plan only allowed "all three combined", and
   testing C1+C3 now on the same test year would be choosing after seeing results. It
   belongs in a future pre-registered test on new data (e.g. the next months of demo trading).
4. **The 3× exposure cap is rarely the binding limit here.** In the lab the average position
   is 0.6× the balance (median 0.4×) and only ~2% of trades exceed 3×. Those are mostly
   EUR/GBP/JPY with their very tight hourly stops, which is why the live EUR/GBP orders were 3.7–4.6×.
   C3 doesn't change the stop, so position sizes are unchanged under C3.
