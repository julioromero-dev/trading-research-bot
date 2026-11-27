"""
Tests for fix plan F2 (2026-11-15) in oanda_bridge.py:
  - only market-open rows less than 60 minutes old are traded;
  - one bet per instrument: a new day replaces the older waiting order,
    an open trade blocks; gold and silver count as one bet;
  - a BLOCKED / SKIPPED setup is logged once per tag.
(run_guard's weekend skip is tested in tests/test_run_guard.py.)

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import unittest
from datetime import datetime

import oanda_bridge as bridge
from tests.test_oanda_bridge import (GOLD_LONG, FakeOanda, LimitTestCase, _long, _row,
                                     _write_trade_log)

SILVER_LONG = _long("XAG/USD (Silver)", 72)
OIL_LONG = _long("US Oil (WTI Crude)", 72)


class FreshRowsOnly(LimitTestCase):
    def test_row_59_minutes_old_is_traded(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])                    # 09:30
        oanda = FakeOanda()
        self.run_bridge(oanda, now=datetime(2026, 10, 6, 10, 29))
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_row_60_minutes_or_older_is_not_traded(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda, now=datetime(2026, 10, 6, 10, 30))
        self.assertEqual(oanda.sent, [])
        self.assertIn("is 60 min old (limit 60 min)", self.output)

    def test_the_oil_oct_27_case_a_10_hour_old_row(self):
        # 00:19 row from a run that died; the 10:22 run used to place an order from it
        _write_trade_log(self.trade_log, [_row("2026-10-27_00-19", "US Oil (WTI Crude)",
                                               "Watch Long Setup", 100.699, 98.252, 103.848)])
        oanda = FakeOanda()
        self.run_bridge(oanda, date="2026-10-27", now=datetime(2026, 10, 27, 10, 22))
        self.assertEqual(oanda.sent, [])

    def test_closed_market_rows_are_not_traded_even_when_fresh(self):
        saturday = _row("2026-10-10_09-30", "EUR/USD", "Watch Long Setup", 1.10, 1.09, 1.13)
        friday_night = _row("2026-10-09_23-49", "XAU/USD (Gold)", "Watch Long Setup", 4000, 3980, 4060)
        _write_trade_log(self.trade_log, [saturday, friday_night])
        oanda = FakeOanda()
        self.run_bridge(oanda, date="2026-10-10", now=datetime(2026, 10, 10, 9, 45))
        self.run_bridge(oanda, date="2026-10-09", now=datetime(2026, 10, 9, 23, 55))
        self.assertEqual(oanda.sent, [])
        self.assertIn("while the market was closed", self.output)

    def test_a_past_date_sends_nothing(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda, date="2026-10-06", now=datetime(2026, 10, 8, 9, 45))
        self.assertEqual(oanda.sent, [])

    def test_stale_rows_are_reported_for_the_summary(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        not_setups = []
        bridge.read_days_setups("2026-10-06", trade_log_path=self.trade_log, not_setups=not_setups,
                                now=datetime(2026, 10, 6, 12, 0), max_age_minutes=60)
        self.assertEqual(not_setups, [("XAU_USD", "stale or closed-market row")])

    def test_missing_setting_refuses_to_run(self):
        from tests.test_oanda_bridge import PRACTICE
        _write_trade_log(self.trade_log, [GOLD_LONG])
        config = {k: v for k, v in PRACTICE.items() if k != "max_signal_age_minutes"}
        with self.assertRaises(RuntimeError):
            self.run_bridge(FakeOanda(), config=config)


class OneBetPerInstrument(LimitTestCase):
    OLD_GOLD = ("XAU_USD", 17.8, 4100.0, "trb-20261005-XAUUSD")       # yesterday's bot order
    OLD_SILVER = ("XAG_USD", 500, 61.0, "trb-20261005-XAGUSD")

    def placed_row(self):
        return [r for r in self.fills() if r["status"] in ("PLACED", "DRY_RUN")][0]

    def test_new_day_replaces_the_older_waiting_order(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[self.OLD_GOLD])
        failures = self.run_bridge(oanda)
        self.assertEqual(failures, 0)
        self.assertEqual(oanda.cancelled, ["50"])
        self.assertEqual([o["tag"] for o in oanda.pending], ["trb-20261006-XAUUSD"])
        self.assertEqual(self.placed_row()["reason"],
                         "replaces older order 50 (trb-20261005-XAUUSD, XAU_USD)")

    def test_stacked_older_orders_are_all_replaced_by_one(self):
        # like oil orders 100 and 103 waiting together on 2026-11-14
        _write_trade_log(self.trade_log, [OIL_LONG])
        oanda = FakeOanda(pending=[("WTICO_USD", 367, 91.0, "trb-20261001-USOIL"),
                                   ("WTICO_USD", 334, 91.0, "trb-20261002-USOIL")])
        self.run_bridge(oanda)
        self.assertEqual(oanda.cancelled, ["50", "51"])
        self.assertEqual([o["instrument"] for o in oanda.pending], ["WTICO_USD"])

    def test_open_trade_blocks_and_nothing_is_cancelled(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["XAU_USD"])
        self.run_bridge(oanda)
        self.assertEqual((oanda.sent, oanda.cancelled), ([], []))
        status, reason = self.statuses()["XAU_USD"]
        self.assertEqual(status, "BLOCKED")
        self.assertIn("a XAU_USD trade is already open", reason)

    def test_order_not_placed_by_the_bot_is_never_cancelled(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[("XAU_USD", 1, 3900.0)])            # no bot tag
        self.run_bridge(oanda)
        self.assertEqual((oanda.sent, oanda.cancelled), ([], []))
        self.assertIn("was not placed by the bot", self.statuses()["XAU_USD"][1])

    def test_gold_and_silver_same_day_only_one_is_sent(self):
        _write_trade_log(self.trade_log, [_long("XAU/USD (Gold)", 90), _long("XAG/USD (Silver)", 80)])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])
        status, reason = self.statuses()["XAG_USD"]
        self.assertEqual(status, "BLOCKED")
        self.assertIn("XAG_USD and XAU_USD count as one bet", reason)

    def test_new_gold_setup_replaces_an_older_silver_order(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[self.OLD_SILVER])
        self.run_bridge(oanda)
        self.assertEqual(oanda.cancelled, ["50"])
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_open_silver_trade_blocks_gold(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["XAG_USD"])
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])
        self.assertIn("count as one bet", self.statuses()["XAU_USD"][1])

    def test_unrelated_instruments_are_not_affected(self):
        _write_trade_log(self.trade_log, [GOLD_LONG, OIL_LONG])
        oanda = FakeOanda(pending=[("EUR_USD", 1, 1.1, "trb-20261005-EURUSD")])
        self.run_bridge(oanda)
        self.assertEqual(sorted(self.sent_instruments(oanda)), ["WTICO_USD", "XAU_USD"])
        self.assertEqual(oanda.cancelled, [])

    def test_if_the_cancel_fails_nothing_new_is_sent(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[self.OLD_GOLD], cancel_fails=True)
        failures = self.run_bridge(oanda)
        self.assertEqual((oanda.sent, failures), ([], 1))
        status, reason = self.statuses()["XAU_USD"]
        self.assertEqual(status, "FAILED")
        self.assertIn("could not cancel older order 50", reason)
        self.assertIn("new order not sent", reason)

    def test_dry_run_cancels_nothing_and_says_what_it_would_do(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[self.OLD_GOLD])
        self.run_bridge(oanda, dry_run=True)
        self.assertEqual((oanda.sent, oanda.cancelled), ([], []))
        self.assertIn("would cancel order 50", self.output)
        self.assertEqual(self.placed_row()["status"], "DRY_RUN")
        self.assertIn("replaces older order 50", self.placed_row()["reason"])

    def test_replacing_needs_no_free_slot(self):
        # 5 of 5 slots in use, one of them yesterday's gold order -> the new gold takes its slot
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["DE30_EUR", "UK100_GBP", "AU200_AUD", "JP225_USD"],
                          pending=[self.OLD_GOLD])
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_replacing_does_not_trip_the_usd_cap(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["EUR_USD"], pending=[self.OLD_GOLD])   # 2 of 2 USD-driven
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_replaced_order_no_longer_counts_toward_exposure(self):
        # old gold order 17.8 x 4100 x 1.4 = 102,172 CAD (1.0x). 1.9x open + 1.0x old + 1.0x new
        # = 3.9x (blocked) without the replacement; 1.9x + 1.0x new = 2.9x with it
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(position_value=190000, pending=[self.OLD_GOLD])
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_group_lookup(self):
        groups = [["XAU_USD", "XAG_USD"]]
        self.assertEqual(bridge.instrument_group("XAG_USD", groups), {"XAU_USD", "XAG_USD"})
        self.assertEqual(bridge.instrument_group("WTICO_USD", groups), {"WTICO_USD"})
        self.assertEqual(bridge.tag_day("trb-20261110-XAUUSD"), "20261110")
        self.assertEqual(bridge.tag_day("my-manual-order"), "")
        self.assertEqual(bridge.tag_day(""), "")


class BlockedLoggedOnce(LimitTestCase):
    def test_same_block_on_a_retry_run_is_not_logged_again(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["XAU_USD"])
        self.run_bridge(oanda, now=datetime(2026, 10, 6, 9, 45))
        self.run_bridge(oanda, now=datetime(2026, 10, 6, 9, 50))
        self.run_bridge(oanda, now=datetime(2026, 10, 6, 10, 0))
        self.assertEqual([r["status"] for r in self.fills()], ["BLOCKED"])
        self.assertIn("not logged again", self.output)

    def test_next_day_is_logged_again(self):
        next_day = dict(GOLD_LONG, timestamp="2026-10-07_09-30")
        _write_trade_log(self.trade_log, [GOLD_LONG, next_day])
        oanda = FakeOanda(open_trades=["XAU_USD"])
        self.run_bridge(oanda, date="2026-10-06")
        self.run_bridge(oanda, date="2026-10-07")
        self.assertEqual([r["client_tag"] for r in self.fills()],
                         ["trb-20261006-XAUUSD", "trb-20261007-XAUUSD"])

    def test_skipped_is_logged_once_too(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(balance=10)                                   # risk 0.05 CAD -> too small
        self.run_bridge(oanda)
        self.run_bridge(oanda)
        self.assertEqual([r["status"] for r in self.fills()], ["SKIPPED"])

    def test_failed_and_dry_run_rows_are_still_logged_every_time(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        self.run_bridge(FakeOanda(), dry_run=True)
        self.run_bridge(FakeOanda(), dry_run=True)
        self.assertEqual([r["status"] for r in self.fills()], ["DRY_RUN", "DRY_RUN"])


if __name__ == "__main__":
    unittest.main()
