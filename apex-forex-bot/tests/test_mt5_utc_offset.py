"""MT5 bar and deal times arrive on the broker's clock and are stored as UTC.

* A forming bar is never judged closed, and the last closed bar is the one
  decided on, for brokers at +2h, +3h and -5h.
* A new offset counts only after two consecutive syncs agree. A change
  (daylight saving) drops the cached candles and pauses new trades meanwhile.
* Without a trusted offset no new trade opens. CLOSE, MODIFY and the emergency
  stop still work, and the reason reaches the app and the journal.
* Sessions, schedules and the trading day are UTC, never the broker's clock.

Run: python3 tests/test_mt5_utc_offset.py
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="mt5-utc-offset-")
os.environ["PAPER_TRADING"] = "false"

from apex import config, market, strategies, strategy_extra, trade_events, user_store  # noqa: E402
from apex import user_loop as UL                                       # noqa: E402
from apex.brokers import mt5_bridge as mb                              # noqa: E402
from apex.platform import automation, broker_read, emergency_stop      # noqa: E402
from apex.platform import evaluator, forward, forward_watcher          # noqa: E402
from apex.platform import journal_store, mt5_link, rule_strategy                      # noqa: E402

config.PAPER_TRADING = False
_fails = []
H = 3600
REAL_TIME = time.time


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
    """An EA on a broker `offset` seconds from UTC, polling the real bridge."""

    def __init__(self, uid, offset, version="2.29", minutes=5):
        self.uid, self.offset, self.version, self.minutes = uid, offset, version, minutes
        self.reported = offset
        self.secret = mb.generate_secret(uid)
        self.sync()
        user_store.update(uid, {"active": True, "broker_kind": "mt5",
                                "mt5_active_login": "42", "mt5_active_server": "Demo-A"})
        automation._write(uid, {"state": automation.RUNNING})
        self.broker = mb.MT5Broker(SimpleNamespace(USER_ID=uid, BROKER_KIND="mt5"))

    def bars(self, count=3):
        """The newest bar opened at the last boundary of the broker's clock."""
        size = self.minutes * 60
        newest = int(time.time() + self.offset) // size * size
        return "".join(f"BAR=EURUSD|{newest - i * size}|1.1498|1.1502|1.1496|1.15|10\n"
                       for i in reversed(range(count)))

    def sync(self, bars=None, hold=True, extra="", clock_error=0):
        now = int(time.time())
        clock = f"BROKER_TIME={now + self.offset + clock_error}\n"
        if self.version >= "2.24":
            clock += f"UTC_OFFSET={self.reported}\n"
        if self.version >= "2.25":
            clock += "CURRENCY=USD\n"
            clock += f"MARGIN_MODE=HEDGING\nPOSITIONS={int(hold)}\n"
        code, reply = mb.handle_sync(
            f"SECRET={self.secret}\nEA_VERSION={self.version}\n{clock}"
            "SESSION=session\nINSTALL=instance\nMODE=DEMO\nLOGIN=42\nSERVER=Demo-A\n"
            f"TIMEFRAME={self.minutes}\nBALANCE=10000\nEQUITY=10000\nLEVERAGE=100\nMARKET_WATCH=1\n"
            "WATCH=EURUSD|1.1499|1.1500|100000|0.01|0.01|50|5|4\n"
            + ("HOLD=EURUSD|11|BUY|0.1|1.1|1.05|1.3|5\n" if hold else "")
            + (self.bars() if bars is None else bars) + extra)
        assert code == 200, reply
        return reply

    def candles(self):
        return self.broker.get_candles("EURUSD", f"{self.minutes}m")

    def open(self, key="signal"):
        return self.broker.place_order("BUY", 10_000, "EURUSD", sl=1.1, tp=1.2, intent_id=key)


print("\n[1] closed bars, recent deals and news at +2h, +3h and -5h")
for hours in (2, 3, -5):
    ea = Terminal(f"offset{hours}", hours * H)
    now = int(time.time())
    deal = f"DEAL=7|EURUSD|BUY|0.1|1.1|1.2|10|{now - 120 + hours * H}|{now - 60 + hours * H}|0|0\n"
    ea.sync(extra=deal + "NEWS=USD|high|30\n")
    got = ea.candles()
    check(f"{hours:+d}h: the newest bar is the one forming in UTC",
          0 <= time.time() - got[-1]["time"] < 300, got[-1])
    closed = rule_strategy._closed_candles(got, 300, time.time())
    check(f"{hours:+d}h: the bar before it is the last closed one",
          len(closed) == 2 and closed[-1]["time"] == got[-1]["time"] - 300, closed)
    rows = broker_read._deal_rows(ea.broker, 1)
    check(f"{hours:+d}h: a deal closed a minute ago is in the history",
          [(r["openedAt"], r["closedAt"]) for r in rows] == [(now - 120, now - 60)], rows)
    news_at = datetime.fromisoformat(ea.broker.get_news_events()[0]["time"]).timestamp()
    check(f"{hours:+d}h: news minutes are not shifted", abs(news_at - now - 1800) < 5)
    ea.sync(hold=False)
    check(f"{hours:+d}h: a new trade is accepted", ea.open()["status"] == "QUEUED"
          and "|OPEN|" in ea.sync(hold=False))
    check(f"{hours:+d}h: the order identity keeps the broker's stamp",
          UL._bar_id(got[-1]) == got[-1]["time"] + hours * H)

print("\n[2] an offset needs two syncs in a row, and must be believable")
ea = Terminal("stability", 2 * H)
check("one sync is not enough", "Confirming" in (ea.broker.open_block_reason() or ""))
ea.sync()
check("the second one confirms it", ea.broker.open_block_reason() is None)
for name, reported, clock_error in (("not near 15 minutes", 2 * H + 440, 0),
                                    ("outside -12h..+14h", 15 * H, 0),
                                    ("against our UTC clock", 2 * H, H),
                                    ("not a number", "abc", 0)):
    ea.reported = reported
    ea.sync(clock_error=clock_error)
    check(f"refused: {name}", "Sync the clock" in (ea.broker.open_block_reason() or ""))
ea.reported = 2 * H + 45
ea.sync()
check("after a bad sync it is confirmed again from zero", ea.broker.open_block_reason())
ea.sync()
check("a few seconds of drift are rounded away", ea.broker.open_block_reason() is None
      and mb._by_user["stability"]["utc_offset"] == 2 * H)
ea.reported = 3 * H
for _ in range(3):
    ea.offset, ea.reported = (3 * H, 3 * H) if ea.offset == 2 * H else (2 * H, 2 * H)
    ea.sync()
    check("a flapping offset is never accepted", ea.broker.open_block_reason())
check("an offset with a half hour is valid",
      mb._reported_offset({"UTC_OFFSET": "19800", "BROKER_TIME": str(int(time.time()) + 19800)},
                          time.time()) == (19800, None))

print("\n[3] daylight saving: +2h becomes +3h")
ea = Terminal("dst", 2 * H)
ea.sync()
before = ea.candles()
ea.sync(hold=False)
ea.open("before-dst")
ea.offset = ea.reported = 3 * H
reply = ea.sync(bars="")
check("cached candles are dropped", "no candle" in raises(ea.candles))
check("the server asks for the window again", "BARS=EURUSD" in reply)
check("a queued OPEN is held while the offset is unknown", "|OPEN|" not in reply)
check("a new OPEN is refused", "Confirming" in raises(lambda: ea.open("during-dst")))
reply = ea.sync(hold=False)
after = ea.candles()
check("the second +3h sync restores correct UTC bars",
      after[-1]["time"] == int(time.time()) // 300 * 300
      and after[-1]["time"] - before[-1]["time"] in (0, 300), (before[-1], after[-1]))
check("the held OPEN is then delivered", "|OPEN|" in reply)

print("\n[4] an older EA (v2.23.1): no OPEN, everything protective still works")
ea = Terminal("old-ea", 2 * H, version="2.23.1")
reason = "Update ApexBridge to v2.29"
ea.sync()
check("OPEN is refused with the reason", reason in raises(ea.open))
check("the refusal is known not to have reached the broker",
      not UL.broker_result_ambiguous(raises(ea.open)))
check("the app is told why", reason in mt5_link.public_status(ea.uid)["openBlockReason"])
check("bars are still served, without a UTC time",
      len(ea.candles()) == 3 and all(c["time"] is None for c in ea.candles()))
check("MODIFY is delivered", ea.broker.amend_sltp(11, 1.06, 1.3, "EURUSD")
      and "|MODIFY|11|" in ea.sync())
check("CLOSE is delivered", ea.broker.close_position_by_id("11", request_id="r1")["status"] == "QUEUED"
      and "|CLOSE|11|" in ea.sync())
panic = Terminal("old-ea-panic", -5 * H, version="2.23.1")
result = emergency_stop.run(panic.uid, ctid=broker_read.MT5_ACCOUNT_ID,
                            stopper=lambda uid: {"stopped": True})
check("the emergency stop closes the position", "|CLOSE|11|" in panic.sync()
      and result["automation"]["stopped"], result)
manual = Terminal("old-ea-manual", 2 * H, version="2.23.1")
manual.sync(hold=False)
cfg = UL._make_broker(user_store.load(manual.uid), manual.uid)[1]
with patch.object(UL, "_make_broker", lambda *a, **k: (manual.broker, cfg)):
    answer = UL.force_trade(manual.uid, "BUY", symbol="EURUSD", lots=0.01, intent_id="manual-1")
check("a manual or approved order says the same", reason in str(answer.get("error")), answer)
with patch.object(rule_strategy, "_running_rule", lambda uid: ({}, None)):
    verdict, why = rule_strategy.decide(SimpleNamespace(
        user_id=ea.uid, timeframe="5m", symbol="EURUSD", candles=ea.candles()))
check("a rule holds and says why", verdict is None and reason in why, why)

print("\n[5] the real trading loop records the reason in the journal")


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


events = {}      # the decision log needs a shared store
user_store.set_blob = lambda key, value, ttl_s=None: events.update({key: value})
_get_blob = user_store.get_blob
user_store.get_blob = lambda key: events[key] if key in events else _get_blob(key)
for version, blocked in (("2.23.1", True), ("2.28", False), ("2.29", False)):
    ea = Terminal(f"loop-{version}", 2 * H, version=version)
    ea.sync(hold=False, bars=ea.bars(80))
    one_tick(ea)
    declined = [e["payload"].get("reason", "") for e in trade_events.recent(
        ea.uid, event_type=trade_events.DECISION_DECLINED)["events"]]
    journal = str(journal_store.query(ea.uid))
    if blocked:
        check(f"v{version}: the client's journal says to update", reason in journal, journal[:300])
        check(f"v{version}: so does the decision log", any(reason in r for r in declined), declined)
        shown = [s["reason"] for s in (UL.get_dash(ea.uid) or {}).get("skips", [])]
        check(f"v{version}: so does the app's list of skipped trades",
              any(reason in s for s in shown), shown)
    else:
        check(f"v{version}: the same signal is sent to the EA",
              "|OPEN|BUY|" in ea.sync(hold=False), declined)

print("\n[6] sessions and schedules at a boundary, on +2h and -5h")
for hours in (2, -5):
    # H1 bars whose decision moment is exactly 07:00 UTC (London opens) and
    # one hour earlier.
    seven = int(datetime(2026, 6, 10, 7, tzinfo=timezone.utc).timestamp())
    for close, london in ((seven - H, False), (seven, True)):
        bar = mb._candle(close - H + hours * H, hours * H, open=1, high=1, low=1, close=1, volume=1)
        got = strategy_extra.market_session([bar], "1h")
        check(f"{hours:+d}h: London is {'open' if london else 'closed'} at {close // H % 24:02d}:00 UTC",
              ("London" in got["active"]) is london, got)
        problem = evaluator._schedule_problem(
            {"schedule": {"windows": [{"from": "07:00", "to": "16:00"}]}},
            SimpleNamespace(ts=bar["time"] + H))
        check(f"{hours:+d}h: a 07:00-16:00 rule is {'on' if london else 'off'}",
              (problem is None) is london, problem)

print("\n[7] the trading day changes at 00:00 UTC, whatever zone the server is in")
zone = os.environ.get("TZ")
try:
    os.environ["TZ"] = "Pacific/Kiritimati"        # UTC+14
    time.tzset()
    check("the session counters use the UTC date",
          strategies._trading_day() == datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    source = open(os.path.join(ROOT, "apex", "user_loop.py"), encoding="utf-8").read()
    check("the loop never reads the server's local clock",
          "datetime.now()" not in source and "date.today()" not in source)
finally:
    os.environ.pop("TZ") if zone is None else os.environ.update(TZ=zone)
    time.tzset()

print("\n[8] forward watcher: H4 bars of a +2h broker close at 02:00, 06:00 UTC...")
base = 2_000_000_000 // 86400 * 86400
size = 4 * H
closes = [base + 2 * H + i * size for i in range(4)]
recorded = []


def read(uid, now=None, **kw):
    opens = [c - size for c in closes if c - size <= clock[0]]
    return {"status": broker_read.OK, "candles": [
        {"time": t, "open": 1, "high": 1, "low": 1, "close": 1} for t in opens]}


clock = [0]
forward_watcher._seen.clear()
rule = {"ruleDocId": "r", "symbols": ["EURUSD"], "timeframe": "4h"}
with patch.object(forward, "record_bar_close", lambda uid, **k: (
        recorded.append((clock[0], k["bar_close_time"])), {"events": []})[1]):
    for minute in range(3 * 60, 12 * 60, 10):
        clock[0] = base + minute * 60
        forward_watcher.run_once(now=clock[0], user_ids=["fw"], platform_reader=lambda u: True,
                                 active_reader=lambda u: [rule], candle_reader=read)
check("each bar is judged as soon as it closes",
      [(at, close) for at, close in recorded[1:]] == [(closes[1], closes[1]), (closes[2], closes[2])],
      [((a - base) / H, (c - base) / H) for a, c in recorded])

print("\n[9] the EA")
ea_source = open(os.path.join(ROOT, "mt5", "ApexBridge.mq5"), encoding="utf-8").read()
check("it reports the offset", '#property version   "2.29"' in ea_source
      and '"EA_VERSION=2.29\\n' in ea_source and '"UTC_OFFSET="' in ea_source
      and "brokerTime - (long)TimeGMT()" in ea_source)
check("it writes the offset to the log", "broker time is UTC" in ea_source)
news = ea_source[ea_source.index("string BuildNewsEvents()"):][:300]
check("news minutes count from the trade server's clock", "TimeTradeServer()" in news)

print(f"\n{'ALL PASSED' if not _fails else f'FAILED ({len(_fails)}): {_fails}'}\n")
sys.exit(1 if _fails else 0)
