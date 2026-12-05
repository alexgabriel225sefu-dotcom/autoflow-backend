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

WIRE FORMAT (v2.1, 2026-12 — see mt5/ApexBridge.mq5's own version note):

    SECRET=...                          this user's bridge token
    SYMBOL=EURUSD
    BID=1.08500 / ASK=1.08512
    BALANCE=10000.00 / EQUITY=10005.20
    MODE=DEMO|REAL|CONTEST               AccountInfoInteger(ACCOUNT_TRADE_MODE)
    SPEC=contractSize|volMin|volStep|volMax|digits   SymbolInfo* for _Symbol
    TIMEFRAME=5                          minutes per candle the EA samples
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
broker at all until a real MODE has been reported — see that module.

Response:
    OK
    CMD=42|OPEN|BUY|0.12|1.08350|1.08800   id|action|side|lots|sl|tp
    CMD=43|CLOSE
"""
import hashlib
import json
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
# In-process per-user cache. Market data, the position and deal history are
# genuinely ephemeral — if the process restarts, the EA's next sync (at most
# SyncSeconds later) repopulates them within one tick, same as before.
# Pending COMMANDS are different: those are orders the engine already
# decided to place, and losing one on a restart, or splitting a user's
# syncs and orders across two instances that each keep their own copy,
# means an order is silently never sent — found as a real P1 during review.
# See _load_durable_queue/_save_durable_queue: the command queue is mirrored
# to the shared store (when one is configured) on every read and write, so
# every instance converges on the same queue instead of each guessing from
# its own memory. Nothing here is a credential, so nothing here needs
# user_store's encryption.
_by_user: dict[str, dict] = {}


def _fresh_user_state() -> dict:
    return {
        "symbol": None,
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


def _load_durable_queue(user_id: str):
    """The pending-command queue from the shared store, or None when there
    is no shared store to read it from — dev-local has only the in-process
    cache, same limitation user_store's own blob functions already
    document for every other blob. None means "could not ask", never
    "empty": a caller must not overwrite the in-process cache with nothing
    just because this failed to reach the store."""
    raw = user_store.get_blob(_cmdq_key(user_id))
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return data if isinstance(data, list) else []


def _save_durable_queue(user_id: str, queue: list) -> None:
    user_store.set_blob(_cmdq_key(user_id), json.dumps(queue))


def _new_command_id() -> int:
    """A command id unique enough across processes without a shared atomic
    counter: user_store.incr() is TTL/rate-limit shaped (it resets), not a
    permanent sequence, so it is the wrong primitive here. Millisecond
    epoch, times 1000, plus a random 0-999 suffix: two instances would need
    the exact same millisecond AND the same suffix to collide."""
    return int(time.time() * 1000) * 1000 + secrets.randbelow(1000)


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
    user_store.update(user_id, {"mt5_bridge_secret": token,
                                 "mt5_linked_at": time.time()})
    user_store.set_blob(_token_index_key(token), user_id)
    # A fresh secret starts with an empty queue — any command still pending
    # under the old secret belonged to a connection this user just replaced,
    # not to the one they are about to use.
    _save_durable_queue(user_id, [])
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
    _save_durable_queue(user_id, [])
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

    with _lock:
        st = _state_for(user_id)
        # Reconcile with the durable queue before deciding what to tell the
        # EA: another instance may have taken a place_order() since this
        # process's last sync, and this process's own in-memory copy would
        # otherwise never learn about it, silently dropping the order.
        durable = _load_durable_queue(user_id)
        if durable is not None:
            st["commands"] = durable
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
        if durable is not None:
            _save_durable_queue(user_id, st["commands"])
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
            out[pos_id] = {
                "symbol": d["symbol"], "side": d["side"],
                "units": round(d["lots"] * contract, 2),
                "entryPrice": d.get("entry"), "exitPrice": d["exit"],
                "netPnl": round(net, 2), "grossPnl": round(gross, 2),
                "closedAt": closed_at, "openedAt": opened_at,
                "durationS": duration, "positionId": pos_id,
                "strategyId": None, "swap": d.get("swap"),
                "commissionUsd": d.get("commission"),
            }
        return {"ok": True, "deals": out}

    def close_position(self, instrument=None):
        return self.place_order("CLOSE", 0, instrument)

    def place_order(self, side, units, instrument=None, sl=None, tp=None):
        if cfg.PAPER_TRADING:
            print(f"[PAPER][MT5] {side} {units} {instrument} (not sent to EA)")
            return {"orderId": "PAPER_" + str(int(time.time() * 1000)), "status": "FILLED"}
        self._check_symbol(instrument)
        with _lock:
            # NOT self._state() — that takes _lock itself, and this block
            # already holds it. threading.Lock is not reentrant, so that
            # would deadlock the very first live order every time.
            st = _state_for(self.user_id)
            # Reconcile first — another instance's sync may have appended
            # or cleared commands since this process last touched the
            # queue, and appending onto a stale in-memory copy would
            # silently drop whatever the other instance added.
            durable = _load_durable_queue(self.user_id)
            if durable is not None:
                st["commands"] = durable
            cmd_id = _new_command_id()
            if side == "CLOSE":
                line = f"{cmd_id}|CLOSE"
            else:
                lots = max(0.01, round(units / _contract_size(st), 2))
                line = (f"{cmd_id}|OPEN|{side}|{lots:.2f}|"
                        f"{(sl or 0):.5f}|{(tp or 0):.5f}")
            st["commands"].append({"id": cmd_id, "line": line})
            if durable is not None:
                _save_durable_queue(self.user_id, st["commands"])
        print(f"[MT5:{self.user_id}] queued -> {line}")
        return {"orderId": cmd_id, "status": "QUEUED"}
