"""MT5 command reservations and terminal outcomes survive ID collisions safely."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-command-identity-")

from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)

config.PAPER_TRADING = False
uid = "id-owner"


def sync(secret):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=install\nSESSION=instance\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n")


secret = bridge.generate_secret(uid)
assert sync(secret)[0] == 200
broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))
with patch.object(bridge.secrets, "randbelow", side_effect=[10, 10, 11]):
    first = broker.place_order("BUY", 100_000, "EURUSD", intent_id="first")["orderId"]
    second = broker.place_order("BUY", 100_000, "EURUSD", intent_id="second")["orderId"]
assert (first, second) == (bridge._NEW_ID_BASE + 10, bridge._NEW_ID_BASE + 11)
# An existing ID in the queue is returned only for the same decision.
assert broker.place_order("BUY", 100_000, "EURUSD", intent_id="first")["orderId"] == first
with patch.object(bridge, "_new_command_id", return_value=first):
    try:
        broker.place_order("SELL", 100_000, "EURUSD", intent_id="collision")
    except user_store.StoreUnavailable as exc:
        assert "collision" in str(exc)
    else:
        raise AssertionError("an unrelated queue entry was silently accepted")

row = bridge._load_durable_queue(uid)[0][0]
bridge.record_outcome(uid, first, "FILLED")
try:
    broker.place_order("SELL", 100_000, "EURUSD", intent_id="collision")
except user_store.StoreUnavailable as exc:
    assert "collision" in str(exc)
else:
    raise AssertionError("an unrelated outcome was returned on retry")
bridge._register_scope("other-user", "other-generation", row)
assert bridge._outcome_for("other-user", first) is None
try:
    bridge._register_scope(uid, "other-generation", row)
except user_store.StoreUnavailable:
    pass
else:
    raise AssertionError("an ID changed account scope")
assert bridge._outcome_for(uid, first) == "FILLED"
assert bridge._outcome_for("other-user", second) is None
print("MT5 global ID reservation, enqueue collision and isolated outcome checks passed")
