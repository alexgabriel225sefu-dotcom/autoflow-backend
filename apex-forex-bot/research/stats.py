"""Statistics: block bootstrap by calendar week, excess over a matched baseline,
multiple-testing bar.

Hourly trades are not independent observations: they cluster in time, share the
same market moves and overlap in holding. Whole calendar weeks are therefore
resampled as units. A Monte Carlo that only reorders trades would measure the
order of drawdowns, not the uncertainty of the mean, and is not used.
"""
import datetime as dt
from statistics import NormalDist

import numpy as np


def week_key(epoch):
    """(ISO year, ISO week) of a UTC epoch, Monday to Sunday."""
    y, w, _ = dt.datetime.fromtimestamp(float(epoch), dt.timezone.utc).isocalendar()
    return (y, w)


def _summary(point, boot):
    boot = boot[np.isfinite(boot)]
    if boot.size == 0:
        return {"mean": float(point), "ci_lo": float("nan"), "ci_hi": float("nan"), "se": float("nan"), "t": 0.0}
    se = float(boot.std(ddof=1)) if boot.size > 1 else float("nan")
    return {"mean": float(point), "ci_lo": float(np.percentile(boot, 2.5)), "ci_hi": float(np.percentile(boot, 97.5)),
            "se": se, "t": float(point / se) if se and se > 0 else 0.0}


def _week_index(weeks):
    keys = sorted(set(weeks))
    return {w: i for i, w in enumerate(keys)}, len(keys)


def block_bootstrap_draws(values, weeks, n_boot=2000, seed=7):
    """n_boot resampled means, resampling whole weeks."""
    v = np.asarray(values, float)
    widx, W = _week_index(weeks)
    S = np.zeros(W)
    K = np.zeros(W)
    for x, w in zip(v, weeks):
        S[widx[w]] += x
        K[widx[w]] += 1
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, W, size=(n_boot, W))
    n = K[idx].sum(axis=1)
    return np.where(n > 0, S[idx].sum(axis=1) / np.maximum(n, 1), np.nan)


def block_bootstrap(values, weeks, n_boot=1000, seed=7):
    """Mean of `values` with a 95% interval from resampling whole weeks."""
    v = np.asarray(values, float)
    if v.size == 0:
        return _summary(float("nan"), np.array([]))
    return _summary(v.mean(), block_bootstrap_draws(v, weeks, n_boot, seed))


def baseline_means(cell_values):
    return {c: float(np.mean(a)) for c, a in cell_values.items()}


def excess_point(values, cells, base_means):
    """Per-trade excess over the matched baseline cell mean (descriptive)."""
    return np.asarray([x - base_means[c] for x, c in zip(values, cells)], float)


def excess_vs_baseline(values, weeks, base_dist, n_boot=2000, seed=7):
    """Mean R of the strategy minus the baseline distribution. The interval pairs
    the i-th week-block bootstrap of the strategy with the i-th randomization of
    the baseline, so both sources of uncertainty are in it."""
    v = np.asarray(values, float)
    draws = block_bootstrap_draws(v, weeks, n_boot=len(base_dist), seed=seed)
    diff = draws - np.asarray(base_dist, float)
    out = _summary(v.mean() - float(np.mean(base_dist)), diff)
    out["strategy_mean"] = float(v.mean())
    return out


def bonferroni_z(n_tests, alpha=0.05):
    """Two-sided z needed to keep the family-wise error at `alpha` over n tests."""
    return NormalDist().inv_cdf(1.0 - alpha / (2.0 * max(1, n_tests)))


def significance_bar(n_tests, floor=3.0, alpha=0.05):
    """The stated bar: never below 3.0 (Harvey-Liu-Zhu), and above that whatever
    Bonferroni demands for the number of cells actually tested."""
    return max(floor, bonferroni_z(n_tests, alpha))
