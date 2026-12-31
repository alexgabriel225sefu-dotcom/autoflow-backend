"""MT5 decision identity and delivery history across uncertain writes."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-decision-recovery-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)

config.PAPER_TRADING = False


def setup(uid):
    secret = bridge.generate_secret(uid)
    assert sync(secret)[0] == 200
    user_store.update(uid, {"active": True, "broker_kind": "mt5",
                            "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
    return secret, bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))


def sync(secret, extra=""):
    return bridge.handle_sync(
        f"SECRET={secret}\nSESSION=test-session\nINSTALL=first\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
        "SYMBOL=EURUSD\nPOSITION=7|BUY|1.00|1.08|0|0\n" + extra)


def enqueue(broker, decision):
    return broker.place_order("BUY", 100_000, "EURUSD", sl=1.07, tp=1.14,
                              intent_id=decision)["orderId"]


uid = "restart"
secret, broker = setup(uid)
old = enqueue(broker, "decision-before-stop")
user_store.update(uid, {"active": False})
real_cas = bridge._store.replace_if_unchanged
with patch.object(bridge._store, "replace_if_unchanged", return_value="unavailable"):
    assert sync(secret)[0] == 503
assert bridge._outcome_for(uid, old) == "STOP_REQUESTED"
assert bridge._load_durable_queue(uid)[0][0]["id"] == old
bridge._by_user.clear()
user_store.update(uid, {"active": True})
status, response = sync(secret)
assert status == 200 and f"CMD={old}|" not in response
assert bridge._load_durable_queue(uid)[0] == []
assert enqueue(broker, "new-decision-after-restart") != old

uid = "late-retry"
secret, broker = setup(uid)
old = enqueue(broker, "original-decision")
original = bridge._load_durable_queue(uid)[0][0]
# Every changed order term is refused, while the initial queue row survives.
for side, units, sl, tp in (("SELL", 100_000, 1.07, 1.14),
                            ("BUY", 100_001, 1.07, 1.14),
                            ("BUY", 100_000, 1.06, 1.14),
                            ("BUY", 100_000, 1.07, 1.15)):
    try:
        broker.place_order(side, units, "EURUSD", sl=sl, tp=tp,
                           intent_id="original-decision")
    except RuntimeError as exc:
        assert "MT5 intent mismatch" in str(exc)
    else:
        raise AssertionError("a changed order term passed the intent check")
assert bridge._load_durable_queue(uid)[0] == [original]
assert f"CMD={old}|" in sync(secret)[1]
# Record the fill, then lose the CAS confirmation after the actual write.
calls = 0


def lose_first_response(key, expected, updated):
    global calls
    result = real_cas(key, expected, updated)
    if result == "written":
        calls += 1
        if calls == 1:
            return "unavailable"
    return result


with patch.object(bridge._store, "replace_if_unchanged", side_effect=lose_first_response):
    assert sync(secret, f"ACK={old}|FILLED|1.10|98765\n")[0] == 200
bridge._by_user.clear()
# A fresh process has no quotation snapshot and no in-memory ledger.
retry = bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
with patch.object(bridge, "_new_command_id", side_effect=AssertionError("retry minted an ID")):
    replay = retry.place_order("BUY", 100_000, "EURUSD", intent_id="original-decision")
assert replay == {"status": "FILLED", "fillPrice": 1.10, "ticket": "98765",
                  "orderId": old, "replayed": True}
assert bridge._load_durable_queue(uid)[0] == []
from apex import user_loop

with patch.object(user_loop, "_make_broker", side_effect=AssertionError("built a broker")):
    for invalid in (None, "", 42, "a b", "bad\nintent", "x" * 129):
        assert user_loop.force_trade(uid, "BUY", intent_id=invalid)["error"] == "INVALID_MT5_INTENT_ID"
        assert user_loop.force_close(uid, intent_id=invalid)["error"] == "INVALID_MT5_INTENT_ID"
    result = user_loop.force_trade(uid, "BUY", "EURUSD", intent_id="original-decision")
    assert result["ok"] and result["status"] == "FILLED" and result["orderId"] == old
assert bridge._load_durable_queue(uid)[0] == []

pos = {"positionId": "7", "symbol": "EURUSD", "side": "BUY"}
snapshots = []
reader = SimpleNamespace(get_open_position=lambda symbol: pos)
user_loop._mt5_replay_position(reader, "EURUSD", result, snapshots.append)
assert snapshots == [pos]
reader.get_open_position = lambda symbol: None
user_loop._mt5_replay_position(reader, "EURUSD", {"status": "CLOSED"}, snapshots.append)
assert snapshots == [pos]  # The regular EA-position reconciliation owns the flat transition.

# A retry still resolves against the original bridge after a broker switch.

user_store.update(uid, {"broker_kind": "ctrader"})
with patch.object(user_loop, "_make_broker", side_effect=AssertionError("retry opened another broker")):
    replay = user_loop.force_trade(uid, "BUY", "EURUSD", intent_id="original-decision")
assert replay["ok"] and replay["orderId"] == old
user_store.update(uid, {"broker_kind": "mt5"})

assert sync(secret)[0] == 200
assert enqueue(retry, "new-decision-same-parameters") != old

for refusal in ("WRONG_SYMBOL", "WRONG_POSITION"):
    uid = refusal
    secret, broker = setup(uid)
    old = enqueue(broker, "redelivery")
    assert f"CMD={old}|" in sync(secret)[1]
    # The normalizing symbol filter rejects this chart; inject the refusal
    # simulating an earlier delivery whose chart changed before processing.
    wrong_chart = (
        f"SECRET={secret}\nSESSION=test-session\nINSTALL=first\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
        f"SYMBOL=GBPUSD\nACK={old}|{refusal}|0\n")
    status, response = bridge.handle_sync(wrong_chart)
    assert status == 200 and f"CMD={old}|" not in response
    queue, _ = bridge._load_durable_queue(uid)
    assert queue[0]["ever_delivered"] and not queue[0]["delivered"]
    deadline = bridge._cmd_expires_at(queue[0]["line"])
    with patch.object(bridge.time, "time", return_value=deadline + 1):
        status, response = sync(secret)
    assert status == 200 and f"CHECK={old}\n" in response
    assert bridge._outcome_for(uid, old) is None
    assert sync(secret, f"ACK={old}|FILLED|1.10\n")[0] == 200
    assert broker.decision_result("redelivery")["status"] == "FILLED"

with (patch.object(user_store, "_USE_REDIS", True),
      patch.object(bridge, "_live_mapping", return_value=(None, False)) as read,
      patch.object(bridge, "_new_command_id", return_value=bridge._NEW_ID_BASE),
      patch.object(user_store, "set_blob_nx", return_value=None)):
    try:
        bridge._stable_command_id("outage", "intent", durable_decision=True)
    except user_store.StoreUnavailable as exc:
        assert "unreachable" in str(exc) and read.call_count == 1
    else:
        raise AssertionError("assignment did not fail closed")
with (patch.object(user_store, "_USE_REDIS", True),
      patch.object(bridge, "_live_mapping", return_value=("42", False)) as read,
      patch.object(bridge, "_new_command_id", return_value=bridge._NEW_ID_BASE),
      patch.object(bridge._store, "replace_if_unchanged", return_value="unavailable")):
    try:
        bridge._stable_command_id("outage", "stale")
    except user_store.StoreUnavailable as exc:
        assert "unreachable" in str(exc) and read.call_count == 1
    else:
        raise AssertionError("stale replacement did not fail closed")

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
assert '#property version   "2.26"' in ea
assert "FILE_READ | FILE_BIN | FILE_COMMON" in ea
assert "FILE_WRITE | FILE_BIN | FILE_COMMON" in ea
assert "if(GlobalVariableSet(GV_INSTALL_ID, id) == 0)" in ea
assert "if(ReadInstallIdFile(file) != id && !WriteInstallIdFile(file, id))" in ea

print("MT5 decision restart, replay, and monotonic delivery checks passed")
