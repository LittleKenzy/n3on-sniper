from __future__ import annotations

import copy
import json
import os

FX28 = [
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD",
    "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD",
    "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD",
    "NZDJPY", "NZDCHF", "NZDCAD",
    "CADJPY", "CADCHF", "CHFJPY",
]

DEFAULTS = {
    "mode": "live",
    "allow_real_account": False,
    "symbols": ["XAUUSD"] + FX28 + ["XAGUSD"],
    "symbol_suffix": "",
    "magic": 880011,
    "comment_tag": "N3ON",
    "mt5": {"path": "", "login": 0, "password": "", "server": ""},
    "preflight": {"enabled": True, "retry_sec": 5, "reconnect_sec": 10},
    "server_utc_offset_hours": "auto",
    "deviation_points": 30,
    "poll_interval_ms": 200,
    "ui_fps": 8,
    "analysis_per_step": 4,
    "sessions": {
        "silver_bullets": [
            ["03:00", "04:00", "LONDON SB"],
            ["10:00", "11:00", "NY AM SB"],
            ["14:00", "15:00", "NY PM SB"],
        ],
        "killzones": [
            ["20:00", "00:00", "ASIA KZ"],
            ["02:00", "05:00", "LONDON KZ"],
            ["07:00", "10:00", "NY AM KZ"],
            ["13:30", "16:00", "NY PM KZ"],
        ],
    },
    "strategy": {
        "min_grade": "C",
        "trade_outside_killzones": True,
        "outside_kz_max_grade": "C",
        "entry_mode": "market_on_touch",
        "fvg_entry": "proximal",
        "swing_strength": 2,
        "sweep_lookback_bars": 45,
        "reclaim_bars": 4,
        "mss_max_bars": 20,
        "mss_ref_lookback": 40,
        "displacement_atr": 1.0,
        "strong_displacement_atr": 2.0,
        "min_fvg_atr": 0.10,
        "sl_buffer_atr": 0.15,
        "max_sl_atr": 6.0,
        "min_sl_pips": {"default": 3.0, "XAUUSD": 15.0, "XAGUSD": 3.0},
        "setup_expiry_bars": 30,
        "sb_expiry_grace_min": 15,
        "dealing_range_h1_bars": 48,
        "grade_thresholds": {"A+": 8, "A": 6, "B": 4},
    },
    "risk": {
        "grade_risk_pct": {"A+": 1.0, "A": 0.75, "B": 0.5, "C": 0.25},
        "symbol_risk_mult": {"XAUUSD": 1.0, "XAGUSD": 0.75},
        "min_rr": 2.0,
        "max_rr": 8.0,
        "max_open_trades": 10,
        "max_trades_per_symbol": 1,
        "max_per_currency": 4,
        "daily_loss_limit_pct": 4.0,
        "max_spread_to_sl": 0.25,
        "max_lot": 50.0,
    },
    "management": {
        "breakeven_at_r": 1.0,
        "be_lock_r": 0.05,
        "partial_at_r": 1.0,
        "partial_pct": 50,
        "trail_at_r": 2.0,
        "max_trade_minutes": 360,
    },
    "smt_pairs": [
        ["EURUSD", "GBPUSD", False],
        ["AUDUSD", "NZDUSD", False],
        ["XAUUSD", "XAGUSD", False],
        ["EURUSD", "USDCHF", True],
        ["GBPUSD", "USDCHF", True],
        ["EURJPY", "GBPJPY", False],
    ],
    "paper": {"starting_balance": 10000.0},
    "news": {
        "enabled": True,
        "calendar_url": "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "calendar_refresh_min": 30,
        "headline_refresh_sec": 60,
        "max_headlines": 80,
        "feeds": [
            {"name": "FXStreet", "url": "https://www.fxstreet.com/rss/news"},
            {"name": "InvLive", "url": "https://investinglive.com/feed/news"},
            {"name": "Investing", "url": "https://www.investing.com/rss/news_1.rss"},
        ],
        "calendar_min_impact": "Medium",
        "blackout": {"enabled": True, "min_impact": "High", "before_min": 15, "after_min": 15},
    },
    "sim": {"speed": 12.0, "start_ny": "09:50", "seed": 7},
    "logs_dir": "logs",
    "state_dir": "state",
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str) -> dict:
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULTS, f, indent=2)
        return copy.deepcopy(DEFAULTS)
    with open(path, "r", encoding="utf-8") as f:
        user = json.load(f)
    return _merge(DEFAULTS, user)
