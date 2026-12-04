"""Forex news: economic calendar (ForexFactory weekly JSON) + live headlines (RSS).

Runs in a background thread so the tick loop never blocks on the network.
Also provides the high-impact news blackout used by the engine before entries.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) N3ON-SNIPER/1.1",
      "Accept": "application/json, application/rss+xml, application/xml, text/xml, */*"}

IMPACT_RANK = {"Holiday": 0, "Non-Economic": 0, "Low": 1, "Medium": 2, "High": 3}

CCY_KEYWORDS = {
    "USD": [r"\busd\b", r"\bdollar\b", r"\bgreenback\b", r"\bfed\b", r"\bfomc\b", r"\bpowell\b", r"\bnfp\b",
            r"\bnonfarm\b", r"\bnon-farm\b", r"\bpayrolls?\b", r"\btreasur(y|ies)\b", r"\bu\.s\.", r"\bus\b",
            r"\bdxy\b", r"\bwall street\b", r"\bwhite house\b", r"\bjobless\b", r"\bism\b", r"\bpce\b"],
    "EUR": [r"\beur\b", r"\beuro\b", r"\becb\b", r"\blagarde\b", r"\beurozone\b", r"\beuro area\b",
            r"\bgerman(y)?\b", r"\bfrench\b", r"\bfrance\b", r"\bitaly\b", r"\bbund\b"],
    "GBP": [r"\bgbp\b", r"\bpound\b", r"\bsterling\b", r"\bcable\b", r"\bboe\b", r"\bbank of england\b",
            r"\bbailey\b", r"\buk\b", r"\bbritain\b", r"\bbritish\b", r"\bgilts?\b"],
    "JPY": [r"\bjpy\b", r"\byen\b", r"\bboj\b", r"\bbank of japan\b", r"\bueda\b", r"\bjapan(ese)?\b",
            r"\bjgbs?\b", r"\bnikkei\b"],
    "CHF": [r"\bchf\b", r"\bfranc\b", r"\bsnb\b", r"\bswiss\b", r"\bswitzerland\b"],
    "CAD": [r"\bcad\b", r"\bloonie\b", r"\bboc\b", r"\bbank of canada\b", r"\bcanad(a|ian)\b", r"\bmacklem\b"],
    "AUD": [r"\baud\b", r"\baussie\b", r"\brba\b", r"\baustralia(n)?\b", r"\bbullock\b"],
    "NZD": [r"\bnzd\b", r"\bkiwi\b", r"\brbnz\b", r"\bnew zealand\b"],
    "XAU": [r"\bgold\b", r"\bxau\b", r"\bbullion\b", r"\bprecious metals?\b"],
    "XAG": [r"\bsilver\b", r"\bxag\b"],
    "OIL": [r"\boil\b", r"\bcrude\b", r"\bwti\b", r"\bbrent\b", r"\bopec\+?\b"],
}
_CCY_RX = {k: re.compile("|".join(v), re.I) for k, v in CCY_KEYWORDS.items()}
_PAIR_RX = re.compile(r"\b(EUR|GBP|USD|JPY|CHF|CAD|AUD|NZD|XAU|XAG)\s?/?\s?(EUR|GBP|USD|JPY|CHF|CAD|AUD|NZD)\b", re.I)
_HOT_RX = re.compile(r"\b(breaking|flash|surprise|unexpected|emergency|intervention|hike|cut|rate decision|"
                     r"nfp|cpi|payrolls?|fomc|war|sanction|tariffs?)\b", re.I)


def tag_currencies(title: str) -> list[str]:
    tags = []
    for m in _PAIR_RX.finditer(title):
        for c in (m.group(1).upper(), m.group(2).upper()):
            if c not in tags:
                tags.append(c)
    for k, rx in _CCY_RX.items():
        if k not in tags and rx.search(title):
            tags.append(k)
    return tags[:4]


@dataclass
class CalEvent:
    t: float  # UTC epoch
    ccy: str
    title: str
    impact: str
    forecast: str = ""
    previous: str = ""
    actual: str = ""

    @property
    def rank(self) -> int:
        return IMPACT_RANK.get(self.impact, 0)


@dataclass
class Headline:
    t: float
    source: str
    title: str
    link: str
    tags: list = field(default_factory=list)
    hot: bool = False


def parse_calendar(data) -> list[CalEvent]:
    out = []
    for x in data or []:
        try:
            dt = datetime.fromisoformat(str(x["date"]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            out.append(CalEvent(dt.timestamp(), str(x.get("country", "")).upper(), str(x.get("title", "")).strip(),
                                str(x.get("impact", "")), str(x.get("forecast", "") or ""),
                                str(x.get("previous", "") or ""), str(x.get("actual", "") or "")))
        except Exception:
            continue
    out.sort(key=lambda e: e.t)
    return out


def _parse_date(s: str) -> float:
    s = (s or "").strip()
    if not s:
        return 0.0
    try:
        return parsedate_to_datetime(s).timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            d = datetime.strptime(s, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)  # feeds without tz publish in GMT
            return d.timestamp()
        except Exception:
            continue
    return 0.0


def parse_rss(raw: bytes, source: str) -> list[Headline]:
    root = ET.fromstring(raw)
    out = []
    items = root.findall(".//item")
    if not items:  # Atom
        ns = "{http://www.w3.org/2005/Atom}"
        for e in root.findall(f".//{ns}entry"):
            title = (e.findtext(f"{ns}title") or "").strip()
            link_el = e.find(f"{ns}link")
            link = link_el.get("href", "") if link_el is not None else ""
            t = _parse_date(e.findtext(f"{ns}updated") or e.findtext(f"{ns}published") or "")
            if title:
                out.append(Headline(t, source, title, link, tag_currencies(title), bool(_HOT_RX.search(title))))
        return out
    for it in items:
        title = re.sub(r"\s+", " ", (it.findtext("title") or "")).strip()
        if not title:
            continue
        t = _parse_date(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date") or "")
        out.append(Headline(t, source, title, (it.findtext("link") or "").strip(), tag_currencies(title),
                            bool(_HOT_RX.search(title))))
    return out


def symbol_currencies(sym: str) -> set[str]:
    s = sym.upper()
    out = {s[:3], s[3:6]}
    if s.startswith(("XAU", "XAG")):
        out.add("USD")  # metals react to every USD release
    return out


class NewsService:
    def __init__(self, cfg: dict, logf=None):
        n = cfg.get("news", {})
        self.enabled = bool(n.get("enabled", True))
        self.cal_url = n.get("calendar_url", "")
        self.feeds = n.get("feeds", [])
        self.cal_every = float(n.get("calendar_refresh_min", 30)) * 60
        self.hl_every = float(n.get("headline_refresh_sec", 60))
        self.max_headlines = int(n.get("max_headlines", 80))
        bo = n.get("blackout", {})
        self.bo_enabled = bool(bo.get("enabled", True))
        self.bo_rank = IMPACT_RANK.get(bo.get("min_impact", "High"), 3)
        self.bo_before = float(bo.get("before_min", 15)) * 60
        self.bo_after = float(bo.get("after_min", 15)) * 60
        self.cache_path = os.path.join(cfg.get("state_dir", "state"), "news_calendar.json")
        self.logf = logf or (lambda m, s="white": None)
        self.lock = threading.Lock()
        self.events: list[CalEvent] = []
        self.headlines: list[Headline] = []
        self.new_ids: dict[str, float] = {}
        self.status = {"calendar": "waiting", "headlines": "waiting", "cal_at": 0.0, "hl_at": 0.0}
        self._seen: set[str] = set()
        self._first_hl = True
        self._stop = threading.Event()
        self._thread = None
        self._announced: set[str] = set()

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        if not self.enabled:
            self.status["calendar"] = self.status["headlines"] = "disabled"
            return
        self._load_cache()
        self._thread = threading.Thread(target=self._run, name="n3on-news", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        next_cal = self.status["cal_at"] + self.cal_every if self.events else 0.0
        next_hl = 0.0
        while not self._stop.is_set():
            t = time.time()
            if t >= next_cal and self.cal_url:
                ok = self._fetch_calendar()
                next_cal = t + (self.cal_every if ok else 300)
            if t >= next_hl and self.feeds:
                self._fetch_headlines()
                next_hl = t + self.hl_every
            self._stop.wait(1.0)

    # ------------------------------------------------------------------ fetch
    @staticmethod
    def _get(url: str, timeout: float = 12.0) -> bytes:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def _load_cache(self):
        try:
            with open(self.cache_path, "r", encoding="utf-8") as f:
                c = json.load(f)
            ev = parse_calendar(c.get("data"))
            with self.lock:
                self.events = ev
                self.status["cal_at"] = float(c.get("fetched", 0))
                self.status["calendar"] = f"cache {len(ev)} events"
        except Exception:
            pass

    def _fetch_calendar(self) -> bool:
        try:
            data = json.loads(self._get(self.cal_url))
            ev = parse_calendar(data)
            if not ev:
                raise ValueError("empty calendar")
            with self.lock:
                self.events = ev
                self.status["cal_at"] = time.time()
                self.status["calendar"] = f"ok {len(ev)} events"
            try:
                os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
                with open(self.cache_path, "w", encoding="utf-8") as f:
                    json.dump({"fetched": time.time(), "data": data}, f)
            except Exception:
                pass
            hi = sum(1 for e in ev if e.rank >= 3)
            self.logf(f"NEWS calendar loaded: {len(ev)} events this week, {hi} high-impact", "#8a93a6")
            return True
        except Exception as e:
            with self.lock:
                self.status["calendar"] = f"error {type(e).__name__}"
            self.logf(f"NEWS calendar fetch failed: {e!r} (retry in 5m)", "#ff9f43")
            return False

    def _fetch_headlines(self):
        got = []
        errs = []
        for f in self.feeds:
            try:
                got.extend(parse_rss(self._get(f["url"]), f["name"]))
            except Exception as e:
                errs.append(f"{f.get('name', '?')}:{type(e).__name__}")
        if not got:
            with self.lock:
                self.status["headlines"] = "error " + ",".join(errs)
            return
        now = time.time()
        merged = {}
        with self.lock:
            for h in self.headlines + got:
                key = re.sub(r"[^a-z0-9]", "", h.title.lower())[:90]
                if key not in merged or (h.t and h.t < merged[key].t):
                    merged[key] = h
            fresh = []
            for key, h in merged.items():
                if key not in self._seen:
                    self._seen.add(key)
                    if not self._first_hl:
                        self.new_ids[key] = now
                        fresh.append(h)
            self.headlines = sorted(merged.values(), key=lambda h: -h.t)[:self.max_headlines]
            self.status["hl_at"] = now
            self.status["headlines"] = f"ok {len(self.headlines)}" + (f" ({','.join(errs)} down)" if errs else "")
        if not self._first_hl:
            for h in sorted(fresh, key=lambda h: h.t)[-5:]:
                tg = "/".join(h.tags) if h.tags else "FX"
                self.logf(f"NEWS [{h.source}] {tg}: {h.title}", "bold #ffd23f" if h.hot else "#e0c97f")
        self._first_hl = False

    # ------------------------------------------------------------------ queries (thread-safe snapshots)
    def snapshot(self):
        with self.lock:
            return list(self.events), list(self.headlines), dict(self.status), dict(self.new_ids)

    def is_new(self, h: Headline, new_ids: dict, window: float = 180.0) -> bool:
        key = re.sub(r"[^a-z0-9]", "", h.title.lower())[:90]
        t = new_ids.get(key)
        return bool(t and time.time() - t < window)

    def upcoming(self, now: float, min_rank: int = 2, limit: int = 20, past_min: float = 60):
        with self.lock:
            ev = list(self.events)
        return [e for e in ev if e.rank >= min_rank and e.t >= now - past_min * 60][:limit]

    def next_high(self, now: float):
        with self.lock:
            for e in self.events:
                if e.rank >= 3 and e.t >= now - 60:
                    return e
        return None

    def blackout(self, sym: str, now: float):
        """Return the event that locks this symbol right now, else None."""
        if not self.bo_enabled:
            return None
        ccys = symbol_currencies(sym)
        with self.lock:
            for e in self.events:
                if e.t - self.bo_before > now:
                    break
                if e.rank < self.bo_rank or now > e.t + self.bo_after:
                    continue
                if e.ccy in ccys or e.ccy == "ALL":
                    return e
        return None

    def announcements(self, now: float):
        """High-impact events crossing the 15m / release marks, each reported once."""
        out = []
        with self.lock:
            ev = [e for e in self.events if e.rank >= 3 and now - 120 <= e.t <= now + 15 * 60 + 60]
        for e in ev:
            k15 = f"{e.t}|{e.ccy}|{e.title}|15"
            k0 = f"{e.t}|{e.ccy}|{e.title}|0"
            if e.t - now <= 15 * 60 and e.t > now and k15 not in self._announced:
                self._announced.add(k15)
                out.append((e, int((e.t - now) // 60)))
            if now >= e.t and k0 not in self._announced:
                self._announced.add(k0)
                out.append((e, 0))
        return out
