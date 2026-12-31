"""AI signal generation (port of ai.js). Groq (free) provides the second opinion."""
import re
import json
import requests
from apex import config as cfg
from apex import forex



def _context_line(symbol=None):
    """One extra line of market context for the AI prompt — upcoming
    high-impact calendar events for this pair. This is
    informational context the AI weighs alongside the technicals, never a
    standalone prediction and never a hard block on its own.

    `symbol` is the instrument actually being evaluated. Without it this fell
    back to the process-global cfg.SYMBOL, so an Auto-Pilot account scanning
    eight pairs got EUR_USD's news calendar attached to every one of them.
    """
    try:
        from apex import news
        _sym = (symbol or cfg.SYMBOL or "").upper()
        _flat = _sym.replace("_", "").replace("/", "").replace("-", "")
        currencies = ([_flat[:3], _flat[3:]] if len(_flat) == 6 and _flat.isalpha()
                      else [c for c in re.split(r"[_/]", _sym) if c])
        events = news.upcoming(currencies, hours=12, limit=3)
        if not events:
            return "- Upcoming high-impact news (next 12h): none scheduled"
        lines = "; ".join(f"{e['title']} ({e['currency']}) in {e['in_min']}m" for e in events)
        return (f"- Upcoming high-impact news (next 12h): {lines} — "
                "reduce confidence or stand aside if entry timing lands near release time")
    except Exception:
        return "- Market context: unavailable this tick — weigh technicals only"


def _extract_json(text):
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        raise ValueError("No JSON in response")
    return json.loads(m.group(0))


def _call_groq(prompt, *, max_tokens=400, timeout=15):
    if not cfg.GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY missing")
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        json={"model": "llama-3.3-70b-versatile",
              "messages": [{"role": "user", "content": prompt}],
              "max_tokens": max_tokens, "temperature": 0},
        headers={"Authorization": f"Bearer {cfg.GROQ_API_KEY}", "Content-Type": "application/json"},
        timeout=timeout)
    text = r.json()["choices"][0]["message"]["content"].strip()
    print("[AI] ✅ Groq (free) answered")
    return _extract_json(text)


_VALID_ACTIONS = ("BUY", "SELL", "HOLD")


def _validate_verdict(raw, *, symbol=None, user_id=None):
    """Normalise a model's reply into a verdict, or None if it isn't one.

    `_extract_json` only guarantees the text contained *some* JSON object. What
    reached the caller after that was trusted completely, and two real ways a
    model breaks the contract were being read as deliberate decisions:

      * `{"action": "buy"}` — lowercase. It matches neither the rule action
        ("BUY") nor "HOLD", so it fell through to the contradiction branch and
        BLOCKED the trade. The model agreed and the bot read agreement as a
        veto. Temperature 0 makes this rare, not impossible, and "Buy" or
        "BUY " with a trailing space do the same thing.
      * `{"reasoning": "..."}` with no action at all — `.get("action", "HOLD")`
        turned an unparseable answer into a confident neutral one, complete
        with the confidence penalty that a real HOLD earns.

    None means "the model did not give a usable verdict", which is a different
    thing from HOLD and must be handled as such by the caller.
    """
    if not isinstance(raw, dict):
        return None
    # Hard schema first (§40, §41). This checks what the shape check below
    # cannot: whether the reply is an answer to the question that was ASKED.
    # A well-formed verdict about a different instrument, or one carrying a
    # price the model produced itself, passes every structural test and is
    # exactly the failure mode that matters. The two layers are complementary
    # — this one rejects, the one below normalises what survives.
    try:
        from apex import ai_schema as _sch
        _clean, _why = _sch.safe_validate(
            raw, allowed_actions=frozenset(_VALID_ACTIONS), symbol=symbol,
            require_evidence=False)
        if _clean is None:
            print(f"[AI ❌] reply rejected by schema: {_why}")
            if user_id:
                try:
                    from apex import trade_events as _te
                    _te.record(user_id, _te.AI_REJECTED, symbol=symbol,
                               payload={"code": _why,
                                        "reply": str(raw)[:300]})
                except Exception:
                    pass
            return None
    except Exception as _se:
        # A validator failure is a rejection, not a bypass. The rule engine's
        # own verdict stands and trading continues without the model (§68).
        print(f"[AI ❌] schema check failed ({_se}) — treating as unusable")
        return None

    action = raw.get("action")
    if not isinstance(action, str):
        return None
    action = action.strip().upper()
    if action not in _VALID_ACTIONS:
        return None
    out = {"action": action, "reasoning": str(raw.get("reasoning", ""))[:300]}
    # Confidence is advisory here — the rule engine owns the number — so an
    # unusable one is dropped rather than failing the whole verdict.
    try:
        c = float(raw.get("confidence"))
        out["confidence"] = c * 100.0 if c <= 1.0 else c
    except (TypeError, ValueError):
        pass
    return out


# One entry per STRATEGY_MODES key, and tests/test_no_silent_strategy_substitution.py
# asserts the two sets are equal. The prompt reads _MODE_INTRO[mode] with a bare
# subscript on purpose: a .get(mode, "") default would hand the model a generic
# preamble for a mode nobody wrote one for, and it would answer confidently
# about a strategy it was never told the rules of. Missing is better as a
# failure than as a silence — and the equality test means it never gets that far.
_MODE_INTRO = {
    "auto": ("You are running REGIME-ADAPTIVE: the engine reads the live regime "
             "(trending, ranging, volatile, quiet) and applies the method that "
             "fits it, so judge the setup on the evidence in front of you "
             "rather than against one fixed style. Do not assume a trend, and "
             "do not assume a range."),
    "mean_reversion": ("Forex ranges far more than it trends, so your PRIMARY edge is MEAN REVERSION: "
                       "fade overbought/oversold extremes back to the mean (RSI + Bollinger Bands), and only "
                       "ride a move when the higher-timeframe trend is genuinely strong. This is the opposite "
                       "of a breakout-chasing bot."),
    "trend": ("Your PRIMARY edge is TREND FOLLOWING (Livermore: trade WITH the tape): identify the "
              "higher-timeframe trend and enter only in its direction — buy pullbacks to value in an uptrend, "
              "sell rallies in a downtrend. NEVER fade the trend, never chase an extended move."),
    "breakout": ("Your PRIMARY edge is BREAKOUT trading (Turtle rules): enter when price breaks a fresh "
                 "20-bar high/low with momentum and volatility expansion behind it, ride the expansion, and "
                 "exit on the opposite channel break. Skip exhausted or unconfirmed breaks."),
    "fibonacci": ("Your PRIMARY edge is FIBONACCI trading: identify the current swing and trade bounces "
                  "off key retracement levels (38.2%, 50%, 61.8%). Enter when price reaches a Fibonacci level "
                  "with confirmation from RSI and candle structure."),
    "fvg": ("Your PRIMARY edge is FAIR VALUE GAP (FVG) trading: identify 3-candle imbalance zones where "
            "price moved too fast (gap between candle 1 and candle 3), and enter when price returns to fill "
            "these gaps — institutional footprints of aggressive moves."),
    "ifvg": ("Your PRIMARY edge is INVERSE FVG trading: identify FVGs that have already been filled (invalidated) "
             "and now act as rejection zones — price gets repelled from these zones, providing reversal entries."),
    "supply_demand": ("Your PRIMARY edge is SUPPLY & DEMAND zone trading: identify areas where institutional "
                      "orders created strong impulsive moves (big candle bodies with high momentum), and enter "
                      "when price returns to the origin of that move — the supply/demand zone."),
    "liquidity_sweep": ("Your PRIMARY edge is LIQUIDITY SWEEP trading: identify false breakouts past swing "
                        "highs/lows (stop hunts) where price sweeps liquidity pools and reverses. Enter on the "
                        "reversal for high-probability mean-reversion back into the range."),
    "evc": ("Your PRIMARY edge is EQUILIBRIUM VOLUME CANDLE (EVC) trading: identify candles with balanced "
            "buyer/seller volume at key price levels (small body, equal wicks, average volume), signaling "
            "indecision that resolves into a directional move. Enter on the resolution."),
}


_MODE_RULES = {
    "mean_reversion": """- BUY (fade oversold dip, min 3/5): price in lower BB (<30%), RSI≤35 or bullish divergence, Stoch RSI K low, price stretched below EMA20, no strong downtrend
- SELL (fade overbought spike, min 3/5): price in upper BB (>70%), RSI≥65 or bearish divergence, Stoch RSI K high, price stretched above EMA20, no strong uptrend
- CLOSE when price reverts to the BB mid (the mean = your target)
- TREND GUARD: in a strong trend (EMA50 vs EMA200 widely separated) do NOT fade against it — only buy dips in an uptrend / sell rallies in a downtrend, else HOLD""",
    "trend": """- BUY (min 3/5): EMA50>EMA200 with price above EMA200, HH+HL market structure, pullback to/below EMA20 with RSI 35–60 (dip, not crash), MACD histogram positive, bullish momentum in recent candles
- SELL (min 3/5): EMA50<EMA200 with price below EMA200, LH+LL structure, rally to/above EMA20 with RSI 40–65, MACD histogram negative, bearish momentum
- NO TREND = NO TRADE: if EMAs are flat/tangled or structure is mixed, HOLD
- CLOSE early only if market structure flips hard against the position; otherwise let SL/TP work""",
    "breakout": """- BUY (min 3/5): fresh break of the 20-bar high, momentum agrees (recent candles bullish), MACD histogram positive, Bollinger bandwidth expanding, RSI not exhausted (<80)
- SELL (min 3/5): fresh break of the 20-bar low, bearish momentum, MACD negative, bandwidth expanding, RSI >20
- Never chase: if the break happened several candles ago or RSI is already extreme, HOLD
- CLOSE on an opposite 20-bar channel break; otherwise let SL/TP work""",
    "fibonacci": """- BUY (min 3/5): price touching a Fibonacci retracement level (38.2%, 50%, 61.8%) in an upswing, RSI not overbought, bullish candle pattern at level, higher-timeframe trend supports
- SELL (min 3/5): price touching a Fibonacci level in a downswing, RSI not oversold, bearish candle at level, trend supports
- HOLD if price is between levels with no clear reaction
- CLOSE at the next Fibonacci extension (127.2% or 161.8%) or if price breaks back through the entry level""",
    "fvg": """- BUY (min 3/5): price has returned to a bullish FVG zone, showing signs of holding (wick rejection, small body), market structure bullish (UPTREND), RSI not extreme
- SELL (min 3/5): price has returned to a bearish FVG zone with rejection signals, market structure bearish, RSI not oversold
- HOLD if price is not in any FVG zone or the zone is stale (>30 candles old)
- CLOSE when the gap is fully filled (price exits the other side of the zone) or at the origin of the impulse""",
    "ifvg": """- BUY (min 3/5): price rejected at an invalidated bearish FVG (it filled and is now acting as support), bullish candle structure, momentum turning up
- SELL (min 3/5): price rejected at an invalidated bullish FVG (now resistance), bearish candle, momentum turning down
- HOLD if no IFVG rejection is occurring
- CLOSE at the next structure level or if the IFVG zone is broken through cleanly""",
    "supply_demand": """- BUY (min 3/5): price at a demand zone (base of a strong bullish impulse), RSI not overbought, candle showing wick rejection from zone, higher-timeframe trend not strongly bearish
- SELL (min 3/5): price at a supply zone (origin of strong bearish impulse), RSI not oversold, rejection candle visible, trend not strongly bullish
- HOLD if price is in no-man's land between zones
- CLOSE if price breaks cleanly through the zone (the zone is invalidated) — do not hold a loser in a broken zone""",
    "liquidity_sweep": """- BUY (min 3/5): price swept below a swing low (stop hunt), closed back above it (reversal confirmed), ideally with a long lower wick and increased volume
- SELL (min 3/5): price swept above a swing high, closed back below it, with rejection wick
- HOLD if no sweep has occurred or price hasn't yet closed back inside the range
- CLOSE at the opposite end of the range or at a key resistance/support — the reversal target is the other side of the range that was swept""",
    "evc": """- BUY (min 3/5): equilibrium volume candle (small body, balanced wicks, normal volume) at a key level, followed by bullish resolution (next candle closes above EVC high)
- SELL (min 3/5): EVC at a key level with bearish resolution (next candle closes below EVC low)
- HOLD if no equilibrium candle is present or resolution hasn't occurred yet
- CLOSE at the next significant level or if momentum fades (RSI extreme); EVC trades typically target 1:2 RR""",
}


def get_signal(ind, balance, open_position, strategy_data=None, mode="mean_reversion",
               symbol=None, timeframe=None, sl_pips=None, tp_pips=None,
               risk_pct=None, min_confidence=None, candles=None,
               regime=None, spread_pips=None, user_id=None):
    """Rule-based signal is PRIMARY. AI confirms or blocks — never initiates.

    The trade context arguments matter more than they look. Without them the
    prompt was built from the process-global config, so an Auto-Pilot account
    scanning eight instruments described every single one as EUR_USD: the model
    was shown gold's prices (3350.42, EMA 3349.8) under the heading "EUR_USD",
    an instrument that trades at 1.08, and asked to judge the setup. It was
    also told the global SL/TP/risk and confidence floor rather than this
    user's. Since the AI can veto an entry outright, that was an arbitrary
    verdict on seven symbols out of eight.
    """
    # NO REWRITE HERE. This used to be:
    #
    #     mode = (mode or "mean_reversion").lower()
    #     if mode not in _MODE_INTRO:
    #         mode = "mean_reversion"
    #
    # which silently retargeted an unrecognised mode at the mean reversion
    # engine — and did it BEFORE signal_for_mode() could refuse, so the refusal
    # added there was dead on this path, the one every AI-confirmed entry takes.
    # The client's chosen method was replaced one call before the check meant
    # to catch exactly that.
    #
    # Unknown modes are now left alone and refused below. signal_for_mode()
    # answers them with HOLD, which takes the early return a few lines down, so
    # an unknown mode never reaches the prompt and never reaches
    # _MODE_INTRO[mode]. The keyword default in the signature still applies
    # when a caller omits `mode` — that is a declared default, visible at the
    # call site, not a substitution behind one.
    mode = str(mode or "").strip().lower()

    rule_sig = signal_for_mode(mode, ind, strategy_data, open_position)
    rule_action = rule_sig.get("action", "HOLD")
    rule_conf = rule_sig.get("confidence", 0)

    if rule_action in ("CLOSE", "HOLD"):
        print(f"[AI] {mode} rule-based: {rule_action} {rule_conf}%")
        return rule_sig

    # Rule says BUY/SELL — ask AI to confirm (optional filter)
    def fnum(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    rsi_v, srsi_k, macd_h, vol_r, bb_pos = (fnum(ind.get(k)) for k in
                                            ("rsi", "stochRsiK", "macdHist", "volumeRatio", "bb_position"))
    recent = "\n".join(
        f"{i+1}. {c['direction']} O:{c['open']} H:{c['high']} L:{c['low']} C:{c['close']} (body: {c['bodyPct']}%)"
        for i, c in enumerate(ind["recentCandles"]))
    pos = "NONE"  # hide position from AI to prevent directional bias
    sessions = ", ".join(forex.active_sessions()) or "between sessions"

    # Twelve Data forex has no tick volume — swap the dead criterion for Stoch RSI
    has_volume = ind.get("hasVolume", True)
    vol_line = (f"- Volume ratio: {ind['volumeRatio']}x" if has_volume
                else "- Volume: N/A (this data source has no forex tick volume — judge on price action, do NOT treat as low liquidity)")
    vol_crit = "tick volume>1.2x" if has_volume else "Stoch RSI K aligned with direction"

    # Trade context for the prompt. Each falls back to the process-global
    # config only when the caller did not supply it — which is what used to
    # happen for every call, labelling all eight Auto-Pilot instruments
    # "EUR_USD" and quoting the wrong SL/TP/risk back to the model.
    # Everything below is already computed every tick and was never shown to
    # the model. The AI is the last thing standing between a signal and a live
    # order, and it was the least-informed component in the loop: it saw price
    # and oscillators, but not what kind of market it was looking at, not the
    # strategy engines' own structural read, and not what the trade would cost.
    _rg = regime or {}
    _regime_line = "- Market regime: unknown"
    if _rg.get("regime"):
        _regime_line = (f"- Market regime: <b>{_rg['regime']}</b> "
                        f"(volatility {_rg.get('vol_ratio', '?')}x its own recent norm)"
                        f" — {_rg.get('label', '')}").replace("<b>", "").replace("</b>", "")

    _sd = strategy_data or {}
    _turtle = _sd.get("turtle") or {}
    _liv = _sd.get("livermore") or {}
    _soros = _sd.get("soros") or {}
    _mr = _sd.get("mean_reversion") or {}
    _strategy_block = "\n".join(filter(None, [
        f"- Turtle (20-bar channel): signal={_turtle.get('signal', 'NONE')}, "
        f"strength={_turtle.get('breakoutStr', 'N/A')}" if _turtle else None,
        f"- Livermore (structure): trend={_liv.get('trend', 'N/A')}, "
        f"strength={_liv.get('strength', 'N/A')}" if _liv else None,
        f"- Soros (momentum/velocity): signal={_soros.get('signal', 'NONE')}"
        if _soros else None,
        f"- Mean-reversion z-score: {_mr.get('zscore', 'N/A')} "
        f"(stretched={_mr.get('stretched', False)})" if _mr else None,
    ])) or "- (strategy engines produced no read this bar)"

    # Indicator values arrive as floats, None, or occasionally strings — coerce
    # rather than trust, or a stray type takes down the whole signal path.
    _adx_line = "- ADX: N/A"
    try:
        _adx = float(ind.get("adx"))
    except (TypeError, ValueError):
        _adx = None
    if _adx is not None:
        _strength = ("no trend" if _adx < 20 else "developing" if _adx < 25
                     else "trending" if _adx < 40 else "strong trend")
        _adx_line = (f"- ADX: {_adx:.1f} ({_strength}) | "
                     f"+DI {ind.get('plus_di', 'N/A')} / -DI {ind.get('minus_di', 'N/A')}")

    # What the trade costs, in the only unit that matters: how much of the stop
    # is spent before the trade can be right.
    _cost_line = "- Spread: unknown"
    if spread_pips is not None and sl_pips:
        try:
            _cost_pct = (float(spread_pips) / float(sl_pips)) * 100
            _cost_line = (f"- Recent spread: {float(spread_pips):.1f} pips — "
                          f"{_cost_pct:.0f}% of the {float(sl_pips):g}-pip stop is "
                          f"paid up front. A setup must beat that before it is "
                          f"worth taking.")
        except (TypeError, ValueError, ZeroDivisionError):
            pass

    _sym_lbl = symbol or cfg.SYMBOL
    _tf_lbl = timeframe or cfg.TIMEFRAME
    _sl_lbl = float(cfg.STOP_LOSS_PIPS if sl_pips is None else sl_pips)
    _tp_lbl = float(cfg.TAKE_PROFIT_PIPS if tp_pips is None else tp_pips)
    _risk_lbl = float(cfg.RISK_PER_TRADE if risk_pct is None else risk_pct)
    _minconf_lbl = int(cfg.MIN_CONFIDENCE if min_confidence is None else min_confidence)

    # No chart section: the only provider that could receive an image was
    # Anthropic, and Groq's llama-3.3-70b is text-only. Leaving this wired to
    # AI_VISION would have been worse than removing it — switching the flag on
    # would tell the model "a chart is attached" while nothing was ever sent,
    # and it would answer as though it had looked at one.
    _chart_note = ""

    prompt = f"""You are a professional FOREX trader with 20 years of experience. {_MODE_INTRO[mode]} Analyze ALL the data and give a precise signal.

## MARKET DATA — {_sym_lbl} ({_tf_lbl})
- Active sessions: {sessions} (liquidity is best when London/New York overlap)
### Price & Trend
- Current price: {ind['price']}
- EMA 20: {ind['ema20']} | EMA 50: {ind['ema50']} | EMA 200: {ind['ema200']}
- Trend EMA20/50: {ind['emaTrend']} | Trend EMA50/200: {ind['ema200Trend']}
- Price vs EMA20: {ind['priceVsEma20']}
- Market structure: {ind['marketStructure']}

### Momentum
- RSI (14): {ind['rsi']}
- Stoch RSI K: {ind['stochRsiK']} | D: {ind['stochRsiD']}
- MACD Histogram: {ind['macdHist']} {'bullish' if macd_h > 0 else 'bearish'}
- RSI divergence: {ind['divergence']}

### Volatility & Volume
- ATR: {ind['atrPct']}% of price
- BB Bandwidth: {ind['bb_bandwidth']}% | Position in BB: {ind['bb_position']}%
{vol_line}
- High 24h: {ind['high24h']} | Low 24h: {ind['low24h']}

### Smart Money Concepts
- Fibonacci: trend={ind.get('fibonacci', {}).get('trend', 'N/A')}, nearest level={ind.get('fibonacci', {}).get('nearest', 'N/A')} @ {ind.get('fibonacci', {}).get('nearestPrice', 'N/A')}, signal={ind.get('fibonacci', {}).get('signal', 'NONE')}
- FVG (Fair Value Gap): signal={ind.get('fvg', {}).get('signal', 'NONE')}, gaps found={ind.get('fvg', {}).get('count', 0)}
- Inverse FVG: signal={ind.get('ifvg', {}).get('signal', 'NONE')}, zones={len(ind.get('ifvg', {}).get('zones', []))}
- Supply/Demand: signal={ind.get('supplyDemand', {}).get('signal', 'NONE')}
- Liquidity Sweep: signal={ind.get('liquiditySweep', {}).get('signal', 'NONE')}, type={ind.get('liquiditySweep', {}).get('type', 'none')}, swept={ind.get('liquiditySweep', {}).get('swept', 'N/A')}
- EVC (Equilibrium Volume): signal={ind.get('evc', {}).get('signal', 'NONE')}, equilibrium={ind.get('evc', {}).get('equilibrium', False)}

### Trend strength
{_adx_line}

### Market regime
{_regime_line}

### What the strategy engines see
{_strategy_block}

### Cost of trading right now
{_cost_line}

### Last 5 candles
{recent}

{_chart_note}
### Market Context
{_context_line(_sym_lbl)}

## ACCOUNT
- Balance: ${balance:.2f} USD | Leverage: 1:{cfg.LEVERAGE:g}
- Open position: {pos}

## ENTRY RULES — {STRATEGY_MODES[mode]['label'].upper() if mode in STRATEGY_MODES else 'MEAN REVERSION'}
- SL: {_sl_lbl:g} pips | TP: {_tp_lbl:g} pips | Risk: {_risk_lbl * 100:g}% per trade
- Minimum confidence: {_minconf_lbl}%
{_MODE_RULES[mode]}
- Leverage is 1:{cfg.LEVERAGE:g} — size for stability, not for chasing volatility
- Weigh the Market Context line above like any other input: it can lower your
  confidence or tip a borderline call, but the technicals still lead — it is
  not a prediction and never justifies a trade the technicals don't support

Respond ONLY with valid JSON:
{{"action":"BUY"|"SELL"|"HOLD"|"CLOSE","confidence":<0-100>,"reasoning":"<max 2 sentences>","riskLevel":"LOW"|"MEDIUM"|"HIGH","keyFactors":["f1","f2","f3"],"criteriaScore":<0-5>}}"""

    ai_sig = None
    # Groq is the only signal provider. Anthropic used to sit in front of it,
    # but the key was never set on this deployment: every single call raised
    # "ANTHROPIC_API_KEY not set", was swallowed, and fell through to Groq.
    # A first choice that has never once been reachable is not a fallback
    # chain, it is a branch that only ever costs an exception — and it kept
    # the boot log warning about a missing key nobody intended to add.
    # The chart is dropped here: Groq's Llama path is text-only.
    # Deliberately still the direct call, not ai_provider.select().
    #
    # Routing this through the abstraction was tried and reverted. It moved
    # the seam two test files inject at, and bought nothing: Groq is the only
    # provider this deployment can reach, and will stay so until there is a
    # machine that can run a local model. The abstraction exists for the AGENT
    # (apex/agent.py), which is new code with no such history — retrofitting a
    # working veto layer for symmetry is churn, and this layer has a veto over
    # real orders.
    try:
        ai_sig = _call_groq(prompt)
    except Exception as err:
        print(f"[AI ❌] AI unavailable ({err}) — using rule signal")

    # A reply that does not carry a usable decision is NOT a decision. It is
    # the same situation as the model being unreachable, and is handled the
    # same way — never as a HOLD, and never as a contradiction.
    verdict = _validate_verdict(ai_sig, symbol=_sym_lbl,
                                user_id=user_id)
    if ai_sig is not None and verdict is None:
        print(f"[AI ❌] {mode} reply had no usable verdict "
              f"({str(ai_sig)[:120]}) — treating as unavailable")

    if verdict is None:
        print(f"[AI] {mode} rule-only: {rule_action} {rule_conf}%")
        return rule_sig

    ai_sig = verdict
    ai_action = verdict["action"]
    if ai_action == rule_action:
        rule_sig["confidence"] = min(88, rule_conf + 8)
        rule_sig.setdefault("keyFactors", []).append("AI confirms")
        print(f"[AI] {mode} rule+AI agree: {rule_action} {rule_sig['confidence']}%")
        return rule_sig
    if ai_action == "HOLD":
        rule_sig["confidence"] = max(55, rule_conf - 5)
        print(f"[AI] {mode} rule {rule_action}, AI neutral → {rule_sig['confidence']}%")
        return rule_sig
    # AI contradicts → block
    print(f"[AI] {mode} rule {rule_action} BLOCKED by AI ({ai_action})")
    # blockedAction carries the direction the rule engine wanted, which the
    # HOLD would otherwise discard. The loop uses it to follow the refused
    # setup and report whether refusing was right — a filter nobody can audit
    # is indistinguishable from a filter that is wrong.
    return {"action": "HOLD", "confidence": 45, "criteriaScore": 1,
            "reasoning": f"Rule {rule_action} blocked — AI sees {ai_action}",
            "riskLevel": "LOW", "keyFactors": ["rule-AI disagreement"],
            "blockedAction": rule_action,
            "blockedConfidence": rule_conf,
            "blockedBy": "AI disagreed with the setup",
            "blockedReasoning": str(ai_sig.get("reasoning", ""))[:300]}


def rule_based_fallback(ind, open_position=None):
    """Deterministic signal when all AI sources are unavailable."""
    def fnum(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0

    rsi_v   = fnum(ind.get("rsi", 50))
    macd_h  = fnum(ind.get("macdHist"))
    vol_r   = fnum(ind.get("volumeRatio", 1.0))
    price   = fnum(ind.get("price"))
    ema20   = fnum(ind.get("ema20"))
    ema50   = fnum(ind.get("ema50"))

    score = 0
    factors = []

    # RSI — extreme levels get stronger weight
    if rsi_v < 25:
        score += 3; factors.append(f"RSI extreme oversold ({rsi_v:.0f})")
    elif rsi_v < 38:
        score += 2; factors.append(f"RSI oversold ({rsi_v:.0f})")
    elif rsi_v > 75:
        score -= 3; factors.append(f"RSI extreme overbought ({rsi_v:.0f})")
    elif rsi_v > 62:
        score -= 2; factors.append(f"RSI overbought ({rsi_v:.0f})")

    # MACD histogram direction
    if macd_h > 0:
        score += 1; factors.append("MACD bullish")
    elif macd_h < 0:
        score -= 1; factors.append("MACD bearish")

    # EMA trend — context-aware: amplifies the existing bias, doesn't override it
    above_emas = price > ema20 > ema50 if (ema20 and ema50) else False
    below_emas = price < ema20 < ema50 if (ema20 and ema50) else False
    if score >= 0 and above_emas:
        score += 1; factors.append("Price above EMAs")
    elif score >= 0 and below_emas:
        score -= 1; factors.append("Price below EMAs (bearish)")
    elif score < 0 and above_emas:
        score -= 1; factors.append("Price overextended above EMAs")
    elif score < 0 and below_emas:
        score -= 1; factors.append("Price confirms bearish below EMAs")

    # Volume amplifies the existing direction
    if vol_r >= 1.3 and score != 0 and ind.get("hasVolume", True):
        score += 1 if score > 0 else -1
        factors.append(f"Volume spike ({vol_r:.1f}x)")

    abs_score = abs(score)
    confidence    = min(85, 52 + abs_score * 8)
    criteria_score = min(5, abs_score + 1)

    if score >= 3:
        return {"action": "BUY",  "confidence": confidence, "criteriaScore": criteria_score,
                "reasoning": f"Rule-based: {', '.join(factors)}", "riskLevel": "MEDIUM",
                "keyFactors": factors}
    if score <= -3:
        return {"action": "SELL", "confidence": confidence, "criteriaScore": criteria_score,
                "reasoning": f"Rule-based: {', '.join(factors)}", "riskLevel": "MEDIUM",
                "keyFactors": factors}
    return {"action": "HOLD", "confidence": 42, "criteriaScore": max(0, abs_score),
            "reasoning": "Rule-based: no clear signal", "riskLevel": "LOW", "keyFactors": factors}


def mean_reversion_signal(ind, open_position=None):
    """MEAN REVERSION engine — this product's primary edge.

    Forex ranges far more than it trends, so this fades extremes back to the
    mean instead of chasing breakouts:
      • BUY  an oversold dip at the lower Bollinger Band (RSI/StochRSI low)
      • SELL an overbought spike at the upper band (RSI/StochRSI high)
      • EXIT when price reverts to the BB midline (target reached)
      • SKIP counter-trend fades when the market is strongly trending
    """
    def fnum(v, d=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    rsi_v  = fnum(ind.get("rsi"), 50)
    bb_pos = fnum(ind.get("bb_position"), 50)   # 0 = lower band, 100 = upper band
    srsi_k = fnum(ind.get("stochRsiK"), 50)
    price  = fnum(ind.get("price"))
    ema50  = fnum(ind.get("ema50"))
    ema200 = fnum(ind.get("ema200"))
    bw     = fnum(ind.get("bb_bandwidth"), 0)
    div    = (ind.get("divergence") or "NONE").upper()

    # Already in a trade → let SL/TP handle exit. Only close early if price
    # has overshot well past the mean (profit-taking zone, not midline).
    if open_position:
        side = open_position.get("side")

        def _exit_reason():
            """Say whether the exit is actually in profit, instead of assuming.

            This rule fires on Bollinger position alone and used to label every
            exit "taking profit" — including exits where price had moved
            AGAINST the trade. Live examples: a SELL at 0.70581 booked as
            "taking profit" at 0.70583, and a USDCHF BUY at 0.8132 closed at
            0.81306 for -$2.14 under the same words. The P&L accounting was
            right both times; only the sentence the user reads was false, which
            is worse than useless — it teaches you to trust a number that is
            not being measured.

            The band said the thesis is finished. Whether that is a profit is a
            separate fact, and it is right here in entryPrice.
            """
            entry = open_position.get("entryPrice") or open_position.get("entry_price")
            try:
                entry, now_px = float(entry), float(price)
            except (TypeError, ValueError):
                # No usable entry price: describe the trigger, claim nothing
                # about the outcome.
                return "Mean reversion: price reached the mean — thesis done"
            if not entry or not now_px:
                return "Mean reversion: price reached the mean — thesis done"
            gain = (now_px - entry) if side == "BUY" else (entry - now_px)
            if gain > 0:
                return "Mean reversion: price overshot past mean — taking profit"
            if gain < 0:
                return ("Mean reversion: price reached the mean against the "
                        "position — closing at a loss, thesis broke")
            return "Mean reversion: price reached the mean — closing flat"

        if side == "BUY" and bb_pos >= 65:
            return {"action": "CLOSE", "confidence": 72, "criteriaScore": 3,
                    "reasoning": _exit_reason(),
                    "riskLevel": "LOW", "keyFactors": ["overshot mean"]}
        if side == "SELL" and bb_pos <= 35:
            return {"action": "CLOSE", "confidence": 72, "criteriaScore": 3,
                    "reasoning": _exit_reason(),
                    "riskLevel": "LOW", "keyFactors": ["overshot mean"]}
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Holding mean-reversion trade — riding to TP",
                "riskLevel": "LOW", "keyFactors": []}

    # Flat bands = no edge; don't fade noise.
    if bw < 0.05:
        return {"action": "HOLD", "confidence": 40, "criteriaScore": 0,
                "reasoning": "Bollinger bands too tight — no mean-reversion edge",
                "riskLevel": "LOW", "keyFactors": []}

    score = 0
    factors = []

    # Distance from the mean (Bollinger position) — the core of the strategy.
    if bb_pos <= 15:
        score += 2; factors.append(f"price at/below lower BB ({bb_pos:.0f}%)")
    elif bb_pos <= 30:
        score += 1; factors.append(f"price near lower BB ({bb_pos:.0f}%)")
    elif bb_pos >= 85:
        score -= 2; factors.append(f"price at/above upper BB ({bb_pos:.0f}%)")
    elif bb_pos >= 70:
        score -= 1; factors.append(f"price near upper BB ({bb_pos:.0f}%)")

    # RSI extreme confirms the stretch.
    if rsi_v <= 30:
        score += 2; factors.append(f"RSI oversold ({rsi_v:.0f})")
    elif rsi_v <= 40:
        score += 1; factors.append(f"RSI low ({rsi_v:.0f})")
    elif rsi_v >= 70:
        score -= 2; factors.append(f"RSI overbought ({rsi_v:.0f})")
    elif rsi_v >= 60:
        score -= 1; factors.append(f"RSI high ({rsi_v:.0f})")

    # Stoch RSI as a faster confirmation.
    if srsi_k <= 20:
        score += 1; factors.append("Stoch RSI oversold")
    elif srsi_k >= 80:
        score -= 1; factors.append("Stoch RSI overbought")

    # Divergence confirms an imminent reversal.
    if div == "BULLISH" and score > 0:
        score += 1; factors.append("bullish divergence")
    elif div == "BEARISH" and score < 0:
        score -= 1; factors.append("bearish divergence")

    abs_score = abs(score)
    confidence = min(85, 50 + abs_score * 7)
    crit = min(5, abs_score)

    # Strong-trend guard: fading a strong trend is how mean-reversion bots blow up.
    # Only fade in the trend's direction (buy dips in an uptrend, sell rallies in a downtrend).
    trend_sep = abs(ema50 - ema200) / price * 100 if price else 0
    # 0.5% is the FX "strong trend" cutoff.
    if trend_sep > 0.5:
        uptrend = ema50 > ema200
        if not ((score >= 3 and uptrend) or (score <= -3 and not uptrend)):
            return {"action": "HOLD", "confidence": 45, "criteriaScore": crit,
                    "reasoning": f"Strong trend — skipping counter-trend fade ({', '.join(factors) or 'neutral'})",
                    "riskLevel": "MEDIUM", "keyFactors": factors}

    _mr_thr = 3
    if score >= _mr_thr:
        return {"action": "BUY", "confidence": confidence, "criteriaScore": crit,
                "reasoning": f"Mean reversion BUY: {', '.join(factors)}",
                "riskLevel": "MEDIUM", "keyFactors": factors}
    if score <= -_mr_thr:
        return {"action": "SELL", "confidence": confidence, "criteriaScore": crit,
                "reasoning": f"Mean reversion SELL: {', '.join(factors)}",
                "riskLevel": "MEDIUM", "keyFactors": factors}
    return {"action": "HOLD", "confidence": 42, "criteriaScore": crit,
            "reasoning": f"No mean-reversion extreme ({', '.join(factors) or 'neutral'})",
            "riskLevel": "LOW", "keyFactors": factors}


def trend_signal(ind, strat=None, open_position=None):
    """TREND FOLLOWING engine (Livermore/Soros): trade WITH the tape.

    Buy pullbacks in a confirmed uptrend, sell rallies in a confirmed
    downtrend. Never fade. Exits ride SL/TP; a structure flip closes early.
    """
    def fnum(v, d=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    strat = strat or {}
    liv = strat.get("livermore") or {}
    sor = strat.get("soros") or {}
    rsi_v = fnum(ind.get("rsi"), 50)
    price = fnum(ind.get("price"))
    ema20 = fnum(ind.get("ema20"))
    ema50 = fnum(ind.get("ema50"))
    ema200 = fnum(ind.get("ema200"))
    macd_h = fnum(ind.get("macdHist"))

    up = ema50 > ema200 and price > ema200
    dn = ema50 < ema200 and price < ema200

    # In a trade → close early only if the structure flips against us.
    if open_position:
        side = open_position.get("side")
        flip = (side == "BUY" and liv.get("trend") == "BEARISH" and fnum(liv.get("strength")) >= 0.8) or\
               (side == "SELL" and liv.get("trend") == "BULLISH" and fnum(liv.get("strength")) >= 0.8)
        if flip:
            return {"action": "CLOSE", "confidence": 72, "criteriaScore": 3,
                    "reasoning": "Trend following: market structure flipped against the position",
                    "riskLevel": "MEDIUM", "keyFactors": ["structure flip"]}
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Riding the trend — SL/TP manage the exit",
                "riskLevel": "LOW", "keyFactors": []}

    score, factors = 0, []
    if up:
        score += 2; factors.append("uptrend (EMA50>EMA200, price above)")
    elif dn:
        score -= 2; factors.append("downtrend (EMA50<EMA200, price below)")
    if liv.get("trend") == "BULLISH" and fnum(liv.get("strength")) >= 0.55:
        score += 1; factors.append("HH+HL structure")
    elif liv.get("trend") == "BEARISH" and fnum(liv.get("strength")) >= 0.55:
        score -= 1; factors.append("LH+LL structure")
    if sor.get("direction") == "BULLISH":
        score += 1; factors.append("bullish momentum")
    elif sor.get("direction") == "BEARISH":
        score -= 1; factors.append("bearish momentum")
    # Entry timing: pullback to value, not a chase. Buy dips (price at/under
    # EMA20 with RSI cooled off), sell rallies mirrored.
    pullback_buy = score > 0 and price <= ema20 * 1.005 and 35 <= rsi_v <= 65
    pullback_sell = score < 0 and price >= ema20 * 0.995 and 35 <= rsi_v <= 65
    thr = 3
    if pullback_buy:
        score += 1; factors.append(f"pullback to EMA20 (RSI {rsi_v:.0f})")
    if pullback_sell:
        score -= 1; factors.append(f"rally to EMA20 (RSI {rsi_v:.0f})")
    if (macd_h > 0) and score > 0:
        score += 1; factors.append("MACD confirms")
    elif (macd_h < 0) and score < 0:
        score -= 1; factors.append("MACD confirms")

    conf = min(86, 50 + abs(score) * 7)
    crit = min(5, abs(score))
    if score >= thr and pullback_buy:
        return {"action": "BUY", "confidence": conf, "criteriaScore": crit,
                "reasoning": f"Trend following BUY: {', '.join(factors)}",
                "riskLevel": "MEDIUM", "keyFactors": factors}
    if score <= -thr and pullback_sell:
        return {"action": "SELL", "confidence": conf, "criteriaScore": crit,
                "reasoning": f"Trend following SELL: {', '.join(factors)}",
                "riskLevel": "MEDIUM", "keyFactors": factors}
    return {"action": "HOLD", "confidence": 44, "criteriaScore": crit,
            "reasoning": f"No trend entry ({', '.join(factors) or 'no confirmed trend / no pullback'})",
            "riskLevel": "LOW", "keyFactors": factors}


def breakout_signal(ind, strat=None, open_position=None):
    """TURTLE BREAKOUT engine: trade 20-bar channel breaks with confirmation.

    Enter on a fresh break of the 20-bar high/low when momentum agrees; an
    opposite break closes the position (classic channel exit).
    """
    def fnum(v, d=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    strat = strat or {}
    tur = strat.get("turtle") or {}
    sor = strat.get("soros") or {}
    rsi_v = fnum(ind.get("rsi"), 50)
    macd_h = fnum(ind.get("macdHist"))
    bw = fnum(ind.get("bb_bandwidth"))

    if open_position:
        side = open_position.get("side")
        opposite = "SELL" if side == "BUY" else "BUY"
        if tur.get("signal") == opposite:
            return {"action": "CLOSE", "confidence": 74, "criteriaScore": 3,
                    "reasoning": "Turtle exit: opposite 20-bar channel break",
                    "riskLevel": "MEDIUM", "keyFactors": ["opposite breakout"]}
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Riding the breakout — SL/TP manage the exit",
                "riskLevel": "LOW", "keyFactors": []}

    sig = tur.get("signal")
    if not sig:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "No 20-bar channel break",
                "riskLevel": "LOW", "keyFactors": []}

    score, factors = 2, [f"fresh 20-bar {'high' if sig == 'BUY' else 'low'} break"]
    if (sor.get("direction") == "BULLISH") == (sig == "BUY") and sor.get("direction") != "NEUTRAL":
        score += 1; factors.append("momentum agrees")
    if (macd_h > 0) == (sig == "BUY"):
        score += 1; factors.append("MACD agrees")
    if bw >= 0.12:
        score += 1; factors.append("volatility expanding")
    # Skip exhausted breaks — chasing a spike that already ran is the classic trap.
    if (sig == "BUY" and rsi_v >= 82) or (sig == "SELL" and rsi_v <= 18):
        return {"action": "HOLD", "confidence": 45, "criteriaScore": 1,
                "reasoning": f"Breakout already exhausted (RSI {rsi_v:.0f}) — not chasing",
                "riskLevel": "MEDIUM", "keyFactors": factors}

    if score >= 3:
        conf = min(86, 56 + score * 6)
        return {"action": sig, "confidence": conf, "criteriaScore": min(5, score),
                "reasoning": f"Turtle breakout {sig}: {', '.join(factors)}",
                "riskLevel": "MEDIUM", "keyFactors": factors}
    return {"action": "HOLD", "confidence": 46, "criteriaScore": min(5, score),
            "reasoning": f"Unconfirmed breakout ({', '.join(factors)})",
            "riskLevel": "LOW", "keyFactors": factors}


def fibonacci_signal(ind, strat=None, open_position=None):
    """FIBONACCI engine: trade bounces off key retracement/extension levels."""
    fib = ind.get("fibonacci") or {}
    signal = fib.get("signal")
    trend = fib.get("trend", "NEUTRAL")
    nearest = fib.get("nearest", "N/A")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Fibonacci: holding position, SL/TP manage exit",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": f"No Fibonacci level reaction (nearest: {nearest})",
                "riskLevel": "LOW", "keyFactors": []}

    # RSI and the EMA trend used to be READ, formatted into a string, and
    # discarded — the action was the raw level signal and the confidence was a
    # hardcoded 72 no matter what. They now carry weight, which also gives this
    # engine a confidence that varies with setup quality instead of a constant
    # that makes MIN_CONFIDENCE, the position-size multiplier and the EV
    # calibration all meaningless.
    factors = [f"price rejected Fib {nearest}", f"swing trend {trend}"]
    score = 0

    rsi_v = float(ind.get("rsi") or 50)
    if signal == "BUY" and rsi_v < 45:
        score += 1
        factors.append(f"RSI oversold ({rsi_v:.0f})")
    elif signal == "SELL" and rsi_v > 55:
        score += 1
        factors.append(f"RSI overbought ({rsi_v:.0f})")
    elif (signal == "BUY" and rsi_v > 70) or (signal == "SELL" and rsi_v < 30):
        # Buying a bounce into an already-overbought tape, or selling into an
        # oversold one, is the setup working against itself.
        score -= 1
        factors.append(f"RSI disagrees ({rsi_v:.0f})")

    ema20 = float(ind.get("ema20") or 0)
    ema50 = float(ind.get("ema50") or 0)
    if ema20 and ema50:
        if (signal == "BUY" and ema20 > ema50) or (signal == "SELL" and ema20 < ema50):
            score += 1
            factors.append("EMA20/50 aligned")
        else:
            score -= 1
            factors.append("EMA20/50 against the setup")

    macd_h = float(ind.get("macdHist") or 0)
    if (signal == "BUY" and macd_h > 0) or (signal == "SELL" and macd_h < 0):
        score += 1
        factors.append("MACD momentum agrees")

    if score <= -1:
        return {"action": "HOLD", "confidence": 45, "criteriaScore": 1,
                "reasoning": f"Fibonacci {signal} rejected — {', '.join(factors)}",
                "riskLevel": "LOW", "keyFactors": factors}

    confidence = min(88, 66 + score * 7)
    return {"action": signal, "confidence": confidence,
            "criteriaScore": min(5, 2 + score),
            "reasoning": f"Fibonacci {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def fvg_signal(ind, strat=None, open_position=None):
    """FVG engine: trade into unfilled Fair Value Gaps."""
    fvg = ind.get("fvg") or {}
    signal = fvg.get("signal")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "FVG: holding, waiting for gap fill target",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "No price in FVG zone",
                "riskLevel": "LOW", "keyFactors": []}

    factors = [f"price inside {'bullish' if signal == 'BUY' else 'bearish'} FVG"]
    structure = ind.get("marketStructure", "SIDEWAYS")
    if (signal == "BUY" and structure == "UPTREND") or (signal == "SELL" and structure == "DOWNTREND"):
        factors.append("aligned with market structure")

    return {"action": signal, "confidence": 70, "criteriaScore": 3,
            "reasoning": f"FVG {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def ifvg_signal(ind, strat=None, open_position=None):
    """Inverse FVG engine: trade rejections from invalidated gaps."""
    ifvg = ind.get("ifvg") or {}
    signal = ifvg.get("signal")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "IFVG: holding position",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "No Inverse FVG rejection detected",
                "riskLevel": "LOW", "keyFactors": []}

    factors = ["price rejected at invalidated FVG zone"]
    return {"action": signal, "confidence": 68, "criteriaScore": 3,
            "reasoning": f"Inverse FVG {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def supply_demand_signal(ind, strat=None, open_position=None):
    """Supply & Demand zone engine: trade entries at institutional zones."""
    sd = ind.get("supplyDemand") or {}
    signal = sd.get("signal")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Supply/Demand: holding, SL/TP manage exit",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "Price not at a supply/demand zone",
                "riskLevel": "LOW", "keyFactors": []}

    zone_type = "demand" if signal == "BUY" else "supply"
    factors = [f"price at {zone_type} zone"]
    rsi_v = float(ind.get("rsi") or 50)
    if signal == "BUY" and rsi_v < 50:
        factors.append(f"RSI not overbought ({rsi_v:.0f})")
    elif signal == "SELL" and rsi_v > 50:
        factors.append(f"RSI not oversold ({rsi_v:.0f})")

    return {"action": signal, "confidence": 72, "criteriaScore": 3,
            "reasoning": f"Supply/Demand {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def liquidity_sweep_signal(ind, strat=None, open_position=None):
    """Liquidity Sweep engine: trade reversals after stop hunts."""
    ls = ind.get("liquiditySweep") or {}
    signal = ls.get("signal")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "Liquidity sweep: riding reversal",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "No liquidity sweep detected",
                "riskLevel": "LOW", "keyFactors": []}

    sweep_type = ls.get("type", "unknown")
    swept = ls.get("swept", "N/A")
    factors = [f"{sweep_type} detected", f"swept level: {swept}"]
    return {"action": signal, "confidence": 74, "criteriaScore": 4,
            "reasoning": f"Liquidity Sweep {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def evc_signal(ind, strat=None, open_position=None):
    """EVC engine: trade off equilibrium volume candles at key levels."""
    evc_data = ind.get("evc") or {}
    signal = evc_data.get("signal")

    if open_position:
        return {"action": "HOLD", "confidence": 55, "criteriaScore": 2,
                "reasoning": "EVC: holding position",
                "riskLevel": "LOW", "keyFactors": []}

    if not signal:
        eq = evc_data.get("equilibrium", False)
        if eq:
            return {"action": "HOLD", "confidence": 50, "criteriaScore": 1,
                    "reasoning": "Equilibrium candle detected but no directional bias",
                    "riskLevel": "LOW", "keyFactors": ["equilibrium candle"]}
        return {"action": "HOLD", "confidence": 42, "criteriaScore": 0,
                "reasoning": "No equilibrium volume candle",
                "riskLevel": "LOW", "keyFactors": []}

    level = evc_data.get("level", "N/A")
    factors = [f"equilibrium candle at {level}", f"body ratio: {evc_data.get('bodyRatio', 'N/A')}"]
    return {"action": signal, "confidence": 68, "criteriaScore": 3,
            "reasoning": f"EVC {signal}: {', '.join(factors)}",
            "riskLevel": "MEDIUM", "keyFactors": factors}


def auto_engine(ind, strat, open_position):
    """AUTO fallback for calls where the mode wasn't pre-resolved by regime
    detection (the live loop resolves 'auto' via strategies.detect_regime;
    /backtest and any direct signal_for_mode('auto') land here). Follow a
    confirmed Livermore trend, otherwise fade the range with mean reversion —
    previously this silently ran pure mean reversion, which loses in trends."""
    strat = strat or {}
    liv = strat.get("livermore") or {}
    if liv.get("trend") in ("BULLISH", "BEARISH") and (liv.get("strength") or 0) >= 0.6:
        return trend_signal(ind, strat, open_position)
    return mean_reversion_signal(ind, open_position)


# ── Strategy-mode registry (used by the loop, the platform and the backtester) ──
STRATEGY_MODES = {
    "auto": {
        "label": "Auto (regime-adaptive)",
        "blurb": "detects the market regime live — trend, range, high/low volatility — and switches to the right engine automatically, halving risk in violent markets and standing aside in dead ones. Recommended.",
        "engine": lambda ind, strat, pos: auto_engine(ind, strat, pos),
    },
    "mean_reversion": {
        "label": "Mean Reversion",
        "blurb": "fades overbought/oversold extremes back to the mean (RSI + Bollinger). Best in ranging, sideways markets.",
        "engine": lambda ind, strat, pos: mean_reversion_signal(ind, pos),
    },
    "trend": {
        "label": "Trend Following",
        "blurb": "trades WITH the higher-timeframe trend, buying pullbacks in uptrends and selling rallies in downtrends (Livermore).",
        "engine": lambda ind, strat, pos: trend_signal(ind, strat, pos),
    },
    "breakout": {
        "label": "Turtle Breakout",
        "blurb": "enters on fresh 20-bar channel breaks with momentum confirmation, exits on the opposite break (Turtle).",
        "engine": lambda ind, strat, pos: breakout_signal(ind, strat, pos),
    },
    "fibonacci": {
        "label": "Fibonacci",
        "blurb": "trades bounces off key Fibonacci retracement (38.2%, 50%, 61.8%) and extension levels from the current swing.",
        "engine": lambda ind, strat, pos: fibonacci_signal(ind, strat, pos),
    },
    "fvg": {
        "label": "Fair Value Gap (FVG)",
        "blurb": "enters when price returns to an unfilled imbalance gap — institutional footprint left by aggressive moves.",
        "engine": lambda ind, strat, pos: fvg_signal(ind, strat, pos),
    },
    "ifvg": {
        "label": "Inverse FVG",
        "blurb": "trades rejections at invalidated FVGs — zones that initially attracted price but failed and now repel it.",
        "engine": lambda ind, strat, pos: ifvg_signal(ind, strat, pos),
    },
    "supply_demand": {
        "label": "Supply & Demand",
        "blurb": "identifies institutional accumulation/distribution zones and enters when price returns to them with reduced risk.",
        "engine": lambda ind, strat, pos: supply_demand_signal(ind, strat, pos),
    },
    "liquidity_sweep": {
        "label": "Liquidity Sweep",
        "blurb": "detects stop hunts — false breaks past swing highs/lows that reverse — and enters on the reversal for high-probability trades.",
        "engine": lambda ind, strat, pos: liquidity_sweep_signal(ind, strat, pos),
    },
    "evc": {
        "label": "EVC (Equilibrium Volume)",
        "blurb": "identifies balanced volume candles at key price levels — indecision that resolves into a directional move.",
        "engine": lambda ind, strat, pos: evc_signal(ind, strat, pos),
    },
}


def signal_for_mode(mode, ind, strat=None, open_position=None):
    """The rule verdict for `mode`, or an explicit HOLD if nothing implements it.

    THERE IS NO FALLBACK, DELIBERATELY. This used to read

        STRATEGY_MODES.get((mode or "mean_reversion").lower(),
                           STRATEGY_MODES["mean_reversion"])

    so every unrecognised mode — a typo, a strategy that exists only in the
    module registry, an id from an older build — was answered by the mean
    reversion engine. Nothing raised and nothing was logged, so the verdict
    came back looking exactly like a verdict for the mode that was asked for,
    and was journalled under that name. A client could hold the setting they
    chose, see it in every trade, and still be wrong about what was running.

    Substituting a strategy is not a graceful degradation. The client chose a
    method, and trading a different one is a worse outcome than trading
    nothing: not trading is visible in the journal as an absence, while the
    substitution is invisible by construction. So an unknown mode returns a
    HOLD that names it.

    `mode` is a required parameter, so None is a bad value rather than a
    request for the default, and it is refused the same way.

    Callers are unaffected: every live one passes a mode it has already
    constrained — ai.rule_and_ai() normalises against _MODE_INTRO first,
    StrategyModule passes its own registered id, legacy iterates
    STRATEGY_MODES itself, user_loop._engine_or_hold only calls this for modes
    in STRATEGY_MODES, and backtest.py routes "criteria" to its own signal.
    The remaining paths (a typo'd BT_STRATEGY, a scanner mode) previously got
    a mean reversion backtest or scan labelled as something else; they now get
    an empty result, which is the true answer.
    """
    m = STRATEGY_MODES.get(str(mode or "").strip().lower())
    if m is None:
        return {"action": "HOLD", "confidence": 0, "criteriaScore": 0,
                "riskLevel": "LOW",
                "reasoning": f"no engine implements {mode!r} — holding rather "
                             f"than substituting a different strategy",
                "keyFactors": []}
    return m["engine"](ind, strat, open_position)
