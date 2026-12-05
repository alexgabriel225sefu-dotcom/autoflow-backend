"""Forward-return study runner. Usage (from apex-forex-bot/):

  python3 -m research.forward_run --data DIR --out DIR [--cache DIR] [--final-holdout]

DIR holds EURUSD.json, GBPUSD.json, USDJPY.json, XAUUSD.json (hourly candles,
epoch seconds UTC). Data is never stored in the repository.

For every testable strategy, on H1 and on H4 (complete bars only, fixed UTC
hours), the result of following each signal for 1, 3, 6, 12 and 24 bars with
no stop, target or exit rule, against random entries paired on symbol, side,
session and year. Nothing is tuned. The definitions and the significance bar
are written to preregistered_forward.json BEFORE any number is computed.
"""
import os

for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
import tempfile  # noqa: E402
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-research-"))

import argparse  # noqa: E402
import csv  # noqa: E402
import datetime as dt  # noqa: E402
import gzip  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import zlib  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402

import numpy as np  # noqa: E402

from research import (baseline, costs, forward, forward_report, holdout, runstatus,  # noqa: E402
                      segments, signals, stats, verdict)

SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
H = forward.HORIZONS
GOLD_DRIFT_YEARS = (2024, 2025, 2026)


def _task(args):
    tf, sym, candles, mode, h_start, cache_dir, n_rand, seed = args
    t0 = time.time()
    r = forward.process_symbol(tf, sym, candles, mode, h_start, cache_dir, n_rand=n_rand, seed=seed)
    r["seconds"] = round(time.time() - t0, 1)
    return r


def _seed(base, *parts):
    return (zlib.crc32("|".join(map(str, parts)).encode()) ^ int(base)) & 0x7FFFFFFF


def _group_means(excess, labels):
    g = {}
    for x, k in zip(excess, labels):
        g.setdefault(str(k), []).append(x)
    return {k: {"n": len(v), "mean": float(np.mean(v))} for k, v in sorted(g.items())}


def aggregate(tf, m, results, bar, n_rand_seed):
    """Pool one strategy on one timeframe over the symbols: one entry per horizon."""
    rs = [r for r in results if r["tf"] == tf]
    parts = [r["modes"][m] for r in rs]
    acc = {k: sum(p["accounting"][k] for p in parts) for k in parts[0]["accounting"]}
    sym = np.concatenate([[p["symbol"]] * len(p["side"]) for p in parts]) if parts else np.array([])
    side = np.concatenate([p["side"] for p in parts])
    cells = [c for p in parts for c in p["cells"]]
    years = np.array([c[2] for c in cells], dtype=object)
    wk = [stats.week_key(t) for p in parts for t in p["entry_time"]]
    cost_r = np.concatenate([p["cost_r"] for p in parts])
    out = {"accounting": acc, "n": int(len(side)), "cost_r_mean": float(cost_r.mean()) if cost_r.size else 0.0,
           "horizons": {}}
    for h in H:
        v = np.concatenate([p["net_r"][h] for p in parts])
        g = np.concatenate([p["gross_r"][h] for p in parts])
        au = np.concatenate([p["atr_units"][h] for p in parts])
        gap = np.concatenate([p["span_gap"][h] for p in parts])
        dist = forward.pooled_dist([p["draws"] for p in parts], h)
        base = baseline.summarize(dist)
        ex = stats.excess_vs_baseline(v, wk, dist, n_boot=len(dist), seed=_seed(n_rand_seed, tf, m, h))
        cm = {s: r["cell_means"][h] for s, r in ((r["sym"], r) for r in rs)}
        cell_mean = np.array([cm[s].get(c, base["mean"]) for s, c in zip(sym, cells)])
        per_trade = v - cell_mean
        carried, why = verdict.carried_by_single(per_trade, list(sym), list(years), list(side))
        ex["carried"] = bool(carried and ex["mean"] > 0)
        ex["n"] = int(len(v))
        label, reasons = forward.classify(ex, bar)
        gold = (sym == "XAUUSD") & (side > 0) & np.isin(years, GOLD_DRIFT_YEARS)
        without_gold = float(per_trade[~gold].mean()) if (~gold).any() else float("nan")
        unadj = ex["ci_lo"] > 0 or ex["ci_hi"] < 0
        cell = {"n": int(len(v)), "net_r_mean": float(v.mean()) if len(v) else 0.0,
                "gross_r_mean": float(g.mean()) if len(g) else 0.0, "atr_units_mean": float(au.mean()) if len(au) else 0.0,
                "win_pct": float(100 * (v > 0).mean()) if len(v) else 0.0, "baseline": base, "excess": ex,
                "verdict": label, "reasons": reasons, "carried_reasons": why, "span_gap_pct": float(100 * gap.mean()) if len(gap) else 0.0,
                "overlap": float(sum(p["overlap"][h] * len(p["side"]) for p in parts) / max(1, len(side))),
                "unadjusted_interval_excludes_zero": bool(unadj), "gold_long_2024_26": {
                    "signals": int(gold.sum()), "excess_without": without_gold,
                    "carried": bool(ex["mean"] > 0 and not np.isnan(without_gold) and without_gold <= 0)}}
        if unadj:
            cell["breakdown"] = {"symbol": _group_means(per_trade, sym), "year": _group_means(per_trade, years),
                                 "side": _group_means(per_trade, ["long" if s > 0 else "short" for s in side])}
        out["horizons"][str(h)] = cell
    return out


def write_signals(path, results):
    cols = ["strategy", "timeframe", "symbol", "side", "status", "segment", "signal_session", "entry_session",
            "signal_time", "entry_time"] + [f"{a}_h{h}" for h in H for a in ("net_r", "gross_r", "atr_units")]
    n = 0
    with gzip.open(path, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in results:
            for m in r["modes"].values():
                for row in m["export"]:
                    row = list(row)
                    for k in (8, 9):
                        row[k] = "" if row[k] != row[k] else dt.datetime.fromtimestamp(row[k], dt.timezone.utc).strftime(
                            "%Y-%m-%d %H:%M:%S")
                    w.writerow(["" if x is None else x for x in row])
                    n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--randomizations", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeframes", default="H1,H4")
    ap.add_argument("--final-holdout", action="store_true")
    ap.add_argument("--lock-file", default=None)
    a = ap.parse_args()
    if a.randomizations < 2000:
        raise SystemExit("at least 2000 randomizations are required")
    tfs = [t for t in a.timeframes.split(",") if t]
    os.makedirs(a.out, exist_ok=True)
    lock = a.lock_file or os.path.join(a.data, "final_holdout.lock")
    modes = [m for m in signals.ALL_MODES if signals.testable(m, False)[0]]
    n_cells = len(modes) * len(tfs) * len(H)
    bar = forward.cell_bar(n_cells)
    prereg = {"written_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "study": "forward returns, no exit rule",
              "horizons_bars": list(H), "cost_scenario": "normal only", "stop_definition_for_R": "2.5 x ATR, floor max(20 pips, 4 x spread)",
              "baseline": "random entries paired on symbol, side, entry-bar session, year; same signal count; no one-position rule; "
                          f">= {a.randomizations} seeded draws", "interval": "week-block bootstrap of the strategy minus the paired baseline",
              "cells_tested": n_cells, "t_bar": bar, "expected_naive_t_gt_2_positive_by_chance": forward.expected_naive(n_cells),
              "categories": [verdict.CANDIDATE, forward.NO_INFO, verdict.INCONCLUSIVE], "min_signals": verdict.N_MIN,
              "carried_by": "any single symbol, calendar year or side (leave-one-out excess > 0); gold longs 2024-2026 reported",
              "embargo_bars": segments.EMBARGO_BARS, "freeze_date": holdout.FREEZE_DATE, "seed": a.seed,
              "tuning": "none: horizons, costs and stop definition fixed in advance"}
    json.dump(prereg, open(os.path.join(a.out, "preregistered_forward.json"), "w"), indent=1)
    raw = {s: json.load(open(os.path.join(a.data, f"{s}.json"))) for s in SYMBOLS}
    prep = forward.prepare_data(raw, a.final_holdout, lock)
    t0 = time.time()
    jobs = [(tf, s, prep["candles"][s], prep["mode"], prep["holdout_start"], a.cache, a.randomizations, a.seed)
            for tf in tfs for s in SYMBOLS]
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(_task, jobs))
    tasks = [{k: r[k] for k in ("tf", "sym", "bars", "first", "last", "errors", "resample", "unpaired", "seconds", "pool_rows")}
             for r in results]
    status, why = runstatus.assess(tasks, [(tf, s) for tf in tfs for s in SYMBOLS])
    cells = {}
    for tf in tfs:
        for m in modes:
            cells[f"{tf}|{m}"] = aggregate(tf, m, results, bar, a.seed)
    nrows = write_signals(os.path.join(a.out, "signals_forward.csv.gz"), results)
    summary = {"meta": {**prereg, "status": status, "status_reasons": why, "mode": prep["mode"],
                        "reserved_bars": prep["reserved"], "timeframes": tfs, "symbols": list(SYMBOLS), "tasks": tasks,
                        "signal_rows": nrows, "not_testable": [m for m in signals.ALL_MODES if m not in modes],
                        "seconds_total": round(time.time() - t0, 1)}, "cells": cells}
    json.dump(summary, open(os.path.join(a.out, "results.json"), "w"), indent=1, default=float)
    open(os.path.join(a.out, "report.md"), "w").write(forward_report.render(summary))
    print(f"done in {summary['meta']['seconds_total']}s -> {a.out}; status {status}")
    for line in why:
        print(f"  {status}: {line}")
    return runstatus.EXIT_CODE[status]


if __name__ == "__main__":
    raise SystemExit(main())
