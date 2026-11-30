"""The forward-return study: does a strategy's signal direction carry information
about the next 1, 3, 6, 12 and 24 bars, with NO stop, target or exit optimisation?

WHAT THIS PROTECTS

  * horizon h means: filled at the NEXT bar's open, marked at the CLOSE of bar
    i+h, so h bars are held, the entry bar included
  * the result is signed by direction (a SELL in a rising market is negative)
  * the same cost is a different share of R on a different stop (R per trade);
    net R = gross R - cost R exactly, and falls monotonically normal -> adverse -> stress
  * a signal near the end of the data, or whose next bar is not contiguous, is
    skipped and COUNTED, never silently dropped
  * windows that cross a gap in the feed are flagged
  * overlap between forward windows is measured (they are not independent)
  * the paired random baseline draws only from its own cell, with the strategy's
    own signal count, and is deterministic for a seed
  * the pre-registered verdict categories are the only vocabulary
  * bars after the freeze date are cut off before anything is computed

Run: python tests/test_research_forward.py
"""
import datetime as dt
import os
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):          # a console that cannot print a character must not fail the run
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-research-"))
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("PRODUCT", "forex")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("RATE_LIMIT_STORE", "memory")

import numpy as np  # noqa: E402
from research import costs, forward, holdout, segments, signals, verdict  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  [ok]   {name}")
    else:
        print(f"  [FAIL] {name} {detail}")
        failures.append(name)


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


T0 = dt.datetime(2026, 3, 2, 0, tzinfo=dt.timezone.utc).timestamp()      # a Monday, 00:00 UTC
H = 3600


def series(n, start=1.1000, step=0.0001, gap_after=None, gap_hours=48):
    """Hourly bars of a steady rise; optionally a hole of gap_hours after bar gap_after."""
    out, t, p = [], T0, start
    for i in range(n):
        out.append({"time": t, "open": p, "high": p + step * 1.2, "low": p - step * 0.2, "close": p + step,
                    "volume": 0.0})
        p += step
        t += H * (1 + (gap_hours if gap_after is not None and i == gap_after else 0))
    return out


ZERO = costs.Cost(0.0, 0.0, 0.0)
NORMAL, ADVERSE, STRESS = (costs.get("EURUSD", s) for s in ("normal", "adverse", "stress"))
HZ = forward.HORIZONS

print("\n[horizon semantics]")
check("the horizons are 1, 3, 6, 12 and 24 bars", tuple(HZ) == (1, 3, 6, 12, 24))
c = series(100)
idx, side = np.array([10]), np.array([1])
atr = np.array([0.0020])
r0 = forward.forward_arrays(c, idx, side, atr, "EURUSD", ZERO, H)
sl_d = r0["sl_d"][0]
check("a usable ATR gives a positive stop distance", sl_d > 0)
exp3 = (c[13]["close"] - c[11]["open"]) / sl_d
check("h=3: filled at the next open (bar 11), marked at the close of bar 13",
      close(r0["gross_r"][3][0], exp3), f"{r0['gross_r'][3][0]} vs {exp3}")
exp1 = (c[11]["close"] - c[11]["open"]) / sl_d
check("h=1 holds exactly one bar: the entry bar itself", close(r0["gross_r"][1][0], exp1))
check("with zero cost net R equals gross R at every horizon", all(close(r0["net_r"][h][0], r0["gross_r"][h][0]) for h in HZ))
check("ATR units: price move in ATRs, signed", close(r0["atr_units"][3][0], (c[13]["close"] - c[11]["open"]) / 0.0020))
rs = forward.forward_arrays(c, idx, np.array([-1]), atr, "EURUSD", ZERO, H)
check("a SELL in a rising market is negative, the mirror of the BUY", close(rs["gross_r"][3][0], -r0["gross_r"][3][0]))

print("\n[costs in R per trade]")
rn = forward.forward_arrays(c, idx, side, atr, "EURUSD", NORMAL, H)
check("net R = gross R - cost R, exactly", all(close(rn["net_r"][h][0], rn["gross_r"][h][0] - rn["cost_r"][0]) for h in HZ))
check("cost R is positive", rn["cost_r"][0] > 0)
ra = forward.forward_arrays(c, idx, side, atr, "EURUSD", ADVERSE, H)
rst = forward.forward_arrays(c, idx, side, atr, "EURUSD", STRESS, H)
check("stress net R <= adverse net R <= normal net R at every horizon (same geometry)",
      all(rst["net_r"][h][0] <= ra["net_r"][h][0] <= rn["net_r"][h][0] for h in HZ))
wide = forward.forward_arrays(c, idx, side, np.array([0.0040]), "EURUSD", NORMAL, H)
check("the same cost on a stop twice as wide is half the R", close(wide["cost_r"][0], rn["cost_r"][0] / 2.0, 1e-6),
      f"{wide['cost_r'][0]} vs {rn['cost_r'][0] / 2}")
check("the stop is never inside the floor (20 pips = 0.0020 on EURUSD)",
      forward.forward_arrays(c, idx, side, np.array([0.00001]), "EURUSD", ZERO, H)["sl_d"][0] >= 0.0020 - 1e-12)

print("\n[availability and gaps are counted, not dropped]")
idx2 = np.array([10, 60, 80, 99])
rr = forward.forward_arrays(c, idx2, np.array([1, 1, 1, 1]), np.array([0.002] * 4), "EURUSD", ZERO, H)
check("a signal whose bar i+24 does not exist is not ok", list(rr["ok"]) == [True, True, False, False])
cg = series(100, gap_after=40, gap_hours=30)
rg = forward.forward_arrays(cg, np.array([10, 40, 39]), np.array([1, 1, 1]), np.array([0.002] * 3), "EURUSD", ZERO, H)
check("a signal on the bar before a hole in the feed has no contiguous entry: not ok", list(rg["ok"]) == [True, False, True])
check("a window that crosses the hole is flagged for the horizons that reach it, and only those",
      bool(rg["span_gap"][24][2]) and bool(rg["span_gap"][3][2]) and not bool(rg["span_gap"][1][2])
      and not bool(rg["span_gap"][24][0]))
rnan = forward.forward_arrays(c, np.array([10]), np.array([1]), np.array([0.0]), "EURUSD", ZERO, H)
check("a zero or missing ATR is not ok", not rnan["ok"][0])

print("\n[overlap between forward windows]")
check("signals on bars 10, 11, 12 and h=3: each shares its window with 3 signals (itself included)",
      close(forward.overlap_mean(np.array([10, 11, 12]), 3), 3.0))
check("h=1: windows never overlap, the count is 1", close(forward.overlap_mean(np.array([10, 11, 12]), 1), 1.0))
check("signals far apart do not overlap", close(forward.overlap_mean(np.array([10, 100, 300]), 24), 1.0))
check("no signals: overlap is 0, not a crash", forward.overlap_mean(np.array([], int), 6) == 0.0)

print("\n[paired random baseline]")
pool = {(1, "London", 2025): np.arange(0, 100), (-1, "London", 2025): np.arange(100, 200)}
vals = {h: np.concatenate([np.full(100, 1.0), np.full(100, -1.0)]) for h in HZ}
counts = {(1, "London", 2025): 30, (-1, "London", 2025): 10}
d1 = forward.simple_draws(pool, counts, vals, "t", 7, n_rand=500)
d2 = forward.simple_draws(pool, counts, vals, "t", 7, n_rand=500)
d3 = forward.simple_draws(pool, counts, vals, "t", 8, n_rand=500)
check("draws honour the strategy's own signal count", d1["raw"] == 40 and d1["n"] == 40)
check("a draw only uses its own cell: longs are always +1, shorts always -1",
      np.allclose(d1["sums"][3], 30.0 - 10.0))
check("same seed, same draws", all(np.array_equal(d1["sums"][h], d2["sums"][h]) for h in HZ))
mixed = {h: np.arange(200, dtype=float) for h in HZ}
a = forward.simple_draws(pool, counts, mixed, "t", 7, n_rand=500)["sums"][3]
b = forward.simple_draws(pool, counts, mixed, "t", 8, n_rand=500)["sums"][3]
check("another seed gives different draws (the seed is live)", not np.array_equal(a, b))
check("a strategy signal with no pool cell is reported as unpaired",
      forward.simple_draws(pool, {(1, "Asia", 2025): 5}, vals, "t", 7, n_rand=100)["unpaired"] == 5)

print("\n[verdict: only the pre-registered vocabulary]")
BAR = 3.8
strong = {"n": 900, "mean": 0.08, "ci_lo": 0.03, "t": 4.5, "carried": False}
check("a clear, uncarried effect over the bar is a research candidate",
      forward.classify(strong, BAR)[0] == verdict.CANDIDATE)
noise = {"n": 900, "mean": 0.01, "ci_lo": -0.04, "t": 0.5, "carried": False}
check("noise is 'no reliable information'", forward.classify(noise, BAR)[0] == forward.NO_INFO)
check("fewer than the minimum trades is inconclusive",
      forward.classify(dict(strong, n=50), BAR)[0] == verdict.INCONCLUSIVE)
carried = dict(strong, carried=True)
check("an effect carried by one symbol, year or side is inconclusive, never a candidate",
      forward.classify(carried, BAR)[0] == verdict.INCONCLUSIVE)
check("t above 2 but below the multiple-testing bar is NOT a candidate",
      forward.classify({"n": 900, "mean": 0.03, "ci_lo": 0.001, "t": 2.4, "carried": False}, BAR)[0] == forward.NO_INFO)
check("the vocabulary has exactly three labels",
      {forward.classify(x, BAR)[0] for x in (strong, noise, dict(strong, n=5))} == {verdict.CANDIDATE, forward.NO_INFO, verdict.INCONCLUSIVE})

print("\n[multiple testing]")
check("the bar is never below 3.0 and grows with the number of cells",
      forward.cell_bar(1) >= 3.0 and forward.cell_bar(140) >= forward.cell_bar(10))
check("the expected number of positive t>2 cells by chance is cells x 2.28%",
      close(forward.expected_naive(140), 140 * 0.02275, 0.01))

print("\n[holdout guard and data hygiene]")
raw = {"EURUSD": series(50) + [dict(series(1)[0], time=holdout.HOLDOUT_START + 3600)]}
prep = forward.prepare_data(raw, False, os.path.join(tempfile.mkdtemp(), "lock"))
check("by default the bars after the freeze date are cut off before anything is computed",
      len(prep["candles"]["EURUSD"]) == 50 and prep["reserved"]["EURUSD"] == 1)
lock = os.path.join(tempfile.mkdtemp(), "lock")
prep2 = forward.prepare_data(raw, True, lock)
check("the final holdout opens only with the explicit flag, and writes the lock first",
      prep2["mode"] == "final_holdout" and os.path.exists(lock))
try:
    forward.prepare_data(raw, True, lock)
    check("a second --final-holdout is refused", False)
except holdout.HoldoutError:
    check("a second --final-holdout is refused", True)

print("\n[end to end on a small synthetic run: deterministic, complete accounting]")
n = 1600
rng = np.random.default_rng(3)
steps = rng.normal(0, 0.0004, n)
cs, p = [], 1.1
for k in range(n):
    o, cl = p, p + steps[k]
    cs.append({"time": T0 + k * H, "open": o, "high": max(o, cl) + 0.0002, "low": min(o, cl) - 0.0002, "close": cl, "volume": 0.0})
    p = cl


class EveryTenth:
    strategy_id, strategy_version = "every10", "1"

    def signal(self, mk):
        t = mk.candles[-1]["time"]
        k = int((t - T0) // H)
        return {"action": "BUY" if k % 20 == 0 else ("SELL" if k % 20 == 10 else "HOLD")}


reg = {"every10": EveryTenth()}
run1 = forward.process_symbol("H1", "EURUSD", cs, "development", None, None, registry=reg, n_rand=300, seed=5)
run2 = forward.process_symbol("H1", "EURUSD", cs, "development", None, None, registry=reg, n_rand=300, seed=5)
m = run1["modes"]["every10"]
acc = m["accounting"]
check("every raw signal is accounted for: kept + excluded = raw",
      acc["raw"] == acc["kept"] + acc["embargo"] + acc["purge"] + acc["outside"] + acc["gap"] + acc["atr"] + acc["end"], str(acc))
check("some signals are kept and some are excluded by embargo or purge", acc["kept"] > 0 and (acc["embargo"] + acc["purge"]) > 0, str(acc))
check("the same inputs and seed reproduce every number exactly",
      all(np.array_equal(m["net_r"][h], run2["modes"]["every10"]["net_r"][h]) for h in HZ)
      and all(np.array_equal(m["draws"]["sums"][h], run2["modes"]["every10"]["draws"]["sums"][h]) for h in HZ))
try:
    forward.process_symbol("H1", "EURUSD", cs, "development", None, None, registry={"every10": None}, n_rand=10, seed=1)
    check("a missing strategy is an error, not a silent skip", False)
except RuntimeError:
    check("a missing strategy is an error, not a silent skip", True)
class Boom:
    strategy_id, strategy_version = "boom", "1"

    def signal(self, mk):
        raise ValueError("deliberate failure")


rb = forward.process_symbol("H1", "EURUSD", cs, "development", None, None, registry={"boom": Boom()}, n_rand=10, seed=1)
check("a strategy that raises is counted per mode, never hidden",
      rb["errors"]["strategy_errors"].get("boom", 0) > 0 and "boom" in rb["errors"]["first_error"])

print("\n[aggregation, per-signal file and report on the same synthetic run]")
import csv as _csv  # noqa: E402
import gzip as _gzip  # noqa: E402
from research import forward_report, forward_run  # noqa: E402

agg = forward_run.aggregate("H1", "every10", [run1], 3.8, 5)
hz = agg["horizons"]["3"]
check("aggregation reports one entry per horizon, with the baseline and the excess interval",
      set(agg["horizons"]) == {str(h) for h in HZ} and "ci_lo" in hz["excess"] and "p2_5" in hz["baseline"])
check("the signal count in the aggregate is the kept count of the accounting", agg["n"] == acc["kept"])
check("a strategy with no information is never a research candidate",
      all(agg["horizons"][str(h)]["verdict"] != verdict.CANDIDATE for h in HZ))
check("the excess is the strategy mean minus the baseline mean",
      close(hz["excess"]["mean"], hz["net_r_mean"] - hz["baseline"]["mean"], 1e-9))
check("overlap is at least 1 (a signal always overlaps itself)", all(agg["horizons"][str(h)]["overlap"] >= 1.0 for h in HZ))
sig_path = os.path.join(tempfile.mkdtemp(), "signals.csv.gz")
nrows = forward_run.write_signals(sig_path, [run1])
with _gzip.open(sig_path, "rt") as f:
    rows = list(_csv.DictReader(f))
check("the per-signal file has one row per RAW signal, with its status", nrows == acc["raw"] == len(rows)
      and {r["status"] for r in rows} <= {"kept", "embargo", "purge", "outside", "gap", "atr", "end"})
check("kept rows carry a result at every horizon, excluded rows carry none",
      all(r["net_r_h24"] != "" for r in rows if r["status"] == "kept")
      and all(r["net_r_h24"] == "" for r in rows if r["status"] != "kept"))
summary = {"meta": {"status": "COMPLETE", "status_reasons": [], "t_bar": 3.8, "cells_tested": 5, "reserved_bars": {"EURUSD": 0},
                    "timeframes": ["H1"], "min_signals": 200, "freeze_date": "2026-11-30", "not_testable": ["evc"],
                    "expected_naive_t_gt_2_positive_by_chance": forward.expected_naive(5),
                    "tasks": [{"tf": "H1", "sym": "EURUSD", "bars": run1["bars"], "first": run1["first"], "last": run1["last"],
                               "resample": {}, "pool_rows": run1["pool_rows"], "seconds": 0}]},
           "cells": {"H1|every10": agg}}
text = forward_report.render(summary)
check("the report states the definitions before the numbers", text.index("Definitions") < text.index("Headline"))
check("the report says it is exploratory and not a clean holdout", "NOT a clean holdout" in text and "EXPLORATORY" in text)
check("the report names the significance bar and the number expected by chance",
      "t >= 3.80" in text and "Expected by chance" in text)

print()
if failures:
    print(f"FAILED: {len(failures)} CHECK(S) FAILED:")
    for f in failures:
        print("   -", f)
    sys.exit(1)
print("ALL FORWARD-RETURN CHECKS PASSED.")
