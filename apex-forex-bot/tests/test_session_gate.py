"""The session gate of session_breakout / opening_range reads the MARKET session.

WHAT WAS WRONG

`SessionBreakoutStrategy.decide` asked `market.strat["session"]` whether a
liquid session was open. `strategies.analyze()` puts the RISK STATE there
(consecutive losses, daily trades, daily PnL, peak balance) - a non-empty dict
that never contains the word "closed". The gate was therefore open at every
hour of every day, and the "break only in liquid sessions" rule the strategy is
described by was never applied. `opening_range` inherits `decide`, so it had
the same gate.

WHAT IS ASSERTED

  * the session comes from the last candle's UTC open time, through the one
    existing hour -> sessions mapping (`apex.market.session(hour)`)
  * no liquid session (neither London nor New York) -> HOLD, with the reason
  * London only, New York only, and the overlap are allowed
  * a missing or garbage timestamp fails CLOSED -> HOLD, never "open"
  * `strat["session"]` - the risk-state dict, empty, absent, or even a string
    that says "closed" - has NO influence on the decision
  * the decision is a function of the candles: it does not read the clock

Run: python tests/test_session_gate.py
"""
import datetime as dt
import os
import random
import sys

if hasattr(sys.stdout, "reconfigure"):          # a console that cannot print a character must not fail the run
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")

from apex import market as _market  # noqa: E402
from apex import strategy_api  # noqa: E402
from apex import strategy_extra as _extra  # noqa: E402

strategy_api.load_builtins()

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  [ok]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        failures.append(name)


MIDNIGHT = dt.datetime(2026, 11, 24, tzinfo=dt.timezone.utc).timestamp()


def make(kind="range_then_break", n=240, seed=11, last_hour=None):
    """Same noisy shapes as test_new_strategies. With `last_hour` the series is
    re-timed so the LAST candle opens at that UTC hour (15-minute bars)."""
    import math
    random.seed(seed)
    out, px = [], 1.1000
    for i in range(n):
        if kind == "range_then_break":
            px = (1.1000 + 0.0006 * math.sin(i / 5) + random.uniform(-0.0001, 0.0001)
                  if i < n - 4 else px + 0.0016)
        elif kind == "range_then_drop":
            px = (1.1000 + 0.0006 * math.sin(i / 5) + random.uniform(-0.0001, 0.0001)
                  if i < n - 4 else px - 0.0016)
        o = px - 0.00008
        out.append({"time": 1786600000 + i * 900, "open": o,
                    "high": max(o, px) + abs(random.uniform(0, 0.0005)),
                    "low": min(o, px) - abs(random.uniform(0, 0.0005)),
                    "close": px, "volume": 900 + (i * 37) % 400})
    if last_hour is not None:
        last = MIDNIGHT + last_hour * 3600
        for k, c in enumerate(out):
            c["time"] = int(last - (n - 1 - k) * 900)
    return out


def decide(sid, candles, strat=None, tf="15m"):
    mk = strategy_api.Market(candles, symbol="EURUSD", timeframe=tf, strat=strat)
    v = strategy_api.get(sid).signal(mk)
    return v.get("action"), v.get("reasoning", ""), v.get("keyFactors", [])


IDS = ("session_breakout", "opening_range")

# A series that DOES break out when the session allows it, found over a small grid.
base = None
for kind in ("range_then_break", "range_then_drop"):
    for seed in (2, 3, 5, 11, 13):
        a, _, _ = decide("session_breakout", make(kind, seed=seed, last_hour=14))
        if a in ("BUY", "SELL"):
            base = (kind, seed, a)
            break
    if base:
        break
check("fixture: a breakout series exists inside a liquid session", base is not None)
kind, seed, want = base if base else ("range_then_break", 11, "BUY")


def at(hour, sid="session_breakout", strat=None):
    return decide(sid, make(kind, seed=seed, last_hour=hour), strat)


print("\n-- the gate follows apex.market.session(hour), the one definition --")
# No second table of hours here. Every hour is classified by what the mapping
# itself returns in its "active" list, and the strategy must agree with it.
LIQUID = ("London", "New York")


def mapping_open(hour):
    active = _market.session(hour=hour)["active"]
    return any(name in active for name in LIQUID), active


by_kind = {"none": [], "London only": [], "New York only": [], "overlap": []}
for h in range(24):
    ok, active = mapping_open(h)
    lon, ny = "London" in active, "New York" in active
    by_kind["overlap" if lon and ny else "London only" if lon else
            "New York only" if ny else "none"].append(h)
for kind_name, hours in by_kind.items():
    check(f"the mapping has at least one '{kind_name}' hour to test", bool(hours), str(by_kind))

for h in range(24):
    ok, active = mapping_open(h)
    a, why, kf = at(h)
    if ok:
        check(f"{h:02d}:00 UTC {active} -> allowed (mapping says liquid)", a == want,
              f"{a} {why[:80]}")
    else:
        check(f"{h:02d}:00 UTC {active} -> HOLD, reason names the session",
              a == "HOLD" and "session" in why.lower()
              and any("session" in str(f).lower() for f in kf), f"{a} {why[:80]} {kf}")

print("\n-- opening_range has the same gate --")
_hours = [by_kind["none"][0], by_kind["none"][-1],
          by_kind["London only"][0], by_kind["New York only"][-1], by_kind["overlap"][0]]
for h in _hours:
    open_ = mapping_open(h)[0]
    a, why, _ = at(h, "opening_range")
    if open_:
        check(f"opening_range {h:02d}:00 UTC is not blocked by the session gate",
              "no liquid session" not in why.lower(), f"{a} {why[:80]}")
    else:
        check(f"opening_range {h:02d}:00 UTC -> HOLD (session)",
              a == "HOLD" and "session" in why.lower(), f"{a} {why[:80]}")

print("\n-- a missing or garbage timestamp fails CLOSED --")
good = make(kind, seed=seed, last_hour=14)
for label, mutate in (
        ("no time key", lambda c: c.pop("time", None)),
        ("time is None", lambda c: c.__setitem__("time", None)),
        ("time is a word", lambda c: c.__setitem__("time", "noon")),
        ("time is NaN", lambda c: c.__setitem__("time", float("nan"))),
        ("time is negative", lambda c: c.__setitem__("time", -5)),
        ("time is a bool", lambda c: c.__setitem__("time", True)),
        ("time is absurdly large", lambda c: c.__setitem__("time", 1e30)),
        ("time is a list", lambda c: c.__setitem__("time", [14]))):
    cs = [dict(c) for c in good]
    mutate(cs[-1])
    for sid in IDS:
        a, why, _ = decide(sid, cs)
        check(f"{sid}: {label} -> HOLD",
              a == "HOLD" and "session" in why.lower(), f"{a} {why[:80]}")

print("\n-- the decision is IDENTICAL whatever strat['session'] holds --")
risk_a = {"consecutiveLosses": 0, "dailyTrades": 0, "dailyPnL": 0.0, "peakBalance": 1000}
risk_b = {"consecutiveLosses": 9, "dailyTrades": 40, "dailyPnL": -250.0, "peakBalance": None}
variants = {"key absent": None, "empty dict": {"session": {}},
            "risk state A": {"session": risk_a}, "risk state B": {"session": risk_b},
            "dict with 'closed' text": {"session": {"label": "Market closed", "active": []}},
            "string 'Market closed'": {"session": "Market closed"},
            "string 'London'": {"session": "London"}, "None": {"session": None}}
_open_h = by_kind["overlap"][0]
_shut_h = by_kind["none"][0]
for sid in IDS:
    for h in (_open_h, _shut_h):
        outs = {name: at(h, sid, strat=st) for name, st in variants.items()}
        check(f"{sid} {h:02d}:00 UTC: action, reasoning and factors are identical "
              f"across {len(variants)} strat['session'] variants",
              len({repr(v) for v in outs.values()}) == 1,
              str({k: v[0] for k, v in outs.items()}))
    check(f"{sid}: open hour and shut hour still differ (the gate is live)",
          at(_open_h, sid)[0] != "HOLD" or at(_open_h, sid)[1] != at(_shut_h, sid)[1])

print("\n-- analyze() reports the market session, not the risk state --")
mk = strategy_api.Market(make(kind, seed=seed, last_hour=14), symbol="EURUSD",
                         timeframe="15m", strat={"session": risk_b})
ana = strategy_api.get("session_breakout").analyze(mk)
check("analyze()['session'] is not the risk-state dict",
      ana.get("session") != risk_b and "consecutiveLosses" not in str(ana.get("session")),
      str(ana.get("session")))

print("\n-- the decision does not read the clock --")


class _NoNow(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        raise AssertionError("the session gate read the wall clock")


_saved = {}
for mod in (_market, _extra):
    if hasattr(mod, "datetime"):
        _saved[mod] = mod.datetime
        mod.datetime = _NoNow
try:
    _hs = (by_kind["none"][0], by_kind["overlap"][0], by_kind["New York only"][-1],
           by_kind["none"][-1])
    outs = [at(h)[0] for h in _hs]
    check("no wall-clock read while deciding at four different bar hours", True)
    check("and the four bar hours decide as the mapping says",
          outs == [want if mapping_open(h)[0] else "HOLD" for h in _hs], str(outs))
except AssertionError as e:
    check("no wall-clock read while deciding", False, str(e))
finally:
    for mod, orig in _saved.items():
        mod.datetime = orig

check("the helper is deterministic for one candle series",
      _extra.market_session(make(kind, seed=seed, last_hour=13))
      == _extra.market_session(make(kind, seed=seed, last_hour=13)))

print("\n-- decision moment = bar open + one bar (the strategy reads the CLOSE) --")
for tf, secs in (("5m", 300), ("15m", 900), ("1h", 3600), ("4h", 14400), ("1d", 86400),
                 ("H1", 3600), ("H4", 14400), ("M15", 900), ("D1", 86400), (" 1H ", 3600)):
    check(f"timeframe_seconds({tf!r}) == {secs}", _extra.timeframe_seconds(tf) == secs)
for bad in (None, "", "0m", "1w", "h", "abc", "1.5h", "-1h", 5, True, ["1h"], "H", "m5x"):
    check(f"timeframe_seconds({bad!r}) is None (no silent default)", _extra.timeframe_seconds(bad) is None)

H1_BAR = 20      # an H1 bar that OPENS at 20:00 UTC is decided at 21:00
shut = [h for h in range(24) if not mapping_open(h)[0]]
for h in range(24):
    want_open = mapping_open((h + 1) % 24)[0]
    a, why, _ = decide("session_breakout", make(kind, seed=seed, last_hour=h), tf="1h")
    check(f"H1 bar opening {h:02d}:00 is decided at {(h + 1) % 24:02d}:00 -> "
          f"{'allowed' if want_open else 'HOLD'}", (a == want) if want_open else (a == "HOLD" and "session" in why.lower()),
          f"{a} {why[:70]}")
    a4, why4, _ = decide("session_breakout", make(kind, seed=seed, last_hour=h), tf="4h")
    want4 = mapping_open((h + 4) % 24)[0]
    check(f"H4 bar opening {h:02d}:00 is decided at {(h + 4) % 24:02d}:00 -> "
          f"{'allowed' if want4 else 'HOLD'}", (a4 == want) if want4 else (a4 == "HOLD" and "session" in why4.lower()),
          f"{a4} {why4[:70]}")
if not mapping_open((H1_BAR + 1) % 24)[0] and mapping_open(H1_BAR)[0]:
    a_h1 = decide("session_breakout", make(kind, seed=seed, last_hour=H1_BAR), tf="1h")[0]
    a_m15 = decide("session_breakout", make(kind, seed=seed, last_hour=H1_BAR), tf="15m")[0]
    check("the 20:00 H1 bar: HOLD on 1h, allowed on 15m (same bar, different decision moment)",
          a_h1 == "HOLD" and a_m15 == want, f"{a_h1} {a_m15}")
for spelling in ("1h", "H1", "h1"):
    check(f"timeframe {spelling!r} gives the same decision as '1h'",
          decide("session_breakout", make(kind, seed=seed, last_hour=20), tf=spelling)
          == decide("session_breakout", make(kind, seed=seed, last_hour=20), tf="1h"))
ms = _extra.market_session(make(kind, seed=seed, last_hour=20), "1h")
check("market_session reports the decision hour, the bar-open hour and the basis",
      ms["hour"] == 21 and ms["bar_open_hour"] == 20 and ms["basis"] == "bar_close" and ms["fallback"] is False, str(ms))
for sid in IDS:
    a, why, _ = decide(sid, make(kind, seed=seed, last_hour=20), tf="1h")
    check(f"{sid}: the 20:00 H1 bar is decided in the closed hour", a == "HOLD" and "session" in why.lower(), f"{a} {why[:70]}")

print("\n-- unknown timeframe: fall back to the bar-open hour and SAY SO --")
for tf in (None, "", "banana", 0):
    for h in (14, 3):
        ms = _extra.market_session(make(kind, seed=seed, last_hour=h), tf)
        check(f"timeframe {tf!r} at bar-open {h:02d}:00: hour is the bar-open hour, flagged",
              ms["hour"] == h and ms["fallback"] is True and ms["basis"] == "bar_open_fallback", str(ms))
    a, why, kf = decide("session_breakout", make(kind, seed=seed, last_hour=3), tf=tf)
    check(f"timeframe {tf!r}: HOLD reason says the bar-open hour was used",
          a == "HOLD" and "timeframe is unknown" in why and any("timeframe unknown" in str(f) for f in kf), f"{a} {why[:90]} {kf}")
    a, why, kf = decide("session_breakout", make(kind, seed=seed, last_hour=14), tf=tf)
    check(f"timeframe {tf!r}: an allowed breakout still decides, and the factors carry the flag",
          a == want and any("timeframe unknown" in str(f) for f in kf), f"{a} {kf}")
a, why, kf = decide("session_breakout", make(kind, seed=seed, last_hour=14), tf="1h")
check("a known timeframe carries no fallback flag", a == want and not any("timeframe unknown" in str(f) for f in kf), str(kf))
# a missing/garbage TIMESTAMP still fails closed whatever the timeframe is
cs = [dict(c) for c in make(kind, seed=seed, last_hour=14)]
cs[-1]["time"] = None
check("unreadable timestamp + known timeframe -> still HOLD (fail closed)",
      decide("session_breakout", cs, tf="1h")[0] == "HOLD" and _extra.market_session(cs, "1h") is None)

print("\n" + "=" * 50)
if failures:
    print(f"FAILED: {len(failures)} check(s) failed: {', '.join(failures)}")
    sys.exit(1)
print("ALL SESSION-GATE CHECKS PASSED.")
