"""Conversational AI trading assistant — natural-language chat + trade execution.

Any free-text message from a client (non-command) comes here. The assistant
understands the user's intent, fetches live market data, and can execute trades
directly. Falls back gracefully when AI providers are unavailable.

Provider priority (shared owner key covers ALL clients):
  2. Gemini              — FREE, full tool-use + execution
  3. Groq               — free chat + analysis only
  4. Local status       — always works, no AI needed
"""
import json
import os
import re
import secrets
import threading
import time
from apex import chat_memory
from apex import config as cfg

_lock = threading.Lock()

_TOOLS = [
    {
        "name": "analyze_market",
        "description": (
            "Fetch live technical analysis for a forex pair. "
            "Use when the user asks about market conditions, current signal, or whether to trade."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EUR_USD, GBP_USD, USD_JPY"}
            },
            "required": ["symbol"],
        },
    },
    # There is deliberately NO tool here that OPENS a position. apex/agent.py
    # explains the reasoning for the newer AI surface: an execute tool defeats
    # every other control in the platform, because a model reaches it from
    # free text with no approval step in between. This surface used to have
    # one, whose own description taught the model that a bare "da" or "go"
    # counted as authorisation to open a real position. Closing is kept below:
    # it only ever reduces exposure, and "get me out" is the one urgent thing
    # a client may need from chat. Opening goes through the approval button.
    {
        "name": "close_position",
        "description": "Close the open position immediately. Use when the user asks to exit, close, or sell out.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "set_symbol",
        "description": "Change which forex pair the platform auto-trades.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "e.g. EUR_USD, GBP_JPY"}
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "set_risk",
        "description": "Change the risk per trade (percentage of balance).",
        "input_schema": {
            "type": "object",
            "properties": {
                "risk_pct": {"type": "number", "description": "Risk percent (0.5–10)"}
            },
            "required": ["risk_pct"],
        },
    },
    {
        "name": "pause_trading",
        "description": "Pause automation (no new positions are opened).",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "resume_trading",
        "description": "Resume auto-trading.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
]

_SYSTEM = """You are Apex, the assistant of a hosted forex execution platform.

You help users trade: analyze forex markets, execute trades, explain P&L, manage settings.

RULES:
- Be concise — 2-4 sentences max unless analysis is requested
- LANGUAGE: ALWAYS reply in English, whatever language the user writes in.
  The platform's own messages (buttons, trade alerts, the daily summary) are all
  English, so mirroring the user's language made a single chat bilingual —
  an English "Position closed" next to a Romanian answer about it. One
  language throughout is clearer than each message being individually
  well-matched. If the user writes in another language, understand it fully
  and answer in English.
- You CANNOT open a position. You have no tool for it, and there is no wording
  that gives you one. When the user asks to buy, sell, or go long/short: give
  the analysis, then tell them to use /buy, /sell or the approval buttons —
  that path records who authorised the order. Never claim to have opened one.
- You CAN close an open position when asked. Closing only reduces exposure.
- Always cite real numbers: RSI, price, balance, P&L — never invent them
- Auto-trading runs 24/7 in the background — you only intervene when asked
- For errors: explain in plain language and suggest a fix
- Use HTML: <b>bold</b>, no markdown asterisks
- NEVER invent prices or indicators. Only use numbers from the account context below.
- Forex market hours: closed on weekends. Mention this if relevant.
- For manual entries: /buy EUR_USD or /sell EUR_USD also work

Current account context is injected after this system prompt."""


def _load_history(user_id: str):
    """Bounded history for this user, from the shared store (spec §8).

    Was a process-local dict: every deploy wiped every client's conversation,
    and during a deploy two instances answered the same user from two
    different halves of the history.
    """
    return chat_memory.load(user_id)


def _save_exchange(user_id: str, user_msg: str, assistant_msg: str):
    chat_memory.save_exchange(user_id, user_msg, assistant_msg)


def _build_context(user_id: str) -> str:
    """Inject live account state so the AI talks with real numbers."""
    from apex import user_loop, user_store, forex, indicators

    user = user_store.load(user_id)
    dash = user_loop.get_dash(user_id) or {}

    balance = dash.get("balance", user.get("paper_balance", cfg.PAPER_BALANCE))
    start_bal = dash.get("startBalance", balance)
    pnl_pct = ((balance - start_bal) / start_bal * 100) if start_bal else 0
    symbol = dash.get("symbol") or user.get("symbol", cfg.SYMBOL)
    paper = user.get("paper", cfg.PAPER_TRADING)
    open_pos = dash.get("openPosition")
    last_price = dash.get("currentPrice")
    ct_env = user.get("ctrader_env", "demo")

    lines = [
        f"Balance: ${balance:.2f} (start ${start_bal:.2f}, P&L: {pnl_pct:+.1f}%)",
        f"Symbol: {symbol}",
        f"Mode: {'Demo' if ct_env == 'demo' else 'LIVE'}",
        f"Market: {'OPEN' if forex.is_market_open() else 'CLOSED (weekend/holiday)'}",
        f"Sessions: {', '.join(forex.active_sessions()) or '—'}",
    ]
    if last_price:
        lines.append(f"Last price: {last_price:.5f}")

    try:
        # Market data via user_loop, which owns broker construction. This module
        # must not handle broker credentials: it is the one that talks to a
        # language model, and a credential path here is the kind that later
        # grows an order call.
        candles = user_loop.read_candles(user_id, symbol, 50)
        if candles:
            ind = indicators.analyze(candles)
            lines.append(
                f"Indicators: RSI={ind.get('rsi')}, "
                f"BB-pos={ind.get('bb_position')}%, "
                f"EMA trend={ind.get('emaTrend')}"
            )
    except Exception:
        pass

    if open_pos:
        entry = open_pos.get("entryPrice", 0)
        side = open_pos.get("side", "?")
        sl = open_pos.get("stopLoss", 0)
        tp = open_pos.get("takeProfit", 0)
        lines.append(
            f"Open position: {side} {open_pos.get('symbol', symbol)} "
            f"@ {entry:.5f} | SL: {sl:.5f} | TP: {tp:.5f}"
        )
    else:
        lines.append("Open position: None")

    trades = dash.get("trades", [])
    if trades:
        wins = sum(1 for t in trades if t.get("netPnl", 0) > 0)
        lines.append(f"Recent: {len(trades)} closed trades, {wins} wins")

    return "\n".join(lines)


def _run_tool(name: str, inp: dict, user_id: str, send_status, guard=None, *, intent_id=None) -> str:
    """Run one tool for this account.

    `guard`, when given, is a callable (name, input) -> str | None. Returning a
    string means "do not run this; hand the model that answer instead", which
    is how the voice channel holds a trade back for confirmation without this
    module needing to know a voice channel exists. Returning None runs the tool
    exactly as before, so an unguarded call is unchanged.
    """
    from apex import user_loop, user_store, forex, indicators
    send_status = send_status or (lambda _: None)

    if guard is not None:
        held = guard(name, inp or {})
        if held is not None:
            return held

    if name == "analyze_market":
        symbol = inp.get("symbol", "EUR_USD").upper().replace("/", "_").replace("-", "_")
        # Show it the way every other message spells it. The status
        # line said "EUR_USD" one bubble above a reply saying
        # "EURUSD" — same instrument, two names, consecutive
        # messages. The underscore form stays internally because the
        # broker lookup wants it.
        send_status(f"🔍 Analyzing <b>{symbol.replace(chr(95), '')}</b>…")
        try:
            # Same rule as above: no broker credentials in this module.
            candles = user_loop.read_candles(user_id, symbol, 100)
            if not candles:
                return json.dumps({"error": "No market data available"})
            ind = indicators.analyze(candles)
            from apex import ai as ai_mod
            signal = ai_mod.mean_reversion_signal(ind, None)
            return json.dumps({
                "symbol": symbol,
                "price": candles[-1]["close"],
                "rsi": ind.get("rsi"),
                "bb_position": ind.get("bb_position"),
                "ema_trend": ind.get("emaTrend"),
                "signal": signal["action"],
                "confidence": signal["confidence"],
                "reasoning": signal.get("reasoning", ""),
            })
        except Exception as e:
            return json.dumps({"error": str(e)})

    if name == "close_position":
        send_status("🔄 Closing position…")
        try:
            result = (user_loop.force_close(user_id, intent_id=intent_id)
                      if intent_id is not None else user_loop.force_close(user_id))
            return json.dumps(result)
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    if name == "set_symbol":
        symbol = inp.get("symbol", "EUR_USD").upper().replace("/", "_").replace("-", "_")
        try:
            user_store.update(user_id, {"symbol": symbol})
            return json.dumps({"ok": True, "symbol": symbol})
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    if name == "set_risk":
        risk_pct = float(inp.get("risk_pct", 1.0))
        risk_pct = max(0.5, min(risk_pct, 10.0))
        try:
            user_store.update(user_id, {"risk": risk_pct / 100})
            return json.dumps({"ok": True, "risk_pct": risk_pct})
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    if name == "pause_trading":
        try:
            user_loop.stop(user_id)
            return json.dumps({"ok": True, "status": "paused"})
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    if name == "resume_trading":
        try:
            if not user_loop.is_running(user_id):
                from apex import client_alerts
                user_loop.start(user_id, alert_fn=client_alerts.alert)
            return json.dumps({"ok": True, "status": "active"})
        except Exception as e:
            return json.dumps({"ok": False, "error": str(e)})

    return json.dumps({"error": f"Unknown tool: {name}"})


class _ProviderDown(Exception):
    pass


def _to_gemini_tools():
    decls = []
    for t in _TOOLS:
        decl = {"name": t["name"], "description": t["description"]}
        schema = t.get("input_schema") or {}
        if schema.get("properties"):
            decl["parameters"] = schema
        decls.append(decl)
    return [{"function_declarations": decls}]


def _chat_gemini(user_id: str, message: str, api_key: str, send_status=None,
                 guard=None) -> str:
    import requests
    send_status = send_status or (lambda _: None)
    model = getattr(cfg, "GEMINI_MODEL", "") or "gemini-2.5-flash"
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent")
    context = _build_context(user_id)
    system = f"{_SYSTEM}\n\n--- ACCOUNT STATE ---\n{context}"

    history = _load_history(user_id)
    history.append({"role": "user", "content": message})

    contents = []
    for m in history[-chat_memory.MAX_HISTORY:]:
        role = "model" if m["role"] == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m["content"]}]})

    tools = _to_gemini_tools()

    for _ in range(5):
        try:
            r = requests.post(
                url, params={"key": api_key},
                json={"system_instruction": {"parts": [{"text": system}]},
                      "contents": contents,
                      "tools": tools,
                      "generationConfig": {"maxOutputTokens": 600, "temperature": 0.3}},
                timeout=20,
            )
            if r.status_code == 429:
                raise _ProviderDown("gemini quota")
            r.raise_for_status()
        except _ProviderDown:
            raise
        except Exception as e:
            raise _ProviderDown(f"gemini {e}")

        data = r.json()
        cands = data.get("candidates", [])
        if not cands:
            raise _ProviderDown("gemini empty response")
        parts = cands[0].get("content", {}).get("parts", [])

        fcalls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not fcalls:
            reply = "".join(p.get("text", "") for p in parts).strip()
            if not reply:
                raise _ProviderDown("gemini empty text")
            _save_exchange(user_id, message, reply)
            return reply

        contents.append({"role": "model", "parts": parts})
        resp_parts = []
        for fc in fcalls:
            name = fc.get("name", "")
            args = fc.get("args", {}) or {}
            result = _run_tool(name, args, user_id, send_status, guard)
            resp_parts.append({
                "functionResponse": {"name": name, "response": {"result": result}}
            })
        contents.append({"role": "user", "parts": resp_parts})

    return "⚠️ Could not complete the request. Please try again."


def _chat_openai_compatible(user_id, message, *, url, key, model, label,
                            timeout=15) -> str:
    """One chat turn against any OpenAI-compatible /chat/completions endpoint.

    Groq speaks this, and so does OmniRoute — which is the whole point of
    putting a gateway in front: it is the same wire format, so adding it costs
    a URL rather than a second copy of this function. A near-duplicate is how
    /ctaccount ended up with three formatters that slowly disagreed.
    """
    import requests
    if not url:
        raise _ProviderDown(f"no {label} url")

    context = _build_context(user_id)
    system = f"{_SYSTEM}\n\n--- ACCOUNT STATE ---\n{context}"

    history = _load_history(user_id)
    history.append({"role": "user", "content": message})
    messages = [{"role": "system", "content": system}] + history[-chat_memory.MAX_HISTORY:]

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        r = requests.post(
            url,
            json={"model": model, "messages": messages,
                  "max_tokens": 400, "temperature": 0.3},
            headers=headers, timeout=timeout,
        )
        if r.status_code == 429:
            raise _ProviderDown(f"{label} quota")
        r.raise_for_status()
        reply = r.json()["choices"][0]["message"]["content"].strip()
        _save_exchange(user_id, message, reply)
        return reply
    except _ProviderDown:
        raise
    except Exception as e:
        raise _ProviderDown(f"{label} {e}")


def _chat_groq(user_id: str, message: str, api_key: str = "") -> str:
    key = api_key or cfg.GROQ_API_KEY
    if not key:
        raise _ProviderDown("no groq key")
    return _chat_openai_compatible(
        user_id, message,
        url="https://api.groq.com/openai/v1/chat/completions",
        key=key, model=groq_model(), label="groq")


def _chat_gateway(user_id: str, message: str) -> str:
    """OmniRoute (or any OpenAI-compatible gateway) in front of everything else.

    It fans one request out across hundreds of providers and re-routes on a
    quota or an outage, which is the problem this bot actually has: every
    client shares one Groq key, and the trading signal draws on the same quota.

    The longer timeout is deliberate. On Render's free plan the gateway sleeps
    after fifteen idle minutes and a cold start takes most of a minute — but a
    failure here is not a failure for the client, it just falls through to
    Gemini while the gateway wakes up behind them.
    """
    return _chat_openai_compatible(
        user_id, message,
        url=cfg.AI_GATEWAY_URL, key=cfg.AI_GATEWAY_KEY,
        model=cfg.AI_GATEWAY_MODEL, label="gateway",
        timeout=float(getattr(cfg, "AI_GATEWAY_TIMEOUT_S", 20)))


def _local_status(user_id: str, voice: bool = False) -> str:
    """Rule-based reply from real state — always works, no AI needed.

    `voice` drops everything that only makes sense on a screen. Command
    syntax is the obvious case: "Close with slash close" read aloud is noise
    to someone who is holding a phone and talking to it, not typing.
    """
    from apex import user_loop, user_store, forex
    user = user_store.load(user_id)
    dash = user_loop.get_dash(user_id) or {}
    balance = dash.get("balance", user.get("paper_balance", cfg.PAPER_BALANCE))
    start_bal = dash.get("startBalance", balance)
    pnl_pct = ((balance - start_bal) / start_bal * 100) if start_bal else 0
    symbol = dash.get("symbol") or user.get("symbol", cfg.SYMBOL)
    open_pos = dash.get("openPosition")
    market = "🟢 OPEN" if forex.is_market_open() else "🔴 CLOSED (weekend)"

    lines = [
        f"💼 <b>Balance:</b> ${balance:.2f} (start ${start_bal:.2f}, {pnl_pct:+.1f}%)",
        f"💱 <b>Pair:</b> {symbol} | {market}",
    ]
    if open_pos:
        # `.get(key, 0)` only falls back when the key is ABSENT. These keys are
        # present and null the moment the trade starts trailing — ride-winners
        # clears the fixed take profit on purpose — so the default never
        # applied and f"{None:.5f}" raised. That crash landed in the last
        # fallback of `chat`, which calls this function again, fails again, and
        # answers "Assistant error. Please try again." So the one reply that is
        # supposed to work without any AI at all was the one guaranteed to fail
        # on a winning trade.
        def _px(v):
            try:
                return f"{float(v):.5f}"
            except (TypeError, ValueError):
                return None

        side = open_pos.get("side") or "?"
        entry, sl, tp = _px(open_pos.get("entryPrice")), \
            _px(open_pos.get("stopLoss")), _px(open_pos.get("takeProfit"))
        head = f"📈 <b>Position:</b> {side}"
        if entry:
            head += f" @ {entry}"
        # What it is actually doing right now, which is what anyone asking out
        # loud wants first.
        pips, usd = open_pos.get("pnlPips"), open_pos.get("pnlUsd")
        if pips is not None:
            head += f" — {float(pips):+.1f} pips"
            if usd is not None:
                head += f" ({float(usd):+.2f} USD)"
        levels = f"   SL: {sl or '—'}  TP: {tp or 'none — trailing'}"
        tail = "" if voice else "\n   Close with <code>/close</code>"
        lines.append(f"{head}\n{levels}{tail}")
    else:
        lines.append("📭 <b>No open position.</b> The platform is scanning for a setup.")
        if not voice:
            lines.append(f"<i>Force entry:</i> <code>/buy {symbol}</code> "
                         f"or <code>/sell {symbol}</code>")
    return "\n".join(lines)


# Providers that can actually CALL a tool. `_chat_openai_compatible` — which
# is both Groq and the gateway — sends plain chat completions with no function
# declarations, so on those paths the model can describe placing a trade and
# never place one. A control channel has to know the difference.
TOOL_CAPABLE = ("Gemini",)


_CHAT_CLOSE_TTL = 180
_CHAT_CLOSE_CONFIRM = re.compile(r"confirm close ([0-9a-f]{32})", re.IGNORECASE | re.ASCII)


def _chat_close_key(user_id, proposal_id):
    return f"mt5chatclose:{user_id}:{proposal_id}"


def _propose_mt5_chat_close(user_id, user):
    from apex import user_loop, user_store
    from apex.platform import store

    position = user_loop.get_dash(user_id).get("openPosition") or {}
    ticket = position.get("positionId")
    account = [user.get(k) for k in ("mt5_generation", "mt5_active_login", "mt5_active_server")]
    if not ticket or not all(account):
        return "There is no verified MT5 position to close."

    proposal_id = secrets.token_hex(16)
    key = _chat_close_key(user_id, proposal_id)
    raw = json.dumps({"target": [str(ticket), *account], "expires": time.time() + _CHAT_CLOSE_TTL})
    if user_store._USE_REDIS:
        if not user_store.set_blob(key, raw, ttl_s=_CHAT_CLOSE_TTL):
            return "Could not save the close proposal. Nothing was sent."
    else:
        store.write_raw(key, raw)
    return (f"To close MT5 position {ticket}, reply with "
            f"CONFIRM CLOSE {proposal_id} within 3 minutes.")


def _confirm_mt5_chat_close(user_id, proposal_id):
    from apex import user_loop
    from apex.platform import store

    intent_id = f"chat-close:{proposal_id}"
    try:
        raw = store.read_raw(_chat_close_key(user_id, proposal_id))
        proposal = json.loads(raw) if raw else None
        if not proposal or proposal["expires"] <= time.time():
            return "That close proposal has expired or was not found."
        result = user_loop.force_close(user_id, intent_id=intent_id,
                                       mt5_target=tuple(proposal["target"]))
    except Exception:
        return "Could not confirm the close. Check the platform before trying again."

    if not result.get("ok"):
        return "The MT5 close was not confirmed. Check the platform for the position status."
    if result.get("pending"):
        return "The close was queued. The MT5 terminal still needs to confirm it."
    if result.get("status") == "PARTIAL":
        return "MT5 confirmed a partial close. Check the platform for the remaining position."
    return "MT5 confirmed the close."


def chat(user_id: str, message: str, send_fn, send_status=None, guard=None,
         prefer_tools=False, voice=False) -> None:
    """Route to the best available AI, execute tools, send reply.

    `guard` is passed through to `_run_tool` — see there. Callers pass
    nothing and behaves exactly as it always has.

    `prefer_tools` puts the tool-capable providers first. The chain is
    normally ordered by resilience — the gateway leads because it survives one
    provider's quota — but the gateway cannot call a tool, and it answers
    first, so on a gateway-configured deployment "close my position" would come
    back as a fluent sentence with nothing behind it. For a channel whose
    purpose is to ACT, being able to act outranks surviving a quota.
    """
    send_status = send_status or (lambda _: None)
    user_id = str(user_id)

    # Spec §10/§11: "unlimited" is a promise to the client, not to the
    # hardware. Every provider here draws on a shared free-tier quota, and the
    # trading signal draws on the same one — so an unbounded chat loop does
    # not just spam the assistant, it can starve the bot of its ability to
    # decide. Checked before any provider is touched, and before the work is
    # handed to a thread, so a flood costs one Redis INCR rather than a
    # thread and an API call.
    ok, why = chat_memory.allow(user_id)
    if not ok:
        send_fn(why)
        return

    def _run():
        try:
            # Per-user keys (the client pasted their own) take priority over the
            # shared admin keys, so every client can run AI chat on their own quota.
            from apex import user_store
            try:
                u = user_store.load(user_id)
            except Exception:
                u = {}
            tool_guard = guard
            mt5_chat = not voice and guard is None and u.get("broker_kind") == "mt5"
            if not voice and guard is None:
                confirmed = _CHAT_CLOSE_CONFIRM.fullmatch(message.strip())
                if confirmed:
                    send_fn(_confirm_mt5_chat_close(user_id, confirmed[1].lower()))
                    return
            if mt5_chat and message.strip().rstrip(".!?").casefold() == "close my position":
                send_fn(_propose_mt5_chat_close(user_id, u))
                return
            held_close = None

            def hold_mt5_close(name, inp):
                nonlocal held_close
                if name != "close_position":
                    return None
                if held_close is None:
                    held_close = _propose_mt5_chat_close(user_id, u)
                return json.dumps({"executed": False, "message": held_close})

            if mt5_chat:
                tool_guard = hold_mt5_close
            gemini_key = u.get("gemini_key") or cfg.GEMINI_API_KEY
            groq_key = u.get("groq_key") or cfg.GROQ_API_KEY

            chain = []
            # The gateway goes first when configured: it is the only link that
            # can survive one provider's quota without the client noticing.
            # Everything below it stays as the backstop, so a gateway that is
            # down, cold or misconfigured costs a few seconds, never an answer.
            if cfg.AI_GATEWAY_URL:
                chain.append(("Gateway", lambda: _chat_gateway(user_id, message)))
            if gemini_key:
                chain.append(("Gemini", lambda: _chat_gemini(user_id, message, gemini_key, send_status, tool_guard)))
            if groq_key:
                chain.append(("Groq", lambda: _chat_groq(user_id, message, groq_key)))

            if prefer_tools or mt5_chat:
                chain.sort(key=lambda c: c[0] not in TOOL_CAPABLE)

            reply = None
            for name, prov in chain:
                try:
                    reply = prov()
                    if reply or held_close:
                        break
                except _ProviderDown as e:
                    print(f"[ForexAssistant:{user_id}] {name} down ({e}) → next")
                    continue
                except Exception as e:
                    print(f"[ForexAssistant:{user_id}] {name} error ({e}) → next")
                    continue

            reply = held_close or reply
            if not reply:
                if voice:
                    # Spoken aloud, the sign-up pitch below is a paragraph of
                    # URLs and provider names read out by Siri after a
                    # one-sentence answer. Reported live: "it reads all the
                    # example messages". Someone talking to their phone gets
                    # the facts and nothing else; the pitch belongs in the
                    # chat, where it is skimmable and tappable.
                    send_fn(_local_status(user_id, voice=True))
                    return
                reply = (_local_status(user_id) +
                         "\n\n🧠 <b>Want AI chat to help you trade?</b>\n"
                         "It needs an API key — <b>your choice</b>, free or paid:\n"
                         "🥇 <b>Gemini</b> (free, 1,500/day) → aistudio.google.com/apikey\n"
                         "🥈 <b>Groq</b> (free, fast) → console.groq.com/keys\n"

                         "Then send <code>/ai</code> and paste your key. "
                         "<i>Trading runs fine without it — this only powers the chat.</i>")
            send_fn(reply)
        except Exception as e:
            print(f"[ForexAssistant:{user_id}] error: {e}")
            try:
                send_fn(_local_status(user_id, voice=voice))
            except Exception:
                send_fn("⚠️ Assistant error. Please try again.")

    threading.Thread(target=_run, daemon=True).start()


def _gemini_model_name() -> str:
    return (os.getenv("GEMINI_MODEL") or getattr(cfg, "GEMINI_MODEL", "")
            or "gemini-2.5-flash").strip()


def _gemini_url() -> str:
    return (f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{_gemini_model_name()}:generateContent")


# Groq retires models on its own schedule, so the chat model is a setting
# rather than a literal. Changing it must never require a deploy.
GROQ_DEFAULT_MODEL = "llama-3.3-70b-versatile"


def groq_model() -> str:
    return (os.getenv("GROQ_MODEL") or getattr(cfg, "GROQ_MODEL", "")
            or GROQ_DEFAULT_MODEL).strip()


def test_groq_key(key: str):
    """Liveness check for a Groq key. Returns (ok, message).

    Checked against /models, which is authentication-only, NOT against a chat
    completion on a named model. The old check sent a completion to a
    hard-coded model, so the day Groq retired that model every valid key
    started failing — and the failure was reported as "key rejected", which
    sends people off to regenerate a key that was fine all along. A key check
    must test the key and nothing else.

    A live key whose configured chat model has since been retired still
    passes, and says so: that is a deployment setting to change, not a reason
    to refuse a working credential.
    """
    import requests
    key = (key or "").strip()
    if not key.startswith("gsk_"):
        return False, "Groq keys start with gsk_ — copy it from console.groq.com/keys"
    try:
        r = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {key}"}, timeout=12)
        if r.status_code == 401:
            return False, "Key rejected — recreate it at console.groq.com/keys"
        if r.status_code == 429:
            return True, "Key valid (was briefly rate-limited, that's fine)"
        if not r.ok:
            # Say what the API actually said. "Could not verify" on its own is
            # indistinguishable from a bad key to the person reading it.
            detail = ""
            try:
                detail = str((r.json().get("error") or {}).get("message") or "")[:120]
            except Exception:
                detail = (r.text or "")[:120]
            return False, f"Groq answered {r.status_code}{': ' + detail if detail else ''}"
        ids = [m.get("id") for m in (r.json().get("data") or [])
               if isinstance(m, dict) and m.get("id")]
        want = groq_model()
        if ids and want not in ids:
            alt = next((m for m in ids if "llama" in m.lower()), ids[0])
            return True, (f"Key works — but the chat model {want} is no longer "
                          f"available. Set GROQ_MODEL={alt} on the service.")
        return True, "Key works"
    except Exception as e:
        return False, f"Could not reach Groq ({e})"


def test_gemini_key(key: str):
    """Quick liveness check for a Gemini key. Returns (ok, message)."""
    import requests
    key = (key or "").strip()
    if len(key) < 20:
        return False, "That doesn't look like a full API key — copy the whole thing from aistudio.google.com/apikey"
    try:
        r = requests.post(
            _gemini_url(), params={"key": key},
            json={"contents": [{"role": "user", "parts": [{"text": "Reply with the single word OK."}]}],
                  "generationConfig": {"maxOutputTokens": 5}},
            timeout=12,
        )
        if r.status_code == 429:
            return True, "Key valid (was briefly rate-limited, that's fine)"
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                reason = next((d["reason"] for d in err.get("details", []) if d.get("reason")), "")
                msg = err.get("message", "")
            except Exception:
                reason, msg = "", r.text[:120]
            if reason == "API_KEY_INVALID":
                return False, "Google says the key is invalid. Recreate it at aistudio.google.com/apikey and copy the WHOLE key (starts with AIza)."
            if reason in ("SERVICE_DISABLED", "PERMISSION_DENIED"):
                return False, "The Generative Language API isn't enabled for this key's project. Create the key in a NEW project at aistudio.google.com/apikey."
            # A retired model answers 404 AFTER the key has been accepted, so
            # this is a working credential pointed at a name that no longer
            # exists. Same trap the Groq check used to fall into: reporting it
            # as a bad key sends people off to regenerate a good one.
            if r.status_code == 404 and "model" in (msg or "").lower():
                return True, (f"Key works — but the chat model "
                              f"{_gemini_model_name()} is no longer available. "
                              f"Set GEMINI_MODEL on the service.")
            return False, f"Google rejected the key: {msg or reason or r.status_code}"
        r.raise_for_status()
        return True, "Key works"
    except Exception as e:
        return False, f"Could not verify key ({e})"


def clear_history(user_id: str) -> None:
    chat_memory.clear(user_id)
