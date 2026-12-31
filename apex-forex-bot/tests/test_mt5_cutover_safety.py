"""Regression coverage for the v2.14 server-side cutover."""
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-cutover-")
os.environ["PAPER_TRADING"] = "false"
os.environ.setdefault("CTRADER_OAUTH_SIGNING_SECRET", "test-oauth-signing-secret-for-mt5")

from apex import user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)
from apex.platform import automation, mt5_link, mt5_transition
import platform_server

uid = "cutover-account"
secret = mt5_link.connect(uid)["secret"]


def sync(token=secret, install="first", mode="DEMO", login="42", extra=""):
    return bridge.handle_sync(
        f"SECRET={token}\nSESSION=test-session\nINSTALL={install}\nMODE={mode}\nLOGIN={login}\nSERVER=demo-server-1\n"
        "SYMBOL=EURUSD\nPOSITION=7|BUY|1.00|1.08|0|0\n" + extra)


assert sync()[0] == 200
assert mt5_link.activate(uid)["activated"]
broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))
opened = broker.place_order("BUY", 100_000, "EURUSD")["orderId"]
assert sync()[1].startswith(f"OK\nHALTED=0\nCMD={opened}|OPEN|")
closed = broker.close_position("EURUSD")["orderId"]
automation._write(uid, {"state": automation.RUNNING})
user_store.update(uid, {"active": True})
status, body = sync(mode="REAL")
assert status == 409 and "MT5_ACCOUNT_REFUSED" in body and "CMD=" not in body
assert automation._read(uid)["state"] == automation.STOPPED
assert automation._read(uid)["blockReason"] == "MT5_ACCOUNT_REFUSED"
pending, _ = bridge._load_durable_queue(uid)
# `opened` was already DELIVERED when the account-level refusal landed —
# its real outcome at the EA is unknown (it may have already executed
# with the ack lost), so round 7/8's design keeps it in the queue,
# marked refused, with NO recorded outcome — _require_empty_queue below
# still treats it as pending. `closed` was never delivered at all, so
# round 8's fix records its outcome as MT5_ACCOUNT_REFUSED and drops it
# from the queue entirely — it can never be delivered, so it must not
# sit there blocking a future identical close forever (see
# docs/mt5-command-id-lifecycle.md).
assert {c["id"] for c in pending} == {opened}
assert {c["id"] for c in pending if c["refused"]} == {opened}
assert {c["id"] for c in pending if c.get("delivered")} == {opened}
assert bridge._outcome_for(uid, opened) is None
assert bridge._outcome_for(uid, closed) == "MT5_ACCOUNT_REFUSED"

for change in (mt5_link.connect, mt5_link.disconnect):
    try:
        change(uid)
    except (mt5_link.ConnectRefused, mt5_link.DisconnectRefused) as exc:
        assert exc.code == "MT5_COMMANDS_PENDING"
    else:
        raise AssertionError("an unacknowledged delivery must block rotation")

assert "CMD=" not in sync(login="99")[1]
assert "CMD=" not in sync(extra=f"ACK={opened}|FILLED|1.08\n")[1]
with mt5_transition.hold(uid):
    for change in (mt5_link.connect, mt5_link.disconnect, automation.stop):
        try:
            change(uid)
        except (mt5_link.ConnectRefused, mt5_link.DisconnectRefused,
                automation.AutomationRefused) as exc:
            assert exc.code == "MT5_TRANSITION_BUSY"
        else:
            raise AssertionError("a second lifecycle change acquired the same lock")

new_secret = mt5_link.connect(uid)["secret"]
generation = user_store.load(uid)["mt5_generation"]
assert user_store.load(uid)["broker_kind"] == "ctrader"
with patch.object(bridge, "user_id_for_token", return_value=uid):
    assert sync(install="other")[0] == 403
assert bridge._store.read_raw(bridge._binding_key(uid, generation)) == ""
assert sync(token=new_secret, install="second")[0] == 200
assert sync(token=new_secret, install="first")[0] == 409

# Lose the CAS after reading an unclaimed binding, as happens when another
# instance claims the installation between our GET and CAS.
other_uid = "simultaneous-install"
other_token = bridge.generate_secret(other_uid)
other_generation = user_store.load(other_uid)["mt5_generation"]
binding = bridge._binding_key(other_uid, other_generation)
real_cas = bridge._store.replace_if_unchanged


def win_race(key, expected, value):
    if key == binding:
        assert real_cas(key, expected, "winner") == "written"
    return real_cas(key, expected, value)


with patch.object(bridge._store, "replace_if_unchanged", side_effect=win_race):
    assert sync(token=other_token, install="loser")[0] == 409
assert bridge._store.read_raw(binding) == "winner"

# Reject duplicate credentials before account work, including differently cased
# keys. Both the limiter and bridge receive the identical parsed credential.
path = bridge.SYNC_PATH
handler_type = next(cls for cls in vars(platform_server).values()
                    if isinstance(cls, type) and "_mt5_sync" in cls.__dict__)
responses = []
raw = f"secret={new_secret}\nSECRET=duplicate\n".encode()
handler = SimpleNamespace(
    path=path, command="POST", headers={"Content-Length": str(len(raw))},
    client_address=("127.0.0.1", 1), rfile=io.BytesIO(raw), wfile=io.BytesIO(),
    send_response=responses.append, send_header=lambda *args: None,
    end_headers=lambda: None,
)
with patch.object(bridge, "handle_parsed_sync") as dispatch:
    with patch.object(platform_server.ratelimit, "check_mt5_sync",
                      return_value=(True, "mt5_sync", 0)) as limiter:
        assert handler_type._mt5_sync(handler)
        assert not dispatch.called
        assert limiter.call_args.args == (None,)
assert responses == [400]
assert handler.wfile.getvalue() == b"ERR=duplicate_field"

# An EA from before INSTALL can only drain its legacy queue.
uid = "legacy-account"
legacy = "legacy-secret-for-testing"
user_store.update(uid, {"mt5_bridge_secret": legacy})
bridge._store.write_raw(bridge._token_index_key(legacy), uid)
bridge._store.write_raw(bridge._cmdq_key(uid, ""), '[{"id":91,"line":"91|CLOSE"}]')
status, body = bridge.handle_sync(f"SECRET={legacy}\nACK=91|CLOSED|1.08\n")
assert status == 400 and body.startswith("ERR=upgrade_required") and "v2.16" in body
assert "CMD=" not in body and bridge._load_durable_queue(uid, "")[0] == []

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
assert '#property version   "2.26"' in ea
assert ea.count("if(!IsCommandAccount(login, server))") == 3
assert "ACCOUNT_TRADE_MODE_DEMO &&" in ea
assert "trade.PositionClose(ticket)" in ea
print("MT5 account safety, queue lifecycle and cutover checks passed")
