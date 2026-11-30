"""The forward-return report: definitions first, then the numbers, then the limits."""
import datetime as dt

from research import forward, verdict

H = forward.HORIZONS
SHORT = {verdict.CANDIDATE: "CANDIDATE", forward.NO_INFO: "no info", verdict.INCONCLUSIVE: "inconclusive"}


def _date(ep):
    return dt.datetime.fromtimestamp(float(ep), dt.timezone.utc).strftime("%Y-%m-%d")


def _x(c):
    e = c["excess"]
    return f"{e['mean']:+.3f} (t {e['t']:+.1f})"


def render(s):
    meta, cells = s["meta"], s["cells"]
    tfs, bar = meta["timeframes"], meta["t_bar"]
    modes = sorted({k.split("|")[1] for k in cells})
    L = []
    L.append("# Forward returns after a signal: does the direction carry information?")
    L.append("")
    L.append(f"**RUN STATUS: {meta['status']}.**" + (" No exception was raised by the indicators or by any strategy on any bar."
             if meta["status"] == "COMPLETE" else ""))
    for why in meta["status_reasons"]:
        L.append(f"- {why}")
    L.append("")
    L.append("**EXPLORATORY. Not a clean holdout. Not performance. No exit rule is involved.**")
    L.append("")
    L.append("## Definitions, fixed before any number was computed")
    L.append("")
    L.append("- The signal is read at the CLOSE of bar i. The position fills at the OPEN of bar i+1: ask for a BUY, bid for a "
             "SELL (mid series, half spread each way, plus the normal-scenario slippage), as in the simulator.")
    L.append(f"- Horizon h in {list(H)} bars: the position is closed at the CLOSE of bar i+h (h bars held, the entry bar "
             "included), at the opposite side with the same slippage. No stop, no target, no exit optimisation.")
    L.append("- **R** is net P&L divided by the stop distance the live default would use at entry (2.5 x ATR, never inside "
             "max(20 pips, 4 x spread)); the cost is a share of R PER TRADE. **ATR units** is the gross (mid, before costs) "
             "move divided by the ATR.")
    L.append("- Costs: the NORMAL scenario only (an assumption table, `research/costs.py`, not broker data).")
    L.append("- Entry rules as in the simulator: next bar must be contiguous; signals inside the 200-bar embargo or purge "
             "zone of a calendar-year window are excluded; signals with no bar i+24 are excluded. Every exclusion is "
             "counted below.")
    L.append("- Signals are measured independently (no one-position rule). Their forward windows OVERLAP, so they are not "
             "independent observations: the overlap is reported and the interval is a week-block bootstrap.")
    L.append(f"- Baseline: random entries paired on symbol, side, entry-bar session and year, the strategy's own signal "
             f"count, >= 2000 seeded draws. **Excess** = strategy mean R minus the baseline mean R.")
    L.append(f"- Multiple testing: {meta['cells_tested']} cells (strategy x timeframe x horizon). Significance bar "
             f"**t >= {bar:.2f}** (never below 3.0, and Bonferroni above that). Expected by chance, if no strategy has any "
             f"information: **{meta['expected_naive_t_gt_2_positive_by_chance']:.1f}** cells with a positive excess t above 2.")
    L.append("- A cell is a research candidate only if: excess > 0, its 95% interval is above zero, t reaches the bar, "
             "and it is not carried by one symbol, year or side. Fewer than "
             f"{meta['min_signals']} signals is inconclusive. Anything else is '{forward.NO_INFO}'.")
    L.append("- 2025-03..2026-11 has been inspected many times in earlier analysis: this is NOT a clean holdout. Bars after "
             f"{meta['freeze_date']} are reserved (withheld here: {sum(meta['reserved_bars'].values())}).")
    L.append("")
    L.append("## Data and coverage")
    L.append("")
    L.append("| Timeframe | Symbol | Bars | First | Last | H4 buckets dropped (partial) | Pool rows | Seconds |")
    L.append("|---|---|---|---|---|---|---|---|")
    for t in meta["tasks"]:
        dr = (t.get("resample") or {}).get("dropped_partial", "")
        L.append(f"| {t['tf']} | {t['sym']} | {t['bars']} | {_date(t['first'])} | {_date(t['last'])} | {dr} | {t['pool_rows']} | {t['seconds']} |")
    L.append("")
    L.append("No volume in the data: " + ", ".join(meta["not_testable"]) + " not testable (volume is never replaced by a made-up value).")
    L.append("")
    L.append("## Where every raw signal went")
    L.append("")
    for tf in tfs:
        L.append(f"**{tf}**")
        L.append("")
        L.append("| Strategy | raw | kept | embargo | purge | outside | next bar not contiguous | bad ATR | no bar i+24 |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for m in modes:
            a = cells[f"{tf}|{m}"]["accounting"]
            L.append(f"| {m} | {a['raw']} | {a['kept']} | {a['embargo']} | {a['purge']} | {a['outside']} | {a['gap']} | {a['atr']} | {a['end']} |")
        L.append("")
    L.append("## Headline: excess net R over the paired baseline (t), per horizon")
    L.append("")
    for tf in tfs:
        L.append(f"**{tf}** (verdict in brackets: C candidate, n no reliable information, i inconclusive)")
        L.append("")
        L.append("| Strategy | " + " | ".join(f"h={h}" for h in H) + " |")
        L.append("|---|" + "---|" * len(H))
        for m in modes:
            row = []
            for h in H:
                c = cells[f"{tf}|{m}"]["horizons"][str(h)]
                row.append(f"{_x(c)} [{ {verdict.CANDIDATE: 'C', forward.NO_INFO: 'n', verdict.INCONCLUSIVE: 'i'}[c['verdict']] }]")
            L.append(f"| {m} | " + " | ".join(row) + " |")
        L.append("")
    L.append("## Full detail")
    L.append("")
    for tf in tfs:
        L.append(f"**{tf}**")
        L.append("")
        L.append("| Strategy | h | signals | gross R | net R | ATR units | win % | baseline net R [2.5, 97.5] | excess [95% CI] | t | overlap | crosses a feed gap % | verdict |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for m in modes:
            for h in H:
                c = cells[f"{tf}|{m}"]["horizons"][str(h)]
                b, e = c["baseline"], c["excess"]
                L.append(f"| {m} | {h} | {c['n']} | {c['gross_r_mean']:+.3f} | {c['net_r_mean']:+.3f} | {c['atr_units_mean']:+.3f} | "
                         f"{c['win_pct']:.1f} | {b['mean']:+.3f} [{b['p2_5']:+.3f}, {b['p97_5']:+.3f}] | "
                         f"{e['mean']:+.3f} [{e['ci_lo']:+.3f}, {e['ci_hi']:+.3f}] | {e['t']:+.2f} | {c['overlap']:.1f} | "
                         f"{c['span_gap_pct']:.1f} | {SHORT[c['verdict']]} |")
        L.append("")
    flat = [(k, h, c) for k, v in cells.items() for h, c in v["horizons"].items()]
    pos2 = [(k, h, c) for k, h, c in flat if c["excess"]["t"] > 2 and c["excess"]["mean"] > 0]
    neg2 = [(k, h, c) for k, h, c in flat if c["excess"]["t"] < -2]
    passed = [(k, h, c) for k, h, c in flat if c["verdict"] == verdict.CANDIDATE]
    incon = [(k, h, c) for k, h, c in flat if c["verdict"] == verdict.INCONCLUSIVE]
    L.append("## Multiple testing")
    L.append("")
    L.append(f"- Cells tested: {len(flat)}. Significance bar: t >= {bar:.2f}.")
    L.append(f"- Cells that pass the bar and every criterion (research candidates): **{len(passed)}**.")
    L.append(f"- Cells with a positive excess and a naive t above 2: **{len(pos2)}**; expected by chance alone with no "
             f"information anywhere: {meta['expected_naive_t_gt_2_positive_by_chance']:.1f}.")
    L.append(f"- Cells with a NEGATIVE excess and t below -2 (a signal that points the wrong way): **{len(neg2)}**.")
    L.append(f"- Inconclusive cells: {len(incon)}.")
    L.append("")
    if pos2:
        L.append("Cells with a positive excess and naive t above 2 (not significant after the multiple-testing bar):")
        L.append("")
        L.append("| Cell | h | signals | excess | 95% CI | t | gold longs 2024-26 carry it? | without them | carried by symbol/year/side |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for k, h, c in sorted(pos2, key=lambda x: -x[2]["excess"]["t"]):
            g, e = c["gold_long_2024_26"], c["excess"]
            L.append(f"| {k} | {h} | {c['n']} | {e['mean']:+.3f} | [{e['ci_lo']:+.3f}, {e['ci_hi']:+.3f}] | {e['t']:+.2f} | "
                     f"{'YES' if g['carried'] else 'no'} ({g['signals']} signals) | {g['excess_without']:+.3f} | "
                     f"{'YES' if e['carried'] else 'no'} |")
        L.append("")
        L.append("Breakdown of the per-trade excess for those cells (mean excess over the cell-matched baseline):")
        L.append("")
        for k, h, c in sorted(pos2, key=lambda x: -x[2]["excess"]["t"]):
            if "breakdown" not in c:
                continue
            parts = []
            for dim in ("symbol", "year", "side"):
                parts.append(dim + ": " + ", ".join(f"{g}={v['mean']:+.3f} (n={v['n']})" for g, v in c["breakdown"][dim].items()))
            L.append(f"- **{k}, h={h}**: " + "; ".join(parts))
        L.append("")
    if neg2:
        L.append("Cells with a negative excess and t below -2:")
        L.append("")
        L.append("| Cell | h | signals | excess | t |")
        L.append("|---|---|---|---|---|")
        for k, h, c in sorted(neg2, key=lambda x: x[2]["excess"]["t"])[:30]:
            L.append(f"| {k} | {h} | {c['n']} | {c['excess']['mean']:+.3f} | {c['excess']['t']:+.2f} |")
        L.append("")
    L.append("## Limits and what is not verified")
    L.append("")
    L.append("- Costs are assumptions, not broker data; the quote type of the source feed (mid or other) is undocumented.")
    L.append("- Overlapping forward windows make the signals dependent: the week-block bootstrap handles the dependence "
             "in the interval, not the t shown by naive tests.")
    L.append("- The pooled result hides nothing only if the breakdowns above are read: any strategy with an interval "
             "excluding zero is shown per symbol, year and side, and checked for the gold-long drift of 2024-2026.")
    L.append("- H4 bars are built from this feed on fixed UTC hours; they are not the broker's H4 bars.")
    L.append("- Whole data set already inspected many times; a clean holdout can only come from data after the freeze date.")
    L.append("- No volume: volume-dependent strategies untested.")
    return "\n".join(L) + "\n"
