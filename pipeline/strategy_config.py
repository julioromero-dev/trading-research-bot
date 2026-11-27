"""
Trade-geometry switches (fix plan Phase C), read from strategy_config.json.
Every switch is null = OFF, which reproduces the original geometry exactly.

  no_backwards_max_daily_atr  (C1, number N)  only take a long when price is
      within N x DAILY ATR above support (a short: within N x daily ATR below
      resistance); otherwise no trade ("Wait"). Stops "backwards" setups
      whose entry is far away while the target sits next to today's price.
  stop_daily_atr_mult         (C2, number M)  stop = level -/+ M x DAILY ATR,
      instead of stop_multiplier x HOURLY ATR (stop on the same timeframe as
      the daily support/resistance levels).
  max_reward_risk             (C3, number K)  if reward:risk > K, pull the
      target in to K x risk.

How each value was chosen and tested: docs/PHASE_C_PLAN.md, docs/PHASE_C_RESULTS.md.
"""

import json
import os

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STRATEGY_CONFIG_PATH = os.path.join(_HERE, "strategy_config.json")

KEYS = ("no_backwards_max_daily_atr", "stop_daily_atr_mult", "max_reward_risk")
OFF = {k: None for k in KEYS}


def load_geometry(path=STRATEGY_CONFIG_PATH):
    """Returns {switch: number or None}. A missing file means everything off."""
    if not os.path.isfile(path):
        return dict(OFF)
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    geometry = dict(OFF)
    for key in KEYS:
        value = raw.get(key)
        if value is not None and (not isinstance(value, (int, float)) or value <= 0):
            raise ValueError(f"strategy_config.json: {key} must be a positive number or null, got {value!r}")
        geometry[key] = value
    return geometry


def needs_daily_atr(geometry):
    return bool(geometry) and (geometry.get("no_backwards_max_daily_atr") is not None
                               or geometry.get("stop_daily_atr_mult") is not None)
