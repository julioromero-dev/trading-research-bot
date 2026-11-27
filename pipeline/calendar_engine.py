import requests
import json
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# ============================================================
# CURRENCY RELEVANCE
# Maps each asset's market_type to the currencies that matter
# ============================================================

ASSET_CURRENCIES = {
    "Commodity": ["USD", "XAU", "XAG"],
    "Crypto":    ["USD", "BTC"],
    "Stock":     ["USD"],
    "ETF":       ["USD"],
    "Forex":     ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"],
    "Custom":    ["USD"],
}

# High-impact keywords — these move markets hard
HIGH_IMPACT_WORDS = [
    "non-farm payroll", "nonfarm payroll", "nfp",
    "cpi", "consumer price index",
    "pce", "personal consumption",
    "federal reserve", "fed decision", "fomc",
    "interest rate decision", "rate decision",
    "gdp", "gross domestic product",
    "unemployment rate", "jobless claims",
    "retail sales",
    "pmi", "manufacturing pmi", "services pmi",
    "trade balance",
    "ecb", "bank of england", "boe", "boj",
    "central bank", "monetary policy"
]

MEDIUM_IMPACT_WORDS = [
    "fed speech", "fed speak", "chair speech",
    "treasury", "auction",
    "housing", "building permits",
    "consumer confidence", "consumer sentiment",
    "ism", "industrial production",
    "durable goods",
    "inflation", "core inflation",
    "trade"
]


def get_impact_level(title):
    text = title.lower()
    if any(word in text for word in HIGH_IMPACT_WORDS):
        return "HIGH"
    if any(word in text for word in MEDIUM_IMPACT_WORDS):
        return "MEDIUM"
    return "LOW"


def get_impact_label(level):
    if level == "HIGH":
        return "[HIGH IMPACT]"
    if level == "MEDIUM":
        return "[MEDIUM IMPACT]"
    return "[LOW IMPACT]"


def is_relevant_currency(title, market_type):
    """Check if an event involves currencies relevant to this asset."""
    text = title.upper()
    relevant = ASSET_CURRENCIES.get(market_type, ["USD"])

    # USD events are relevant to everything
    if "USD" in relevant and ("USD" in text or "FED" in text or "FOMC" in text
                               or "U.S." in text or "UNITED STATES" in text
                               or "FEDERAL RESERVE" in text):
        return True

    # Check other relevant currencies
    for currency in relevant:
        if currency in text:
            return True

    return False


# ============================================================
# FETCH CALENDAR — uses ForexFactory RSS (free, no API key)
# ============================================================

CACHE_FILE = "reports/calendar_cache.json"
CACHE_TTL_HOURS = 1


def fetch_forexfactory_calendar():
    """
    Fetches real economic calendar events from ForexFactory's JSON feed.
    Caches results for 1 hour to avoid rate limiting.
    """
    cached_events = None

    # Load cache if it exists
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r") as f:
                cached = json.load(f)
            cached_at = datetime.fromisoformat(cached["cached_at"])
            cached_events = cached["events"]
            # Return fresh cache immediately
            if datetime.now() - cached_at < timedelta(hours=CACHE_TTL_HOURS):
                return cached_events
        except Exception:
            pass

    url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    events = []

    try:
        response = requests.get(url, headers=HEADERS, timeout=10)

        # If rate limited, fall back to stale cache rather than fake news
        if response.status_code == 429:
            return cached_events if cached_events is not None else []

        if response.status_code != 200:
            return cached_events if cached_events is not None else []

        data = response.json()

        for item in data:
            title = item.get("title", "").strip()
            country = item.get("country", "").strip().upper()
            impact_raw = item.get("impact", "Low").strip().upper()
            date_raw = item.get("date", "")

            if not title:
                continue

            try:
                dt = datetime.fromisoformat(date_raw.replace("Z", "+00:00"))
                date = dt.strftime("%Y-%m-%d")
                time = dt.strftime("%H:%M")
            except Exception:
                date = date_raw[:10] if date_raw else ""
                time = ""

            events.append({
                "title": title,
                "country": country,
                "date": date,
                "time": time,
                "impact": impact_raw,
                "datetime": date_raw  # full ISO timestamp for time-window filtering
            })

        # Save to cache
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        with open(CACHE_FILE, "w") as f:
            json.dump({"cached_at": datetime.now().isoformat(), "events": events}, f)

    except Exception:
        return cached_events if cached_events is not None else []

    return events


def fetch_generic_calendar():
    """
    Fallback: scrape economic event keywords from Yahoo Finance RSS.
    Used when ForexFactory feed is unavailable.
    """
    CALENDAR_FEEDS = [
        "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5ETNX&region=US&lang=en-US",
        "https://feeds.finance.yahoo.com/rss/2.0/headline?s=DX-Y.NYB&region=US&lang=en-US",
    ]

    EVENT_TRIGGER_WORDS = [
        "await", "awaiting", "ahead of", "before", "upcoming",
        "scheduled", "due", "report", "release", "on tap",
        "fomc", "cpi", "nfp", "payrolls", "fed", "ecb", "boe",
        "gdp", "unemployment", "retail sales", "pce", "pmi",
        "inflation data", "rate decision", "rate hike", "rate cut"
    ]

    events = []

    for url in CALENDAR_FEEDS:
        try:
            response = requests.get(url, headers=HEADERS, timeout=10)
            if response.status_code != 200:
                continue
            root = ET.fromstring(response.content)
            for item in root.findall(".//item"):
                title_el = item.find("title")
                if title_el is None or not title_el.text:
                    continue
                title = title_el.text.strip()
                text = title.lower()
                if any(word in text for word in EVENT_TRIGGER_WORDS):
                    impact = get_impact_level(title)
                    events.append({
                        "title": title,
                        "country": "USD",
                        "date": "",
                        "time": "",
                        "impact": impact
                    })
        except Exception:
            continue

    # Deduplicate
    unique = []
    seen = set()
    for e in events:
        key = e["title"].lower()
        if key not in seen:
            unique.append(e)
            seen.add(key)

    return unique[:5]


# ============================================================
# MAIN FUNCTION — call this from main.py
# ============================================================

def get_economic_calendar(asset):
    """
    Returns a list of upcoming economic events relevant to the asset.
    Each event has: title, country, date, time, impact (HIGH/MEDIUM/LOW)

    Tries ForexFactory first, falls back to Yahoo Finance scraping.
    """
    market_type = asset.get("market_type", "Custom")

    # Try ForexFactory
    events = fetch_forexfactory_calendar()

    if events:
        # Filter to relevant currencies for this asset, and drop events
        # that already happened (more than 1 hour ago)
        relevant = [
            e for e in events
            if is_relevant_currency(e["title"] + " " + e["country"], market_type)
            and not _event_is_past(e)
        ]
        # Sort by impact: HIGH first
        impact_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        relevant.sort(key=lambda e: impact_order.get(e["impact"], 3))
        return relevant[:8]

    # Fallback to Yahoo Finance scraping
    fallback = fetch_generic_calendar()
    return fallback


def format_calendar_for_report(events):
    """Formats events into a readable list for the research report."""
    if not events:
        return ["No major economic events found for this period."]

    lines = []
    for e in events:
        label = get_impact_label(e["impact"])
        time_str = f" — {e['time']}" if e.get("time") else ""
        date_str = f" ({e['date']})" if e.get("date") else ""
        lines.append(f"{label} {e['title']}{date_str}{time_str}")

    return lines


def _parse_event_dt(event):
    """Returns a timezone-aware datetime for the event, or None if unknown."""
    iso = event.get("datetime")
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _event_is_past(event, grace_hours=1.0):
    """True if the event happened more than grace_hours ago."""
    dt = _parse_event_dt(event)
    if dt is None:
        return False  # unknown time — keep it (conservative)
    return dt < datetime.now(timezone.utc) - timedelta(hours=grace_hours)


def _event_within_window(event, hours_ahead=24.0, grace_hours=1.0):
    """
    True if the event occurs between grace_hours ago and hours_ahead from now.
    Events with no parseable timestamp count as upcoming (conservative).
    A CPI print 4 days from now should NOT kill today's intraday setup —
    only events inside the next trading day matter for confidence.
    """
    dt = _parse_event_dt(event)
    if dt is None:
        return True
    delta_hours = (dt - datetime.now(timezone.utc)).total_seconds() / 3600
    return -grace_hours <= delta_hours <= hours_ahead


def _count_release_moments(events, impact):
    """
    Counts DISTINCT release moments, not line items. 'PPI m/m' and
    'Core PPI m/m' publish at the same second — that is ONE volatility
    event, not two. Counting line items overstates event risk.
    """
    moments = set()
    for e in events:
        if e.get("impact") != impact or not _event_within_window(e):
            continue
        key = (e.get("date", ""), e.get("time", "")) if e.get("time") else ("", e.get("title", ""))
        moments.add(key)
    return len(moments)


def get_high_impact_count(events):
    """
    Count of distinct HIGH impact release moments inside the next 24 hours.
    Used by the bias engine to reduce confidence. Time-windowed so a
    high-impact event later in the week doesn't kill every single run.
    """
    return _count_release_moments(events, "HIGH")


def get_medium_impact_count(events):
    """Count of distinct MEDIUM impact release moments inside the next 24 hours."""
    return _count_release_moments(events, "MEDIUM")
