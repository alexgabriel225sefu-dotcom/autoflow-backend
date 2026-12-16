"""automation.start()'s two idempotency guards must ask whether the loop is
REALLY running, not just read the raw stored `state` field.

Root cause (live prod report, follow-up to the MT5-switch fix in PR #259):
a client's automation record was stuck at `state: RUNNING` with the engine
thread long dead (the same "marked running, loop not active" condition the
dashboard already names via `loopSplit` / `loopActive: false`). The record
display correctly showed "Stopped", but `start()`'s own ALREADY_RUNNING
guards read `rec.get("state") == RUNNING` directly — never checking
`is_actually_running` — so pressing Start on ANY rule, including a brand
new one, was refused with a stale "ALREADY_RUNNING · HTTP 409" naming a
rule the client was never trying to run.

This drives the REAL `automation.start` far enough to prove the guards let
a start through once the stored RUNNING is known to be stale (loop dead).
It fails at the first check past both guards (a refusal naming something
other than ALREADY_RUNNING) as proof the guards did not block it; reaching
ALREADY_RUNNING itself means they still did.

Run: python tests/test_automation_start_stale_running.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="automation-stale-running-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("APP_ENV", "dev")

from apex import user_loop                                   # noqa: E402
from apex.platform import automation as auto                 # noqa: E402

UID = "stale-running-user"


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        print(f"      got: {detail}")
        check.failed += 1


check.failed = 0


def _mark_loop_alive(alive):
    if alive:
        user_loop._loops[UID] = {"running": True}
    else:
        user_loop._loops.pop(UID, None)


print("\n1. stored RUNNING, loop genuinely alive, SAME rule — "
      "idempotent 'already running', not a refusal")
auto._write(UID, {"state": auto.RUNNING, "ruleDocId": "rule-1"})
_mark_loop_alive(True)
try:
    out = auto.start(UID, "rule-1")
    check("reports alreadyRunning, does not raise",
          out.get("alreadyRunning") is True, out)
except auto.AutomationRefused as e:
    check("reports alreadyRunning, does not raise", False, e.code)

print("\n2. stored RUNNING, loop genuinely alive, a DIFFERENT rule — "
      "still a real refusal")
auto._write(UID, {"state": auto.RUNNING, "ruleDocId": "rule-1"})
_mark_loop_alive(True)
got = None
try:
    auto.start(UID, "rule-2")
except auto.AutomationRefused as e:
    got = e.code
check("refused as ALREADY_RUNNING", got == "ALREADY_RUNNING", got)

print("\n3. stored RUNNING but the loop is NOT alive (the stuck-state bug) "
      "— must NOT refuse with the stale ALREADY_RUNNING, same rule")
auto._write(UID, {"state": auto.RUNNING, "ruleDocId": "rule-1"})
_mark_loop_alive(False)
got = None
try:
    auto.start(UID, "rule-1")
except auto.AutomationRefused as e:
    got = e.code
except Exception as e:                                       # noqa: BLE001
    got = type(e).__name__
check("not refused as ALREADY_RUNNING (first guard)",
      got != "ALREADY_RUNNING", got)

print("\n4. stored RUNNING but the loop is NOT alive — a DIFFERENT rule "
      "must also not hit the stale ALREADY_RUNNING (second guard)")
auto._write(UID, {"state": auto.RUNNING, "ruleDocId": "rule-1"})
_mark_loop_alive(False)
got = None
try:
    auto.start(UID, "rule-2")
except auto.AutomationRefused as e:
    got = e.code
except Exception as e:                                       # noqa: BLE001
    got = type(e).__name__
check("not refused as ALREADY_RUNNING (second guard)",
      got != "ALREADY_RUNNING", got)

print("\n5. STOPPING is still refused regardless of loop-alive state")
auto._write(UID, {"state": auto.STOPPING, "ruleDocId": "rule-1"})
_mark_loop_alive(False)
got = None
try:
    auto.start(UID, "rule-1")
except auto.AutomationRefused as e:
    got = e.code
check("refused as STOPPED_MEANWHILE", got == "STOPPED_MEANWHILE", got)

print()
if check.failed:
    print(f"{check.failed} check(s) failed.")
    sys.exit(1)
print("All automation-start stale-running checks passed.")
