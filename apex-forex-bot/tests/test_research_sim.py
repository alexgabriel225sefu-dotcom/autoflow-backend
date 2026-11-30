"""The research simulator: fills, intrabar ambiguity, costs in R, baseline, statistics.

WHAT THIS PROTECTS

The research code decides whether a strategy is worth anything, so a flattering
bug in it is the worst kind. Each rule below is one that an earlier, looser
test broke, or that a reviewer asked for:

  * a BUY enters at the ask and exits at the bid, a SELL the other way round;
    the spread is paid once (half each way), never twice
  * a gap through the stop fills at the first price available (the open),
    never at the stop level
  * the entry bar counts, but only after the fill at its own open
  * a bar that touches both stop and target is unknowable from OHLC: it is
    counted as ambiguous, the pessimistic bound takes the stop, the optimistic
    bound takes the target
  * a cost is expressed in R PER TRADE: the same cost on a stop twice as wide
    is half the R
  * the random-entry baseline keeps the strategy's trade count by side and
    session; the bootstrap is deterministic for a seed and resamples weeks
  * volume-dependent strategies are not run on data without volume

Run: python tests/test_research_sim.py
"""
import datetime as dt
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-research-"))
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("PRODUCT", "forex")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("RATE_LIMIT_STORE", "memory")

import json  # noqa: E402
import gzip  # noqa: E402
import csv  # noqa: E402
import numpy as np  # noqa: E402
from research import (baseline, costs, data, export, holdout, segments, signals, sim,  # noqa: E402
                      stats, verdict)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ✅ {name}")
    else:
        print(f"  ❌ {name} {detail}")
        failures.append(name)


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


T0 = dt.datetime(2026, 3, 2, 0, tzinfo=dt.timezone.utc).timestamp()   # a Monday, 00:00 UTC


def bar(i, o, h, l, c, step=3600):
    return {"time": T0 + i * step, "open": o, "high": h, "low": l, "close": c, "volume": 0.0}


PIP = 0.0001
# half spread = 1 pip, no commission, no slippage: easy to read in the asserts
C2 = costs.Cost(spread_pips=2.0, commission_pips=0.0, slippage_pips=0.0)
SL, TP = 20 * PIP, 40 * PIP


def flat(n, px=1.1000):
    return [bar(i, px, px + 2 * PIP, px - 2 * PIP, px) for i in range(n)]


print("\n[fills] BUY enters at the ask, SELL at the bid")
cs = flat(6)
buy = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=4)
sell = sim.simulate_trade(cs, 1, -1, SL, TP, "EURUSD", C2, max_hold=4)
check("BUY entry = open + half spread", close(buy["entry"], 1.1000 + PIP), str(buy["entry"]))
check("SELL entry = open - half spread", close(sell["entry"], 1.1000 - PIP), str(sell["entry"]))
check("the stop sits sl below a BUY fill and above a SELL fill",
      close(buy["sl_level"], buy["entry"] - SL) and close(sell["sl_level"], sell["entry"] + SL))

print("\n[fills] stops trigger on the side that fills")
# BUY exits at the bid = mid - 1 pip. Stop level 1.0981. A mid low of 1.09815
# is a bid low of 1.09805 -> triggered; a mid low of 1.0984 -> not.
cs = flat(3)
cs[2] = bar(2, 1.1000, 1.1002, 1.09815, 1.0990)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("BUY stop is hit on the BID low (spread makes it earlier)", r["reason_p"] == "stop", r["reason_p"])
cs[2] = bar(2, 1.1000, 1.1002, 1.0984, 1.0990)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("a mid low of 1.0984 does not trigger the BUY stop", r["reason_p"] != "stop", r["reason_p"])
# SELL: entry 1.0999, stop 1.1019; exits at the ask = mid + 1 pip
cs = flat(3)
cs[2] = bar(2, 1.1000, 1.10185, 1.0998, 1.1000)
r = sim.simulate_trade(cs, 1, -1, SL, TP, "EURUSD", C2, max_hold=5)
check("SELL stop is hit on the ASK high", r["reason_p"] == "stop", r["reason_p"])

print("\n[gap] a gap through the stop fills at the open")
cs = flat(4)
cs[2] = bar(2, 1.0900, 1.0910, 1.0890, 1.0905)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("BUY gap-down exits at the bid open, not at the stop", close(r["exit_p"], 1.0900 - PIP), str(r["exit_p"]))
check("the gap is labelled and is not ambiguous", r["reason_p"] == "stop_gap" and not r["amb"])
check("both bounds agree on a gap", close(r["exit_p"], r["exit_o"]))
cs = flat(4)
cs[2] = bar(2, 1.1100, 1.1110, 1.1090, 1.1105)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("gap through the target fills at the open (limit, better price)",
      r["reason_p"] == "target_gap" and close(r["exit_p"], 1.1100 - PIP), str(r["exit_p"]))

print("\n[ambiguity] a bar that touches stop and target")
cs = flat(4)
cs[2] = bar(2, 1.1000, 1.1050, 1.0970, 1.1000)      # bid high 1.1049 >= tp, bid low 1.0969 <= sl
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("counted as ambiguous", r["amb"] is True)
check("pessimistic bound takes the stop", r["reason_p"] == "stop" and close(r["exit_p"], r["sl_level"]))
check("optimistic bound takes the target", r["reason_o"] == "target" and close(r["exit_o"], r["tp_level"]))
check("the two bounds differ by the whole stop-to-target distance", r["r_o"] > r["r_p"] + 2.9, f'{r["r_p"]} {r["r_o"]}')
cs = flat(4)
cs[2] = bar(2, 1.1000, 1.1030, 1.0990, 1.1000)      # touches neither
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=2)
check("a bar touching neither is not ambiguous", r["amb"] is False)

print("\n[entry bar] the entry bar counts, after the fill at its own open")
cs = flat(4)
cs[1] = bar(1, 1.1000, 1.1002, 1.0975, 1.0990)      # the ENTRY bar itself dips through the stop
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=5)
check("stopped out on the entry bar", r["exit_idx"] == 1 and r["reason_p"] == "stop", f'{r["exit_idx"]} {r["reason_p"]}')
check("the entry bar's own open is never read as a gap", r["reason_p"] != "stop_gap")

print("\n[timeout] a trade that never resolves exits at the close")
cs = flat(8)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=3)
check("exits after max_hold bars, at the bid close", r["reason_p"] == "timeout" and r["exit_idx"] == 3
      and close(r["exit_p"], 1.1000 - PIP), f'{r["reason_p"]} {r["exit_idx"]} {r["exit_p"]}')

print("\n[costs] a cost is R per trade, never a constant R")
check("cost_in_r: same cost, twice the stop, half the R",
      close(costs.cost_in_r(0.0002, 0.0020), 0.1) and close(costs.cost_in_r(0.0002, 0.0040), 0.05))
CF = costs.Cost(spread_pips=2.0, commission_pips=0.5, slippage_pips=0.5)
cs = flat(8)
a = sim.simulate_trade(cs, 1, +1, 20 * PIP, 40 * PIP, "EURUSD", CF, max_hold=3)
b = sim.simulate_trade(cs, 1, +1, 40 * PIP, 80 * PIP, "EURUSD", CF, max_hold=3)
check("simulated trade: 2x stop => cost_r is half", close(a["cost_r_p"], 2 * b["cost_r_p"]), f'{a["cost_r_p"]} {b["cost_r_p"]}')
check("spread is paid once: net R = gross R - cost R",
      close(a["r_p"], a["r_gross_p"] - a["cost_r_p"]), f'{a["r_p"]} {a["r_gross_p"]} {a["cost_r_p"]}')
check("every scenario exists for every symbol and gets worse",
      all(costs.get(s, "normal").spread_pips <= costs.get(s, "adverse").spread_pips
          <= costs.get(s, "stress").spread_pips for s in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")))
check("the table says it is an assumption", "assum" in costs.PROVENANCE.lower())

print("\n[stops] live-loop stop rule")
sl, tp = sim.stop_distances(0.0050, "EURUSD", 1.1, 2.5, 5.0, floor_pips=20)
check("2.5xATR / 5xATR when above the floor", close(sl, 0.0125) and close(tp, 0.0250))
sl, tp = sim.stop_distances(0.0004, "EURUSD", 1.1, 2.5, 5.0, floor_pips=20)
check("a stop below the 20-pip floor is raised to it and the target becomes 2x", close(sl, 0.0020) and close(tp, 0.0040))

print("\n[run] one position at a time")
cs = flat(30)
sigs = [(2, +1, 0.0004), (3, +1, 0.0004), (20, -1, 0.0004)]
trades = sim.run_signals(cs, sigs, "EURUSD", C2, max_hold=5)
check("a signal while a trade is open is skipped", [t["sig_i"] for t in trades] == [2, 20], str([t["sig_i"] for t in trades]))
check("a trade's entry is the bar AFTER its signal", all(t["entry_idx"] == t["sig_i"] + 1 for t in trades))

print("\n[censored] a position still open when the data ends")
cs = flat(8)
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=10)
check("flagged censored, not passed off as a time-out", r["censored"] is True and r["reason_p"] == "censored", r["reason_p"])
r = sim.simulate_trade(cs, 1, +1, SL, TP, "EURUSD", C2, max_hold=3)
check("a real time-out is not censored", r["censored"] is False and r["reason_p"] == "timeout")
tr = sim.run_signals(flat(12), [(2, +1, 0.0004)], "EURUSD", C2, max_hold=50)
check("run_signals keeps the censored trade and marks it", len(tr) == 1 and tr[0]["censored"] is True)

print("\n[floor] when the 20-pip floor replaces the stop")
check("small ATR: the floor is active", sim.floor_active(0.0004, "EURUSD", 1.1, 2.5, 20.0) is True)
check("large ATR: the floor is not active", sim.floor_active(0.0050, "EURUSD", 1.1, 2.5, 20.0) is False)
tr = sim.run_signals(flat(30), [(2, +1, 0.0004)], "EURUSD", C2, max_hold=5)
check("the trade record says so", tr[0]["floor_active"] is True)
check("a trade record carries signal, entry and exit timestamps",
      tr[0]["signal_time"] < tr[0]["entry_time"] <= tr[0]["exit_time"])

print("\n[segments] purge, embargo, one stream, each trade counted once")
yr = [bar(i, 1.1, 1.1002, 1.0998, 1.1) for i in range(4300)]
for i, b in enumerate(yr):
    b["time"] = dt.datetime(2025, 10, 1, tzinfo=dt.timezone.utc).timestamp() + i * 3600
code, labels = segments.assign(yr)
check("calendar-year windows: 2025 and 2026", labels == [2025, 2026], str(labels))
first_2026 = next(i for i, b in enumerate(yr) if dt.datetime.fromtimestamp(b["time"], dt.timezone.utc).year == 2026)
check("the first 200 bars after the boundary are embargoed",
      all(code[b] == segments.EMBARGO for b in range(first_2026, first_2026 + 200)) and code[first_2026 + 200] == 1)
check("entries in the last 200 bars before the boundary are purged (their hold window would cross it)",
      all(code[b] == segments.PURGE for b in range(first_2026 - 199, first_2026)) and code[first_2026 - 200] == 0)
ok = True
for e in range(len(yr)):
    if code[e] >= 0:
        seg_end = first_2026 if code[e] == 0 else len(yr)
        ok = ok and (e + segments.MAX_HOLD - 1 <= seg_end - 1)
check("every eligible entry has its whole possible hold window inside its segment", ok)
check("a bar is in at most one segment (single code per bar)", len(code) == len(yr))
try:
    segments.assign(yr, embargo=50)
    check("an embargo shorter than 200 bars is refused", False)
except ValueError:
    check("an embargo shorter than 200 bars is refused", True)
codeh, lab = segments.assign(yr, "final_holdout", holdout_start=yr[3000]["time"])
check("final-holdout mode: everything before the holdout start is outside",
      all(codeh[b] == segments.OUTSIDE for b in range(3000)) and lab == ["holdout"])

print("\n[baseline] paired random entries as a distribution")
rng_cs = []
r0 = random.Random(3)
px = 1.10
for i in range(1200):
    px += r0.uniform(-0.0006, 0.0006)
    rng_cs.append(bar(i, px, px + 0.0004, px - 0.0004, px + r0.uniform(-0.0002, 0.0002)))
atr = baseline.atr_series(rng_cs)
check("session_key follows the one existing mapping",
      baseline.session_key(dt.datetime(2026, 3, 2, 3, tzinfo=dt.timezone.utc).timestamp()) == "Sydney+Tokyo"
      and baseline.session_key(dt.datetime(2026, 3, 2, 14, tzinfo=dt.timezone.utc).timestamp()) == "London+New York")
from apex import indicators as _ind  # noqa: E402
check("atr_series matches apex.indicators.atr on the last bar",
      close(atr[500], _ind.atr(rng_cs[:501])[-1], 1e-12), f"{atr[500]} {_ind.atr(rng_cs[:501])[-1]}")
out = baseline.outcomes(rng_cs, "EURUSD", C2, atr, 2.5, 5.0, 50, warmup=240)
check("a random entry is simulated on BOTH sides at every usable bar", set(out["side"].tolist()) == {1, -1}
      and out["i"].size % 2 == 0)
code1, _ = segments.assign(rng_cs)
pl = baseline.pools(rng_cs, out, code1)
check("pools are keyed by (side, session) and only hold eligible bars",
      all(code1[int(out["i"][r]) + 1] >= 0 for rows in pl.values() for r in rows))
need = {("EURUSD", 1, "London"): 7, ("EURUSD", -1, "London"): 5, ("EURUSD", 1, "New York"): 4}
sizes = {("EURUSD", 1, "London"): 50, ("EURUSD", -1, "London"): 50, ("EURUSD", 1, "New York"): 30}
d1 = baseline.draw_matrices(need, sizes, "H1|fvg", 7, n_rand=2000)
d2 = baseline.draw_matrices(need, sizes, "H1|fvg", 7, n_rand=2000)
check("2000 randomizations by default, with the strategy's count per cell",
      all(m.shape == (2000, need[c]) for c, m in d1.items()))
check("same seed, same random entries", all((d1[c] == d2[c]).all() for c in d1))
big = baseline.draw_matrices({**need, ("EURUSD", 1, "London"): 9}, sizes, "H1|fvg", 7, n_rand=2000)
check("a larger count for the same seed extends the same entries (prefix), so scenarios reuse them",
      (big[("EURUSD", 1, "London")][:, :7] == d1[("EURUSD", 1, "London")]).all())
other = baseline.draw_matrices(need, sizes, "H1|momentum", 7, n_rand=2000)
check("another strategy draws different entries", not (other[("EURUSD", 1, "London")] == d1[("EURUSD", 1, "London")]).all())
vals = {c: np.arange(sizes[c], dtype=float) for c in sizes}
dist = baseline.distribution(d1, vals, need)
sm = baseline.summarize(dist)
check("a distribution: mean and 2.5 / 97.5 percentile over all randomizations",
      sm["n_rand"] == 2000 and sm["p2_5"] <= sm["mean"] <= sm["p97_5"], str(sm))

print("\n[stats] block bootstrap by calendar week")
check("week_key groups Monday..Sunday together",
      stats.week_key(T0) == stats.week_key(T0 + 6 * 86400) != stats.week_key(T0 + 7 * 86400))
vals_ = [1.0, 1.0, -1.0, -1.0, 0.5, 0.5, 0.0, 2.0]
wks = [(2026, 1), (2026, 1), (2026, 2), (2026, 2), (2026, 3), (2026, 3), (2026, 4), (2026, 4)]
b1 = stats.block_bootstrap(vals_, wks, n_boot=400, seed=7)
b2 = stats.block_bootstrap(vals_, wks, n_boot=400, seed=7)
b3 = stats.block_bootstrap(vals_, wks, n_boot=400, seed=8)
check("deterministic for a seed", b1 == b2)
check("a different seed gives a different interval", b1 != b3)
check("the point estimate is the plain mean", close(b1["mean"], sum(vals_) / len(vals_)))
check("interval brackets the mean and stays inside the data range",
      b1["ci_lo"] <= b1["mean"] <= b1["ci_hi"] and b1["ci_lo"] >= -1.0 and b1["ci_hi"] <= 2.0)
dist = np.full(2000, 0.1)
ex = stats.excess_vs_baseline([0.5, 0.5, -0.5, -0.5], [(2026, 1), (2026, 1), (2026, 2), (2026, 2)], dist, seed=1)
check("excess = strategy mean minus the baseline mean", close(ex["mean"], 0.0 - 0.1), str(ex["mean"]))
ex2 = stats.excess_vs_baseline([0.5, 0.5, -0.5, -0.5], [(2026, 1), (2026, 1), (2026, 2), (2026, 2)], dist, seed=1)
check("excess interval is deterministic", ex == ex2)

print("\n[multiple testing] the bar rises with the number of cells")
check("Bonferroni z for 168 cells is between 3.5 and 3.8", 3.5 < stats.bonferroni_z(168) < 3.8, str(stats.bonferroni_z(168)))
check("the bar is never below 3.0", stats.significance_bar(1) == 3.0 and stats.significance_bar(168) > 3.5)

print("\n[verdict] pre-registered categories")
GOOD = {"n": 1000, "mean": 0.08, "ci_lo": 0.03, "t": 4.0, "carried": False, "mean_excl_amb": 0.07}
BAD = {"n": 1000, "mean": -0.03, "ci_lo": -0.08, "t": -1.0, "carried": False, "mean_excl_amb": -0.03}
check("passes under both bounds => research candidate",
      verdict.classify(GOOD, dict(GOOD), t_bar=3.5)[0] == verdict.CANDIDATE)
check("negative under both bounds => no reliable advantage",
      verdict.classify(BAD, dict(BAD), t_bar=3.5)[0] == verdict.NO_ADVANTAGE)
check("passes only under the optimistic bound => inconclusive",
      verdict.classify(BAD, GOOD, t_bar=3.5)[0] == verdict.INCONCLUSIVE)
check("sign flips between the bounds => inconclusive",
      verdict.classify({**BAD, "mean": -0.01}, {**GOOD, "ci_lo": -0.01, "t": 1.0}, t_bar=3.5)[0] == verdict.INCONCLUSIVE)
check("carried by one symbol/year/side can never be a candidate",
      verdict.classify({**GOOD, "carried": True}, {**GOOD, "carried": True}, t_bar=3.5)[0] != verdict.CANDIDATE)
check("t below the bar is not a candidate", verdict.classify({**GOOD, "t": 2.1}, {**GOOD, "t": 2.1}, t_bar=3.5)[0] != verdict.CANDIDATE)
check("result that hinges on the ambiguous trades => inconclusive",
      verdict.classify({**GOOD, "mean_excl_amb": -0.02}, dict(GOOD), t_bar=3.5)[0] == verdict.INCONCLUSIVE)
check("too few trades => inconclusive", verdict.classify({**GOOD, "n": 50}, {**GOOD, "n": 50}, t_bar=3.5)[0] == verdict.INCONCLUSIVE)
ex_vals = [0.3, 0.3, 0.3, 0.3, 0.3, 0.3]
carried, _ = verdict.carried_by_single(ex_vals, ["EURUSD"] * 3 + ["XAUUSD"] * 3, [2024] * 6, [1, 1, 1, -1, -1, -1])
check("not carried when the gain is spread", carried is False)
ex_vals = [0.5, 0.5, 0.5, -0.1, -0.1, -0.1]
carried, why = verdict.carried_by_single(ex_vals, ["XAUUSD"] * 3 + ["EURUSD"] * 3, [2024] * 6, [1, 1, 1, -1, -1, -1])
check("carried when removing one symbol (or side) wipes the gain", carried is True and why, str(why))

print("\n[volume] volume-dependent strategies are not run without volume")
check("zero volume is detected", data.has_volume(flat(10)) is False)
vc = flat(10)
vc[3]["volume"] = 120.0
check("some volume is detected", data.has_volume(vc) is True)
ok, why = signals.testable("evc", False)
check("evc is not testable without volume", ok is False and "volume unavailable" in why, why)
check("evc is testable when volume exists", signals.testable("evc", True)[0] is True)
check("a price-only strategy is testable without volume", signals.testable("fvg", False)[0] is True)

print("\n[data] H4 resample on the 22:00 UTC FX day boundary")
hs = [bar(i, 1.0 + i * 0.001, 1.0 + i * 0.001 + 0.002, 1.0 + i * 0.001 - 0.002, 1.0 + i * 0.001 + 0.0005)
      for i in range(0, 24)]
for i, b in enumerate(hs):
    b["time"] = dt.datetime(2026, 3, 2, 22, tzinfo=dt.timezone.utc).timestamp() + i * 3600
h4 = data.resample(hs, hours=4, offset_hours=22)
check("24 hourly bars become 6 four-hour bars", len(h4) == 6, str(len(h4)))
check("an H4 bar uses the first open, the max high, the min low, the last close",
      close(h4[0]["open"], hs[0]["open"]) and close(h4[0]["high"], max(b["high"] for b in hs[:4]))
      and close(h4[0]["low"], min(b["low"] for b in hs[:4])) and close(h4[0]["close"], hs[3]["close"]))

print("\n[holdout] bars after T0 are reserved")
T0E = holdout.HOLDOUT_START
mk = [dict(bar(i, 1.1, 1.1002, 1.0998, 1.1), time=T0E - 300 * 3600 + i * 3600) for i in range(400)]
cands = {"EURUSD": mk}
tmp = tempfile.mkdtemp(prefix="a4t-lock-")
lock = os.path.join(tmp, "final_holdout.lock")
prep = holdout.prepare(cands, False, lock)
check("default: the reserved bars are cut off before anything is computed",
      max(c["time"] for c in prep["candles"]["EURUSD"]) < T0E and prep["reserved"]["EURUSD"] == 100
      and prep["mode"] == "development")
check("the default run writes no lock", not os.path.exists(lock))
none_after = {"EURUSD": mk[:300]}
try:
    holdout.prepare(none_after, True, lock)
    check("--final-holdout with no bars after T0 is refused", False)
except holdout.HoldoutError:
    check("--final-holdout with no bars after T0 is refused", True)
check("...and writes no lock when there is nothing to evaluate", not os.path.exists(lock))
fin = holdout.prepare(cands, True, lock)
check("--final-holdout evaluates the reserved bars", fin["mode"] == "final_holdout" and fin["candles"]["EURUSD"][-1] is mk[-1]
      and fin["holdout_start"] == T0E)
check("...and writes the lock file first", os.path.exists(lock) and json.load(open(lock))["t0"] == holdout.FREEZE_DATE)
try:
    holdout.prepare(cands, True, lock)
    check("a second --final-holdout is refused", False)
except holdout.HoldoutError:
    check("a second --final-holdout is refused", True)
check("today's data has no reserved bars", holdout.split([dict(bar(0, 1, 1, 1, 1), time=T0E - 3600)])[1] == [])

print("\n[export] every trade, with its exit timestamp")
tr = sim.run_signals(flat(30), [(2, +1, 0.0004), (20, -1, 0.0004)], "EURUSD", C2, max_hold=5)
rows = [export.row("fvg", "H1", "EURUSD", "normal", 2026, "kept", t) for t in tr]
path = os.path.join(tmp, "t.csv.gz")
check("all rows are written", export.write(path, rows) == 2)
with gzip.open(path, "rt") as f:
    got = list(csv.DictReader(f))
check("the exit timestamp is present on every row", all(r["exit_time"] for r in got) and "exit_time" in export.COLUMNS)
need_cols = {"symbol", "side", "signal_time", "entry_time", "exit_time", "entry_price", "exit_price_pess", "exit_price_opt",
             "stop_level", "target_level", "exit_reason_pess", "r_gross_pess", "r_net_pess", "r_net_opt", "scenario",
             "ambiguous", "censored", "floor_active"}
check("the required columns exist", need_cols <= set(export.COLUMNS), str(need_cols - set(export.COLUMNS)))

print()
if failures:
    print(f"❌ {len(failures)} CHECK(S) FAILED:")
    for f in failures:
        print("   -", f)
    sys.exit(1)
print("✅ ALL RESEARCH-SIMULATOR CHECKS PASSED.")
