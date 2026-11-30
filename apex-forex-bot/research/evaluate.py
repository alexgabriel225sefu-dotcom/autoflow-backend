"""Turn the kept (eligible) trades into the numbers the report and the verdict use."""
import datetime as dt
import zlib

import numpy as np

from research import baseline, stats, verdict

BOUNDS = ("p", "o")          # pessimistic (stop first) / optimistic (target first)


def slim(trade, symbol, session, year, week, sig_session=""):
    """The few fields kept per eligible trade after simulation. `session` is the
    ENTRY bar's session (used to pair the baseline); `sig_session` is the SIGNAL
    bar's session (the bar the strategy decided on)."""
    return {"sym": symbol, "side": trade["dir"], "session": session, "sig_session": sig_session, "year": year,
            "week": week,
            "r_p": trade["r_p"], "r_o": trade["r_o"], "cost_r_p": trade["cost_r_p"], "cost_r_o": trade["cost_r_o"],
            "gross_p": trade["r_gross_p"], "gross_o": trade["r_gross_o"], "amb": bool(trade["amb"]),
            "floor": bool(trade.get("floor_active"))}


def year_of(epoch):
    return dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).year


def _seed(base, *parts):
    return (zlib.crc32("|".join(map(str, parts)).encode()) ^ int(base)) & 0x7FFFFFFF


def cells_of(trades):
    """Baseline pairing cell: symbol, side, entry-bar session AND window (year)."""
    return [(t["sym"], t["side"], t["session"], t["year"]) for t in trades]


def _breakdown(excess, trades):
    out = {}
    for dim, key in (("symbol", "sym"), ("year", "year"), ("side", "side"), ("entry session", "session"),
                     ("signal session", "sig_session")):
        groups = {}
        for x, t in zip(excess, trades):
            groups.setdefault(t[key], []).append(x)
        out[dim] = {str(k): {"n": len(v), "mean": float(np.mean(v))}
                    for k, v in sorted(groups.items(), key=lambda kv: str(kv[0]))}
    return out


def cell_metrics(trades, cell_values, dists, base_counts, seed, tag):
    """trades: kept slim trades pooled over symbols, for ONE cost scenario.
    cell_values: {bound: {cell: array}} baseline outcomes per (symbol, side, session, year),
                 used only for the descriptive per-trade excess.
    dists: {bound: array} the baseline distribution, one mean R per randomization, from the
           one-position paired baseline (research.baseline.sequential_draws), the same accepted
           entries for every scenario and bound.
    base_counts: baseline.summarize_counts(...) of those randomizations."""
    n = len(trades)
    amb = np.array([t["amb"] for t in trades], bool)
    out = {"n": n, "amb_n": int(amb.sum()), "amb_pct": (100.0 * amb.sum() / n) if n else 0.0,
           "floor_pct": (100.0 * np.mean([t["floor"] for t in trades])) if n else 0.0}
    cells, weeks = cells_of(trades), [t["week"] for t in trades]
    for b in BOUNDS:
        if n == 0:
            out[b] = {"n": 0, "mean": 0.0, "ci_lo": 0.0, "ci_hi": 0.0, "se": 0.0, "t": 0.0, "carried": False,
                      "carried_why": [], "mean_excl_amb": 0.0, "raw": 0.0, "gross": 0.0, "cost_r": 0.0,
                      "baseline": {}, "breakdown": {}}
            continue
        r = np.array([t[f"r_{b}"] for t in trades])
        dist = np.asarray(dists[b], float)
        m = stats.excess_vs_baseline(r, weeks, dist, n_boot=len(dist), seed=_seed(seed, tag, b))
        exc = stats.excess_point(r, cells, stats.baseline_means(cell_values[b]))
        carried, why = verdict.carried_by_single(exc, [t["sym"] for t in trades], [t["year"] for t in trades],
                                                 [t["side"] for t in trades])
        keep = ~amb
        m.update({"n": n, "carried": carried, "carried_why": why,
                  "mean_excl_amb": float(exc[keep].mean()) if keep.any() else 0.0,
                  "raw": float(r.mean()), "gross": float(np.mean([t[f"gross_{b}"] for t in trades])),
                  "cost_r": float(np.mean([t[f"cost_r_{b}"] for t in trades])),
                  "baseline": {**baseline.summarize(dist), **base_counts}, "breakdown": _breakdown(exc, trades)})
        out[b] = m
    return out
