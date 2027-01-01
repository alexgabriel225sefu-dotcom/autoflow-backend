"""What a hypothetical trade costs, in pips, and where the engine puts its stop.

Pure arithmetic for backtest.py: no broker, no clock, no order path.
"""
from datetime import datetime, timedelta, timezone

from apex import forex, indicators

ATR_PERIOD = 14
# What the live loop places for a rule whose stop is "ATR" (user_loop, "Wider
# stop + far target"). The rule's own multiple is not something the engine can
# apply (engine_config reports that), so a backtest that used it would test
# trades the account will never take.
ENGINE_ATR_STOP = 2.5
ENGINE_ATR_TARGET = 5.0
ENGINE_STOP_FLOOR_PIPS = 20.0
ENGINE_STOP_SPREADS = 4.0


def _num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n and n > 0 else None


def last_atr(candles):
    """ATR(14) at the last of `candles`, as the engine reads it, or None."""
    if len(candles) <= ATR_PERIOD:
        return None
    return indicators.atr(candles[-(ATR_PERIOD + 1):], ATR_PERIOD)[-1]


def exit_distances(rule, symbol, price, atr, spread_pips=0.0):
    """(stop, target, why_not) as price distances from the entry.

    Both are None for a rule with no stop of a kind this can place. `why_not`
    is set when the rule HAS an ATR stop but there are too few bars to work it
    out: that signal is not traded, rather than traded with a made-up stop.
    """
    sl, tp = rule.get("stopLoss") or {}, rule.get("takeProfit") or {}
    stop_pips = _num(sl.get("pips")) if sl.get("mode") == "pips" else None
    if sl.get("mode") == "atr":
        if not atr:
            return None, None, "not enough bars for ATR"
        stop = ENGINE_ATR_STOP * atr
        floor = max(ENGINE_STOP_FLOOR_PIPS, ENGINE_STOP_SPREADS * abs(spread_pips))
        floor = forex.from_pips(floor, symbol, price)
        return (stop, ENGINE_ATR_TARGET * atr, None) if stop >= floor else (floor, 2 * floor, None)
    target_pips = _num(tp.get("pips")) if tp.get("mode") == "pips" else None
    if stop_pips and target_pips and target_pips < stop_pips:
        target_pips = 2 * stop_pips         # the engine's own reward-to-risk guard
    if stop_pips and tp.get("mode") == "rr" and _num(tp.get("rr")):
        target_pips = stop_pips * _num(tp.get("rr"))
    return (forex.from_pips(stop_pips, symbol, price) if stop_pips else None,
            forex.from_pips(target_pips, symbol, price) if target_pips else None, None)


def describe_exits(rule):
    """The stop and target used, in words, for the list of assumptions."""
    sl, tp = rule.get("stopLoss") or {}, rule.get("takeProfit") or {}
    if sl.get("mode") == "atr":
        asked = _num(sl.get("atrMultiple"))
        note = (f" (your rule says {asked:g}x, which the engine does not apply)"
                if asked and asked != ENGINE_ATR_STOP else "")
        return (f"{ENGINE_ATR_STOP:g}x ATR({ATR_PERIOD}), at least "
                f"{ENGINE_STOP_FLOOR_PIPS:g} pips, as the engine places it{note}",
                f"{ENGINE_ATR_TARGET:g}x ATR({ATR_PERIOD}), as the engine places it")
    stop, target, _ = exit_distances(rule, "EURUSD", 1.0, None)
    pips = (lambda d: "none" if d is None else f"{forex.to_pips(d, 'EURUSD', 1.0):g} pips")
    return pips(stop), pips(target)


def _new_york_close_utc(day):
    """17:00 New York on `day`, in UTC: the moment brokers charge swap.

    United States daylight saving is worked out here (second Sunday of March to
    first Sunday of November) so the answer does not depend on whether the
    server image carries a time zone database.
    """
    first = datetime(day.year, 3, 1)
    starts = first + timedelta(days=(6 - first.weekday()) % 7 + 7)
    first = datetime(day.year, 11, 1)
    ends = first + timedelta(days=(6 - first.weekday()) % 7)
    summer = starts.date() <= day < ends.date()
    return datetime(day.year, day.month, day.day, 21 if summer else 22, tzinfo=timezone.utc)


def swap_nights(entered, left):
    """Nights charged between two unix times. Wednesday's counts three, for the
    weekend; Saturday and Sunday have none. None when a time is missing."""
    try:
        start = datetime.fromtimestamp(float(entered), timezone.utc)
        end = datetime.fromtimestamp(float(left), timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    nights, day = 0, start.date()
    while day <= end.date():
        if day.weekday() < 5 and start < _new_york_close_utc(day) <= end:
            nights += 3 if day.weekday() == 2 else 1
        day += timedelta(days=1)
    return nights
