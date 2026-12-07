"""automation_setup._bind, for an MT5-active user.

Before this fix, `_bind` called `ctrader_link.public_status` unconditionally,
which raises NOT_CONNECTED for any user with no cTrader account linked at
all — the normal case for an MT5-only client. The wizard's Start button
refused every MT5 user outright as a result. `_bind` must instead bind to
the MT5 login the user already activated (apex.platform.mt5_link.activate),
and never touch the cTrader link at all for such a user.

Run: python3 tests/test_platform_automation_setup_mt5_bind.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="a4t-mt5-bind-")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ["APP_ENV"] = "dev"
os.environ["PRODUCT"] = "forex"
os.environ["SUPABASE_URL"] = "https://stub.supabase.co"
os.environ["SUPABASE_ANON_KEY"] = "anon"
for _banned in ("A4T_LIVE_EXECUTION", "APEX_ALLOW_LIVE_ACCOUNTS",
                "A4T_LIVE_PILOT_PAIRS", "A4T_LIVE_PILOT_SYMBOLS",
                "A4T_LIVE_PILOT_MAX_UNITS", "PAPER_TRADING",
                "A4T_EMERGENCY_HALT"):
    os.environ.pop(_banned, None)

from apex import user_store                                  # noqa: E402
from apex.platform import automation as AU                   # noqa: E402
from apex.platform import automation_setup as S               # noqa: E402
from apex.platform import ctrader_link                        # noqa: E402

_fails = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        _fails.append(f"{name}{(' — ' + detail) if detail else ''}")
        print(f"  FAIL {name} {detail}")


USER_MT5 = "mt5-bind-user"
USER_CT = "ctrader-bind-user"

print("\n[1] an MT5-active user with no cTrader link at all binds to the "
      "MT5 login, never touching ctrader_link")
user_store.update(USER_MT5, {
    "broker_kind": "mt5", "mt5_active_login": "900123",
    "mt5_active_server": "Demo-Server",
}, strict=True)


def _boom(*a, **k):
    raise AssertionError("ctrader_link.public_status must not be called for an MT5-active user")


_real_public_status = ctrader_link.public_status
ctrader_link.public_status = _boom
try:
    account_id = S._bind(USER_MT5, "demo")
    check("binds to the MT5 login, not a cTrader ctid",
          account_id == "900123", account_id)
finally:
    ctrader_link.public_status = _real_public_status

print("\n[2] an MT5-active user with no verified login yet is refused "
      "cleanly, not with a cTrader-shaped error")
user_store.update("mt5-bind-user-2", {"broker_kind": "mt5"}, strict=True)
try:
    S._bind("mt5-bind-user-2", "demo")
    check("refuses when no mt5_active_login is on record", False)
except AU.AutomationRefused as exc:
    check("refuses with NOT_CONNECTED, naming MT5", exc.code == "NOT_CONNECTED", exc.code)

print("\n[3] a plain cTrader user (broker_kind unset) is unaffected — still "
      "goes through ctrader_link as before")
calls = []
_real_public_status2 = ctrader_link.public_status


def _spy(uid, **kw):
    calls.append(uid)
    return {"connected": False}


ctrader_link.public_status = _spy
try:
    try:
        S._bind(USER_CT, "demo")
        check("a disconnected cTrader user is still refused", False)
    except AU.AutomationRefused as exc:
        check("falls through to the cTrader NOT_CONNECTED path",
              exc.code == "NOT_CONNECTED", exc.code)
    check("ctrader_link.public_status WAS called for this non-MT5 user",
          calls == [USER_CT], calls)
finally:
    ctrader_link.public_status = _real_public_status2

print(f"\n{'All MT5 _bind checks passed.' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
