"""
Tests for oanda_bridge.py's safety rules. No network: a FakeOanda stands in
for the real API and records every order it would have received.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import contextlib
import csv
import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import oanda_bridge as bridge
from pipeline.paper_trade_tracker import ALL_COLUMNS

PRACTICE = {"environment": "practice", "allow_live_trading": False,
            "order_expiry_trading_days": 5, "risk_pct_per_trade": 0.5,
            "max_open_positions": 5, "max_daily_loss_pct": 2.0,
            "max_usd_driven_positions": 2, "max_total_exposure_x_balance": 3.0,
            "usd_driven_instruments": ["EUR_USD", "GBP_USD", "XAU_USD", "XAG_USD", "USD_JPY"],
            "correlated_groups": [["XAU_USD", "XAG_USD"]], "max_signal_age_minutes": 60,
            "asset_tags": {"XAU_USD": "mixed", "EUR_USD": "disqualified"}}
CREDS = ("fake-key", "101-000-0000000-001")

# Real values from the OANDA practice account (2026-10-06), rounded rates.
#   name: (displayPrecision, tradeUnitsPrecision, minimumTradeSize, maximumOrderUnits)
INSTRUMENTS = {
    "XAU_USD": (3, 1, "0.1", "20000"),
    "XAG_USD": (5, 0, "1", "500000"),
    "WTICO_USD": (3, 0, "1", "100000"),
    "EUR_USD": (5, 0, "1", "100000000"),
    "GBP_USD": (5, 0, "1", "50000000"),
    "USD_JPY": (3, 0, "1", "100000000"),
}
LOSS_RATES = {"USD": 1.4, "JPY": 0.0091}   # 1 USD = 1.40 CAD, 1 JPY = 0.0091 CAD


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise bridge.requests.HTTPError(f"HTTP {self.status_code}")


class FakeOanda:
    """
    Pretends to be OANDA. `existing_tags` = order tags OANDA already has.
    `balance` is in CAD; exchange rates come from LOSS_RATES.
    `open_trades`: instruments with an open trade (each also gets a stop-loss and
    take-profit order, like real OANDA). `pending`: waiting limit orders, either
    an instrument name (tiny 1-unit order), (instrument, units, price) - both
    without a bot tag, like a hand-placed order - or (instrument, units, price, tag).
    Orders it accepts are added to `pending` too; `cancelled` lists cancelled
    order ids, and `cancel_fails` makes every cancel fail (as if it just filled).
    `closed`: (close time, realized P/L) of closed trades. `position_value`: CAD
    value of open positions, as OANDA's account summary reports it.
    """

    def __init__(self, existing_tags=(), reject=False, balance=100000.0,
                 open_trades=(), pending=(), closed=(), position_value=0.0, cancel_fails=False):
        self.headers = {}
        self.existing_tags = set(existing_tags)
        self.reject = reject
        self.balance = balance
        self.position_value = position_value
        self.open_trades = list(open_trades)
        self.pending = []
        for n, p in enumerate(pending):
            i, u, price, tag = (p, 1, 1.0, "") if isinstance(p, str) else (tuple(p) + ("",))[:4]
            self.pending.append({"id": str(50 + n), "instrument": i, "units": u, "price": price, "tag": tag})
            if tag:
                self.existing_tags.add(tag)
        self.closed = list(closed)
        self.sent = []
        self.cancelled = []
        self.cancel_fails = cancel_fails

    def get(self, url, params=None, timeout=None):
        if url.endswith("/instruments"):
            return FakeResponse(200, {"instruments": [
                {"name": n, "displayPrecision": p, "tradeUnitsPrecision": up,
                 "minimumTradeSize": mn, "maximumOrderUnits": mx}
                for n, (p, up, mn, mx) in INSTRUMENTS.items()
            ]})
        if url.endswith("/summary"):
            return FakeResponse(200, {"account": {"balance": f"{self.balance:.4f}", "currency": "CAD",
                                                  "positionValue": f"{self.position_value:.4f}"}})
        if url.endswith("/pricing"):
            assert params["includeHomeConversions"] == "true"
            return FakeResponse(200, {"prices": [], "homeConversions": [
                {"currency": c, "accountGain": str(r * 0.98), "accountLoss": str(r)}
                for c, r in LOSS_RATES.items()
            ]})
        if url.endswith("/openTrades"):
            return FakeResponse(200, {"trades": [{"instrument": i} for i in self.open_trades]})
        if url.endswith("/trades"):
            assert params["state"] == "CLOSED"
            return FakeResponse(200, {"trades": [
                {"closeTime": f"{t:%Y-%m-%dT%H:%M:%S}.123456789Z", "realizedPL": str(pl), "financing": "0.0"}
                for t, pl in self.closed
            ]})
        if url.endswith("/orders") and params["state"] == "PENDING":
            orders = []
            for o in self.pending:
                order = {"type": "LIMIT", "id": o["id"], "instrument": o["instrument"],
                         "units": str(o["units"]), "price": str(o["price"])}
                if o["tag"]:
                    order["clientExtensions"] = {"id": o["tag"]}
                orders.append(order)
            for i in self.open_trades:
                orders += [{"type": "STOP_LOSS", "instrument": i}, {"type": "TAKE_PROFIT", "instrument": i}]
            return FakeResponse(200, {"orders": orders})
        if url.endswith("/orders"):
            return FakeResponse(200, {"orders": [
                {"id": str(i), "clientExtensions": {"id": t}} for i, t in enumerate(self.existing_tags)
            ]})
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url, json=None, timeout=None):
        self.sent.append(json)
        if self.reject:
            return FakeResponse(400, {"errorMessage": "Insufficient margin"})
        order = json["order"]
        tag = order["clientExtensions"]["id"]
        self.existing_tags.add(tag)
        order_id = str(100 + len(self.sent))
        self.pending.append({"id": order_id, "instrument": order["instrument"],
                             "units": order["units"], "price": order["price"], "tag": tag})
        return FakeResponse(201, {"orderCreateTransaction": {"id": order_id}})

    def put(self, url, json=None, timeout=None):
        assert url.endswith("/cancel"), url
        order_id = url.split("/")[-2]
        if self.cancel_fails:
            return FakeResponse(404, {"errorMessage": "The order is not pending (ORDER_DOESNT_EXIST)"})
        self.pending = [o for o in self.pending if o["id"] != order_id]
        self.cancelled.append(order_id)
        return FakeResponse(200, {"orderCancelTransaction": {"orderID": order_id}})


def _write_trade_log(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ALL_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _row(timestamp, asset, decision, entry, stop, target, score="72"):
    return {"timestamp": timestamp, "asset": asset, "decision_status": decision,
            "entry_price": entry, "stop_loss": stop, "take_profit": target,
            "setup_score": score, "setup_quality": "Good", "confidence": "Medium"}


GOLD_LONG = _row("2026-10-06_09-30", "XAU/USD (Gold)", "Watch Long Setup", 4000, 3980, 4060)

# Valid long setups for each OANDA asset, for tests that need several at once.
LONG_PRICES = {
    "XAU/USD (Gold)": (4000, 3980, 4060),
    "XAG/USD (Silver)": (60, 59, 63),
    "US Oil (WTI Crude)": (80, 79, 83),
    "EUR/USD": (1.10, 1.09, 1.13),
    "GBP/USD": (1.30, 1.29, 1.33),
    "USD/JPY": (150, 149, 153),
}


def _long(asset, score):
    return _row("2026-10-06_09-30", asset, "Watch Long Setup", *LONG_PRICES[asset], score=str(score))


NOW = datetime.now(timezone.utc)
YESTERDAY = NOW - timedelta(hours=30)        # always before this computer's midnight
NOT_USD = ["DE30_EUR", "UK100_GBP", "AU200_AUD", "JP225_USD"]   # open trades the USD cap ignores


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.trade_log = os.path.join(self.tmp.name, "trade_log.csv")
        self.fills_log = os.path.join(self.tmp.name, "oanda_fills.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def run_bridge(self, oanda, dry_run=False, date="2026-10-06", config=PRACTICE, creds=CREDS, now=None):
        # By default the run happens at 09:45 on `date`: the 09:30 test rows are 15 minutes old.
        now = now or datetime.strptime(date + " 09:45", "%Y-%m-%d %H:%M")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            failures = bridge.run_bridge(date, config, oanda, creds, dry_run,
                                         trade_log_path=self.trade_log, fills_log_path=self.fills_log,
                                         now=now)
        self.output = out.getvalue()
        return failures

    def fills(self):
        with open(self.fills_log, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))


class DuplicateGuard(BridgeTestCase):
    def test_tag_format(self):
        self.assertEqual(bridge.make_client_tag("2026-10-06", "XAU/USD (Gold)"), "trb-20261006-XAUUSD")
        self.assertEqual(bridge.make_client_tag("2026-10-06", "EUR/USD"), "trb-20261006-EURUSD")

    def test_running_twice_same_day_sends_only_one_order(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.run_bridge(oanda)
        self.assertEqual(len(oanda.sent), 1)
        self.assertEqual(oanda.sent[0]["order"]["clientExtensions"]["id"], "trb-20261006-XAUUSD")

    def test_order_already_on_oanda_is_not_resent_even_if_local_log_is_missing(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(existing_tags={"trb-20261006-XAUUSD"})
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])

    def test_order_in_local_log_is_not_resent_even_if_oanda_check_misses_it(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        self.run_bridge(FakeOanda())
        fresh_oanda = FakeOanda()           # OANDA's list doesn't show it
        self.run_bridge(fresh_oanda)
        self.assertEqual(fresh_oanda.sent, [])

    def test_dry_run_does_not_count_as_placed(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda, dry_run=True)
        self.assertEqual(oanda.sent, [])
        self.assertEqual(self.fills()[0]["status"], "DRY_RUN")
        self.run_bridge(oanda)              # the real run afterwards still sends
        self.assertEqual(len(oanda.sent), 1)

    def test_rejected_order_does_not_count_as_placed(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        failures = self.run_bridge(FakeOanda(reject=True))
        self.assertEqual(failures, 1)
        self.assertEqual(self.fills()[0]["status"], "REJECTED")
        oanda = FakeOanda()
        self.run_bridge(oanda)              # retry later the same day is allowed
        self.assertEqual(len(oanda.sent), 1)

    def test_only_first_row_of_the_day_is_used(self):
        later_short = _row("2026-10-06_15-00", "XAU/USD (Gold)", "Watch Short Setup", 4100, 4120, 4040)
        _write_trade_log(self.trade_log, [GOLD_LONG, later_short])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(len(oanda.sent), 1)
        self.assertFalse(oanda.sent[0]["order"]["units"].startswith("-"))   # the long, not the short

    def test_next_day_gets_its_own_order_replacing_yesterdays(self):
        next_day = dict(GOLD_LONG, timestamp="2026-10-07_09-30")
        _write_trade_log(self.trade_log, [GOLD_LONG, next_day])
        oanda = FakeOanda()
        self.run_bridge(oanda, date="2026-10-06")
        self.run_bridge(oanda, date="2026-10-07")
        self.assertEqual(len(oanda.sent), 2)
        self.assertEqual(oanda.cancelled, ["101"])                     # Oct 6's order made way
        self.assertEqual([o["tag"] for o in oanda.pending], ["trb-20261007-XAUUSD"])


class WhichSetupsAreSent(BridgeTestCase):
    def test_wait_and_broken_setups_are_not_sent(self):
        _write_trade_log(self.trade_log, [
            _row("2026-10-06_09-30", "XAU/USD (Gold)", "Wait", 4000, 3980, 4060),
            _row("2026-10-06_09-31", "EUR/USD", "Watch Long Setup", 1.10, 1.12, 1.15),  # stop above entry
        ])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])

    def test_order_logs_score_confidence_and_validation_tag(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        self.run_bridge(FakeOanda())
        row = self.fills()[0]
        self.assertEqual((row["status"], row["setup_score"], row["confidence"], row["validation_tag"]),
                         ("PLACED", "72", "Medium", "mixed"))


class PositionSizing(BridgeTestCase):
    """100,000 CAD balance x 0.5% = 500 CAD at risk per trade."""

    def size(self, entry, stop, rate, units_precision=0, min_units=1, max_units=1e9, balance=100000):
        return bridge.calculate_units(balance, 0.5, entry, stop, rate, units_precision, min_units, max_units)

    def test_usd_priced_instrument_converted_to_cad(self):
        # EUR_USD: 0.0100 USD stop distance x 1.40 = 0.014 CAD lost per unit -> 500 / 0.014
        units, risk, _ = self.size(1.1000, 1.0900, 1.4)
        self.assertEqual(risk, 500)
        self.assertEqual(units, 35714)

    def test_jpy_priced_instrument_converted_to_cad(self):
        # USD_JPY short: 1.00 JPY stop distance x 0.0091 = 0.0091 CAD per unit -> 500 / 0.0091
        units, _, _ = self.size(150.00, 151.00, 0.0091)
        self.assertEqual(units, 54945)

    def test_gold_rounds_down_to_tenths(self):
        # XAU_USD: 20 USD x 1.40 = 28 CAD per ounce -> 17.857 oz -> 17.8 (never round up)
        units, _, _ = self.size(4000, 3980, 1.4, units_precision=1, min_units=0.1)
        self.assertEqual(units, 17.8)

    def test_rounding_never_risks_more_than_planned(self):
        for entry, stop, rate, prec in [(4000, 3980, 1.4, 1), (1.1, 1.0937, 1.4, 0), (150, 150.37, 0.0091, 0)]:
            units, risk, _ = self.size(entry, stop, rate, units_precision=prec)
            self.assertLessEqual(units * abs(entry - stop) * rate, risk + 1e-9)

    def test_below_oanda_minimum_is_skipped(self):
        # 100 CAD balance -> 0.50 CAD risk; gold needs 28 CAD per ounce -> 0.018 oz < 0.1 minimum
        units, _, reason = self.size(4000, 3980, 1.4, units_precision=1, min_units=0.1, balance=100)
        self.assertEqual(units, 0)
        self.assertIn("too small", reason)

    def test_capped_at_oanda_maximum(self):
        units, _, _ = self.size(1.1000, 1.0999, 1.4, max_units=50000)
        self.assertEqual(units, 50000)

    def test_order_sent_with_sized_units_using_oanda_rate(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent[0]["order"]["units"], "17.8")
        row = self.fills()[0]
        self.assertEqual((row["units"], row["risk_amount"]), ("17.8", "500.0"))

    def test_short_order_units_are_negative(self):
        gold_short = _row("2026-10-06_09-30", "XAU/USD (Gold)", "Watch Short Setup", 4000, 4020, 3940)
        _write_trade_log(self.trade_log, [gold_short])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent[0]["order"]["units"], "-17.8")

    def test_too_small_is_logged_and_not_sent_and_not_a_failure(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(balance=100)
        failures = self.run_bridge(oanda)
        self.assertEqual((oanda.sent, failures), ([], 0))
        self.assertEqual(self.fills()[0]["status"], "SKIPPED")
        self.assertIn("too small", self.fills()[0]["reason"])


class LimitTestCase(BridgeTestCase):
    def sent_instruments(self, oanda):
        return [o["order"]["instrument"] for o in oanda.sent]

    def statuses(self):
        return {r["oanda_instrument"]: (r["status"], r["reason"]) for r in self.fills()}


class KillSwitch(LimitTestCase):

    # --- max open positions -------------------------------------------------

    def test_blocked_when_open_trades_plus_waiting_orders_reach_the_limit(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=NOT_USD[:3], pending=["NAS100_USD", "SPX500_USD"])   # 3 + 2 = 5
        failures = self.run_bridge(oanda)
        self.assertEqual((oanda.sent, failures), ([], 0))
        status, reason = self.statuses()["XAU_USD"]
        self.assertEqual(status, "BLOCKED")
        self.assertIn("max open positions reached (5 of 5)", reason)

    def test_stop_loss_and_take_profit_orders_do_not_use_up_slots(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=NOT_USD)          # 4 trades -> 12 pending-ish orders on OANDA's side
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])   # 4 in use < 5

    def test_orders_sent_earlier_in_the_same_run_count_and_best_score_goes_first(self):
        _write_trade_log(self.trade_log, [
            _long("EUR/USD", 70), _long("US Oil (WTI Crude)", 90), _long("XAU/USD (Gold)", 80),
        ])
        oanda = FakeOanda(open_trades=NOT_USD[:3])      # 3 in use -> room for 2
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["WTICO_USD", "XAU_USD"])
        self.assertEqual(self.statuses()["EUR_USD"][0], "BLOCKED")

    def test_dry_run_previews_respect_the_limit_too(self):
        _write_trade_log(self.trade_log, [_long("US Oil (WTI Crude)", 90), _long("XAU/USD (Gold)", 80)])
        self.run_bridge(FakeOanda(open_trades=NOT_USD), dry_run=True)    # 4 in use -> room for 1
        self.assertEqual({k: v[0] for k, v in self.statuses().items()},
                         {"WTICO_USD": "DRY_RUN", "XAU_USD": "BLOCKED"})

    # --- daily loss limit ---------------------------------------------------

    def test_blocked_after_losing_two_percent_today(self):
        # started the day at 100,000; lost 2,000 today (2%) -> balance now 98,000
        _write_trade_log(self.trade_log, [GOLD_LONG, _long("US Oil (WTI Crude)", 90)])
        oanda = FakeOanda(balance=98000, closed=[(NOW, -1200), (NOW, -800)])
        failures = self.run_bridge(oanda)
        self.assertEqual((oanda.sent, failures), ([], 0))
        for status, reason in self.statuses().values():
            self.assertEqual(status, "BLOCKED")
            self.assertIn("daily loss limit hit: lost 2,000.00 today", reason)

    def test_loss_under_the_limit_still_trades(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(balance=98500, closed=[(NOW, -1500)])      # 1.5%
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_yesterdays_losses_do_not_count(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(balance=95000, closed=[(YESTERDAY, -5000)])
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_wins_today_offset_losses_today(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(balance=99000, closed=[(NOW, -2500), (NOW, +1500)])   # net -1,000 = 1%
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])


class UsdCap(LimitTestCase):
    """Max 2 positions at once among EUR_USD, GBP_USD, XAU_USD, XAG_USD, USD_JPY."""

    def test_blocked_when_two_usd_driven_positions_already_in_use(self):
        _write_trade_log(self.trade_log, [_long("XAU/USD (Gold)", 90), _long("US Oil (WTI Crude)", 80)])
        oanda = FakeOanda(open_trades=["EUR_USD"], pending=["USD_JPY"])   # 1 trade + 1 waiting order
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["WTICO_USD"])   # oil isn't USD-driven
        status, reason = self.statuses()["XAU_USD"]
        self.assertEqual(status, "BLOCKED")
        self.assertIn("USD-driven cap reached (2 of 2: EUR_USD, USD_JPY)", reason)

    def test_counts_orders_sent_in_the_same_run_best_score_first(self):
        _write_trade_log(self.trade_log, [
            _long("GBP/USD", 70), _long("XAU/USD (Gold)", 90), _long("US Oil (WTI Crude)", 60),
            _long("EUR/USD", 80), _long("USD/JPY", 50),
        ])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD", "EUR_USD", "WTICO_USD"])
        self.assertEqual(self.statuses()["GBP_USD"][0], "BLOCKED")
        self.assertEqual(self.statuses()["USD_JPY"][0], "BLOCKED")

    def test_instruments_not_on_the_list_do_not_count(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(open_trades=["JP225_USD", "NAS100_USD"])   # priced in USD, but not on the list
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_one_usd_driven_slot_left_is_used(self):
        _write_trade_log(self.trade_log, [_long("XAU/USD (Gold)", 90), _long("EUR/USD", 80)])
        oanda = FakeOanda(open_trades=["USD_JPY"])
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])


class ExposureCap(LimitTestCase):
    """Open + pending notional must stay <= 3x balance (100,000 CAD -> 300,000 CAD).
    Sizes at 500 CAD risk, USD rate 1.40:
      gold 4000/3980  -> 17.8 oz  x 4000 x 1.4 =  99,680 CAD (1.0x)
      oil  80/79      ->  357 bbl x   80 x 1.4 =  39,984 CAD (0.4x)
      EUR  1.10/1.099 -> 357,142  x 1.10 x 1.4 = 549,998 CAD (5.5x)  <- like today's tight FX stops
    """

    def test_order_too_big_on_its_own_is_blocked(self):
        _write_trade_log(self.trade_log, [_row("2026-10-06_09-30", "EUR/USD", "Watch Long Setup", 1.10, 1.099, 1.13)])
        oanda = FakeOanda()
        failures = self.run_bridge(oanda)
        self.assertEqual((oanda.sent, failures), ([], 0))
        status, reason = self.statuses()["EUR_USD"]
        self.assertEqual(status, "BLOCKED")
        self.assertIn("total exposure cap: this order is 5.5x balance", reason)
        self.assertIn("(limit 3.0x)", reason)

    def test_normal_order_passes(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda()
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])

    def test_open_positions_count(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(position_value=250000)                 # 2.5x already open + 1.0x = 3.5x
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])
        self.assertIn("open + waiting would be 3.5x", self.statuses()["XAU_USD"][1])

    def test_waiting_orders_count(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[("NAS100_USD", 10, 15000.0)])  # 10 x 15,000 x 1.4 = 210,000 (2.1x)
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])                         # 2.1x + 1.0x = 3.1x > 3.0x
        self.assertIn("open + waiting would be 3.1x", self.statuses()["XAU_USD"][1])

    def test_short_waiting_orders_count_by_size_not_sign(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        oanda = FakeOanda(pending=[("NAS100_USD", -10, 15000.0)])
        self.run_bridge(oanda)
        self.assertEqual(oanda.sent, [])

    def test_orders_earlier_in_the_run_count(self):
        _write_trade_log(self.trade_log, [_long("XAU/USD (Gold)", 90), _long("US Oil (WTI Crude)", 80)])
        oanda = FakeOanda(position_value=190000)                 # 1.9x + gold 1.0x = 2.9x OK; + oil 0.4x = 3.3x
        self.run_bridge(oanda)
        self.assertEqual(self.sent_instruments(oanda), ["XAU_USD"])
        self.assertEqual(self.statuses()["WTICO_USD"][0], "BLOCKED")

    def test_dry_run_respects_the_cap_too(self):
        _write_trade_log(self.trade_log, [_row("2026-10-06_09-30", "EUR/USD", "Watch Long Setup", 1.10, 1.099, 1.13)])
        self.run_bridge(FakeOanda(), dry_run=True)
        self.assertEqual(self.statuses()["EUR_USD"][0], "BLOCKED")

    def test_missing_setting_refuses_to_run(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        config = {k: v for k, v in PRACTICE.items() if k != "max_total_exposure_x_balance"}
        with self.assertRaises(RuntimeError):
            self.run_bridge(FakeOanda(), config=config)


class OrderExpiry(BridgeTestCase):
    def test_five_trading_days_skips_the_weekend(self):
        cases = {
            "2026-10-05": "2026-10-12",   # Monday    -> next Monday
            "2026-10-07": "2026-10-14",   # Wednesday -> next Wednesday
            "2026-10-09": "2026-10-16",   # Friday    -> next Friday
            "2026-10-10": "2026-10-16",   # Saturday  -> Friday (Mon-Fri = 5 trading days)
        }
        for signal, expected in cases.items():
            expiry = bridge.order_expiry_time(signal, 5)
            self.assertEqual(expiry.strftime("%Y-%m-%d %H:%M %Z"), f"{expected} 21:00 UTC", signal)

    def test_order_carries_the_expiry(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])        # signal on Tue 2026-10-06
        oanda = FakeOanda()
        self.run_bridge(oanda)
        order = oanda.sent[0]["order"]
        self.assertEqual((order["timeInForce"], order["gtdTime"]),
                         ("GTD", "2026-10-13T21:00:00.000000000Z"))

    def test_missing_setting_refuses_to_run(self):
        _write_trade_log(self.trade_log, [GOLD_LONG])
        config = {k: v for k, v in PRACTICE.items() if k != "order_expiry_trading_days"}
        with self.assertRaises(RuntimeError):
            self.run_bridge(FakeOanda(), config=config)


class DailySummary(BridgeTestCase):
    ACCOUNT = {"balance": 100053.81, "currency": "CAD", "unrealized_pl": -42.5}

    def summary(self, rows, not_setups=()):
        return "\n".join(bridge.daily_summary_lines(rows, "2026-10-07", self.ACCOUNT, 3, 5, list(not_setups)))

    def test_counts_sent_not_sent_filled_closed_and_pl(self):
        rows = [
            # placed today
            {"placed_at": "2026-10-07_12-05-33", "status": "PLACED", "oanda_instrument": "EUR_USD",
             "direction": "SELL", "order_state": "PENDING"},
            {"placed_at": "2026-10-07_12-05-33", "status": "BLOCKED", "oanda_instrument": "XAG_USD",
             "reason": "USD-driven cap reached (2 of 2: EUR_USD, GBP_USD)"},
            {"placed_at": "2026-10-07_12-05-33", "status": "SKIPPED", "oanda_instrument": "XAU_USD",
             "reason": "position too small: 0.0178 units to risk 0.50, OANDA minimum is 0.1"},
            # older orders the morning reconcile noticed today
            {"placed_at": "2026-10-05_09-30-00", "status": "PLACED", "oanda_instrument": "WTICO_USD",
             "direction": "BUY", "order_state": "FILLED", "trade_state": "CLOSED", "fill_price": "82.495",
             "entry_price": "82.52", "slippage": "-0.025", "slippage_r": "-0.0235",
             "fill_noticed": "2026-10-07_09-30-10", "end_noticed": "2026-10-07_09-30-10",
             "close_reason": "target", "realized_pl": "53.81", "realized_r": "0.108"},
            {"placed_at": "2026-10-01_09-30-00", "status": "PLACED", "oanda_instrument": "USD_JPY",
             "order_state": "EXPIRED", "end_noticed": "2026-10-07_09-30-10"},
            # noticed yesterday: must NOT show up today
            {"placed_at": "2026-10-02_09-30-00", "status": "PLACED", "oanda_instrument": "XAU_USD",
             "order_state": "FILLED", "trade_state": "CLOSED", "fill_noticed": "2026-10-06_09-30-00",
             "end_noticed": "2026-10-06_09-30-00", "close_reason": "stop", "realized_pl": "-500"},
        ]
        text = self.summary(rows, not_setups=[("GBP_USD", "no setup (Wait)"), ("USD_JPY", "no setup (Wait)")])
        self.assertIn("Orders sent today: 1 (EUR_USD SELL)", text)
        self.assertIn("Not sent: 4", text)
        self.assertIn("no setup (Wait): GBP_USD, USD_JPY", text)
        self.assertIn("blocked - USD-driven cap reached: XAG_USD", text)
        self.assertIn("skipped - position too small: XAU_USD", text)
        self.assertIn("Filled since last run: 1", text)
        self.assertIn("WTICO_USD BUY @ 82.495 (predicted 82.52, slippage -0.025 (-0.024R))", text)
        self.assertIn("Closed since last run: 1", text)
        self.assertIn("WTICO_USD by target: +53.81 CAD, +0.11R", text)
        self.assertIn("Expired / cancelled unfilled: 1 (USD_JPY)", text)
        self.assertIn("Closed P/L noticed today: +53.81 CAD", text)
        self.assertIn("Now: 1 bot order(s) waiting, 0 bot trade(s) open; 3 of 5 account slots in use.", text)
        self.assertIn("open P/L -42.50 CAD", text)

    def test_quiet_day(self):
        text = self.summary([])
        self.assertIn("Orders sent today: 0", text)
        self.assertIn("Closed P/L noticed today: +0.00 CAD", text)

    def test_run_reports_wait_assets_for_the_summary(self):
        _write_trade_log(self.trade_log, [GOLD_LONG,
                                          _row("2026-10-06_09-31", "EUR/USD", "Wait", "", "", "")])
        not_setups = []
        with contextlib.redirect_stdout(io.StringIO()):
            bridge.run_bridge("2026-10-06", PRACTICE, FakeOanda(), CREDS, False,
                              trade_log_path=self.trade_log, fills_log_path=self.fills_log,
                              not_setups=not_setups, now=datetime(2026, 10, 6, 9, 45))
        self.assertEqual(not_setups, [("EUR_USD", "no setup (Wait)")])


class LiveMoneyGuard(unittest.TestCase):
    def test_practice_uses_practice_endpoint(self):
        self.assertEqual(bridge.resolve_base_url({"environment": "practice"}),
                         "https://api-fxpractice.oanda.com")

    def test_live_without_second_flag_is_refused(self):
        with self.assertRaises(RuntimeError):
            bridge.resolve_base_url({"environment": "live"})
        with self.assertRaises(RuntimeError):
            bridge.resolve_base_url({"environment": "live", "allow_live_trading": "true"})  # string, not true

    def test_unknown_or_missing_environment_is_refused(self):
        for cfg in ({}, {"environment": "Practice"}, {"environment": "prod", "allow_live_trading": True}):
            with self.assertRaises(RuntimeError):
                bridge.resolve_base_url(cfg)

    def test_live_with_both_flags_warns_loudly(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            url = bridge.resolve_base_url({"environment": "live", "allow_live_trading": True})
        self.assertEqual(url, "https://api-fxtrade.oanda.com")
        self.assertIn("REAL MONEY", out.getvalue())


class Credentials(unittest.TestCase):
    def test_env_vars_only_no_config_file_fallback(self):
        saved = {k: os.environ.pop(k, None) for k in ("OANDA_API_KEY", "OANDA_ACCOUNT_ID")}
        try:
            with self.assertRaises(RuntimeError):
                bridge.load_credentials()
            os.environ["OANDA_API_KEY"], os.environ["OANDA_ACCOUNT_ID"] = "k", "a"
            self.assertEqual(bridge.load_credentials(), ("k", "a"))
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
