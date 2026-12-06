"""Automatic closes remain open while queued and renew only after reconciliation."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-close-lifecycle-")

from apex import config, user_loop, user_store
from apex.brokers import mt5_bridge as bridge

config.PAPER_TRADING = False
uid = "auto-close"
secret = bridge.generate_secret(uid)
user = {"broker_kind": "mt5", "active": True, "mt5_active_login": "42",
        "mt5_active_server": "Demo-A"}
user_store.update(uid, user, strict=True)


def sync(position="7|BUY|1.00|1.08|0|0", ack=""):
    return bridge.handle_sync(
        f"SECRET={secret}\nINSTALL=close-install\nSESSION=close-ea\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n"
        f"POSITION={position}\n{ack}")


assert sync()[0] == 200
broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
position = broker.get_open_position("EURUSD")
position["symbol"] = "EURUSD"


def attempt(origin):
    with (patch.object(user_loop.gates, "authorize_close", return_value=(True, origin)),
          patch.object(user_loop.gates, "audit")):
        return user_loop._authorized_close(uid, user, broker, "EURUSD", position, origin)


ids = []
for state in ("REJECTED", "EXPIRED", "PARTIAL", "CLOSED"):
    first, complete = attempt("strategy_exit")
    assert complete is None and first["status"] == "QUEUED"
    command = first["orderId"]
    assert command not in ids
    ids.append(command)
    for origin in ("protective_stop", "weekend_flatten", "news_exit"):
        assert attempt(origin) == (first, None)
    try:
        broker.close_position("EURUSD", intent_id="manual-conflict", expected_ticket="7")
    except RuntimeError as err:
        assert "MT5_CLOSE_PENDING" in str(err)
    else:
        raise AssertionError("an additional concurrent close was accepted")
    assert len(bridge._load_durable_queue(uid)[0]) == 1
    assert f"CMD={command}|CLOSE|7|" in sync()[1]
    stale_snapshot = bridge._state_for(uid)
    if state == "CLOSED":
        # The EA can report flat before its buffered ACK has reached the API.
        assert sync("NONE")[0] == 200
        try:
            user_loop._read_tracked_position(broker, "EURUSD", position)
        except RuntimeError as err:
            assert "confirm" in str(err)
        else:
            raise AssertionError("a pending close was treated as confirmed flat")
    reported = "NONE" if state == "CLOSED" else "7|BUY|0.40|1.08|0|0"
    assert sync(reported, f"ACK={command}|{state}|1.10|8\n")[0] == 200
    assert bridge._load_durable_queue(uid)[0] == []
    if state != "CLOSED":
        # A different worker with an older snapshot cannot send a retry
        # using the position observation that preceded the result.
        with patch.object(bridge, "_state_for", return_value=stale_snapshot):
            result, completed = attempt("weekend_flatten")
        assert completed is None and result["status"] == state
        assert bridge._load_durable_queue(uid)[0] == []
assert user_loop._read_tracked_position(broker, "EURUSD", position) is None
print("MT5 automatic close paths, remaining-volume retry and snapshot fencing passed")
