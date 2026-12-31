"""A closed part of a position is a trading result, never a deposit or withdrawal.

Runs the real loop over a broker whose balance, positions and closing deals move
together, the way MT5 and cTrader report them.

Run: python3 tests/test_partial_close_accounting.py
"""
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="partial-close-")
os.environ["PAPER_TRADING"] = "false"

from apex import cash_ledger, config, market, strategies, user_store   # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import ctrader as ct                                 # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import automation                                   # noqa: E402

config.PAPER_TRADING = False
_fails = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


class Stop(BaseException):
    pass


class Account:
    """An MT5 terminal whose user closes, part-closes, deposits and withdraws."""

    def __init__(self, uid):
        self.uid, self.secret = uid, mb.generate_secret(uid)
        self.balance, self.held, self.deals, self.report = 10_000.0, {}, [], True
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5", "maxpos": 3,
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A",
                                "automation": "full", "license_key": "test"})
        automation._write(uid, {"state": automation.RUNNING})
        self.sync()

    def sync(self):
        now = int(time.time())
        newest = now // 300 * 300
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.29\nBROKER_TIME={now}\nUTC_OFFSET=0\nCURRENCY=USD\n"
            f"MARGIN_MODE=HEDGING\nPOSITIONS={len(self.held)}\n"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            f"TIMEFRAME=5\nBALANCE={self.balance}\nEQUITY={self.balance}\nLEVERAGE=100\nMARKET_WATCH=1\n"
            "WATCH=EURUSD|1.1499|1.1500|100000|0.01|0.01|50|5|4\n"
            "WATCH=GBPUSD|1.2999|1.3000|100000|0.01|0.01|50|5|4\n"
            + "".join(HOLD.format(id=i, **p) for i, p in self.held.items())
            + ("".join(self.deals) if self.report else "")
            + "".join(f"BAR={s}|{newest - i * 300}|1.1498|1.1502|1.1496|1.15|10\n"
                      for s in ("EURUSD", "GBPUSD") for i in reversed(range(80))))
        assert code == 200, reply

    def open(self, pid, symbol="EURUSD", lots=1.0, commission=0.0):
        entry = 1.15 if symbol == "EURUSD" else 1.30
        self.held[pid] = {"symbol": symbol, "lots": lots, "entry": entry,
                          "sl": entry - 0.05, "tp": entry + 0.05}
        self.balance -= commission

    def close(self, pid, lots, net, commission=0.0):
        """`net` is before commission; half of `commission` was paid at the open."""
        row, now = self.held[pid], int(time.time())
        self.deals.append(f"DEAL={pid}|{row['symbol']}|BUY|{lots}|{row['entry']}|{row['entry']}|{net}|"
                          f"{now - 600}|{now}|0|{-commission}\n")
        self.balance += net - commission / 2
        row["lots"] = round(row["lots"] - lots, 2)
        if row["lots"] <= 0:
            del self.held[pid]

    def run(self, *steps):
        """The real loop: one tick, then one more after each step."""
        broker, cfg = UL._make_broker(user_store.load(self.uid), self.uid)
        cfg.SYMBOL, cfg.TIMEFRAME = "EURUSD", "5m"
        cfg.HTF_CONFIRM = cfg.NEWS_FILTER = False
        hold = {"action": "HOLD", "confidence": 0, "reasoning": "test"}
        strategy = SimpleNamespace(signal=lambda frame: hold, strategy_version="1", id="test")
        todo, loop = list(steps), {"running": True}
        UL._loops[self.uid] = loop

        def between(*_a):
            if not todo:
                raise Stop
            todo.pop(0)()
            self.sync()

        self.sync()
        with patch.object(UL, "_make_broker", lambda *a, **k: (broker, cfg)), \
                patch.object(UL.ai, "signal_for_mode", lambda *a, **k: hold), \
                patch("apex.strategy_api.get", lambda *a, **k: strategy), \
                patch.object(market, "is_weekend_close_window", lambda *a: False), \
                patch.object(UL.time, "sleep", side_effect=between):
            try:
                UL._loop(self.uid, None)
            except Stop:
                pass
        assert not todo, f"the loop stopped early, {len(todo)} steps left"
        return self

    @property
    def day(self):
        return round(strategies.daily_pnl(self.uid), 2)

    @property
    def session(self):
        return strategies.get_session(self.uid)

    @property
    def base(self):
        return round((UL.get_dash(self.uid) or {})["startBalance"], 2)

    def restart(self):
        strategies._sessions.pop(self.uid, None)
        return self


HOLD = "HOLD={symbol}|{id}|BUY|{lots}|{entry}|{sl}|{tp}|0\n"


def seen(a):
    return a.day, a.session["totalTrades"], a.base, round(a.session["peakBalance"] or 0, 2)


print("\n[1] part of a position is closed")
a = Account("partial")
a.open("7")
a.run(lambda: a.close("7", 0.5, -400.0))
check("the loss is today's, the base and the highest balance stay", seen(a) == (-400.0, 0, 10_000.0, 10_000.0), seen(a))
a.run(lambda: a.close("7", 0.5, -100.0))
check("after a restart the rest is added once", a.day == -500.0 and a.session["totalTrades"] == 1, seen(a))
check("the highest balance still did not move", round(a.session["peakBalance"], 2) == 10_000.0, seen(a))
b = Account("partial-twice")
b.open("7")
b.run(lambda: b.close("7", 0.3, -30.0), lambda: b.close("7", 0.3, -20.0), lambda: b.close("7", 0.4, 90.0))
check("two parts and the rest, in one run", seen(b)[:3] == (40.0, 1, 10_000.0), seen(b))
b = Account("partial-and-rest")
b.open("7")
b.run(lambda: (b.close("7", 0.5, -30.0), b.close("7", 0.5, -20.0)))
check("both parts between two ticks", seen(b)[:3] == (-50.0, 1, 10_000.0), seen(b))

print("\n[2] another position closes")
b = Account("other")
b.open("7")
b.open("8", "GBPUSD")
b.run(lambda: b.close("8", 1.0, -300.0))
check("full close of a position the loop is not on", seen(b) == (-300.0, 1, 10_000.0, 10_000.0), seen(b))
b = Account("other-part")
b.open("7")
b.open("8", "GBPUSD")
b.run(lambda: b.close("8", 0.4, -200.0), lambda: b.close("8", 0.6, -100.0))
check("partial, then the rest", seen(b) == (-300.0, 1, 10_000.0, 10_000.0), seen(b))
row = UL.get_dash(b.uid)["trades"][0]
check("the journal has the whole result and the balance after it",
      (row["netPnl"], row["balance"]) == (-300.0, 9_700.0), row)

print("\n[3] money really moved")


def move(account, amount):
    account.balance += amount


b = Account("withdraw")
b.open("7")
b.run(lambda: move(b, -5_000))
check("a withdrawal moves the base and the highest balance", seen(b) == (0.0, 0, 5_000.0, 5_000.0), seen(b))
b = Account("deposit-and-part")
b.open("7")
b.run(lambda: (b.close("7", 0.5, -400.0), move(b, 2_000)))
check("a deposit beside a partial loss: each is counted as itself",
      b.day == -400.0 and b.base == 12_000.0
      and abs(1 - b.balance / b.session["peakBalance"] - 0.04) < 0.001, seen(b))
b = Account("after-close")
b.open("8", "GBPUSD")
b.run(lambda: b.close("8", 1.0, -300.0), lambda: move(b, 1_000))
check("a deposit after a close is only the deposit", b.day == -300.0 and b.base == 11_000.0, seen(b))
b = Account("while-down")
b.open("7")
b.run()
move(b, -5_000)
b.close("7", 0.5, -100.0)
b.restart().run()
check("both while the loop was down", b.day == -100.0 and b.base == 4_900.0
      and round(b.session["peakBalance"]) == round(10_000 * 4_900 / 9_900), seen(b))
b = Account("flat-while-down")
b.open("7")
b.run(lambda: b.close("7", 1.0, -1_000.0))
move(b, -4_500)
b.restart().run()
check("a withdrawal while down keeps the 10% already lost", b.session["peakBalance"] == 5_000.0, seen(b))

print("\n[4] trading costs are not cash")
b = Account("costs")
b.run(lambda: b.open("7", commission=3.5), lambda: b.close("7", 1.0, 50.0, commission=7.0))
check("commission at the open and at the close", b.base == 10_000.0 and b.day == 43.0, seen(b))

print("\n[5] not explained yet")
b = Account("late")
b.open("7")
b.report = False
b.run(lambda: b.close("7", 0.5, -400.0))
check("a deal the terminal has not reported is not a withdrawal", seen(b) == (0.0, 0, 10_000.0, 10_000.0), seen(b))
b.report = True
b.run()
check("it is counted when it arrives", b.day == -400.0 and round(b.session["peakBalance"]) == 10_000, seen(b))
b = Account("unread")
b.open("7")
with patch.object(mb.MT5Broker, "get_deal_history", lambda *a, **k: {"ok": False, "deals": {}}):
    b.run(lambda: move(b, -5_000))
    check("history that cannot be read moves nothing", b.session["peakBalance"] == 10_000.0, seen(b))
b = Account("unread-later")
b.open("7")
b.run()
real = mb.MT5Broker.get_deal_history
down = patch.object(mb.MT5Broker, "get_deal_history", lambda *a, **k: {"ok": True, "deals": {}, "error": "cut short"})
b.run(lambda: (down.start(), move(b, -5_000)), down.stop)
check("the withdrawal is recognised once history is back", b.base == 5_000.0 and b.session["peakBalance"] == 5_000.0, seen(b))

print("\n[6] the ledger on its own")


class Fake:
    def __init__(self):
        self.balance, self.deals, self.held, self.asked, self.cut = 1_000.0, {}, [], 0, {}

    def get_balance(self):
        return self.balance

    def get_all_positions(self):
        return self.held

    def get_deal_history(self, start, end):
        self.asked += 1
        return {"ok": True, "deals": {k: v for k, v in self.deals.items() if start <= v["closedAt"] <= end}, **self.cut}


clock = [1_800_000_000.0]
with patch.object(cash_ledger.time, "time", side_effect=lambda: clock[0]):
    f, book = Fake(), cash_ledger.CashLedger("alone", "A")
    book.reconcile(f, 1_000.0)
    asked = f.asked
    book.reconcile(f, 1_000.0)
    check("an unchanged balance asks the broker nothing", f.asked == asked)
    f.balance = 990.0
    check("a balance that moves while read is asked again", book.reconcile(f, 995.0) is None)
    check("another account starts on its own", not cash_ledger.CashLedger("alone", "B").known)
    f.cut = {"error": "cut short"}
    check("a history that was cut short explains nothing", book.reconcile(f, 990.0) is None)
    f.cut = {"truncated": True}
    check("nor one longer than could be read", book.reconcile(f, 990.0) is None)
    f.cut = {}
    f.balance = 1_000.0
    clock[0] += 4 * 86400
    f.deals["1"] = {"netPnl": -40.0, "units": 1.0, "commissionUsd": 0, "closedAt": clock[0] - 7200}
    f.balance = 960.0
    got = book.reconcile(f, 960.0)
    check("the window is renewed without losing a result", got["traded"] == -40.0 and got["cash"] == 0.0, got)
    f.balance = 1_460.0
    got = book.reconcile(f, 1_460.0)
    check("nor counting it twice", got["cash"] == 500.0 and got["traded"] == 0.0, got)
    f.held = [{"positionId": 9, "units": 100.0}]
    f.balance = 1_459.0
    book.reconcile(f, 1_459.0)
    f.held, f.balance = [], 1_000.0
    check("a missing deal waits", book.reconcile(f, 1_000.0) is None)
    clock[0] += 16 * 60
    got = book.reconcile(f, 1_000.0)
    check("and after a while counts as a result, not a withdrawal", got and got["cash"] == 0.0, got)

print("\n[7] cTrader's own lookup adds up the parts")


def deal(net, volume):
    detail = SimpleNamespace(moneyDigits=2, grossProfit=net * 100, swap=0, commission=0, entryPrice=1.1,
                             closedVolume=volume, balance=0, HasField=lambda name: False)
    return SimpleNamespace(positionId=5, closePositionDetail=detail, executionPrice=1.2,
                           executionTimestamp=1_800_000_000_000, HasField=lambda name: True)


broker = object.__new__(ct.CtraderBroker)
broker._c = SimpleNamespace(PAPER_TRADING=False)
broker._ctid = lambda: 1
broker._rpc = lambda *a: SimpleNamespace(deal=[deal(-30, 100), deal(-20, 100)])
check("two closing deals are one result", broker.get_closed_deal_pnl(5)["netPnl"] == -50.0)

print("\n[8] opened and closed between two checks")


def streaks(a):
    return user_store.load(a.uid).get("loss_streak")


for name, other in (("flat", None), ("other-symbol", "GBPUSD"), ("same-symbol", "EURUSD")):
    b = Account("between-" + name)
    if other:
        b.open("7", other)
    b.run(lambda: (b.open("9"), b.close("9", 1.0, -500.0)), lambda: None, lambda: None)
    check(f"{name}: the loss is today's, once", seen(b) == (-500.0, 1, 10_000.0, 10_000.0), seen(b))
    check(f"{name}: and one loss in a row", streaks(b) == 1, streaks(b))
    row = [r for r in user_store.load_trades(b.uid) if r["positionId"] == "9"]
    check(f"{name}: it is in the journal once, from the broker's own record",
          len(row) == 1 and (row[0]["symbol"], row[0]["side"], row[0]["netPnl"]) == ("EURUSD", "BUY", -500.0), row)
    b.restart().run(lambda: None)
    check(f"{name}: a restart does not count it again", b.day == -500.0 and streaks(b) == 1, seen(b))
b = Account("same-symbol-seen")
b.open("7")
b.open("9")
b.run(lambda: b.close("9", 1.0, -500.0), lambda: None, lambda: None)
check("one of two on a symbol closes", b.day == -500.0 and b.session["totalTrades"] == 1, seen(b))
b.run(lambda: b.close("7", 1.0, -100.0), lambda: None)
check("then the other", b.day == -600.0 and b.session["totalTrades"] == 2, seen(b))
b = Account("while-stopped")
b.run()
b.open("9", "GBPUSD")
b.close("9", 1.0, -500.0)
b.restart().run(lambda: None)
check("while the loop was down", b.day == -500.0 and b.session["totalTrades"] == 1
      and b.session["peakBalance"] == 10_000.0, seen(b))

b = Account("manual")
b.open("7")


def by_hand():
    """What force_close leaves when the broker answers at once: a journal row only."""
    held = dict(b.held["7"], positionId="7", side="BUY")
    b.close("7", 1.0, -300.0)
    UL._log_trade(b.uid, {"action": "CLOSE", "symbol": "EURUSD", "entryPrice": 1.15, "netPnl": -299.0,
                          "time": "2027-01-01 00:00:00", "closeReason": "MANUAL"}, held)


b.run(by_hand, lambda: None, lambda: None)
check("a close from the app is today's loss too, once", b.day == -300.0 and b.session["totalTrades"] == 1
      and streaks(b) == 1 and len(user_store.load_trades(b.uid)) == 1, seen(b))

print("\n[9] what was counted cannot be stored")


def lost(user_id, updates, strict=False, expect_version=None, _real=user_store.update):
    """The store as it behaves when a write does not land."""
    if cash_ledger.FIELD not in updates:
        return _real(user_id, updates, strict=strict, expect_version=expect_version)
    if strict:
        raise user_store.PersistenceError("not stored")
    return False


def opens_allowed(a):
    try:
        UL._daily_order_pnl(a.uid, UL.get_dash(a.uid))
        return True
    except RuntimeError:
        return False


b = Account("unsaved")
b.open("7")
down = patch.object(user_store, "update", lost)
b.run(lambda: (down.start(), b.close("7", 0.5, -400.0)))
down.stop()
check("no new trade while the result is not stored", not opens_allowed(b))
b.restart().run(lambda: None)
check("it is counted once it can be stored, and trades may open", b.day == -400.0 and opens_allowed(b), seen(b))
b.restart().run(lambda: b.close("7", 0.5, -100.0), lambda: None)
check("the rest is not counted twice", b.day == -500.0 and b.session["totalTrades"] == 1, seen(b))
b = Account("unsaved-then-back")
b.open("7")
b.run(lambda: (down.start(), b.close("7", 0.5, -400.0)), down.stop, lambda: None)
check("the same loop recovers by itself", b.day == -400.0 and opens_allowed(b), seen(b))

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
