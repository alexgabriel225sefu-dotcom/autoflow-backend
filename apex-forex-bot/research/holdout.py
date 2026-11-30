"""Holdout guard. Bars after the freeze date are reserved and cannot be looked at
by accident.

Every bar up to 2026-11-30 has been inspected, many times, in earlier analysis:
none of it can serve as a clean holdout any more. Bars after T0 = 2026-11-30 are
reserved. Today there are none, so this is a mechanism for FUTURE forward data;
it has never been exercised on real data.

  * By default the reserved bars are cut off before anything is computed, so no
    signal, trade or statistic can touch them, and the report says how many were
    withheld.
  * With final_holdout=True (the --final-holdout flag) the reserved bars are
    evaluated, but only if no lock file exists. The lock is created atomically
    BEFORE evaluation, so the holdout can be opened exactly once. If there are no
    reserved bars yet, nothing is evaluated and no lock is written.
"""
import datetime as dt
import json
import os

FREEZE_DATE = "2026-11-30"
HOLDOUT_START = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc).timestamp()   # the day after T0, 00:00 UTC
CONTEXT_BARS = 240                                                             # history the strategies' windows need


class HoldoutError(RuntimeError):
    pass


def split(candles, start=HOLDOUT_START):
    i = next((k for k, c in enumerate(candles) if c["time"] >= start), len(candles))
    return candles[:i], candles[i:]


def prepare(candles_by_symbol, final_holdout, lock_path, start=HOLDOUT_START):
    """Returns {"mode", "candles", "reserved", "holdout_start"}. Raises HoldoutError
    when the final holdout is requested but may not be opened."""
    parts = {s: split(c, start) for s, c in candles_by_symbol.items()}
    reserved = {s: len(h) for s, (_, h) in parts.items()}
    if not final_holdout:
        return {"mode": "development", "candles": {s: d for s, (d, _) in parts.items()},
                "reserved": reserved, "holdout_start": None}
    if os.path.exists(lock_path):
        raise HoldoutError(f"the final holdout was already evaluated (lock file {lock_path}); it can only happen once")
    if not any(reserved.values()):
        raise HoldoutError("there are no bars after T0 yet; nothing to evaluate and no lock written")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise HoldoutError("the final holdout was already evaluated (lock file appeared)") from None
    with os.fdopen(fd, "w") as f:
        json.dump({"t0": FREEZE_DATE, "opened_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                   "reserved_bars": reserved}, f)
    return {"mode": "final_holdout",
            "candles": {s: d[-CONTEXT_BARS:] + h for s, (d, h) in parts.items()},
            "reserved": reserved, "holdout_start": start}
