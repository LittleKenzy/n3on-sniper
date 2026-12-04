from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .feed import mt5, round_price


@dataclass
class Position:
    ticket: int
    symbol: str
    direction: int
    volume: float
    entry: float
    sl: float
    tp: float
    price: float
    pnl: float
    open_time: float
    meta: dict = field(default_factory=dict)
    r: float = 0.0

    @property
    def init_risk(self) -> float:
        return float(self.meta.get("init_risk", 0.0))


def _noop(msg, style="white"):
    pass


# --------------------------------------------------------------------------- PAPER
class PaperExecutor:
    kind = "PAPER"
    supports_limit = False

    def __init__(self, feed, cfg: dict, journal):
        self.feed = feed
        self.cfg = cfg
        self.journal = journal
        self.logf = _noop
        self.balance = float(cfg["paper"]["starting_balance"])
        self.pos: dict[int, Position] = {}
        self.closed: list[dict] = []
        self.next_ticket = 1000001
        self.ticks = {}

    def on_ticks(self, ticks: dict):
        self.ticks = ticks
        for p in list(self.pos.values()):
            tk = ticks.get(p.symbol)
            if tk is None:
                continue
            if p.direction > 0:
                p.price = tk.bid
                if p.sl and tk.bid <= p.sl:
                    self._close(p, p.volume, tk.bid, "SL")
                    continue
                if p.tp and tk.bid >= p.tp:
                    self._close(p, p.volume, p.tp, "TP")
                    continue
            else:
                p.price = tk.ask
                if p.sl and tk.ask >= p.sl:
                    self._close(p, p.volume, tk.ask, "SL")
                    continue
                if p.tp and tk.ask <= p.tp:
                    self._close(p, p.volume, p.tp, "TP")
                    continue
            p.pnl = self.feed.calc_pnl(p.symbol, p.direction, p.volume, p.entry, p.price)

    def open_market(self, sym, direction, lots, sl, tp, comment, meta):
        tk = self.ticks.get(sym) or self.feed.tick(sym)
        if tk is None:
            return False, "no tick", 0, 0.0
        price = tk.ask if direction > 0 else tk.bid
        t = self.next_ticket
        self.next_ticket += 1
        m = dict(meta)
        m["init_risk"] = abs(price - sl)
        m["open_time"] = self.feed.now_utc()
        self.pos[t] = Position(t, sym, direction, lots, price, sl, tp, price, 0.0, m["open_time"], m)
        self.journal.trade("OPEN", ticket=t, symbol=sym, dir=direction, lots=lots, price=price, sl=sl, tp=tp,
                           grade=m.get("grade", ""), model=m.get("model", ""))
        return True, f"paper #{t} {lots} @ {price}", t, price

    def _close(self, p: Position, vol: float, price: float, reason: str):
        vol = min(vol, p.volume)
        pnl = self.feed.calc_pnl(p.symbol, p.direction, vol, p.entry, price)
        self.balance += pnl
        full = vol >= p.volume - 1e-9
        self.closed.append(dict(ticket=p.ticket, symbol=p.symbol, pnl=pnl, reason=reason,
                                time=self.feed.now_utc(), final=full))
        if full:
            self.pos.pop(p.ticket, None)
        else:
            p.volume = round(p.volume - vol, 2)
        self.journal.trade("CLOSE" if full else "PARTIAL", ticket=p.ticket, symbol=p.symbol, dir=p.direction,
                           lots=vol, price=price, pnl=round(pnl, 2), reason=reason)
        style = "bold #00ff9c" if pnl >= 0 else "bold #ff4d6d"
        self.logf(f"{'CLOSED' if full else 'PARTIAL'} #{p.ticket} {p.symbol} {vol} lot @ {price} "
                  f"[{reason}] P/L {pnl:+.2f}", style)

    def close(self, p: Position, volume=None, reason="MANUAL"):
        tk = self.ticks.get(p.symbol) or self.feed.tick(p.symbol)
        if tk is None:
            return False, "no tick"
        self._close(p, volume or p.volume, tk.bid if p.direction > 0 else tk.ask, reason)
        return True, "closed"

    def modify_sl(self, p: Position, sl: float):
        if p.ticket in self.pos:
            self.pos[p.ticket].sl = sl
            return True, "ok"
        return False, "no position"

    def update_meta(self, p: Position, **kw):
        p.meta.update(kw)

    def positions(self):
        return list(self.pos.values())

    def account(self):
        fl = sum(p.pnl for p in self.pos.values())
        return dict(login="PAPER", server=self.feed.kind, name="Paper", currency="USD", balance=self.balance,
                    equity=self.balance + fl, margin_free=self.balance + fl, leverage=0, trade_mode=-1, profit=fl)

    def day_stats(self, since: float):
        recs = [c for c in self.closed if c["time"] >= since]
        per: dict[int, float] = {}
        for c in recs:
            per[c["ticket"]] = per.get(c["ticket"], 0.0) + c["pnl"]
        closed = {k: v for k, v in per.items() if k not in self.pos}
        return dict(pnl=sum(c["pnl"] for c in recs), wins=sum(1 for v in closed.values() if v > 0),
                    losses=sum(1 for v in closed.values() if v <= 0), trades=len(closed))

    # limit orders are emulated by the engine's touch trigger in paper mode
    def pending_state(self, ticket):
        return "gone"

    def cancel(self, ticket):
        return True

    def shutdown(self):
        pass


# --------------------------------------------------------------------------- LIVE
class LiveExecutor:
    kind = "LIVE"
    supports_limit = True

    def __init__(self, feed, cfg: dict, journal):
        self.feed = feed
        self.cfg = cfg
        self.journal = journal
        self.logf = _noop
        self.magic = int(cfg["magic"])
        self.dev = int(cfg["deviation_points"])
        os.makedirs(cfg["state_dir"], exist_ok=True)
        self.state_path = os.path.join(cfg["state_dir"], f"live_{self.magic}.json")
        self.meta: dict[str, dict] = {}
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    self.meta = json.load(f)
            except Exception:
                self.meta = {}
        self._known: dict[int, str] = {}

    def _save(self):
        try:
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(self.meta, f, indent=1)
        except Exception:
            pass

    @staticmethod
    def _fillings(spec):
        out = []
        if spec.filling & 1:
            out.append(mt5.ORDER_FILLING_FOK)
        if spec.filling & 2:
            out.append(mt5.ORDER_FILLING_IOC)
        out.append(mt5.ORDER_FILLING_RETURN)
        return out

    def _send(self, req: dict, spec):
        last = "no filling mode accepted"
        for fill in self._fillings(spec):
            req["type_filling"] = fill
            r = mt5.order_send(req)
            if r is None:
                last = f"order_send returned None {mt5.last_error()}"
                continue
            if r.retcode == mt5.TRADE_RETCODE_INVALID_FILL:
                last = "invalid filling"
                continue
            return r, None
        return None, last

    def on_ticks(self, ticks: dict):
        pass

    def open_market(self, sym, direction, lots, sl, tp, comment, meta):
        spec = self.feed.specs[sym]
        last = "requotes"
        for _ in range(3):
            tk = mt5.symbol_info_tick(spec.broker)
            if tk is None:
                return False, f"no tick {mt5.last_error()}", 0, 0.0
            price = tk.ask if direction > 0 else tk.bid
            req = dict(action=mt5.TRADE_ACTION_DEAL, symbol=spec.broker, volume=float(lots),
                       type=mt5.ORDER_TYPE_BUY if direction > 0 else mt5.ORDER_TYPE_SELL, price=price,
                       sl=round_price(sl, spec), tp=round_price(tp, spec), deviation=self.dev,
                       magic=self.magic, comment=comment[:31], type_time=mt5.ORDER_TIME_GTC)
            r, err = self._send(req, spec)
            if r is None:
                return False, err, 0, 0.0
            if r.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED, mt5.TRADE_RETCODE_DONE_PARTIAL):
                ticket = int(r.order)
                fill = float(r.price) if r.price else float(price)
                m = dict(meta)
                m["init_risk"] = abs(fill - sl)
                m["open_time"] = time.time()
                self.meta[str(ticket)] = m
                self._save()
                self.journal.trade("OPEN", ticket=ticket, symbol=sym, dir=direction, lots=r.volume, price=fill,
                                   sl=sl, tp=tp, grade=m.get("grade", ""), model=m.get("model", ""))
                return True, f"#{ticket} {r.volume} @ {fill}", ticket, fill
            if r.retcode in (mt5.TRADE_RETCODE_REQUOTE, mt5.TRADE_RETCODE_PRICE_CHANGED,
                             mt5.TRADE_RETCODE_PRICE_OFF):
                last = f"{r.retcode} {r.comment}"
                continue
            return False, f"retcode {r.retcode} {r.comment}", 0, 0.0
        return False, last, 0, 0.0

    def place_limit(self, sym, direction, lots, entry, sl, tp, comment, meta):
        spec = self.feed.specs[sym]
        req = dict(action=mt5.TRADE_ACTION_PENDING, symbol=spec.broker, volume=float(lots),
                   type=mt5.ORDER_TYPE_BUY_LIMIT if direction > 0 else mt5.ORDER_TYPE_SELL_LIMIT,
                   price=round_price(entry, spec), sl=round_price(sl, spec), tp=round_price(tp, spec),
                   deviation=self.dev, magic=self.magic, comment=comment[:31], type_time=mt5.ORDER_TIME_GTC)
        r, err = self._send(req, spec)
        if r is None:
            return False, err, 0
        if r.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            m = dict(meta)
            m["init_risk"] = abs(entry - sl)
            m["open_time"] = time.time()
            self.meta[str(int(r.order))] = m
            self._save()
            return True, f"limit #{r.order} @ {entry}", int(r.order)
        return False, f"retcode {r.retcode} {r.comment}", 0

    def pending_state(self, ticket: int) -> str:
        if mt5.orders_get(ticket=ticket):
            return "open"
        if mt5.positions_get(ticket=ticket):
            return "filled"
        return "gone"

    def cancel(self, ticket: int):
        if not mt5.orders_get(ticket=ticket):
            return True
        r = mt5.order_send(dict(action=mt5.TRADE_ACTION_REMOVE, order=int(ticket)))
        return bool(r and r.retcode == mt5.TRADE_RETCODE_DONE)

    def positions(self):
        ps = mt5.positions_get()
        if ps is None:  # IPC error / terminal offline: keep last known state, never fake "closed"
            return getattr(self, "_last_out", [])
        out = []
        seen = set()
        for p in ps:
            if p.magic != self.magic:
                continue
            sym = self.feed.rev.get(p.symbol)
            if not sym:
                continue
            d = 1 if p.type == mt5.POSITION_TYPE_BUY else -1
            key = str(p.identifier)
            m = self.meta.get(key)
            if m is None:
                m = {"open_time": p.time - self.feed.offset * 3600}
                if p.sl and (p.sl - p.price_open) * d < 0:
                    m["init_risk"] = abs(p.price_open - p.sl)
                self.meta[key] = m
                self._save()
            seen.add(p.ticket)
            self._known[p.ticket] = sym
            out.append(Position(ticket=p.ticket, symbol=sym, direction=d, volume=p.volume, entry=p.price_open,
                                sl=p.sl, tp=p.tp, price=p.price_current, pnl=p.profit + p.swap,
                                open_time=float(m.get("open_time", time.time())), meta=m))
        for t in [t for t in self._known if t not in seen]:
            sym = self._known.pop(t)
            deals = mt5.history_deals_get(position=t) or []
            pnl = sum(x.profit + x.swap + x.commission + getattr(x, "fee", 0.0) for x in deals)
            reason = ""
            if deals:
                rr = deals[-1].reason
                reason = {mt5.DEAL_REASON_SL: "SL", mt5.DEAL_REASON_TP: "TP"}.get(rr, "CLOSED")
            self.journal.trade("CLOSE", ticket=t, symbol=sym, pnl=round(pnl, 2), reason=reason)
            self.logf(f"CLOSED #{t} {sym} [{reason}] P/L {pnl:+.2f}", "bold #00ff9c" if pnl >= 0 else "bold #ff4d6d")
            self.meta.pop(str(t), None)
            self._save()
        self._last_out = out
        return out

    def modify_sl(self, p: Position, sl: float):
        spec = self.feed.specs[p.symbol]
        req = dict(action=mt5.TRADE_ACTION_SLTP, symbol=spec.broker, position=p.ticket,
                   sl=round_price(sl, spec), tp=p.tp, magic=self.magic)
        r = mt5.order_send(req)
        if r is not None and r.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_NO_CHANGES):
            return True, "ok"
        return False, f"{getattr(r, 'retcode', None)} {getattr(r, 'comment', mt5.last_error())}"

    def close(self, p: Position, volume=None, reason="MANUAL"):
        spec = self.feed.specs[p.symbol]
        tk = mt5.symbol_info_tick(spec.broker)
        if tk is None:
            return False, "no tick"
        vol = float(volume or p.volume)
        req = dict(action=mt5.TRADE_ACTION_DEAL, symbol=spec.broker, volume=vol,
                   type=mt5.ORDER_TYPE_SELL if p.direction > 0 else mt5.ORDER_TYPE_BUY, position=p.ticket,
                   price=tk.bid if p.direction > 0 else tk.ask, deviation=self.dev, magic=self.magic,
                   comment=f"{self.cfg['comment_tag']} {reason}"[:31], type_time=mt5.ORDER_TIME_GTC)
        r, err = self._send(req, spec)
        if r is None:
            return False, err
        if r.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            if vol < p.volume - 1e-9:
                self.journal.trade("PARTIAL", ticket=p.ticket, symbol=p.symbol, lots=vol, price=r.price,
                                   reason=reason)
                self.logf(f"PARTIAL #{p.ticket} {p.symbol} {vol} lot @ {r.price} [{reason}]", "bold #00ff9c")
            return True, f"closed {vol} @ {r.price}"
        return False, f"retcode {r.retcode} {r.comment}"

    def update_meta(self, p: Position, **kw):
        m = self.meta.setdefault(str(p.ticket), p.meta)
        m.update(kw)
        p.meta = m
        self._save()

    def account(self):
        return self.feed.account()

    def day_stats(self, since: float):
        frm = datetime.fromtimestamp(since - 2 * 86400, tz=timezone.utc)
        to = datetime.now(timezone.utc) + timedelta(days=2)
        deals = mt5.history_deals_get(frm, to) or []
        off = self.feed.offset * 3600
        pnl = 0.0
        per: dict[int, float] = {}
        for d in deals:
            if d.magic != self.magic or d.time - off < since:
                continue
            v = d.profit + d.swap + d.commission + getattr(d, "fee", 0.0)
            pnl += v
            if d.entry in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY, mt5.DEAL_ENTRY_INOUT):
                per[d.position_id] = per.get(d.position_id, 0.0) + v
        open_ids = {p.identifier for p in (mt5.positions_get() or []) if p.magic == self.magic}
        closed = {k: v for k, v in per.items() if k not in open_ids}
        return dict(pnl=pnl, wins=sum(1 for v in closed.values() if v > 0),
                    losses=sum(1 for v in closed.values() if v <= 0), trades=len(closed))

    def shutdown(self):
        self._save()
