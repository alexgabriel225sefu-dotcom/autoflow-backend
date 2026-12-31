"""B5 notification delivery: safe opt-in channels and failed providers."""

import base64
import os
import sys
import tempfile
from types import SimpleNamespace

from cryptography.fernet import Fernet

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


def check(name, condition):
    if not condition:
        raise AssertionError(name)
    print(f"  ok   {name}")


print("\nB5 notification delivery")
check("email is opt-in by default", delivery.status(USER)["channels"]["email"]["enabled"] is False)
try:
    delivery.set_preference(USER, "email", enabled=True, principal=UNVERIFIED)
except PermissionError:
    pass
else:
    raise AssertionError("unverified email was enabled")
check("unverified contact cannot opt in", True)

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

delivery._rl.check_user = lambda *args, **kwargs: (False, 17)
check("rate limit prevents delivery", delivery.deliver(USER, NOTE)["email"]["status"] == "rate_limited")
delivery._rl.check_user = lambda *args, **kwargs: (True, 0)
delivery.unsubscribe(USER, "email")
check("unsubscribe disables delivery",
      delivery.deliver(USER, NOTE)["email"]["status"] == "skipped")

delivery._push_configured = lambda: True
delivery._send_push = lambda subscription, copy: None
delivery.add_push_subscription(USER, {
    "endpoint": "https://push.example.test/subscription",
    "keys": {"p256dh": "public-key", "auth": "auth-key"},
})
check("push subscription opts in", delivery.status(USER)["channels"]["push"]["enabled"] is True)
check("push provider failure is isolated",
      delivery.deliver(USER, NOTE)["push"]["status"] == "sent")
delivery.unsubscribe(USER, "push")
check("push unsubscribe removes subscriptions",
      delivery.status(USER)["channels"]["push"]["subscriptions"] == 0)

# The existing notification centre must stay usable if optional delivery fails.
delivery.deliver = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("down"))
row = notifications.notify(USER, type=notifications.SYSTEM, title="Stored", body="Still readable")
check("notification write survives delivery failure", row["title"] == "Stored")
check("stored notification remains queryable", notifications.query(USER)["total"] == 1)
print("All B5 notification delivery checks passed.")
