"""
Tests for the Phase C trade-geometry switches (strategy_config.json).

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import json
import os
import random
import tempfile
import unittest
from unittest import mock

from pipeline import parity_backtester as pb
from pipeline import scraper
from pipeline.entry_exit_engine import generate_entry_exit
from pipeline.strategy_config import OFF, load_geometry, needs_daily_atr

FX = {"market_type": "Forex", "flat_threshold": 0.001}


def ee(bias, trend, price, support, resistance, atr=0.001, daily_atr=0.008, **geometry):
    g = dict(OFF); g.update(geometry)
    return generate_entry_exit(bias, "Medium", trend, price, support, resistance, FX,
                               atr=atr, entry_params={"zone_threshold": 2.0, "stop_multiplier": 1.5},
                               geometry=g, daily_atr=daily_atr)


class AllOffIsTheOriginalGeometry(unittest.TestCase):
    def test_random_inputs_identical_with_switches_off(self):
        rng = random.Random(3)
        for _ in range(2000):
            price = rng.uniform(0.5, 5000)
            sup, res = price * (1 - rng.uniform(0.001, 0.08)), price * (1 + rng.uniform(0.001, 0.08))
            args = (rng.choice(["Bullish", "Bearish", "Neutral"]), "Medium", rng.choice(["Up", "Down", "Neutral"]),
                    price, sup, res, FX)
            kw = dict(atr=price * rng.uniform(0.0005, 0.01), entry_params={"zone_threshold": 2.0, "stop_multiplier": 1.5})
            self.assertEqual(generate_entry_exit(*args, **kw),
                             generate_entry_exit(*args, **kw, geometry=dict(OFF), daily_atr=price * 0.01))


class C1NoBackwards(unittest.TestCase):
    # EUR-like: support 1.1162, price 1.1192, resistance 1.1712, daily ATR 0.008
    def test_short_far_below_resistance_is_refused(self):
        out = ee("Bearish", "Down", 1.1192, 1.1162, 1.1712, no_backwards_max_daily_atr=1.0)  # 6.5 daily ATRs away
        self.assertIsNone(out["direction"])
        self.assertIn("6.5 daily ATRs from resistance", out["note"])

    def test_short_near_resistance_is_allowed(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, no_backwards_max_daily_atr=1.0)  # 0.78 daily ATR
        self.assertEqual(out["direction"], "Short")

    def test_long_measured_from_support(self):
        self.assertEqual(ee("Bullish", "Up", 1.1200, 1.1162, 1.1712, no_backwards_max_daily_atr=0.5)["direction"], "Long")
        self.assertIsNone(ee("Bullish", "Up", 1.1300, 1.1162, 1.1712, no_backwards_max_daily_atr=0.5)["direction"])

    def test_without_daily_atr_no_trade(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, daily_atr=None, no_backwards_max_daily_atr=1.0)
        self.assertIsNone(out["direction"])
        self.assertIn("daily ATR unavailable", out["note"])


class C2DailyAtrStop(unittest.TestCase):
    def test_stop_is_level_plus_m_daily_atr(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, stop_daily_atr_mult=0.5)
        self.assertAlmostEqual(out["stop_loss"], 1.1712 + 0.5 * 0.008, places=6)
        self.assertIn("daily ATR×0.5", out["stop_method"])
        out = ee("Bullish", "Up", 1.1200, 1.1162, 1.1712, stop_daily_atr_mult=1.0)
        self.assertAlmostEqual(out["stop_loss"], 1.1162 - 1.0 * 0.008, places=6)

    def test_wider_stop_lowers_reward_risk(self):
        hourly = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712)
        daily = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, stop_daily_atr_mult=1.0)
        self.assertLess(daily["risk_reward"], hourly["risk_reward"])
        self.assertEqual(daily["entry_price"], hourly["entry_price"])        # entry unchanged
        self.assertEqual(daily["take_profit"], hourly["take_profit"])        # target unchanged

    def test_without_daily_atr_no_trade(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, daily_atr=None, stop_daily_atr_mult=1.0)
        self.assertIsNone(out["direction"])
        self.assertIn("daily ATR unavailable", out["note"])


class C3RewardRiskCap(unittest.TestCase):
    def test_target_pulled_in_to_k_times_risk(self):
        before = ee("Bearish", "Down", 1.1192, 1.1162, 1.1712)               # today's EUR shape, R:R ~ 22
        self.assertGreater(before["risk_reward"], 3)
        out = ee("Bearish", "Down", 1.1192, 1.1162, 1.1712, max_reward_risk=3)
        risk = abs(out["entry_price"] - out["stop_loss"])
        self.assertAlmostEqual(out["take_profit"], out["entry_price"] - 3 * risk, places=6)
        self.assertEqual(out["risk_reward"], 3.0)
        self.assertEqual((out["entry_price"], out["stop_loss"]), (before["entry_price"], before["stop_loss"]))
        self.assertIn("reward:risk cap", out["note"])

    def test_long_target_moves_up_from_entry(self):
        out = ee("Bullish", "Up", 1.1200, 1.1162, 1.1712, max_reward_risk=2)
        self.assertGreater(out["take_profit"], out["entry_price"])
        self.assertEqual(out["risk_reward"], 2.0)

    def test_below_the_cap_is_untouched(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, stop_daily_atr_mult=1.0, max_reward_risk=50)
        self.assertEqual(out["take_profit"], ee("Bearish", "Down", 1.1650, 1.1162, 1.1712,
                                                stop_daily_atr_mult=1.0)["take_profit"])

    def test_all_three_together(self):
        out = ee("Bearish", "Down", 1.1650, 1.1162, 1.1712, no_backwards_max_daily_atr=1.0,
                 stop_daily_atr_mult=0.5, max_reward_risk=2)
        self.assertEqual(out["direction"], "Short")
        self.assertAlmostEqual(out["stop_loss"], 1.1712 + 0.004, places=6)
        self.assertLessEqual(out["risk_reward"], 2.0)


class LiveSettings(unittest.TestCase):
    """What the committed strategy_config.json does (Phase C winner: C3, K = 2)."""

    def test_live_config_is_the_phase_c_winner(self):
        g = load_geometry()
        self.assertEqual(g, {"no_backwards_max_daily_atr": None, "stop_daily_atr_mult": None, "max_reward_risk": 2})
        self.assertFalse(needs_daily_atr(g))        # C3 needs no extra data fetch

    def test_todays_eur_setup_under_live_settings(self):
        # 2026-10-07 EUR/USD: price 1.1192, support 1.1162, resistance 1.1712, 1h ATR 0.00124 -> R:R was ~22
        out = generate_entry_exit("Bearish", "Low", "Down", 1.1192, 1.1162, 1.1712, FX, atr=0.00124,
                                  entry_params={"zone_threshold": 2.0, "stop_multiplier": 1.5},
                                  geometry=load_geometry(), daily_atr=None)
        self.assertEqual(out["risk_reward"], 2.0)
        risk = out["stop_loss"] - out["entry_price"]
        self.assertAlmostEqual(out["take_profit"], out["entry_price"] - 2 * risk, places=6)


class Config(unittest.TestCase):
    def write(self, data):
        d = tempfile.mkdtemp(); p = os.path.join(d, "strategy_config.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return p

    def test_defaults_off(self):
        self.assertEqual(load_geometry(os.path.join(tempfile.mkdtemp(), "missing.json")), OFF)
        self.assertFalse(needs_daily_atr(OFF))

    def test_repo_config_is_valid(self):
        load_geometry()   # the committed strategy_config.json must load

    def test_values_and_validation(self):
        g = load_geometry(self.write({"no_backwards_max_daily_atr": 1.0}))
        self.assertEqual(g["no_backwards_max_daily_atr"], 1.0)
        self.assertTrue(needs_daily_atr(g))
        for bad in (0, -1, "1.0", True and "yes"):
            with self.assertRaises(ValueError):
                load_geometry(self.write({"max_reward_risk": bad}))


class DailyAtrParity(unittest.TestCase):
    def test_live_daily_atr_matches_backtest(self):
        rng = random.Random(5)
        closes = [100.0]
        for _ in range(62):
            closes.append(closes[-1] * (1 + rng.uniform(-0.02, 0.02)))
        highs = [c * 1.01 for c in closes]; lows = [c * 0.99 for c in closes]
        payload = {"chart": {"result": [{"indicators": {"quote": [{"high": highs, "low": lows, "close": closes}]}}]}}
        resp = mock.Mock(status_code=200, json=lambda: payload)
        with mock.patch.object(scraper.requests, "get", return_value=resp):
            live = scraper.get_daily_atr("X")
        self.assertIsNotNone(live)
        self.assertEqual(pb.atr_like_live(highs, lows, closes), live)


if __name__ == "__main__":
    unittest.main()
