"""Portable installations admit one sync session and fence uncertain deliveries."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-session-lease-")

from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)

config.PAPER_TRADING = False
uid = "portable-terminal"
secret = bridge.generate_secret(uid)
clock = [bridge.time.time()]


def sync(session, extra="", mode="DEMO"):
    session_field = f"SESSION={session}\n" if session is not None else ""
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=portable-slot\n{session_field}MODE={mode}\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n" + extra)


def enqueue(intent):
    return bridge.MT5Broker(SimpleNamespace(USER_ID=uid)).place_order(
        "BUY", 100_000, "EURUSD", intent_id=intent)["orderId"]


with patch.object(bridge.time, "time", side_effect=lambda: clock[0]):
    assert sync(None)[1].startswith("ERR=upgrade_required")
    assert sync("bad session")[1] == "ERR=invalid_session"
    assert sync("session-a")[0] == 200
    user_store.update(uid, {"active": True, "broker_kind": "mt5",
                            "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
    cmd = enqueue("first-decision")
    assert f"CMD={cmd}|" in sync("session-a")[1]
    result = sync("session-b", f"ACK={cmd}|NOT_SEEN|0\n", mode="REAL")
    assert result[0] == 409 and result[1].startswith("ERR=session_conflict")
    assert sync("session-b")[1].startswith("ERR=session_conflict")
    assert sync(None, f"ACK={cmd}|NOT_SEEN|0\n")[1].startswith("ERR=upgrade_required")
    assert user_store.load(uid)["active"] and bridge._outcome_for(uid, cmd) is None

    # Restarting the API does not lose the lease, and exact expiry does not
    # erase even an expired delivery whose outcome is unknown.
    bridge._by_user.clear()
    clock[0] += bridge.SESSION_LEASE_SECONDS - 1
    assert sync("session-b")[1].startswith("ERR=session_conflict")
    clock[0] += 1
    assert sync("session-b")[1].startswith("ERR=session_reconciliation_required")
    queue = bridge._load_durable_queue(uid)[0]
    clock[0] = max(clock[0], bridge._cmd_expires_at(queue[0]["line"]) + 1)
    assert sync("session-b")[1].startswith("ERR=session_reconciliation_required")
    assert f"CHECK={cmd}" in sync("session-a")[1]
    assert sync("session-a", f"ACK={cmd}|FILLED|1.10|7\n")[0] == 200
    assert bridge._outcome_for(uid, cmd) == "FILLED"
    assert sync("session-b")[1].startswith("ERR=session_conflict")
    clock[0] += bridge.SESSION_LEASE_SECONDS
    assert sync("session-b") == (200, "OK\nHALTED=0\n")
    fresh = enqueue("next-decision")
    assert sync("session-a")[1].startswith("ERR=session_conflict")
    assert f"CMD={fresh}|" in sync("session-b")[1]

    # Simulate another worker winning the queue CAS after admission was
    # checked by this worker. The loser must recheck the *new* lease.
    assert sync("session-b", f"ACK={fresh}|FILLED|1.10|8\n")[0] == 200
    clock[0] += bridge.SESSION_LEASE_SECONDS
    command = enqueue("race-decision")
    real_cas = bridge._store.replace_if_unchanged
    key = bridge._cmdq_key(uid)

    def winner_first(k, expected, updated):
        assert k == key
        winner = json.loads(updated)
        winner["lease"]["session"] = "session-winner"
        assert real_cas(k, expected, json.dumps(winner)) == "written"
        return "conflict"

    with patch.object(bridge._store, "replace_if_unchanged", side_effect=winner_first):
        assert sync("session-loser")[1].startswith("ERR=session_conflict")
    assert f"CMD={command}|" in sync("session-winner")[1]

    # A clean deinitialization releases the lease immediately for a new
    # attachment using the same install id.
    clean_uid = "clean-restart"
    clean_secret = bridge.generate_secret(clean_uid)
    def clean_sync(session, extra=""):
        return bridge.handle_sync(
            f"SECRET={clean_secret}\nINSTALL=clean-slot\nSESSION={session}\n"
            "MODE=DEMO\nLOGIN=43\nSERVER=Demo-A\nSYMBOL=EURUSD\n" + extra)
    assert clean_sync("old")[0] == 200
    assert clean_sync("new")[0] == 409
    assert clean_sync("old", "RELEASE=1\n") == (200, "OK\n")
    assert clean_sync("new")[0] == 200

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
init = ea.split("int OnInit()", 1)[1].split("void OnDeinit", 1)[0]
assert 'g_sessionId = NewSessionId();' in init and 'if(g_sessionId == "")' in init
assert 'body += "SESSION=" + g_sessionId' in ea
assert '#property version   "2.29"' in ea
assert 'RELEASE=1' in ea and 'ReleaseSession();' in ea

print("MT5 atomic session admission, takeover and in-flight fencing passed")

# A different attachment can only recover an exact result from the prior
# terminal's local receipt, after lease expiry. No inference from absence.
from apex.platform import mt5_link
with patch.object(bridge.time, "time", side_effect=lambda: clock[0]):
    info = "EA_VERSION=2.29\n"
    recovery = info + f"RECOVERY_SESSION=session-winner\nRECOVERY_ACK={command}|FILLED|1.2|77\n"
    assert sync("restart", recovery)[0] == 409
    assert not bridge._outcome_for(uid, command)
    bridge._by_user.clear()
    clock[0] += 100
    assert mt5_link.public_status(uid)["needsReconciliation"]
    for bad in (recovery.replace("winner", "other"), recovery.replace("FILLED", "NOT_SEEN"),
                recovery.replace("FILLED", "UNKNOWN"), recovery.replace("1.2|", "nan|")):
        assert f"RECOVER={command}\n" in sync("restart", bad)[1]
        # An EA that is one version behind recovers the same way.
        assert f"RECOVER={command}\n" in sync("restart", bad.replace("2.29", "2.28"))[1]
        assert not bridge._outcome_for(uid, command)
    assert sync("restart", recovery, mode="REAL")[0] == 409
    assert sync("restart", recovery) == (200, "OK\nHALTED=0\n")
    assert bridge._intent_result(uid, command)["ticket"] == "77"
    status = mt5_link.public_status(uid)
    assert not status["needsReconciliation"] and status["eaVersion"] == status["expectedEaVersion"]
    assert status["lastSyncAt"] == clock[0]
    clock[0] += 91
    assert not mt5_link.public_status(uid)["connected"]

for marker in ("GetTickCount64() < nextAttempt", "MathMin(60, MathMax(2, retryDelay * 2))",
               "TERMINAL_CONNECTED", 'StringFind(resp, "OK\\n")', "status == 429",
               "FileFlush(h)", "ReadReceipt(StringSubstr", 'endMarker != "END"',
               "bytes > 1000001", "lots > maxLot", "SERIES_SYNCHRONIZED"):
    assert marker in ea, marker
assert ea.index("FileFlush(h)", ea.index("void AckCommand(")) < ea.index("MarkHandled(id);")
assert ea.index('StringFind(resp, "OK\\n")') < ea.index('g_acks = "";', ea.index("void OnTimer()"))
