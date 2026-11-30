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
from research import (baseline, costs, data, evaluate, export, holdout, segments, signals, sim,  # noqa: E402
                      stats, verdict)


def evaluate_year(epoch):
    return evaluate.year_of(epoch)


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
check("every scenario exists for every symbol and EVERY cost component gets no better",
      all(getattr(costs.get(s, "normal"), f) <= getattr(costs.get(s, "adverse"), f) <= getattr(costs.get(s, "stress"), f)
          for s in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD") for f in ("spread_pips", "commission_pips", "slippage_pips")))

print("\n[cost sensitivity] fixed geometry: only the cost changes, net R can only fall")


def wiggly(n, seed, sym="EURUSD"):
    rr = random.Random(seed)
    p0 = 1.10 if sym != "XAUUSD" else 2000.0
    step = 0.0007 if sym != "XAUUSD" else 2.5
    out_ = []
    px_ = p0
    for i in range(n):
        o_ = px_
        c_ = px_ + rr.uniform(-step, step)
        hi = max(o_, c_) + rr.uniform(0, step * 0.6)
        lo = min(o_, c_) - rr.uniform(0, step * 0.6)
        out_.append(bar(i, o_, hi, lo, c_))
        px_ = c_
    return out_


viol, n_checked, same_path = 0, 0, True
for sym in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD"):
    cw = wiggly(1500, 17, sym)
    pipv = 0.0001 if sym in ("EURUSD", "GBPUSD") else (0.01 if sym == "USDJPY" else 0.1)
    for e in range(10, 1400, 7):
        for d in (1, -1):
            sl_d = (14 if sym != "XAUUSD" else 60) * pipv * (1 + (e % 3))
            base = sim.simulate_trade(cw, e, d, sl_d, 2 * sl_d, sym, costs.get(sym, "normal"), max_hold=60)
            adv = sim.reprice(cw, base, sym, costs.get(sym, "adverse"))
            stress = sim.reprice(cw, base, sym, costs.get(sym, "stress"))
            for b in ("p", "o"):
                n_checked += 1
                if not (stress[f"r_{b}"] <= adv[f"r_{b}"] + 1e-12 <= base[f"r_{b}"] + 2e-12):
                    viol += 1
            same_path = same_path and adv["exit_idx"] == base["exit_idx"] and adv["reason_p"] == base["reason_p"]
check(f"per trade, stress net R <= adverse net R <= normal net R, both bounds ({n_checked} checks, 4 symbols)", viol == 0,
      f"{viol} violations")
check("re-costing keeps the entry bar, exit bar and exit reason identical", same_path)
ident = sim.reprice(wiggly(300, 5), sim.simulate_trade(wiggly(300, 5), 20, 1, 0.002, 0.004, "EURUSD",
                    costs.get("EURUSD", "normal"), max_hold=50), "EURUSD", costs.get("EURUSD", "normal"))
ref = sim.simulate_trade(wiggly(300, 5), 20, 1, 0.002, 0.004, "EURUSD", costs.get("EURUSD", "normal"), max_hold=50)
check("re-costing under the same scenario reproduces the simulated trade", close(ident["r_p"], ref["r_p"])
      and close(ident["r_o"], ref["r_o"]) and close(ident["entry"], ref["entry"]))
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

print("\n[contiguity] an entry fills at the NEXT bar's open, not at a later unrelated one")
gp = flat(40)
for i, b in enumerate(gp):
    b["time"] = T0 + i * 3600 + (8 * 3600 if i > 10 else 0)             # eight hours missing after bar 10
check("contiguous bars are recognised", sim.contiguous(gp, 5, 3600) and not sim.contiguous(gp, 10, 3600))
t_gap = sim.run_signals(gp, [(10, +1, 0.0004), (20, +1, 0.0004)], "EURUSD", C2, max_hold=5, bar_seconds=3600)
check("a signal followed by a data gap or weekend is skipped, and counted",
      [t["sig_i"] for t in t_gap] == [20] and sim.run_signals.skipped_gap == 1, str([t["sig_i"] for t in t_gap]))
t_nogap = sim.run_signals(gp, [(10, +1, 0.0004)], "EURUSD", C2, max_hold=5)
check("without the rule the same signal would have filled at the unrelated later open", len(t_nogap) == 1)
cbg = {sc: costs.get("EURUSD", sc) for sc in costs.SCENARIOS}
atr_g = baseline.atr_series(wiggly(400, 9))
wg = wiggly(400, 9)
for i, b in enumerate(wg):
    b["time"] = T0 + i * 3600 + (8 * 3600 if i > 300 else 0)
og = baseline.outcomes(wg, "EURUSD", cbg, atr_g, 2.5, 5.0, 50, warmup=240, bar_seconds=3600)
check("the random baseline skips the same non-contiguous bar", 300 not in set(og["i"].tolist()) and 299 in set(og["i"].tolist()))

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
cb = {sc: costs.get("EURUSD", sc) for sc in costs.SCENARIOS}
out = baseline.outcomes(rng_cs, "EURUSD", cb, atr, 2.5, 5.0, 50, warmup=240)
check("a random entry is simulated on BOTH sides at every usable bar", set(out["side"].tolist()) == {1, -1}
      and out["i"].size % 2 == 0)
check("both families exist for every scenario and bound",
      all(len(out[f][sc][k]) == out["i"].size for f in ("cs", "exec") for sc in costs.SCENARIOS for k in ("r_p", "r_o")))
check("cost-sensitivity baseline outcomes are monotone in cost, row by row",
      all((out["cs"]["stress"][k] <= out["cs"]["adverse"][k] + 1e-12).all()
          and (out["cs"]["adverse"][k] <= out["cs"]["normal"][k] + 1e-12).all() for k in ("r_p", "r_o")))
code1, lab1 = segments.assign(rng_cs)
pl = baseline.pools(rng_cs, out, code1, lab1)
check("pools are keyed by (side, session, YEAR) and only hold eligible bars",
      all(len(k) == 3 and k[2] in lab1 for k in pl) and all(code1[int(out["i"][r]) + 1] >= 0 for rows in pl.values() for r in rows))
yr_ok = all(lab1[code1[int(out["i"][r]) + 1]] == k[2] for k, rows in pl.items() for r in rows)
check("every pooled bar belongs to its own year, so the baseline samples the same regimes", yr_ok)
yr_vals = {("EURUSD", 1, "London", 2024): np.full(40, 1.0), ("EURUSD", 1, "London", 2025): np.full(40, -1.0)}
dd = baseline.draw_matrices({("EURUSD", 1, "London", 2024): 5}, {k: 40 for k in yr_vals}, "t", 7, 2000)
dist_y = baseline.distribution(dd, yr_vals, {("EURUSD", 1, "London", 2024): 5})
check("baseline mean for a 2024-only strategy is the 2024 value (+1), not a blend with 2025 (-1)", close(dist_y.mean(), 1.0))
need = {("EURUSD", 1, "London", 2025): 7, ("EURUSD", -1, "London", 2025): 5, ("EURUSD", 1, "New York", 2025): 4}
sizes = {("EURUSD", 1, "London", 2025): 50, ("EURUSD", -1, "London", 2025): 50, ("EURUSD", 1, "New York", 2025): 30}
d1 = baseline.draw_matrices(need, sizes, "H1|fvg", 7, n_rand=2000)
d2 = baseline.draw_matrices(need, sizes, "H1|fvg", 7, n_rand=2000)
check("2000 randomizations by default, with the strategy's count per cell",
      all(m.shape == (2000, need[c]) for c, m in d1.items()))
check("same seed, same random entries", all((d1[c] == d2[c]).all() for c in d1))
big = baseline.draw_matrices({**need, ("EURUSD", 1, "London", 2025): 9}, sizes, "H1|fvg", 7, n_rand=2000)
check("a larger count for the same seed extends the same entries (prefix), so scenarios reuse them",
      (big[("EURUSD", 1, "London", 2025)][:, :7] == d1[("EURUSD", 1, "London", 2025)]).all())
other = baseline.draw_matrices(need, sizes, "H1|momentum", 7, n_rand=2000)
check("another strategy draws different entries", not (other[("EURUSD", 1, "London", 2025)] == d1[("EURUSD", 1, "London", 2025)]).all())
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

print("\n[data] H4 on FIXED UTC clock hours, never on groups of rows")
start = dt.datetime(2026, 3, 2, 0, tzinfo=dt.timezone.utc).timestamp()      # a Monday 00:00 UTC
hs = []
for i in range(0, 72):                                                      # three days of hourly bars
    hs.append({"time": start + i * 3600, "open": 1.0 + i * 0.001, "high": 1.0 + i * 0.001 + 0.002,
               "low": 1.0 + i * 0.001 - 0.002, "close": 1.0 + i * 0.001 + 0.0005, "volume": 0.0})
h4 = data.resample(hs, hours=4)
check("72 hourly bars become 18 four-hour bars", len(h4) == 18, str(len(h4)))
check("every H4 bar starts on 00, 04, 08, 12, 16 or 20 UTC", data.is_utc_aligned(h4, 4)
      and {dt.datetime.fromtimestamp(b["time"], dt.timezone.utc).hour for b in h4} == {0, 4, 8, 12, 16, 20})
check("an H4 bar uses the first open, the max high, the min low, the last close",
      close(h4[0]["open"], hs[0]["open"]) and close(h4[0]["high"], max(b["high"] for b in hs[:4]))
      and close(h4[0]["low"], min(b["low"] for b in hs[:4])) and close(h4[0]["close"], hs[3]["close"]))
gapped = [b for i, b in enumerate(hs) if not (22 <= i < 25)]                # three missing hours
h4g = data.resample(gapped, hours=4)
check("a gap in the hourly data does not shift any H4 boundary", data.is_utc_aligned(h4g, 4))
by_time = {b["time"] for b in h4}
check("every H4 bar after the gap sits on the same slot it had without the gap", all(b["time"] in by_time for b in h4g))
rows4 = [{"time": gapped[k]["time"]} for k in range(0, len(gapped) - len(gapped) % 4, 4)]
check("grouping four consecutive rows WOULD misalign after the gap (why it is not done)",
      not all(r["time"] % (4 * 3600) == 0 for r in rows4))
part = [dict(hs[i]) for i in (22, 23)]                                      # a Sunday-open style block: only 22 and 23 UTC
hp = data.resample(part, hours=4)
check("a block with fewer hourly bars stays one shorter bar in its own slot",
      len(hp) == 1 and dt.datetime.fromtimestamp(hp[0]["time"], dt.timezone.utc).hour == 20)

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
rows = [export.row("fvg", "H1", "EURUSD", "execution", "normal", 2026, "kept", "London", "London", t) for t in tr]
path = os.path.join(tmp, "t.csv.gz")
check("all rows are written", export.write(path, rows) == 2)
with gzip.open(path, "rt") as f:
    got = list(csv.DictReader(f))
check("the exit timestamp is present on every row", all(r["exit_time"] for r in got) and "exit_time" in export.COLUMNS)
need_cols = {"symbol", "side", "signal_time", "entry_time", "exit_time", "entry_price", "exit_price_pess", "exit_price_opt",
             "stop_level", "target_level", "exit_reason_pess", "r_gross_pess", "r_net_pess", "r_net_opt", "scenario",
             "ambiguous", "censored", "floor_active", "family", "signal_session", "entry_session"}
check("the required columns exist", need_cols <= set(export.COLUMNS), str(need_cols - set(export.COLUMNS)))

print("\n[sessions] the signal bar and the entry bar are labelled separately")
h20 = dt.datetime(2026, 3, 2, 20, tzinfo=dt.timezone.utc).timestamp()
sc = [{"time": h20 + k * 3600, "open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1, "volume": 0.0} for k in range(6)]
cnt = signals.session_counts(sc, {"s": [(0, 1, 0.001), (1, 1, 0.001)]}, baseline.session_key)["s"]
check("a signal at 20:00 UTC is on an OPEN signal bar (New York) but its entry bar (21:00) is closed",
      cnt["signal_bar_closed"] == 1 and cnt["entry_bar_closed"] == 1 and cnt["signals"] == 2, str(cnt))
check("the 21:00 UTC hour is 'closed' in the one mapping, 20:00 is not",
      baseline.session_key(h20 + 3600) == "closed" and baseline.session_key(h20) != "closed")
from apex import market as _mk  # noqa: E402


class _NoClock:
    @staticmethod
    def now(*a, **k):
        raise AssertionError("the server clock was read")


_saved = _mk.datetime
_mk.datetime = _NoClock
try:
    _ok = baseline.session_key(h20) == "New York"
finally:
    _mk.datetime = _saved
check("the session comes from the bar's timestamp, never from the server clock", _ok)

print("\n[walk-forward] no trade counted twice across windows")
big = wiggly(30000, 3)                                                     # about 3.4 years of hourly bars
for i, b in enumerate(big):
    b["time"] = dt.datetime(2023, 1, 2, tzinfo=dt.timezone.utc).timestamp() + i * 3600
rsig = random.Random(4)
sigs_ = [(i, rsig.choice((1, -1)), 0.0009) for i in range(300, 29900, 37)]
trs = sim.run_signals(big, sigs_, "EURUSD", costs.get("EURUSD", "normal"), max_hold=60)
codeb, labb = segments.assign(big)
kept_ = [t for t in trs if not t["censored"] and codeb[t["entry_idx"]] >= 0]
check("the calendar windows cover several years", len(labb) >= 3, str(labb))
check("every kept trade has exactly one window, and its entry and exit are inside it",
      all(labb[codeb[t["entry_idx"]]] == evaluate_year(t["entry_time"]) == evaluate_year(t["exit_time"]) for t in kept_))
key = [(labb[codeb[t["entry_idx"]]], t["sig_i"]) for t in kept_]
check("no (window, signal) appears twice", len(key) == len(set(key)))
srt = sorted(kept_, key=lambda t: t["entry_idx"])
check("kept trades never overlap in time (one position, one stream)",
      all(srt[k]["exit_idx"] <= srt[k + 1]["entry_idx"] for k in range(len(srt) - 1)))
check("trades dropped at a boundary are counted, not lost",
      len(trs) == len(kept_) + sum(1 for t in trs if t["censored"] or codeb[t["entry_idx"]] < 0))

print("\n[reproducibility] same seed, same numbers")
import random as _r  # noqa: E402
slims = [evaluate.slim(t, "EURUSD", baseline.session_key(t["entry_time"]), evaluate_year(t["entry_time"]),
                       stats.week_key(t["entry_time"]), baseline.session_key(t["signal_time"])) for t in kept_[:120]]
cellv = {}
rg = _r.Random(2)
for c in set(evaluate.cells_of(slims)):
    cellv[c] = np.array([rg.uniform(-1, 2) for _ in range(60)])
cv = {"p": cellv, "o": cellv}
need_ = dict(__import__("collections").Counter(evaluate.cells_of(slims)))
dr = baseline.draw_matrices(need_, {c: 60 for c in cellv}, "x", 7, 2000)
m1 = evaluate.cell_metrics(slims, cv, dr, 2000, 7, "tag")
m2 = evaluate.cell_metrics(slims, cv, baseline.draw_matrices(need_, {c: 60 for c in cellv}, "x", 7, 2000), 2000, 7, "tag")
check("the same inputs and seed reproduce every metric exactly", m1["p"]["mean"] == m2["p"]["mean"]
      and m1["p"]["ci_lo"] == m2["p"]["ci_lo"] and m1["p"]["baseline"] == m2["p"]["baseline"] and m1["o"]["t"] == m2["o"]["t"])
m3 = evaluate.cell_metrics(slims, cv, baseline.draw_matrices(need_, {c: 60 for c in cellv}, "x", 8, 2000), 2000, 8, "tag")
check("another seed gives different draws (the seed is live)", m3["p"]["baseline"] != m1["p"]["baseline"])

print("\n[real files] real signal files and trade files (set A4T_RESEARCH_DATA / _CACHE / _OUT to run)")
_data, _cache, _outd = (os.environ.get(k) for k in ("A4T_RESEARCH_DATA", "A4T_RESEARCH_CACHE", "A4T_RESEARCH_OUT"))
if not (_data and _cache):
    print("  ⏭️  skipped: no real data configured (not a pass; run it with the env vars set)")
else:
    import glob  # noqa: E402
    import pickle  # noqa: E402
    GATED = ("session_breakout", "opening_range")
    closed_gated, total_gated, found = 0, 0, 0
    for tf, hrs in (("H1", 1), ("H4", 4)):
        for sym in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD"):
            cs_ = json.load(open(os.path.join(_data, f"{sym}.json")))
            cs_ = cs_ if hrs == 1 else data.resample(cs_, hrs)
            fs = glob.glob(os.path.join(_cache, f"{tf}_{sym}_development_utc_{len(cs_)}_signals.pkl"))
            if not fs:
                continue
            found += 1
            sg = pickle.load(open(fs[0], "rb"))
            for m in GATED:
                total_gated += len(sg[m])
                closed_gated += sum(1 for i, _, _ in sg[m] if baseline.session_key(cs_[i]["time"]) == "closed")
    check(f"real signal files found for all 8 (timeframe, symbol) pairs", found == 8, str(found))
    check(f"ZERO session_breakout / opening_range signals on a closed SIGNAL bar ({total_gated} signals checked)",
          closed_gated == 0, f"{closed_gated} closed")
    if _outd:
        seen, dups, bad = set(), 0, 0
        for f in glob.glob(os.path.join(_outd, "trades_*.csv.gz")):
            with gzip.open(f, "rt") as fh:
                for r in csv.DictReader(fh):
                    k = (r["strategy"], r["timeframe"], r["symbol"], r["family"], r["scenario"], r["signal_time"])
                    dups += k in seen
                    seen.add(k)
                    bad += (not r["exit_time"]) or r["exit_time"] < r["entry_time"]
        check(f"no duplicate trade across windows in the real trade files ({len(seen)} rows)", dups == 0, f"{dups} duplicates")
        check("every real trade has an exit timestamp not before its entry", bad == 0, f"{bad} bad")

print()
if failures:
    print(f"❌ {len(failures)} CHECK(S) FAILED:")
    for f in failures:
        print("   -", f)
    sys.exit(1)
print("✅ ALL RESEARCH-SIMULATOR CHECKS PASSED.")
