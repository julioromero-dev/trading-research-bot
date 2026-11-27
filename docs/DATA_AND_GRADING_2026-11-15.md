# Right data, right scorecard (fix plan prompt 2, 2026-11-15)

**What this is.** The second of four fix-plan steps after choosing "Future B"
(`PROJECT_MAP_2026-10-28.md`, section 10): one swing strategy on OANDA. The bot
is still **paused** (task disabled, `dry_run: true`, see `PAUSE_AND_RESUME.md`).

**In one paragraph.** The 6 markets the bot trades now get their prices from
OANDA instead of Yahoo, for decisions, grading and the lab. Setups are graded by the money they would
make, in R after the spread and estimated financing, over one 5-trading-day
window that ends exactly when the OANDA order expires. The dashboard leads with
that money scorecard. Direction "accuracy" is now a small diagnostic, clearly
labelled as not profit. The lab was rebuilt on 20+ years of OANDA history. **New
baseline: −0.044R per filled trade after costs (95% range −0.076 to −0.012),
6,891 trades, 2003–2026.** The whole range is below zero, so the strategy as it
stands loses money.

---

## 1. What changed

| Step | Change | Where |
|---|---|---|
| G0 | Frozen signal weights keep their **designed** base: `rsi_low` and `rsi_high` = 0.5 (the half-strength RSI zones), everything else 1.0. These are the same values as a fresh, untrained install, and still frozen. | `pipeline/self_trainer.py` (`fixed_signal_weights`) |
| G1 | XAU_USD, XAG_USD, WTICO_USD, EUR_USD, GBP_USD and USD_JPY read **OANDA v20 candles** (practice API, read-only). They use mid prices for price, ATR, trend, support/resistance, RSI and MACD, and bid/ask for anything an order touches. Candles are cached in `reports/oanda_cache/`. The other 11 assets stay on Yahoo as a research side tool. | `pipeline/oanda_data.py`, `pipeline/candles.py`, `main.py` |
| G1 | Live and lab compute their market inputs with **one function**, `parity_backtester.market_inputs()`. The lab calls it at 12:00 New York; live calls it with the candle running right now. A test checks that both give identical numbers for the same candles. | `pipeline/parity_backtester.py` |
| G2 | **Live grading by money**: once a setup's window is over, its trade result and R are worked out on OANDA bid/ask, starting from when the order was placed. | `pipeline/trade_grader.py`, `pipeline/result_checker.py` |
| G2 | **One window everywhere**: 5 trading days, ending 21:00 UTC on day 5. This is the order expiry, the lab window, the live grading window and the auto-close. | `oanda_bridge.order_expiry_time`, `trade_window_days`; `oanda_reconcile.py` |
| G2 | For the 6 markets, only the **1d direction** grade is kept, as a diagnostic, on OANDA mid. 1h, 4h and 5d are no longer computed for them. | `pipeline/result_checker.py` |
| G3 | **Dashboard scorecard** is the new first tab. "Bot Accuracy" became "Diagnostics", with a "This is NOT profit" banner. | `pipeline/scorecard.py`, `view_dashboard.py` (`/api/scorecard`), `dashboard.html` |
| G4 | **Lab rebuilt** on OANDA history for the 6 markets, weekdays only. Backtest report and history tools added. | `backtest.py`, `lab_report.py`, `oanda_history.py` |

Backups made along the way (all in `reports/tracker/`, git-ignored):
`trade_log.backup-before-G2-2026-11-15.csv` (trade log before the new columns)
and `backtest_log.backup-before-G4-yahoo-2026-11-15.csv` (the old Yahoo lab,
all 17 assets). The new `backtest_log.csv` holds only the 6 OANDA markets.
`python backtest.py ALL` rebuilds all 17, with the 11 research assets on Yahoo.

---

## 2. How grading works now

### The money grade (the one that counts)

For every setup on the 6 markets (`pipeline/grading.py`, the same code for live and lab):

1. **Window.** It starts when the order was placed (live: `placed_at` in
   `oanda_fills.csv`; if the bridge only looked at the setup, e.g. blocked or a
   dry run, when it looked; rows from before the bridge existed: the row time;
   lab: 12:00 New York). It ends at 21:00 UTC on the 5th trading day after the
   signal. The source of the start is saved in `trade_start_source`.
2. **Walk.** Candles are walked in time order: the limit entry fills on the
   first candle that reaches it. From that candle on, the stop is checked on
   every candle, and it wins a candle where both stop and target are touched.
   A candle that opens beyond the stop exits at that open (a gap). A trade
   still open at the end exits at the last close ("Time Exit").
   Live uses M5 candles from the order to the next full hour, so nothing before
   the order counts, then H1. The lab uses H1.
3. **Spread.** Orders trigger on the side they trade: a long **buys at the ask**
   and **sells at the bid** (short the reverse). With limit and stop orders the
   spread doesn't change the fill price, it changes **when** orders trigger:
   price has to travel half a spread further each way. So `trade_r` already
   includes the spread. Per trade it shows up only now and then, as a flipped
   outcome. On average it costs about `trade_spread_at_fill_r` (one full spread ÷
   the planned risk) per trade. Check over 6,891 lab trades: before minus
   after costs = 0.086R; average spread at fill = 0.080R, plus financing 0.006R.
4. **Financing (an estimate).** OANDA's current long/short annual rates
   (`/v3/accounts/{id}/instruments`, cached weekly in
   `reports/oanda_cache/financing_rates.json`), charged per 17:00 New York
   rollover held between fill and exit, with OANDA's day counts. FX and metals:
   Wednesday ×3, weekend 0. Oil: every day. In R:
   `rate ÷ 365 × days × entry ÷ |entry − stop|`.
   *Limit:* today's rates are applied to every past trade. Real rates moved a
   lot over the years, so treat this as an order of magnitude. It's small next
   to the spread: about −0.006R per trade on average.

Columns (in `trade_log.csv` and `backtest_log.csv`): `trade_start`,
`trade_start_source`, `trade_window_end`, `trade_result`, `trade_fill_time`,
`trade_exit_time`, `trade_exit_price`, `trade_r_gross` (mid, no costs),
`trade_spread_r`, `trade_spread_at_fill_r`, `trade_financing_r`, **`trade_r`**
(after costs), `cost_model`.

### The auto-close now matches the window

Before, reconcile closed open bot trades on the **morning** of day 5, hours
before the window ended. Now a trade is closed by the first run from **70
minutes before 21:00 UTC** on day 5. A short run at **16:05 New York** time
does that (`run_close.bat`, task `TradingResearchBot-Close` created by
`setup_close_task.ps1`). That's 20:05 UTC in summer and 21:05 UTC in winter,
both while the market is open. **The task is not registered yet** because the
bot is paused; step 2b in `PAUSE_AND_RESUME.md` does it. Without it, the next
morning's run closes the trade, late.

### The direction grade (diagnostic only)

Did price move the bias's way after 24 hours? For the 6 markets this is now on
OANDA mid. It's in the dashboard's Diagnostics tab and says nothing about profit.
1h/4h/5d are no longer computed for these markets. The 11 research assets are
graded as before (Yahoo, 1h/4h/1d/5d).

---

## 3. The scorecard (dashboard, first tab)

Per instrument and in total, from `pipeline/scorecard.py`:

- **average R per filled trade after costs**, with a 95% range: mean ± 1.96
  standard errors, clustered by signal day, so trades opened the same day
  don't count as independent. Under 30 trades it's flagged "too few trades to
  judge";
- filled trades, setups and fill rate, total R;
- worst drawdown in R, and in % of the balance at 0.5% risk per trade, compounded;
- cost per trade: spread at fill and financing;
- **three sources**: live (the clean trade log graded by money), lab (all
  history, plus the same dates as live, with the **live − lab gap**), and real
  OANDA orders (`oanda_fills.csv`: sent, filled, closed, P/L, realized R, the
  latest orders, and graded-vs-paid for the same setups).

Live today (clean view, 2026-06-11 to 2026-11-06): 236 setups, 57 filled
(24%), **−0.104R per trade after costs** (95% range −0.58 to +0.37), total
−5.9R. On the same dates the lab made −0.212R per trade, so live was 0.11R
better, on few trades. Real orders: 37 sent, 6 filled (all closed), P/L
+17.66 CAD.

---

## 4. The new baseline (lab on OANDA history)

`python lab_report.py` (saved to `reports/lab_baseline.json`). One decision
per market per weekday at 12:00 New York, the frozen strategy (designed
weights, `zone_threshold` 2.0, stop 1.5 × ATR, C3 reward:risk cap 2 on, C1/C2
off), 5-trading-day trades, after costs.

**How far back:** OANDA serves hourly candles from May 2002 (EUR, GBP, JPY),
Jan 2003 (oil) and Mar 2006 (gold, silver). The first ~1.5 years of FX
hourly data is too sparse for a decision to pass the "is the market open"
check, so the lab starts at: oil **Feb 2003**, EUR/USD and USD/JPY **Dec
2003**, GBP/USD **Jan 2005**, gold and silver **Apr 2006**. It runs to Nov 6, 2026.

| Market | Avg R after costs | 95% range | Filled trades | Fill rate | Total R | Worst drawdown | Before costs | Spread / trade |
|---|---|---|---|---|---|---|---|---|
| Gold | −0.069 | −0.149 to +0.012 | 1,074 | 29% | −73.7 | −78.7R / −33.4% | +0.023 | 0.077 |
| Silver | **−0.203** | −0.267 to −0.138 | 1,518 | 43% | −307.6 | −311.6R / −79.6% | −0.025 | 0.179 |
| US Oil | −0.034 | −0.094 to +0.026 | 2,007 | 49% | −68.8 | −160.9R / −56.9% | −0.000 | 0.030 |
| EUR/USD | **+0.145** | +0.045 to +0.246 | 746 | 18% | +108.3 | −30.4R / −14.3% | +0.188 | 0.051 |
| GBP/USD | +0.018 | −0.078 to +0.113 | 767 | 18% | +13.6 | −63.8R / −27.7% | +0.089 | 0.063 |
| USD/JPY | +0.032 | −0.064 to +0.128 | 779 | 19% | +25.0 | −43.2R / −20.0% | +0.126 | 0.065 |
| **All 6** | **−0.044** | **−0.076 to −0.012** | **6,891** | **29%** | **−303.2** | **−381.9R / −87.0%** | +0.042 | 0.080 |

(Drawdowns are on one combined account trading all six, 0.5% risk per trade,
compounded. Financing averaged −0.006R per trade.)

**Compared with the old Yahoo lab** (−0.069R across all 17 markets; −0.073R
for these 6, Jan 2024 – Sep 2026, **no costs**):

| Same dates (2024-01-11 to 2026-09-30), all 6 | Avg R | Filled |
|---|---|---|
| Old Yahoo lab, before costs | −0.073 | 818 |
| New OANDA lab, before costs | +0.004 | 780 |
| New OANDA lab, after costs | −0.038 | 780 |

**How to read it.**
- On OANDA's own prices the strategy is roughly break-even **before** costs
  (+0.042R over 23 years) and loses about 0.04R per trade **after** them. Costs
  (≈0.09R per trade) are larger than the edge.
- Over 6,891 trades the whole 95% range is below zero. That's the first lab
  result with enough trades to be sure: as it stands, it loses money.
- Silver is clearly the worst. Its spread alone costs 0.18R per trade, against
  0.03–0.08 for the others.
- EUR/USD looks positive (+0.145, range above zero). This was **not
  pre-registered**: with 6 markets looked at, one could look this good by
  chance. Treat it as a lead for a pre-registered test, not as a finding.
- The old "DO NOT TRADE" labels (EUR/GBP disqualified, gold/silver/JPY "mixed")
  came from the retired Yahoo optimizer. On OANDA history EUR/USD is the best
  market and silver the worst (project map issue M4, still open).

---

## 5. Daily history for prompt 3 (saved, not tested)

`python oanda_history.py save` keeps the OANDA **daily** candles (mid, bid,
ask; trading days end 17:00 New York) for the 6 markets in
`reports/oanda_cache/<instrument>_D.csv.gz`:

| Market | Daily candles | From |
|---|---|---|
| EUR_USD, USD_JPY | 7,192 | 2002-05-07 |
| GBP_USD | 7,168 | 2002-05-07 |
| WTICO_USD | 6,455 | 2003-01-23 |
| XAU_USD | 5,712 | 2006-03-20 |
| XAG_USD | 5,633 | 2006-03-20 |

`python oanda_history.py survey` lists every instrument this account can trade
and where its daily history starts (`reports/oanda_daily_history_survey.json`).
Of **123 instruments, 109 have 20+ years**:

- **Stock indices:** US SPX 500, US Nas 100, US Wall St 30, US Russ 2000,
  Germany 30, UK 100, France 40, Europe 50, Japan 225, Hong Kong 33,
  Switzerland 20, Australia 200 (2003–2004); Netherlands 25 (2008), China A50 (2011).
- **Bonds:** US 2Y, 5Y, 10Y, 30Y; Bund; UK 10Y Gilt (2003).
- **Commodities:** WTI and Brent oil, natural gas, copper, corn, wheat,
  soybeans, sugar (2003); platinum, palladium (2005); gold and silver in 10
  currencies (2006).
- **FX:** about 60 pairs with 20+ years (majors, crosses, plus MXN, ZAR, SEK,
  NOK, PLN, HUF, CZK, SGD, HKD, THB).

No strategy was run on this data.

---

## 6. Known limits

- **Financing** is an estimate using today's rates for all history.
- **Lab granularity:** H1 candles. When stop and target fall inside the same
  hour, the stop is assumed to win (conservative). Live grading adds M5 only
  for the first partial hour.
- **Live grading starts** for rows from before the bridge existed (June–Oct 5)
  are the row time (`trade_start_source = row logged`).
- **Old live rows' levels** were computed from Yahoo futures prices, but they
  are graded on OANDA, which is what an order at those levels would have done.
- **The close task** is not registered while the bot is paused (see `PAUSE_AND_RESUME.md`, step 2b).
- **OANDA's practice API** refused every request for a few minutes after a fast
  download burst (HTTP 401 "Insufficient authorization"). The client now
  waits and retries 401s. A real key problem still fails after about two minutes.
