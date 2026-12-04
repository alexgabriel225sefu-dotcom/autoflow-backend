"""MT5 connection lifecycle for one platform user — the MT5 analogue of
ctrader_link.py, deliberately much smaller.

WHY THIS IS SIMPLER THAN ctrader_link.py

cTrader linking is an OAuth dance: a signed nonce, a callback, a token
exchange, a refresh cycle. MT5 has none of that — there is no broker server
to authenticate against from here at all, because the bridge secret this
module hands out never reaches a broker. It only authorises the client's own
EA to relay through our server. So linking MT5 is just: issue a secret, store
which broker an account uses, and report whether the EA has synced lately.
See apex/brokers/mt5_bridge.py for what the secret actually does, and
docs/MT5_CLOUD_CONNECTOR_SPIKE.md for why a client-run EA is the only way to
get MT5 order placement without a vendor holding a trading-capable password.

BROKER_KIND IS OFF BY DEFAULT, FOR EVERY EXISTING USER

`user_loop._make_broker` reads `user.get("broker_kind")`, defaulting to
"ctrader" exactly as it always has. A user becomes "mt5" ONLY by calling
`connect()` here, which is the one function that sets it. Every account that
has never touched MT5 is bit-for-bit the same cTrader-only path it was before
this module existed.
"""
import time

from apex import user_store

PROVIDER = "mt5"
STALE_AFTER = 90  # mirrors apex.brokers.mt5_bridge.STALE_AFTER


def connect(user_id: str) -> dict:
    """Issue a fresh bridge secret and make MT5 this user's broker.

    Returns the secret ONCE, the same way an API key is shown once — the
    client pastes it into the EA's Secret input and we do not keep a display
    copy; user_store holds it encrypted from here on.
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    secret = mt5_bridge.generate_secret(user_id)
    user_store.update(user_id, {"broker_kind": "mt5"})
    return {"secret": secret, "provider": PROVIDER}


def disconnect(user_id: str) -> None:
    """Revoke the bridge and fall back to cTrader as this user's broker.

    Falling back rather than leaving `broker_kind` as "mt5" with no secret
    matters: the alternative is `_make_broker` building an MT5Broker that can
    never sync, which looks like an outage rather than the disconnect it is.
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    mt5_bridge.revoke(user_id)
    user_store.update(user_id, {"broker_kind": "ctrader"})


def broker_kind(user_id: str) -> str:
    kind = (user_store.load(str(user_id)).get("broker_kind") or "ctrader").strip().lower()
    return kind if kind in ("ctrader", "mt5") else "ctrader"


def public_status(user_id: str) -> dict:
    """What the web UI may show about this user's MT5 link.

    Never the secret — only whether one has been issued, whether the EA has
    synced recently, and when it last did, which is enough to tell "linked
    but your VPS/EA is down" from "never linked" from "working right now".
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    rec = user_store.load(user_id)
    linked = bool(rec.get("mt5_bridge_secret"))
    if not linked:
        return {"status": "ok", "provider": PROVIDER, "linked": False,
                "connected": False, "lastSyncAgoSec": None,
                "isCurrentBroker": broker_kind(user_id) == "mt5"}
    st = mt5_bridge._by_user.get(user_id)
    last_sync = st["last_sync"] if st else 0.0
    ago = (time.time() - last_sync) if last_sync else None
    return {
        "status": "ok", "provider": PROVIDER, "linked": True,
        "connected": bool(ago is not None and ago <= STALE_AFTER),
        "lastSyncAgoSec": ago,
        "isCurrentBroker": broker_kind(user_id) == "mt5",
    }
