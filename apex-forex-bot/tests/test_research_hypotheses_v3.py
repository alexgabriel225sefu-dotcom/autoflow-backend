"""Five pre-registered hypotheses, research v3 (N1..N5): the rules are the written rules.

WHAT THIS PROTECTS

  * N1 session opening-range breakout: London range = the 07:00 bar, entries on bars opening
    08:00..10:00; NY range = the 13:00 bar, entries on bars opening 14:00..16:00; the FIRST close
    beyond the range only; one signal per symbol per session per UTC day; H1 only
  * N2 daily-trend filter on H1: direction from the last COMPLETED D1 close vs its EMA(50); entries
    are RSI(14) crossing back through 40 (long) / 60 (short) in that direction
  * N3 gold session behaviour: the 00:00-07:00 UTC move continues, only XAUUSD, only when the move
    exceeds 0.5 x ATR(14); its own exit is a time exit at 10:00 UTC with a 2.5 ATR stop
  * N4 multi-timeframe confirmation: a 20-bar breakout only with the last COMPLETED H4 EMA50/EMA200
    in the same direction
  * N5 H4 volatility compression (as H-A) filtered by the completed daily direction
  * higher-timeframe bars are COMPLETED ones only; nothing reads bars after the signal bar
    (running the generator on truncated data gives the same earlier signals)
  * a bad timestamp or the wrong timeframe fails closed; hours are fixed UTC (DST caveat documented)

Run: python tests/test_research_hypotheses_v3.py
"""
import datetime as dt
import os
import random
import sys
import tempfile
import types

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-hypv3-"))

from apex import strategy_api  # noqa: E402
from research import cachekey, hypotheses_v3 as H  # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' - ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


MON = int(dt.datetime(2026, 3, 2, tzinfo=dt.timezone.utc).timestamp())           # a Monday, 00:00 UTC


def bar(t, o, h, l, c):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 0.0}


def day_bars(day0, upto_hour, fn=None):
    """Hourly bars from 00:00 to `upto_hour` (inclusive) of the UTC day starting at day0."""
    out = []
    for hr in range(0, upto_hour + 1):
        o = 1.0
        out.append(bar(day0 + hr * 3600, o, o + 0.0004, o - 0.0004, o))
    if fn:
        for hr, v in fn.items():
            out[hr] = bar(day0 + hr * 3600, *v)
    return out


def mk(candles, symbol="EURUSD", tf="1h"):
    return types.SimpleNamespace(candles=candles, timeframe=tf, symbol=symbol)


def decide(mode, candles, symbol="EURUSD", tf="1h"):
    return strategy_api.get(mode).decide(mk(candles, symbol, tf))


print("\n[registry] five strategies, registered like the others")
check("n1..n5 are registered", all(strategy_api.get(m) is not None for m in H.MODES), str(H.MODES))
check("at most five hypotheses", len(H.MODES) == 5)
check("n3 is XAUUSD only and has its own time exit; the others use X1..X5",
      H.SYMBOLS_ONLY == {"n3": ["XAUUSD"]} and H.OWN_EXIT["n3"] == {"kind": "time", "sl": 2.5, "bars": 3})

print("\n[N1] session opening-range breakout")
rng_bar = (1.0, 1.0010, 0.9990, 1.0)
# London: range bar opens 07:00; signal bar opens 08:00 and closes above 1.0010
c = day_bars(MON, 8, {7: rng_bar, 8: (1.0, 1.0016, 0.9998, 1.0015)})
check("London: first close above the 07:00 range -> BUY", decide("n1", c)["action"] == "BUY")
c = day_bars(MON, 8, {7: rng_bar, 8: (1.0, 1.0002, 0.9985, 0.9985)})
check("London: first close below the range -> SELL", decide("n1", c)["action"] == "SELL")
c = day_bars(MON, 8, {7: rng_bar, 8: (1.0, 1.0004, 0.9996, 1.0002)})
check("London: a close inside the range -> HOLD", decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 9, {7: rng_bar, 8: (1.0, 1.0016, 0.9998, 1.0015), 9: (1.0015, 1.0030, 1.0010, 1.0025)})
check("London: only the FIRST break counts (an earlier break already used the day's trade)",
      decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 9, {7: rng_bar, 8: (1.0, 1.0004, 0.9996, 1.0002), 9: (1.0, 1.0016, 0.9998, 1.0015)})
check("London: a break on the 09:00 bar after an inside 08:00 bar is the first break -> BUY",
      decide("n1", c)["action"] == "BUY")
c = day_bars(MON, 10, {7: rng_bar, 10: (1.0, 1.0016, 0.9998, 1.0015)})
check("London: the 10:00 bar is still inside the 08:00-11:00 entry window",
      decide("n1", c)["action"] == "BUY")
c = day_bars(MON, 11, {7: rng_bar, 11: (1.0, 1.0016, 0.9998, 1.0015)})
check("London: a bar opening 11:00 is outside the window -> HOLD", decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 6, {})
c = c + [bar(MON + 8 * 3600, 1.0, 1.0016, 0.9998, 1.0015)]
check("London: the range bar is missing -> HOLD, never a guess", decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 14, {13: rng_bar, 14: (1.0, 1.0016, 0.9998, 1.0015)})
check("NY: the 13:00 bar is the range, a close above on the 14:00 bar -> BUY", decide("n1", c)["action"] == "BUY")
c = day_bars(MON, 17, {13: rng_bar, 17: (1.0, 1.0016, 0.9998, 1.0015)})
check("NY: a bar opening 17:00 is outside the window -> HOLD", decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 14, {7: rng_bar, 13: (1.0, 1.0030, 0.9970, 1.0), 14: (1.0, 1.0016, 0.9998, 1.0015)})
check("NY: the NY range is the 13:00 bar, not the London one (1.0016 is inside 0.9970-1.0030) -> HOLD",
      decide("n1", c)["action"] == "HOLD")
c = day_bars(MON, 8, {7: rng_bar, 8: (1.0, 1.0016, 0.9998, 1.0015)})
check("a 4h timeframe is not defined for N1: fail closed", decide("n1", c, tf="4h")["action"] == "HOLD")
check("an unknown timeframe fails closed", decide("n1", c, tf="")["action"] == "HOLD")
bad = [dict(x) for x in c]
bad[-1]["time"] = None
check("a bad timestamp fails closed", decide("n1", bad)["action"] == "HOLD")
bad[-1]["time"] = float("nan")
check("a NaN timestamp fails closed", decide("n1", bad)["action"] == "HOLD")
c = day_bars(MON, 8, {7: rng_bar, 8: (1.0, 1.0016, 0.9998, 1.0015)})
c[-1]["time"] += 600
check("a bar not aligned to the hour fails closed", decide("n1", c)["action"] == "HOLD")

print("\n[N2] daily-trend filter on H1 entries")
orig_trend, orig_cross = H._daily_trend, H._rsi_cross
H._daily_trend = lambda candles, secs: 1
H._rsi_cross = lambda candles: "up"
check("uptrend + RSI back up through 40 -> BUY", decide("n2", day_bars(MON, 9))["action"] == "BUY")
H._rsi_cross = lambda candles: "down"
check("uptrend + RSI back down through 60 -> HOLD (against the daily trend)", decide("n2", day_bars(MON, 9))["action"] == "HOLD")
H._daily_trend = lambda candles, secs: -1
check("downtrend + RSI back down through 60 -> SELL", decide("n2", day_bars(MON, 9))["action"] == "SELL")
H._rsi_cross = lambda candles: "up"
check("downtrend + RSI up through 40 -> HOLD", decide("n2", day_bars(MON, 9))["action"] == "HOLD")
H._daily_trend = lambda candles, secs: None
check("daily trend unknown (not enough completed days) -> HOLD", decide("n2", day_bars(MON, 9))["action"] == "HOLD")
H._daily_trend, H._rsi_cross = orig_trend, orig_cross
check("N2 is H1 only: another timeframe fails closed", decide("n2", day_bars(MON, 9), tf="4h")["action"] == "HOLD")

closes = [1.0 + 0.001 * k for k in range(60)]
down = [closes[-1] - 0.002 * k for k in range(40)]
seq = closes + down
cs = [bar(MON + k * 3600, seq[k], seq[k] + 0.0003, seq[k] - 0.0003, seq[k]) for k in range(len(seq))]
check("RSI cross helper: a steady fall never reports a cross up", H._rsi_cross(cs) in (None, "down"))
bounce = seq + [seq[-1] + 0.01 * (k + 1) for k in range(3)]
hit = None
for k in range(len(seq) + 1, len(bounce) + 1):
    cs2 = [bar(MON + i * 3600, bounce[i], bounce[i] + 0.0003, bounce[i] - 0.0003, bounce[i]) for i in range(k)]
    if H._rsi_cross(cs2) == "up":
        hit = k
        break
check("RSI cross helper: a bounce from oversold reports a cross up through 40", hit is not None, str(hit))


def daily_series(n_days, drift, start=1.10):
    """Weekday-only H1 bars, 22 per day (00:00..21:00), a steady drift per day."""
    out = []
    t = MON
    price = start
    d = 0
    while d < n_days:
        wd = dt.datetime.fromtimestamp(t, dt.timezone.utc).weekday()
        if wd < 5:
            for hr in range(22):
                o = price
                price = o + drift / 22.0
                out.append(bar(t + hr * 3600, o, max(o, price) + 0.0001, min(o, price) - 0.0001, price))
            d += 1
        t += 86400
    return out


up = daily_series(110, 0.002)
sig_bar_day = up[-1]["time"] // 86400
check("daily trend: a steady rise gives +1", H._daily_trend(up, 3600) == 1, str(H._daily_trend(up, 3600)))
dn = daily_series(110, -0.002, start=1.40)
check("daily trend: a steady fall gives -1", H._daily_trend(dn, 3600) == -1)
check("daily trend: fewer than 80 completed days -> None (unknown), never guessed", H._daily_trend(daily_series(60, 0.002), 3600) is None)
crash = [dict(x) for x in up]
for x in crash[-10:]:
    x["close"] = x["open"] = x["high"] = x["low"] = 0.50          # the CURRENT day collapses
check("the signal bar's own day is never used: a crash inside today leaves the trend unchanged",
      H._daily_trend(crash, 3600) == H._daily_trend(up, 3600))
holey = [x for x in up if (x["time"] // 86400) != up[-1]["time"] // 86400 - 1]
check("a day with too few hourly bars is not a daily bar (here: dropped entirely)", H._daily_trend(holey, 3600) in (1, None))

print("\n[N3] gold: the Asian-session move continues until 10:00 UTC")
asian = {k: (1.0, 1.0004, 0.9996, 1.0) for k in range(0, 7)}
# a rise of 3.0 over 00:00..06:00 on top of an hourly ATR of about 0.0008
flat_gold = day_bars(MON, 6)
rise = [dict(x) for x in flat_gold]
for k, x in enumerate(rise):
    base = 2000.0 + k * 0.5
    x.update(open=base, close=base + 0.5, high=base + 0.6, low=base - 0.1)
fall = [dict(x) for x in flat_gold]
for k, x in enumerate(fall):
    base = 2000.0 - k * 0.5
    x.update(open=base, close=base - 0.5, high=base + 0.1, low=base - 0.6)
quiet = [dict(x) for x in flat_gold]
for k, x in enumerate(quiet):
    x.update(open=2000.0, close=2000.0, high=2000.4, low=1999.6)
prev = [bar(MON - 86400 + k * 3600, 2000.0, 2000.4, 1999.6, 2000.0) for k in range(24)]
rise_p, fall_p, quiet_p = prev + rise, prev + fall, prev + quiet
check("rise over 0.5 x ATR -> BUY", decide("n3", rise_p, "XAUUSD")["action"] == "BUY")
check("fall over 0.5 x ATR -> SELL", decide("n3", fall_p, "XAUUSD")["action"] == "SELL")
check("no move -> HOLD", decide("n3", quiet_p, "XAUUSD")["action"] == "HOLD")
check("only XAUUSD: the same rise on EURUSD -> HOLD", decide("n3", rise_p, "EURUSD")["action"] == "HOLD")
check("only the bar opening 06:00 can signal: 05:00 -> HOLD", decide("n3", rise_p[:-1], "XAUUSD")["action"] == "HOLD")
check("a missing Asian bar -> HOLD", decide("n3", rise_p[:-5] + rise_p[-4:], "XAUUSD")["action"] == "HOLD")
check("4h timeframe fails closed", decide("n3", rise_p, "XAUUSD", tf="4h")["action"] == "HOLD")

print("\n[N4] multi-timeframe confirmation: H1 20-bar breakout with the completed H4 trend")


def breakout_series(n=60, up=True):
    out = [bar(MON + k * 3600, 1.0, 1.0010, 0.9990, 1.0) for k in range(n)]
    t = MON + n * 3600
    out.append(bar(t, 1.0, 1.0050, 0.9995, 1.0040) if up else bar(t, 1.0, 1.0005, 0.9950, 0.9960))
    return out


orig_h4 = H._h4_trend
H._h4_trend = lambda candles: 1
check("close above the prior 20-bar high with H4 up -> BUY", decide("n4", breakout_series())["action"] == "BUY")
check("the same break with H4 down -> HOLD (against the H4 trend)", (setattr(H, "_h4_trend", lambda c: -1) or True)
      and decide("n4", breakout_series())["action"] == "HOLD")
check("close below the prior 20-bar low with H4 down -> SELL", decide("n4", breakout_series(up=False))["action"] == "SELL")
H._h4_trend = lambda candles: None
check("H4 trend unknown -> HOLD", decide("n4", breakout_series())["action"] == "HOLD")
H._h4_trend = lambda candles: 1
flat_c = [bar(MON + k * 3600, 1.0, 1.0010, 0.9990, 1.0) for k in range(61)]
check("no breakout -> HOLD", decide("n4", flat_c)["action"] == "HOLD")
H._h4_trend = orig_h4


def h1_trend(n_h4, drift):
    out = []
    price = 1.0
    t = MON
    for k in range(n_h4 * 4):
        o = price
        price = o + drift
        out.append(bar(t + k * 3600, o, max(o, price) + 0.0001, min(o, price) - 0.0001, price))
    return out


rise_h1 = h1_trend(320, 0.0002)
check("H4 trend helper: a steady rise gives +1", H._h4_trend(rise_h1) == 1, str(H._h4_trend(rise_h1)))
check("H4 trend helper: a steady fall gives -1", H._h4_trend(h1_trend(320, -0.0002)) == -1)
check("H4 trend helper: fewer than 260 completed H4 bars -> None", H._h4_trend(h1_trend(200, 0.0002)) is None)
trunc = rise_h1[:-1]
inside = [dict(x) for x in rise_h1]
inside[-1]["close"] = 0.1
check("the signal bar's own H4 bar is never used (a crash on the signal bar changes nothing)",
      H._h4_trend(inside) == H._h4_trend(rise_h1))

print("\n[N5] H4 volatility compression filtered by the daily direction")
orig_daily, orig_hypa = H._daily_trend, H.HypA.decide
H._daily_trend = lambda candles, secs: 1
H.HypA.decide = lambda self, market: {"action": "BUY", "reasoning": "x", "keyFactors": []}
check("compression break up + daily up -> BUY", decide("n5", day_bars(MON, 8), tf="4h")["action"] == "BUY")
H.HypA.decide = lambda self, market: {"action": "SELL", "reasoning": "x", "keyFactors": []}
check("compression break down + daily up -> HOLD", decide("n5", day_bars(MON, 8), tf="4h")["action"] == "HOLD")
H._daily_trend = lambda candles, secs: -1
check("compression break down + daily down -> SELL", decide("n5", day_bars(MON, 8), tf="4h")["action"] == "SELL")
H._daily_trend = lambda candles, secs: None
check("daily unknown -> HOLD", decide("n5", day_bars(MON, 8), tf="4h")["action"] == "HOLD")
H._daily_trend, H.HypA.decide = orig_daily, orig_hypa
check("N5 is H4 only: an H1 frame fails closed", decide("n5", day_bars(MON, 9), tf="1h")["action"] == "HOLD")

print("\n[generation] no lookahead, errors counted, one signal per session per day")
rng = random.Random(5)
price = 1.10
series = []
for k in range(1400):
    t = MON + k * 3600
    if dt.datetime.fromtimestamp(t, dt.timezone.utc).weekday() >= 5:
        continue
    o = price
    price = o + rng.uniform(-0.0012, 0.0012)
    series.append(bar(t, o, max(o, price) + rng.uniform(0, 0.0006), min(o, price) - rng.uniform(0, 0.0006), price))
full, errs_full = H.generate(series, "EURUSD", "H1", modes=["n1", "n3", "n4"])
cut = 900
part, _ = H.generate(series[:cut], "EURUSD", "H1", modes=["n1", "n3", "n4"])
same = all([s for s in full[m] if s[0] < cut - 1] == [s for s in part[m] if s[0] < cut - 1] for m in ("n1", "n3", "n4"))
check("generator on truncated data reproduces every earlier signal (nothing reads the future)", same)
check("generator reports error counts (zero on clean data)", errs_full["indicator_errors"] == 0 and not errs_full["strategy_errors"])
n1_days = {}
for i, d, a in full["n1"]:
    key = (series[i]["time"] // 86400, 7 <= dt.datetime.fromtimestamp(series[i]["time"], dt.timezone.utc).hour <= 10)
    n1_days[key] = n1_days.get(key, 0) + 1
check("N1: at most one London signal and one NY signal per UTC day", all(v <= 1 for v in n1_days.values()))
check("N1 signals only on bars opening 08..10 or 14..16 UTC",
      all(dt.datetime.fromtimestamp(series[i]["time"], dt.timezone.utc).hour in (8, 9, 10, 14, 15, 16) for i, d, a in full["n1"]))
orig = H.N1.decide


def boom(self, market):
    raise RuntimeError("deliberate failure")


H.N1.decide = boom
_, errs = H.generate(series[:300], "EURUSD", "H1", modes=["n1"])
H.N1.decide = orig
check("a failing strategy is counted, never swallowed", errs["strategy_errors"].get("n1", 0) > 0, str(errs))

print("\n[cache] the signal cache key covers the new source file")
paths = [os.path.basename(p) for p in cachekey.source_files()]
check("cachekey.source_files includes research/hypotheses_v3.py", "hypotheses_v3.py" in paths, str(paths))

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL V3-HYPOTHESIS CHECKS PASSED.")
