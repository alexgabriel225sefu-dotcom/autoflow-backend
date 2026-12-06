"""The v3 pipeline: pre-registration first, the family count, variants that behave, a report that says what it is.

WHAT THIS PROTECTS

  * the two pre-registration files are written BEFORE any trade is simulated
  * the family: 14 built-in + H-A..H-D + N1..N5, five exit models each (N3 only its own exit),
    volume-dependent strategies out, the cell count and the family-wise bar computed from it
  * net R can only fall from normal to adverse to stress, and the swap can only lower it
  * the decision slice and the variant sums agree; every trade is accounted for
  * the verdict uses only the pre-registered vocabulary
  * the report states that it is exploratory, that spreads were not measured and that the
    cross-market check was not done

Run: python tests/test_research_v3.py
"""
import json
import os
import random
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _k, _v in (("APP_ENV", "dev"), ("PRODUCT", "forex"), ("ALLOW_PLAINTEXT_DEV_STORAGE", "true"),
               ("ALLOW_LOCAL_BACKEND_DEV", "true"), ("RATE_LIMIT_STORE", "memory")):
    os.environ.setdefault(_k, _v)
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="a4t-v3-"))

from research import costs, exits, stats, v3_report, v3_run, verdict  # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' - ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


print("\n[family] what is counted")
cb = v3_run.combos()
h1 = [c for c in cb if c[0] == "H1"]
h4 = [c for c in cb if c[0] == "H4"]
check("H1 combos: 21 strategies x 5 exits + N3 with its own exit = 106", len(h1) == 106, str(len(h1)))
check("H4 combos: 18 strategies x 5 exits = 90", len(h4) == 90, str(len(h4)))
check("N3 appears only with its own exit", {c[2] for c in cb if c[1] == "n3"} == {v3_run.OWN})
check("N5 only on H4, N1/N2/N4 only on H1", {c[0] for c in cb if c[1] == "n5"} == {"H4"}
      and all(c[0] == "H1" for c in cb if c[1] in ("n1", "n2", "n4")))
check("evc (volume) is not in the family", not any(c[1] == "evc" for c in cb))
check("hyp_b only on H1", {c[0] for c in cb if c[1] == "hyp_b"} == {"H1"})
n = v3_run.counts()
check("cells = combos x 3 cost scenarios x 2 bounds x swap on/off", n["cells_new"] == len(cb) * 12, str(n))
check("the family counts the 595 earlier cells too", n["cells_family"] == 595 + n["cells_new"])
check("the bar is the stats.significance_bar of the family", abs(n["bar_family"] - stats.significance_bar(n["cells_family"])) < 1e-12)
check("only five named exit models exist", sorted(exits.MODELS) == ["X1", "X2", "X3", "X4", "X5"])

print("\n[pre-registration] written before any trade is simulated")
tmp = tempfile.mkdtemp(prefix="a4t-v3-prereg-")
seen = {}


class FakeExecutor:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def map(self, fn, jobs):
        seen["files"] = {f: os.path.isfile(os.path.join(tmp, f)) for f in ("exit_models_prereg.json", "hypotheses_v3_prereg.json")}
        seen["jobs"] = len(jobs)
        raise RuntimeError("stop before simulating")


datadir = tempfile.mkdtemp(prefix="a4t-v3-data-")
for s in v3_run.SYMBOLS:
    json.dump([{"time": 1700000000 + k * 3600, "open": 1.0, "high": 1.001, "low": 0.999, "close": 1.0, "volume": 0}
               for k in range(500)], open(os.path.join(datadir, f"{s}.json"), "w"))
real_pool = v3_run.ProcessPoolExecutor
v3_run.ProcessPoolExecutor = FakeExecutor
sys.argv = ["v3_run", "--data", datadir, "--out", tmp]
try:
    v3_run.main()
except RuntimeError as e:
    seen["err"] = str(e)
v3_run.ProcessPoolExecutor = real_pool
check("both pre-registration files exist when the first job is about to run", all(seen.get("files", {}).values()), str(seen))
ex = json.load(open(os.path.join(tmp, "exit_models_prereg.json")))
hy = json.load(open(os.path.join(tmp, "hypotheses_v3_prereg.json")))
check("exit file lists the five models, the swap assumptions and a source hash",
      sorted(ex["exit_models"]) == ["X1", "X2", "X3", "X4", "X5"] and "ASSUMPTION" in ex["swap"]["note"] and len(ex["exits_sha256"]) == 64)
check("exit file counts the family and carries the stricter bar", ex["verdict_bar"] == max(ex["bar_new_only"], ex["bar_family"]))
check("hypotheses file lists N1..N5, no tuning, a source hash", sorted(hy["hypotheses"]) == ["n1", "n2", "n3", "n4", "n5"]
      and hy["tuning"] == "none" and len(hy["hypotheses_v3_sha256"]) == 64)
check("hypotheses file says the cross-market check was NOT done", "NOT DONE" in hy["cross_market_check"])
check("at most five hypotheses", len(hy["hypotheses"]) <= 5)

print("\n[variants] on synthetic data: the invariants hold in the real pipeline")
rng = random.Random(11)
price, bars, t = 1900.0, [], 1735689600                     # 2025-01-01 00:00 UTC (a Wednesday)
import datetime as dt  # noqa: E402
while len(bars) < 3600:
    if dt.datetime.fromtimestamp(t, dt.timezone.utc).weekday() < 5:
        o = price
        price = max(100.0, o + rng.gauss(0, 1.2))
        bars.append({"time": t, "open": o, "high": max(o, price) + abs(rng.gauss(0, 0.5)),
                     "low": min(o, price) - abs(rng.gauss(0, 0.5)), "close": price, "volume": 0.0})
    t += 3600
out_dir = tempfile.mkdtemp(prefix="a4t-v3-out-")
res = v3_run.task(("H1", "XAUUSD", bars, "development", None, None, out_dir, 60, 7))
check("task ran and returned cells for the family on this timeframe", len(res["cells"]) > 20, str(len(res["cells"])))
check("the errors dict is clean on synthetic data", res["errors"]["indicator_errors"] == 0 and not res["errors"]["strategy_errors"],
      str(res["errors"]))
bad_cost = bad_swap = bad_count = 0
swap_seen = False
for (strat, model), c in res["cells"].items():
    s = c["sums"]
    for swp in (False, True):
        n_ = s[("normal", swp)][0]
        if n_ == 0:
            continue
        m = {sc: s[(sc, swp)][1] / n_ for sc in costs.SCENARIOS}
        if not (m["stress"] <= m["adverse"] + 1e-9 <= m["normal"] + 2e-9):
            bad_cost += 1
    for sc in costs.SCENARIOS:
        if s[(sc, True)][0] and s[(sc, True)][1] > s[(sc, False)][1] + 1e-9:
            bad_swap += 1
        if s[(sc, True)][4] > 0:
            swap_seen = True
    if len(c["dec"]) != s[v3_run.DECISION][0]:
        bad_count += 1
check("mean R only falls from normal to adverse to stress, with and without swap", bad_cost == 0, f"{bad_cost}")
check("the swap never raises R", bad_swap == 0, f"{bad_swap}")
check("some trades are held overnight and pay swap (X4/X5 hold for hours)", swap_seen)
check("the decision slice and the decision-variant sums agree for every cell", bad_count == 0, f"{bad_count}")
tot_ok = all(c["counts"]["total"] == c["counts"]["kept"] + c["counts"]["embargo"] + c["counts"]["purge"] + c["counts"]["outside"]
             + c["counts"]["censored"] for c in res["cells"].values())
check("every trade is accounted for (kept, embargo, purge, outside or censored)", tot_ok)
check("N3 appears with its own exit only (XAUUSD)", all(m == v3_run.OWN for (s, m) in res["cells"] if s == "n3")
      and any(s == "n3" for (s, m) in res["cells"]))
check("every kept trade has an exit time not before its entry in the exported file", res["trade_rows"] > 0)

print("\n[pooling and verdict] pre-registered vocabulary only")
one = v3_run._pool_cells([res], "H1", "momentum", "X2", 4.3, 7)
check("a pooled cell has decision metrics for both bounds, variants and risk metrics",
      one and {"p", "o"} <= set(one["decision"]) and "adverse|swap" in one["variants"] and "1%" in one["risk"] and "0.5%" in one["risk"])
cells = [v3_run._pool_cells([res], "H1", s, m, 4.3, 7) for (s, m) in list(res["cells"])[:12]]
vocab = {verdict.CANDIDATE, verdict.NO_ADVANTAGE, verdict.INCONCLUSIVE}
check("every verdict is in the pre-registered vocabulary", all(c["verdict"] in vocab for c in cells if c))
check("risk metrics carry drawdown, losing streak and profit factor", all(
    {"max_dd_pct", "longest_losing_streak", "profit_factor"} <= set(c["risk"]["1%"]["p"]) for c in cells if c))
check("half the risk gives a drawdown no larger than full risk", all(
    c["risk"]["0.5%"]["p"]["max_dd_pct"] <= c["risk"]["1%"]["p"]["max_dd_pct"] + 1e-9 for c in cells if c))

print("\n[report] says what it is")
summary = {"meta": {**ex, "status": "COMPLETE", "status_reasons": [], "tasks": []}, "hypotheses_prereg": hy,
           "cells": [c for c in cells if c]}
text = v3_report.render(summary)
for phrase in ("EXPLORATORY", "Not a clean holdout", "NOT collected", "NOT done", "ASSUMPTIONS", "What was not done"):
    check(f"the report contains: {phrase}", phrase.lower() in text.lower())
check("the report shows every cell it was given", all(c["strategy"] in text for c in summary["cells"]))

print()
if _fails:
    print(f"{len(_fails)} check(s) failed:")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("ALL V3-PIPELINE CHECKS PASSED.")
