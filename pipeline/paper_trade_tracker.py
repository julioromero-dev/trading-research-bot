import csv
import os

from pipeline.grading import TRADE_COLUMNS


ALL_COLUMNS = [
    "timestamp", "asset", "price", "trend", "support", "resistance",
    "bias", "confidence", "bullish_score", "bearish_score", "risk_event_score",
    "decision_status", "setup_quality", "setup_score", "flat_threshold",
    "entry_price", "stop_loss", "take_profit", "risk_reward",
    "atr", "stop_method", "entry_type",
    "rsi", "macd_signal", "triggered_signals",
    "price_after_1h", "price_change_1h", "bias_result_1h", "decision_result_1h",
    "hit_entry_1h", "hit_stop_1h", "hit_target_1h", "entry_result_1h",
    "price_after_4h", "price_change_4h", "bias_result_4h", "decision_result_4h",
    "hit_entry_4h", "hit_stop_4h", "hit_target_4h", "entry_result_4h",
    "price_after_1d", "price_change_1d", "bias_result_1d", "decision_result_1d",
    "hit_entry_1d", "hit_stop_1d", "hit_target_1d", "entry_result_1d",
    "price_after_5d", "price_change_5d", "bias_result_5d", "decision_result_5d",
    "hit_entry_5d", "hit_stop_5d", "hit_target_5d", "entry_result_5d",
    # fix plan G2: the trade result in R over the 5-trading-day window (6 OANDA markets)
    *TRADE_COLUMNS,
    "notes"
]


def _migrate_header(file_path):
    """
    Reads existing CSV, injects any columns from ALL_COLUMNS that are missing,
    and rewrites in place. No-op if schema is already current.
    """
    with open(file_path, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        existing = list(reader.fieldnames or [])
        rows = list(reader)

    missing = [c for c in ALL_COLUMNS if c not in existing]
    if not missing:
        return

    # Insert missing columns just before "notes" to keep result columns last
    merged = list(existing)
    notes_idx = merged.index("notes") if "notes" in merged else len(merged)
    for col in ALL_COLUMNS:
        if col not in merged:
            merged.insert(notes_idx, col)
            notes_idx += 1

    for row in rows:
        for col in merged:
            row.setdefault(col, "")

    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=merged, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def already_logged_today(file_path, asset_name, timestamp):
    """
    True if trade_log.csv already has a row for this asset on the same
    calendar day as `timestamp` ("YYYY-MM-DD_HH-MM").

    One row per asset per day: re-running main.py on the same day used to
    append a second (near-identical) row, which training then counted twice.
    The FIRST row of the day is the one kept, because it's the one
    oanda_bridge.py places that day's order from.
    """
    if not os.path.isfile(file_path):
        return False
    day = timestamp[:10]
    with open(file_path, "r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("asset") == asset_name and row.get("timestamp", "").startswith(day):
                return True
    return False


def log_market_snapshot(
    timestamp,
    asset,
    price,
    trend,
    support,
    resistance,
    bias,
    confidence,
    bullish_score,
    bearish_score,
    risk_event_score,
    decision_status,
    setup_quality,
    setup_score,
    entry_price=None,
    stop_loss=None,
    take_profit=None,
    risk_reward=None,
    atr=None,
    stop_method=None,
    rsi=None,
    macd_signal=None,
    triggered_signals=None,
    entry_type=None,
    notes="",
    file_path="reports/tracker/trade_log.csv",
):
    """Appends one row to trade_log.csv. Returns False (and writes nothing)
    if this asset already has a row for today — see already_logged_today()."""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)

    if already_logged_today(file_path, asset["display_name"], timestamp):
        return False

    file_exists = os.path.isfile(file_path)

    # Use the ACTUAL on-disk header order for appended rows. The live log was
    # migrated over time, so its column order does not match ALL_COLUMNS.
    # csv.DictWriter writes values positionally per `fieldnames`, so writing
    # with ALL_COLUMNS order against a differently-ordered header silently
    # misaligns every appended row. Read the real header and write to match it.
    if file_exists:
        _migrate_header(file_path)
        with open(file_path, "r", newline="", encoding="utf-8") as rf:
            disk_fieldnames = csv.DictReader(rf).fieldnames or ALL_COLUMNS
    else:
        disk_fieldnames = ALL_COLUMNS

    with open(file_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=disk_fieldnames, extrasaction="ignore")
        if not file_exists:
            writer.writeheader()
        writer.writerow({
            "timestamp": timestamp,
            "asset": asset["display_name"],
            "price": price,
            "trend": trend,
            "support": support,
            "resistance": resistance,
            "bias": bias,
            "confidence": confidence,
            "bullish_score": bullish_score,
            "bearish_score": bearish_score,
            "risk_event_score": risk_event_score,
            "decision_status": decision_status,
            "setup_quality": setup_quality,
            "setup_score": setup_score,
            "flat_threshold": asset["flat_threshold"],
            "entry_price": entry_price if entry_price is not None else "",
            "stop_loss": stop_loss if stop_loss is not None else "",
            "take_profit": take_profit if take_profit is not None else "",
            "risk_reward": risk_reward if risk_reward is not None else "",
            "atr": atr if atr is not None else "",
            "stop_method": stop_method or "",
            "entry_type": entry_type or "",
            "rsi": rsi if rsi is not None else "",
            "macd_signal": macd_signal or "",
            "triggered_signals": triggered_signals or "",
            "price_after_1h": "", "price_change_1h": "", "bias_result_1h": "", "decision_result_1h": "",
            "hit_entry_1h": "", "hit_stop_1h": "", "hit_target_1h": "", "entry_result_1h": "",
            "price_after_4h": "", "price_change_4h": "", "bias_result_4h": "", "decision_result_4h": "",
            "hit_entry_4h": "", "hit_stop_4h": "", "hit_target_4h": "", "entry_result_4h": "",
            "price_after_1d": "", "price_change_1d": "", "bias_result_1d": "", "decision_result_1d": "",
            "hit_entry_1d": "", "hit_stop_1d": "", "hit_target_1d": "", "entry_result_1d": "",
            "price_after_5d": "", "price_change_5d": "", "bias_result_5d": "", "decision_result_5d": "",
            "hit_entry_5d": "", "hit_stop_5d": "", "hit_target_5d": "", "entry_result_5d": "",
            "notes": notes or ""
        })
    return True
