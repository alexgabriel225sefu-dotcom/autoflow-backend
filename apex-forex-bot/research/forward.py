"""Forward returns after a signal: the question that comes BEFORE any exit rule.

If the direction a strategy signals carries no information about the next 1, 3,
6, 12 or 24 bars, a stop and a target cannot create any; tuning them would only
fit noise. This module measures that, with no stop, target or exit optimisation.

Definitions (also written at the top of the report):
  * the strategy reads bar i at its CLOSE; the trade fills at bar i+1's OPEN
    (ask for a BUY, bid for a SELL, mid series, half spread each way, as in sim.py)
  * horizon h: the position is closed at the CLOSE of bar i+h, so h bars are held,
    the entry bar included; the close-out is a market order on the opposite side
    and carries the same slippage as a time-out exit in sim.py
  * R = net P&L / the stop distance the live default would use at entry
    (2.5 x ATR, never inside max(20 pips, 4 x spread)), so it is comparable with
    the simulator. The cost is a share of R PER TRADE (cost price / that stop).
    Also reported in raw ATR units (gross, mid, before costs).
  * the windows of different signals overlap, so signals are NOT independent:
    the overlap is measured and the interval is a week-block bootstrap
  * the baseline is random entries paired per strategy on (symbol, side, session
    of the entry bar, year), same signal count, >= 2000 seeded draws; there is NO
    one-position rule here, because there is no position to block
  * nothing is tuned: horizons, costs and the stop definition are fixed in advance
"""
import zlib
from statistics import NormalDist

import numpy as np

from research import baseline, cachekey, costs, data, holdout, segments, signals, sim, stats, verdict

HORIZONS = (1, 3, 6, 12, 24)
NO_INFO = "no reliable information in the signal direction after modelled costs"
TIMEFRAMES = {"H1": 1, "H4": 4}
SL_MULT = 2.5
CODE_STATUS = {segments.EMBARGO: "embargo", segments.PURGE: "purge", segments.OUTSIDE: "outside"}


def forward_arrays(candles, idx, side, atr, symbol, cost, bar_seconds, horizons=HORIZONS):
    """Forward results for signals at bars `idx` (the bar read at its close), with
    `side` +1/-1 and the ATR known at that bar. NaN where a result does not exist.

    Returns {"ok", "atr_ok", "contig", "horizon_ok", "sl_d", "cost_r",
             "net_r": {h}, "gross_r": {h}, "atr_units": {h}, "span_gap": {h}}."""
    n = len(candles)
    idx = np.asarray(idx, int)
    side = np.asarray(side, int)
    atr = np.asarray(atr, float)
    m = len(idx)
    t = np.array([c["time"] for c in candles], float)
    o = np.array([c["open"] for c in candles], float)
    cl = np.array([c["close"] for c in candles], float)
    maxh = max(horizons)
    e = idx + 1
    inside = (idx >= 0) & (e < n)
    atr_ok = inside & np.isfinite(atr) & (atr > 0)
    ic, ec = np.clip(idx, 0, n - 1), np.clip(e, 0, n - 1)
    contig = inside & ((t[ec] - t[ic]) <= bar_seconds)
    horizon_ok = inside & (idx + maxh < n)
    ok = atr_ok & contig & horizon_ok
    gap = np.zeros(n)
    if n > 1:
        gap[1:] = (t[1:] - t[:-1]) > bar_seconds
    G = np.cumsum(gap)
    out = {"ok": ok, "atr_ok": atr_ok, "contig": contig, "horizon_ok": horizon_ok,
           "sl_d": np.full(m, np.nan), "cost_r": np.full(m, np.nan),
           "net_r": {h: np.full(m, np.nan) for h in horizons}, "gross_r": {h: np.full(m, np.nan) for h in horizons},
           "atr_units": {h: np.full(m, np.nan) for h in horizons}, "span_gap": {h: np.zeros(m, bool) for h in horizons}}
    floor_pips = max(20.0, 4.0 * cost.spread_pips)           # the live loop: never inside 4 x spread or 20 pips
    per_bar = {}
    for k in np.flatnonzero(ok):
        i, d, ek = int(idx[k]), 1 if side[k] > 0 else -1, int(e[k])
        o0 = o[ek]
        hs = costs.price_of(symbol, cost.spread_pips / 2.0, o0)
        slip = costs.price_of(symbol, cost.slippage_pips, o0)
        comm = costs.price_of(symbol, cost.commission_pips, o0)
        key = (i, float(atr[k]))
        sl = per_bar.get(key)
        if sl is None:
            sl = per_bar[key] = sim.stop_distances(float(atr[k]), symbol, o0, SL_MULT, 5.0, floor_pips=floor_pips)[0]
        entry = o0 + d * (hs + slip)
        out["sl_d"][k] = sl
        out["cost_r"][k] = (2 * hs + 2 * slip + comm) / sl
        for h in horizons:
            j = i + h
            fill = cl[j] - d * (hs + slip)                       # market close-out on the opposite side
            out["net_r"][h][k] = ((fill - entry) * d - comm) / sl
            out["gross_r"][h][k] = (cl[j] - o0) * d / sl
            out["atr_units"][h][k] = (cl[j] - o0) * d / float(atr[k])
            out["span_gap"][h][k] = (G[j] - G[ek]) > 0
    return out


def overlap_mean(idx, h):
    """Average number of signals (itself included) whose forward window shares at
    least one bar with a given signal's window, for ONE symbol's signal bars."""
    x = np.sort(np.asarray(idx, int))
    if x.size == 0:
        return 0.0
    lo = np.searchsorted(x, x - h + 1, side="left")
    hi = np.searchsorted(x, x + h - 1, side="right")
    return float((hi - lo).mean())


def simple_draws(pool_rows, counts, values, tag, seed, n_rand=2000, symbol=""):
    """The paired random baseline for ONE symbol, with no one-position rule.

    pool_rows : {cell: row indices} eligible rows of this symbol
    counts    : {cell: the strategy's own signal count in that cell}
    values    : {key: per-row value}   (here one key per horizon)
    Returns {"sums": {key: (n_rand,)}, "n": signals drawn per randomization,
             "raw": same, "unpaired": strategy signals whose cell has no pool}."""
    keys = list(values)
    sums = {k: np.zeros(n_rand) for k in keys}
    drawn, unpaired = 0, 0
    for cell, k in sorted(counts.items(), key=lambda kv: repr(kv[0])):
        if k <= 0:
            continue
        rows = pool_rows.get(cell)
        if rows is None or len(rows) == 0:
            unpaired += int(k)
            continue
        rows = np.asarray(rows)
        rng = np.random.default_rng(zlib.crc32(f"{seed}|{tag}|{symbol}|{cell!r}".encode()) & 0x7FFFFFFF)
        pick = rows[rng.integers(0, len(rows), size=(n_rand, int(k)))]
        for key in keys:
            sums[key] += np.asarray(values[key], float)[pick].sum(axis=1)
        drawn += int(k)
    return {"sums": sums, "n": drawn, "raw": drawn, "unpaired": unpaired}


def pooled_dist(parts, key):
    """Mean result of each randomization over several symbols."""
    num = sum(p["sums"][key] for p in parts)
    den = sum(p["n"] for p in parts)
    return num / max(den, 1)


def classify(m, bar, n_min=verdict.N_MIN):
    """m: n, mean (excess), ci_lo, t, carried. Only the pre-registered vocabulary."""
    if m["n"] < n_min:
        return verdict.INCONCLUSIVE, [f"fewer than {n_min} signals"]
    passes = m["mean"] > 0 and m["ci_lo"] > 0 and m["t"] >= bar
    if passes and m.get("carried"):
        return verdict.INCONCLUSIVE, ["the excess is carried by a single symbol, year or side"]
    if passes:
        return verdict.CANDIDATE, ["excess over the paired baseline passes every pre-registered criterion"]
    return NO_INFO, ["does not pass the pre-registered criteria"]


def cell_bar(n_cells):
    return stats.significance_bar(n_cells)


def expected_naive(n_cells, z=2.0):
    """Cells expected to show a positive t above z by chance alone."""
    return n_cells * (1.0 - NormalDist().cdf(z))


def prepare_data(raw, final_holdout, lock_path):
    """Bars after the freeze date are cut off unless --final-holdout is given
    (then once, with a lock file): the same guard as the simulator."""
    return holdout.prepare(raw, final_holdout, lock_path)


def _cell_of(side, session, year):
    return (int(side), session, year)


def process_symbol(tf, symbol, candles, mode, h_start, cache_dir, registry=None, n_rand=2000, seed=7):
    """One (timeframe, symbol): signals, forward results for every kept signal, the
    paired baseline draws and the exact accounting of every raw signal."""
    info = {}
    hours = TIMEFRAMES[tf]
    if hours != 1:
        candles = data.resample(candles, hours, info=info)
    bs = hours * 3600
    code, labels = segments.assign(candles, mode, h_start)
    if registry is None:
        modes = [m for m in signals.ALL_MODES if signals.testable(m, data.has_volume(candles))[0]]
    else:
        modes = list(registry)
    sigs, errors = None, None
    key = None
    if registry is None and cache_dir:
        key, kparts = cachekey.signal_key(candles, symbol, tf, modes, signals.WINDOW, cachekey.strategy_identity(modes),
                                          cachekey.sources_digest(cachekey.source_files()), cachekey.git_state())
        entry = cachekey.load(cache_dir, tf, symbol, key)
        if entry is not None:
            sigs, errors = entry["signals"], entry["errors"]
    if sigs is None:
        sigs, errors = signals.generate(candles, symbol, modes, timeframe=tf, registry=registry)
        if key is not None:
            cachekey.save(cache_dir, tf, symbol, key, kparts, sigs, errors)
    cost = costs.get(symbol, "normal")
    atr = baseline.atr_series(candles)
    n = len(candles)
    times = np.array([c["time"] for c in candles], float)
    # the pool: a random entry at every bar with a usable ATR, both sides
    bars_i = np.array([i for i in range(signals.WINDOW, n - 1) if np.isfinite(atr[i]) and atr[i] > 0], int)
    p_idx = np.repeat(bars_i, 2)
    p_side = np.tile(np.array([1, -1]), len(bars_i))
    pool = forward_arrays(candles, p_idx, p_side, atr[p_idx], symbol, cost, bs)
    pool_rows, cell_means = {}, {h: {} for h in HORIZONS}
    for r in range(len(p_idx)):
        e = int(p_idx[r]) + 1
        if not pool["ok"][r] or code[e] < 0:
            continue
        pool_rows.setdefault(_cell_of(p_side[r], baseline.session_key(times[e]), labels[code[e]]), []).append(r)
    pool_rows = {k: np.asarray(v) for k, v in pool_rows.items()}
    for h in HORIZONS:
        for k, rr in pool_rows.items():
            cell_means[h][k] = float(pool["net_r"][h][rr].mean())
    out_modes = {}
    for m in modes:
        s = sigs[m]
        idx = np.array([x[0] for x in s], int)
        sd = np.array([x[1] for x in s], int)
        sa = np.array([x[2] for x in s], float)
        fa = forward_arrays(candles, idx, sd, sa, symbol, cost, bs)
        acc = {"raw": len(s), "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "gap": 0, "atr": 0, "end": 0}
        status = []
        for k in range(len(s)):
            e = int(idx[k]) + 1
            if e >= n or not fa["atr_ok"][k]:
                st = "atr"
            elif not fa["contig"][k]:
                st = "gap"
            elif code[e] < 0:
                st = CODE_STATUS[int(code[e])]
            elif not fa["horizon_ok"][k]:
                st = "end"
            else:
                st = "kept"
            status.append(st)
            acc[st] += 1
        kept = np.array([st == "kept" for st in status], bool)
        ki = np.flatnonzero(kept)
        meta = [(int(sd[k]), baseline.session_key(times[idx[k] + 1]), labels[code[idx[k] + 1]]) for k in ki]
        counts = {}
        for c in meta:
            counts[c] = counts.get(c, 0) + 1
        draws = simple_draws(pool_rows, counts, {h: pool["net_r"][h] for h in HORIZONS}, f"{tf}|{m}", seed, n_rand,
                             symbol=symbol)
        rows = []
        for k, st in enumerate(status):
            e = int(idx[k]) + 1
            seg = labels[code[e]] if e < n and code[e] >= 0 else ""
            rows.append([m, tf, symbol, "long" if sd[k] > 0 else "short", st, seg,
                         baseline.session_key(times[idx[k]]), baseline.session_key(times[e]) if e < n else "",
                         float(times[idx[k]]), float(times[e]) if e < n else float("nan")]
                        + [None if status[k] != "kept" else round(float(fa[a][h][k]), 6)
                           for h in HORIZONS for a in ("net_r", "gross_r", "atr_units")])
        out_modes[m] = {
            "accounting": acc, "side": sd[ki], "cells": meta, "symbol": symbol,
            "sig_i": idx[ki], "entry_time": times[idx[ki] + 1],
            "net_r": {h: fa["net_r"][h][ki] for h in HORIZONS}, "gross_r": {h: fa["gross_r"][h][ki] for h in HORIZONS},
            "atr_units": {h: fa["atr_units"][h][ki] for h in HORIZONS},
            "cost_r": fa["cost_r"][ki], "span_gap": {h: fa["span_gap"][h][ki] for h in HORIZONS},
            "overlap": {h: overlap_mean(idx[ki], h) for h in HORIZONS}, "draws": draws, "export": rows}
    return {"tf": tf, "sym": symbol, "bars": n, "first": float(times[0]), "last": float(times[-1]), "errors": errors,
            "resample": info, "modes": out_modes, "cell_means": cell_means,
            "pool_rows": int(sum(len(v) for v in pool_rows.values())), "unpaired": sum(
                v["draws"]["unpaired"] for v in out_modes.values())}
