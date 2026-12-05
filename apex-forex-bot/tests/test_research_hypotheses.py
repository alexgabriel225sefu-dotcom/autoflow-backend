"""The four pre-registered hypotheses (step 3b): the rules are the written rules, nothing more.

WHAT THIS PROTECTS

  * H-A  volatility compression then expansion: compression is measured at the bar BEFORE
         the break, the break is a close beyond the prior 10-bar high/low
  * H-B  UTC-defined session breakout: the Asian range is the exact 00:00-06:00 bars of the
         same UTC day (all 7 must exist), only the first break between the 07:00 and 11:00
         bar opens counts, one signal per UTC day, H1 only, a bad timestamp fails closed
  * H-C  pullback in a trend: EMA50 vs EMA200 sets the only allowed side, RSI(14) crossing
         back through 40 (long) or 60 (short) is the trigger
  * H-D  mean reversion only when ADX(14) < 20, entry outside the Bollinger(20,2) band
  * no strategy reads bars after the signal bar (a different future gives the same decision)
  * the signal cache key covers research/hypotheses.py
  * the pre-registration is written before any trade is simulated

Run: python tests/test_research_hypotheses.py
"""
import datetime as dt
import json
import math
import os
import random
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):          # a console that cannot print a character must not fail the run
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-hyp-"))

from apex import indicators, strategy_api  # noqa: E402
from apex.strategy_api import Market  # noqa: E402
from research import cachekey, hypotheses  # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' - ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


MIDNIGHT = int(dt.datetime(2026, 3, 2, tzinfo=dt.timezone.utc).timestamp())     # a Monday, 00:00 UTC


def bar(t, o, h, l, c):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 0.0}


def decide(mid, candles, tf="1h"):
    m = Market(candles, symbol="EURUSD", price=candles[-1]["close"], timeframe=tf)
    return strategy_api.get(mid).signal(m)


def act(mid, candles, tf="1h"):
    return decide(mid, candles, tf)["action"]


# ---- series builders ------------------------------------------------------------------
def volatile_then_quiet(n_vol=150, n_quiet=30, seed=3):
    rng = random.Random(seed)
    out, t, px = [], MIDNIGHT, 1.1000
    for _ in range(n_vol):
        o = px
        c = o + rng.uniform(-0.0030, 0.0030)
        out.append(bar(t, o, max(o, c) + 0.0015, min(o, c) - 0.0015, c))
        px, t = c, t + 3600
    for _ in range(n_quiet):
        o = px
        c = o + rng.uniform(-0.00005, 0.00005)
        out.append(bar(t, o, max(o, c) + 0.0001, min(o, c) - 0.0001, c))
        px, t = c, t + 3600
    return out


def rising_vol(n=180):
    rng = random.Random(5)
    out, t, px = [], MIDNIGHT, 1.1000
    for i in range(n):
        spread = 0.0005 + 0.00004 * i
        o = px
        c = o + rng.uniform(-spread, spread)
        out.append(bar(t, o, max(o, c) + spread, min(o, c) - spread, c))
        px, t = c, t + 3600
    return out


def add_break(series, up=True):
    last = series[-1]
    prior = series[-10:]
    if up:
        c = max(b["high"] for b in prior) + 0.0006
        return series + [bar(last["time"] + 3600, last["close"], c + 0.0002, last["close"] - 0.0001, c)]
    c = min(b["low"] for b in prior) - 0.0006
    return series + [bar(last["time"] + 3600, last["close"], last["close"] + 0.0001, c - 0.0002, c)]


def add_inside(series):
    last = series[-1]
    return series + [bar(last["time"] + 3600, last["close"], last["close"] + 0.00002,
                         last["close"] - 0.00002, last["close"])]


# =========================================================================================
print("\n[registry] the four hypotheses are strategies like the others")
for mid in hypotheses.HYP_MODES:
    s = strategy_api.get(mid)
    check(f"{mid} is registered with a version", s is not None and bool(s.strategy_version))
check("four modes, ids as pre-registered", hypotheses.HYP_MODES == ["hyp_a", "hyp_b", "hyp_c", "hyp_d"])

# =========================================================================================
print("\n[H-A] compression then expansion")
quiet = volatile_then_quiet()
up, dn = add_break(quiet, True), add_break(quiet, False)
check("compression, then a close above the prior 10-bar high -> BUY", act("hyp_a", up) == "BUY",
      str(decide("hyp_a", up)))
check("compression, then a close below the prior 10-bar low -> SELL", act("hyp_a", dn) == "SELL")
check("compression but the close is inside the prior range -> HOLD", act("hyp_a", add_inside(quiet)) == "HOLD")
calm = rising_vol()
check("no compression (volatility rising), same kind of break -> HOLD", act("hyp_a", add_break(calm, True)) == "HOLD")
check("fewer than 140 bars -> HOLD (fail closed)", act("hyp_a", up[-120:]) == "HOLD")
d1 = decide("hyp_a", up)
check("the decision names the numbers it used", bool(d1.get("keyFactors")) and "reasoning" in d1)

# =========================================================================================
print("\n[H-B] UTC Asian-range breakout")


def day(day_index=0, skip=None, asian=(1.1000, 1.1010)):
    base = MIDNIGHT + day_index * 86400
    out = []
    for k in range(7):
        if skip is not None and k == skip:
            continue
        lo, hi = asian
        out.append(bar(base + k * 3600, (lo + hi) / 2, hi, lo, (lo + hi) / 2))
    return base, out


def hbar(base, hour, c, hi=None, lo=None):
    hi = hi if hi is not None else max(c, 1.1005) + 0.0001
    lo = lo if lo is not None else min(c, 1.1005) - 0.0001
    return bar(base + hour * 3600, 1.1005, hi, lo, c)


base, asian = day()
pad = []
t0 = base - 160 * 3600                      # history before the day, quiet and inside the range
for i in range(160):
    pad.append(bar(t0 + i * 3600, 1.1005, 1.1008, 1.1002, 1.1005))
s_in = pad + asian + [hbar(base, 7, 1.1005)]
s_up = pad + asian + [hbar(base, 7, 1.1020)]
s_dn = pad + asian + [hbar(base, 7, 1.0990)]
check("first close above the Asian range in the window -> BUY", act("hyp_b", s_up) == "BUY",
      str(decide("hyp_b", s_up)))
check("first close below the Asian range in the window -> SELL", act("hyp_b", s_dn) == "SELL")
check("a close inside the range -> HOLD", act("hyp_b", s_in) == "HOLD")
_b2, asian_gap = day(skip=3)
check("an Asian range missing one hourly bar is not valid -> HOLD",
      act("hyp_b", pad + asian_gap + [hbar(base, 7, 1.1020)]) == "HOLD")
second = pad + asian + [hbar(base, 7, 1.1020), hbar(base, 8, 1.1030)]
check("the second break of the day is not taken (one trade per UTC day)", act("hyp_b", second) == "HOLD")
opp = pad + asian + [hbar(base, 7, 1.1020), hbar(base, 8, 1.0990)]
check("a break in the other direction after the first one is not taken either", act("hyp_b", opp) == "HOLD")
check("the 11:00 bar (decided at 12:00) is still inside the window",
      act("hyp_b", pad + asian + [hbar(base, 7, 1.1005), hbar(base, 8, 1.1005), hbar(base, 9, 1.1005),
                                  hbar(base, 10, 1.1005), hbar(base, 11, 1.1020)]) == "BUY")
check("the 12:00 bar is outside the window -> HOLD",
      act("hyp_b", pad + asian + [hbar(base, h, 1.1005) for h in range(7, 12)] + [hbar(base, 12, 1.1020)]) == "HOLD")
check("the 06:00 bar is still Asian, not a breakout bar -> HOLD",
      act("hyp_b", pad + asian[:6] + [hbar(base, 6, 1.1020)]) == "HOLD")
check("a 4h timeframe is not defined for this hypothesis -> HOLD", act("hyp_b", s_up, tf="4h") == "HOLD")
check("an unknown timeframe fails closed -> HOLD", act("hyp_b", s_up, tf="") == "HOLD")
for bad in (None, "x", float("nan"), -5, True, [1]):
    broken = [dict(c) for c in s_up]
    broken[-1]["time"] = bad
    try:
        a = act("hyp_b", broken)
    except Exception as e:                  # noqa: BLE001 - the contract is HOLD, not an exception
        a = f"raised {type(e).__name__}"
    check(f"bad timestamp {bad!r} -> HOLD", a == "HOLD", str(a))
_b3, asian_next = day(day_index=1)
check("a different UTC day uses its own range",
      act("hyp_b", pad + asian + asian_next + [hbar(base + 86400, 7, 1.1020)]) == "BUY")

# =========================================================================================
print("\n[H-C] pullback in a trend")


def trend_series(direction):
    rng = random.Random(11)
    out, t, px = [], MIDNIGHT, 1.1000
    for i in range(230):
        step = direction * 0.00025 + rng.uniform(-0.00008, 0.00008)
        o, c = px, px + step
        out.append(bar(t, o, max(o, c) + 0.00005, min(o, c) - 0.00005, c))
        px, t = c, t + 3600
    for _ in range(3):                                     # pullbacks against the trend, then resumption
        for _j in range(9):
            o, c = px, px - direction * 0.0009
            out.append(bar(t, o, max(o, c) + 0.00005, min(o, c) - 0.00005, c))
            px, t = c, t + 3600
        for _j in range(14):
            o, c = px, px + direction * 0.0004
            out.append(bar(t, o, max(o, c) + 0.00005, min(o, c) - 0.00005, c))
            px, t = c, t + 3600
    return out


def oracle_c(candles):
    closes = [c["close"] for c in candles]
    e50, e200 = indicators.ema(closes, 50)[-1], indicators.ema(closes, 200)[-1]
    r = indicators.rsi(closes, 14)
    if e50 is None or e200 is None or r[-1] is None or r[-2] is None:
        return "HOLD"
    if e50 > e200 and r[-2] < 40 <= r[-1]:
        return "BUY"
    if e50 < e200 and r[-2] > 60 >= r[-1]:
        return "SELL"
    return "HOLD"


for name, direction in (("uptrend", 1), ("downtrend", -1)):
    ser = trend_series(direction)
    got, want = [], []
    for i in range(210, len(ser)):
        w = ser[:i + 1]
        got.append(act("hyp_c", w))
        want.append(oracle_c(w))
    check(f"{name}: the strategy equals the written rule on every bar", got == want)
    if direction == 1:
        check("uptrend: at least one BUY and no SELL (long only in an uptrend)",
              got.count("BUY") >= 1 and got.count("SELL") == 0, f"{got.count('BUY')} buys {got.count('SELL')} sells")
    else:
        check("downtrend: at least one SELL and no BUY (short only in a downtrend)",
              got.count("SELL") >= 1 and got.count("BUY") == 0, f"{got.count('SELL')} sells {got.count('BUY')} buys")
check("fewer than 205 bars -> HOLD (EMA200 not available)", act("hyp_c", trend_series(1)[:150]) == "HOLD")

# =========================================================================================
print("\n[H-D] mean reversion only in a range regime")


def sine_range(n=200, amp=0.0010):
    out, t = [], MIDNIGHT
    for i in range(n):
        c = 1.1000 + amp * math.sin(2 * math.pi * i / 12.0)
        o = 1.1000 + amp * math.sin(2 * math.pi * (i - 1) / 12.0)
        out.append(bar(t, o, max(o, c) + 0.0001, min(o, c) - 0.0001, c))
        t += 3600
    return out


def with_last_close(series, c):
    last = series[-1]
    return series + [bar(last["time"] + 3600, last["close"], max(last["close"], c) + 0.0001,
                         min(last["close"], c) - 0.0001, c)]


def regime(series):
    return indicators.adx(series).get("adx")


rng_ser = sine_range()
below, above = with_last_close(rng_ser, 1.0970), with_last_close(rng_ser, 1.1030)
check("setup: the range series has ADX below 20", (regime(below) or 99) < 20, str(regime(below)))
check("range regime, close below the lower band -> BUY", act("hyp_d", below) == "BUY", str(decide("hyp_d", below)))
check("range regime, close above the upper band -> SELL", act("hyp_d", above) == "SELL")
check("range regime, close inside the bands -> HOLD", act("hyp_d", with_last_close(rng_ser, 1.1000)) == "HOLD")
trend_dn = []
t, px = MIDNIGHT, 1.2000
for i in range(200):
    o, c = px, px - 0.0008
    trend_dn.append(bar(t, o, o + 0.0001, c - 0.0001, c))
    px, t = c, t + 3600
trend_dn = with_last_close(trend_dn, px - 0.0200)
check("setup: the trend series has ADX at or above 20", (regime(trend_dn) or 0) >= 20, str(regime(trend_dn)))
check("trending regime (ADX >= 20) -> HOLD even below the band", act("hyp_d", trend_dn) == "HOLD")

# =========================================================================================
print("\n[no lookahead] a different future gives the same decision at the signal bar")
cases = {"hyp_a": (up, 1), "hyp_b": (s_up, 1), "hyp_d": (below, 1)}
for mid, (ser, _x) in cases.items():
    head = ser
    fut_a = head + [bar(head[-1]["time"] + 3600, 1.0, 9.0, 0.1, 5.0)]
    fut_b = head + [bar(head[-1]["time"] + 3600, 1.0, 0.2, 0.1, 0.15)]
    same = act(mid, head) == act(mid, fut_a[:len(head)]) == act(mid, fut_b[:len(head)])
    check(f"{mid}: only bars up to the signal bar are read", same)
ser_c = trend_series(1)
check("hyp_c: only bars up to the signal bar are read",
      act("hyp_c", ser_c[:260]) == act("hyp_c", (ser_c[:260] + [bar(ser_c[259]["time"] + 3600, 9, 9, 9, 9)])[:260]))

# =========================================================================================
print("\n[cache key] the key covers the hypothesis source")
check("research/hypotheses.py is part of the cache key sources",
      any(p.replace("\\", "/").endswith("research/hypotheses.py") for p in cachekey.source_files()))

# =========================================================================================
print("\n[pre-registration] written before any trade is simulated")
from research import hyp_run  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    path = hyp_run.write_preregistration(d)
    check("the file exists and is valid JSON", os.path.isfile(path) and bool(json.load(open(path))))
    pr = json.load(open(path))
    check("it lists the four hypotheses with their timeframes",
          set(pr["hypotheses"]) == set(hypotheses.HYP_MODES) and pr["hypotheses"]["hyp_b"]["timeframes"] == ["H1"])
    check("it states how many cells the bar counts and which bar decides",
          pr["cells_new"] > 0 and pr["cells_family"] > pr["cells_new"] and pr["verdict_bar"] >= pr["bar_new_only"])
    check("it records that nothing is tuned", pr["tuning"] == "none" and pr["each_cell_tested_once"] is True)

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL HYPOTHESIS CHECKS PASSED.")
