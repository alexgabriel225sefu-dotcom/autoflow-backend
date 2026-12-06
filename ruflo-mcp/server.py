"""Ruflo MCP server — a remote control connector for the Apex trading bots.

Hosted by the operator and wired into Claude as a custom connector. It talks to
the SAME Upstash Redis the bots use:

  • reads the bots' event ring buffer + audit trail directly
  • sends commands on {ns}:commands and polls {ns}:cmdresult:{id} for the reply
    (the bot executes them — see apex/control.py + apex/control_actions.py)

Security:
  • Mounted behind a secret path segment: RUFLO_MCP_SECRET. The connector URL is
    https://<host>/<secret>/mcp — without the secret you get 404.
  • Write actions additionally require MCP_CONTROL_ENABLED=true ON THE BOTS, an
    independent kill-switch the operator controls.
  • Only the operator has the Upstash creds this server needs.

Env:
  UPSTASH_REDIS_REST_URL, UPSTASH_REDIS_REST_TOKEN   (same as the bots)
  RUFLO_MCP_SECRET                                    (path secret for the URL)
  RUFLO_MCP_TOKEN                                     (optional: also require a Bearer header)
  RUFLO_ALLOWED_HOSTS                                 (optional: extra hostnames, comma list)
  PORT                                                (Render sets this)
"""
import hashlib
import hmac
import json
import os
import time
import uuid

import requests
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import TransportSecuritySettings

import guard

_REDIS = {
    "forex": {
        "url": (os.getenv("UPSTASH_REDIS_REST_URL") or "").rstrip("/"),
        "token": os.getenv("UPSTASH_REDIS_REST_TOKEN") or "",
    },
}

# The path segment that makes this endpoint's URL unguessable. It defaulted to
# the literal "ruflo", published in this repository — so the whole operator
# surface sat at a URL anyone could type. Financial actions were still safe
# (the bot refuses level 2/3 without MCP_SIGNING_SECRET), but the read tools
# are not nothing: user_detail, trade_journal, audit_log and bot_status expose
# client records. Production now refuses to start rather than serve them from a
# guessable path.
_SECRET = (os.getenv("RUFLO_MCP_SECRET") or "").strip()
_IS_PROD = (os.getenv("APP_ENV") or "").strip().lower() not in (
    "dev", "development", "local", "test")
if not _SECRET:
    if _IS_PROD:
        raise SystemExit(
            "[FATAL] RUFLO_MCP_SECRET is not set. It is the only thing making "
            "this operator endpoint's URL unguessable, and the endpoint exposes "
            "client records. Set it, or set APP_ENV=dev for local work."
        )
    _SECRET = "dev-only-unguessable-nothing"

_PRODUCTS = {"forex"}

_SITE = (os.getenv("SITE_URL") or "https://aicashsystem.space").rstrip("/")


def _ns(product: str) -> str:
    p = (product or "").strip().lower()
    if p not in _PRODUCTS:
        raise ValueError(f"product must be one of {sorted(_PRODUCTS)}")
    return p


def _redis(product: str, *parts):
    cfg = _REDIS.get(product, _REDIS["forex"])
    r = requests.post(cfg["url"], json=[str(p) for p in parts],
                      headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=10)
    r.raise_for_status()
    return r.json().get("result")


# Who this server acts as, and the secret that proves it.
#
# The bot refuses level 2 and level 3 commands from an operator it cannot
# identify. A name alone is not identification — anyone who can write to the
# command queue could type one — so when MCP_SIGNING_SECRET is set the envelope
# is signed and the bot verifies it. The secret is shared between this server
# and the bot, and nothing else needs it.
OPERATOR = (os.getenv("MCP_OPERATOR_NAME") or "").strip()
SIGNING_SECRET = (os.getenv("MCP_SIGNING_SECRET") or "").strip()


def _sign(envelope: dict) -> str:
    """HMAC over the canonical envelope. Empty when no secret is configured."""
    if not SIGNING_SECRET:
        return ""
    payload = json.dumps({k: envelope[k] for k in ("id", "action", "args", "ts",
                                                   "operator")},
                         sort_keys=True, separators=(",", ":"))
    return hmac.new(SIGNING_SECRET.encode(), payload.encode(),
                    hashlib.sha256).hexdigest()


def _call(product: str, action: str, args: dict = None, timeout: float = 20.0):
    """Send a command to the bot and wait for its result."""
    ns = _ns(product)
    cid = uuid.uuid4().hex[:16]
    envelope = {"id": cid, "action": action, "args": args or {},
                "ts": int(time.time()), "operator": OPERATOR}
    sig = _sign(envelope)
    if sig:
        envelope["sig"] = sig
    _redis(ns, "LPUSH", f"{ns}:commands", json.dumps(envelope))
    deadline = time.time() + timeout
    key = f"{ns}:cmdresult:{cid}"
    while time.time() < deadline:
        raw = _redis(ns, "GET", key)
        if raw:
            try:
                return json.loads(raw)
            except Exception:
                return {"ok": False, "data": "unparseable result"}
        time.sleep(1.0)
    return {"ok": False, "data": f"timeout — the {ns} bot did not answer in "
            f"{timeout:g}s (is it deployed and running?)"}


def _lrange(product: str, key: str, n: int):
    ns = _ns(product)
    raw = _redis(ns, "LRANGE", f"{ns}:{key}", 0, max(1, min(int(n), 200)) - 1) or []
    out = []
    for r in raw:
        try:
            out.append(json.loads(r))
        except Exception:
            pass
    return out


# Serve the MCP endpoint natively at /<secret>/mcp — mounting FastMCP under a
# Starlette prefix skips its lifespan, which never starts the session manager
# (the endpoint then dies with a connect error). Setting the path here keeps the
# lifespan intact.
#
# The secret path is no longer the only control (scan finding F-11):
#   * Host / DNS-rebinding protection is on whenever the service knows its own
#     hostname (Render sets RENDER_EXTERNAL_HOSTNAME; RUFLO_ALLOWED_HOSTS adds
#     more), and browser Origins are refused. With no known host it stays off,
#     with a warning, rather than locking the connector out.
#   * RUFLO_MCP_TOKEN, when set, must also arrive as `Authorization: Bearer`.
_TRANSPORT = guard.transport_settings(os.environ)
if _TRANSPORT is None:
    print("[WARN] no RENDER_EXTERNAL_HOSTNAME or RUFLO_ALLOWED_HOSTS: Host "
          "(DNS-rebinding) protection is OFF; the secret path is the only guard.")
    _TRANSPORT_SETTINGS = TransportSecuritySettings(enable_dns_rebinding_protection=False)
else:
    _TRANSPORT_SETTINGS = TransportSecuritySettings(**_TRANSPORT)
if len(_SECRET) < 24 and _IS_PROD:
    print("[WARN] RUFLO_MCP_SECRET is shorter than 24 characters; use a longer one.")
mcp = FastMCP(
    "ruflo",
    stateless_http=True,
    streamable_http_path=f"/{_SECRET}/mcp",
    transport_security=_TRANSPORT_SETTINGS,
)


# ─── Read tools ────────────────────────────────────────────
@mcp.tool()
def bot_alive(product: str) -> dict:
    """Is the bot alive? Returns seconds since its last heartbeat."""
    ns = _ns(product)
    hb = _redis(ns, "GET", f"{ns}:mcp_heartbeat")
    if not hb:
        return {"alive": False, "reason": "no heartbeat — bot down or control plane off"}
    age = int(time.time()) - int(hb)
    return {"alive": age < 120, "last_seen_sec_ago": age}


@mcp.tool()
def bot_status(product: str) -> dict:
    """Live snapshot: active users and each one's symbol, strategy, running
    state, balance and connected cTrader account. product = forex."""
    return _call(product, "status")


@mcp.tool()
def user_detail(product: str, user_id: str) -> dict:
    """Full (token-redacted) settings + dashboard for one user."""
    return _call(product, "user_detail", {"user_id": user_id})


@mcp.tool()
def trade_journal(product: str, user_id: str, limit: int = 200,
                  labelled_only: bool = False) -> dict:
    """The full closed-trade journal for one user — newest first.

    Use this instead of user_detail when analysing performance. The dash's
    trade list is capped at 50 and rebuilt in memory, so after a restart it
    holds only what has closed since; this reads the durable journal.

    The reply reports `total` and `labelled` separately, and the difference
    matters: a row without a confidence has no regime, no strategy version and
    no entry snapshot, so it can say a trade happened but not why. Only the
    labelled rows can answer "what works". Pass labelled_only=True to get just
    those.

    Read-only. Makes no broker call and changes nothing.
    """
    return _call(product, "trade_journal", {
        "user_id": user_id, "limit": limit, "labelled_only": labelled_only})


@mcp.tool()
def ctrader_account(product: str, user_id: str) -> dict:
    """Live cTrader balance + all open positions for a user, read fresh from
    the broker."""
    return _call(product, "ctrader_account", {"user_id": user_id})


@mcp.tool()
def recent_events(product: str, limit: int = 40) -> dict:
    """Recent notable events (errors, closes, health, stops) — newest first.
    Read straight from Redis, so it works even if the bot is down."""
    return {"events": _lrange(product, "events", limit)}


@mcp.tool()
def audit_log(product: str, limit: int = 40) -> dict:
    """Every remote command executed on the bot — the tamper-evident trail."""
    return {"audit": _lrange(product, "audit", limit)}


@mcp.tool()
def recent_commands(product: str, limit: int = 60) -> dict:
    """What clients sent in Telegram (level tg_in) and the exact orders the bot
    sent to cTrader (level order) — newest first."""
    evs = _lrange(product, "events", 200)
    keep = [e for e in evs if e.get("level") in ("tg_in", "order")]
    return {"commands": keep[:max(1, int(limit))]}


# ─── Action tools (need MCP_CONTROL_ENABLED=true on the bot) ──
@mcp.tool()
def restart_user(product: str, user_id: str, confirm: bool = False) -> dict:
    """Restart a user's trading loop (heals a stuck/desynced loop)."""
    return _call(product, "restart_loop", {"user_id": user_id, "confirm": bool(confirm)})


@mcp.tool()
def bot_power(product: str, user_id: str, on: bool, confirm: bool = False) -> dict:
    """Turn a user's bot ON (start trading) or OFF (pause)."""
    return _call(product, "bot_on" if on else "bot_off",
                 {"user_id": user_id, "confirm": bool(confirm)})


@mcp.tool()
def refresh_ctrader_token(product: str, user_id: str, confirm: bool = False) -> dict:
    """Force a cTrader token refresh + reconnect for a user (heals auth errors)."""
    return _call(product, "refresh_token", {"user_id": user_id, "confirm": bool(confirm)})


@mcp.tool()
def set_user_setting(product: str, user_id: str, key: str, value,
                     confirm: bool = False) -> dict:
    """Change one strategy/risk setting for a user (e.g. strategy, risk, symbol,
    timeframe, trailing, max_trades_day) and restart their loop. Auth/token/
    license fields are not settable."""
    return _call(product, "set_setting",
                 {"user_id": user_id, "key": key, "value": value,
                  "confirm": bool(confirm)})


@mcp.tool()
def send_telegram(product: str, user_id: str, text: str, confirm: bool = False) -> dict:
    """Send a Telegram message to a user from the bot."""
    return _call(product, "send_message",
                 {"user_id": user_id, "text": text, "confirm": bool(confirm)})


@mcp.tool()
def force_close(product: str, user_id: str, intent_id: str, confirm: bool = False) -> dict:
    """Close a position. Choose an intent_id once per action and reuse it on retries."""
    return _call(product, "force_close", {
        "user_id": user_id, "intent_id": intent_id, "confirm": confirm,
    })


@mcp.tool()
def open_trade(product: str, user_id: str, side: str, intent_id: str,
               symbol: str = None, confirm: bool = False) -> dict:
    """Open a trade on command: side = BUY or SELL, optional symbol (defaults to
    the user's current symbol). SAFETY: demo accounts only — the bot refuses on a
    real-money account. Choose an intent_id once per action and reuse it on retries."""
    args = {"user_id": user_id, "side": side, "intent_id": intent_id,
            "confirm": confirm}
    if symbol:
        args["symbol"] = symbol
    return _call(product, "force_trade", args)


@mcp.tool()
def client_message(product: str, user_id: str, text: str, confirm: bool = False) -> dict:
    """Send `text` to the bot AS THE CLIENT — the bot handles it and replies in
    their Telegram, exactly as if they had typed it.

    This drives the real command dispatch (same access checks, same handlers,
    same replies), so it is the way to verify what a client actually gets
    rather than reading the code and hoping. Use it for read-only and
    configuration commands: /status, /help, /strategy, /risk, /summary,
    /verbose, /report, /news, or plain-language questions.

    REFUSED, by design: /reset, /paper, /env, /setkeys, /deploy, /purgebad,
    /grant, /revoke, /buy, /sell, /close. Those are destructive or move real
    money and must be sent by the account owner. Use open_trade / force_close
    for trades — they are separately audited and demo-only."""
    return _call(product, "client_message",
                 {"user_id": user_id, "text": text, "confirm": bool(confirm)})


def _site_post(path: str, body: dict, timeout: float = 15.0):
    r = requests.post(f"{_SITE}{path}", json=body, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"error": f"HTTP {r.status_code}"}

async def _health(request):
    return PlainTextResponse("ruflo-mcp ok")


# The MCP app already serves /<secret>/mcp (with its lifespan). Add a root health
# check for Render. Connector URL: https://<host>/<secret>/mcp
app = mcp.streamable_http_app()
app.router.routes.append(Route("/", _health))
app.router.routes.append(Route("/healthz", _health))

_TOKEN = (os.getenv("RUFLO_MCP_TOKEN") or "").strip()
if _TOKEN:
    app = guard.TokenGate(app, _TOKEN)


if __name__ == "__main__":
    import uvicorn
    # access_log=False: uvicorn's access line prints the request path, which here
    # is the secret.
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), access_log=False)
