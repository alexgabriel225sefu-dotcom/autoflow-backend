"""Optional email and browser-push delivery for platform notifications.

The notification centre remains the source of truth. Delivery is an
interruptive convenience layered on top: a provider outage, an opted-out
channel, or a rate limit must never prevent the centre from recording a
notification or affect a trading decision.
"""

import json
import os
import re

from apex import user_store
from apex.platform import explain as _explain
from apex.platform import ratelimit as _rl
from apex.platform import store as _store
from apex.platform import waitlist as _wait

EMAIL = "email"
PUSH = "push"
CHANNELS = (EMAIL, PUSH)
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$")
_MAX_SUBSCRIPTIONS = 5
_PUSH_RATE_LIMIT = "notification"


def _key(user_id):
    return f"{_store._ns()}:{_store._P}:notification-delivery:{user_id}"


def _default():
    return {
        "email": {"enabled": False, "address": "", "verified": False,
                  "unsubscribed": False},
        "push": {"enabled": False, "subscriptions": [],
                 "unsubscribed": False},
    }


def _write(user_id, config):
    # Contact data and push endpoints are sensitive. Encrypt the complete
    # document before it reaches the shared store without changing the store's
    # generic JSON contract.
    sealed = user_store.encrypt_value(json.dumps(config, separators=(",", ":")))
    _store._write(_key(str(user_id)), {"sealed": sealed})


def _read_sealed(user_id):
    raw = _store._read(_key(str(user_id)))
    if isinstance(raw, dict) and isinstance(raw.get("sealed"), str):
        try:
            decoded = json.loads(user_store.decrypt_value(raw["sealed"]))
            return decoded if isinstance(decoded, dict) else None
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    return raw if isinstance(raw, dict) else None


def _config(user_id):
    raw = _read_sealed(str(user_id))
    if not raw:
        return _default()
    out = _default()
    for channel in CHANNELS:
        if isinstance(raw.get(channel), dict):
            out[channel].update(raw[channel])
    return out


def _email_configured():
    # Reuse the already-approved Resend provider and its sender configuration.
    return bool(_wait.email_config_status().get("configured"))


def _push_configured():
    return bool(os.getenv("A4T_VAPID_PRIVATE_KEY")) and bool(
        os.getenv("A4T_VAPID_PUBLIC_KEY")) and bool(os.getenv("A4T_VAPID_SUBJECT"))


def status(user_id):
    config = _config(user_id)
    return {
        "status": "ok",
        "channels": {
            EMAIL: {"enabled": bool(config[EMAIL].get("enabled")),
                    "verified": bool(config[EMAIL].get("verified")),
                    "configured": _email_configured(),
                    "available": _email_configured(),
                    "unsubscribed": bool(config[EMAIL].get("unsubscribed"))},
            PUSH: {"enabled": bool(config[PUSH].get("enabled")),
                   "subscriptions": len(config[PUSH].get("subscriptions") or []),
                   "configured": _push_configured(),
                   "available": _push_configured(),
                   "unsubscribed": bool(config[PUSH].get("unsubscribed"))},
        },
    }


def set_preference(user_id, channel, *, enabled, principal=None):
    if channel not in CHANNELS:
        raise ValueError("channel must be email or push")
    config = _config(user_id)
    row = config[channel]
    if channel == EMAIL:
        if principal is None or not getattr(principal, "email_verified", False):
            raise PermissionError("confirm your email address before enabling email notifications")
        address = str(getattr(principal, "email", "") or "").strip().lower()
        if not _EMAIL_RE.fullmatch(address):
            raise ValueError("a verified email address is required")
        row.update(address=address, verified=True)
    row["enabled"] = bool(enabled)
    if enabled:
        row["unsubscribed"] = False
    _write(user_id, config)
    return status(user_id)


def add_push_subscription(user_id, subscription, *, principal=None):
    if not isinstance(subscription, dict):
        raise ValueError("push subscription must be an object")
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys")
    if not endpoint.startswith("https://") or len(endpoint) > 2048:
        raise ValueError("push endpoint must be an HTTPS URL")
    if not isinstance(keys, dict) or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("push subscription keys are required")
    config = _config(user_id)
    rows = [r for r in config[PUSH].get("subscriptions") or []
            if isinstance(r, dict) and r.get("endpoint") != endpoint]
    rows.insert(0, {"endpoint": endpoint,
                    "keys": {"p256dh": str(keys["p256dh"])[:512],
                             "auth": str(keys["auth"])[:512]}})
    config[PUSH]["subscriptions"] = rows[:_MAX_SUBSCRIPTIONS]
    config[PUSH]["enabled"] = True
    config[PUSH]["unsubscribed"] = False
    _write(user_id, config)
    return status(user_id)


def unsubscribe(user_id, channel=None):
    if channel is not None and channel not in CHANNELS:
        raise ValueError("channel must be email or push")
    config = _config(user_id)
    for name in (channel,) if channel else CHANNELS:
        config[name]["enabled"] = False
        config[name]["unsubscribed"] = True
        if name == PUSH:
            config[name]["subscriptions"] = []
    _write(user_id, config)
    return status(user_id)


def _send_email(address, copy, sender=None):
    payload = {
        "from": sender or (os.getenv("A4T_WAITLIST_FROM_EMAIL") or "").strip(),
        "to": [address], "subject": copy["title"], "text": copy["body"],
    }
    reply_to = (os.getenv("A4T_WAITLIST_REPLY_TO") or "").strip()
    if reply_to:
        payload["reply_to"] = reply_to
    return _wait._post_resend(payload)


def _send_push(subscription, copy):
    try:
        from pywebpush import webpush
    except ImportError as exc:
        raise RuntimeError("web push provider is unavailable") from exc
    return webpush(subscription_info=subscription, data=json.dumps(copy),
                   vapid_private_key=os.getenv("A4T_VAPID_PRIVATE_KEY"),
                   vapid_claims={"sub": os.getenv("A4T_VAPID_SUBJECT")})


def deliver(user_id, notification):
    """Best-effort delivery result. This function never raises."""
    result = {EMAIL: {"status": "skipped"}, PUSH: {"status": "skipped"}}
    try:
        allowed, retry = _rl.check_user(_PUSH_RATE_LIMIT, str(user_id),
                                        fail_closed=True)
        if not allowed:
            return {name: {"status": "rate_limited", "retryAfterSec": retry}
                    for name in CHANNELS}
        config = _config(user_id)
        copy = _explain.notification_text(notification)
        email = config[EMAIL]
        if email.get("enabled") and not email.get("unsubscribed"):
            if not _email_configured():
                result[EMAIL] = {"status": "unavailable"}
            elif not email.get("verified") or not email.get("address"):
                result[EMAIL] = {"status": "unverified"}
            else:
                try:
                    result[EMAIL] = {"status": "sent",
                                     "providerId": str(_send_email(email["address"], copy))[:80]}
                except Exception as exc:  # provider failure is non-fatal
                    result[EMAIL] = {"status": "failed", "reason": type(exc).__name__}
        push = config[PUSH]
        if push.get("enabled") and not push.get("unsubscribed"):
            if not _push_configured():
                result[PUSH] = {"status": "unavailable"}
            else:
                sent = 0
                failed = 0
                for subscription in push.get("subscriptions") or []:
                    try:
                        _send_push(subscription, copy)
                        sent += 1
                    except Exception:
                        failed += 1
                result[PUSH] = {"status": "sent" if sent else "failed",
                                "sent": sent, "failed": failed}
    except Exception as exc:
        # Notification delivery is explicitly outside the trading path.
        result[EMAIL] = result[PUSH] = {"status": "failed",
                                        "reason": type(exc).__name__}
    return result
