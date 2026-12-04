"""Per-user MT5 bridge connector — the EA feeds this; the engine drives it.

WHY THIS EXISTS, AND WHY IT IS NOT apex/brokers/mtbridge.py

mtbridge.py was built for the single-user Telegram bot: one process, one
MT_BRIDGE_SECRET, one global `_state` dict. That is why it was pulled out of
`apex/brokers/__init__.py`'s registry — a second user's EA could read or feed
the first user's state, because there was no per-user anything to check.

This module is the same wire protocol (the EA in mt5/ApexBridge.mq5 needs no
changes at all) but every piece of state is keyed by user_id, and every
secret is unique to one user, generated when THEY connect MT5, never shared.
Compromising one user's bridge secret exposes exactly one user's MT5 account
and nothing else — the property mtbridge.py never had.

THIS IS "APPROACH 3" FROM docs/MT5_CLOUD_CONNECTOR_SPIKE.md, DELIBERATELY

That spike recommended against a client-installed bridge for a read-only
V1.5 feature, because it fails "no install, phone-only". The owner's decision
(2026-12) is that MT5 must have full automation parity with cTrader — order
placement, not just reading — and on MetaTrader there is exactly one way to
get that without handing a trading-capable broker password to a third-party
vendor: the credential stays on the client's own MT5 terminal, and the EA
there is the only thing that ever sees it. That is this module's whole
reason for existing. See that doc's section 2, Approach 3's own note: "if the
privacy cost [of a cloud vendor holding the password] is ever judged
unacceptable, this is what the alternative looks like."

WHAT THE PLATFORM NEVER SEES

No MT5 login, no MT5 password, no broker server name. The bridge secret this
module hands out authorises *relaying through our server*, nothing at the
broker. The EA itself holds the only thing that can reach the trade server.

WIRE FORMAT (unchanged from the old module, so the existing EA just works):

    SECRET=...                          this user's bridge token
    SYMBOL=EURUSD
    BID=1.08500 / ASK=1.08512
    BALANCE=10000.00 / EQUITY=10005.20
    POSITION=BUY|0.12|1.08400           or POSITION=NONE
    ACK=42|FILLED|1.08501               (repeated, optional)
    CANDLE=1718000000|o|h|l|c|v         (repeated, oldest->newest)

Response:
    OK
    CMD=42|OPEN|BUY|0.12|1.08350|1.08800   id|action|side|lots|sl|tp
    CMD=43|CLOSE
"""
import hashlib
import secrets
import threading
import time

from apex import config as cfg
from apex import user_store

PROVIDER = "mt5_bridge"
# The single source of truth for the EA's sync path — platform_server.py
# imports this rather than declaring its own copy, so the two can never
# silently drift apart.
SYNC_PATH = "/api/mt/sync"
STALE_AFTER = 90          # seconds without a sync -> bridge considered offline
UNITS_PER_LOT = 100_000

_lock = threading.Lock()
# Ephemeral, in-process, per-user. Market data and pending commands are not
# durable state — if the process restarts, the EA's next sync (at most
# SyncSeconds later) repopulates this within one tick. Nothing here is a
# credential, so nothing here needs user_store's encryption.
_by_user: dict[str, dict] = {}


def _fresh_user_state() -> dict:
    return {
        "symbol": None,
        "bid": 0.0, "ask": 0.0,
        "balance": 0.0, "equity": 0.0,
        "position": None,
        "candles": [],
        "last_sync": 0.0,
        "commands": [],      # [{"id", "line"}]
        "acks": {},          # id -> (status, price)
        "next_id": 1,
    }


def _state_for(user_id: str) -> dict:
    s = _by_user.get(user_id)
    if s is None:
        s = _fresh_user_state()
        _by_user[user_id] = s
    return s


def _token_index_key(token: str) -> str:
    # The reverse-lookup key is a hash of the token, not the token itself, so
    # a Redis dump alone does not hand out valid bridge secrets — the token
    # a client pastes into the EA is never what gets written as a key.
    return "mt5tok:" + hashlib.sha256(token.encode()).hexdigest()


def _to_bot_symbol(mt_symbol: str) -> str:
    s = (mt_symbol or "").upper().split(".")[0]   # brokers suffix symbols: EURUSD.a
    return f"{s[:3]}_{s[3:6]}" if len(s) >= 6 else s


# ─── connecting / disconnecting (the onboarding flow) ──────────────────────

def generate_secret(user_id: str) -> str:
    """Issue a fresh bridge secret for this user, replacing any existing one.

    Returned once, to be shown to the client for pasting into the EA's
    `Secret` input — the same shape as showing an API key once. We do not
    keep a display copy; `user_store` holds it encrypted, same field class as
    `ctrader_access_token`.
    """
    user_id = str(user_id)
    token = secrets.token_urlsafe(32)
    old = user_store.load(user_id).get("mt5_bridge_secret") or ""
    if old:
        user_store.del_blob(_token_index_key(old))
    user_store.update(user_id, {"mt5_bridge_secret": token,
                                 "mt5_linked_at": time.time()})
    user_store.set_blob(_token_index_key(token), user_id)
    with _lock:
        _by_user[user_id] = _fresh_user_state()
    return token


def revoke(user_id: str) -> None:
    """Disconnect MT5 for this user. The EA keeps syncing but every call
    is refused from the next sync onward, same as a client who forgot an
    old token still gets a 403 and nothing else."""
    user_id = str(user_id)
    token = user_store.load(user_id).get("mt5_bridge_secret") or ""
    if token:
        user_store.del_blob(_token_index_key(token))
    user_store.update(user_id, {"mt5_bridge_secret": "", "mt5_linked_at": None})
    with _lock:
        _by_user.pop(user_id, None)


def is_connected(user_id: str) -> bool:
    """Whether a secret has been issued AND the EA has synced recently.

    Two different facts on purpose: a client can be "linked" (has a secret)
    but offline (EA not running, VPS down), and the UI needs to tell those
    apart rather than calling both "connected".
    """
    token = user_store.load(str(user_id)).get("mt5_bridge_secret") or ""
    if not token:
        return False
    s = _by_user.get(str(user_id))
    return bool(s) and (time.time() - s["last_sync"]) <= STALE_AFTER


def user_id_for_token(token: str):
    """The owning user_id for a bridge secret, or None. Used only by the
    sync endpoint — nothing else needs to resolve a token to a user."""
    if not token:
        return None
    return user_store.get_blob_strict(_token_index_key(token))


# ─── EA sync endpoint logic ─────────────────────────────────────────────────

def handle_sync(body: str) -> tuple:
    """Process one EA sync. Returns (http_status, response_text).

    Unlike the retired mtbridge.handle_sync, the secret in the body is looked
    up to find WHICH user this is — it is never compared against one shared
    value, so there is no secret whose compromise affects more than its own
    owner.
    """
    lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    fields = {}
    candles = []
    acks = []
    for ln in lines:
        key, _, val = ln.partition("=")
        key = key.upper()
        if key == "CANDLE":
            p = val.split("|")
            if len(p) >= 6:
                try:
                    candles.append({"time": int(float(p[0])), "open": float(p[1]),
                                    "high": float(p[2]), "low": float(p[3]),
                                    "close": float(p[4]), "volume": float(p[5])})
                except ValueError:
                    pass
        elif key == "ACK":
            acks.append(val)
        else:
            fields[key] = val

    token = fields.get("SECRET") or ""
    user_id = user_id_for_token(token)
    if not token or not user_id:
        return 403, "ERR=bad secret"

    with _lock:
        st = _state_for(user_id)
        st["symbol"] = _to_bot_symbol(fields.get("SYMBOL", ""))
        for src, dst in (("BID", "bid"), ("ASK", "ask"),
                         ("BALANCE", "balance"), ("EQUITY", "equity")):
            try:
                st[dst] = float(fields.get(src, st[dst]))
            except ValueError:
                pass
        pos = fields.get("POSITION", "NONE")
        if pos == "NONE" or not pos:
            st["position"] = None
        else:
            p = pos.split("|")
            st["position"] = {"side": p[0],
                              "lots": float(p[1]) if len(p) > 1 else 0,
                              "entry": float(p[2]) if len(p) > 2 else 0}
        if candles:
            st["candles"] = candles
        st["last_sync"] = time.time()

        for a in acks:
            p = a.split("|")
            try:
                st["acks"][int(p[0])] = (p[1] if len(p) > 1 else "FILLED",
                                         float(p[2]) if len(p) > 2 else 0.0)
            except (ValueError, IndexError):
                pass
        acked = set(st["acks"])
        st["commands"][:] = [c for c in st["commands"] if c["id"] not in acked]
        out = "OK\n" + "".join(f"CMD={c['line']}\n" for c in st["commands"])
    return 200, out


# ─── broker interface (same shape as CtraderBroker) ─────────────────────────

class MT5Broker:
    """Per-user MT5 connector, constructed the same way CtraderBroker is:
    one instance per user, never a shared module-level singleton."""

    __broker_name__ = "mt5"

    def __init__(self, user_cfg):
        # user_cfg carries only what user_loop._make_broker already builds
        # for every broker: nothing broker-specific is read off it here
        # beyond the user_id, because the bridge secret lives in user_store,
        # not in a config object passed around in memory.
        self.user_id = str(getattr(user_cfg, "USER_ID", "") or "")
        if not self.user_id:
            raise ValueError("MT5Broker requires a user_id")

    def _state(self) -> dict:
        with _lock:
            return _state_for(self.user_id)

    def _fresh(self):
        st = self._state()
        if time.time() - st["last_sync"] > STALE_AFTER:
            raise RuntimeError(
                "MT5 bridge offline — is the ApexBridge EA running in "
                "MetaTrader? (no sync in the last 90s)")

    def current_symbol(self):
        return self._state()["symbol"]

    def position_reported(self):
        return self._state()["position"]

    def is_connected(self):
        return is_connected(self.user_id)

    def get_bid_ask(self, instrument=None):
        self._fresh()
        st = self._state()
        return st["bid"], st["ask"]

    def get_price(self, instrument=None):
        bid, ask = self.get_bid_ask(instrument)
        return round((bid + ask) / 2, 6)

    def get_candles(self, instrument=None, interval=None, limit=None):
        self._fresh()
        candles = list(self._state()["candles"])
        if not candles:
            raise RuntimeError("MT5 bridge: no candle data received from the EA yet")
        return candles[-(limit or cfg.CANDLES):]

    def get_balance(self):
        if cfg.PAPER_TRADING:
            return cfg.PAPER_BALANCE
        self._fresh()
        return self._state()["balance"]

    def close_position(self, instrument=None):
        return self.place_order("CLOSE", 0, instrument)

    def place_order(self, side, units, instrument=None, sl=None, tp=None):
        if cfg.PAPER_TRADING:
            print(f"[PAPER][MT5] {side} {units} {instrument} (not sent to EA)")
            return {"orderId": "PAPER_" + str(int(time.time() * 1000)), "status": "FILLED"}
        with _lock:
            # NOT self._state() — that takes _lock itself, and this block
            # already holds it. threading.Lock is not reentrant, so that
            # would deadlock the very first live order every time.
            st = _state_for(self.user_id)
            cmd_id = st["next_id"]
            st["next_id"] += 1
            if side == "CLOSE":
                line = f"{cmd_id}|CLOSE"
            else:
                lots = max(0.01, round(units / UNITS_PER_LOT, 2))
                line = (f"{cmd_id}|OPEN|{side}|{lots:.2f}|"
                        f"{(sl or 0):.5f}|{(tp or 0):.5f}")
            st["commands"].append({"id": cmd_id, "line": line})
        print(f"[MT5:{self.user_id}] queued -> {line}")
        return {"orderId": cmd_id, "status": "QUEUED"}
