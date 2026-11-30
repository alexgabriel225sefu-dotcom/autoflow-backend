"""The five pre-registered exit models (research v3) and the swap cost.

Written down BEFORE any result was computed; nothing here is tuned and no model can
be added later (the count of five is part of the multiple-testing bar).

  X1  fixed 1:1     stop 2.0 x ATR, target 2.0 x ATR
  X2  fixed 1:2     stop 2.0 x ATR, target 4.0 x ATR
  X3  fixed 1:3     stop 2.0 x ATR, target 6.0 x ATR
  X4  ATR trailing  initial stop 2.5 x ATR; afterwards the stop sits 2.5 x ATR behind the
                    BEST CLOSE since entry, only ever tightens; no target
  X5  time exit     close at the close of the 12th bar (the entry bar is the first), with a
                    protective stop of 3.0 x ATR

The 20-pip floor from research/sim.py stays. For the fixed models a floored stop keeps
the model's OWN reward-to-risk (sim.stop_distances would reset every target to 2x the
floor, which would make X1, X2 and X3 identical whenever the floor is active).

Fills, gaps, spread, slippage, commission, both intrabar bounds and the censored flag
are exactly those of research/sim.py: X1..X3 call sim.simulate_trade, X4 and X5 use the
same bar loop with a moving stop or a time limit. The result dict has the same keys, so
sim.reprice (cost sensitivity) works on all of them: for X4 "sl_level" is the stop level
IN FORCE when the trade ended.

SWAP. An overnight cost per rollover, charged on positions held across 22:00 UTC. A
Wednesday rollover counts three nights; Saturday and Sunday rollovers do not exist.
The per-night values below are ASSUMPTIONS, not broker data.
"""
import datetime as dt
import math

from research import costs, sim

MODELS = {
    "X1": {"kind": "fixed", "sl": 2.0, "tp": 2.0, "label": "fixed 1:1 (stop 2.0 ATR, target 2.0 ATR)"},
    "X2": {"kind": "fixed", "sl": 2.0, "tp": 4.0, "label": "fixed 1:2 (stop 2.0 ATR, target 4.0 ATR)"},
    "X3": {"kind": "fixed", "sl": 2.0, "tp": 6.0, "label": "fixed 1:3 (stop 2.0 ATR, target 6.0 ATR)"},
    "X4": {"kind": "trail", "sl": 2.5, "trail": 2.5, "label": "ATR trailing stop (2.5 ATR behind the best close)"},
    "X5": {"kind": "time", "sl": 3.0, "bars": 12, "label": "time exit after 12 bars (protective stop 3.0 ATR)"},
}

# Per-night swap, in pips of the symbol, charged on BOTH sides (a conservative simplification:
# real swaps differ by side and can be positive). ASSUMPTIONS pending broker data.
SWAP_PIPS_PER_NIGHT = {"EURUSD": 0.6, "GBPUSD": 0.6, "USDJPY": 0.5, "XAUUSD": 3.0}
SWAP_NOTE = ("ASSUMPTION pending real broker swap tables: a flat per-night cost in pips on both sides, "
             "rollover at 22:00 UTC Mon-Fri, Wednesday counts three nights. Real swaps vary by side and "
             "broker, can be positive, and the rollover hour moves with daylight saving.")
ROLLOVER_HOUR_UTC = 22


def spec_of(model):
    """A pre-registered model by name, or a hypothesis's own exit spec (a dict, e.g. N3's)."""
    return model if isinstance(model, dict) else MODELS[model]


def geometry(model, atr, symbol, ref_price, floor_pips=20.0):
    """(stop distance, target distance or None) in price units for a model."""
    m = spec_of(model)
    floor = costs.price_of(symbol, floor_pips, ref_price)
    sl = m["sl"] * float(atr)
    if m["kind"] == "fixed":
        tp = m["tp"] * float(atr)
        if sl < floor:
            tp = floor * (m["tp"] / m["sl"])            # the model keeps its own reward-to-risk
            sl = floor
        return sl, tp
    return max(sl, floor), None


def _dynamic(candles, entry_idx, direction, sl_d, trail_d, time_bars, symbol, cost, max_hold):
    """X4 / X5: the sim.simulate_trade loop with a moving stop (X4) or a time limit (X5)."""
    d = 1 if direction > 0 else -1
    o0 = candles[entry_idx]["open"]
    hs = costs.price_of(symbol, cost.spread_pips / 2.0, o0)
    slip = costs.price_of(symbol, cost.slippage_pips, o0)
    comm = costs.price_of(symbol, cost.commission_pips, o0)
    entry = o0 + d * (hs + slip)
    sl = entry - d * sl_d
    window_end = entry_idx + (time_bars if time_bars else max_hold) - 1
    last = min(len(candles) - 1, window_end)
    best = None
    pack = None
    j = entry_idx
    for j in range(entry_idx, last + 1):
        b = candles[j]
        xo = b["open"] - d * hs                              # exit-side open: BUY exits on the bid, SELL on the ask
        if d == 1:
            stop_hit, gap_stop = b["low"] - hs <= sl, xo <= sl
        else:
            stop_hit, gap_stop = b["high"] + hs >= sl, xo >= sl
        if j > entry_idx and gap_stop:
            pack = sim._exit_pack(entry, d, sl_d, xo, comm, hs, slip, 0.0, "stop_gap")
            break
        if stop_hit:
            pack = sim._exit_pack(entry, d, sl_d, sl - d * slip, comm, hs, slip, slip, "stop")
            break
        if trail_d:
            cl = b["close"] - d * hs                         # exit-side close
            best = cl if best is None else (max(best, cl) if d == 1 else min(best, cl))
            new = best - d * trail_d
            sl = max(sl, new) if d == 1 else min(sl, new)    # the stop only ever tightens
    censored = False
    if pack is None:
        j = last
        censored = window_end > len(candles) - 1
        why = "censored" if censored else "timeout"
        pack = sim._exit_pack(entry, d, sl_d, candles[j]["close"] - d * (hs + slip), comm, hs, slip, slip, why)
    return {"entry_idx": entry_idx, "censored": censored, "exit_idx": j, "dir": d, "entry": entry, "sl_d": sl_d,
            "sl_level": sl, "tp_level": math.nan, "amb": False,
            "exit_p": pack["exit"], "exit_o": pack["exit"], "reason_p": pack["reason"], "reason_o": pack["reason"],
            "r_p": pack["r"], "r_o": pack["r"], "cost_r_p": pack["cost_r"], "cost_r_o": pack["cost_r"],
            "r_gross_p": pack["r_gross"], "r_gross_o": pack["r_gross"]}


def simulate(candles, entry_idx, direction, atr, symbol, cost, model, max_hold=200, floor_pips=None):
    """One trade under a pre-registered exit model (or a hypothesis's own spec), filled at
    candles[entry_idx]["open"]."""
    m = spec_of(model)
    ref = candles[entry_idx]["open"]
    if floor_pips is None:
        floor_pips = max(20.0, 4.0 * cost.spread_pips)      # as the live loop and sim.run_signals
    sl_d, tp_d = geometry(model, atr, symbol, ref, floor_pips)
    if m["kind"] == "fixed":
        t = sim.simulate_trade(candles, entry_idx, direction, sl_d, tp_d, symbol, cost, max_hold)
    elif m["kind"] == "trail":
        t = _dynamic(candles, entry_idx, direction, sl_d, sl_d, None, symbol, cost, max_hold)   # trail distance = initial stop distance (2.5 ATR, or the floor)
    else:
        t = _dynamic(candles, entry_idx, direction, sl_d, None, m["bars"], symbol, cost, max_hold)
    t["model"] = model if isinstance(model, str) else "own"
    return t


def run_signals(candles, signals, symbol, cost, model, bar_seconds=None, max_hold=200):
    """Trades for (signal_bar_index, direction, atr) under one exit model, one position at a
    time (a signal read while a trade is open is skipped; one read on the exit bar is allowed
    because it fills on the NEXT bar). A signal whose next bar is not contiguous is skipped."""
    m = spec_of(model)
    trades, busy_until, n = [], -1, len(candles)
    skipped = 0
    for i, d, atr in sorted(signals):
        e = i + 1
        if i < busy_until or e >= n or not atr or atr <= 0:
            continue
        if bar_seconds and not sim.contiguous(candles, i, bar_seconds):
            skipped += 1
            continue
        t = simulate(candles, e, d, atr, symbol, cost, model, max_hold)
        t.update({"sig_i": i, "signal_time": candles[i]["time"], "entry_time": candles[e]["time"],
                  "time": candles[e]["time"], "exit_time": candles[t["exit_idx"]]["time"],
                  "atr": float(atr), "floor_active": t["sl_d"] > m["sl"] * float(atr) * (1 + 1e-12),
                  "ref_price": candles[e]["open"]})
        trades.append(t)
        busy_until = t["exit_idx"]
    run_signals.skipped_gap = skipped
    return trades


def reprice(candles, base, symbol, cost):
    """Cost sensitivity: the same trade, re-costed (see sim.reprice)."""
    out = sim.reprice(candles, base, symbol, cost)
    out["model"] = base.get("model")
    return out


def nights_charged(entry_epoch, exit_bar_open_epoch, bar_seconds):
    """Weighted rollovers between the entry fill and the CLOSE of the exit bar (the exit
    happened somewhere inside that bar, so its closing time is the conservative end).
    A rollover is 22:00 UTC on Mon..Fri, Wednesday counts 3, Saturday/Sunday none, and one
    only counts if it is strictly after the entry."""
    end = float(exit_bar_open_epoch) + float(bar_seconds)
    entry = float(entry_epoch)
    day = dt.datetime.fromtimestamp(entry, dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    n = 0
    while True:
        roll = day + dt.timedelta(hours=ROLLOVER_HOUR_UTC)
        ts = roll.timestamp()
        if ts > end:
            break
        if ts > entry and roll.weekday() < 5:
            n += 3 if roll.weekday() == 2 else 1
        day += dt.timedelta(days=1)
    return n


def swap_cost_r(symbol, nights, sl_d, ref_price):
    """The swap as a share of this trade's own risk (R), from the ASSUMED per-night pips."""
    if not nights:
        return 0.0
    return costs.price_of(symbol, SWAP_PIPS_PER_NIGHT[symbol] * nights, ref_price) / float(sl_d)
