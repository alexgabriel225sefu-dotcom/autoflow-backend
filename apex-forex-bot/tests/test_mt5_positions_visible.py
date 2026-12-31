"""Every open position on the MT5 account counts, whoever opened it.

* The EA says how many positions are open. If one of them could not be read, or
  two are on the same instrument, nothing new opens.
* Positions on other instruments count toward the position limit and the shared
  dollar exposure, with and without a running loop.
* After a partial close the rest of the position is still there, and can be
  closed again.

Run: python3 tests/test_mt5_positions_visible.py
"""
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-positions-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, gates, user_store                             # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import automation, broker_read, mt5_link            # noqa: E402

config.PAPER_TRADING = False
gates.live_entitlement = lambda uid, u=None: ("allowed", "stubbed for test")
_fails = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


def raises(fn):
    try:
        fn()
    except RuntimeError as exc:
        return str(exc)
    return ""


def held(symbol, ticket, lots="0.10", side="BUY", profit="5"):
    return f"HOLD={symbol}|{ticket}|{side}|{lots}|1.1|1.05|1.3|{profit}|100000\n"


class Terminal:
    def __init__(self, uid, mode="HEDGING"):
        self.uid, self.mode, self.secret = uid, mode, mb.generate_secret(uid)
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5", "maxpos": 3,
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        automation._write(uid, {"state": automation.RUNNING})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
        self.sync()

    def sync(self, *holds, count=None, extra=""):
        now = int(time.time())
        account = "" if self.mode is None else f"MARGIN_MODE={self.mode}\n"
        if count != "":
            account += f"POSITIONS={len(holds) if count is None else count}\n"
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.29\nBROKER_TIME={now}\nUTC_OFFSET=0\nCURRENCY=USD\n{account}"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            "TIMEFRAME=5\nBALANCE=10000\nEQUITY=10000\nLEVERAGE=100\nMARKET_WATCH=1\n"
            + "".join(f"WATCH={name}|1.1499|1.1500|100000|0.01|0.01|50|5|4\n"
                      for name in ("EURUSD", "GBPUSD", "AUDUSD", "USDCHF"))
            + "".join(holds)
            + "".join(f"BAR=EURUSD|{now // 300 * 300 - i * 300}|1.1498|1.1502|1.1496|1.15|10\n"
                      for i in reversed(range(80))) + extra)
        assert code == 200, reply
        return reply

    def open(self, symbol="EURUSD", key="signal"):
        return self.broker.place_order("BUY", 10_000, symbol, sl=1.1, tp=1.2, intent_id=key)

    def why(self):
        return self.broker.open_block_reason() or ""

    def buy(self, symbol, key):
        cfg = UL._make_broker(user_store.load(self.uid), self.uid)[1]
        with patch.object(UL, "_make_broker", lambda *a, **k: (self.broker, cfg)):
            return UL.force_trade(self.uid, "BUY", symbol=symbol, lots=0.01, intent_id=key)


print("\n[1] what the account must report")
ea = Terminal("flat")
check("a flat hedging account can open", ea.why() == "" and ea.open()["status"] == "QUEUED")
for name, mode, count in (("no position mode", None, None), ("an unknown mode", "WHATEVER", None),
                          ("no position count", "HEDGING", ""), ("a broken count", "HEDGING", "-1"),
                          ("a count that is not a number", "HEDGING", "many")):
    ea = Terminal(f"report-{name}".replace(" ", "-"), "HEDGING")
    ea.mode = mode
    ea.sync(count=count)
    check(f"{name}: update the EA", "Update ApexBridge to v2.29" in ea.why() and "v2.29" in raises(ea.open), ea.why())
    check(f"{name}: the refusal is not ambiguous", not UL.broker_result_ambiguous(raises(ea.open)))
ea = Terminal("unread")
ea.sync(held("GBPUSD", 1), "HOLD=XAUUSD|2|BUY|nan|1|0|0|0|100\n")
check("a position that could not be read stops new trades", "could not be read" in ea.why(), ea.why())
check("the app is told", "could not be read" in mt5_link.public_status(ea.uid)["openBlockReason"])
check("the readable one can still be closed",
      ea.broker.close_position_by_id("1", request_id="r")["status"] == "QUEUED")
ea.sync(held("GBPUSD", 1), held("USDCHF", 2))
check("it clears once all are read", ea.why() == "", ea.why())

print("\n[2] two positions on one instrument")
ea = Terminal("double")
ea.sync(held("EURUSD", 11), held("EURUSD", 12, side="SELL"))
check("nothing new opens, on any instrument", "more than one open position on EURUSD" in raises(
    lambda: ea.open("GBPUSD")), ea.why())
rows = broker_read.positions(ea.uid)["positions"]
check("both are shown", sorted(str(r["positionId"]) for r in rows) == ["11", "12"], rows)
check("each can be closed by its own ticket",
      ea.broker.close_position_by_id("12", request_id="r")["status"] == "QUEUED"
      and "|CLOSE|12|" in ea.sync(held("EURUSD", 11), held("EURUSD", 12, side="SELL")))
check("and its stop moved", ea.broker.amend_sltp(11, 1.06, 1.3, "EURUSD")
      and "|MODIFY|11|" in ea.sync(held("EURUSD", 11), held("EURUSD", 12, side="SELL")))
ea.sync(held("EURUSD", 11))
check("with one left, other instruments can trade", ea.open("GBPUSD", "other")["status"] == "QUEUED")
for mode in ("HEDGING", "NETTING"):
    ea = Terminal(f"same-{mode}", mode)
    ea.sync(held("EURUSD", 11))
    check(f"{mode}: no second position on the same instrument",
          "already has an open position" in raises(ea.open), raises(ea.open))
ea = Terminal("race")
order = ea.open()["orderId"]
check("a queued order is held back when a position appears first", f"CMD={order}|" not in ea.sync(held("EURUSD", 9)))
ea = Terminal("lost-answer")
order = ea.open()["orderId"]
ea.sync()
check("a delivered one is sent again, so the EA repeats its answer", f"CMD={order}|" in ea.sync(held("EURUSD", 9)))

print("\n[3] positions on other instruments count")
ea = Terminal("limits")
ea.sync(held("GBPUSD", 1), held("USDCHF", 2, side="SELL"))
check("a manual order without a running loop sees both dollar shorts",
      "CORRELATED" in str(ea.buy("EURUSD", "m1").get("error")), ea.buy("EURUSD", "m1"))
ea.sync(held("GBPUSD", 1), held("AUDUSD", 2, side="SELL"), held("USDCHF", 3))
check("and the position limit", "POSITION_LIMIT" in str(ea.buy("EURUSD", "m2").get("error")), ea.buy("EURUSD", "m2"))
ea.sync()
check("a flat account may trade", ea.buy("EURUSD", "m3").get("ok"), ea.buy("EURUSD", "m3"))
with patch.object(ea.broker, "get_all_positions", side_effect=RuntimeError("no answer")):
    check("positions that cannot be read refuse the order", not ea.buy("EURUSD", "m4").get("ok"))

print("\n[4] a partial close")
ea = Terminal("partial")
ea.sync(held("EURUSD", 11, "0.10"))
first = ea.broker.close_position("EURUSD", automated=True)
ea.sync(held("EURUSD", 11, "0.10"))
ea.sync(held("EURUSD", 11, "0.04", profit="2"), extra=f"ACK={first['orderId']}|PARTIAL|1.15\n")
row = ea.broker.get_open_position("EURUSD")
check("the rest is still open, with its real size", row and row["units"] == 4_000 and row["positionId"] == "11", row)
check("its result is the broker's own", ea.broker.get_positions_pnl() == {"11": 2.0})
check("no second position is opened meanwhile", "already has an open position" in raises(ea.open))
time.sleep(1.1)
ea.sync(held("EURUSD", 11, "0.04"))
second = ea.broker.close_position("EURUSD", automated=True)
check("the rest can be closed with a new command", second["orderId"] != first["orderId"]
      and f"CMD={second['orderId']}|CLOSE|11|" in ea.sync(held("EURUSD", 11, "0.04")), (first, second))
ea.sync(extra=f"ACK={second['orderId']}|CLOSED|1.15\n")
check("then the account is flat", ea.broker.get_all_positions() == [] and ea.why() == "")

print("\n[5] the EA")
source = open(os.path.join(ROOT, "mt5", "ApexBridge.mq5"), encoding="utf-8").read()
check("it reports the mode and the count of all positions", 'body += "MARGIN_MODE=" + MarginModeString()' in source
      and 'body += "POSITIONS=" + (string)PositionsTotal()' in source)

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
