"""Best-effort email and browser-push delivery for platform notifications."""

import json
import os
import queue
import re
import threading
from urllib.parse import urlsplit

import requests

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
_PUSH_TIMEOUT_SEC = 3
_QUEUE_SIZE = 100
_WORKERS = 2
_CONFIG_LOCK = threading.RLock()
_DELIVERY_QUEUE = queue.Queue(maxsize=_QUEUE_SIZE)
_WORKERS_STARTED = False
_WORKERS_LOCK = threading.Lock()

# Browser vendors publish these origins for Web Push. The subscription endpoint
# is untrusted input, so this is deliberately an origin allowlist, not a generic
# HTTPS check. WNS uses regional hostnames below notify.windows.com.
_PUSH_HOSTS = frozenset({
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "push.services.mozilla.com",
    "web.push.apple.com",
})
_PUSH_HOST_SUFFIXES = (".notify.windows.com",)


def _key(user_id):
    return f"{_store._ns()}:{_store._P}:notification-delivery:{user_id}"


def _default():
    return {
        EMAIL: {"enabled": False, "address": "", "verified": False,
                "unsubscribed": False},
        PUSH: {"enabled": False, "subscriptions": [],
               "unsubscribed": False},
    }


def _write_strict(user_id, config):
    """Encrypt and verify the write; never report success for a lost write."""
    sealed = user_store.encrypt_value(json.dumps(config, separators=(",", ":")))
    return _store._write_strict(_key(str(user_id)), {"sealed": sealed})


def _read_strict(user_id):
    """Read strictly; an unavailable or unreadable record is not an empty one."""
    raw = _store._read_strict(_key(str(user_id)))
    if raw is None:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("sealed"), str):
        raise ValueError("notification delivery record is unreadable")
    try:
        decoded = json.loads(user_store.decrypt_value(raw["sealed"]))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("notification delivery record is unreadable") from exc
    if not isinstance(decoded, dict):
        raise ValueError("notification delivery record is unreadable")
    return decoded


def _config(user_id):
    raw = _read_strict(str(user_id))
    if raw is None:
        return _default()
    out = _default()
    for channel in CHANNELS:
        if isinstance(raw.get(channel), dict):
            out[channel].update(raw[channel])
    return out


def _valid_push_endpoint(endpoint):
    """Return true only for production browser push service origins."""
    try:
        parsed = urlsplit(str(endpoint))
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    if port not in (None, 443) or not parsed.path:
        return False
    return host in _PUSH_HOSTS or any(host.endswith(suffix)
                                      for suffix in _PUSH_HOST_SUFFIXES)


def _email_configured():
    return bool(_wait.email_config_status().get("configured"))


def _push_configured():
    return bool(os.getenv("A4T_VAPID_PRIVATE_KEY")) and bool(
        os.getenv("A4T_VAPID_PUBLIC_KEY")) and bool(os.getenv("A4T_VAPID_SUBJECT"))


def status(user_id, principal=None):
    with _CONFIG_LOCK:
        config = _config(user_id)
    push_configured = _push_configured()
    public_key = (os.getenv("A4T_VAPID_PUBLIC_KEY") or "").strip()
    email_configured = _email_configured()
    verified = (bool(getattr(principal, "email_verified", False))
                if principal is not None else bool(config[EMAIL].get("verified")))
    return {
        "status": "ok",
        "channels": {
            EMAIL: {"enabled": bool(config[EMAIL].get("enabled")),
                    "verified": verified,
                    "configured": email_configured,
                    "available": email_configured,
                    "unsubscribed": bool(config[EMAIL].get("unsubscribed"))},
            PUSH: {"enabled": bool(config[PUSH].get("enabled")),
                   "subscriptions": len(config[PUSH].get("subscriptions") or []),
                   "configured": push_configured,
                   "available": push_configured,
                   "publicKey": public_key if push_configured else "",
                   "unsubscribed": bool(config[PUSH].get("unsubscribed"))},
        },
    }


def set_preference(user_id, channel, *, enabled, principal=None):
    if channel not in CHANNELS:
        raise ValueError("channel must be email or push")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    with _CONFIG_LOCK:
        config = _config(user_id)
        row = config[channel]
        if channel == EMAIL and enabled:
            if principal is None or not getattr(principal, "email_verified", False):
                raise PermissionError("confirm your email address before enabling email notifications")
            address = str(getattr(principal, "email", "") or "").strip().lower()
            if not _EMAIL_RE.fullmatch(address):
                raise ValueError("a verified email address is required")
            row.update(address=address, verified=True)
        row["enabled"] = enabled
        if enabled:
            row["unsubscribed"] = False
        _write_strict(user_id, config)
    return status(user_id, principal=principal)


def add_push_subscription(user_id, subscription, *, principal=None):
    if not isinstance(subscription, dict):
        raise ValueError("push subscription must be an object")
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys")
    if not _valid_push_endpoint(endpoint):
        raise ValueError("push endpoint is not a supported browser push service")
    if not isinstance(keys, dict) or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("push subscription keys are required")
    with _CONFIG_LOCK:
        config = _config(user_id)
        rows = [r for r in config[PUSH].get("subscriptions") or []
                if isinstance(r, dict) and r.get("endpoint") != endpoint]
        rows.insert(0, {"endpoint": endpoint,
                        "keys": {"p256dh": str(keys["p256dh"])[:512],
                                 "auth": str(keys["auth"])[:512]}})
        config[PUSH]["subscriptions"] = rows[:_MAX_SUBSCRIPTIONS]
        config[PUSH]["enabled"] = True
        config[PUSH]["unsubscribed"] = False
        _write_strict(user_id, config)
    return status(user_id)


def unsubscribe(user_id, channel=None):
    if channel is not None and channel not in CHANNELS:
        raise ValueError("channel must be email or push")
    with _CONFIG_LOCK:
        config = _config(user_id)
        for name in (channel,) if channel else CHANNELS:
            config[name]["enabled"] = False
            config[name]["unsubscribed"] = True
            if name == PUSH:
                config[name]["subscriptions"] = []
        _write_strict(user_id, config)
    return status(user_id)


def _remove_push_subscription(user_id, endpoint):
    with _CONFIG_LOCK:
        config = _config(user_id)
        old = config[PUSH].get("subscriptions") or []
        rows = [r for r in old
                if not isinstance(r, dict) or r.get("endpoint") != endpoint]
        if len(rows) == len(old):
            return
        config[PUSH]["subscriptions"] = rows
        _write_strict(user_id, config)


def _send_email(address, copy, sender=None):
    payload = {
        "from": sender or (os.getenv("A4T_WAITLIST_FROM_EMAIL") or "").strip(),
        "to": [address], "subject": copy["title"], "text": copy["body"],
    }
    reply_to = (os.getenv("A4T_WAITLIST_REPLY_TO") or "").strip()
    if reply_to:
        payload["reply_to"] = reply_to
    return _wait._post_resend(payload)


class _NoRedirects(requests.Session):
    """A per-send session that makes redirect following impossible."""

    def post(self, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return super().post(*args, **kwargs)


def _send_push(subscription, copy):
    endpoint = subscription.get("endpoint") if isinstance(subscription, dict) else ""
    if not _valid_push_endpoint(endpoint):
        raise ValueError("push endpoint is not a supported browser push service")
    try:
        from pywebpush import webpush
    except ImportError as exc:
        raise RuntimeError("web push provider is unavailable") from exc
    session = _NoRedirects()
    try:
        return webpush(subscription_info=subscription, data=json.dumps(copy),
                       vapid_private_key=os.getenv("A4T_VAPID_PRIVATE_KEY"),
                       vapid_claims={"sub": os.getenv("A4T_VAPID_SUBJECT")},
                       timeout=_PUSH_TIMEOUT_SEC, requests_session=session)
    finally:
        session.close()


def _push_http_status(value):
    response = getattr(value, "response", None)
    return getattr(response, "status_code", None)


def _push_error_status(exc):
    return _push_http_status(exc) or getattr(exc, "status_code", None)


def deliver(user_id, notification):
    """Best-effort delivery result. This function never raises."""
    result = {EMAIL: {"status": "skipped"}, PUSH: {"status": "skipped"}}
    try:
        allowed, retry = _rl.check_user(_PUSH_RATE_LIMIT, str(user_id),
                                        fail_closed=True)
        if not allowed:
            return {name: {"status": "rate_limited", "retryAfterSec": retry}
                    for name in CHANNELS}
        with _CONFIG_LOCK:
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
                        response = _send_push(subscription, copy)
                        sent += 1
                        if _push_http_status(response) in (404, 410):
                            _remove_push_subscription(user_id, subscription.get("endpoint"))
                    except Exception as exc:
                        if _push_error_status(exc) in (404, 410):
                            _remove_push_subscription(user_id, subscription.get("endpoint"))
                        failed += 1
                result[PUSH] = {"status": "sent" if sent else "failed",
                                "sent": sent, "failed": failed}
    except Exception as exc:
        result[EMAIL] = result[PUSH] = {"status": "failed",
                                        "reason": type(exc).__name__}
    return result


def _worker():
    while True:
        user_id, notification = _DELIVERY_QUEUE.get()
        try:
            deliver(user_id, notification)
        except Exception as exc:  # noqa: BLE001 - worker must stay alive
            print(f"[Notifications] background delivery failed ({exc.__class__.__name__})")
        finally:
            _DELIVERY_QUEUE.task_done()


def _start_workers():
    global _WORKERS_STARTED
    if _WORKERS_STARTED:
        return
    with _WORKERS_LOCK:
        if _WORKERS_STARTED:
            return
        for index in range(_WORKERS):
            thread = threading.Thread(target=_worker, name=f"a4t-notify-{index}", daemon=True)
            thread.start()
        _WORKERS_STARTED = True


def enqueue(user_id, notification):
    """Queue delivery without ever blocking the caller or trading thread."""
    _start_workers()
    try:
        _DELIVERY_QUEUE.put_nowait((str(user_id), dict(notification)))
        return True
    except queue.Full:
        return False
