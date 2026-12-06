"""cTrader Open API connector — the sole broker for this bot.

cTrader Open API is free for anyone with a cTrader account and is offered by many
international brokers (IC Markets, Pepperstone, FxPro, ...), so a single
integration covers clients worldwide.

Protocol reality: cTrader Open API is NOT REST. It is Protocol-Buffers messages
over a persistent TLS socket on port 5035. The official Python SDK uses Twisted
(async), which does not fit this bot's synchronous per-user-thread model, so this
module implements a small SYNCHRONOUS request/response client over a raw TLS
socket, reusing only the protobuf message definitions from `ctrader-open-api`.
Those definitions are vendored under `apex/ctrader_proto/`, so the SDK itself is
not a dependency: it hard-pinned protobuf, pyOpenSSL and Twisted with `==`, and
its own client connects without verifying the certificate.

Auth is two-stage:
    1. Application auth   — ProtoOAApplicationAuthReq(clientId, clientSecret)
    2. Account auth       — ProtoOAAccountAuthReq(ctidTraderAccountId, accessToken)
The accessToken comes from the OAuth2 web flow (see oauth.py / the platform
onboarding). clientId/clientSecret identify YOUR registered Open API application
(one per business, created once at openapi.ctrader.com/apps).

Setup (per business, once):
    CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET   (from openapi.ctrader.com/apps)
Setup (per client, via OAuth):
    access_token, ctid_trader_account_id, env (demo|live)

IMPORTANT: live order placement (volume scaling, fill handling) must be validated
against a real cTrader demo account before being used with real money. Paper mode
uses cTrader for DATA only and simulates fills locally, so it is safe to run now.
"""
import collections
import hashlib
import os
import select
import ssl
import time
import socket
import struct
import threading

import requests

from apex import config as cfg
from apex import candle_cache

# Protobuf message definitions, vendored from `ctrader-open-api==0.9.2` — see
# apex/ctrader_proto/__init__.py for provenance and how to refresh them. We use
# ONLY the generated message classes, never the SDK's Twisted-based Client,
# which connects with VERIFY_NONE.
try:
    from apex.ctrader_proto.OpenApiCommonMessages_pb2 import (
        ProtoMessage, ProtoHeartbeatEvent, ProtoErrorRes,
    )
    from apex.ctrader_proto.OpenApiMessages_pb2 import (
        ProtoOAApplicationAuthReq, ProtoOAApplicationAuthRes,
        ProtoOAAccountAuthReq, ProtoOAAccountAuthRes,
        ProtoOAGetAccountListByAccessTokenReq, ProtoOAGetAccountListByAccessTokenRes,
        ProtoOATraderReq, ProtoOATraderRes,
        ProtoOASymbolsListReq, ProtoOASymbolsListRes,
        ProtoOAGetTrendbarsReq, ProtoOAGetTrendbarsRes,
        ProtoOASubscribeSpotsReq, ProtoOASubscribeSpotsRes, ProtoOASpotEvent,
        ProtoOANewOrderReq, ProtoOAExecutionEvent,
        ProtoOAReconcileReq, ProtoOAReconcileRes,
        ProtoOAClosePositionReq, ProtoOAErrorRes, ProtoOAOrderErrorEvent,
        ProtoOASymbolByIdReq, ProtoOASymbolByIdRes, ProtoOAAmendPositionSLTPReq,
        ProtoOADealListReq, ProtoOADealListRes,
        ProtoOAGetDynamicLeverageByIDReq, ProtoOAGetDynamicLeverageByIDRes,
        ProtoOAGetPositionUnrealizedPnLReq, ProtoOAGetPositionUnrealizedPnLRes,
    )
    from apex.ctrader_proto.OpenApiModelMessages_pb2 import (
        ProtoOATrendbarPeriod, ProtoOAOrderType, ProtoOATradeSide,
        ProtoOAExecutionType, ProtoOAOrderStatus, ProtoOAPositionStatus,
    )
    _SDK_OK = True
    _SDK_ERR = ""
except Exception as e:  # pragma: no cover - import guard
    _SDK_OK = False
    _SDK_ERR = str(e)

# Every order this engine sends carries this label (ProtoOANewOrderReq.label,
# echoed back as ProtoOATradeData.label). It is how the engine tells its own
# positions from ones the client opened by hand — the weekend flatten closes
# only the former. Short, constant, no account data.
ENGINE_ORDER_LABEL = "apex-engine"


def effective_slippage_points(broker_cfg=None):
    """Slippage ceiling (points) for an order on this account.

    An explicit CTRADER_MAX_SLIPPAGE_POINTS always wins. Without one, a LIVE
    account gets CTRADER_MAX_SLIPPAGE_POINTS_LIVE and a demo account stays at
    0 (plain MARKET, as before).
    """
    explicit = int(getattr(cfg, "CTRADER_MAX_SLIPPAGE_POINTS", 0) or 0)
    if explicit > 0:
        return explicit
    env = str(getattr(broker_cfg, "CTRADER_ENV", "") or "").strip().lower()
    if env == "live":
        return int(getattr(cfg, "CTRADER_MAX_SLIPPAGE_POINTS_LIVE", 50) or 50)
    return 0


def _relative_points(side, ref_price, target, digits, kind):
    """A protocol relative SL/TP distance, or None when it cannot be stated.

    ProtoOANewOrderReq.relativeStopLoss / relativeTakeProfit are int64
    distances in 1/100000 of a price unit, applied from the fill price (BUY:
    SL below, TP above; SELL the reverse). The broker refuses one that is not a
    whole number of the symbol's ticks, so it is rounded to `digits` first. A
    target on the wrong side of the reference is never encoded.
    """
    try:
        ref, tgt, dg = float(ref_price), float(target), int(digits)
    except (TypeError, ValueError):
        return None
    if ref <= 0 or tgt <= 0 or dg < 0 or dg > 5:
        return None
    below = (side == "BUY") == (kind == "sl")
    dist = (ref - tgt) if below else (tgt - ref)
    if dist <= 0:
        return None
    pts = int(round(round(dist, dg) * 100_000))
    step = 10 ** (5 - dg)
    pts = (pts // step) * step
    return pts if pts > 0 else None


# Live + demo proxy endpoints (protobuf, port 5035, TLS required).
_HOST = {"live": "live.ctraderapi.com", "demo": "demo.ctraderapi.com"}
_PORT = 5035

# Underscore/slash notation EUR_USD / EUR/USD → cTrader EURUSD.
def _to_ct_symbol(sym: str) -> str:
    return (sym or "").replace("_", "").replace("/", "").upper()


def _period():
    return {
        "1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30",
        "1h": "H1", "4h": "H4", "1d": "D1",
    }


# ── OAuth2 web flow (REST — simple requests) ─────────────────────────────────
# Used by the server-side callback + the platform onboarding, not by the trading loop.

_OAUTH_AUTH = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
_OAUTH_TOKEN = "https://openapi.ctrader.com/apps/token"


def authorize_url(redirect_uri: str, state: str, scope: str = None) -> str:
    """Link the client opens to grant access. `state` carries the platform id
    (signed) so the callback knows which user authorized. Scope defaults to
    cfg.CTRADER_SCOPE — use "accounts" before KYC (paper mode), "trading" once
    the app is Active (live orders)."""
    from urllib.parse import urlencode
    q = urlencode({
        "client_id": cfg.CTRADER_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": scope or getattr(cfg, "CTRADER_SCOPE", "trading"),
        "state": state,
        "product": "web",
    })
    return f"{_OAUTH_AUTH}?{q}"


def _token_request(params: dict) -> dict:
    """cTrader's /apps/token reads QUERY-STRING params (not a form body) and
    returns JSON with an in-band errorCode even on HTTP 200. Send params in the
    query string and surface errorCode as an exception.

    NO EXCEPTION RAISED HERE MAY CARRY THE URL. Because the params travel in the
    query string, that URL contains `client_secret` — the application's own
    credential, behind every client's broker connection, not one client's — plus
    either the authorization code or the client's refresh token.

    `requests` puts the full URL in the message of the HTTPError that
    `raise_for_status()` produces, and in its ConnectionError and Timeout
    messages too. This function used to let those escape, and a failed token
    refresh is exactly the kind of event that gets logged. So the status is
    checked by hand and every requests exception is replaced with one that
    names the class of failure and nothing else.

    tests/test_ctrader_oauth_http.py pins this against a real HTTP server.
    """
    try:
        r = requests.get(_OAUTH_TOKEN, params=params,
                         headers={"Accept": "application/json"}, timeout=15)
    except requests.exceptions.Timeout:
        raise RuntimeError("cTrader token request timed out after 15s") from None
    except requests.exceptions.RequestException as e:
        # `from None` as well as a rewritten message: the original is chained
        # onto the traceback otherwise, and the traceback is what gets logged.
        raise RuntimeError(
            f"cTrader token request failed to reach the endpoint "
            f"({type(e).__name__})") from None

    if r.status_code != 200:
        # No URL, no body. A body from a token endpoint can echo what was sent.
        raise RuntimeError(
            f"cTrader token endpoint returned HTTP {r.status_code}")

    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(
            "cTrader token endpoint returned a body that is not JSON") from None

    if not isinstance(data, dict):
        raise RuntimeError(
            f"cTrader token endpoint returned {type(data).__name__}, not an object")

    if data.get("errorCode"):
        raise RuntimeError(f"cTrader token error: {data.get('errorCode')} — {data.get('description', '')}")
    return data


def exchange_code(code: str, redirect_uri: str) -> dict:
    """Authorization code → {accessToken, refreshToken, expiresIn}."""
    return _token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": cfg.CTRADER_CLIENT_ID,
        "client_secret": cfg.CTRADER_CLIENT_SECRET,
    })


def refresh_access_token(refresh_token: str) -> dict:
    """Refresh an expired access token (cTrader tokens last ~30 days)."""
    return _token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": cfg.CTRADER_CLIENT_ID,
        "client_secret": cfg.CTRADER_CLIENT_SECRET,
    })



# ── Execution-event filtering ────────────────────────────────────────────────
# One order produces several ExecutionEvents. ORDER_ACCEPTED arrives first and
# carries no executionPrice and no position, so treating it as the fill means
# reporting a price of None and then hunting for a position the broker has not
# opened yet — during which the position is live with no stop attached. Wait
# for a frame that actually settles the order.
_TERMINAL_EXEC = {"ORDER_FILLED", "ORDER_PARTIAL_FILL",
                  "ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"}


def _exec_name(value):
    """Name of an ProtoOAExecutionType value, or '' when it cannot be resolved."""
    if value is None:
        return ""
    try:
        return ProtoOAExecutionType.Name(value)
    except Exception:
        return ""


def _is_terminal_execution(evt):
    """True once this event settles the order one way or the other.

    Unknown or unresolvable types are accepted so place_order() can check the
    broker's position list before deciding whether the order actually filled.
    """
    if str(getattr(evt, "errorCode", "") or "").strip():
        return True
    name = _exec_name(getattr(evt, "executionType", None))
    if not name:
        return True
    return name in _TERMINAL_EXEC


def _is_close_terminal_execution(evt):
    """Only accept a known terminal close result.

    The general order path deliberately accepts an unknown event and performs
    a follow-up position read. A manual close has no such safe fallback in the
    request boundary, so an unrecognised event must remain UNKNOWN rather than
    becoming a false "Position closed" response.
    """
    if str(getattr(evt, "errorCode", "") or "").strip():
        return True
    return _exec_name(getattr(evt, "executionType", None)) in _TERMINAL_EXEC


# ── Synchronous protobuf client ──────────────────────────────────────────────

# cTrader rates every request against one of two budgets, and both are counted
# PER CONNECTION — not per account, not per API key. Two clients sharing a
# socket share the allowance, so the ceiling does not move when the business
# grows; only the number of things competing for it does.
#
# The historical budget is the tight one. A single /report that walks a deal
# history can spend it in under a second, and when it is gone the broker
# refuses — the trading loop's next quote fails for a reason that has nothing
# to do with trading. Waiting a few hundred milliseconds is always cheaper
# than that.
#
# Anything that reads STORED history is charged to the small budget. The set
# below is deliberately generous: classifying a cheap request as historical
# only makes it slower, while the reverse overspends a budget the broker
# enforces on our behalf.
_HISTORICAL_REQUESTS = frozenset({
    "ProtoOAGetTrendbarsReq",
    "ProtoOAGetTickDataReq",
    "ProtoOADealListReq",
    "ProtoOADealListByPositionIdReq",
    "ProtoOADealOffsetListReq",
    "ProtoOAOrderListReq",
    "ProtoOAOrderListByPositionIdReq",
    # Cash-flow history is deliberately absent. tests/test_positioning_claims.py
    # asserts this platform does not even READ it, so that "we cannot touch your
    # money" is a structural fact rather than a promise. Listing it here would
    # class a request that is never sent, and would break that guarantee's test
    # for nothing.
})

_HIST_PER_SEC = float(os.getenv("CTRADER_HIST_RPS") or 5)
_OTHER_PER_SEC = float(os.getenv("CTRADER_RPS") or 50)


def _merge_close_rows(prev, new):
    """Add one more closing part of the SAME position to its row.

    Money and volume are summed; the exit price becomes the volume-weighted
    average; the time and balance are the latest part's. Entry, symbol and side
    belong to the position and are kept.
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
    if new.get("balance") is not None:
        out["balance"] = new["balance"]
    return out


class _RateLimit:
    """A sliding window: at most `allowance` acquisitions in any `per` seconds.

    A window rather than a fixed gap, because the two are different promises.
    A fixed 1/N gap would make five history calls take a full second even on a
    connection that had been idle for an hour, which is a delay the broker
    never asked for. A window spends the burst that is genuinely available and
    only waits once the budget is actually gone.

    The deque holds the timestamps still inside the window, so it is bounded by
    `allowance` and never grows.
    """

    def __init__(self, allowance, per=1.0):
        self._allowance = max(1, int(allowance))
        self._per = float(per)
        self._hits = collections.deque()
        self._lock = threading.Lock()

    def acquire(self):
        """Block until this request fits in the budget. Returns seconds waited."""
        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                cutoff = now - self._per
                while self._hits and self._hits[0] <= cutoff:
                    self._hits.popleft()
                if len(self._hits) < self._allowance:
                    self._hits.append(now)
                    return waited
                # The oldest hit leaves the window first; that is the earliest
                # moment a slot can exist.
                sleep_for = self._hits[0] + self._per - now
            sleep_for = min(max(sleep_for, 0.001), self._per)
            time.sleep(sleep_for)
            waited += sleep_for


def _readable(conn, timeout):
    """True when `conn` has a frame (or part of one) waiting, within `timeout`.

    Never reads. A connection object without a real socket (a test double)
    counts as readable, so the caller reads from it as usual."""
    if getattr(conn, "_buf", b""):
        return True
    sock = getattr(conn, "_sock", None)
    if sock is None:
        return True
    try:
        return bool(select.select([sock], [], [], timeout)[0])
    except (OSError, ValueError):
        return True


class _Conn:
    """One synchronous, authenticated TLS connection to a cTrader proxy.

    Send a request, block until the matching response (by clientMsgId) arrives.
    Heartbeats and unsolicited events are drained transparently. Not safe for
    concurrent use from multiple threads — guard with the broker-level lock.
    """

    def __init__(self, env, access_token, ctid):
        self.env = "live" if str(env).lower() == "live" else "demo"
        self.access_token = access_token
        # 0 is the pre-auth socket used to list accounts. None is not an
        # account: int(None) used to reach the phone as a raw TypeError.
        self.ctid = account_id(ctid, allow_zero=True)
        self._sock = None
        self._buf = b""
        self._mid = 0
        self._last_io = 0.0
        self._lock = threading.Lock()
        # Per connection, because that is the unit the broker meters.
        self._hist_limit = _RateLimit(_HIST_PER_SEC)
        self._other_limit = _RateLimit(_OTHER_PER_SEC)

    # -- framing --------------------------------------------------------------
    def _live_sock(self):
        """The socket, or ConnectionError if another thread closed it.

        close() sets _sock to None from whichever thread drops the pooled
        connection. A request already in flight then died with
        AttributeError ('NoneType' has no attribute 'settimeout'/'recv'),
        which the read-only retry in CtraderBroker._rpc does not catch.
        ConnectionError is retried once on a fresh connection.
        """
        sock = self._sock
        if sock is None:
            raise ConnectionError("cTrader connection closed")
        return sock

    def _send(self, msg):
        self._mid += 1
        cid = str(self._mid)
        pm = ProtoMessage()
        pm.payloadType = msg.payloadType
        pm.payload = msg.SerializeToString()
        pm.clientMsgId = cid
        data = pm.SerializeToString()
        self._live_sock().sendall(struct.pack(">I", len(data)) + data)
        self._last_io = time.time()
        return cid

    def _read_frame(self, timeout=15):
        self._live_sock().settimeout(timeout)
        while len(self._buf) < 4:
            self._buf += self._recv_some()
        (length,) = struct.unpack(">I", self._buf[:4])
        self._buf = self._buf[4:]
        while len(self._buf) < length:
            self._buf += self._recv_some()
        raw, self._buf = self._buf[:length], self._buf[length:]
        pm = ProtoMessage()
        pm.ParseFromString(raw)
        return pm

    def _recv_some(self):
        chunk = self._live_sock().recv(8192)
        if not chunk:
            raise ConnectionError("cTrader connection closed")
        return chunk

    def _await(self, want_client_id, res_cls, timeout=15, accept=None):
        """Read frames until the response for want_client_id arrives. Raises on
        ProtoOAErrorRes. Transparently skips heartbeats and spot/exec events the
        caller did not ask for (caller handles those explicitly when needed)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            pm = self._read_frame(timeout=max(1, int(deadline - time.time())))
            if pm.payloadType == ProtoHeartbeatEvent().payloadType:
                # Reply in kind — the proxy drops connections that stay silent.
                try:
                    hb = ProtoMessage()
                    hb.payloadType = ProtoHeartbeatEvent().payloadType
                    hb.payload = ProtoHeartbeatEvent().SerializeToString()
                    self._sock.sendall(struct.pack(">I", len(hb.SerializeToString())) + hb.SerializeToString())
                except Exception:
                    pass
                continue
            if pm.payloadType == ProtoOAErrorRes().payloadType:
                err = ProtoOAErrorRes()
                err.ParseFromString(pm.payload)
                # The broker's answer to a repeated spot subscription. It means
                # "you are already subscribed", which is the state get_quote
                # wants, and it belongs to a quote request, not to the call
                # that happens to be reading the socket when it arrives.
                # Raising it here is what made unrelated reads (positions,
                # leverage) fail with a subscription error.
                if err.errorCode == "ALREADY_SUBSCRIBED":
                    continue
                raise RuntimeError(f"cTrader error: {err.errorCode} {err.description}")
            # Common-layer error (bad app credentials, throttling, protocol issue).
            # Without this branch the frame is skipped and the server's follow-up
            # close surfaces as a bare "connection closed" with no cause.
            if pm.payloadType == ProtoErrorRes().payloadType:
                err = ProtoErrorRes()
                err.ParseFromString(pm.payload)
                raise RuntimeError(f"cTrader error: {err.errorCode} {err.description}")
            # Order rejections arrive as a DEDICATED event type — skipping it
            # leaves the caller waiting for an ExecutionEvent until timeout.
            if pm.payloadType == ProtoOAOrderErrorEvent().payloadType:
                err = ProtoOAOrderErrorEvent()
                err.ParseFromString(pm.payload)
                raise RuntimeError(f"cTrader order error: {err.errorCode} {err.description}")
            if want_client_id and pm.clientMsgId and pm.clientMsgId != want_client_id:
                continue
            if pm.payloadType == res_cls().payloadType:
                out = res_cls()
                out.ParseFromString(pm.payload)
                # A single request can produce several frames of the same type.
                # An order emits ORDER_ACCEPTED before ORDER_FILLED, and taking
                # the first one means reporting a fill that has not happened:
                # no executionPrice, no positionId, and the caller then hunts
                # for a position that may not exist yet. `accept` lets the
                # caller keep reading until the frame it actually needs.
                if accept is not None and not accept(out):
                    continue
                return out
        raise TimeoutError(f"cTrader: no response for {res_cls.__name__}")

    def _request(self, req, res_cls, timeout=15, accept=None):
        # Ahead of the lock: a thread waiting on the budget must not also be
        # holding the socket, or one slow history call would stall every quote
        # behind it for the whole wait.
        limiter = (self._hist_limit
                   if type(req).__name__ in _HISTORICAL_REQUESTS
                   else self._other_limit)
        limiter.acquire()
        with self._lock:
            cid = self._send(req)
            return self._await(cid, res_cls, timeout, accept=accept)

    # -- lifecycle ------------------------------------------------------------
    def connect(self):
        if not _SDK_OK:
            raise RuntimeError(
                f"cTrader protobuf definitions unavailable: {_SDK_ERR}")
        ctx = ssl.create_default_context()
        raw = socket.create_connection((_HOST[self.env], _PORT), timeout=15)
        self._sock = ctx.wrap_socket(raw, server_hostname=_HOST[self.env])
        # 1. application auth
        try:
            app = ProtoOAApplicationAuthReq()
            app.clientId = cfg.CTRADER_CLIENT_ID
            app.clientSecret = cfg.CTRADER_CLIENT_SECRET
            self._request(app, ProtoOAApplicationAuthRes)
        except Exception as e:
            self.close()
            raise RuntimeError(f"app auth failed ({self.env}): {e}") from e
        # 2. account auth
        try:
            acc = ProtoOAAccountAuthReq()
            acc.ctidTraderAccountId = self.ctid
            acc.accessToken = self.access_token
            self._request(acc, ProtoOAAccountAuthRes)
        except Exception as e:
            self.close()
            raise RuntimeError(f"account auth failed ({self.env} #{self.ctid}): {e}") from e
        return self

    def close(self):
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        self._sock = None


# Connection pool keyed by (env, ctid, access-token fingerprint).  A socket is
# authenticated for one token, not merely for an account id.  Reusing a socket
# after a refresh (or between two users who happen to share a ctid) makes the
# broker answer ``INVALID_REQUEST ... not authorized`` even though the current
# token is valid.
_conns: dict = {}
_pool_lock = threading.Lock()


def _token_key(access_token):
    """Return a non-secret, stable pool key for an access token."""
    return hashlib.sha256(str(access_token or "").encode()).hexdigest()


def account_id(value, *, allow_zero=False):
    """The cTrader account id as an int, or a clear refusal.

    `int(None)` is a TypeError whose text ("not NoneType") was shown on the
    Orders page and the market panel. A missing id is "nothing is selected",
    which the screen can say. 0 is allowed only for the socket that lists
    accounts before any one of them is authenticated.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError("no cTrader account is selected")
    if isinstance(value, int):
        number = value
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("no cTrader account is selected")
        try:
            number = int(text)
        except (TypeError, ValueError):
            raise ValueError("no cTrader account is selected") from None
    if number == 0 and not allow_zero:
        raise ValueError("no cTrader account is selected")
    if number < 0:
        raise ValueError("no cTrader account is selected")
    return number


# One lock per pool key, so a connect takes the lock of ITS account only.
# Connecting is slow (TCP + app auth + account auth, up to 15s each); doing it
# under `_pool_lock` made one slow or broken account stall every other client's
# broker calls, which is exactly what a burst of new sign-ups produces.
_key_locks: dict = {}


def _conn_for(env, access_token, ctid) -> _Conn:
    key = (str(env).lower(), account_id(ctid, allow_zero=True),
           _token_key(access_token))
    with _pool_lock:
        c = _conns.get(key)
        if c and c._sock is not None:
            return c
        klock = _key_locks.setdefault(key, threading.Lock())
    with klock:
        # Another caller for the same account may have connected while this
        # one waited: share its socket rather than open a duplicate.
        with _pool_lock:
            c = _conns.get(key)
            if c and c._sock is not None:
                return c
        c = _Conn(env, access_token, ctid).connect()
        with _pool_lock:
            _conns[key] = c
        return c


def _drop_conn(env, ctid):
    env_key = str(env).lower()
    account = account_id(ctid, allow_zero=True)
    with _pool_lock:
        keys = [key for key in _conns
                if key[0] == env_key and key[1] == account]
        conns = [_conns.pop(key) for key in keys]
        for key in keys:
            _key_locks.pop(key, None)
    for conn in conns:
        conn.close()


# ── Per-user broker class ────────────────────────────────────────────────────

class CtraderBroker:
    """cTrader connector with per-user config (token + account id + env).

    Implements the standard broker interface so user_loop / bot.py can use it.
    Symbol id and price digits are resolved once and cached per connection.
    """

    def __init__(self, user_cfg):
        self._c = user_cfg
        self._sym_id: dict = {}     # "EURUSD" -> symbolId
        self._sym_digits: dict = {}  # symbolId -> price digits
        self._spot_cache: dict = {}  # symbolId -> (bid, ask, ts)

    # -- helpers --------------------------------------------------------------
    def _conn(self):
        return _conn_for(
            getattr(self._c, "CTRADER_ENV", "demo"),
            self._c.CTRADER_ACCESS_TOKEN,
            self._c.CTRADER_ACCOUNT_ID,
        )

    def _ctid(self):
        return account_id(getattr(self._c, "CTRADER_ACCOUNT_ID", None))

    def _rpc(self, req, res_cls, timeout=15):
        """Read-only request with one transparent reconnect. The proxy closes
        idle sockets and the pool can't tell a dead socket from a live one —
        without this, one idle period kills every later call with
        'connection closed'. Order placement must NOT use this (a blind retry
        could double-fill); orders ride the connection get_candles just warmed."""
        try:
            return self._conn()._request(req, res_cls, timeout)
        except (ConnectionError, OSError, TimeoutError):
            _drop_conn(getattr(self._c, "CTRADER_ENV", "demo"), self._ctid())
            return self._conn()._request(req, res_cls, timeout)

    def _load_symbols(self):
        if self._sym_id:
            return
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOASymbolsListRes)
        for s in res.symbol:
            self._sym_id[s.symbolName.replace("/", "").replace("_", "").upper()] = s.symbolId
            # symbol digits live on the detailed symbol; default 5 (3 for JPY)
        # store nothing else here — digits resolved lazily from name

    def list_symbols(self):
        """The symbol names this account's broker lists, normalised and sorted.

        Read-only. It asks the broker for its symbol list and nothing else;
        the platform shows the whole list and says which of it the engine can
        trade (`apex.platform.instruments`).
        """
        self._load_symbols()
        return sorted(self._sym_id)

    def _vol_rules(self, sid):
        """(minVolume, stepVolume) in hundredths-of-a-unit, from the symbol's
        full details. FX is 0.01 lots = 100k hundredths, but gold is 1 oz and
        indices 1 contract — a hard-coded FX step breaks every other class.
        Also caches the symbol's price DIGITS (used to round SL/TP)."""
        if not hasattr(self, "_vol_cache"):
            self._vol_cache = {}
        if not hasattr(self, "_digits_cache"):
            self._digits_cache = {}
        if not hasattr(self, "_leverageid_cache"):
            self._leverageid_cache = {}
        if sid in self._vol_cache:
            return self._vol_cache[sid]
        req = ProtoOASymbolByIdReq()
        req.ctidTraderAccountId = self._ctid()
        req.symbolId.append(sid)
        res = self._rpc(req, ProtoOASymbolByIdRes)
        sym = res.symbol[0] if res.symbol else None
        mn = int(getattr(sym, "minVolume", 0) or 0) or 100_000
        st = int(getattr(sym, "stepVolume", 0) or 0) or mn
        dg = int(getattr(sym, "digits", 0) or 0)
        lev_id = int(getattr(sym, "leverageId", 0) or 0)
        self._vol_cache[sid] = (mn, st)
        if dg:
            self._digits_cache[sid] = dg
        if lev_id:
            self._leverageid_cache[sid] = lev_id
        return mn, st

    def min_units(self, instrument=None):
        """The broker's real minimum order size for `instrument`, IN UNITS.

        The risk layer has to know this. `place_order` raises any order below
        it up to the minimum (`max(mn, ...)`), which is correct for the wire —
        the broker would reject a smaller one — but it happens AFTER position
        sizing, so a size chosen to risk 0.5% could arrive at the broker
        several times larger with nothing checking it again.

        That is live, not hypothetical: 0.5% of $3,221 over a $48 stop is
        0.33 oz of gold, the broker's minimum is 1 oz, and the account has
        been trading gold at ~1.5% risk instead of the configured 0.5%.
        forex.min_units() cannot see this — it returns a generic per-class
        guess (0.01 for metals), so the risk check passed on a number the
        broker was never going to accept.

        Returns None when the broker cannot be asked, so the caller falls back
        to the generic floor rather than treating "unknown" as "no minimum".
        """
        try:
            sid = self._symbol_id(instrument)
            mn, _st = self._vol_rules(sid)
            return (mn or 0) / 100.0 or None
        except Exception as e:
            print(f"[cTrader] min_units({instrument}) unavailable: {e}")
            return None

    def leverage_for(self, instrument=None) -> float:
        """Real leverage the broker allows on `instrument`, in the account's
        actual currency — NOT a flat assumption. Regulated brokers (e.g.
        CySEC/ESMA) cap some instruments well below the FX-major tier
        (~1:30), so sizing every instrument off one global
        LEVERAGE constant can ask for far more margin than the broker will
        actually give, especially for EU clients on FP Markets' Cyprus
        entity. Picks the most conservative (lowest) tier when the symbol
        has volume-tiered leverage. Raises on any failure — callers must
        catch and fall back to the existing static default; this is a
        best-effort refinement, never a hard dependency."""
        sid = self._symbol_id(instrument)
        self._vol_rules(sid)  # populates _leverageid_cache for this symbol
        lev_id = self._leverageid_cache.get(sid)
        leverage = None
        if lev_id:
            lreq = ProtoOAGetDynamicLeverageByIDReq()
            lreq.ctidTraderAccountId = self._ctid()
            lreq.leverageId = lev_id
            lres = self._rpc(lreq, ProtoOAGetDynamicLeverageByIDRes)
            tiers = list(lres.leverage.tiers)
            if tiers:
                leverage = min(t.leverage for t in tiers)
        if not leverage:
            # No per-symbol tier data — fall back to the account's own
            # nominal leverage rather than a hard-coded guess.
            treq = ProtoOATraderReq()
            treq.ctidTraderAccountId = self._ctid()
            tres = self._rpc(treq, ProtoOATraderRes)
            leverage = (getattr(tres.trader, "leverageInCents", 0) or 0) / 100
        # Documented as a plain multiplier (unlike *InCents fields); a value
        # in the hundreds/thousands means it's actually scaled by 100 and we
        # misread it — recover rather than size positions off a bogus number.
        if leverage and leverage > 500:
            leverage = leverage / 100
        if not leverage or leverage <= 0:
            raise ValueError(f"no usable leverage from broker for {instrument}")
        return leverage

    def _symbol_id(self, instrument):
        self._load_symbols()
        name = _to_ct_symbol(instrument or self._c.SYMBOL)
        if name not in self._sym_id:
            raise ValueError(f"cTrader: symbol {name} not offered by this account")
        return self._sym_id[name]

    def _digits(self, instrument):
        """Price decimal places for rounding SL/TP, taken from the broker's
        symbol details. A hard-coded 5 makes cTrader reject the SL/TP amend on
        any instrument with fewer digits as 'invalid precision' — the position
        then reads back unprotected and gets closed 'for safety', so every
        trade on such a symbol opens and instantly closes. Metals quote to 2-3
        digits, so this is live for XAUUSD today."""
        if not hasattr(self, "_digits_cache"):
            self._digits_cache = {}
        try:
            sid = self._symbol_id(instrument)
            if sid not in self._digits_cache:
                self._vol_rules(sid)  # populates _digits_cache from symbol details
            if sid in self._digits_cache:
                return self._digits_cache[sid]
        except Exception:
            pass
        return 3 if "JPY" in _to_ct_symbol(instrument) else 5

    @staticmethod
    def _scale(instrument):
        # cTrader transmits prices as integers scaled by 1e5 for FX.
        return 100000.0

    # -- market data ----------------------------------------------------------
    def get_quote(self, instrument=None):
        """Return the broker quote and the timestamp at which it was received.

        Position screens need the timestamp as well as bid/ask so an old spot
        cannot be presented as current.  Keep ``get_bid_ask`` as the public
        compatibility method used by the trading loop.
        """
        sym = _to_ct_symbol(instrument or self._c.SYMBOL)
        sid = self._symbol_id(instrument)
        now = time.time()
        cached = self._spot_cache.get(sid)
        if cached and now - cached[2] < 3:
            return cached
        conn = self._conn()
        with conn._lock:
            req = ProtoOASubscribeSpotsReq()
            req.ctidTraderAccountId = self._ctid()
            req.symbolId.append(sid)
            cid = conn._send(req)
            # Wait for the first spot event carrying bid+ask for this symbol AND
            # for the broker's answer to our own subscribe request. Stopping at
            # the price alone left that answer in the socket whenever the spot
            # arrived first, and a repeated subscribe is answered with an error
            # (ALREADY_SUBSCRIBED): the next, unrelated request read it and
            # failed with it.
            deadline = now + 8
            bid = ask = None
            answered = False
            sub_res = ProtoOASubscribeSpotsRes().payloadType
            err_res = ProtoOAErrorRes().payloadType
            while time.time() < deadline and not (bid and ask and answered):
                # Once the price is in hand, the answer is a courtesy: give it a
                # moment, never the whole budget. Asked with select() rather
                # than a short read timeout, because a read that times out
                # halfway through a frame loses the framing for good.
                if bid and ask and not _readable(conn, 1.5):
                    break
                pm = conn._read_frame(timeout=8)
                if pm.payloadType == ProtoOASpotEvent().payloadType:
                    ev = ProtoOASpotEvent()
                    ev.ParseFromString(pm.payload)
                    if ev.symbolId == sid:
                        if ev.bid:
                            bid = ev.bid / self._scale(sym)
                        if ev.ask:
                            ask = ev.ask / self._scale(sym)
                elif pm.payloadType == ProtoHeartbeatEvent().payloadType:
                    continue
                elif pm.clientMsgId == cid and pm.payloadType in (sub_res, err_res):
                    answered = True
                    if pm.payloadType == err_res:
                        err = ProtoOAErrorRes()
                        err.ParseFromString(pm.payload)
                        if err.errorCode != "ALREADY_SUBSCRIBED":
                            raise RuntimeError(
                                f"cTrader error: {err.errorCode} {err.description}")
        if not bid or not ask:
            raise RuntimeError(f"cTrader: no spot price for {sym}")
        received_at = time.time()
        self._spot_cache[sid] = (bid, ask, received_at)
        return bid, ask, received_at

    def get_bid_ask(self, instrument=None):
        bid, ask, _received_at = self.get_quote(instrument)
        return bid, ask

    def get_price(self, instrument=None):
        bid, ask = self.get_bid_ask(instrument)
        return round((bid + ask) / 2, 6)

    def get_candles(self, instrument=None, interval=None, limit=None, to_ts=None):
        """Trendbars, oldest first. Shared across accounts — see apex/candle_cache.

        Trendbars are public market data: EURUSD M5 bars are the same for every
        account, and the only per-account part of the request is which socket it
        travels down. cTrader allows 5 historical requests per second PER
        CONNECTION regardless of how many accounts are authorised through it, so
        one copy per user put a ceiling of roughly 187 concurrent clients on the
        whole product. The cache collapses those into one fetch.

        The live quote (`get_price`) is deliberately NOT cached: the spread
        check depends on it being current.
        """
        return candle_cache.get(
            lambda: self._get_candles_uncached(instrument, interval, limit, to_ts),
            instrument=instrument or self._c.SYMBOL,
            interval=interval or self._c.TIMEFRAME,
            limit=limit, to_ts=to_ts)

    def _get_candles_uncached(self, instrument=None, interval=None, limit=None,
                              to_ts=None):
        """The real fetch. Called on a cache miss, and by nothing else.

        `to_ts` (unix seconds) ends the window somewhere other than now, which
        is what lets a caller page backwards through history: fetch, then ask
        again ending one second before the oldest bar received. Without it the
        window is always anchored to the present and only ever returns the most
        recent `limit` bars, so no amount of calling could build a corpus.
        """
        sym = _to_ct_symbol(instrument or self._c.SYMBOL)
        sid = self._symbol_id(instrument)
        period_name = _period().get(interval or self._c.TIMEFRAME, "M5")
        count = min(limit or getattr(self._c, "CANDLES", 200), 1000)
        req = ProtoOAGetTrendbarsReq()
        req.ctidTraderAccountId = self._ctid()
        req.symbolId = sid
        req.period = getattr(ProtoOATrendbarPeriod, period_name)
        req.count = count
        # fromTimestamp/toTimestamp are REQUIRED protobuf fields — omitting
        # `from` rejects every request. Window = count bars back from `to_ts`
        # (default now).
        period_sec = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800,
                      "H1": 3600, "H4": 14400, "D1": 86400}.get(period_name, 300)
        end_ms = int((to_ts if to_ts else time.time()) * 1000)
        req.toTimestamp = end_ms
        req.fromTimestamp = end_ms - (count + 5) * period_sec * 1000
        res = self._rpc(req, ProtoOAGetTrendbarsRes, timeout=20)
        scale = self._scale(sym)
        out = []
        for tb in res.trendbar:
            low = tb.low / scale
            out.append({
                "time": tb.utcTimestampInMinutes * 60,
                "open": (tb.low + tb.deltaOpen) / scale,
                "high": (tb.low + tb.deltaHigh) / scale,
                "low": low,
                "close": (tb.low + tb.deltaClose) / scale,
                # Some broker trendbar payloads omit volume. Volume is not
                # used by the rule evaluator, so preserve the bar with a
                # documented zero rather than failing the whole market read
                # with float(None).
                "volume": float(getattr(tb, "volume", 0) or 0),
            })
        out.sort(key=lambda x: x["time"])
        return out

    def get_balance(self):
        if getattr(self._c, "PAPER_TRADING", True):
            return self._c.PAPER_BALANCE
        req = ProtoOATraderReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOATraderRes)
        # balance is in cents of the deposit currency (moneyDigits)
        money_digits = getattr(res.trader, "moneyDigits", 2) or 2
        bal = res.trader.balance / (10 ** money_digits)
        # Raw log — if this ever disagrees with the cTrader app, the line
        # pins down whether the API sent it or we mis-scaled it.
        print(f"[cTrader] balance ctid={self._ctid()} raw={res.trader.balance} digits={money_digits} -> {bal:.2f}")
        return bal

    def get_closed_deal_pnl(self, position_id, lookback_ms=None):
        """Authoritative net P&L for a position that just closed at the broker
        (SL/TP hit server-side), read straight from cTrader's own deal
        history — the exact same number the client sees in the cTrader app's
        History tab. Callers were estimating this from the account balance
        delta between polling ticks, which silently mixes in any OTHER
        position that also closed in the same window (multi-position mode)
        and doesn't include swap — this is the real one. Never raises;
        returns None so callers fall back to their own estimate.
        """
        if getattr(self._c, "PAPER_TRADING", True):
            return None
        try:
            now_ms = int(time.time() * 1000)
            req = ProtoOADealListReq()
            req.ctidTraderAccountId = self._ctid()
            req.toTimestamp = now_ms
            req.fromTimestamp = now_ms - (lookback_ms or 20 * 60 * 1000)
            req.maxRows = 50
            res = self._rpc(req, ProtoOADealListRes)
            for d in res.deal:
                if d.positionId != int(position_id):
                    continue
                if not d.HasField("closePositionDetail"):
                    continue  # this is the opening leg, not the close
                cpd = d.closePositionDetail
                money_digits = (getattr(cpd, "moneyDigits", 0)
                                or getattr(d, "moneyDigits", 0) or 2)
                scale = 10 ** money_digits
                gross = cpd.grossProfit / scale
                swap = cpd.swap / scale
                commission = abs(cpd.commission) / scale
                net = round(gross + swap - commission, 2)
                # Everything else the close already told us, and that the
                # journal was leaving blank while making this very call.
                #
                # `exitPrice` is the deal's own execution price — the trade
                # journal was recording None for it on this path, so a closed
                # trade showed no exit, no R multiple and no exit marker on the
                # replay, all while the exact number sat in this response.
                #
                # `balance` is cTrader's OWN post-close account balance. The
                # loop was recording its local running figure instead, which on
                # this path is never advanced — so every broker-closed trade
                # was filed with the balance from BEFORE its own P&L.
                _exit = None
                try:
                    _exit = float(d.executionPrice) or None
                except Exception:
                    pass
                _entry = None
                try:
                    _entry = float(cpd.entryPrice) or None
                except Exception:
                    pass
                _bal = None
                try:
                    if cpd.HasField("balance"):
                        _bal = cpd.balance / scale
                except Exception:
                    pass
                _closed_at = None
                try:
                    _closed_at = int(d.executionTimestamp) // 1000 or None
                except Exception:
                    pass
                print(f"[cTrader] closed-deal pnl positionId={position_id} "
                      f"gross={gross:.2f} swap={swap:.2f} commission={commission:.2f} -> net={net:.2f}")
                return {"netPnl": net, "grossPnl": round(gross, 2),
                        "swap": round(swap, 2), "commissionUsd": round(commission, 2),
                        "exitPrice": _exit, "entryPrice": _entry,
                        "balance": _bal, "closedAt": _closed_at}
        except Exception as e:
            print(f"[cTrader] get_closed_deal_pnl lookup failed: {e}")
        return None

    def get_deal_history(self, from_ts, to_ts, max_pages=40):
        """Every CLOSING deal between two unix timestamps, keyed by position id.

        This exists for the journal backfill. `get_closed_deal_pnl` answers for
        one position inside a 20-minute window, which is the right shape while
        the loop is running and the wrong one for reconstructing months of
        history — it would be one request per trade, against a 5/s historical
        budget shared by every user on the connection.

        Pages on `hasMore`, oldest window first, and stops at `max_pages` so a
        wide range can never turn into an unbounded scan.

        SIDE IS DERIVED FROM ARITHMETIC, NOT FROM THE DEAL'S OWN tradeSide.
        A closing deal's trade side is the OPPOSITE of the position it closes —
        a long is closed by a sell — and a backfill that got that backwards
        would silently invert the direction of every historical trade, which is
        far worse than leaving it blank. Price and profit cannot be misread the
        same way: a position was long exactly when the exit moved the same way
        as the profit. When entry, exit or gross is missing, or the price did
        not move, the side stays None and the caller leaves the gap alone.

        Returns {"ok": bool, "deals": {positionId(str): {...}}}. `ok` is what
        separates "the account had no trades" from "we could not ask" — a
        caller that writes to a journal must never confuse the two.
        """
        out, opened, ok, truncated = {}, {}, False, False
        if getattr(self._c, "PAPER_TRADING", True):
            return {"ok": True, "deals": out}
        self._load_symbols()
        id2name = {v: k for k, v in self._sym_id.items()}
        cur = int(from_ts) * 1000
        end = int(to_ts) * 1000
        try:
            for _ in range(max_pages):
                if cur >= end:
                    break
                req = ProtoOADealListReq()
                req.ctidTraderAccountId = self._ctid()
                req.fromTimestamp = cur
                req.toTimestamp = end
                req.maxRows = 500
                res = self._rpc(req, ProtoOADealListRes)
                ok = True
                newest = cur
                for d in res.deal:
                    try:
                        newest = max(newest, int(d.executionTimestamp))
                    except Exception:
                        pass
                    if not d.HasField("closePositionDetail"):
                        # The OPENING leg. Its execution time is when the trade
                        # actually started, which is the one thing the journal
                        # needs for a duration and cannot derive from anything
                        # else. Keep the earliest, since a position can be
                        # built from several fills.
                        try:
                            _pid = str(d.positionId)
                            _t = int(d.executionTimestamp) // 1000
                            if _t and (_pid not in opened or _t < opened[_pid]):
                                opened[_pid] = _t
                        except Exception:
                            pass
                        continue
                    cpd = d.closePositionDetail
                    digits = (getattr(cpd, "moneyDigits", 0)
                              or getattr(d, "moneyDigits", 0) or 2)
                    scale = 10 ** digits
                    gross = cpd.grossProfit / scale
                    swap = cpd.swap / scale
                    comm = abs(cpd.commission) / scale
                    entry = exit_ = None
                    try:
                        entry = float(cpd.entryPrice) or None
                    except Exception:
                        pass
                    try:
                        exit_ = float(d.executionPrice) or None
                    except Exception:
                        pass
                    side = None
                    if entry and exit_ and gross and exit_ != entry:
                        side = "BUY" if ((exit_ - entry) > 0) == (gross > 0) else "SELL"
                    bal = None
                    try:
                        if cpd.HasField("balance"):
                            bal = cpd.balance / scale
                    except Exception:
                        pass
                    row = {
                        "positionId": str(d.positionId),
                        "symbol": id2name.get(d.symbolId, str(d.symbolId)),
                        # A close can be partial. Prefer the broker's explicit
                        # closed volume and fall back to the deal volume for
                        # older protobuf replies that omit it.
                        "units": round((getattr(cpd, "closedVolume", 0)
                                         or getattr(d, "volume", 0)) / 100.0, 8),
                        "netPnl": round(gross + swap - comm, 2),
                        "grossPnl": round(gross, 2),
                        "swap": round(swap, 2),
                        "commissionUsd": round(comm, 2),
                        "entryPrice": entry,
                        "exitPrice": exit_,
                        "side": side,
                        "balance": bal,
                        "closedAt": int(d.executionTimestamp) // 1000,
                    }
                    pid = str(d.positionId)
                    # A position closed in parts has one closing deal per part.
                    # Keying by position id and overwriting kept only the LAST
                    # part, so its P&L, volume and win/loss were wrong. Added up
                    # instead — still one row per position, which is what every
                    # caller indexes by.
                    out[pid] = _merge_close_rows(out[pid], row) if pid in out else row
                if not getattr(res, "hasMore", False):
                    break
                if newest <= cur:
                    break              # no forward progress; stop rather than spin
                cur = newest + 1
            else:
                # The page budget ran out while the broker still had more. Said,
                # not swallowed: a history that stops silently looks complete.
                truncated = True
        except Exception as e:
            print(f"[cTrader] deal history {from_ts}..{to_ts} failed: {e}")
            return {"ok": ok, "deals": out, "error": str(e)[:200]}
        # Attach the open time to the close it belongs to. Only where the
        # opening leg was inside the same window — a position opened before it
        # has no recoverable start, and an absent duration is the honest answer.
        for _pid, _row in out.items():
            if _pid in opened:
                _row["openedAt"] = opened[_pid]
                if _row.get("closedAt"):
                    _row["durationS"] = max(0, _row["closedAt"] - opened[_pid])
        res_out = {"ok": ok, "deals": out}
        if truncated:
            res_out["truncated"] = True
        return res_out

    # -- positions ------------------------------------------------------------
    def get_open_position(self, instrument=None):
        """Open position for the symbol, or None when the account is FLAT.

        MUST raise on failure instead of returning None: a swallowed error here
        told the loop "you're flat" while a position was open, so it stacked a
        fresh entry every tick (2.72 lots of AUDUSD from 0.34-lot orders)."""
        if getattr(self._c, "PAPER_TRADING", True):
            return None
        sym = _to_ct_symbol(instrument or self._c.SYMBOL)
        sid = self._symbol_id(instrument)
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOAReconcileRes)
        for p in res.position:
            td = p.tradeData
            if td.symbolId != sid:
                continue
            side = "BUY" if td.tradeSide == ProtoOATradeSide.BUY else "SELL"
            return {
                "instrument": sym,
                "side": side,
                "units": round(td.volume / 100.0, 8),  # cTrader volume = units × 100; fractional allowed
                "symbol": instrument or self._c.SYMBOL,
                # position price/SL/TP are plain doubles (unlike trendbar ints)
                "entryPrice": p.price if p.price else None,
                "stopLoss": p.stopLoss if p.HasField("stopLoss") else None,
                "takeProfit": p.takeProfit if p.HasField("takeProfit") else None,
                "sl": p.stopLoss if p.HasField("stopLoss") else None,
                "tp": p.takeProfit if p.HasField("takeProfit") else None,
                "openTime": td.openTimestamp,
                "positionId": p.positionId,
            }
        return None

    def get_all_positions(self):
        """Every open position on the account (multi-position mode). Maps the
        cTrader symbolId back to a name via the loaded symbol table."""
        if getattr(self._c, "PAPER_TRADING", True):
            return []
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOAReconcileRes)
        self._load_symbols()
        id2name = {v: k for k, v in self._sym_id.items()}
        out = []
        for p in res.position:
            td = p.tradeData
            row = {
                "symbol": id2name.get(td.symbolId, str(td.symbolId)),
                "side": "BUY" if td.tradeSide == ProtoOATradeSide.BUY else "SELL",
                "units": round(td.volume / 100.0, 8),  # fractional allowed
                "entryPrice": p.price if p.price else None,
                "stopLoss": p.stopLoss if p.HasField("stopLoss") else None,
                "takeProfit": p.takeProfit if p.HasField("takeProfit") else None,
                "positionId": p.positionId,
            }
            # These fields are present in the vendored ProtoOAPosition schema
            # (and openTimestamp in its ProtoOATradeData). Read only fields the
            # wire message actually defines; do not infer broker state.
            if td.HasField("openTimestamp"):
                row["openTime"] = td.openTimestamp
            if td.HasField("label"):
                # ENGINE_ORDER_LABEL on positions this engine opened; any other
                # value (or none) is how a manual trade is told apart.
                row["label"] = td.label
            if p.HasField("swap"):
                digits = getattr(p, "moneyDigits", 0) or 2
                row["swap"] = p.swap / (10 ** digits)
            if p.HasField("commission"):
                digits = getattr(p, "moneyDigits", 0) or 2
                row["commission"] = p.commission / (10 ** digits)
            if p.HasField("usedMargin"):
                digits = getattr(p, "moneyDigits", 0) or 2
                row["usedMargin"] = p.usedMargin / (10 ** digits)
            if p.HasField("utcLastUpdateTimestamp"):
                row["lastUpdateTime"] = p.utcLastUpdateTimestamp
            out.append(row)
        return out

    def get_pending_orders(self):
        """Orders that are placed but not yet filled.

        Same ProtoOAReconcileReq that get_all_positions() already sends —
        the response carries `position` AND `order`, and only the first half
        was ever read. This adds no request to the account's rate budget.

        Read-only. Nothing here places, amends or cancels anything.

        In PAPER mode this returns [] because there genuinely are no broker
        orders — the paper path never sends one. That is a fact about the
        mode, not a placeholder standing in for a call we could not make.
        """
        if getattr(self._c, "PAPER_TRADING", True):
            return []
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOAReconcileRes)
        self._load_symbols()
        id2name = {v: k for k, v in self._sym_id.items()}
        out = []
        for o in res.order:
            td = o.tradeData
            out.append({
                "orderId": o.orderId,
                "symbol": id2name.get(td.symbolId, str(td.symbolId)),
                "side": ("BUY" if td.tradeSide == ProtoOATradeSide.BUY
                         else "SELL"),
                "units": round(td.volume / 100.0, 8),
                "orderType": (ProtoOAOrderType.Name(o.orderType)
                              if o.HasField("orderType") else None),
                "status": (ProtoOAOrderStatus.Name(o.orderStatus)
                           if o.HasField("orderStatus") else None),
                "limitPrice": o.limitPrice if o.HasField("limitPrice") else None,
                "stopPrice": o.stopPrice if o.HasField("stopPrice") else None,
                "stopLoss": o.stopLoss if o.HasField("stopLoss") else None,
                "expiresAt": (o.expirationTimestamp
                              if o.HasField("expirationTimestamp") else None),
            })
        return out

    def get_positions_pnl(self):
        """cTrader's OWN unrealised P&L per open position.

        This is the number the client sees in their cTrader terminal, and it is
        the reason this method exists. Everything else here priced a position by
        re-reading candles and multiplying — which drifts from the broker for
        three reasons no amount of care fixes locally: the candle close is not
        the bid/ask the position is actually marked at, swap accrues daily and
        is invisible to us, and the entry commission is already deducted on the
        broker's side. A client comparing the two screens sees two different
        numbers for the same trade and has no way to know which is real.

        `netUnrealizedPnL` is net of swap and commission, so summing it over
        every position gives exactly cTrader's

            Equity = Balance + Unrealised P&L

        Cost is ONE non-historical request. That matters: cTrader allows 50/s
        for these against 5/s for historical data, so this is far cheaper than
        the per-symbol candle reads it replaces, not more expensive.

        Returns {positionId(str): net_pnl_float} — empty dict when the account
        is flat. Raises on a broker failure, because a caller must be able to
        tell "no positions" from "we could not ask"; silently returning {} would
        turn an outage into a confident report of zero.
        """
        if getattr(self._c, "PAPER_TRADING", True):
            return {}
        req = ProtoOAGetPositionUnrealizedPnLReq()
        req.ctidTraderAccountId = self._ctid()
        res = self._rpc(req, ProtoOAGetPositionUnrealizedPnLRes)
        # moneyDigits is REQUIRED on this response, but defaulting to 2 rather
        # than trusting that keeps a malformed reply from moving the decimal
        # point on a client's equity by two places.
        digits = getattr(res, "moneyDigits", 2) or 2
        scale = 10 ** digits
        out = {}
        for row in res.positionUnrealizedPnL:
            try:
                out[str(row.positionId)] = row.netUnrealizedPnL / scale
            except Exception:
                continue
        return out

    def get_open_trades(self):
        pos = self.get_open_position(self._c.SYMBOL)
        return [pos] if pos else []

    def amend_sltp(self, position_id, sl=None, tp=None, instrument=None):
        """REPLACE the SL and TP on an existing position. Both of them.

        This is not a partial update. ProtoOAAmendPositionSLTPReq carries
        `stopLoss` and `takeProfit` as proto2 OPTIONAL fields, so a value the
        caller omits is genuinely absent from the wire message — and the server
        treats absent as "no protection", not as "leave it alone". Amending
        only the stop therefore DELETES the take-profit.

        Confirmed on the owner's live account, not inferred:

            order    BUY GBPUSD units=5848 @~1.36441 SL=1.36138 TP=1.37047
            trail    STOP_MOVED GBPUSD sl=1.36168        (amend, sl only)
            broker   position now reports takeProfit: None

        The position could no longer reach its own target; only the stop, a
        discretionary exit or the weekend flatten could close it. Every caller
        must pass BOTH values — pass the position's current tp to keep it —
        and tests/test_trailing_keeps_tp.py enforces that at every call site.

        Fail-soft: a failed amend never raises into the loop (the existing
        stop stays attached), so it can't close a good trade."""
        try:
            am = ProtoOAAmendPositionSLTPReq()
            am.ctidTraderAccountId = self._ctid()
            am.positionId = int(position_id)
            dg = self._digits(instrument or self._c.SYMBOL)
            if sl is not None:
                am.stopLoss = round(float(sl), dg)
            if tp is not None:
                am.takeProfit = round(float(tp), dg)
            self._conn()._request(am, ProtoOAExecutionEvent, timeout=15)
            return True
        except Exception as e:
            print(f"[cTrader] amend_sltp failed: {e}")
            return False

    # -- orders ---------------------------------------------------------------
    def place_order(self, side, units, instrument=None, sl=None, tp=None,
                     client_order_id=None):
        # Accepted for interface parity with MT5Broker (whose durable queue
        # relies on it to make a caller's retry idempotent) but unused here:
        # a cTrader order is a single synchronous broker call with no
        # separate durable-queue append to deduplicate, so there is nothing
        # for this id to key off on this side.
        sym = _to_ct_symbol(instrument or self._c.SYMBOL)
        if getattr(self._c, "PAPER_TRADING", True):
            print(f"[PAPER][cTrader] {side} {units} {sym} sl={sl} tp={tp}")
            return {"orderId": f"CT_PAPER_{int(time.time()*1000)}", "status": "FILLED"}
        sid = self._symbol_id(instrument)
        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = self._ctid()
        req.symbolId = sid
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = ProtoOATradeSide.BUY if side == "BUY" else ProtoOATradeSide.SELL
        # cTrader volume is in units × 100 (hundredths of a unit). Min/step
        # differ per instrument class (FX 0.01 lot = 1,000 units; gold 1 oz;
        # indices 1 contract) — ask the broker instead of assuming FX.
        vol_h = int(round(float(units) * 100))
        try:
            mn, st = self._vol_rules(sid)
        except Exception:
            # Fail SAFE per class: applying the FX 0.01-lot floor (100k) to a
            # fractional-unit instrument would inflate the order by orders of
            # magnitude if the symbol-details RPC hiccups. For non-FX never
            # inflate — send the requested size and let the broker reject a
            # sub-minimum order.
            from apex import forex as _fx
            if _fx._is_fx(_fx._norm(instrument or self._c.SYMBOL)):
                mn, st = 100_000, 100_000
            else:
                mn, st = 1, 1
        req.volume = max(mn, (vol_h // st) * st)
        # Slippage ceiling, when the operator has set one. MARKET takes
        # whatever the book offers; MARKET_RANGE refuses a fill further than
        # `slippageInPoints` from the price we actually decided on, and a
        # refused entry is recoverable in a way a bad fill is not.
        #
        # The base price must be the side we would cross — ask to buy, bid to
        # sell — or the range is measured from the wrong end of the spread and
        # silently allows a whole spread more than asked for. If the quote
        # cannot be read, the order stays MARKET: sending MARKET_RANGE without
        # a base price would let the broker choose the reference itself, which
        # is the protection removed while appearing to be present.
        req.label = ENGINE_ORDER_LABEL
        # The side we would cross — ask to buy, bid to sell. Read once; it is
        # the reference for both the slippage range and the relative SL/TP.
        _base = 0.0
        _slip = effective_slippage_points(self._c)
        if _slip > 0 or sl or tp:
            try:
                _bid, _ask = self.get_bid_ask(instrument)
                _base = float(_ask if side == "BUY" else _bid)
            except Exception:
                _base = 0.0
        if _slip > 0:
            if _base > 0:
                req.orderType = ProtoOAOrderType.MARKET_RANGE
                req.slippageInPoints = _slip
                req.baseSlippagePrice = _base
            else:
                print(f"[cTrader] no quote for {sym} — sending MARKET without "
                      f"a slippage ceiling")
        # SL/TP ON THE ORDER. The protocol does not accept an absolute
        # stopLoss/takeProfit on a MARKET order, but it does accept
        # relativeStopLoss/relativeTakeProfit (ProtoOANewOrderReq fields 19
        # and 20, int64, 1/100000 of a price unit, applied from the fill).
        # They used to be left off because a raw 1e-5 distance is not a whole
        # number of ticks on gold ("invalid precision"); `_relative_points`
        # rounds to the symbol's digits, which is what the broker checks. So
        # the position is protected from the moment it exists, instead of one
        # amend round trip later. The absolute amend below still runs: it
        # moves the stop to the exact intended price and is the fallback when
        # these fields could not be stated.
        _rel_set = False
        if _base > 0 and (sl or tp):
            try:
                _dg = self._digits(instrument)
            except Exception:
                _dg = None
            if _dg is not None:
                _rsl = _relative_points(side, _base, sl, _dg, "sl") if sl else None
                _rtp = _relative_points(side, _base, tp, _dg, "tp") if tp else None
                if _rsl:
                    req.relativeStopLoss = _rsl
                    _rel_set = True
                if _rtp:
                    req.relativeTakeProfit = _rtp
                    _rel_set = True
        try:
            res = self._conn()._request(
                req, ProtoOAExecutionEvent, timeout=20,
                accept=_is_terminal_execution)
        except Exception as e:
            print(f"[cTrader] order failed {side} {units} {sym}: {e}")
            raise
        execution_error = str(getattr(res, "errorCode", "") or "").strip()
        _et = _exec_name(getattr(res, "executionType", None))
        if _rel_set and (execution_error or _et in (
                "ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED")):
            # An EXPLICIT refusal: nothing filled, so a resend cannot double
            # the position (a timeout raised above and is never resent). The
            # broker may dislike the stated distances (minimum stop distance,
            # precision) where it would accept the plain order plus the amend
            # that protected every trade before this change. Once, loudly.
            print(f"[cTrader] {sym}: order with SL/TP attached was refused "
                  f"({execution_error or _et}) — resending once without "
                  f"them; the post-fill amend will attach the stop")
            req.ClearField("relativeStopLoss")
            req.ClearField("relativeTakeProfit")
            try:
                res = self._conn()._request(
                    req, ProtoOAExecutionEvent, timeout=20,
                    accept=_is_terminal_execution)
            except Exception as e:
                print(f"[cTrader] order failed {side} {units} {sym}: {e}")
                raise
            execution_error = str(getattr(res, "errorCode", "") or "").strip()
            _et = _exec_name(getattr(res, "executionType", None))
        if execution_error:
            err = f"cTrader order error: {execution_error}"
            print(f"[cTrader] order failed {side} {units} {sym}: {err}")
            raise RuntimeError(err)
        if _et in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"):
            err = f"cTrader rejected the order: {_et}"
            print(f"[cTrader] order failed {side} {units} {sym}: {err}")
            raise RuntimeError(err)
        fill = None
        if res.HasField("order") and res.order.HasField("executionPrice"):
            fill = res.order.executionPrice
        pid = res.position.positionId if res.HasField("position") else None
        if _et not in _TERMINAL_EXEC and not pid:
            for _try in range(3):
                time.sleep(0.3 * (_try + 1))
                try:
                    pos = self.get_open_position(instrument)
                    pid = (pos or {}).get("positionId")
                    if pid:
                        break
                except Exception:
                    pass
            if not pid:
                err = ("cTrader order has no terminal execution confirmation "
                       "and no open position")
                print(f"[cTrader] order failed {side} {units} {sym}: {err}")
                raise RuntimeError(err)
        # ── HARD GUARANTEE: the stop must live AT THE BROKER. We attach it via
        # an ABSOLUTE-price amend right after the fill (relative SL/TP on the
        # order failed 'invalid precision' on non-FX). We only PANIC
        # (close the position) if, after everything, the broker still shows NO
        # stop on the position. A failed amend on an already-protected position
        # must NOT close a valid trade (the false-negative that rejected
        # EURUSD buys).
        if sl or tp:
            if not pid:
                for _try in range(3):
                    time.sleep(0.3 * (_try + 1))
                    try:
                        pos = self.get_open_position(instrument)
                        pid = (pos or {}).get("positionId")
                        if pid:
                            break
                    except Exception:
                        pass
            amend_ok = False
            if pid:
                for _try in range(3):
                    try:
                        if _try > 0:
                            time.sleep(0.5 * _try)
                            # A fast market can cross the intended stop
                            # during the retry delay — the broker then rejects
                            # the amend as an invalid price every time, and we
                            # burn the rest of the retry budget (and exposure
                            # time) on a request that can never succeed. Bail
                            # out to the immediate safety-close instead.
                            try:
                                bid, ask = self.get_bid_ask(instrument)
                                cur = (bid + ask) / 2 if (bid and ask) else 0
                                if cur:
                                    if sl and ((side == "BUY" and cur <= sl) or
                                               (side == "SELL" and cur >= sl)):
                                        print(f"[cTrader] price already crossed "
                                              f"intended stop for {sym} — "
                                              f"skipping remaining amend retries")
                                        break
                            except Exception:
                                pass
                        am = ProtoOAAmendPositionSLTPReq()
                        am.ctidTraderAccountId = self._ctid()
                        am.positionId = int(pid)
                        dg = self._digits(instrument)
                        if sl:
                            am.stopLoss = round(float(sl), dg)
                        if tp:
                            am.takeProfit = round(float(tp), dg)
                        self._conn()._request(am, ProtoOAExecutionEvent, timeout=15)
                        amend_ok = True
                        break
                    except Exception as e:
                        print(f"[cTrader] SL/TP amend attempt {_try+1}/3 failed: {e}")
            else:
                print(f"[cTrader] WARNING: no positionId after fill for {sym}")
            protected = amend_ok
            if not protected:
                time.sleep(1.0)
                try:
                    pos2 = self.get_open_position(instrument)
                    protected = bool(pos2 and pos2.get("stopLoss"))
                except Exception:
                    protected = False
            if not protected and sl:
                # Do NOT raise here: the position already opened and filled at
                # the broker — an exception at this point used to get caught
                # by the caller as "order failed" and silently discarded, so
                # this real open+forced-close round trip (and its P&L) never
                # reached the trade log or the user. Return it as a completed
                # trade instead so the caller can price and report it.
                print(f"[cTrader] CRITICAL {sym}: no stop-loss could be "
                      f"attached — safety-closing the position now")
                close_res, close_err = None, None
                for _ctry in range(3):
                    if _ctry:
                        time.sleep(0.5 * _ctry)
                    close_err = None
                    try:
                        close_res = self.close_position(instrument)
                    except Exception as ce:
                        close_err = ce
                        close_res = None
                    if close_err is None and close_res:
                        break
                    print(f"[cTrader] CRITICAL {sym}: safety close attempt "
                          f"{_ctry + 1}/3 failed ({close_err})")
                if close_err is not None or not close_res:
                    # The safety close ITSELF failed. Swallowing this and
                    # still returning SAFETY_CLOSED was the worst reachable
                    # state in the codebase: a real position, open at the
                    # broker with NO stop-loss attached, reported upstream as
                    # safely closed — so nothing retried it and nothing told
                    # the client. Name it for what it is.
                    print(f"[cTrader] CRITICAL {sym}: stop-loss attach failed "
                          f"AND the safety close failed 3 times ({close_err}) — "
                          f"position is OPEN AND UNPROTECTED")
                    return {"orderId": str(getattr(res.order, "orderId", "")),
                            "status": "UNPROTECTED", "fillPrice": fill,
                            "reason": "the broker rejected the stop-loss and the "
                                      "safety close did not go through — the "
                                      "position is open with no stop"}
                return {"orderId": str(getattr(res.order, "orderId", "")),
                        "status": "SAFETY_CLOSED", "fillPrice": fill,
                        "exitFillPrice": (close_res or {}).get("fillPrice"),
                        "commissionUsd": (close_res or {}).get("commissionUsd", 0.0),
                        "reason": "could not attach stop-loss at the broker — "
                                  "position closed immediately for safety"}
        return {"orderId": str(getattr(res.order, "orderId", "")),
                "status": "FILLED", "fillPrice": fill}

    def close_position(self, instrument=None, client_order_id=None):
        # Same interface-parity note as place_order() above.
        sym = _to_ct_symbol(instrument or self._c.SYMBOL)
        if getattr(self._c, "PAPER_TRADING", True):
            return {"status": "FILLED"}
        pos = self.get_open_position(instrument)
        if not pos:
            return {"status": "FLAT"}
        req = ProtoOAClosePositionReq()
        req.ctidTraderAccountId = self._ctid()
        req.positionId = pos["positionId"]
        req.volume = int(round(pos["units"] * 100))  # fractional-safe (0.34 oz → 34)
        try:
            res = self._conn()._request(
                req, ProtoOAExecutionEvent, timeout=20,
                accept=_is_terminal_execution)
        except Exception as e:
            print(f"[cTrader] close failed {sym}: {e}")
            raise
        execution_error = str(getattr(res, "errorCode", "") or "").strip()
        if execution_error:
            err = f"cTrader close error: {execution_error}"
            print(f"[cTrader] close failed {sym}: {err}")
            raise RuntimeError(err)
        execution_type = _exec_name(getattr(res, "executionType", None))
        if execution_type not in _TERMINAL_EXEC:
            err = ("cTrader close has no terminal execution confirmation: "
                   f"{execution_type or 'unknown'}")
            print(f"[cTrader] close failed {sym}: {err}")
            raise RuntimeError(err)
        if execution_type in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"):
            err = f"cTrader close rejected: {execution_type}"
            print(f"[cTrader] close failed {sym}: {err}")
            raise RuntimeError(err)
        fill = None
        if res.HasField("order") and res.order.HasField("executionPrice"):
            fill = res.order.executionPrice
        if fill is None:
            # The execution event didn't carry a fill price (happens on some
            # close confirmations) — the caller's fallback used to be the
            # trading loop's `price`, which can be a full tick-interval stale
            # on a fast-moving instrument. A fresh quote taken THIS instant is
            # much closer to the real fill than that: closing a SELL means
            # buying it back (pay the ask), closing a BUY means selling (get
            # the bid) — this produced a real P&L sign flip on a SOLUSD close
            # (reported +$33.57, broker's actual fill made it -$27.65).
            for _attempt in range(2):  # one retry — a single transient blip
                                       # here used to fall all the way through
                                       # to the caller's stale candle price,
                                       # which carries no spread adjustment at
                                       # all and reintroduces the same class of
                                       # P&L inaccuracy this fallback exists to
                                       # fix.
                try:
                    bid, ask = self.get_bid_ask(instrument)
                    if bid and ask:
                        fill = ask if pos.get("side") == "SELL" else bid
                    break
                except Exception:
                    if _attempt == 0:
                        time.sleep(0.5)
        return {"orderId": str(getattr(res.order, "orderId", "")),
                "status": "FILLED", "fillPrice": fill,
                "commissionUsd": _extract_commission(res)}

    def close_position_by_id(self, position_id, volume=None):
        """Close one cTrader position by its broker position id.

        The platform deliberately does not resolve a symbol here. Symbols are
        not unique in hedged accounts, while the position id is the broker's
        identity for the exact exposure the client selected. The result keeps
        partial fills and already-flat responses explicit so callers never
        book a full P&L for a broker response that did not close the whole
        position.
        """
        try:
            pid = int(position_id)
        except (TypeError, ValueError) as e:
            raise ValueError("positionId must be an integer") from e

        position = None
        if volume is None:
            for candidate in self.get_all_positions() or []:
                if str(candidate.get("positionId")) == str(pid):
                    position = candidate
                    break
            if position is None:
                return {"status": "ALREADY_CLOSED", "positionId": pid,
                        "sentence": "Position already closed."}
            try:
                volume = int(round(float(position.get("units")) * 100))
            except (TypeError, ValueError) as e:
                raise RuntimeError("the broker position has no usable volume") from e
        volume = int(volume)
        if volume <= 0:
            raise ValueError("close volume must be positive")

        if getattr(self._c, "PAPER_TRADING", True):
            return {"status": "FILLED", "positionId": pid,
                    "executedVolume": volume,
                    "sentence": "Position closed."}

        req = ProtoOAClosePositionReq()
        req.ctidTraderAccountId = self._ctid()
        req.positionId = pid
        req.volume = volume
        try:
            res = self._conn()._request(
                req, ProtoOAExecutionEvent, timeout=20,
                accept=_is_close_terminal_execution)
        except Exception as e:
            text = str(e).upper()
            if any(marker in text for marker in
                   ("POSITION_NOT_FOUND", "POSITION_CLOSED", "NO_SUCH_POSITION")):
                return {"status": "ALREADY_CLOSED", "positionId": pid,
                        "sentence": "Position already closed."}
            raise

        execution_error = str(getattr(res, "errorCode", "") or "").strip()
        if execution_error:
            upper = execution_error.upper()
            if any(marker in upper for marker in
                   ("POSITION_NOT_FOUND", "POSITION_CLOSED", "NO_SUCH_POSITION")):
                return {"status": "ALREADY_CLOSED", "positionId": pid,
                        "sentence": "Position already closed."}
            return {"status": "REJECTED", "positionId": pid,
                    "code": execution_error,
                    "sentence": "The broker rejected the close request."}

        execution_type = _exec_name(getattr(res, "executionType", None))
        if execution_type in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"):
            return {"status": "REJECTED", "positionId": pid,
                    "code": execution_type,
                    "sentence": "The broker rejected the close request."}

        # WHICH POSITION THIS ANSWER IS ABOUT, AND WHETHER IT IS STILL OPEN.
        #
        # Two things the volume alone cannot tell us, both found in a
        # read-only review before the first real close:
        #
        # * The reply arrives on a socket shared with the rest of the
        #   account. A stop-loss or take-profit fill on ANOTHER position can
        #   land in the same window, and reporting it as "Position closed"
        #   would book a close that never happened. An answer about a
        #   different position is UNKNOWN, which keeps the idempotency claim
        #   and tells the client to check.
        # * "Partial" can only mean the position is STILL OPEN. This used to
        #   return PARTIAL whenever the event carried a non-zero volume. What
        #   volume a fully closed position reports is not in the schema; if
        #   it reports the one it had, every successful full close read as
        #   "partially closed", released the claim, and invited a second
        #   Close on a position that was already gone. The broker's own
        #   status is the answer, not the arithmetic.
        position_closed = False
        if res.HasField("position"):
            returned = int(getattr(res.position, "positionId", 0) or 0)
            if returned and returned != pid:
                return {"status": "UNKNOWN", "positionId": pid,
                        "sentence": "The broker answered about a different "
                                    "position. Check your positions before "
                                    "trying again."}
            position_closed = (
                getattr(res.position, "positionStatus", None)
                == ProtoOAPositionStatus.POSITION_STATUS_CLOSED)

        executed = None
        if res.HasField("order"):
            executed = int(getattr(res.order, "executedVolume", 0) or 0) or None
        remaining = None
        if res.HasField("position"):
            remaining = int(getattr(res.position.tradeData, "volume", 0) or 0) or None
        if execution_type == "ORDER_PARTIAL_FILL" or (
                remaining is not None and remaining > 0
                and not position_closed):
            remaining_units = (round(remaining / 100.0, 8)
                               if remaining is not None else None)
            return {"status": "PARTIAL", "positionId": pid,
                    "executedVolume": executed,
                    "remainingVolume": remaining_units,
                    "sentence": ("Position partially closed; remaining volume: "
                                 f"{remaining_units if remaining_units is not None else 'unknown' }.")}

        fill = None
        if res.HasField("order") and res.order.HasField("executionPrice"):
            fill = res.order.executionPrice
        return {"status": "FILLED", "positionId": pid,
                "executedVolume": executed or volume,
                "fillPrice": fill,
                "commissionUsd": _extract_commission(res),
                "sentence": "Position closed."}


# ── Module-level helpers (parity with other connectors) ──────────────────────

def _extract_commission(res):
    """Best-effort real broker commission from a close's execution event.

    cTrader tracks commission on the position (cumulative — both the entry
    and exit legs, by the time the position closes) and/or the individual
    deal (that ONE deal's leg only — roughly half the round-trip cost).
    Position must be tried first: a real USDCHF close showed cTrader's true
    fee at $2.34 while this function (deal-first) had been returning $1.17 —
    exactly half — because res.deal was present with its own single-leg
    commission and the loop returned that before ever reaching the correct,
    cumulative res.position value. Scaled like balance (integer, moneyDigits
    decimal places — almost always 2/cents for USD/EUR accounts). Any lookup
    failure here just returns 0, i.e. the P&L cost stays exactly what it was
    before this existed. Never raises.
    """
    money_digits = 2
    try:
        if res.HasField("trader"):
            money_digits = getattr(res.trader, "moneyDigits", 2) or 2
    except Exception:
        pass
    for getter in (
        lambda: res.position.commission if res.HasField("position") else None,
        lambda: res.deal.commission if res.HasField("deal") else None,
    ):
        try:
            raw = getter()
            if raw:
                return abs(raw) / (10 ** money_digits)
        except Exception:
            continue
    return 0.0


def is_configured() -> bool:
    return bool(getattr(cfg, "CTRADER_CLIENT_ID", "")
                and getattr(cfg, "CTRADER_CLIENT_SECRET", ""))


def account_balance(access_token: str, ctid, env: str = "demo") -> float:
    """Real balance of a linked account (demo or live). Read-only — works with
    the `accounts` scope too, so it doubles as a connection health check right
    after OAuth: if this fails, candles/orders will fail the same way."""
    req = ProtoOATraderReq()
    req.ctidTraderAccountId = account_id(ctid)
    try:
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOATraderRes)
    except (ConnectionError, OSError, TimeoutError):
        _drop_conn(env, ctid)  # pooled socket may be dead — one clean retry
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOATraderRes)
    money_digits = getattr(res.trader, "moneyDigits", 2) or 2
    return res.trader.balance / (10 ** money_digits)


def account_balance_retry(access_token: str, ctid, env: str = "demo",
                          attempts: int = 2, pause: float = 2.0):
    """account_balance() with a cold-start retry. Returns (balance, error).

    Right after a link or re-auth the pooled socket does not exist yet, so a
    single call has to complete connect + TLS + app auth + account auth + the
    request. That chain has been seen timing out twice in a row in production
    (account_balance already retries once internally) while the trading loop
    read the same balance fine seconds later, and the client was shown
    "Balance unavailable: timed out".

    Every caller that links an account needs exactly this, and there were
    three of them, each with its own wording and its own idea of whether to
    retry. One of the three had no retry at all.
    """
    err = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return account_balance(access_token, ctid, env), None
        except Exception as e:
            err = str(e)
            print(f"[cTrader] balance attempt {attempt}/{attempts} failed "
                  f"for {ctid}: {e}")
            if attempt < attempts:
                time.sleep(pause)
    return None, err


def get_broker_name(access_token: str, ctid, env: str = "demo") -> str:
    """The broker name cTrader has on file for this account (e.g. 'FP Markets
    LLC') — used to gate onboarding to a specific partner broker. Not present
    on the account-list response; only ProtoOATraderRes carries it."""
    req = ProtoOATraderReq()
    req.ctidTraderAccountId = account_id(ctid)
    try:
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOATraderRes)
    except (ConnectionError, OSError, TimeoutError):
        _drop_conn(env, ctid)
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOATraderRes)
    return getattr(res.trader, "brokerName", "") or ""


def available_symbol_names(access_token: str, ctid, env: str = "demo") -> set:
    """Normalized (no '/' or '_', uppercase) symbol names this account's
    broker actually lists — e.g. {"EURUSD", "XAUUSD", ...}. Used to filter
    the onboarding quick-pick buttons down to what will actually place an
    order, instead of guessing which CFDs a given broker/account offers."""
    req = ProtoOASymbolsListReq()
    req.ctidTraderAccountId = account_id(ctid)
    try:
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOASymbolsListRes)
    except (ConnectionError, OSError, TimeoutError):
        _drop_conn(env, ctid)
        res = _conn_for(env, access_token, ctid)._request(req, ProtoOASymbolsListRes)
    return {s.symbolName.replace("/", "").replace("_", "").upper() for s in res.symbol}


def list_accounts(access_token: str) -> list:
    """Trading accounts authorized by this token — used after OAuth to let the
    client pick which account to trade. Opens a short-lived demo connection."""
    if not _SDK_OK:
        raise RuntimeError(
            f"cTrader protobuf definitions unavailable: {_SDK_ERR}")
    ctx = ssl.create_default_context()
    raw = socket.create_connection((_HOST["demo"], _PORT), timeout=15)
    sock = ctx.wrap_socket(raw, server_hostname=_HOST["demo"])
    try:
        tmp = _Conn("demo", access_token, 0)
        tmp._sock = sock
        app = ProtoOAApplicationAuthReq()
        app.clientId = cfg.CTRADER_CLIENT_ID
        app.clientSecret = cfg.CTRADER_CLIENT_SECRET
        tmp._request(app, ProtoOAApplicationAuthRes)
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = access_token
        res = tmp._request(req, ProtoOAGetAccountListByAccessTokenRes)
        return [{"ctid": a.ctidTraderAccountId,
                 "live": bool(a.isLive)} for a in res.ctidTraderAccount]
    finally:
        try:
            sock.close()
        except Exception:
            pass
