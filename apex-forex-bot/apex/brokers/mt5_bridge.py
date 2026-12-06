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

WIRE FORMAT (v2.12, 2026-12 — see mt5/ApexBridge.mq5's own version note):

    SECRET=...                          this user's bridge token
    SYMBOL=EURUSD
    BID=1.08500 / ASK=1.08512
    BALANCE=10000.00 / EQUITY=10005.20
    MODE=DEMO|REAL|CONTEST               AccountInfoInteger(ACCOUNT_TRADE_MODE)
    SPEC=contractSize|volMin|volStep|volMax|digits   SymbolInfo* for _Symbol
    TIMEFRAME=5                          minutes per candle the EA samples
    LEVERAGE=100                         AccountInfoInteger(ACCOUNT_LEVERAGE)
    POSITION=ticket|BUY|0.12|1.08400|sl|tp     or POSITION=NONE
    DEAL=posId|EURUSD|BUY|0.12|entry|exit|net|openTs|closeTs|swap|comm
                                         (repeated, one per recently closed
                                          trade — see BuildDealHistory in the
                                          EA; entry/openTs are "" when the
                                          opening deal fell outside the EA's
                                          history window)
    ACK=42|FILLED|1.08501               (repeated, optional)
    CANDLE=1718000000|o|h|l|c|v         (repeated, oldest->newest)

A v1 EA (no ticket/sl/tp, no DEAL= lines) still parses: POSITION with only
3 fields after the leading one is read as ticket=None, sl=tp=0, and the
absence of any DEAL= line simply means no closed-trade history is reported
— `get_deal_history` then answers {"ok": True, "deals": {}}, not a failure.
A pre-2.10 EA (no MODE=/SPEC=/TIMEFRAME=) leaves those fields at None —
`account_mode()` answers None rather than guessing demo or live, and every
lots<->units conversion falls back to the legacy UNITS_PER_LOT constant,
which is correct for standard FX and WRONG for metals/indices on an
un-upgraded install. `mt5_link.activate()` refuses to make MT5 the active
broker at all until a real MODE has been reported — see that module. A
pre-2.12 EA (no LEVERAGE=) leaves `leverage_for()` answering None, same
"unknown, refuse to size" handling as every other missing broker read.

Response:
    OK
    CMD=42|OPEN|BUY|0.12|1.08350|1.08800|EURUSD|1718003600
                 id|action|side|lots|sl|tp|rawSymbol|expiresAtUnix
    CMD=43|CLOSE|987654321|1718003600
                 id|action|ticket(or empty)|expiresAtUnix

Both shapes carry an expiry (see COMMAND_TTL_S) and, for OPEN, the EA's own
raw symbol at the moment the command was built — see place_order()'s own
comment for why a command sitting queued across several sync cycles must
carry what it was bound to rather than let the EA infer "whatever is
current" at execution time. A pre-2.12 EA ignores the extra fields it does
not parse (additive, same as every prior wire-format change here) and gets
none of the new validation; see HandleCommand's version note in the EA for
what a 2.12+ EA actually checks.
"""
import hashlib
import json
import secrets
import threading
import time

from apex import config as cfg
from apex import user_store
from apex.platform import store as _store

PROVIDER = "mt5_bridge"
# The single source of truth for the EA's sync path — platform_server.py
# imports this rather than declaring its own copy, so the two can never
# silently drift apart.
SYNC_PATH = "/api/mt/sync"
STALE_AFTER = 90          # seconds without a sync -> bridge considered offline

# The two refusals a sync can get over its INSTALL= field — see handle_sync.
# Plain text, same "ERR=<code>|<message>" shape the EA's own Journal lines
# already parse out of the bad-secret and rate-limit refusals.
ERR_INSTALL_REQUIRED = (
    "ERR=upgrade_required|update ApexBridge to 2.14 or later to sync")
ERR_INSTALL_MISMATCH = (
    "ERR=install_mismatch|this secret is bound to another installation — "
    "regenerate it from the dashboard to move it here")
UNITS_PER_LOT = 100_000
# How long a queued command remains valid once built. A command sits in the
# durable queue until the EA's next sync picks it up — normally SyncSeconds
# (10s by default) later, but a missed sync, a slow network or an EA that
# was briefly stopped can stretch that gap well past the moment the command
# was meant for. Long enough to tolerate several missed sync cycles without
# ever refusing a command that would have landed fine; short enough that a
# command cannot sit valid for minutes against a chart/position that has
# since moved on. Embedded in the command line itself (not just checked
# here) so the EA — which may receive the SAME command on several syncs
# before its ack gets through — refuses to execute a copy that outlived its
# window, even one this server already considered live when it was sent.
COMMAND_TTL_S = 90

_lock = threading.Lock()
# In-process per-user cache. Market data, the position and deal history are
# genuinely ephemeral — if the process restarts, the EA's next sync (at most
# SyncSeconds later) repopulates them within one tick, same as before.
# Pending COMMANDS are different: those are orders the engine already
# decided to place, and losing one on a restart, or splitting a user's
# syncs and orders across two instances that each keep their own copy,
# means an order is silently never sent — found as a real P1 during review.
# See _load_durable_queue/_cas_queue: the command queue is mirrored
# to the shared store (when one is configured) on every read and write, so
# every instance converges on the same queue instead of each guessing from
# its own memory. Nothing here is a credential, so nothing here needs
# user_store's encryption.
_by_user: dict[str, dict] = {}


def _fresh_user_state() -> dict:
    return {
        "symbol": None,
        # The EA's own raw MT5 symbol name (e.g. "EURUSD" or "EURUSD.a"),
        # as opposed to "symbol" above (the bot-normalized "EUR_USD" form).
        # Needed verbatim, not normalized, because it is embedded in queued
        # OPEN commands so the EA can compare it against its OWN `_Symbol`
        # at execution time with a plain string check — see place_order's
        # command-binding comment.
        "raw_symbol": None,
        "bid": 0.0, "ask": 0.0,
        "balance": 0.0, "equity": 0.0,
        # "demo" / "live" / "contest", or None until a 2.10+ EA reports one.
        # Never guessed — see account_mode().
        "mode": None,
        # Real per-symbol broker metadata from a 2.10+ EA's SPEC= line, or
        # None until it reports one. _contract_size() falls back to the
        # legacy constant when these are missing.
        "contract_size": None, "vol_min": None, "vol_step": None,
        "vol_max": None, "digits": None,
        # Minutes per candle the EA is actually sampling, or None until a
        # 2.10+ EA reports TIMEFRAME=. Used to refuse a timeframe mismatch
        # instead of silently serving the wrong bars as a match.
        "timeframe_min": None,
        # AccountInfoInteger(ACCOUNT_LEVERAGE) from a 2.12+ EA, or None until
        # it reports one. Account-wide, not per-symbol — MT5 retail accounts
        # cap buying power uniformly across symbols, unlike cTrader's
        # per-instrument margin rate, so this is the real number the broker
        # actually enforces rather than an approximation of it. Lets
        # leverage_for() answer honestly instead of MT5Broker lacking the
        # method entirely, which left every MT5 automation tick unable to
        # size a position with no explicit risk override.
        "leverage": None,
        "position": None,
        "candles": [],
        # Reconciled with the durable queue (see _load_durable_queue) on
        # every sync and every place_order — this starting value only
        # matters when no shared store is configured at all.
        # The EA's own most recent closed-trade report, replaced whole on
        # every successful sync — not accumulated. See BuildDealHistory's
        # docstring in the EA: it resends its full history window each
        # time, so there is nothing here to merge or deduplicate.
        "deals": [],
        "last_sync": 0.0,
        "commands": [],      # [{"id", "line"}]
        "acks": {},          # id -> (status, price)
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


def _cmdq_key(user_id: str) -> str:
    return f"mt5cmdq:{user_id}"


def _ensure_queue_record(user_id: str) -> None:
    """Create an empty durable queue record if none exists yet.
    generate_secret()/revoke() both call this so a read never sees
    "missing" (no record ever written) just because nobody has written to
    it, and so a fresh secret or a disconnect starts from a clean queue —
    any command still pending under a previous secret belonged to a
    connection this replaces, not to the one about to be used."""
    _store.write_raw(_cmdq_key(user_id), "[]")


def _load_durable_queue(user_id: str):
    """(queue, raw) from the shared store. queue is None when there is no
    record at all — nothing ever written via _ensure_queue_record (should
    not happen for a connected user) or the store could not answer even
    once. raw is the exact string read, needed to compare-and-set it back
    unchanged by anyone else in between.

    store.read_raw is the STRICT read (user_store.get_blob_strict): a
    configured backend that cannot be reached right now raises
    StoreUnavailable rather than returning None, so that a caller which
    actually needs to tell "empty" from "could not ask" can. Here, both
    outcomes mean the same thing — no queue to reconcile against this
    round — so the exception is caught and folded into the same (None,
    None) a missing record already produces. Without this, a transient
    read failure used to propagate straight out of handle_sync() and fail
    the EA's entire heartbeat sync over a queue blip that should, at
    worst, leave the queue reconciliation best-effort for one tick."""
    try:
        raw = _store.read_raw(_cmdq_key(user_id))
    except user_store.StoreUnavailable:
        return None, None
    if raw is None:
        return None, None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        data = []
    return (data if isinstance(data, list) else []), raw


def _cas_queue(user_id: str, mutate):
    """Atomically apply `mutate(list) -> list` to the durable queue and
    report whether it is actually confirmed saved.

    A plain GET-then-SET around one JSON blob is not safe across
    instances: a sync on instance A and a place_order() on instance B can
    both read the same queue and each overwrite it with their own version,
    silently dropping whichever write landed second — found during review,
    with a harness that ran two copies of this module against one fake
    store and got two accepted orders but only one survived. This instead
    uses `apex.platform.store.replace_if_unchanged`, a real compare-and-set
    (a Lua script against a real Redis/Upstash backend, not two round
    trips with a window between them): a conflicting write is retried
    against the now-current value instead of clobbering it.

    Returns (new_list, ok). ok is False when there is no durable record at
    all (should not happen for a connected user — generate_secret() always
    creates one via _ensure_queue_record, in dev-local too, through the
    same local-file fallback store.read_raw/write_raw already use for
    every other call) or the store could not confirm the write after a
    few attempts. Callers MUST NOT treat ok=False as "saved": a backend
    that cannot confirm a write is exactly the case that must not be
    reported as queued, which is the other half of the same review
    finding — place_order() used to say QUEUED even when the save
    underneath it had silently failed. This also closes a second gap a
    later review pass found: place_order() used to decide whether to
    persist at all from a SEPARATE signal (user_store._USE_REDIS) than
    the one handle_sync()'s reconciliation reads from (whether a record
    exists) — in dev-local that meant place_order() appended in memory
    only while a real (empty) file record already existed from
    _ensure_queue_record, so the very next sync reloaded that stale empty
    file over memory and the order vanished despite having "worked" by
    every local test's reckoning. There is now exactly one source of
    truth: does a durable record exist, read fresh, every time.
    """
    attempt_list = []
    for _ in range(5):
        current, raw = _load_durable_queue(user_id)
        if raw is None:
            return (current or []), False
        new_list = mutate(list(current))
        attempt_list = new_list
        result = _store.replace_if_unchanged(
            _cmdq_key(user_id), raw, json.dumps(new_list))
        if result == "written":
            return new_list, True
        if result == "missing":
            return new_list, False
        # "conflict" (someone else wrote in between) or "unavailable" (the
        # backend could not be reached this attempt) — both are worth a
        # retry against whatever is current now before giving up.
    return attempt_list, False


def _new_command_id() -> int:
    """A command id unique enough across processes without a shared atomic
    counter: user_store.incr() is TTL/rate-limit shaped (it resets), not a
    permanent sequence, so it is the wrong primitive here. Millisecond
    epoch, times 1000, plus a random 0-999 suffix: two instances would need
    the exact same millisecond AND the same suffix to collide."""
    return int(time.time() * 1000) * 1000 + secrets.randbelow(1000)


def _cmd_expires_at(line: str):
    """The expiry Unix timestamp embedded as the LAST field of a command
    line built by place_order() below (both the OPEN and CLOSE shapes end
    with `|{expires_at}`), or None for a line with no parseable one — an
    old-shaped line should never exist in a fresh queue, but a line this
    cannot parse is treated as never-expiring rather than as a reason to
    fail the sync."""
    try:
        return int(line.rsplit("|", 1)[-1])
    except (ValueError, IndexError):
        return None


def _to_bot_symbol(mt_symbol: str) -> str:
    s = (mt_symbol or "").upper().split(".")[0]   # brokers suffix symbols: EURUSD.a
    return f"{s[:3]}_{s[3:6]}" if len(s) >= 6 else s


def _normalize_symbol(sym) -> str:
    # Comparison-only form: both "EURUSD" (the EA's own, or a caller that
    # passed the raw MT symbol) and "EUR_USD" (the bot's normal form) must
    # compare equal, so the underscore is stripped on both sides here —
    # this is never used as a value, only to detect a genuine mismatch.
    return str(sym or "").strip().upper().replace("/", "").replace("-", "").replace("_", "")


_TF_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}


def _interval_minutes(interval):
    return _TF_MINUTES.get(str(interval or "").strip().lower())


_MODE_MAP = {"DEMO": "demo", "REAL": "live", "LIVE": "live", "CONTEST": "contest"}


def account_mode(user_id: str):
    """'demo' / 'live' / 'contest', or None if no 2.10+ EA sync has reported
    one yet. Never guessed: mt5_link.activate() refuses to make MT5 the
    active broker while this is None."""
    st = _by_user.get(str(user_id))
    return st["mode"] if st else None


def _merge_mt5_close_row(prev: dict, new: dict) -> dict:
    """Add one more partial close of the SAME position to its row.

    Same convention as apex.brokers.ctrader._merge_close_rows: money and
    volume are summed, the exit price becomes the volume-weighted average,
    the close time is the latest part's. Without this, a position closed in
    two tranches (two DEAL= lines sharing one DEAL_POSITION_ID) had its
    second row silently overwrite the first — the history and totals kept
    only the LAST tranche's profit/swap/commission/units, not the sum of
    both. Found during review: two closes of 10 and 20 profit reported 20.
    """
    out = dict(prev)
    for k in ("netPnl", "grossPnl", "swap", "commissionUsd"):
        out[k] = round((prev.get(k) or 0.0) + (new.get(k) or 0.0), 2)
    u0, u1 = prev.get("units") or 0.0, new.get("units") or 0.0
    out["units"] = round(u0 + u1, 8)
    p0, p1 = prev.get("exitPrice"), new.get("exitPrice")
    if p0 is not None and p1 is not None and (u0 + u1) > 0:
        out["exitPrice"] = (p0 * u0 + p1 * u1) / (u0 + u1)
    elif p1 is not None:
        out["exitPrice"] = p1
    out["closedAt"] = max(prev.get("closedAt") or 0, new.get("closedAt") or 0)
    # entryPrice/openedAt: whichever tranche's own search actually found the
    # opening deal (it can miss when the open fell outside the EA's history
    # window) — kept rather than overwritten by a tranche that found none.
    if out.get("entryPrice") is None and new.get("entryPrice") is not None:
        out["entryPrice"] = new["entryPrice"]
        out["openedAt"] = new.get("openedAt")
    if out.get("openedAt") and out.get("closedAt"):
        out["durationS"] = out["closedAt"] - out["openedAt"]
    return out


def _contract_size(st: dict) -> float:
    """Real units-per-lot for the EA's attached symbol — ounces for metals,
    100,000 for standard FX, whatever the broker's own
    SYMBOL_TRADE_CONTRACT_SIZE says. Falls back to the legacy UNITS_PER_LOT
    constant only when a pre-2.10 EA has never reported SPEC=, which is
    correct for standard FX and wrong for metals/indices — see this
    module's docstring."""
    cs = st.get("contract_size")
    return cs if cs else UNITS_PER_LOT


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
    # A fresh secret is UNBOUND: no install_id has claimed it yet. The next
    # sync to use this secret — whichever terminal that is — becomes the
    # one this secret is bound to, per handle_sync's own check below. This
    # is the only way a secret's binding changes: explicitly, by generating
    # a new one, never by a later sync simply overwriting an earlier claim.
    user_store.update(user_id, {"mt5_bridge_secret": token,
                                 "mt5_linked_at": time.time(),
                                 "mt5_install_id": ""})
    user_store.set_blob(_token_index_key(token), user_id)
    # A fresh secret starts with an empty queue — any command still pending
    # under the old secret belonged to a connection this user just replaced,
    # not to the one they are about to use.
    _ensure_queue_record(user_id)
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
    user_store.update(user_id, {"mt5_bridge_secret": "", "mt5_linked_at": None,
                                 "mt5_install_id": ""})
    _ensure_queue_record(user_id)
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
    deals = []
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
        elif key == "DEAL":
            p = val.split("|")
            if len(p) >= 11:
                deals.append(p)
        else:
            fields[key] = val

    token = fields.get("SECRET") or ""
    user_id = user_id_for_token(token)
    if not token or not user_id:
        return 403, "ERR=bad secret"

    # One secret pasted into two EA terminals used to let BOTH sync and
    # dispatch the same command — each terminal's own ApexBridgeDone_* dedup
    # store has no idea the other exists, so both could call
    # trade.Buy/Sell for the same OPEN. install_id binds a secret to the
    # FIRST terminal that syncs with it; every later sync from a different
    # installation is refused outright, loudly, rather than silently
    # racing. The only way to move a secret to a different terminal is to
    # regenerate it from the dashboard — mt5_link.connect()/generate_secret
    # above clear the binding, never a sync. Found in Codex's review of
    # commit a38a1e3/44d712a.
    install = fields.get("INSTALL") or ""
    if not install:
        return 400, ERR_INSTALL_REQUIRED

    with _lock:
        rec = user_store.load(user_id)
        bound_install = rec.get("mt5_install_id") or ""
        if not bound_install:
            user_store.update(user_id, {"mt5_install_id": install})
        elif bound_install != install:
            return 409, ERR_INSTALL_MISMATCH

        st = _state_for(user_id)
        # Reconcile with the durable queue before deciding what to tell the
        # EA: another instance may have taken a place_order() since this
        # process's last sync, and this process's own in-memory copy would
        # otherwise never learn about it, silently dropping the order. A
        # plain read is enough here (not the CAS helper) — nothing is
        # written back until the acks below are known, and a read failing
        # to reach a configured backend falls back to whatever this
        # process already has, which is strictly no worse than before this
        # queue was durable at all.
        durable, _ = _load_durable_queue(user_id)
        if durable is not None:
            st["commands"] = durable
        st["symbol"] = _to_bot_symbol(fields.get("SYMBOL", ""))
        st["raw_symbol"] = fields.get("SYMBOL") or st.get("raw_symbol")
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
            # v2: ticket|side|lots|entry|sl|tp. v1 (old EA, never changed):
            # side|lots|entry — told apart by whether field 0 parses as a
            # side string. A ticket is always numeric, so this cannot
            # misread one format as the other.
            if p and p[0] not in ("BUY", "SELL") and len(p) >= 4:
                ticket = p[0] or None
                side, lots_s, entry_s = p[1], p[2], p[3]
                sl = float(p[4]) if len(p) > 4 and p[4] else 0.0
                tp = float(p[5]) if len(p) > 5 and p[5] else 0.0
            else:
                ticket = None
                side = p[0] if p else ""
                lots_s = p[1] if len(p) > 1 else "0"
                entry_s = p[2] if len(p) > 2 else "0"
                sl = tp = 0.0
            st["position"] = {
                "ticket": ticket, "side": side,
                "lots": float(lots_s or 0), "entry": float(entry_s or 0),
                "sl": sl or None, "tp": tp or None,
            }
        if candles:
            st["candles"] = candles
        # Replaced whole, unconditionally — including with an empty list,
        # which honestly means "the EA reported zero closed trades in its
        # window" (or is a v1 EA that never reports any). See
        # _fresh_user_state's comment: there is nothing to merge here, only
        # a most-recent snapshot to hold until the next sync overwrites it.
        rows = []
        for p in deals:
            try:
                rows.append({
                    "positionId": p[0], "symbol": p[1], "side": p[2],
                    "lots": float(p[3]), "entry": float(p[4]) if p[4] else None,
                    "exit": float(p[5]), "net": float(p[6]),
                    "openedAt": int(p[7]) if p[7] else None,
                    "closedAt": int(p[8]),
                    "swap": float(p[9]), "commission": float(p[10]),
                })
            except (ValueError, IndexError):
                continue
        st["deals"] = rows

        mode_raw = (fields.get("MODE") or "").upper()
        if mode_raw in _MODE_MAP:
            st["mode"] = _MODE_MAP[mode_raw]

        spec = fields.get("SPEC") or ""
        parts = spec.split("|")
        if len(parts) == 5:
            try:
                st["contract_size"] = float(parts[0]) or None
                st["vol_min"] = float(parts[1]) or None
                st["vol_step"] = float(parts[2]) or None
                st["vol_max"] = float(parts[3]) or None
                st["digits"] = int(parts[4])
            except (ValueError, TypeError):
                pass

        tf = fields.get("TIMEFRAME")
        if tf:
            try:
                st["timeframe_min"] = int(float(tf))
            except ValueError:
                pass

        lev = fields.get("LEVERAGE")
        if lev:
            try:
                got = float(lev)
                st["leverage"] = got if got > 0 else None
            except ValueError:
                pass

        st["last_sync"] = time.time()

        for a in acks:
            p = a.split("|")
            try:
                st["acks"][int(p[0])] = (p[1] if len(p) > 1 else "FILLED",
                                         float(p[2]) if len(p) > 2 else 0.0)
            except (ValueError, IndexError):
                pass
        acked = set(st["acks"])
        now_i = int(time.time())

        def _still_valid(c):
            if c["id"] in acked:
                return False
            # A command that outlived its TTL (see COMMAND_TTL_S) is dropped
            # here rather than ever being sent to the EA for this exact
            # reason: if it is never sent, it cannot be executed against
            # whatever the EA's chart/position has since become. The EA
            # enforces the same expiry independently, against the copy
            # embedded in the command line itself, for a command that was
            # already in flight to it before this check could drop it.
            exp = _cmd_expires_at(c["line"])
            return exp is None or now_i <= exp

        if durable is not None:
            # Atomic remove-acked-or-expired, against whatever the queue
            # currently holds — not the snapshot read above, which another
            # instance may have already moved on from. Best-effort: a sync
            # is the EA's heartbeat, not an order being placed, so a queue
            # write that cannot be confirmed here still answers the EA with
            # this process's own view rather than failing the whole sync
            # (which would drop market data over a queue hiccup). The
            # stricter rule — refuse to CONFIRM an order the durable write
            # could not prove — belongs to place_order(), not here.
            new_list, _ok = _cas_queue(
                user_id, lambda cur: [c for c in cur if _still_valid(c)])
            st["commands"] = new_list
        else:
            st["commands"][:] = [c for c in st["commands"] if _still_valid(c)]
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

    def _check_symbol(self, instrument):
        """Refuse a request for a different symbol than the one the EA is
        actually attached to, instead of silently answering for the wrong
        instrument. The bridge serves exactly one symbol at a time — there
        is nothing to route a mismatched request to."""
        if instrument is None:
            return
        have = self._state()["symbol"]
        if not have:
            return
        if _normalize_symbol(instrument) != _normalize_symbol(have):
            raise RuntimeError(
                f"MT5 bridge: requested {instrument!r} but the EA is "
                f"attached to {have!r} — this bridge serves exactly one "
                f"symbol at a time")

    def get_bid_ask(self, instrument=None):
        self._fresh()
        self._check_symbol(instrument)
        st = self._state()
        return st["bid"], st["ask"]

    def get_price(self, instrument=None):
        bid, ask = self.get_bid_ask(instrument)
        return round((bid + ask) / 2, 6)

    def get_candles(self, instrument=None, interval=None, limit=None, to_ts=None):
        self._fresh()
        self._check_symbol(instrument)
        if to_ts is not None:
            # The EA has no concept of "as of an earlier time" — it only
            # ever streams its current CandleCount-wide live window. Serving
            # that window as if it were the anchored read asked for would be
            # a silent wrong answer, not a best effort; refuse instead.
            raise RuntimeError(
                "MT5 bridge: historical/anchored candle reads are not "
                "supported — the EA only reports its live window")
        want_min = _interval_minutes(interval)
        have_min = self._state().get("timeframe_min")
        if want_min is not None and have_min is not None and want_min != have_min:
            raise RuntimeError(
                f"MT5 bridge: requested {interval} candles but the EA is "
                f"configured for a {have_min}-minute chart")
        candles = list(self._state()["candles"])
        if not candles:
            raise RuntimeError("MT5 bridge: no candle data received from the EA yet")
        return candles[-(limit or cfg.CANDLES):]

    def list_symbols(self):
        """The one symbol the EA's chart is attached to, or none yet known.

        The wire protocol has no symbol-list query — the EA reports market
        data for whatever chart it sits on and nothing else — so this is
        not "every tradable instrument", only the honest single-element (or
        empty) answer to what this account can actually show data for right
        now."""
        self._fresh()
        sym = self._state()["symbol"]
        return [sym] if sym else []

    def get_balance(self):
        if cfg.PAPER_TRADING:
            return cfg.PAPER_BALANCE
        self._fresh()
        return self._state()["balance"]

    def get_all_positions(self):
        """Every open position — at most one, because the EA (and the
        platform's own risk policy) never holds more than one at a time.
        Same row shape as CtraderBroker.get_all_positions, with the fields
        the EA actually reports and nothing invented for the rest: no swap,
        commission, margin or label, because mt5/ApexBridge.mq5's POSITION=
        line does not carry them."""
        if cfg.PAPER_TRADING:
            return []
        self._fresh()
        st = self._state()
        pos = st["position"]
        if not pos:
            return []
        symbol = st["symbol"]
        return [{
            "symbol": symbol, "side": pos["side"],
            "units": round(pos["lots"] * _contract_size(st), 2),
            "entryPrice": pos["entry"] or None,
            "stopLoss": pos.get("sl"), "takeProfit": pos.get("tp"),
            "positionId": pos.get("ticket"),
        }]

    def get_open_position(self, instrument=None):
        """The open position for `instrument`, or None when flat there.

        Required by the automation loop's own tick — it calls this for the
        focused symbol every cycle, and for every OTHER watchlist symbol
        while scanning multi-position mode, expecting a plain None back for
        the ones nothing is open on. Before this method existed, MT5Broker
        had no `get_open_position` at all and that call raised
        AttributeError on every single tick — the reason automation refused
        to start on an MT5 account outright (see automation._preflight).

        Unlike `_check_symbol` (used by the single-symbol market-data reads),
        this must NOT raise for a symbol other than the EA's own — the
        multi-position scan asking about a watchlist symbol this bridge
        genuinely has no position on is not a broker error, it is a correct
        'nothing here' answer, same as cTrader's own per-symbol filter
        returns None rather than raising for a symbol with no open
        position."""
        if cfg.PAPER_TRADING:
            return None
        self._fresh()
        st = self._state()
        pos = st["position"]
        if not pos:
            return None
        have = st["symbol"]
        if (instrument is not None and have
                and _normalize_symbol(instrument) != _normalize_symbol(have)):
            return None
        return {
            "instrument": have, "symbol": have, "side": pos["side"],
            "units": round(pos["lots"] * _contract_size(st), 2),
            "entryPrice": pos["entry"] or None,
            "stopLoss": pos.get("sl"), "takeProfit": pos.get("tp"),
            "sl": pos.get("sl"), "tp": pos.get("tp"),
            "openTime": None, "positionId": pos.get("ticket"),
        }

    def leverage_for(self, instrument=None):
        """This account's real leverage, as the EA reports it
        (AccountInfoInteger(ACCOUNT_LEVERAGE)), or None until a 2.12+ EA has
        synced at least once.

        Account-wide rather than per-symbol: unlike cTrader's variable
        per-instrument margin rate, a retail MT5 account's leverage caps
        buying power the same way across every symbol, so this is the real
        number the broker enforces, not an approximation standing in for a
        per-symbol one the wire protocol does not carry. `None` means
        exactly what it does everywhere else in this codebase — callers
        must not size an order on a guess; `leverage_for_symbol` in
        user_loop.py already refuses to size when this returns None, the
        same as it does for a cTrader read that fails."""
        if cfg.PAPER_TRADING:
            return None
        lev = self._state().get("leverage")
        return float(lev) if lev else None

    def get_pending_orders(self):
        """Always empty: the EA's wire protocol has no concept of a working
        (not-yet-filled) order — OPEN commands fill immediately at market or
        are rejected. Empty is the honest answer, not an unimplemented one."""
        if cfg.PAPER_TRADING:
            return []
        self._fresh()
        return []

    def get_deal_history(self, from_ts, to_ts, max_pages=None):
        """Closed trades the EA has reported, filtered to the requested
        window. Same return shape as CtraderBroker.get_deal_history:
        {"ok": bool, "deals": {positionId(str): {...}}}.

        `max_pages` is accepted and ignored — there is no pagination here,
        the EA sends its whole (bounded, HistoryDays-wide) window every
        sync. A deal outside [from_ts, to_ts] is filtered out rather than
        trusted, in case the EA's own window is wider than what was asked.
        """
        if cfg.PAPER_TRADING:
            return {"ok": True, "deals": {}}
        self._fresh()
        st = self._state()
        contract = _contract_size(st)
        out = {}
        for d in st["deals"]:
            closed_at = d.get("closedAt")
            if closed_at is None or not (from_ts <= closed_at <= to_ts):
                continue
            pos_id = str(d["positionId"])
            opened_at = d.get("openedAt")
            duration = (closed_at - opened_at) if opened_at else None
            gross = d["net"]
            net = gross + d.get("swap", 0.0) + d.get("commission", 0.0)
            row = {
                "symbol": d["symbol"], "side": d["side"],
                "units": round(d["lots"] * contract, 2),
                "entryPrice": d.get("entry"), "exitPrice": d["exit"],
                "netPnl": round(net, 2), "grossPnl": round(gross, 2),
                "closedAt": closed_at, "openedAt": opened_at,
                "durationS": duration, "positionId": pos_id,
                "strategyId": None, "swap": d.get("swap"),
                "commissionUsd": d.get("commission"),
            }
            # A position closed in several tranches reports one DEAL= line
            # per tranche, all sharing the same position id — merge them
            # instead of letting the later tranche overwrite the earlier
            # one. See _merge_mt5_close_row.
            out[pos_id] = (_merge_mt5_close_row(out[pos_id], row)
                          if pos_id in out else row)
        return {"ok": True, "deals": out}

    def close_position(self, instrument=None):
        return self.place_order("CLOSE", 0, instrument)

    def place_order(self, side, units, instrument=None, sl=None, tp=None):
        if cfg.PAPER_TRADING:
            print(f"[PAPER][MT5] {side} {units} {instrument} (not sent to EA)")
            return {"orderId": "PAPER_" + str(int(time.time() * 1000)), "status": "FILLED"}
        self._check_symbol(instrument)
        cmd_id = _new_command_id()
        expires_at = int(time.time()) + COMMAND_TTL_S
        with _lock:
            # NOT self._state() — that takes _lock itself, and this block
            # already holds it. threading.Lock is not reentrant, so that
            # would deadlock the very first live order every time.
            st = _state_for(self.user_id)
            if side == "CLOSE":
                # Bound to the position ticket THIS call means to close — the
                # EA's most recently reported one — not left for the EA to
                # infer "whatever is open" at execution time. A CLOSE can sit
                # queued across several syncs before it is acked; if the
                # position it was meant for closes and a new one opens in
                # that window, an unbound CLOSE would land on the NEW
                # position instead of doing nothing (or erroring) for the one
                # that is already gone. Empty when no position is currently
                # known (e.g. a close requested right after a restart with no
                # recent sync) — the EA then falls back to its old behaviour
                # of closing whatever is open, which is no worse than before
                # this field existed.
                pos = st.get("position") or {}
                ticket = pos.get("ticket") or ""
                line = f"{cmd_id}|CLOSE|{ticket}|{expires_at}"
            else:
                vol_min = st.get("vol_min")
                lots = max(0.01, round(units / _contract_size(st), 2))
                # Reject rather than let the EA round UP past what was
                # approved. The EA's own NormalizeLots() clamps up to the
                # broker's REAL minimum, which can be well above the 0.01
                # floor just applied — silently inflating an
                # already-risk-approved order size with no re-check against
                # that approval. Refusing here, before anything is queued,
                # is the point where the real minimum (from a 2.10+ EA's
                # SPEC=) is actually known; a pre-2.10 EA that has never
                # reported one leaves `vol_min` None and this is skipped,
                # same residual gap the legacy UNITS_PER_LOT fallback
                # already has everywhere else in this file.
                if vol_min and lots < vol_min:
                    raise RuntimeError(
                        f"MT5 bridge: {lots:.2f} lots is below this "
                        f"symbol's broker minimum of {vol_min:.2f} — "
                        f"refusing to send an order the EA would have to "
                        f"round up past the size that was approved")
                # The EA's own raw symbol name, embedded so it can compare
                # against its CURRENT `_Symbol` at execution time rather
                # than trusting that nothing changed since this command was
                # built. A command can sit queued across several sync
                # cycles; if the chart this EA is attached to changes in
                # that window (a different pair dragged onto it, or a
                # second EA instance with the same secret), an unbound OPEN
                # would execute on whatever symbol happens to be current
                # instead of refusing. Falls back to the bot-normalized form
                # only when no raw sync has ever been seen, which should not
                # happen for a connected, synced EA.
                sym_for_ea = st.get("raw_symbol") or st.get("symbol") or ""
                line = (f"{cmd_id}|OPEN|{side}|{lots:.2f}|"
                        f"{(sl or 0):.5f}|{(tp or 0):.5f}|"
                        f"{sym_for_ea}|{expires_at}")
            new_cmd = {"id": cmd_id, "line": line}
            # Always the durable path, never a branch on whether one is
            # "configured" — generate_secret() guarantees a record exists
            # (dev-local's local-file fallback included), and the save
            # MUST be confirmed before this call is allowed to say QUEUED:
            # the review finding this closes is exactly a silent gap
            # between "the in-process copy has it" and "the durable copy
            # does too". If the save is never confirmed, the very next
            # sync reloads the OLD durable queue over the in-process one
            # and the order this call just claimed to have queued
            # disappears with nobody told. Refusing here is the honest
            # answer, not an unimplemented one — the caller can retry.
            new_list, ok = _cas_queue(self.user_id, lambda cur: cur + [new_cmd])
            if not ok:
                raise RuntimeError(
                    "MT5 bridge: could not confirm this order was saved — "
                    "refusing to report it as queued")
            st["commands"] = new_list
        print(f"[MT5:{self.user_id}] queued -> {line}")
        return {"orderId": cmd_id, "status": "QUEUED"}
