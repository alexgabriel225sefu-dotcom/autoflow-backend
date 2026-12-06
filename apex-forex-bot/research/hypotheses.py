"""Four pre-registered hypotheses (step 3b). Research code, never wired to a live loop.

Each one is written down BEFORE any result is computed, with textbook parameters and an
economic reason. Nothing here is tuned. Exits are not part of a hypothesis: every trade
ends on the simulator's single pre-registered stop (2.5 x ATR, 20-pip floor) and target
(5 x ATR), exactly as for the 14 earlier strategies.

  H-A  volatility compression -> expansion
       Why: volatility clusters; a compressed range tends to resolve into a directional move.
       Rule: at the bar BEFORE the signal bar, ATR(14) is in the lowest 20% of its own last
       100 values AND Bollinger(20,2) bandwidth is in the lowest 20% of its own last 100
       values. Signal bar: close above the highest high of the prior 10 bars (BUY) or below
       the lowest low of the prior 10 bars (SELL). Compression is measured one bar early
       because the breakout bar itself widens ATR and bandwidth. H1 and H4.
  H-B  UTC-defined session breakout
       Why: a range built in thin Asian liquidity gets resolved when London trades.
       Rule: the range is the high/low of the 7 hourly bars opening 00:00..06:00 UTC of the
       same UTC day, and is valid only if all 7 exist. Window: bars opening 07:00..11:00 UTC
       (decided at their close, 08:00..12:00 UTC). Signal = the FIRST close beyond the range
       in that window; one signal per symbol per UTC day. H1 only. Decision time = bar open
       + 1 hour (same convention as the session gate). A bad timestamp or an unknown
       timeframe fails closed (HOLD).
  H-C  pullback in a trend
       Why: a pullback inside an established trend is a cheaper entry than chasing.
       Rule: uptrend = EMA(50) above EMA(200), downtrend = below; only the trend's side is
       allowed. BUY when RSI(14) crosses back up through 40 (previous bar below 40, this bar
       at or above); SELL when RSI(14) crosses back down through 60 (previous above 60, this
       bar at or below). Same timeframe's bars, no multi-timeframe merge. H1 and H4.
  H-D  mean reversion only in a range regime
       Why: fading an extreme only works when the market is not trending.
       Rule: regime = ADX(14) below 20, otherwise HOLD. BUY when the close is below the lower
       Bollinger(20,2) band, SELL when above the upper band. H1 and H4.

Indicators come from apex/indicators.py (not re-implemented). A strategy reads only the
candles it is given, up to and including the signal bar.
"""
from datetime import datetime, timezone

from apex import indicators
from apex.strategy_api import Strategy, register
from apex.strategy_extra import _bar_open_epoch, timeframe_seconds

HYP_MODES = ["hyp_a", "hyp_b", "hyp_c", "hyp_d"]
TIMEFRAMES = {"hyp_a": ["H1", "H4"], "hyp_b": ["H1"], "hyp_c": ["H1", "H4"], "hyp_d": ["H1", "H4"]}
LABELS = {"hyp_a": "H-A volatility compression -> expansion", "hyp_b": "H-B UTC Asian-range breakout",
          "hyp_c": "H-C pullback in a trend", "hyp_d": "H-D mean reversion in a range regime"}

DEFINITIONS = {
    "hyp_a": "compression at the bar before the signal (ATR14 and Bollinger(20,2) bandwidth each in the lowest "
             "20% of their own last 100 values); signal bar closes above the prior 10-bar high (BUY) or below "
             "the prior 10-bar low (SELL)",
    "hyp_b": "range = 7 hourly bars opening 00:00..06:00 UTC of the same UTC day (all must exist); first close "
             "beyond it by a bar opening 07:00..11:00 UTC; one signal per UTC day; H1 only; decision at bar "
             "open + 1h; fail closed on a bad timestamp or timeframe",
    "hyp_c": "EMA50 > EMA200 allows BUY only, EMA50 < EMA200 allows SELL only; BUY on RSI14 crossing back up "
             "through 40, SELL on RSI14 crossing back down through 60",
    "hyp_d": "ADX14 < 20 required, else HOLD; BUY below the lower Bollinger(20,2) band, SELL above the upper band",
}

MIN_BARS_A, MIN_BARS_C, MIN_BARS_D = 140, 205, 60
COMPRESSION_WINDOW, COMPRESSION_PCT, BREAK_LOOKBACK = 100, 0.20, 10
ASIAN_BARS, WINDOW_FIRST_HOUR, WINDOW_LAST_HOUR = 7, 7, 11
ADX_RANGE_MAX = 20.0


def _verdict(action, reason, factors, score=0):
    return {"action": action, "confidence": 60 if action != "HOLD" else 40, "criteriaScore": int(score),
            "reasoning": reason, "riskLevel": "MEDIUM" if action != "HOLD" else "LOW", "keyFactors": list(factors)}


def _hold(reason, factors=()):
    return _verdict("HOLD", reason, factors)


def _lowest_pct(values, frac=COMPRESSION_PCT, window=COMPRESSION_WINDOW):
    """(is the last value in the lowest `frac` of the last `window` values, its share). Needs a full window."""
    vals = [v for v in values if v is not None][-window:]
    if len(vals) < window:
        return False, None
    share = sum(1 for v in vals if v <= vals[-1]) / float(len(vals))
    return share <= frac, share


class _Research(Strategy):
    """Shared plumbing: provenance, a neutral analyze/exit. Exits are the simulator's, not ours."""

    strategy_version = "1.0.0"

    def analyze(self, market):
        return self.stamp({"hypothesis": self.strategy_id, "label": self.label})

    def exit(self, market):
        return self.stamp(_hold("research hypothesis: the simulator's fixed stop and target end the trade"))

    def decide(self, market):
        raise NotImplementedError

    def signal(self, market):
        return self.stamp(self.decide(market))


@register
class HypA(_Research):
    strategy_id, label = "hyp_a", LABELS["hyp_a"]

    def decide(self, market):
        c = market.candles
        if len(c) < MIN_BARS_A:
            return _hold(f"not enough history ({len(c)} < {MIN_BARS_A} bars)")
        before = c[:-1]                                  # the bar BEFORE the signal bar
        atr_ok, atr_share = _lowest_pct(indicators.atr(before))
        bb = indicators.bollinger_bands([b["close"] for b in before])
        bw_ok, bw_share = _lowest_pct([x["bandwidth"] for x in bb])
        facts = [f"ATR share {atr_share}", f"bandwidth share {bw_share}"]
        if not (atr_ok and bw_ok):
            return _hold("no compression at the bar before", facts)
        prior = c[-1 - BREAK_LOOKBACK:-1]
        hi, lo = max(b["high"] for b in prior), min(b["low"] for b in prior)
        close = c[-1]["close"]
        if close > hi:
            return _verdict("BUY", f"compression, close {close:.5f} above the prior {BREAK_LOOKBACK}-bar high {hi:.5f}", facts, 2)
        if close < lo:
            return _verdict("SELL", f"compression, close {close:.5f} below the prior {BREAK_LOOKBACK}-bar low {lo:.5f}", facts, 2)
        return _hold("compression but no break of the prior range", facts)


@register
class HypB(_Research):
    strategy_id, label = "hyp_b", LABELS["hyp_b"]

    def decide(self, market):
        c = market.candles
        epoch = _bar_open_epoch(c)
        if epoch is None:
            return _hold("bar timestamp unreadable: fail closed")
        secs = timeframe_seconds(getattr(market, "timeframe", None))
        if secs != 3600:
            return _hold("defined for the 1h timeframe only (timeframe unknown or different): fail closed")
        opened = datetime.fromtimestamp(epoch, tz=timezone.utc)
        if opened.minute or opened.second:
            return _hold("bar is not aligned to the hour: fail closed")
        hour = opened.hour
        if hour < WINDOW_FIRST_HOUR or hour > WINDOW_LAST_HOUR:
            return _hold(f"bar opens {hour:02d}:00 UTC, outside the {WINDOW_FIRST_HOUR:02d}:00-{WINDOW_LAST_HOUR:02d}:00 window")
        midnight = int(epoch) - hour * 3600
        try:
            by_time = {int(b["time"]): b for b in c[-60:]}
        except (TypeError, ValueError, KeyError):
            return _hold("a candle timestamp is unreadable: fail closed")
        asian = [by_time.get(midnight + k * 3600) for k in range(ASIAN_BARS)]
        if any(b is None for b in asian):
            return _hold("the Asian range does not have all 7 hourly bars")
        hi, lo = max(b["high"] for b in asian), min(b["low"] for b in asian)
        for h in range(WINDOW_FIRST_HOUR, hour):
            b = by_time.get(midnight + h * 3600)
            if b is None:
                return _hold("a bar inside the window is missing: cannot tell if the range already broke")
            if b["close"] > hi or b["close"] < lo:
                return _hold("an earlier close in the window already broke the range (first break only)")
        close = c[-1]["close"]
        facts = [f"Asian range {lo:.5f}-{hi:.5f}", f"decided at {(hour + 1) % 24:02d}:00 UTC"]
        if close > hi:
            return _verdict("BUY", f"first close {close:.5f} above the Asian range high {hi:.5f}", facts, 2)
        if close < lo:
            return _verdict("SELL", f"first close {close:.5f} below the Asian range low {lo:.5f}", facts, 2)
        return _hold("close inside the Asian range", facts)


@register
class HypC(_Research):
    strategy_id, label = "hyp_c", LABELS["hyp_c"]

    def decide(self, market):
        c = market.candles
        if len(c) < MIN_BARS_C:
            return _hold(f"not enough history ({len(c)} < {MIN_BARS_C} bars): EMA200 not available")
        closes = [b["close"] for b in c]
        e50, e200 = indicators.ema(closes, 50)[-1], indicators.ema(closes, 200)[-1]
        r = indicators.rsi(closes, 14)
        if e50 is None or e200 is None or r[-1] is None or r[-2] is None:
            return _hold("indicator not available")
        facts = [f"EMA50 {e50:.5f}", f"EMA200 {e200:.5f}", f"RSI {r[-2]:.1f} -> {r[-1]:.1f}"]
        if e50 > e200 and r[-2] < 40 <= r[-1]:
            return _verdict("BUY", "uptrend, RSI crossed back up through 40", facts, 2)
        if e50 < e200 and r[-2] > 60 >= r[-1]:
            return _verdict("SELL", "downtrend, RSI crossed back down through 60", facts, 2)
        return _hold("no pullback trigger in the direction of the trend", facts)


@register
class HypD(_Research):
    strategy_id, label = "hyp_d", LABELS["hyp_d"]

    def decide(self, market):
        c = market.candles
        if len(c) < MIN_BARS_D:
            return _hold(f"not enough history ({len(c)} < {MIN_BARS_D} bars)")
        adx = indicators.adx(c).get("adx")
        if adx is None:
            return _hold("ADX not available")
        if adx >= ADX_RANGE_MAX:
            return _hold(f"trending regime (ADX {adx:.1f} >= {ADX_RANGE_MAX:.0f}): no mean reversion", [f"ADX {adx:.1f}"])
        band = indicators.bollinger_bands([b["close"] for b in c])[-1]
        if band["upper"] is None:
            return _hold("Bollinger bands not available")
        close = c[-1]["close"]
        facts = [f"ADX {adx:.1f}", f"band {band['lower']:.5f}-{band['upper']:.5f}"]
        if close < band["lower"]:
            return _verdict("BUY", f"range regime, close {close:.5f} below the lower band", facts, 2)
        if close > band["upper"]:
            return _verdict("SELL", f"range regime, close {close:.5f} above the upper band", facts, 2)
        return _hold("range regime, close inside the bands", facts)
