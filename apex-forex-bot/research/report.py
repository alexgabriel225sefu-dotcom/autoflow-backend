"""Markdown report from the evaluation summary. Wording is limited to the
pre-registered categories; nothing is described as performance."""
import datetime as dt

from research import costs, signals, verdict


def _f(x, p=3):
    return f"{x:+.{p}f}"


def _date(e):
    return dt.datetime.fromtimestamp(e, dt.timezone.utc).strftime("%Y-%m-%d")


def _header(meta):
    return [
        "# Strategy evaluation: research simulator",
        "",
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
        "- Windows: consecutive, non-overlapping calendar years form ONE out-of-sample stream and every trade is counted once. "
        "No parameter is estimated in any window, so there is no train/test leakage by construction. Boundaries are still "
        "purged: a trade counts only if its whole hold window (<= 200 bars) is inside its window, and the first 200 bars of "
        "every window are embargoed. Trades dropped for that reason are counted below.",
        "- Baseline: for each strategy, >= 2000 randomizations of random entries with the same count per symbol, side and "
        "session (apex.market.session on the entry bar hour), same exit rule. Reported as a distribution (mean, 2.5/97.5 "
        "percentile). The same random entries are reused across cost scenarios and bounds (fixed seed). The interval of the "
        "excess pairs a week-block bootstrap of the strategy with those randomizations.",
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
    return rows + [""]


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
    rows = [f"## {tf}: trades counted, excluded and censored (adverse scenario)", "",
            "Kept = counted. Embargo / purge = dropped at a window boundary. Censored = still open when the data ended.", "",
            "| Strategy | Trades | Kept | Embargo | Purge | Censored |", "|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "counts" in c:
            k = c["counts"]["adverse"]
            rows.append(f"| {m} | {k['total']} | {k['kept']} | {k['embargo']} | {k['purge']} | {k['censored']} |")
    return rows + [""]


def _floor(summary, tf):
    rows = [f"## {tf}: how often the 20-pip floor was active", "",
            "The floor (the larger of 20 pips and 4 x spread) replaces the stop and resets the target to 2x the floor. "
            "'Collapse' = entries where even a 3.5 x ATR stop is under the floor: there, stop multiples 1.5, 2.5 and 3.5 "
            "give identical trades. Only one configuration was run, so nothing collapsed in this run; the numbers are "
            "here for any future grid.", "",
            "| Symbol | Scenario | Random entries at floor % | Strategy trades at floor % | Collapse % (3.5 x ATR) |",
            "|---|---|---|---|---|"]
    for sym, per in summary["floor"].get(tf, {}).items():
        for sc, v in per.items():
            rows.append(f"| {sym} | {sc} | {v['floor_pct']:.1f} | {v['strategy_pct']:.1f} | {v['collapse_pct']:.1f} |")
    return rows + [""]


def _baseline_table(summary, tf):
    rows = [f"## {tf}: baseline distribution (adverse costs; mean R of >= 2000 paired random-entry randomizations)", "",
            "| Strategy | Baseline p: mean [2.5, 97.5] | Strategy mean R p | Baseline o: mean [2.5, 97.5] | Strategy mean R o |",
            "|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "scenarios" in c and c["scenarios"]["adverse"]["n"]:
            d = c["scenarios"]["adverse"]
            bp, bo = d["p"]["baseline"], d["o"]["baseline"]
            rows.append(f"| {m} | {_f(bp['mean'])} [{_f(bp['p2_5'])}, {_f(bp['p97_5'])}] | {_f(d['p']['strategy_mean'])} | "
                        f"{_f(bo['mean'])} [{_f(bo['p2_5'])}, {_f(bo['p97_5'])}] | {_f(d['o']['strategy_mean'])} |")
    return rows + [""]


def _headline(summary, tf):
    rows = [f"## {tf}: headline (pooled over symbols)", "",
            "Raw R = mean R per trade after costs. Excess = over the matched random-entry baseline, adverse costs. "
            "p = pessimistic (stop first), o = optimistic (target first).", "",
            "| Strategy | Verdict | Trades | Ambig. % | Raw R normal p / o | Raw R adverse p / o | Gross R adverse p | "
            "Excess adverse p [95% CI] | Excess adverse o [95% CI] | Carried by (p) |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if not c:
            continue
        if "scenarios" not in c:
            rows.append(f"| {m} | {c['verdict']} | - | - | - | - | - | - | - | - |")
            continue
        n, a, d = c["scenarios"]["normal"], c["scenarios"]["adverse"], c["scenarios"]["adverse"]
        carried = "; ".join(d["p"]["carried_why"][:2]) or "no"
        rows.append(f"| {m} | {c['verdict']} | {d['n']} | {d['amb_pct']:.1f} | {_f(n['p']['raw'])} / {_f(n['o']['raw'])} | "
                    f"{_f(a['p']['raw'])} / {_f(a['o']['raw'])} | {_f(a['p']['gross'])} | {_ci(d['p'])} | {_ci(d['o'])} | {carried} |")
    rows += ["", "Ambiguity effect on expectancy (adverse, raw R, optimistic minus pessimistic):", ""]
    rows.append("| " + " | ".join(["Strategy", "Ambiguous trades", "Ambig. %", "Raw R o - p"]) + " |")
    rows.append("|---|---|---|---|")
    for m in signals.ALL_MODES:
        c = summary["cells"].get(f"{tf}|{m}")
        if c and "scenarios" in c:
            d = c["scenarios"]["adverse"]
            rows.append(f"| {m} | {d['amb_n']} | {d['amb_pct']:.1f} | {_f(d['o']['raw'] - d['p']['raw'])} |")
    return rows + [""]


def _breakdown(summary, tf):
    rows = [f"## {tf}: breakdowns of mean excess R (adverse costs, pessimistic bound; descriptive only)", ""]
    for dim in ("symbol", "year", "side", "session"):
        labels = sorted({k for m in signals.ALL_MODES for k in
                         ((summary["cells"].get(f"{tf}|{m}") or {}).get("scenarios", {}).get("adverse", {})
                          .get("p", {}).get("breakdown", {}).get(dim, {}))}, key=str)
        if not labels:
            continue
        rows += [f"### By {dim}", "", "| Strategy | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
        for m in signals.ALL_MODES:
            c = (summary["cells"].get(f"{tf}|{m}") or {}).get("scenarios")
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
        out += (_headline(summary, tf) + _baseline_table(summary, tf) + _segments(summary, tf)
                + _floor(summary, tf) + _breakdown(summary, tf))
    out += ["## Trade files", "", "Every simulated trade, per cost scenario, with entry and exit timestamps, prices, "
            "stop/target, exit reason, gross and net R for both bounds, ambiguity, censoring and floor flags: "
            + ", ".join(f"`trades_{t['tf']}_{t['sym']}.csv.gz` ({t['trade_rows']} rows)" for t in meta["tasks"]) + ".", ""]
    out += ["## What this does and does not say", "",
            "- A verdict of 'no reliable advantage demonstrated after modelled costs' is not proof of no edge. It says "
            "this test, with these assumptions, found none that survives the pre-registered bar.",
            "- A 'research candidate' would still be research only until it survives a forward test.",
            "- Replace the cost table with broker metadata and demo-collected spread before trusting any marginal result.", ""]
    return "\n".join(out)
