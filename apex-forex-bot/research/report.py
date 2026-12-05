"""Markdown report from the evaluation summary. Wording is limited to the
pre-registered categories; nothing is described as performance."""
import datetime as dt

from research import costs, runstatus, signals, verdict


def _f(x, p=3):
    return f"{x:+.{p}f}"


def _date(e):
    return dt.datetime.fromtimestamp(e, dt.timezone.utc).strftime("%Y-%m-%d")


def _banner(meta):
    st = meta.get("status", runstatus.COMPLETE)
    if st == runstatus.COMPLETE:
        return [f"**RUN STATUS: {st}.** No exception was raised by the indicators or by any strategy on any bar.", ""]
    word = ("FAILED: do not use any number below" if st == runstatus.FAILED
            else "INCOMPLETE: results were computed on fewer decisions than the report implies")
    return [f"> **RUN STATUS: {word}.** Exit code {runstatus.EXIT_CODE[st]}.", ">",
            *[f"> - {r}" for r in meta.get("status_reasons", [])], ""]


def _header(meta):
    return [
        "# Strategy evaluation: research simulator",
        "",
        *_banner(meta),
        f"Generated {dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. "
        "**EXPLORATORY. Not a clean holdout. Not performance.**",
        "",
        "## Read this first",
        "",
        "- The 2025-03..2026-11 stretch was inspected many times in earlier analysis. It is no longer a clean "
        "holdout. This whole evaluation is exploratory. A clean holdout must come from data collected after "
        "today, that is, a forward test.",
        "- Candles are treated as MID. The quote type of the source feed (Twelve Data) is not documented. "
        "BUY fills at ask, SELL at bid, spread charged once as half on each side.",
        "- Every cost number is an assumption pending real broker metadata (see the cost table).",
        "- No volume in the data. Volume-dependent strategies are reported as not testable, not run with a made-up value.",
        "- Entries are the strategy's own signals computed as if flat. Exits are a fixed stop, target and time-out. "
        "Not modelled: trailing and break-even, session/news/regime/EV filters of the live loop, the daily-loss stop.",
        "- Stop 2.5 x ATR, target 5 x ATR, 20-pip floor and 4 x spread, as in the live loop. ATR uses bars up to the signal bar.",
        "- Intrabar: a bar touching both stop and target cannot be ordered from OHLC. Both bounds are reported. "
        "No data from another feed is mixed in.",
        "- One configuration (stop 2.5 x ATR, target 5 x ATR, the live default), three cost scenarios, both intrabar bounds. "
        "No grid search; nothing is chosen on results.",
        "- **Two families, never mixed.** (a) COST SENSITIVITY: the geometry (entry, stop and target prices, exit bar and "
        "reason) is fixed from the normal scenario and only the cost changes, so net R can only fall from normal to adverse "
        "to stress; the verdict is taken here. (b) EXECUTION SCENARIOS: a full re-simulation per scenario, where the "
        "spread can change the 4 x spread stop floor (XAUUSD at stress), hence the stop, the hold time and which later "
        "signals are accepted; reported separately and NOT monotone by construction.",
        f"- H4 alignment: {meta['h4_alignment']}. Built from each bar's own timestamp, never from groups of four rows, so a "
        "gap in the hourly data cannot shift a boundary. Only COMPLETE four-hour buckets (all four hourly bars present) are "
        "kept; a partial bucket (Sunday open, Friday close, a hole in the feed) is dropped and counted per symbol in the "
        "Data section. These are H4 bars built from this feed on UTC clock hours: they are NOT the broker's H4 bars (a cTrader "
        "H4 bar may be aligned to the broker's day or time zone), so H4 results cannot be compared bar for bar with the "
        "real cTrader H4 chart.",
        "- Sessions are labelled twice: SIGNAL-bar session (the label of the bar's OPEN time, the bar the strategy read) and "
        "ENTRY-bar session (the next bar, where the fill happens). The strategies read the bar's CLOSE, so the decision "
        "moment is the signal bar's open plus one bar, which is the open of the entry bar. The session gate of "
        "session_breakout / opening_range judges that decision moment: an H1 bar opening at 20:00 UTC is decided at 21:00, "
        "which the mapping calls 'closed', and is held. The baseline is paired on the entry-bar session.",
        "- Windows: consecutive, non-overlapping calendar years form ONE out-of-sample stream and every trade is counted once. "
        "No parameter is estimated in any window, so there is no train/test leakage by construction. Boundaries are still "
        "purged: a trade counts only if its whole hold window (<= 200 bars) is inside its window, and the first 200 bars of "
        "every window are embargoed. Trades dropped for that reason are counted below.",
        "- Baseline: for each strategy, >= 2000 randomizations of random entries. Each draws, per symbol, side, entry-bar "
        "session (apex.market.session on the entry bar hour) and walk-forward window (calendar year), as many random "
        "candidates as the strategy had RAW signals in that cell, then applies the SAME one-position rule as the "
        "strategy (a candidate is skipped while an earlier accepted trade is still open), per symbol. Same exit rule. "
        "Reported as a distribution (mean, 2.5/97.5 percentile) with its own random trade count shown next to the "
        "strategy's. Which entries are accepted is fixed by the seed, the strategy's raw counts and the normal-scenario "
        "hold intervals, so every cost scenario, family and bound is evaluated on the same accepted entries. The interval "
        "of the excess pairs a week-block bootstrap of the strategy with those randomizations.",
        "- Positions still open when the data ends are marked at the last close and counted as censored; they are not "
        "part of any statistic and not silently dropped.",
        "",
        "## Pre-registered criteria (fixed before any result)",
        "",
        *[f"- **{k}**: {v}" if not isinstance(v, list) else f"- **{k}**: " + "; ".join(v)
          for k, v in verdict.PREREGISTERED.items()],
        f"- Cells tested (strategy x timeframe x scenario x bound): **{meta['cells_tested']}**. "
        f"Bonferroni z = {meta['bonferroni_z']:.2f}. **Stated t bar = {meta['t_bar']:.2f}** (never below 3.0).",
        "",
    ]


def _holdout(meta):
    res = ", ".join(f"{k} {v}" for k, v in meta["reserved_bars"].items())
    return ["## Holdout guard", "",
            f"- Freeze date T0 = {meta['freeze_date']}. Every bar up to T0 has been inspected and is NOT a clean holdout.",
            "- Bars after T0 are reserved. They are cut off before anything is computed unless `--final-holdout` is given; "
            "that flag writes a lock file and works exactly once.",
            f"- Mode of this run: **{meta['mode']}**. Reserved bars withheld: {res}. "
            "Today there are no bars after T0, so the guard is a mechanism for future forward data and has not been "
            "exercised on real data.", ""]


def _data_table(meta):
    rows = ["## Data", "", "| TF | Symbol | Bars | From | To | Volume | Seconds |", "|---|---|---|---|---|---|---|"]
    for t in meta["tasks"]:
        rows.append(f"| {t['tf']} | {t['sym']} | {t['bars']} | {_date(t['first'])} | {_date(t['last'])} | "
                    f"{'yes' if t['volume'] else 'no'} | {t['seconds']} |")
    rows += [""]
    h4 = [t for t in meta["tasks"] if t.get("resample")]
    if h4:
        rows += ["H4 buckets built from hourly bars on UTC clock hours (complete buckets only):", "",
                 "| Symbol | Hourly bars | 4h slots | Kept (complete) | Dropped (partial) |", "|---|---|---|---|---|"]
        for t in h4:
            r = t["resample"]
            rows.append(f"| {t['sym']} | {r['in_bars']} | {r['slots']} | {r['kept']} | {r['dropped_partial']} |")
        rows += [""]
    err = [t for t in meta["tasks"] if (t.get("errors") or {}).get("indicator_errors")
           or (t.get("errors") or {}).get("strategy_errors")]
    rows += ["Signal-generation exceptions: " + ("none." if not err else "see the run status banner."), ""]
    return rows


def _cost_table():
    rows = ["## Cost assumptions (pips of each symbol)", "", f"_{costs.PROVENANCE}_", "",
            "| Symbol | Scenario | Spread (full) | Commission (round turn) | Slippage per market fill |", "|---|---|---|---|---|"]
    for sym, per in costs.TABLE.items():
        for sc in costs.SCENARIOS:
            c = per[sc]
            rows.append(f"| {sym} | {sc} | {c.spread_pips} | {c.commission_pips} | {c.slippage_pips} |")
    return rows + [""]


def _ci(m):
    return f"{_f(m['mean'])} [{_f(m['ci_lo'])}, {_f(m['ci_hi'])}] t={m['t']:+.1f}"


def _segments(summary, tf):
    rows = [f"## {tf}: trades counted, excluded and censored (normal scenario geometry)", "",
            "Kept = counted. Embargo / purge = dropped at a window boundary. Censored = still open when the data ended.", "",
            "A signal whose next bar is not contiguous (a weekend, or hourly bars missing from the feed) is skipped: it could "
            "not have filled at that later open. Counted below.", "",
            "| Strategy | Trades | Kept | Embargo | Purge | Censored | Skipped: next bar not contiguous |",
            "|---|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "counts" in c:
            k = c["counts"]["cs"]["normal"]
            rows.append(f"| {m} | {k['total']} | {k['kept']} | {k['embargo']} | {k['purge']} | {k['censored']} | "
                        f"{c.get('gap_skipped', 0)} |")
    return rows + [""]


def _floor(summary, tf):
    rows = [f"## {tf}: how often the 20-pip floor was active", "",
            "The floor (the larger of 20 pips and 4 x spread) replaces the stop and resets the target to 2x the floor. "
            "'Collapse' = entries where even a 3.5 x ATR stop is under the floor: there, stop multiples 1.5, 2.5 and 3.5 "
            "give identical trades. Only one configuration was run, so nothing collapsed in this run; the numbers are "
            "here for any future grid. The floor depends on the scenario only through 4 x spread (XAUUSD at stress).", "",
            "| Symbol | Scenario | Random entries at floor % | Strategy trades at floor % | Collapse % (3.5 x ATR) |",
            "|---|---|---|---|---|"]
    for sym, per in summary["floor"].get(tf, {}).items():
        for sc, v in per.items():
            rows.append(f"| {sym} | {sc} | {v['floor_pct']:.1f} | {v['strategy_pct']:.1f} | {v['collapse_pct']:.1f} |")
    return rows + [""]


def _baseline_table(summary, tf):
    rows = [f"## {tf}: baseline distribution (cost sensitivity, adverse; mean R of >= 2000 randomizations paired on "
            "symbol, side, entry session and year, one-position rule)", "",
            "| Strategy | Baseline p: mean [2.5, 97.5] | Strategy mean R p | Baseline o: mean [2.5, 97.5] | Strategy mean R o "
            "| Strategy trades | Baseline trades (mean, min-max) |",
            "|---|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "cs" in c and c["cs"]["adverse"]["n"]:
            d = c["cs"]["adverse"]
            bp, bo = d["p"]["baseline"], d["o"]["baseline"]
            rows.append(f"| {m} | {_f(bp['mean'])} [{_f(bp['p2_5'])}, {_f(bp['p97_5'])}] | {_f(d['p']['strategy_mean'])} | "
                        f"{_f(bo['mean'])} [{_f(bo['p2_5'])}, {_f(bo['p97_5'])}] | {_f(d['o']['strategy_mean'])} | "
                        f"{d['n']} | {bp['trades_mean']:.0f} ({bp['trades_min']}-{bp['trades_max']}) |")
    return rows + [""]


def _sessions(summary, tf):
    rows = [f"## {tf}: session of the signal bar vs the entry bar", "",
            "Signals = every as-if-flat signal. 'Closed' per apex.market.session. A strategy with a real session gate "
            "(session_breakout, opening_range) judges the DECISION MOMENT, which is the open of the entry bar, so it must have "
            "ZERO kept trades on a closed ENTRY bar. The few raw signals it still shows on a closed entry bar are signals whose "
            "next bar is not contiguous (weekend or feed gap); they are skipped and never become trades. The closed "
            "SIGNAL-bar column labels the bar's open time and is descriptive only.", "",
            "| Strategy | Signals | Closed signal bar | Closed entry bar | Kept trades: closed signal bar | Kept trades: closed entry bar |",
            "|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        sl = summary.get("session_labels", {}).get(tf, {}).get(m)
        if c and sl:
            ck = c["closed_kept"]
            rows.append(f"| {m} | {sl['signals']} | {sl['signal_bar_closed']} | {sl['entry_bar_closed']} | "
                        f"{ck['signal_bar']} | {ck['entry_bar']} |")
    return rows + [""]


def _monotone(summary, tf):
    rows = [f"## {tf}: is net R monotone in cost? (pooled mean raw R, pessimistic bound)", "",
            "| Strategy | Cost sensitivity normal / adverse / stress | Monotone | Execution normal / adverse / stress | Monotone |",
            "|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if not c or "cs" not in c:
            continue
        cells = []
        for f in ("cs", "exec"):
            v = [c[f][sc]["p"]["raw"] for sc in costs.SCENARIOS]
            cells += [" / ".join(_f(x) for x in v), "yes" if v[0] >= v[1] >= v[2] else "**NO**"]
        rows.append(f"| {m} | " + " | ".join(cells) + " |")
    return rows + [""]


def _headline(summary, tf):
    rows = [f"## {tf}: headline, COST SENSITIVITY (pooled over symbols; the verdict is taken here)", "",
            "Raw R = mean R per trade after costs. Excess = over the paired random-entry baseline, adverse costs. "
            "p = pessimistic (stop first), o = optimistic (target first).", "",
            "| Strategy | Verdict | Trades | Ambig. % | Raw R p/o normal | Raw R p/o adverse | Raw R p/o stress | "
            "Excess adverse p [95% CI] | Excess adverse o [95% CI] | Carried by (p) |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if not c:
            continue
        if "cs" not in c:
            rows.append(f"| {m} | {c['verdict']} | - | - | - | - | - | - | - | - |")
            continue
        sc = c["cs"]
        d = sc["adverse"]
        carried = "; ".join(d["p"]["carried_why"][:2]) or "no"
        rr = lambda k: f"{_f(sc[k]['p']['raw'])} / {_f(sc[k]['o']['raw'])}"   # noqa: E731
        rows.append(f"| {m} | {c['verdict']} | {d['n']} | {d['amb_pct']:.2f} | {rr('normal')} | {rr('adverse')} | {rr('stress')} | "
                    f"{_ci(d['p'])} | {_ci(d['o'])} | {carried} |")
    rows += ["", f"## {tf}: EXECUTION SCENARIOS (full re-simulation; spread can change the 4 x spread floor; "
             "informational, not the verdict)", "",
             "| Strategy | Execution verdict | Trades normal / adverse / stress | Raw R p normal / adverse / stress | "
             "Excess adverse p [95% CI] |", "|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "exec" in c:
            ex = c["exec"]
            rows.append(f"| {m} | {c['exec_verdict']} | " + " / ".join(str(ex[k]["n"]) for k in costs.SCENARIOS) + " | "
                        + " / ".join(_f(ex[k]["p"]["raw"]) for k in costs.SCENARIOS) + f" | {_ci(ex['adverse']['p'])} |")
    rows += ["", "Ambiguity (cost sensitivity, adverse): ambiguous trades, share, raw R optimistic minus pessimistic.", "",
             "| Strategy | Ambiguous trades | Ambig. % | Raw R o - p |", "|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "cs" in c:
            d = c["cs"]["adverse"]
            rows.append(f"| {m} | {d['amb_n']} | {d['amb_pct']:.2f} | {_f(d['o']['raw'] - d['p']['raw'])} |")
    return rows + [""]


def _breakdown(summary, tf):
    rows = [f"## {tf}: breakdowns of mean excess R (cost sensitivity, adverse, pessimistic; descriptive only)", ""]
    for dim in ("symbol", "year", "side", "entry session", "signal session"):
        labels = sorted({k for m in signals.ALL_MODES for k in
                         ((summary["cells"].get(f"{tf}|{m}") or {}).get("cs", {}).get("adverse", {})
                          .get("p", {}).get("breakdown", {}).get(dim, {}))}, key=str)
        if not labels:
            continue
        rows += [f"### By {dim}", "", "| Strategy | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
        for m in signals.ALL_MODES:
            c = (summary["cells"].get(f"{tf}|{m}") or {}).get("cs")
            if not c:
                continue
            bd = c["adverse"]["p"].get("breakdown", {}).get(dim, {})
            rows.append(f"| {m} | " + " | ".join(
                (f"{_f(bd[k]['mean'], 2)} ({bd[k]['n']})" if k in bd else "-") for k in labels) + " |")
        rows.append("")
    return rows


def _counts(summary):
    cnt = {}
    for k, c in summary["cells"].items():
        cnt.setdefault(k.split("|")[0], {}).setdefault(c["verdict"], []).append(k.split("|")[1])
    rows = ["## Verdicts", ""]
    for tf, d in cnt.items():
        rows.append(f"**{tf}**")
        for label in verdict.PREREGISTERED["categories"]:
            if label in d:
                rows.append(f"- {label}: {', '.join(d[label])}")
        rows.append("")
    return rows


def render(summary):
    meta = summary["meta"]
    out = _header(meta) + _holdout(meta) + _data_table(meta) + _cost_table() + _counts(summary)
    for tf in meta["timeframes"]:
        out += (_headline(summary, tf) + _monotone(summary, tf) + _baseline_table(summary, tf) + _sessions(summary, tf)
                + _segments(summary, tf) + _floor(summary, tf) + _breakdown(summary, tf))
    out += ["## Trade files", "", "Every simulated trade, per cost scenario, with entry and exit timestamps, prices, "
            "stop/target, exit reason, gross and net R for both bounds, ambiguity, censoring and floor flags: "
            + ", ".join(f"`trades_{t['tf']}_{t['sym']}.csv.gz` ({t['trade_rows']} rows)" for t in meta["tasks"]) + ".", ""]
    out += ["## What this does and does not say", "",
            "- A verdict of 'no reliable advantage demonstrated after modelled costs' is not proof of no edge. It says "
            "this test, with these assumptions, found none that survives the pre-registered bar.",
            "- A 'research candidate' would still be research only until it survives a forward test.",
            "- Replace the cost table with broker metadata and demo-collected spread before trusting any marginal result.", ""]
    return "\n".join(out)
