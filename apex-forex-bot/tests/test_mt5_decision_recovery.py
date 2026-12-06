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

config.PAPER_TRADING = False


def setup(uid):
    secret = bridge.generate_secret(uid)
    assert sync(secret)[0] == 200
    user_store.update(uid, {"active": True, "broker_kind": "mt5",
                            "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
    return secret, bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))


def sync(secret, extra=""):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=first\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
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
assert bridge._outcome_for(old) == "STOP_REQUESTED"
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
# The same decision cannot replace the persisted order terms after resizes.
again = broker.place_order("BUY", 120_000, "EURUSD", sl=1.05, tp=1.16,
                           intent_id="original-decision")
assert again["orderId"] == old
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
# A retry still resolves against the original bridge after a broker switch.
from apex import user_loop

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
        f"SECRET={secret}\nINSTALL=first\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
        f"SYMBOL=GBPUSD\nACK={old}|{refusal}|0\n")
    status, response = bridge.handle_sync(wrong_chart)
    assert status == 200 and f"CMD={old}|" not in response
    queue, _ = bridge._load_durable_queue(uid)
    assert queue[0]["ever_delivered"] and not queue[0]["delivered"]
    deadline = bridge._cmd_expires_at(queue[0]["line"])
    with patch.object(bridge.time, "time", return_value=deadline + 1):
        status, response = sync(secret)
    assert status == 200 and f"CHECK={old}\n" in response
    assert bridge._outcome_for(old) is None
    assert sync(secret, f"ACK={old}|FILLED|1.10\n")[0] == 200
    assert broker.decision_result("redelivery")["status"] == "FILLED"

print("MT5 decision restart, replay, and monotonic delivery checks passed")
