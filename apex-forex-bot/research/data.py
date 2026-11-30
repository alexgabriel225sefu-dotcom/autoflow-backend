"""Candle helpers: volume check and resampling. Candles are dicts with epoch
seconds in UTC under "time" and open/high/low/close/volume."""

ALIGNMENT = "fixed UTC clock hours: H4 bars start at 00, 04, 08, 12, 16, 20 UTC"


def has_volume(candles):
    """True only if at least one bar carries a positive volume. Missing volume is
    reported as unavailable; it is never replaced by a 'normal' value."""
    return any((c.get("volume") or 0) > 0 for c in candles)


def resample(candles, hours, offset_hours=0, info=None):
    """Aggregate hourly bars into COMPLETE `hours`-hour bars on FIXED UTC clock hours.

    A bar's slot is floor((time - offset) / size): a function of the bar's own
    timestamp, never of how many rows came before it, so a gap in the hourly data
    cannot shift any boundary. offset_hours is 0: the boundaries are 00-04, 04-08,
    08-12, 12-16, 16-20, 20-24 UTC.

    A slot is kept ONLY if it holds every one of its `hours` hourly bars. A slot
    with fewer (the Sunday open, the Friday close, a hole in the feed) would be a
    shorter bar whose range and close are not those of a real H4 bar, so it is
    DROPPED and counted: pass a dict as `info` to get
      {"in_bars", "slots", "kept", "dropped_partial", "dropped_first_times"}.
    The result is a time-aligned series that may have holes; the entry contiguity
    rule skips any signal whose next bar is not one bar later.

    These are bars built from this feed on UTC clock hours. They are not the
    broker's H4 bars (a cTrader H4 bar may be aligned to the broker's day or time
    zone) and cannot be compared bar for bar with them."""
    size = hours * 3600
    off = offset_hours * 3600
    slots = {}
    for x in candles:
        t = int(x["time"])
        k = (t - off) // size
        slots.setdefault(k, []).append(x)
    out, dropped = [], []
    for k in sorted(slots):
        xs = sorted(slots[k], key=lambda c: c["time"])
        have = {(int(c["time"]) - off - k * size) // 3600 for c in xs}
        exact = all((int(c["time"]) - off - k * size) % 3600 == 0 for c in xs)
        if len(xs) != hours or have != set(range(hours)) or not exact:
            dropped.append(k * size + off)
            continue
        out.append({"time": k * size + off, "open": xs[0]["open"], "high": max(c["high"] for c in xs),
                    "low": min(c["low"] for c in xs), "close": xs[-1]["close"],
                    "volume": float(sum(float(c.get("volume") or 0) for c in xs))})
    if info is not None:
        info.update({"in_bars": len(candles), "slots": len(slots), "kept": len(out),
                     "dropped_partial": len(dropped), "dropped_first_times": dropped[:5]})
    return out


def is_utc_aligned(bars, hours):
    """True if every bar starts on a multiple of `hours` UTC clock hours."""
    return all(int(b["time"]) % (hours * 3600) == 0 for b in bars)
