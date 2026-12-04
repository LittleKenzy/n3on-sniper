"""ICT Silver Bullet + Sniper Entry model.

Sequence per direction (bearish shown, bullish is the mirror):
  1. Buy-side liquidity (PDH, Asia/London/NY highs, EQH, H1/M5/M1 swing highs) gets raided.
  2. Price reclaims back below the level within N bars (stop hunt, not breakout).
  3. Market structure shift: displacement closes below the swing low that fed the raid.
  4. The displacement leaves a bearish fair value gap -> entry at FVG (proximal / CE).
  5. SL beyond the raid extreme, TP at the next resting sell-side liquidity (draw on liquidity).
  6. Confluence scoring: Silver Bullet window, killzone, HTF bias, premium/discount,
     OTE overlap, order block overlap, SMT divergence, real DOL target, RR.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import ict
from .feed import Bars

GRADES = ["C", "B", "A", "A+"]


def grade_rank(g: str) -> int:
    return GRADES.index(g) if g in GRADES else -1


@dataclass
class Level:
    price: float
    side: str  # "BSL" (resting above highs) | "SSL" (resting below lows)
    label: str
    major: bool
    formed: float  # UTC epoch when the level became valid
    taken: float = 0.0  # UTC epoch of the first breach, 0 = still resting


@dataclass
class Setup:
    id: str
    symbol: str
    direction: int
    model: str
    window: str
    entry: float
    sl: float
    tp: float
    rr: float
    grade: str
    score: int
    confluences: list
    swept_label: str
    swept_price: float
    fvg_top: float
    fvg_bottom: float
    tp_label: str
    created: float
    expires: float
    status: str = "ARMED"
    note: str = ""
    order_ticket: int = 0
    lots: float = 0.0
    ended: float = 0.0


@dataclass
class Analysis:
    atr: float = 0.0
    bias: int = 0
    bias_d1: int = 0
    zone: str = "--"
    zone_pct: float = 0.5
    dr_hi: float = 0.0
    dr_lo: float = 0.0
    day_ref: float = 0.0
    levels: list = field(default_factory=list)
    fvgs: list = field(default_factory=list)
    stage: str = "WARMUP"
    stage_style: str = "#5f6b7a"
    best_score: int = 0
    best_grade: str = ""
    updated: float = 0.0
    bars: int = 0


STAGE_STYLE = {
    "SCANNING": "#5f6b7a",
    "SWEPT": "bold #ffd23f",
    "MSS": "bold #ff3df2",
    "MSS_WEAK": "#c77dff",
    "WARMUP": "#5f6b7a",
}


class Strategy:
    def __init__(self, cfg: dict, clock):
        self.cfg = cfg
        self.s = cfg["strategy"]
        self.r = cfg["risk"]
        self.clock = clock

    # ------------------------------------------------------------------ public
    def analyze(self, sym, spec, m1: Bars, m5: Bars, h1: Bars, d1: Bars, tick, now: float, peers):
        an = Analysis(updated=now, bars=len(m1))
        if len(m1) < 60 or tick is None:
            return an, []
        s = self.s
        atr1 = ict.atr(m1, 14)
        an.atr = atr1
        if atr1 <= 0:
            return an, []
        an.bias = ict.structure_bias(h1, 3) if len(h1) >= 20 else 0
        if len(d1) >= 2:
            an.bias_d1 = 1 if d1.c[-1] > d1.c[-2] else -1
        if len(d1):
            an.day_ref = float(d1.c[-1])
        if len(h1) >= 10:
            nb = int(s["dealing_range_h1_bars"])
            hi = max(float(h1.h[-nb:].max()), tick.bid)
            lo = min(float(h1.l[-nb:].min()), tick.bid)
            an.dr_hi, an.dr_lo = hi, lo
            pct = (tick.bid - lo) / (hi - lo) if hi > lo else 0.5
            an.zone_pct = pct
            an.zone = "PREM" if pct > 0.55 else ("DISC" if pct < 0.45 else "EQ")

        levels = self._levels(m1, m5, h1, d1, now)
        intact = [lv for lv in levels if lv.taken == 0.0]
        an.levels = intact
        an.fvgs = self._live_fvgs(m1, atr1)

        setups = []
        stages = []
        for direction in (-1, 1):
            su, stage = self._scan(sym, spec, m1, levels, intact, direction, atr1, tick, now, an, peers)
            setups.extend(su)
            if stage:
                stages.append(stage)
        an.stage, an.stage_style = "SCANNING", STAGE_STYLE["SCANNING"]
        if stages:
            stages.sort(key=lambda x: (x[0], x[1]), reverse=True)
            _, _, txt, key = stages[0]
            an.stage, an.stage_style = txt, STAGE_STYLE.get(key, "white")
        if setups:
            best = max(setups, key=lambda x: x.score)
            an.best_score, an.best_grade = best.score, best.grade
        return an, setups

    # ------------------------------------------------------------------ levels
    def _levels(self, m1: Bars, m5: Bars, h1: Bars, d1: Bars, now: float):
        L: list[Level] = []
        if len(d1):
            L.append(Level(float(d1.h[-1]), "BSL", "PDH", True, float(d1.t[-1] + 86400)))
            L.append(Level(float(d1.l[-1]), "SSL", "PDL", True, float(d1.t[-1] + 86400)))
        if len(m5):
            for name, (a, b) in self.clock.session_ranges(now).items():
                if b > now:
                    continue
                mask = (m5.t >= a) & (m5.t < b)
                if mask.sum() >= 3:
                    L.append(Level(float(m5.h[mask].max()), "BSL", f"{name} H", True, float(b)))
                    L.append(Level(float(m5.l[mask].min()), "SSL", f"{name} L", True, float(b)))
        if len(h1) >= 10:
            hi, lo = ict.pivots(h1.h, h1.l, 3)
            cut = len(h1) - 72
            for i in hi[hi >= cut]:
                L.append(Level(float(h1.h[i]), "BSL", "H1 SH", True, float(h1.t[i] + 4 * 3600)))
            for i in lo[lo >= cut]:
                L.append(Level(float(h1.l[i]), "SSL", "H1 SL", True, float(h1.t[i] + 4 * 3600)))
        if len(m5) >= 10:
            hi, lo = ict.pivots(m5.h, m5.l, 2)
            cut = len(m5) - 150
            hi = hi[hi >= cut]
            lo = lo[lo >= cut]
            for i in hi:
                L.append(Level(float(m5.h[i]), "BSL", "M5 SH", False, float(m5.t[i] + 3 * 300)))
            for i in lo:
                L.append(Level(float(m5.l[i]), "SSL", "M5 SL", False, float(m5.t[i] + 3 * 300)))
            tol = 0.12 * ict.atr(m5)
            for arr, side, lab, src in ((hi, "BSL", "EQH", m5.h), (lo, "SSL", "EQL", m5.l)):
                for a_i in range(len(arr) - 1):
                    for b_i in range(a_i + 1, min(a_i + 6, len(arr))):
                        pa, pb = src[arr[a_i]], src[arr[b_i]]
                        if abs(pa - pb) > tol:
                            continue
                        price = max(pa, pb) if side == "BSL" else min(pa, pb)
                        seg = src[arr[a_i]:arr[b_i] + 1]
                        if (side == "BSL" and seg.max() <= price) or (side == "SSL" and seg.min() >= price):
                            L.append(Level(float(price), side, lab, True, float(m5.t[arr[b_i]] + 3 * 300)))
        k = int(self.s["swing_strength"])
        hi, lo = ict.pivots(m1.h, m1.l, k)
        for i in hi:
            L.append(Level(float(m1.h[i]), "BSL", "M1 SH", False, float(m1.t[i] + (k + 1) * 60)))
        for i in lo:
            L.append(Level(float(m1.l[i]), "SSL", "M1 SL", False, float(m1.t[i] + (k + 1) * 60)))
        for lv in L:
            lv.taken = self._first_breach(lv, m1, m5, h1)
        L.sort(key=lambda x: (not x.major))
        return L

    @staticmethod
    def _first_breach(lv: Level, m1: Bars, m5: Bars, h1: Bars) -> float:
        inf = float("inf")
        t_m5 = float(m5.t[0]) if len(m5) else inf
        t_m1 = float(m1.t[0]) if len(m1) else inf
        for bars, t_end in ((h1, t_m5), (m5, t_m1), (m1, inf)):
            if len(bars) == 0:
                continue
            a = int(np.searchsorted(bars.t, lv.formed, "left"))
            b = int(np.searchsorted(bars.t, t_end, "left")) if t_end != inf else len(bars)
            if b <= a:
                continue
            seg = bars.h[a:b] > lv.price if lv.side == "BSL" else bars.l[a:b] < lv.price
            nz = np.nonzero(seg)[0]
            if len(nz):
                return float(bars.t[a + nz[0]])
        return 0.0

    def _live_fvgs(self, m1: Bars, atr1: float):
        n = len(m1)
        out = []
        for d in (1, -1):
            for g in ict.fvgs(m1, n - 40, n - 1, d, self.s["min_fvg_atr"] * atr1):
                if ict.fvg_state(m1, g) in ("FRESH", "TAPPED"):
                    out.append((g.top, g.bottom, d))
        return out[-8:]

    # ------------------------------------------------------------------ scan
    def _scan(self, sym, spec, m1: Bars, levels, intact, direction, atr1, tick, now, an, peers):
        s = self.s
        f = 1 if direction < 0 else -1  # view = f * price ; bearish logic in view space
        v = m1 if f == 1 else m1.negated()
        n = len(v)
        sweep_side = "BSL" if direction < 0 else "SSL"
        tgt_side = "SSL" if direction < 0 else "BSL"
        lookback = int(s["sweep_lookback_bars"])
        rb = int(s["reclaim_bars"])
        sweeps = []
        for lv in levels:
            if lv.side != sweep_side or lv.taken == 0.0 or lv.taken < v.t[0]:
                continue
            j = int(np.searchsorted(v.t, lv.taken, "left"))
            if j >= n or j < n - lookback or j < 3:
                continue
            pv = f * lv.price
            if not np.any(v.c[j:min(j + rb, n)] < pv):
                continue
            sweeps.append((j, lv))
        if not sweeps:
            return [], None
        sweeps.sort(key=lambda x: (x[0], x[1].major), reverse=True)
        k = int(s["swing_strength"])
        _, piv_l = ict.pivots(v.h, v.l, k)
        targets = sorted(((f * lv.price, lv.label) for lv in intact if lv.side == tgt_side),
                         key=lambda x: -x[0])
        spread = max(tick.ask - tick.bid, 0.0)
        arrow = "▼" if direction < 0 else "▲"
        side_txt = "BSL" if direction < 0 else "SSL"
        out = []
        stage = None
        used = set()
        for j, lv in sweeps[:6]:
            if j in used:
                continue
            used.add(j)
            core, st = self._core(v, j, piv_l, atr1, spread)
            if st in ("MSS", "MSS_WEAK"):
                cand = (2, j, f"MSS {arrow} {lv.label}", st)
            else:
                cand = (1, j, f"{side_txt} SWEPT {lv.label}", "SWEPT")
            if stage is None or cand[:2] > stage[:2]:
                stage = cand
            if core is None:
                continue
            su = self._finish(sym, spec, v, f, direction, j, lv, core, targets, atr1, spread, tick, now, an, peers)
            if su is not None:
                out.append(su)
                break  # one setup per side per scan: the freshest valid raid
        return out, stage

    def _core(self, v: Bars, j: int, piv_l, atr1: float, spread: float):
        s = self.s
        n = len(v)
        refs = piv_l[(piv_l < j) & (piv_l >= j - int(s["mss_ref_lookback"]))]
        if len(refs) == 0:
            return None, "SWEPT"
        ref_low = v.l[refs[-1]]
        end = min(n, j + int(s["mss_max_bars"]) + 1)
        brk = np.nonzero(v.c[j:end] < ref_low)[0]
        if len(brk) == 0:
            return None, "SWEPT"
        m = j + int(brk[0])
        bodies = v.o[j:m + 1] - v.c[j:m + 1]
        maxb = float(bodies.max())
        if maxb < s["displacement_atr"] * atr1:
            return None, "MSS_WEAK"
        hx = float(v.h[j:m + 1].max())
        cands = [g for g in ict.fvgs(v, j + 1, min(m + 2, n - 1), -1, s["min_fvg_atr"] * atr1)
                 if ict.fvg_state(v, g) in ("FRESH", "TAPPED")]
        if not cands:
            return None, "MSS"
        g = max(cands, key=lambda x: x.size)
        entry = g.bottom if s["fvg_entry"] == "proximal" else g.mid
        buf = s["sl_buffer_atr"] * atr1 + spread
        sl = hx + buf
        tight = False
        if sl - entry > s["max_sl_atr"] * atr1:
            sl = float(v.h[g.idx - 2:g.idx + 1].max()) + buf
            tight = True
        if sl - entry <= 0 or sl - entry > s["max_sl_atr"] * atr1 * 1.5:
            return None, "MSS"
        ob = None
        for i in range(m, max(-1, j - 6), -1):
            if v.c[i] > v.o[i]:
                ob = (float(v.l[i]), float(v.h[i]))
                break
        lx = float(v.l[j:].min())
        return dict(m=m, g=g, entry=entry, sl=sl, hx=hx, lx=lx, maxb=maxb, tight=tight, ob=ob), "MSS"

    def _finish(self, sym, spec, v, f, direction, j, lv, core, targets, atr1, spread, tick, now, an, peers):
        s = self.s
        r = self.r
        g = core["g"]
        entry, sl = core["entry"], core["sl"]
        msl = s["min_sl_pips"].get(sym, s["min_sl_pips"].get("default", 3.0)) * spec.pip
        if sl - entry < msl:
            sl = entry + msl
        risk = sl - entry
        min_rr, max_rr = float(r["min_rr"]), float(r["max_rr"])
        tp = None
        tp_label = f"{min_rr:g}R"
        real_liq = False
        for price, label in targets:
            if price >= entry:
                continue
            tpp = price + spread + 0.02 * atr1
            rr = (entry - tpp) / risk
            if rr >= min_rr:
                tp, tp_label, real_liq = tpp, label, True
                break
        if tp is None:
            tp = entry - min_rr * risk
        rr = (entry - tp) / risk
        if rr > max_rr:
            tp = entry - max_rr * risk
            rr = max_rr
            tp_label = f"{max_rr:g}R cap"
            real_liq = False

        # live validity in view space
        px_entry = f * (tick.bid if direction < 0 else tick.ask)
        px_exit = f * (tick.ask if direction < 0 else tick.bid)
        if px_exit >= sl or px_entry <= tp:
            return None
        if float(v.l[g.idx:].min()) <= tp:
            return None

        t_m = float(v.t[core["m"]])
        kind, win = self.clock.classify(t_m)
        if kind is None and not s["trade_outside_killzones"]:
            return None
        exp = t_m + 60 + int(s["setup_expiry_bars"]) * 60
        if kind == "SB":
            exp = min(exp, self.clock.window_end_utc(win, t_m) + int(s["sb_expiry_grace_min"]) * 60)
        if exp <= now:
            return None

        score = 0
        conf = []
        if kind == "SB":
            score += 3
            conf.append(win.name)
        elif kind == "KZ":
            score += 1
            conf.append(win.name)
        conf.append(f"{lv.label} raid")
        if lv.major:
            score += 1
        if core["maxb"] >= s["strong_displacement_atr"] * atr1:
            score += 1
            conf.append("strong displacement")
        if an.bias == direction:
            score += 2
            conf.append("HTF bias")
        elif an.bias == -direction:
            score -= 1
            conf.append("counter-HTF")
        if (direction > 0 and an.zone == "DISC") or (direction < 0 and an.zone == "PREM"):
            score += 1
            conf.append("discount" if direction > 0 else "premium")
        hx, lx = core["hx"], core["lx"]
        ote_lo, ote_hi = lx + 0.62 * (hx - lx), lx + 0.79 * (hx - lx)
        if g.top >= ote_lo and g.bottom <= ote_hi:
            score += 1
            conf.append("OTE")
        ob = core["ob"]
        if ob and g.top >= ob[0] and g.bottom <= ob[1]:
            score += 1
            conf.append("OB+FVG")
        smt = self._smt(sym, direction, float(v.t[j]), peers)
        if smt:
            score += 1
            conf.append(f"SMT/{smt}")
        if real_liq:
            score += 1
            conf.append(f"DOL {tp_label}")
        if rr >= 3:
            score += 1
        if core["tight"]:
            conf.append("tight SL")

        th = s["grade_thresholds"]
        grade = "A+" if score >= th["A+"] else "A" if score >= th["A"] else "B" if score >= th["B"] else "C"
        if kind is None and grade_rank(grade) > grade_rank(s["outside_kz_max_grade"]):
            grade = s["outside_kz_max_grade"]
        model = "SILVER BULLET" if kind == "SB" else ("ICT SNIPER" if kind == "KZ" else "SNIPER OFF-KZ")

        o_entry, o_sl, o_tp = f * entry, f * sl, f * tp
        top, bot = sorted((f * g.top, f * g.bottom), reverse=True)
        return Setup(
            id=f"{sym}|{direction}|{int(v.t[j])}", symbol=sym, direction=direction, model=model,
            window=win.name if win else "OFF", entry=o_entry, sl=o_sl, tp=o_tp, rr=round(rr, 2),
            grade=grade, score=score, confluences=conf, swept_label=lv.label, swept_price=lv.price,
            fvg_top=top, fvg_bottom=bot, tp_label=tp_label, created=now, expires=exp,
        )

    def _smt(self, sym, direction, t_sweep, peers):
        for a, b, inv in self.cfg.get("smt_pairs", []):
            if sym not in (a, b):
                continue
            other = b if sym == a else a
            pb = peers(other)
            if pb is None or len(pb) < 60:
                continue
            recent = (pb.t >= t_sweep - 180) & (pb.t <= t_sweep + 180)
            prior = (pb.t >= t_sweep - 2400) & (pb.t < t_sweep - 180)
            if not recent.any() or not prior.any():
                continue
            want_low = (direction > 0) != bool(inv)
            if want_low:
                div = pb.l[recent].min() > pb.l[prior].min()
            else:
                div = pb.h[recent].max() < pb.h[prior].max()
            if div:
                return other
        return None
