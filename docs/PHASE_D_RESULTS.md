# Phase D results: pre-registered trend-following test

*Run 2026-11-15 22:30 by `phase_d_lab.py`, exactly as fixed in `docs/PHASE_D_PLAN.md` (committed before any result; one dated note on data cleaning, also before any result). Run once, no changes after seeing results.*

## Verdict for the primary basket: **FAIL**

| Condition (plan s.5) | Result | Value |
|---|---|---|
| Sharpe after costs >= 0.4 | **FAIL** | -0.86 |
| Bootstrap 95% range of mean daily return above 0 | **FAIL** | -5.53 to -2.01 bp/day (mean -3.74) |
| Positive in >= 2 of 3 sub-periods | **FAIL** | +4.2%, -70.8%, -67.3% |
| Worst drawdown <= 30% | **FAIL** | 93.1% |
| Higher Sharpe than the S/R strategy (same dates) | **FAIL** | -0.86 vs -0.32 (2004-08-23..2026-11-12) |

Comparison footing (condition 5): Sharpe ratio, the same as annual return at equal volatility. At 10% volatility, trend following would have made -8.6% a year and the S/R strategy -3.2%, over 2004-08-23..2026-11-12.

## Results

### Primary basket P (pass rule applies)

15 markets: USD_JPY, USD_CAD, EUR_USD, USD_SGD, GBP_USD, DE10YB_EUR, USB02Y_USD, UK10YB_GBP, BCO_USD, XCU_USD, US30_USD, DE30_EUR, UK100_GBP, CH20_CHF, JP225Y_JPY. Test period 2004-08-23 to 2026-11-13 (5778 days, 22.2 years; A = 259.9 days/year).

| | After costs (plan) | Typical spread (info) | No costs (info) |
|---|---|---|---|
| Annual return | **-9.9%** | -7.4% | +3.8% |
| Volatility | **11.3%** | 11.3% | 11.3% |
| Sharpe | **-0.86** | -0.63 | 0.39 |
| Worst drawdown | **-93.1%** | -88.0% | -29.9% |

- Worst drawdown: **-93.1%**, peak 2009-03-09, bottom 2026-11-09, recovered not recovered by the end (6458 calendar days from the peak).
- Winning weeks: 46%. Average holding time: 33 trading days per same-direction position.
- Costs per year: spread -4.58%, financing (estimate) -9.53%; return before costs about +4.4% a year (arithmetic).
- Leverage: average gross 4.4x equity, highest 11.5x; a market hit the 5x cap 91 times in 1161 weekly rebalances.
- 2010s (2010-2019): -13.7% a year, Sharpe -1.28. 2022: +13.2% (Sharpe 1.07).
- $100,000 demo account at 10% target volatility: **$9,965** after 22.2 years; worst drawdown $129,707; worst year 2016 (-25.3%), best 2008 (+22.4%).

Per cluster (price P/L contribution before costs, % of equity per year; Sharpe of that stream):

| Cluster | Contribution / year | Sharpe |
|---|---|---|
| FX | +1.03% | 0.18 |
| bonds | +1.88% | 0.43 |
| energy | +0.48% | 0.23 |
| metals | +0.50% | 0.25 |
| stock indices | +0.49% | 0.08 |

Calendar-year returns (after costs; first and last years are partial):

| 2004 | 2005 | 2006 | 2007 | 2008 | 2009 | 2010 | 2011 | 2012 | 2013 | 2014 | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| +10.5% | -0.2% | -0.9% | +1.1% | +22.4% | -7.1% | -4.1% | -15.2% | -14.4% | -7.0% | -16.4% | -7.0% | -25.3% | -11.0% | -19.6% | -14.2% | -15.9% | -12.8% | +13.2% | -22.7% | -15.2% | -18.6% | -22.5% |

### Secondary basket S (the 6 current markets; reported only)

6 markets: XAU_USD, XAG_USD, WTICO_USD, EUR_USD, GBP_USD, USD_JPY. Test period 2007-03-12 to 2026-11-13 (5113 days, 19.7 years; A = 259.9 days/year).

| | After costs (plan) | Typical spread (info) | No costs (info) |
|---|---|---|---|
| Annual return | **-3.0%** | +1.0% | +3.2% |
| Volatility | **11.8%** | 11.8% | 11.8% |
| Sharpe | **-0.20** | 0.14 | 0.33 |
| Worst drawdown | **-56.6%** | -37.6% | -33.5% |

- Worst drawdown: **-56.6%**, peak 2008-11-20, bottom 2026-11-09, recovered not recovered by the end (6567 calendar days from the peak).
- Winning weeks: 49%. Average holding time: 33 trading days per same-direction position.
- Costs per year: spread -4.92%, financing (estimate) -1.26%; return before costs about +3.9% a year (arithmetic).
- Leverage: average gross 1.7x equity, highest 4.5x; a market hit the 5x cap 0 times in 1028 weekly rebalances.
- 2010s (2010-2019): -4.9% a year, Sharpe -0.39. 2022: +14.1% (Sharpe 1.10).
- $100,000 demo account at 10% target volatility: **$55,138** after 19.7 years; worst drawdown $69,733; worst year 2017 (-25.1%), best 2008 (+15.0%).

Per cluster (price P/L contribution before costs, % of equity per year; Sharpe of that stream):

| Cluster | Contribution / year | Sharpe |
|---|---|---|
| FX | +1.23% | 0.16 |
| energy | +0.74% | 0.17 |
| metals | +1.88% | 0.30 |

Calendar-year returns (after costs; first and last years are partial):

| 2007 | 2008 | 2009 | 2010 | 2011 | 2012 | 2013 | 2014 | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| +5.2% | +15.0% | -14.4% | +6.7% | -11.0% | -4.4% | +10.8% | +7.0% | -9.7% | -14.7% | -25.1% | +10.5% | -12.1% | -1.0% | -1.0% | +14.1% | -13.9% | -3.0% | +12.6% | -16.0% |

Equity curves: `reports/phase_d_equity.svg` (growth of $100,000, log scale, after costs).

Raw numbers: `reports/phase_d_results.json`. Financing rates used: `reports/phase_d_financing_rates.json` (today's rates applied to all history: an estimate).

---

## What this means (written after the run, by hand)

**The pre-registered test FAILS, on all five conditions.** Under the plan's
rule there is no retest and no tweak. Trend following, as specified, does not
go forward to live trading.

**Why it fails.**

- **Before costs** the strategy does roughly what the research says it should
  on these markets: +3.8% a year at 11% volatility, Sharpe 0.39, worst
  drawdown −30%, and every cluster contributes positively (bonds the most).
  That is a weak edge. Even with zero costs it would narrowly miss the
  Sharpe ≥ 0.4 bar, and the 2010s were poor, as the research warned.
- **Costs are bigger than the edge**, about 14% a year in total:
  - **Financing (estimate): −9.5% a year.** OANDA charges financing on index
    and bond CFDs on longs, and on bonds on both longs and shorts. Today's
    rates are 2–6.5% a year. Equal-risk sizing pushes the calmest market, the
    US 2-year note, to the 5× cap (1.8× equity on average), so it alone costs
    about 3% a year.
  - **Spread: −4.6% a year**, charged as a full spread at the Sunday/Monday
    open, the least liquid quote of the week. With the typical spread instead,
    the loss is −7.4% a year rather than −9.9%: still a clear fail.
- **The secondary basket** (the bot's 6 current markets) is also negative after
  costs: −3.0% a year, Sharpe −0.20. It loses less because it holds no bond or
  index CFDs, but its spread costs (−4.9% a year) still exceed its +3.9%
  before costs.
- **Condition 5:** over the same dates, the current S/R strategy had a Sharpe
  of −0.32 against trend following's −0.86. Both lose money, and on OANDA
  with these costs trend following loses more.

**How much to trust it.** The two biggest costs are estimates that may be too
harsh:
- Today's financing rates applied to 2009–2021, when real rates were near
  zero, overstate those years.
- Index CFD longs on OANDA also receive dividend credits, which this test
  leaves out (about 2% a year on the long side).
- Charging a full spread on every change at the weekly open is deliberately
  conservative.

Even ignoring all three, the edge **before** costs (Sharpe 0.39 on 15
markets) would fail the pre-registered bar. That makes the verdict robust:
there's no realistic cost assumption under which this version clearly passes.
Trend following needs many more markets and much cheaper access (futures
rather than CFDs) to work well. On this OANDA account, with CFD financing,
it doesn't.

**What was not done:** no other lookbacks, volatility targets, filters,
markets or caps were tried after the results. Because it failed, no design
note for live trading was written.

**Process record:** plan commit `3b1e4ba`; one dated data-cleaning note
(weekend-dated candles excluded), committed in `4904bb1` before any result;
one run. The script was run a second time only to fix the chart's y-axis
labels, and every number in `reports/phase_d_results.json` was byte-identical.
