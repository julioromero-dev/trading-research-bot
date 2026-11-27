"""
Which "fill time" bucket a backtest row belongs to, for the dashboard's
historical fill-odds (view_dashboard.py /api/fill-stats).

Live-parity backtest rows (fix plan B2) carry trade_result, which says
whether the limit entry filled at all within the 5-trading-day window.
Older rows only have entry_result_1d / entry_result_5d.
"""

FILLED = ("Target Hit", "Stopped Out", "Entry Hit, Open")


def fill_bucket(row):
    """'same_day', 'within_5d', 'never', or None (row doesn't count)."""
    er1d = (row.get("entry_result_1d") or "").strip()
    trade = (row.get("trade_result") or "").strip()
    if trade:
        if trade == "No Trade Setup":
            return None
        if er1d in FILLED:
            return "same_day"
        if trade in ("Target Hit", "Stopped Out", "Time Exit"):
            return "within_5d"
        return "never" if trade == "Not Filled" else None
    er5d = (row.get("entry_result_5d") or "").strip()
    if not er1d and not er5d:
        return None
    if er1d in FILLED:
        return "same_day"
    if er5d in FILLED:
        return "within_5d"
    if er5d == "Entry Not Reached":
        return "never"
    return None
