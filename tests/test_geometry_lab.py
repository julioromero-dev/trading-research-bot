"""
Tests for geometry_lab.py's bookkeeping: the chronological split, the stats,
the fixed pass rule and the day-clustered bootstrap. No network.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import random
import unittest

import geometry_lab as lab


def t(date, r, filled=True, notional_x=1.0):
    return {"date": date, "asset": "X", "filled": filled, "r": r if filled else None, "notional_x": notional_x}


class Split(unittest.TestCase):
    def test_tune_before_split_test_from_split(self):
        trades = [t("2025-10-01", 1), t("2025-10-02", 2), t("2026-01-01", 3)]
        self.assertEqual([x["r"] for x in lab.split(trades, "tune")], [1])
        self.assertEqual([x["r"] for x in lab.split(trades, "test")], [2, 3])


class Stats(unittest.TestCase):
    def test_numbers(self):
        s = lab.stats([t("2026-01-01", 2.0, notional_x=4.0), t("2026-01-01", -1.0), t("2026-01-02", None, filled=False)])
        self.assertEqual((s["setups"], s["filled"]), (3, 2))
        self.assertAlmostEqual(s["fill_rate"], 2 / 3)
        self.assertAlmostEqual(s["win_rate"], 0.5)
        self.assertAlmostEqual(s["avg_r"], 0.5)
        self.assertAlmostEqual(s["share_over_3x"], 0.5)


class PassRule(unittest.TestCase):
    base = {"fill_rate": 0.40}

    def test_needs_improvement_ci_above_zero_and_fill_rate(self):
        ok = {"improvement": 0.10, "improvement_ci": (0.02, 0.18), "fill_rate": 0.30}
        self.assertTrue(lab.passes(ok, self.base))
        self.assertFalse(lab.passes(dict(ok, improvement_ci=(-0.01, 0.2)), self.base))   # CI touches zero
        self.assertFalse(lab.passes(dict(ok, improvement=-0.05), self.base))
        self.assertFalse(lab.passes(dict(ok, fill_rate=0.19), self.base))               # fill collapsed (<50%)
        self.assertFalse(lab.passes(dict(ok, improvement_ci=(None, None)), self.base))


class Bootstrap(unittest.TestCase):
    def test_deterministic_and_sensible(self):
        trades = [t(f"2026-01-{d:02d}", r) for d in range(1, 29) for r in (1.0, -1.0, 0.5)]
        a = lab.boot_mean_ci(trades, random.Random(lab.SEED))
        b = lab.boot_mean_ci(trades, random.Random(lab.SEED))
        self.assertEqual(a, b)
        self.assertLessEqual(a[0], 1 / 6); self.assertGreaterEqual(a[1], 1 / 6)

    def test_clear_improvement_is_detected(self):
        days = [f"2026-02-{d:02d}" for d in range(1, 29)]
        base = [t(d, r) for d in days for r in (-1.0, -1.0, 1.0)]
        better = [t(d, r) for d in days for r in (1.0, 1.0, -1.0)]
        lo, hi = lab.boot_diff_ci(better, base, random.Random(lab.SEED))
        self.assertGreater(lo, 0)

    def test_empty_variant(self):
        self.assertEqual(lab.boot_diff_ci([], [t("2026-01-01", 1.0)], random.Random(1)), (None, None))


if __name__ == "__main__":
    unittest.main()
