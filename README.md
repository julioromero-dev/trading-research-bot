# Trading Research Bot

Built by Julio (Don) Romero · [github.com/juliof00li0](https://github.com/juliof00li0)

![The dashboard: the money scorecard tab](docs/dashboard.png)

## What it is

A Python bot that studies six markets once a day: gold, silver, US oil, EUR/USD, GBP/USD
and USD/JPY. For each one it writes a swing-trade idea with a direction, entry, stop and
target, and holds it for up to 5 trading days. It sends the ideas as limit orders to an
OANDA practice account, closes each trade when its 5-day window ends, and grades every
setup by the money it made. Grades are in **R after costs**: profit ÷ planned risk, after
the spread and overnight financing are paid. The same grading code runs on 20+ years of
OANDA price history (the "lab") and on live trades, so the two can be compared directly.

```
research run (main.py)  →  orders (oanda_bridge.py)  →  fills & closes (oanda_reconcile.py)
      →  grading in R after costs (pipeline/grading.py)  →  dashboard (view_dashboard.py)
```

## Results: it loses money

| Test | Trades | Result per trade, after costs |
|---|---|---|
| Lab, 2003–2026, 6 markets | 6,891 | **−0.044R** (95% range −0.076 to −0.012) |
| Live practice account, Jun–Nov 2026 | 57 filled | **−0.104R** |

The whole 95% range of the lab result is below zero, so this is not bad luck: as built, the
strategy loses money. A separate trend-following strategy ("Phase D") was tested under
rules written down before any results were seen. It **failed all 5 of its pass
conditions**, so it was not taken further.

Sources: [docs/DATA_AND_GRADING_2026-11-15.md](docs/DATA_AND_GRADING_2026-11-15.md),
[docs/PHASE_D_RESULTS.md](docs/PHASE_D_RESULTS.md) (raw numbers in `reports/phase_d_*`).

## Why it lost: costs ate the edge

Before costs the main strategy was roughly break-even: +0.042R per trade over 23 years.
Costs came to about 0.09R per trade, more than the edge. Phase D told the same story.
Before costs it made about +3.8% a year, and costs took about 14% a year
(financing −9.5%, spread −4.6%).

## What it does well

- **One grading engine for live and lab.** Both walk bid/ask candles and charge
  financing through the same code, and both share the same 5-trading-day window.
- **Costs are always counted.** Spread and financing are in every number above.
  Direction "accuracy" appears only as a diagnostic labelled "not profit".
- **301 automated tests**, run against a fake OANDA, so they need no network.
- **Pre-registered experiments.** Each plan and its pass rule were committed before the
  results ([PHASE_C_PLAN](docs/PHASE_C_PLAN.md), [PHASE_D_PLAN](docs/PHASE_D_PLAN.md)).
  When a test failed, it stayed failed, with no tweak-and-retest.
- **Safety rails:** practice account only, a dry-run switch, 0.5% risk per trade, at most
  5 open trades and a 2% daily-loss stop ([execution_config.json](execution_config.json)).

## What I learned

- A strategy that looks right on direction can still lose money. Grading by money after
  costs is the only grade that matters.
- Trading costs are big next to a small edge. Measure them first, not last.
- If the lab and live trading don't share one code path, the lab can't be trusted.
- Writing the pass rule down before the test is what makes a "no" believable.

## Status

**Practice/demo account only. v2 in development (private).** This is a frozen v1
snapshot. The trade logs and lab output stay private, so `reports/` holds only the
Phase D results.

## Run the tests

No OANDA account or key needed. Python 3.12 (Node.js is optional; without it the dashboard checks are skipped).

```
pip install numpy requests yfinance
python -m unittest discover -s tests -t .
```

Expected: 301 tests, OK. One test is skipped because the private trade log isn't included.
