"""The MT5 connect lifecycle through the actual HTTP dispatcher — the Phase 3
surface a browser's "Connect MT5" page calls, mirroring the ctrader/* route
tests. Proves the secret is handed out once, email verification and method
rules are enforced the same way the cTrader routes enforce them, and that
connecting/disconnecting flips broker_kind the way user_loop expects.

Run: python3 tests/test_mt5_connect_api.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5api-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["SUPABASE_URL"] = "https://stub.supabase.co"
os.environ["SUPABASE_ANON_KEY"] = "anon"
os.environ["CTRADER_REDIRECT_URI"] = "https://apex4traders.test/api/v1/ctrader/callback"
from cryptography.fernet import Fernet  # noqa: E402
os.environ["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()

from apex.platform import api as _API            # noqa: E402
from apex.platform import identity as _ID        # noqa: E402
from apex import user_store as _ustore           # noqa: E402

USER = "ffffffff-2222-4222-8222-ffffffffffff"
_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + str(detail)) if detail else ''}")
        print(f"  FAIL {name} {detail}")


def _call(route, method="GET", *, verified=True):
    _API._id.verify_token = lambda token, **kw: _ID.Principal(
        user_id=USER, email="o@apex4traders.test", email_verified=verified)
    res = _API._handle(method, "/api/v1/" + route,
                        headers={"Authorization": "Bearer stub"},
                        client_key="203.0.113.%d" % (hash(route) % 200 + 20))
    assert res is not None, route
    return res


print("\n[1] before connecting, status says so honestly")
status, body = _call("mt5/status")
check("200", status == 200, status)
check("linked is false", body.get("linked") is False, body)
check("connected is false", body.get("connected") is False, body)
check("isCurrentBroker is false — this user is still on cTrader", body.get("isCurrentBroker") is False, body)

print("\n[2] method guard: connect/disconnect must be POSTed, same as ctrader/*")
status, body = _call("mt5/connect", method="GET")
check("GETting an action route is refused",
      status == 405, (status, body))

print("\n[3] connecting requires a verified email")
status, body = _call("mt5/connect", method="POST", verified=False)
check("unverified email is refused, not silently allowed",
      status == 401 and (body.get("error") or {}).get("code") == "AUTH_REQUIRED",
      (status, body))

print("\n[4] connecting issues a secret exactly once, in the response")
status, body = _call("mt5/connect", method="POST")
check("200", status == 200, status)
secret = (body.get("mt5") or {}).get("secret")
check("a secret came back", isinstance(secret, str) and len(secret) > 10, body)
check("provider is mt5", (body.get("mt5") or {}).get("provider") == "mt5", body)
check("the stored record round-trips to the same secret the client was shown",
      _ustore.load(USER).get("mt5_bridge_secret") == secret, "load() mismatch")

print("\n[5] after connecting, status reflects it and broker_kind flipped")
status, body = _call("mt5/status")
check("linked is now true", body.get("linked") is True, body)
check("isCurrentBroker is true — connect() made MT5 this user's broker",
      body.get("isCurrentBroker") is True, body)
check("user_loop will build an MT5Broker for this user",
      _ustore.load(USER).get("broker_kind") == "mt5", _ustore.load(USER))

print("\n[6] disconnecting falls back to cTrader, not a half-linked MT5")
status, body = _call("mt5/disconnect", method="POST")
check("200", status == 200, status)
check("disconnect answers the resource flat, like ctrader/disconnect's convention",
      body.get("linked") is False, body)
check("broker_kind fell back to ctrader — never left dangling on mt5 with no secret",
      _ustore.load(USER).get("broker_kind") == "ctrader", _ustore.load(USER))

print("\n[7] an unknown mt5/ action 404s instead of falling through to another route")
status, body = _call("mt5/nonsense", method="POST")
check("404", status == 404, (status, body))

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 connect-API checks passed.")
