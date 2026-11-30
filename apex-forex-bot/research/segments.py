"""Evaluation segments, purge and embargo. Which entries may be counted at all.

There is nothing to train here: every strategy runs at one pre-registered
configuration and no parameter is estimated in any window. The consecutive,
non-overlapping calendar-year windows exist so that (a) each trade is counted
exactly once, in one out-of-sample stream, and (b) stability across years can be
read off. Boundaries are still purged, because trades and indicator windows
overlap them:

  * PURGE: an entry is eligible only if its WHOLE hold window fits inside its
    segment: entry + max_hold - 1 must be before the segment's end. So a trade
    belongs to a segment only if both its entry and its exit are inside it, and
    this holds whatever the cost scenario or intrabar bound (the rule uses the
    longest possible hold, not the realised one).
  * EMBARGO: the first `embargo` bars of every segment (200 by default, never
    less) are not eligible, so no entry leans on a window that straddles the
    boundary.

The same eligibility applies to strategy trades and to the random baseline.

Codes returned per entry-bar index: >= 0 the segment, EMBARGO, PURGE, OUTSIDE.
"""
import datetime as dt

import numpy as np

EMBARGO_BARS = 200
MAX_HOLD = 200
EMBARGO, PURGE, OUTSIDE = -1, -2, -3


def assign(candles, mode="development", holdout_start=None, embargo=EMBARGO_BARS, max_hold=MAX_HOLD):
    """(code, labels). mode 'development': one segment per calendar year (UTC) of
    the bar open time. mode 'final_holdout': one segment starting at the first bar
    at or after `holdout_start`; everything before it is OUTSIDE (context only)."""
    if embargo < 200:
        raise ValueError("the embargo may not be shorter than 200 bars")
    n = len(candles)
    code = np.full(n, OUTSIDE, dtype=int)
    labels = []

    def fill(s, e, label):
        k = len(labels)
        labels.append(label)
        for b in range(s, e):
            if b < s + embargo:
                code[b] = EMBARGO
            elif b > e - max_hold:
                code[b] = PURGE
            else:
                code[b] = k

    if mode == "final_holdout":
        if holdout_start is None:
            raise ValueError("final_holdout needs the holdout start time")
        h0 = next((i for i, c in enumerate(candles) if c["time"] >= holdout_start), n)
        if h0 < n:
            fill(h0, n, "holdout")
        return code, labels
    s = 0
    year = lambda b: dt.datetime.fromtimestamp(candles[b]["time"], dt.timezone.utc).year   # noqa: E731
    for b in range(1, n + 1):
        if b == n or year(b) != year(s):
            fill(s, b, year(s))
            s = b
    return code, labels
