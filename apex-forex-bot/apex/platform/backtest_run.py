"""A backtest on the account's own latest bars. Read-only.

The bars are read here instead of coming from the browser, so it works for a
cTrader and an MT5 account alike, and the answer carries the exact bars it was
worked out on: the chart cannot show one window while the figures are about
another.
"""
import math
import time

from apex import forex, sentinel
from apex.platform import backtest, broker_read, rule_strategy

BARS = (250, 500, 1000)
DEFAULT_BARS = 500
# Used, and named as an assumption, when the live spread cannot be read.
FALLBACK_SPREAD_PIPS = 1.5
_MAX_PIPS = 1000.0


def _pips(payload, key, default=None, *, signed=False):
    raw = payload.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value) or abs(value) > _MAX_PIPS or (value < 0 and not signed):
        raise ValueError(f"{key} must be a number of pips"
                         + ("" if signed else ", zero or more"))
    return value


def _live_spread(user_id, symbol):
    try:
        quote = broker_read.quote(user_id, symbol=symbol)
        bid, ask = float(quote["bid"]), float(quote["ask"])
        if quote.get("status") == broker_read.OK and 0 < bid <= ask:
            return round(forex.spread_pips(bid, ask, symbol), 2)
    except Exception as e:                                   # noqa: BLE001
        print(f"[Backtest] live spread unreadable ({type(e).__name__})")
    return None


def latest(user_id, rule, payload, *, now=None):
    """Run `rule` on the newest closed bars of the selected account."""
    now = time.time() if now is None else float(now)
    symbol = payload.get("symbol") or (rule.get("symbols") or [""])[0]
    timeframe = payload.get("timeframe") or rule.get("timeframe")
    try:
        bars = int(payload.get("bars") or DEFAULT_BARS)
    except (TypeError, ValueError):
        bars = 0
    if bars not in BARS:
        raise ValueError("bars must be one of " + ", ".join(map(str, BARS)))
    costs = {
        "slippage_pips": _pips(payload, "slippagePips", 0.0),
        "commission_pips": _pips(payload, "commissionPips", 0.0),
        "swap_long_pips": _pips(payload, "swapLongPips", signed=True),
        "swap_short_pips": _pips(payload, "swapShortPips", signed=True),
    }
    spread, source = _pips(payload, "spreadPips"), "entered"
    read = broker_read.candles(user_id, symbol=symbol, timeframe=timeframe, limit=bars)
    if read.get("status") != broker_read.OK:
        return {"status": "unavailable",
                "reason": read.get("reason") or "The broker did not return any bars."}
    if spread is None:
        spread, source = _live_spread(user_id, symbol), "the live quote"
        if spread is None:
            spread, source = FALLBACK_SPREAD_PIPS, "assumed: the live spread could not be read"
    # The bar still forming has no close yet, so nothing may be decided on it.
    candles = rule_strategy._closed_candles(
        read.get("candles"), sentinel.timeframe_seconds(timeframe, default=0), now)
    if not candles:
        return {"status": "unavailable", "reason": "No closed bars with a time were returned."}
    result = backtest.run(candles, rule=rule, symbol=symbol, timeframe=timeframe,
                          spread_pips=spread, **costs)
    result["assumptions"]["spreadSource"] = source
    return {**result, "symbol": symbol, "timeframe": timeframe, "candles": candles}
