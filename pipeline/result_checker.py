import csv
import os
from datetime import datetime, timedelta
from pipeline.scraper import get_price_at_time, get_price_at_or_after, get_candles_between
from pipeline.grading import TRADE_COLUMNS, effective_threshold as _effective_threshold, walk_entry_stop_target


def get_hours_since_timestamp(timestamp_text):
    """Returns hours elapsed, or None if the timestamp is malformed."""
    try:
        report_time = datetime.strptime(timestamp_text, "%Y-%m-%d_%H-%M")
    except (ValueError, TypeError):
        return None
    return (datetime.now() - report_time).total_seconds() / 3600


def grade_bias_result(bias, price_change, flat_threshold, price=0):
    """Did price move in the bias direction? Flat if move was too small to matter.

    flat_threshold is a raw dollar value that is wildly inconsistent in
    relative terms across assets (Gold $2 = 0.06% but Silver $0.10 = 0.32%).
    We floor it at 0.2% of the asset's price so a move has to be meaningful
    relative to the asset before it counts as a directional signal.
    """
    threshold = _effective_threshold(flat_threshold, price)
    if abs(price_change) < threshold:
        return "Flat"
    if bias == "Bullish":
        return "Correct" if price_change > 0 else "Wrong"
    if bias == "Bearish":
        return "Correct" if price_change < 0 else "Wrong"
    if bias == "Neutral":
        return "Unclear"
    return "Unknown"


def grade_entry_result(row, timeframe):
    """
    Did the entry setup actually work?

    This is separate from bias direction. A 'Watch Long Setup' expects price
    to pull back to the entry zone first — so a short-term drop is CORRECT
    behaviour, not wrong. This column grades whether the full setup played out:
    entry reached → target hit (win) or stop hit (loss).

    Values:
      No Trade Setup    — bot said Wait, no entry/exit levels were suggested
      Entry Not Reached — price never pulled back to the entry zone
      Target Hit        — price hit entry AND then hit the take profit ✓
      Stopped Out       — price hit entry AND then hit the stop loss ✗
      Entry Hit, Open   — price hit entry but neither target nor stop yet
      Unknown           — data missing
    """
    entry_price = row.get("entry_price", "")
    hit_entry  = row.get(f"hit_entry_{timeframe}", "")
    hit_stop   = row.get(f"hit_stop_{timeframe}", "")
    hit_target = row.get(f"hit_target_{timeframe}", "")

    if not entry_price or hit_entry == "N/A":
        return "No Trade Setup"
    if hit_entry == "No":
        return "Entry Not Reached"
    if hit_entry == "Yes":
        if hit_target == "Yes":
            return "Target Hit"
        if hit_stop == "Yes":
            return "Stopped Out"
        return "Entry Hit, Open"
    return "Unknown"


def grade_decision_result(decision_status, setup_quality, price_change, flat_threshold=0, price=0):
    """
    startswith() is used because low-confidence setups are logged as
    "Watch Long Setup (Low Conf)" — exact matching graded those "Unknown".
    Moves smaller than the effective threshold are graded Flat, consistent
    with grade_bias_result (floored at 0.2% of price).
    """
    threshold = _effective_threshold(flat_threshold, price)
    if decision_status.startswith("Wait"):
        return "Reasonable Wait" if setup_quality in ["Weak", "Poor"] else "Wait Needs Review"
    if decision_status.startswith("Watch Long Setup"):
        if abs(price_change) < threshold: return "Flat"
        if price_change > 0:   return "Useful Long Watch"
        if price_change < 0:   return "Long Watch Failed"
        return "Flat"
    if decision_status.startswith("Watch Short Setup"):
        if abs(price_change) < threshold: return "Flat"
        if price_change < 0:   return "Useful Short Watch"
        if price_change > 0:   return "Short Watch Failed"
        return "Flat"
    return "Unknown"


def grade_entry_exit(row, current_price, timeframe, path=None):
    """
    Checks if price hit entry, stop loss, or take profit at this timeframe.

    When a price path (list of candle highs/lows) is provided, levels are
    graded on actual TOUCHES during the window — the financially correct way.
    The old close-only check missed every intraday touch that reversed
    before the checkpoint (e.g. stopped out then recovered = graded "No").
    Falls back to the close-only comparison if no path data is available.
    """
    entry  = row.get("entry_price", "")
    stop   = row.get("stop_loss", "")
    target = row.get("take_profit", "")
    direction = row.get("bias", "")

    ek = f"hit_entry_{timeframe}"
    sk = f"hit_stop_{timeframe}"
    tk = f"hit_target_{timeframe}"

    if not entry or not stop or not target:
        row[ek] = row[sk] = row[tk] = "N/A"
        return

    try:
        entry  = float(entry)
        stop   = float(stop)
        target = float(target)
        cp     = float(current_price)
    except (ValueError, TypeError):
        row[ek] = row[sk] = row[tk] = "N/A"
        return

    if direction not in ("Bullish", "Bearish"):
        row[ek] = row[sk] = row[tk] = "N/A"
        return

    if path:
        hit_entry, hit_stop, hit_target = walk_entry_stop_target(
            path, direction, entry, stop, target
        )
        row[ek] = "Yes" if hit_entry  else "No"
        row[sk] = "Yes" if hit_stop   else "No"
        row[tk] = "Yes" if hit_target else "No"
        return

    # Fallback — close-only check (less accurate, kept for resilience)
    if direction == "Bullish":
        row[ek] = "Yes" if cp <= entry  else "No"
        row[sk] = "Yes" if cp <= stop   else "No"
        row[tk] = "Yes" if cp >= target else "No"
    else:
        row[ek] = "Yes" if cp >= entry  else "No"
        row[sk] = "Yes" if cp >= stop   else "No"
        row[tk] = "Yes" if cp <= target else "No"


def update_result_for_timeframe(row, price_at_time, timeframe, path=None):
    try:
        original_price = float(row.get("price", ""))
    except (ValueError, TypeError):
        # Snapshot price is corrupt — nothing can be graded against it.
        _mark_ungraded(row, timeframe)
        return
    price_change = round(float(price_at_time) - original_price, 6)
    try:
        flat_threshold = float(row.get("flat_threshold") or 0)
    except (ValueError, TypeError):
        flat_threshold = 0

    grading_price = float(row.get("price", 0) or 0)

    row[f"price_after_{timeframe}"]    = price_at_time
    row[f"price_change_{timeframe}"]   = price_change
    row[f"bias_result_{timeframe}"]    = grade_bias_result(row.get("bias", ""), price_change, flat_threshold, grading_price)
    row[f"decision_result_{timeframe}"] = grade_decision_result(
        row.get("decision_status", ""), row.get("setup_quality", ""), price_change, flat_threshold, grading_price
    )

    grade_entry_exit(row, price_at_time, timeframe, path)

    # entry_result depends on hit_entry/hit_stop/hit_target being set first
    row[f"entry_result_{timeframe}"] = grade_entry_result(row, timeframe)


# ---------------------------------------------------------------------------
# New columns added in this version — injected before "notes"
# ---------------------------------------------------------------------------
# 5d columns added so trades that were "Entry Hit, Open" at 24h finally
# resolve (target/stop) instead of disappearing from win/loss stats forever.
NEW_COLUMNS = [
    "entry_result_1h", "entry_result_4h", "entry_result_1d",
    "price_after_5d", "price_change_5d", "bias_result_5d", "decision_result_5d",
    "hit_entry_5d", "hit_stop_5d", "hit_target_5d", "entry_result_5d",
    *TRADE_COLUMNS,          # fix plan G2
]


def _ensure_columns(fieldnames):
    """Insert new columns before 'notes' if not already present."""
    updated = list(fieldnames)
    insert_at = updated.index("notes") if "notes" in updated else len(updated)
    for col in reversed(NEW_COLUMNS):
        if col not in updated:
            updated.insert(insert_at, col)
    return updated


def _backfill_entry_results(rows):
    """
    For rows that already have hit_entry data (graded before this version),
    derive entry_result from the existing hit columns rather than leaving blank.
    """
    for row in rows:
        for tf in ["1h", "4h", "1d"]:
            key = f"entry_result_{tf}"
            if not row.get(key):
                if row.get(f"hit_entry_{tf}"):   # column present and not empty
                    row[key] = grade_entry_result(row, tf)
                else:
                    row[key] = ""


def _resolve_yahoo_symbol(asset_name):
    from pipeline.Assets import ASSETS
    matched = next((a for a in ASSETS.values() if a["display_name"] == asset_name), None)
    if matched:
        return matched["yahoo_symbol"]
    return asset_name.split("(")[0].strip()


def _get_market_type(asset_name):
    from pipeline.Assets import ASSETS
    matched = next((a for a in ASSETS.values() if a["display_name"] == asset_name), None)
    return matched["market_type"] if matched else ""


def _mark_ungraded(row, timeframe):
    """
    Historical price could not be fetched cleanly.
    Mark as Ungraded rather than silently storing a wrong live price.
    """
    row[f"price_after_{timeframe}"]     = ""
    row[f"price_change_{timeframe}"]    = ""
    row[f"bias_result_{timeframe}"]     = "Ungraded"
    row[f"decision_result_{timeframe}"] = "Ungraded"
    row[f"entry_result_{timeframe}"]    = "Ungraded"
    row[f"hit_entry_{timeframe}"]       = ""
    row[f"hit_stop_{timeframe}"]        = ""
    row[f"hit_target_{timeframe}"]      = ""


def _is_oanda(asset_name):
    from pipeline.oanda_data import is_oanda_asset
    return is_oanda_asset(asset_name)


def grade_oanda_direction_1d(rows, hourly_for, now=None):
    """
    The 1d direction grade for the 6 OANDA markets, on OANDA mid prices: a
    DIAGNOSTIC only (fix plan G2 - it says nothing about profit). The 1h, 4h
    and 5d grades are not computed for these markets any more; the money
    grade is the trade result (pipeline/trade_grader.py).
    `hourly_for(asset_name)` returns that market's OandaCandles (or None).
    Returns the number of rows graded.
    """
    from pipeline import parity_backtester as pb
    from pipeline.candles import NEW_YORK
    now = now or datetime.now()
    done = 0
    for row in rows:
        if not _is_oanda(row.get("asset", "")) or row.get("price_after_1d", "") != "":
            continue
        try:
            t = datetime.strptime(row["timestamp"], "%Y-%m-%d_%H-%M")
        except (KeyError, ValueError):
            continue
        if (now - t).total_seconds() < 24 * 3600:
            continue
        hourly = hourly_for(row["asset"])
        if hourly is None:
            continue
        T = int(t.replace(tzinfo=NEW_YORK).timestamp())
        target = T + 24 * 3600
        if not hourly.start or hourly.start[-1] < target + 4 * 3600:
            continue                                   # OANDA data doesn't reach that far yet
        price = pb.price_nearest(hourly, target)
        if price is None:
            _mark_ungraded(row, "1d")
            continue
        path = hourly.path(T, target) if row.get("entry_price") else []
        update_result_for_timeframe(row, price, "1d", path)
        done += 1
    return done


def update_oanda_rows(rows, fills_path="reports/tracker/oanda_fills.csv"):
    """1d diagnostic + trade results for the 6 OANDA markets. Never breaks the Yahoo grading."""
    from pipeline import oanda_data as od, trade_grader
    if not any(_is_oanda(r.get("asset", "")) for r in rows):
        return
    try:
        client = od.OandaClient()
        rates = od.financing_rates(client)
        cache = {}

        def hourly_for(asset_name):
            inst = od.OANDA_INSTRUMENTS[asset_name]
            if inst not in cache:
                mine = [r for r in rows if r.get("asset") == asset_name]
                earliest = min(trade_grader.local_epoch(r["timestamp"], "%Y-%m-%d_%H-%M") for r in mine)
                h_rows = od.update_cache(client, inst, "H1", start_ts=earliest - 2 * 86400, backfill=True)
                cache[inst] = od.hourly_from_rows(h_rows, rates.get(inst))
            return cache[inst]

        n = grade_oanda_direction_1d(rows, hourly_for)
        print(f"  OANDA markets: {n} 1d direction diagnostic(s) graded (OANDA mid).")
        fills = []
        if os.path.exists(fills_path):
            with open(fills_path, newline="", encoding="utf-8") as f:
                fills = list(csv.DictReader(f))
        trade_grader.update_trade_results(
            rows, fills, client=client, rates=rates,
            load_hourly=lambda inst, earliest: hourly_for(
                next(a for a, i in od.OANDA_INSTRUMENTS.items() if i == inst)))
    except RuntimeError as e:
        print(f"  OANDA grading skipped this run: {e}")


def update_all_pending():
    """
    Fills pending result slots using historically accurate prices.
    If the historical price cannot be fetched, marks the slot as Ungraded
    instead of silently falling back to the current live price.

    The 11 research assets: 1h/4h/1d (+5d) on Yahoo, as before.
    The 6 OANDA markets (fix plan G2): 1d direction diagnostic on OANDA mid,
    and the trade result in R after costs (update_oanda_rows).
    """
    file_path = "reports/tracker/trade_log.csv"

    if not os.path.exists(file_path):
        print("No trade log found.")
        return

    rows = []
    with open(file_path, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames)
        for row in reader:
            rows.append(dict(row))

    if not rows:
        print("Trade log is empty.")
        return

    # Migrate schema — add new columns if missing, backfill from existing data
    fieldnames = _ensure_columns(fieldnames)
    _backfill_entry_results(rows)

    # Ensure every row has every column key (avoids DictWriter KeyError)
    for row in rows:
        for col in fieldnames:
            row.setdefault(col, "")

    update_oanda_rows(rows)

    # Find (Yahoo) assets with pending slots
    pending_assets = set()
    for row in rows:
        if _is_oanda(row.get("asset", "")):
            continue                     # graded on OANDA above
        hours = get_hours_since_timestamp(row.get("timestamp", ""))
        if hours is None:
            continue  # malformed timestamp — skip rather than crash the run
        # A row is pending if any standard slot is unfilled and due, OR if it
        # was left "Entry Hit, Open" at 24h and 5 days have now passed — the 5d
        # pass resolves these slow-burning trades into a final win/loss.
        needs_5d = (
            row.get("entry_result_1d", "") == "Entry Hit, Open"
            and row.get("price_after_5d", "") == ""
            and hours >= 120
        )
        if (
            (row.get("price_after_1h", "") == "" and hours >= 1) or
            (row.get("price_after_4h", "") == "" and hours >= 4) or
            (row.get("price_after_1d", "") == "" and hours >= 24) or
            needs_5d
        ):
            pending_assets.add(row["asset"])

    if not pending_assets:
        print("Nothing to update yet — check back after more time has passed.")
        _write_csv(file_path, fieldnames, rows)
        return

    print(f"Found {len(pending_assets)} asset(s) with pending results...\n")

    symbol_cache = {}
    total_updated = 0
    total_skipped = 0

    for row in rows:
        asset_name = row["asset"]
        if asset_name not in pending_assets:
            continue

        hours = get_hours_since_timestamp(row.get("timestamp", ""))
        if hours is None:
            continue  # malformed timestamp — can't grade this row
        try:
            trade_time = datetime.strptime(row["timestamp"], "%Y-%m-%d_%H-%M")
        except (ValueError, KeyError):
            continue

        if asset_name not in symbol_cache:
            symbol_cache[asset_name] = _resolve_yahoo_symbol(asset_name)
        yahoo_symbol = symbol_cache[asset_name]
        market_type = _get_market_type(asset_name)
        is_market_hours = market_type in ("Stock", "ETF")

        for timeframe, min_hours in [("1h", 1), ("4h", 4), ("1d", 24)]:
            if row.get(f"price_after_{timeframe}", "") == "" and hours >= min_hours:
                target_time = trade_time + timedelta(hours=min_hours)
                if is_market_hours:
                    price = get_price_at_or_after(yahoo_symbol, target_time)
                else:
                    price = get_price_at_time(yahoo_symbol, target_time)
                    if price is None:
                        price = get_price_at_or_after(yahoo_symbol, target_time)

                if price is None:
                    _mark_ungraded(row, timeframe)
                    total_skipped += 1
                    print(f"  {asset_name} +{timeframe}: no clean historical price — marked Ungraded")
                else:
                    # Only fetch the intraday path when the row has entry
                    # levels to grade — saves an API call per slot otherwise.
                    path = []
                    if row.get("entry_price"):
                        path = get_candles_between(yahoo_symbol, trade_time, target_time)
                    update_result_for_timeframe(row, price, timeframe, path)
                    total_updated += 1

        # ---------------------------------------------------------------
        # 5d resolution pass — ONLY for trades that hit entry but neither
        # target nor stop within 24h. These would otherwise stay
        # "Entry Hit, Open" forever, hiding losses that take days to play
        # out. We do NOT touch any other rows, so no API calls are wasted.
        # ---------------------------------------------------------------
        if (
            row.get("entry_result_1d", "") == "Entry Hit, Open"
            and row.get("price_after_5d", "") == ""
            and hours >= 120
        ):
            target_time = trade_time + timedelta(days=5)
            if is_market_hours:
                price = get_price_at_or_after(yahoo_symbol, target_time)
            else:
                price = get_price_at_time(yahoo_symbol, target_time)
                if price is None:
                    price = get_price_at_or_after(yahoo_symbol, target_time)

            if price is None:
                _mark_ungraded(row, "5d")
                total_skipped += 1
                print(f"  {asset_name} +5d: no clean historical price — marked Ungraded")
            else:
                path = get_candles_between(yahoo_symbol, trade_time, target_time)
                update_result_for_timeframe(row, price, "5d", path)
                total_updated += 1

    _write_csv(file_path, fieldnames, rows)
    print(f"\nDone — {total_updated} slot(s) updated, {total_skipped} marked Ungraded.")


def _write_csv(file_path, fieldnames, rows):
    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
