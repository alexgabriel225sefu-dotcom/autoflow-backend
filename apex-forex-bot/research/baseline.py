"""Random-entry baseline, paired to each strategy, as a DISTRIBUTION, under the
SAME one-position rule as the strategy.

A strategy is judged against random entries that use the same exit rule (same
ATR stop and target, same time-out), the same eligible bars and the same
one-position-at-a-time rule, so the comparison removes drift, the exit rule and
the effect of trades blocking each other, and leaves only the entry decision.

Pairing, per strategy. The strategy produced S raw entry signals before the
one-position rule; S_cell of them fall in each cell (symbol, side, session of the
entry bar via apex.market.session, calendar year = walk-forward window). One
randomization:
  1. draws S_cell random candidates, with replacement, from the eligible bars of
     each cell (the same cells, the same raw count);
  2. orders them by entry bar and applies the strategy's own rule: a candidate is
     skipped while an earlier accepted trade is still open (its exit bar is not
     before the candidate's entry bar), per symbol, exactly like sim.run_signals;
  3. its baseline result is the mean R of the trades it accepted.
>= 2000 randomizations give a distribution (mean, 2.5th, 97.5th percentile). The
baseline therefore has its own, random, trade count, which is reported next to
the strategy's.

Like for like:
  * the outcome of a random entry at every eligible bar, on both sides, is
    simulated once per cost scenario and family; a randomization only chooses
  * WHICH candidates are accepted depends on the seed, the strategy's raw cell
    counts and the NORMAL-scenario hold intervals, never on the cost scenario or
    the intrabar bound; every scenario, family and bound is evaluated on the same
    accepted entries
  * the exit bar used for blocking comes from the normal-scenario simulation

ATR is computed from bars up to the signal bar, with the same arithmetic as
apex.indicators.atr (simple mean of the last 14 true ranges).
"""
import bisect
import datetime as dt
import zlib
from collections import Counter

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
    rows = {"i": [], "side": [], "exit": [], "floor_wide": []}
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
            rows["exit"].append(base["exit_idx"])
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


def raw_cell_counts(candles, signals, symbol, code, labels, atr_ok=None, bar_seconds=None):
    """The strategy's RAW entry signals (before the one-position rule) per baseline
    cell (symbol, side, entry-bar session, year), counting only signals the
    baseline could also have drawn: entry bar eligible (inside a walk-forward
    window, outside embargo and purge), next bar contiguous, usable ATR.
    Returns (Counter, n_raw_considered)."""
    from research import sim
    cnt, n = Counter(), 0
    for i, d, a in signals:
        e = i + 1
        if e >= len(candles) or not a or a <= 0:
            continue
        if bar_seconds and not sim.contiguous(candles, i, bar_seconds):
            continue
        if code[e] < 0:
            continue
        cnt[(symbol, int(d), session_key(candles[e]["time"]), labels[code[e]])] += 1
        n += 1
    return cnt, n


def one_position(entries, exits):
    """The strategy's rule on a candidate list SORTED by entry: accept the first,
    then the first candidate whose entry is after the accepted trade's exit, and
    so on. Returns the accepted positions. (sim.run_signals: a signal read on the
    exit bar is allowed because it fills on the NEXT bar, so entry > exit.)"""
    acc, pos, n = [], 0, len(entries)
    while pos < n:
        acc.append(pos)
        pos = bisect.bisect_right(entries, exits[pos], pos + 1)
    return acc


def sequential_draws(pool_rows, counts, entry_idx, exit_idx, values, tag, seed, n_rand=2000, symbol="",
                     batch=250, keep_rows=False):
    """The paired, one-position random-entry baseline for ONE symbol.

    pool_rows : {cell: row indices}  eligible rows of this symbol (cell = (sym, side, session, year))
    counts    : {cell: raw strategy signal count}
    entry_idx, exit_idx : per row, the entry bar and the normal-scenario exit bar
    values    : {key: per-row R array}  evaluated on the same accepted rows (any number of keys)
    Returns {"sums": {key: (n_rand,) sum of R of the accepted trades}, "n": (n_rand,) accepted trade
    count, "raw": candidates drawn per randomization, "unpaired": strategy signals with no pool}."""
    keys = list(values)
    V = np.vstack([np.asarray(values[k], float) for k in keys]) if keys else np.zeros((0, len(entry_idx)))
    entry_idx = np.asarray(entry_idx)
    exit_idx = np.asarray(exit_idx)
    cells, unpaired = [], 0
    for cell, k in sorted(counts.items(), key=lambda kv: repr(kv[0])):
        if k <= 0:
            continue
        rows = pool_rows.get(cell)
        if rows is None or len(rows) == 0:
            unpaired += k
            continue
        cells.append((cell, np.asarray(rows), k))
    sums = np.zeros((len(keys), n_rand))
    n_acc = np.zeros(n_rand, int)
    kept = [] if keep_rows else None
    if not cells:
        return {"sums": {k: sums[j] for j, k in enumerate(keys)}, "n": n_acc, "raw": 0, "unpaired": unpaired,
                "rows": kept}
    cand = []
    for cell, rows, k in cells:
        rng = np.random.default_rng(zlib.crc32(f"{seed}|{tag}|{symbol}|{cell!r}".encode()) & 0x7FFFFFFF)
        cand.append(rows[np.ascontiguousarray(rng.integers(0, len(rows), size=(k, n_rand)).T)])
    cand = np.concatenate(cand, axis=1)                    # (n_rand, raw) candidate row indices
    raw = cand.shape[1]
    for s0 in range(0, n_rand, batch):
        c = cand[s0:s0 + batch]
        e = entry_idx[c]
        order = np.argsort(e, axis=1, kind="stable")
        c = np.take_along_axis(c, order, axis=1)
        e = np.take_along_axis(e, order, axis=1)
        x = exit_idx[c]
        for d in range(c.shape[0]):
            acc = one_position(e[d].tolist(), x[d].tolist())
            r = c[d][acc]
            n_acc[s0 + d] = len(acc)
            if keys:
                sums[:, s0 + d] = V[:, r].sum(axis=1)
            if keep_rows:
                kept.append(r)
    return {"sums": {k: sums[j] for j, k in enumerate(keys)}, "n": n_acc, "raw": raw, "unpaired": unpaired,
            "rows": kept}


def pooled(parts, key):
    """Mean R of each randomization over several symbols: the sum of every symbol's
    accepted R divided by the total accepted count of that randomization."""
    num = sum(p["sums"][key] for p in parts)
    den = sum(p["n"] for p in parts)
    return num / np.maximum(den, 1)


def summarize(dist):
    return {"mean": float(dist.mean()), "p2_5": float(np.percentile(dist, 2.5)),
            "p97_5": float(np.percentile(dist, 97.5)), "n_rand": int(dist.size)}


def summarize_counts(n_acc, raw):
    n = np.asarray(n_acc, float)
    return {"trades_mean": float(n.mean()), "trades_min": int(n.min()), "trades_max": int(n.max()),
            "raw_candidates": int(raw)}
