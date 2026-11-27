import copy
import csv
import json
import os
import shutil
from datetime import datetime

from pipeline.grading import effective_threshold

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEIGHTS_PATH      = os.path.join(_HERE, "bias_weights.json")
TRADE_LOG_PATH    = os.path.join(_HERE, "reports", "tracker", "trade_log.csv")
BACKTEST_LOG_PATH = os.path.join(_HERE, "reports", "tracker", "backtest_log.csv")
MIN_SAMPLES = 10  # 5-sample 95% CI is ±38%; 10 gives ±28% — still early but more stable
WEIGHT_MIN = 0.5
WEIGHT_MAX = 2.0
ADJUSTMENT_STEP = 0.1

ALL_SIGNALS = [
    # --- Precious metals (Gold/Silver) ---
    "safe haven", "rate cut", "dovish fed", "dollar weakens", "inflation cools", "yields fall",
    "strong dollar", "rate hike", "hawkish fed", "yield spike",
    # --- Oil ---
    "opec cuts", "inventory draw", "demand rise", "supply disruption",
    "opec hikes", "inventory build", "demand weakness", "recession fears",
    # --- Crypto ---
    "bitcoin etf", "institutional buy", "regulatory clarity", "halving",
    "risk appetite", "regulatory crackdown", "exchange hack", "risk off",
    # --- Stocks / ETFs ---
    "earnings beat", "economic growth", "market rally",
    "earnings miss", "recession", "safe haven",
    # --- Forex ---
    # (dollar weakens, rate cut, yields fall, strong dollar, rate hike, yield spike, safe haven,
    #  risk appetite already covered above)
    # --- Technical signals ---
    "rsi_oversold", "rsi_low", "rsi_high", "rsi_overbought",
    "macd_bullish", "macd_bearish",
    # --- COT (institutional positioning, contrarian) ---
    "cot_crowded_long", "cot_crowded_short",
]


SIGNAL_DEFAULTS = {
    "rsi_low": 0.5,
    "rsi_high": 0.5,
}

# Maps asset display_name (from trade_log.csv) to signal_mode used by bias_engine.
# Weights are stored and trained per-mode so "rate cut" can have different impact
# on Gold vs Bitcoin vs AAPL instead of being averaged into a useless global value.
ASSET_SIGNAL_MODE = {
    "XAU/USD (Gold)":       "precious",
    "XAG/USD (Silver)":     "precious",
    "US Oil (WTI Crude)":   "oil",
    "BTC/USD (Bitcoin)":    "crypto",
    "ETH/USD (Ethereum)":   "crypto",
    "SOL/USD (Solana)":     "crypto",
    "XRP/USD (Ripple)":     "crypto",
    "AAPL (Apple)":         "stock",
    "TSLA (Tesla)":         "stock",
    "NVDA (NVIDIA)":        "stock",
    "MSFT (Microsoft)":     "stock",
    "AMZN (Amazon)":        "stock",
    "SPY (S&P 500 ETF)":    "etf",
    "QQQ (Nasdaq 100 ETF)": "etf",
    "EUR/USD":              "forex_usd_quote",
    "GBP/USD":              "forex_usd_quote",
    "USD/JPY":              "forex_usd_base",
}

ALL_MODES = ["precious", "oil", "crypto", "stock", "etf", "forex_usd_quote", "forex_usd_base"]

# 5-year walk-forward backtest (optimize_params.py) showed consistent,
# large-sample negative expectancy for these modes in both the older and
# recent test periods — not noise, a repeated result. main.py still logs
# them daily for ongoing data collection but flags every report. Single
# source of truth so main.py and anything else stay in sync.
# optimize_params.py and the legacy pipeline/backtester.py it used were
# archived on 2026-11-15 (..\TradingResearchBot_archive\2026-11-15_cleanup).
# The project map (issue M4) says to re-derive this set from the parity
# backtest instead.
HISTORICALLY_UNPROFITABLE_MODES = {"crypto", "forex_usd_quote"}

# Entry/stop parameter learning bounds and steps
ZONE_DEFAULT     = 2.0
STOP_DEFAULT     = 1.5
ZONE_MIN         = 0.5
ZONE_MAX         = 4.0
ZONE_STEP        = 0.2
STOP_MIN         = 1.0
STOP_MAX         = 2.5
STOP_STEP        = 0.1
ENTRY_MIN_SAMPLES = 5      # per type for zone learning, total for stop learning
WINRATE_GAP      = 5.0     # percentage points
TIGHT_HIGH       = 0.40
TIGHT_LOW        = 0.20

# FROZEN 2026-10-07 (audit, docs/AUDIT_2026-10-07.md section 5c). The stop
# learner moved stop_multiplier one step on EVERY daily train.py run, based on
# 6-22 live trades and a weak "too tight" test, and drove 4 of 7 modes into
# STOP_MIN/STOP_MAX. While False, learn_entry_params() still prints what it
# would have done but never changes stop_multiplier (all modes reset to 1.5).
# Only set back to True after a walk-forward test shows it helps.
LEARN_STOP_MULTIPLIER = False

# FROZEN 2026-11-15 (fix plan F1; project map 2026-10-28, issues H2 and H3).
#
# zone_threshold moved +-0.2 on every train.py run and drifted far from the
# values the backtest tested (e.g. precious 2.0 -> 0.5, oil 2.0 -> 4.0). While
# LEARN_ZONE_THRESHOLD is False, every mode uses FROZEN_ZONE_THRESHOLD: the
# values in bias_weights.json when reports/tracker/backtest_log.csv was built
# (2026-10-07 20:00; that file was last trained 2026-10-07 12:06, git e354f64).
#
# Signal weights were re-learned daily, mostly from news-free backtest rows,
# with no measured benefit. While LEARN_SIGNAL_WEIGHTS is False, every signal
# in every mode keeps its DESIGNED base weight: SIGNAL_DEFAULTS (rsi_low and
# rsi_high = 0.5, the half-strength RSI zones), else FIXED_SIGNAL_WEIGHT (1.0).
# Frozen means "no learning", not a different design (fix plan G0, 2026-11-15).
#
# Both freezes are applied when the weights are READ (load_live_weights() and
# bias_engine._load_weights()), so whatever bias_weights.json says cannot
# change a decision. With all three LEARN_* flags False, train.py writes
# nothing. Only set one back to True after a walk-forward test shows it helps.
LEARN_ZONE_THRESHOLD = False
LEARN_SIGNAL_WEIGHTS = False
FIXED_SIGNAL_WEIGHT = 1.0
FROZEN_ZONE_THRESHOLD = {
    "precious":        2.0,
    "oil":             2.0,
    "crypto":          0.5,
    "stock":           2.0,
    "etf":             2.0,
    "forex_usd_quote": 2.0,
    "forex_usd_base":  2.0,
}


def learning_is_on():
    """True if train.py has anything it is allowed to change."""
    return LEARN_SIGNAL_WEIGHTS or LEARN_ZONE_THRESHOLD or LEARN_STOP_MULTIPLIER


def fixed_signal_weights():
    """
    Every known signal at its designed base weight (used while
    LEARN_SIGNAL_WEIGHTS is False): SIGNAL_DEFAULTS, else FIXED_SIGNAL_WEIGHT.
    """
    return {s: SIGNAL_DEFAULTS.get(s, FIXED_SIGNAL_WEIGHT) for s in ALL_SIGNALS}


def apply_frozen_settings(data):
    """
    Returns a copy of a weights dict with every frozen learner's values forced:
    signal weights -> their designed base (fixed_signal_weights), zone_threshold -> FROZEN_ZONE_THRESHOLD,
    stop_multiplier -> STOP_DEFAULT. Learners whose flag is True keep the file's values.
    """
    out = copy.deepcopy(data)
    if not LEARN_SIGNAL_WEIGHTS:
        out["signal_weights"] = {mode: fixed_signal_weights() for mode in ALL_MODES}
    if not isinstance(out.get("entry_params"), dict):
        out["entry_params"] = _initial_entry_params()
    for mode in ALL_MODES:
        params = out["entry_params"].setdefault(
            mode, {"zone_threshold": ZONE_DEFAULT, "stop_multiplier": STOP_DEFAULT})
        if not LEARN_ZONE_THRESHOLD:
            params["zone_threshold"] = FROZEN_ZONE_THRESHOLD.get(mode, ZONE_DEFAULT)
        if not LEARN_STOP_MULTIPLIER:
            params["stop_multiplier"] = STOP_DEFAULT
    return out


def load_live_weights():
    """
    The weights and entry params the strategy actually uses (main.py,
    backtest.py, geometry_lab.py): bias_weights.json with the frozen values
    forced on top. Never writes the file.
    """
    return apply_frozen_settings(load_weights(write_migrations=False))


def _initial_weights():
    return {mode: {s: SIGNAL_DEFAULTS.get(s, 1.0) for s in ALL_SIGNALS} for mode in ALL_MODES}


def _initial_entry_params():
    return {
        mode: {"zone_threshold": ZONE_DEFAULT, "stop_multiplier": STOP_DEFAULT}
        for mode in ALL_MODES
    }


def _ensure_entry_params(data):
    """
    Migration helper: make sure data["entry_params"] exists and contains an
    entry for every mode. Returns True if anything changed.
    """
    changed = False
    if "entry_params" not in data or not isinstance(data.get("entry_params"), dict):
        data["entry_params"] = _initial_entry_params()
        return True
    defaults = _initial_entry_params()
    for mode, default_vals in defaults.items():
        if mode not in data["entry_params"]:
            data["entry_params"][mode] = default_vals
            changed = True
        else:
            for k, v in default_vals.items():
                if k not in data["entry_params"][mode]:
                    data["entry_params"][mode][k] = v
                    changed = True
    return changed


def load_weights(write_migrations=True):
    """bias_weights.json as stored. Format migrations are saved back unless write_migrations is False."""
    if not os.path.exists(WEIGHTS_PATH):
        return {
            "signal_weights": _initial_weights(),
            "entry_params": _initial_entry_params(),
            "last_trained": "never",
        }
    with open(WEIGHTS_PATH, "r") as f:
        data = json.load(f)
    if "signal_weights" not in data:
        return {
            "signal_weights": _initial_weights(),
            "entry_params": _initial_entry_params(),
            "last_trained": "never",
        }

    sw = data["signal_weights"]
    # Migrate from old flat format (pre-asset-scoping) to nested-by-mode format
    first_val = next(iter(sw.values()), None)
    if first_val is not None and not isinstance(first_val, dict):
        print("Migrating weights from flat format to per-asset-class format...")
        nested = _initial_weights()
        for mode in nested:
            for sig, val in sw.items():
                if sig in nested[mode]:
                    nested[mode][sig] = val
        data["signal_weights"] = nested
        _ensure_entry_params(data)
        # Persist the migration immediately — run_training() can exit early
        # (no graded results yet) before reaching its final save, which would
        # leave the file stuck in the old flat format forever.
        if write_migrations:
            _write_weights(data)
        return data

    # Fill in any missing modes or signals added since last training
    init = _initial_weights()
    changed = False
    for mode, defaults in init.items():
        if mode not in sw:
            sw[mode] = defaults
            changed = True
        else:
            for sig, default_val in defaults.items():
                if sig not in sw[mode]:
                    sw[mode][sig] = default_val
                    changed = True
    if _ensure_entry_params(data):
        changed = True
    if changed and write_migrations:
        _write_weights(data)
    return data


WEIGHTS_HISTORY_DIR = os.path.join(_HERE, "reports", "weights_history")


def snapshot_weights(today=None, weights_path=None, history_dir=None):
    """
    Copies bias_weights.json to reports/weights_history/bias_weights_YYYY-MM-DD.json
    (a later run the same day overwrites that day's copy). bias_weights.json is
    not tracked in git (fix plan F3), so these copies are its history.
    Returns the copy's path, or None if there is no weights file.
    """
    weights_path = weights_path or WEIGHTS_PATH
    history_dir = history_dir or WEIGHTS_HISTORY_DIR
    if not os.path.exists(weights_path):
        return None
    today = today or datetime.now().date()
    os.makedirs(history_dir, exist_ok=True)
    dest = os.path.join(history_dir, f"bias_weights_{today:%Y-%m-%d}.json")
    shutil.copyfile(weights_path, dest)
    return dest


def _write_weights(data):
    """Writes weights to disk WITHOUT touching last_trained."""
    with open(WEIGHTS_PATH, "w") as f:
        json.dump(data, f, indent=2)


def save_weights(data):
    data["last_trained"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    _write_weights(data)


def load_trade_log():
    """
    Training rows: the CLEAN live log (market-open rows only, first row per
    asset per day — pipeline/clean_data.py, fix plan B3) plus the backtest log.
    The raw trade_log.csv is never modified.
    """
    from pipeline.clean_data import load_clean_trade_log
    rows = load_clean_trade_log(TRADE_LOG_PATH)
    if os.path.exists(BACKTEST_LOG_PATH):
        with open(BACKTEST_LOG_PATH, "r", newline="", encoding="utf-8") as f:
            rows.extend(list(csv.DictReader(f)))
    return rows


def _get_signal_direction(name, mode):
    """
    Looks up the direction of an untagged (legacy) signal by checking
    which side of SIGNAL_SETS it belongs to for the given mode.
    Returns 'bull', 'bear', or None if not found.
    """
    from pipeline.bias_engine import SIGNAL_SETS
    # Technical signals have fixed directions regardless of mode
    if name in ("rsi_oversold", "rsi_low", "macd_bullish"):
        return "bull"
    if name in ("rsi_overbought", "rsi_high", "macd_bearish"):
        return "bear"
    bullish_dict, bearish_dict = SIGNAL_SETS.get(mode, SIGNAL_SETS["stock"])
    if name in bullish_dict:
        return "bull"
    if name in bearish_dict:
        return "bear"
    return None


def count_per_signal(rows):
    """
    Grade each signal against its OWN direction, not the overall bias result.

    A bullish signal is Correct if price rose more than flat_threshold.
    A bearish signal is Correct if price fell more than flat_threshold.
    Flat moves are skipped — not informative either way.

    New rows (bias_engine now tags each signal 'name:bull' or 'name:bear').
    Old untagged rows are handled by _get_signal_direction() lookup so
    historical data is automatically retroactively corrected.

    Returns stats[mode][signal_name] = {"correct": N, "wrong": N}
    """
    stats = {}
    for row in rows:
        signals_raw = row.get("triggered_signals", "")
        if not signals_raw:
            continue
        signals = [s.strip() for s in signals_raw.split("|") if s.strip()]

        # Need actual price change — bias_result alone can't tell us whether
        # each individual signal pointed the right direction. Prefer the 1d
        # result, but fall back to 5d for slow-resolving "Entry Hit, Open"
        # trades the 5d pass later filled in — otherwise those losses/wins
        # never make it into training data.
        try:
            price_change = float(row.get("price_change_1d", ""))
        except (ValueError, TypeError):
            try:
                price_change = float(row.get("price_change_5d", ""))
            except (ValueError, TypeError):
                continue  # no 1d or 5d result yet, skip row

        try:
            flat_threshold = float(row.get("flat_threshold") or 0)
        except (ValueError, TypeError):
            flat_threshold = 0

        try:
            eff_threshold = effective_threshold(flat_threshold, float(row.get("price")))
        except (ValueError, TypeError):
            eff_threshold = flat_threshold  # no price snapshot, fall back to raw threshold

        asset = row.get("asset", "")
        mode  = ASSET_SIGNAL_MODE.get(asset, "stock")

        if mode not in stats:
            stats[mode] = {}

        for signal_raw in signals:
            # New rows: "macd_bearish:bear" — parse tag
            # Old rows: "macd_bearish"      — look up from SIGNAL_SETS
            if ":" in signal_raw:
                name, direction = signal_raw.rsplit(":", 1)
            else:
                name      = signal_raw
                direction = _get_signal_direction(name, mode)

            if direction not in ("bull", "bear"):
                continue  # unknown signal, can't grade it

            if name not in stats[mode]:
                stats[mode][name] = {"correct": 0, "wrong": 0}

            if direction == "bull":
                if price_change > eff_threshold:
                    stats[mode][name]["correct"] += 1
                elif price_change < -eff_threshold:
                    stats[mode][name]["wrong"] += 1
                # flat move → skip, not informative
            else:  # bear
                if price_change < -eff_threshold:
                    stats[mode][name]["correct"] += 1
                elif price_change > eff_threshold:
                    stats[mode][name]["wrong"] += 1

    return stats


def adjust_weight(current, correct, wrong):
    total = correct + wrong
    if total < MIN_SAMPLES:
        return current, f"waiting ({total}/{MIN_SAMPLES} results)"
    accuracy = correct / total
    # P2: deterministic formula — weight is a pure function of accuracy, not a ratchet.
    # Re-running training on the same data now gives identical results every time.
    # Formula: 1.0 at 50% accuracy, WEIGHT_MAX at 100%, WEIGHT_MIN at 0%.
    new_w = round(min(max(1.0 + (accuracy - 0.5) * 2.0, WEIGHT_MIN), WEIGHT_MAX), 2)
    direction = "^" if new_w > current else ("v" if new_w < current else "=")
    return new_w, f"{direction} {accuracy:.0%}"


def learn_entry_params(rows, entry_params_dict, learn_stops=None, learn_zone=None):
    """
    Learns per-mode zone_threshold and stop_multiplier from resolved trades,
    mutating entry_params_dict in place and printing an [ENTRY PARAMS] report.

    Zone threshold:
      Compare win rates of "zone" vs "limit" entries (resolved = Target Hit /
      Stopped Out). Old rows with no entry_type default to "limit".
      Needs ENTRY_MIN_SAMPLES per type. A setup is a "zone" entry when price
      is within zone_threshold x ATR of the level, so a HIGHER threshold
      means MORE zone entries. If zones win by > WINRATE_GAP pts, raise
      zone_threshold (take zones more often). If limits win by > WINRATE_GAP
      pts, lower it (take zones less often).
      (Fixed 2026-11-15: the old rule did the opposite - it lowered the
      threshold when zones won, which produced fewer zone entries.)
      Only applied when learn_zone is True (default: LEARN_ZONE_THRESHOLD,
      currently False - every mode is held at FROZEN_ZONE_THRESHOLD and the
      report only says what the rule would have done).

    Stop multiplier:
      Among stopped-out trades, count those that then reversed into profit
      (stop was "too tight"). Needs ENTRY_MIN_SAMPLES stopped-out trades.
      tight_rate > TIGHT_HIGH -> widen; tight_rate < TIGHT_LOW -> tighten.
      Only applied when learn_stops is True (default: LEARN_STOP_MULTIPLIER,
      currently False — the multiplier is frozen and only reported).
    """
    if learn_stops is None:
        learn_stops = LEARN_STOP_MULTIPLIER
    if learn_zone is None:
        learn_zone = LEARN_ZONE_THRESHOLD
    # Accumulate per-mode stats
    # zone/limit: {"win": N, "total": N}; stops: {"tight": N, "total": N}
    stats = {
        mode: {
            "zone":  {"win": 0, "total": 0},
            "limit": {"win": 0, "total": 0},
            "stops": {"tight": 0, "total": 0},
        }
        for mode in ALL_MODES
    }

    for row in rows:
        asset = row.get("asset", "")
        mode  = ASSET_SIGNAL_MODE.get(asset, "stock")
        if mode not in stats:
            stats[mode] = {
                "zone":  {"win": 0, "total": 0},
                "limit": {"win": 0, "total": 0},
                "stops": {"tight": 0, "total": 0},
            }

        result = (row.get("entry_result_1d") or "").strip()

        # --- Zone threshold stats ---
        if result in ("Target Hit", "Stopped Out"):
            etype = (row.get("entry_type") or "").strip().lower()
            if etype not in ("zone", "limit"):
                etype = "limit"  # backward compatible: old rows have no entry_type
            stats[mode][etype]["total"] += 1
            if result == "Target Hit":
                stats[mode][etype]["win"] += 1

        # --- Stop multiplier stats ---
        if result == "Stopped Out":
            stats[mode]["stops"]["total"] += 1
            try:
                price_change = float(row.get("price_change_1d", ""))
            except (ValueError, TypeError):
                price_change = None
            decision = (row.get("decision_status") or "")
            if price_change is not None:
                if "Short" in decision:
                    # profit direction is down — would have won if price fell
                    if price_change < 0:
                        stats[mode]["stops"]["tight"] += 1
                elif "Long" in decision:
                    # profit direction is up — would have won if price rose
                    if price_change > 0:
                        stats[mode]["stops"]["tight"] += 1

    print("\n[ENTRY PARAMS]")
    for mode in sorted(stats.keys()):
        params = entry_params_dict.setdefault(
            mode, {"zone_threshold": ZONE_DEFAULT, "stop_multiplier": STOP_DEFAULT}
        )
        s = stats[mode]

        # ---- Zone threshold ----
        if learn_zone:
            zt_old = params.get("zone_threshold", ZONE_DEFAULT)
        else:
            zt_old = FROZEN_ZONE_THRESHOLD.get(mode, ZONE_DEFAULT)
        zt_new = zt_old
        zone_n  = s["zone"]["total"]
        limit_n = s["limit"]["total"]
        if zone_n >= ENTRY_MIN_SAMPLES and limit_n >= ENTRY_MIN_SAMPLES:
            zone_wr  = s["zone"]["win"]  / zone_n  * 100.0
            limit_wr = s["limit"]["win"] / limit_n * 100.0
            if zone_wr - limit_wr > WINRATE_GAP:
                zt_new = round(min(zt_old + ZONE_STEP, ZONE_MAX), 2)
                zt_note = (f"(zone: {zone_wr:.0f}% win, limit: {limit_wr:.0f}% win "
                           f"-- zones better, widening to take more zones)")
            elif limit_wr - zone_wr > WINRATE_GAP:
                zt_new = round(max(zt_old - ZONE_STEP, ZONE_MIN), 2)
                zt_note = (f"(zone: {zone_wr:.0f}% win, limit: {limit_wr:.0f}% win "
                           f"-- limits better, narrowing to take fewer zones)")
            else:
                zt_note = (f"(zone: {zone_wr:.0f}% win, limit: {limit_wr:.0f}% win "
                           f"-- no clear edge, holding)")
        else:
            zt_note = "(insufficient data -- need 5+ per type)"
        if not learn_zone and zt_new != zt_old:
            zt_note = f"FROZEN, would have moved to {zt_new} {zt_note}"
            zt_new = zt_old
        elif not learn_zone:
            zt_note = f"FROZEN {zt_note}"
        params["zone_threshold"] = zt_new

        # ---- Stop multiplier ----
        sm_old = params.get("stop_multiplier", STOP_DEFAULT)
        sm_new = sm_old
        stop_n = s["stops"]["total"]
        if stop_n >= ENTRY_MIN_SAMPLES:
            tight_rate = s["stops"]["tight"] / stop_n
            if tight_rate > TIGHT_HIGH:
                sm_new = round(min(sm_old + STOP_STEP, STOP_MAX), 2)
                sm_note = f"({tight_rate*100:.0f}% of stops reversed -- too tight, widening)"
            elif tight_rate < TIGHT_LOW:
                sm_new = round(max(sm_old - STOP_STEP, STOP_MIN), 2)
                sm_note = f"({tight_rate*100:.0f}% of stops reversed -- rarely tight, tightening)"
            else:
                sm_note = f"({tight_rate*100:.0f}% of stops reversed -- balanced, holding)"
        else:
            sm_note = "(insufficient data -- need 5+ stopped-out)"
        if not learn_stops and sm_new != sm_old:
            sm_note = f"FROZEN, would have moved to {sm_new} {sm_note}"
            sm_new = sm_old
        elif not learn_stops:
            sm_note = f"FROZEN {sm_note}"
        params["stop_multiplier"] = sm_new

        # ---- Print ----
        zt_arrow = "->" if zt_new != zt_old else "="
        sm_arrow = "->" if sm_new != sm_old else "="
        print(f"  {mode}:")
        print(f"    zone_threshold:  {zt_old} {zt_arrow} {zt_new}  {zt_note}")
        print(f"    stop_multiplier: {sm_old} {sm_arrow} {sm_new}  {sm_note}")


def run_training():
    print("\n===================================")
    print("SELF-TRAINING - Per-Signal Weights")
    print("===================================")

    if not learning_is_on():
        zones = ", ".join(f"{m} {v}" for m, v in FROZEN_ZONE_THRESHOLD.items())
        print("Training is FROZEN (LEARN_SIGNAL_WEIGHTS, LEARN_ZONE_THRESHOLD and")
        print("LEARN_STOP_MULTIPLIER are all False in pipeline/self_trainer.py).")
        print("bias_weights.json was NOT changed. The bot uses fixed values:")
        bases = ", ".join(f"{k} {v}" for k, v in SIGNAL_DEFAULTS.items())
        print(f"  signal weights      = designed base: {bases}, every other signal {FIXED_SIGNAL_WEIGHT}")
        print(f"  zone_threshold      = {zones}")
        print(f"  stop_multiplier     = {STOP_DEFAULT} for every class")
        print("===================================\n")
        return

    rows = load_trade_log()
    if not rows:
        print("No trade log found. Run main.py first.")
        return

    rows_with_signals = [r for r in rows if r.get("triggered_signals", "")]
    if not rows_with_signals:
        print("No triggered_signals logged yet.")
        print("Run main.py to generate new trades, then check results before training.")
        return

    data = load_weights()
    weights = data["signal_weights"]
    signal_stats = count_per_signal(rows)

    if not signal_stats:
        print("No graded results found yet. Run check_results.py first.")
        return

    print(f"\n{len(rows)} total trades, {len(rows_with_signals)} with signal tracking.")
    print("Grading on 1D results only (pullbacks resolve correctly at 24h).\n")

    for mode in sorted(signal_stats.keys()):
        mode_stats = signal_stats[mode]
        mode_weights = weights.get(mode, {})

        adjusted = []
        waiting  = []

        for signal, s in sorted(mode_stats.items()):
            current = mode_weights.get(signal, 1.0)
            new_w, note = adjust_weight(current, s["correct"], s["wrong"])
            if not LEARN_SIGNAL_WEIGHTS:
                note = f"FROZEN at {current:.2f}, would be {new_w:.2f} ({note})"
                new_w = current
            mode_weights[signal] = new_w
            total = s["correct"] + s["wrong"]
            entry = (signal, current, new_w, s["correct"], total, note)
            if "waiting" in note:
                waiting.append(entry)
            else:
                adjusted.append(entry)

        weights[mode] = mode_weights

        if adjusted or waiting:
            print(f"\n[{mode.upper()}]")
        if adjusted:
            for signal, old, new, correct, total, note in adjusted:
                # ASCII only — Unicode arrows crash on Windows cp1252 consoles
                arrow = "^" if new > old else ("v" if new < old else "=")
                print(f"  {signal:<30} {old:.2f} {arrow} {new:.2f}  [{correct}/{total}] {note}")
        if waiting:
            print(f"  Waiting ({MIN_SAMPLES}+ results needed):")
            for signal, old, new, correct, total, note in waiting:
                print(f"    {signal:<30} [{correct}/{total}] {note}")

    data["signal_weights"] = weights

    # Learn entry/stop parameters from resolved trade outcomes
    if "entry_params" not in data or not isinstance(data.get("entry_params"), dict):
        data["entry_params"] = _initial_entry_params()
    learn_entry_params(rows, data["entry_params"])

    save_weights(data)
    print("\nWeights saved. Bias engine will use these on next run.")
    print("===================================\n")
