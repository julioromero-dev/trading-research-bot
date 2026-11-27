"""
Tests that the stop-multiplier learner is frozen (audit fix A1) while the
zone-threshold learner and the reporting still run.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import contextlib
import io
import unittest

from pipeline import self_trainer as st

PRECIOUS = "XAU/USD (Gold)"


def _stopped_long(price_change_1d):
    return {"asset": PRECIOUS, "entry_result_1d": "Stopped Out", "entry_type": "limit",
            "decision_status": "Watch Long Setup", "price_change_1d": str(price_change_1d)}


# 10 stopped-out longs where price then FELL -> 0% "too tight" -> the old rule tightens
NEVER_TIGHT = [_stopped_long(-5.0) for _ in range(10)]
# 10 stopped-out longs where price then ROSE -> 100% "too tight" -> the old rule widens
ALWAYS_TIGHT = [_stopped_long(+5.0) for _ in range(10)]


def run(rows, params, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        st.learn_entry_params(rows, params, **kwargs)
    return out.getvalue()


class StopLearnerFrozen(unittest.TestCase):
    def test_flag_is_off(self):
        self.assertFalse(st.LEARN_STOP_MULTIPLIER)

    def test_frozen_by_default_even_when_the_rule_says_tighten(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        out = run(NEVER_TIGHT, params)
        self.assertEqual(params["precious"]["stop_multiplier"], 1.5)
        self.assertIn("FROZEN, would have moved to 1.4", out)

    def test_frozen_by_default_even_when_the_rule_says_widen(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        run(ALWAYS_TIGHT, params)
        self.assertEqual(params["precious"]["stop_multiplier"], 1.5)

    def test_many_daily_runs_never_drift(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        for _ in range(30):                                     # a month of daily train.py runs
            run(NEVER_TIGHT, params)
        self.assertEqual(params["precious"]["stop_multiplier"], 1.5)

    def test_old_behaviour_still_available_when_switched_on(self):
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        run(NEVER_TIGHT, params, learn_stops=True)
        self.assertEqual(params["precious"]["stop_multiplier"], 1.4)

    def test_zone_threshold_learning_when_switched_on(self):
        # zones win 5/5, limits 0/5 -> zones better -> raise zone_threshold one step
        # (more zone entries; the rule was inverted before 2026-11-15). Zone learning
        # itself is frozen by default now - see tests/test_learners_frozen.py.
        rows = ([{"asset": PRECIOUS, "entry_result_1d": "Target Hit", "entry_type": "zone"} for _ in range(5)] +
                [{"asset": PRECIOUS, "entry_result_1d": "Stopped Out", "entry_type": "limit",
                  "decision_status": "Watch Long Setup", "price_change_1d": "-1"} for _ in range(5)])
        params = {"precious": {"zone_threshold": 2.0, "stop_multiplier": 1.5}}
        run(rows, params, learn_zone=True)
        self.assertEqual(params["precious"]["zone_threshold"], 2.2)
        self.assertEqual(params["precious"]["stop_multiplier"], 1.5)


if __name__ == "__main__":
    unittest.main()
