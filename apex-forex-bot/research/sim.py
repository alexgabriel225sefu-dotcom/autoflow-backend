"""Trade simulator: bid/ask fills, gap fills, and BOTH intrabar bounds.

The candle series is treated as MID. The quote type of the source feed
(Twelve Data) is not documented, so mid is an assumption, stated here and in
the report. From mid:

  BUY  enters at the ask  = open + half spread (+ slippage), exits on the bid
  SELL enters at the bid  = open - half spread (- slippage), exits on the ask

so spread is charged once, half on each side. A stop or target triggers when the
side that would FILL touches it (a BUY stop is hit by the bid low, which sits
one half-spread under the mid low).

Fill rules:
  * the signal is read at bar i's close; the trade fills at bar i+1's open
  * the entry bar counts, but only after the fill at its own open: its high
    and low can stop or target the trade, its open is never read as a gap
  * a later bar that OPENS through the stop fills at that open, not the stop
    level. A bar that opens through the target fills at that open (limit)
  * stop distance and target distance are fixed at entry
  * a stop and a market time-out carry the slippage; a limit target does not

Ambiguity: a bar that touches both stop and target after entry cannot be
ordered from OHLC. Both bounds are computed in the same pass (they only diverge
at that bar, and both trades end on it): the pessimistic bound takes the stop,
the optimistic bound takes the target. Nothing from another feed is mixed in.

Result is in R: net P&L / the trade's own stop distance. cost_r is the part of
that which is cost (spread both sides + slippage + commission) over the same
distance; r_gross = r + cost_r is the mid-price result before costs.
"""
from research import costs


def stop_distances(atr, symbol, ref_price, sl_mult=2.5, tp_mult=5.0, floor_pips=20.0):
    """The live loop's ATR stop: 2.5xATR stop, 5xATR target, never inside a floor.
    Below the floor the stop becomes the floor and the target twice the floor."""
    sl, tp = sl_mult * float(atr), tp_mult * float(atr)
    floor = costs.price_of(symbol, floor_pips, ref_price)
    if sl < floor:
        sl, tp = floor, 2.0 * floor
    return sl, tp


def floor_active(atr, symbol, ref_price, sl_mult=2.5, floor_pips=20.0):
    """True when the stop is raised to the floor, which also resets the target to
    2x the floor. Configurations that differ only in ATR multiples collapse into
    one whenever this is true."""
    return sl_mult * float(atr) < costs.price_of(symbol, floor_pips, ref_price)


def _exit_pack(entry, d, sl_d, fill, comm, hs, slip_in, slip_out, why):
    pnl = (fill - entry) * d - comm
    cost_price = hs + hs + slip_in + slip_out + comm
    return {"exit": fill, "reason": why, "r": pnl / sl_d, "cost_r": cost_price / sl_d,
            "r_gross": (pnl + cost_price) / sl_d}


def simulate_trade(candles, entry_idx, direction, sl_d, tp_d, symbol, cost, max_hold=200):
    """One trade filled at candles[entry_idx]["open"]. Returns both bounds."""
    d = 1 if direction > 0 else -1
    o0 = candles[entry_idx]["open"]
    hs = costs.price_of(symbol, cost.spread_pips / 2.0, o0)
    slip = costs.price_of(symbol, cost.slippage_pips, o0)
    comm = costs.price_of(symbol, cost.commission_pips, o0)
    entry = o0 + d * (hs + slip)
    sl = entry - d * sl_d
    tp = entry + d * tp_d
    window_end = entry_idx + max_hold - 1
    last = min(len(candles) - 1, window_end)

    def pack(fill, why, j, slip_out):
        return _exit_pack(entry, d, sl_d, fill, comm, hs, slip, slip_out, why)

    p = o = None
    j = entry_idx
    amb = False
    for j in range(entry_idx, last + 1):
        b = candles[j]
        xo = b["open"] - d * hs                      # exit-side prices: BUY exits on the bid, SELL on the ask
        if d == 1:
            worst, best = b["low"] - hs, b["high"] - hs
            stop_hit, tp_hit = worst <= sl, best >= tp
            gap_stop, gap_tp = xo <= sl, xo >= tp
        else:
            worst, best = b["high"] + hs, b["low"] + hs
            stop_hit, tp_hit = worst >= sl, best <= tp
            gap_stop, gap_tp = xo >= sl, xo <= tp
        if j > entry_idx and gap_stop:
            p = o = pack(xo, "stop_gap", j, 0.0)
            break
        if j > entry_idx and gap_tp:
            p = o = pack(xo, "target_gap", j, 0.0)
            break
        stop_fill = sl - d * slip
        if stop_hit and tp_hit:
            amb = True
            p = pack(stop_fill, "stop", j, slip)
            o = pack(tp, "target", j, 0.0)
            break
        if stop_hit:
            p = o = pack(stop_fill, "stop", j, slip)
            break
        if tp_hit:
            p = o = pack(tp, "target", j, 0.0)
            break
    censored = False
    if p is None:
        b = candles[last]
        j = last
        # The data ended before the hold window did: the position is still open.
        # It is marked at the last close and FLAGGED censored; it is never passed
        # off as a real time-out and never dropped silently.
        censored = window_end > len(candles) - 1
        p = o = pack(b["close"] - d * (hs + slip), "censored" if censored else "timeout", j, slip)
    return {"entry_idx": entry_idx, "censored": censored, "exit_idx": j, "dir": d, "entry": entry, "sl_d": sl_d,
            "sl_level": sl, "tp_level": tp, "amb": amb,
            "exit_p": p["exit"], "exit_o": o["exit"], "reason_p": p["reason"], "reason_o": o["reason"],
            "r_p": p["r"], "r_o": o["r"], "cost_r_p": p["cost_r"], "cost_r_o": o["cost_r"],
            "r_gross_p": p["r_gross"], "r_gross_o": o["r_gross"]}


def run_signals(candles, signals, symbol, cost, sl_mult=2.5, tp_mult=5.0, max_hold=200):
    """Trades for a list of (signal_bar_index, direction, atr). One position at
    a time: a signal read while a trade is open is skipped. A signal read on the
    bar a trade exits on is allowed, since it fills at the NEXT open."""
    trades, busy_until = [], -1
    n = len(candles)
    for i, d, atr in sorted(signals):
        e = i + 1
        if i < busy_until or e >= n or not atr or atr <= 0:
            continue
        floor = max(20.0, 4.0 * cost.spread_pips)    # the live loop: never inside 4x spread or 20 pips
        sl_d, tp_d = stop_distances(atr, symbol, candles[e]["open"], sl_mult, tp_mult, floor_pips=floor)
        t = simulate_trade(candles, e, d, sl_d, tp_d, symbol, cost, max_hold)
        t["sig_i"] = i
        t["time"] = candles[e]["time"]
        t["signal_time"] = candles[i]["time"]
        t["entry_time"] = candles[e]["time"]
        t["exit_time"] = candles[t["exit_idx"]]["time"]          # open time of the bar the exit happened in
        t["tp_d"] = tp_d
        t["floor_active"] = floor_active(atr, symbol, candles[e]["open"], sl_mult, floor)
        trades.append(t)
        busy_until = t["exit_idx"]
    return trades
