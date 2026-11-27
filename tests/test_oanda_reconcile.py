"""
Tests for oanda_reconcile.py: turning OANDA's order/trade history into
fill price, slippage, close reason and P/L. No network — FakeHistory holds a
small made-up OANDA history shaped like the real API responses.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import contextlib
import csv
import io
import os
import tempfile
import unittest
from datetime import timedelta, date, datetime, timezone

import oanda_reconcile as rec
from tests.test_oanda_bridge import FakeResponse


class FakeHistory:
    def __init__(self, orders=None, trades=None, transactions=None, broken=()):
        self.orders = orders or {}
        self.trades = trades or {}
        self.transactions = transactions or {}
        self.broken = set(broken)          # order ids that fail like a dropped connection
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        kind, _, ident = path.strip("/").partition("/")
        if kind == "orders" and ident in self.broken:
            raise rec.requests.ConnectionError("connection dropped")
        store = {"orders": self.orders, "trades": self.trades, "transactions": self.transactions}[kind]
        key = {"orders": "order", "trades": "trade", "transactions": "transaction"}[kind]
        return {key: store[ident]}


def _row(order_id, direction="BUY", entry="100.0", stop="98.0", risk="500.0", status="PLACED", **extra):
    row = {"status": status, "order_id": order_id, "direction": direction, "oanda_instrument": "XAU_USD",
           "entry_price": entry, "stop_loss": stop, "take_profit": "106.0", "risk_amount": risk}
    row.update(extra)
    return row


T_OPEN = "2026-10-07T14:00:00.123456789Z"
T_CLOSE = "2026-10-08T15:30:00.987654321Z"


def _filled(order_id, trade_id):
    return {"id": order_id, "state": "FILLED", "tradeOpenedID": trade_id}


def _trade(trade_id, price, state="OPEN", **closed):
    t = {"id": trade_id, "price": price, "openTime": T_OPEN, "state": state}
    t.update(closed)
    return t


class Reconcile(unittest.TestCase):
    def test_waiting_order_stays_pending(self):
        row = _row("60")
        events = rec.reconcile_row(row, FakeHistory(orders={"60": {"state": "PENDING"}}))
        self.assertEqual((events, row["order_state"]), ([], "PENDING"))

    def test_buy_filled_at_a_better_price_has_negative_slippage(self):
        row = _row("4", entry="4356.271", stop="4338.750")
        history = FakeHistory(orders={"4": _filled("4", "5")}, trades={"5": _trade("5", "4356.230")})
        events = rec.reconcile_row(row, history)
        self.assertEqual(events, ["filled"])
        self.assertEqual((row["order_state"], row["trade_state"], row["fill_price"]), ("FILLED", "OPEN", "4356.230"))
        self.assertAlmostEqual(float(row["slippage"]), -0.041, places=6)
        self.assertAlmostEqual(float(row["slippage_r"]), -0.041 / 17.521, places=4)
        self.assertEqual(row["fill_time"], rec.local_stamp(rec.parse_oanda_time(T_OPEN)))

    def test_sell_filled_lower_than_predicted_is_worse(self):
        row = _row("7", direction="SELL", entry="1.17089", stop="1.17244")
        history = FakeHistory(orders={"7": _filled("7", "8")}, trades={"8": _trade("8", "1.17069")})
        rec.reconcile_row(row, history)
        self.assertAlmostEqual(float(row["slippage"]), 0.0002, places=8)    # sold 2 pips lower = worse

    def test_trade_closed_by_stop_records_pl_and_r(self):
        row = _row("4")
        history = FakeHistory(
            orders={"4": _filled("4", "5")},
            trades={"5": _trade("5", "100.0", state="CLOSED", closeTime=T_CLOSE, averageClosePrice="98.0",
                                realizedPL="-498.50", financing="-1.50", closingTransactionIDs=["9"])},
            transactions={"9": {"type": "ORDER_FILL", "reason": "STOP_LOSS_ORDER"}},
        )
        events = rec.reconcile_row(row, history)
        self.assertEqual(events, ["filled", "closed"])
        self.assertEqual((row["close_reason"], row["close_price"], row["realized_pl"], row["realized_r"]),
                         ("stop", "98.0", "-500.00", "-1.000"))

    def test_time_exit_and_target_reasons(self):
        for raw, friendly in [("MARKET_ORDER_TRADE_CLOSE", "time exit"), ("TAKE_PROFIT_ORDER", "target")]:
            row = _row("4")
            history = FakeHistory(
                orders={"4": _filled("4", "5")},
                trades={"5": _trade("5", "100.0", state="CLOSED", closeTime=T_CLOSE, averageClosePrice="101",
                                    realizedPL="250", financing="0", closingTransactionIDs=["9"])},
                transactions={"9": {"reason": raw}},
            )
            rec.reconcile_row(row, history)
            self.assertEqual((row["close_reason"], row["realized_r"]), (friendly, "0.500"))

    def test_expired_and_cancelled_orders(self):
        history = FakeHistory(
            orders={"10": {"state": "CANCELLED", "cancellingTransactionID": "19"},
                    "11": {"state": "CANCELLED", "cancellingTransactionID": "20"}},
            transactions={"19": {"reason": "TIME_IN_FORCE_EXPIRED"}, "20": {"reason": "INSUFFICIENT_MARGIN"}},
        )
        expired, cancelled = _row("10"), _row("11")
        self.assertEqual(rec.reconcile_row(expired, history), ["expired"])
        self.assertEqual(rec.reconcile_row(cancelled, history), ["cancelled"])
        self.assertEqual((expired["order_state"], cancelled["order_state"]),
                         ("EXPIRED", "CANCELLED: INSUFFICIENT_MARGIN"))

    def test_old_rows_without_risk_amount_still_get_pl(self):
        row = _row("4", risk="")
        history = FakeHistory(
            orders={"4": _filled("4", "5")},
            trades={"5": _trade("5", "100.0", state="CLOSED", closeTime=T_CLOSE, averageClosePrice="98",
                                realizedPL="-24.56", financing="0", closingTransactionIDs=["8"])},
            transactions={"8": {"reason": "STOP_LOSS_ORDER"}},
        )
        rec.reconcile_row(row, history)
        self.assertEqual((row["realized_pl"], row.get("realized_r", "")), ("-24.56", ""))


class ReconcileAll(unittest.TestCase):
    def test_only_placed_unfinished_rows_are_checked(self):
        rows = [
            _row("60"),                                            # checked
            _row("", status="DRY_RUN"), _row("", status="BLOCKED"),  # never sent
            _row("10", order_state="EXPIRED"),                     # finished
            _row("4", order_state="FILLED", trade_state="CLOSED"), # finished
        ]
        history = FakeHistory(orders={"60": {"state": "PENDING"}})
        rec.reconcile_all(rows, history)
        self.assertEqual(history.calls, ["/orders/60"])

    def test_a_failed_check_is_counted_and_others_still_run(self):
        rows = [_row("60"), _row("61")]
        history = FakeHistory(orders={"61": {"state": "PENDING"}}, broken={"60"})
        events, failures = rec.reconcile_all(rows, history, now=datetime(2026, 10, 7, tzinfo=timezone.utc))
        self.assertEqual(failures, 1)
        self.assertEqual(rows[0].get("order_state", ""), "")       # untouched, retried next run
        self.assertEqual(rows[1]["order_state"], "PENDING")

    def test_open_trade_is_rechecked_until_closed(self):
        row = _row("4")
        history = FakeHistory(orders={"4": _filled("4", "5")}, trades={"5": _trade("5", "100.0")})
        rec.reconcile_all([row], history)
        events, _ = rec.reconcile_all([row], history)              # second day, still open
        self.assertEqual(events, [])
        self.assertEqual(history.calls.count("/orders/4"), 2)


class FakeClosingHistory(FakeHistory):
    """Adds closing trades at market, like PUT /trades/{id}/close."""

    def __init__(self, *args, market_closed=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.market_closed = market_closed
        self.closed_ids = []

    def close_trade(self, trade_id):
        if self.market_closed:
            raise RuntimeError(f"OANDA refused to close trade {trade_id}: MARKET_HALTED")
        self.closed_ids.append(trade_id)
        self.trades[trade_id].update(state="CLOSED", closeTime=T_CLOSE, averageClosePrice="101.0",
                                     realizedPL="125.00", financing="0", closingTransactionIDs=["99"])
        self.transactions["99"] = {"reason": "MARKET_ORDER_TRADE_CLOSE"}


def _open_bot_trade(signal_day="2026-10-05"):
    """A bot order from a Monday signal whose trade is still open (due Monday 2026-10-12)."""
    row = _row("4", source_row_timestamp=f"{signal_day}_09-30",
               order_state="FILLED", trade_state="OPEN", trade_id="5")
    history = FakeClosingHistory(orders={"4": _filled("4", "5")}, trades={"5": _trade("5", "100.0")})
    return row, history


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


# Monday 2026-10-05 signal -> window ends Monday 2026-10-12 21:00 UTC (fix plan G2)
WINDOW_END = utc(2026, 10, 12, 21)
CLOSE_RUN_SUMMER = utc(2026, 10, 12, 20, 5)     # 16:05 New York (EDT)
CLOSE_RUN_WINTER = utc(2026, 10, 12, 21, 5)     # 16:05 New York (EST) - same rule
MORNING_RUN_DAY_5 = utc(2026, 10, 12, 13, 30)   # 09:30 New York


class AutoClose(unittest.TestCase):
    def test_closed_at_the_window_end_and_recorded_as_time_exit(self):
        row, history = _open_bot_trade()
        events, failures = rec.close_overdue([row], history, CLOSE_RUN_SUMMER, 5, dry_run=False)
        self.assertEqual((history.closed_ids, failures), (["5"], 0))
        self.assertEqual([what for _, what in events], ["closed"])
        self.assertEqual((row["trade_state"], row["close_reason"], row["realized_pl"], row["realized_r"]),
                         ("CLOSED", "time exit", "125.00", "0.250"))

    def test_window_end_is_the_order_expiry(self):
        self.assertEqual(rec.window_end("2026-10-05", 5), WINDOW_END)
        self.assertEqual(rec.window_end("2026-10-05", 5), rec.order_expiry_time("2026-10-05", 5))
        self.assertEqual(rec.close_due_time("2026-10-05", 5), WINDOW_END - timedelta(minutes=70))

    def test_the_16_05_new_york_run_closes_in_summer_and_winter(self):
        for now in (CLOSE_RUN_SUMMER, CLOSE_RUN_WINTER):
            row, history = _open_bot_trade()
            rec.close_overdue([row], history, now, 5, dry_run=False)
            self.assertEqual(history.closed_ids, ["5"], now)

    def test_not_closed_before_the_window_end(self):
        row, history = _open_bot_trade()
        for now in (utc(2026, 10, 9, 13, 30), utc(2026, 10, 10, 15), utc(2026, 10, 11, 23),
                    MORNING_RUN_DAY_5, WINDOW_END - timedelta(minutes=71)):
            rec.close_overdue([row], history, now, 5, dry_run=False)
        self.assertEqual(history.closed_ids, [])

    def test_late_runs_still_close(self):
        row, history = _open_bot_trade()
        rec.close_overdue([row], history, utc(2026, 10, 14, 13, 30), 5, dry_run=False)  # laptop was off
        self.assertEqual(history.closed_ids, ["5"])

    def test_friday_signal_ends_the_next_friday(self):
        self.assertEqual(rec.window_end("2026-10-09", 5), utc(2026, 10, 16, 21))

    def test_dry_run_only_prints(self):
        row, history = _open_bot_trade()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rec.close_overdue([row], history, CLOSE_RUN_SUMMER, 5, dry_run=True)
        self.assertEqual((history.closed_ids, row["trade_state"]), ([], "OPEN"))
        self.assertIn("would close XAU_USD trade 5", out.getvalue())
        self.assertIn("window ends Mon 2026-10-12 21:00 UTC", out.getvalue())

    def test_refused_close_is_a_failure_and_retried_next_run(self):
        row, history = _open_bot_trade()
        history.market_closed = True
        with contextlib.redirect_stdout(io.StringIO()):
            _, failures = rec.close_overdue([row], history, CLOSE_RUN_SUMMER, 5, dry_run=False)
        self.assertEqual((failures, row["trade_state"]), (1, "OPEN"))
        history.market_closed = False
        rec.close_overdue([row], history, utc(2026, 10, 13, 13, 30), 5, dry_run=False)
        self.assertEqual(history.closed_ids, ["5"])

    def test_only_the_bots_own_trades_are_closed(self):
        row, history = _open_bot_trade()
        history.trades["777"] = _trade("777", "50.0")           # a trade opened by hand
        not_sent = _row("", status="DRY_RUN", trade_state="OPEN", trade_id="777",
                        source_row_timestamp="2026-10-05_09-30")
        rec.close_overdue([row, not_sent], history, utc(2026, 10, 20, 13), 5, dry_run=False)
        self.assertEqual(history.closed_ids, ["5"])


class OneWindow(unittest.TestCase):
    def test_settings_must_agree(self):
        import oanda_bridge
        self.assertEqual(oanda_bridge.trade_window_days({"order_expiry_trading_days": 5,
                                                          "close_after_trading_days": 5}), 5)
        with self.assertRaises(RuntimeError):
            oanda_bridge.trade_window_days({"order_expiry_trading_days": 5, "close_after_trading_days": 4})

    def test_real_config_and_lab_use_the_same_window(self):
        import oanda_bridge
        from pipeline import parity_backtester as pb
        self.assertEqual(oanda_bridge.trade_window_days(oanda_bridge.load_config()), pb.TRADE_DAYS)


class NoticedStamps(unittest.TestCase):
    def test_fill_and_close_are_stamped_when_first_noticed_only(self):
        row = _row("4")
        history = FakeHistory(orders={"4": _filled("4", "5")}, trades={"5": _trade("5", "100.0")})
        day1 = datetime(2026, 10, 7, 13, 30, tzinfo=timezone.utc)
        rec.reconcile_all([row], history, now=day1)
        self.assertEqual(row["fill_noticed"], rec.local_stamp(day1))
        self.assertNotIn("end_noticed", row)

        history.trades["5"].update(state="CLOSED", closeTime=T_CLOSE, averageClosePrice="106",
                                   realizedPL="1500", financing="0", closingTransactionIDs=["9"])
        history.transactions["9"] = {"reason": "TAKE_PROFIT_ORDER"}
        day2 = datetime(2026, 10, 8, 13, 30, tzinfo=timezone.utc)
        rec.reconcile_all([row], history, now=day2)
        self.assertEqual((row["fill_noticed"], row["end_noticed"]),
                         (rec.local_stamp(day1), rec.local_stamp(day2)))   # fill stamp unchanged


class FillsFile(unittest.TestCase):
    def test_old_header_rows_keep_values_and_gain_new_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "oanda_fills.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["placed_at", "asset", "status", "order_id"])
                w.writerow(["2026-08-17_22-36-00", "XAU/USD (Gold)", "PLACED", "4"])
            rows = rec.load_fills(path)
            rows[0]["order_state"] = "FILLED"
            rec.save_fills(rows, path)
            again = rec.load_fills(path)
            self.assertEqual((again[0]["placed_at"], again[0]["order_id"], again[0]["order_state"]),
                             ("2026-08-17_22-36-00", "4", "FILLED"))
            self.assertEqual(list(again[0].keys()), rec.FILLS_COLUMNS)


if __name__ == "__main__":
    unittest.main()
