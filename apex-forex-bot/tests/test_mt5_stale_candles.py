"""MT5 candles are served only while they describe the market as it is now.

The last candle is still forming when it arrives. Once a bar has closed since,
that candle would be read as finished, so nothing is served until fresh candles
arrive. Candles never carry over to another timeframe, account or symbol.

Run: python3 tests/test_mt5_stale_candles.py
"""
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-stale-candles-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, market, user_store                            # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import automation                                   # noqa: E402

config.PAPER_TRADING = False
_fails = []
H = 3600
clock = [0]


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f' {detail}'}")
    if not cond:
        _fails.append(name)


class Terminal:
    def __init__(self, uid, offset=0, minutes=5):
        self.uid, self.offset, self.minutes, self.login = uid, offset, minutes, "42"
        self.secret = mb.generate_secret(uid)
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5",
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        automation._write(uid, {"state": automation.RUNNING})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
        self.sync()

    def sync(self, bars=True, watch=("EURUSD",)):
        now = int(clock[0])
        size = self.minutes * 60
        newest = (now + self.offset) // size * size
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.28\nBROKER_TIME={now + self.offset}\nUTC_OFFSET={self.offset}\n"
            f"CURRENCY=USD\nMARGIN_MODE=HEDGING\nPOSITIONS=0\nSESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN={self.login}\nSERVER=Demo-A\n"
            f"TIMEFRAME={self.minutes}\nBALANCE=10000\nEQUITY=10000\nLEVERAGE=100\nMARKET_WATCH=1\n"
            + "".join(f"WATCH={name}|1.1499|1.1500|100000|0.01|0.01|50|5|4\n" for name in watch)
            + ("".join(f"BAR={name}|{newest - i * size}|1.1498|1.1502|1.1496|1.15|10\n"
                       for name in watch for i in reversed(range(80))) if bars else ""))
        assert code == 200, reply
        return reply

    def read(self, symbol="EURUSD", minutes=None):
        try:
            return self.broker.get_candles(symbol, f"{minutes or self.minutes}m")
        except RuntimeError as exc:
            return str(exc)


def at(hour, minute, second=0):
    clock[0] = 1_799_971_200 + hour * H + minute * 60 + second      # a Friday, 00:00 UTC


with patch.object(mb.time, "time", side_effect=lambda: float(clock[0])):
    print("\n[1] a bar that closed since the candles arrived")
    at(10, 0, 5)
    ea = Terminal("boundary")
    at(10, 4, 0)
    ea.sync()
    forming = ea.read()[-1]
    at(10, 4, 55)
    ea.sync(bars=False)
    check("candles are kept over a sync that has none", ea.read()[-1] == forming)
    at(10, 5, 1)
    check("they are not served once the bar's time is up", "Waiting for fresh candles" in ea.read(), ea.read())
    ea.sync(bars=False)
    check("nor after another sync without candles", "Waiting for fresh candles" in ea.read())
    check("the EA is asked for them", "BARS=EURUSD" in ea.sync(bars=False))
    ea.sync()
    got = ea.read()
    check("fresh candles are served again, with the new bar", got[-1]["time"] == forming["time"] + 300, got[-1])
    at(10, 9, 0)
    check("a read keeps the request alive until the loop's next tick", "BARS=EURUSD" in ea.sync(bars=False))
    at(10, 30, 0)
    check("...but not forever", "BARS=" not in ea.sync(bars=False))

    print("\n[2] the bar boundary is the broker's")
    for minutes, offset, before, after in ((60, 2 * H, (10, 59), (11, 0, 1)), (240, 2 * H, (9, 59), (10, 0, 1)),
                                           (240, 3 * H, (8, 59), (9, 0, 1)), (1440, 2 * H, (21, 59), (22, 0, 1))):
        at(*before)
        ea = Terminal(f"tf{minutes}-{offset}", offset, minutes)
        ea.sync()
        served = isinstance(ea.read(), list)
        at(*after)
        check(f"{minutes}m at UTC+{offset // H}", served and "Waiting" in ea.read(), (served, ea.read()))

    print("\n[3] candles do not follow a change")
    at(12, 1)
    ea = Terminal("timeframe", minutes=5)
    ea.sync()
    ea.minutes = 15
    ea.sync(bars=False)
    check("another timeframe starts empty", "no candle data" in ea.read(), ea.read())
    ea.sync()
    check("and fills with its own candles", ea.read()[-1]["time"] - ea.read()[-2]["time"] == 900)
    ea.sync(bars=False, watch=("GBPUSD",))
    check("another symbol starts empty", "no candle data" in ea.read("GBPUSD"), ea.read("GBPUSD"))
    check("the old symbol is gone", "missing" in ea.read("EURUSD"), ea.read("EURUSD"))
    ea.sync()
    user_store.update(ea.uid, {"broker_kind": "ctrader"})   # an active MT5 account refuses another login
    ea.login = "43"
    ea.sync(bars=False)
    check("another account starts empty", "no candle data" in ea.read(), ea.read())

    print("\n[4] the loop holds until fresh candles arrive")

    class Stop(BaseException):
        pass

    def one_tick(ea):
        broker, cfg = UL._make_broker(user_store.load(ea.uid), ea.uid)
        cfg.SYMBOL, cfg.TIMEFRAME = "EURUSD", "5m"
        cfg.HTF_CONFIRM = cfg.NEWS_FILTER = False
        user_store.update(ea.uid, {"automation": "full", "license_key": "test"})
        UL._loops[ea.uid] = {"running": True}
        buy = {"action": "BUY", "confidence": 99, "reasoning": "test"}
        strategy = SimpleNamespace(signal=lambda frame: buy, strategy_version="1", id="test")
        with patch.object(UL, "_make_broker", lambda *a, **k: (broker, cfg)), \
                patch.object(UL.ai, "signal_for_mode", lambda *a, **k: buy), \
                patch("apex.strategy_api.get", lambda *a, **k: strategy), \
                patch.object(market, "is_weekend_close_window", lambda *a: False), \
                patch.object(UL.time, "sleep", side_effect=Stop):
            try:
                UL._loop(ea.uid, None)
            except Stop:
                pass

    at(13, 4, 50)
    ea = Terminal("loop")
    ea.sync()
    at(13, 5, 1)
    one_tick(ea)
    check("no order on candles that missed a close", "|OPEN|" not in ea.sync(bars=False))
    ea.sync()
    one_tick(ea)
    check("the order goes out once they are fresh", "|OPEN|BUY|" in ea.sync(), (UL.get_dash(ea.uid) or {}).get("skips"))

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
