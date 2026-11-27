"""
Tests that driver headlines already in the news list are scored once (audit fix A2).
Uses today's real USD/JPY headlines from reports/txt/2026-10-07_12-02_ALL.txt.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import unittest

from pipeline.bias_engine import generate_bias
from pipeline.scraper import merge_headlines

NEWS = [
    "Dollar set for first 3-week win streak since January, euro rebounds and yen gains",
    "Japan PM Sanae Takaichi backs growth policy to support yen",
    "Wells Fargo revises dollar, yen, euro estimates amid rate hike outlook",
    "Dollar rises as traders weigh Fed path",
]
DRIVERS = NEWS[:3]  # get_economic_events() returns the same first Yahoo headlines


class MergeHeadlines(unittest.TestCase):
    def test_duplicates_are_dropped_and_order_kept(self):
        self.assertEqual(merge_headlines(NEWS, DRIVERS), NEWS)

    def test_new_driver_headlines_are_kept(self):
        extra = "Strong dollar lifts USD/JPY"
        self.assertEqual(merge_headlines(NEWS, DRIVERS + [extra]), NEWS + [extra])

    def test_empty_inputs(self):
        self.assertEqual(merge_headlines([], []), [])
        self.assertEqual(merge_headlines([], ["a"]), ["a"])


class ScoredOnce(unittest.TestCase):
    def score(self, items):
        r = generate_bias(" ".join(items).lower(), trend="Neutral", signal_mode="forex_usd_base",
                          news_items=items)
        return r["bullish_score"]

    def test_rate_hike_headline_counts_once(self):
        doubled = self.score(NEWS + DRIVERS)                   # old behaviour
        once = self.score(merge_headlines(NEWS, DRIVERS))      # new behaviour
        # "rate hike" appears in one real headline: counted 2x before, 1x now
        self.assertGreater(doubled, once)
        self.assertEqual(self.score(NEWS), once)


if __name__ == "__main__":
    unittest.main()
