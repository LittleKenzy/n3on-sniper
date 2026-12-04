from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from .sessions import NY

try:
    import MetaTrader5 as mt5
except Exception:  # pragma: no cover - non-Windows / package missing
    mt5 = None

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400, "D1": 86400}


@dataclass
class Bars:
    t: np.ndarray  # bar open time, UTC epoch seconds
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray

    def __len__(self) -> int:
        return int(self.t.shape[0])

    @staticmethod
    def empty() -> "Bars":
        z = np.zeros(0)
        return Bars(np.zeros(0, dtype=np.int64), z, z, z, z)

    def tail(self, n: int) -> "Bars":
        return Bars(self.t[-n:], self.o[-n:], self.h[-n:], self.l[-n:], self.c[-n:])

    def negated(self) -> "Bars":
        """Mirror the series so bullish logic can reuse bearish code."""
        return Bars(self.t, -self.o, -self.l, -self.h, -self.c)


@dataclass
class Tick:
    bid: float
    ask: float
    t: float  # UTC epoch seconds

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


@dataclass
class Spec:
    name: str
    broker: str
    digits: int
    point: float
    tick_size: float
    tick_value: float
    contract: float
    vol_min: float
    vol_step: float
    vol_max: float
    filling: int
    stops_level: int
    freeze_level: int
    trade_mode: int
    base: str
    quote: str
    pip: float


def pip_of(digits: int, point: float) -> float:
    return point * 10 if digits in (2, 3, 5) else point


def round_price(p: float, spec: Spec) -> float:
    ts = spec.tick_size or spec.point
    return round(round(p / ts) * ts, spec.digits)


def floor_volume(v: float, spec: Spec) -> float:
    step = spec.vol_step or 0.01
    v = math.floor(v / step + 1e-9) * step
    dec = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return round(v, dec)


# --------------------------------------------------------------------------- MT5
class MT5Feed:
    kind = "MT5"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.map: dict[str, str] = {}
        self.rev: dict[str, str] = {}
        self.specs: dict[str, Spec] = {}
        self.symbols: list[str] = []
        self.offset = 0.0
        self.missing: list[str] = []
        self._tfc = {}

    def init_kwargs(self, timeout_ms: int = 10000) -> dict:
        m = self.cfg.get("mt5", {})
        kw = {"timeout": int(timeout_ms)}
        if m.get("path"):
            kw["path"] = m["path"]
        if m.get("login"):
            kw.update(login=int(m["login"]), password=str(m.get("password", "")), server=str(m.get("server", "")))
        return kw

    def reconnect(self) -> bool:
        """Re-attach to the terminal after it was closed / restarted. Keeps symbol map and specs."""
        if mt5 is None:
            return False
        try:
            mt5.shutdown()
        except Exception:
            pass
        if not mt5.initialize(**self.init_kwargs(5000)):
            return False
        if mt5.account_info() is None:
            return False
        for w in self.symbols:
            mt5.symbol_select(self.map[w], True)
        return True

    def connect(self):
        if mt5 is None:
            return False, "MetaTrader5 python package not installed"
        if not mt5.initialize(**self.init_kwargs()):
            return False, f"mt5.initialize failed: {mt5.last_error()}"
        acc = mt5.account_info()
        if acc is None:
            return False, f"no account logged in: {mt5.last_error()}"
        self._tfc = {"M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5, "M15": mt5.TIMEFRAME_M15,
                     "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4, "D1": mt5.TIMEFRAME_D1}
        self._resolve()
        if not self.symbols:
            return False, "none of the configured symbols exist on this broker"
        time.sleep(0.3)
        self.offset = self._detect_offset()
        ti = mt5.terminal_info()
        msg = (f"MT5 connected: {ti.company if ti else '?'} | {acc.server} #{acc.login} | "
               f"{len(self.symbols)} symbols | server UTC{self.offset:+g}")
        if self.missing:
            msg += f" | missing: {','.join(self.missing)}"
        return True, msg

    def _resolve(self):
        allsyms = mt5.symbols_get() or []
        names = [s.name for s in allsyms]
        nameset = set(names)
        suf = self.cfg.get("symbol_suffix", "")
        for w in self.cfg["symbols"]:
            pick = None
            for cand in (w + suf, w):
                if cand in nameset:
                    pick = cand
                    break
            if pick is None:
                cands = sorted([n for n in names if n.upper().startswith(w)], key=len)
                pick = cands[0] if cands else None
            if pick is None or not mt5.symbol_select(pick, True):
                self.missing.append(w)
                continue
            si = mt5.symbol_info(pick)
            if si is None:
                self.missing.append(w)
                continue
            self.map[w] = pick
            self.rev[pick] = w
            self.symbols.append(w)
            self.specs[w] = self._spec(w, si)

    @staticmethod
    def _spec(w: str, si) -> Spec:
        return Spec(
            name=w, broker=si.name, digits=si.digits, point=si.point,
            tick_size=si.trade_tick_size or si.point, tick_value=si.trade_tick_value,
            contract=si.trade_contract_size, vol_min=si.volume_min, vol_step=si.volume_step,
            vol_max=si.volume_max, filling=si.filling_mode, stops_level=si.trade_stops_level,
            freeze_level=si.trade_freeze_level, trade_mode=si.trade_mode,
            base=si.currency_base or w[:3], quote=si.currency_profit or w[3:6],
            pip=pip_of(si.digits, si.point),
        )

    def _detect_offset(self) -> float:
        v = self.cfg.get("server_utc_offset_hours", "auto")
        if v != "auto":
            return float(v)
        now = time.time()
        newest = 0
        for w in self.symbols:
            tk = mt5.symbol_info_tick(self.map[w])
            if tk and tk.time > newest:
                newest = tk.time
        if newest:
            off = round((newest - now) / 1800.0) / 2.0
            if abs(newest - off * 3600 - now) < 900 and -12 <= off <= 14:
                return off
        # market closed / stale ticks: most FX brokers run NY-close aligned (NY + 7h)
        return datetime.now(NY).utcoffset().total_seconds() / 3600 + 7

    def now_utc(self) -> float:
        return time.time()

    def tick(self, sym: str):
        tk = mt5.symbol_info_tick(self.map[sym])
        if tk is None or tk.bid <= 0:
            return None
        tm = (tk.time_msc / 1000.0 if tk.time_msc else float(tk.time)) - self.offset * 3600
        return Tick(float(tk.bid), float(tk.ask), tm)

    def bars(self, sym: str, tf: str, n: int) -> Bars:
        r = mt5.copy_rates_from_pos(self.map[sym], self._tfc[tf], 0, n + 1)
        if r is None or len(r) < 2:
            return Bars.empty()
        r = r[:-1]  # drop the forming bar: closed bars only
        off = int(round(self.offset * 3600))
        return Bars(r["time"].astype(np.int64) - off, r["open"].astype(float), r["high"].astype(float),
                    r["low"].astype(float), r["close"].astype(float))

    def calc_pnl(self, sym: str, direction: int, vol: float, open_p: float, close_p: float) -> float:
        typ = mt5.ORDER_TYPE_BUY if direction > 0 else mt5.ORDER_TYPE_SELL
        v = mt5.order_calc_profit(typ, self.map[sym], float(vol), float(open_p), float(close_p))
        if v is None:
            sp = self.specs[sym]
            return (close_p - open_p) * direction / sp.tick_size * sp.tick_value * vol
        return float(v)

    def account(self):
        a = mt5.account_info()
        if a is None:
            return None
        return dict(login=a.login, server=a.server, name=a.name, currency=a.currency, balance=a.balance,
                    equity=a.equity, margin_free=a.margin_free, leverage=a.leverage,
                    trade_mode=a.trade_mode, profit=a.profit)

    def status(self) -> dict:
        ti = mt5.terminal_info()
        return dict(connected=bool(ti and ti.connected), ping_ms=(ti.ping_last / 1000.0 if ti else 0.0),
                    trade_allowed=bool(ti and ti.trade_allowed), company=(ti.company if ti else ""))

    def shutdown(self):
        try:
            mt5.shutdown()
        except Exception:
            pass


# --------------------------------------------------------------------------- SIM
SIM_PRICES = {
    "EURUSD": 1.0795, "GBPUSD": 1.2720, "USDJPY": 161.08, "USDCHF": 0.8270, "USDCAD": 1.4290,
    "AUDUSD": 0.6420, "NZDUSD": 0.5860, "EURGBP": 0.8487, "EURJPY": 173.88, "EURCHF": 0.8927,
    "EURCAD": 1.5422, "EURAUD": 1.6815, "EURNZD": 1.8421, "GBPJPY": 208.25, "GBPCHF": 1.1036,
    "GBPCAD": 1.8478, "GBPAUD": 1.9813, "GBPNZD": 2.1706, "AUDJPY": 103.41, "AUDCHF": 0.5309,
    "AUDCAD": 0.9174, "AUDNZD": 1.0956, "NZDJPY": 94.39, "NZDCHF": 0.4846, "NZDCAD": 0.8374,
    "CADJPY": 112.72, "CADCHF": 0.5787, "CHFJPY": 194.77, "XAUUSD": 3644.6, "XAGUSD": 44.20,
}


class SimFeed:
    """Synthetic market with an accelerated clock, so the whole pipeline runs without MT5."""

    kind = "SIM"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        sc = cfg.get("sim", {})
        self.speed = float(sc.get("speed", 12.0))
        self.rng = np.random.default_rng(int(sc.get("seed", 7)))
        self.symbols = [s for s in cfg["symbols"] if s in SIM_PRICES]
        self.map = {s: s for s in self.symbols}
        self.rev = dict(self.map)
        self.missing = [s for s in cfg["symbols"] if s not in SIM_PRICES]
        self.offset = 2.0
        hh, mm = (int(x) for x in sc.get("start_ny", "09:50").split(":"))
        d = datetime.now(NY).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if d.weekday() >= 5:
            d -= timedelta(days=d.weekday() - 4)
        self.t0_sim = d.timestamp()
        self.t0_real = time.time()
        self.specs: dict[str, Spec] = {}
        self.sig: dict[str, float] = {}
        self.spread: dict[str, float] = {}
        self.hist: dict[str, dict] = {}
        self.st: dict[str, dict] = {}
        end_t = int(self.t0_sim // 60) * 60
        for s in self.symbols:
            self._init_symbol(s, end_t)

    def _init_symbol(self, s: str, end_t: int):
        p = SIM_PRICES[s]
        digits = 2 if s == "XAUUSD" else (3 if (s.endswith("JPY") or s == "XAGUSD") else 5)
        point = 10.0 ** -digits
        contract = 100.0 if s == "XAUUSD" else (5000.0 if s == "XAGUSD" else 100000.0)
        self.specs[s] = Spec(s, s, digits, point, point, 1.0, contract, 0.01, 0.01, 500.0, 3, 0, 0, 4,
                             s[:3], s[3:6], pip_of(digits, point))
        self.sig[s] = p * (0.00022 if s == "XAUUSD" else 0.00035 if s == "XAGUSD" else 0.00011)
        self.spread[s] = 25 if s == "XAUUSD" else 30 if s == "XAGUSD" else (10 if "USD" in s else 18)
        n = 10 * 1440
        o, h, l, c = self._gen(s, n)
        t = end_t - (n - np.arange(n, dtype=np.int64)) * 60
        self.hist[s] = {"t": t, "o": o, "h": h, "l": l, "c": c}
        px = float(c[-1])
        self.st[s] = {"price": px, "bar_t": end_t, "o": px, "h": px, "l": px, "c": px,
                      "last": self.t0_sim, "drift": 0.0, "dleft": 0.0, "scale": 1.0, "tick": None}

    def _gen(self, s: str, n: int):
        rng = self.rng
        p0 = SIM_PRICES[s]
        sig = self.sig[s]
        sub = 6
        scale = np.exp(np.convolve(rng.standard_normal(n), np.ones(30) / math.sqrt(30) * 0.35, "same"))
        drift = np.zeros(n)
        for b in np.nonzero(rng.random(n) < 0.012)[0]:
            ln = int(rng.integers(2, 6))
            drift[b:b + ln] = rng.choice([-1.0, 1.0]) * rng.uniform(1.2, 3.0) * sig
        steps = rng.standard_normal((n, sub)) * (sig * scale / math.sqrt(sub))[:, None] + (drift / sub)[:, None]
        path = np.cumsum(steps.ravel())
        path -= np.linspace(0.0, path[-1], path.size)
        path = path.reshape(n, sub) + p0
        c = path[:, -1].copy()
        o = np.empty(n)
        o[0] = p0
        o[1:] = c[:-1]
        h = np.maximum(o, path.max(axis=1))
        l = np.minimum(o, path.min(axis=1))
        return o, h, l, c

    def now_utc(self) -> float:
        return self.t0_sim + (time.time() - self.t0_real) * self.speed

    def _roll(self, s: str, now: float):
        st = self.st[s]
        m = int(now // 60) * 60
        if st["bar_t"] >= m:
            return
        rows = []
        while st["bar_t"] < m:
            rows.append((st["bar_t"], st["o"], st["h"], st["l"], st["c"]))
            st["bar_t"] += 60
            st["o"] = st["h"] = st["l"] = st["c"] = st["price"]
        arr = np.array(rows, dtype=float)
        H = self.hist[s]
        H["t"] = np.concatenate([H["t"], arr[:, 0].astype(np.int64)])
        for i, k in enumerate(("o", "h", "l", "c"), start=1):
            H[k] = np.concatenate([H[k], arr[:, i]])

    def tick(self, s: str):
        now = self.now_utc()
        st = self.st[s]
        self._roll(s, now)
        dt = now - st["last"]
        if st["tick"] is not None and (dt <= 0 or self.rng.random() < 0.3):
            return st["tick"]
        st["last"] = now
        sig = self.sig[s]
        mv = self.rng.standard_normal() * sig * math.sqrt(max(dt, 0.01) / 60.0)
        if st["dleft"] > 0:
            mv += st["drift"] * dt / 60.0
            st["dleft"] -= dt / 60.0
        elif self.rng.random() < 0.035 * dt / 60.0:
            st["drift"] = float(self.rng.choice([-1.0, 1.0]) * self.rng.uniform(1.5, 3.5) * sig)
            st["dleft"] = float(self.rng.uniform(2.0, 5.0))
        p = st["price"] + mv
        st["price"] = p
        st["h"] = max(st["h"], p)
        st["l"] = min(st["l"], p)
        st["c"] = p
        sp = self.specs[s]
        half = self.spread[s] * sp.point / 2.0
        tk = Tick(round(p - half, sp.digits), round(p + half, sp.digits), now)
        st["tick"] = tk
        return tk

    def bars(self, s: str, tf: str, n: int) -> Bars:
        now = self.now_utc()
        self._roll(s, now)
        H = self.hist[s]
        if tf == "M1":
            return Bars(H["t"][-n:].copy(), H["o"][-n:].copy(), H["h"][-n:].copy(), H["l"][-n:].copy(),
                        H["c"][-n:].copy())
        sec = TF_SECONDS[tf]
        shift = 7200 if tf == "D1" else 0
        key = (H["t"] + shift) // sec
        mask = key < (int(now) + shift) // sec
        k = key[mask]
        if len(k) == 0:
            return Bars.empty()
        idx = np.r_[0, np.nonzero(np.diff(k))[0] + 1]
        last = np.r_[idx[1:] - 1, len(k) - 1]
        t = k[idx] * sec - shift
        o = H["o"][mask][idx]
        h = np.maximum.reduceat(H["h"][mask], idx)
        l = np.minimum.reduceat(H["l"][mask], idx)
        c = H["c"][mask][last]
        return Bars(t[-n:].astype(np.int64), o[-n:], h[-n:], l[-n:], c[-n:])

    def quote_usd(self, q: str) -> float:
        if q == "USD":
            return 1.0
        if q + "USD" in self.st:
            return self.st[q + "USD"]["price"]
        if "USD" + q in self.st:
            return 1.0 / self.st["USD" + q]["price"]
        return 1.0

    def calc_pnl(self, s: str, direction: int, vol: float, open_p: float, close_p: float) -> float:
        sp = self.specs[s]
        return (close_p - open_p) * direction * sp.contract * vol * self.quote_usd(sp.quote)

    def account(self):
        return None

    def status(self) -> dict:
        return dict(connected=True, ping_ms=0.0, trade_allowed=True, company="N3ON SIMULATOR")

    def shutdown(self):
        pass
