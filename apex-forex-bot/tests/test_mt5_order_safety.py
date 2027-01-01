"""MT5 open safety from sizing through the last EA poll."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apex import config, user_loop, user_store
from apex.brokers import mt5_bridge as bridge
from mt5_clock import confirmed
confirmed(bridge)
from apex.platform import automation, emergency


def sync(equity=9700, spec="100000|0.005|0.005|50|5"):
    spec_line = "" if spec is None else f"SPEC={spec}\n"
    code, response = bridge.handle_sync(
        f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
        f"LOGIN=42\nSERVER=Demo-A\nSYMBOL=EURUSD\n{spec_line}"
        f"BALANCE=10000\nEQUITY={equity}\nPOSITION=NONE\n")
    assert code == 200, response
    return response


def submit(bar, units=1999):
    key = user_loop._mt5_signal_id("M5", "EURUSD", "BUY", bar)
    return broker.place_order("BUY", units, "EURUSD", sl=1.09, tp=1.12,
                              client_order_id=key, intent_id=key)["orderId"]


with tempfile.TemporaryDirectory() as directory, patch.object(user_store, "_DIR", directory), \
        patch.object(config, "PAPER_TRADING", False):
    uid = "mt5-order-safety"
    secret = bridge.generate_secret(uid)
    sync()
    user_store.update(uid, {"active": True, "broker_kind": "mt5",
                            "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
    automation._write(uid, {"state": automation.RUNNING})
    broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))

    sync(spec=None)  # Legacy EA must not inherit the previous 0.005 step.
    assert broker.mt5_order_units(1999) == 1000
    assert broker.mt5_order_units(1000) == 1000
    try:
        broker.mt5_order_units(999)
    except RuntimeError as exc:
        assert "minimum" in str(exc)
    else:
        raise AssertionError("inflated legacy order")

    sync(spec="100000|0.01|0|50|5")
    try:
        broker.mt5_order_units(1999)
    except RuntimeError as exc:
        assert "invalid broker volume limits" in str(exc)
    else:
        raise AssertionError("accepted invalid SPEC")

    sync()
    assert broker.mt5_order_units(1999) == 1500
    assert broker.mt5_order_units(1500) == 1500
    try:
        submit(1, 499)
    except RuntimeError as exc:
        assert "minimum" in str(exc)
    else:
        raise AssertionError("inflated sub-minimum volume")

    def fits():
        return user_loop._mt5_open_ok(broker, uid, {}, 10000, 4, 10000, "EURUSD", 1.1, 10)

    with patch.object(user_loop.strategies, "get_session", return_value={"dailyPnL": -95}):
        assert not fits()  # $10 risk, only $5 left
        # A manual size must obey the same ceiling without a loop dashboard.
        cfg = SimpleNamespace(TIMEFRAME="M5", STOP_LOSS_PIPS=10, TAKE_PROFIT_PIPS=20,
                              PAPER_BALANCE=100000, MAX_DAILY_LOSS_PCT=4)
        with patch.object(user_loop, "_make_broker", return_value=(broker, cfg)), \
                patch.object(broker, "get_candles", return_value=[{"close": 1.1}]), \
                patch.object(broker, "place_order") as send:
            result = user_loop.force_trade(uid, "BUY", "EURUSD", lots=0.1, intent_id="manual")
            assert "remaining daily loss" in result["error"], result
            send.assert_not_called()
        sync(9705)
        assert fits()  # exactly $10 left
        sync(9600)
        assert not fits()
    with patch.object(user_loop.strategies, "get_session", return_value={"dailyPnL": -395}):
        sync(10200)
        assert not fits()  # open gains cannot fund risk

    first = submit(2)
    assert submit(2) == first
    try:
        submit(2, 2000)
    except RuntimeError as exc:
        assert "intent mismatch" in str(exc)
    else:
        raise AssertionError("same bar accepted changed terms")
    assert len(bridge._load_durable_queue(uid)[0]) == 1
    assert f"CMD={first}|OPEN|BUY|0.015|" in sync(10000)
    bridge.record_outcome(uid, first, "FILLED")
    assert submit(2) == first
    assert "CMD=" not in sync(10000)

    second = submit(3)
    assert second != first
    automation._write(uid, {"state": "stopping"})
    assert "CMD=" not in sync()
    assert bridge._outcome_for(uid, second) == "STOP_REQUESTED"
    automation._write(uid, {"state": automation.RUNNING})
    submit(4)
    with patch.object(emergency, "check", side_effect=[None, emergency.Halted("HALTED_ALL", "stop")]):
        assert "CMD=" not in sync()
    user_store.update(uid, {"active": False})
    try:
        submit(5)
    except RuntimeError as exc:
        assert "stopped" in str(exc)
    else:
        raise AssertionError("open accepted after stop")
