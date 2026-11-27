# Phase D plan: pre-registered trend-following test

**Written and committed 2026-11-15, BEFORE any strategy result was computed.
This file is never edited after that commit. If a bug forces a change, a dated
note is added in section 9 (at the end), explaining it, before anything is re-run.**

What has been looked at so far: only (a) where each OANDA instrument's daily
history starts (`reports/oanda_daily_history_survey.json`) and (b) typical
spreads (section 3). No returns, signals or strategy results of any kind have
been computed for this test.

Context: the current support/resistance strategy loses money on OANDA history
(`docs/DATA_AND_GRADING_2026-11-15.md`: −0.044R per filled trade after costs,
95% range −0.076 to −0.012). The bot stays paused; no live trading code changes.

---

## 1. The strategy (fixed from published research: no tuning, no parameter search)

Time-series momentum as in Hurst, Ooi and Pedersen, *A Century of Evidence on
Trend-Following Investing* (AQR, 2017).

- **Signal** per market at each rebalance: the average of the signs of its
  past 1-month, 3-month and 12-month price returns, i.e. −1, −1/3, +1/3 or +1
  (0 only if a return is exactly zero). Months = 21, 63 and 252 of that
  market's own trading days. Return over k days = close(t) / close(t−k) − 1,
  on OANDA **mid** daily closes.
- **Sizing.** Each market targets the same risk. raw weight = signal ÷ σ,
  where σ = the annualized standard deviation of the market's last 60 daily
  close-to-close mid returns. The whole portfolio is then scaled to **10%
  annual volatility**: one factor k for all markets, k = 10% ÷ (annualized
  standard deviation of the raw-weighted portfolio's daily returns over the
  last 60 portfolio days, using each market's actual returns, 0 on days it
  didn't trade). Weight = notional exposure as a multiple of account equity.
- **Leverage cap: 5× equity per market.** After scaling, each weight is clipped
  to [−5, +5]. Nothing is redistributed. Why 5×: OANDA's Canadian retail margin
  allows about 20:1 on indices and bonds and 50:1 on major FX. 5× keeps each
  position at about a quarter of equity in margin at most, and only binds for
  the calmest markets (e.g. the US 2-year note in the low-volatility 2010s).
- **Rebalance weekly** at the Friday close: signals, volatilities and k use
  only daily candles that **closed by then** (the trading day ending Friday
  17:00 New York). Each market trades at the **open of its next daily
  candle** (normally Sunday 17:00 New York, the start of Monday's trading day).
  A market with no Friday candle (holiday) uses its latest earlier close.
- **No stops** other than the signal. Between rebalances, units are held, so
  exposure drifts with price.
- **Account return.** Each market's P/L is its price return in its own quote
  currency times its exposure. Currency conversion of P/L is ignored, a
  second-order effect for an account in one currency. Cash earns nothing.

## 2. Costs

- **Spread.** Every change in position pays the **full** bid/ask spread on the
  notional traded: cost = |Δexposure| × (ask open − bid open) ÷ mid open, using
  the execution candle's own opening quotes. This is conservative twice over.
  Many studies charge half the spread per trade, and the Sunday/Monday open is
  the least liquid time of the week. If that candle's open spread is missing
  or ≤ 0, the market's median open spread over the previous 260 candles is used.
- **Financing** on held positions, an **ESTIMATE**: OANDA's current long/short
  annual rates (`/v3/accounts/{id}/instruments`, fetched on the test day),
  applied to all history as in G2. For each daily candle a position is held
  through (from one close to the next), cost = exposure × rate ÷ 365 ×
  OANDA's "days charged" for the weekday of that rollover (FX and metals:
  Wednesday ×3, weekend 0). Real past rates were very different (e.g. near
  zero in 2009–2021), so this is an order-of-magnitude figure.

## 3. Markets (chosen by rule before any result)

Rule (`phase_d_select.py`, output in `reports/phase_d_selection.json`):

1. Candidates: instruments whose OANDA daily history starts in 2004 or earlier
   (90 of 123).
2. **Typical spread** = the median, over all H1 candles from 2025-11-14 to
   2026-11-14, of (ask close − bid close) ÷ mid close. Eligible if **< 0.05%**.
3. Clusters: FX, stock indices, bonds, energy, metals, agriculture. Within a
   cluster, instruments on the same underlying count once, keeping the
   lowest-spread one. Same underlying means: US bonds of any maturity; US
   indices; euro-area indices (DE30, FR40, EU50); Japan 225 in USD or JPY;
   WTI and Brent crude.
4. FX uses only pairs against the US dollar, so each FX market is one
   currency, and excludes currencies **pegged** to the dollar or the euro
   (HKD, DKK), because a peg can't trend.
5. At most **5 per cluster**, lowest spread first.

Two decisions were made **before any result**, after seeing only the spreads.
(a) The peg exclusion: USD/HKD had the lowest spread of all FX pairs, purely
because of its peg. (b) The cap of 5. A cap of 4 gives 13 markets, below the
15–25 aim, and 5 is the smallest cap that reaches it. Agriculture (spreads
0.15–0.23%) and natural gas (0.21%) fail the spread rule. Commodities therefore
make up only 2 of the 15 markets.

**Primary basket P (15 markets):**

| Cluster | Instrument | Underlying | Typical spread | Daily history from |
|---|---|---|---|---|
| FX | USD_JPY | JPY | 0.0102% | 2002-05-07 |
| FX | USD_CAD | CAD | 0.0131% | 2002-05-08 |
| FX | EUR_USD | EUR | 0.0138% | 2002-05-07 |
| FX | USD_SGD | SGD | 0.0140% | 2002-05-08 |
| FX | GBP_USD | GBP | 0.0142% | 2002-05-07 |
| Bonds | DE10YB_EUR | Germany 10Y Bund | 0.0121% | 2003-03-07 |
| Bonds | USB02Y_USD | US 2Y T-note | 0.0135% | 2003-04-01 |
| Bonds | UK10YB_GBP | UK 10Y Gilt | 0.0341% | 2003-06-27 |
| Energy | BCO_USD | Brent crude | 0.0477% | 2003-08-19 |
| Metals | XCU_USD | Copper | 0.0341% | 2003-03-31 |
| Stock indices | US30_USD | US Wall St 30 | 0.0062% | 2003-03-24 |
| Stock indices | DE30_EUR | Germany 30 | 0.0131% | 2003-03-25 |
| Stock indices | UK100_GBP | UK 100 | 0.0192% | 2003-03-24 |
| Stock indices | CH20_CHF | Switzerland 20 | 0.0197% | 2003-03-24 |
| Stock indices | JP225Y_JPY | Japan 225 (JPY) | 0.0204% | 2003-03-14 |

Not selected but eligible (cap or same underlying): FX USD_CHF, AUD_USD,
NZD_USD, USD_MXN, USD_CZK, USD_SEK, USD_NOK, USD_PLN; US 5Y/10Y/30Y; SPX500,
NAS100, US2000, FR40, EU50, HK33, JP225_USD, AU200; WTI crude.

**Secondary basket S (6 markets):** XAU_USD, XAG_USD, WTICO_USD, EUR_USD,
GBP_USD, USD_JPY, the markets the bot trades now. Same method, reported
separately. The pass rule applies to P only.

## 4. Test period

- **Start** = the first Friday rebalance at which every market in the basket has
  at least 253 daily closes (a 12-month return), executed at the next open.
  Returns are counted from that execution.
- **End** = the latest complete daily candle in the data downloaded on the test day.
- Days = the union of all the basket's trading days. A market with no candle
  on a day has a zero return that day.
- **Annualization** uses A = the average number of portfolio days per year in
  the test period (≈ 260). Volatility = daily standard deviation × √A.
  Sharpe = mean daily return ÷ daily standard deviation × √A (after costs, no
  risk-free rate subtracted, since the account's cash earns nothing).

## 5. PASS rule (primary basket P, after costs; all five must hold)

1. **Sharpe ≥ 0.4** over the full test period.
2. **Bootstrap 95% range of the mean daily return above zero**: circular block
   bootstrap of the daily return series, 20-day blocks, 5,000 resamples,
   `numpy.random.default_rng(20261115)`, 2.5th–97.5th percentile of the
   resampled means. The 2.5th percentile must be > 0.
3. **Positive after-cost return in at least 2 of 3** equal sub-periods (the
   daily return series cut into three consecutive parts of equal length;
   compounded return of each).
4. **Worst drawdown ≤ 30%** (peak to trough of compounded equity).
5. **Beats the current S/R strategy on a common footing: higher Sharpe**, which
   is the same as higher annual return when both are scaled to the same 10%
   volatility. The S/R strategy's daily returns come from
   `reports/tracker/backtest_log.csv` (OANDA lab, after costs, built
   2026-11-15). Each filled trade adds `trade_r` × 0.5% on the UTC date of its
   `trade_exit_time`; days without exits are 0, weekdays only. Both Sharpes
   are computed over the dates the two series share.

Any condition failing means the strategy **FAILS**. It will be reported
plainly, with no tweaking and no re-test.

## 6. Report (for P and S separately)

Annual return, volatility, Sharpe, worst drawdown and how long it lasted (peak
to recovery, or "not recovered"), % of winning weeks (rebalance to
rebalance), average holding time (the average length in trading days of a
market's run of same-direction positions), a table of calendar-year returns,
the cost breakdown (gross return, spread drag and financing drag per year),
results per cluster (each cluster's P/L contribution per year), and an equity
curve image (`reports/phase_d_equity.svg`). Also: the 2010s (2010–2019:
annual return, Sharpe) and 2022; what a **$100,000** demo account would have
done at 10% target volatility (end value, worst drawdown in dollars, worst
year); and **PASS or FAIL**, with each condition's number.

**Informational, NOT part of the pass rule (declared now so it can't be
cherry-picked later):** the same run with no costs, and with the spread cost
taken at each market's typical spread (section 3, rule 2) instead of the
execution candle's open spread.

## 7. Don't

No other lookbacks, volatility targets, filters, caps or markets after seeing
results. No live trading code. If P passes, write only a short design note for
running it on OANDA (daily signal, weekly orders, sizing, safety caps), with no code.

## 8. Code

- `pipeline/tsmom.py`: the strategy, cost model and statistics (unit-tested on
  synthetic data before the real run).
- `phase_d_lab.py`: downloads the daily candles (`reports/oanda_cache/`),
  runs P and S once, writes `docs/PHASE_D_RESULTS.md`,
  `reports/phase_d_results.json` and `reports/phase_d_equity.svg`.
- `phase_d_select.py`: the market selection above.

## 9. Dated notes (added after the plan commit, if ever needed)

**2026-11-15, before any strategy result (data cleaning).** While downloading
the daily candles, before running anything, a calendar check found
**weekend-dated daily candles** (trading date Saturday or Sunday) in OANDA's
older data. FX has about 800 per pair in 2002–2007; metals, oil and copper
have 180–360 in 2006–2012; indices and bonds have 3–61, mostly in 2012–2017.
These are stray weekend quotes, not trading days. **They are excluded:** only
Monday–Friday trading dates are used, the same rule as the G4 lab. No price
move is lost: the weekend's change appears in Monday's open versus Friday's
close. Also noted (no change): about 40% of the CFDs' daily candles open with
bid = ask, so the section 2 fallback (median of the previous 260 positive open
spreads) is used for them, exactly as written. No returns, signals or results
had been computed when this note was written.
