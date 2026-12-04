from __future__ import annotations

import csv
import os
from datetime import datetime


class Journal:
    def __init__(self, d: str):
        os.makedirs(d, exist_ok=True)
        self.d = d
        day = datetime.now().strftime("%Y%m%d")
        self._log = open(os.path.join(d, f"engine_{day}.log"), "a", encoding="utf-8", buffering=1)

    def log(self, line: str):
        try:
            self._log.write(line + "\n")
        except Exception:
            pass

    def _csv(self, name: str, header: list, row: list):
        path = os.path.join(self.d, name)
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(header)
            w.writerow(row)

    def signal(self, su):
        self._csv("signals.csv",
                  ["time_local", "id", "symbol", "dir", "model", "window", "grade", "score", "entry", "sl", "tp",
                   "rr", "swept", "tp_label", "confluences"],
                  [datetime.now().isoformat(timespec="seconds"), su.id, su.symbol,
                   "LONG" if su.direction > 0 else "SHORT", su.model, su.window, su.grade, su.score,
                   su.entry, su.sl, su.tp, su.rr, su.swept_label, su.tp_label, " | ".join(su.confluences)])

    def trade(self, event: str, **kw):
        keys = ["ticket", "symbol", "dir", "lots", "price", "sl", "tp", "pnl", "reason", "grade", "model"]
        self._csv("trades.csv", ["time_local", "event"] + keys,
                  [datetime.now().isoformat(timespec="seconds"), event] + [kw.get(k, "") for k in keys])
