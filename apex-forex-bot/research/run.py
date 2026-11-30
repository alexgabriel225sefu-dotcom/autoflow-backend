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
import time  # noqa: E402
from concurrent.futures import ProcessPoolExecutor  # noqa: E402

import numpy as np  # noqa: E402

from research import (baseline, cachekey, costs, data, evaluate, export, holdout, report,  # noqa: E402
                      runstatus, segments, signals, sim, stats, verdict)

SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
TIMEFRAMES = {"H1": 1, "H4": 4}
SL_MULT, TP_MULT = 2.5, 5.0          # the single pre-registered configuration
STATUS = {segments.EMBARGO: "embargo", segments.PURGE: "purge", segments.OUTSIDE: "outside"}


def _status(t, code):
    c = int(code[t["entry_idx"]])
    if t["censored"]:
        return "censored", c
    return ("kept" if c >= 0 else STATUS[c]), c


def task(args):
    """One (timeframe, symbol): signals, trades per scenario and family, baseline outcomes, trade file."""
    tf, sym, candles, mode, h_start, cache_dir, out_dir, n_rand, seed = args
    t0 = time.time()
    rs_info = {}
    if TIMEFRAMES[tf] != 1:
        candles = data.resample(candles, TIMEFRAMES[tf], info=rs_info)      # fixed UTC clock hours, complete buckets only
    code, labels = segments.assign(candles, mode, h_start)
    vol = data.has_volume(candles)
    modes = [m for m in signals.ALL_MODES if signals.testable(m, vol)[0]]
    key, parts = cachekey.signal_key(candles, sym, tf, modes, signals.WINDOW, cachekey.strategy_identity(modes),
                                     cachekey.sources_digest(cachekey.source_files()), cachekey.git_state())
    entry = cachekey.load(cache_dir, tf, sym, key) if cache_dir else None
    cached = entry is not None
    cache_path = None
    if entry is None:
        sigs, sig_errors = signals.generate(candles, sym, modes, timeframe=tf)
        if cache_dir:
            cache_path = cachekey.save(cache_dir, tf, sym, key, parts, sigs, sig_errors)
    else:
        sigs, sig_errors = entry["signals"], entry["errors"]
        cache_path = cachekey.path_for(cache_dir, tf, sym, key)
    sess_counts = signals.session_counts(candles, sigs, baseline.session_key)
    atr = baseline.atr_series(candles)
    cost_by = {sc: costs.get(sym, sc) for sc in costs.SCENARIOS}
    kept = {m: {"exec": {}, "cs": {}} for m in modes}
    counts, floors, rows = {m: {} for m in modes}, {m: {} for m in modes}, []
    bs = TIMEFRAMES[tf] * 3600
    gap_skipped = {}

    def record(m, fam, label, sc, trades):
        keep, cnt = [], {"total": len(trades), "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "censored": 0}
        for t in trades:
            status, c = _status(t, code)
            cnt[status] += 1
            ss, es = baseline.session_key(t["signal_time"]), baseline.session_key(t["entry_time"])
            rows.append(export.row(m, tf, sym, label, sc, labels[c] if c >= 0 else "", status, ss, es, t))
            if status == "kept":
                keep.append(evaluate.slim(t, sym, es, labels[c], stats.week_key(t["entry_time"]), ss))
        kept[m][fam][sc] = keep
        return cnt

    for m in modes:
        base_trades = sim.run_signals(candles, sigs[m], sym, cost_by["normal"], SL_MULT, TP_MULT, bar_seconds=bs)
        gap_skipped[m] = sim.run_signals.skipped_gap
        counts[m]["exec"] = {}
        for sc in costs.SCENARIOS:
            tr = base_trades if sc == "normal" else sim.run_signals(candles, sigs[m], sym, cost_by[sc], SL_MULT, TP_MULT, bar_seconds=bs)
            counts[m]["exec"][sc] = record(m, "exec", "execution", sc, tr)
            floors[m][sc] = (sum(1 for k in kept[m]["exec"][sc] if k["floor"]), len(kept[m]["exec"][sc]))
        kept[m]["cs"]["normal"] = kept[m]["exec"]["normal"]            # identical by definition
        for sc in ("adverse", "stress"):
            repriced = [sim.reprice(candles, t, sym, cost_by[sc]) for t in base_trades]
            counts[m].setdefault("cs", {})[sc] = record(m, "cs", "cost_sens", sc, repriced)
        counts[m]["cs"]["normal"] = counts[m]["exec"]["normal"]
    out = baseline.outcomes(candles, sym, cost_by, atr, SL_MULT, TP_MULT, bar_seconds=bs)
    pool_rows = baseline.pools(candles, out, code, labels)
    cell_vals = {f: {sc: {b: {(sym,) + cell: out[f][sc][f"r_{b}"][rr] for cell, rr in pool_rows.items()}
                          for b in ("p", "o")} for sc in costs.SCENARIOS} for f in ("cs", "exec")}
    sym_pool = {(sym,) + cell: rr for cell, rr in pool_rows.items()}
    vkeys = {(f, sc, b): out[f][sc][f"r_{b}"] for f in ("cs", "exec") for sc in costs.SCENARIOS for b in ("p", "o")}
    entry_row, exit_row = out["i"] + 1, out["exit"]
    seq, unpaired = {}, 0
    for m in modes:
        raw_cnt, _n = baseline.raw_cell_counts(candles, sigs[m], sym, code, labels, bar_seconds=bs)
        seq[m] = baseline.sequential_draws(sym_pool, raw_cnt, entry_row, exit_row, vkeys, f"{tf}|{m}", seed, n_rand,
                                           symbol=sym)
        seq[m].pop("rows", None)
        unpaired += seq[m]["unpaired"]
    elig = np.concatenate(list(pool_rows.values())) if pool_rows else np.array([], int)
    rand_floor = {sc: {"floor_pct": float(100 * out["floor"][sc][elig].mean()) if elig.size else 0.0,
                       "collapse_pct": float(100 * out["floor_wide"][elig].mean()) if elig.size else 0.0,
                       "n": int(elig.size)} for sc in costs.SCENARIOS}
    n_rows = export.write(os.path.join(out_dir, f"trades_{tf}_{sym}.csv.gz"), rows)
    return {"tf": tf, "sym": sym, "bars": len(candles), "first": candles[0]["time"], "last": candles[-1]["time"],
            "volume": vol, "modes": modes, "kept": kept, "counts": counts, "floors": floors, "cell_vals": cell_vals,
            "rand_floor": rand_floor, "segments": labels, "signal_counts": {m: len(v) for m, v in sigs.items()},
            "session_counts": sess_counts, "gap_skipped": gap_skipped, "aligned_utc": (data.is_utc_aligned(candles, TIMEFRAMES[tf])
                                                           if TIMEFRAMES[tf] > 1 else True),
            "cached_signals": cached, "cache_key": key, "cache_path": cache_path, "errors": sig_errors,
            "resample": rs_info, "unpaired": unpaired, "seq": seq, "trade_rows": n_rows,
            "seconds": round(time.time() - t0, 1)}


def _merge_counts(rs, m, family, sc):
    out = {"total": 0, "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "censored": 0}
    for r in rs:
        for k, v in r["counts"][m][family][sc].items():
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
    n_cells = len(testable_modes) * len(tfs) * len(costs.SCENARIOS) * 2 * 2     # x bounds x families (cost sensitivity, execution)
    bar = stats.significance_bar(n_cells)
    prereg = {"written_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "criteria": verdict.PREREGISTERED,
              "configuration": {"stop_atr": SL_MULT, "target_atr": TP_MULT, "grid_search": False},
              "cells_tested": n_cells, "bonferroni_z": stats.bonferroni_z(n_cells), "t_bar": bar,
              "randomizations": a.randomizations, "seed": a.seed, "embargo_bars": segments.EMBARGO_BARS,
              "max_hold_bars": segments.MAX_HOLD, "freeze_date": holdout.FREEZE_DATE, "h4_alignment": data.ALIGNMENT,
              "baseline_pairing": "symbol, side, entry-bar session, walk-forward window (calendar year); "
                                  "same raw signal count per cell, then the one-position rule per symbol"}
    json.dump(prereg, open(os.path.join(a.out, "preregistered.json"), "w"), indent=1)

    raw = {s: json.load(open(os.path.join(a.data, f"{s}.json"))) for s in SYMBOLS}
    prep = holdout.prepare(raw, a.final_holdout, lock)
    t0 = time.time()
    jobs = [(tf, s, prep["candles"][s], prep["mode"], prep["holdout_start"], a.cache, a.out, a.randomizations, a.seed)
            for tf in tfs for s in SYMBOLS]
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        results = list(ex.map(task, jobs))

    meta = {**prereg, "timeframes": tfs, "symbols": list(SYMBOLS), "mode": prep["mode"], "reserved_bars": prep["reserved"],
            "lock_file": lock, "tasks": [{k: r[k] for k in ("tf", "sym", "bars", "first", "last", "volume", "seconds",
                                                             "cached_signals", "signal_counts", "trade_rows", "segments", "aligned_utc",
                                                             "cache_key", "cache_path", "errors", "resample", "unpaired")}
                                         for r in results]}
    status, status_reasons = runstatus.assess(meta["tasks"], [(tf, s) for tf in tfs for s in SYMBOLS])
    meta["status"], meta["status_reasons"] = status, status_reasons
    summary = {"meta": meta, "cells": {}, "floor": {}, "session_labels": {}}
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
            summary["session_labels"].setdefault(tf, {})[m] = {
                k: sum(r["session_counts"][m][k] for r in rs) for k in ("signals", "signal_bar_closed", "entry_bar_closed")}
            fam_trades = {f: {sc: [t for r in rs for t in r["kept"][m][f][sc]] for sc in costs.SCENARIOS}
                          for f in ("cs", "exec")}
            vals = {f: {sc: {b: {c: arr for r in rs for c, arr in r["cell_vals"][f][sc][b].items()} for b in ("p", "o")}
                        for sc in costs.SCENARIOS} for f in ("cs", "exec")}
            parts = [r["seq"][m] for r in rs]
            base_n = baseline.summarize_counts(sum(p["n"] for p in parts), sum(p["raw"] for p in parts))
            dists = {k: baseline.pooled(parts, k) for k in parts[0]["sums"]}
            cell = {"gap_skipped": sum(r["gap_skipped"][m] for r in rs),
                    "counts": {f: {sc: _merge_counts(rs, m, f, sc) for sc in costs.SCENARIOS} for f in ("cs", "exec")},
                    "closed_kept": {"signal_bar": sum(1 for t in fam_trades["exec"]["normal"] if t["sig_session"] == "closed"),
                                    "entry_bar": sum(1 for t in fam_trades["exec"]["normal"] if t["session"] == "closed"),
                                    "kept": len(fam_trades["exec"]["normal"])}}
            for f in ("cs", "exec"):
                cell[f] = {sc: evaluate.cell_metrics(fam_trades[f][sc], vals[f][sc],
                                                     {b: dists[(f, sc, b)] for b in ("p", "o")}, base_n, a.seed,
                                                     f"{tf}|{m}|{f}|{sc}") for sc in costs.SCENARIOS}
            dec = cell["cs"][verdict.DECISION_COST]
            label, reasons = verdict.classify(dec["p"], dec["o"], bar)
            xdec = cell["exec"][verdict.DECISION_COST]
            xlabel, xreasons = verdict.classify(xdec["p"], xdec["o"], bar)
            cell.update({"verdict": label, "reasons": reasons, "exec_verdict": xlabel, "exec_reasons": xreasons})
            summary["cells"][f"{tf}|{m}"] = cell
    summary["meta"]["seconds_total"] = round(time.time() - t0, 1)
    json.dump(summary, open(os.path.join(a.out, "results.json"), "w"), indent=1, default=float)
    open(os.path.join(a.out, "report.md"), "w").write(report.render(summary))
    print(f"done in {summary['meta']['seconds_total']}s -> {a.out}; status {status}")
    for why in status_reasons:
        print(f"  {status}: {why}")
    return runstatus.EXIT_CODE[status]


if __name__ == "__main__":
    raise SystemExit(main())
