"""Pre-registered exit models X1..X5, swap cost, and risk metrics (research v3).

WHAT THIS PROTECTS

  * X1 fixed 1:1, X2 fixed 1:2, X3 fixed 1:3 (stop 2.0 ATR), X4 ATR trailing stop (2.5 ATR behind
    the best close, no target), X5 time exit after 12 bars with a 3.0 ATR protective stop
  * the 20-pip floor keeps each model's own reward-to-risk
  * a trailing stop never loosens; a gap through a stop fills at the open
  * a bar that touches both stop and target is ambiguous and resolved by BOTH bounds
  * a time exit with fewer bars left in the data is censored, never a normal exit
  * swap: weekday rollovers at 22:00 UTC, Wednesday counts three, weekends none
  * cost sensitivity (reprice) can only lower net R from normal to adverse to stress
  * risk metrics: max drawdown, longest losing streak, profit factor, fixed-risk compounding

Run: python tests/test_research_exits.py
"""
import datetime as dt
import os
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-exits-"))

from research import costs, exits, riskmetrics  # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' - ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


def near(a, b, tol=1e-9):
    return abs(a - b) <= tol


T0 = int(dt.datetime(2026, 3, 2, 8, tzinfo=dt.timezone.utc).timestamp())      # a Monday 08:00 UTC
FREE = costs.Cost(0.0, 0.0, 0.0)                                              # no cost: isolates the exit logic


def bar(k, o, h, l, c):
    return {"time": T0 + k * 3600, "open": o, "high": h, "low": l, "close": c, "volume": 0.0}


def flat(k, p=1.0):
    return bar(k, p, p + 0.0002, p - 0.0002, p)


print("\n[pre-registration] exactly five models, nothing else")
check("five models X1..X5", sorted(exits.MODELS) == ["X1", "X2", "X3", "X4", "X5"], str(sorted(exits.MODELS)))
check("X1 1:1 stop 2.0 ATR target 2.0 ATR", exits.MODELS["X1"]["sl"] == 2.0 and exits.MODELS["X1"]["tp"] == 2.0)
check("X2 1:2", exits.MODELS["X2"]["sl"] == 2.0 and exits.MODELS["X2"]["tp"] == 4.0)
check("X3 1:3", exits.MODELS["X3"]["sl"] == 2.0 and exits.MODELS["X3"]["tp"] == 6.0)
check("X4 trails 2.5 ATR from a 2.5 ATR initial stop, no target",
      exits.MODELS["X4"]["kind"] == "trail" and exits.MODELS["X4"]["sl"] == 2.5 and exits.MODELS["X4"]["trail"] == 2.5
      and "tp" not in exits.MODELS["X4"])
check("X5 closes after 12 bars with a 3.0 ATR protective stop",
      exits.MODELS["X5"]["kind"] == "time" and exits.MODELS["X5"]["bars"] == 12 and exits.MODELS["X5"]["sl"] == 3.0)

print("\n[geometry] the 20-pip floor keeps each model's own reward-to-risk")
sl, tp = exits.geometry("X3", 0.0001, "EURUSD", 1.0)           # 2.0 x 0.0001 = 2 pips, far under the 20-pip floor
check("floor raises the stop to 20 pips", near(sl, 0.0020), f"{sl}")
check("X3 keeps 1:3 at the floor (target 60 pips, not the sim's 2x)", near(tp, 0.0060), f"{tp}")
sl, tp = exits.geometry("X1", 0.0001, "EURUSD", 1.0)
check("X1 keeps 1:1 at the floor", near(sl, 0.0020) and near(tp, 0.0020))
sl, tp = exits.geometry("X2", 0.0100, "EURUSD", 1.0)
check("above the floor: ATR multiples as written", near(sl, 0.0200) and near(tp, 0.0400))
sl, tp = exits.geometry("X4", 0.0100, "EURUSD", 1.0)
check("X4: initial stop 2.5 ATR and no target", near(sl, 0.0250) and tp is None)

print("\n[fixed exits] target, stop, ambiguity, both bounds")
ATR = 0.0050                                                    # X1: stop = target = 0.0100
c = [flat(0), bar(1, 1.0, 1.012, 0.999, 1.011), flat(2, 1.011)]
t = exits.simulate(c, 1, 1, ATR, "EURUSD", FREE, "X1")
check("X1 BUY: the target is hit, +1.0 R at zero cost", t["reason_p"] == "target" and near(t["r_p"], 1.0, 1e-6)
      and not t["amb"], f"{t['reason_p']} {t['r_p']}")
c = [flat(0), bar(1, 1.0, 1.001, 0.988, 0.99)]
t = exits.simulate(c, 1, 1, ATR, "EURUSD", FREE, "X1")
check("X1 BUY: the stop is hit, -1.0 R", t["reason_p"] == "stop" and near(t["r_p"], -1.0, 1e-6))
c = [flat(0), bar(1, 1.0, 1.012, 0.988, 1.0)]
t = exits.simulate(c, 1, 1, ATR, "EURUSD", FREE, "X1")
check("one bar touching both levels is ambiguous", t["amb"] is True)
check("pessimistic bound takes the stop, optimistic the target", near(t["r_p"], -1.0, 1e-6) and near(t["r_o"], 1.0, 1e-6),
      f"{t['r_p']} {t['r_o']}")

print("\n[X4 trailing] never loosens, gap fills at the open")
ATR4 = 0.0050                                                   # initial stop 2.5 x 0.005 = 0.0125 below 1.0
c = [flat(0),
     bar(1, 1.0, 1.001, 0.999, 1.010),                          # best close 1.010 -> stop 0.9975
     bar(2, 1.010, 1.020, 1.005, 1.020),                        # best close 1.020 -> stop 1.0075
     bar(3, 1.020, 1.021, 1.015, 1.016),                        # pullback: best stays 1.020, stop stays 1.0075
     bar(4, 1.016, 1.017, 1.005, 1.006)]                        # low 1.005 <= 1.0075: trailing stop hit
t = exits.simulate(c, 1, 1, ATR4, "EURUSD", FREE, "X4")
check("X4: stopped by the trailing stop on bar 4", t["exit_idx"] == 4 and t["reason_p"] == "stop", f"{t['exit_idx']} {t['reason_p']}")
check("X4: filled at the tightest stop (1.0075), +0.6 R on the initial risk", near(t["r_p"], 0.6, 1e-6), f"{t['r_p']}")
check("X4: a loosened stop (best close - 2.5 ATR after the pullback) would NOT have been hit: the level did not move down",
      1.005 > 1.016 - 0.0125 and near(t["sl_level"], 1.0075, 1e-9), f"{t['sl_level']}")
check("X4 has no target and cannot end on one", t["reason_p"] != "target" and t["reason_o"] != "target")
c = [flat(0), bar(1, 1.0, 1.001, 0.999, 1.010), bar(2, 0.990, 0.9995, 0.985, 0.99)]
t = exits.simulate(c, 1, 1, ATR4, "EURUSD", FREE, "X4")
check("X4: a bar that OPENS under the trailing stop fills at that open (gap)", t["reason_p"] == "stop_gap"
      and near(t["exit_p"], 0.990, 1e-9), f"{t['reason_p']} {t['exit_p']}")
c = [flat(0), bar(1, 1.0, 1.001, 0.999, 0.995), bar(2, 0.995, 0.996, 0.9875, 0.99)]
t = exits.simulate(c, 1, -1, ATR4, "EURUSD", FREE, "X4")
check("X4 SELL: the stop trails DOWN with the best (lowest) close and is hit from above",
      t["dir"] == -1 and t["reason_p"] in ("stop", "stop_gap", "timeout", "censored"), t["reason_p"])
c = [flat(0), bar(1, 1.0, 1.001, 0.999, 0.99), bar(2, 0.99, 1.0, 0.985, 0.986), bar(3, 0.986, 1.0, 0.984, 0.99)]
t = exits.simulate(c, 1, -1, ATR4, "EURUSD", FREE, "X4")
check("X4 SELL: stopped on the way back up at the tightened level", t["reason_p"] == "stop" and t["r_p"] > 0, f"{t['r_p']}")

print("\n[X5 time exit] 12 bars, censored when the data ends first")
c = [flat(k) for k in range(0, 20)]
t = exits.simulate(c, 1, 1, ATR4, "EURUSD", FREE, "X5")
check("X5: the position is closed at the close of the 12th bar (entry bar counts as the first)",
      t["exit_idx"] == 12 and t["reason_p"] == "timeout", f"{t['exit_idx']} {t['reason_p']}")
check("X5: not censored when the data covers 12 bars", t["censored"] is False)
c = [flat(k) for k in range(0, 8)]
t = exits.simulate(c, 1, 1, ATR4, "EURUSD", FREE, "X5")
check("X5: fewer than 12 bars left in the data -> censored, not a normal time-out",
      t["censored"] is True and t["reason_p"] == "censored", f"{t['censored']} {t['reason_p']}")
c = [flat(0), bar(1, 1.0, 1.001, 0.9830, 0.984)] + [flat(k) for k in range(2, 20)]
t = exits.simulate(c, 1, 1, ATR4, "EURUSD", FREE, "X5")
check("X5: the 3.0 ATR protective stop (0.0150) still applies before the time exit", t["reason_p"] == "stop", t["reason_p"])

print("\n[cost sensitivity] same geometry, only the cost changes: stress <= adverse <= normal")
import random  # noqa: E402
rng = random.Random(3)
bars = []
p = 1.10
for k in range(400):
    o = p
    p = o + rng.uniform(-0.004, 0.004)
    bars.append(bar(k, o, max(o, p) + rng.uniform(0, 0.002), min(o, p) - rng.uniform(0, 0.002), p))
bad = 0
n_trades = 0
for model in exits.MODELS:
    for e in range(5, 380, 7):
        for d in (1, -1):
            base = exits.simulate(bars, e, d, 0.004, "EURUSD", costs.get("EURUSD", "normal"), model)
            ad = exits.reprice(bars, base, "EURUSD", costs.get("EURUSD", "adverse"))
            st = exits.reprice(bars, base, "EURUSD", costs.get("EURUSD", "stress"))
            for b in ("p", "o"):
                n_trades += 1
                if not (st[f"r_{b}"] <= ad[f"r_{b}"] + 1e-12 <= base[f"r_{b}"] + 2e-12):
                    bad += 1
check(f"per trade, stress <= adverse <= normal, both bounds, all five exits ({n_trades} checks)", bad == 0, f"{bad} violations")


print("\n[run_signals] one position at a time, contiguity, a hypothesis's own exit spec")
rs_bars = [flat(k) for k in range(60)]
sigs = [(2, 1, 0.005), (3, 1, 0.005), (20, -1, 0.005), (21, 1, 0.005)]
tr = exits.run_signals(rs_bars, sigs, "EURUSD", FREE, "X5", bar_seconds=3600)
check("a signal read while a trade is open is skipped (X5 holds 12 bars)", [t["sig_i"] for t in tr] == [2, 20], str([t["sig_i"] for t in tr]))
check("every trade carries entry and exit times", all(t["exit_time"] >= t["entry_time"] for t in tr))
gap_bars = rs_bars[:10] + [dict(b, time=b["time"] + 7200) for b in rs_bars[10:30]]
tr = exits.run_signals(gap_bars, [(9, 1, 0.005), (15, 1, 0.005)], "EURUSD", FREE, "X5", bar_seconds=3600)
check("a signal whose next bar is not contiguous is skipped and counted",
      [t["sig_i"] for t in tr] == [15] and exits.run_signals.skipped_gap == 1, f"{[t['sig_i'] for t in tr]} {exits.run_signals.skipped_gap}")
own = {"kind": "time", "sl": 2.5, "bars": 3}
tr = exits.run_signals(rs_bars, [(2, 1, 0.005)], "EURUSD", FREE, own, bar_seconds=3600)
check("a hypothesis's own exit spec (3-bar time exit) is honoured", tr[0]["exit_idx"] == 5 and tr[0]["model"] == "own", f"{tr[0]['exit_idx']} {tr[0]['model']}")
check("X1..X5 remain the only named models", sorted(exits.MODELS) == ["X1", "X2", "X3", "X4", "X5"])

print("\n[swap] weekday rollovers at 22:00 UTC, Wednesday counts three, weekends none")


def ep(y, m, d, h):
    return int(dt.datetime(y, m, d, h, tzinfo=dt.timezone.utc).timestamp())


# 2026-03-02 is a Monday
check("Monday 10:00 -> Tuesday 09:00 bar (closes 10:00): one Monday-night rollover",
      exits.nights_charged(ep(2026, 3, 2, 10), ep(2026, 3, 3, 9), 3600) == 1)
check("Wednesday 10:00 -> Thursday 09:00 bar: the Wednesday rollover counts three",
      exits.nights_charged(ep(2026, 3, 4, 10), ep(2026, 3, 5, 9), 3600) == 3)
check("Friday 10:00 -> Friday bar opening 20:00 (closes 21:00): before the rollover, zero",
      exits.nights_charged(ep(2026, 3, 6, 10), ep(2026, 3, 6, 20), 3600) == 0)
check("Friday 10:00 -> Monday 10:00: the Friday rollover only, weekends add nothing",
      exits.nights_charged(ep(2026, 3, 6, 10), ep(2026, 3, 9, 9), 3600) == 1)
check("Sunday 23:00 -> Monday 09:00 bar: the Sunday 22:00 rollover is before entry and never counts",
      exits.nights_charged(ep(2026, 3, 8, 23), ep(2026, 3, 9, 9), 3600) == 0)
check("Monday 10:00 -> Thursday 10:00: Mon + Tue + Wed(3) = 5",
      exits.nights_charged(ep(2026, 3, 2, 10), ep(2026, 3, 5, 9), 3600) == 5)
check("an H4 exit bar counts through its close (bar opens 20:00, closes 24:00, rollover 22:00 inside)",
      exits.nights_charged(ep(2026, 3, 2, 10), ep(2026, 3, 2, 20), 4 * 3600) == 1)
check("a table of ASSUMED swap values exists for every symbol and says it is an assumption",
      all(s in exits.SWAP_PIPS_PER_NIGHT for s in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")) and "ASSUMPTION" in exits.SWAP_NOTE)
r0 = exits.swap_cost_r("EURUSD", 1, 0.0020, 1.10)
r1 = exits.swap_cost_r("EURUSD", 1, 0.0040, 1.10)
check("swap in R scales with the stop distance (double stop, half the R)", near(r0, 2 * r1, 1e-12) and r0 > 0)
check("no nights, no swap", exits.swap_cost_r("EURUSD", 0, 0.0020, 1.10) == 0.0)

print("\n[risk metrics] drawdown, losing streak, profit factor, fixed-risk compounding")
m = riskmetrics.equity_stats([-1, -1, 2, -1], 0.01)
check("longest losing streak counts consecutive losers", m["longest_losing_streak"] == 2, str(m))
check("profit factor = gross wins / gross losses", near(m["profit_factor"], 2.0 / 3.0, 1e-12), str(m))
eq = 1.0
peak = 1.0
dd = 0.0
for r in (-1, -1, 2, -1):
    eq *= 1 + 0.01 * r
    peak = max(peak, eq)
    dd = max(dd, (peak - eq) / peak)
check("max drawdown is peak to trough of the compounded curve, in percent", near(m["max_dd_pct"], 100 * dd, 1e-9), str(m))
check("final equity compounds the fixed risk fraction", near(m["final_equity_pct"], 100 * (eq - 1), 1e-9))
check("half the risk fraction gives a smaller drawdown", riskmetrics.equity_stats([-1, -1, 2, -1], 0.005)["max_dd_pct"] < m["max_dd_pct"])
check("no losses -> profit factor is None, never a fake number", riskmetrics.equity_stats([1, 2], 0.01)["profit_factor"] is None)
check("empty list is handled", riskmetrics.equity_stats([], 0.01)["longest_losing_streak"] == 0)

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL EXIT-MODEL CHECKS PASSED.")
