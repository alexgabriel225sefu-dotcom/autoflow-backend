"""B5 notification delivery: safe opt-in channels and failed providers."""

import base64
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid02
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-b5-notify-")
for name in ("RESEND_API_KEY", "A4T_WAITLIST_FROM_EMAIL", "A4T_VAPID_PRIVATE_KEY",
             "A4T_VAPID_PUBLIC_KEY", "A4T_VAPID_SUBJECT"):
    os.environ.pop(name, None)

from apex.platform import notification_delivery as delivery  # noqa: E402
from apex.platform import notifications  # noqa: E402


USER = "b5-user"
VERIFIED = SimpleNamespace(email="client@example.com", email_verified=True)
UNVERIFIED = SimpleNamespace(email="client@example.com", email_verified=False)
NOTE = {"title": "Account needs attention", "body": "Reconnect the broker."}
REAL_SEND_PUSH = delivery._send_push
REAL_PUSH_CONFIGURED = delivery._push_configured


def check(name, condition):
    if not condition:
        raise AssertionError(name)
    print(f"  ok   {name}")


print("\nB5 notification delivery")
check("email is opt-in by default", delivery.status(USER)["channels"]["email"]["enabled"] is False)
check("status uses the principal's current email verification",
      delivery.status("fresh-user", principal=VERIFIED)["channels"]["email"]["verified"] is True)
try:
    delivery.set_preference(USER, "email", enabled=True, principal=UNVERIFIED)
except PermissionError:
    pass
else:
    raise AssertionError("unverified email was enabled")
check("unverified contact cannot opt in", True)
delivery.set_preference(USER, "email", enabled=False, principal=UNVERIFIED)
check("turning email off does not require verification", True)

try:
    delivery.set_preference(USER, "email", enabled="false", principal=VERIFIED)
except ValueError:
    pass
else:
    raise AssertionError("non-boolean preference was accepted")
check("preference enabled requires a real boolean", True)

delivery.set_preference(USER, "email", enabled=True, principal=VERIFIED)
check("missing email provider is unavailable",
      delivery.status(USER)["channels"]["email"]["available"] is False)
check("missing push keys are unavailable",
      delivery.status(USER)["channels"]["push"]["available"] is False)

sent = []
delivery._email_configured = lambda: True
delivery._send_email = lambda address, copy: sent.append((address, copy)) or "provider-id"
delivery._rl.check_user = lambda *args, **kwargs: (True, 0)
result = delivery.deliver(USER, NOTE)
check("verified opt-in sends email text from explain", result["email"]["status"] == "sent")
check("email receives the server-authored copy", sent[0][1]["body"] == NOTE["body"])

delivery._send_email = lambda address, copy: (_ for _ in ()).throw(RuntimeError("provider down"))
check("provider failure is reported without raising",
      delivery.deliver(USER, NOTE)["email"]["status"] == "failed")

original_deliver = delivery.deliver
delivery._DELIVERY_QUEUE.join()
def slow_delivery(*_args, **_kwargs):
    time.sleep(0.35)
delivery.deliver = slow_delivery
started = time.monotonic()
queued = notifications.notify(USER, type=notifications.SYSTEM, title="Queued")
elapsed = time.monotonic() - started
check("slow provider does not delay notify", elapsed < 0.15 and queued["delivery"]["status"] == "queued")
delivery._DELIVERY_QUEUE.join()
delivery.deliver = original_deliver

delivery._rl.check_user = lambda *args, **kwargs: (False, 17)
check("rate limit prevents delivery", delivery.deliver(USER, NOTE)["email"]["status"] == "rate_limited")
delivery._rl.check_user = lambda *args, **kwargs: (True, 0)
delivery.unsubscribe(USER, "email")
check("unsubscribe disables delivery",
      delivery.deliver(USER, NOTE)["email"]["status"] == "skipped")

delivery._push_configured = lambda: True
delivery._send_push = lambda subscription, copy: None
delivery.add_push_subscription(USER, {
    "endpoint": "https://fcm.googleapis.com/fcm/send/subscription",
    "keys": {"p256dh": "public-key", "auth": "auth-key"},
})
check("push subscription opts in", delivery.status(USER)["channels"]["push"]["enabled"] is True)
check("push provider failure is isolated",
      delivery.deliver(USER, NOTE)["push"]["status"] == "sent")

for endpoint in ("https://169.254.169.254/", "https://localhost:8443/"):
    try:
        delivery.add_push_subscription(USER, {
            "endpoint": endpoint,
            "keys": {"p256dh": "public-key", "auth": "auth-key"},
        })
    except ValueError:
        pass
    else:
        raise AssertionError(f"internal push endpoint accepted: {endpoint}")
check("internal push URLs are refused", True)

vapid = Vapid02()
vapid.generate_keys()
private_raw = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
public_key = vapid.public_key.public_bytes(
    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
subscription_key = ec.generate_private_key(ec.SECP256R1()).public_key()
subscription_public = subscription_key.public_bytes(
    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
b64 = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode()
os.environ.update(
    A4T_VAPID_PRIVATE_KEY=b64(private_raw),
    A4T_VAPID_PUBLIC_KEY=b64(public_key),
    A4T_VAPID_SUBJECT="mailto:test@example.com",
)
delivery._push_configured = REAL_PUSH_CONFIGURED
delivery._send_push = REAL_SEND_PUSH
delivery.unsubscribe(USER, "push")
delivery.add_push_subscription(USER, {
    "endpoint": "https://fcm.googleapis.com/fcm/send/real-library",
    "keys": {"p256dh": b64(subscription_public), "auth": b64(os.urandom(16))},
})
sent_requests = []

def fake_send(session, request, **kwargs):
    sent_requests.append((request, kwargs))
    response = requests.Response()
    response.status_code = 410
    response.url = request.url
    response.request = request
    return response

with patch.object(requests.Session, "send", new=fake_send):
    delivery.deliver(USER, NOTE)
check("real pywebpush sends exactly one request", len(sent_requests) == 1)
check("real pywebpush receives the explicit timeout",
      sent_requests[0][1].get("timeout") == 3)
check("real pywebpush follows no redirects",
      sent_requests[0][1].get("allow_redirects") is False)
check("real pywebpush removes a 410 subscription",
      delivery.status(USER)["channels"]["push"]["subscriptions"] == 0)

delivery.add_push_subscription(USER, {
    "endpoint": "https://fcm.googleapis.com/fcm/send/subscription-2",
    "keys": {"p256dh": "public-key", "auth": "auth-key"},
})
original_write = delivery._store._write_strict
delivery._store._write_strict = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("store down"))
try:
    delivery.unsubscribe(USER, "push")
except RuntimeError:
    pass
else:
    raise AssertionError("unsubscribe reported success after store failure")
finally:
    delivery._store._write_strict = original_write
check("store failure keeps unsubscribe from reporting success", delivery.status(USER)["channels"]["push"]["enabled"] is True)
delivery.unsubscribe(USER, "push")
check("push unsubscribe removes subscriptions",
      delivery.status(USER)["channels"]["push"]["subscriptions"] == 0)

# The existing notification centre must stay usable if optional delivery fails.
delivery.deliver = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("down"))
row = notifications.notify(USER, type=notifications.SYSTEM, title="Stored", body="Still readable")
check("notification write survives delivery failure", row["title"] == "Stored")
check("stored notification remains queryable",
      any(row["title"] == "Stored" for row in notifications.query(USER)["notifications"]))
print("All B5 notification delivery checks passed.")
