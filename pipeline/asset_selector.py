import sys
from pipeline.Assets import ASSETS


def build_menu():
    categories = {}
    order = []

    for key, asset in ASSETS.items():
        cat = asset["category"]
        if cat not in categories:
            categories[cat] = []
            order.append(cat)
        categories[cat].append(key)

    return categories, order


def print_menu(categories, order):
    print("\n" + "=" * 52)
    print("   TRADING RESEARCH BOT — Asset Selector")
    print("=" * 52)

    all_keys = []
    i = 1

    for cat in order:
        print(f"\n  [ {cat} ]")
        for key in categories[cat]:
            name = ASSETS[key]["display_name"]
            print(f"    {i}. {name}")
            all_keys.append(key)
            i += 1

    print("\n  Or type any ticker symbol (e.g. META, DOGE-USD)")
    print("  Type 'ALL' to run every asset at once")
    print("=" * 52)

    return all_keys


def build_custom_asset(ticker):
    ticker = ticker.upper()

    # Guess flat_threshold based on typical asset type
    if "=X" in ticker:
        flat_threshold = 0.001  # forex pair (Yahoo format: EURUSD=X)
    elif len(ticker) == 6 and ticker.endswith("USD") and "-" not in ticker:
        flat_threshold = 0.001  # forex pair like EURUSD (6 chars, no dash)
    elif "-USD" in ticker:
        flat_threshold = 50.0   # crypto pair like BTC-USD
    else:
        flat_threshold = 1.0    # stocks and other assets

    # Guess signal_mode from the ticker format so bias_engine picks the right
    # signal set. Without this, generate_bias defaults to "stock" for everything,
    # which misses forex/crypto signals on custom tickers.
    if "=X" in ticker or (len(ticker) == 6 and ticker.endswith("USD") and "-" not in ticker):
        signal_mode = "forex_usd_quote"
    elif "-USD" in ticker or ticker in ("BTC", "ETH", "SOL", "XRP"):
        signal_mode = "crypto"
    else:
        signal_mode = "stock"

    return {
        "display_name": ticker,
        "yahoo_symbol": ticker,
        "market_type": "Custom",
        "category": "Custom",
        "timeframe": "Intraday",
        "news_symbols": [ticker],
        "asset_keywords": [ticker.lower().replace("=x", "").replace("-usd", "")],
        "google_queries": [],
        "signal_mode": signal_mode,
        "flat_threshold": flat_threshold
    }


def select_asset():
    # Allow passing asset key directly as command-line argument
    # Example: python main.py BTCUSD
    if len(sys.argv) > 1:
        arg = sys.argv[1].upper()
        if arg == "ALL":
            print(f"\n  Running all {len(ASSETS)} assets.")
            return list(ASSETS.values())
        elif arg in ASSETS:
            asset = ASSETS[arg]
            print(f"\n  Asset selected via argument: {asset['display_name']}")
            return asset
        else:
            print(f"\n  Custom ticker from argument: {arg}")
            return build_custom_asset(arg)

    # Otherwise show interactive menu
    categories, order = build_menu()
    all_keys = print_menu(categories, order)

    while True:
        choice = input("\n  Enter number or ticker: ").strip()

        if not choice:
            print("  Please enter a number or ticker symbol.")
            continue

        # Number selection
        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(all_keys):
                key = all_keys[idx]
                asset = ASSETS[key]
                print(f"\n  Selected: {asset['display_name']}")
                return asset
            else:
                print(f"  Invalid number. Pick 1 to {len(all_keys)}.")
                continue

        # Known ticker key
        upper = choice.upper()
        if upper in ASSETS:
            asset = ASSETS[upper]
            print(f"\n  Selected: {asset['display_name']}")
            return asset

        # ALL — return every preset asset
        if upper == "ALL":
            print(f"\n  Running all {len(all_keys)} assets.")
            return [ASSETS[key] for key in all_keys]

        # Unknown ticker — custom asset
        confirm = input(f"  '{upper}' is not in the preset list. Analyze it anyway? (y/n): ").strip().lower()
        if confirm == "y":
            return build_custom_asset(upper)
        else:
            print("  OK, pick again.")
