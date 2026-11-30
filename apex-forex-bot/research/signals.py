"""Entry signals per bar per strategy, computed as if flat.

The strategy modules are the platform's own (apex.strategy_api registry), fed
exactly what the live loop feeds them: the last 240 bars up to and including the
signal bar, indicators and the strategy bundle from those bars only. Strategy
exits are NOT used: every trade ends on the simulator's fixed stop, target or
time-out, so entries are what is being judged.

Not modelled here, on purpose and stated in the report: trailing and
break-even, session/news/regime/EV filters of the live loop, the daily-loss stop.
"""
WINDOW = 240

ALL_MODES = ["auto", "breakout", "opening_range", "session_breakout", "momentum", "mean_reversion",
             "vol_regime", "zscore", "evc", "fibonacci", "fvg", "ifvg", "liquidity_sweep",
             "supply_demand", "trend"]

# Strategies whose input needs real volume. On data without volume they are
# reported as not testable; volume is never replaced by a 'normal' value.
VOLUME_DEPENDENT = {"evc"}


def testable(mode, has_volume):
    if mode in VOLUME_DEPENDENT and not has_volume:
        return False, "not testable: volume unavailable"
    return True, ""


def new_errors():
    return {"bars": 0, "indicator_errors": 0, "strategy_errors": {}, "first_error": {}}


def _note(errors, key, i, exc):
    errors["first_error"].setdefault(key, f"bar {i}: {type(exc).__name__}: {str(exc)[:160]}")


def generate(candles, symbol, modes, timeframe="H1", window=WINDOW, registry=None):
    """({mode: [(signal_bar_index, +1/-1, atr)]}, errors).

    `registry` maps mode -> an object with .signal(Market); by default the
    platform's own strategy_api registry. An exception is NEVER swallowed
    silently: a bar whose indicators fail is counted in errors["indicator_errors"],
    a strategy that raises is counted per mode in errors["strategy_errors"], and
    the first message of each is kept. The caller decides what a non-zero count
    means (research.runstatus)."""
    from apex import indicators, strategies, strategy_api
    from apex.strategy_api import Market
    if registry is None:
        strategy_api.load_builtins()
        registry = {m: strategy_api.get(m) for m in modes}
    missing = [m for m in modes if registry.get(m) is None]
    if missing:
        raise RuntimeError(f"strategies not registered: {missing}")
    out = {m: [] for m in modes}
    errors = new_errors()
    for i in range(window, len(candles) - 1):
        errors["bars"] += 1
        w = candles[i - window + 1:i + 1]
        try:
            ind = indicators.analyze(w, symbol)
            strat = strategies.analyze(w)
        except Exception as e:
            errors["indicator_errors"] += 1
            _note(errors, "indicators", i, e)
            continue
        atr = float(ind.get("atr") or 0)
        if atr <= 0:
            continue
        for m in modes:
            try:
                v = registry[m].signal(Market(w, symbol=symbol, indicators=ind, strat=strat, open_position=None,
                                              price=w[-1]["close"], timeframe=timeframe)) or {}
            except Exception as e:
                errors["strategy_errors"][m] = errors["strategy_errors"].get(m, 0) + 1
                _note(errors, m, i, e)
                continue
            a = str(v.get("action") or v.get("signal") or "HOLD").upper()
            if a in ("BUY", "SELL"):
                out[m].append((i, 1 if a == "BUY" else -1, atr))
    return out, errors


def session_counts(candles, signals_by_mode, session_of):
    """Per strategy: how many signals fell on a bar whose session is 'closed',
    judged by the SIGNAL bar (the bar the strategy decided on) and, separately, by
    the ENTRY bar (the next bar, where the fill happens). A signal read at 20:00
    UTC is decided in New York and fills at 21:00, which is 'closed'; that is why
    entry-bar and signal-bar labels differ. `session_of` maps an epoch to a key."""
    out = {}
    for m, sigs in signals_by_mode.items():
        sig_closed = sum(1 for i, _, _ in sigs if session_of(candles[i]["time"]) == "closed")
        entry_closed = sum(1 for i, _, _ in sigs if session_of(candles[i + 1]["time"]) == "closed")
        out[m] = {"signals": len(sigs), "signal_bar_closed": sig_closed, "entry_bar_closed": entry_closed}
    return out
