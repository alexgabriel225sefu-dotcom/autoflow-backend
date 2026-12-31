"""A risk input that is not known refuses the trade. It is never read as zero.

* The stored day (P&L, trade count, peak) that cannot be read is unknown: no new
  trade, nothing written over it, and it is picked up again once readable.
* MT5 sizes in US dollars, so an account in another currency, or one that has not
  reported its currency, opens nothing. CLOSE and MODIFY still work.
* Stops and targets carry the symbol's own number of decimals.

Run: python3 tests/test_fail_closed_risk_inputs.py
"""
import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="fail-closed-risk-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, market, strategies, user_store                # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import automation, mt5_link                         # noqa: E402

config.PAPER_TRADING = False
_fails = []
UNKNOWN = "profit and loss could not be read"
WATCH = {"EURUSD": "1.1499|1.1500|100000|0.01|0.01|50|5|4",
         "USDJPY": "150.001|150.003|100000|0.01|0.01|50|3|4",
         "XAUUSD": "2400.10|2400.30|100|0.01|0.01|50|2|4"}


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


class Terminal:
    def __init__(self, uid, currency="USD"):
        self.uid, self.currency = uid, currency
        self.secret = mb.generate_secret(uid)
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5",
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        automation._write(uid, {"state": automation.RUNNING})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))
        self.sync()

    def sync(self, hold=""):
        now = int(time.time())
        currency = "" if self.currency is None else f"CURRENCY={self.currency}\n"
        newest = now // 300 * 300
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION=2.28\nBROKER_TIME={now}\nUTC_OFFSET=0\n{currency}"
            f"MARGIN_MODE=HEDGING\nPOSITIONS={hold.count('HOLD=')}\n"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            "TIMEFRAME=5\nBALANCE=10000\nEQUITY=10000\nLEVERAGE=100\nMARKET_WATCH=1\n"
            + "".join(f"WATCH={name}|{row}\n" for name, row in WATCH.items()) + hold
            + "".join(f"BAR=EURUSD|{newest - i * 300}|1.1498|1.1502|1.1496|1.15|10\n"
                      for i in reversed(range(80))))
        assert code == 200, reply
        return reply

    def open(self, symbol="EURUSD", units=10_000, sl=1.1, tp=1.2, key="signal"):
        return self.broker.place_order("BUY", units, symbol, sl=sl, tp=tp, intent_id=key)

    def buy(self, key):
        cfg = UL._make_broker(user_store.load(self.uid), self.uid)[1]
        with patch.object(UL, "_make_broker", lambda *a, **k: (self.broker, cfg)):
            return UL.force_trade(self.uid, "BUY", symbol="EURUSD", lots=0.01, intent_id=key)


class Stop(BaseException):
    pass


def one_tick(terminal):
    """One pass of the real loop, on a strategy that always wants to buy."""
    broker, cfg = UL._make_broker(user_store.load(terminal.uid), terminal.uid)
    cfg.SYMBOL, cfg.TIMEFRAME = "EURUSD", "5m"
    cfg.HTF_CONFIRM = cfg.NEWS_FILTER = False
    user_store.update(terminal.uid, {"automation": "full", "license_key": "test"})
    UL._loops[terminal.uid] = {"running": True}
    buy = {"action": "BUY", "confidence": 99, "reasoning": "test"}
    strategy = SimpleNamespace(signal=lambda frame: buy, strategy_version="1", id="test")
    with patch.object(UL, "_make_broker", lambda *a, **k: (broker, cfg)), \
            patch.object(UL.ai, "signal_for_mode", lambda *a, **k: buy), \
            patch("apex.strategy_api.get", lambda *a, **k: strategy), \
            patch.object(market, "is_weekend_close_window", lambda *a: False), \
            patch.object(UL.time, "sleep", side_effect=Stop):
        try:
            UL._loop(terminal.uid, None)
        except Stop:
            pass
    return [s["reason"] for s in (UL.get_dash(terminal.uid) or {}).get("skips", [])]


def store_down():
    def fail(user_id, field):
        raise user_store.StoreUnavailable("down")
    return patch.object(user_store, "read_field_strict", fail)


def stored(uid):
    return user_store.load(uid).get("strategy_session")


def seed(uid, **values):
    session = {**strategies._default_session(), **values}
    user_store.update(uid, {"strategy_session": session})
    strategies._sessions.pop(uid, None)
    return session


print("\n[1] the stored day cannot be read")
ea = Terminal("unread")
before = seed(ea.uid, dailyPnL=-25.0, dailyTrades=4, totalTrades=9, peakBalance=10_400.0)
with store_down():
    check("today's P&L is unknown, not zero", strategies.daily_pnl(ea.uid) is None)
    answer = ea.buy("manual-unread")
    check("a manual order is refused and says why", UNKNOWN in str(answer.get("error")), answer)
    skips = one_tick(ea)
    check("the loop opens nothing", "|OPEN|" not in ea.sync())
    check("and tells the client why", any(UNKNOWN in s for s in skips), skips)
    strategies.record_trade(False, -40.0, 10_000, user_id=ea.uid)
    check("the stored day is not overwritten", stored(ea.uid) == before, stored(ea.uid))
check("once readable, the day is the stored one plus what happened since",
      strategies.daily_pnl(ea.uid) == -65.0, strategies.daily_pnl(ea.uid))
now = strategies.get_session(ea.uid)
check("so are the counters and the peak", (now["dailyTrades"], now["totalTrades"],
      now["peakBalance"], now["consecutiveLosses"]) == (5, 10, 10_400.0, 1), now)
check("and that is what is stored", stored(ea.uid)["dailyPnL"] == -65.0)
skips = one_tick(ea)
check("the loop trades again", "|OPEN|BUY|" in ea.sync(), skips)

print("\n[2] a stored or reported figure that is not a number")
for value in (None, float("nan"), float("inf"), "x", True):
    seed("bad-value", dailyPnL=value)
    check(f"daily P&L {value!r} is unknown", strategies.daily_pnl("bad-value") is None)
    check("...and does not break the stop check",
          strategies.should_stop(1000, 1000, user_id="bad-value")["stop"] is False)
seed("good-value", dailyPnL=-5.0)
for value in (float("nan"), "x"):
    check(f"open P&L {value!r} refuses sizing", UNKNOWN in raises(lambda: UL._daily_order_pnl(
        "good-value", {"equitySource": "broker", "floatingPnl": value})))
check("a known day still sizes", UL._daily_order_pnl(
    "good-value", {"equitySource": "broker", "floatingPnl": -3}) == -8.0)
check("a new user starts at zero", strategies.daily_pnl("never-seen") == 0.0)

path = user_store._path("corrupt")
with open(path, "w", encoding="utf-8") as fh:
    fh.write('{"strategy_session": {"dailyPnL": -2')
check("a damaged record is unknown", strategies.daily_pnl("corrupt") is None)
with open(path, encoding="utf-8") as fh:
    check("...and left as it was", fh.read().endswith("-2"))
with open(path, "w", encoding="utf-8") as fh:
    json.dump([], fh)
check("so is a record of the wrong shape", strategies.daily_pnl("corrupt") is None)
with patch.object(user_store, "_USE_REDIS", True), \
        patch.object(user_store, "_redis_get_strict",
                     side_effect=user_store.StoreUnavailable("down")):
    check("so is a shared store that does not answer", strategies.daily_pnl("redis") is None)


class OtherBroker:
    """A broker without MT5's own sizing, on the same manual-order path."""

    def get_candles(self, *a):
        return [{"time": i, "open": 1.15, "high": 1.151, "low": 1.149, "close": 1.15,
                 "volume": 1} for i in range(60)]

    def get_bid_ask(self, *a):
        return 1.1499, 1.15

    def order_units(self, symbol, units, allow_minimum=False):
        return units


user_store.update("other-broker", {"active": True})
cfg = UL._make_broker(user_store.load("other-broker"), "other-broker")[1]
with store_down(), patch.object(UL, "_make_broker", lambda *a, **k: (OtherBroker(), cfg)):
    answer = UL.force_trade("other-broker", "BUY", symbol="EUR_USD", lots=0.01)
check("a manual order on another broker is refused the same way",
      UNKNOWN in str(answer.get("error")), answer)

print("\n[3] the account's currency")
HOLD = "HOLD=EURUSD|11|BUY|0.1|1.1|1.05|1.3|5\n"
for currency, reason in (("EUR", "This account is in EUR"), ("USC", "This account is in USC"),
                         (None, "Update ApexBridge to v2.28"), ("", "Update ApexBridge to v2.28"),
                         ("U$D", "Update ApexBridge to v2.28")):
    ea = Terminal(f"currency-{currency}", currency)
    check(f"{currency!r}: OPEN is refused", reason in raises(ea.open), raises(ea.open))
    check(f"{currency!r}: the refusal is known not to have reached the broker",
          not UL.broker_result_ambiguous(raises(ea.open)))
    check(f"{currency!r}: nothing is sized",
          reason in raises(lambda: ea.broker.mt5_order_units(10_000, "EURUSD")))
    check(f"{currency!r}: the app is told why",
          reason in (mt5_link.public_status(ea.uid)["openBlockReason"] or ""))
    ea.sync(HOLD)
    check(f"{currency!r}: MODIFY is delivered", ea.broker.amend_sltp(11, 1.06, 1.3, "EURUSD")
          and "|MODIFY|11|" in ea.sync(HOLD))
    check(f"{currency!r}: CLOSE is delivered",
          ea.broker.close_position_by_id("11", request_id="r1")["status"] == "QUEUED"
          and "|CLOSE|11|" in ea.sync(HOLD))
ea = Terminal("currency-usd", "usd")
check("USD: no notice", mt5_link.public_status(ea.uid)["openBlockReason"] is None)
check("USD: OPEN is queued", ea.open()["status"] == "QUEUED")
ea.currency = "EUR"
check("a queued OPEN is not delivered once the account is not in USD", "|OPEN|" not in ea.sync())

print("\n[4] stops and targets use the symbol's decimals")
ea = Terminal("digits")
for symbol, units, sl, tp, want in (
        ("EURUSD", 10_000, 1.1234567, 1.2, "|1.12346|1.20000|"),
        ("USDJPY", 10_000, 149.123456, 151, "|149.123|151.000|"),
        ("XAUUSD", 10, 2390.123456, 2420.5, "|2390.12|2420.50|"),
        ("XAUUSD", 20, None, None, "|0.00|0.00|")):
    ea.open(symbol, units, sl, tp, key=f"{symbol}{units}")
    line = next(l for l in mb._by_user[ea.uid]["commands"][::-1] if l["symbol"] == symbol)["line"]
    check(f"OPEN {symbol} {want}", want in line, line)
held = "HOLD=XAUUSD|12|BUY|0.1|2400|2380.00|2450.00|5\n"
ea.sync(held)
check("MODIFY XAUUSD", ea.broker.amend_sltp(12, 2391.239, 2440.001, "XAUUSD")
      and "|MODIFY|12|2391.24|2440.00|" in ea.sync(held))
ea.sync()
check("a stop that would round to zero is refused, not sent as no stop",
      "precision" in raises(lambda: ea.open("XAUUSD", 10, 0.001, 2450, key="tiny")))
ea.sync(held)
check("the same for MODIFY", ea.broker.amend_sltp(12, 0.001, 2440, "XAUUSD") is False)
check("unknown decimals fall back to five", mb._price(1.1, {}) == "1.10000")

source = open(os.path.join(ROOT, "mt5", "ApexBridge.mq5"), encoding="utf-8").read()
check("the EA reports its currency",
      '"CURRENCY=" + AccountInfoString(ACCOUNT_CURRENCY)' in source)

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
