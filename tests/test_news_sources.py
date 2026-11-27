"""
Tests for audit fix A3: Reddit removed as a news source; a clear log line
whenever Yahoo or Google News returns nothing. No network.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import contextlib
import io
import unittest
from unittest import mock

from pipeline import scraper
from pipeline.Assets import ASSETS

ASSET = {"display_name": "XAU/USD (Gold)", "asset_keywords": ["gold"], "market_type": "Commodity",
         "news_symbols": ["GC=F"], "google_queries": ["gold price today"], "yahoo_symbol": "GC=F"}


class Resp:
    def __init__(self, status=200, titles=()):
        self.status_code = status
        self.headers = {}
        items = "".join(f"<item><title>{t}</title></item>" for t in titles)
        self.content = f"<rss><channel>{items}</channel></rss>".encode()


GOOD_YAHOO = ("finance.yahoo.com", Resp(titles=["Gold rises on safe haven demand"]))
GOOD_GOOGLE = ("news.google.com", Resp(titles=["Gold price today: steady"]))


def run_news(rules, asset=ASSET):
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        for part, resp in rules:
            if part in url:
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise AssertionError(f"unexpected URL {url}")

    with mock.patch.object(scraper.requests, "get", side_effect=fake_get), \
            contextlib.redirect_stdout(io.StringIO()) as out:
        headlines = scraper.get_all_news(asset)
    return headlines, out.getvalue(), calls


class RedditRemoved(unittest.TestCase):
    def test_reddit_is_never_requested(self):
        _, _, calls = run_news([GOOD_YAHOO, GOOD_GOOGLE])   # any reddit URL would raise
        self.assertFalse(any("reddit" in c for c in calls))

    def test_reddit_code_and_config_are_gone(self):
        self.assertFalse(hasattr(scraper, "get_reddit_news"))
        self.assertFalse(any("reddit_subs" in a for a in ASSETS.values()))

    def test_both_remaining_sources_are_used(self):
        headlines, out, _ = run_news([GOOD_YAHOO, GOOD_GOOGLE])
        self.assertEqual(headlines, ["Gold rises on safe haven demand", "Gold price today: steady"])
        self.assertNotIn("WARNING", out)


class EmptySourceLogging(unittest.TestCase):
    def test_http_error_is_named(self):
        _, out, _ = run_news([GOOD_YAHOO, ("news.google.com", Resp(429))])
        self.assertIn("WARNING: Google News returned 0 headlines for XAU/USD (Gold) (HTTP 429)", out)

    def test_connection_error_is_named(self):
        _, out, _ = run_news([("finance.yahoo.com", scraper.requests.ConnectionError("down")), GOOD_GOOGLE])
        self.assertIn("WARNING: Yahoo returned 0 headlines for XAU/USD (Gold) (ConnectionError)", out)

    def test_fetched_but_nothing_relevant(self):
        _, out, _ = run_news([GOOD_YAHOO, ("news.google.com", Resp(titles=["Celebrity gossip", "Sports", "Weather"]))])
        self.assertIn("WARNING: Google News returned 0 headlines for XAU/USD (Gold) (3 fetched, none relevant)", out)

    def test_empty_feed(self):
        _, out, _ = run_news([("finance.yahoo.com", Resp(titles=[])), GOOD_GOOGLE])
        self.assertIn("WARNING: Yahoo returned 0 headlines for XAU/USD (Gold) (feed had no items)", out)

    def test_both_empty_logs_both_and_falls_back(self):
        headlines, out, _ = run_news([("finance.yahoo.com", Resp(500)), ("news.google.com", Resp(500))])
        self.assertEqual(out.count("WARNING"), 2)
        self.assertEqual(headlines, ["No news found for this asset."])

    def test_repeated_errors_are_counted(self):
        two_symbols = dict(ASSET, news_symbols=["GC=F", "DX-Y.NYB"])
        _, out, _ = run_news([("finance.yahoo.com", Resp(503)), GOOD_GOOGLE], asset=two_symbols)
        self.assertIn("(HTTP 503 x2)", out)


if __name__ == "__main__":
    unittest.main()
