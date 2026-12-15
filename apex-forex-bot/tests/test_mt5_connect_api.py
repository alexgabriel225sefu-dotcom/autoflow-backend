"""The MT5 connect/activate lifecycle through the actual HTTP dispatcher —
the Phase 3 surface a browser's "Connect MT5" page calls, mirroring the
ctrader/* route tests. Proves the secret is handed out once, email
verification and method rules are enforced the same way the cTrader routes
enforce them, and — the part added after Codex's P1 review of the first cut
of this route — that connect() alone never makes MT5 the active broker:
activate() is a separate step, refused while the account mode is unverified
or while automation is RUNNING for this user.

Run: python3 tests/test_mt5_connect_api.py
"""
import json
import os
import sys
import tempfile
from unittest.mock import patch as _patch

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
from apex.platform import automation as _AUTO    # noqa: E402
from apex.brokers import mt5_bridge as _MB       # noqa: E402
from apex import user_store as _ustore           # noqa: E402
from apex import user_loop as _UL                # noqa: E402


def _mark_loop_alive(user_id):
    """A stored RUNNING alone no longer blocks an MT5 switch — see
    mt5_link._automation_blocks_mt5_change — so a test proving the block
    fires must make the loop actually alive too, the same way a real
    running account would be."""
    _UL._loops[str(user_id)] = {"running": True}


def _mark_loop_dead(user_id):
    _UL._loops.pop(str(user_id), None)

USER = "ffffffff-2222-4222-8222-ffffffffffff"
_fails = []

# The dev/local-JSON backend this test env runs on has no shared blob store
# (get_blob_strict always answers None without Redis/Upstash configured) —
# only user_store.load/update (plain user records) work locally. mt5_bridge's
# token->user_id reverse index is a blob, so it never resolves here unless
# this is patched in, same as tests/test_mt5_bridge.py's own MemStore does.
# load/update are left alone: those already work against the real local-JSON
# files, and this test needs the real ones so api.py's other reads/writes
# (trial start, entitlement, automation state) behave exactly as in dev.
_blobs: dict = {}
_ustore.get_blob_strict = lambda k: _blobs.get(k)
_ustore.set_blob = lambda k, v, ttl_s=None: _blobs.__setitem__(k, v) or True
_ustore.del_blob = lambda k: (1 if _blobs.pop(k, None) is not None else 0)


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

print("\n[5] connecting ALONE never makes MT5 the active broker")
status, body = _call("mt5/status")
check("linked is now true", body.get("linked") is True, body)
check("isCurrentBroker is still false — connect() only links, it does not activate",
      body.get("isCurrentBroker") is False, body)
check("broker_kind is untouched by connect()",
      _ustore.load(USER).get("broker_kind") != "mt5", _ustore.load(USER))
check("canActivate is false — no EA sync has reported a mode yet",
      body.get("canActivate") is False, body)

print("\n[6] activating before the EA has ever synced is refused honestly")
status, body = _call("mt5/activate", method="POST")
check("409 MODE_UNVERIFIED, not a silent activation",
      status == 409 and (body.get("error") or {}).get("code") == "MODE_UNVERIFIED",
      (status, body))
check("broker_kind is still untouched", _ustore.load(USER).get("broker_kind") != "mt5")

print("\n[7] once the EA syncs and reports a real mode, activation is allowed")
secret = _ustore.load(USER).get("mt5_bridge_secret")
_MB.handle_sync(f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.1\nASK=1.1\n"
                f"BALANCE=100\nEQUITY=100\nMODE=DEMO\nPOSITION=NONE\n")
status, body = _call("mt5/status")
check("canActivate is now true", body.get("canActivate") is True, body)
status, body = _call("mt5/activate", method="POST")
check("200", status == 200, (status, body))
check("mode is reported back", (body.get("mt5") or {}).get("mode") == "demo", body)
check("broker_kind flipped to mt5 — user_loop will build an MT5Broker",
      _ustore.load(USER).get("broker_kind") == "mt5", _ustore.load(USER))

print("\n[8] a RUNNING automation, genuinely alive and trading through a "
      "CONNECTED cTrader account, blocks activation even with a known mode")
_ustore.update(USER, {"broker_kind": "ctrader"})  # back to a clean slate
_AUTO._write(USER, {"state": _AUTO.RUNNING})
_mark_loop_alive(USER)
with _patch("apex.platform.ctrader_link.public_status",
            return_value={"connected": True}):
    status, body = _call("mt5/activate", method="POST")
check("409 AUTOMATION_RUNNING — never swap the broker under a running loop",
      status == 409 and (body.get("error") or {}).get("code") == "AUTOMATION_RUNNING",
      (status, body))
check("broker_kind stayed on ctrader", _ustore.load(USER).get("broker_kind") == "ctrader")
_AUTO._write(USER, {"state": _AUTO.STOPPED})
_mark_loop_dead(USER)
status, body = _call("mt5/activate", method="POST")
check("activation succeeds again once automation is stopped",
      status == 200, (status, body))

print("\n[8b] a stored RUNNING whose loop actually died (a container "
      "restart, a crash) blocks nothing — the raw stored flag used to be "
      "trusted on its own and refused every MT5 switch forever once the "
      "two disagreed")
_ustore.update(USER, {"broker_kind": "ctrader"})
_AUTO._write(USER, {"state": _AUTO.RUNNING})
_mark_loop_dead(USER)
status, body = _call("mt5/activate", method="POST")
check("activation succeeds — the stored flag alone is not enough to block it",
      status == 200, (status, body))
_AUTO._write(USER, {"state": _AUTO.STOPPED})

print("\n[8c] a RUNNING, truly alive loop trading through cTrader blocks "
      "nothing once cTrader itself is disconnected — nothing left to "
      "protect by refusing the switch")
_ustore.update(USER, {"broker_kind": "ctrader"})
_AUTO._write(USER, {"state": _AUTO.RUNNING})
_mark_loop_alive(USER)
status, body = _call("mt5/activate", method="POST")
check("activation succeeds — cTrader was never connected in this test env",
      status == 200, (status, body))
_AUTO._write(USER, {"state": _AUTO.STOPPED})
_mark_loop_dead(USER)

print("\n[9] disconnecting falls back to cTrader, not a half-linked MT5")
status, body = _call("mt5/activate", method="POST")
check("re-activated for this section", status == 200, (status, body))
status, body = _call("mt5/disconnect", method="POST")
check("200", status == 200, status)
check("disconnect answers the resource flat, like ctrader/disconnect's convention",
      body.get("linked") is False, body)
check("broker_kind fell back to ctrader — never left dangling on mt5 with no secret",
      _ustore.load(USER).get("broker_kind") == "ctrader", _ustore.load(USER))

print("\n[9b] a RUNNING automation blocks disconnect too — the mirror image "
      "of [8], found in Codex's review: activate() already refused while "
      "RUNNING, disconnect() did not, so a running MT5 loop's broker could "
      "be silently swapped out from under it")
# [9] revoked the secret via disconnect() — reconnect and re-sync from
# scratch before this section can activate again.
status, body = _call("mt5/connect", method="POST")
check("reconnected for this section", status == 200, (status, body))
secret = (body.get("mt5") or {}).get("secret")
_MB.handle_sync(f"SECRET={secret}\nSESSION=test-session\nINSTALL=test-install\nLOGIN=123456\nSERVER=demo-server-1\nSYMBOL=EURUSD\nBID=1.1\nASK=1.1\n"
                f"BALANCE=100\nEQUITY=100\nMODE=DEMO\nPOSITION=NONE\n")
status, body = _call("mt5/activate", method="POST")
check("re-activated for this section", status == 200, (status, body))
_AUTO._write(USER, {"state": _AUTO.RUNNING})
_mark_loop_alive(USER)
status, body = _call("mt5/disconnect", method="POST")
check("409 AUTOMATION_RUNNING — never swap the broker under a running loop",
      status == 409 and (body.get("error") or {}).get("code") == "AUTOMATION_RUNNING",
      (status, body))
check("broker_kind stayed on mt5", _ustore.load(USER).get("broker_kind") == "mt5")
_AUTO._write(USER, {"state": _AUTO.STOPPED})
_mark_loop_dead(USER)
status, body = _call("mt5/disconnect", method="POST")
check("disconnect succeeds again once automation is stopped",
      status == 200, (status, body))

print("\n[10] an unknown mt5/ action 404s instead of falling through to another route")
status, body = _call("mt5/nonsense", method="POST")
check("404", status == 404, (status, body))

print("\n[11] mt5/status never trusts a cached session either — found in "
      "Codex's review: connect/activate/disconnect were already fresh, "
      "status was left on the positive auth cache")
_seen_fresh = []
_real_verify_token = _API._id.verify_token


def _spy(token, **kw):
    _seen_fresh.append(kw.get("fresh"))
    return _ID.Principal(user_id=USER, email="o@apex4traders.test",
                         email_verified=True)


_API._id.verify_token = _spy
try:
    status, _body = _API._handle(
        "GET", "/api/v1/mt5/status", headers={"Authorization": "Bearer stub"},
        client_key="203.0.113.250")
    check("200", status == 200, status)
    check("verify_token was called with fresh=True",
          _seen_fresh and _seen_fresh[-1] is True, _seen_fresh)
finally:
    _API._id.verify_token = _real_verify_token

print()
if _fails:
    print(f"FAILED ({len(_fails)}):")
    for f in _fails:
        print("  -", f)
    sys.exit(1)
print("All MT5 connect-API checks passed.")
