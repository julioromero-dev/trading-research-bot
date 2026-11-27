"""
Tests for fix plan F1 (2026-11-15): zone_threshold and the signal weights are
frozen, the zone rule is no longer inverted, and train.py changes nothing.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from pipeline import bias_engine
from pipeline import self_trainer as st

PRECIOUS = "XAU/USD (Gold)"

ZONE_WINS = ([{"asset": PRECIOUS, "entry_result_1d": "Target Hit", "entry_type": "zone"} for _ in range(5)] +
             [{"asset": PRECIOUS, "entry_result_1d": "Stopped Out", "entry_type": "limit",
               "decision_status": "Watch Long Setup", "price_change_1d": "-1"} for _ in range(5)])
LIMIT_WINS = ([{"asset": PRECIOUS, "entry_result_1d": "Stopped Out", "entry_type": "zone",
                "decision_status": "Watch Long Setup", "price_change_1d": "-1"} for _ in range(5)] +
              [{"asset": PRECIOUS, "entry_result_1d": "Target Hit", "entry_type": "limit"} for _ in range(5)])

# A drifted file like the one on 2026-11-15 (precious zone 0.5, oil 4.0, odd weights).
DRIFTED = {
    "signal_weights": {mode: {s: 1.7 for s in st.ALL_SIGNALS} for mode in st.ALL_MODES},
    "entry_params": {mode: {"zone_threshold": 4.0, "stop_multiplier": 2.3} for mode in st.ALL_MODES},
    "last_trained": "2026-11-15 06:20",
}


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def quiet(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        result = fn(*args, **kwargs)
    return result, out.getvalue()


class FlagsAreOff(unittest.TestCase):
    def test_flags(self):
        self.assertFalse(st.LEARN_ZONE_THRESHOLD)
        self.assertFalse(st.LEARN_SIGNAL_WEIGHTS)
        self.assertFalse(st.LEARN_STOP_MULTIPLIER)
        self.assertFalse(st.learning_is_on())

    def test_frozen_zone_values_are_the_oct_7_backtest_values(self):
        self.assertEqual(st.FROZEN_ZONE_THRESHOLD, {
            "precious": 2.0, "oil": 2.0, "crypto": 0.5, "stock": 2.0, "etf": 2.0,
            "forex_usd_quote": 2.0, "forex_usd_base": 2.0,
        })
        self.assertEqual(set(st.FROZEN_ZONE_THRESHOLD), set(st.ALL_MODES))


class ZoneRule(unittest.TestCase):
    def test_zones_better_widens_when_on(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        quiet(st.learn_entry_params, ZONE_WINS, params, learn_zone=True)
        self.assertEqual(params["precious"]["zone_threshold"], 2.2)

    def test_limits_better_narrows_when_on(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        quiet(st.learn_entry_params, LIMIT_WINS, params, learn_zone=True)
        self.assertEqual(params["precious"]["zone_threshold"], 1.8)

    def test_frozen_by_default_and_reports_what_it_would_do(self):
        params = {"precious": {"zone_threshold": 0.5, "stop_multiplier": 1.5}}   # drifted value
        _, out = quiet(st.learn_entry_params, ZONE_WINS, params)
        self.assertEqual(params["precious"]["zone_threshold"], 2.0)               # back to frozen
        self.assertIn("FROZEN, would have moved to 2.2", out)

    def test_a_month_of_runs_never_drifts(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        for _ in range(30):
            quiet(st.learn_entry_params, ZONE_WINS, params)
        self.assertEqual(params["precious"]["zone_threshold"], 2.0)


class LiveWeightsAreFixed(unittest.TestCase):
    def test_apply_frozen_settings_overrides_a_drifted_file(self):
        live = st.apply_frozen_settings(DRIFTED)
        for mode in st.ALL_MODES:
            self.assertEqual(live["entry_params"][mode]["zone_threshold"], st.FROZEN_ZONE_THRESHOLD[mode])
            self.assertEqual(live["entry_params"][mode]["stop_multiplier"], st.STOP_DEFAULT)
            for signal, w in live["signal_weights"][mode].items():
                self.assertEqual(w, 0.5 if signal in ("rsi_low", "rsi_high") else 1.0, signal)
        # the input is not modified
        self.assertEqual(DRIFTED["entry_params"]["oil"]["zone_threshold"], 4.0)

    def test_load_live_weights_reads_but_never_writes(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bias_weights.json")
            with open(path, "w") as f:
                json.dump({"signal_weights": {"precious": {"rate cut": 1.9}}, "last_trained": "x"}, f)
            before = read_bytes(path)
            with mock.patch.object(st, "WEIGHTS_PATH", path):
                live = st.load_live_weights()
            self.assertEqual(read_bytes(path), before)       # missing modes NOT written back
        self.assertEqual(live["signal_weights"]["precious"]["rate cut"], 1.0)
        self.assertEqual(live["signal_weights"]["precious"]["rsi_low"], 0.5)
        self.assertEqual(live["entry_params"]["crypto"]["zone_threshold"], 0.5)

    def test_bias_engine_uses_the_designed_base_weights(self):
        # frozen = no learning, same design: the half-strength RSI zones stay 0.5 (fix plan G0)
        self.assertEqual(st.SIGNAL_DEFAULTS, {"rsi_low": 0.5, "rsi_high": 0.5})
        for mode in st.ALL_MODES:
            weights = bias_engine._load_weights(mode)
            for signal in st.ALL_SIGNALS:
                expected = 0.5 if signal in ("rsi_low", "rsi_high") else 1.0
                self.assertEqual(weights[signal], expected, f"{mode} {signal}")

    def test_frozen_weights_equal_a_fresh_untrained_install(self):
        # the designed starting point, before any learning ever ran
        for mode, untrained in st._initial_weights().items():
            self.assertEqual(st.fixed_signal_weights(), untrained, mode)

    def test_rsi_low_scores_half_a_point(self):
        r = bias_engine.generate_bias("", "Neutral", 0, 0, rsi=35, macd_signal=None, signal_mode="precious")
        self.assertEqual((r["bullish_score"], r["bearish_score"]), (0.5, 0))


class TrainPyChangesNothing(unittest.TestCase):
    def test_run_training_leaves_the_file_alone(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bias_weights.json")
            with open(path, "w") as f:
                json.dump(DRIFTED, f)
            before = read_bytes(path)
            mtime = os.path.getmtime(path)
            with mock.patch.object(st, "WEIGHTS_PATH", path), \
                 mock.patch.object(st, "load_trade_log", side_effect=AssertionError("should not load")):
                _, out = quiet(st.run_training)
            self.assertEqual(read_bytes(path), before)
            self.assertEqual(os.path.getmtime(path), mtime)
        self.assertIn("FROZEN", out)
        self.assertIn("NOT changed", out)


if __name__ == "__main__":
    unittest.main()
