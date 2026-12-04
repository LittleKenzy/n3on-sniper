from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


@dataclass(frozen=True)
class Window:
    name: str
    start: int  # minute of NY day
    end: int
    kind: str  # "SB" | "KZ"

    def contains(self, m: int) -> bool:
        if self.start < self.end:
            return self.start <= m < self.end
        return m >= self.start or m < self.end

    def minutes_left(self, m: int) -> int:
        return (self.end - m) % 1440

    def minutes_until(self, m: int) -> int:
        return (self.start - m) % 1440

    @property
    def length(self) -> int:
        return (self.end - self.start) % 1440 or 1440

    def label(self) -> str:
        return f"{self.start // 60:02d}:{self.start % 60:02d}-{self.end // 60:02d}:{self.end % 60:02d}"


class SessionClock:
    """All ICT time logic runs on New York local time (DST aware)."""

    def __init__(self, cfg: dict):
        s = cfg["sessions"]
        self.sb = [Window(n, hm(a), hm(b), "SB") for a, b, n in s["silver_bullets"]]
        self.kz = [Window(n, hm(a), hm(b), "KZ") for a, b, n in s["killzones"]]

    @staticmethod
    def ny(ts: float) -> datetime:
        return datetime.fromtimestamp(ts, NY)

    def minute(self, ts: float) -> int:
        d = self.ny(ts)
        return d.hour * 60 + d.minute

    def sb_at(self, ts: float):
        m = self.minute(ts)
        for w in self.sb:
            if w.contains(m):
                return w
        return None

    def kz_at(self, ts: float):
        m = self.minute(ts)
        for w in self.kz:
            if w.contains(m):
                return w
        return None

    def classify(self, ts: float):
        w = self.sb_at(ts)
        if w:
            return "SB", w
        w = self.kz_at(ts)
        if w:
            return "KZ", w
        return None, None

    def next_sb(self, ts: float):
        m = self.minute(ts)
        best = None
        for w in self.sb:
            mins = w.minutes_until(m)
            if mins == 0:
                mins = 1440
            if best is None or mins < best[1]:
                best = (w, mins)
        return best

    def window_end_utc(self, w: Window, ts: float) -> float:
        return (int(ts // 60) * 60) + w.minutes_left(self.minute(ts)) * 60

    @staticmethod
    def market_open(ts: float) -> bool:
        d = datetime.fromtimestamp(ts, NY)
        wd = d.weekday()
        if wd == 5:
            return False
        if wd == 4 and d.hour >= 17:
            return False
        if wd == 6 and d.hour < 17:
            return False
        return True

    @staticmethod
    def _at(d: date, day_off: int, hhmm: str) -> float:
        dd = d + timedelta(days=day_off)
        h, m = hhmm.split(":")
        return datetime(dd.year, dd.month, dd.day, int(h), int(m), tzinfo=NY).timestamp()

    def ny_midnight_utc(self, ts: float) -> float:
        return self._at(self.ny(ts).date(), 0, "00:00")

    def day_key(self, ts: float) -> str:
        return self.ny(ts).strftime("%Y-%m-%d")

    def session_ranges(self, ts: float) -> dict:
        d = self.ny(ts).date()
        return {
            "ASIA": (self._at(d, -1, "20:00"), self._at(d, 0, "00:00")),
            "LONDON": (self._at(d, 0, "02:00"), self._at(d, 0, "05:00")),
            "NY AM": (self._at(d, 0, "07:00"), self._at(d, 0, "11:00")),
        }
