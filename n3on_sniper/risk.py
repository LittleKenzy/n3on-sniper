from __future__ import annotations

from .feed import Spec, floor_volume


class RiskManager:
    """Grade-based (method-driven) position sizing + portfolio guards."""

    def __init__(self, cfg: dict):
        self.r = cfg["risk"]

    def risk_pct(self, grade: str, sym: str) -> float:
        base = float(self.r["grade_risk_pct"].get(grade, 0.25))
        return base * float(self.r.get("symbol_risk_mult", {}).get(sym, 1.0))

    def can_open(self, su, positions, halted: bool, pending: int = 0):
        if halted:
            return False, "daily loss limit hit"
        if len(positions) + pending >= int(self.r["max_open_trades"]):
            return False, "max open trades"
        if sum(1 for p in positions if p.symbol == su.symbol) >= int(self.r["max_trades_per_symbol"]):
            return False, "symbol already in trade"
        exp: dict[str, list[int]] = {}

        def add(sym, d):
            b, q = sym[:3], sym[3:6]
            exp.setdefault(b, [0, 0])
            exp.setdefault(q, [0, 0])
            exp[b][0 if d > 0 else 1] += 1
            exp[q][1 if d > 0 else 0] += 1

        for p in positions:
            add(p.symbol, p.direction)
        lim = int(self.r["max_per_currency"])
        b, q = su.symbol[:3], su.symbol[3:6]
        if exp.get(b, [0, 0])[0 if su.direction > 0 else 1] + 1 > lim:
            return False, f"{b} exposure cap"
        if exp.get(q, [0, 0])[1 if su.direction > 0 else 0] + 1 > lim:
            return False, f"{q} exposure cap"
        return True, ""

    def spread_ok(self, spread: float, entry: float, sl: float):
        dist = abs(entry - sl)
        if dist <= 0:
            return False
        return spread <= float(self.r["max_spread_to_sl"]) * dist

    def size(self, su, spec: Spec, entry: float, sl: float, equity: float, calc_pnl):
        pct = self.risk_pct(su.grade, su.symbol)
        money = equity * pct / 100.0
        loss1 = abs(calc_pnl(su.symbol, su.direction, 1.0, entry, sl))
        if loss1 <= 0:
            return 0.0, 0.0, "pnl calc failed"
        lots = money / loss1
        lots = min(lots, spec.vol_max, float(self.r["max_lot"]))
        lots = floor_volume(lots, spec)
        if lots < spec.vol_min:
            if spec.vol_min * loss1 <= money * 1.5:
                lots = spec.vol_min
            else:
                return 0.0, 0.0, f"min lot risk {spec.vol_min * loss1:.2f} > budget {money:.2f}"
        return lots, lots * loss1, f"{pct:.2f}%"
