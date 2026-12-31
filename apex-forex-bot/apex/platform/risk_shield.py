"""The client's own loss limits, per broker account, checked right before a send.

Three limits refuse a NEW trade: loss today, loss from the account's highest
balance, and losing trades in a row. A fourth number only sends an alert, when
the open positions put more of the balance at risk than the client wanted.

* A limit can only tighten what the platform already enforces.
* A limit that is reached pauses the account and the pause is stored, so neither
  a restart, a winning trade nor a looser setting lifts it. The daily limits
  clear at 00:00 UTC. The account limit clears when the client resumes.
* An input that is not known refuses the trade without storing a pause.
* Closing and stop changes never ask this module anything.

Every figure is read from the stored record, not from a cached session: the
order gate, the MT5 bridge and the loop may run in different processes.
"""
import math
import time
import uuid
from datetime import datetime, timezone

from apex import loss_brake, user_store
from apex.platform import notifications, risk_gates, store

DAILY, ACCOUNT, STREAK, UNKNOWN = (
    "DAILY_LOSS", "ACCOUNT_LOSS", "LOSS_STREAK", "RISK_UNKNOWN")

DEFAULTS = {
    "dailyLossPercent": float(risk_gates.PLATFORM["maxDailyLossPercent"]),
    "accountLossPercent": 25.0,
    "maxConsecutiveLosses": loss_brake.DEFAULT_LIMIT,
    "exposureAlertPercent": 5.0,
}
BOUNDS = {
    "dailyLossPercent": (0.5, DEFAULTS["dailyLossPercent"]),
    "accountLossPercent": (2.0, DEFAULTS["accountLossPercent"]),
    "maxConsecutiveLosses": (1, DEFAULTS["maxConsecutiveLosses"]),
    "exposureAlertPercent": (0.5, 20.0),
}
# "new trades are paused" also tells user_loop the order never left the server.
_UNREADABLE = "your risk limits could not be checked, so new trades are paused until they can"
_TITLES = {DAILY: "Trading paused: daily loss limit", ACCOUNT: "Trading paused: account loss limit",
           STREAK: "Trading paused: losing streak"}
_LOCK_TTL_S = 10
_alerted = set()  # exposure alerts sent by this process, for a store without claims


class Unreadable(RuntimeError):
    """The stored limits, or a figure they are compared with, are not known."""


class NotResumable(ValueError):
    """There is no pause the client can lift."""


def _today(now=None):
    return datetime.fromtimestamp(time.time() if now is None else now,
                                  timezone.utc).date().isoformat()


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


# ── storage ─────────────────────────────────────────────────────────────────

def _k(user_id):
    return f"{store._ns()}:{store._P}:shield:{user_id}"


def _k_lock(user_id):
    return f"{store._ns()}:{store._P}:shieldlock:{user_id}"


def _document(user_id):
    try:
        doc = store._read_strict(_k(user_id))
    except (user_store.StoreUnavailable, ValueError, OSError) as exc:
        raise Unreadable(_UNREADABLE) from exc
    if doc is None:
        return {}
    if not isinstance(doc, dict) or not all(isinstance(v, dict) for v in doc.values()):
        raise Unreadable(_UNREADABLE)
    return doc


def _mutate(user_id, account, fn):
    token = uuid.uuid4().hex
    for _ in range(20):
        got = user_store.claim_value(_k_lock(user_id), token, ttl_s=_LOCK_TTL_S)
        if got is not False:
            break
        time.sleep(0.05)
    else:
        raise Unreadable("your risk limits are being changed elsewhere; try again")
    try:
        doc = _document(user_id)
        record = fn(dict(doc.get(account) or {}))
        store._write_strict(_k(user_id), {**doc, account: record})
        return record
    finally:
        if got:
            user_store.release_claim(_k_lock(user_id), token)


def account_for(user_id, user, bound_account=None):
    """The key of the account an order goes to. An MT5 login repeats across servers."""
    if (user or {}).get("broker_kind") == "mt5":
        return mt5_account(user.get("mt5_active_login"), user.get("mt5_active_server"))
    if bound_account:
        return str(bound_account)
    from apex.platform import ctrader_link
    try:
        return ctrader_link.selected_ctid(user_id) or "default"
    except Exception as exc:                                  # noqa: BLE001
        raise Unreadable(_UNREADABLE) from exc


def mt5_account(login, server):
    return f"mt5:{login}@{server}"


# ── limits ──────────────────────────────────────────────────────────────────

def validate(body):
    """Limits from a request, or ValueError with a sentence for the client."""
    if not isinstance(body, dict) or set(body) != set(DEFAULTS):
        raise ValueError("send " + ", ".join(DEFAULTS))
    out = {}
    for key, (low, high) in BOUNDS.items():
        value = None if isinstance(body[key], str) else _number(body[key])
        if value is None or not low <= value <= high:
            raise ValueError(f"{key} must be a number from {low:g} to {high:g}")
        if key == "maxConsecutiveLosses":
            if value != int(value):
                raise ValueError(f"{key} must be a whole number")
            value = int(value)
        out[key] = value
    return out


def _limits(record):
    stored = record.get("limits")
    if stored is None:
        return dict(DEFAULTS)
    try:
        return validate(stored)
    except ValueError as exc:
        raise Unreadable(_UNREADABLE) from exc


def _pause(record, today=None):
    halt = record.get("halt")
    if halt is None:
        return None
    if not isinstance(halt, dict) or halt.get("code") not in _TITLES or not halt.get("day"):
        raise Unreadable(_UNREADABLE)
    if halt["code"] != ACCOUNT and halt["day"] != (today or _today()):
        return None
    return halt


def read(user_id, account):
    """{"limits", "halt", "peakReset"} for one account. Raises Unreadable."""
    record = _document(user_id).get(account) or {}
    return {"limits": _limits(record), "halt": _pause(record),
            "peakReset": bool(record.get("peakReset"))}


def set_limits(user_id, account, body):
    limits = validate(body)
    _mutate(user_id, account, lambda record: {**record, "limits": limits})
    return read(user_id, account)


# ── pausing and resuming ────────────────────────────────────────────────────

def halt(user_id, account, code, reason):
    """Store a pause and tell the client once. A stored pause is never replaced
    by a shorter one."""
    fresh = []

    def apply(record):
        current = _pause(record)
        if current and (current["code"] == code or current["code"] == ACCOUNT):
            return record
        fresh.append(True)
        return {**record, "halt": {"code": code, "reason": reason,
                                   "at": time.time(), "day": _today()}}

    _mutate(user_id, account, apply)
    if fresh:
        _tell(user_id, _TITLES[code], reason[:1].upper() + reason[1:] + ".",
              notifications.CRITICAL)


def resume(user_id, account):
    """Lift the account-loss pause and measure the next loss from today's balance.

    The daily limits have no early exit: that is what makes them a limit.
    """
    def apply(record):
        current = _pause(record)
        if not current:
            raise NotResumable("trading is not paused")
        if current["code"] != ACCOUNT:
            raise NotResumable("this pause ends at 00:00 UTC")
        return {**record, "halt": None, "peakReset": True}

    _mutate(user_id, account, apply)
    return read(user_id, account)


def peak_was_reset(user_id, account):
    """The loop has moved its own peak; measure from it again."""
    _mutate(user_id, account, lambda record: {**record, "peakReset": False})


def _tell(user_id, title, body, level):
    try:
        notifications.notify(user_id, type=notifications.RISK, level=level,
                             title=title, body=body, link="/risk")
    except Exception as exc:                                  # noqa: BLE001
        print(f"[RiskShield] could not notify {user_id}: {type(exc).__name__}: {exc}")


# ── the decision ────────────────────────────────────────────────────────────

def _streak(user):
    """(losses in a row, closes with no readable result, readable) for today."""
    losses = loss_brake.parse_stored_count(user["loss_streak"])
    unread = loss_brake.parse_stored_count(user["loss_streak_unread"])
    if losses is None or unread is None:
        return 0, 0, False
    anchor = max(_number(user["last_loss_at"]) or 0 if losses else 0,
                 _number(user["last_close_at"]) or 0 if unread else 0)
    if anchor and _today(anchor) != _today():
        return 0, 0, True
    return losses, unread, True


def breach(user_id, state, *, balance, floating, start_balance=None):
    """(code, reason) for the first limit reached, or None. Raises Unreadable.

    `floating` is the open result; None means it could not be read.
    """
    limits = state["limits"]
    try:
        user = user_store.read_fields_strict(
            user_id, "strategy_session", "loss_streak", "loss_streak_unread",
            "last_loss_at", "last_close_at")
    except user_store.StoreUnavailable as exc:
        raise Unreadable(_UNREADABLE) from exc
    session = user["strategy_session"]
    if session is None:
        session = {}
    if not isinstance(session, dict):
        raise Unreadable(_UNREADABLE)
    balance, open_result = _number(balance), _number(floating)
    base = _number(start_balance) or balance
    realised = (_number(session.get("dailyPnL", 0))
                if session.get("lastResetDay") == _today() else 0.0)
    if balance is None or balance <= 0 or not base or base <= 0 \
            or open_result is None or realised is None:
        raise Unreadable("today's loss could not be read, so new trades are paused until it can")
    open_loss = min(0.0, open_result)

    if session.get("peakBalance") is not None and not state["peakReset"]:
        peak = _number(session["peakBalance"])
        if peak is None:
            raise Unreadable(_UNREADABLE)
        if peak > 0:
            lost = (peak - balance - open_loss) / peak * 100
            if lost >= limits["accountLossPercent"]:
                return ACCOUNT, (
                    f"this account is {lost:.1f}% below its highest balance and your limit is "
                    f"{limits['accountLossPercent']:g}%. New trades are paused until you resume")

    lost = -(realised + open_loss) / base * 100
    if lost >= limits["dailyLossPercent"]:
        return DAILY, (
            f"today's loss is {lost:.1f}% of the account and your limit is "
            f"{limits['dailyLossPercent']:g}%. New trades are paused until 00:00 UTC")

    losses, unread, readable = _streak(user)
    verdict = loss_brake.decide(losses, unread, unreadable=not readable,
                                limit=limits["maxConsecutiveLosses"])
    if verdict["code"] == loss_brake.UNKNOWN:
        raise Unreadable("the losing streak could not be read, so new trades are paused")
    if verdict["block"]:
        return STREAK, (f"{verdict['worst']} losing trades in a row reached your limit of "
                        f"{verdict['limit']}. New trades are paused until 00:00 UTC")
    return None


def refusal(user_id, account, *, balance, floating, start_balance=None):
    """(code, reason) when a new trade must not be sent on this account, else None.

    Never raises: a shield that fails has not allowed anything.
    """
    try:
        state = read(user_id, account)
        if state["halt"]:
            return state["halt"]["code"], state["halt"]["reason"]
        found = breach(user_id, state, balance=balance, floating=floating,
                       start_balance=start_balance)
    except Unreadable as exc:
        return UNKNOWN, str(exc)
    except Exception as exc:                                  # noqa: BLE001
        print(f"[RiskShield] check failed for {user_id}: {type(exc).__name__}: {exc}")
        return UNKNOWN, _UNREADABLE
    if found:
        try:
            halt(user_id, account, *found)
        except Exception as exc:                              # noqa: BLE001
            print(f"[RiskShield] pause not stored for {user_id}: {type(exc).__name__}: {exc}")
    return found


# ── exposure alert ──────────────────────────────────────────────────────────

def exposure_alert(user_id, account, positions, balance, limits):
    """Tell the client, once a day, that open risk passed their alert level or
    cannot be measured. Returns the title sent, or None."""
    from apex import forex
    total, unknown = 0.0, 0
    for row in positions or []:
        try:
            loss = -forex.pnl_usd(row["side"], float(row["entryPrice"]), float(row["stopLoss"]),
                                  abs(float(row["units"])), row["symbol"])
            if not math.isfinite(loss) or not float(row["stopLoss"]):
                raise ValueError
            total += max(0.0, loss)
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            unknown += 1
    balance = _number(balance)
    percent = total / balance * 100 if balance and balance > 0 else None
    level = limits["exposureAlertPercent"]
    if percent is not None and percent > level:
        kind, title = "high", "Open risk is above your alert level"
        body = (f"If every stop is hit you lose about ${total:,.2f}, {percent:.1f}% of the "
                f"account. Your alert level is {level:g}%.")
    elif unknown or (positions and percent is None):
        kind, title = "unknown", "Open risk cannot be measured"
        body = (f"{unknown or len(positions)} open position(s) have no readable stop, so the "
                "possible loss is not known.")
    else:
        return None
    key = f"exposure:{user_id}:{account}:{kind}:{_today()}"
    if key in _alerted or user_store.claim(key, ttl_s=26 * 3600) is False:
        return None
    _alerted.add(key)
    _tell(user_id, title, body, notifications.WARNING)
    return title


# ── the client's screen ─────────────────────────────────────────────────────

def http(method, route, user_id, body):
    """GET/PUT risk/shield and POST risk/shield/resume, for the active account."""
    def refuse(status, code, message):
        return status, {"ok": False, "error": {"code": code, "message": message}}

    try:
        account = account_for(user_id, user_store.load(user_id))
        if route == "risk/shield" and method == "GET":
            state = read(user_id, account)
        elif route == "risk/shield" and method == "PUT":
            state = set_limits(user_id, account, body)
        elif route == "risk/shield/resume" and method == "POST":
            state = resume(user_id, account)
        else:
            return refuse(405, "METHOD_NOT_ALLOWED", f"{method} not allowed")
    except NotResumable as exc:
        return refuse(409, "NOT_RESUMABLE", str(exc))
    except ValueError as exc:
        return refuse(400, "BAD_REQUEST", str(exc))
    except (Unreadable, user_store.StoreUnavailable) as exc:
        return refuse(503, UNKNOWN, (
            str(exc) if isinstance(exc, Unreadable) else _UNREADABLE))
    pause = state["halt"]
    return 200, {
        "ok": True, "account": account, "limits": state["limits"],
        "bounds": {key: {"min": low, "max": high} for key, (low, high) in BOUNDS.items()},
        "halt": pause and {"code": pause["code"], "reason": pause["reason"],
                           "at": pause.get("at"), "canResume": pause["code"] == ACCOUNT}}
