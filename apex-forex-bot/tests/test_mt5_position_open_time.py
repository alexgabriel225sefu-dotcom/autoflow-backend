"""Bug (e): /positions showed "—" for MT5's OPENED column because
MT5Broker.get_all_positions() never reported an openTime at all (the EA's
wire protocol has no timestamp field for a position). This adds a
server-side "first observed this ticket" timestamp as a close
approximation, carried forward across syncs of the same ticket and reset
only when the ticket actually changes.

Run: python tests/test_mt5_position_open_time.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-open-time-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")

from apex.brokers import mt5_bridge as bridge  # noqa: E402


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0

uid = "open-time-user"
secret = bridge.generate_secret(uid)


def sync(position):
    return bridge.handle_sync(
        f"SECRET={secret}\nSESSION=s1\nINSTALL=first\nMODE=DEMO\nLOGIN=42\n"
        f"SERVER=demo-server-1\nSYMBOL=EURUSD\nPOSITION={position}\n")


broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))

print("\n[1] a new ticket gets an openTime close to now")
before = time.time()
assert sync("7|BUY|1.00|1.08|0|0")[0] == 200
rows = broker.get_all_positions()
check("exactly one row", len(rows) == 1, rows)
open_time = rows[0].get("openTime")
check("openTime is set and close to now",
      open_time is not None and abs(open_time - before) < 5, open_time)

print("\n[2] a later sync of the SAME ticket keeps the original openTime")
time.sleep(0.2)
assert sync("7|BUY|1.00|1.08|0|0")[0] == 200
rows2 = broker.get_all_positions()
check("openTime unchanged across syncs of the same ticket",
      rows2[0].get("openTime") == open_time, (rows2[0].get("openTime"), open_time))

print("\n[3] a DIFFERENT ticket (position closed and reopened) gets a NEW openTime")
time.sleep(0.2)
assert sync("8|SELL|0.50|1.10|0|0")[0] == 200
rows3 = broker.get_all_positions()
check("openTime advanced for the new ticket",
      rows3[0].get("openTime") is not None and rows3[0]["openTime"] > open_time,
      (rows3[0].get("openTime"), open_time))

print("\n[4] flat (no position) reports no rows, same as before")
assert sync("NONE")[0] == 200
check("no rows when flat", broker.get_all_positions() == [])

print(f"\n{'ALL PASSED' if not check.failed else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
