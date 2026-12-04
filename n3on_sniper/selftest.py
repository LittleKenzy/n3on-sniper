"""Offline self-test: python main.py --selftest  (no MT5 needed, < 5 seconds)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta

import numpy as np

from .config import DEFAULTS
from .executor import PaperExecutor
from .feed import Bars, Spec, Tick
from .risk import RiskManager
from .sessions import NY, SessionClock
from .strategy import GRADES, Strategy

DAY = datetime(2026, 12, 4, tzinfo=NY)  # a Friday
PATTERN = [  # NY time, o, h, l, c  - textbook bullish NY AM Silver Bullet
    ("10:05", 1.1000, 1.1002, 1.0997, 1.0998),
    ("10:06", 1.0998, 1.0999, 1.0994, 1.0995),
    ("10:07", 1.0995, 1.0996, 1.0991, 1.0992),
    ("10:08", 1.0992, 1.0993, 1.0990, 1.0991),  # swing low = sell-side liquidity
    ("10:09", 1.0991, 1.0996, 1.0991, 1.0995),
    ("10:10", 1.0995, 1.0999, 1.0994, 1.0998),
    ("10:11", 1.0998, 1.1002, 1.0997, 1.1001),
    ("10:12", 1.1001, 1.1004, 1.0999, 1.1000),  # swing high = MSS reference
    ("10:13", 1.1000, 1.1001, 1.0996, 1.0997),
    ("10:14", 1.0997, 1.0998, 1.0993, 1.0994),
    ("10:15", 1.0994, 1.0995, 1.0991, 1.0992),
    ("10:16", 1.0992, 1.0993, 1.0985, 1.0991),  # raid below 1.0990 + reclaim
    ("10:17", 1.0991, 1.1012, 1.0989, 1.1010),  # displacement, closes above 1.1004 = MSS
    ("10:18", 1.1010, 1.1016, 1.1006, 1.1014),  # FVG 1.0993 - 1.1006
    ("10:19", 1.1014, 1.1018, 1.1010, 1.1015),
    ("10:20", 1.1015, 1.1017, 1.1011, 1.1012),
    ("10:21", 1.1012, 1.1016, 1.1009, 1.1015),
    ("10:22", 1.1015, 1.1019, 1.1012, 1.1017),
    ("10:23", 1.1017, 1.1018, 1.1011, 1.1013),
    ("10:24", 1.1013, 1.1016, 1.1010, 1.1014),
]


def ts(hhmm: str, day=DAY) -> int:
    h, m = hhmm.split(":")
    return int(day.replace(hour=int(h), minute=int(m)).timestamp())


def build_m1():
    n = 300
    end = ts("10:24")
    t = end - (n - 1 - np.arange(n)) * 60
    o = np.zeros(n)
    h = np.zeros(n)
    l = np.zeros(n)
    c = np.zeros(n)
    npat = len(PATTERN)
    prev = 1.1000
    for i in range(n - npat):
        mid = 1.1000 + 0.0004 * np.sin(2 * np.pi * i / 20.0)
        o[i], c[i] = prev, mid
        h[i] = max(o[i], c[i]) + 0.0001
        l[i] = min(o[i], c[i]) - 0.0001
        prev = mid
    for k, (_, oo, hh, ll, cc) in enumerate(PATTERN):
        i = n - npat + k
        o[i], h[i], l[i], c[i] = oo, hh, ll, cc
    assert int(t[n - npat]) == ts("10:05")
    return Bars(t.astype(np.int64), o, h, l, c)


def aggregate(b: Bars, sec: int) -> Bars:
    key = b.t // sec
    idx = np.r_[0, np.nonzero(np.diff(key))[0] + 1]
    last = np.r_[idx[1:] - 1, len(key) - 1]
    return Bars((key[idx] * sec).astype(np.int64), b.o[idx], np.maximum.reduceat(b.h, idx),
                np.minimum.reduceat(b.l, idx), b.c[last])


def build_h1():
    n = 100
    last_open = ts("09:00")
    t = last_open - (n - 1 - np.arange(n)) * 3600
    mid = np.where(np.arange(n) <= 80, 1.0920 + (1.1080 - 1.0920) * np.arange(n) / 80.0,
                   1.1080 - (1.1080 - 1.1000) * (np.arange(n) - 80) / 19.0)
    o = np.r_[mid[0], mid[:-1]]
    return Bars(t.astype(np.int64), o, np.maximum(o, mid) + 0.0008, np.minimum(o, mid) - 0.0008, mid)


def build_d1():
    base = int(DAY.replace(hour=17).timestamp()) - 2 * 86400
    t = np.array([base - 2 * 86400, base - 86400, base], dtype=np.int64)
    return Bars(t, np.array([1.0950, 1.1000, 1.1050]), np.array([1.1100, 1.1120, 1.1150]),
                np.array([1.0930, 1.0910, 1.0900]), np.array([1.1000, 1.1050, 1.1020]))


def mirror(b: Bars, pivot=2.2) -> Bars:
    return Bars(b.t, pivot - b.o, pivot - b.l, pivot - b.h, pivot - b.c)


SPEC = Spec("EURUSD", "EURUSD", 5, 1e-5, 1e-5, 1.0, 100000.0, 0.01, 0.01, 500.0, 3, 0, 0, 4, "EUR", "USD", 1e-4)


class StubFeed:
    kind = "STUB"
    offset = 0.0

    def __init__(self):
        self.t = float(ts("10:25"))

    def now_utc(self):
        return self.t

    def calc_pnl(self, s, d, vol, op, cp):
        return (cp - op) * d * 100000.0 * vol

    def tick(self, s):
        return None


class NullJournal:
    def trade(self, *a, **k):
        pass

    def log(self, *a, **k):
        pass

    def signal(self, *a, **k):
        pass


def check(name, cond, detail=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name} {detail}")
    return bool(cond)


def news_tests(cfg) -> bool:
    from datetime import timezone

    from .news import NewsService, parse_calendar, parse_rss, tag_currencies

    ok = True
    cal = parse_calendar([
        {"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
         "impact": "High", "forecast": "120K", "previous": "100K"},
        {"title": "Ivey PMI", "country": "CAD", "date": "2026-12-04T10:00:00-05:00", "impact": "Medium"},
        {"title": "bad row", "country": "EUR", "date": "not-a-date", "impact": "High"},
    ])
    ok &= check("calendar parsed (bad row dropped)", len(cal) == 2)
    nfp_t = ts("08:30")
    ok &= check("calendar time -> UTC epoch", abs(cal[0].t - nfp_t) < 1, f"{cal[0].t} vs {nfp_t}")
    rss = (b"<?xml version='1.0'?><rss><channel>"
           b"<item><title>EUR/USD slides as Fed hike bets rise</title><pubDate>Fri, 04 Dec 2026 12:28:42 GMT</pubDate>"
           b"<link>https://x/1</link></item>"
           b"<item><title>Gold steadies ahead of US NFP</title><pubDate>2026-12-04 13:10:38</pubDate></item>"
           b"</channel></rss>")
    hs = parse_rss(rss, "TEST")
    ok &= check("rss parsed 2 items", len(hs) == 2)
    exp = datetime(2026, 12, 4, 12, 28, 42, tzinfo=timezone.utc).timestamp()
    ok &= check("rss RFC822 date", bool(hs) and abs(hs[0].t - exp) < 1)
    exp2 = datetime(2026, 12, 4, 13, 10, 38, tzinfo=timezone.utc).timestamp()
    ok &= check("rss plain date as GMT", len(hs) == 2 and abs(hs[1].t - exp2) < 1)
    ok &= check("tags EUR/USD pair", tag_currencies("EUR/USD slides as Fed hike bets rise")[:2] == ["EUR", "USD"])
    ok &= check("tags gold + USD", set(tag_currencies("Gold steadies ahead of US NFP")) >= {"XAU", "USD"})
    ok &= check("tags yen/BoJ", "JPY" in tag_currencies("Yen jumps after BoJ Ueda remarks"))
    c = copy.deepcopy(cfg)
    c["news"]["enabled"] = False
    ns = NewsService(c)
    ns.events = cal
    ok &= check("blackout XAUUSD 10m before NFP", ns.blackout("XAUUSD", nfp_t - 600) is not None)
    ok &= check("blackout EURUSD 14m after NFP", ns.blackout("EURUSD", nfp_t + 14 * 60) is not None)
    ok &= check("no blackout EURUSD 20m after", ns.blackout("EURUSD", nfp_t + 20 * 60) is None)
    ok &= check("no blackout EURGBP (no USD)", ns.blackout("EURGBP", nfp_t) is None)
    ok &= check("medium CAD event does not lock", ns.blackout("USDCAD", ts("10:00")) is None)
    ann = ns.announcements(nfp_t - 600)
    ok &= check("15m announcement fires once", len(ann) == 1 and not ns.announcements(nfp_t - 590))
    return ok


def main():
    cfg = copy.deepcopy(DEFAULTS)
    clock = SessionClock(cfg)
    strat = Strategy(cfg, clock)
    ok = True
    print("N3ON selftest")
    print("- sessions")
    ok &= check("10:30 NY is NY AM SB", clock.classify(ts("10:30"))[1].name == "NY AM SB")
    ok &= check("03:15 NY is LONDON SB", clock.classify(ts("03:15"))[1].name == "LONDON SB")
    ok &= check("14:59 NY is NY PM SB", clock.classify(ts("14:59"))[1].name == "NY PM SB")
    ok &= check("08:00 NY is NY AM KZ", clock.classify(ts("08:00"))[1].name == "NY AM KZ")
    ok &= check("23:00 NY is ASIA KZ (midnight wrap)", clock.classify(ts("23:00"))[1].name == "ASIA KZ")
    ok &= check("12:00 NY is off-session", clock.classify(ts("12:00"))[0] is None)
    sat = DAY + timedelta(days=1)
    ok &= check("Saturday market closed", not clock.market_open(ts("12:00", sat)))

    m1 = build_m1()
    m5 = aggregate(m1, 300)
    h1 = build_h1()
    d1 = build_d1()
    now = float(ts("10:25")) + 10
    print("- bullish NY AM Silver Bullet")
    an, setups = strat.analyze("EURUSD", SPEC, m1, m5, h1, d1, Tick(1.10130, 1.10139, now), now, lambda s: None)
    longs = [s for s in setups if s.direction > 0]
    ok &= check("long setup detected", len(longs) == 1, f"(setups={[(s.direction, s.model) for s in setups]})")
    if longs:
        su = longs[0]
        print(f"      {su.model} {su.grade}/{su.score} entry {su.entry:.5f} SL {su.sl:.5f} TP {su.tp:.5f} "
              f"({su.tp_label}) RR {su.rr} | {', '.join(su.confluences)}")
        ok &= check("model is SILVER BULLET", su.model == "SILVER BULLET")
        ok &= check("entry at FVG top 1.10060", abs(su.entry - 1.1006) < 1e-9)
        ok &= check("FVG zone 1.09930-1.10060", abs(su.fvg_bottom - 1.0993) < 1e-9 and abs(su.fvg_top - 1.1006) < 1e-9)
        ok &= check("SL below raid low 1.09850", su.sl < 1.0985)
        ok &= check("TP on H1 buy-side liquidity", su.tp_label == "H1 SH" and su.tp > 1.105, f"tp={su.tp:.5f}")
        ok &= check("RR >= min_rr", su.rr >= cfg["risk"]["min_rr"])
        ok &= check("grade valid", su.grade in GRADES)
        ok &= check("expires after now", su.expires > now)
        rm = RiskManager(cfg)
        lots, money, info = rm.size(su, SPEC, su.entry, su.sl, 10000.0, StubFeed().calc_pnl)
        exp_lots = np.floor(10000 * rm.risk_pct(su.grade, "EURUSD") / 100 / ((su.entry - su.sl) * 100000) * 100) / 100
        ok &= check("lot sizing by grade risk", abs(lots - exp_lots) < 1e-9, f"lots={lots} risk={money:.2f} ({info})")

        print("- paper execution")
        feed = StubFeed()
        px = PaperExecutor(feed, cfg, NullJournal())
        px.ticks = {"EURUSD": Tick(1.10060, 1.10069, feed.t)}
        good, msg, ticket, fill = px.open_market("EURUSD", 1, lots, su.sl, su.tp, "test", {"grade": su.grade})
        ok &= check("paper fill at ask", good and abs(fill - 1.10069) < 1e-12, msg)
        px.on_ticks({"EURUSD": Tick(1.10200, 1.10209, feed.t)})
        p = px.positions()[0]
        ok &= check("floating pnl updates", p.pnl > 0, f"pnl={p.pnl:.2f}")
        px.on_ticks({"EURUSD": Tick(su.tp + 0.0001, su.tp + 0.00019, feed.t)})
        ok &= check("TP hit closes position", not px.positions() and px.balance > 10000, f"balance={px.balance:.2f}")
        good, msg, t2, _ = px.open_market("EURUSD", -1, 0.10, 1.1050, 1.0950, "test", {})
        px.on_ticks({"EURUSD": Tick(1.10500, 1.10510, feed.t)})
        ok &= check("SL hit closes short", not px.positions())

    print("- bearish mirror (same pattern reflected)")
    mm1, mh1, md1 = mirror(m1), mirror(h1), mirror(d1)
    an2, setups2 = strat.analyze("EURUSD", SPEC, mm1, aggregate(mm1, 300), mh1, md1,
                                 Tick(2.2 - 1.10139, 2.2 - 1.10130, now), now, lambda s: None)
    shorts = [s for s in setups2 if s.direction < 0]
    ok &= check("short setup detected", len(shorts) == 1)
    if shorts:
        su = shorts[0]
        print(f"      {su.model} {su.grade}/{su.score} entry {su.entry:.5f} SL {su.sl:.5f} TP {su.tp:.5f} RR {su.rr}")
        ok &= check("short entry at FVG bottom 1.09940", abs(su.entry - (2.2 - 1.1006)) < 1e-9)
        ok &= check("short SL above raid high", su.sl > 2.2 - 1.0985)
        ok &= check("short TP below entry", su.tp < su.entry)

    print("- no setup when price already ran through the stop")
    _, s3 = strat.analyze("EURUSD", SPEC, m1, m5, h1, d1, Tick(1.0980, 1.09809, now), now, lambda s: None)
    ok &= check("invalidated long rejected", not [s for s in s3 if s.direction > 0])

    print("- news")
    ok &= news_tests(cfg)

    print("RESULT:", "ALL PASS" if ok else "FAILURES")
    return 0 if ok else 1
