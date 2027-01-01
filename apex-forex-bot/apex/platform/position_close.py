"""Demo-only position close orchestration for the web platform.

This module owns the browser close contract for BOTH brokers. `close_demo`
dispatches on the user's currently active broker (`mt5_link.broker_kind`) —
cTrader stays its own synchronous, position-id-addressed RPC via
`close_position_by_id`; MT5 is wire-asynchronous (there is no RPC, only an
EA sync cycle), so its path enqueues a CLOSE command on the EA's durable
queue (`MT5Broker.close_position`) and returns `QUEUED` rather than a
terminal FILLED/ALREADY_CLOSED/PARTIAL/REJECTED the way cTrader's branch
does — the caller (the web UI) must treat QUEUED as pending, not closed.
Both branches share the same `apex.gates.authorize_close` idempotency gate
and the same `{status, sentence, ...}` response shape elsewhere.
"""

from apex import gates as _gates
from apex import ledger as _ledger
from apex.platform import broker_read as _read
from apex.platform import ctrader_link as _link
from apex.platform import mt5_link as _mt5link


class CloseRefused(RuntimeError):
    def __init__(self, code, detail, *, status=409):
        self.code = code
        self.detail = detail
        self.status = status
        super().__init__(f"{code}: {detail}")


class CloseUnknown(RuntimeError):
    """The broker call may have reached cTrader; the claim must remain held."""


def _account_mode(user_id, ctid):
    rec = _link._read_conn(str(user_id))
    match = next((a for a in rec.get("accounts") or []
                  if str(a.get("ctid")) == str(ctid)), None)
    if not match:
        raise _link.LinkError("NO_SUCH_ACCOUNT",
                              "that account is not one of the connected ones")
    return str(match.get("mode") or "").lower()


def account_mode(user_id, ctid):
    """The broker-agnostic form of `_account_mode`, for a caller (Stop and
    close all — `emergency_stop.py`) that must ask "is this account demo?"
    without already knowing which broker it is asking about — the same
    dispatch `close_demo` uses, exposed as its own entry point rather than
    duplicated.
    """
    if str(ctid) == _read.MT5_ACCOUNT_ID or _mt5link.broker_kind(user_id) == "mt5":
        from apex.brokers import mt5_bridge as _mt5bridge
        return _mt5bridge.account_mode(user_id)
    return _account_mode(user_id, ctid)


def close_demo(user_id, *, ctid, position_id, connection_fn=None,
               broker_fn=None, gate_fn=None):
    """Close one DEMO position and return the broker's result shape.

    Dispatches on the user's ACTIVE broker, not on whether `ctid` happens
    to match a cTrader link record — a client with MT5 active but an old
    cTrader link still connected must still get the MT5 close, not a
    cTrader-account-mismatch refusal. `ctid == MT5_ACCOUNT_ID` (the "mt5"
    sentinel the web already sends as accountId for MT5 reads) also routes
    here directly, for a caller that already knows which broker it means.
    """
    if (str(ctid) == _read.MT5_ACCOUNT_ID
            or _mt5link.broker_kind(user_id) == "mt5"):
        return close_demo_mt5(user_id, position_id=position_id,
                              gate_fn=gate_fn)
    mode = _account_mode(user_id, ctid)
    if mode != "demo":
        raise CloseRefused(
            "DEMO_ONLY",
            "position close is available only for cTrader demo accounts",
            status=403,
        )

    # A position id is a whole number. Checked BEFORE the gate takes its claim:
    # `abc` used to take the claim, fail at the broker, come back as "result
    # unknown" and then lock out a retry of the right id for minutes. "0123" is
    # normalised so it cannot take a second claim on the same position.
    raw_id = str(position_id).strip()
    if not raw_id.isdigit():
        raise CloseRefused("BAD_POSITION_ID",
                           "the position id must be a whole number", status=400)
    position_id = str(int(raw_id))

    # The default gate keys its claim on the account AND the position, so a close
    # sent under the wrong account cannot use up the right account's claim.
    gate = gate_fn or (lambda uid, **kw: _gates.authorize_platform_demo_close(
        uid, account=ctid, **kw))
    decision, rid = gate(str(user_id), position_id=position_id,
                         origin="platform")
    if not decision:
        raise CloseRefused("CLOSE_REFUSED", decision.detail or decision.reason)

    # Everything up to `submit(...)` happens BEFORE anything reaches cTrader, so
    # a failure here proves nothing was closed: the claim is released and the
    # refusal is specific. Only an exception from the submit itself can leave
    # the outcome unknown.
    try:
        broker, other = _read._open(
            str(user_id), ctid=ctid, connection_fn=connection_fn,
            broker_fn=broker_fn)
    except Exception as e:  # noqa: BLE001
        _ledger.release(rid)
        if isinstance(e, _link.LinkError):
            raise
        raise CloseRefused(
            "BROKER_UNAVAILABLE",
            "the cTrader connection could not be prepared — nothing was sent",
            status=503,
        ) from None
    if broker is None:
        _ledger.release(rid)
        if (other or {}).get("status") == _read.REAUTH_REQUIRED:
            raise CloseRefused(
                "REAUTH_REQUIRED",
                "the cTrader authorisation has expired — reconnect the account",
                status=401,
            )
        raise CloseRefused(
            "BROKER_UNAVAILABLE",
            (other or {}).get("reason") or "the cTrader account is unavailable",
            status=503,
        )
    # The mode was read from the link record at the top; the connection that
    # will actually carry the close is a separate read. Ask the one in hand,
    # so a close can never be sent on a connection that is not demo.
    if str((other or {}).get("mode") or "").lower() != "demo":
        _ledger.release(rid)
        raise CloseRefused(
            "DEMO_ONLY",
            "position close is available only for cTrader demo accounts",
            status=403,
        )
    submit = getattr(broker, "close_position_by_id", None)
    if not callable(submit):
        _ledger.release(rid)
        raise CloseRefused(
            "UNSUPPORTED",
            "this cTrader connector cannot close positions by position id",
            status=501,
        )
    try:
        result = submit(position_id)
    except Exception as e:  # noqa: BLE001
        # A socket timeout or connection drop does not prove the broker did
        # nothing. Keep the claim so a retry cannot close a position that was
        # filled just before the response disappeared.
        raise CloseUnknown(
            "the broker close result is unknown; check the position before retrying"
        ) from e

    if not isinstance(result, dict):
        raise CloseUnknown("the broker returned no close result")
    status = str(result.get("status") or "").upper()
    if status == "REJECTED":
        _ledger.release(rid)
        raise CloseRefused(
            "CLOSE_REJECTED",
            result.get("sentence") or "The broker rejected the close request.",
            status=409,
        )
    if status == "PARTIAL":
        # The requested full close no longer describes the remaining position,
        # so a subsequent click must be allowed to claim the remainder.
        _ledger.release(rid)
        return result
    if status == "ALREADY_CLOSED":
        # Either nothing was sent (the position was not in the broker's list)
        # or the broker answered that it no longer exists; in neither case is
        # there an execution a retry could duplicate, and a position id is
        # never reused. The claim used to be recorded and held for minutes, and
        # when the broker had only briefly listed no positions that turned
        # "it was not there a moment ago" into a refused retry
        # (DUPLICATE_CLOSE) of a position that was still open.
        _ledger.release(rid)
        return result
    if status == "FILLED":
        _ledger.record(rid, result)
        return result
    raise CloseUnknown("the broker returned an unrecognised close result")


def close_demo_mt5(user_id, *, position_id, gate_fn=None):
    """Close one MT5 DEMO position (by ticket) via the EA bridge queue.

    Deliberately shaped like close_demo's cTrader branch above — same gate
    adapter (`authorize_platform_demo_close`, with the "mt5" sentinel as
    `account`), same `submit(position_id)` call shape (`close_position_by_id`,
    the same interface name the cTrader broker class already uses) — so the
    two branches read as one contract with two brokers behind it, not two
    different designs.

    MT5 has no synchronous close RPC — only an EA sync cycle — so its
    QUEUED status is new: the caller (the web UI) must treat it as
    pending, not closed; the EA's own ack later resolves it (see
    docs/mt5-command-id-lifecycle.md). `close_position_by_id` itself never
    raises for an expected outcome (unknown ticket, a close already
    queued) — it returns ALREADY_CLOSED/REJECTED the same way cTrader's
    `submit` can return REJECTED, so this function's own exception
    handling only has to cover the genuinely unknown case.
    """
    from apex import user_store as _user_store
    from apex.brokers import mt5_bridge as _mt5bridge

    raw_id = str(position_id).strip()
    if not raw_id.isdigit():
        raise CloseRefused("BAD_POSITION_ID",
                           "the position id must be a whole number", status=400)
    ticket = str(int(raw_id))

    mode = _mt5bridge.account_mode(user_id)
    if mode != "demo":
        raise CloseRefused(
            "DEMO_ONLY",
            "position close is available only for a verified DEMO MT5 "
            "account", status=403,
        )

    # The account this request believes is active, captured now and
    # enforced by _enqueue_order against whatever is ACTUALLY bound at
    # send time — the same (generation, login, server) convention
    # apex/user_loop.py's force_close/_mt5_close_args already uses for a
    # chat-confirmed close. A broker/account switch between the browser's
    # read of this position and this call then refuses cleanly
    # (MT5_CLOSE_TARGET_CHANGED) instead of closing whatever position now
    # happens to hold this ticket number on a different account.
    rec = _user_store.load(str(user_id))
    expected_account = (rec.get("mt5_generation"), rec.get("mt5_active_login"),
                        rec.get("mt5_active_server"))

    gate = gate_fn or (lambda uid, **kw: _gates.authorize_platform_demo_close(
        uid, account=_read.MT5_ACCOUNT_ID, **kw))
    decision, rid = gate(str(user_id), position_id=ticket, origin="platform")
    if not decision:
        raise CloseRefused("CLOSE_REFUSED", decision.detail or decision.reason)

    try:
        import types
        broker = _mt5bridge.MT5Broker(types.SimpleNamespace(USER_ID=str(user_id)))
    except Exception:                                         # noqa: BLE001
        _ledger.release(rid)
        raise CloseRefused(
            "BROKER_UNAVAILABLE",
            "the MT5 bridge could not be read — nothing was sent",
            status=503,
        ) from None

    try:
        submit = broker.close_position_by_id
        result = submit(ticket, request_id=rid, expected_account=expected_account)
    except Exception as e:                                    # noqa: BLE001
        # A queue-save that could not be confirmed, or a transient bridge
        # fault — the enqueue may or may not have landed, so the claim is
        # held, same as a cTrader submit exception.
        raise CloseUnknown(
            "the close request may or may not have reached the EA; check "
            "Positions before retrying"
        ) from e

    if not isinstance(result, dict):
        raise CloseUnknown("the broker returned no close result")
    status = str(result.get("status") or "").upper()
    if status == "QUEUED":
        _ledger.record(rid, result)
        return result
    if status:
        # Any other terminal status close_position_by_id can now return
        # (REJECTED/ALREADY_CLOSED/FILLED, or a replayed decision_result
        # outcome such as STOP_REQUESTED/MT5_ACCOUNT_REFUSED/NOT_SEEN) is
        # terminal from this call's point of view — the claim is released
        # either way, since none of them leaves a send still in flight that
        # a retry could duplicate.
        _ledger.release(rid)
        return result
    raise CloseUnknown("the broker returned an unrecognised close result")


def close_all_open(user_id):
    """Close every position `positions()` currently lists as open on the
    user's active demo account, one `close_demo` call per position —
    reusing the exact same per-position close path (and its idempotency
    guard) used for a manual single-position close, so this is not a
    second, differently-behaved close mechanism.

    Best-effort across positions: one position's failure does not stop the
    rest from being attempted. Returns a plain summary, never raises for an
    individual position's failure — only for something that prevented
    reading the position list at all (no demo account, broker unavailable).
    """
    from apex.platform import broker_read as _read

    snap = _read.positions(str(user_id))
    if not isinstance(snap, dict) or snap.get("status") != "ok":
        raise CloseRefused(
            "NO_POSITIONS_READ",
            (snap or {}).get("reason") or "could not read open positions",
            status=503,
        )
    account_id = snap.get("accountId")
    # positions() -> _read(user_id, "positions", ...), which returns the row
    # list under the key it was asked for ("positions"), never "data" — see
    # broker_read._read's own closing return. Reading the wrong key here
    # made every close-all sweep find zero rows and close nothing, silently.
    rows = snap.get("positions") or []
    results = []
    for row in rows:
        pid = row.get("positionId")
        if pid is None:
            continue
        entry = {"positionId": pid, "symbol": row.get("symbol")}
        try:
            r = close_demo(str(user_id), ctid=account_id, position_id=pid)
            entry["status"] = r.get("status")
            entry["sentence"] = r.get("sentence")
        except (CloseRefused, CloseUnknown) as e:
            # One position's refusal/unknown-outcome must not stop the
            # sweep from attempting the rest.
            entry["status"] = "ERROR"
            entry["sentence"] = str(e)
        results.append(entry)
    # QUEUED means sent to the EA, not yet confirmed (MT5 has no synchronous
    # close RPC) — it must never be counted as closed, or the summary can
    # say "3 closed" while one of those three is still in flight.
    closed = sum(1 for r in results if r["status"] in ("FILLED", "ALREADY_CLOSED"))
    pending = sum(1 for r in results if r["status"] == "QUEUED")
    failed = len(results) - closed - pending
    return {"results": results, "closedCount": closed, "pendingCount": pending,
            "failedCount": failed, "totalCount": len(results)}
