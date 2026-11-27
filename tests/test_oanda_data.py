"""
Tests for fix plan G1 (2026-11-15): OANDA candles for the 6 traded markets.
No network: real OANDA responses saved in tests/data/ (EUR_USD and XAU_USD,
H1 and D, up to Friday 2026-11-13's close) are served by a fake session.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import gzip
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone

from pipeline import oanda_data as od
from pipeline import parity_backtester as pb
from pipeline.candles import NEW_YORK, OandaCandles, oanda_trading_day

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
FRIDAY_CLOSE = int(datetime(2026, 11, 13, 22, 0, tzinfo=timezone.utc).timestamp())


def sample(instrument, granularity):
    with gzip.open(os.path.join(DATA, f"oanda_{instrument}_{granularity}.json.gz"), "rt", encoding="utf-8") as f:
        return json.load(f)["candles"]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    """
    Serves the saved candles like OANDA: from/to window or the latest `count`.
    `fail_first` = HTTP codes to answer before behaving; `now` = the fake clock
    (candles starting after it don't exist; the last one before it is still forming).
    Every request's params are kept in `calls`.
    """

    def __init__(self, now=FRIDAY_CLOSE, fail_first=(), forming_last=False):
        self.headers, self.calls, self.now = {}, [], now
        self.fail_first = list(fail_first)
        self.forming_last = forming_last
        self.data = {(i, g): sample(i, g) for i in ("EUR_USD", "XAU_USD") for g in ("H1", "D")}
        with open(os.path.join(DATA, "oanda_instruments_financing.json"), encoding="utf-8") as f:
            self.instruments = json.load(f)

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if self.fail_first:
            code = self.fail_first.pop(0)
            return FakeResponse(code, {"errorMessage": f"fake {code}"})
        if url.endswith("/instruments"):
            return FakeResponse(200, self.instruments)
        parts = url.split("/")
        instrument, gran = parts[-2], params["granularity"]
        candles = [dict(c) for c in self.data.get((instrument, gran), []) if float(c["time"]) < self.now]
        if self.forming_last and candles:
            candles[-1]["complete"] = False
        if "from" in params:
            t0, t1 = float(params["from"]), float(params["to"])
            assert t1 <= self.now, "asked for candles past now"
            assert "count" not in params
            candles = [c for c in candles if t0 <= float(c["time"]) < t1]
        else:
            candles = candles[-int(params["count"]):]
        return FakeResponse(200, {"candles": candles})


def client(session=None, **kw):
    return od.OandaClient(api_key="test", account_id="test-account", session=session or FakeSession(),
                          sleep=lambda s: None, **kw)


class Parsing(unittest.TestCase):
    def test_candle_has_mid_bid_ask(self):
        c = od.parse_candle(sample("XAU_USD", "H1")[0])
        self.assertEqual(c["t"], 1790719200)
        self.assertLess(c["bc"], c["mc"])
        self.assertLess(c["mc"], c["ac"])                     # bid < mid < ask
        self.assertAlmostEqual(c["mc"], (c["bc"] + c["ac"]) / 2, places=2)

    def test_trading_day_rolls_at_5pm_new_york(self):
        sunday_5pm = int(datetime(2026, 11, 8, 17, 0, tzinfo=NEW_YORK).timestamp())
        self.assertEqual(oanda_trading_day(sunday_5pm), date(2026, 11, 9))          # Monday's day
        self.assertEqual(oanda_trading_day(sunday_5pm + 1800), date(2026, 11, 9))
        self.assertEqual(oanda_trading_day(sunday_5pm - 1), date(2026, 11, 8))
        noon = int(datetime(2026, 11, 10, 12, 0, tzinfo=NEW_YORK).timestamp())
        self.assertEqual(oanda_trading_day(noon), date(2026, 11, 10))

    def test_daily_candles_are_keyed_by_the_day_they_end(self):
        rows = [od.parse_candle(c) for c in sample("EUR_USD", "D")]
        daily = od.daily_from_rows(rows)
        self.assertEqual(daily.dates[-1], date(2026, 11, 13))                       # Friday
        self.assertTrue(all(d.weekday() < 5 for d in daily.dates))                  # no weekend days


class ClientRules(unittest.TestCase):
    def test_from_to_window_never_reaches_past_now(self):
        s = FakeSession()
        client(s).candles("XAU_USD", "H1", start_ts=FRIDAY_CLOSE - 10 * 86400, now_ts=FRIDAY_CLOSE)
        _, params = s.calls[-1]
        self.assertEqual(int(params["to"]), FRIDAY_CLOSE)
        self.assertNotIn("count", params)
        self.assertEqual(params["price"], "MBA")

    def test_requests_are_spaced(self):
        waits = []
        c = od.OandaClient(api_key="k", session=FakeSession(), sleep=waits.append, min_gap=0.5)
        c.candles("EUR_USD", "H1", count=2)
        c.candles("EUR_USD", "H1", count=2)
        self.assertTrue(waits and waits[-1] > 0.4)

    def test_rate_limit_server_errors_and_temporary_401s_are_retried(self):
        s = FakeSession(fail_first=[429, 503, 401])
        self.assertEqual(len(client(s).candles("EUR_USD", "H1", count=3)), 3)
        self.assertEqual(len(s.calls), 4)

    def test_waits_grow_between_retries(self):
        waits = []
        c = od.OandaClient(api_key="k", session=FakeSession(fail_first=[401, 401, 401]), sleep=waits.append)
        c.candles("EUR_USD", "H1", count=3)
        backoffs = [w for w in waits if w >= 5]
        self.assertEqual(backoffs, [5, 10, 20])

    def test_a_persistent_401_finally_fails(self):
        s = FakeSession(fail_first=[401] * od.RETRIES)
        with self.assertRaises(RuntimeError):
            client(s).candles("EUR_USD", "H1", count=3)
        self.assertEqual(len(s.calls), od.RETRIES)

    def test_a_real_refusal_is_not_retried(self):
        s = FakeSession(fail_first=[400])
        with self.assertRaises(RuntimeError):
            client(s).candles("EUR_USD", "H1", count=3)
        self.assertEqual(len(s.calls), 1)

    def test_no_api_key_is_a_clear_error(self):
        saved = os.environ.pop("OANDA_API_KEY", None)
        try:
            with self.assertRaises(RuntimeError):
                od.OandaClient(session=FakeSession())
        finally:
            if saved is not None:
                os.environ["OANDA_API_KEY"] = saved


class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_download_then_only_newer_candles(self):
        early = FakeSession(now=FRIDAY_CLOSE - 5 * 86400)
        start = FRIDAY_CLOSE - 40 * 86400
        rows = od.update_cache(client(early), "EUR_USD", "H1", start_ts=start, cache_dir=self.dir,
                               now_ts=early.now)
        self.assertTrue(rows and rows[-1]["t"] < FRIDAY_CLOSE - 5 * 86400)
        late = FakeSession(now=FRIDAY_CLOSE)
        rows2 = od.update_cache(client(late), "EUR_USD", "H1", cache_dir=self.dir, now_ts=late.now)
        self.assertEqual(rows2[:len(rows)], rows)                       # kept, not re-downloaded
        self.assertGreater(len(rows2), len(rows))
        first_from = int(late.calls[0][1]["from"])
        self.assertEqual(first_from, rows[-1]["t"] + 1)                 # asks only for what's new
        self.assertEqual(len({r["t"] for r in rows2}), len(rows2))      # no duplicates

    def test_a_candle_still_forming_is_not_cached(self):
        s = FakeSession(forming_last=True)
        rows = od.update_cache(client(s), "EUR_USD", "H1", start_ts=FRIDAY_CLOSE - 10 * 86400,
                               cache_dir=self.dir, now_ts=s.now)
        last_sample = int(float(sample("EUR_USD", "H1")[-1]["time"]))
        self.assertLess(rows[-1]["t"], last_sample)

    def test_cache_round_trip(self):
        od.update_cache(client(), "XAU_USD", "D", start_ts=FRIDAY_CLOSE - 150 * 86400, cache_dir=self.dir,
                        now_ts=FRIDAY_CLOSE)
        self.assertTrue(os.path.isfile(od.cache_path("XAU_USD", "D", self.dir)))
        again = od.load_cache("XAU_USD", "D", self.dir)
        self.assertEqual(again[-1]["t"], int(float(sample("XAU_USD", "D")[-1]["time"])))
        self.assertIsInstance(again[0]["bc"], float)

    def test_backfill_fills_in_older_history(self):
        s = FakeSession()
        recent = FRIDAY_CLOSE - 10 * 86400
        od.update_cache(client(s), "EUR_USD", "H1", start_ts=recent, cache_dir=self.dir, now_ts=s.now)
        full = od.update_cache(client(s), "EUR_USD", "H1", start_ts=FRIDAY_CLOSE - 44 * 86400,
                               cache_dir=self.dir, backfill=True, now_ts=s.now)
        self.assertLess(full[0]["t"], recent - 30 * 86400)
        self.assertEqual([r["t"] for r in full], sorted({r["t"] for r in full}))

    def test_financing_rates_are_parsed_and_cached(self):
        rates = od.financing_rates(client(), cache_dir=self.dir, today=date(2026, 11, 15))
        self.assertEqual(rates["XAU_USD"]["long"], -0.0548)
        self.assertEqual(rates["XAU_USD"]["days"][2], 3)               # Wednesday counts 3
        self.assertEqual(rates["WTICO_USD"]["days"][5], 1)             # oil: Saturday too
        # cached: a second call within a week makes no request
        s = FakeSession()
        self.assertEqual(od.financing_rates(client(s), cache_dir=self.dir, today=date(2026, 11, 18)), rates)
        self.assertEqual(s.calls, [])


class LiveEqualsLab(unittest.TestCase):
    """Live OANDA decisions use the lab's own market_inputs(): same candles in, same numbers out."""

    @classmethod
    def setUpClass(cls):
        rows = [od.parse_candle(c) for c in sample("XAU_USD", "H1")]
        cls.rows = rows
        cls.hourly = od.hourly_from_rows(rows)
        cls.daily = od.daily_from_rows([od.parse_candle(c) for c in sample("XAU_USD", "D")])

    def test_live_with_the_running_candle_at_its_open_equals_the_lab(self):
        day = date(2026, 11, 12)                                         # Thursday
        T = pb.decision_epoch(day)                                       # 12:00 New York
        lab = pb.market_inputs(self.hourly, self.daily, T, day)
        k = next(i for i, r in enumerate(self.rows) if r["t"] == T)
        before = od.hourly_from_rows(self.rows[:k])                      # live: cache = completed candles only
        o = self.rows[k]["mo"]
        live = pb.market_inputs(before, self.daily, T, day, partial={"high": o, "low": o, "close": o})
        self.assertIsNotNone(lab)
        self.assertEqual(live, lab)

    def test_live_price_is_the_running_candle_now(self):
        day = date(2026, 11, 12)
        T = pb.decision_epoch(day) + 37 * 60                             # 12:37
        k = next(i for i, r in enumerate(self.rows) if r["t"] == pb.decision_epoch(day))
        before = od.hourly_from_rows(self.rows[:k])
        partial = {"high": 4210.0, "low": 4190.0, "close": 4201.234}
        live = pb.market_inputs(before, self.daily, T, day, partial=partial)
        self.assertEqual(live["price"], 4201.23)
        self.assertEqual(len(live["candles"]), 50)
        self.assertIn(live["trend"], ("Up", "Down", "Neutral"))
        self.assertLess(live["support"], 4201.234)
        self.assertGreater(live["resistance"], 4201.234)

    def test_market_closed_returns_none(self):
        saturday_noon = int(datetime(2026, 11, 14, 12, 0, tzinfo=NEW_YORK).timestamp())
        self.assertIsNone(pb.market_inputs(self.hourly, self.daily, saturday_noon, date(2026, 11, 14)))

    def test_live_inputs_end_to_end_with_the_fake_api(self):
        with tempfile.TemporaryDirectory() as d:
            T = pb.decision_epoch(date(2026, 11, 13)) + 600                # Friday 12:10, candle forming
            s = FakeSession(now=T, forming_last=True)
            asset = {"display_name": "XAU/USD (Gold)"}
            m = od.live_inputs(asset, client=client(s), now_ts=T, cache_dir=d)
            self.assertIsNotNone(m)
            forming = [c for c in sample("XAU_USD", "H1") if float(c["time"]) < T][-1]
            self.assertEqual(m["price_raw"], float(forming["mid"]["c"]))
            for url, params in s.calls:
                self.assertIn("/v3/", url)                                # read-only GETs only

    def test_oanda_candles_know_their_sides(self):
        h = self.hourly
        self.assertIsInstance(h, OandaCandles)
        p = h.path_sides(h.start[0], h.start[3])
        self.assertEqual(len(p), 3)
        self.assertLess(p[0]["bid"]["low"], p[0]["ask"]["low"])


class HistoryTools(unittest.TestCase):
    def test_survey_finds_where_daily_history_starts(self):
        import oanda_history
        first, ts = oanda_history.earliest_daily(client(), "XAU_USD", now_ts=FRIDAY_CLOSE)
        expected = int(float(sample("XAU_USD", "D")[0]["time"]))
        self.assertEqual(ts, expected)
        self.assertEqual(first, oanda_trading_day(expected).isoformat())

    def test_survey_handles_instruments_with_no_data(self):
        import oanda_history
        self.assertEqual(oanda_history.earliest_daily(client(), "NOPE_USD", now_ts=FRIDAY_CLOSE), (None, None))

    def test_lab_report_compares_old_files_on_gross_r(self):
        import lab_report
        rows = [{"trade_r": "-0.1", "trade_r_gross": "0.05"}, {"trade_r": "0.3", "trade_r_gross": ""}]
        self.assertEqual([r["trade_r"] for r in lab_report.gross_view(rows)], ["0.05", "0.3"])


class OneMarketList(unittest.TestCase):
    def test_bridge_and_data_use_the_same_six_markets(self):
        import oanda_bridge
        self.assertIs(oanda_bridge.ASSET_TO_OANDA, od.OANDA_INSTRUMENTS)
        self.assertEqual(sorted(od.OANDA_INSTRUMENTS.values()),
                         ["EUR_USD", "GBP_USD", "USD_JPY", "WTICO_USD", "XAG_USD", "XAU_USD"])
        self.assertEqual(set(od.HISTORY_START), set(od.OANDA_INSTRUMENTS.values()))

    def test_research_assets_stay_on_yahoo(self):
        from pipeline.Assets import ASSETS
        yahoo = [a["display_name"] for a in ASSETS.values() if not od.is_oanda_asset(a["display_name"])]
        self.assertEqual(len(yahoo), 11)


if __name__ == "__main__":
    unittest.main()
