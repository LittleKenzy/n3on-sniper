from __future__ import annotations

import argparse
import os
import sys
import time
import traceback

from .config import load_config
from .engine import Engine
from .executor import LiveExecutor, PaperExecutor
from .feed import MT5Feed, SimFeed
from .journal import Journal

try:
    import msvcrt  # Windows non-blocking keyboard
except ImportError:  # pragma: no cover
    msvcrt = None


def _key():
    if msvcrt is None:
        return None
    k = None
    while msvcrt.kbhit():
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            msvcrt.getwch()
            continue
        k = ch
    return k


def build(args):
    cfg = load_config(args.config)
    mode = args.mode or cfg["mode"]
    if mode not in ("live", "paper", "sim"):
        raise SystemExit(f"unknown mode {mode}")
    journal = Journal(cfg["logs_dir"])
    notes = []
    feed = None
    if mode in ("live", "paper"):
        from .preflight import wait_for_mt5

        decision, _ = wait_for_mt5(cfg, mode, bool(getattr(args, "headless", False)), _key)
        if decision == "quit":
            raise SystemExit("MT5 not connected - exit by user.")
        if decision == "sim":
            notes.append(("MT5 not connected - user chose SIM mode (synthetic market)", "bold #ff9f43"))
            mode = "sim"
    if mode in ("live", "paper"):
        f = MT5Feed(cfg)
        ok, msg = f.connect()
        if ok:
            feed = f
            notes.append((msg, "bold #00ff9c"))
        else:
            raise SystemExit(f"MT5 connect failed after preflight: {msg}")
    if feed is None:
        feed = SimFeed(cfg)
        notes.append((f"SIM feed: {len(feed.symbols)} pairs, clock x{feed.speed:g} starting "
                      f"{cfg['sim']['start_ny']} NY", "bold #00f0ff"))
    if mode == "live":
        acc = feed.account() or {}
        if acc.get("trade_mode") == 2 and not cfg.get("allow_real_account"):
            notes.append(("REAL account detected and allow_real_account=false -> running PAPER. "
                          "Set allow_real_account=true in config.json to trade it.", "bold white on #8b0000"))
            mode = "paper"
        elif not feed.status().get("trade_allowed"):
            notes.append(("MT5 'Algo Trading' button is OFF - orders get rejected until you switch it on",
                          "bold white on #8b0000"))
    ex = LiveExecutor(feed, cfg, journal) if mode == "live" else PaperExecutor(feed, cfg, journal)
    eng = Engine(cfg, feed, ex, journal, mode)
    ex.logf = eng.log
    eng.log(f"N3ON SNIPER online | mode {mode.upper()} | entry {cfg['strategy']['entry_mode']} | "
            f"min grade {cfg['strategy']['min_grade']} | magic {cfg['magic']}", "bold #ff3df2")
    for m, s in notes:
        eng.log(m, s)
    return cfg, eng


def handle_key(eng, k, state):
    if k is None:
        return True
    if k in ("q", "Q"):
        return False
    if k in ("p", "P"):
        eng.toggle_pause()
    elif k in ("n", "N"):
        eng.toggle_news()
    elif k in ("x", "X"):
        if time.time() - state.get("x", 0) < 2.0:
            state["x"] = 0
            eng.flatten()
        else:
            state["x"] = time.time()
            eng.log("press X again within 2s to FLATTEN all N3ON positions", "bold #ffd23f")
    return True


def run_ui(cfg, eng, seconds: float):
    from rich.console import Console
    from rich.live import Live

    from .ui import Dashboard

    console = Console()
    dash = Dashboard(eng)
    poll = cfg["poll_interval_ms"] / 1000.0
    ui_dt = 1.0 / max(1, cfg["ui_fps"])
    t_end = time.time() + seconds if seconds else None
    state = {}
    last_ui = 0.0
    with Live(console=console, screen=True, auto_refresh=False, redirect_stdout=False) as live:
        while True:
            t0 = time.time()
            try:
                eng.step()
            except Exception as e:
                eng.log(f"step error: {e!r}", "bold #ff4d6d")
                eng.journal.log(traceback.format_exc())
            if not handle_key(eng, _key(), state):
                break
            if time.time() - last_ui >= ui_dt:
                sz = console.size
                live.update(dash.render(sz.height, sz.width), refresh=True)
                last_ui = time.time()
            if t_end and time.time() > t_end:
                break
            rest = poll - (time.time() - t0)
            if rest > 0:
                time.sleep(rest)


def run_headless(cfg, eng, seconds: float):
    eng.echo = True
    for ts, msg, _ in list(eng.logs):
        print(f"[NY {ts}] {msg}", flush=True)
    poll = cfg["poll_interval_ms"] / 1000.0
    t_end = time.time() + seconds if seconds else None
    last = time.time()
    state = {}
    while True:
        t0 = time.time()
        try:
            eng.step()
        except Exception as e:
            print("step error:", repr(e), flush=True)
            traceback.print_exc()
        if not handle_key(eng, _key(), state):
            break
        if time.time() - last >= 5:
            last = time.time()
            acc = eng.account or {}
            armed = len(eng.active_setups())
            print(f"  .. status | moves {eng.ticks_total} ({eng.tps:.1f}/s) | loop {eng.loop_ms:.1f}ms | "
                  f"scan {eng.analysis_ms:.0f}ms/pair | armed {armed} | open {len(eng.positions)} | "
                  f"eq {acc.get('equity', 0):,.2f}", flush=True)
        if t_end and time.time() > t_end:
            break
        rest = poll - (time.time() - t0)
        if rest > 0:
            time.sleep(rest)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="n3on", description="N3ON SNIPER - ICT Silver Bullet auto-trader for MT5")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--mode", choices=["live", "paper", "sim"], help="override config mode")
    ap.add_argument("--headless", action="store_true", help="plain log output instead of the dashboard")
    ap.add_argument("--seconds", type=float, default=0.0, help="auto-stop after N seconds (0 = run forever)")
    ap.add_argument("--selftest", action="store_true", help="run offline strategy/risk/session tests")
    args = ap.parse_args(argv)
    if args.selftest:
        from .selftest import main as st_main
        return st_main()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    os.system("")  # enable VT escape processing on older Windows consoles
    cfg, eng = build(args)
    try:
        if args.headless:
            run_headless(cfg, eng, args.seconds)
        else:
            run_ui(cfg, eng, args.seconds)
    except KeyboardInterrupt:
        pass
    finally:
        eng.shutdown()
        print("N3ON SNIPER stopped. Open positions keep their broker-side SL/TP.")
    return 0
