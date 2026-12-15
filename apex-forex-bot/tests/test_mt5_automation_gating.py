"""mt5_link's MT5-switch gate (connect/activate/disconnect/canActivate) must
read whether automation is REALLY doing anything, not the raw stored
`state` field.

Root cause (live prod report): a client's automation record kept reading
`state: "running"` long after the loop stopped doing anything useful — once
because a circuit-breaker "capital protection" hold still leaves the loop
ticking (that part is accurate: a holding loop IS still alive), and once
because cTrader itself had been disconnected, so every one of that still-
ticking loop's broker calls was failing with NOT_CONNECTED. Either way, the
client was told forever to "stop automation before generating a new MT5
bridge secret" / "...before switching which broker it trades through", with
no automation left worth protecting by refusing the switch.

mt5_link.connect()/activate()/disconnect() and public_status()'s
`canActivate` all used to read `automation._read(user_id).get("state") ==
automation.RUNNING` directly. This is the SAME mistake automation.status()
itself was long ago fixed against via `_truthful_state` (a stored RUNNING
whose loop died is reported STOPPED there) — mt5_link's checks just never
got the same fix, and also never had the second half: a loop that really is
alive, but trading through a cTrader connection that is itself gone.

This exercises apex.platform.mt5_link._automation_blocks_mt5_change
directly, since it is the one place now making that call, rather than
driving every scenario through the full HTTP surface (test_mt5_connect_api.py
already covers the HTTP-level 409/200 behaviour for the two cases that
existed before this fix).

Run: python tests/test_mt5_automation_gating.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-automation-gating-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("APP_ENV", "dev")

from apex import user_loop                                   # noqa: E402
from apex.platform import automation as auto                 # noqa: E402
from apex.platform import mt5_link                            # noqa: E402

UID = "automation-gating-user"


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0


def _set_automation_state(state):
    auto._write(UID, {"state": state})


def _set_loop_alive(alive):
    if alive:
        user_loop._loops[UID] = {"running": True}
    else:
        user_loop._loops.pop(UID, None)


print("\n1. automation never marked RUNNING at all — never blocks")
_set_automation_state(auto.STOPPED)
_set_loop_alive(False)
check("not blocked", mt5_link._automation_blocks_mt5_change(UID) is False)

print("\n2. stored RUNNING but the loop is not actually alive "
      "(a container restart, a crash) — must not block")
_set_automation_state(auto.RUNNING)
_set_loop_alive(False)
check("not blocked — this is exactly the bug this fix closes",
      mt5_link._automation_blocks_mt5_change(UID) is False)

print("\n3. stored RUNNING, loop genuinely alive, broker_kind is mt5 — "
      "blocks regardless of cTrader (an MT5 run protects itself on its "
      "own terms, not cTrader's connection state)")
_set_automation_state(auto.RUNNING)
_set_loop_alive(True)
with patch("apex.platform.mt5_link.broker_kind", return_value="mt5"):
    check("blocked", mt5_link._automation_blocks_mt5_change(UID) is True)

print("\n4. stored RUNNING, loop genuinely alive, broker_kind is ctrader, "
      "and cTrader IS connected — blocks, same as before this fix")
with patch("apex.platform.mt5_link.broker_kind", return_value="ctrader"), \
     patch("apex.platform.ctrader_link.public_status",
           return_value={"connected": True}):
    check("blocked", mt5_link._automation_blocks_mt5_change(UID) is True)

print("\n5. stored RUNNING, loop genuinely alive, broker_kind is ctrader, "
      "but cTrader is NOT connected — must not block. This is the live "
      "prod scenario: capital-protection hold keeps the loop ticking, "
      "cTrader gets disconnected, and the client is told to stop "
      "automation that has nothing left to protect")
with patch("apex.platform.mt5_link.broker_kind", return_value="ctrader"), \
     patch("apex.platform.ctrader_link.public_status",
           return_value={"connected": False}):
    check("not blocked", mt5_link._automation_blocks_mt5_change(UID) is False)

print("\n6. the cTrader connection read itself fails (can't confirm either "
      "way) — the conservative answer is to block, not to let the switch "
      "through on an unconfirmed guess")
with patch("apex.platform.mt5_link.broker_kind", return_value="ctrader"), \
     patch("apex.platform.ctrader_link.public_status",
           side_effect=RuntimeError("store unavailable")):
    check("blocked (conservative)",
          mt5_link._automation_blocks_mt5_change(UID) is True)

_set_automation_state(auto.STOPPED)
_set_loop_alive(False)

print(f"\n{'ALL PASSED' if not check.failed else f'{check.failed} FAILED'}\n")
sys.exit(1 if check.failed else 0)
