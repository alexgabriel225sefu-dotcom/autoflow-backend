"""Candle helpers: volume check and resampling. Candles are dicts with epoch
seconds in UTC under "time" and open/high/low/close/volume."""

ALIGNMENT = "fixed UTC clock hours: H4 bars start at 00, 04, 08, 12, 16, 20 UTC"


def has_volume(candles):
    """True only if at least one bar carries a positive volume. Missing volume is
    reported as unavailable; it is never replaced by a 'normal' value."""
    return any((c.get("volume") or 0) > 0 for c in candles)


def resample(candles, hours, offset_hours=0):
    """Aggregate hourly bars into `hours`-hour bars on FIXED UTC clock hours.

    A bar's slot is floor((time - offset) / size): a function of the bar's own
    timestamp, never of how many rows came before it. A gap in the hourly data
    (weekend, missing bars) therefore cannot shift any boundary, and a block with
    fewer hourly bars (the Sunday open, the Friday close) is kept as a shorter
    bar rather than merged into a neighbour. offset_hours is 0: the boundaries
    are 00-04, 04-08, 08-12, 12-16, 16-20, 20-24 UTC. (An earlier scratch run
    used a 22:00 UTC offset, the FX-day turnover; that is no longer used.)"""
    size = hours * 3600
    off = offset_hours * 3600
    out, cur = [], None
    for x in candles:
        k = (int(x["time"]) - off) // size
        if cur is None or k != cur[0]:
            if cur:
                out.append(cur[1])
            cur = (k, {"time": k * size + off, "open": x["open"], "high": x["high"], "low": x["low"],
                       "close": x["close"], "volume": float(x.get("volume") or 0)})
        else:
            b = cur[1]
            b["high"] = max(b["high"], x["high"])
            b["low"] = min(b["low"], x["low"])
            b["close"] = x["close"]
            b["volume"] += float(x.get("volume") or 0)
    if cur:
        out.append(cur[1])
    return out


def is_utc_aligned(bars, hours):
    """True if every bar starts on a multiple of `hours` UTC clock hours."""
    return all(int(b["time"]) % (hours * 3600) == 0 for b in bars)
