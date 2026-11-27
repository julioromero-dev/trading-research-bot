"""
Rebuilds reports/tracker/trade_log_clean.csv from trade_log.csv (fix plan B3):
market-closed rows removed, first row per asset per day. Run by run_daily.bat
after check_results.py (so the newest grades are included) and before train.py.
"""

from pipeline.clean_data import CLEAN_LOG_PATH, write_clean_view

raw, clean = write_clean_view()
print(f"Clean trade log: {clean} of {raw} rows kept "
      f"({raw - clean} removed: market closed or same-day repeats) -> {CLEAN_LOG_PATH}")
