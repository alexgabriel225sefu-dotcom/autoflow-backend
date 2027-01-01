"""Per-user MT5 bridge connector — the EA feeds this; the engine drives it.

WHY THIS EXISTS, AND WHY IT IS NOT apex/brokers/mtbridge.py

mtbridge.py was built for the single-user Telegram bot: one process, one
MT_BRIDGE_SECRET, one global `_state` dict. That is why it was pulled out of
`apex/brokers/__init__.py`'s registry — a second user's EA could read or feed
the first user's state, because there was no per-user anything to check.

Every snapshot is keyed by user_id and every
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

No MT5 password. The bridge secret this
module hands out authorises *relaying through our server*, nothing at the
broker. The EA itself holds the only thing that can reach the trade server.

EA 2.20 replaces SYMBOL/BID/ASK/SPEC/POSITION/CANDLE with an atomic snapshot:
    MARKET_WATCH=1
    WATCH=rawSymbol|bid|ask|contractSize|volMin|volStep|volMax|digits|tradeMode
    HOLD=rawSymbol|ticket|side|lots|entry|sl|tp|profit
    BAR=rawSymbol|time|open|high|low|close|volume
The server replies BARS=rawSymbol for recently requested candle windows.
The remaining fields and the legacy single-chart format are below:

    SECRET=...                          this user's bridge token
    INSTALL=...                          persistent per-terminal id
    LOGIN=12345678                       AccountInfoInteger(ACCOUNT_LOGIN)
    SERVER=ICMarketsSC-Demo02            AccountInfoString(ACCOUNT_SERVER) —
                                          a login is only unique PER SERVER,
                                          so this is part of command identity
                                          alongside the login, not cosmetic
    SYMBOL=EURUSD
    BID=1.08500 / ASK=1.08512
    BALANCE=10000.00 / EQUITY=10005.20
    MODE=DEMO|REAL|CONTEST               AccountInfoInteger(ACCOUNT_TRADE_MODE)
    SPEC=contractSize|volMin|volStep|volMax|digits   SymbolInfo* for _Symbol
    TIMEFRAME=5                          minutes per candle the EA samples
    BROKER_TIME=1718007200               TimeTradeServer(), broker clock
    UTC_OFFSET=7200                      TimeTradeServer()-TimeGMT(), 2.24+.
                                          BAR/CANDLE/DEAL times arrive on the
                                          broker clock and are stored as UTC
    MARGIN_MODE=HEDGING|NETTING|EXCHANGE AccountInfoInteger(ACCOUNT_MARGIN_MODE), 2.28+
    POSITIONS=2                          every open position on the account, 2.28+;
                                          HOLD= must describe them all
    LEVERAGE=100                         AccountInfoInteger(ACCOUNT_LEVERAGE)
    CURRENCY=USD                         AccountInfoString(ACCOUNT_CURRENCY), 2.25+
    NEWS=currency|impact|minsToEvent;... high-impact-only, ±4h window, from a
                                          2.18+ EA's own CalendarEvent* read —
                                          see get_news_events()/news.from_mt5_events()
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
    HALTED=0|1                           1 while the account's loss limits
                                          refuse new trades; precedes every CMD
    CMD=42|OPEN|BUY|0.12|1.08350|1.08800|EURUSD|12345678|ICMarketsSC-Demo02|1718003600
                 id|action|side|lots|sl|tp|rawSymbol|login|server|expiresAtUnix
    CMD=43|CLOSE|987654321|12345678|ICMarketsSC-Demo02|1718003600
                 id|action|ticket(or empty)|login|server|expiresAtUnix

Both shapes carry an expiry (see COMMAND_TTL_S), the login AND server they
are bound to (see IsCommandAccount in the EA — a login alone is not unique
across broker servers), and, for OPEN, the EA's own raw symbol at the
moment the command was built — see place_order()'s own comment for why a
command sitting queued across several sync cycles must carry what it was
bound to rather than let the EA infer "whatever is current" at execution
time. A pre-2.14 EA (no SERVER=) still syncs fine — SERVER= is additive,
same as every prior field — but demo_server() then has nothing to report,
so mt5_link.activate() and place_order() both refuse (MODE_UNVERIFIED /
MT5_ACCOUNT_REFUSED) until it upgrades, rather than binding a command to
the login alone.
"""
from collections import Counter
from decimal import Decimal, ROUND_CEILING
import math
import re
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
SESSION_LEASE_SECONDS = 90  # EA sync interval is capped at 60 seconds
STALE_AFTER = 90          # seconds without a sync -> bridge considered offline

# Wire refusals for an outdated EA and a mismatched installation.
# Plain text, same "ERR=<code>|<message>" shape the EA's own Journal lines
# already parse out of the bad-secret and rate-limit refusals.
ERR_INSTALL_REQUIRED = (
    "ERR=upgrade_required|install ApexBridge v2.16 with SESSION support before trading")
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

# BAR and DEAL times arrive on the broker's clock. Nothing here may compare them
# with UTC until the EA (2.24+) has reported the offset between the two.
EA_VERSION = "2.29"            # the EA this server expects
_OFFSET_STEP_S = 900           # real offsets are multiples of 15 minutes
_CLOCK_TOLERANCE_S = 300       # terminal clock drift accepted
_CLOCK_MESSAGES = {
    "outdated": f"Update ApexBridge to v{EA_VERSION}. New trades are paused "
                "until this account reports its time zone.",
    "invalid": "Sync the clock on the computer running MetaTrader. "
               "New trades are paused until it matches UTC.",
    "confirming": "Confirming the broker's time zone. New trades are paused until "
                  "the next ApexBridge sync.",
}


def _reported_offset(fields, now):
    """(offset in seconds, issue). The offset is None when it cannot be trusted."""
    if "UTC_OFFSET" not in fields:
        return None, "outdated"
    try:
        reported, broker_time = int(fields["UTC_OFFSET"]), int(fields["BROKER_TIME"])
    except (KeyError, ValueError):
        return None, "invalid"
    offset = (reported + _OFFSET_STEP_S // 2) // _OFFSET_STEP_S * _OFFSET_STEP_S
    if (abs(reported - offset) > _CLOCK_TOLERANCE_S
            or not -12 * 3600 <= offset <= 14 * 3600
            # A wrong clock on the terminal's computer shows up here.
            or abs(broker_time - offset - now) > _CLOCK_TOLERANCE_S):
        return None, "invalid"
    return offset, None


def _clock_state(fields, previous, now):
    """Accept a new offset only after two consecutive syncs agree on it.

    A changed offset (daylight saving, another broker) withdraws the old one at
    once: from that moment the old value is known to be wrong.
    """
    reported, issue = _reported_offset(fields, now)
    if reported is not None and reported not in (
            previous.get("utc_offset"), previous.get("utc_offset_pending")):
        return {"utc_offset": None, "utc_offset_pending": reported,
                "clock_issue": "confirming"}
    return {"utc_offset": reported, "utc_offset_pending": None, "clock_issue": issue}


def _account_currency(fields):
    """The account's deposit currency from a 2.25+ EA, or None."""
    value = fields.get("CURRENCY", "").strip().upper()
    return value if re.fullmatch(r"[A-Z0-9]{2,12}", value) else None


def _currency_issue(st):
    """Why this account cannot be sized, or None. Sizing is in US dollars only."""
    currency = st.get("currency")
    if currency == "USD":
        return None
    if currency is None:
        return (f"Update ApexBridge to v{EA_VERSION}. New trades are paused "
                "until this account reports its currency.")
    return (f"This account is in {currency}. New trades are paused because position "
            "sizes are calculated in US dollars. Connect a USD demo account.")


def _margin_mode(fields):
    value = fields.get("MARGIN_MODE", "").strip().upper()
    return value if value in ("HEDGING", "NETTING", "EXCHANGE") else None


def _position_count(fields):
    value = fields.get("POSITIONS", "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) < 7 else None


def _position_issue(st):
    """Why the open positions rule out another one, or None.

    Every position counts, whoever opened it and on whatever instrument. The
    platform manages one position per instrument, so two of them (possible on a
    hedging account) leave it unclear which one a stop or a close is for.
    """
    if st.get("margin_mode") is None or st.get("position_count") is None:
        return (f"Update ApexBridge to v{EA_VERSION}. New trades are paused until this "
                "account reports its position mode and all open positions.")
    held = [_normalize_symbol(_position_market(st, p)["symbol"]) for p in _positions(st)]
    if len(held) != st["position_count"]:
        return ("Some open positions could not be read. New trades are paused until "
                "ApexBridge reports all of them.")
    double = sorted({symbol for symbol in held if held.count(symbol) > 1})
    if double:
        return (f"There is more than one open position on {', '.join(double)}. New trades are "
                "paused until only one is left. You can close the others.")
    return None


def _symbol_held(st, market):
    symbol = _normalize_symbol(market["symbol"])
    return any(_normalize_symbol(_position_market(st, p)["symbol"]) == symbol
               for p in _positions(st))


def _open_block_reason(st):
    # A wrong currency does not resolve itself, so it is named first.
    if st.get("currency") not in (None, "USD"):
        return _currency_issue(st)
    if st.get("utc_offset") is None:
        return _CLOCK_MESSAGES[st.get("clock_issue") or "confirming"]
    return _currency_issue(st) or _position_issue(st)


def _risk_stop(user_id, st):
    """(code, reason) when the account's loss limits refuse a new trade, or None."""
    from apex.platform import risk_shield
    current = st.get("account_values_current")
    return risk_shield.refusal(
        user_id, risk_shield.mt5_account(st.get("login"), st.get("server")),
        balance=st["balance"] if current else None,
        floating=st["equity"] - st["balance"] if current else None)


def _price(value, market):
    """A stop or target written with the symbol's own number of decimals."""
    digits = market.get("digits")
    text = f"{value or 0:.{digits if digits in range(9) else 5}f}"
    if value and not float(text):
        # Zero means "no stop" to the EA.
        raise RuntimeError("MT5 stop or target is below the symbol's price precision")
    return text


def open_block_reason(user_id):
    with _lock:
        return _open_block_reason(_state_for(str(user_id)))


def _candle(stamp, offset, **prices):
    """`time` is UTC, or None while the offset is unknown, so that no reader can
    judge the bar open or closed. `brokerTime` is the raw stamp: the bar's stable
    identity, and what broker-clock checks compare."""
    return {"time": None if offset is None else stamp - offset,
            "brokerTime": stamp, **prices}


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
        # AccountInfoString(ACCOUNT_SERVER) from a 2.14+ EA, or None until
        # it reports one. A login number is only unique PER BROKER SERVER —
        # the same login can exist on two different demo servers of the
        # same broker (or after a server migration within one install), so
        # a command bound to login alone can land on the wrong account if
        # the broker server changes under the same installation. See
        # place_order's command-binding comment and IsCommandAccount in the
        # EA, which both now check this alongside the login.
        "server": None,
        # Real per-symbol broker metadata from a 2.10+ EA's SPEC= line, or
        # None until it reports one. _contract_size() falls back to the
        # legacy constant when these are missing.
        "contract_size": None, "vol_min": None, "vol_step": None,
        "vol_max": None, "digits": None,
        # Minutes per candle the EA is actually sampling, or None until a
        # 2.10+ EA reports TIMEFRAME=. Used to refuse a timeframe mismatch
        # instead of silently serving the wrong bars as a match.
        "timeframe_min": None,
        # Broker clock minus UTC in seconds, or None until confirmed. New
        # entries are refused while it is None. See _clock_state().
        "utc_offset": None, "utc_offset_pending": None, "clock_issue": None,
        # Deposit currency, or None until a 2.25+ EA reports it. New entries
        # are refused unless it is USD. See _currency_issue().
        "currency": None,
        # Hedging accounts can hold several positions on one instrument. Both
        # are None until a 2.28+ EA reports them. See _position_issue().
        "margin_mode": None, "position_count": None,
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
        # The EA's own high-impact calendar window from a 2.18+ EA's NEWS=
        # line, or None until one arrives (old EA, or no CalendarEvent* data
        # for this broker/symbol yet) — see news.from_mt5_events(). None is
        # load-bearing: it is how MT5Broker.get_news_events() tells "this EA
        # has never reported a calendar" (fall back to the free Forex
        # Factory feed) apart from "it reported, and nothing is near" ([]),
        # which is itself a valid, usable answer.
        "news": None,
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


def _generation(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _cmdq_key(user_id, generation=None):
    if generation is None:
        generation = user_store.load(user_id).get("mt5_generation", "")
    return f"mt5cmdq:{user_id}:{generation}" if generation else f"mt5cmdq:{user_id}"


def _binding_key(user_id, generation):
    return f"mt5install:{user_id}:{generation}"


def _load_queue_state(user_id, generation=None):
    raw = _store.read_raw(_cmdq_key(user_id, generation))
    if raw is None:
        return None, None, None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise user_store.StoreUnavailable("invalid MT5 queue") from exc
    if isinstance(data, list):
        return data, {}, raw
    if isinstance(data, dict) and isinstance(data.get("commands"), list):
        lease = data.get("lease")
        if (isinstance(lease, dict) and isinstance(lease.get("session"), str)
                and isinstance(lease.get("expires"), (int, float))):
            return data["commands"], lease, raw
    raise user_store.StoreUnavailable("invalid MT5 queue")


def _load_durable_queue(user_id, generation=None):
    commands, _, raw = _load_queue_state(user_id, generation)
    return commands, raw


class SessionConflict(RuntimeError):
    pass


def _check_session(user_id, queue, lease, session, now):
    if lease.get("session") == session:
        return
    if lease and lease["expires"] > now:
        raise SessionConflict("session_conflict|another EA session holds this installation")
    if any(_ever_delivered(cmd) and not _outcome_for(user_id, cmd["id"]) for cmd in queue):
        raise SessionConflict("session_reconciliation_required|previous delivery still has no confirmed outcome")


def _release_session(user_id, generation, session):
    """Release only the lease owned by this attachment.

    The EA sends this on a normal OnDeinit before a parameter/timeframe
    restart.  The compare-and-set is important: an old terminal must never
    be able to release a replacement terminal's lease.
    """
    key = _cmdq_key(user_id, generation)
    for _ in range(5):
        queue, lease, raw = _load_queue_state(user_id, generation)
        if raw is None or not lease or lease.get("session") != session:
            return False
        # Return to the legacy lease-free queue shape; `_load_queue_state`
        # accepts it for v2.21 compatibility.
        if _store.replace_if_unchanged(key, raw, json.dumps(queue)) == "written":
            return True
    return False


def _cas_queue(user_id, mutate, generation=None, *, session=None):
    # The lease and delivery marks share one CAS. A stale contender cannot
    # win admission based on a snapshot from before another worker dispatched.
    key = _cmdq_key(user_id, generation)
    for _ in range(5):
        current, lease, raw = _load_queue_state(user_id, generation)
        if raw is None:
            return [], False
        if session is not None:
            now = time.time()
            _check_session(user_id, current, lease, session, now)
            lease = {"session": session, "expires": now + SESSION_LEASE_SECONDS}
        new_list = mutate(current)
        state = {"commands": new_list, "lease": lease} if lease else new_list
        result = _store.replace_if_unchanged(key, raw, json.dumps(state))
        if result == "written":
            return new_list, True
        if result == "missing":
            break
    return [], False


def _write_bridge_record(key, value):
    if user_store._USE_REDIS:
        if not user_store.set_blob(key, value):
            raise user_store.StoreUnavailable("could not save MT5 bridge record")
    else:
        _store.write_raw(key, value)


def _require_empty_queue(user_id, rec):
    if not rec.get("mt5_bridge_secret"):
        return
    queue, _ = _load_durable_queue(user_id, rec.get("mt5_generation", ""))
    if queue is None:
        raise user_store.StoreUnavailable("could not confirm MT5 queue is empty")
    if any(not _outcome_for(user_id, c["id"]) and (not c.get("refused") or _ever_delivered(c))
           for c in queue):
        raise PendingCommands("reconcile pending MT5 commands before changing the secret")


class PendingCommands(RuntimeError):
    pass


# Stay within the exact integer range of JSON/JavaScript and MetaTrader
# globals, above the entire deployed millisecond-ID range.
_NEW_ID_BASE = 1 << 52


def _new_command_id() -> int:
    for _ in range(5):
        candidate = _NEW_ID_BASE + secrets.randbelow(_NEW_ID_BASE)
        key = f"mt5cmdid:{candidate}"
        if user_store._USE_REDIS:
            written = user_store.set_blob_nx(key, "reserved")
            if written:
                return candidate
            if written is None and _store.read_raw(key) is None:
                raise user_store.StoreUnavailable("MT5 command ID store unreachable")
        else:
            # The dev store is single-process, but exclusive creation also
            # guards against a concurrent process using the same data dir.
            try:
                with open(_store._local_path(key), "x") as reservation:
                    reservation.write("reserved")
                return candidate
            except FileExistsError:
                continue
    raise user_store.StoreUnavailable("MT5 command ID collision: reservation attempts exhausted")


def _open_intent_key(user_id, side, units, instrument, sl, tp) -> str:
    """A time-INDEPENDENT key for one OPEN trading intent.

    Deliberately NOT apex.ledger.request_id(), which buckets by wall-clock
    time — exactly what Codex's round-6 review found insufficient here: a
    retry authorized after that window elapsed got a brand new id, and if
    the first attempt's durable-queue write had actually landed with only
    its confirmation lost, the SAME intent could be queued, and executed,
    twice under two different ids the EA's dedup cannot correlate. This
    key never changes for the same (user, side, instrument, size, sl, tp)
    no matter how long the gap between attempts — see _stable_command_id,
    which persists the id this key maps to until the intent is reconciled
    (a durable, not time-windowed, idempotency boundary)."""
    raw = "|".join(str(x) for x in (
        "OPEN", str(user_id), str(side or "").upper(),
        _normalize_symbol(instrument), round(float(units or 0), 2),
        round(float(sl or 0), 5), round(float(tp or 0), 5)))
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def _close_intent_key(user_id, ticket) -> str:
    """Same idea as _open_intent_key, for a CLOSE — keyed on the ticket
    being closed, which is itself already unique per position."""
    raw = "|".join(str(x) for x in ("CLOSE", str(user_id), ticket))
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def _intent_store_key(user_id, intent_key) -> str:
    return f"mt5intent:{user_id}:{intent_key}"


def _command_scope_key(user_id, cmd_id):
    return f"mt5cmdscope:{user_id}:{cmd_id}"


def _scope_digest(generation, command):
    return hashlib.sha256(json.dumps([
        generation, command.get("login"), command.get("server"),
        command.get("decision_id"), command.get("intent_key"),
    ]).encode()).hexdigest()


def _register_scope(user_id, generation, command):
    key = _command_scope_key(user_id, command["id"])
    scope = _scope_digest(generation, command)
    existing = _store.read_raw(key)
    if existing is None:
        if user_store._USE_REDIS:
            user_store.set_blob_nx(key, scope)
        else:
            _store.write_raw(key, scope)
        existing = _store.read_raw(key)
    if existing != scope:
        raise user_store.StoreUnavailable("MT5 command ID collision or unconfirmed account scope")


def _outcome_key(user_id, cmd_id):
    scope = _store.read_raw(_command_scope_key(user_id, cmd_id))
    return f"mt5cmdoutcome:{user_id}:{scope}:{cmd_id}" if scope else None


def record_outcome(user_id, cmd_id, outcome: str, *, price=None, ticket=None):
    """Durably record that `cmd_id` has reached a CONFIRMED terminal
    outcome — the EA executed it (any ack other than UNCERTAIN or a
    WRONG_SYMBOL/WRONG_POSITION redelivery reset), the EA explicitly
    confirmed it never saw it (NOT_SEEN, tombstoned on its side), or it
    reached a terminal state without EVER having been delivered at all
    (EXPIRED, or a STOP_REQUESTED/MT5_ACCOUNT_REFUSED refusal while
    delivered == False — see docs/mt5-command-id-lifecycle.md). Never
    called for STOP_REQUESTED/MT5_ACCOUNT_REFUSED on a command that WAS
    already delivered: the EA may have executed that one with its ack
    simply lost, so that id's fate is still genuinely unconfirmed and
    must never be treated as safe to release (see _stable_command_id).

    Raises user_store.StoreUnavailable if the write cannot be CONFIRMED
    — round 8's 1st finding: the previous version used the fire-and-
    forget _store.write_raw(), which on the Redis path cannot tell a
    successful write from a silently dropped one. Every call site in
    reconcile() lets this propagate out of the whole _cas_queue()
    attempt rather than catching it, so the queue mutation that would
    otherwise drop this same command is never committed either — see
    docs/mt5-command-id-lifecycle.md's "ordering" section for why that
    is what keeps invariant 1 (one intent, one id, until its fate is
    known) from being violated by a half-written outcome.

    Otherwise a plain SET, not a CAS: recording an outcome never depends
    on anything else having happened first, so calling this more than
    once for the same (cmd_id, outcome) — which _cas_queue's own retry
    loop can do, since reconcile() may run several times speculatively
    before its queue write actually commits — is harmless and
    idempotent. This is what makes _stable_command_id's "is this mapping
    stale" check durable even when the queue write that removed the
    command never gets credited to the attempt that triggered it (round
    7's second finding): the outcome record does not depend on that
    queue write succeeding at all.
    """
    key = _outcome_key(user_id, cmd_id)
    if key is None:
        raise user_store.StoreUnavailable("MT5 command scope is missing")
    result = {"status": outcome, "confirmedAt": time.time()}
    if price or ticket:
        result.update({"fillPrice": price, "ticket": ticket})
    outcome = json.dumps(result)
    if user_store._USE_REDIS:
        if not user_store.set_blob(key, outcome):
            raise user_store.StoreUnavailable(
                f"could not durably confirm the outcome for MT5 command {cmd_id}")
        return
    _store.write_raw(key, outcome)


def _outcome_for(user_id, cmd_id):
    key = _outcome_key(user_id, cmd_id)
    raw = _store.read_raw(key) if key else None
    if raw and raw.startswith("{"):
        return json.loads(raw)["status"]
    return raw


def _intent_result(user_id, cmd_id):
    key = _outcome_key(user_id, cmd_id)
    raw = _store.read_raw(key) if key else None
    if not raw:
        return None
    outcome = json.loads(raw) if raw.startswith("{") else {"status": raw}
    outcome.pop("confirmedAt", None)
    return {**outcome, "orderId": int(cmd_id), "replayed": True}


def _ever_delivered(command):
    return bool(command.get("ever_delivered") or command.get("delivered"))


def _modify_target(command):
    """(ticket, login, server) of a MODIFY, or None for any other command."""
    fields = command["line"].split("|")
    return (fields[2], command.get("login"), command.get("server")) \
        if fields[1] == "MODIFY" else None


def _may_still_run(command, now):
    """Delivered with no answer, and the EA would still accept a second copy.
    A command marked refused is never sent again."""
    return (_ever_delivered(command) and not command.get("refused")
            and (_cmd_expires_at(command["line"]) or 0) >= now)


def _modify_waits(command, earlier, now):
    """A newer stop must not overtake an older one that may still be applied:
    the older one, delivered again, would then undo it."""
    target = _modify_target(command)
    return target is not None and not _ever_delivered(command) and any(
        _modify_target(old) == target and _may_still_run(old, now) for old in earlier)


def valid_intent_id(intent_id):
    return isinstance(intent_id, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}", intent_id) is not None


def _decision_terms(command):
    fields = command["line"].split("|")
    return fields[1:-1]  # Authorized wire terms, excluding the retry's new clock.


def _decision_key(user_id, intent_id):
    digest = hashlib.sha256(str(intent_id).encode()).hexdigest()
    return _intent_store_key(user_id, "decision:" + digest)


def read_decision(user_id, intent_id):
    """Return the assigned ID and terminal result, even after a broker switch."""
    key = _decision_key(user_id, intent_id)
    cmd_id = _store.read_raw(key)
    if not cmd_id:
        return None, None
    scope = _store.read_raw(_command_scope_key(user_id, cmd_id))
    if scope is not None:
        raw = _store.read_raw(key + ":command")
        if not raw:
            raise user_store.StoreUnavailable("MT5 decision account scope could not be verified")
        saved = json.loads(raw)
        if scope != _scope_digest(saved["generation"], saved["command"]):
            raise user_store.StoreUnavailable("MT5 command ID collision in decision scope")
    outcome = _intent_result(user_id, cmd_id)
    if outcome is None and int(cmd_id) < _NEW_ID_BASE:
        # Legacy outcomes were global and cannot be attributed safely.
        # A queued ID can still be reconciled by an ACK in its own scope.
        queue, _ = _load_durable_queue(user_id)
        if not any(row["id"] == int(cmd_id) for row in queue or ()):
            outcome = {"status": "LEGACY_OUTCOME_UNVERIFIED", "orderId": int(cmd_id),
                       "replayed": True}
    return cmd_id, outcome


def _remember_decision(user_id, intent_id, generation, command):
    """Persist the authorized command before its first queue append."""
    key = _decision_key(user_id, intent_id) + ":command"
    raw = _store.read_raw(key)
    if raw is None:
        candidate = json.dumps({"generation": generation, "command": command})
        if user_store._USE_REDIS:
            user_store.set_blob_nx(key, candidate)
        else:
            _write_bridge_record(key, candidate)
        raw = _store.read_raw(key)
        if raw is None:
            raise user_store.StoreUnavailable("could not confirm MT5 decision")
    saved = json.loads(raw)
    original = saved["command"]
    if (saved["generation"] != generation or original["id"] != command["id"]
            or original["login"] != command["login"] or original["server"] != command["server"]
            or original["symbol"] != command["symbol"]
            or _decision_terms(original) != _decision_terms(command)
            or any(field in original and original[field] != command.get(field)
                   for field in ("requested_units", "requested_sl", "requested_tp"))):
        raise RuntimeError(
            "MT5 intent mismatch: account, symbol, side, size, stops, or position changed")
    return original




_STABLE_ID_ATTEMPTS = 5


def _live_mapping(user_id, key):
    """Read the intent->id mapping at `key` and say whether it is still
    LIVE (exists, and its id has no recorded outcome yet) — the only
    condition under which it is safe to hand back without writing
    anything. Returns (raw_value_or_None, is_live)."""
    existing = _store.read_raw(key)
    if existing and not _outcome_for(user_id, existing):
        return existing, True
    return existing, False


def _stable_command_id(user_id, intent_key, *, durable_decision=False) -> int:
    """The durable command id for one trading intent — the SAME id on
    every call for as long as the intent's last-assigned id has no
    recorded terminal outcome, regardless of how much time passes
    between calls or whether the queue write that would otherwise have
    released the mapping ever actually committed. See
    docs/mt5-command-id-lifecycle.md for the full design this
    implements; this docstring covers only the mechanics.

    Only a strict read of the stored mapping can return an ID. An explicit
    decision keeps that mapping even after a terminal outcome. The legacy
    parameter-keyed path may replace a resolved mapping for callers that
    do not pass an explicit intent ID.

    Raises user_store.StoreUnavailable (fail closed, invariant 4) if the
    retry budget is exhausted without converging.
    """
    user_id = str(user_id)
    key = (_decision_key(user_id, intent_key) if durable_decision
           else _intent_store_key(user_id, intent_key))
    for _ in range(_STABLE_ID_ATTEMPTS):
        existing, live = _live_mapping(user_id, key)
        if live or (durable_decision and existing is not None):
            try:
                return int(existing)
            except ValueError as exc:
                raise user_store.StoreUnavailable("invalid MT5 command mapping") from exc

        candidate = str(_new_command_id())

        if existing is None:
            # NX may win, lose, or commit without returning a reply.
            # Only the strict read on the next pass can establish the ID.
            if user_store._USE_REDIS:
                written = user_store.set_blob_nx(key, candidate)
                if written is None:
                    raise user_store.StoreUnavailable("MT5 command ID store unreachable")
                continue
            # Dev-local: no shared store, single process, not truly
            # atomic — same accepted caveat _cas_queue's own dev-local
            # fallback already has. A plain existence check is enough.
            if _store.read_raw(key) is None:
                _store.write_raw(key, candidate)
            continue  # re-read on the next iteration to confirm it

        # A mapping exists but is STALE (its id already has a recorded
        # outcome) -> replace it, but only via a write whose own result
        # says it won.
        if user_store._USE_REDIS:
            result = _store.replace_if_unchanged(key, existing, candidate)
            if result == "unavailable":
                raise user_store.StoreUnavailable("MT5 command ID store unreachable")
            # "conflict" (someone else replaced it first) or "missing"
            # (it vanished between our read and this write) — either
            # way, re-read and try again rather than trust `candidate`.
            continue
        _store.write_raw(key, candidate)
        continue  # re-read on the next iteration to confirm it
    raise user_store.StoreUnavailable(
        "could not establish a durable MT5 command id for this intent "
        "after repeated attempts")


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


def timeframe_minutes(user_id):
    """The EA chart's own timeframe in minutes, as last synced, or None
    before any sync has reported one. Lets a caller warn when a client's
    chosen strategy timeframe does not match what the EA is actually
    attached to (get_candles above refuses the mismatch outright; this is
    the same fact, surfaced early enough to warn instead of fail)."""
    st = _by_user.get(str(user_id))
    return st.get("timeframe_min") if st else None


def demo_login(user_id):
    state = _by_user.get(str(user_id))
    if (state and state.get("generation") == user_store.load(user_id).get("mt5_generation")
            and state.get("mode") == "demo"
            and time.time() - state["last_sync"] <= STALE_AFTER):
        return state.get("login")
    return None


def demo_server(user_id):
    """The broker server (AccountInfoString(ACCOUNT_SERVER)) of the same
    fresh, verified DEMO sync demo_login() reports a login for — the other
    half of the account identity activate() persists. A login alone is only
    unique per broker server; this is what lets the platform tell apart two
    different DEMO accounts that happen to share a login number on
    different servers (or the same install after a server migration)."""
    state = _by_user.get(str(user_id))
    if (state and state.get("generation") == user_store.load(user_id).get("mt5_generation")
            and state.get("mode") == "demo"
            and time.time() - state["last_sync"] <= STALE_AFTER):
        return state.get("server")
    return None


def _mt5_deal_row(d: dict, contract: float) -> dict:
    """One DEAL='s parsed fields, shaped exactly like
    CtraderBroker.get_closed_deal_pnl's return dict — shared by
    get_deal_history (the journal backfill) and get_closed_deal_pnl (the
    single-position lookup), so the two never drift into reporting
    different numbers for the same close."""
    closed_at = d.get("closedAt")
    opened_at = d.get("openedAt")
    duration = (closed_at - opened_at) if (opened_at and closed_at) else None
    gross = d["net"]
    net = gross + d.get("swap", 0.0) + d.get("commission", 0.0)
    return {
        "symbol": d["symbol"], "side": d["side"],
        "units": round(d["lots"] * contract, 2),
        "entryPrice": d.get("entry"), "exitPrice": d["exit"],
        "netPnl": round(net, 2), "grossPnl": round(gross, 2),
        "closedAt": closed_at, "openedAt": opened_at,
        "durationS": duration, "positionId": str(d["positionId"]),
        "strategyId": None, "swap": d.get("swap"),
        "commissionUsd": d.get("commission"),
    }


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
        out[k] = round((prev.get(k) or 0.0) + (new.get(k) or 0.0), 8)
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


def _open_stopped(user_id, symbol):
    """Read stop intent even before the loop has persisted active=False."""
    from apex.platform import automation, emergency
    from apex import user_loop

    try:
        emergency.check(user_id=user_id, symbol=symbol, mode="demo")
    except emergency.Halted:
        return True
    state = automation._read(user_id)
    guard = user_loop.get_dash(user_id).get("riskGuard") or {}
    return (not user_store.load(user_id).get("active")
            or state.get("state") == "stopping"
            or (state.get("updatedAt") is not None and state.get("state") != automation.RUNNING)
            or guard.get("halted", False))


def _queued_open_stopped(user_id, cmd):
    return (cmd.get("engine_order") and cmd["line"].partition("|")[2].startswith("OPEN|")
            and _open_stopped(user_id, _to_bot_symbol(cmd.get("symbol"))))


def _open_lots(st, units):
    # Legacy EAs without SPEC retain the original FX grid.
    if st.get("invalid_spec"):
        raise RuntimeError("MT5 bridge: invalid broker volume limits")
    contract = Decimal(str(_contract_size(st)))
    step = Decimal(str(st.get("vol_step") or 0.01))
    minimum = Decimal(str(st.get("vol_min") or 0.01))
    amount = Decimal(str(units))
    if not all(v.is_finite() and v > 0 for v in (contract, step, minimum, amount)):
        raise RuntimeError("MT5 bridge: invalid order volume")
    lots = (amount // (contract * step)) * step
    if st.get("vol_max") and lots > Decimal(str(st["vol_max"])):
        raise RuntimeError("MT5 bridge: order exceeds broker maximum")
    if lots < minimum:
        raise RuntimeError(f"MT5 bridge: {lots} lots is below this symbol's broker minimum "
                           f"of {minimum:.{max(2, -minimum.as_tuple().exponent)}f} — refusing to round up")
    return lots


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
    with _lock:
        rec = user_store.load(user_id)
        _require_empty_queue(user_id, rec)
        token = secrets.token_urlsafe(32)
        generation = _generation(token)
        _write_bridge_record(_cmdq_key(user_id, generation), "[]")
        _write_bridge_record(_binding_key(user_id, generation), "")
        _write_bridge_record(_token_index_key(token), user_id)
        patch = {"mt5_bridge_secret": token, "mt5_generation": generation,
                 "mt5_linked_at": time.time(), "mt5_active_login": ""}
        if rec.get("broker_kind") == "mt5":
            patch["broker_kind"] = "ctrader"
        user_store.update(user_id, patch, strict=True)
        _retire_generation(user_id, rec)
        _by_user[user_id] = _fresh_user_state()
    return token


def revoke(user_id: str) -> None:
    user_id = str(user_id)
    with _lock:
        rec = user_store.load(user_id)
        _require_empty_queue(user_id, rec)
        patch = {"mt5_bridge_secret": "", "mt5_generation": "",
                 "mt5_linked_at": None, "mt5_active_login": ""}
        if rec.get("broker_kind") == "mt5":
            patch["broker_kind"] = "ctrader"
        user_store.update(user_id, patch, strict=True)
        _retire_generation(user_id, rec)
        _by_user.pop(user_id, None)


def _retire_generation(user_id, rec):
    token = rec.get("mt5_bridge_secret")
    if not token:
        return
    generation = rec.get("mt5_generation", "")
    keys = [_token_index_key(token), _cmdq_key(user_id, generation)]
    if generation:
        keys.append(_binding_key(user_id, generation))
    for key in keys:
        try:
            _store._delete(key)
        except user_store.StoreUnavailable:
            # The active user record has already changed. An old index is
            # harmless because sync always compares the current credential.
            print("[MT5] could not remove a retired bridge record")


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
    return _store.read_raw(_token_index_key(token))


# ─── EA sync endpoint logic ─────────────────────────────────────────────────

class InvalidSync(ValueError):
    pass


class _SkippableRecord(ValueError):
    """One Market Watch record (a single symbol's tick, one position, one
    bar) is malformed in a way a momentarily bad broker read can cause —
    e.g. a non-finite quote during a spread freeze — rather than a sign the
    wire protocol itself is corrupt. Dropped on its own; see _market_watch.
    """


def parse_sync(body):
    fields = {}
    records = []
    for line in (body or "").splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep:
            continue
        key = key.strip().upper()
        if key in ("CANDLE", "ACK", "DEAL", "WATCH", "HOLD", "BAR"):
            records.append((key, value))
        elif key in fields:
            raise InvalidSync("duplicate sync field")
        else:
            fields[key] = value
    return fields, records


def handle_sync(body):
    try:
        return handle_parsed_sync(*parse_sync(body))
    except InvalidSync:
        return 400, "ERR=duplicate_field"


def _claim_install(user_id, generation, install):
    key = _binding_key(user_id, generation)
    current = _store.read_raw(key)
    if current == "":
        _store.replace_if_unchanged(key, "", install)
        current = _store.read_raw(key)
    if not current:
        raise user_store.StoreUnavailable("could not confirm MT5 installation")
    return current == install


def _watch_symbol(raw):
    # Match common FX suffixes without stripping index and stock names.
    base = re.split(r"[._-]", raw.upper(), 1)[0]
    return _to_bot_symbol(base) if re.fullmatch(r"[A-Z]{6}M?", base) else raw.upper()


def _quote_available(market):
    return (0 < market["bid"] <= market["ask"]
            and ("tick_at" not in market or time.time() - market["tick_at"] <= STALE_AFTER))


# Below this, "no candle data received from the EA yet" used to be the
# only visible symptom of a dropped Market Watch candle window — the drop
# itself (bad ordering, a stale last bar, a malformed BAR= line) happened
# silently, every ~10s, with nothing in the logs to say which symbol or
# why. _warn_candle_drop rate-limits one WARNING line per raw symbol so a
# live deploy's logs show the actual reason instead of just the absence.
_CANDLE_WARN_INTERVAL = 300.0  # seconds: at most one drop WARNING per symbol


def _warn_candle_drop(previous, raw, reason, **context):
    if not isinstance(previous, dict):
        return
    warn_at = previous.setdefault("_candle_warn_at", {})
    now = time.time()
    if now - warn_at.get(raw, 0.0) < _CANDLE_WARN_INTERVAL:
        return
    warn_at[raw] = now
    details = " ".join(f"{k}={v}" for k, v in context.items())
    print(f"[MT5][WARN] dropped candle window for {raw!r}: {reason}" +
          (f" ({details})" if details else ""))


def _market_watch(records, previous, clock=None, minutes=None, offset=None):
    """Replace the entire snapshot. Only carry ticket age and recent bar subscriptions."""
    markets, positions, bars = {}, {}, {}
    for key, value in records:
        if key not in ("WATCH", "HOLD", "BAR"):
            continue
        raw, *parts = value.split("|")
        try:
            if not raw or len(raw) > 64 or not raw.isprintable():
                raise InvalidSync("invalid symbol")
            if key == "WATCH":
                # MT5 ENUM_SYMBOL_TRADE_MODE. Disabled symbols are omitted.
                age = int(parts.pop()) if len(parts) == 9 else 0
                if age < 0:
                    raise InvalidSync("invalid tick age")
                trade_mode = int(parts.pop()) if len(parts) == 8 else 4
                if trade_mode not in (1, 2, 3, 4):
                    raise InvalidSync("invalid trade mode")
                bid, ask, contract, minimum, step, maximum, digits = map(float, parts)
                values = (bid, ask, contract, minimum, step, maximum)
                if digits not in range(9) or raw in markets:
                    raise InvalidSync("invalid instrument")
                if not all(map(math.isfinite, values)):
                    raise _SkippableRecord("invalid instrument quote")
                symbol = _watch_symbol(raw)
                markets[raw] = dict(raw_symbol=raw, symbol=symbol, bid=bid, ask=ask,
                                    contract_size=contract, vol_min=minimum, vol_step=step,
                                    vol_max=maximum, digits=int(digits), trade_mode=trade_mode, tick_at=time.time() - age,
                                    invalid_spec=min(contract, minimum, step) <= 0 or maximum < minimum,
                                    requested=previous.get("markets", {}).get(raw, {}).get("requested", 0))
            elif key == "HOLD":
                ticket, side, *numbers = parts
                contract = float(numbers.pop()) if len(numbers) == 6 else None
                if contract is not None and (not math.isfinite(contract) or contract < 0):
                    raise _SkippableRecord("invalid position contract")
                lots, entry, sl, tp, profit = map(float, numbers)
                if not ticket.isdecimal() or ticket in positions or side not in ("BUY", "SELL"):
                    raise InvalidSync("invalid position")
                if lots <= 0 or not all(map(math.isfinite, (lots, entry, sl, tp, profit))):
                    raise _SkippableRecord("invalid position quote")
                old = previous.get("tickets", {}).get(ticket, {})
                if old.get("raw_symbol") != raw:
                    old = {}
                # Removed instruments still own real positions. Preserve their
                # identity and size without making them available for entry.
                size = (contract or previous.get("markets", {}).get(raw, {}).get("contract_size")
                        or old.get("contract_size"))
                positions[ticket] = dict(raw_symbol=raw, ticket=ticket, side=side, lots=lots,
                                         contract_size=size,
                                         entry=entry, sl=sl or None, tp=tp or None, profit=profit,
                                         first_seen_at=old.get("first_seen_at") or time.time())
            else:
                stamp, op, high, low, close, volume = map(float, parts)
                if not all(map(math.isfinite, (stamp, op, high, low, close, volume))):
                    # A single malformed BAR= record is dropped here without
                    # its own log line: if every BAR= record for this raw
                    # symbol turns out malformed, raw never makes it into
                    # bars{} and falls to the "no BAR= this sync" branch
                    # below, which decides — and logs — whether the window
                    # is kept or has expired. Logging here too would claim
                    # an outcome ("window dropped") before that decision is
                    # actually made.
                    raise _SkippableRecord("invalid candle")
                bars.setdefault(raw, []).append(_candle(
                    int(stamp), offset, open=op, high=high, low=low, close=close, volume=volume))
        except InvalidSync:
            raise
        except (_SkippableRecord, ValueError, OverflowError):
            # One symbol's momentarily bad tick (a spread freeze, a disabled
            # instrument, a broker-side hiccup) used to void this ENTIRE
            # sync — every OTHER symbol's quotes, candles and open
            # positions along with it, every ~10s until that one symbol
            # recovered. A single such record is now just dropped; the rest
            # of the snapshot it arrived with is still ingested. A
            # structurally invalid record (see the InvalidSync raises
            # above — an empty/duplicate symbol, an out-of-range trade mode
            # or digits, a malformed ticket) still voids the whole sync:
            # those indicate the wire protocol itself is wrong, not a
            # momentary broker read.
            continue
    counts = Counter(_normalize_symbol(m["symbol"]) for m in markets.values())
    for pos in positions.values():
        size = markets.get(pos["raw_symbol"], {}).get("contract_size")
        if size and size > 0:
            pos["contract_size"] = size
    prev_markets = previous.get("markets", {}) if isinstance(previous, dict) else {}
    kept_symbols = 0
    for raw, market in markets.items():
        market["ambiguous"] = counts[_normalize_symbol(market["symbol"])] > 1
        if raw not in bars:
            # The EA sent no BAR= lines for this symbol this sync (a quiet
            # cycle, a transient CopyRates hiccup, or it briefly dropped out
            # of Market Watch) — not the same as a bad window, so keep the
            # last good candles instead of wiping a working window to empty
            # every time this happens. But only while that window is still
            # plausibly live: past max(2*timeframe, 300s) with no new bar,
            # it is stale, and get_candles() should raise its normal "no
            # candle data" error rather than serve data this old forever.
            # A window converted with another offset, or made of another
            # timeframe's bars, is never carried over.
            prev_candles = (prev_markets.get(raw, {}).get("candles", [])
                            if previous.get("utc_offset") == offset
                            and prev_markets.get(raw, {}).get("bars_minutes") == minutes else [])
            if prev_candles:
                now_ref = clock if clock is not None else time.time()
                threshold = max(2 * (minutes * 60 if minutes else 0), 300)
                kept_age = now_ref - prev_candles[-1]["brokerTime"]
                if kept_age < threshold:
                    market["candles"] = prev_candles
                    market["bars_received"] = prev_markets[raw].get("bars_received")
                    market["bars_minutes"] = minutes
                    kept_symbols += 1
                else:
                    _warn_candle_drop(previous, raw, "kept window expired (no BAR= for too long)",
                                       kept_age=kept_age, threshold=threshold,
                                       bars=len(prev_candles), last=prev_candles[-1]["brokerTime"])
                    market["candles"] = []
            else:
                market["candles"] = []
            continue
        window = bars[raw]
        # BAR times use broker time, not UTC. Never reuse an earlier window.
        bad_order = any(a["brokerTime"] >= b["brokerTime"] for a, b in zip(window, window[1:]))
        age = (clock - window[-1]["brokerTime"]) if clock is not None else None
        out_of_window = clock is not None and (not minutes or not 0 <= age < minutes * 60 + 90)
        if bad_order or out_of_window:
            _warn_candle_drop(previous, raw,
                               "non-ascending bar order" if bad_order else
                               "last bar outside [0, timeframe+90s) of BROKER_TIME",
                               bars=len(window), first=window[0]["brokerTime"], last=window[-1]["brokerTime"],
                               broker_time=clock, timeframe_min=minutes, age=age)
            window = []
        market["candles"] = window
        market["bars_received"] = (time.time(), clock if clock is not None else time.time())
        market["bars_minutes"] = minutes
        if window:
            kept_symbols += 1
    bar_line_count = sum(len(w) for w in bars.values())
    if (markets or bars) and isinstance(previous, dict):
        # Rate-limited the same way as the per-symbol drop warnings: once
        # per 5 minutes, except an immediate print whenever the BAR= line
        # count itself changes, so a feed actually starting or stopping is
        # never hidden behind the throttle.
        last_info = previous.get("_sync_info_at")
        now = time.time()
        if last_info is None or last_info[1] != bar_line_count or now - last_info[0] >= _CANDLE_WARN_INTERVAL:
            previous["_sync_info_at"] = (now, bar_line_count)
            print(f"[MT5][INFO] sync parsed {bar_line_count} BAR line(s) across "
                  f"{len(bars)} symbol(s) with candles; {kept_symbols}/{len(markets)} "
                  f"watched symbol(s) kept a candle window")
    return markets, positions


# A window stays requested past the loop's next tick, so it is fresh when read.
_BARS_REQUEST_S = max(180, getattr(cfg, "LOOP_INTERVAL_MS", 300_000) / 1000 + 120)


def _window_stale(market, minutes, now):
    """Whether a bar has closed since this symbol's candles were received.

    The last candle was still forming when it arrived. Once its time is up it
    would be read as a finished bar, with a close, high and low that are not
    final, and the bar after it is missing.
    """
    received = market.get("bars_received")
    if not received or not minutes:
        return False
    arrived, broker_clock = received
    bar = minutes * 60
    return (broker_clock + (now - arrived)) // bar > broker_clock // bar


def _can_open(market, side):
    mode = market.get("trade_mode", 4)
    return mode == 4 or (mode == 1 and side == "BUY") or (mode == 2 and side == "SELL")


def _market(st, instrument):
    if "markets" not in st:
        have = st["symbol"]
        if instrument is not None and have and _normalize_symbol(instrument) != _normalize_symbol(have):
            raise RuntimeError(f"MT5 bridge: requested {instrument!r} but the EA is attached to "
                               f"{have!r} — this bridge serves exactly one symbol at a time")
        return st
    if instrument in st["markets"] and not st["markets"][instrument]["ambiguous"]:
        return st["markets"][instrument]
    matches = [m for m in st["markets"].values() if instrument is None or
               _normalize_symbol(m["symbol"]) == _normalize_symbol(instrument)]
    if len(matches) != 1:
        raise RuntimeError(f"MT5 bridge: {instrument!r} missing or ambiguous in Market Watch")
    return matches[0]


def _positions(st):
    if "tickets" in st:
        return st["tickets"].values()
    return [st["position"]] if st["position"] else []


def _position_market(st, pos):
    if "markets" not in st:
        return st
    return {"symbol": _watch_symbol(pos["raw_symbol"]), "contract_size": pos.get("contract_size")}


def handle_parsed_sync(fields, records):
    candles = []
    acks = []
    deals = []
    for key, val in records:
        if key == "CANDLE":
            p = val.split("|")
            if len(p) >= 6:
                try:
                    candles.append(_candle(int(float(p[0])), None, open=float(p[1]),
                                           high=float(p[2]), low=float(p[3]),
                                           close=float(p[4]), volume=float(p[5])))
                except ValueError:
                    pass
        elif key == "ACK":
            acks.append(val)
        elif key == "DEAL":
            p = val.split("|")
            if len(p) >= 11:
                deals.append(p)

    token = fields.get("SECRET") or ""
    user_id = user_id_for_token(token)
    if not token or not user_id:
        return 403, "ERR=bad secret"

    from apex.platform import mt5_transition

    try:
        with mt5_transition.hold(user_id):
            return _sync_account(user_id, token, fields, candles, deals, acks, records)
    except mt5_transition.Busy:
        return 503, "ERR=MT5_TRANSITION_BUSY"


def _sync_account(user_id, token, fields, candles, deals, acks, records):
    install = fields.get("INSTALL") or ""
    if install and (len(install) > 80 or not all(c.isascii() and
                    (c.isalnum() or c in "-_") for c in install)):
        return 400, "ERR=invalid_install"
    login = fields.get("LOGIN") or ""
    if not (login.isascii() and login.isdecimal() and len(login) <= 19 and int(login)):
        login = ""
    mode = _MODE_MAP.get((fields.get("MODE") or "").upper())
    server = fields.get("SERVER") or ""
    session = fields.get("SESSION") or ""
    if session and not valid_intent_id(session):
        return 400, "ERR=invalid_session"

    with _lock:
        rec = user_store.load(user_id)
        if not secrets.compare_digest((rec.get("mt5_bridge_secret") or "").encode(), token.encode()):
            return 403, "ERR=bad secret"
        generation = rec.get("mt5_generation", "")
        if not install:
            # 2.13 may acknowledge previously dispatched work during cutover.
            # Legacy queues had no delivery bit. Newly scoped queues do.
            if acks:
                _ack_legacy_sync(user_id, generation, acks)
            return 400, ERR_INSTALL_REQUIRED
        if not generation:
            if acks:
                _ack_legacy_sync(user_id, generation, acks)
            return 409, "ERR=rotate_required|regenerate the bridge secret after draining the old queue"
        if not session:
            return 400, ERR_INSTALL_REQUIRED
        if not _claim_install(user_id, generation, install):
            return 409, ERR_INSTALL_MISMATCH
        try:
            queue, lease, _ = _load_queue_state(user_id, generation)
            if queue is None:
                return 503, "ERR=queue_unavailable"
            if fields.get("RELEASE") == "1":
                _release_session(user_id, generation, session)
                return 200, "OK\n"
            # A restarted EA can prove an exact saved result using the
            # original attachment nonce. Never trust a new terminal's
            # absence of journal entries as evidence of non-execution.
            if (lease and lease["expires"] <= time.time() and mode == "demo"
                    and fields.get("RECOVERY_SESSION") == lease["session"]):
                recovered = _parse_acks([fields.get("RECOVERY_ACK", "")])
                for cmd in queue:
                    ack = recovered.get(cmd["id"])
                    if (ack and ack[0] in _FINAL_ACKS - {"NOT_SEEN", "DUPLICATE"}
                            and _ever_delivered(cmd) and cmd.get("login") == login
                            and cmd.get("server") == server and not _outcome_for(user_id, cmd["id"])):
                        record_outcome(user_id, cmd["id"], ack[0], price=ack[1],
                                       ticket=ack[2] if len(ack) > 2 else None)
            _check_session(user_id, queue, lease, session, time.time())
        except SessionConflict as exc:
            if (str(exc).startswith("session_reconciliation_required")
                    and fields.get("EA_VERSION") in ("2.21", "2.22", "2.23", "2.23.1", "2.24", "2.25", "2.26", "2.27", "2.28", "2.29")):
                ids = [str(c["id"]) for c in queue if _ever_delivered(c)
                       and not _outcome_for(user_id, c["id"])]
                return 409, f"ERR={exc}\n" + "".join(f"RECOVER={i}\n" for i in ids)
            return 409, f"ERR={exc}"
        except user_store.StoreUnavailable:
            return 503, "ERR=queue_unavailable"
        # Publish this snapshot only once the queue CAS has accepted the session.
        st = _state_for(user_id)
        if st.get("generation") != generation or st.get("session") != session:
            st = _fresh_user_state()
        else:
            st = st.copy()
        if ("MARKET_WATCH" in fields and fields["MARKET_WATCH"] != "1") or (
                "MARKET_WATCH" not in fields and any(k in ("WATCH", "HOLD", "BAR") for k, _ in records)):
            return 400, "ERR=invalid_market_watch"
        previous = st if (login, server) == (st.get("login"), st.get("server")) else {}
        clock_now = _clock_state(fields, previous, time.time())
        offset = clock_now["utc_offset"]
        if offset is not None and offset != previous.get("utc_offset"):
            print(f"[MT5][INFO] user={user_id}: broker time is UTC{offset / 3600:+g}h")
        if "MARKET_WATCH" in fields:
            try:
                clock = int(fields["BROKER_TIME"]) if "BROKER_TIME" in fields else None
                minutes = int(fields.get("TIMEFRAME", 0))
                st["timeframe_min"] = minutes or None
                st["markets"], st["tickets"] = _market_watch(
                    records, previous, clock, minutes, offset)
            except (ValueError, OverflowError):
                return 400, "ERR=invalid_market_watch"
        else:
            st.pop("markets", None)
            st.pop("tickets", None)
        st.update(clock_now, currency=_account_currency(fields),
                  margin_mode=_margin_mode(fields), position_count=_position_count(fields))
        st["generation"] = generation
        st["session"] = session
        prior_ea_version = st.get("ea_version")
        version = fields.get("EA_VERSION", "")
        st["ea_version"] = version if re.fullmatch(r"[0-9]{1,3}\.[0-9]{2}(\.[0-9]{1,2})?", version) else None
        if st["ea_version"] and st["ea_version"] != prior_ea_version:
            print(f"[MT5][INFO] user={user_id}: EA v{st['ea_version']} connected "
                  f"(login={login or '?'} server={server or '?'} session={session})")
        st["login"] = login
        st["server"] = server
        st["mode"] = mode
        st["symbol"] = _to_bot_symbol(fields.get("SYMBOL", ""))
        st["raw_symbol"] = fields.get("SYMBOL") or st.get("raw_symbol")
        # A partial sync must not refresh old equity for the next order.
        st["account_values_current"] = "BALANCE" in fields and "EQUITY" in fields
        st["bid"] = st["ask"] = 0.0
        for src, dst in (("BID", "bid"), ("ASK", "ask"),
                         ("BALANCE", "balance"), ("EQUITY", "equity")):
            try:
                st[dst] = float(fields.get(src, st[dst]))
            except ValueError:
                if src in ("BALANCE", "EQUITY"):
                    st["account_values_current"] = False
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
                # POSITION_PROFIT — MT5's own unrealised P&L, already net of
                # swap and commission. Absent on a pre-this-field EA
                # (len(p) <= 6); None there, never guessed as zero — see
                # MT5Broker.get_positions_pnl().
                profit = float(p[6]) if len(p) > 6 and p[6] else None
            else:
                ticket = None
                side = p[0] if p else ""
                lots_s = p[1] if len(p) > 1 else "0"
                entry_s = p[2] if len(p) > 2 else "0"
                sl = tp = 0.0
                profit = None
            # first_seen_at: the moment THIS PLATFORM first observed this
            # ticket, carried forward across every later sync of the same
            # ticket — not the EA's own open time (the wire protocol has no
            # such field; a wire change to add one is out of scope here).
            # It is a close approximation (within one sync interval of the
            # real open, typically a few seconds) and is surfaced as
            # `openTime` with that honesty, not claimed as exact.
            _prev = st.get("position") or {}
            first_seen_at = (_prev.get("first_seen_at")
                             if _prev.get("ticket") == ticket else None) \
                or time.time()
            st["position"] = {
                "ticket": ticket, "side": side,
                "lots": float(lots_s or 0), "entry": float(entry_s or 0),
                "sl": sl or None, "tp": tp or None, "profit": profit,
                "first_seen_at": first_seen_at,
            }
        st["candles"] = [_candle(offset=offset, stamp=c["brokerTime"], **{
            k: c[k] for k in ("open", "high", "low", "close", "volume")}) for c in candles]
        # Replaced whole, unconditionally — including with an empty list,
        # which honestly means "the EA reported zero closed trades in its
        # window" (or is a v1 EA that never reports any). See
        # _fresh_user_state's comment: there is nothing to merge here, only
        # a most-recent snapshot to hold until the next sync overwrites it.
        rows = []
        # History stays readable while the offset is being confirmed, or on an
        # older EA. Those EAs' deals keep the broker's clock, as before.
        deal_offset = (offset if offset is not None
                       else clock_now["utc_offset_pending"]) or 0
        for p in deals:
            try:
                rows.append({
                    "positionId": p[0], "symbol": p[1], "side": p[2],
                    "lots": float(p[3]), "entry": float(p[4]) if p[4] else None,
                    "exit": float(p[5]), "net": float(p[6]),
                    "openedAt": int(p[7]) - deal_offset if p[7] else None,
                    "closedAt": int(p[8]) - deal_offset,
                    "swap": float(p[9]), "commission": float(p[10]),
                })
            except (ValueError, IndexError):
                continue
        st["deals"] = rows

        spec = fields.get("SPEC") or ""
        # Never size a new chart using the previous chart's contract.
        st.update(contract_size=None, vol_min=None, vol_step=None, vol_max=None,
                  digits=None, invalid_spec=bool(spec))
        parts = spec.split("|")
        if len(parts) == 5:
            try:
                st["contract_size"] = float(parts[0]) or None
                st["vol_min"] = float(parts[1]) or None
                st["vol_step"] = float(parts[2]) or None
                st["vol_max"] = float(parts[3]) or None
                st["digits"] = int(parts[4])
                st["invalid_spec"] = not all(
                    v and math.isfinite(v) and v > 0
                    for v in (st["contract_size"], st["vol_min"], st["vol_step"]))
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

        # NEWS=ccy|impact|minsToEvent;ccy2|impact2|mins2;... — a 2.18+ EA's
        # own high-impact-only, ±4h calendar read. Presence vs absence is
        # the signal MT5Broker.get_news_events() needs: a pre-2.18 EA never
        # sends this key at all (fields.get returns None, st["news"] stays
        # whatever st.copy() carried, i.e. None on a fresh state), while a
        # 2.18+ EA that genuinely found nothing sends the key with an empty
        # value — "checked, nothing near" is itself a usable answer, not a
        # reason to fall back to Forex Factory.
        news_raw = fields.get("NEWS")
        if news_raw is not None:
            events = []
            for news_rec in news_raw.split(";"):
                news_rec = news_rec.strip()
                if not news_rec:
                    continue
                p = news_rec.split("|")
                if len(p) != 3:
                    continue
                try:
                    events.append({"currency": p[0].strip().upper(),
                                   "impact": p[1].strip().lower() or "high",
                                   "mins_to_event": float(p[2])})
                except (ValueError, TypeError):
                    continue
            st["news"] = events

        acknowledged = _parse_acks(acks)
        now = int(time.time())
        active_login = rec.get("mt5_active_login")
        raw_symbol_now = fields.get("SYMBOL") or ""

        halted = bool(_risk_stop(user_id, st))

        def eligible(cmd):
            if cmd["line"].split("|")[1] == "OPEN" and (halted or _open_block_reason(st)):
                return False
            raw = cmd.get("symbol")
            if "markets" not in st:
                return not raw or _normalize_symbol(raw) == _normalize_symbol(raw_symbol_now)
            if raw not in st["markets"]:
                return False
            parts = cmd["line"].split("|")
            if parts[1] in ("MODIFY", "CLOSE"):
                return st["tickets"].get(parts[2], {}).get("raw_symbol") == raw
            market = st["markets"][raw]
            if (market["ambiguous"] or not _can_open(market, parts[2])
                    or not _quote_available(market)
                    or cmd.get("contract_size", market["contract_size"]) != market["contract_size"]):
                return False
            # Once delivered it may be the one that opened this position; sending
            # it again only asks the EA for its saved answer.
            if not _ever_delivered(cmd) and _symbol_held(st, market):
                return False
            # Recheck the grid at dispatch. A change of contract size or
            # volume step must never increase the risk of a queued OPEN.
            try:
                return _open_lots(market, cmd.get("requested_units")) == Decimal(parts[3])
            except (ArithmeticError, RuntimeError, ValueError):
                return False

        active_account_matches = active_login == login and rec.get("mt5_active_server") == server
        allow_dispatch = (mode == "demo" and bool(login)
                          and (rec.get("broker_kind") != "mt5" or active_account_matches))
        account_refused = False
        refused = {}

        def reconcile(queue):
            nonlocal account_refused
            for cmd in queue:
                _register_scope(user_id, generation, cmd)
            # A confirmed outcome is authoritative even when the process
            # stopped before removing this row or its queue CAS failed.
            queue = [cmd for cmd in queue if not _outcome_for(user_id, cmd["id"])]
            account_refused = any(
                (_ever_delivered(cmd) and acknowledged.get(cmd["id"], (None,))[0]
                 in ("MT5_ACCOUNT_REFUSED", "UNCERTAIN"))
                or (not cmd.get("refused") and (cmd.get("login") != login
                    or cmd.get("server") != server))
                for cmd in queue)
            result = []
            refused.clear()
            for cmd in queue:
                command_id = cmd["id"]
                if _ever_delivered(cmd) and command_id in acknowledged:
                    ack = acknowledged[command_id]
                    refused[command_id] = ack[:2]
                    if ack[0] == "UNCERTAIN":
                        result.append({**cmd, "refused": "UNCERTAIN"})
                        continue
                    if ack[0] in ("WRONG_SYMBOL", "WRONG_POSITION"):
                        # Only told us THIS chart's _Symbol doesn't match —
                        # not that the command itself is wrong. Keep its
                        # delivery history and allow the same lease holder
                        # to receive it again if the chart matches.
                        result.append({**cmd, "delivered": False, "ever_delivered": True})
                        continue
                    # Any other ack (FILLED/CLOSED/PARTIAL/REJECTED/
                    # DUPLICATE/MT5_ACCOUNT_REFUSED/NOT_SEEN/...) is a
                    # genuine, EA-confirmed outcome — dropped from the
                    # queue (fall through with no append). Recorded
                    # UNCONDITIONALLY here, not deferred until after
                    # _cas_queue commits — see record_outcome's own
                    # docstring for why that is what makes this survive a
                    # lost CAS confirmation (Codex round 7's 2nd finding).
                    if len(ack) > 2:
                        record_outcome(user_id, command_id, ack[0], price=ack[1], ticket=ack[2])
                    elif ack[1]:
                        record_outcome(user_id, command_id, ack[0], price=ack[1])
                    else:
                        record_outcome(user_id, command_id, ack[0])
                    continue
                expires = _cmd_expires_at(cmd["line"])
                if (not _ever_delivered(cmd) and not cmd.get("refused")
                        and (expires is None or now > expires)):
                    refused[command_id] = ("EXPIRED", 0)
                    # Never delivered at all — provably never reached the
                    # EA, so this id's fate is fully known. Safe to record.
                    record_outcome(user_id, command_id, "EXPIRED")
                    continue
                if not allow_dispatch or account_refused:
                    refused[command_id] = ("MT5_ACCOUNT_REFUSED", 0)
                    account_refused = True
                    if _ever_delivered(cmd):
                        # Codex round 7's 1st finding: this synthetic
                        # refusal can fire on a command ALREADY delivered
                        # in an earlier sync, whose real outcome at the EA
                        # may still be an executed fill with its ack lost.
                        # NOT recorded as an outcome — the id must keep
                        # being handed back by _stable_command_id, never
                        # replaced, until something authoritative (an ack,
                        # or an EA-confirmed NOT_SEEN) resolves it.
                        result.append({**cmd, "refused": "MT5_ACCOUNT_REFUSED"})
                    else:
                        # Codex round 8's 3rd finding: NEVER delivered —
                        # this id provably never reached the EA, so it
                        # cannot have executed. Unlike the delivered case,
                        # leaving it in the queue "refused" forever would
                        # violate invariant 3 (a command that can never be
                        # delivered must not block future orders): it is
                        # excluded from the EXPIRED branch above once
                        # marked refused, never gets a CHECK= (that
                        # requires delivered=True), and _stable_command_id
                        # would keep handing its id back for a retry that
                        # then has NOWHERE to go — _append_if_absent sees
                        # the id already "in queue" and reports QUEUED for
                        # an order that will never be sent. Safe to record
                        # and drop, same as EXPIRED.
                        record_outcome(user_id, command_id, "MT5_ACCOUNT_REFUSED")
                    continue
                if ((cmd.get("engine_order") and rec.get("active") is False)
                        or _queued_open_stopped(user_id, cmd)):
                    refused[command_id] = ("STOP_REQUESTED", 0)
                    if _ever_delivered(cmd):
                        # Same reasoning as the delivered MT5_ACCOUNT_
                        # REFUSED case just above.
                        result.append({**cmd, "refused": "STOP_REQUESTED"})
                    else:
                        # Same reasoning as the undelivered MT5_ACCOUNT_
                        # REFUSED case just above.
                        record_outcome(user_id, command_id, "STOP_REQUESTED")
                    continue
                # A delivered command that is simply expired with no ack at
                # all is NOT treated as resolved here — Codex round 5: the
                # EA may have executed it and only the ACK was lost, so
                # mere expiry can never be read as "never seen". It stays
                # queued and keeps blocking _require_empty_queue (secret
                # regeneration) until something authoritative resolves it:
                # either the EA's own explicit NOT_SEEN ack (sent only when
                # its shared, terminal-wide Handled/in-flight state proves
                # it never received or started this command — see
                # ApexBridge.mq5's CHECK= handling), or an operator
                # reconciling it by hand against the EA-reported
                # positions/deal history keyed on the command id. NOT_SEEN
                # arriving as an ack is handled by the generic branch above
                # (acknowledged.get(...) at the top of this loop) exactly
                # like any other terminal ack — no special case needed here.
                if cmd["id"] < _NEW_ID_BASE or cmd.get("refused") or expires is None or now > expires:
                    result.append(cmd)
                    continue
                if not eligible(cmd) or _modify_waits(cmd, result, now):
                    result.append(cmd)
                    continue
                result.append({**cmd, "delivered": True, "ever_delivered": True})
            return result

        try:
            queue, saved = _cas_queue(user_id, reconcile, generation, session=session)
        except SessionConflict as exc:
            return 409, f"ERR={exc}"
        except user_store.StoreUnavailable:
            return 503, "ERR=queue_unavailable"
        if not saved:
            return 503, "ERR=queue_unavailable"
        st["last_sync"] = time.time()
        st["commands"] = queue
        st["acks"] = {**st["acks"], **refused}
        _by_user[user_id] = st
        # No deferred release here: record_outcome() inside reconcile()
        # already wrote every resolved command's outcome unconditionally,
        # independent of whether THIS _cas_queue attempt is the one that
        # ends up committing — see its docstring. _stable_command_id()
        # reads those records directly the next time this intent's id is
        # asked for, rather than this function maintaining its own
        # "what to release" list that could itself be lost the same way.
        current = user_store.load(user_id)
        if current.get("mt5_generation") != generation:
            return 403, "ERR=bad secret"
        # Before any CMD: a 2.26+ EA refuses OPEN unless this reply says HALTED=0.
        out = f"OK\nHALTED={int(halted)}\n"
        for raw, market in st.get("markets", {}).items():
            if time.time() - market["requested"] < _BARS_REQUEST_S:
                out += f"BARS={raw}\n"
        if allow_dispatch and not account_refused:
            try:
                _, confirmed_lease, _ = _load_queue_state(user_id, generation)
            except user_store.StoreUnavailable:
                return 503, "ERR=queue_unavailable"
            response_time = time.time()
            if (not confirmed_lease or confirmed_lease["session"] != session
                    or confirmed_lease["expires"] <= response_time):
                return 409, "ERR=session_conflict|session lease is no longer current"
            now = int(response_time)
            out += "".join(f"CMD={cmd['line']}\n" for cmd in queue
                           if cmd["id"] >= _NEW_ID_BASE
                           and cmd.get("delivered") and not cmd.get("refused")
                           and not _outcome_for(user_id, cmd["id"])
                           and cmd.get("login") == login
                           and cmd.get("server") == server
                           and eligible(cmd)
                           and (_cmd_expires_at(cmd["line"]) or 0) >= now
                           and not _queued_open_stopped(user_id, cmd))
            # Only for commands that can no longer be (re)delivered — a
            # purely time-based test, never "refused" on its own. Codex
            # round 6: sending CHECK= for a command that is merely marked
            # refused (UNCERTAIN, in particular) but not yet expired asks
            # the EA to resolve an id that may still be genuinely in
            # flight or about to be (re)sent — exactly the race that let
            # a premature NOT_SEEN drop a command the EA could still have
            # executed. Once a command IS expired, it is no longer
            # eligible for the CMD= filter above either way (the `>= now`
            # check), so asking about it here can never race a delivery.
            out += "".join(f"CHECK={cmd['id']}\n" for cmd in queue
                           if _ever_delivered(cmd) and not _outcome_for(user_id, cmd["id"])
                           and cmd.get("login") == login and cmd.get("server") == server
                           and (_cmd_expires_at(cmd["line"]) or 0) < now)
        unsafe = not allow_dispatch or account_refused
    if unsafe and current.get("broker_kind") == "mt5":
        from apex.platform import automation
        automation.stop_for_mt5_account(user_id, generation)
        return 409, "ERR=MT5_ACCOUNT_REFUSED|automation stopped: a matching DEMO account is required"
    return 200, out


_FINAL_ACKS = {"FILLED", "CLOSED", "MODIFIED", "PARTIAL", "REJECTED", "EXPIRED",
               "INVALID_VOLUME", "MT5_ACCOUNT_REFUSED", "DUPLICATE", "NOT_SEEN"}


def _parse_acks(acks):
    result = {}
    for ack in acks:
        fields = ack.split("|")
        if len(fields) not in (3, 4):
            continue
        try:
            parsed = (fields[1], float(fields[2]))
            if (not math.isfinite(parsed[1]) or parsed[1] < 0
                    or fields[1] not in _FINAL_ACKS | {"UNCERTAIN", "WRONG_SYMBOL", "WRONG_POSITION"}):
                continue
            if len(fields) == 4:
                if not (fields[3].isascii() and fields[3].isdigit()):
                    continue
                parsed += (fields[3],)
            result[int(fields[0])] = parsed
        except ValueError:
            continue
    return result


def _ack_legacy_sync(user_id, generation, acks):
    # A legacy client cannot authenticate as a bound 2.14 installation.
    # Its ACKs are valid only against the old, unscoped queue.
    if generation:
        return
    acknowledged = _parse_acks(acks)
    _cas_queue(user_id, lambda queue: [
        cmd for cmd in queue if cmd["id"] not in acknowledged], "")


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
        self.engine_account = getattr(user_cfg, "BROKER_KIND", None) == "mt5"
        rec = user_store.load(self.user_id)
        self.generation = rec.get("mt5_generation")
        self.login = rec.get("mt5_active_login")
        self.server = rec.get("mt5_active_server")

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
        symbols = self.list_symbols()
        return symbols[0] if len(symbols) == 1 else None

    def position_reported(self):
        positions = list(_positions(self._state()))
        return positions[0] if len(positions) == 1 else None

    def is_connected(self):
        return is_connected(self.user_id)

    def open_block_reason(self):
        """Why no new trade may open on this account, or None. Closing and
        changing stops never depend on it."""
        return open_block_reason(self.user_id)

    def _check_symbol(self, instrument):
        return _market(self._state(), instrument)

    def get_bid_ask(self, instrument=None):
        bid, ask, _ = self.get_quote(instrument)
        return bid, ask

    def get_price(self, instrument=None):
        bid, ask = self.get_bid_ask(instrument)
        return round((bid + ask) / 2, 6)

    def get_quote(self, instrument=None):
        """Read prices and tick time from one snapshot, even during a resync."""
        st = self._state()
        if time.time() - st["last_sync"] > STALE_AFTER:
            raise RuntimeError("MT5 bridge offline — check ApexBridge")
        market = _market(st, instrument)
        if not _quote_available(market) or not math.isfinite(market["ask"]):
            raise RuntimeError("MT5 quote unavailable")
        return market["bid"], market["ask"], market.get("tick_at", st["last_sync"])

    def min_units(self, instrument=None):
        """The broker's real minimum order size for `instrument`, in units —
        same contract as CtraderBroker.min_units: returns None when the
        real minimum cannot be confirmed, so callers fall back to
        forex.min_units()'s generic per-class guess rather than treating
        "unknown" as "no minimum".

        """
        try:
            st = self._check_symbol(instrument)
        except Exception as e:
            print(f"[MT5:{self.user_id}] min_units({instrument}) unavailable: {e}")
            return None
        vol_min = st.get("vol_min")
        if not vol_min or not st.get("vol_step") or st.get("invalid_spec"):
            return None
        # Legacy SPEC callers ask for the published minimum. Market Watch
        # previews need the smallest executable size on the symbol grid.
        if "trade_mode" not in st:
            return float(Decimal(str(vol_min)) * Decimal(str(_contract_size(st))))
        step = Decimal(str(st["vol_step"]))
        minimum = (Decimal(str(vol_min)) / step).to_integral_value(rounding=ROUND_CEILING) * step
        if st.get("vol_max") and minimum > Decimal(str(st["vol_max"])):
            return None
        return float(minimum * Decimal(str(_contract_size(st))))

    def get_news_events(self):
        """The EA's own current high-impact-calendar read, already
        normalized to news.py's canonical event shape (via
        news.from_mt5_events()), or None when this EA has never reported
        one — a pre-2.18 EA, or no MqlCalendarEvent data for this broker
        yet. None is load-bearing: the caller (the per-user news_mt5_calendar
        guard in user_loop.py) falls back to the free Forex Factory feed
        only on None, never on an empty list — a genuinely empty calendar
        read is a real answer, not a reason to fall back.

        Does not call self._fresh() / self._check_symbol(): a stale or
        symbol-mismatched sync is a reason to distrust price/position reads,
        not the calendar, which is account-wide rather than per-symbol and
        is still useful to the guard even a few ticks old — the news guard
        already tolerates exactly this kind of staleness from the Forex
        Factory feed (fetched at most every 30 minutes)."""
        try:
            st = self._state()
        except Exception as e:
            print(f"[MT5:{self.user_id}] get_news_events unavailable: {e}")
            return None
        raw = st.get("news")
        if raw is None:
            return None
        from apex import news
        return news.from_mt5_events(raw, reference_ts=st.get("last_sync") or None)

    def get_candles(self, instrument=None, interval=None, limit=None, to_ts=None):
        self._fresh()
        with _lock:
            state = _state_for(self.user_id)
            market = _market(state, instrument)
            if "markets" in state:
                market["requested"] = time.time()
        if to_ts is not None:
            # The EA has no concept of "as of an earlier time" — it only
            # ever streams its current CandleCount-wide live window. Serving
            # that window as if it were the anchored read asked for would be
            # a silent wrong answer, not a best effort; refuse instead.
            raise RuntimeError(
                "MT5 bridge: historical/anchored candle reads are not "
                "supported — the EA only reports its live window")
        want_min = _interval_minutes(interval)
        have_min = state.get("timeframe_min")
        if want_min is not None and have_min is not None and want_min != have_min:
            raise RuntimeError(
                f"MT5 bridge: requested {interval} candles but the EA is "
                f"configured for a {have_min}-minute chart")
        candles = list(market["candles"])
        if not candles:
            raise RuntimeError("MT5 bridge: no candle data received from the EA yet")
        if _window_stale(market, have_min, time.time()):
            raise RuntimeError("MT5 bridge: a bar has closed since the last candles arrived. "
                               "Waiting for fresh candles from the EA")
        return candles[-(limit or cfg.CANDLES):]

    def list_symbols(self):
        self._fresh()
        st = self._state()
        if "markets" in st:
            return [m["symbol"] for m in st["markets"].values() if m["trade_mode"] != 3]
        return [st["symbol"]] if st["symbol"] else []

    def get_balance(self):
        if cfg.PAPER_TRADING:
            return cfg.PAPER_BALANCE
        self._fresh()
        return self._state()["balance"]

    def get_all_positions(self):
        return self._position_rows()

    def _position_rows(self, instrument=None):
        if cfg.PAPER_TRADING:
            return []
        self._fresh()
        st = self._state()
        rows = []
        for pos in _positions(st):
            market = _position_market(st, pos)
            if (instrument is not None and instrument != pos.get("raw_symbol")
                    and _normalize_symbol(instrument) != _normalize_symbol(market["symbol"])):
                continue
            rows.append({
                "symbol": market["symbol"], "side": pos["side"],
                "units": (None if "markets" in st and not market.get("contract_size")
                          else round(pos["lots"] * _contract_size(market), 8)),
                "entryPrice": pos["entry"] or None,
                "stopLoss": pos.get("sl"), "takeProfit": pos.get("tp"),
                "positionId": pos.get("ticket"), "openTime": pos.get("first_seen_at"),
            })
        return rows

    def mt5_order_units(self, units, instrument=None):
        self._fresh()
        issue = _currency_issue(self._state())
        if issue:
            raise RuntimeError(f"MT5: {issue}")
        st = self._check_symbol(instrument)
        return float(_open_lots(st, units) * Decimal(str(_contract_size(st))))

    def order_units(self, instrument, units):
        """Use the same volume grid in platform risk previews and execution."""
        return self.mt5_order_units(units, instrument)

    def floating_loss(self):
        self._fresh()
        st = self._state()
        balance, equity = st["balance"], st["equity"]
        if not (st.get("account_values_current") and math.isfinite(balance)
                and balance > 0 and math.isfinite(equity)):
            raise RuntimeError("MT5 bridge: invalid account equity")
        return min(0.0, equity - balance)

    def get_positions_pnl(self):
        """MT5's own per-position unrealized P&L (already net of swap and
        commission, since POSITION_PROFIT nets them), read from the EA's own
        POSITION= line — mirrors CtraderBroker.get_positions_pnl's contract:
        {positionId(str): net_pnl_float}, and omits a position whose profit
        this EA build hasn't reported yet (a pre-2.19 EA) rather than
        guessing it as zero.
        """
        if cfg.PAPER_TRADING:
            return {}
        self._fresh()
        st = self._state()
        return {str(p["ticket"]): float(p["profit"]) for p in _positions(st)
                if p.get("ticket") is not None and p.get("profit") is not None}

    def get_open_position(self, instrument=None):
        for row in self._position_rows(instrument):
            return {**row, "instrument": row["symbol"], "sl": row["stopLoss"],
                    "tp": row["takeProfit"]}
        return None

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
            market = st.get("markets", {}).get(d["symbol"])
            row = _mt5_deal_row(d, _contract_size(market) if market else contract)
            pos_id = row["positionId"]
            # A position closed in several tranches reports one DEAL= line
            # per tranche, all sharing the same position id — merge them
            # instead of letting the later tranche overwrite the earlier
            # one. See _merge_mt5_close_row.
            out[pos_id] = (_merge_mt5_close_row(out[pos_id], row)
                          if pos_id in out else row)
        return {"ok": True, "deals": out}

    def get_closed_deal_pnl(self, position_id, lookback_ms=None):
        """MT5 analogue of CtraderBroker.get_closed_deal_pnl — same return
        shape (netPnl/grossPnl/swap/commissionUsd/exitPrice/entryPrice/
        closedAt), sourced from the EA's own DEAL= history (already
        carries swap and commission, see BuildDealHistory() in
        ApexBridge.mq5) instead of a broker RPC. Never raises; returns
        None so callers fall back to their own estimate, same contract as
        the cTrader side.

        `lookback_ms` narrows the match to deals closed within that many
        milliseconds of now, mirroring the cTrader window; omitted, it
        searches the EA's whole reported HistoryDays window (st["deals"]
        is already bounded by that, server-side there is nothing wider
        to accidentally match).
        """
        if cfg.PAPER_TRADING:
            return None
        try:
            st = self._state()
        except Exception as e:
            print(f"[MT5:{self.user_id}] get_closed_deal_pnl lookup failed: {e}")
            return None
        contract = _contract_size(st)
        cutoff = (time.time() - lookback_ms / 1000.0) if lookback_ms else None
        best = None
        for d in st["deals"]:
            if str(d.get("positionId")) != str(position_id):
                continue
            if cutoff is not None and (d.get("closedAt") or 0) < cutoff:
                continue
            market = st.get("markets", {}).get(d["symbol"])
            row = _mt5_deal_row(d, _contract_size(market) if market else contract)
            best = _merge_mt5_close_row(best, row) if best else row
        return best

    def decision_result(self, intent_id):
        return read_decision(self.user_id, intent_id)[1]

    def close_pending(self, ticket):
        queue, _ = _load_durable_queue(self.user_id, self.generation)
        if queue is None:
            raise user_store.StoreUnavailable("MT5 command queue unavailable")
        target = ["CLOSE", str(ticket), self.login, self.server]
        return any(_decision_terms(cmd) == target
                   and not _outcome_for(self.user_id, cmd["id"]) for cmd in queue)

    def _auto_close_intent(self, st, ticket):
        account = [st["generation"], st["login"], st["server"], ticket]
        target = hashlib.sha256(json.dumps(account).encode()).hexdigest()
        intent = f"auto-close:{target}"
        while True:
            key = _decision_key(self.user_id, intent)
            cmd_id = _store.read_raw(key)
            outcome_key = _outcome_key(self.user_id, cmd_id) if cmd_id else None
            raw = _store.read_raw(outcome_key) if outcome_key else None
            if raw is None:
                return intent, None
            outcome = json.loads(raw)
            status = outcome["status"]
            if status == "CLOSED" or st["last_sync"] < outcome["confirmedAt"]:
                return intent, {"status": status, "orderId": int(cmd_id), "replayed": True}
            # The post-outcome account snapshot still shows this exact
            # ticket. Its remaining volume is now a new close decision.
            intent = f"auto-close:{target}:{cmd_id}"

    def close_position(self, instrument=None, client_order_id=None, *, intent_id=None,
                       expected_ticket=None, expected_account=None, automated=False):
        return self.place_order("CLOSE", 0, instrument, client_order_id=client_order_id,
                                intent_id=intent_id, expected_ticket=expected_ticket,
                                expected_account=expected_account, automated=automated)

    def close_position_by_id(self, position_id, *, request_id=None, expected_account=None):
        """CtraderBroker's own interface, mirrored for the web platform's
        manual close route (apex/platform/position_close.py): close ONE
        position by ticket and return a result dict — never raise for an
        expected outcome (unknown ticket, already a close in flight) — the
        same contract close_position_by_id already has on cTrader.

        Match the exact ticket across the account and recheck it under
        the queue lock before enqueueing the close.
        Returns QUEUED, never FILLED — there is no synchronous close
        RPC, only an EA sync cycle; the caller must treat QUEUED as
        pending, not closed.

        `expected_account` is the (generation, login, server) the caller
        believed was active when it read the position it is now closing —
        the same convention apex/user_loop.py's force_close/_mt5_close_args
        already uses for a chat-confirmed close. _enqueue_order enforces it
        against the CURRENT bound account, so a broker/account switch that
        happened between the caller's read and this call is refused
        (MT5_CLOSE_TARGET_CHANGED) rather than silently closing whatever
        position now happens to hold this ticket number.

        `request_id` keys the command id to the CALLER's own close request,
        not to the bare ticket — two different close requests against the
        same ticket (e.g. a first attempt that reached a terminal outcome,
        then a later, separate request after reconnecting) get different
        command ids, while retries of the SAME request (same request_id)
        stay idempotent. Falls back to the ticket alone only for callers
        that don't have a request id of their own.
        """
        ticket = str(position_id)
        positions = self.get_all_positions()
        match = next((p for p in positions if str(p.get("positionId")) == ticket), None)
        if match is None:
            # Nothing to close, and a ticket is never reused.
            return {"status": "ALREADY_CLOSED",
                    "sentence": "This position is no longer open."}
        cmd_key = f"close-{ticket}-{request_id}" if request_id else f"close-{ticket}"
        try:
            result = self.close_position(
                match["symbol"], client_order_id=cmd_key,
                intent_id=cmd_key, expected_ticket=ticket,
                expected_account=expected_account)
        except RuntimeError as e:
            msg = str(e)
            if "MT5_CLOSE_PENDING" in msg:
                return {"status": "REJECTED",
                        "sentence": "A close for this position is already "
                                    "queued — wait for the EA to confirm it "
                                    "before retrying."}
            if "no longer matches the position ticket" in msg:
                return {"status": "ALREADY_CLOSED",
                        "sentence": "This position no longer matches what "
                                    "the EA is reporting — it may already "
                                    "be closed."}
            if "MT5_CLOSE_TARGET_CHANGED" in msg:
                return {"status": "REJECTED",
                        "sentence": "The active MT5 account changed since "
                                    "this position was read — nothing was "
                                    "sent. Refresh and try again."}
            raise
        status = str((result or {}).get("status") or "").upper()
        if status and status != "QUEUED":
            # decision_result's own replay of an already-resolved intent (or
            # any other terminal ack) must be reported as what it actually
            # is — FILLED, REJECTED, STOP_REQUESTED, MT5_ACCOUNT_REFUSED,
            # NOT_SEEN, whatever the record holds — never papered over as a
            # fresh QUEUED just because this call happened to reach a
            # terminal result instead of a new queue append.
            return result
        return {"status": "QUEUED",
                "sentence": "Close sent — waiting for the EA to confirm it.",
                "orderId": result.get("orderId")}

    def amend_sltp(self, position_id, sl=None, tp=None, instrument=None):
        """MT5 analogue of CtraderBroker.amend_sltp — same contract: BOTH
        sl and tp are always written (an amend REPLACES the pair; passing
        only one would clear the other, see CtraderBroker.amend_sltp's own
        docstring for why every caller already passes both).

        Fail-soft like the cTrader side: never raises into the loop, a
        failure just leaves the existing stop attached.

        UNLIKE cTrader's synchronous RPC, this can only ever confirm the
        command reached the durable queue — not that the EA applied it.
        Returning True here means "queued for the next sync", the same
        honesty `place_order`'s QUEUED status already has; the eventual
        MODIFIED/REJECTED ack resolves the same way an OPEN/CLOSE's does,
        through reconcile()'s generic terminal-ack handling. A caller
        needing proof of application has none today, same as it has none
        for whether an OPEN actually filled before the next sync answers.
        """
        try:
            ticket = str(int(position_id))
        except (TypeError, ValueError):
            print(f"[MT5:{self.user_id}] amend_sltp: invalid ticket {position_id!r}")
            return False
        try:
            sl_v = float(sl) if sl is not None else 0.0
            tp_v = float(tp) if tp is not None else 0.0
            if not all(math.isfinite(v) and v >= 0 for v in (sl_v, tp_v)):
                return False
        except (TypeError, ValueError):
            print(f"[MT5:{self.user_id}] amend_sltp: invalid sl/tp sl={sl!r} tp={tp!r}")
            return False
        expires_at = int(time.time()) + COMMAND_TTL_S
        try:
            with _lock:
                # NOT self._state() — see _enqueue_order's own note; this
                # block already holds _lock and Lock is not reentrant.
                st = _state_for(self.user_id)
                login = st.get("login")
                server = st.get("server")
                generation = st.get("generation")
                rec = user_store.load(self.user_id)
                if (not generation or generation != rec.get("mt5_generation")
                        or st.get("mode") != "demo" or not login or not server
                        or time.time() - st["last_sync"] > STALE_AFTER):
                    print(f"[MT5:{self.user_id}] amend_sltp refused: "
                          f"account not in a fresh, bound DEMO state")
                    return False
                sym_for_ea = st.get("raw_symbol") or st.get("symbol") or ""
                if "tickets" in st:
                    if self.engine_account and (generation, login, server) != (
                            self.generation, self.login, self.server):
                        return False
                    if rec.get("broker_kind") == "mt5" and (login, server) != (
                            rec.get("mt5_active_login"), rec.get("mt5_active_server")):
                        return False
                    sym_for_ea = st["tickets"].get(ticket, {}).get("raw_symbol")
                    if sym_for_ea not in st["markets"]:
                        return False
                    symbol = st["markets"][sym_for_ea]["symbol"]
                    if (instrument and instrument != sym_for_ea
                            and _normalize_symbol(instrument) != _normalize_symbol(symbol)):
                        return False
                cmd_id = _new_command_id()
                terms = st["markets"][sym_for_ea] if "tickets" in st else st
                try:
                    sl_text, tp_text = _price(sl_v, terms), _price(tp_v, terms)
                except RuntimeError as exc:
                    print(f"[MT5:{self.user_id}] amend_sltp refused: {exc}")
                    return False
                line = (f"{cmd_id}|MODIFY|{ticket}|{sl_text}|{tp_text}|"
                        f"{login}|{server}|{expires_at}")
                new_cmd = {"id": cmd_id, "line": line, "login": login,
                           "server": server, "symbol": sym_for_ea,
                           "engine_order": self.engine_account}

                def _replace_modify(cur, _cmd=new_cmd, _ticket=ticket):
                    nonlocal cmd_id
                    # A lost CAS response or repeated tick must preserve the
                    # delivered ID and expiry, including after process restart.
                    # Only a stop the EA has never been given may be replaced. One
                    # that was delivered may already be applied, so it stays until
                    # it is answered, and _modify_waits() holds the new one back.
                    target = (_ticket, login, server)
                    kept = [c for c in cur if _modify_target(c) != target
                            or _ever_delivered(c)]
                    for old in cur:
                        if (_decision_terms(old) == _decision_terms(_cmd)
                                and old.get("symbol") == _cmd["symbol"]
                                and not _outcome_for(self.user_id, old["id"])):
                            cmd_id = old["id"]
                            return [c for c in cur if c is old or c in kept]
                    ahead = [_cmd_expires_at(c["line"]) or 0 for c in kept
                             if _modify_target(c) == target and _may_still_run(c, time.time())]
                    if ahead:
                        # Its own time starts when it can first be delivered.
                        until = max(ahead) + COMMAND_TTL_S
                        _cmd = {**_cmd, "line": f"{_cmd['line'].rsplit('|', 1)[0]}|{until}"}
                    cmd_id = _cmd["id"]
                    _register_scope(self.user_id, generation, _cmd)
                    return kept + [_cmd]

                new_list, ok = _cas_queue(self.user_id, _replace_modify, generation)
                if not ok:
                    print(f"[MT5:{self.user_id}] amend_sltp: could not confirm "
                          f"the modify command was saved")
                    return False
                st["commands"] = new_list
        except user_store.StoreUnavailable as e:
            print(f"[MT5:{self.user_id}] amend_sltp failed: {e}")
            return False
        print(f"[MT5:{self.user_id}] queued SL/TP modify {cmd_id} ticket={ticket} "
              f"sl={sl_v:.5f} tp={tp_v:.5f}")
        return True

    def place_order(self, side, units, instrument=None, sl=None, tp=None,
                     client_order_id=None, *, intent_id=None, expected_ticket=None,
                     expected_account=None, automated=False):
        # Engine opens pass their stable decision as both client_order_id
        # and intent_id. Only intent_id drives durable replay because
        # a caller's own id (apex.ledger's time-bucketed rid) still
        # changes once its dedup window elapses, so using it directly
        # could not survive a retry authorized after that window. The id
        # actually used now comes from _stable_command_id(), keyed on the
        # order's own time-independent parameters (see _open_intent_key /
        # _close_intent_key below) and persisted durably until a
        # record_outcome() call marks it resolved (see _stable_command_id).
        if cfg.PAPER_TRADING:
            print(f"[PAPER][MT5] {side} {units} {instrument} (not sent to EA)")
            return {"orderId": "PAPER_" + str(int(time.time() * 1000)), "status": "FILLED"}
        from apex.platform import mt5_transition

        with mt5_transition.hold(self.user_id):
            if intent_id is not None:
                previous = self.decision_result(intent_id)
                if previous is not None:
                    return previous
            return self._enqueue_order(side, units, instrument, sl, tp, intent_id,
                                       expected_ticket, expected_account, automated)

    def _enqueue_order(self, side, units, instrument, sl, tp, intent_id=None,
                       expected_ticket=None, expected_account=None, automated=False):
        self._check_symbol(instrument)
        expires_at = int(time.time()) + COMMAND_TTL_S
        with _lock:
            # NOT self._state() — that takes _lock itself, and this block
            # already holds it. threading.Lock is not reentrant, so that
            # would deadlock the very first live order every time.
            st = _state_for(self.user_id)
            login = st.get("login")
            server = st.get("server")
            generation = st.get("generation")
            rec = user_store.load(self.user_id)
            if (not generation or generation != rec.get("mt5_generation")
                    or st.get("mode") != "demo" or not login or not server
                    or time.time() - st["last_sync"] > STALE_AFTER):
                raise RuntimeError("MT5_ACCOUNT_REFUSED: a fresh DEMO account is required")
            if expected_account is not None and (
                    rec.get("broker_kind") != "mt5"
                    or expected_account != (generation, login, server)
                    or login != rec.get("mt5_active_login")
                    or server != rec.get("mt5_active_server")):
                raise RuntimeError("MT5_CLOSE_TARGET_CHANGED")
            if self.engine_account and (not rec.get("active")
                    or rec.get("broker_kind") != "mt5"
                    or generation != self.generation or login != self.login
                    or login != rec.get("mt5_active_login")
                    or server != rec.get("mt5_active_server")):
                raise RuntimeError("MT5_ACCOUNT_REFUSED: automation account changed or stopped")
            # The EA's own raw symbol at command-creation time — embedded on
            # EVERY command (OPEN and CLOSE alike) as queue metadata, not
            # just in the OPEN line, so delivery can be filtered by symbol
            # the same way it already is by login/server. See the
            # symbol-scoped CMD= filter in _sync_account's reconcile().
            market = _market(st, instrument)
            sym_for_ea = market.get("raw_symbol") or market.get("symbol") or ""
            if side == "CLOSE":
                # Never turn an unknown position into a wildcard close.
                pos = st.get("position") or {}
                if "tickets" in st:
                    matches = [p for p in _positions(st) if p["raw_symbol"] == sym_for_ea
                               and (expected_ticket is None or p["ticket"] == str(expected_ticket))]
                    if len(matches) != 1:
                        raise RuntimeError("MT5 close decision no longer matches the position ticket")
                    pos = matches[0]
                ticket = pos.get("ticket") or ""
                if not ticket:
                    raise RuntimeError("MT5 close requires a known position ticket")
                if expected_ticket is not None and str(ticket) != str(expected_ticket):
                    raise RuntimeError("MT5 close decision no longer matches the position ticket")
                if automated:
                    intent_id, previous = self._auto_close_intent(st, ticket)
                    if previous is not None:
                        return previous
                intent_key = _close_intent_key(self.user_id, ticket)
                cmd_id = _stable_command_id(
                    self.user_id, intent_id if intent_id is not None else intent_key,
                    durable_decision=intent_id is not None)
                line = f"{cmd_id}|CLOSE|{ticket}|{login}|{server}|{expires_at}"
            else:
                if self.engine_account and _open_stopped(self.user_id, instrument):
                    raise RuntimeError("STOP_REQUESTED")
                blocked = _open_block_reason(st)
                if blocked:
                    raise RuntimeError(f"MT5_OPEN_PAUSED: {blocked}")
                stopped = _risk_stop(self.user_id, st)
                if stopped:
                    raise RuntimeError(f"RISK_HALTED: {stopped[1]}")
                if side not in ("BUY", "SELL") or not all(
                        math.isfinite(float(v)) and float(v) >= 0 for v in (sl or 0, tp or 0)):
                    raise RuntimeError("MT5 invalid order terms")
                if _symbol_held(st, market):
                    raise RuntimeError("MT5_OPEN_PAUSED: this instrument already has an open "
                                       "position. New trades are paused on it until it closes")
                if "markets" in st and not _quote_available(market):
                    raise RuntimeError("MT5 quote unavailable")
                if not _can_open(market, side):
                    raise RuntimeError("MT5 symbol does not allow this order direction")
                lots = _open_lots(market, units)
                precision = max(2, -lots.as_tuple().exponent)
                # Bind to the exact broker name, including any suffix.
                intent_key = _open_intent_key(self.user_id, side, units, instrument, sl, tp)
                cmd_id = _stable_command_id(
                    self.user_id, intent_id if intent_id is not None else intent_key,
                    durable_decision=intent_id is not None)
                line = (f"{cmd_id}|OPEN|{side}|{lots:.{precision}f}|"
                        f"{_price(sl, market)}|{_price(tp, market)}|"
                        f"{sym_for_ea}|{login}|{server}|{expires_at}")
            new_cmd = {"id": cmd_id, "line": line, "login": login,
                       "server": server, "symbol": sym_for_ea,
                       "intent_key": intent_key, "decision_id": intent_id,
                       "contract_size": market.get("contract_size"),
                       "requested_units": units, "requested_sl": sl, "requested_tp": tp,
                       "engine_order": self.engine_account}
            if intent_id is not None:
                new_cmd = _remember_decision(self.user_id, intent_id, generation, new_cmd)

            _register_scope(self.user_id, generation, new_cmd)

            def _append_if_absent(cur, _id=cmd_id, _cmd=new_cmd):
                # Guards against _cas_queue's OWN retry loop duplicating
                # this append: if the first CAS attempt actually wrote the
                # new list but its CONFIRMATION was lost (so _cas_queue
                # retries), the re-read `cur` already contains this id —
                # appending again would queue, and risk executing, the same
                # order twice. A caller-level retry of the SAME intent —
                # even long after any caller-side dedup window has
                # expired — hits this same guard on its own first
                # attempt, for the same reason: _stable_command_id() makes
                # cmd_id identical across every retry of one intent, not
                # just within one process's CAS loop.
                if _outcome_for(self.user_id, _id):
                    raise user_store.StoreUnavailable("MT5 command resolved during enqueue")
                for existing in cur:
                    if existing.get("id") != _id:
                        continue
                    if (existing.get("decision_id") != _cmd.get("decision_id")
                            or existing.get("intent_key") != _cmd.get("intent_key")
                            or _decision_terms(existing) != _decision_terms(_cmd)):
                        raise user_store.StoreUnavailable("MT5 command ID collision in queue")
                    return cur
                if side == "CLOSE":
                    for existing in cur:
                        if (_decision_terms(existing) == ["CLOSE", str(ticket), login, server]
                                and not _outcome_for(self.user_id, existing["id"])):
                            raise RuntimeError("MT5_CLOSE_PENDING: this ticket already has an unresolved close")
                return cur + [_cmd]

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
            new_list, ok = _cas_queue(self.user_id, _append_if_absent, generation)
            if not ok:
                raise RuntimeError(
                    "MT5 bridge: could not confirm this order was saved — "
                    "refusing to report it as queued")
            st["commands"] = new_list
        print(f"[MT5:{self.user_id}] queued command {cmd_id}")
        return {"orderId": cmd_id, "status": "QUEUED"}
