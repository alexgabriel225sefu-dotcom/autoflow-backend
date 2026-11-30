"""Random-entry baseline, paired to each strategy, as a DISTRIBUTION.

A strategy is judged against random entries that use the same exit rule (same
ATR stop and target, same time-out) and the same eligible bars, so the
comparison removes drift and the exit rule and leaves only the entry decision.

Pairing, per strategy: the same number of entries, per symbol, per side and per
session (apex.market.session on the entry bar's UTC hour; the one existing
mapping, no second definition). For each randomization the baseline draws that
many entries at random from the eligible bars of each (symbol, side, session)
cell, and the baseline result of that randomization is their mean R. Thousands
of randomizations give a distribution (mean, 2.5th and 97.5th percentile), not
one sample.

Like for like:
  * the outcome of a random entry at every eligible bar, on both sides, is
    simulated once per cost scenario; a randomization only picks bars
  * the picked bars depend on a fixed seed and the strategy and cell, NOT on
    the cost scenario or the intrabar bound, so the same random entries are
    reused across scenarios and bounds
  * when scenarios give a cell a different trade count, the smaller draw is a
    prefix of the larger one
Entries are drawn with replacement and independently (no one-position rule):
only the mean matters here.

ATR is computed from bars up to the signal bar, with the same arithmetic as
apex.indicators.atr (simple mean of the last 14 true ranges).
"""
import datetime as dt
import zlib

import numpy as np

from apex import market


def session_key(epoch):
    hour = dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).hour
    active = market.session(hour=hour).get("active") or []
    return "+".join(active) if active else "closed"


def atr_series(candles, period=14):
    """atr[i] uses only bars <= i. NaN until there are `period` true ranges."""
    n = len(candles)
    tr = np.full(n, np.nan)
    for i in range(1, n):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    out = np.full(n, np.nan)
    c = np.cumsum(np.nan_to_num(tr))
    for i in range(period, n):
        out[i] = (c[i] - c[i - period]) / period
    return out


def outcomes(candles, symbol, costs_by_scenario, atr, sl_mult=2.5, tp_mult=5.0, max_hold=200, warmup=240,
             bar_seconds=None):
    """A random entry at EVERY signal bar with a usable ATR, on both sides.

    Two families, kept apart:
      "cs"   COST SENSITIVITY. Geometry (entry, stop, target, exit bar and reason)
             comes from the normal scenario; each scenario only re-costs it.
      "exec" EXECUTION. A full re-simulation per scenario, where the spread may
             change the 4 x spread stop floor and with it the geometry.
    Rows are (signal bar, side); r_p / r_o are the two intrabar bounds."""
    from research import sim
    sc_names = list(costs_by_scenario)
    normal = costs_by_scenario["normal"]
    rows = {"i": [], "side": [], "floor_wide": []}
    floor = {sc: [] for sc in sc_names}
    fam = {f: {sc: {"r_p": [], "r_o": []} for sc in sc_names} for f in ("cs", "exec")}
    for i in range(warmup, len(candles) - 1):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        e = i + 1
        if bar_seconds and not sim.contiguous(candles, i, bar_seconds):
            continue                                   # same rule as the strategy trades
        ref = candles[e]["open"]
        fp = {sc: max(20.0, 4.0 * c.spread_pips) for sc, c in costs_by_scenario.items()}
        fl = {sc: sim.floor_active(a, symbol, ref, sl_mult, fp[sc]) for sc in sc_names}
        fw = sim.floor_active(a, symbol, ref, 3.5, fp["normal"])    # the widest multiple a grid would use
        geo = {sc: sim.stop_distances(a, symbol, ref, sl_mult, tp_mult, floor_pips=fp[sc]) for sc in sc_names}
        for d in (1, -1):
            base = sim.simulate_trade(candles, e, d, geo["normal"][0], geo["normal"][1], symbol, normal, max_hold)
            rows["i"].append(i)
            rows["side"].append(d)
            for sc in sc_names:
                floor[sc].append(fl[sc])
            rows["floor_wide"].append(fw)
            for sc in sc_names:
                t = base if sc == "normal" else sim.reprice(candles, base, symbol, costs_by_scenario[sc])
                fam["cs"][sc]["r_p"].append(t["r_p"])
                fam["cs"][sc]["r_o"].append(t["r_o"])
                x = base if sc == "normal" else sim.simulate_trade(candles, e, d, geo[sc][0], geo[sc][1], symbol,
                                                                   costs_by_scenario[sc], max_hold)
                fam["exec"][sc]["r_p"].append(x["r_p"])
                fam["exec"][sc]["r_o"].append(x["r_o"])
    out = {k: np.asarray(v) for k, v in rows.items()}
    out["floor"] = {sc: np.asarray(v) for sc, v in floor.items()}
    for f in fam:
        out[f] = {sc: {k: np.asarray(v) for k, v in d.items()} for sc, d in fam[f].items()}
    return out


def pools(candles, out, code, labels):
    """Eligible rows grouped by (side, session of the ENTRY bar, window). The window
    (calendar year) is part of the cell, so the baseline samples the same regimes
    as the strategy. Independent of cost scenario and family."""
    groups = {}
    for row, (i, side) in enumerate(zip(out["i"], out["side"])):
        e = int(i) + 1
        if code[e] < 0:
            continue
        groups.setdefault((int(side), session_key(candles[e]["time"]), labels[code[e]]), []).append(row)
    return {k: np.asarray(v) for k, v in groups.items()}


def draw_matrices(need, pool_sizes, tag, seed, n_rand=2000):
    """{cell: int32 matrix (n_rand, count)} of indices into that cell's pool.
    Seeded by (seed, tag, cell) only. `need` is {cell: count}; a larger count
    for the same seed extends the same random entries (prefix property)."""
    out = {}
    for cell, k in sorted(need.items(), key=lambda kv: repr(kv[0])):
        size = pool_sizes.get(cell, 0)
        if k <= 0:
            continue
        if size == 0:
            raise KeyError(f"no eligible bars for cell {cell}")
        rng = np.random.default_rng(zlib.crc32(f"{seed}|{tag}|{cell!r}".encode()) & 0x7FFFFFFF)
        # drawn as (k, n_rand) and transposed: the first k rows are the same whatever the larger k is
        out[cell] = np.ascontiguousarray(rng.integers(0, size, size=(k, n_rand)).T).astype(np.int32)
    return out


def distribution(draws, cell_values, counts):
    """Mean R of each randomization, over exactly `counts` entries per cell."""
    n_total = sum(counts.values())
    some = next(iter(draws.values()))
    acc = np.zeros(some.shape[0])
    for cell, k in counts.items():
        if k <= 0:
            continue
        acc += cell_values[cell][draws[cell][:, :k]].sum(axis=1)
    return acc / n_total


def summarize(dist):
    return {"mean": float(dist.mean()), "p2_5": float(np.percentile(dist, 2.5)),
            "p97_5": float(np.percentile(dist, 97.5)), "n_rand": int(dist.size)}
