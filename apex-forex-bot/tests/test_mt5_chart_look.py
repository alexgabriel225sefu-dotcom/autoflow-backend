"""ApexBridge's chart theme and panel only draw: no orders, no network, no secrets,
and the chart's own look is put back when the EA is removed.

Run: python3 tests/test_mt5_chart_look.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from apex.brokers import mt5_bridge as bridge

EA = (ROOT / "mt5" / "ApexBridge.mq5").read_text()
LOOK = EA.split("| Apex4Traders look: chart theme and status panel.", 1)[1]
CODE = EA[:-len(LOOK)]
_fails = []


def check(label, condition):
    print(f"  [{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        _fails.append(label)


def body(name):
    """One function, from its signature to the closing brace in column one."""
    found = re.search(rf"^\w+ {name}\([^)]*\)\n\{{\n(.*?)^\}}", EA, re.S | re.M)
    assert found, name
    return found.group(1)


version = re.search(r'#property version   "([^"]+)"', EA).group(1)
check("the EA, its sync body and the server agree on the version",
      version == bridge.EA_VERSION and f'"EA_VERSION={version}\\n' in EA)
for word in ("trade.", "OrderSend", "WebRequest", "HandleCommand", "GlobalVariable", "File",
             "Secret)", "+ Secret", "g_installId", "g_sessionId", "ACCOUNT_BALANCE"):
    check(f"the drawing code never uses {word}", word not in LOOK)
check("the drawing code cannot change the halt flag", "g_openHalted" not in LOOK and "OpensPaused()" in LOOK)

check("syncing runs before drawing", body("OnTimer").split() == ["SyncWithServer();", "DrawLook();"])
check("a price tick only redraws", body("OnTick").split() == ["DrawLook();"])
start = body("OnInit")
check("the look starts only after every startup check",
      start.rindex("StartLook();") > start.rindex("INIT_FAILED"))
stop = body("OnDeinit")
check("the session is released before the chart is restored",
      stop.index("ReleaseSession();") < stop.index("StopLook();"))
# MetaTrader refuses chart reads while an EA is being removed (error 4022), so
# reading there left the chart half restored.
restore = body("StopLook")
check("removal restores the chart from memory",
      "ChartSetInteger(0, LOOK_PROPS[i], g_chartOld[i])" in restore
      and not re.search(r"ChartGet|ObjectGet|ObjectFind|ObjectsTotal", restore))
check("removal restores before it deletes",
      restore.index("ChartSetInteger(") < restore.index("ObjectsDeleteAll(") < restore.index("Destroy("))
check("a start after a crash restores the saved values first",
      body("StartLook").split()[0] == "RecoverChart();" and "ObjectGetString(" in body("RecoverChart"))
check("the averages do not ask the chart about every bar",
      body("DrawAverage").count("ChartTimePriceToXY(") == 1
      and body("DrawAverage").index("ChartTimePriceToXY(") < body("DrawAverage").index("for("))
check("a value is saved before it is changed",
      body("StartLook").index("ObjectSetString(") < body("StartLook").index("ChartSetInteger("))
check("only its own objects are deleted",
      set(re.findall(r"ObjectsDeleteAll\(([^)]*)\)", EA)) == {"0, LOOK_PREFIX"} and "ObjectDelete(" not in EA)
props = re.search(r"LOOK_PROPS\[\] = \{(.*?)\};", LOOK, re.S).group(1)
values = re.search(r"LOOK_VALUES\[\] = \{(.*?)\};", LOOK, re.S).group(1)
values = re.sub(r"C'[^']*'", "colour", values)
check("every changed property has one value",
      len(props.split(",")) == len(values.split(",")) == len(set(props.split())))
rows = re.findall(r'^   "([0-9A-F]+)",?$', LOOK, re.M)
check("the logo is 294 by 40", len(rows) == 40 and {len(row) for row in rows} == {294})
check("an account that is not signed in is not called a demo account",
      "ACCOUNT_LOGIN) == 0" in body("DrawPanel"))
check("both inputs can switch it off",
      "input bool   ApexTheme" in CODE and "input bool   ApexPanel" in CODE)

print("\nRESULT:", "ALL PASSED" if not _fails else f"{len(_fails)} FAILED")
sys.exit(1 if _fails else 0)
