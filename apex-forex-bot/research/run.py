"""Evaluate every strategy on the supplied candles. Usage (from apex-forex-bot/):

  python3 -m research.run --data DIR --out DIR [--cache DIR] [--final-holdout]

DIR holds EURUSD.json, GBPUSD.json, USDJPY.json, XAUUSD.json: lists of
{time (epoch s, UTC), open, high, low, close, volume}. Data is never stored in
the repository.

One configuration, no search: stop 2.5 x ATR, target 5 x ATR (the live default),
three cost scenarios, both intrabar bounds. Nothing is chosen on results.

The pre-registered criteria are written to the output directory BEFORE any trade
is simulated. Bars after the freeze date (2026-11-30) are reserved: they are cut
off unless --final-holdout is given, which writes a lock file and works once.
"""
import os

for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
import tempfile  # noqa: E402
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-research-"))

import argparse  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import pickle  # noqa: E402
import time  # noqa: E402
from collections import Counter  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402

import numpy as np  # noqa: E402

from research import (baseline, costs, data, evaluate, export, holdout, report, segments,  # noqa: E402
                      signals, sim, stats, verdict)

SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
TIMEFRAMES = {"H1": 1, "H4": 4}
SL_MULT, TP_MULT = 2.5, 5.0          # the single pre-registered configuration
STATUS = {segments.EMBARGO: "embargo", segments.PURGE: "purge", segments.OUTSIDE: "outside"}


def task(args):
    """One (timeframe, symbol): signals, trades per scenario, baseline outcomes, trade file."""
    tf, sym, candles, mode, h_start, cache_dir, out_dir = args
    t0 = time.time()
    if TIMEFRAMES[tf] != 1:
        candles = data.resample(candles, TIMEFRAMES[tf])
    code, labels = segments.assign(candles, mode, h_start)
    vol = data.has_volume(candles)
    modes = [m for m in signals.ALL_MODES if signals.testable(m, vol)[0]]
    cp = os.path.join(cache_dir, f"{tf}_{sym}_{mode}_{len(candles)}_signals.pkl") if cache_dir else None
    sigs = pickle.load(open(cp, "rb")) if cp and os.path.exists(cp) else None
    cached = sigs is not None
    if sigs is None:
        sigs = signals.generate(candles, sym, modes, timeframe=tf)
        if cp:
            os.makedirs(cache_dir, exist_ok=True)
            pickle.dump(sigs, open(cp, "wb"))
    atr = baseline.atr_series(candles)
    kept, counts, floors, rows = {m: {} for m in modes}, {m: {} for m in modes}, {m: {} for m in modes}, []
    outs, cell_vals, rand_floor = {}, {}, {}
    pool_rows = None
    for sc in costs.SCENARIOS:
        cost = costs.get(sym, sc)
        for m in modes:
            trades = sim.run_signals(candles, sigs[m], sym, cost, SL_MULT, TP_MULT)
            keep, cnt = [], {"total": len(trades), "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "censored": 0}
            for t in trades:
                c = int(code[t["entry_idx"]])
                if t["censored"]:
                    status = "censored"
                elif c >= 0:
                    status = "kept"
                else:
                    status = STATUS[c]
                cnt[status] += 1
                seg = labels[c] if c >= 0 else ""
                rows.append(export.row(m, tf, sym, sc, seg, status, t))
                if status == "kept":
                    keep.append(evaluate.slim(t, sym, baseline.session_key(t["entry_time"]), labels[c],
                                              stats.week_key(t["entry_time"])))
            kept[m][sc], counts[m][sc] = keep, cnt
            floors[m][sc] = (sum(1 for k in keep if k["floor"]), len(keep))
        out = baseline.outcomes(candles, sym, cost, atr, SL_MULT, TP_MULT)
        if pool_rows is None:
            pool_rows = baseline.pools(candles, out, code)
            first_i = out["i"]
        elif not np.array_equal(first_i, out["i"]):
            raise RuntimeError("random-entry rows differ across cost scenarios")
        cell_vals[sc] = {b: {(sym,) + cell: out[f"r_{b}"][rr] for cell, rr in pool_rows.items()} for b in ("p", "o")}
        elig = np.concatenate(list(pool_rows.values())) if pool_rows else np.array([], int)
        rand_floor[sc] = {"floor_pct": float(100 * out["floor"][elig].mean()) if elig.size else 0.0,
                          "collapse_pct": float(100 * out["floor_wide"][elig].mean()) if elig.size else 0.0,
                          "n": int(elig.size)}
    n_rows = export.write(os.path.join(out_dir, f"trades_{tf}_{sym}.csv.gz"), rows)
    return {"tf": tf, "sym": sym, "bars": len(candles), "first": candles[0]["time"], "last": candles[-1]["time"],
            "volume": vol, "modes": modes, "kept": kept, "counts": counts, "floors": floors, "cell_vals": cell_vals,
            "rand_floor": rand_floor, "segments": labels, "signal_counts": {m: len(v) for m, v in sigs.items()},
            "cached_signals": cached, "trade_rows": n_rows, "seconds": round(time.time() - t0, 1)}


def _merge_counts(rs, m, sc):
    out = {"total": 0, "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "censored": 0}
    for r in rs:
        for k, v in r["counts"][m][sc].items():
            out[k] += v
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--randomizations", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--timeframes", default="H1,H4")
    ap.add_argument("--final-holdout", action="store_true",
                    help="evaluate the reserved bars after 2026-11-30; writes a lock file and works once")
    ap.add_argument("--lock-file", default=None)
    a = ap.parse_args()
    if a.randomizations < 2000:
        raise SystemExit("at least 2000 randomizations are required")
    tfs = [t for t in a.timeframes.split(",") if t]
    os.makedirs(a.out, exist_ok=True)
    lock = a.lock_file or os.path.join(a.data, "final_holdout.lock")

    testable_modes = [m for m in signals.ALL_MODES if signals.testable(m, False)[0]]
    n_cells = len(testable_modes) * len(tfs) * len(costs.SCENARIOS) * 2
    bar = stats.significance_bar(n_cells)
    prereg = {"written_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "criteria": verdict.PREREGISTERED,
              "configuration": {"stop_atr": SL_MULT, "target_atr": TP_MULT, "grid_search": False},
              "cells_tested": n_cells, "bonferroni_z": stats.bonferroni_z(n_cells), "t_bar": bar,
              "randomizations": a.randomizations, "seed": a.seed, "embargo_bars": segments.EMBARGO_BARS,
              "max_hold_bars": segments.MAX_HOLD, "freeze_date": holdout.FREEZE_DATE}
    json.dump(prereg, open(os.path.join(a.out, "preregistered.json"), "w"), indent=1)

    raw = {s: json.load(open(os.path.join(a.data, f"{s}.json"))) for s in SYMBOLS}
    prep = holdout.prepare(raw, a.final_holdout, lock)
    t0 = time.time()
    jobs = [(tf, s, prep["candles"][s], prep["mode"], prep["holdout_start"], a.cache, a.out) for tf in tfs for s in SYMBOLS]
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(task, jobs))

    meta = {**prereg, "timeframes": tfs, "symbols": list(SYMBOLS), "mode": prep["mode"], "reserved_bars": prep["reserved"],
            "lock_file": lock, "tasks": [{k: r[k] for k in ("tf", "sym", "bars", "first", "last", "volume", "seconds",
                                                             "cached_signals", "signal_counts", "trade_rows", "segments")}
                                         for r in results]}
    summary = {"meta": meta, "cells": {}, "floor": {}}
    for tf in tfs:
        rs = [r for r in results if r["tf"] == tf]
        summary["floor"][tf] = {r["sym"]: {sc: {**r["rand_floor"][sc],
                                                "strategy_pct": (100.0 * sum(r["floors"][m][sc][0] for m in r["modes"]) /
                                                                 max(1, sum(r["floors"][m][sc][1] for m in r["modes"]))),
                                                "strategy_n": sum(r["floors"][m][sc][1] for m in r["modes"])}
                                           for sc in costs.SCENARIOS} for r in rs}
        volume = any(r["volume"] for r in rs)
        for m in signals.ALL_MODES:
            ok, why = signals.testable(m, volume)
            if not ok:
                summary["cells"][f"{tf}|{m}"] = {"verdict": verdict.NOT_TESTABLE, "reasons": [why]}
                continue
            trades = {sc: [t for r in rs for t in r["kept"][m][sc]] for sc in costs.SCENARIOS}
            vals = {sc: {b: {c: arr for r in rs for c, arr in r["cell_vals"][sc][b].items()} for b in ("p", "o")}
                    for sc in costs.SCENARIOS}
            need = {}
            for sc in costs.SCENARIOS:
                for c, k in Counter(evaluate.cells_of(trades[sc])).items():
                    need[c] = max(need.get(c, 0), k)
            sizes = {c: len(v) for c, v in vals["normal"]["p"].items()}
            draws = baseline.draw_matrices(need, sizes, f"{tf}|{m}", a.seed, a.randomizations)
            cell = {"scenarios": {}, "counts": {sc: _merge_counts(rs, m, sc) for sc in costs.SCENARIOS}}
            for sc in costs.SCENARIOS:
                cell["scenarios"][sc] = evaluate.cell_metrics(trades[sc], vals[sc], draws, a.randomizations, a.seed,
                                                              f"{tf}|{m}|{sc}")
            dec = cell["scenarios"][verdict.DECISION_COST]
            label, reasons = verdict.classify(dec["p"], dec["o"], bar)
            cell.update({"verdict": label, "reasons": reasons})
            summary["cells"][f"{tf}|{m}"] = cell
    summary["meta"]["seconds_total"] = round(time.time() - t0, 1)
    json.dump(summary, open(os.path.join(a.out, "results.json"), "w"), indent=1, default=float)
    open(os.path.join(a.out, "report.md"), "w").write(report.render(summary))
    print(f"done in {summary['meta']['seconds_total']}s -> {a.out}")


if __name__ == "__main__":
    main()
