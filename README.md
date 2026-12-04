# N3ON SNIPER — ICT Silver Bullet / Sniper Entry auto-trader (MT5, terminal)

A Python agent that runs in your terminal. It does not run as an EA inside MT5; it talks to your MT5 terminal through the official `MetaTrader5` Python API.

- Polls every configured pair (default: **XAUUSD** + all 28 FX majors/crosses + XAGUSD) every 200 ms. Every price change shows up in the colored **TICK STREAM**, along with a short read of where price is: which liquidity level it is raiding, how far it is from BSL/SSL, whether it is inside an FVG, how far it is from an armed entry.
- On each closed M1 bar it runs the full ICT pass on every pair:
  liquidity map → raid + reclaim → MSS with displacement → FVG → entry/SL/TP → confluence score → grade.
- Places market orders automatically (or limit orders, if you pick that mode) with **SL and TP attached on the broker side**. It also manages open trades: partial at 1R, breakeven, R-step trailing, time exit.
- Risk depends on setup quality (grade A+/A/B/C), not a fixed lot size.

## Quick start (Windows)

```powershell
git clone https://github.com/LittleKenzy/n3on-sniper.git
cd n3on-sniper
pip install -r requirements.txt
python main.py --selftest          # offline checks, < 5 s
python main.py                     # dashboard, mode from config.json (default: live)
python main.py --mode paper        # real MT5 prices, simulated fills
python main.py --mode sim          # no MT5 needed: synthetic market, clock x12 from 09:50 NY
python main.py --headless --seconds 60   # plain log output (for servers / debugging)
```
Or double-click `run.bat`.

Before you run live:
1. MT5 is open and logged in. Any account works; real accounts run as PAPER unless you set `allow_real_account: true`.
2. The **Algo Trading** button in the MT5 toolbar is ON (green).
3. Use a maximized terminal (Windows Terminal), ideally 200×55 or larger, so all 30 pairs fit.

Keys: `Q` quit · `P` pause or resume auto-trading (signals keep running) · `N` show/hide news widgets · `X` twice to flatten every N3ON position.

## MT5 connection check (preflight)

In `live` / `paper` mode the agent checks MT5 **before** the engine starts and shows a checklist:

| Check | If it fails |
|---|---|
| MetaTrader5 package | `pip install MetaTrader5` |
| Terminal running & reachable | open MetaTrader 5; if you have several MT5 installs, set `mt5.path` |
| Account logged in | MT5: File > Login to Trade Account |
| Connected to broker server | check internet / Rescan servers / re-login |
| Algo Trading ON (required for live) | click **Algo Trading** in the MT5 toolbar (Ctrl+E) |
| Account allows automated trading | not an investor (read-only) login; broker allows EAs |
| Symbols (XAUUSD + FX) | fix `symbol_suffix` or the symbol names |

If something isn't ready, the screen shows **HOW TO FIX** steps and retries every 5 s. `R` retries now, `S` continues in SIM, `Q` quits. Once every check passes, it shows `✔ MT5 CONNECTED` and the dashboard starts.
While running: if MT5 drops (offline, or the terminal gets closed), the header shows `MT5 DISCONNECTED • RECONNECTING`, new entries are blocked (armed setups stay armed), and the agent re-attaches to the terminal every 10 s. If Algo Trading gets switched off mid-session, entries are blocked until you switch it back on. Open positions keep their broker-side SL/TP the whole time.
Settings: `preflight.enabled`, `preflight.retry_sec`, `preflight.reconnect_sec`.

## News widgets

- **CALENDAR**: ForexFactory weekly calendar (`nfs.faireconomy.media/ff_calendar_thisweek.json`): impact ●●●, currency, countdown, forecast (F) / previous (P). Medium+ shown by default (`news.calendar_min_impact`). Refreshed every 30 min and cached in `state/` (that endpoint rate-limits). That feed does not publish actual values.
- **FOREX NEWS WIRE**: RSS headlines from FXStreet, investingLive (ex-ForexLive) and Investing.com, refreshed every 60 s, deduplicated, auto-tagged by currency (USD/EUR/GBP/JPY/CHF/CAD/AUD/NZD/XAU/XAG/OIL). New headlines blink `NEW`; hot words (NFP, CPI, FOMC, hike, cut, intervention...) are highlighted and also written to the engine log.
- Header shows the next high-impact event with a countdown.
- **News blackout**: a High-impact event locks new entries for ±15 min on every pair containing that currency (USD events also lock XAUUSD/XAGUSD). Market watch shows `NEWS LOCK USD in 4m`. Configure in `news.blackout` (`enabled: false` to trade through news).
- Add or remove feeds in `news.feeds` (any RSS/Atom URL). News runs in a background thread, so a network outage never stalls the trading loop.

## The model

| Step | Rule |
|---|---|
| Liquidity map | PDH/PDL, Asia range (20:00–00:00 NY), London range (02–05), NY AM range (07–11), EQH/EQL (M5), H1/M5/M1 swing highs and lows. Each level is tracked as **resting** or **taken** (the time of its first breach). |
| Raid | Price trades through a resting level and closes back inside within `reclaim_bars`, so it is a stop hunt and not a breakout |
| MSS | Price closes through the swing that fed the raid within `mss_max_bars`, with a displacement candle body ≥ `displacement_atr` × ATR |
| Entry | The largest unmitigated FVG left by the displacement. Entry at the proximal edge (default) or CE (`fvg_entry: "ce"`) |
| SL | Beyond the raid extreme + ATR buffer + spread. If that is wider than `max_sl_atr`, it tightens to beyond the FVG candles |
| TP | The nearest resting opposite liquidity that gives RR ≥ `min_rr` (draw on liquidity). If none exists, TP is set at `min_rr`, capped at `max_rr` |
| Model tag | MSS inside 03–04 / 10–11 / 14–15 NY = **SILVER BULLET**; inside another killzone = **ICT SNIPER**; anything else = **SNIPER OFF-KZ** (capped at grade C) |

Confluence score: SB window +3, killzone +1, major-level raid +1, strong displacement +1, HTF (H1) bias aligned +2 (against it −1), premium/discount +1, OTE overlap +1, OB+FVG +1, SMT divergence vs correlated pair +1, real DOL target +1, RR ≥ 3 +1.
Grades: A+ ≥ 8, A ≥ 6, B ≥ 4, else C.

Setups expire 30 min after the MSS, or at SB window end + 15 min. They are cancelled if price trades through the SL level first, or reaches the target without retracing.

## Flexible risk (config.json → `risk`)

| Grade | Risk per trade (of equity) |
|---|---|
| A+ | 1.00 % |
| A | 0.75 % |
| B | 0.50 % |
| C | 0.25 % |

Lot size is computed with `order_calc_profit` for the exact symbol, so the money at risk is exact for XAUUSD, JPY crosses, and so on.
Portfolio guards:
- max 10 open trades, 1 per symbol, max 4 trades leaning the same way on one currency
- daily loss halt at −4 % of the day's starting equity
- spread must be ≤ 25 % of the SL distance

Tuning:
- `strategy.min_grade: "B"` cuts out the C trades.
- `strategy.trade_outside_killzones: false` gives you pure killzone/SB trading.
- `strategy.entry_mode: "limit"` rests broker-side limit orders at the FVG instead of using touch entry.

## Files

```
main.py                    entry point
config.json                all settings (created on first run)
n3on_sniper/app.py         CLI, mode selection, UI/headless loops, hotkeys
n3on_sniper/engine.py      tick loop, setup lifecycle, triggers, trade management
n3on_sniper/strategy.py    ICT Silver Bullet / sniper model + scoring
n3on_sniper/ict.py         ATR, pivots, FVG, structure primitives
n3on_sniper/feed.py        MT5 feed (UTC-normalised) + synthetic SIM feed
n3on_sniper/executor.py    LiveExecutor (MT5 orders) + PaperExecutor
n3on_sniper/risk.py        grade-based sizing + portfolio guards
n3on_sniper/sessions.py    NY-time killzones / Silver Bullet windows (DST aware)
n3on_sniper/ui.py          rich dashboard
n3on_sniper/news.py        calendar + RSS headlines thread, currency tagging, news blackout
n3on_sniper/journal.py     logs/engine_*.log, logs/signals.csv, logs/trades.csv
n3on_sniper/selftest.py    offline tests
```

The agent only touches positions that carry its own magic number (`880011`). Positions from your other bots are left alone.
