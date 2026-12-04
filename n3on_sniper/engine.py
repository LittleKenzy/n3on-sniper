from __future__ import annotations

import math
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from .feed import Bars, Tick
from .news import NewsService
from .risk import RiskManager
from .sessions import NY, SessionClock
from .strategy import Analysis, Setup, Strategy, grade_rank


@dataclass
class SymState:
    sym: str
    spec: object
    tick: Tick | None = None
    last_move: int = 0
    last_delta: float = 0.0
    flash_until: float = 0.0
    an: Analysis = field(default_factory=Analysis)
    m1: Bars | None = None
    m5: Bars | None = None
    h1: Bars | None = None
    d1: Bars | None = None
    m5_key: int = -1
    h1_key: int = -1
    retries: int = 0
    raided: set = field(default_factory=set)
    raid_until: float = 0.0
    raid_text: str = ""
    moves: int = 0


ACTIVE = ("ARMED", "PENDING")


class Engine:
    def __init__(self, cfg: dict, feed, executor, journal, mode: str):
        self.cfg = cfg
        self.feed = feed
        self.ex = executor
        self.journal = journal
        self.mode = mode
        self.clock = SessionClock(cfg)
        self.strategy = Strategy(cfg, self.clock)
        self.risk = RiskManager(cfg)
        self.syms: dict[str, SymState] = {s: SymState(s, feed.specs[s]) for s in feed.symbols}
        self.setups: dict[str, Setup] = {}
        self.seen: set[str] = set()
        self.logs: deque = deque(maxlen=500)
        self.stream: deque = deque(maxlen=300)
        self.queue: deque = deque()
        self.queued: set[str] = set()
        self.cur_minute = None
        self.cur_window = None
        self.paused = False
        self.halted = False
        self.day_key = None
        self.day_start_equity = 0.0
        self.day_start_utc = 0.0
        self.positions = []
        self.account: dict = {}
        self.status: dict = {}
        self.day = dict(pnl=0.0, wins=0, losses=0, trades=0)
        self.ticks_total = 0
        self.tps = 0.0
        self._tps_n = 0
        self._tps_t = time.time()
        self.loop_ms = 0.0
        self.analysis_ms = 0.0
        self.setups_today = 0
        self.trades_today = 0
        self.echo = False
        self.started = time.time()
        self._t_pos = 0.0
        self._t_day = 0.0
        self._t_status = 0.0
        self.link_down = False
        self.link_down_since = 0.0
        self.algo_off = False
        self._t_reconnect = 0.0
        self.show_news = True
        self.news = NewsService(cfg, self.log)
        self.news.start()
        for s in self.syms:
            self._enqueue(s)

    # ------------------------------------------------------------------ utils
    def now(self) -> float:
        return self.feed.now_utc()

    def log(self, msg: str, style: str = "white"):
        ts = datetime.fromtimestamp(self.now(), NY).strftime("%H:%M:%S")
        self.logs.append((ts, msg, style))
        self.journal.log(f"{datetime.now().isoformat(timespec='seconds')} | NY {ts} | {msg}")
        if self.echo:
            print(f"[NY {ts}] {msg}", flush=True)

    def _enqueue(self, s: str):
        if s not in self.queued:
            self.queue.append(s)
            self.queued.add(s)

    def active_setups(self, sym=None):
        return [su for su in self.setups.values() if su.status in ACTIVE and (sym is None or su.symbol == sym)]

    def stage_of(self, s: str, now: float):
        st = self.syms[s]
        for p in self.positions:
            if p.symbol == s:
                arrow = "▲" if p.direction > 0 else "▼"
                return f"IN TRADE {arrow} {p.r:+.1f}R", ("bold #00ff9c" if p.pnl >= 0 else "bold #ff4d6d")
        ev = self.news.blackout(s, now)
        if ev is not None:
            mins = (ev.t - now) / 60
            when = f"in {mins:.0f}m" if mins > 0 else f"+{-mins:.0f}m"
            return f"NEWS LOCK {ev.ccy} {when}", "bold black on #ffd23f" if int(now) % 2 else "bold #ffd23f"
        arm = self.active_setups(s)
        if arm:
            su = arm[-1]
            return f"ARMED {'▲' if su.direction > 0 else '▼'} {su.grade} {su.model.split()[0]}", "ARMED"
        if st.raid_until > now:
            return st.raid_text, "bold #ffd23f"
        return st.an.stage, st.an.stage_style

    def tradeable(self, st: SymState, direction: int, now: float):
        if self.link_down:
            return False, "MT5 disconnected"
        if self.algo_off:
            return False, "MT5 Algo Trading is OFF"
        if not self.clock.market_open(now):
            return False, "market closed"
        if st.tick is None or now - st.tick.t > 180:
            return False, "stale quotes"
        tm = getattr(st.spec, "trade_mode", 4)
        if tm in (0, 3):
            return False, "symbol trade disabled"
        if tm == 1 and direction < 0:
            return False, "long-only symbol"
        if tm == 2 and direction > 0:
            return False, "short-only symbol"
        ev = self.news.blackout(st.sym, now)
        if ev is not None:
            return False, f"news blackout {ev.ccy} {ev.title} @ {datetime.fromtimestamp(ev.t, NY):%H:%M} NY"
        return True, ""

    # ------------------------------------------------------------------ main step
    def step(self):
        t0 = time.perf_counter()
        now = self.now()
        m = int(now // 60)
        if m != self.cur_minute:
            first = self.cur_minute is None
            self.cur_minute = m
            if not first:
                for s in self.syms:
                    self._enqueue(s)
            self._session_events(now)
            self._news_events(now)
        ticks = {}
        for s, st in self.syms.items():
            tk = self.feed.tick(s)
            if tk is not None:
                self._on_tick(st, tk, now)
            if st.tick is not None:
                ticks[s] = st.tick
        self.ex.on_ticks(ticks)
        self._refresh(now)
        self._process_setups(now)
        self._manage(now)
        self._analysis(now)
        self.loop_ms = (time.perf_counter() - t0) * 1000
        el = time.time() - self._tps_t
        if el >= 1.0:
            self.tps = self._tps_n / el
            self._tps_n = 0
            self._tps_t = time.time()

    def _news_events(self, now: float):
        for ev, mins in self.news.announcements(now):
            fc = f" | fcst {ev.forecast}" if ev.forecast else ""
            pv = f" prev {ev.previous}" if ev.previous else ""
            if mins > 0:
                self.log(f"HIGH IMPACT in {mins}m: {ev.ccy} {ev.title}{fc}{pv} - {ev.ccy} pairs locked "
                         f"±{self.news.bo_before / 60:.0f}m", "bold black on #ffd23f")
            else:
                self.log(f"HIGH IMPACT NOW: {ev.ccy} {ev.title}{fc}{pv} - expect volatility", "bold white on #b8002e")

    def _session_events(self, now: float):
        kind, w = self.clock.classify(now)
        name = w.name if w else None
        if name != self.cur_window:
            if w is not None and kind == "SB":
                self.log(f">>> {w.name} OPEN {w.label()} NY - hunting raid > MSS > FVG on every pair", "bold #ff3df2")
            elif w is not None:
                self.log(f">>> {w.name} active {w.label()} NY - sniper entries enabled", "bold #00f0ff")
            elif self.cur_window is not None:
                self.log(f"<<< {self.cur_window} closed", "#8a93a6")
            self.cur_window = name

    # ------------------------------------------------------------------ ticks
    def _on_tick(self, st: SymState, tk: Tick, now: float):
        old = st.tick
        if old is None:
            st.tick = tk
            return
        if tk.bid == old.bid and tk.ask == old.ask:
            st.tick = tk
            return
        d = tk.bid - old.bid
        sp = st.spec
        st.last_move = 1 if d > 0 else (-1 if d < 0 else 0)
        st.last_delta = d / sp.pip
        st.flash_until = time.time() + 0.6
        st.tick = tk
        st.moves += 1
        self.ticks_total += 1
        self._tps_n += 1
        comment, cstyle = self._micro(st, tk, now)
        self.stream.append((now, st.sym, st.last_move, tk.bid, st.last_delta, (tk.ask - tk.bid) / sp.pip,
                            comment, cstyle))

    def _micro(self, st: SymState, tk: Tick, now: float):
        an = st.an
        pip = st.spec.pip
        p = tk.bid
        up = dn = None
        for lv in an.levels:
            key = (lv.label, round(lv.price, 6))
            if lv.side == "BSL":
                if p > lv.price and key not in st.raided:
                    st.raided.add(key)
                    st.raid_until = now + 300
                    st.raid_text = f"BSL RAID {lv.label}"
                    if lv.major or lv.label.startswith("M5"):
                        self.log(f"{st.sym} raiding {lv.label} {lv.price:.{st.spec.digits}f} - buy-side liquidity "
                                 f"taken, watching for MSS ▼", "bold #ffd23f")
                    return f"RAID {lv.label} {lv.price:.{st.spec.digits}f} > watch MSS ▼", "bold #ffd23f"
                if lv.price >= p and (up is None or lv.price < up.price):
                    up = lv
            else:
                if p < lv.price and key not in st.raided:
                    st.raided.add(key)
                    st.raid_until = now + 300
                    st.raid_text = f"SSL RAID {lv.label}"
                    if lv.major or lv.label.startswith("M5"):
                        self.log(f"{st.sym} raiding {lv.label} {lv.price:.{st.spec.digits}f} - sell-side liquidity "
                                 f"taken, watching for MSS ▲", "bold #ffd23f")
                    return f"RAID {lv.label} {lv.price:.{st.spec.digits}f} > watch MSS ▲", "bold #ffd23f"
                if lv.price <= p and (dn is None or lv.price > dn.price):
                    dn = lv
        for su in self.active_setups(st.sym):
            if su.direction > 0:
                dist = (tk.ask - su.entry) / pip
                return f"ARMED LONG {su.grade} entry {dist:.1f}p away", "bold #00f0ff"
            dist = (su.entry - tk.bid) / pip
            return f"ARMED SHORT {su.grade} entry {dist:.1f}p away", "bold #00f0ff"
        for top, bot, d in an.fvgs:
            if bot <= p <= top:
                return f"inside {'bull' if d > 0 else 'bear'} FVG {bot:.{st.spec.digits}f}-{top:.{st.spec.digits}f}", \
                       "#ff7af6"
        parts = []
        if up is not None:
            parts.append(f"BSL {up.label} +{(up.price - p) / pip:.1f}p")
        if dn is not None:
            parts.append(f"SSL {dn.label} -{(p - dn.price) / pip:.1f}p")
        if an.zone != "--":
            parts.append(f"{an.zone} {an.zone_pct * 100:.0f}%")
        return "  ".join(parts) if parts else "scanning", "#6b7a90"

    # ------------------------------------------------------------------ account / positions
    def _refresh(self, now: float):
        t = time.time()
        if t - self._t_pos >= (0.4 if self.ex.kind == "LIVE" else 0.0):
            self._t_pos = t
            try:
                self.positions = self.ex.positions()
                acc = self.ex.account()
                if acc:
                    self.account = acc
            except Exception as e:
                self.log(f"position refresh error: {e!r}", "red")
        if t - self._t_status >= 2.0:
            self._t_status = t
            try:
                self.status = self.feed.status()
            except Exception:
                self.status = dict(self.status, connected=False)
            self._watch_link(t)
        dk = self.clock.day_key(now)
        eq = float(self.account.get("equity", 0.0) or 0.0)
        if dk != self.day_key and eq > 0:
            self.day_key = dk
            self.day_start_equity = eq
            self.day_start_utc = self.clock.ny_midnight_utc(now)
            self.halted = False
            self.setups_today = 0
            self.trades_today = 0
            for st in self.syms.values():
                st.raided.clear()
            self.log(f"Trading day {dk} | start equity {eq:,.2f}", "#8a93a6")
        if self.day_start_equity > 0 and not self.halted:
            dd = (eq - self.day_start_equity) / self.day_start_equity * 100
            if dd <= -float(self.cfg["risk"]["daily_loss_limit_pct"]):
                self.halted = True
                self.log(f"DAILY LOSS LIMIT {dd:.2f}% - new entries halted until next NY day", "bold white on #8b0000")
        if t - self._t_day >= 5.0 and self.day_start_utc:
            self._t_day = t
            try:
                self.day = self.ex.day_stats(self.day_start_utc)
            except Exception:
                pass

    def _watch_link(self, t: float):
        """Runtime MT5 health: block entries while offline / Algo Trading off, auto re-attach the terminal."""
        if self.feed.kind != "MT5":
            return
        up = bool(self.status.get("connected"))
        if not up and not self.link_down:
            self.link_down = True
            self.link_down_since = t
            self.log("MT5 DISCONNECTED - new entries blocked. Check the MT5 terminal / internet / login.",
                     "bold white on #b8002e")
        elif up and self.link_down:
            self.link_down = False
            self.log(f"MT5 RECONNECTED after {t - self.link_down_since:.0f}s - trading resumed", "bold black on #00ff9c")
        if self.link_down and t - self._t_reconnect >= float(self.cfg.get("preflight", {}).get("reconnect_sec", 10)):
            self._t_reconnect = t
            try:
                if self.feed.reconnect():
                    self.status = self.feed.status()
                    self.journal.log("MT5 terminal re-attached (waiting for broker connection)")
            except Exception as e:
                self.journal.log(f"reconnect error {e!r}")
        if self.ex.kind == "LIVE" and up:
            algo = bool(self.status.get("trade_allowed"))
            if not algo and not self.algo_off:
                self.algo_off = True
                self.log("MT5 'Algo Trading' is OFF - entries blocked. Click Algo Trading (Ctrl+E) in MT5.",
                         "bold white on #b8002e")
            elif algo and self.algo_off:
                self.algo_off = False
                self.log("MT5 Algo Trading ON - entries enabled", "bold black on #00ff9c")

    # ------------------------------------------------------------------ setups
    def _end(self, su: Setup, status: str, note: str, now: float, style="#8a93a6"):
        if su.status == "PENDING" and su.order_ticket and status != "FILLED":
            try:
                self.ex.cancel(su.order_ticket)
            except Exception:
                pass
        su.status = status
        su.note = note
        su.ended = now
        self.log(f"{su.symbol} {'LONG' if su.direction > 0 else 'SHORT'} {su.grade} setup {status}: {note}", style)

    def _process_setups(self, now: float):
        for su in list(self.setups.values()):
            if su.status not in ACTIVE:
                if su.ended and now - su.ended > 900:
                    self.setups.pop(su.id, None)
                continue
            st = self.syms[su.symbol]
            tk = st.tick
            if tk is None:
                continue
            if su.status == "PENDING" and self.ex.kind == "LIVE" and time.time() - getattr(su, "_chk", 0) > 0.5:
                su._chk = time.time()
                state = self.ex.pending_state(su.order_ticket)
                if state == "filled":
                    su.status, su.ended = "FILLED", now
                    self.trades_today += 1
                    self.log(f"LIMIT FILLED {su.symbol} #{su.order_ticket} {su.lots} lot @ {su.entry}", "bold #00ff9c")
                    continue
                if state == "gone":
                    su.order_ticket = 0
                    self._end(su, "CANCELLED", "pending order removed externally", now)
                    continue
            if now > su.expires:
                self._end(su, "EXPIRED", "no retrace into FVG before expiry", now)
                continue
            if su.direction > 0:
                if tk.bid <= su.sl:
                    self._end(su, "INVALID", "SL level traded before entry", now)
                elif tk.bid >= su.tp:
                    self._end(su, "MISSED", "price reached target without retrace", now)
                elif su.status == "ARMED" and tk.ask <= su.entry:
                    self._trigger(su, st, tk, now)
            else:
                if tk.ask >= su.sl:
                    self._end(su, "INVALID", "SL level traded before entry", now)
                elif tk.ask <= su.tp:
                    self._end(su, "MISSED", "price reached target without retrace", now)
                elif su.status == "ARMED" and tk.bid >= su.entry:
                    self._trigger(su, st, tk, now)

    def _pending_count(self):
        return sum(1 for su in self.setups.values() if su.status == "PENDING")

    def _prechecks(self, su: Setup, st: SymState, now: float, price: float):
        if self.paused:
            return False, "trading paused (signal only)"
        ok, why = self.tradeable(st, su.direction, now)
        if not ok:
            return False, why
        ok, why = self.risk.can_open(su, self.positions, self.halted, self._pending_count())
        if not ok:
            return False, why
        if not self.risk.spread_ok(st.tick.ask - st.tick.bid, price, su.sl):
            return False, "spread too wide vs SL"
        return True, ""

    def _comment(self, su: Setup):
        tag = self.cfg["comment_tag"]
        short = {"SILVER BULLET": "SB", "ICT SNIPER": "SNP", "SNIPER OFF-KZ": "OFF"}.get(su.model, "N3")
        return f"{tag} {short} {su.grade}"

    def _trigger(self, su: Setup, st: SymState, tk: Tick, now: float):
        if self.link_down or self.algo_off:
            return  # keep the setup ARMED; it can still fire once MT5 is back
        price = tk.ask if su.direction > 0 else tk.bid
        ok, why = self._prechecks(su, st, now, price)
        if not ok:
            self._end(su, "SKIPPED", why, now, "#ff9f43")
            return
        equity = float(self.account.get("equity", 0.0) or 0.0)
        lots, risk_money, info = self.risk.size(su, st.spec, price, su.sl, equity, self.feed.calc_pnl)
        if lots <= 0:
            self._end(su, "SKIPPED", info, now, "#ff9f43")
            return
        meta = dict(grade=su.grade, model=su.model, setup=su.id)
        ok, msg, ticket, fill = self.ex.open_market(su.symbol, su.direction, lots, su.sl, su.tp, self._comment(su), meta)
        if ok:
            su.status, su.ended, su.lots = "FILLED", now, lots
            self.trades_today += 1
            rr = abs(su.tp - fill) / max(abs(fill - su.sl), 1e-12)
            self.log(f"ENTRY {su.symbol} {'BUY' if su.direction > 0 else 'SELL'} {lots} lot @ {fill} | SL {su.sl:.{st.spec.digits}f}"
                     f" TP {su.tp:.{st.spec.digits}f} | RR {rr:.2f} | risk {risk_money:,.2f} ({info}) | {msg}",
                     "bold black on #00ff9c")
        else:
            self._end(su, "FAILED", msg, now, "bold #ff4d6d")

    def _place_limit(self, su: Setup, now: float):
        st = self.syms[su.symbol]
        tk = st.tick
        if tk is None:
            return
        if (su.direction > 0 and tk.ask <= su.entry) or (su.direction < 0 and tk.bid >= su.entry):
            return  # already in zone: touch trigger fires at market
        ok, why = self._prechecks(su, st, now, su.entry)
        if not ok:
            su.note = why
            return
        equity = float(self.account.get("equity", 0.0) or 0.0)
        lots, risk_money, info = self.risk.size(su, st.spec, su.entry, su.sl, equity, self.feed.calc_pnl)
        if lots <= 0:
            su.note = info
            return
        meta = dict(grade=su.grade, model=su.model, setup=su.id)
        ok, msg, ticket = self.ex.place_limit(su.symbol, su.direction, lots, su.entry, su.sl, su.tp,
                                              self._comment(su), meta)
        if ok:
            su.status, su.order_ticket, su.lots = "PENDING", ticket, lots
            self.log(f"LIMIT placed {su.symbol} {lots} lot @ {su.entry} risk {risk_money:,.2f} ({info}) {msg}", "bold #00f0ff")
        else:
            su.note = msg
            self.log(f"limit order failed {su.symbol}: {msg} - falling back to touch entry", "#ff9f43")

    # ------------------------------------------------------------------ management
    def _manage(self, now: float):
        mg = self.cfg["management"]
        for p in list(self.positions):
            st = self.syms.get(p.symbol)
            if st is None or st.tick is None:
                continue
            price = st.tick.bid if p.direction > 0 else st.tick.ask
            ir = p.init_risk
            if ir <= 0:
                continue
            p.r = (price - p.entry) * p.direction / ir
            if p.meta.get("next_try", 0) > time.time():
                continue
            try:
                self._manage_one(p, st, now, mg)
            except Exception as e:
                self.ex.update_meta(p, next_try=time.time() + 10)
                self.log(f"manage error #{p.ticket}: {e!r}", "red")

    def _manage_one(self, p, st: SymState, now: float, mg: dict):
        ir = p.init_risk
        spec = st.spec
        mx = float(mg.get("max_trade_minutes", 0) or 0)
        if mx and now - p.open_time > mx * 60:
            ok, msg = self.ex.close(p, None, "TIME")
            self.log(f"TIME EXIT #{p.ticket} {p.symbol} after {mx:.0f}m: {msg}", "#ffd23f")
            if not ok:
                self.ex.update_meta(p, next_try=time.time() + 15)
            return
        if not p.meta.get("partial_done") and float(mg["partial_pct"]) > 0 and p.r >= float(mg["partial_at_r"]):
            step = spec.vol_step or 0.01
            vol = math.floor(p.volume * float(mg["partial_pct"]) / 100.0 / step + 1e-9) * step
            vol = round(vol, 2)
            if vol >= spec.vol_min and p.volume - vol >= spec.vol_min - 1e-9:
                ok, msg = self.ex.close(p, vol, "TP1")
                if ok:
                    self.log(f"TP1 partial {vol} lot #{p.ticket} {p.symbol} at {p.r:.2f}R", "bold #00ff9c")
                    self.ex.update_meta(p, partial_done=True)
                else:
                    self.ex.update_meta(p, next_try=time.time() + 10)
                    self.log(f"partial failed #{p.ticket}: {msg}", "#ff9f43")
                return
            self.ex.update_meta(p, partial_done=True)
        if not p.meta.get("be_done") and p.r >= float(mg["breakeven_at_r"]):
            new_sl = p.entry + p.direction * float(mg["be_lock_r"]) * ir
            if self._better(p, new_sl):
                ok, msg = self.ex.modify_sl(p, new_sl)
                if ok:
                    self.log(f"SL -> BE+ #{p.ticket} {p.symbol} {new_sl:.{spec.digits}f}", "#00f0ff")
                    self.ex.update_meta(p, be_done=True)
                else:
                    self.ex.update_meta(p, next_try=time.time() + 10)
                    self.log(f"BE move failed #{p.ticket}: {msg}", "#ff9f43")
                return
            self.ex.update_meta(p, be_done=True)
        if p.r >= float(mg["trail_at_r"]):
            lock = math.floor(p.r) - 1
            new_sl = p.entry + p.direction * lock * ir
            if self._better(p, new_sl, min_gain=0.25 * ir):
                ok, msg = self.ex.modify_sl(p, new_sl)
                if ok:
                    self.log(f"TRAIL #{p.ticket} {p.symbol} lock +{lock}R SL {new_sl:.{spec.digits}f}", "#00f0ff")
                else:
                    self.ex.update_meta(p, next_try=time.time() + 10)

    @staticmethod
    def _better(p, new_sl: float, min_gain: float = 0.0) -> bool:
        if not p.sl:
            return True
        return (new_sl - p.sl) * p.direction > min_gain

    # ------------------------------------------------------------------ analysis
    def _peer_m1(self, sym: str):
        st = self.syms.get(sym)
        return st.m1 if st else None

    def _analysis(self, now: float):
        n = int(self.cfg["analysis_per_step"])
        did = 0
        t0 = time.perf_counter()
        while self.queue and did < n:
            s = self.queue.popleft()
            self.queued.discard(s)
            try:
                self._analyze(s, now)
            except Exception as e:
                self.log(f"analysis error {s}: {e!r}", "red")
                self.journal.log(traceback.format_exc())
            did += 1
        if did:
            self.analysis_ms = (time.perf_counter() - t0) * 1000 / did

    def _analyze(self, s: str, now: float):
        st = self.syms[s]
        f = self.feed
        st.m1 = f.bars(s, "M1", 300)
        k5, kh = int(now // 300), int(now // 900)
        if st.m5 is None or st.m5_key != k5:
            st.m5, st.m5_key = f.bars(s, "M5", 600), k5
        if st.h1 is None or st.h1_key != kh:
            st.h1, st.d1, st.h1_key = f.bars(s, "H1", 200), f.bars(s, "D1", 10), kh
        expect = int(now // 60) * 60 - 60
        if (len(st.m1) and st.m1.t[-1] < expect and st.tick is not None and now - st.tick.t < 60
                and st.retries < 3):
            st.retries += 1
            self._enqueue(s)  # broker has not printed the closed bar yet - retry shortly
            return
        st.retries = 0
        old = st.an.stage
        an, setups = self.strategy.analyze(s, st.spec, st.m1, st.m5, st.h1, st.d1, st.tick, now, self._peer_m1)
        st.an = an
        if an.stage != old and (an.stage.startswith("MSS") or "SWEPT" in an.stage):
            style = "#ff7af6" if an.stage.startswith("MSS") else "#ffd23f"
            self.log(f"{s} {an.stage}", style)
        min_g = self.cfg["strategy"]["min_grade"]
        for su in setups:
            if su.id in self.seen:
                continue
            self.seen.add(su.id)
            if grade_rank(su.grade) < grade_rank(min_g):
                self.log(f"{s} {su.model} grade {su.grade} filtered (< {min_g})", "#5f6b7a")
                continue
            for old_su in self.active_setups(s):
                if old_su.direction == su.direction:
                    self._end(old_su, "REPLACED", "fresher raid on same side", now)
            self.setups[su.id] = su
            self.setups_today += 1
            d = st.spec.digits
            style = {"A+": "bold black on #00ff9c", "A": "bold #00ff9c", "B": "bold #ffd23f"}.get(su.grade, "#ff9f43")
            self.log(f"SETUP {su.model} {s} {'LONG' if su.direction > 0 else 'SHORT'} [{su.grade}/{su.score}] "
                     f"entry {su.entry:.{d}f} SL {su.sl:.{d}f} TP {su.tp:.{d}f} ({su.tp_label}) RR {su.rr} | "
                     f"{', '.join(su.confluences)}", style)
            self.journal.signal(su)
            if self.cfg["strategy"]["entry_mode"] == "limit" and self.ex.supports_limit:
                self._place_limit(su, now)

    # ------------------------------------------------------------------ controls
    def toggle_pause(self):
        self.paused = not self.paused
        self.log("AUTO-TRADING PAUSED (signals only)" if self.paused else "AUTO-TRADING RESUMED",
                 "bold #ffd23f" if self.paused else "bold #00ff9c")

    def flatten(self):
        now = self.now()
        for su in self.active_setups():
            self._end(su, "CANCELLED", "flatten", now)
        for p in list(self.positions):
            ok, msg = self.ex.close(p, None, "FLATTEN")
            self.log(f"FLATTEN #{p.ticket} {p.symbol}: {msg}", "bold #ffd23f" if ok else "bold #ff4d6d")

    def toggle_news(self):
        self.show_news = not self.show_news

    def shutdown(self):
        self.news.stop()
        now = self.now()
        for su in self.active_setups():
            if su.status == "PENDING":
                self._end(su, "CANCELLED", "engine shutdown", now)
        try:
            self.ex.shutdown()
        finally:
            self.feed.shutdown()
