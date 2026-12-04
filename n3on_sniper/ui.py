from __future__ import annotations

import time
from datetime import datetime, timezone

from rich import box
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .sessions import NY

NEON = ["#00f0ff", "#00c8ff", "#3d8bff", "#7a5cff", "#b04cff", "#ff3df2", "#ff3d9a", "#ff5f7a",
        "#ff3d9a", "#ff3df2", "#b04cff", "#7a5cff", "#3d8bff", "#00c8ff"]
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
UP = "#00ff9c"
DN = "#ff4d6d"
DIM = "#5f6b7a"
GRADE_STYLE = {"A+": "bold black on #00ff9c", "A": "bold #00ff9c", "B": "bold #ffd23f", "C": "bold #ff9f43"}
STATUS_STYLE = {"ARMED": "bold #00f0ff", "PENDING": "bold #7fdbff", "FILLED": "bold #00ff9c",
                "EXPIRED": DIM, "INVALID": "#ff6b6b", "MISSED": "#c9a227", "SKIPPED": "#ff9f43",
                "FAILED": "bold #ff4d6d", "REPLACED": DIM, "CANCELLED": DIM}


def gradient(text: str, frame: int) -> Text:
    t = Text()
    for i, ch in enumerate(text):
        t.append(ch, style="bold " + NEON[(i + frame) % len(NEON)])
    return t


def sym_style(s: str) -> str:
    if s.startswith("XAU"):
        return "bold #ffd700"
    if s.startswith("XAG"):
        return "bold #d0d6de"
    return "bold #7fdbff"


def dur(mins: float) -> str:
    mins = int(max(0, mins))
    h, m = divmod(mins, 60)
    if h >= 24:
        return f"{h // 24}d{h % 24:02d}h"
    return f"{h}h{m:02d}m" if h else f"{m}m"


CCY_STYLE = {"USD": "bold #7fdbff", "EUR": "bold #5c9dff", "GBP": "bold #c77dff", "JPY": "bold #ff5f7a",
             "CHF": "bold #ff8f8f", "CAD": "bold #ff9f43", "AUD": "bold #5cffb0", "NZD": "bold #3dd6a3",
             "XAU": "bold #ffd700", "XAG": "bold #d0d6de", "OIL": "bold #a0785a", "CNY": "bold #ff6b6b",
             "ALL": "bold #e6edf3"}
SRC_STYLE = {"FXStreet": "#ff9f43", "InvLive": "#00f0ff", "Investing": "#b04cff"}


class Dashboard:
    def __init__(self, engine):
        self.e = engine
        self.f = 0

    # ------------------------------------------------------------------ layout
    def render(self, H: int, W: int) -> Layout:
        self.f += 1
        e = self.e
        now = e.now()
        root = Layout()
        root.split_column(Layout(self._header(now), name="h", size=5), Layout(name="b"),
                          Layout(self._footer(), name="f", size=1))
        body_h = max(12, H - 6)
        nsym = len(e.syms)
        mk = min(nsym + 4, max(8, body_h - 8))
        left = Layout(name="l", ratio=3)
        right = Layout(name="r", ratio=2)
        root["b"].split_row(left, right)
        left.split_column(Layout(self._market(now), size=mk), Layout(name="lb"))
        lb_h = body_h - mk
        news_on = e.show_news and e.news.enabled and W >= 150
        if news_on:
            left["lb"].split_row(Layout(self._ticks(lb_h - 2), ratio=11), Layout(self._calendar(now, lb_h - 2), ratio=9))
        else:
            left["lb"].update(self._ticks(lb_h - 2))
        rows_su = self._setup_rows(now)
        su_h = min(max(6, len(rows_su) + 5), max(6, body_h // 3))
        po_h = min(max(5, len(e.positions) + 5), max(5, body_h // 4 if news_on else body_h // 3))
        hl_h = max(6, (body_h - su_h - po_h) * 11 // 20) if news_on else 0
        lg_h = max(3, body_h - su_h - po_h - hl_h)
        panels = [Layout(self._setups(now, rows_su, su_h - 5), size=su_h),
                  Layout(self._positions(po_h - 5), size=po_h)]
        if news_on:
            panels.append(Layout(self._headlines(now, hl_h - 2), size=hl_h))
        panels.append(Layout(self._log(lg_h - 2)))
        right.split_column(*panels)
        return root

    # ------------------------------------------------------------------ header
    def _header(self, now: float):
        e = self.e
        acc = e.account or {}
        ny = datetime.fromtimestamp(now, NY)
        local = datetime.fromtimestamp(now).astimezone()
        srv = datetime.fromtimestamp(now + e.feed.offset * 3600, timezone.utc)
        g = Table.grid(expand=True)
        g.add_column(ratio=1, no_wrap=True)
        g.add_column(justify="right", no_wrap=True)

        l1 = Text()
        l1.append_text(gradient(" ◢◤ N3ON//SNIPER ", self.f))
        l1.append(" ICT SILVER BULLET • SNIPER ENTRY ENGINE ", style="bold #e6edf3")
        l1.append(SPIN[self.f % len(SPIN)] + " ", style="bold #00f0ff")
        badge = {"live": ("  LIVE  ", "bold white on #d0006f"), "paper": ("  PAPER  ", "bold black on #ffd23f"),
                 "sim": ("  SIM  ", "bold black on #00f0ff")}[e.mode]
        l1.append(badge[0], style=badge[1])
        st = e.status or {}
        r1 = Text()
        r1.append(f"{st.get('company', '')}  ", style="#8a93a6")
        r1.append(f"{acc.get('server', '')} #{acc.get('login', '')}", style="bold #c9d1d9")
        conn = st.get("connected", False)
        r1.append("  ● " if conn else "  ○ ", style=UP if conn else DN)
        ping = float(st.get("ping_ms", 0) or 0)
        r1.append(f"{ping:.0f}ms" if 0 < ping < 5000 else "--ms", style="#8a93a6")

        l2 = Text()
        if not e.clock.market_open(now):
            l2.append(" MARKET CLOSED ", style="bold white on #5a0010")
            l2.append("  ")
        sb = e.clock.sb_at(now)
        kz = e.clock.kz_at(now)
        mnow = ny.hour * 60 + ny.minute
        w = sb or kz
        if w:
            left = w.minutes_left(mnow)
            fill = int(round(10 * (w.length - left) / w.length))
            bar = "▮" * fill + "▯" * (10 - fill)
            if sb:
                stl = "bold black on #ff3df2" if self.f % 8 < 4 else "bold #ff3df2"
                l2.append(f" ◉ {w.name} LIVE ", style=stl)
                l2.append(f" {bar} {dur(left)} left", style="#ff3df2")
            else:
                l2.append(f" ● {w.name} ", style="bold black on #00f0ff")
                l2.append(f" {bar} {dur(left)} left", style="#00f0ff")
        else:
            l2.append(" ○ OFF-KILLZONE ", style="bold #c9d1d9 on #2b3240")
            l2.append(" sniper scan only", style=DIM)
        nxt = e.clock.next_sb(now)
        if nxt and not sb:
            l2.append(f"   NEXT ⟶ {nxt[0].name} {nxt[0].label()} in {dur(nxt[1])}", style="#b04cff")
        nh = e.news.next_high(now) if e.news.enabled else None
        if nh is not None:
            mins = (nh.t - now) / 60
            hot = mins <= 15
            l2.append("   ⚠ " if hot else "   ⚑ ", style="bold #ffd23f")
            l2.append(f"{nh.ccy} {nh.title[:28]} ", style="bold #ffd23f" if hot else "#e0c97f")
            l2.append("NOW" if mins <= 0 else f"in {dur(mins)}",
                      style=("bold black on #ffd23f" if self.f % 6 < 3 else "bold #ffd23f") if hot else "#e0c97f")
        r2 = Text()
        r2.append("NY ", style=DIM)
        r2.append(ny.strftime("%H:%M:%S"), style="bold #ff3df2")
        r2.append("  SRV ", style=DIM)
        r2.append(srv.strftime("%H:%M"), style="bold #c9d1d9")
        r2.append("  LOCAL ", style=DIM)
        r2.append(local.strftime("%H:%M:%S"), style="bold #00f0ff")
        r2.append(f"  {ny.strftime('%a %d %b')}", style="#8a93a6")

        l3 = Text()
        cur = acc.get("currency", "USD")
        bal = float(acc.get("balance", 0) or 0)
        eq = float(acc.get("equity", 0) or 0)
        l3.append("BAL ", style=DIM)
        l3.append(f"{bal:,.2f} {cur}", style="bold #e6edf3")
        l3.append("   EQ ", style=DIM)
        l3.append(f"{eq:,.2f}", style=f"bold {UP if eq >= bal else DN}")
        if e.day_start_equity:
            dp = eq - e.day_start_equity
            l3.append("   DAY ", style=DIM)
            l3.append(f"{dp:+,.2f} ({dp / e.day_start_equity * 100:+.2f}%)", style=f"bold {UP if dp >= 0 else DN}")
        fl = sum(p.pnl for p in e.positions)
        l3.append("   OPEN ", style=DIM)
        l3.append(f"{len(e.positions)} ({fl:+,.2f})", style=f"bold {UP if fl >= 0 else DN}")
        r3 = Text()
        if e.link_down:
            r3.append(" MT5 DISCONNECTED • RECONNECTING ", style="bold white on #b8002e" if self.f % 6 < 3 else "bold #ff4d6d")
        elif e.algo_off:
            r3.append(" ALGO TRADING OFF • CTRL+E IN MT5 ", style="bold white on #b8002e" if self.f % 6 < 3 else "bold #ff4d6d")
        elif e.halted:
            r3.append(" HALTED: DAILY LOSS LIMIT ", style="bold white on #8b0000")
        elif e.paused:
            r3.append(" TRADING PAUSED ", style="bold black on #ffd23f")
        else:
            r3.append(" AUTO-TRADING ON ", style="bold black on #00ff9c")
        r3.append(f"  {e.cfg['strategy']['entry_mode'].replace('_', ' ')}", style="#8a93a6")
        g.add_row(l1, r1)
        g.add_row(l2, r2)
        g.add_row(l3, r3)
        return Panel(g, border_style=NEON[self.f % len(NEON)], box=box.HEAVY, padding=(0, 1))

    # ------------------------------------------------------------------ market watch
    def _market(self, now: float):
        e = self.e
        t = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False, show_edge=False,
                  header_style="bold #b04cff", row_styles=["", "on #0b0f17"])
        for name, kw in (("SYM", dict(no_wrap=True)), ("BID", dict(justify="right")), ("ASK", dict(justify="right")),
                         ("SPR", dict(justify="right")), ("Δ PIP", dict(justify="right")),
                         ("DAY%", dict(justify="right")), ("ATR", dict(justify="right")), ("BIAS", {}),
                         ("P/D", {}), ("STAGE", dict(no_wrap=True, ratio=2)), ("SCORE", dict(no_wrap=True))):
            t.add_column(name, no_wrap=True, **{k: v for k, v in kw.items() if k != "no_wrap"})
        wall = time.time()
        for s, st in e.syms.items():
            tk = st.tick
            sp = st.spec
            an = st.an
            if tk is None:
                t.add_row(Text(s, style=sym_style(s)), "--", "--", "", "", "", "", "", "", Text("NO QUOTES", style=DIM), "")
                continue
            d = sp.digits
            flash = wall < st.flash_until
            if flash:
                bstyle = "bold black on #00ff9c" if st.last_move > 0 else "bold white on #ff2e63"
            else:
                bstyle = "#e6edf3"
            arrow = "▲" if st.last_move > 0 else ("▼" if st.last_move < 0 else "•")
            mcol = UP if st.last_move > 0 else (DN if st.last_move < 0 else DIM)
            spr = (tk.ask - tk.bid) / sp.pip
            day = (tk.bid / an.day_ref - 1) * 100 if an.day_ref else 0.0
            bias = {1: ("▲ BULL", UP), -1: ("▼ BEAR", DN)}.get(an.bias, ("◆ RANGE", "#ffd23f"))
            zcol = {"PREM": "#ff7a90", "DISC": "#5cffb0", "EQ": "#c9d1d9"}.get(an.zone, DIM)
            stage, sstyle = e.stage_of(s, now)
            if sstyle == "ARMED":
                sstyle = "bold black on #00f0ff" if self.f % 6 < 3 else "bold #00f0ff"
            score = max(0, min(10, an.best_score))
            gcol = {"A+": UP, "A": "#5cffb0", "B": "#ffd23f", "C": "#ff9f43"}.get(an.best_grade, "#2b3240")
            sc = Text("█" * score, style=gcol)
            sc.append("░" * (10 - score), style="#2b3240")
            if an.best_grade:
                sc.append(f" {an.best_grade}", style=gcol)
            t.add_row(
                Text(s, style=sym_style(s)),
                Text(f"{tk.bid:.{d}f}", style=bstyle),
                Text(f"{tk.ask:.{d}f}", style="#8a93a6"),
                Text(f"{spr:.1f}", style="#ffd23f" if spr > 3 * max(an.atr / sp.pip, 0.1) else "#8a93a6"),
                Text(f"{arrow}{st.last_delta:+.1f}", style=mcol),
                Text(f"{day:+.2f}", style=UP if day >= 0 else DN),
                Text(f"{an.atr / sp.pip:.1f}", style="#8a93a6"),
                Text(bias[0], style=bias[1]),
                Text(f"{an.zone} {an.zone_pct * 100:.0f}%" if an.zone != "--" else "--", style=zcol),
                Text(stage, style=sstyle),
                sc,
            )
        title = gradient(f" MARKET WATCH • {len(e.syms)} PAIRS • LIVE TICK ENGINE ", self.f)
        return Panel(t, title=title, title_align="left", border_style="#7a5cff", box=box.ROUNDED, padding=(0, 0))

    # ------------------------------------------------------------------ tick stream
    def _ticks(self, rows: int):
        e = self.e
        rows = max(1, rows)
        lines = list(e.stream)[-rows:]
        txt = Text(no_wrap=True, overflow="ellipsis")
        for i, (t, s, mv, bid, pips, spr, com, cst) in enumerate(lines):
            sp = e.syms[s].spec
            ts = datetime.fromtimestamp(t, NY)
            txt.append(ts.strftime("%H:%M:%S.") + f"{int((t % 1) * 1000):03d} ", style="#4b5563")
            txt.append(f"{s:<7}", style=sym_style(s))
            txt.append(" ▲ " if mv > 0 else " ▼ ", style=f"bold {UP if mv > 0 else DN}")
            txt.append(f"{bid:.{sp.digits}f}".rjust(10), style="bold #e6edf3")
            txt.append(f" {pips:+6.1f}p", style=UP if mv > 0 else DN)
            txt.append(" │ ", style="#374151")
            txt.append(com, style=cst)
            if i < len(lines) - 1:
                txt.append("\n")
        title = Text(f" ⚡ TICK STREAM • {e.tps:5.1f} moves/s • every move analysed ", style="bold #00f0ff")
        return Panel(txt, title=title, title_align="left", border_style="#3d8bff", box=box.ROUNDED)

    # ------------------------------------------------------------------ setups
    def _setup_rows(self, now: float):
        e = self.e
        act = [su for su in e.setups.values() if su.status in ("ARMED", "PENDING")]
        rest = sorted([su for su in e.setups.values() if su.status not in ("ARMED", "PENDING")],
                      key=lambda x: -x.ended)
        return sorted(act, key=lambda x: -x.score) + rest

    def _setups(self, now: float, rows, maxrows: int):
        e = self.e
        t = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False, show_edge=False, header_style="bold #00f0ff")
        for c in ("SYM", "D", "MDL", "GR", "ENTRY", "SL", "TP", "RR", "DIST", "STATUS"):
            t.add_column(c, no_wrap=True, min_width=6 if c == "SYM" else None,
                         justify="right" if c in ("ENTRY", "SL", "TP", "RR", "DIST") else "left")
        for su in rows[:max(1, maxrows)]:
            st = e.syms[su.symbol]
            d = st.spec.digits
            tk = st.tick
            dist = ""
            if tk and su.status in ("ARMED", "PENDING"):
                dd = ((tk.ask - su.entry) if su.direction > 0 else (su.entry - tk.bid)) / st.spec.pip
                dist = f"{dd:.1f}p"
            if su.status in ("ARMED", "PENDING"):
                stat = Text(f"{su.status[:3]} {dur((su.expires - now) / 60)}", style=STATUS_STYLE[su.status])
            else:
                stat = Text(su.status[:7], style=STATUS_STYLE.get(su.status, DIM))
            mdl = {"SILVER BULLET": "SB", "ICT SNIPER": "SNP", "SNIPER OFF-KZ": "OFF"}.get(su.model, su.model[:3])
            t.add_row(
                Text(su.symbol, style=sym_style(su.symbol)),
                Text("▲" if su.direction > 0 else "▼", style=f"bold {UP if su.direction > 0 else DN}"),
                Text(mdl, style="bold black on #ff3df2" if mdl == "SB" else "#b04cff"),
                Text(su.grade, style=GRADE_STYLE.get(su.grade, "white")),
                f"{su.entry:.{d}f}", Text(f"{su.sl:.{d}f}", style=DN), Text(f"{su.tp:.{d}f}", style=UP),
                f"{su.rr:.1f}", Text(dist, style="#00f0ff"), stat,
            )
        n_act = sum(1 for su in rows if su.status in ("ARMED", "PENDING"))
        title = Text(f" ◎ SNIPER SETUPS • {n_act} armed • {e.setups_today} today ",
                     style="bold #ff3df2")
        return Panel(t, title=title, title_align="left", border_style="#ff3df2", box=box.ROUNDED, padding=(0, 0))

    # ------------------------------------------------------------------ positions
    def _positions(self, maxrows: int):
        e = self.e
        t = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False, show_edge=False, header_style="bold #00ff9c")
        for c in ("TICKET", "SYM", "SIDE", "LOT", "ENTRY", "SL", "TP", "R", "P/L"):
            t.add_column(c, no_wrap=True, justify="left" if c in ("TICKET", "SYM", "SIDE") else "right")
        for p in e.positions[:max(1, maxrows)]:
            d = e.syms[p.symbol].spec.digits
            col = UP if p.pnl >= 0 else DN
            t.add_row(str(p.ticket), Text(p.symbol, style=sym_style(p.symbol)),
                      Text("BUY" if p.direction > 0 else "SELL", style=f"bold {UP if p.direction > 0 else DN}"),
                      f"{p.volume:.2f}", f"{p.entry:.{d}f}", Text(f"{p.sl:.{d}f}" if p.sl else "-", style=DN),
                      Text(f"{p.tp:.{d}f}" if p.tp else "-", style=UP), Text(f"{p.r:+.2f}", style=col),
                      Text(f"{p.pnl:+,.2f}", style=f"bold {col}"))
        if not e.positions:
            t.add_row(Text("no open N3ON positions", style=DIM), "", "", "", "", "", "", "", "")
        fl = sum(p.pnl for p in e.positions)
        title = Text(f" ▣ POSITIONS • magic {e.cfg['magic']} • floating {fl:+,.2f} ", style="bold #00ff9c")
        return Panel(t, title=title, title_align="left", border_style="#00ff9c", box=box.ROUNDED, padding=(0, 0))

    # ------------------------------------------------------------------ log
    def _log(self, rows: int):
        e = self.e
        lines = list(e.logs)[-max(1, rows):]
        txt = Text(no_wrap=True, overflow="ellipsis")
        for i, (ts, msg, style) in enumerate(lines):
            txt.append(f"{ts} ", style="#4b5563")
            txt.append(msg, style=style)
            if i < len(lines) - 1:
                txt.append("\n")
        return Panel(txt, title=Text(" ▶ ENGINE LOG ", style="bold #ffd23f"), title_align="left",
                     border_style="#ffd23f", box=box.ROUNDED)

    # ------------------------------------------------------------------ news: calendar
    def _calendar(self, now: float, rows: int):
        e = self.e
        n = e.news
        events, _, status, _ = n.snapshot()
        min_rank = {"Low": 1, "Medium": 2, "High": 3}.get(e.cfg["news"].get("calendar_min_impact", "Medium"), 2)
        evs = [x for x in events if x.rank >= min_rank and x.t >= now - 90 * 60]
        rows = max(1, rows)
        txt = Text(no_wrap=True, overflow="ellipsis")
        if not evs:
            txt.append(f"calendar: {status.get('calendar')}", style=DIM)
        shown = evs[:rows]
        for i, ev in enumerate(shown):
            ny = datetime.fromtimestamp(ev.t, NY)
            mins = (ev.t - now) / 60
            past = mins < -1
            locked = ev.rank >= n.bo_rank and -n.bo_after / 60 <= mins <= n.bo_before / 60
            imp_col = {3: "#ff2e63", 2: "#ff9f43", 1: "#ffd23f"}.get(ev.rank, DIM)
            today = ny.date() == datetime.fromtimestamp(now, NY).date()
            txt.append(ny.strftime("%H:%M " if today else "%a%H:%M "), style="#4b5563" if past else "#8a93a6")
            txt.append("●" * ev.rank + " " * (4 - ev.rank), style=DIM if past else imp_col)
            txt.append(f"{ev.ccy:<3} ", style=DIM if past else CCY_STYLE.get(ev.ccy, "bold #c9d1d9"))
            if past:
                when = "done"
                wst = "#4b5563"
            elif mins <= 0:
                when = "LIVE"
                wst = "bold black on #ff2e63" if self.f % 4 < 2 else "bold #ff2e63"
            else:
                when = dur(mins)
                wst = "bold black on #ffd23f" if locked else ("bold #ffd23f" if mins <= 60 else "#8a93a6")
            txt.append(f"{when:>5} ", style=wst)
            title = ev.title
            extra = []
            if ev.actual:
                extra.append(f"A {ev.actual}")
            if ev.forecast:
                extra.append(f"F {ev.forecast}")
            if ev.previous:
                extra.append(f"P {ev.previous}")
            txt.append(title, style="#4b5563" if past else ("bold #e6edf3" if ev.rank >= 3 else "#c9d1d9"))
            if extra:
                txt.append(" " + " ".join(extra), style="#4b5563" if past else "#7a8699")
            if i < len(shown) - 1:
                txt.append("\n")
        hi_left = sum(1 for x in events if x.rank >= 3 and x.t >= now)
        lock = " • lock ±%dm" % (n.bo_before / 60) if n.bo_enabled else ""
        title = Text(f" ▦ CALENDAR • {hi_left} high left{lock} ", style="bold #ff9f43")
        return Panel(txt, title=title, title_align="left", border_style="#ff9f43", box=box.ROUNDED)

    # ------------------------------------------------------------------ news: headlines
    def _headlines(self, now: float, rows: int):
        e = self.e
        n = e.news
        _, heads, status, new_ids = n.snapshot()
        rows = max(1, rows)
        txt = Text(no_wrap=True, overflow="ellipsis")
        if not heads:
            txt.append(f"headlines: {status.get('headlines')}", style=DIM)
        shown = heads[:rows]
        wall = time.time()
        for i, h in enumerate(shown):
            age = (wall - h.t) / 60 if h.t else 0
            fresh = n.is_new(h, new_ids)
            if fresh:
                txt.append(" NEW ", style="bold black on #00ff9c" if self.f % 4 < 2 else "bold #00ff9c")
            else:
                txt.append(f"{(dur(age) if age < 1440 else '1d+'):>5}", style="#4b5563")
            txt.append(f" {h.source[:9]:<9} ", style=SRC_STYLE.get(h.source, "#7a5cff"))
            tags = h.tags[:2]
            for tg in tags:
                txt.append(f"{tg}", style=CCY_STYLE.get(tg, "bold #c9d1d9"))
                txt.append(" ")
            txt.append(" " * max(0, 8 - sum(len(x) + 1 for x in tags)))
            stl = "bold #ffd23f" if h.hot else ("bold #e6edf3" if fresh else "#c9d1d9")
            txt.append(h.title, style=stl)
            if i < len(shown) - 1:
                txt.append("\n")
        ago = (wall - status.get("hl_at", 0)) if status.get("hl_at") else None
        upd = f"upd {int(ago)}s ago" if ago is not None else status.get("headlines", "")
        title = Text(f" ≡ FOREX NEWS WIRE • {len(heads)} headlines • {upd} ", style="bold #e0c97f")
        return Panel(txt, title=title, title_align="left", border_style="#e0c97f", box=box.ROUNDED)

    # ------------------------------------------------------------------ footer
    def _footer(self):
        e = self.e
        d = e.day
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(" [Q]", style="bold #00f0ff")
        t.append(" quit ", style=DIM)
        t.append("[P]", style="bold #00f0ff")
        t.append(" pause/resume ", style=DIM)
        t.append("[N]", style="bold #00f0ff")
        t.append(" news ", style=DIM)
        t.append("[X][X]", style="bold #ff4d6d")
        t.append(" flatten ", style=DIM)
        t.append("│ ", style="#374151")
        t.append(f"moves {e.ticks_total:,} ", style="#8a93a6")
        t.append(f"│ loop {e.loop_ms:.1f}ms │ scan {e.analysis_ms:.0f}ms/pair ", style="#8a93a6")
        t.append(f"│ trades today {e.trades_today} ", style="#8a93a6")
        t.append(f"│ {d.get('wins', 0)}W/{d.get('losses', 0)}L ", style="bold #c9d1d9")
        pnl = d.get("pnl", 0.0)
        t.append(f"│ realized {pnl:+,.2f}", style=f"bold {UP if pnl >= 0 else DN}")
        return t
