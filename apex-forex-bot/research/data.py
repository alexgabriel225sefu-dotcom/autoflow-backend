"""Candle helpers: volume check and resampling. Candles are dicts with epoch
seconds in UTC under "time" and open/high/low/close/volume."""

FX_DAY_OFFSET_HOURS = 22      # the FX trading day turns over at 22:00 UTC


def has_volume(candles):
    """True only if at least one bar carries a positive volume. Missing volume is
    reported as unavailable; it is never replaced by a 'normal' value."""
    return any((c.get("volume") or 0) > 0 for c in candles)


def resample(candles, hours, offset_hours=FX_DAY_OFFSET_HOURS):
    """Aggregate hourly bars into `hours`-hour bars aligned to the FX day."""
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
