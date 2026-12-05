"""Step 3b runner: the four pre-registered hypotheses through the SAME pipeline as the
14 earlier strategies (research.run for the trade simulation, research.forward_run for the
forward-return study). Usage (from apex-forex-bot/):

  python3 -m research.hyp_run --data DIR --out DIR [--cache DIR] [--workers 4]

Order of events, on purpose: (1) the pre-registration is written; (2) only then is any trade
simulated. The verdict bar is the bar for the WHOLE family of cells ever tested (the 14
earlier strategies plus these), which is the stricter of the two; run.py and forward_run.py
are pointed at that bar, so no cell is judged against an easier one. Nothing is tuned and
every cell is tested once. A hypothesis that is not defined for a timeframe (H-B on H4)
returns HOLD there and is reported as not defined, never dropped or hidden.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from research import cachekey, costs, hypotheses, holdout, signals, stats, verdict  # noqa: E402

EARLIER_RUN_CELLS = 14 * 2 * len(costs.SCENARIOS) * 2 * 2      # 14 strategies x H1,H4 x 3 scenarios x 2 bounds x 2 families
EARLIER_FORWARD_CELLS = 14 * 2 * 5                              # 14 strategies x H1,H4 x 5 horizons
HORIZONS = 5


def _cells():
    combos = sum(len(v) for v in hypotheses.TIMEFRAMES.values())          # defined hypothesis x timeframe combos
    run_cells = combos * len(costs.SCENARIOS) * 2 * 2
    fwd_cells = combos * HORIZONS
    return combos, run_cells + fwd_cells


def write_preregistration(out_dir):
    """Write the pre-registration file. Called BEFORE any trade is simulated."""
    os.makedirs(out_dir, exist_ok=True)
    combos, cells_new = _cells()
    cells_family = EARLIER_RUN_CELLS + EARLIER_FORWARD_CELLS + cells_new
    bar_new, bar_family = stats.significance_bar(cells_new), stats.significance_bar(cells_family)
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hypotheses.py")
    pre = {"written_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
           "purpose": "step 3b: four new, economically motivated hypotheses, each tested once per cell",
           "hypotheses": {m: {"label": hypotheses.LABELS[m], "definition": hypotheses.DEFINITIONS[m],
                              "timeframes": hypotheses.TIMEFRAMES[m]} for m in hypotheses.HYP_MODES},
           "symbols": ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"],
           "geometry": {"stop_atr": 2.5, "target_atr": 5.0, "floor_pips": 20, "grid_search": False},
           "tuning": "none", "each_cell_tested_once": True,
           "hypotheses_sha256": hashlib.sha256(open(src, "rb").read()).hexdigest(),
           "git": list(cachekey.git_state()),
           "hypothesis_timeframe_combos": combos, "cells_new": cells_new,
           "cells_earlier": EARLIER_RUN_CELLS + EARLIER_FORWARD_CELLS, "cells_family": cells_family,
           "bar_new_only": bar_new, "bar_family": bar_family, "verdict_bar": max(bar_new, bar_family),
           "verdict_bar_note": "the stricter of the two is used for every verdict",
           "run_py_own_count_note": "run.py counts every mode on both timeframes, so its own file shows a larger cell "
                                    "count (it includes hyp_b on H4, which is not defined); its bar is overridden by "
                                    "verdict_bar here",
           "criteria": verdict.PREREGISTERED, "freeze_date": holdout.FREEZE_DATE,
           "clean_holdout": "none: the 2020-2026 data was inspected many times; this is exploratory"}
    path = os.path.join(out_dir, "preregistered_hypotheses.json")
    json.dump(pre, open(path, "w"), indent=1)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", default=None)
    ap.add_argument("--workers", default="4")
    a = ap.parse_args(argv)
    path = write_preregistration(a.out)                      # (1) before anything is simulated
    pre = json.load(open(path))
    signals.ALL_MODES = list(hypotheses.HYP_MODES)           # (2) the same pipeline, other strategies
    bar = pre["verdict_bar"]
    stats.significance_bar = lambda n, floor=3.0, alpha=0.05, _b=bar: _b      # every cell judged against the family bar
    from research import forward_run, run
    common = ["--data", a.data, "--workers", a.workers, "--timeframes", "H1,H4"]
    if a.cache:
        common += ["--cache", a.cache]
    sys.argv = ["research.run"] + common + ["--out", os.path.join(a.out, "sim")]
    code_sim = run.main()
    sys.argv = ["research.forward_run"] + common + ["--out", os.path.join(a.out, "forward")]
    code_fwd = forward_run.main()
    print(f"hypotheses done: sim exit {code_sim}, forward exit {code_fwd}; bar {bar:.2f}")
    return max(code_sim or 0, code_fwd or 0)


if __name__ == "__main__":
    raise SystemExit(main())
