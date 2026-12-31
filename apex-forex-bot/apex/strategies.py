"""Legendary-trader strategy engine (port of strategies.js).

Turtle breakout, Livermore structure, Soros momentum, PTJ defense (daily loss
and drawdown limits), Druckenmiller position sizing.

The Seykota loss-streak defense — stand aside after three losses in a row —
was removed at the owner's instruction. The streak is still counted; it just
no longer stops or shrinks anything. See `should_stop`.
"""
import math
import time
from datetime import datetime, timezone

_sessions = {}  # user_id → per-user session dict (thread-safe: each user has its own)
_unread = set()  # users whose stored session could not be read yet
_symbol_sessions = {}  # (user_id, symbol) → per-symbol loss-streak dict


def _trading_day():
    """The trading day is the UTC date: not the server's zone, not the broker's."""
    return datetime.now(timezone.utc).date().isoformat()


def _default_session():
    return {
        "consecutiveLosses": 0,
        "consecutiveWins": 0,
        "dailyTrades": 0,
        "dailyPnL": 0.0,
        "dailyPnLPct": 0.0,
        "lastResetDay": _trading_day(),
        "peakBalance": None,
        "totalTrades": 0,
        "lastLossAt": 0.0,
    }

session = _default_session()  # legacy compat for single-user code paths

def get_session(user_id=None):
    if user_id is None:
        return session
    if user_id not in _sessions or user_id in _unread:
        # Restore the persisted copy so a restart can't wipe the circuit
        # breakers (daily loss/trade counters, consecutive losses, peak
        # balance for the drawdown limit) mid-day.
        try:
            from apex import user_store
            saved = user_store.read_field_strict(user_id, "strategy_session")
        except Exception as e:
            # Not a clean day: an unknown one. daily_pnl() answers None, nothing
            # is persisted over the stored copy, and the next call tries again.
            if user_id not in _unread:
                print(f"[STRATEGY:{user_id}] stored session could not be read "
                      f"({type(e).__name__}); no new trades until it is")
            _unread.add(user_id)
            return _sessions.setdefault(user_id, _default_session())
        s = _default_session()
        if isinstance(saved, dict):
            s.update({k: saved[k] for k in s if k in saved})
        _unread.discard(user_id)
        since = _sessions.get(user_id)
        _sessions[user_id] = s
        # Roll the day over right here, before anything reads this session —
        # a restored session can be several days stale (see _roll_day), and a
        # reader that never calls should_stop()/record_trade() first (the
        # dashboard, /report) must not be the one to see yesterday's count.
        _roll_day(s, user_id)
        if since:
            _add_since_outage(s, since, user_id)
    return _sessions[user_id]


def _add_since_outage(s, since, user_id):
    """Add what happened while the stored session could not be read."""
    peaks = [p for p in (s["peakBalance"], since["peakBalance"]) if p is not None]
    s["peakBalance"] = max(peaks) if peaks else None
    if not since["totalTrades"] and not since["dailyPnL"]:
        return
    s["totalTrades"] += since["totalTrades"]
    if since["lastResetDay"] == s["lastResetDay"]:
        for key in ("dailyTrades", "dailyPnL", "dailyPnLPct"):
            if isinstance(s[key], (int, float)):  # otherwise it stays unknown
                s[key] += since[key]
    if since["consecutiveWins"]:
        s["consecutiveWins"], s["consecutiveLosses"] = since["consecutiveWins"], 0
    elif since["consecutiveLosses"]:
        s["consecutiveLosses"] += since["consecutiveLosses"]
        s["consecutiveWins"] = 0
    s["lastLossAt"] = max(s["lastLossAt"], since["lastLossAt"])
    _persist_session(user_id)


def daily_pnl(user_id):
    """Today's realised P&L, or None when it is not known.

    None is never zero: a caller that sizes or allows a trade must refuse it.
    """
    value = get_session(user_id).get("dailyPnL")
    if user_id in _unread or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _persist_session(user_id):
    if user_id is None:
        return
    session_now = get_session(user_id)
    if user_id in _unread:
        return  # never write a partial day over the stored one
    try:
        from apex import user_store
        user_store.update(user_id, {"strategy_session": dict(session_now)})
    except Exception as e:
        print(f"[STRATEGY:{user_id}] session persist failed: {e}")


def rescale_peak(old_balance, new_balance, user_id=None):
    """Move the drawdown peak onto a new capital base after a deposit or a
    withdrawal.

    Cash in or out changes how big the account is, not how well it has traded,
    so the peak has to follow — PROPORTIONALLY. Scaling preserves the drawdown
    percentage the account was actually carrying; shifting the peak by the cash
    delta instead does not, and leaves it stranded far above the new base
    whenever the account was already below its peak:

        peak 6309.44, balance 6256.97 (a real -0.83% drawdown), withdraw to 10.74
          by delta        -> peak   63.21  -> reads as -83.0%  (still halted)
          proportionally  -> peak   10.83  -> reads as  -0.83% (the truth)

    This matters because should_stop() halts on that percentage and the peak
    only ever ratchets upward. Get it wrong and the account is bricked: no
    trade can run to recover it, a restart reloads the same peak, and no
    operator setting reaches it. A client who grows a small deposit, withdraws
    the profit and starts again would hit that every time.
    """
    s = get_session(user_id)
    peak = s.get("peakBalance")
    try:
        peak, old_balance, new_balance = (float(peak), float(old_balance),
                                          float(new_balance))
    except (TypeError, ValueError):
        return
    if peak <= 0 or old_balance <= 0 or new_balance <= 0:
        return
    s["peakBalance"] = max(peak * (new_balance / old_balance), new_balance)
    _persist_session(user_id)
    print(f"[STRATEGY:{user_id or '?'}] capital base {old_balance:.2f} -> "
          f"{new_balance:.2f} (deposit/withdrawal, not a trading loss) — "
          f"drawdown peak rescaled {peak:.2f} -> {s['peakBalance']:.2f}")


def reset_peak(balance, user_id=None):
    """Drop the drawdown peak to `balance` — the clean-slate path behind
    /resetstats, which promises stats "start fresh from this moment" but used
    to leave the persisted peak untouched, so a stale peak could keep the bot
    halted straight through a reset the user believed had cleared it."""
    s = get_session(user_id)
    try:
        s["peakBalance"] = max(0.0, float(balance))
    except (TypeError, ValueError):
        return
    _persist_session(user_id)
    print(f"[STRATEGY:{user_id or '?'}] drawdown peak reset -> {s['peakBalance']:.2f}")


def _default_symbol_session():
    return {"consecutiveLosses": 0, "consecutiveWins": 0, "lastLossAt": 0.0}


def _symbol_key(user_id, symbol):
    return f"{user_id}::{(symbol or '').upper()}"


def get_symbol_session(user_id, symbol):
    """Per-(user, symbol) loss streak — a whipsaw on one instrument must not
    freeze trading on every other instrument the account watches."""
    key = _symbol_key(user_id, symbol)
    if key not in _symbol_sessions:
        s = _default_symbol_session()
        try:
            from apex import user_store
            saved = user_store.load(key).get("symbol_session")
            if isinstance(saved, dict):
                s.update({k: saved[k] for k in s if k in saved})
        except Exception:
            pass
        _symbol_sessions[key] = s
    return _symbol_sessions[key]


def _persist_symbol_session(user_id, symbol):
    key = _symbol_key(user_id, symbol)
    try:
        from apex import user_store
        user_store.update(key, {"symbol_session": dict(get_symbol_session(user_id, symbol))})
    except Exception as e:
        print(f"[STRATEGY:{key}] symbol session persist failed: {e}")


def _roll_day(s, user_id):
    """Reset the daily counters if `s` still belongs to a previous day, and
    persist the roll-over immediately — nothing else writes a fresh-day
    session to disk on its own. record_trade() is the only other writer, and
    several of its call sites in the tick loop run BEFORE should_stop() — a
    trade that closes early in the first tick after a restart would otherwise
    increment and persist YESTERDAY's stale count instead of today's."""
    today = _trading_day()
    if s["lastResetDay"] != today:
        s["dailyTrades"] = 0
        s["dailyPnL"] = 0.0
        s["dailyPnLPct"] = 0.0
        s["lastResetDay"] = today
        print(f"[STRATEGY:{user_id or '?'}] 🌅 New day — counters reset.")
        _persist_session(user_id)


def _reset_daily_if_needed(user_id=None):
    _roll_day(get_session(user_id), user_id)


def should_stop(balance, start_balance, max_daily_loss_pct=3.0,
                max_dd_pct=20.0, user_id=None, symbol=None, floating_pnl=None):
    """Circuit breaker — per-user when user_id is provided.

    Two limits, both measured in MONEY: the daily loss percentage and the
    drawdown from peak. Both are account-wide, because they protect total
    capital rather than one instrument.

    There is no cap on trades per day — a good setup is a good setup however
    many came before it — and, since the owner removed it, no limit based on
    a run of losing RESULTS. See the note in the body for what that rule was
    and why it existed.

    `symbol` is still accepted: the per-instrument streak is counted and
    persisted for the journal and the dashboard. It no longer gates anything.
    """
    _reset_daily_if_needed(user_id)
    s = get_session(user_id)
    reasons, codes = [], []
    if s["peakBalance"] is None or balance > s["peakBalance"]:
        s["peakBalance"] = balance
        _persist_session(user_id)      # a restart must not forget a new high
    # THE SEYKOTA "3 LOSSES IN A ROW" STAND-ASIDE IS REMOVED, at the owner's
    # instruction. It used to halt entries on an instrument for an hour after
    # three consecutive losses.
    #
    # It is worth recording what it was for, because removing it removes a
    # real protection: three losses in a row is usually either a market the
    # strategy does not suit or the beginning of revenge trading, and an hour
    # away from the screen costs one setup and can save several. It also had
    # a history — an earlier version cleared only on a WIN, which deadlocked
    # an account for 37 hours, since the bot cannot win a trade it is
    # forbidden from entering. The cooldown was the fix for that.
    #
    # What remains, and is what actually protects the account: the daily loss
    # limit and the drawdown-from-peak limit below. Both are about how much
    # money is gone, which is the question that matters — rather than how
    # many results in a row were red, which a single mis-journaled close can
    # get wrong.
    #
    # The streak is still COUNTED (strategy_session.consecutiveLosses) so the
    # journal and the dashboard keep telling the truth about what happened.
    # It just no longer stops anything.
    # Open LOSSES count toward the daily stop when the broker reports them
    # (`floating_pnl`, passed only when it is the broker's own figure). A day
    # 2.5% down realised with 2% more open was 4.5% down in equity against a
    # 4% stop, and kept opening trades. Open profit does not count: it may
    # never be banked, and must not buy room for more realised losses. The
    # stored dailyPnL stays the realised figure; nothing is closed here.
    _float_loss = 0.0
    try:
        _f = float(floating_pnl) if floating_pnl is not None else 0.0
        if _f == _f and _f < 0:          # NaN-safe
            _float_loss = _f
    except (TypeError, ValueError):
        _float_loss = 0.0
    # An unknown day does not halt the loop, which also manages open positions.
    # The entry path refuses new trades on it instead (see daily_pnl).
    _day = (daily_pnl(user_id) or 0.0) + _float_loss
    daily_dd_pct = (_day / start_balance) * 100 if start_balance else 0
    if daily_dd_pct < -abs(max_daily_loss_pct):
        _incl = (f" incl. ${abs(_float_loss):.2f} floating" if _float_loss else "")
        reasons.append(f"Daily loss exceeded -{abs(max_daily_loss_pct):g}% "
                       f"(${abs(_day):.2f}{_incl}) — daily stop")
        codes.append("DAILY_LOSS")
    peak_dd = ((balance - s["peakBalance"]) / s["peakBalance"]) * 100 if s["peakBalance"] else 0
    if peak_dd < -abs(max_dd_pct):
        reasons.append(
            f"Drawdown from peak: {peak_dd:.1f}% (limit {abs(max_dd_pct):g}%) "
            f"— balance ${balance:,.2f} vs peak ${s['peakBalance']:,.2f} "
            f"— capital protection stop")
        codes.append("ACCOUNT_LOSS")
    if balance < 1:
        reasons.append("Balance under $1 — cannot trade")
    return {"stop": len(reasons) > 0, "reasons": reasons, "codes": codes}


def turtle_breakout(candles):
    PERIOD = 20
    if len(candles) < PERIOD + 2:
        return {"signal": None, "high20": None, "low20": None, "nearSignal": None, "breakoutStr": "NONE"}
    lookback = candles[-(PERIOD + 1):-1]
    current = candles[-1]
    prev = candles[-2]
    high20 = max(c["high"] for c in lookback)
    low20 = min(c["low"] for c in lookback)
    rng = high20 - low20
    buy_bo = current["close"] > high20 and prev["close"] <= high20
    sell_bo = current["close"] < low20 and prev["close"] >= low20
    near_high = current["close"] > high20 * 0.995 and not buy_bo
    near_low = current["close"] < low20 * 1.005 and not sell_bo
    return {
        "signal": "BUY" if buy_bo else ("SELL" if sell_bo else None),
        "nearSignal": "BUY" if near_high else ("SELL" if near_low else None),
        "high20": round(high20, 6), "low20": round(low20, 6), "range": round(rng, 6),
        "breakoutStr": "STRONG" if (buy_bo or sell_bo) else ("NEAR" if (near_high or near_low) else "NONE"),
    }


def livermore_structure(candles):
    if len(candles) < 12:
        return {"trend": "NEUTRAL", "strength": 0}
    last12 = candles[-12:]
    h1, h2 = last12[:6], last12[6:]
    h1_high = max(c["high"] for c in h1)
    h2_high = max(c["high"] for c in h2)
    h1_low = min(c["low"] for c in h1)
    h2_low = min(c["low"] for c in h2)
    higher_highs = h2_high > h1_high
    higher_lows = h2_low > h1_low
    lower_highs = h2_high < h1_high
    lower_lows = h2_low < h1_low
    closes = [c["close"] for c in last12]
    slope = (closes[-1] - closes[0]) / closes[0] * 100
    if higher_highs and higher_lows and slope > 0:
        return {"trend": "BULLISH", "strength": 0.85, "reason": "HH+HL structure"}
    if lower_highs and lower_lows and slope < 0:
        return {"trend": "BEARISH", "strength": 0.85, "reason": "LH+LL structure"}
    if higher_highs and not higher_lows:
        return {"trend": "BULLISH", "strength": 0.55, "reason": "HH only"}
    if lower_lows and not lower_highs:
        return {"trend": "BEARISH", "strength": 0.55, "reason": "LL only"}
    return {"trend": "NEUTRAL", "strength": 0.2, "reason": "Mixed structure"}


def soros_momentum(candles, velocity_thr=None, symbol=None):
    if len(candles) < 8:
        return {"momentum": 0, "direction": "NEUTRAL", "velocity": 0}
    if velocity_thr is None:
        velocity_thr = 0.3
    recent = candles[-8:]
    wins = sum(1 for c in recent if c["close"] > c["open"])
    bull_pct = wins / len(recent)
    closes = [c["close"] for c in recent]
    velocity = (closes[-1] - closes[0]) / closes[0] * 100
    if bull_pct >= 0.75 and velocity > velocity_thr:
        return {"momentum": bull_pct, "direction": "BULLISH", "velocity": velocity}
    if bull_pct <= 0.25 and velocity < -velocity_thr:
        return {"momentum": 1 - bull_pct, "direction": "BEARISH", "velocity": velocity}
    return {"momentum": 0.5, "direction": "NEUTRAL", "velocity": velocity}


def mean_reversion(candles, period=20, threshold=2.0):
    """Z-score of price vs SMA — flags stretched moves likely to snap back."""
    if len(candles) < period + 1:
        return {"signal": None, "zscore": 0, "stretched": False}
    closes = [c["close"] for c in candles[-period:]]
    mean = sum(closes) / period
    std = (sum((c - mean) ** 2 for c in closes) / period) ** 0.5
    price = candles[-1]["close"]
    z = (price - mean) / std if std else 0
    return {
        "signal": "SELL" if z > threshold else ("BUY" if z < -threshold else None),
        "zscore": round(z, 2),
        "stretched": abs(z) > threshold,
        "mean": round(mean, 6),
    }


def druckenmiller_multiplier(confidence, criteria_score, livermore, turtle):
    mult = 1.0
    if confidence >= 85 and criteria_score >= 5:
        mult *= 1.3
    elif confidence >= 80 and criteria_score >= 4:
        mult *= 1.1
    elif confidence < 75 or criteria_score < 3:
        mult *= 0.6
    if turtle and turtle.get("breakoutStr") == "STRONG":
        mult *= 1.2
    if livermore and (livermore.get("strength") or 0) >= 0.8:
        mult *= 1.1
    return min(1.2, max(0.4, mult))


def record_trade(won, pnl_amount, start_balance, user_id=None, symbol=None):
    """Account-wide daily P&L/trade counters always update here. The
    consecutive-loss streak (Seykota rule) is tracked per `symbol` when given,
    so it no longer bleeds across instruments.

    Rolls the day over first: several call sites in the tick loop close a
    trade BEFORE should_stop() runs that same tick, so this cannot assume the
    day boundary has already been handled — otherwise a stale count from a
    previous day gets incremented and persisted instead of starting at 1."""
    _reset_daily_if_needed(user_id)
    s = get_session(user_id)
    s["totalTrades"] += 1
    s["dailyTrades"] += 1
    s["dailyPnL"] += pnl_amount
    s["dailyPnLPct"] = (s["dailyPnL"] / start_balance) * 100 if start_balance else 0
    loss_s = get_symbol_session(user_id, symbol) if symbol else s
    if won:
        loss_s["consecutiveWins"] += 1
        loss_s["consecutiveLosses"] = 0
    else:
        loss_s["consecutiveLosses"] += 1
        loss_s["consecutiveWins"] = 0
        loss_s["lastLossAt"] = time.time()
    icon = "✅" if won else "❌"
    tag = f"{symbol} " if symbol else ""
    print(f"[STRATEGY:{user_id or '?'}] {icon} {tag}Streak: {loss_s['consecutiveLosses']} losses / "
          f"{loss_s['consecutiveWins']} wins | Today: {s['dailyTrades']} trades | "
          f"Daily PnL: {'+' if s['dailyPnL'] >= 0 else ''}${s['dailyPnL']:.4f}")
    _persist_session(user_id)
    if symbol:
        _persist_symbol_session(user_id, symbol)


def record_partial(pnl_amount, start_balance, user_id=None):
    """Count the closed part of a position that is still open.

    It is today's money, but not a finished trade: the trade count and the
    winning or losing streak wait for the rest of the position."""
    _reset_daily_if_needed(user_id)
    s = get_session(user_id)
    s["dailyPnL"] += pnl_amount
    s["dailyPnLPct"] = (s["dailyPnL"] / start_balance) * 100 if start_balance else 0
    _persist_session(user_id)


def cooldown_remaining(cooldown_min, user_id=None, symbol=None):
    """Ed Seykota: after a loss, the worst trade is the revenge trade.
    Returns minutes left until entries are allowed again (0 = clear).
    Scoped to `symbol` when given (see should_stop/record_trade)."""
    s = get_symbol_session(user_id, symbol) if symbol else get_session(user_id)
    if not s["lastLossAt"] or cooldown_min <= 0:
        return 0
    elapsed = (time.time() - s["lastLossAt"]) / 60
    return 0 if elapsed >= cooldown_min else int(cooldown_min - elapsed) + 1


def htf_trend(candles):
    """Higher-timeframe trend via EMA50 (Livermore: trade WITH the tape).
    Price above rising EMA = BULLISH, below falling EMA = BEARISH, else NEUTRAL."""
    if not candles or len(candles) < 55:
        return "NEUTRAL"
    closes = [c["close"] for c in candles]
    k = 2 / 51
    ema = sum(closes[:50]) / 50
    ema_prev = ema
    for px in closes[50:]:
        ema_prev = ema
        ema = px * k + ema * (1 - k)
    price = closes[-1]
    if price > ema and ema >= ema_prev:
        return "BULLISH"
    if price < ema and ema <= ema_prev:
        return "BEARISH"
    return "NEUTRAL"


def analyze(candles):
    return {
        "turtle": turtle_breakout(candles),
        "livermore": livermore_structure(candles),
        "soros": soros_momentum(candles),
        "meanReversion": mean_reversion(candles),
        "session": dict(session),
    }


def resample(candles, ratio=12):
    """Aggregate M5 candles into a higher timeframe (12 → H1)."""
    out = []
    for i in range(0, len(candles) - ratio + 1, ratio):
        grp = candles[i:i + ratio]
        out.append({"time": grp[0].get("time"), "open": grp[0]["open"],
                    "close": grp[-1]["close"],
                    "high": max(c["high"] for c in grp),
                    "low": min(c["low"] for c in grp),
                    "volume": sum(c.get("volume", 0) for c in grp)})
    return out


def detect_regime(candles, symbol=None):
    """Classify the market so the AUTO strategy can pick the right engine.

    Self-calibrating (ratios, not absolute thresholds), so it works the same
    on EURUSD, gold or an index:
      trending  — clear structure + separated EMAs → trend following
      ranging   — flat, mean-reverting conditions  → mean reversion
      volatile  — ATR ≫ its own recent norm        → breakout, half risk
      quiet     — ATR ≪ norm                       → stand aside
    """
    if len(candles) < 130:
        return {"regime": "unknown", "vol_ratio": 1.0, "label": "warming up"}
    trs = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c["high"] - c["low"], abs(c["high"] - p["close"]),
                       abs(c["low"] - p["close"])))
    atr_now = sum(trs[-14:]) / 14
    # Long reference window: a 100-bar base converges with the present after
    # ~1.5h of a new regime and stops detecting it. 400 bars (~33h of M5)
    # anchors "normal" firmly enough to flag both dead and violent tape.
    base_w = min(400, len(trs))
    atr_base = sum(trs[-base_w:]) / base_w
    vol_ratio = atr_now / atr_base if atr_base else 1.0

    closes = [c["close"] for c in candles]
    k50, k200 = 2 / 51, 2 / 201
    e50 = sum(closes[:50]) / 50
    e200 = sum(closes[:200]) / 200 if len(closes) >= 200 else e50
    for px in closes[50:]:
        e50 = px * k50 + e50 * (1 - k50)
    for px in closes[200:]:
        e200 = px * k200 + e200 * (1 - k200)
    sep_pct = abs(e50 - e200) / closes[-1] * 100 if closes[-1] else 0
    liv = livermore_structure(candles)

    if vol_ratio >= 1.8:
        return {"regime": "volatile", "vol_ratio": round(vol_ratio, 2),
                "label": f"high volatility ({vol_ratio:.1f}× normal) — breakout mode, half risk"}
    if vol_ratio <= 0.42:
        return {"regime": "quiet", "vol_ratio": round(vol_ratio, 2),
                "label": f"very low volatility ({vol_ratio:.1f}× normal) — standing aside"}
    # EMA-separation cutoff for "trending", at FX scale.
    sep_thr = 0.30
    if sep_pct >= sep_thr and liv.get("trend") in ("BULLISH", "BEARISH") and liv.get("strength", 0) >= 0.55:
        return {"regime": "trending", "vol_ratio": round(vol_ratio, 2),
                "label": f"{liv['trend'].lower()} trend — trend following"}
    return {"regime": "ranging", "vol_ratio": round(vol_ratio, 2),
            "label": "ranging market — mean reversion"}
