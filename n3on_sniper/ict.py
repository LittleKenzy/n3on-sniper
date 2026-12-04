"""ICT primitives: ATR, swing pivots, fair value gaps, market structure."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as _swv


def atr(b, n: int = 14) -> float:
    m = len(b)
    if m == 0:
        return 0.0
    if m < 2:
        return float(b.h[-1] - b.l[-1])
    k = min(n, m - 1)
    h = b.h[-k:]
    l = b.l[-k:]
    pc = b.c[-k - 1:-1]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    return float(tr.mean())


def pivots(h: np.ndarray, l: np.ndarray, k: int):
    """Confirmed fractal swing highs / lows (k bars each side). Left side strict."""
    k = max(1, int(k))
    n = len(h)
    if n < 2 * k + 1:
        e = np.zeros(0, dtype=int)
        return e, e
    wh = _swv(h, 2 * k + 1)
    wl = _swv(l, 2 * k + 1)
    ch = wh[:, k]
    cl = wl[:, k]
    hi = np.nonzero((ch >= wh.max(axis=1)) & (ch > wh[:, :k].max(axis=1)))[0] + k
    lo = np.nonzero((cl <= wl.min(axis=1)) & (cl < wl[:, :k].min(axis=1)))[0] + k
    return hi, lo


@dataclass
class FVG:
    direction: int  # +1 bullish, -1 bearish
    idx: int  # index of the third candle
    top: float
    bottom: float

    @property
    def mid(self) -> float:
        return (self.top + self.bottom) / 2.0

    @property
    def size(self) -> float:
        return self.top - self.bottom


def fvgs(b, start: int, end: int, direction: int, min_size: float):
    out = []
    lo = max(start, 2)
    hi = min(end, len(b) - 1)
    for i in range(lo, hi + 1):
        if direction > 0:
            gap = b.l[i] - b.h[i - 2]
            if gap > 0 and gap >= min_size:
                out.append(FVG(1, i, float(b.l[i]), float(b.h[i - 2])))
        else:
            gap = b.l[i - 2] - b.h[i]
            if gap > 0 and gap >= min_size:
                out.append(FVG(-1, i, float(b.l[i - 2]), float(b.h[i])))
    return out


def fvg_state(b, g: FVG) -> str:
    a = g.idx + 1
    if a >= len(b):
        return "FRESH"
    if g.direction > 0:
        if (b.c[a:] < g.bottom).any():
            return "INVALID"
        lo = b.l[a:].min()
        if lo <= g.bottom:
            return "FILLED"
        return "TAPPED" if lo <= g.top else "FRESH"
    if (b.c[a:] > g.top).any():
        return "INVALID"
    hi = b.h[a:].max()
    if hi >= g.top:
        return "FILLED"
    return "TAPPED" if hi >= g.bottom else "FRESH"


def structure_bias(b, k: int = 3) -> int:
    """+1 bullish order flow, -1 bearish, 0 ranging (from HTF swing structure)."""
    if len(b) < 2 * k + 5:
        return 0
    hi, lo = pivots(b.h, b.l, k)
    if len(hi) < 2 or len(lo) < 2:
        return 0
    lh, ph = b.h[hi[-1]], b.h[hi[-2]]
    ll, pl = b.l[lo[-1]], b.l[lo[-2]]
    c = b.c[-1]
    if c > lh:
        return 1
    if c < ll:
        return -1
    if lh > ph and ll > pl:
        return 1
    if lh < ph and ll < pl:
        return -1
    return 0
