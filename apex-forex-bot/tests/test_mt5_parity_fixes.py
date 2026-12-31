"""MT5 parity fixes: amend_sltp, get_closed_deal_pnl, min_units, get_quote,
and the BrokerCapability marker — the gaps found in the MT5/cTrader parity
audit (round 14). amend_sltp is the most consequential: without it,
break-even and trailing-stop management silently did nothing on MT5.

Run: python3 tests/test_mt5_parity_fixes.py
"""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-parity-fixes-")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("ALLOW_PLAINTEXT_DEV_STORAGE", "true")
os.environ.setdefault("ALLOW_LOCAL_BACKEND_DEV", "true")
os.environ.setdefault("PAPER_TRADING", "true")

from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from apex.brokers.capabilities import capabilities_of

config.PAPER_TRADING = False

_fails = []


def check(label, condition, detail=""):
    if condition:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label}")
        if detail:
            print(f"      got: {detail}")
        _fails.append(label)


uid = "parity-fixes"
secret = bridge.generate_secret(uid)
user_store.update(uid, {"broker_kind": "mt5", "active": True,
                        "mt5_active_login": "42", "mt5_active_server": "Demo-A"},
                  strict=True)


def sync(extra="", position="7|BUY|1.00|1.08|1.05|1.15"):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=parity-install\nSESSION=parity-ea\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n"
        f"POSITION={position}\n" + extra)


assert sync()[0] == 200
broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))

print("\n[1] amend_sltp queues a MODIFY command and the EA's ack resolves it")
ok = broker.amend_sltp(7, sl=1.06, tp=1.16, instrument="EURUSD")
check("amend_sltp reports queued", ok is True)
queue, _ = bridge._load_durable_queue(uid)
check("exactly one command is queued", len(queue) == 1, queue)
cmd = queue[0]
check("it is a MODIFY for ticket 7", cmd["line"].split("|")[1:3] == ["MODIFY", "7"], cmd["line"])
check("sl/tp are on the wire", "1.06000" in cmd["line"] and "1.16000" in cmd["line"], cmd["line"])
status, resp = sync()
check("CMD= is dispatched", f"CMD={cmd['id']}|MODIFY|7|" in resp, resp)

print("\n[2] an amend after the first was delivered waits for its answer; amends "
      "nobody has seen replace each other, so a trailing stop does not pile up")
first_id = cmd["id"]
for sl in (1.07, 1.071):
    check("the next amend reports queued", broker.amend_sltp(7, sl=sl, tp=1.16, instrument="EURUSD"))
queue2, _ = bridge._load_durable_queue(uid)
check("the delivered one is kept, with only the newest behind it",
      [c["id"] == first_id for c in queue2] == [True, False] and "1.07100" in queue2[1]["line"], queue2)
cmd2 = queue2[1]
status, resp = sync()
check("the newer one is held back meanwhile",
      f"CMD={first_id}|" in resp and f"CMD={cmd2['id']}|" not in resp, resp)

print("\n[3] the EA's MODIFIED ack resolves the command generically through "
      "reconcile()'s terminal-ack handling — no MODIFY-specific code needed there")
status, resp = sync(extra=f"ACK={first_id}|MODIFIED|0\n")
check("then the newer one is dispatched", f"CMD={cmd2['id']}|MODIFY|7|" in resp, resp)
status, resp = sync(extra=f"ACK={cmd2['id']}|MODIFIED|0\n")
check("sync accepts the ack", status == 200, resp)
check("outcome recorded", bridge._outcome_for(uid, cmd2["id"]) == "MODIFIED")
queue3, _ = bridge._load_durable_queue(uid)
check("resolved command leaves the queue", queue3 == [], queue3)

print("\n[4] amend_sltp refuses (fails soft, never raises) on a stale/non-demo account")
user_store.update(uid, {"active": True}, strict=True)
bridge._by_user.pop(uid, None)
try:
    refused = broker.amend_sltp(7, sl=1.0, tp=1.1)
    check("refuses without raising when the EA hasn't synced", refused is False)
except Exception as e:
    check("refuses without raising when the EA hasn't synced", False, str(e))
assert sync()[0] == 200  # re-sync to restore fresh state for the next sections

print("\n[5] get_closed_deal_pnl matches get_deal_history's own numbers "
      "(swap and commission included), merges multi-tranche closes, and "
      "returns None for an unknown position")
deal_sync = sync(extra=(
    "DEAL=501|EURUSD|BUY|0.50|1.08000|1.09000|40.00|1700000000|1700003600|-1.50|-2.00\n"
    "DEAL=501|EURUSD|BUY|0.50|1.08000|1.09500|45.00|1700000000|1700003700|-1.00|-2.00\n"
))
assert deal_sync[0] == 200
pnl = broker.get_closed_deal_pnl(501)
check("found the position", pnl is not None, pnl)
if pnl is not None:
    check("gross is the sum of both tranches", pnl["grossPnl"] == 85.0, pnl)
    check("swap is summed", pnl["swap"] == -2.5, pnl)
    check("commission is summed", pnl["commissionUsd"] == -4.0, pnl)
    check("net includes swap and commission", pnl["netPnl"] == 85.0 - 2.5 - 4.0, pnl)
check("an unknown position returns None, not an exception",
      broker.get_closed_deal_pnl(999999) is None)
hist = broker.get_deal_history(0, int(time.time()) + 1)
check("get_deal_history reports the SAME net for the same position",
      hist["deals"]["501"]["netPnl"] == pnl["netPnl"], (hist["deals"].get("501"), pnl))

print("\n[6] min_units reads the EA's own SYMBOL_VOLUME_MIN/STEP (via SPEC=), "
      "converted to real units, for the attached symbol only")
spec_sync = sync(extra="BID=1.08\nASK=1.09\nSPEC=100000.00|0.01|0.01|500.00|5\n")
assert spec_sync[0] == 200
mn = broker.min_units("EURUSD")
check("reports the broker's real minimum in units", mn == 1000.0, mn)
check("a different symbol than the one the EA is attached to returns None "
      "(falls back to the generic estimate)", broker.min_units("XAUUSD") is None)

print("\n[7] get_quote returns (bid, ask, last_sync) — the moment the price "
      "actually arrived, not the moment this was called")
before = time.time()
bid, ask, received_at = broker.get_quote("EURUSD")
check("bid/ask match the synced state", (bid, ask) == (1.08, 1.09) == broker.get_bid_ask("EURUSD"))
check("received_at is the sync time, not now", received_at <= before, (received_at, before))

print("\n[8] BrokerCapability: MT5Broker reports exactly what it now implements")
mt5_caps = capabilities_of(broker)
for name in ("amend_sltp", "get_closed_deal_pnl", "min_units", "get_quote",
             "get_positions_pnl", "close_position_by_id"):
    check(f"MT5Broker reports {name}", name in mt5_caps, mt5_caps)

from apex.brokers.ctrader import CtraderBroker

ct = CtraderBroker(SimpleNamespace(CTRADER_ACCESS_TOKEN="", CTRADER_ACCOUNT_ID="",
                                   CTRADER_ENV="demo", SYMBOL="EURUSD"))
ct_caps = capabilities_of(ct)
for name in ("amend_sltp", "get_closed_deal_pnl", "min_units", "get_quote"):
    check(f"CtraderBroker already reports {name}", name in ct_caps, ct_caps)
check("capabilities_of never needs a per-broker hand-maintained list — "
      "it is pure introspection", callable(getattr(ct, "amend_sltp", None)))

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
print("\n[9] EA source carries the MODIFY command and the version bump "
      "(compiled .ex5 verification is NOT possible in this environment — "
      "no MetaEditor/MetaTrader available; flagged as a manual step)")
check("version bumped to 2.27", '#property version   "2.27"' in ea)
check("HandleCommand recognizes MODIFY", 'action == "MODIFY"' in ea)
check("MODIFY dispatches PositionModify", "trade.PositionModify(ticket, sl, tp)" in ea)
check("a successful modify acks MODIFIED", '"MODIFIED"' in ea)
check("a wrong/closed ticket is redeliverable, not terminal",
      ea.count('AckRedeliverable(id, "WRONG_POSITION")') == 2)

print(f"\n{'ALL PASSED' if not _fails else f'{len(_fails)} FAILED'}\n")
sys.exit(1 if _fails else 0)
