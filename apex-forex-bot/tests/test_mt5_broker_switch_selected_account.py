"""Switching active broker must not leave a stale "selected account" behind
on the broker being switched AWAY from.

Root cause (found investigating zero MT5 candles + 401/503 on
accounts/<ctid>/candles for an MT5-active user): mt5_link.activate() never
touched ctrader_link's own selectedCtid/selectedMode, so a client who had a
cTrader account selected before connecting MT5 kept getting that STALE
cTrader ctid back from ctrader/status forever after switching to MT5 — and
a reader that trusts that selection without separately checking broker_kind
(the rule page's candle fetch) then asked a now-irrelevant cTrader account
for candles instead of MT5, which is read-auth-denied for a pure-MT5 user.

This exercises the fix in both directions:
  1. activate() (switching TO mt5) must clear ctrader_link's selected
     account via the new ctrader_link.clear_selected_account().
  2. disconnect() (switching BACK to cTrader) must clear the stale
     mt5_active_server left behind once broker_kind reverts, the same way
     mt5_active_login already was.

Run: python tests/test_mt5_broker_switch_selected_account.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-selected-account-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("CTRADER_OAUTH_SIGNING_SECRET", "test-oauth-signing-secret")
os.environ.setdefault("CTRADER_REDIRECT_URI", "https://apex4traders.test/api/v1/ctrader/callback")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("CTRADER_CLIENT_SECRET", "test-ctrader-client-secret")

from apex import user_store  # noqa: E402
from apex.brokers import mt5_bridge as bridge  # noqa: E402
from apex.platform import ctrader_link as L  # noqa: E402
from apex.platform import mt5_link  # noqa: E402


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0

DEMO_ACC = {"ctid": 501, "live": False, "label": "Demo 501"}


def ctrader_connect_and_select(user_id, ctid=501):
    """Connect a cTrader account and select it, end to end, no network."""
    started = L.begin(user_id)
    state = started["authorizeUrl"].split("state=")[1].split("&")[0]
    L.handle_callback(
        {"code": "auth-code-xyz", "state": state},
        exchanger=lambda c, u: {"accessToken": "acc-tok", "refreshToken": "ref-tok",
                                "expiresIn": 2592000})
    L.complete(user_id, started["nonce"], lister=lambda a: [DEMO_ACC])
    return L.select_account(user_id, ctid)


def sync_mt5(uid, secret, session, login, server, balance=4271.02):
    bridge.handle_sync(
        f"SECRET={secret}\nSESSION={session}\nINSTALL=first\nMODE=DEMO\n"
        f"LOGIN={login}\nSERVER={server}\nSYMBOL=EURUSD\nPOSITION=NONE\n"
        f"BALANCE={balance}\n")


uid = "selected-account-user"

print("\n1. activate() clears a stale cTrader selection on a real switch")
ctrader_connect_and_select(uid, 501)
check("a cTrader account is selected before any MT5 activity",
      L.public_status(uid)["selected"] == {"ctid": 501, "mode": "demo"},
      L.public_status(uid)["selected"])

secret = mt5_link.connect(uid)["secret"]
sync_mt5(uid, secret, "s1", login=42, server="demo-server-1")
out = mt5_link.activate(uid)
check("activate() succeeds", out.get("activated") is True, out)
check("the stale cTrader selection is cleared once MT5 is active",
      L.public_status(uid)["selected"] is None, L.public_status(uid)["selected"])
check("the cTrader CONNECTION itself survives — only the selection is cleared",
      L.public_status(uid)["connected"] is True)

print("\n2. re-activating the SAME MT5 account is not a cTrader->MT5 switch")
# Re-select the cTrader account (simulating the client picking it again
# while MT5 happens to already be active) so re-activating the same MT5
# account can be told apart from "activate() clears it on every call".
L.select_account(uid, 501)
out2 = mt5_link.activate(uid)
check("re-activating the same MT5 account still succeeds",
      out2.get("activated") is True, out2)
check("it is NOT a cTrader->MT5 switch, so it must not touch the selection",
      L.public_status(uid)["selected"] == {"ctid": 501, "mode": "demo"},
      L.public_status(uid)["selected"])

print("\n3. generating a NEW mt5 secret (mt5_link.connect(), pre-existing, "
      "unrelated behavior) itself reverts broker_kind to ctrader as part of "
      "its own rotation-safety flow — so activating on it is correctly a "
      "fresh cTrader->MT5 switch, and clears the selection again")
L.select_account(uid, 501)  # restore it so this step can observe it being cleared
secret2 = mt5_link.connect(uid)["secret"]
check("connect()'s own secret rotation already reverted broker_kind to "
      "ctrader before activate() is even called",
      user_store.load(uid).get("broker_kind") == "ctrader",
      user_store.load(uid).get("broker_kind"))
sync_mt5(uid, secret2, "s2", login=43, server="demo-server-2")
out3 = mt5_link.activate(uid)
check("activating the new MT5 account succeeds",
      out3.get("activated") is True, out3)
check("the cTrader selection is cleared again by this genuine switch",
      L.public_status(uid)["selected"] is None, L.public_status(uid)["selected"])

print("\n4. disconnect() clears the stale mt5_active_server on the reverse switch")
with patch("apex.platform.broker_read.account",
           return_value={"status": "ok", "balance": 500.0}):
    mt5_link.disconnect(uid)
rec = user_store.load(uid)
check("broker_kind reverts to ctrader", rec.get("broker_kind") == "ctrader", rec.get("broker_kind"))
check("mt5_active_login is cleared (unchanged behavior from revoke())",
      not rec.get("mt5_active_login"), rec.get("mt5_active_login"))
check("mt5_active_server is ALSO cleared, same as the login",
      not rec.get("mt5_active_server"), rec.get("mt5_active_server"))

print("\n5. a cTrader connection read failure during activate() must not "
      "raise or block the switch — best-effort only, like the peak reset")
uid2 = "selected-account-user-2"
ctrader_connect_and_select(uid2, 501)
secret3 = mt5_link.connect(uid2)["secret"]
sync_mt5(uid2, secret3, "s1", login=44, server="demo-server-3")
with patch("apex.platform.ctrader_link._save_link",
           side_effect=L.LinkConfigError("STORE_UNAVAILABLE", "boom")):
    try:
        out4 = mt5_link.activate(uid2)
        check("activate() does not raise when clearing the selection fails",
              out4.get("activated") is True, out4)
    except Exception as e:                                   # noqa: BLE001
        check("activate() does not raise when clearing the selection fails",
              False, e)

print("\n6. a user with no cTrader connection at all: activate() must not "
      "raise just because there is nothing to clear")
uid3 = "selected-account-user-3"
secret4 = mt5_link.connect(uid3)["secret"]
sync_mt5(uid3, secret4, "s1", login=45, server="demo-server-4")
try:
    out5 = mt5_link.activate(uid3)
    check("activate() succeeds with no cTrader connection to clear",
          out5.get("activated") is True, out5)
except Exception as e:                                        # noqa: BLE001
    check("activate() succeeds with no cTrader connection to clear", False, e)
check("still no cTrader connection afterward (clear_selected_account did "
      "not fabricate one)",
      L.public_status(uid3)["connected"] is False)


print(f"\n{'ALL PASSED' if not check.failed else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
