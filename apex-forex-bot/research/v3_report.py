"""The v3 report: plain text tables, every cell shown, nothing hidden."""
import datetime as dt
from statistics import NormalDist

from research import verdict

SHORT = {verdict.CANDIDATE: "CANDIDATE", verdict.NO_ADVANTAGE: "no advantage", verdict.INCONCLUSIVE: "inconclusive",
         verdict.NOT_TESTABLE: "not testable"}


def _f(x, nd=3, sign=True):
    if x is None:
        return "n/a"
    return f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}"


def _pf(x):
    return "n/a" if x is None else f"{x:.2f}"


def _row(c):
    m, p, o = c["decision"], c["decision"]["p"], c["decision"]["o"]
    r1p, r1o = c["risk"]["1%"]["p"], c["risk"]["1%"]["o"]
    return (f"| {c['strategy']} | {c['tf']} | {c['exit']} | {c['n']} | {_f(p['raw'])} / {_f(o['raw'])} | "
            f"{_f(c['variants']['normal|noswap']['r_p'])} | {_pf(r1p['profit_factor'])} / {_pf(r1o['profit_factor'])} | "
            f"{r1p['max_dd_pct']:.1f} / {r1o['max_dd_pct']:.1f} | {r1p['longest_losing_streak']} | "
            f"{_f(p['mean'])} [{_f(p['ci_lo'])}, {_f(p['ci_hi'])}] | {_f(p['t'], 2)} | {m['amb_pct']:.1f} | {SHORT[c['verdict']]} |")


HEAD = ("| strategy | tf | exit | trades | R/trade pess / opt (adverse + swap) | R/trade normal, no swap | profit factor "
        "pess / opt | max DD % (1% risk) pess / opt | longest losing streak | excess over baseline, pess [95% CI] | t | "
        "ambiguous % | verdict |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def render(summary):
    meta, cells = summary["meta"], summary["cells"]
    bar = meta["verdict_bar"]
    out = [f"# Research v3: exits, sizing, swap and new hypotheses", ""]
    out.append(f"**RUN STATUS: {meta['status']}.**" + ("" if meta["status"] == "COMPLETE" else " " + "; ".join(meta["status_reasons"])))
    out += ["", f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC. **EXPLORATORY. Not a clean holdout. Not performance.**", "",
            "## Read this first", "",
            "- The whole 2020-2026 data was inspected many times in earlier work. It is not a clean holdout. A clean one can only "
            "come from data collected after 2026-11-30 (a forward test).",
            "- Everything was written down BEFORE any trade was simulated: `exit_models_prereg.json` and `hypotheses_v3_prereg.json`, "
            "with source hashes. Five exit models, five hypotheses, textbook parameters, no parameter search, each cell tested once.",
            "- Costs, swap and the quote type of the feed are ASSUMPTIONS. Spreads and commissions were NOT collected from the "
            "cTrader demo account (that needs the owner and the broker). Swap values are flat assumed numbers.",
            "- Symbols tested: EURUSD, GBPUSD, USDJPY, XAUUSD. The cross-market check on US30, NAS100, GBPJPY, AUDUSD was NOT done: "
            "no data for them here. The code is symbol-agnostic.",
            "- No volume in the data, so volume-based inputs are not part of the family.",
            "- Decision cell: adverse costs plus the assumed swap, fixed geometry, pooled over symbols, both intrabar bounds.",
            "", "## The bar", "",
            f"- Combos (strategy x timeframe x exit): {meta['combos']}. Cells tested now: {meta['cells_new']} "
            f"(combos x 3 cost scenarios x 2 bounds x swap on/off). Earlier cells counted: {meta['cells_earlier']}. "
            f"Family: {meta['cells_family']}.",
            f"- Bar for the new cells alone {meta['bar_new_only']:.2f}; for the whole family {meta['bar_family']:.2f}. "
            f"The stricter one is used for every verdict: **t >= {bar:.2f}**.", ""]
    ts = [c["decision"]["p"]["t"] for c in cells]
    n_pos2 = sum(1 for t in ts if t > 2)
    exp = len(cells) * (1 - NormalDist().cdf(2.0))
    cnt = {}
    for c in cells:
        cnt[c["verdict"]] = cnt.get(c["verdict"], 0) + 1
    best = max(cells, key=lambda c: c["decision"]["p"]["t"])
    out += ["## Headline", "",
            f"- Verdicts over {len(cells)} cells: " + "; ".join(f"{SHORT[k]} {v}" for k, v in sorted(cnt.items())) + ".",
            f"- Largest t (pessimistic bound): {best['decision']['p']['t']:+.2f} ({best['strategy']} {best['tf']} {best['exit']}, "
            f"excess {best['decision']['p']['mean']:+.3f} R). Bar: {bar:.2f}.",
            f"- Cells with a positive t above 2: {n_pos2}; about {exp:.1f} would be expected by chance alone if cells were independent "
            "(they are not, so this is only a rough guide).", ""]
    out += ["## By exit model (all strategies pooled, n-weighted, adverse + swap, pessimistic bound)", "",
            "| exit | cells | trades | R/trade | R/trade without swap | candidates |\n|---|---|---|---|---|---|"]
    for mname in sorted({c["exit"] for c in cells}):
        cs = [c for c in cells if c["exit"] == mname]
        n = sum(c["n"] for c in cs)
        w = lambda f: (sum(f(c) * c["n"] for c in cs) / n) if n else 0.0                 # noqa: E731
        out.append(f"| {mname} | {len(cs)} | {n} | {_f(w(lambda c: c['decision']['p']['raw']))} | "
                   f"{_f(w(lambda c: c['variants']['adverse|noswap']['r_p']))} | "
                   f"{sum(1 for c in cs if c['verdict'] == verdict.CANDIDATE)} |")
    out += ["", "## Every cell", "", "Sorted by strategy, timeframe, exit. Nothing is left out.", "", HEAD]
    for c in sorted(cells, key=lambda c: (c["strategy"], c["tf"], c["exit"])):
        out.append(_row(c))
    out += ["", "## The nearest to the bar (top 10 by t) and the 5 worst", "", HEAD]
    srt = sorted(cells, key=lambda c: -c["decision"]["p"]["t"])
    for c in srt[:10] + srt[-5:]:
        out.append(_row(c))
    out += ["", "## Swap and cost variants", "",
            "R/trade means, pessimistic bound, per variant. Swap uses ASSUMED per-night pips: "
            "`exit_models_prereg.json` carries the table. Mean nights per trade shows how much holding time there is.", ""]
    ex = max(cells, key=lambda c: c["variants"]["adverse|swap"]["nights_per_trade"])
    out.append(f"- Most overnight holding: {ex['strategy']} {ex['tf']} {ex['exit']} with "
               f"{ex['variants']['adverse|swap']['nights_per_trade']:.2f} weighted nights per trade.")
    out += ["", "## What was not done", "",
            "- Item 1 of the brief (real spreads, commissions and broker-aligned bars from the cTrader demo account) is NOT done.",
            "- US30, NAS100, GBPJPY, AUDUSD: not tested (no data).",
            "- The shadow logger (`research/shadow.py`) exists and is tested but has no live feed attached.", ""]
    return "\n".join(out)
