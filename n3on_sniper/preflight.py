"""MT5 preflight: verify the terminal is running, logged in, online and allowed to trade
before the engine starts. If anything is missing, show what to fix and keep retrying."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from rich import box
from rich.align import Align
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .feed import MT5Feed, mt5

OK, FAIL, WARN, WAIT = "ok", "fail", "warn", "wait"
ICON = {OK: ("✔", "bold #00ff9c"), FAIL: ("✖", "bold #ff4d6d"), WARN: ("▲", "bold #ffd23f"), WAIT: ("…", "#5f6b7a")}
TRADE_MODE = {0: "DEMO", 1: "CONTEST", 2: "REAL"}

INIT_ERRORS = {
    -10003: "IPC init failed - terminal not running or blocked",
    -10004: "IPC not connected",
    -10005: "IPC timeout - terminal did not answer",
    -6: "authorization failed - login/password/server wrong",
    -2: "invalid arguments",
}


@dataclass
class Check:
    key: str
    label: str
    state: str = WAIT
    detail: str = ""
    fix: list = field(default_factory=list)
    critical: bool = True


@dataclass
class Probe:
    checks: list
    ready: bool
    info: dict


def _new_checks(mode: str):
    return [
        Check("pkg", "MetaTrader5 Python package"),
        Check("term", "MT5 terminal running & reachable"),
        Check("login", "Trading account logged in"),
        Check("online", "Connected to broker server"),
        Check("algo", "Algo Trading button ON", critical=(mode == "live")),
        Check("acct", "Account allows automated trading", critical=(mode == "live")),
        Check("syms", "Symbols available (XAUUSD + FX pairs)"),
    ]


def probe(cfg: dict, mode: str) -> Probe:
    checks = {c.key: c for c in _new_checks(mode)}
    info: dict = {}

    def done():
        order = list(checks.values())
        ready = all(c.state in (OK, WARN) for c in order if c.critical)
        return Probe(order, ready, info)

    c = checks["pkg"]
    if mt5 is None:
        c.state, c.detail = FAIL, "module not importable"
        c.fix = ["pip install MetaTrader5", "Windows only - the MT5 Python API does not exist on macOS/Linux"]
        return done()
    c.state, c.detail = OK, f"v{getattr(mt5, '__version__', '?')}"

    c = checks["term"]
    try:
        mt5.shutdown()
    except Exception:
        pass
    feed = MT5Feed(cfg)
    if not mt5.initialize(**feed.init_kwargs(8000)):
        code, msg = mt5.last_error()
        c.state, c.detail = FAIL, f"{code} {INIT_ERRORS.get(code, msg)}"
        if code == -6:
            c.fix = ["login/password/server in config.json -> mt5 is wrong",
                     "or clear them (login: 0) and just log in inside the MT5 app"]
        else:
            c.fix = ["Open MetaTrader 5 (desktop terminal) on this PC",
                     "If you have several MT5 installs, put the terminal64.exe path in config.json -> mt5.path",
                     "Run this script as the same Windows user as MT5 (not one as admin and the other not)"]
        return done()
    ti = mt5.terminal_info()
    info["terminal"] = ti
    c.state, c.detail = OK, f"{ti.name} build {ti.build}" if ti else "ok"

    c = checks["login"]
    acc = mt5.account_info()
    info["account"] = acc
    if acc is None or not acc.login:
        c.state, c.detail = FAIL, "no account"
        c.fix = ["In MT5: File > Login to Trade Account", "Enter login, password and server, tick 'Save password'"]
        return done()
    c.state = OK
    c.detail = f"#{acc.login} {acc.name} | {acc.server} | {TRADE_MODE.get(acc.trade_mode, '?')} | " \
               f"{acc.balance:,.2f} {acc.currency} 1:{acc.leverage}"

    c = checks["online"]
    if ti is None or not ti.connected:
        c.state, c.detail = FAIL, "terminal is offline"
        c.fix = ["Look at MT5 bottom-right: 'No connection' / 'Invalid account' means not connected",
                 "Check internet, then right-click the connection status > Rescan servers",
                 "Re-login: File > Login to Trade Account (password may have expired)"]
    else:
        ping = ti.ping_last / 1000.0
        c.state, c.detail = OK, f"{ti.company} | ping {ping:.0f} ms" if 0 < ping < 5000 else ti.company

    c = checks["algo"]
    if ti is not None and ti.trade_allowed:
        c.state, c.detail = OK, "enabled"
    else:
        c.state = FAIL if c.critical else WARN
        c.detail = "disabled - orders will be rejected" if c.critical else "disabled (fine for paper mode)"
        c.fix = ["Click the 'Algo Trading' button in the MT5 toolbar so it turns green (Ctrl+E)",
                 "Tools > Options > Expert Advisors > tick 'Allow algorithmic trading'"]
    if ti is not None and getattr(ti, "tradeapi_disabled", False):
        c.state = FAIL if c.critical else WARN
        c.detail = "Python/API trading disabled in terminal"
        c.fix = ["Tools > Options > Expert Advisors > untick 'Disable algorithmic trading via external Python API'"]

    c = checks["acct"]
    if not acc.trade_allowed:
        c.state = FAIL if c.critical else WARN
        c.detail = "read-only (investor password?)"
        c.fix = ["You are logged in with the INVESTOR password - log in with the master/trading password"]
    elif not acc.trade_expert:
        c.state = FAIL if c.critical else WARN
        c.detail = "broker disabled expert trading on this account"
        c.fix = ["Ask the broker to enable automated trading, or use another account"]
    else:
        c.state, c.detail = OK, "trading + expert allowed"
        if acc.trade_mode == 2 and not cfg.get("allow_real_account") and mode == "live":
            c.state = WARN
            c.detail = "REAL account - will run PAPER (allow_real_account=false)"

    c = checks["syms"]
    names = {s.name for s in (mt5.symbols_get() or [])}
    suf = cfg.get("symbol_suffix", "")
    found, missing = [], []
    for w in cfg["symbols"]:
        hit = (w + suf) in names or w in names or any(n.upper().startswith(w) for n in names)
        (found if hit else missing).append(w)
    info["found"], info["missing"] = found, missing
    if not found:
        c.state, c.detail = FAIL, "none of the configured symbols exist"
        c.fix = ["Check config.json -> symbols / symbol_suffix (e.g. '.m', 'm', '-ECN')",
                 "In MT5: View > Symbols, and make sure forex/metals are visible"]
    elif any(w.startswith("XAUUSD") for w in missing):
        c.state, c.detail = WARN, f"{len(found)}/{len(cfg['symbols'])} found - XAUUSD missing!"
        c.fix = ["Find gold's exact name in MT5 Market Watch (e.g. XAUUSDm, GOLD) and set symbol_suffix",
                 "or replace 'XAUUSD' in config.json -> symbols with the broker name"]
    elif missing:
        c.state, c.detail = WARN, f"{len(found)}/{len(cfg['symbols'])} found | missing {','.join(missing[:6])}"
    else:
        c.state, c.detail = OK, f"{len(found)}/{len(cfg['symbols'])} found incl. XAUUSD"
    return done()


# --------------------------------------------------------------------------- rendering
def render(p: Probe, mode: str, attempt: int, retry_in: float, frame: int, checking: bool, success: bool):
    neon = ["#00f0ff", "#3d8bff", "#7a5cff", "#b04cff", "#ff3df2", "#ff3d9a"]
    title = Text()
    for i, ch in enumerate(" ◢◤ N3ON//SNIPER • MT5 PREFLIGHT "):
        title.append(ch, style="bold " + neon[(i + frame) % len(neon)])

    t = Table(box=box.SIMPLE_HEAD, expand=True, show_edge=False, header_style="bold #b04cff")
    t.add_column("", width=2, no_wrap=True)
    t.add_column("CHECK", no_wrap=True, min_width=36)
    t.add_column("STATUS", ratio=1, overflow="fold")
    for c in p.checks:
        icon, style = ICON[c.state]
        if checking and c.state == WAIT:
            icon = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[frame % 10]
            style = "bold #00f0ff"
        lab = Text(c.label, style="#e6edf3" if c.state != WAIT else "#5f6b7a")
        if not c.critical:
            lab.append("  (optional)", style="#5f6b7a")
        t.add_row(Text(icon, style=style), lab, Text(c.detail, style=style if c.state != OK else "#9fb3c8"))

    parts = [t]
    fails = [c for c in p.checks if c.state in (FAIL, WARN) and c.fix]
    if fails and not success:
        fx = Text()
        n = 1
        for c in fails[:3]:
            col = "#ff4d6d" if c.state == FAIL else "#ffd23f"
            fx.append(f"{c.label}\n", style=f"bold {col}")
            for step in c.fix:
                fx.append(f"  {n}. ", style="bold #00f0ff")
                fx.append(step + "\n", style="#e6edf3")
                n += 1
        parts.append(Panel(fx, title=Text(" HOW TO FIX ", style="bold black on #ffd23f"), title_align="left",
                           border_style="#ffd23f", box=box.ROUNDED))

    st = Text()
    if success:
        acc = p.info.get("account")
        st.append("  ✔ MT5 CONNECTED ", style="bold black on #00ff9c")
        if acc is not None:
            st.append(f"  {acc.company} • {acc.server} • #{acc.login} • {TRADE_MODE.get(acc.trade_mode, '?')}",
                      style="bold #00ff9c")
        st.append("\n  starting engine...  (press any key to skip)", style="#8a93a6")
    elif checking:
        st.append(f"  checking MT5 connection (attempt {attempt})...", style="bold #00f0ff")
    else:
        st.append("  ✖ MT5 NOT READY ", style="bold white on #b8002e" if frame % 6 < 3 else "bold #ff4d6d")
        st.append(f"  fix the items above - auto-retry in {max(0, retry_in):.0f}s (attempt {attempt})\n", style="#e6edf3")
        st.append("  [R]", style="bold #00f0ff")
        st.append(" retry now   ", style="#8a93a6")
        st.append("[S]", style="bold #00f0ff")
        st.append(" continue in SIM mode   ", style="#8a93a6")
        st.append("[Q]", style="bold #00f0ff")
        st.append(" quit", style="#8a93a6")
    parts.append(st)
    badge = {"live": " LIVE ", "paper": " PAPER "}.get(mode, mode)
    sub = Text(f"mode {badge.strip()} • checks the terminal before any order can be sent", style="#5f6b7a")
    return Align.center(Panel(Group(*parts), title=title, subtitle=sub, border_style=neon[frame % len(neon)],
                              box=box.HEAVY, padding=(1, 2), width=110), vertical="middle")


def text_report(p: Probe) -> str:
    lines = []
    for c in p.checks:
        icon = {OK: "[ OK ]", FAIL: "[FAIL]", WARN: "[WARN]", WAIT: "[ -- ]"}[c.state]
        lines.append(f"  {icon} {c.label}: {c.detail}")
        if c.state in (FAIL, WARN):
            for s in c.fix:
                lines.append(f"         -> {s}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- loop
def wait_for_mt5(cfg: dict, mode: str, headless: bool, keyfn):
    """Returns ("ok", probe) | ("sim", probe) | ("quit", probe). Blocks until MT5 is ready or the user decides."""
    pf = cfg.get("preflight", {})
    retry = float(pf.get("retry_sec", 5))
    if not pf.get("enabled", True):
        return "ok", None
    if headless:
        return _loop_headless(cfg, mode, retry, keyfn)
    return _loop_ui(cfg, mode, retry, keyfn)


def _loop_headless(cfg, mode, retry, keyfn):
    attempt = 0
    last = None
    while True:
        attempt += 1
        p = probe(cfg, mode)
        rep = text_report(p)
        if rep != last:
            print(f"MT5 preflight (attempt {attempt}):\n{rep}", flush=True)
            last = rep
        if p.ready:
            print("MT5 CONNECTED - starting engine", flush=True)
            return "ok", p
        print(f"MT5 NOT READY (attempt {attempt}) - fix the above. Retry in {retry:.0f}s  "
              f"[R] retry  [S] sim  [Q]/Ctrl+C quit", flush=True)
        t_end = time.time() + retry
        while time.time() < t_end:
            k = keyfn()
            if k in ("q", "Q"):
                return "quit", p
            if k in ("s", "S"):
                return "sim", p
            if k in ("r", "R"):
                break
            time.sleep(0.1)


def _loop_ui(cfg, mode, retry, keyfn):
    from rich.console import Console
    from rich.live import Live

    console = Console()
    attempt = 0
    frame = 0
    p = Probe(_new_checks(mode), False, {})
    with Live(console=console, screen=True, auto_refresh=False) as live:
        while True:
            attempt += 1
            frame += 1
            live.update(render(p, mode, attempt, 0, frame, True, False), refresh=True)
            p = probe(cfg, mode)
            if p.ready:
                t_end = time.time() + 2.0
                while time.time() < t_end:
                    frame += 1
                    live.update(render(p, mode, attempt, 0, frame, False, True), refresh=True)
                    if keyfn() is not None:
                        break
                    time.sleep(0.1)
                return "ok", p
            t_end = time.time() + retry
            while time.time() < t_end:
                frame += 1
                live.update(render(p, mode, attempt, t_end - time.time(), frame, False, False), refresh=True)
                k = keyfn()
                if k in ("q", "Q"):
                    return "quit", p
                if k in ("s", "S"):
                    return "sim", p
                if k in ("r", "R"):
                    break
                time.sleep(0.12)
