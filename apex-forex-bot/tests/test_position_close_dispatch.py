"""Item 1: closing a position from the web platform, for both brokers.

cTrader's existing close_demo() path is unit-tested elsewhere
(tests/test_mt5_*.py's cTrader fixtures and the pre-existing cTrader close
tests). This file covers the new MT5 branch and the active-broker
dispatcher in apex/platform/position_close.py.

Run: python tests/test_position_close_dispatch.py
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="close-dispatch-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("CTRADER_OAUTH_SIGNING_SECRET", "test-oauth-signing-secret")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")

from apex.brokers import mt5_bridge as bridge  # noqa: E402
from apex.platform import mt5_link, position_close  # noqa: E402
from apex.platform import broker_read as _read  # noqa: E402


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0

uid = "close-dispatch-user"
secret = mt5_link.connect(uid)["secret"]


def sync(token=secret, install="first", login="42", position="7|BUY|1.00|1.08|0|0",
         extra=""):
    return bridge.handle_sync(
        f"SECRET={token}\nSESSION=s1\nINSTALL={install}\nMODE=DEMO\nLOGIN={login}\n"
        f"SERVER=demo-server-1\nSYMBOL=EURUSD\nPOSITION={position}\n"
        "BALANCE=5000\n" + extra)


print("\n[1] close_demo dispatches to MT5 when broker_kind is mt5")
assert sync()[0] == 200
assert mt5_link.activate(uid)["activated"]
out = position_close.close_demo(uid, ctid="mt5", position_id="7")
check("QUEUED, not FILLED (MT5 has no synchronous close RPC)",
      out.get("status") == "QUEUED", out)
check("orderId is present", bool(out.get("orderId")), out)

print("\n[2] a retry of the SAME close request replays the first result, never "
      "enqueuing a second command (the ledger claim, not the queue guard)")
try:
    position_close.close_demo(uid, ctid="mt5", position_id="7")
    check("refused as a duplicate", False, "did not raise")
except position_close.CloseRefused as e:
    check("refused as a duplicate", e.code == "CLOSE_REFUSED", e.code)

print("\n[3] a ticket that was never opened reads as already closed, not an error")
out3 = position_close.close_demo(uid, ctid="mt5", position_id="555")
check("ALREADY_CLOSED for a ticket not in the EA's current position",
      out3.get("status") == "ALREADY_CLOSED", out3)

print("\n[4] a non-numeric position id is a 400, not a 500")
try:
    position_close.close_demo(uid, ctid="mt5", position_id="abc")
    check("BAD_POSITION_ID raised", False, "did not raise")
except position_close.CloseRefused as e:
    check("BAD_POSITION_ID raised", e.code == "BAD_POSITION_ID", e.code)

print("\n[5] the dispatcher routes on broker_kind even when ctid is a stale cTrader id")
assert sync(position="123|SELL|0.50|1.10|0|0")[0] == 200
# broker_kind is still "mt5" — a leftover cTrader ctid in the request must
# not escape the MT5 path.
out5 = position_close.close_demo(uid, ctid="47765456", position_id="123")
check("still dispatched to MT5 (matches the real ticket this time)",
      out5.get("status") == "QUEUED", out5)

print(f"\n{'ALL PASSED' if not check.failed else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
