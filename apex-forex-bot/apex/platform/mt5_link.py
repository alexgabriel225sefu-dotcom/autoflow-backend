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
from apex.platform import mt5_transition

PROVIDER = "mt5"
STALE_AFTER = 90  # mirrors apex.brokers.mt5_bridge.STALE_AFTER


class ConnectRefused(Exception):
    """Raised by connect() with a (code, message) pair, the same shape
    ActivationRefused already gives api.py to turn into a 4xx."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class ActivationRefused(Exception):
    """Raised by activate() with a (code, message) pair, the same shape
    api.py already turns into a 4xx with a branchable code elsewhere."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _automation_blocks_mt5_change(user_id):
    """True only when swapping broker would disrupt a run that can still
    do something through the account it currently trades.

    Two ways the raw stored "RUNNING" flag used to lie, both fixed here:

    1. A stored RUNNING whose loop died (a container restart, a crash) —
       see `automation.is_actually_running`, which this defers to for that
       half.
    2. A loop that is genuinely still ticking, but through a cTrader
       connection that is itself disconnected. Every tick already fails to
       reach a broker — there is no live cTrader account left to protect
       by refusing the switch. Only cTrader-broker loops get this extra
       check: once `broker_kind` is already "mt5", whether the EA's own
       link is up or down is activate()'s and connect()'s own business,
       not this one's — a dead EA sync is not a reason to let a second
       secret or activation through while a genuine MT5 run is in flight.

    Before this, a client whose cTrader connection had failed or been
    disconnected — exactly when they most need to switch to MT5 — was told
    forever to "stop automation first", with no automation left to stop.
    """
    from apex.platform import automation as _auto
    if not _auto.is_actually_running(user_id):
        return False
    if broker_kind(user_id) != "ctrader":
        return True
    from apex.platform import ctrader_link as _ctrader_link
    try:
        connected = bool(_ctrader_link.public_status(user_id).get("connected"))
    except Exception:                                        # noqa: BLE001
        # Cannot confirm either way — the conservative answer is the one
        # that still protects a run that may well be live, not the one
        # that lets the switch through.
        return True
    return connected


@mt5_transition.serialized(ConnectRefused)
def connect(user_id: str) -> dict:
    """Issue a fresh bridge secret. Linking is NOT the same as making MT5
    the account's active broker — see activate() for why those are kept
    apart, and why connect() no longer flips broker_kind itself.

    Returns the secret ONCE, the same way an API key is shown once — the
    client pastes it into the EA's Secret input and we do not keep a display
    copy; user_store holds it encrypted from here on.

    Rotation requires a confirmed stopped engine and a resolved command
    queue. A successful rotation requires reactivation on the new login.
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    if _automation_blocks_mt5_change(user_id):
        raise ConnectRefused(
            "AUTOMATION_RUNNING",
            "stop automation before generating a new MT5 bridge secret")
    _require_stopped(user_id, ConnectRefused)
    try:
        secret = mt5_bridge.generate_secret(user_id)
    except mt5_bridge.PendingCommands as exc:
        raise ConnectRefused("MT5_COMMANDS_PENDING", str(exc)) from exc
    return {"secret": secret, "provider": PROVIDER}


@mt5_transition.serialized(ActivationRefused)
def activate(user_id: str) -> dict:
    """Make MT5 this user's active broker. Two things must both hold, and
    neither is trusted from a cached flag — both are read fresh:

    1. No automation is RUNNING for this user. A running loop's broker must
       never be swapped out from under it — `user_loop._make_broker` reads
       `broker_kind` on every revive, so flipping it mid-run would hand a
       cTrader-configured rule a completely different account, candles and
       position state without the user ever stopping anything. Found as a
       real bypass path during review: automation stays RUNNING, a
       supervisor restart revives it, and `_make_broker` would have built an
       MT5Broker for a rule that was validated against cTrader.
    2. The EA has reported a verified DEMO account. Live trading is closed
       on this deployment (§8 of the Codex/Claude protocol) — a live or
       contest MT5 account used to pass this check and flip `broker_kind`
       to "mt5" anyway, because later order gates refuse live orders. That
       is a product-invariant violation, not just belt-and-suspenders: the
       UI's own REAL-mode lockout (web/src/app/(app)/connect/mt5/page.tsx)
       is client-side only, and a direct authenticated POST bypassed it.
       Found in Codex's review of commit a38a1e3. `live` and `contest` get
       their own named refusal rather than falling into MODE_UNVERIFIED,
       since the EA DID report a real mode — it is just not one this
       deployment activates.
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    rec = user_store.load(user_id)
    if not rec.get("mt5_bridge_secret"):
        raise ActivationRefused(
            "NOT_LINKED", "connect MT5 before activating it")
    if _automation_blocks_mt5_change(user_id):
        raise ActivationRefused(
            "AUTOMATION_RUNNING",
            "stop automation before switching which broker it trades "
            "through")
    mode = mt5_bridge.account_mode(user_id)
    if mode not in ("demo", "live", "contest"):
        raise ActivationRefused(
            "MODE_UNVERIFIED",
            "the EA has not reported a verified account mode yet — make "
            "sure it is running and has synced at least once since "
            "installing ApexBridge v2.16 with LOGIN support")
    if mode != "demo":
        raise ActivationRefused(
            "LIVE_CLOSED",
            "live trading is closed on this deployment — only a verified "
            "DEMO MT5 account can be activated right now")
    login = mt5_bridge.demo_login(user_id)
    server = mt5_bridge.demo_server(user_id)
    if not login or not server:
        raise ActivationRefused(
            "MODE_UNVERIFIED",
            "a fresh DEMO login and broker server are required — update to "
            "ApexBridge v2.16 with SERVER support and resync")
    # Captured BEFORE the write, so re-activating the SAME already-active
    # MT5 account (no broker or account change at all) is told apart from a
    # genuine switch — see _reset_drawdown_peak_balance's own docstring:
    # the peak must restart only on a real switch, not on every successful
    # call to this function. Resetting it on a no-op re-activation would
    # erase a real, still-relevant drawdown on the SAME account.
    was_ctrader = rec.get("broker_kind") != "mt5"
    is_switch = (was_ctrader
                or rec.get("mt5_active_login") != login
                or rec.get("mt5_active_server") != server)
    user_store.update(user_id, {
        "broker_kind": "mt5", "mt5_active_login": login,
        # Persisted alongside the login, not just the login alone: a login
        # number is only unique PER BROKER SERVER, so a command bound to
        # login only can land on a DIFFERENT demo account that happens to
        # share the same login number on another server (or the same
        # install after a server migration). Found in Codex's round-4
        # review. See mt5_bridge.demo_server and IsCommandAccount in the EA,
        # which both now check this alongside the login.
        "mt5_active_server": server,
    }, strict=True)
    if was_ctrader:
        # Otherwise `ctrader/status`'s `selected` keeps reporting whatever
        # cTrader account was selected before this switch, forever — this
        # function never wrote to that record, so nothing else ever clears
        # it. A reader that trusts `selected` without separately checking
        # `broker_kind` (there is at least one: the rule page's candle
        # fetch) would then act on an account that is no longer current.
        from apex.platform import ctrader_link as _ctrader_link
        _ctrader_link.clear_selected_account(user_id)
    if is_switch:
        def _mt5_balance():
            import types
            return mt5_bridge.MT5Broker(
                types.SimpleNamespace(USER_ID=str(user_id))).get_balance()
        _reset_drawdown_peak_balance(user_id, _mt5_balance)
    return {"activated": True, "mode": mode}


def _reset_drawdown_peak_balance(user_id, balance_fn):
    """Drop the drawdown peak to the NEW active broker's current balance
    whenever `broker_kind` actually changes.

    `strategies.should_stop()`'s peak only ratchets upward and is keyed per
    user_id, not per broker/account — so switching broker left a peak from
    the OLD account (e.g. an MT5 demo with a ~1.3M balance) in place while
    the new account's balance (e.g. a ~$4,270 cTrader demo) was compared
    against it, producing a bogus, enormous negative "drawdown" that halted
    new entries with capital protection stop even though the new account
    had never lost anything. A broker switch is a different account, not a
    loss on the same one, so the peak must restart from the new balance —
    exactly `reset_peak`'s own "clean slate" contract.

    Best-effort, and consistently so: the broker/account switch itself (the
    user_store write the caller already made) is never rolled back if this
    fails — but neither a failed balance read NOR a failed reset_peak call
    is allowed to raise out of here and leave the OLD peak silently in
    place over the NEW account. Both are caught and logged the same way,
    so a failure here is always visible, never a silent stale peak."""
    from apex import strategies
    try:
        balance = balance_fn()
        strategies.reset_peak(balance, user_id=user_id)
    except Exception as e:                                   # noqa: BLE001
        print(f"[BrokerSwitch:{user_id}] could not reset the drawdown peak "
              f"after a broker switch — the old peak may still be in "
              f"place: {e}")


class DisconnectRefused(Exception):
    """Raised by disconnect() with a (code, message) pair, the same shape
    ActivationRefused already gives api.py to turn into a 4xx."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


@mt5_transition.serialized(DisconnectRefused)
def disconnect(user_id: str) -> None:
    """Revoke the bridge and fall back to cTrader as this user's broker.

    Falling back rather than leaving `broker_kind` as "mt5" with no secret
    matters: the alternative is `_make_broker` building an MT5Broker that can
    never sync, which looks like an outage rather than the disconnect it is.

    Refuses while automation is RUNNING, for the same reason activate() does:
    a running loop's broker must never be swapped out from under it. Before
    this check, disconnect() flipped `broker_kind` back to "ctrader"
    unconditionally — the in-memory loop kept trading through its already-
    built MT5Broker regardless, but a supervisor restart would revive the
    SAME automation record with a freshly-built cTrader adapter instead,
    handing a rule that was validated against MT5 a completely different
    account, candles and position state without the user ever stopping
    anything. `activate()` already refused the mirror-image case; this closes
    the one direction it left open. Found in Codex's review of this PR.
    """
    from apex.brokers import mt5_bridge
    user_id = str(user_id)
    if _automation_blocks_mt5_change(user_id):
        raise DisconnectRefused(
            "AUTOMATION_RUNNING",
            "stop automation before disconnecting the broker it is trading "
            "through")
    _require_stopped(user_id, DisconnectRefused)
    was_mt5 = broker_kind(user_id) == "mt5"
    try:
        mt5_bridge.revoke(user_id)
    except mt5_bridge.PendingCommands as exc:
        raise DisconnectRefused("MT5_COMMANDS_PENDING", str(exc)) from exc
    if was_mt5:
        # revoke() above clears mt5_active_login but, same as activate()
        # leaving cTrader's stale selection in place until this function
        # existed, left mt5_active_server behind — a login number is only
        # unique per server (see activate()'s own comment on the same
        # field), so a stale server paired with whatever login the NEXT
        # MT5 activation picks could describe an account that was never
        # actually active. Cleared here, in this module, rather than in
        # revoke() itself, the same way clear_selected_account() is called
        # from activate() rather than folded into mt5_bridge. Best-effort,
        # like the peak reset right below: revoke() above already
        # committed the actual disconnect, so a store hiccup on this purely
        # cosmetic field must not make disconnect() look like it failed.
        try:
            user_store.update(user_id, {"mt5_active_server": ""})
        except Exception as e:                               # noqa: BLE001
            print(f"[BrokerSwitch:{user_id}] could not clear the stale MT5 "
                  f"server after switching back to cTrader: {e}")
        # Mirrors activate()'s own peak reset for the reverse direction: MT5
        # -> cTrader is just as much a different account as cTrader -> MT5.
        def _ctrader_balance():
            from apex.platform import broker_read as _read
            out = _read.account(user_id)
            if not isinstance(out, dict) or out.get("status") != "ok":
                raise RuntimeError((out or {}).get("reason") or
                                   "cTrader account unavailable")
            return out.get("balance")
        _reset_drawdown_peak_balance(user_id, _ctrader_balance)


def _require_stopped(user_id, refusal):
    from apex import ownership

    # `_automation_blocks_mt5_change` already covers the loop's own
    # alive/dead state (and, for a cTrader-broker loop, whether cTrader
    # itself is still connected) — this adds only the one thing it does
    # not: a lease another container still holds, which is a fact about
    # ownership, not about whether a run is doing anything useful.
    if (_automation_blocks_mt5_change(user_id)
            or ownership.lease_state(user_id) != ownership.LEASE_FREE):
        raise refusal("AUTOMATION_RUNNING", "wait for automation to stop before changing MT5")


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
                "connected": False, "lastSyncAgoSec": None, "mode": None,
                "isCurrentBroker": broker_kind(user_id) == "mt5",
                "canActivate": False, "eaTimeframeMinutes": None,
                "login": None, "server": None}
    st = mt5_bridge._by_user.get(user_id)
    last_sync = st["last_sync"] if st else 0.0
    now = time.time()
    ago = (now - last_sync) if last_sync else None
    queue, _ = mt5_bridge._load_durable_queue(user_id, rec.get("mt5_generation"))
    needs_review = any(
        mt5_bridge._ever_delivered(cmd)
        and (cmd.get("refused") == "UNCERTAIN"
             or (mt5_bridge._cmd_expires_at(cmd["line"]) or 0) < int(now))
        and not mt5_bridge._outcome_for(user_id, cmd["id"])
        for cmd in queue or ()
    )
    mode = mt5_bridge.account_mode(user_id)
    automation_running = _automation_blocks_mt5_change(user_id)
    is_current = broker_kind(user_id) == "mt5"
    # The ACTIVE binding's own login/server once MT5 is the active broker
    # (committed at activate() time, and what every page that shows "which
    # account is this" must display) — otherwise the EA's current live
    # sync, which is what Connect MT5's own pre-activation preview needs.
    login = rec.get("mt5_active_login") if is_current else mt5_bridge.demo_login(user_id)
    server = rec.get("mt5_active_server") if is_current else mt5_bridge.demo_server(user_id)
    return {
        "status": "ok", "provider": PROVIDER, "linked": True,
        "connected": bool(ago is not None and ago <= STALE_AFTER),
        "lastSyncAgoSec": ago,
        "lastSyncAt": last_sync or None,
        "eaVersion": st.get("ea_version") if st else None,
        "expectedEaVersion": mt5_bridge.EA_VERSION,
        # Why new trades are paused, or None. Only meaningful once synced.
        "openBlockReason": mt5_bridge._open_block_reason(st) if st and last_sync else None,
        "needsReconciliation": needs_review,
        "accountMismatch": bool(is_current and st and last_sync and (
            st.get("mode") != "demo" or (login, server) != (st.get("login"), st.get("server")))),
        "mode": mode,
        "isCurrentBroker": is_current,
        "login": login, "server": server,
        # Mirrors activate()'s own checks exactly, so a screen can grey the
        # button out with the right reason instead of letting the user
        # click it and discover why it failed. Only "demo" is activatable —
        # live/contest are refused server-side now, not just in the UI.
        "canActivate": (bool(mt5_bridge.demo_login(user_id)) and not automation_running),
        # The EA chart's own timeframe (M5 default, set by the EA's own
        # TIMEFRAME input), not the strategy's chosen one. A mismatch here
        # (e.g. a 15m strategy against an EA still attached to its M5
        # default) is not a cosmetic detail — MT5Broker.get_candles refuses
        # outright on it (see its own comment), so showing it early, next
        # to the account, is a warning instead of a failed Start.
        "eaTimeframeMinutes": mt5_bridge.timeframe_minutes(user_id),
    }
