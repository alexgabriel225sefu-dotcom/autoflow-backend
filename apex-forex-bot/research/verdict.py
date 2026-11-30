"""The pre-registered verdict. Fixed BEFORE any result was computed; nothing here
is tuned on outcomes. The categories are the only vocabulary the report uses.

REVISION HISTORY. v2-first fixed the decision cell as "adverse costs". After
review showed that full re-simulation made net R non-monotone in cost (spread
changes the 4 x spread stop floor and with it the geometry), the decision cell
was made the COST-SENSITIVITY family (geometry fixed from the normal scenario).
That change was made before re-running and not from the re-run's results; the
criteria themselves (interval, t bar, carried-by, bounds) are unchanged.

A (strategy, timeframe) cell is a RESEARCH CANDIDATE only if, in the decision
cell (adverse costs, cost-sensitivity family, pooled over symbols), under BOTH
intrabar bounds:
  1. the 95% interval of the mean excess R over the paired random-entry baseline
     (week-block bootstrap of the strategy, minus >= 2000 random-entry
     randomizations matched on symbol, side, entry-bar session and year) lies above zero;
  2. its t statistic (mean / bootstrap SE) reaches the multiple-testing bar
     (never below 3.0, and above that what Bonferroni asks for the number of
     cells tested);
  3. it is not carried by a single symbol, calendar year or side (removing any
     one of them must leave the mean excess above zero);
and removing the ambiguous trades does not turn the result negative.

INCONCLUSIVE: fewer than N_MIN trades, or the verdict differs between the
pessimistic and optimistic bounds (in sign or in passing), or a would-be
positive result turns non-positive without the ambiguous trades.

Everything else is NO RELIABLE ADVANTAGE DEMONSTRATED AFTER MODELLED COSTS.
Volume-dependent strategies on data without volume are NOT TESTABLE.
"""
import numpy as np

CANDIDATE = "research candidate"
NO_ADVANTAGE = "no reliable advantage demonstrated after modelled costs"
INCONCLUSIVE = "inconclusive"
NOT_TESTABLE = "not testable: volume unavailable"

N_MIN = 200
DECISION_COST = "adverse"

PREREGISTERED = {
    "decision_cell": "adverse costs, COST-SENSITIVITY family (geometry fixed from the normal scenario), pooled over symbols, both intrabar bounds",
    "execution_scenarios": "full re-simulations are reported separately and informationally; they do not decide the verdict",
    "interval": "95%, strategy week-block bootstrap minus >= 2000 paired random-entry randomizations (symbol, side, entry session, year)",
    "segments": "consecutive calendar-year windows, one out-of-sample stream, each trade counted once; "
                "a trade counts only if its whole hold window is inside its segment; 200-bar embargo after each boundary",
    "configuration": "one: stop 2.5 x ATR, target 5 x ATR (live default); no grid, nothing chosen on results",
    "holdout": "bars after 2026-11-30 are reserved; opened only with --final-holdout, once, with a lock file",
    "t_bar": "max(3.0, Bonferroni z over every strategy x timeframe x scenario x bound x family cell tested)",
    "not_carried_by": "any single symbol, calendar year or side (leave-one-out mean excess > 0)",
    "inconclusive_if": f"fewer than {N_MIN} trades; bounds disagree in sign or in passing; "
                       "a would-be positive result is non-positive without the ambiguous trades",
    "categories": [CANDIDATE, NO_ADVANTAGE, INCONCLUSIVE, NOT_TESTABLE],
}


def _passes(x, t_bar):
    return x["mean"] > 0 and x["ci_lo"] > 0 and x["t"] >= t_bar and not x["carried"]


def classify(p, o, t_bar, n_min=N_MIN):
    """p / o: metrics under the pessimistic / optimistic bound, each with n, mean,
    ci_lo, t, carried, mean_excl_amb. Returns (label, reasons)."""
    if min(p["n"], o["n"]) < n_min:
        return INCONCLUSIVE, [f"fewer than {n_min} trades"]
    cp, co = _passes(p, t_bar), _passes(o, t_bar)
    why = []
    if (cp or co) and (p["mean_excl_amb"] <= 0 or o["mean_excl_amb"] <= 0):
        why.append("a positive result does not survive without the ambiguous trades")
    if cp != co:
        why.append("the pessimistic and optimistic bounds disagree on passing")
    if (p["mean"] > 0) != (o["mean"] > 0):
        why.append("the sign of the mean excess differs between the bounds")
    if why:
        return INCONCLUSIVE, why
    if cp and co:
        return CANDIDATE, ["passes every pre-registered criterion under both bounds"]
    return NO_ADVANTAGE, ["does not pass the pre-registered criteria"]


def carried_by_single(excess, symbols, years, sides):
    """(carried, reasons): True if removing any single symbol, year or side leaves
    a mean excess that is not above zero."""
    ex = np.asarray(excess, float)
    reasons = []
    for name, labels in (("symbol", symbols), ("year", years), ("side", sides)):
        lab = np.asarray(labels, dtype=object)
        for v in sorted(set(labels), key=repr):
            keep = lab != v
            if not keep.any():
                continue
            if ex[keep].mean() <= 0:
                reasons.append(f"without {name} {v} the mean excess is {ex[keep].mean():+.3f}")
    return bool(reasons), reasons
