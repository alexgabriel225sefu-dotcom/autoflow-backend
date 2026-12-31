"""Deterministic, hypothetical backtest engine over supplied candles only."""
from collections import Counter, defaultdict
from typing import Any, Callable

from apex import forex
from apex.platform import backtest_costs as _costs


def run(candles: list[dict[str, Any]], *, signal: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
        initial_balance: float | None = None, spread_pips: float = 0.0,
        commission: float = 0.0, slippage_pips: float = 0.0,
        latency_bars: int = 0, max_bars: int = 5000,
        symbol: str | None = None, timeframe: str | None = None,
        rule: dict[str, Any] | None = None, commission_pips: float = 0.0,
        swap_long_pips: float | None = None,
        swap_short_pips: float | None = None) -> dict[str, Any]:
    """Cost-adjusted hypothetical results over supplied candles.

    P&L here is in PRICE POINTS per unit (exit minus entry). Spread and
    slippage are given in pips and converted to price distance with the
    instrument's own pip size, so they need `symbol`. `commission` is read in
    the same price-point unit; `commission_pips` is the same cost in pips.
    Swap is pips per night, positive when the broker pays it, and None when no
    rate was given: then it is listed as not modelled instead of as zero. The
    pip commission and swap apply to a rule run only. Latency is recorded as an assumption and is
    NOT applied; the result says so.
    """
    if not isinstance(candles, list) or not candles:
        raise ValueError("at least one candle is required")
    if signal is None and rule is None:
        raise ValueError("no strategy was supplied: a backtest needs a rule or "
                         "strategy to run, and none is attached to this request")
    if rule is not None:
        if not symbol or not timeframe:
            raise ValueError("symbol and timeframe are required to run a rule")
        signal = _rule_signal(rule, symbol, timeframe, spread_pips)
    cost_pips = abs(float(spread_pips)) + abs(float(slippage_pips))
    if cost_pips and not symbol:
        raise ValueError("a symbol is required to convert spread and slippage "
                         "from pips to price")
    if len(candles) > max_bars:
        raise ValueError("candle limit exceeded")
    starting_balance = float(initial_balance) if initial_balance is not None else None
    if rule is not None:
        return _run_rule(candles, signal, rule=rule, symbol=symbol,
                         starting_balance=starting_balance, cost_pips=cost_pips,
                         commission=commission, spread_pips=spread_pips,
                         slippage_pips=slippage_pips, latency_bars=latency_bars,
                         commission_pips=commission_pips,
                         swap_pips=(swap_long_pips, swap_short_pips))
    balance = starting_balance
    trades: list[dict[str, Any]] = []
    skipped = 0
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict) or any(k not in candle for k in ("open", "high", "low", "close")):
            skipped += 1
            continue
        decision = signal(candle) if signal else None
        if not decision:
            continue
        entry = decision.get("entry", candle.get("open"))
        exit_price = decision.get("exit", candle.get("close"))
        if entry is None or exit_price is None:
            skipped += 1
            continue
        direction = 1 if str(decision.get("side", "BUY")).upper() == "BUY" else -1
        pnl = (float(exit_price) - float(entry)) * direction
        if cost_pips:
            pnl -= forex.from_pips(cost_pips, symbol.replace("_", "").upper(),
                                   float(entry))
        pnl -= abs(float(commission))
        trades.append({"index": index, "timestamp": candle.get("time", candle.get("timestamp")),
                       "pnl": round(pnl, 8), "side": "BUY" if direction == 1 else "SELL",
                       "entry": entry, "exit": exit_price, "hypothetical": True,
                       "latencyBars": max(0, int(latency_bars))})
        if balance is not None:
            balance += pnl
    # Keep the data path explicit even when every bar was malformed: the
    # result says how many bars were skipped rather than claiming no signals.
    total = sum(t["pnl"] for t in trades)
    metrics = _metrics(trades, initial_balance=starting_balance)
    return {"status": "ok", "hypothetical": True, "trades": trades,
            "tradeCount": len(trades), "skippedCandles": skipped,
            "totalPnl": round(total, 8), "endingBalance": balance,
            **metrics,
            "assumptions": {"spreadPips": spread_pips, "commission": commission,
                            "slippagePips": slippage_pips, "latencyBars": latency_bars},
            "unit": "price points per unit",
            "notModelled": _not_modelled(latency_bars)}


def _usable(candle) -> bool:
    return isinstance(candle, dict) and all(
        k in candle and candle[k] is not None for k in ("open", "high", "low", "close"))


def _run_rule(candles, signal, *, rule, symbol, starting_balance, cost_pips,
              commission, spread_pips, slippage_pips, latency_bars,
              commission_pips=0.0, swap_pips=(None, None)):
    """A saved rule over candles, without reading the future.

    A rule decides on a bar's CLOSE, so the earliest it can be filled is the
    NEXT bar's open. This used to book the trade from the signal bar's own
    open to its own close: the move that produced the signal was counted as
    the profit, and a breakout rule won every trade with no drawdown.

    The stop and target are the ones the live engine would place, worked out
    from the bars up to the signal (backtest_costs.exit_distances). A bar that
    reaches both counts as the stop. A bar that opens beyond the stop exits at
    that open. A rule's own exit conditions close the trade at the next bar's
    open. A rule with no stop at all is held for the fill bar only. One position at a time, as the live loop holds one per
    symbol. The signal function still sees every bar, so its indicators are
    the same as with no position open.
    """
    sym = str(symbol).replace("_", "").upper()
    trades: list[dict[str, Any]] = []
    skipped = 0
    unplaced = 0            # signals whose ATR stop could not be worked out
    balance = starting_balance
    seen: list[dict[str, Any]] = []
    totals = dict.fromkeys(("gross", "spread", "slippage", "commission", "swap", "net"), 0.0)
    pending = None          # a decision waiting for the next bar's open
    position = None         # the open hypothetical trade

    def close(index, candle, price, reason):
        nonlocal balance, position
        entry = position["entry"]
        left = candle.get("time", candle.get("timestamp"))
        nights = _costs.swap_nights(position["timestamp"], left)
        rate = swap_pips[0 if position["direction"] == 1 else 1]
        swap = float(rate or 0) * (nights or 0)
        gross = (float(price) - entry) * position["direction"]
        pnl = gross - abs(float(commission)) + forex.from_pips(
            swap - cost_pips - abs(float(commission_pips)), sym, entry)
        pips = {"gross": forex.to_pips(gross, sym, entry),
                "spread": -abs(float(spread_pips)), "slippage": -abs(float(slippage_pips)),
                "commission": -(abs(float(commission_pips))
                                + forex.to_pips(abs(float(commission)), sym, entry)),
                "swap": swap, "net": forex.to_pips(pnl, sym, entry)}
        for key, value in pips.items():
            totals[key] += value
        trades.append({
            "index": position["index"], "signalIndex": position["signalIndex"],
            "exitIndex": index,
            "timestamp": position["timestamp"],
            "exitTimestamp": left,
            "stop": position["stop"], "target": position["target"],
            "nights": nights, "pips": {k: round(v, 2) + 0.0 for k, v in pips.items()},
            "pnl": round(pnl, 8),
            "side": "BUY" if position["direction"] == 1 else "SELL",
            "entry": position["entry"], "exit": float(price),
            "exitReason": reason, "hypothetical": True,
            "latencyBars": max(0, int(latency_bars))})
        if balance is not None:
            balance += pnl
        position = None

    last_usable = None
    for index, candle in enumerate(candles):
        if not _usable(candle):
            skipped += 1
            # The evaluator is not shown a bar it cannot read.
            continue
        last_usable = (index, candle)
        o, h, low, c = (float(candle[k]) for k in ("open", "high", "low", "close"))
        if pending is not None and pending["side"] == "CLOSE":
            if position is not None:
                close(index, candle, o, "rule exit")
            pending = None
        if pending is not None and position is None:
            stop_dist, target_dist, why_not = _costs.exit_distances(
                rule, sym, o, _costs.last_atr(seen), spread_pips)
            if why_not:
                unplaced += 1
                pending = None
        if pending is not None and position is None:
            direction = 1 if pending["side"] == "BUY" else -1
            position = {"index": index, "signalIndex": pending["index"],
                        "timestamp": candle.get("time", candle.get("timestamp")),
                        "entry": o, "direction": direction,
                        "stop": o - direction * stop_dist if stop_dist else None,
                        "target": o + direction * target_dist if target_dist else None}
        pending = None
        if position is not None:
            d, stop, target = position["direction"], position["stop"], position["target"]
            hit_stop = stop is not None and (low <= stop if d == 1 else h >= stop)
            hit_target = target is not None and (h >= target if d == 1 else low <= target)
            if hit_stop:
                gapped = (o <= stop) if d == 1 else (o >= stop)
                close(index, candle, o if gapped and index != position["index"] else stop,
                      "stop")
            elif hit_target:
                close(index, candle, target, "target")
            elif stop is None and target is None:
                close(index, candle, c, "one bar held: the rule has no fixed stop or target")
        seen.append(candle)
        # Only a rule's own evaluator takes the open position: it is what makes
        # it judge the exit conditions instead of looking for another entry.
        decision = (signal(candle, position) if getattr(signal, "sees_position", False)
                    else signal(candle)) if signal else None
        side = str((decision or {}).get("side", "")).upper()
        if side in ("BUY", "SELL") and position is None or side == "CLOSE" and position is not None:
            pending = {"side": side, "index": index}
    if position is not None and last_usable is not None:
        close(last_usable[0], last_usable[1], float(last_usable[1]["close"]),
              "still open at the end of the data")

    total = sum(t["pnl"] for t in trades)
    metrics = _metrics(trades, initial_balance=starting_balance)
    refusals = getattr(signal, "refusals", None)
    stop_words, target_words = _costs.describe_exits(rule)
    return {"status": "ok", "hypothetical": True, "trades": trades,
            "tradeCount": len(trades), "skippedCandles": skipped,
            "signalsWithoutStop": unplaced,
            # "No trades" alone cannot tell a quiet window from a rule that was
            # refused on every bar.
            "mostRefusals": (refusals.most_common(1)[0][0]
                             if refusals and not trades else None),
            "totalPnl": round(total, 8), "endingBalance": balance,
            "pips": {k: round(v, 2) + 0.0 for k, v in totals.items()},
            **metrics,
            "assumptions": {"spreadPips": spread_pips, "commission": commission,
                            "commissionPips": commission_pips,
                            "slippagePips": slippage_pips, "latencyBars": latency_bars,
                            "swapLongPips": swap_pips[0], "swapShortPips": swap_pips[1],
                            "swapCharged": "at 17:00 New York, three nights on Wednesday",
                            "entry": "the open of the bar after the signal",
                            "stop": stop_words, "target": target_words,
                            "sameBarStopAndTarget": "counted as the stop",
                            "positions": "one at a time"},
            "unit": "price points per unit",
            "notModelled": ["trailing stop, break-even and time-based exits",
                            "daily loss limits, the loss brake and cooldowns",
                            *_not_modelled(latency_bars, swap=None in swap_pips)]}


def _metrics(trades: list[dict[str, Any]], *, initial_balance: float | None) -> dict[str, Any]:
    """Return requested diagnostics without inventing values for empty data."""
    pnls = [float(t["pnl"]) for t in trades if isinstance(t.get("pnl"), (int, float))]
    if not pnls:
        return {"netProfit": None, "maxDrawdown": None, "profitFactor": None,
                "expectancy": None, "averageWin": None, "averageLoss": None,
                "longestLosingStreak": None, "recoveryFactor": None,
                "equityCurve": [], "resultsPerMonth": [],
                "longVsShort": {"long": {"trades": 0, "pnl": None},
                                "short": {"trades": 0, "pnl": None}}}
    equity = float(initial_balance) if initial_balance is not None else 0.0
    peak = equity
    curve = []
    max_dd = 0.0
    streak = longest = 0
    for row in trades:
        pnl = float(row["pnl"])
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        if pnl < 0:
            streak += 1
            longest = max(longest, streak)
        else:
            streak = 0
        curve.append({"index": row.get("index"), "timestamp": row.get("timestamp"),
                      "equity": round(equity, 8), "pnl": round(pnl, 8)})
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    by_month = defaultdict(lambda: {"trades": 0, "pnl": 0.0})
    direction = {"long": {"trades": 0, "pnl": 0.0},
                 "short": {"trades": 0, "pnl": 0.0}}
    from datetime import datetime, timezone
    for row in trades:
        stamp = row.get("timestamp")
        try:
            month = datetime.fromtimestamp(float(stamp), timezone.utc).strftime("%Y-%m")
        except (TypeError, ValueError, OverflowError):
            month = "unknown"
        by_month[month]["trades"] += 1
        by_month[month]["pnl"] += float(row["pnl"])
        bucket = "long" if row.get("side") == "BUY" else "short"
        direction[bucket]["trades"] += 1
        direction[bucket]["pnl"] += float(row["pnl"])
    for value in list(by_month.values()) + list(direction.values()):
        value["pnl"] = round(value["pnl"], 8)
    recovery = None if max_dd == 0 else sum(pnls) / max_dd
    return {"netProfit": round(sum(pnls), 8), "maxDrawdown": round(max_dd, 8),
            "profitFactor": None if gross_loss == 0 else round(gross_win / gross_loss, 8),
            "expectancy": round(sum(pnls) / len(pnls), 8),
            "averageWin": None if not wins else round(sum(wins) / len(wins), 8),
            "averageLoss": None if not losses else round(sum(losses) / len(losses), 8),
            "longestLosingStreak": longest, "recoveryFactor": None if recovery is None else round(recovery, 8),
            "equityCurve": curve,
            "resultsPerMonth": [{"month": k, **v} for k, v in sorted(by_month.items())],
            "longVsShort": direction}


# Bars a ready-made strategy needs before it can judge anything. Below this a
# strategy's indicators raise on an empty window, which is "too early", not an
# error in the strategy. The live loop works on about 240 bars.
PRESET_WARMUP_BARS = 60


def decision_at_end(rule: dict[str, Any], symbol: str, timeframe: str,
                    bars: list[dict[str, Any]]):
    """The rule's or preset's decision on the LAST bar of `bars`, evaluated once
    over the whole series (not once per prefix). Returns {"side", ...} or None.
    Raises on a real fault; a series shorter than the warm-up returns None.
    """
    fn = _rule_signal(rule, symbol, timeframe)
    decision = None
    for candle in bars:
        if isinstance(candle, dict):
            decision = fn(candle)
    return decision


def _rule_signal(rule: dict[str, Any], symbol: str, timeframe: str,
                 spread_pips: float | None = None):
    """Build a pure evaluator-backed signal function for a RuleDoc or preset.

    This reuses the platform evaluator/strategy registry; it does not copy
    condition maths and it never imports an order or close path.
    """
    if not isinstance(rule, dict):
        raise ValueError("rule must be an object")
    preset = str(rule.get("strategy") or "").strip()
    if preset:
        from apex import strategy_api
        strategy_api.load_builtins()
        strategy = strategy_api.get(preset)
        if strategy is None:
            raise ValueError(f"strategy {preset!r} is not registered")
        history: list[dict[str, Any]] = []
        def preset_signal(candle):
            from apex.strategy_api import Market
            if "volume" not in candle:
                raise ValueError(
                    "these candles carry no volume, which the ready-made "
                    "strategies read; use candles that include it")
            history.append(candle)
            if len(history) < PRESET_WARMUP_BARS:
                return None     # not enough history yet: no signal, not a guess
            market = Market(history, symbol=symbol, timeframe=timeframe,
                            price=candle.get("close"))
            action = (strategy.signal(market) or {}).get("action")
            return {"side": action} if action in ("BUY", "SELL") else None
        return preset_signal
    from apex.platform import decision as _decision
    from apex.platform import evaluator as _evaluator
    from apex.platform.snapshot import MarketSnapshot
    from apex import sentinel
    bar_seconds = sentinel.timeframe_seconds(timeframe, default=0)
    history: list[dict[str, Any]] = []
    refusals: Counter[str] = Counter()
    def rule_signal(candle, position=None):
        history.append(candle)
        stamp = candle.get("time")
        if stamp is None:
            raise ValueError("rule backtests require candle timestamps")
        verdict = _evaluator.evaluate(
            dict(rule, state="active"),
            MarketSnapshot(symbol=symbol, timeframe=timeframe,
                           candles=history, price=candle.get("close"),
                           # The bar's close, as the live loop judges it: the
                           # hour a session or schedule condition reads.
                           ts=float(stamp) + bar_seconds, spread_pips=spread_pips,
                           open_positions=[] if position is None else [{
                               "symbol": symbol, "entryPrice": position["entry"],
                               "side": "BUY" if position["direction"] == 1 else "SELL"}]))
        if verdict.verdict == _decision.REJECT:
            refusals[verdict.reason] += 1
        if verdict.verdict == _decision.CLOSE:
            return {"side": "CLOSE", "reason": verdict.reason}
        if verdict.verdict in (_decision.BUY, _decision.SELL):
            return {"side": verdict.verdict, "entry": candle.get("open"),
                    "reason": verdict.reason}
        return None
    rule_signal.sees_position = True
    rule_signal.refusals = refusals
    return rule_signal


def _not_modelled(latency_bars, swap=True):
    out = [*(["swap"] if swap else []), "partial fills", "trading sessions", "news and weekend filters",
           "rejected orders", "bid and ask beyond the supplied spread",
           "missing or stale data", "market impact", "future conditions"]
    if latency_bars:
        out.insert(0, "latency (recorded as an assumption, not applied)")
    else:
        out.insert(0, "latency")
    return out
