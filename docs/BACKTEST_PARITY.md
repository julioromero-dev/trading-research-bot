# Backtest ↔ Live Parity

*Fix plan B1, 2026-10-07. Engine: `pipeline/parity_backtester.py`, runner: `backtest.py`,
proof: `tests/test_backtest_parity.py`.*

## What now matches live

The backtest makes one decision per asset per day at **12:00 New York time**. That's the
most common live run hour: 232 of 884 deduplicated live rows. It uses the same inputs and
the same code as `main.py`:

| Step | Live | Backtest | How it's guaranteed |
|---|---|---|---|
| Price | `get_price` (latest quote) | close of the last completed 1h candle, same rounding | test: price = last candle that ended by 12:00 |
| RSI / MACD | last 50 **1h** closes of 7 days | same 50 closes, same `technical_context_engine` functions | test vs `get_candles` + live function |
| **ATR** | **1h**, 7 days, Wilder | **1h**, 7 days, same math | test vs `scraper.get_atr` on identical candles |
| Trend | daily 20/50 SMA over 3 months (incl. today so far) | same, with today's partial day built from 1h candles | test vs `scraper.get_trend` |
| **Support / resistance** | daily 3 months + **hourly 10 days** (then 20 days), same clustering, same fallbacks, 4-decimal rounding | identical chain on historical candles | tests vs `get_support_resistance` (normal and fallback cases) |
| COT | latest 104 weeks, contrarian z-score | same 104-week window, only reports published by that day (3-day lag) | test vs `get_cot_signal` |
| Bias, risk notes, decision, score, entry/stop/target, entry params | live functions | **the same functions** | shared code |
| Grading 1h / 4h / 1d / 5d | `result_checker.update_result_for_timeframe`, `grading.walk_entry_stop_target` (stop checked on the entry candle, stop wins ties) | **the same function**, same price-lookup rules (nearest candle for 24h markets, first candle at/after for stocks), 5d only for trades open at 1d | tests vs `get_price_at_time` / `get_price_at_or_after`, stop-on-entry-candle test |
| Market closed | live sometimes logs with a stale price | rows only when the last 1h candle ended within 90 min of noon | test |

## Differences that remain, and why

| # | Difference | Why it can't be removed | Expected effect |
|---|---|---|---|
| 1 | **No headline news** | Yahoo/Google RSS only serve current headlines; no free historical archive | Biggest one: news is ~36% of the live score and flips ~27% of live directions. Backtest = technicals + trend + COT only. |
| 2 | **No economic calendar** (`high_impact_events = 0`) | ForexFactory's free feed is current-week only | Live forces confidence to Low around big releases; the backtest never does, so it has more Medium/High calls. |
| 3 | **History: ~2–2.8 years, not 5** | Yahoo serves 1h candles only for the last ~730 days (more for some symbols) | Fewer rows (~10k instead of 22.5k); older regimes aren't covered at live parity. `optimize_params.py` still uses the old daily engine for long-history checks. |
| 4 | **Fixed 12:00 decision time** | Live runs whenever the laptop is on (9:30–22:00) | Small; a different hour gives slightly different candles and levels. |
| 5 | **No in-progress candle** | History only has completed candles; live sees the current partial candle and live quote | The backtest decides on data up to ~60–90 min older than live would. |
| 6 | **1h grading path instead of 15m** | Yahoo keeps 15m candles for only ~60 days | Within one hour the order of entry/stop/target touches is less precise; the stop-wins rule keeps it conservative. |
| 7 | **Today's weights for all history** | Past weight files aren't stored per day | Mild hindsight; signal weights are close to 1.0 (audit §5), and stop multipliers are frozen at 1.5. |
| 8 | **COT cache age** | Live reuses a COT result for up to 5 days | A signal can switch a few days earlier/later than live. |
| 9 | **Yahoo data revisions** | Historical candles can differ slightly from what live saw that day | Tiny. |
| 10 | **Live auto-close timing** | Live (OANDA) closes on the *morning run* of trading day 5; the B2 backtest rule closes at day 5's *close* (as specified) | The backtest holds a few hours longer than the live demo. |

## Pass check (2026-10-07)

Compared on the **626 asset-days** where both a clean live row and a backtest row exist
(2026-06-07 to 2026-09-30). For trades, the live setups' own entry/stop/target were graded
with the **same 5-trading-day rule (B2)** on the same hourly candles, so both sides are
measured identically.

### Inputs (are we feeding the same data?)

| Same asset, same day | Result |
|---|---|
| Trend | 624 of 626 identical (100%) |
| ATR (live ÷ backtest) | median 0.96 |
| Support / resistance | median 0.06% / 0.11% of price apart |
| RSI | median 3.4 points apart; **1.5** when live ran 12:00–12:59 |
| MACD | 77% identical; **84%** when live ran 12:00–12:59 (was 46–55% before the trading-day + in-progress-candle fix) |

### Decisions

| | Result |
|---|---|
| Same bias overall | 454 of 626 (73%) |
| Same bias when live had **no** news signal | 170 of 183 (**93%**) |
| Same bias when live **had** news signals | 284 of 443 (64%) |

### Results

| Measure | Live | Backtest | Difference (95% range) | Agree? |
|---|---|---|---|---|
| 1-day direction win rate | 44.7% (n=456) | 46.1% (n=456) | −1.3 pts (−7.8 to +5.1) | ✅ within error |
| Setups that filled (5 trading days) | 44% | 48% | — | ✅ close |
| Trade win rate (R > 0) | 33.7% (n=178) | 36.1% (n=244) | −2.4 pts (−11.6 to +6.8) | ✅ within error |
| Average R per filled trade | +0.245 (−0.10 to +0.59) | +0.238 (−0.00 to +0.48) | +0.008 (−0.41 to +0.42) | ✅ within error |
| Same direction, both filled (n=139) | +0.240 | +0.313 | — | close |

**Verdict: live and backtest agree within the error range on every measure.** The remaining
differences in decisions come from (1) **headline news**, which the backtest can't have
(93% agreement without news vs 64% with it), and (2) **run time**: live ran at 9:00–22:00,
and agreement is highest when it ran near noon. Per asset class the samples are small
(2–79 trades) and the differences there aren't statistically meaningful.

**Caution about the overlap period:** both sides show about +0.24R for June–September 2026,
but both ranges include zero, and the **full rebuilt backtest (Nov 2023 – Sept 2026, 3,968
filled trades) averages −0.135R (95% range −0.187 to −0.084)**. That's clearly negative.
Every asset class is below zero, and crypto, stocks and gold are significantly so. Its
1-day direction accuracy is 52.0% (51.0–53.1%, n=9,073), slightly better than a coin flip,
but the trade geometry turns that into a loss. The summer of 2026 was a favourable stretch,
not the norm.
