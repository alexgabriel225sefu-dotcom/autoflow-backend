"""Bug (h): switching active broker left the drawdown peak at the OLD
account's balance, so should_stop() computed a bogus huge drawdown against
the NEW account's much smaller balance ("Drawdown from peak: -96.0%" on a
flat account) and silently blocked every entry.

Run: python tests/test_broker_switch_peak_reset.py
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="peak-reset-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("CTRADER_OAUTH_SIGNING_SECRET", "test-oauth-signing-secret")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")

from apex import strategies, user_store  # noqa: E402
from apex.brokers import mt5_bridge as bridge  # noqa: E402
from apex.platform import mt5_link  # noqa: E402


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0

uid = "peak-reset-user"
secret = mt5_link.connect(uid)["secret"]
bridge.handle_sync(
    f"SECRET={secret}\nSESSION=s1\nINSTALL=first\nMODE=DEMO\nLOGIN=42\n"
    "SERVER=demo-server-1\nSYMBOL=EURUSD\nPOSITION=NONE\n"
    "BALANCE=4271.02\n")

# [1] A stale, huge peak (as if left over from a previous MT5 session with
# a ~1.3M balance) must NOT survive activating MT5 with a small balance.
strategies.get_session(uid)["peakBalance"] = 1_300_000.0
out = mt5_link.activate(uid)
check("activate() succeeds", out.get("activated") is True, out)
peak_after_activate = strategies.get_session(uid)["peakBalance"]
check("peak reset to the MT5 account's real balance on activate",
      abs(peak_after_activate - 4271.02) < 0.01, peak_after_activate)

stop = strategies.should_stop(4271.02, 4271.02, max_daily_loss_pct=100,
                               max_dd_pct=25, user_id=uid)
check("no bogus drawdown stop right after activating", not stop["stop"], stop)

# [2] Switching back to cTrader (disconnect) must reset the peak to the
# cTrader account's balance, not leave the MT5 peak in place.
with patch("apex.platform.broker_read.account",
           return_value={"status": "ok", "balance": 500.0}):
    mt5_link.disconnect(uid)
peak_after_disconnect = strategies.get_session(uid)["peakBalance"]
check("peak reset to the cTrader account's balance on disconnect",
      abs(peak_after_disconnect - 500.0) < 0.01, peak_after_disconnect)

# [3] A balance read failure during the switch must not raise or block the
# switch itself — best-effort only.
secret2 = mt5_link.connect(uid)["secret"]
bridge.handle_sync(
    f"SECRET={secret2}\nSESSION=s2\nINSTALL=first\nMODE=DEMO\nLOGIN=43\n"
    "SERVER=demo-server-2\nSYMBOL=EURUSD\nPOSITION=NONE\nBALANCE=9999\n")
with patch("apex.brokers.mt5_bridge.MT5Broker.get_balance",
           side_effect=RuntimeError("bridge offline")):
    try:
        out2 = mt5_link.activate(uid)
        check("activate() does not raise when the balance read fails",
              out2.get("activated") is True, out2)
    except Exception as e:                                   # noqa: BLE001
        check("activate() does not raise when the balance read fails",
              False, e)

# [4] The Risk Guard message now explains the numbers it used.
s = strategies.get_session(uid)
s["peakBalance"] = 1000.0
stop2 = strategies.should_stop(10.0, 10.0, max_daily_loss_pct=100,
                                max_dd_pct=25, user_id=uid)
reason = stop2["reasons"][0] if stop2["reasons"] else ""
check("stop reason names the balance and peak used",
      "$10.00" in reason and "$1,000.00" in reason, reason)


# [5] Re-activating the SAME already-active MT5 account (same login, same
# server — no actual switch) must NOT reset the peak. A real, still-
# relevant drawdown on the SAME account must survive an idempotent
# re-activation, not get silently erased every time the button is pressed
# again.
with patch("apex.brokers.mt5_bridge.MT5Broker.get_balance", return_value=9999.0):
    out3 = mt5_link.activate(uid)
    check("re-activating the same account succeeds", out3.get("activated") is True, out3)
    s = strategies.get_session(uid)
    s["peakBalance"] = 12345.0
    out4 = mt5_link.activate(uid)
    check("re-activating the SAME account again still succeeds",
          out4.get("activated") is True, out4)
    peak_after_reactivate = strategies.get_session(uid)["peakBalance"]
    check("the peak is UNCHANGED by a no-op re-activation of the same account",
          peak_after_reactivate == 12345.0, peak_after_reactivate)

# [6] But activating a DIFFERENT MT5 account (same broker_kind, different
# login) IS a genuine switch and must still reset the peak.
secret3 = mt5_link.connect(uid)["secret"]
bridge.handle_sync(
    f"SECRET={secret3}\nSESSION=s3\nINSTALL=first\nMODE=DEMO\nLOGIN=44\n"
    "SERVER=demo-server-3\nSYMBOL=EURUSD\nPOSITION=NONE\nBALANCE=777\n")
out5 = mt5_link.activate(uid)
check("activating a different MT5 account succeeds", out5.get("activated") is True, out5)
peak_after_switch = strategies.get_session(uid)["peakBalance"]
check("a genuine account switch (different login) still resets the peak",
      abs(peak_after_switch - 777.0) < 0.01, peak_after_switch)

print(f"\n{'ALL PASSED' if not check.failed else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
