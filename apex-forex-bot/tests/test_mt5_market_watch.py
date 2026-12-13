"""One authenticated EA snapshot serves different contracts and tickets."""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apex import config, user_store
from apex.brokers import mt5_bridge as bridge
from apex.platform import broker_read

fx = "WATCH=EURUSD.a|1.1|1.2|100000|0.01|0.01|50|5|4\n"
gold = "WATCH=XAUUSD.a|2300|2301|100|0.1|0.1|50|2|4\n"
holds = ("HOLD=EURUSD.a|11|BUY|0.1|1.1|0|0|1\n"
         "HOLD=XAUUSD.a|22|SELL|0.2|2302|0|0|-2\n")


def poll(payload):
    return bridge.handle_sync(
        f"SECRET={secret}\nSESSION=session\nINSTALL=instance\nMODE=DEMO\n"
        "LOGIN=42\nSERVER=Demo-A\nTIMEFRAME=5\nMARKET_WATCH=1\n"
        "BALANCE=10000\nEQUITY=9999\n" + payload)


with tempfile.TemporaryDirectory() as directory, patch.object(user_store, "_DIR", directory), \
        patch.object(config, "PAPER_TRADING", False):
    uid = "market-watch"
    secret = bridge.generate_secret(uid)
    assert poll(fx + gold + holds)[0] == 200
    user_store.update(uid, {"broker_kind": "mt5", "mt5_active_login": "42",
                            "mt5_active_server": "Demo-A"})
    broker = bridge.MT5Broker(SimpleNamespace(USER_ID=uid))
    assert {s["id"] for s in broker_read.symbols(uid)["symbols"]} == {"EURUSD", "XAUUSD"}
    assert broker.get_bid_ask("XAU_USD") == (2300, 2301)
    assert broker.get_bid_ask("XAUUSD.a") == (2300, 2301)
    assert broker.min_units("EURUSD") == 1000
    assert broker.mt5_order_units(29, "XAUUSD") == 20
    assert broker.get_positions_pnl() == {"11": 1, "22": -2}
    assert broker.get_open_position("XAUUSD")["units"] == 20
    try:
        broker.get_candles("XAUUSD", "5m")
    except RuntimeError as exc:
        assert "no candle" in str(exc)
    assert "BARS=XAUUSD.a" in poll(gold + fx + holds)[1]
    poll(fx + gold + holds + "BAR=XAUUSD.a|1|2300|2302|2299|2301|10\n")
    assert broker.get_candles("XAUUSD", "5m")[0]["close"] == 2301
    assert not broker.amend_sltp(11, 2400, 2200, "XAUUSD")
    assert broker.amend_sltp(22, 2400, 2200, "XAUUSD")
    broker.close_position("EURUSD", expected_ticket="11")
    broker.place_order("BUY", 29, "XAUUSD", sl=2200, tp=2400)
    response = poll(fx + holds)[1]
    assert "|CLOSE|11|" in response and "|OPEN|" not in response and "|MODIFY|" not in response
    assert broker.list_symbols() == ["EUR_USD"]
    assert broker.min_units("XAUUSD") is None
    assert "|OPEN|" not in poll(fx + gold.replace("|100|", "|200|") + holds)[1]
    response = poll(fx + gold + holds)[1]
    assert "|OPEN|BUY|0.20|" in response and "|XAUUSD.a|" in response
    assert "|MODIFY|22|" in response
    assert poll(fx + fx.replace(".a", ".b"))[0] == 200
    assert not broker_read.symbols(uid)["symbols"][0]["tradeable"]
    try:
        broker.get_bid_ask("EURUSD")
    except RuntimeError as exc:
        assert "ambiguous" in str(exc)
    else:
        raise AssertionError("ambiguous broker suffixes")
    assert poll(fx + gold.replace("|2|4", "|2|3") + holds)[0] == 200
    assert broker.list_symbols() == ["EUR_USD"]
    assert broker.get_open_position("XAUUSD")["positionId"] == "22"
    assert poll(fx + fx)[0] == 400
    assert poll("")[0] == 200 and broker.list_symbols() == []

ea = (Path(__file__).resolve().parents[1] / "mt5" / "ApexBridge.mq5").read_text()
for fragment in ("SymbolsTotal(true)", "SYMBOL_VISIBLE", "SYMBOL_TRADE_MODE_DISABLED",
                 'body += "WATCH="', "PositionGetSymbol(j)", "CopyRates(name,",
                 "NormalizeLots(p[6],", "trade.Buy(lots, p[6]", "trade.Sell(lots, p[6]",
                 "trade.PositionModify(ticket,", "trade.PositionClose(ticket)"):
    assert fragment in ea, fragment
