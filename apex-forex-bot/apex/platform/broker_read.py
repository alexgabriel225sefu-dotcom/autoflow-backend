"""Reading a client's cTrader account. Reads only — nothing here can trade.

WHAT THIS MODULE MAY DO IS BOUNDED BY WHAT IT CALLS

Five connector methods: get_all_positions, get_pending_orders, get_balance,
get_candles and list_symbols (the broker's own symbol list).
No place_order, no close_position, no amend_sltp. A test asserts that by
walking this file's AST, so the boundary is a property of the code rather
than a promise in a comment.

WHY EVERY ANSWER CARRIES A STATUS

An empty list of positions is a claim — "you have nothing open" — and a client
reads it as one. It is only true when we actually asked the broker and the
broker said so. When the token needs re-authorising, when cTrader times out,
or when nothing is connected at all, an empty list would be a lie told in the
most reassuring possible way. So the shape is always {connected, status, ...}
and the data key is ABSENT unless status is "ok".

    connected: false           nothing is linked
    reauth_required            linked, but the token is dead and the refresh
                               could not revive it — the client must reconnect
    unavailable                linked and authorised, but cTrader could not be
                               reached or answered with an error
    ok                         we asked, and this is the answer

TOKENS NEVER REACH A LOG OR A RESPONSE

The access token is passed to the connector and nowhere else. Broker errors
are scrubbed of it before they are returned or printed, because an exception
string is the one place a credential escapes without anyone deciding to put it
there.
"""

import copy
import threading
import time
import uuid

from apex.platform import read_telemetry as _telemetry

from apex import forex
from apex.platform import ctrader_link as _link

# Bounded so a hung broker cannot hold an HTTP worker open indefinitely.
DEFAULT_TIMEOUT_S = 12.0

NOT_CONNECTED = "not_connected"
REAUTH_REQUIRED = "reauth_required"
UNAVAILABLE = "unavailable"
ENV_MISMATCH = "env_mismatch"
MALFORMED = "malformed"
OK = "ok"

# The fixed account-id sentinel for a user's MT5 bridge. There is exactly one
# per user (no broker-issued account list the way cTrader has one), so unlike
# a real ctid this never needs to be looked up — it IS the lookup.
MT5_ACCOUNT_ID = "mt5"


class MalformedPayload(ValueError):
    """The broker answered with a shape this reader cannot trust."""

# Deal history is expensive: cTrader may walk as many as forty pages for one
# seven-day read, and the historical request budget is shared by every reader
# on a connection. A successful result is a read-only snapshot, so keeping it
# for one minute is honest and prevents dashboard polling from becoming a
# broker-history loop. Failures are never cached; the next request must be able
# to recover as soon as the broker does.
# The most deal history one request may ask for.
MAX_DEAL_DAYS = 3650
DEALS_CACHE_TTL_S = 60.0
DEALS_CACHE_MAX = 256
_deals_cache = {}
_deals_cache_lock = threading.Lock()
_deals_fetch_locks = {}


def _human_broker_fault(exc, *secrets):
    """A sentence a client can read. A raw int(None) is not one.

    The TypeError text was shown in full on Orders and the market panel.
    The id was missing; saying so is the whole message.
    """
    raw = _scrub(exc, *secrets)
    if "NoneType" in raw or raw.startswith("int() argument"):
        return ("the account id was missing, so this was not sent to the "
                "broker. Choose the account again.")
    return raw


def _scrub(text, *secrets):
    """An error message with every known secret removed."""
    # Only the access token was known here, so a refresh token, the app secret
    # or a bearer header in the same message went out in the clear. The shared
    # redactor masks the secrets this process holds, the SHAPE of the usual
    # ones, and anything else that merely looks like a credential.
    from apex import redact as _redact
    from apex.platform import safe_errors as _safe
    masked = _redact.scrub_for_client(text, *secrets, limit=300)
    # Then the SHAPES a connector message carries that are not credentials: a
    # host, an IP, a URL, a path. Naming the provider's endpoint to a client
    # helps nobody and tells a stranger where to look.
    return _safe.message(masked, fallback="the broker did not answer", limit=300)


def _is_auth_failure(exc):
    """Recognise cTrader auth refusals without exposing the raw message.

    NARROW ON PURPOSE. A match here persists "reconnect required" on the
    client's link, which blocks every read and the automation until they go
    through the connection flow again. `INVALID_REQUEST` alone is cTrader's
    generic refusal (a bad symbol, a bad volume, a closed market), so it must
    not match by itself; only the phrases that say the credential or the
    account authorisation is the problem do.
    """
    text = str(exc or "").lower()
    return any(marker in text for marker in (
        "not authorized", "not_authorized", "not authenticated",
        "not_authenticated", "account auth failed", "token expired",
        "token invalid", "invalid token", "unauthorised", "unauthorized",
    ))


def _reauth(user_id, reason=None):
    try:
        _link.mark_reconnect_required(user_id)
    except Exception:
        # A failed marker write must not turn a known broker refusal into a
        # plausible empty read. The response still tells the client to retry
        # the connection flow, and the next successful write can persist it.
        pass
    return {"connected": True, "status": REAUTH_REQUIRED,
            "reason": "the cTrader authorisation was rejected — reconnect "
                      "the account"}


def _disconnected(reason="no cTrader account is connected"):
    return {"connected": False, "status": NOT_CONNECTED, "reason": reason}


def _bound_account(broker):
    """The account id this broker object will talk to, or None if it has none
    to report."""
    getter = getattr(broker, "_ctid", None)
    if not callable(getter):
        return None
    try:
        return str(getter())
    except Exception:                                        # noqa: BLE001
        return None


def _connect(getter, user_id, ctid):
    """Open a read session. Test doubles that predate purpose= still work."""
    try:
        return getter(user_id, ctid=ctid, purpose="read")
    except TypeError as exc:
        if "purpose" not in str(exc):
            raise
        return getter(user_id, ctid=ctid)


def _http_for(error_code, status):
    return {
        "AUTH_FAILED": 401,
        "ENV_MISMATCH": 409,
        "NOT_CONNECTED": 409,
        "TIMEOUT": 504,
        "RATE_LIMITED": 429,
        "DISCONNECTED": 503,
        "MALFORMED": 502,
        "BROKER_UNAVAILABLE": 503,
    }.get(error_code, 401 if status == REAUTH_REQUIRED else 503)


def _classify(exc):
    if isinstance(exc, MalformedPayload):
        return "MALFORMED", MALFORMED
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower() \
            or "timed out" in str(exc).lower():
        return "TIMEOUT", UNAVAILABLE
    text = str(exc).lower()
    if "429" in text or "rate limit" in text or "too many requests" in text:
        return "RATE_LIMITED", UNAVAILABLE
    if isinstance(exc, (ConnectionError, BrokenPipeError, ConnectionResetError)) \
            or "disconnect" in text or "connection reset" in text \
            or "broken pipe" in text:
        return "DISCONNECTED", UNAVAILABLE
    if _is_auth_failure(exc):
        return "AUTH_FAILED", REAUTH_REQUIRED
    return "BROKER_UNAVAILABLE", UNAVAILABLE


def _observe(operation, started, result):
    """Log the outcome and attach a correlation id to a failed read."""
    if not isinstance(result, dict):
        return result
    elapsed = int((time.perf_counter() - started) * 1000)
    environment = result.get("mode") if result.get("mode") in ("demo", "live") else None
    if result.get("status") == OK:
        _telemetry.record(
            operation=operation, error_code=None, http_status=200,
            correlation_id=result.get("correlationId") or uuid.uuid4().hex,
            duration_ms=elapsed, environment=environment)
        return result
    if result.get("status") == NOT_CONNECTED:
        # Nothing was asked of a broker, so two identical "not connected"
        # answers stay identical. The log still records the attempt.
        _telemetry.record(
            operation=operation, error_code="NOT_CONNECTED", http_status=409,
            correlation_id=uuid.uuid4().hex, duration_ms=elapsed,
            environment=environment)
        return {k: v for k, v in result.items()
                if k not in ("errorCode", "correlationId")}
    code = result.get("errorCode")
    if not code:
        code = {
            REAUTH_REQUIRED: "AUTH_FAILED",
            NOT_CONNECTED: "NOT_CONNECTED",
            ENV_MISMATCH: "ENV_MISMATCH",
            MALFORMED: "MALFORMED",
        }.get(result.get("status"), "BROKER_UNAVAILABLE")
    corr = result.get("correlationId") or uuid.uuid4().hex
    out = dict(result)
    out["errorCode"] = code
    out["correlationId"] = corr
    _telemetry.record(
        operation=operation, error_code=code,
        http_status=_http_for(code, out.get("status")),
        correlation_id=corr, duration_ms=elapsed, environment=environment)
    return out


def _mt5_requested(user_id, ctid, connection_fn, broker_fn) -> bool:
    """Whether THIS read is for the user's MT5 bridge rather than cTrader.

    Only when nothing cTrader-specific was handed in (a test double's own
    connection_fn/broker_fn always wins, unchanged), and either the caller
    named the MT5 sentinel explicitly, or named no account at all and this
    user's broker_kind is "mt5" — the same default `user_loop._make_broker`
    already uses, so a read without an accountId agrees with what the
    engine itself would trade on.
    """
    if connection_fn is not None or broker_fn is not None:
        return False
    if ctid == MT5_ACCOUNT_ID:
        return True
    if ctid is not None:
        return False
    from apex.platform import mt5_link as _mt5
    return _mt5.broker_kind(user_id) == "mt5"


def _open_mt5(user_id, *, expected_mode=None):
    """The MT5 analogue of the cTrader branch below: (broker, conn) or
    (None, status). `conn` here is a stand-in, not an OAuth connection —
    MT5 has no token and no broker-issued account id, so `ctid` is the
    fixed sentinel MT5_ACCOUNT_ID and `accessToken` is always None.
    `mode` is the EA-reported demo/live/contest from
    `mt5_bridge.account_mode()` (via `mt5_link.public_status()`) — real,
    not guessed, and None only before any 2.10+ EA sync has reported one.
    Reusing the `conn` shape (rather than inventing a second one) is what
    lets every function downstream of `_open` — caching keys, the
    `{connected, status, accountId, mode}` envelope, `_observe` — work on
    an MT5 read without its own branch."""
    from apex.platform import mt5_link as _mt5
    status = _mt5.public_status(user_id)
    mode = status.get("mode")
    conn = {"ctid": MT5_ACCOUNT_ID, "mode": mode, "accessToken": None}
    if not status.get("linked"):
        return None, _disconnected("no MT5 bridge is connected")
    if expected_mode in ("demo", "live") and mode != expected_mode:
        # mode is None before the EA's first sync, or a real mismatch
        # (e.g. a live-only caller against a demo MT5 account) — either
        # way ENV_MISMATCH is the honest answer, not a guess.
        return None, {
            "connected": True, "status": ENV_MISMATCH, "accountId": MT5_ACCOUNT_ID,
            "mode": mode,
            "reason": (
                "the MT5 bridge has not reported demo or live yet — resync "
                "the EA" if mode is None else
                f"this MT5 account is {mode}, not {expected_mode}"),
            "errorCode": "ENV_MISMATCH",
        }
    if not status.get("connected"):
        return None, {
            "connected": True, "status": UNAVAILABLE, "accountId": MT5_ACCOUNT_ID,
            "mode": mode,
            "reason": "the MT5 bridge has not synced recently — is the "
                      "ApexBridge EA running in MetaTrader?",
            "errorCode": "BROKER_UNAVAILABLE",
        }
    import types
    from apex.brokers.mt5_bridge import MT5Broker
    try:
        broker = MT5Broker(types.SimpleNamespace(USER_ID=str(user_id)))
    except Exception as e:                                   # noqa: BLE001
        return None, {"connected": True, "status": UNAVAILABLE,
                      "accountId": MT5_ACCOUNT_ID, "mode": mode,
                      "reason": _human_broker_fault(e)}
    return broker, conn


def _open(user_id, *, ctid=None, connection_fn=None, broker_fn=None,
          expected_mode=None):
    """(broker, connection) or a status dict that the caller returns as-is."""
    if _mt5_requested(user_id, ctid, connection_fn, broker_fn):
        return _open_mt5(user_id, expected_mode=expected_mode)
    getter = connection_fn or _link.get_ctrader_connection
    try:
        conn = _connect(getter, user_id, ctid)
    except _link.LinkConfigError:
        # A failed token persistence step is an infrastructure failure, not
        # evidence that the client has no account. Let the API return 503.
        raise
    except _link.LinkError as e:
        if e.code in ("NO_SUCH_ACCOUNT", "LIVE_BLOCKED"):
            raise
        if e.code in ("REFRESH_UNAVAILABLE", "REFRESH_FAILED"):
            # The link exists; the credential behind it is dead. This is the
            # one case that must NOT read as "not connected", because the
            # remedy is different: reconnect, not connect.
            return None, _reauth(user_id, "the cTrader authorisation has "
                                "expired — reconnect the account")
        if e.code == "REAUTH_REQUIRED":
            return None, _reauth(user_id, e.detail)
        return None, _disconnected(e.detail)
    if not conn:
        return None, _disconnected(
            "no cTrader account is connected, or none has been selected")

    # The account id is part of the security boundary, not merely a routing
    # hint.  A connector factory or test double that returns a connection for
    # a different account must never be allowed to service this request: all
    # subsequent reads would otherwise be honest responses about the wrong
    # broker account.  Refuse the mismatch before constructing a broker.
    if ctid is not None and str(conn.get("ctid")) != str(ctid):
        raise _link.LinkError(
            "ACCOUNT_BINDING_MISMATCH",
            "the broker connection did not match the requested account")

    if expected_mode in ("demo", "live") and conn.get("mode") \
            and str(conn.get("mode")) != str(expected_mode):
        # The caller named an environment. Serving the other one would put
        # demo history on a live card, which is the bug this check exists for.
        return None, {
            "connected": True, "status": ENV_MISMATCH,
            "accountId": conn.get("ctid"), "mode": conn.get("mode"),
            "reason": "this account is not in the requested environment",
            "errorCode": "ENV_MISMATCH",
        }

    if broker_fn is None:
        from apex import user_loop, user_store
        try:
            user = user_store.load(user_id) or {}
        except Exception as e:  # noqa: BLE001
            return None, {"connected": True, "status": UNAVAILABLE,
                          "reason": _scrub(e, conn.get("accessToken"))}
        # Built for the connection's own account when none was asked about, so a
        # selection that changes between the two reads is neither served nor
        # refused as a mismatch: the broker is for the account that was read.
        if ctid is None:
            ctid = conn.get("ctid")
        broker_fn = lambda: user_loop._make_broker(
            user, user_id, ctid=ctid)[0]
    try:
        broker = broker_fn()
    except Exception as e:  # noqa: BLE001
        # The account is known — the connection was read before the broker
        # was built. Omitting it here made the orders page say "No account
        # selected" beside a status strip that showed the demo account.
        if _is_auth_failure(e):
            return None, _reauth(user_id, e)
        return None, {"connected": True, "status": UNAVAILABLE,
                      "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                      "reason": _human_broker_fault(e, conn.get("accessToken"))}
    # The check above is about the CONNECTION. The broker is built separately,
    # and `user_loop._make_broker` prefers a token and account id stored on the
    # legacy user record over the platform connection it was handed. Nothing on
    # the platform writes those fields today, so this cannot fire now; it is
    # here so that the day something does, a read or a close is refused rather
    # than served - or sent - for a different account than the one asked about.
    # With no account asked about (the default positions and orders reads), the
    # connection's own account is what the broker must match. A broker with no
    # account to report (a test double) is not judged.
    bound = _bound_account(broker)
    expected = str(ctid if ctid is not None else conn.get("ctid"))
    if bound is not None and conn.get("ctid") is not None and bound != expected:
        raise _link.LinkError(
            "ACCOUNT_BINDING_MISMATCH",
            "the broker was built for a different account than the one "
            "requested")
    return broker, conn


def _read(user_id, key, call, *, ctid=None, connection_fn=None,
          broker_fn=None, expected_mode=None):
    started = time.perf_counter()
    broker, other = _open(user_id, ctid=ctid, connection_fn=connection_fn,
                          broker_fn=broker_fn, expected_mode=expected_mode)
    if broker is None:
        return _observe(key, started, other)
    conn = other
    try:
        data = call(broker)
        if key in ("positions", "orders", "deals", "candles", "symbols") \
                and not isinstance(data, list):
            raise MalformedPayload(key)
    except Exception as e:  # noqa: BLE001
        # Deliberately not an empty list. "We could not ask" and "there is
        # nothing" look identical to a dashboard and mean opposite things.
        code, status = _classify(e)
        if status == REAUTH_REQUIRED:
            failed = _reauth(user_id, e)
            failed["accountId"] = conn.get("ctid")
            failed["mode"] = conn.get("mode")
        else:
            failed = {"connected": True, "status": status,
                      "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                      "reason": _human_broker_fault(e, conn.get("accessToken"))}
        failed["errorCode"] = code
        return _observe(key, started, failed)
    return _observe(key, started, {
        "connected": True, "status": OK, "accountId": conn.get("ctid"),
        "mode": conn.get("mode"), key: data})


def _quote(broker, symbol):
    """Return bid, ask, received timestamp from a read-only broker quote."""
    getter = getattr(broker, "get_quote", None)
    if callable(getter):
        quote = getter(symbol)
        if isinstance(quote, dict):
            return (quote["bid"], quote["ask"],
                    quote.get("receivedAt", quote.get("timestamp", time.time())))
        if len(quote) == 3:
            return quote
        bid, ask = quote
        return bid, ask, time.time()
    bid, ask = broker.get_bid_ask(symbol)
    return bid, ask, time.time()


def _enrich_positions(broker):
    rows = broker.get_all_positions()
    if not isinstance(rows, list):
        raise MalformedPayload("positions")
    out = []
    for original in rows:
        row = dict(original)
        symbol = row.get("symbol")
        bid, ask, received_at = _quote(broker, symbol)
        side = str(row.get("side") or "").upper()
        current = bid if side == "BUY" else ask if side == "SELL" else None
        # Some cTrader spot frames carry a price but no receive timestamp.
        # That is an unknown-age quote, not a reason to fail the whole read
        # (the previous float(None) made dashboard/positions unusable).
        age = (max(0.0, time.time() - float(received_at))
               if received_at is not None else None)
        row["currentPrice"] = current
        row["quoteAgeSec"] = round(age, 1) if age is not None else None
        row["quoteStale"] = age is None or age > 30.0

        stop = row.get("stopLoss")
        target = row.get("takeProfit")
        row["hasStop"] = stop is not None
        if stop is None:
            row["warning"] = "UNPROTECTED: no stop-loss is attached"
        row["stopDistancePips"] = (
            abs(forex.to_pips(current - stop, symbol, current))
            if current is not None and stop is not None else None)
        row["targetDistancePips"] = (
            abs(forex.to_pips(current - target, symbol, current))
            if current is not None and target is not None else None)

        entry = row.get("entryPrice")
        units = row.get("units")
        # What the position loses if its stop is hit, in the same estimate
        # currency as pnlAccount. The risk map and the risk guard read this
        # field; nothing produced it, so every real position was counted as
        # "unknown stop risk" even with a stop attached. It depends on the
        # entry and the stop only, so a stale quote does not make it unknown.
        # A stop already past the entry on the winning side risks nothing.
        row["riskToStop"] = None
        if (stop is not None and entry is not None and units is not None
                and side in ("BUY", "SELL")):
            try:
                loss = -forex.pnl_usd(side, float(entry), float(stop),
                                      abs(float(units)), symbol)
                if loss == loss and abs(loss) != float("inf"):
                    row["riskToStop"] = round(max(0.0, loss), 2)
            except (TypeError, ValueError, ZeroDivisionError):
                row["riskToStop"] = None
        if (current is not None and not row["quoteStale"] and entry is not None
                and units is not None and side in ("BUY", "SELL")):
            direction = 1 if side == "BUY" else -1
            row["pnlPips"] = round(
                forex.to_pips((current - entry) * direction, symbol, current), 1)
            row["pnlAccount"] = round(
                forex.pnl_usd(side, entry, current, units, symbol), 2)
            row["pnlIsEstimate"] = not (
                original.get("pnlPips") is not None
                and original.get("pnlAccount") is not None)
        else:
            row["pnlPips"] = None
            row["pnlAccount"] = None
            row["pnlIsEstimate"] = True
        out.append(row)
    return out


def positions(user_id, **kw):
    return _read(user_id, "positions", _enrich_positions, **kw)


def _deal_rows(broker, days):
    if days is None:
        days = 7
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ValueError("days must be a whole number")
    if days < 1 or days > MAX_DEAL_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_DEAL_DAYS}")
    end = int(time.time())
    history = broker.get_deal_history(end - days * 86400, end)
    if not isinstance(history, dict) or not history.get("ok"):
        reason = (history or {}).get("error", "the broker did not return deal history")
        raise RuntimeError(reason)
    # A history that broke off part-way, or stopped when the page budget ran
    # out, is NOT the account's history. The connector reports both (an `error`
    # beside ok:true, or `truncated`); serving the partial set — and caching it —
    # showed a confident total over trades it had not read.
    if history.get("error"):
        raise RuntimeError(
            f"the broker's deal history was cut short: {history['error']}")
    if history.get("truncated"):
        raise RuntimeError(
            "the broker's deal history is longer than could be read here; "
            "try a shorter period")
    raw = history.get("deals")
    if not isinstance(raw, dict):
        raise RuntimeError("the broker returned an invalid deal history")
    return [{
        "symbol": row.get("symbol"),
        "side": row.get("side"),
        "units": row.get("units"),
        "entry": row.get("entryPrice"),
        "exit": row.get("exitPrice"),
        "net": row.get("netPnl"),
        "closedAt": row.get("closedAt"),
        "strategyId": row.get("strategyId"),
        "positionId": row.get("positionId"),
        # When the opening deal was inside the window the connector read. Absent
        # (None) otherwise: a start time is never estimated.
        "openedAt": row.get("openedAt"),
        "durationS": row.get("durationS"),
        "gross": row.get("grossPnl"),
        "swap": row.get("swap"),
        "commission": row.get("commissionUsd"),
    } for row in raw.values()]


def deals(user_id, *, days=7, **kw):
    started = time.perf_counter()

    def _done(result):
        return _observe("deals", started, result)

    broker, other = _open(user_id, ctid=kw.get("ctid"),
                          connection_fn=kw.get("connection_fn"),
                          broker_fn=kw.get("broker_fn"),
                          expected_mode=kw.get("expected_mode"))
    if broker is None:
        return _done(other)
    conn = other
    try:
        parsed_days = int(days if days is not None else 7)
    except (TypeError, ValueError):
        # Keep the same honest validation/error envelope as the uncached path.
        return _done({"connected": True, "status": UNAVAILABLE,
                      "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                      "reason": "days must be a whole number",
                      "errorCode": "BROKER_UNAVAILABLE"})
    # Range-checked BEFORE the per-request lock key is built (same bounds as
    # `_deal_rows`). The key includes `days`, the locks are never pruned, and an
    # unchecked value made every distinct number a new entry for ever.
    if parsed_days < 1 or parsed_days > MAX_DEAL_DAYS:
        return _done({"connected": True, "status": UNAVAILABLE,
                      "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                      "reason": f"days must be between 1 and {MAX_DEAL_DAYS}",
                      "errorCode": "BROKER_UNAVAILABLE"})
    key = (str(user_id), str(conn.get("ctid")), parsed_days)
    with _deals_cache_lock:
        fetch_lock = _deals_fetch_locks.setdefault(key, threading.Lock())
    # Serialize misses for one account so concurrent dashboard requests do
    # not each walk forty pages of broker history after the TTL expires.
    with fetch_lock:
        now = time.monotonic()
        with _deals_cache_lock:
            cached = _deals_cache.get(key)
            if cached and now - cached[0] < DEALS_CACHE_TTL_S:
                return _done({"connected": True, "status": OK,
                              "accountId": conn.get("ctid"),
                              "mode": conn.get("mode"),
                              "deals": copy.deepcopy(cached[1])})
        try:
            rows = _deal_rows(broker, parsed_days)
            if not isinstance(rows, list):
                raise MalformedPayload("deals")
        except Exception as e:  # noqa: BLE001
            code, status = _classify(e)
            failed = {"connected": True, "status": status,
                      "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                      "reason": _scrub(e, conn.get("accessToken")),
                      "errorCode": code}
            if status == REAUTH_REQUIRED:
                failed = _reauth(user_id, e)
                failed["errorCode"] = code
            return _done(failed)
        stored_at = time.monotonic()
        with _deals_cache_lock:
            _deals_cache[key] = (stored_at, copy.deepcopy(rows))
            if len(_deals_cache) > DEALS_CACHE_MAX:
                oldest = sorted(_deals_cache,
                                key=lambda item: _deals_cache[item][0])
                for old_key in oldest[:len(_deals_cache) - DEALS_CACHE_MAX]:
                    _deals_cache.pop(old_key, None)
    return _done({"connected": True, "status": OK,
                  "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                  "deals": rows})


def orders(user_id, **kw):
    return _read(user_id, "orders", lambda b: b.get_pending_orders(), **kw)


def symbols(user_id, **kw):
    """Every instrument the selected account's broker lists, each classified
    by whether the engine can trade it today and, if not, why.

    A read: the connector is asked for its symbol list and nothing is sent.
    The data key is absent unless the broker answered, like every read here.
    """
    from apex.platform import instruments as _instruments

    def catalog(b):
        names = b.list_symbols()
        rows = _instruments.describe(names)
        if getattr(b, "__broker_name__", None) == "mt5":
            # Rules carry the canonical ID. Never let a choice silently pick
            # one of two broker contracts sharing that ID.
            from collections import Counter
            counts = Counter(_instruments.classify(n)["id"] for n in names)
            for row in rows:
                if counts[row["id"]] > 1:
                    row.update(tradeable=False, reason="Keep only one variant of this "
                               "instrument in MT5 Market Watch.")
        return rows

    return _read(user_id, "symbols", catalog, **kw)


def account(user_id, **kw):
    """Balance and mode for the selected account."""
    return _read(user_id, "balance", lambda b: b.get_balance(), **kw)


def capabilities(user_id, **kw):
    """Which optional broker-adapter methods the account's CURRENTLY
    ACTIVE broker (cTrader or MT5, via the same _open()/_mt5_requested
    resolution every other read here uses) actually implements —
    amend_sltp, get_closed_deal_pnl, min_units, get_quote,
    get_positions_pnl, close_position_by_id.

    Pure introspection, not a promise the next call will succeed (a
    present method can still fail at runtime the same way any broker
    call can) — see apex.brokers.capabilities for why this exists: so
    the UI can show "unavailable on your broker" instead of a feature
    that silently does nothing, which is exactly how amend_sltp went
    unnoticed on MT5 for as long as it did.
    """
    from apex.brokers.capabilities import capabilities_of
    return _read(user_id, "capabilities",
                 lambda b: sorted(capabilities_of(b)), **kw)


# Bounded so one request cannot ask for a year of minute bars and hold a
# worker open while cTrader streams it. 1000 is well past anything the
# condition library needs: the longest default period is 200.
MAX_CANDLES = 1000
DEFAULT_CANDLES = 200


def validate_candle_query(symbol, timeframe, limit):
    """(symbol, timeframe, limit) or ValueError.

    Checked BEFORE a broker is opened. A mistyped timeframe is a mistake in
    the request, not a state of the connection, and answering it with
    "unavailable" would send whoever reads that after a broker problem that
    does not exist. It also means a bad request never spends a socket.
    """
    from apex import forex
    sym = str(symbol or "").strip().upper()
    if not sym:
        raise ValueError("symbol is required")
    if not forex.is_tradeable(sym):
        raise ValueError(
            f"{sym} is not an instrument this platform trades — spot FX with "
            f"a USD leg, plus metals")
    tf = str(timeframe or "").strip().lower()
    if tf not in forex.TIMEFRAMES:
        raise ValueError(
            f"timeframe must be one of {', '.join(forex.TIMEFRAMES)}, "
            f"got {timeframe!r}")
    if limit is None or limit == "":
        n = DEFAULT_CANDLES
    else:
        try:
            n = int(limit)
        except (TypeError, ValueError):
            raise ValueError(f"limit must be a whole number, got {limit!r}")
    if n < 2 or n > MAX_CANDLES:
        raise ValueError(f"limit must be between 2 and {MAX_CANDLES}, got {n}")
    return sym, tf, n


def candles(user_id, *, symbol, timeframe, limit=None, to_ts=None, **kw):
    """Trendbars for a preview. Read-only, and it places nothing.

    The bars come from the SAME connector the trading loop uses, through the
    same shared candle cache — not a second path to the broker. What makes
    this safe is not a promise: this module imports no gate, no ledger and no
    order function, and a test walks its AST to keep it that way.

    The answer carries the usual {connected, status} contract, so a broker
    that cannot be reached produces `unavailable` rather than an empty list
    that a preview would then evaluate as if it were the market.
    """
    sym, tf, n = validate_candle_query(symbol, timeframe, limit)
    end = None
    if to_ts not in (None, ""):
        try:
            end = float(to_ts)
        except (TypeError, ValueError):
            raise ValueError("to must be a unix timestamp")
        if end <= 0 or end > time.time() + 60:
            raise ValueError("to must be a past unix timestamp")
    def _fetch(b):
        # Keep the old call shape for test doubles and connectors that do not
        # expose historical anchoring; cTrader's broker does accept to_ts.
        if end is None:
            return _shape(b.get_candles(sym, tf, n))
        return _shape(b.get_candles(sym, tf, n, to_ts=end))
    out = _read(user_id, "candles", _fetch, **kw)
    if out.get("status") == OK:
        out["symbol"] = sym
        out["timeframe"] = tf
        # The count actually returned, which can be fewer than asked for on a
        # young instrument. Stated so a preview that then refuses for want of
        # history can point at the real reason.
        out["requested"] = n
        out["count"] = len(out.get("candles") or [])
    return out


def quote(user_id, *, symbol, **kw):
    """The current bid/ask quote for a read-only hypothetical comparison."""
    sym = str(symbol or "").strip().upper().replace("/", "_")
    if not sym:
        raise ValueError("symbol is required")
    started = time.perf_counter()
    broker, other = _open(user_id, ctid=kw.get("ctid"),
                          connection_fn=kw.get("connection_fn"),
                          broker_fn=kw.get("broker_fn"),
                          expected_mode=kw.get("expected_mode"))
    if broker is None:
        return _observe("quote", started, other)
    conn = other
    try:
        bid, ask, received = _quote(broker, sym)
    except Exception as e:  # noqa: BLE001
        code, status = _classify(e)
        failed = {"connected": True, "status": status,
                  "accountId": conn.get("ctid"), "mode": conn.get("mode"),
                  "reason": _human_broker_fault(e, conn.get("accessToken")),
                  "errorCode": code}
        if status == REAUTH_REQUIRED:
            failed = _reauth(user_id, e)
            failed["errorCode"] = code
        return _observe("quote", started, failed)
    return _observe("quote", started, {
        "connected": True, "status": OK, "accountId": conn.get("ctid"),
        "mode": conn.get("mode"), "symbol": sym,
        "bid": bid, "ask": ask, "receivedAt": received})


# The multiple of ATR the engine puts its stop at when it places ATR stops
# (user_loop). The estimate below uses the same number, which is why it says
# "typical" and "estimate": a rule that sets its own stop in pips, or a
# strategy with structural stops, will differ.
ATR_STOP_MULTIPLE = 2.5


def estimate_min_lot(*, balance, risk_fraction, symbol, price, atr, broker_min=None, order_units=None):
    """What a typical entry on `symbol` would risk once the broker's minimum
    order size is applied, against what the client chose to risk.

    Pure: numbers in, numbers out, nothing asked of a broker. The client picks
    1% on a $3,800 account; gold's broker minimum is 1 oz; a stop of 2.5 x ATR
    on the hourly chart is close to $100, so the smallest allowed trade risks
    about 2.6%, not 1%. Nothing on the Trade page said so before the first
    trade, and the account had lost 4.9% in a day by the second.

    None when the inputs cannot support an estimate.
    """
    try:
        balance = float(balance)
        risk_fraction = float(risk_fraction)
        price = float(price)
        atr = float(atr)
    except (TypeError, ValueError):
        return None
    if not (balance > 0 and risk_fraction > 0 and price > 0 and atr > 0):
        return None
    pip = forex.pip_size(symbol, price)
    # The same floor the engine applies: never inside spread-and-noise.
    distance = max(ATR_STOP_MULTIPLE * atr, 20.0 * pip)
    stop_pips = forex.to_pips(distance, symbol, price)
    floor = float(broker_min or forex.min_units(symbol))
    wanted = forex.calc_units(balance, risk_fraction, stop_pips, symbol, price)
    units = (order_units(symbol, wanted) if order_units else
             forex.round_units(max(wanted, floor), symbol))
    risk_usd = forex.floor_risk_at(units, symbol, price, stop_pips)
    target_usd = balance * risk_fraction
    lots = forex.units_to_lots(units, symbol)
    return {
        "minUnits": floor,
        "unitLabel": forex.unit_label(symbol),
        "units": units,
        # None where "lot" is not a meaningful second figure (see
        # units_to_lots) — the client never sees a bare "None lot".
        "lots": round(lots, 5) if lots is not None else None,
        "stopDistance": round(distance, 5),
        # One typical candle's range (ATR 14) in pips, so the Trade page can say
        # whether the client's own stop sits inside normal noise.
        "atrPips": round(forex.to_pips(atr, symbol, price), 1),
        "targetUsd": round(target_usd, 2),
        "targetPct": round(risk_fraction * 100, 2),
        "riskUsd": round(risk_usd, 2),
        "riskPct": round(risk_usd / balance * 100, 2),
        # Over the target by more than a lot-step's rounding.
        "exceeds": risk_usd > target_usd * 1.10,
    }


def min_lot(user_id, *, symbol, timeframe, risk_percent, **kw):
    """Would the broker's minimum order size risk more than the client chose?

    Read-only, like the rest of this module: balance, candles and the symbol's
    minimum size are asked for, and nothing is sent. Answers {connected,
    status} like the others, with `minLot` present only when status is ok.
    """
    sym, tf, _n = validate_candle_query(symbol, timeframe, 60)
    try:
        risk = float(risk_percent)
    except (TypeError, ValueError):
        raise ValueError(f"riskPercent must be a number, got {risk_percent!r}")
    if not (0 < risk <= 100):
        raise ValueError(f"riskPercent must be between 0 and 100, got {risk:g}")

    def _call(b):
        bars = _shape(b.get_candles(sym, tf, 60))
        if len(bars) < 16:
            raise RuntimeError("not enough bars to estimate a stop")
        from apex import indicators as _ind
        series = _ind.atr(bars, 14)
        # A series with None until there are enough bars; the latest value is
        # the one that describes the market now.
        atr = next((v for v in reversed(series or []) if v), None)
        mn = None
        try:
            mn = b.min_units(sym)
        except Exception:  # noqa: BLE001 - unknown minimum falls back to the class guess
            mn = None
        out = estimate_min_lot(
            balance=b.get_balance(), risk_fraction=risk / 100.0, symbol=sym,
            price=bars[-1]["close"], atr=atr, broker_min=mn,
            order_units=getattr(b, "order_units", None))
        if out is None:
            raise RuntimeError("could not estimate the minimum-size risk")
        out.update(symbol=sym, timeframe=tf,
                   basis=f"{ATR_STOP_MULTIPLE:g} x ATR(14) on the last bars")
        return out

    return _read(user_id, "minLot", _call, **kw)


def risk_preview(user_id, *, symbol, timeframe, account, risk_percent,
                 max_daily_loss_percent, max_open_positions,
                 stop_source="default", stop_loss_pips=None, note=None,
                 capital_allocated=None, **kw):
    """Pre-Start risk preview for the Setup wizard — read-only, never an
    order. Validation of these arguments is the CALLER's job (see
    apex.platform.automation_setup.risk_preview); this function only reads.

    Sizes against the account's real current balance (read fresh, not a
    typed-in figure) for ONE symbol — the first/traded one, per the existing
    "this release trades the first symbol" rule — the same ATR-based stop
    estimate `estimate_min_lot` already uses when `stop_source` is
    "default", or the client's own `stop_loss_pips` when it is "client".

    `capital_allocated`, when given, caps the sizing basis at
    min(capital_allocated, balance): the client told the wizard how much of
    the account this automation may use, and a balance far above that
    figure (a shared account, a balance built from other activity) must
    never size a trade as if the whole thing were this rule's to risk. The
    real balance is still returned (`balance`) and is still the basis when
    no cap was given or the account itself holds less than the cap.

    `worstCaseExposureUsd`/`Pct` is this one trade's own risk multiplied by
    `max_open_positions` — a disclosed UPPER BOUND ("if every allowed open
    position were sized like this one"), not a claim that they would be;
    this release does not open positions on more than the one traded
    symbol, so in practice fewer or none would ever stack this way. Compared
    against `maxDailyLossUsd` (the full day's cap at the chosen percent,
    before anything has happened that day) so the wizard can show whether
    the worst case the sizing allows would itself exceed what the client
    told it they could lose in a day.

    `expected_mode=account` ties the read to the environment the client is
    actually about to set this rule up for — a demo preview must never
    silently price against a connected live account, or the reverse.
    """
    if stop_source not in ("default", "client"):
        raise ValueError(f"stop_source must be 'default' or 'client', got {stop_source!r}")
    if stop_source == "client" and not (isinstance(stop_loss_pips, (int, float))
                                        and stop_loss_pips > 0):
        raise ValueError("stop_loss_pips is required and must be positive "
                         "when stop_source is 'client'")
    # Same normalization/validation every other candle-based read here
    # applies (uppercase symbol, lowercase timeframe, both checked against
    # the platform's own tradeable-instrument and timeframe sets) — not
    # duplicated ad hoc.
    symbol, timeframe, _n = validate_candle_query(symbol, timeframe, 60)

    def _call(b):
        balance = float(b.get_balance())
        basis = balance
        if capital_allocated is not None and float(capital_allocated) > 0:
            basis = min(balance, float(capital_allocated))
        bars = _shape(b.get_candles(symbol, timeframe, 60))
        if not bars:
            raise RuntimeError("not enough bars to estimate a stop")
        atr = None
        if len(bars) >= 16:
            from apex import indicators as _ind
            series = _ind.atr(bars, 14)
            atr = next((v for v in reversed(series or []) if v), None)
        price = bars[-1]["close"]
        mn = None
        try:
            mn = b.min_units(symbol)
        except Exception:                                    # noqa: BLE001
            mn = None
        if stop_source == "client":
            stop_pips = float(stop_loss_pips)
        else:
            if not atr:
                raise RuntimeError("could not estimate the minimum-size risk")
            distance = max(ATR_STOP_MULTIPLE * atr, 20.0 * forex.pip_size(symbol, price))
            stop_pips = forex.to_pips(distance, symbol, price)
        atr_pips = (round(forex.to_pips(atr, symbol, price), 1)
                    if atr else None)
        floor = float(mn or forex.min_units(symbol))
        risk_fraction = risk_percent / 100.0
        wanted = forex.calc_units(basis, risk_fraction, stop_pips, symbol, price)
        units = (b.order_units(symbol, wanted) if hasattr(b, "order_units") else
                 forex.round_units(max(wanted, floor), symbol))
        risk_usd, risk_pct_actual = forex.entry_risk(
            units, symbol, price, stop_pips, basis)
        target_usd = basis * risk_fraction
        daily_cap_usd = forex.daily_loss_headroom_usd(
            basis, max_daily_loss_percent, 0.0)
        worst_case_usd = risk_usd * max_open_positions
        worst_case_pct = (risk_pct_actual * max_open_positions
                          if risk_pct_actual is not None else None)
        return {
            "symbol": symbol, "timeframe": timeframe, "account": account,
            "balance": round(balance, 2),
            # The basis sizing actually used — the account balance, or the
            # client's own capital-allocated figure when that is smaller.
            # Equal to `balance` whenever no cap applies; the UI only needs
            # to say "capital allocated" instead of "balance" when they
            # differ.
            "sizingBasis": round(basis, 2),
            "capitalAllocated": (round(float(capital_allocated), 2)
                                  if capital_allocated is not None
                                  and float(capital_allocated) > 0 else None),
            "stopSource": stop_source, "stopLossPips": round(stop_pips, 2),
            "atrPips": atr_pips,
            "units": units, "unitLabel": forex.unit_label(symbol),
            "lots": (lambda _l: round(_l, 5) if _l is not None else None)(
                forex.units_to_lots(units, symbol)),
            "minUnits": floor,
            "minLotSource": "broker" if mn else "estimate",
            "minLotExceedsTarget": floor > wanted,
            "riskPerTradeUsd": round(risk_usd, 2),
            "riskPerTradePct": (round(risk_pct_actual, 2)
                                if risk_pct_actual is not None else None),
            "targetRiskUsd": round(target_usd, 2),
            "targetRiskPct": round(risk_fraction * 100, 2),
            "maxOpenPositions": max_open_positions,
            "worstCaseExposureUsd": round(worst_case_usd, 2),
            "worstCaseExposurePct": (round(worst_case_pct, 2)
                                     if worst_case_pct is not None else None),
            "maxDailyLossUsd": round(daily_cap_usd, 2),
            "maxDailyLossPct": max_daily_loss_percent,
            # Tolerance matches forex.floor_risk_ok's own — ordinary lot-step
            # rounding must not read as "exceeds the cap" on its own.
            "worstCaseExceedsDailyCap": worst_case_usd > daily_cap_usd * 1.10,
            "note": note,
        }

    return _read(user_id, "riskPreview", _call, expected_mode=account, **kw)


def _shape(rows):
    """Only the fields a snapshot needs, as plain numbers.

    Narrowed on purpose: whatever else the connector attaches to a bar is not
    part of this contract, and passing it through would make it one. The
    volume is part of it: the ready-made strategies read it, and the live loop
    gets it from the same connector, so a platform read without it made every
    preset fail with KeyError('volume') in forward tests, backtests and replay.
    """
    out = []
    for r in rows or []:
        try:
            bar = {k: float(r[k]) for k in ("open", "high", "low", "close")}
        except (KeyError, TypeError, ValueError):
            continue
        if r.get("time") is not None:
            bar["time"] = r["time"]
        try:
            if r.get("volume") is not None:
                bar["volume"] = float(r["volume"])
        except (TypeError, ValueError):
            pass            # an unreadable volume is left out, not made up
        out.append(bar)
    return out
