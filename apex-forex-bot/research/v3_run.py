"""Research v3 runner: five pre-registered exit models x the whole strategy family, with swap,
fixed-risk sizing and risk metrics. Usage (from apex-forex-bot/):

  python3 -m research.v3_run --data DIR --out DIR [--cache DIR] [--workers 4]

Order of events, on purpose: (1) the two pre-registration files are written (definitions, source
hashes, cell count, the family-wise bar); (2) only then is any trade simulated. Nothing is tuned,
every (strategy, timeframe, exit model) cell is tested once, and every cell is reported.

Family = 14 built-in strategies + the four 3b hypotheses (H-A..H-D) + the five v3 hypotheses
(N1..N5), on H1 and H4 where each is defined, under the five exit models (N3 only under its own
exit). The decision cell of each is ADVERSE costs plus the ASSUMED swap, cost-sensitivity family
(geometry fixed from the normal scenario), pooled over the four symbols, both intrabar bounds,
judged by research.verdict.classify against the bar for the WHOLE family ever tested.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from research import (baseline, cachekey, costs, data, evaluate, exits, export, holdout, hypotheses,  # noqa: E402
                      hypotheses_v3 as h3, riskmetrics, runstatus, segments, signals, stats, verdict)
from research.run import _status  # noqa: E402

SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
TIMEFRAMES = {"H1": 1, "H4": 4}
EARLIER_FAMILY_CELLS = 595                    # 336 + 140 (steps 2, 3a) + 119 (3b)
VARIANTS = [(sc, sw) for sc in costs.SCENARIOS for sw in (False, True)]
DECISION = (verdict.DECISION_COST, True)      # adverse costs with the assumed swap
BOUNDS = ("p", "o")
RISK_FRACTIONS = (0.01, 0.005)
OWN = "N3OWN"
HERE = os.path.dirname(os.path.abspath(__file__))


def spec_for(model):
    return h3.OWN_EXIT["n3"] if model == OWN else model


def models_for(strat):
    return [OWN] if strat == "n3" else list(exits.MODELS)


def strategies_for(tf, sym=None):
    """(built-in + H-A..H-D modes, v3 modes) defined for a timeframe (and symbol, if given); volume
    is unavailable in the data, so volume-dependent strategies are not part of the family."""
    a = [m for m in signals.ALL_MODES if signals.testable(m, False)[0]]
    a += [m for m in hypotheses.HYP_MODES if tf in hypotheses.TIMEFRAMES[m]]
    if sym is None:
        b = [m for m in h3.MODES if tf in h3.TIMEFRAMES[m]]
    else:
        b = h3.modes_for(tf, sym)
    return a, b


def combos():
    out = []
    for tf in TIMEFRAMES:
        a, b = strategies_for(tf)
        for s in a + b:
            for m in models_for(s):
                out.append((tf, s, m))
    return out


def counts():
    n = len(combos())
    cells = n * len(costs.SCENARIOS) * 2 * 2            # x bounds x swap on/off
    family = EARLIER_FAMILY_CELLS + cells
    return {"combos": n, "cells_new": cells, "cells_earlier": EARLIER_FAMILY_CELLS, "cells_family": family,
            "bar_new_only": stats.significance_bar(cells), "bar_family": stats.significance_bar(family)}


def _sha(*names):
    h = hashlib.sha256()
    for nm in names:
        h.update(open(os.path.join(HERE, nm), "rb").read())
    return h.hexdigest()


def write_preregistration(out_dir, n_rand, seed):
    """BEFORE any trade is simulated: the two files that fix what will be tested and how it is judged."""
    os.makedirs(out_dir, exist_ok=True)
    c = counts()
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    ex = {"written_utc": now, "purpose": "research v3 item 2: a small fixed set of exit models, sizing and risk metrics",
          "exit_models": {k: {kk: vv for kk, vv in v.items()} for k, v in exits.MODELS.items()},
          "floor": "20 pips or 4 x spread; a floored fixed model keeps its OWN reward-to-risk",
          "no_other_variants": True, "swap": {"values_pips_per_night": exits.SWAP_PIPS_PER_NIGHT, "note": exits.SWAP_NOTE},
          "sizing": {"risk_fractions": list(RISK_FRACTIONS), "compounding": True, "order": "exit time, pooled over symbols",
                     "metrics": ["max drawdown %", "longest losing streak (trades)", "profit factor", "expectancy in R"]},
          "decision_cell": f"{DECISION[0]} costs with the assumed swap, cost-sensitivity family, both intrabar bounds",
          "exits_sha256": _sha("exits.py"), "git": list(cachekey.git_state()), **c,
          "verdict_bar": max(c["bar_new_only"], c["bar_family"]),
          "verdict_bar_note": "the stricter of the two; the whole family ever tested is counted",
          "criteria": verdict.PREREGISTERED, "randomizations": n_rand, "seed": seed,
          "clean_holdout": "none: the 2020-2026 data was inspected many times; exploratory",
          "freeze_date": holdout.FREEZE_DATE}
    hy = {"written_utc": now, "purpose": "research v3 item 3: at most five new hypotheses, tested once per cell",
          "hypotheses": {m: {"label": h3.LABELS[m], "definition": h3.DEFINITIONS[m], "timeframes": h3.TIMEFRAMES[m],
                             "symbols": h3.SYMBOLS_ONLY.get(m, "all"), "own_exit": h3.OWN_EXIT.get(m)} for m in h3.MODES},
          "tuning": "none", "each_cell_tested_once": True, "hypotheses_v3_sha256": _sha("hypotheses_v3.py"),
          "exits_sha256": ex["exits_sha256"], "git": ex["git"], "symbols_tested": list(SYMBOLS),
          "cross_market_check": "NOT DONE: no data for US30, NAS100, GBPJPY or AUDUSD in this environment; the code is "
                                "symbol-agnostic (drop more <SYMBOL>.json files in the data folder and add the symbol's costs)",
          "dst_caveat": "session hours are fixed UTC; real sessions shift by an hour with daylight saving", **c}
    json.dump(ex, open(os.path.join(out_dir, "exit_models_prereg.json"), "w"), indent=1)
    json.dump(hy, open(os.path.join(out_dir, "hypotheses_v3_prereg.json"), "w"), indent=1)
    return ex, hy


def _gen_signals(candles, sym, tf, cache_dir):
    """Signals for the whole family on one (timeframe, symbol), cached; errors merged."""
    a, b = strategies_for(tf, sym)
    sigs, errs = {}, {"bars": 0, "indicator_errors": 0, "strategy_errors": {}, "first_error": {}}
    cached = True
    for group, modes, window, gen in (("a", a, signals.WINDOW, lambda m: signals.generate(candles, sym, m, timeframe=tf)),
                                      ("b", b, max(h3.WINDOWS.values()), lambda m: h3.generate(candles, sym, tf, m))):
        if not modes:
            continue
        key, parts = cachekey.signal_key(candles, sym, tf, modes, window, cachekey.strategy_identity(modes),
                                         cachekey.sources_digest(cachekey.source_files()), cachekey.git_state(), extra=group)
        entry = cachekey.load(cache_dir, tf, sym, key) if cache_dir else None
        if entry is None:
            cached = False
            s, e = gen(modes)
            if cache_dir:
                cachekey.save(cache_dir, tf, sym, key, parts, s, e)
        else:
            s, e = entry["signals"], entry["errors"]
        sigs.update(s)
        errs["bars"] += e.get("bars", 0)
        errs["indicator_errors"] += e.get("indicator_errors", 0)
        for m, n in (e.get("strategy_errors") or {}).items():
            errs["strategy_errors"][m] = errs["strategy_errors"].get(m, 0) + n
        errs["first_error"].update(e.get("first_error") or {})
    return sigs, errs, cached


def _variant_trades(candles, base_trades, sym, bs, code, labels, tf, tag):
    """Kept trades per variant (cost scenario x swap on/off) from normal-cost base trades by
    re-costing (fixed geometry); swap is subtracted in R. Returns (decision slim list, per-variant sums,
    counts, export rows)."""
    cost_by = {sc: costs.get(sym, sc) for sc in costs.SCENARIOS}
    cnt = {"total": len(base_trades), "kept": 0, "embargo": 0, "purge": 0, "outside": 0, "censored": 0}
    sums = {v: [0, 0.0, 0.0, 0.0, 0.0] for v in VARIANTS}          # n, sum r_p, sum r_o, sum gross_p, sum nights
    dec, rows = [], []
    for t in base_trades:
        status, c = _status(t, code)
        cnt[status] += 1
        if status != "kept":
            continue
        nights = exits.nights_charged(t["entry_time"], t["exit_time"], bs)
        sw = exits.swap_cost_r(sym, nights, t["sl_d"], t["ref_price"])
        ss, es = baseline.session_key(t["signal_time"]), baseline.session_key(t["entry_time"])
        year, week = labels[c], stats.week_key(t["entry_time"])
        for sc in costs.SCENARIOS:
            tt = t if sc == "normal" else exits.reprice(candles, t, sym, cost_by[sc])
            for swp in (False, True):
                d = dict(tt)
                if swp:
                    for b in BOUNDS:
                        d[f"r_{b}"] = tt[f"r_{b}"] - sw
                        d[f"cost_r_{b}"] = tt[f"cost_r_{b}"] + sw
                acc = sums[(sc, swp)]
                acc[0] += 1
                acc[1] += d["r_p"]
                acc[2] += d["r_o"]
                acc[3] += d["r_gross_p"]
                acc[4] += nights if swp else 0
                if (sc, swp) == DECISION:
                    s = evaluate.slim(d, sym, es, year, week, ss)
                    s["exit_time"] = t["exit_time"]
                    s["r_p_raw"], s["r_o_raw"] = tt["r_p"], tt["r_o"]
                    dec.append(s)
                    rows.append(export.row(tag, tf, sym, "cost_sens+swap", sc, year, status, ss, es, d))
    cnt["kept"] = len(dec)
    return dec, sums, cnt, rows


def _universe(candles, sym, atr, spec, bs, code, labels, warmup=240):
    """The random-entry universe for one exit model: a trade at EVERY eligible bar, both sides,
    cost-sensitivity values for every variant and both bounds. Entries whose trade would be
    censored are left out, as the strategy trades are."""
    cost_by = {sc: costs.get(sym, sc) for sc in costs.SCENARIOS}
    rows = {"i": [], "side": [], "exit": []}
    vals = {(sc, sw, b): [] for sc, sw in VARIANTS for b in BOUNDS}
    for i in range(warmup, len(candles) - 1):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        e = i + 1
        if not sim_contig(candles, i, bs) or code[e] < 0:
            continue
        for d in (1, -1):
            base = exits.simulate(candles, e, d, a, sym, cost_by["normal"], spec)
            if base["censored"]:
                continue
            sw = exits.swap_cost_r(sym, exits.nights_charged(candles[e]["time"], candles[base["exit_idx"]]["time"], bs),
                                   base["sl_d"], candles[e]["open"])
            rows["i"].append(i)
            rows["side"].append(d)
            rows["exit"].append(base["exit_idx"])
            for sc in costs.SCENARIOS:
                tt = base if sc == "normal" else exits.reprice(candles, base, sym, cost_by[sc])
                for swp in (False, True):
                    for b in BOUNDS:
                        vals[(sc, swp, b)].append(tt[f"r_{b}"] - (sw if swp else 0.0))
    out = {k: np.asarray(v) for k, v in rows.items()}
    out["vals"] = {k: np.asarray(v) for k, v in vals.items()}
    return out


def sim_contig(candles, i, bs):
    return candles[i + 1]["time"] - candles[i]["time"] <= bs


def task(args):
    """One (timeframe, symbol): signals for the whole family, trades per exit model and variant,
    the random-entry universe and paired draws per exit model."""
    tf, sym, raw, mode, h_start, cache_dir, out_dir, n_rand, seed = args
    t0 = time.time()
    candles, info = raw, {}
    if TIMEFRAMES[tf] != 1:
        candles = data.resample(raw, TIMEFRAMES[tf], info=info)
    code, labels = segments.assign(candles, mode, h_start)
    bs = TIMEFRAMES[tf] * 3600
    sigs, errs, cached = _gen_signals(candles, sym, tf, cache_dir)
    atr = baseline.atr_series(candles)
    cost_n = costs.get(sym, "normal")
    cells, seq_all, cell_vals, rows_all, unpaired = {}, {}, {}, [], 0
    models = sorted({m for s in sigs for m in models_for(s)})
    for model in models:
        spec = spec_for(model)
        users = [s for s in sigs if model in models_for(s)]
        out = _universe(candles, sym, atr, spec, bs, code, labels)
        pool_rows = baseline.pools(candles, out, code, labels)
        sym_pool = {(sym,) + cell: rr for cell, rr in pool_rows.items()}
        cell_vals[model] = {b: {(sym,) + cell: out["vals"][DECISION + (b,)][rr] for cell, rr in pool_rows.items()}
                            for b in BOUNDS}
        entry_row, exit_row = out["i"] + 1, out["exit"]
        for s in users:
            base = exits.run_signals(candles, sigs[s], sym, cost_n, spec, bar_seconds=bs)
            dec, sums, cnt, rows = _variant_trades(candles, base, sym, bs, code, labels, tf, f"{s}:{model}")
            cells[(s, model)] = {"dec": dec, "sums": sums, "counts": cnt, "gap_skipped": exits.run_signals.skipped_gap}
            rows_all += rows
            raw_cnt, _n = baseline.raw_cell_counts(candles, sigs[s], sym, code, labels, bar_seconds=bs)
            sq = baseline.sequential_draws(sym_pool, raw_cnt, entry_row, exit_row, out["vals"], f"{tf}|{s}|{model}",
                                           seed, n_rand, symbol=sym)
            sq.pop("rows", None)
            seq_all[(s, model)] = sq
            unpaired += sq["unpaired"]
    n_rows = export.write(os.path.join(out_dir, f"trades_{tf}_{sym}.csv.gz"), rows_all)
    return {"tf": tf, "sym": sym, "bars": len(candles), "first": candles[0]["time"], "last": candles[-1]["time"],
            "cells": cells, "seq": seq_all, "cell_vals": cell_vals, "errors": errs, "cached_signals": cached,
            "resample": info, "unpaired": unpaired, "trade_rows": n_rows, "segments": labels,
            "signal_counts": {s: len(v) for s, v in sigs.items()}, "seconds": round(time.time() - t0, 1)}


def _pool_cells(results, tf, strat, model, bar, seed):
    rs = [r for r in results if r["tf"] == tf and (strat, model) in r["cells"]]
    if not rs:
        return None
    trades = [t for r in rs for t in r["cells"][(strat, model)]["dec"]]
    counts_ = {k: sum(r["cells"][(strat, model)]["counts"][k] for r in rs)
               for k in ("total", "kept", "embargo", "purge", "outside", "censored")}
    variants = {}
    for v in VARIANTS:
        n = sum(r["cells"][(strat, model)]["sums"][v][0] for r in rs)
        acc = [sum(r["cells"][(strat, model)]["sums"][v][i] for r in rs) for i in range(5)]
        variants[f"{v[0]}|{'swap' if v[1] else 'noswap'}"] = {
            "n": n, "r_p": acc[1] / n if n else 0.0, "r_o": acc[2] / n if n else 0.0, "gross_p": acc[3] / n if n else 0.0,
            "nights_per_trade": acc[4] / n if n else 0.0}
    parts = [r["seq"][(strat, model)] for r in rs]
    vals = {b: {c: a for r in rs for c, a in r["cell_vals"][model][b].items()} for b in BOUNDS}
    dists = {b: baseline.pooled(parts, DECISION + (b,)) for b in BOUNDS}
    base_n = baseline.summarize_counts(sum(p["n"] for p in parts), sum(p["raw"] for p in parts))
    m = evaluate.cell_metrics(trades, vals, dists, base_n, seed, f"{tf}|{strat}|{model}")
    label, reasons = verdict.classify(m["p"], m["o"], bar)
    order = sorted(trades, key=lambda t: t["exit_time"])
    risk = {}
    for frac in RISK_FRACTIONS:
        risk[f"{frac * 100:g}%"] = {b: riskmetrics.equity_stats([t[f"r_{b}"] for t in order], frac) for b in BOUNDS}
    return {"strategy": strat, "tf": tf, "exit": model, "n": len(trades), "counts": counts_, "decision": m,
            "variants": variants, "risk": risk, "verdict": label, "reasons": reasons,
            "gap_skipped": sum(r["cells"][(strat, model)]["gap_skipped"] for r in rs)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--randomizations", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--final-holdout", action="store_true")
    ap.add_argument("--lock-file", default=None)
    a = ap.parse_args()
    if a.randomizations < 2000:
        raise SystemExit("at least 2000 randomizations are required")
    ex, hy = write_preregistration(a.out, a.randomizations, a.seed)                  # (1) BEFORE any trade
    bar = ex["verdict_bar"]
    lock = a.lock_file or os.path.join(a.data, "final_holdout.lock")
    raw = {s: json.load(open(os.path.join(a.data, f"{s}.json"))) for s in SYMBOLS}
    prep = holdout.prepare(raw, a.final_holdout, lock)
    t0 = time.time()
    jobs = [(tf, s, prep["candles"][s], prep["mode"], prep["holdout_start"], a.cache, a.out, a.randomizations, a.seed)
            for tf in TIMEFRAMES for s in SYMBOLS]
    with ProcessPoolExecutor(max_workers=a.workers) as ex_:
        results = list(ex_.map(task, jobs))                                          # (2) only now are trades simulated
    meta_tasks = [{k: r[k] for k in ("tf", "sym", "bars", "first", "last", "seconds", "cached_signals", "errors",
                                     "unpaired", "trade_rows", "segments", "signal_counts", "resample")} for r in results]
    status, reasons = runstatus.assess(meta_tasks, [(tf, s) for tf in TIMEFRAMES for s in SYMBOLS])
    cells = []
    for tf, strat, model in combos():
        c = _pool_cells(results, tf, strat, model, bar, a.seed)
        if c:
            cells.append(c)
    summary = {"meta": {**ex, "tasks": meta_tasks, "status": status, "status_reasons": reasons, "mode": prep["mode"],
                        "reserved_bars": prep["reserved"], "seconds_total": round(time.time() - t0, 1)},
               "hypotheses_prereg": hy, "cells": cells}
    json.dump(summary, open(os.path.join(a.out, "results.json"), "w"), indent=1, default=float)
    from research import v3_report
    open(os.path.join(a.out, "report.md"), "w").write(v3_report.render(summary))
    print(f"done in {summary['meta']['seconds_total']}s -> {a.out}; status {status}; cells {len(cells)}; bar {bar:.2f}")
    for why in reasons:
        print(f"  {status}: {why}")
    return runstatus.EXIT_CODE[status]


if __name__ == "__main__":
    raise SystemExit(main())
