"""
Candle stores with fast time-window queries, shared by the live-parity
backtester (the lab), the live OANDA data path and live trade grading.

Moved out of pipeline/parity_backtester.py on 2026-11-15 (fix plan G1) so the
OANDA data module and the live grader can use them without importing the whole
backtester. parity_backtester re-exports Candles and DailyCandles.

Two flavours:
  Candles       1h candles from Yahoo. Trading days follow the exchange's own
                time zone (Yahoo "range=7d" = the last 7 trading days).
  OandaCandles  1h candles from OANDA, with mid prices as the main series and
                optional bid / ask series. Trading days follow OANDA's daily
                candles: a trading day runs 17:00 -> 17:00 New York time, so
                Sunday 17:00 NY starts Monday's trading day.
"""

import bisect
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
HOUR = 3600
DAY = 86400
ROLLOVER_SHIFT = timedelta(hours=7)   # 17:00 New York + 7h = midnight: the new trading day


def oanda_trading_day(ts):
    """Trading date of a UTC epoch second, OANDA style (day starts 17:00 New York)."""
    return (datetime.fromtimestamp(ts, NEW_YORK) + ROLLOVER_SHIFT).date()


class Candles:
    """
    1h candles as parallel lists, ordered by start time (UTC epoch seconds).
    `tz` is the exchange's time zone (as Yahoo reports it): Yahoo's "range=7d"
    means the last 7 TRADING DAYS by the exchange's calendar, not 7 x 24 hours
    (checked 2026-10-07: AAPL 7d = 50 candles over 7 trading days).
    """

    def __init__(self, starts, opens, highs, lows, closes, tz=timezone.utc):
        self.start, self.open, self.high, self.low, self.close = starts, opens, highs, lows, closes
        self.tz = tz

    @classmethod
    def from_frame(cls, df):
        rows = [(int(ts.timestamp()), float(o), float(h), float(l), float(c))
                for ts, o, h, l, c in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"])
                if all(x == x for x in (o, h, l, c))]          # drop NaN
        rows.sort()
        tz = getattr(df.index, "tz", None) or timezone.utc
        return cls(*[list(col) for col in zip(*rows)], tz=tz) if rows else cls([], [], [], [], [], tz=tz)

    # --- calendars ----------------------------------------------------------

    def session_day(self, ts):
        """The trading day a candle belongs to, for "last N trading days" windows."""
        return datetime.fromtimestamp(ts, self.tz).date()

    def trading_day(self, ts):
        """The day a decision at `ts` belongs to (today's partial daily candle). New York date."""
        return datetime.fromtimestamp(ts, NEW_YORK).date()

    # --- windows ------------------------------------------------------------

    def sessions_start(self, t, n):
        """Start time of the n-th most recent trading day with a candle started by t."""
        first_of_day, days = {}, []
        for i in range(bisect.bisect_right(self.start, t) - 1, -1, -1):
            d = self.session_day(self.start[i])
            if d not in first_of_day:
                if len(days) == n:
                    break
                days.append(d)
            first_of_day[d] = self.start[i]
        return first_of_day[days[-1]] if days else t

    def in_progress(self, t):
        """Index of the candle running at time t (started at/before t, not yet ended), or None."""
        i = bisect.bisect_right(self.start, t) - 1
        return i if i >= 0 and self.start[i] + HOUR > t else None

    def live_view(self, t, sessions, partial=None):
        """
        (highs, lows, closes) exactly as a live 1h request covering the last
        `sessions` trading days would return them at time t: completed candles,
        plus the candle still in progress.

        In the lab the in-progress candle is taken at its OPEN (high = low =
        close = open): at a 12:00 decision a candle has just started. Live, the
        caller passes `partial` = {"high", "low", "close"} of the candle running
        right now, as the data source reports it.
        """
        idx = self.completed_before(t, self.sessions_start(t, sessions))
        H = [self.high[i] for i in idx]; L = [self.low[i] for i in idx]; C = [self.close[i] for i in idx]
        if partial is not None:
            H.append(partial["high"]); L.append(partial["low"]); C.append(partial["close"])
        else:
            j = self.in_progress(t)
            if j is not None:
                o = self.open[j]
                H.append(o); L.append(o); C.append(o)
        return H, L, C

    def window(self, t0, t1):
        """Indexes of candles whose START is in [t0, t1)."""
        return range(bisect.bisect_left(self.start, t0), bisect.bisect_left(self.start, t1))

    def completed_before(self, t, since):
        """Indexes of candles that started at/after `since` and ENDED by time t."""
        return range(bisect.bisect_left(self.start, since), bisect.bisect_right(self.start, t - HOUR))

    def path(self, t0, t1):
        return [{"open": self.open[i], "high": self.high[i], "low": self.low[i], "close": self.close[i]}
                for i in self.window(t0, t1)]


class OandaCandles(Candles):
    """
    OANDA 1h candles. The main series (open/high/low/close) is MID. When the
    bid and ask series are present (`bid` / `ask` = (opens, highs, lows, closes)
    lists aligned with `start`), path_sides() gives what a real order sees:
    buy orders trigger on the ask, sell orders on the bid.
    """

    def __init__(self, starts, opens, highs, lows, closes, bid=None, ask=None):
        super().__init__(starts, opens, highs, lows, closes, tz=NEW_YORK)
        self.bid, self.ask = bid, ask

    def session_day(self, ts):
        return oanda_trading_day(ts)

    def trading_day(self, ts):
        return oanda_trading_day(ts)

    @property
    def has_sides(self):
        return self.bid is not None and self.ask is not None

    def path_sides(self, t0, t1):
        """Candles in [t0, t1) as {"start", "mid", "bid", "ask"}, each side an open/high/low/close dict."""
        if not self.has_sides:
            raise ValueError("these candles have no bid/ask series")

        def side(series, i):
            o, h, l, c = series
            return {"open": o[i], "high": h[i], "low": l[i], "close": c[i]}

        mid = (self.open, self.high, self.low, self.close)
        return [{"start": self.start[i], "mid": side(mid, i), "bid": side(self.bid, i), "ask": side(self.ask, i)}
                for i in self.window(t0, t1)]


class DailyCandles:
    """Daily candles keyed by their trading date (exchange time; OANDA: 17:00 NY rollover)."""

    def __init__(self, rows):
        """rows: (date, high, low, close) tuples."""
        self.rows = sorted(rows)
        self.dates = [r[0] for r in self.rows]

    @classmethod
    def from_frame(cls, df):
        return cls((ts.date(), float(h), float(l), float(c))
                   for ts, h, l, c in zip(df.index, df["High"], df["Low"], df["Close"])
                   if all(x == x for x in (h, l, c)))

    def between(self, d0, d1):
        """Completed daily candles with date in [d0, d1)."""
        return self.rows[bisect.bisect_left(self.dates, d0):bisect.bisect_left(self.dates, d1)]
