"""A decision, explained: what held, what did not, and who stopped it.

WHAT THIS IS

`RuleDecision.as_dict()` already carries the evidence: each condition with its
parameters and whether it passed, the reason, the refusal code, the rule
version and the snapshot time. What a reader still has to work out alone is the
question that matters when nothing happened: was it my STRATEGY (the setup was
not there), a RISK GUARD (the setup was there and a limit said no), the BROKER,
or the INFRASTRUCTURE? This module answers that, from the code the decision
already holds, and nothing else.

WHAT IT DOES NOT DO

It reads a decision dict. It does not evaluate anything, call a broker or touch
a store. A refusal code it does not know is reported as unknown, with the code
itself, rather than being filed under a category it was never given. The
sentences are templates over fields the decision carries; no field is guessed.
"""

STRATEGY = "strategy"            # the setup was not there, or the rule is wrong
RISK_GUARD = "risk_guard"        # the setup was there; a limit refused it
BROKER = "broker"                # the broker's state, mode or response
INFRASTRUCTURE = "infrastructure"  # our own systems could not do it safely
ACCOUNT = "account"              # licence, entitlement, release switch
UNKNOWN = "unknown"


def notification_text(notification):
    """Return the canonical human text used by every notification channel.

    Delivery channels must not invent a second copy of product language. The
    notification centre already receives the server-authored title and body;
    this small pure adapter gives email and push one shared source.
    """
    row = notification if isinstance(notification, dict) else {}
    title = str(row.get("title") or "Apex4Traders notification").strip()
    body = str(row.get("body") or "").strip()
    return {"title": title[:200], "body": body[:1000]}

# code -> (category, guard or area, plain sentence)
_CODES = {
    "RULE_INVALID": (STRATEGY, "rule validation", "The rule does not pass validation, so it cannot run."),
    "RULE_NOT_ACTIVE": (STRATEGY, "rule state", "The rule is not active."),
    "UNKNOWN_CONDITION": (STRATEGY, "rule validation", "The rule uses a condition this platform does not know."),
    "CONDITION_ERROR": (STRATEGY, "condition", "A condition could not be evaluated."),
    "SYMBOL_NOT_IN_RULE": (STRATEGY, "rule scope", "This instrument is not one the rule trades."),
    "TIMEFRAME_MISMATCH": (STRATEGY, "rule scope", "The data is not on the timeframe the rule uses."),
    "SIDE_NOT_ALLOWED": (STRATEGY, "rule scope", "The rule does not allow this direction."),
    "DIRECTION_AMBIGUOUS": (STRATEGY, "rule logic", "The conditions point both ways, so no direction was chosen."),
    "OUTSIDE_SCHEDULE": (RISK_GUARD, "session filter", "It is outside the hours the rule is allowed to trade."),
    "SPREAD_LIMIT_EXCEEDED": (RISK_GUARD, "spread limit", "The spread is wider than the maximum the rule allows."),
    "MAX_POSITIONS_REACHED": (RISK_GUARD, "maximum positions", "The maximum number of open positions is already reached."),
    "INSUFFICIENT_DATA": (INFRASTRUCTURE, "market data", "There was not enough price data to decide."),
    "PRESET_STRATEGY": (STRATEGY, "preset strategy", "This rule uses a ready-made strategy, which decides in the engine rather than by conditions."),
    "NOT_EXECUTABLE": (STRATEGY, "decision", "The decision was not an entry, so no order was built."),
    "CONSTRAINT_UNSUPPORTED": (STRATEGY, "rule validation", "The rule asks for a constraint the engine does not enforce."),
    "SIZING_FAILED": (RISK_GUARD, "position sizing", "A position size could not be worked out safely."),
    "NO_STOP": (RISK_GUARD, "stop loss", "No stop loss could be set, and an order without one is not sent."),
    "RISK_REFUSED": (RISK_GUARD, "risk limit", "A risk limit refused the order."),
    "HALTED": (ACCOUNT, "emergency stop", "An emergency stop is active."),
    "LIVE_NOT_ENABLED": (ACCOUNT, "release switch", "Live trading is not switched on."),
    "NOT_ENTITLED": (ACCOUNT, "licence", "The licence does not cover this."),
    "MODE_NOT_LIVE": (BROKER, "account mode", "The broker reports this account is not a live account."),
    "MODE_UNVERIFIED": (BROKER, "account mode", "The broker did not confirm whether this is a live or demo account."),
    "RATE_LIMITED": (RISK_GUARD, "order rate", "Too many orders in a short time."),
    "RATE_UNKNOWN": (INFRASTRUCTURE, "order rate", "The order counter could not be read, so the order was refused."),
    "LEDGER_UNAVAILABLE": (INFRASTRUCTURE, "order ledger", "The order record could not be written, so the order was refused."),
    "AUDIT_UNAVAILABLE": (INFRASTRUCTURE, "audit trail", "The audit record could not be written, so the order was refused."),
    "ALREADY_CLAIMED": (INFRASTRUCTURE, "duplicate protection", "This exact order was already sent."),
    "BUILD_REFUSED": (RISK_GUARD, "order build", "The order could not be built within the rules."),
    "NOT_A_TRADE": (STRATEGY, "decision", "The decision was not a trade."),
}


def _cond_line(c):
    cid = str(c.get("id") or "condition")
    params = c.get("params") or {}
    detail = (c.get("detail") or "").strip()
    return {"id": cid, "params": params, "detail": detail or None}


def explain(decision):
    """Structured explanation of one decision dict. Pure; never raises on a
    malformed input, it reports what it could read."""
    d = decision if isinstance(decision, dict) else {}
    verdict = d.get("verdict")
    conds = [c for c in (d.get("conditions") or []) if isinstance(c, dict)]
    met = [_cond_line(c) for c in conds if c.get("passed") is True]
    unmet = [_cond_line(c) for c in conds if c.get("passed") is False]
    unknown = [_cond_line(c) for c in conds if c.get("passed") is None]
    code = d.get("refusalCode")

    blocked = None
    if code:
        cat, guard, sentence = _CODES.get(code, (
            UNKNOWN, None,
            f"The platform refused this with code {code}, which has no "
            f"plain-language description yet."))
        blocked = {"category": cat, "code": code, "guard": guard,
                   "sentence": sentence}

    if verdict in ("BUY", "SELL"):
        outcome = "setup"
        headline = (f"All {len(met)} condition(s) held; the rule found a "
                    f"{verdict} setup.") if met and not unmet else \
            f"The rule found a {verdict} setup."
    elif verdict == "HOLD":
        outcome = "no_setup"
        if unmet:
            first = unmet[0]["id"]
            headline = (f"No setup: {len(unmet)} of {len(conds)} condition(s) "
                        f"did not hold, starting with {first}.")
        else:
            headline = d.get("reason") or "No setup: the conditions were not met."
    elif verdict == "REJECT":
        outcome = "refused"
        headline = (blocked["sentence"] if blocked else
                    d.get("reason") or "The rule could not run.")
        if met and blocked and blocked["category"] == RISK_GUARD:
            headline = (f"{len(met)} condition(s) held, but {blocked['guard']} "
                        f"refused it: {blocked['sentence']}")
    elif verdict == "CLOSE":
        outcome = "close"
        headline = "The rule decided to close the position."
    else:
        outcome = "unknown"
        headline = "This decision could not be read."

    if unknown:
        headline += f" {len(unknown)} condition(s) could not be evaluated."

    return {
        "outcome": outcome,
        "headline": headline,
        "met": met, "unmet": unmet, "unknown": unknown,
        "blockedBy": blocked,
        "dataUsed": {"symbol": d.get("symbol"),
                     "snapshotTs": d.get("snapshotTs"),
                     "ruleDocId": d.get("ruleDocId"),
                     "ruleDocVersion": d.get("ruleDocVersion")},
    }


# code -> plain sentence, for a CLOSED TRADE's journal row. Parallel to
# _CODES above, but this table is about why a position was EXITED, not why
# an order was refused — see each user_loop.py call site that sets
# `closeReason` on the record it hands to `_log_trade`.
_CLOSE_CODES = {
    "TAKE_PROFIT": "Closed at its take-profit target.",
    "STOP_LOSS": "Closed at its stop-loss level.",
    "PROTECTIVE_STOP": "Closed by a protective stop at market price.",
    "WEEKEND_FLATTEN": "Closed ahead of the weekend, to avoid holding the "
                        "position over Saturday/Sunday.",
    "NEWS_EXIT": "Closed ahead of a high-impact news release.",
    "STRATEGY_EXIT": "Closed on the strategy's own exit signal.",
    "SAFETY_CLOSE": "Closed immediately because the broker could not "
                     "confirm the stop-loss.",
    "BROKER_CLOSE": "Closed at the broker; the exact trigger was not "
                     "recorded here.",
    "MANUAL": "Closed by the client.",
    "EMERGENCY_STOP": "Closed by an emergency stop.",
}


def explain_trade(row):
    """Plain-language explanation of one closed-trade journal row: why it
    opened, what it was asked to risk, and why it closed.

    Pure; never raises on a malformed input. Degrades gracefully on an
    older row that predates this feature and is missing some or all of
    these fields — there is no backfill, so a trade logged before this
    shipped reads with fewer parts, never a guessed one. See
    user_loop._log_trade for where each field comes from.

    NEVER states a profit or performance claim: this describes WHAT the
    platform did and WHY, never HOW WELL it turned out. netPnl/grossPnl
    are deliberately never read here — ask the journal row itself for
    the result; ask this for the reasoning.
    """
    r = row if isinstance(row, dict) else {}

    strategy = r.get("strategy") or r.get("strategyId")
    side = str(r.get("side") or "").upper()
    direction = "long" if side == "BUY" else ("short" if side == "SELL" else None)

    if strategy and direction:
        entry = f"Opened {direction} by the {strategy} strategy"
    elif strategy:
        entry = f"Opened by the {strategy} strategy"
    elif direction:
        entry = f"Opened {direction}"
    else:
        entry = "Opened"
    regime = r.get("regime")
    if regime:
        entry += f", in a {regime} regime"
    entry += "."

    code = r.get("closeReason")
    exit_sentence = _CLOSE_CODES.get(code) if code else None
    if not exit_sentence:
        free = str(r.get("closeReasoning") or "").strip()
        if free:
            exit_sentence = free if free.endswith((".", "!", "?")) else free + "."

    headline = entry + (f" {exit_sentence}" if exit_sentence else "")

    risk = None
    risk_usd, risk_pct = r.get("entryRiskUsd"), r.get("entryRiskPct")
    if isinstance(risk_usd, (int, float)) and not isinstance(risk_usd, bool):
        risk = f"Risked ${risk_usd:.2f}"
        if isinstance(risk_pct, (int, float)) and not isinstance(risk_pct, bool):
            risk += f" ({risk_pct:g}% of balance)"
        risk += " at entry."

    stops = None
    sl_pips, tp_pips = r.get("slPips"), r.get("tpPips")
    bits = []
    if isinstance(sl_pips, (int, float)) and not isinstance(sl_pips, bool):
        bits.append(f"stop {sl_pips:g} pips")
    if isinstance(tp_pips, (int, float)) and not isinstance(tp_pips, bool):
        bits.append(f"target {tp_pips:g} pips")
    if bits:
        stops = "Set " + " / ".join(bits) + " at entry."

    # Key indicator values at entry, as plain data rather than prose — a
    # reader (or another feature) that wants the numbers gets them without
    # this module guessing how to phrase five different metrics at once.
    signal = {}
    for key in ("confidence", "regime", "atr", "probability", "evR"):
        v = r.get(key)
        if v is not None:
            signal[key] = v

    reasoning = str(r.get("entryReasoning") or "").strip() or None

    return {
        "headline": headline,
        "entry": entry,
        "exit": exit_sentence,
        "closeReasonCode": code,
        "risk": risk,
        "stops": stops,
        "reasoning": reasoning,
        "signal": signal or None,
    }
