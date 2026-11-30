"""Five pre-registered hypotheses, research v3 (N1..N5). Research code, never wired to a live loop.

Written down BEFORE any result is computed, with textbook parameters and an economic reason.
Nothing here is tuned; each is tested once per cell. Exits are not part of a hypothesis
(except N3, which defines its own): every other trade ends on the five pre-registered exit
models of research/exits.py.

  N1  session opening-range breakout (H1)
      Why: the first hour of a session sets the range that the following hours resolve.
      Rule: London range = the bar opening 07:00 UTC; entries on bars opening 08:00..10:00 (the
      last decision is at 11:00). NY range = the bar opening 13:00 UTC; entries on bars opening
      14:00..16:00. Signal = the FIRST close beyond the range in that window; one signal per
      symbol per session per UTC day. Hours are FIXED UTC (the sessions shift by an hour with
      daylight saving; this is a documented simplification, not a correction).
  N2  daily-trend filter on H1 entries
      Why: an entry that agrees with the higher-timeframe trend is a pullback, not a fade.
      Rule: direction = sign(last completed D1 close - EMA(50) of completed D1 closes). A D1
      bar is a UTC day strictly BEFORE the signal bar's day with at least 12 hourly bars; at
      least 80 such days are needed; the EMA runs over the last 120 of them. Entry = RSI(14),
      on the last 120 H1 closes, crossing back up through 40 (long, trend up) or back down
      through 60 (short, trend down).
  N3  gold session behaviour (XAUUSD only, H1)
      Why: the Asian-session direction may continue into the early London hours.
      Rule: at the bar opening 06:00 UTC (decided at 07:00), if the move from the open of the
      00:00 bar to the close of the 06:00 bar (all 7 bars present) exceeds 0.5 x ATR(14), enter
      in its direction. Its own exit: a time exit after 3 bars (the close of the 09:00 bar,
      i.e. 10:00 UTC) with a protective stop of 2.5 x ATR.
  N4  multi-timeframe confirmation (H1)
      Why: a breakout that agrees with the higher-timeframe trend has less to fight.
      Rule: close above the highest high of the prior 20 H1 bars (long) or below the lowest
      low (short), only when the last COMPLETED H4 bar's EMA(50) is above (long) / below
      (short) its EMA(200). H4 bars are built from the H1 bars on fixed UTC clock hours, complete
      buckets only, ending at or before the signal bar's open; at least 260 are needed; the EMAs
      run over the last 300.
  N5  H4 volatility compression filtered by the daily direction (H4)
      Why: H-A on a higher timeframe, and only in the direction of the daily trend.
      Rule: H-A's signal on the last 240 H4 bars, AND the completed daily direction of N2
      (days built from H4 bars, at least 3 per day, at least 80 days) agrees.

Higher-timeframe bars are COMPLETED ones only. Strategies read only the candles they are given,
up to and including the signal bar. A bad timestamp or an unexpected timeframe fails closed.
"""
import types
from datetime import datetime, timezone

import numpy as np

from apex import indicators
from apex.strategy_api import register
from apex.strategy_extra import _bar_open_epoch, timeframe_seconds
from research import baseline
from research.hypotheses import HypA, _Research, _hold, _verdict

MODES = ["n1", "n2", "n3", "n4", "n5"]
TIMEFRAMES = {"n1": ["H1"], "n2": ["H1"], "n3": ["H1"], "n4": ["H1"], "n5": ["H4"]}
SYMBOLS_ONLY = {"n3": ["XAUUSD"]}
OWN_EXIT = {"n3": {"kind": "time", "sl": 2.5, "bars": 3}}
WINDOWS = {"n1": 40, "n2": 2300, "n3": 60, "n4": 1400, "n5": 800}       # bars handed to a decision; rules use less
TF_STRING = {"H1": "1h", "H4": "4h"}
LABELS = {"n1": "N1 session opening-range breakout", "n2": "N2 daily-trend filter on H1 entries",
          "n3": "N3 gold Asian-session continuation", "n4": "N4 multi-timeframe confirmation",
          "n5": "N5 H4 compression filtered by the daily trend"}
DEFINITIONS = {
    "n1": "range = bar opening 07:00 UTC (London) or 13:00 UTC (NY); entry on the first close beyond it by a bar "
          "opening 08..10 (London) or 14..16 (NY); one signal per session per UTC day; H1 only; fixed UTC hours",
    "n2": "direction = sign(last completed D1 close - EMA50 of completed D1 closes; >=80 days of >=12 hourly bars); "
          "entry = RSI14 (last 120 H1 closes) back up through 40 with trend up, back down through 60 with trend down",
    "n3": "XAUUSD only; bar opening 06:00 UTC; move open(00:00)->close(06:00), all 7 bars present, > 0.5 x ATR14 "
          "continues; own exit: time exit after 3 bars (10:00 UTC), protective stop 2.5 x ATR",
    "n4": "close beyond the prior 20-bar high/low, only with the last completed H4 bar's EMA50 vs EMA200 in the "
          "same direction (>=260 completed H4 bars, last 300 used); H1 only",
    "n5": "H-A compression break on H4 (last 240 bars) AND the completed daily direction (EMA50 of completed days, "
          ">=3 H4 bars per day, >=80 days) in the same direction; H4 only",
}

SESSIONS = ((7, 8, 10), (13, 14, 16))        # (range bar hour, first entry hour, last entry hour), fixed UTC
MIN_DAYS, KEEP_DAYS = 80, 120
MIN_H4, KEEP_H4 = 260, 300
RSI_BARS = 120
ASIAN_BARS = 7
ASIAN_ATR_MULT = 0.5
BREAK_BARS = 20


def _atr14(candles):
    """Mean true range of the last 14 bars (causal), or None."""
    c = candles[-15:]
    if len(c) < 15:
        return None
    tr = [max(c[k]["high"] - c[k]["low"], abs(c[k]["high"] - c[k - 1]["close"]), abs(c[k]["low"] - c[k - 1]["close"]))
          for k in range(1, 15)]
    return sum(tr) / 14.0


def _daily_trend(candles, bar_secs):
    """+1/-1/0 from the last completed D1 close vs its EMA(50), or None when it cannot be known.
    A day counts if it is strictly before the signal bar's UTC day and has at least half of the
    day's bars at this timeframe; the signal bar's own day is never used."""
    need = int(86400 // int(bar_secs)) // 2
    cur_day = int(candles[-1]["time"]) // 86400
    days = {}
    for b in candles:
        day = int(b["time"]) // 86400
        if day >= cur_day:
            continue
        e = days.get(day)
        days[day] = [1, b["close"]] if e is None else [e[0] + 1, b["close"]]
    vals = [v[1] for _d, v in sorted(days.items()) if v[0] >= need]
    if len(vals) < MIN_DAYS:
        return None
    vals = vals[-KEEP_DAYS:]
    e50 = indicators.ema(vals, 50)[-1]
    if e50 is None:
        return None
    diff = vals[-1] - e50
    return 1 if diff > 0 else (-1 if diff < 0 else 0)


def _h4_trend(candles):
    """+1/-1/0 from the last completed H4 bar's EMA50 vs EMA200, built from H1 bars on fixed UTC
    clock hours; only complete buckets that ended at or before the signal bar's open."""
    t_sig = int(candles[-1]["time"])
    buckets = {}
    for b in candles:
        k = int(b["time"]) // 14400
        if (k + 1) * 14400 > t_sig:
            continue
        e = buckets.get(k)
        buckets[k] = [1, b["close"]] if e is None else [e[0] + 1, b["close"]]
    vals = [v[1] for _k, v in sorted(buckets.items()) if v[0] == 4]
    if len(vals) < MIN_H4:
        return None
    vals = vals[-KEEP_H4:]
    e50, e200 = indicators.ema(vals, 50)[-1], indicators.ema(vals, 200)[-1]
    if e50 is None or e200 is None:
        return None
    return 1 if e50 > e200 else (-1 if e50 < e200 else 0)


def _rsi_cross(candles):
    """'up' if RSI(14) crossed back up through 40 on the last bar, 'down' if back down through 60."""
    r = indicators.rsi([b["close"] for b in candles[-RSI_BARS:]], 14)
    if len(r) < 2 or r[-1] is None or r[-2] is None:
        return None
    if r[-2] < 40 <= r[-1]:
        return "up"
    if r[-2] > 60 >= r[-1]:
        return "down"
    return None


def _hour_open(market, secs):
    """(epoch, opened datetime) of the last bar, or (None, reason) failing closed."""
    c = market.candles
    epoch = _bar_open_epoch(c)
    if epoch is None:
        return None, "bar timestamp unreadable: fail closed"
    if timeframe_seconds(getattr(market, "timeframe", None)) != secs:
        return None, f"defined for the {secs // 3600}h timeframe only (timeframe unknown or different): fail closed"
    opened = datetime.fromtimestamp(epoch, tz=timezone.utc)
    if (epoch % secs) != 0:
        return None, "bar is not aligned to the timeframe: fail closed"
    return opened, ""


@register
class N1(_Research):
    strategy_id, label = "n1", LABELS["n1"]

    def decide(self, market):
        opened, why = _hour_open(market, 3600)
        if opened is None:
            return _hold(why)
        hour, c = opened.hour, market.candles
        spec = next((s for s in SESSIONS if s[1] <= hour <= s[2]), None)
        if spec is None:
            return _hold(f"bar opens {hour:02d}:00 UTC, outside the entry windows")
        range_hour, first, _last = spec
        midnight = int(c[-1]["time"]) - hour * 3600
        by_time = {int(b["time"]): b for b in c[-40:]}
        rb = by_time.get(midnight + range_hour * 3600)
        if rb is None:
            return _hold("the opening-range bar is missing: no guess")
        hi, lo = rb["high"], rb["low"]
        for h in range(first, hour):
            b = by_time.get(midnight + h * 3600)
            if b is None:
                return _hold("a bar inside the window is missing: cannot tell if the range already broke")
            if b["close"] > hi or b["close"] < lo:
                return _hold("an earlier close in this session already broke the range (first break only)")
        close = c[-1]["close"]
        facts = [f"range {lo:.5f}-{hi:.5f} from the {range_hour:02d}:00 bar", f"decided at {(hour + 1) % 24:02d}:00 UTC"]
        if close > hi:
            return _verdict("BUY", f"first close {close:.5f} above the opening range high {hi:.5f}", facts, 2)
        if close < lo:
            return _verdict("SELL", f"first close {close:.5f} below the opening range low {lo:.5f}", facts, 2)
        return _hold("close inside the opening range", facts)


@register
class N2(_Research):
    strategy_id, label = "n2", LABELS["n2"]

    def decide(self, market):
        opened, why = _hour_open(market, 3600)
        if opened is None:
            return _hold(why)
        cross = _rsi_cross(market.candles)
        if cross is None:
            return _hold("no RSI cross back through 40 or 60")
        trend = _daily_trend(market.candles, 3600)
        if trend is None:
            return _hold("daily trend unknown (fewer than 80 completed days)")
        facts = [f"RSI cross {cross}", f"daily trend {trend:+d}"]
        if cross == "up" and trend > 0:
            return _verdict("BUY", "daily uptrend, RSI crossed back up through 40", facts, 2)
        if cross == "down" and trend < 0:
            return _verdict("SELL", "daily downtrend, RSI crossed back down through 60", facts, 2)
        return _hold("the RSI cross goes against the daily trend", facts)


@register
class N3(_Research):
    strategy_id, label = "n3", LABELS["n3"]

    def decide(self, market):
        if getattr(market, "symbol", "") != "XAUUSD":
            return _hold("gold only: another symbol")
        opened, why = _hour_open(market, 3600)
        if opened is None:
            return _hold(why)
        if opened.hour != 6:
            return _hold(f"only the bar opening 06:00 UTC can signal (this one opens {opened.hour:02d}:00)")
        c = market.candles
        midnight = int(c[-1]["time"]) - 6 * 3600
        by_time = {int(b["time"]): b for b in c[-30:]}
        asian = [by_time.get(midnight + k * 3600) for k in range(ASIAN_BARS)]
        if any(b is None for b in asian):
            return _hold("the Asian window does not have all 7 hourly bars")
        atr = _atr14(c)
        if not atr or atr <= 0:
            return _hold("ATR not available")
        move = asian[-1]["close"] - asian[0]["open"]
        facts = [f"Asian move {move:+.2f}", f"ATR14 {atr:.2f}"]
        if abs(move) <= ASIAN_ATR_MULT * atr:
            return _hold("the Asian move is not larger than 0.5 x ATR", facts)
        return _verdict("BUY" if move > 0 else "SELL", "the Asian move continues into the London morning", facts, 2)


@register
class N4(_Research):
    strategy_id, label = "n4", LABELS["n4"]

    def decide(self, market):
        opened, why = _hour_open(market, 3600)
        if opened is None:
            return _hold(why)
        c = market.candles
        if len(c) < BREAK_BARS + 1:
            return _hold("not enough bars for the 20-bar range")
        prior = c[-1 - BREAK_BARS:-1]
        hi, lo, close = max(b["high"] for b in prior), min(b["low"] for b in prior), c[-1]["close"]
        want = 1 if close > hi else (-1 if close < lo else 0)
        if want == 0:
            return _hold("no break of the prior 20-bar range")
        trend = _h4_trend(c)
        if trend is None:
            return _hold("H4 trend unknown (fewer than 260 completed H4 bars)")
        facts = [f"break {'up' if want > 0 else 'down'}", f"H4 trend {trend:+d}"]
        if trend != want:
            return _hold("the break goes against the completed H4 trend", facts)
        return _verdict("BUY" if want > 0 else "SELL", "20-bar breakout with the H4 trend", facts, 2)


@register
class N5(_Research):
    strategy_id, label = "n5", LABELS["n5"]

    def decide(self, market):
        opened, why = _hour_open(market, 14400)
        if opened is None:
            return _hold(why)
        base = HypA().decide(types.SimpleNamespace(candles=market.candles[-240:], timeframe=market.timeframe,
                                                   symbol=getattr(market, "symbol", "")))
        if base["action"] == "HOLD":
            return _hold("no H-A compression break on H4")
        trend = _daily_trend(market.candles, 14400)
        if trend is None:
            return _hold("daily trend unknown (fewer than 80 completed days)")
        want = 1 if base["action"] == "BUY" else -1
        facts = [f"H-A {base['action']}", f"daily trend {trend:+d}"]
        if trend != want:
            return _hold("the compression break goes against the daily trend", facts)
        return _verdict(base["action"], "H4 compression break with the daily trend", facts, 2)


def new_errors():
    return {"bars": 0, "indicator_errors": 0, "strategy_errors": {}, "first_error": {}}


def modes_for(tf, symbol):
    return [m for m in MODES if tf in TIMEFRAMES[m] and (m not in SYMBOLS_ONLY or symbol in SYMBOLS_ONLY[m])]


def generate(candles, symbol, tf, modes=None):
    """({mode: [(signal_bar_index, +1/-1, atr)]}, errors). The ATR is the causal ATR(14) of
    research.baseline. A decision sees at most WINDOWS[mode] bars up to the signal bar."""
    modes = list(modes) if modes is not None else modes_for(tf, symbol)
    insts = {m: strategy_api_get(m) for m in modes}
    atr = baseline.atr_series(candles)
    errors = new_errors()
    out = {m: [] for m in modes}
    tfs = TF_STRING[tf]
    for i in range(30, len(candles) - 1):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        errors["bars"] += 1
        for m in modes:
            w = candles[max(0, i - WINDOWS[m] + 1):i + 1]
            try:
                v = insts[m].decide(types.SimpleNamespace(candles=w, timeframe=tfs, symbol=symbol))
            except Exception as e:                        # counted, never swallowed
                errors["strategy_errors"][m] = errors["strategy_errors"].get(m, 0) + 1
                errors["first_error"].setdefault(m, f"bar {i}: {type(e).__name__}: {str(e)[:160]}")
                continue
            act = str(v.get("action") or "HOLD").upper()
            if act in ("BUY", "SELL"):
                out[m].append((i, 1 if act == "BUY" else -1, float(a)))
    return out, errors


def strategy_api_get(mode):
    from apex import strategy_api
    return strategy_api.get(mode)
